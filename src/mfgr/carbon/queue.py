"""Durable release queue (SQLite) and the queued release orchestration.

A release is a fixed list of steps. Each completed step is committed with its
output before the next one starts, so a release interrupted at any point (a
crash, a kill, a lost lease) resumes from the last completed step. Re-running
the step that was in flight is safe because every backend step is idempotent
(lookup before create, Draft before activate).

Invariants enforced by the schema:

* at most one *active* (queued or running) release per draft: a partial unique
  index on ``releases(draft_id) WHERE state IN ('queued','running')``;
* at most one worker per release: a lease (owner + expiry) taken with
  ``BEGIN IMMEDIATE`` and renewed at every step boundary. A worker that dies
  stops renewing; once the lease expires, another worker may take over.

``release_via_queue`` drives any :class:`~mfgr.carbon.base.CarbonBackend`.
Its read-back comparison expects ``read_back`` to return::

    {"make_method_id": str | None, "inspection_plan_id": str | None,
     "operation_ids": [...],
     "operations": [{"seq", "work_center_id", "process_id", "description",
                     "setup_min", "run_min_per_part", "machine_min_per_part"}],
     "characteristics": [{"id", "description", "nominal", "plus", "minus", "unit",
                          "sampling"?: {Carbon sampling columns}}]}

with Carbon ids in ``work_center_id`` / ``process_id`` (mapped through the
dict ``ensure_shop`` returned).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import socket
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from mfgr.carbon.base import CarbonBackend
from mfgr.model import Draft, ReleaseResult, ShopConfig, approval_problems

log = logging.getLogger(__name__)

STEPS: tuple[str, ...] = (
    "ensure_shop",
    "upsert_part",
    "attach_documents",
    "check_current",
    "draft_make_method",
    "replace_inspection_plan",
    "replace_operations",
    "activate",
    "read_back",
)
"""Release steps in order. ``attach_documents`` is skipped on a backend without it.
``check_current`` reads what Carbon has live; when it already equals the draft, the
writing steps are recorded as skipped."""

State = Literal["queued", "running", "done", "failed"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS releases (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id      TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('queued','running','done','failed')),
    draft_json    TEXT NOT NULL,
    shop_json     TEXT NOT NULL,
    steps_done    INTEGER NOT NULL DEFAULT 0,
    steps_total   INTEGER NOT NULL,
    current_step  TEXT,
    error         TEXT,
    result_json   TEXT,
    lease_owner   TEXT,
    lease_expires REAL,
    lease_s       REAL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS releases_one_active_per_draft
    ON releases(draft_id) WHERE state IN ('queued','running');
CREATE INDEX IF NOT EXISTS releases_state ON releases(state, id);
CREATE TABLE IF NOT EXISTS release_steps (
    release_id   INTEGER NOT NULL REFERENCES releases(id),
    idx          INTEGER NOT NULL,
    name         TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('done','skipped')),
    output_json  TEXT,
    calls        INTEGER NOT NULL DEFAULT 0,
    completed_at REAL NOT NULL,
    PRIMARY KEY (release_id, idx)
);
"""


class QueueError(Exception):
    pass


class ReleaseBusy(QueueError):
    """Another worker holds a live lease on this release."""


class LeaseLost(QueueError):
    """Our lease expired and someone else took the release over."""


class ReleaseStatus(BaseModel):
    """What the review UI shows for a release."""

    release_id: int
    draft_id: str
    state: State
    step: int  # completed steps
    total: int
    step_name: str | None  # the step in progress (running) or next (queued after a crash)
    label: str  # "queued" | "step 3 of 8: check_current" | "done" | "failed: <error>"
    error: str | None = None
    unchanged: bool = False  # done without writes: Carbon already matched
    result: ReleaseResult | None = None
    attempts: int = 0
    updated_at: float


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _drain_connections(conns: list[sqlite3.Connection], lock: threading.Lock, path: str) -> None:
    with lock:
        pending = list(conns)
        conns.clear()
    for c in pending:
        try:
            c.close()
        except sqlite3.Error as exc:
            log.warning("release queue %s: connection close failed: %s", path, exc)


class ReleaseQueue:
    def __init__(self, path: str, *, lease_s: float = 900.0):
        self.path = path
        self.lease_s = lease_s
        self._local = threading.local()
        self._conns_lock = threading.Lock()
        self._conns: list[sqlite3.Connection] = []
        self._conn_gen = 0
        self._finalizer = weakref.finalize(self, _drain_connections, self._conns, self._conns_lock, path)
        with self._conn() as c:
            c.executescript(_SCHEMA)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(releases)").fetchall()}
            if "lease_s" not in cols:
                c.execute("ALTER TABLE releases ADD COLUMN lease_s REAL")

    # ------------------------------------------------------------ plumbing

    def __enter__(self) -> ReleaseQueue:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _open(self) -> sqlite3.Connection:
        """Open with retries: opening can fail transiently (e.g. a scanner holding the WAL file)."""
        delay = 0.02
        for attempt in range(12):
            try:
                c = sqlite3.connect(self.path, timeout=60.0, isolation_level=None, check_same_thread=False)
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=FULL")
                c.execute("PRAGMA foreign_keys=ON")
                return c
            except sqlite3.OperationalError:
                if attempt == 11:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 1.0)
        raise AssertionError("unreachable")  # pragma: no cover

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """This thread's connection, kept open between calls (one open per thread, not per call)."""
        c = getattr(self._local, "conn", None)
        pid = os.getpid()
        if c is None or getattr(self._local, "pid", None) != pid or getattr(self._local, "gen", -1) != self._conn_gen:
            c = self._open()
            with self._conns_lock:
                self._conns.append(c)
                gen = self._conn_gen
            self._local.conn = c
            self._local.pid = pid
            self._local.gen = gen
        try:
            yield c
        except sqlite3.DatabaseError as e:
            if not isinstance(e, sqlite3.OperationalError) or "locked" not in str(e):
                self._drop_thread_conn()  # a broken connection is reopened on next use
            raise

    def _drop_thread_conn(self) -> None:
        c = getattr(self._local, "conn", None)
        self._local.conn = None
        if c is not None:
            with self._conns_lock:
                if c in self._conns:
                    self._conns.remove(c)
            try:
                c.close()
            except sqlite3.Error as exc:
                log.warning("release queue %s: connection close failed: %s", getattr(self, "path", "?"), exc)

    def close(self) -> None:
        self._local.conn = None
        with self._conns_lock:
            self._conn_gen += 1
        _drain_connections(self._conns, self._conns_lock, getattr(self, "path", "?"))

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
            else:
                c.execute("COMMIT")

    def _row(self, c: sqlite3.Connection, release_id: int) -> sqlite3.Row:
        row = c.execute("SELECT * FROM releases WHERE id = ?", (release_id,)).fetchone()
        if row is None:
            raise QueueError(f"no release {release_id}")
        return row

    # ------------------------------------------------------------ enqueue / claim

    def enqueue(self, draft: Draft, shop: ShopConfig) -> int:
        """Queue a release of ``draft``. If one with the same payload is already queued or running, return its id."""
        now = time.time()
        draft_json = draft.model_dump_json()
        draft_sha = hashlib.sha256(draft_json.encode()).hexdigest()
        with self._tx() as c:
            row = c.execute("SELECT id, draft_json FROM releases WHERE draft_id = ? AND state IN ('queued','running')",
                            (draft.id,)).fetchone()
            if row is not None:
                stored_json = row["draft_json"]
                stored_sha = hashlib.sha256(stored_json.encode()).hexdigest()
                try:
                    stored_approval = json.loads(stored_json).get("approval_sha256")
                except ValueError:
                    stored_approval = None
                if stored_sha != draft_sha or stored_approval != draft.approval_sha256:
                    raise QueueError(
                        f"draft {draft.id} already has an active release ({row['id']}) with a different payload or approval hash"
                    )
                return int(row["id"])
            cur = c.execute(
                "INSERT INTO releases (draft_id, state, draft_json, shop_json, steps_total, created_at,"
                " updated_at) VALUES (?, 'queued', ?, ?, ?, ?, ?)",
                (draft.id, draft_json, shop.model_dump_json(), len(STEPS), now, now))
            return int(cur.lastrowid)

    def claim(self, release_id: int, worker_id: str, lease_s: float | None = None) -> None:
        """Take the lease on one release: queued, or running with an expired lease, or already ours."""
        lease_s = float(self.lease_s if lease_s is None else lease_s)
        now = time.time()
        with self._tx() as c:
            row = self._row(c, release_id)
            if row["state"] not in ("queued", "running"):
                raise QueueError(f"release {release_id} is {row['state']}")
            if (row["state"] == "running" and row["lease_owner"] not in (None, worker_id)
                    and (row["lease_expires"] or 0) > now):
                raise ReleaseBusy(f"release {release_id} is being run by {row['lease_owner']}")
            c.execute("UPDATE releases SET state='running', lease_owner=?, lease_expires=?, lease_s=?,"
                      " attempts=attempts+1, updated_at=? WHERE id=?",
                      (worker_id, now + lease_s, lease_s, now, release_id))

    def claim_next(self, worker_id: str, lease_s: float | None = None) -> int | None:
        """Take the oldest claimable release (queued, or abandoned by a dead worker)."""
        lease_s = float(self.lease_s if lease_s is None else lease_s)
        now = time.time()
        with self._tx() as c:
            row = c.execute(
                "SELECT id FROM releases WHERE state='queued' OR (state='running' AND"
                " (lease_expires IS NULL OR lease_expires <= ?)) ORDER BY id LIMIT 1", (now,)).fetchone()
            if row is None:
                return None
            c.execute("UPDATE releases SET state='running', lease_owner=?, lease_expires=?, lease_s=?,"
                      " attempts=attempts+1, updated_at=? WHERE id=?",
                      (worker_id, now + lease_s, lease_s, now, row["id"]))
            return int(row["id"])

    def _check_lease(self, c: sqlite3.Connection, release_id: int, worker_id: str) -> sqlite3.Row:
        row = self._row(c, release_id)
        if row["state"] != "running" or row["lease_owner"] != worker_id:
            raise LeaseLost(f"release {release_id} is no longer held by {worker_id}")
        return row

    def heartbeat(self, release_id: int, worker_id: str, current_step: str | None = None,
                  lease_s: float | None = None) -> None:
        now = time.time()
        with self._tx() as c:
            row = self._check_lease(c, release_id, worker_id)
            effective = float(lease_s) if lease_s is not None else (
                float(row["lease_s"]) if row["lease_s"] is not None else self.lease_s
            )
            c.execute("UPDATE releases SET lease_expires=?, current_step=COALESCE(?, current_step),"
                      " updated_at=? WHERE id=?", (now + effective, current_step, now, release_id))

    def abandon(self, release_id: int, worker_id: str) -> None:
        """Give the lease up without finishing (e.g. on Ctrl-C) so another worker can resume now."""
        with self._tx() as c:
            c.execute("UPDATE releases SET lease_expires=0, updated_at=? WHERE id=? AND lease_owner=?"
                      " AND state='running'", (time.time(), release_id, worker_id))

    # ------------------------------------------------------------ steps

    def record_step(self, release_id: int, worker_id: str, idx: int, name: str, output: Any,
                    *, skipped: bool = False, calls: int = 0, lease_s: float | None = None) -> None:
        now = time.time()
        with self._tx() as c:
            row = self._check_lease(c, release_id, worker_id)
            effective = float(lease_s) if lease_s is not None else (
                float(row["lease_s"]) if row["lease_s"] is not None else self.lease_s
            )
            c.execute("INSERT INTO release_steps (release_id, idx, name, status, output_json, calls,"
                      " completed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (release_id, idx, name, "skipped" if skipped else "done",
                       json.dumps(output), calls, now))
            c.execute("UPDATE releases SET steps_done=?, current_step=?, lease_expires=?, updated_at=?"
                      " WHERE id=?",
                      (idx + 1, STEPS[idx + 1] if idx + 1 < len(STEPS) else None,
                       now + effective, now, release_id))

    def steps(self, release_id: int) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM release_steps WHERE release_id=? ORDER BY idx",
                             (release_id,)).fetchall()
        return [{"idx": r["idx"], "name": r["name"], "status": r["status"], "calls": r["calls"],
                 "output": json.loads(r["output_json"]) if r["output_json"] is not None else None}
                for r in rows]

    def finish(self, release_id: int, worker_id: str, result: ReleaseResult) -> None:
        now = time.time()
        with self._tx() as c:
            self._check_lease(c, release_id, worker_id)
            c.execute("UPDATE releases SET state=?, error=?, result_json=?, current_step=NULL,"
                      " lease_owner=NULL, lease_expires=NULL, updated_at=? WHERE id=?",
                      ("done" if result.ok else "failed", result.error, result.model_dump_json(), now,
                       release_id))

    def fail(self, release_id: int, worker_id: str, error: str) -> None:
        now = time.time()
        with self._tx() as c:
            self._check_lease(c, release_id, worker_id)
            c.execute("UPDATE releases SET state='failed', error=?, lease_owner=NULL, lease_expires=NULL,"
                      " updated_at=? WHERE id=?", (error, now, release_id))

    def retry(self, release_id: int) -> int:
        """Re-queue a failed release; it resumes after its last completed step.

        If the draft has another active release meanwhile, that one is returned instead.
        """
        now = time.time()
        with self._tx() as c:
            row = self._row(c, release_id)
            if row["state"] != "failed":
                raise QueueError(f"release {release_id} is {row['state']}, not failed")
            other = c.execute("SELECT id FROM releases WHERE draft_id=? AND state IN ('queued','running')",
                              (row["draft_id"],)).fetchone()
            if other is not None:
                return int(other["id"])
            c.execute("UPDATE releases SET state='queued', error=NULL, result_json=NULL, updated_at=?"
                      " WHERE id=?", (now, release_id))
            return release_id

    # ------------------------------------------------------------ status (UI)

    def status(self, release_id: int) -> ReleaseStatus:
        with self._conn() as c:
            row = self._row(c, release_id)
            skipped = c.execute("SELECT COUNT(*) FROM release_steps WHERE release_id=? AND status='skipped'",
                                (release_id,)).fetchone()[0]
        state: State = row["state"]
        done, total = int(row["steps_done"]), int(row["steps_total"])
        name = row["current_step"] or (STEPS[done] if done < total else None)
        error = row["error"]
        result: ReleaseResult | None = None
        if row["result_json"]:
            try:
                result = ReleaseResult.model_validate_json(row["result_json"])
            except (ValidationError, ValueError) as exc:
                log.warning("release %s: unreadable result_json: %s", release_id, exc)
                note = f"result unreadable ({type(exc).__name__})"
                error = f"{error}; {note}" if error else note
        if state == "queued":
            label = "queued" if done == 0 else f"queued (resumes at step {done + 1} of {total}: {name})"
        elif state == "running":
            label = f"step {min(done + 1, total)} of {total}: {name}"
        elif state == "done":
            label = "done (no changes)" if skipped else "done"
        else:
            label = f"failed: {error}"
        return ReleaseStatus(release_id=release_id, draft_id=row["draft_id"], state=state, step=done,
                             total=total, step_name=name if state in ("queued", "running") else None,
                             label=label, error=error, unchanged=bool(skipped) and state == "done",
                             result=result, attempts=int(row["attempts"]), updated_at=row["updated_at"])

    def latest_for_draft(self, draft_id: str) -> ReleaseStatus | None:
        with self._conn() as c:
            row = c.execute("SELECT id FROM releases WHERE draft_id=? ORDER BY id DESC LIMIT 1",
                            (draft_id,)).fetchone()
        return None if row is None else self.status(int(row["id"]))

    def list(self, state: State | None = None, limit: int = 100) -> list[ReleaseStatus]:
        with self._conn() as c:
            if state:
                ids = c.execute("SELECT id FROM releases WHERE state=? ORDER BY id DESC LIMIT ?",
                                (state, limit)).fetchall()
            else:
                ids = c.execute("SELECT id FROM releases ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self.status(int(r["id"])) for r in ids]

    def load(self, release_id: int) -> tuple[Draft, ShopConfig]:
        with self._conn() as c:
            row = self._row(c, release_id)
        return Draft.model_validate_json(row["draft_json"]), ShopConfig.model_validate_json(row["shop_json"])

    def run_next(self, backend: CarbonBackend, worker_id: str | None = None) -> ReleaseResult | None:
        """Claim and run the oldest claimable release, if any."""
        worker_id = worker_id or default_worker_id()
        rid = self.claim_next(worker_id)
        if rid is None:
            return None
        return _run(self, backend, rid, worker_id)


# ---------------------------------------------------------------- read-back diff


CARBON_TIME_DP = 2  # methodOperation setupTime/laborTime/machineTime are NUMERIC(.., 2)
CARBON_CHAR_DP = 6  # inspection feature nominal/tolerances compared at 6 dp


def _to_float(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _to_int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    f = _to_float(v)
    if f is None or not f.is_integer():
        return None
    return int(f)


def _close(a: Any, b: Any, tol: float = 1e-6) -> bool:
    if a is None or b is None:
        return a is None and b is None
    fa, fb = _to_float(a), _to_float(b)
    if fa is None or fb is None:
        return False
    return abs(fa - fb) <= tol * max(1.0, abs(fa), abs(fb))


def diff_readback(draft: Draft, readback: dict, wc_map: dict[str, str]) -> list[str]:
    """Human-readable differences between the draft and what Carbon has live. Empty = exact match."""
    from mfgr.carbon.http_backend import round_carbon_time, sampling_to_carbon

    out: list[str] = []
    if not readback.get("make_method_id"):
        out.append("no active make method")
    raw_ops = readback.get("operations")
    if raw_ops is None:
        raw_ops = []
    elif not isinstance(raw_ops, list):
        out.append("malformed operations payload in Carbon")
        raw_ops = []
    got_ops: dict[int, dict[str, Any]] = {}
    dup_ops = False
    for idx, o in enumerate(raw_ops):
        if not isinstance(o, dict):
            out.append(f"malformed operation entry at index {idx} in Carbon")
            continue
        seq = _to_int(o.get("seq"))
        if seq is None:
            out.append(f"malformed operation seq {o.get('seq')!r} in Carbon")
            continue
        if seq in got_ops:
            dup_ops = True
        else:
            got_ops[seq] = o
    if dup_ops:
        out.append("duplicate operation numbers in Carbon")
    want_ops = {o.seq: o for o in draft.routing.operations}
    for seq in sorted(set(got_ops) - set(want_ops)):
        out.append(f"op {seq}: in Carbon, not in draft")
    for seq, op in sorted(want_ops.items()):
        g = got_ops.get(seq)
        if g is None:
            out.append(f"op {seq}: missing in Carbon")
            continue
        wc = wc_map.get(op.work_center_id)
        proc = wc_map.get(f"process:{op.process_id}") or wc_map.get(op.process_id)
        for field, want, have in (
            ("work center", wc, g.get("work_center_id")),
            ("process", proc, g.get("process_id")),
            ("description", op.description, g.get("description")),
        ):
            if want != have:
                out.append(f"op {seq}: {field} {have!r} != {want!r}")
        for field, want in (("setup_min", op.setup_min), ("run_min_per_part", op.run_min_per_part),
                            ("machine_min_per_part", op.machine_min_per_part)):
            # Carbon stores operation times at 2 dp: compare at that precision on both sides,
            # so a 3-decimal estimate is not a difference (nor a needless new method version)
            have = g.get(field)
            want_f = _to_float(want)
            have_f = _to_float(have)
            want_r = None if want_f is None else round_carbon_time(want_f)
            have_r = None if have_f is None else round_carbon_time(have_f)
            if (have is not None and have_f is None) or not _close(want_r, have_r):
                out.append(f"op {seq}: {field} {have!r} != {want_r!r}")

    from mfgr.carbon.floor import char_labels, feature_description, feature_type

    raw_chars = readback.get("characteristics")
    if raw_chars is None:
        raw_chars = []
    elif not isinstance(raw_chars, list):
        out.append("malformed characteristics payload in Carbon")
        raw_chars = []
    got_chars: dict[str, dict[str, Any]] = {}
    dup_chars = False
    for idx, c in enumerate(raw_chars):
        if not isinstance(c, dict) or not isinstance(c.get("id"), (str, int)) or isinstance(c.get("id"), bool):
            out.append(f"malformed characteristic entry at index {idx} in Carbon")
            continue
        cid = str(c["id"])
        if cid in got_chars:
            dup_chars = True
        else:
            got_chars[cid] = c
    if dup_chars:
        out.append("duplicate characteristic labels in Carbon")
    # Carbon labels a characteristic with the drawing's balloon number (the id without one)
    labels = char_labels(draft)
    want_chars = {labels.get(c.id, c.id): c for c in draft.inspection.characteristics}
    if want_chars and not readback.get("inspection_plan_id"):
        out.append("no active inspection plan")
    for cid in sorted(set(got_chars) - set(want_chars)):
        out.append(f"characteristic {cid}: in Carbon, not in draft")
    for cid, c in sorted(want_chars.items()):
        g = got_chars.get(cid)
        if g is None:
            out.append(f"characteristic {cid}: missing in Carbon")
            continue
        if (g.get("description") or "") != feature_description(c):
            out.append(f"characteristic {cid}: description {g.get('description')!r} != {feature_description(c)!r}")
        if "type" in g and g.get("type") != feature_type(c):
            out.append(f"characteristic {cid}: type {g.get('type')!r} != {feature_type(c)!r}")
        if g.get("unit") != c.unit:
            out.append(f"characteristic {cid}: unit {g.get('unit')!r} != {c.unit!r}")
        for field, want in (("nominal", c.nominal), ("plus", c.plus), ("minus", c.minus)):
            have = g.get(field)
            want_f = _to_float(want)
            have_f = _to_float(have)
            want_r = None if want_f is None else round(want_f, CARBON_CHAR_DP)
            have_r = None if have_f is None else round(have_f, CARBON_CHAR_DP)
            if (have is not None and have_f is None) or not _close(want_r, have_r):
                out.append(f"characteristic {cid}: {field} {have!r} != {want_r!r}")
        if "sampling" in g:
            sampling = g.get("sampling")
            if not isinstance(sampling, dict):
                out.append(f"characteristic {cid}: sampling {sampling!r} is not a mapping")
            else:
                want_s = sampling_to_carbon(c.sampling)
                for k, v in want_s.items():
                    have = sampling.get(k)
                    same = _close(v, have) if isinstance(v, float) else (v == have or (v is None and have is None))
                    if not same:
                        out.append(f"characteristic {cid}: {k} {have!r} != {v!r}")
    return out


# ---------------------------------------------------------------- orchestration


def release_via_queue(
    queue: ReleaseQueue,
    backend: CarbonBackend,
    draft: Draft | None = None,
    shop: ShopConfig | None = None,
    *,
    release_id: int | None = None,
    worker_id: str | None = None,
    lease_s: float | None = None,
) -> ReleaseResult:
    """Release a draft through the durable queue and return the result.

    Pass ``draft`` and ``shop`` to queue it (reusing an active release of the
    same draft), or ``release_id`` to resume a queued/abandoned release. Raises
    :class:`ReleaseBusy` if a live worker holds that release.
    """
    if release_id is None:
        if draft is None or shop is None:
            raise ValueError("pass draft and shop, or release_id")
        release_id = queue.enqueue(draft, shop)
    worker_id = worker_id or default_worker_id()
    queue.claim(release_id, worker_id, lease_s)
    return _run(queue, backend, release_id, worker_id)


def _calls(backend: CarbonBackend) -> int:
    return int(getattr(backend, "calls", 0) or 0)


def _run(queue: ReleaseQueue, backend: CarbonBackend, release_id: int, worker_id: str) -> ReleaseResult:
    draft, shop = queue.load(release_id)
    try:
        result = _execute(queue, backend, release_id, worker_id, draft, shop)
    except LeaseLost:
        raise
    except Exception as e:  # a refusal or a bug: the release fails with the reason, resumable by retry()
        error = f"{type(e).__name__}: {e}"
        calls = sum(s["calls"] for s in queue.steps(release_id))
        try:
            queue.fail(release_id, worker_id, error)
        except LeaseLost:  # another worker holds it now and records its own outcome
            log.info("release %s: lease lost before recording the failure (%s)", release_id, error)
        return ReleaseResult(draft_id=draft.id, ok=False, calls=calls, error=error)
    except BaseException:
        # killed / interrupted: leave it resumable at once
        try:
            queue.abandon(release_id, worker_id)
        except (sqlite3.Error, LeaseLost) as exc:  # the lease runs out and another worker resumes it
            log.warning("release %s: not marked abandoned on interrupt (%s: %s)", release_id, type(exc).__name__, exc)
        raise
    queue.finish(release_id, worker_id, result)
    return result


def _full_diff(draft: Draft, readback: dict, out: dict[str, Any], shop: ShopConfig,
               backend: CarbonBackend, mapping: Any = None) -> list[str]:
    """The same comparison as :func:`mfgr.carbon.release.diff`: operations, characteristics,
    and (where the backend reads them back) approval, stock line, outside terms, documents."""
    from mfgr.carbon.mapping import CarbonMapping
    from mfgr.carbon.release import diff

    if mapping is None:
        raw = getattr(backend, "mapping", None)
        mapping = raw if isinstance(raw, CarbonMapping) else None
    return diff(draft, readback, out["ensure_shop"], shop, out.get("attach_documents") or None,
                mapping if isinstance(mapping, CarbonMapping) else None)


def _execute(queue: ReleaseQueue, backend: CarbonBackend, release_id: int, worker_id: str,
             draft: Draft, shop: ShopConfig) -> ReleaseResult:
    problems = approval_problems(draft)
    if problems:  # every backend: no write without a real approval
        raise QueueError("draft has no valid approval: " + "; ".join(problems))
    from mfgr.carbon.mapping import CarbonMapping, with_shop

    raw_mapping = getattr(backend, "mapping", None)
    mapping = with_shop(raw_mapping, shop) if isinstance(raw_mapping, CarbonMapping) else None
    done = {s["name"]: s for s in queue.steps(release_id)}
    out: dict[str, Any] = {name: s["output"] for name, s in done.items()}
    hook = getattr(backend, "set_release_context", None)

    def context() -> None:
        if hook is not None:
            hook(draft_id=draft.id, shop=shop, inspection_plan_id=out.get("replace_inspection_plan"), draft=draft,
                 item_id=out.get("upsert_part"))

    unchanged = done.get("check_current", {}).get("output", {}) or {}
    unchanged = bool(unchanged.get("unchanged")) if isinstance(unchanged, dict) else False

    for idx, name in enumerate(STEPS):
        if name in done:
            continue
        queue.heartbeat(release_id, worker_id, current_step=name)
        context()
        before = _calls(backend)
        skipped = False
        if name == "ensure_shop":
            value: Any = backend.ensure_shop(shop)
        elif name == "upsert_part":
            value = backend.upsert_part(draft.part)
        elif name == "attach_documents":
            attach = getattr(backend, "attach_documents", None)
            if attach is None:
                value, skipped = None, True
            else:  # item files, not versioned: safe before check_current
                value = attach(out["upsert_part"], draft)
        elif name == "check_current":
            live = backend.read_back(out["upsert_part"])
            unchanged = bool(live.get("make_method_id")) and not _full_diff(draft, live, out, shop, backend, mapping)
            value = {"unchanged": unchanged}
        elif name in ("draft_make_method", "replace_inspection_plan", "replace_operations", "activate") \
                and unchanged:
            value, skipped = None, True
        elif name == "draft_make_method":
            value = backend.draft_make_method(out["upsert_part"])
        elif name == "replace_inspection_plan":
            value = backend.replace_inspection_plan(out["upsert_part"], draft.inspection.characteristics)
        elif name == "replace_operations":
            value = backend.replace_operations(out["draft_make_method"], draft.routing.operations,
                                               out["ensure_shop"])
        elif name == "activate":
            backend.activate(out["draft_make_method"], out["replace_inspection_plan"])
            value = True
        elif name == "read_back":
            value = backend.read_back(out["upsert_part"])
        else:  # pragma: no cover
            raise QueueError(f"unknown step {name}")
        out[name] = value
        queue.record_step(release_id, worker_id, idx, name, value, skipped=skipped,
                          calls=_calls(backend) - before)

    readback = out["read_back"]
    diff = _full_diff(draft, readback, out, shop, backend, mapping)
    calls = sum(s["calls"] for s in queue.steps(release_id))
    from mfgr.carbon.release import _warnings

    return ReleaseResult(
        warnings=_warnings(backend, readback),
        draft_id=draft.id,
        ok=not diff,
        carbon_item_id=out["upsert_part"],
        carbon_make_method_id=readback.get("make_method_id"),
        carbon_operation_ids=list(readback.get("operation_ids") or out.get("replace_operations") or []),
        carbon_inspection_plan_id=readback.get("inspection_plan_id"),
        calls=calls,
        error=None if not diff else f"read-back differs from the draft ({len(diff)} differences)",
        readback_diff=diff,
    )
