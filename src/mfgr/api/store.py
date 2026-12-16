"""SQLite storage for drafts, the audit trail and release jobs (stdlib only).

- ``drafts``: one row per draft revision; ``data`` is the Draft JSON. A released
  draft is frozen: the store refuses to overwrite it (``FrozenDraft``). A change
  to a released draft goes into a new revision row (``new_revision``).
- ``audit``: append-only. SQLite triggers abort any UPDATE or DELETE on it.
  Every row records who (and how they were identified), when, which field, the
  old and the new value, and the reason given.
- ``submissions``: uploads whose pipeline run is pending, running, done or failed.
- ``jobs``: release jobs and their ReleaseResult.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from mfgr.model import Draft, DraftStatus, approval_hash

log = logging.getLogger(__name__)

#: how the current actor was identified; Service sets it around each state change
ACTING_AUTH: contextvars.ContextVar[dict | None] = contextvars.ContextVar("acting_auth", default=None)

SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    root_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    parent_id TEXT,
    status TEXT NOT NULL,
    part_number TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (root_id, revision)
);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    field TEXT,
    old TEXT,
    new TEXT,
    reason TEXT,
    auth TEXT
);
CREATE INDEX IF NOT EXISTS audit_draft ON audit (draft_id, seq);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TABLE IF NOT EXISTS approvals (
    draft_id TEXT PRIMARY KEY,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    accepted TEXT NOT NULL
);
-- what else the approver signed: a digest of the drawing files, and whether the release goes
-- without the drawing (the sheet had not passed the checker gate)
CREATE TABLE IF NOT EXISTS approval_terms (
    draft_id TEXT PRIMARY KEY,
    files_sha256 TEXT NOT NULL,
    without_drawing INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS submissions (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    filename TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    draft_id TEXT NOT NULL,
    backend TEXT NOT NULL,
    state TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    result TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class NotFound(KeyError):
    pass


class FrozenDraft(RuntimeError):
    pass


class RevisionConflict(RuntimeError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def content_hash(draft: Draft) -> str:
    """Hash of what the approver signed: everything but status/approval/edit log."""
    return approval_hash(draft)


def _j(v: Any) -> str | None:
    return None if v is None else json.dumps(v, sort_keys=True, default=str)


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        #: called with each draft after it is inserted or saved (the service's index refresh)
        self.listeners: list[Callable[[Draft], None]] = []
        # reads outside a transaction go through a per-thread connection (WAL: readers never wait
        # for a writer), so a long write never stalls a list or a detail view
        self._local = threading.local()
        self._readers: list[sqlite3.Connection] = []
        self._closed = False
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        # databases made before reasons and identity stamps were recorded
        cols = {r["name"] for r in self._db.execute("PRAGMA table_info(audit)")}
        for col in ("reason", "auth"):
            if col not in cols:
                self._db.execute(f"ALTER TABLE audit ADD COLUMN {col} TEXT")
        # where a release went (backend, redacted instance), recorded per job
        if "target" not in {r["name"] for r in self._db.execute("PRAGMA table_info(jobs)")}:
            self._db.execute("ALTER TABLE jobs ADD COLUMN target TEXT")
        # the part number and description an upload was submitted with (a failed draft shows them)
        if "part" not in {r["name"] for r in self._db.execute("PRAGMA table_info(submissions)")}:
            self._db.execute("ALTER TABLE submissions ADD COLUMN part TEXT")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for c in self._readers:
            try:
                c.close()
            except sqlite3.Error as exc:
                import logging

                logging.getLogger(__name__).debug("reader connection not closed: %s", exc)
        self._readers.clear()
        with contextlib.suppress(Exception):
            getattr(self._local, "db", None)
            self._local.db = None
        self._db.close()

    # ---------- transactions ----------

    def tx(self):
        store = self

        class _Tx:
            def __init__(self_inner):
                self_inner._entered = False
                self_inner._sp_name: str | None = None

            def __enter__(self_inner):
                store._lock.acquire()
                try:
                    if store._tx_depth == 0:
                        store._db.execute("BEGIN IMMEDIATE")
                    else:
                        sp = f"ot_tx_{store._tx_depth}"
                        store._db.execute(f"SAVEPOINT {sp}")
                        self_inner._sp_name = sp
                    store._tx_depth += 1
                    self_inner._entered = True
                    return store
                except BaseException:
                    store._lock.release()
                    raise

            def __exit__(self_inner, et, ev, tb):
                if not self_inner._entered:
                    return False
                try:
                    store._tx_depth -= 1
                    if self_inner._sp_name is not None:
                        sp = self_inner._sp_name
                        if et:
                            store._db.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                        store._db.execute(f"RELEASE SAVEPOINT {sp}")
                    else:
                        if et:
                            try:
                                store._db.execute("ROLLBACK")
                            except sqlite3.Error as exc:
                                log.debug("ROLLBACK skipped/failed: %s", exc)
                        else:
                            try:
                                store._db.execute("COMMIT")
                            except BaseException:
                                if store._db.in_transaction:
                                    try:
                                        store._db.execute("ROLLBACK")
                                    except sqlite3.Error as exc:
                                        log.debug("ROLLBACK after COMMIT error failed: %s", exc)
                                raise
                finally:
                    store._lock.release()
                return False

        return _Tx()

    def _reader(self) -> sqlite3.Connection:
        if self._closed:
            raise RuntimeError("Store is closed")
        c = getattr(self._local, "db", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA query_only=ON")
            self._local.db = c
            with self._lock:
                self._readers.append(c)
        return c

    def _q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        # this thread inside a transaction (or holding the lock) reads its own uncommitted writes
        if self.path != ":memory:" and not self._lock._is_owned():  # type: ignore[attr-defined]
            return self._reader().execute(sql, args).fetchall()
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    # ---------- drafts ----------

    def insert_draft(self, draft: Draft, root_id: str | None = None, revision: int = 1,
                     parent_id: str | None = None) -> None:
        t = now()
        with self._lock:
            self._db.execute(
                "INSERT INTO drafts (id, root_id, revision, parent_id, status, part_number, data,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (draft.id, root_id or draft.id, revision, parent_id, draft.status.value,
                 draft.part.part_number, draft.model_dump_json(), t, t))
            self._notify(draft)

    def _notify(self, draft: Draft) -> None:
        for fn in self.listeners:
            try:
                fn(draft)
            except Exception:  # noqa: BLE001 - a listener never fails the write
                import logging

                logging.getLogger(__name__).exception("draft listener failed for %s", draft.id)

    def save_draft(self, draft: Draft, *, allow_frozen: bool = False) -> None:
        """Overwrite a draft. Refused once the stored row is released (frozen)."""
        with self._lock:
            row = self._db.execute("SELECT status FROM drafts WHERE id=?", (draft.id,)).fetchone()
            if row is None:
                raise NotFound(draft.id)
            if row["status"] == DraftStatus.released.value and not allow_frozen:
                raise FrozenDraft(f"draft {draft.id} is released and frozen")
            self._db.execute("UPDATE drafts SET status=?, data=?, part_number=?, updated_at=? WHERE id=?",
                             (draft.status.value, draft.model_dump_json(), draft.part.part_number, now(), draft.id))
            self._notify(draft)

    def get_draft(self, draft_id: str) -> Draft:
        rows = self._q("SELECT data FROM drafts WHERE id=?", (draft_id,))
        if not rows:
            raise NotFound(draft_id)
        return Draft.model_validate_json(rows[0]["data"])

    def draft_meta(self, draft_id: str) -> dict:
        rows = self._q("SELECT id, root_id, revision, parent_id, status, created_at, updated_at"
                       " FROM drafts WHERE id=?", (draft_id,))
        if not rows:
            raise NotFound(draft_id)
        meta = dict(rows[0])
        later = self._q("SELECT id FROM drafts WHERE root_id=? AND revision>? ORDER BY revision",
                        (meta["root_id"], meta["revision"]))
        meta["superseded_by"] = [r["id"] for r in later]
        return meta

    def list_drafts(self, counts: Callable[[Draft], dict] | None = None) -> list[dict]:
        """Draft rows, newest first. ``counts(draft)`` adds per-draft fields (the API's work counts)."""
        rows = self._q("SELECT id, root_id, revision, status, part_number, data, created_at,"
                       " updated_at FROM drafts ORDER BY created_at DESC")
        out = []
        for r in rows:
            d = json.loads(r["data"])
            _p = d.get("part", {})
            out.append({"id": r["id"], "root_id": r["root_id"], "revision": r["revision"],
                        "status": r["status"], "part_number": r["part_number"],
                        "part_revision": _p.get("revision", ""),
                        "description": _p.get("description", ""),
                        "project": _p.get("project"), "customer": _p.get("customer"),
                        "make_buy": _p.get("make_buy", "make"),
                        "family": (d.get("routing") or {}).get("family"),
                        "created_at": r["created_at"], "updated_at": r["updated_at"]})
            if counts is not None:
                with contextlib.suppress(Exception):  # an old row that no longer validates keeps its basics
                    out[-1].update(counts(Draft.model_validate(d)))
        return out

    def new_revision(self, draft: Draft, actor: str) -> Draft:
        """Copy a frozen draft into a new, editable revision atomically."""
        last_err: sqlite3.IntegrityError | None = None
        for _attempt in range(3):
            try:
                with self.tx():
                    meta = self.draft_meta(draft.id)
                    top = self._db.execute(
                        "SELECT MAX(revision) AS r FROM drafts WHERE root_id=?",
                        (meta["root_id"],),
                    ).fetchone()["r"]
                    rev = int(top or 0) + 1
                    new_id = f"{meta['root_id']}-r{rev}"
                    while self._db.execute("SELECT 1 FROM drafts WHERE id=?", (new_id,)).fetchone():
                        rev += 1
                        new_id = f"{meta['root_id']}-r{rev}"
                    new = draft.model_copy(
                        update={
                            "id": new_id,
                            "status": DraftStatus.in_review,
                            "approved_by": None,
                            "approved_at": None,
                            "approval_sha256": None,
                            "edits": list(draft.edits),
                        },
                        deep=True,
                    )
                    self.insert_draft(new, root_id=meta["root_id"], revision=rev, parent_id=draft.id)
                    self.audit(new_id, actor, "new_revision", None, draft.id, new_id)
                    self.audit(draft.id, actor, "superseded", None, None, new_id)
                    return new
            except sqlite3.IntegrityError as exc:
                last_err = exc
                if self._tx_depth > 0:
                    raise RevisionConflict(f"revision conflict for {draft.id}: {exc}") from exc
        raise RevisionConflict(f"revision conflict for {draft.id}: {last_err}") from last_err

    # ---------- audit ----------

    def audit(self, draft_id: str, actor: str, action: str, field: str | None = None,
              old: Any = None, new: Any = None, at: str | None = None, reason: str | None = None,
              auth: dict | None = None) -> dict:
        """Append who (actor, and how they were identified), when, what and why."""
        rec = {"draft_id": draft_id, "at": at or now(), "actor": actor, "action": action,
               "field": field, "old": old, "new": new, "reason": reason,
               "auth": auth if auth is not None else ACTING_AUTH.get()}
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO audit (draft_id, at, actor, action, field, old, new, reason, auth)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (draft_id, rec["at"], actor, action, field, _j(old), _j(new), reason, _j(rec["auth"])))
            rec["seq"] = cur.lastrowid
        return rec

    def audit_trail(self, draft_id: str) -> list[dict]:
        rows = self._q("SELECT * FROM audit WHERE draft_id=? ORDER BY seq", (draft_id,))
        out = []
        for r in rows:
            d = dict(r)
            d["old"] = None if d["old"] is None else json.loads(d["old"])
            d["new"] = None if d["new"] is None else json.loads(d["new"])
            d["auth"] = None if d.get("auth") is None else json.loads(d["auth"])
            out.append(d)
        return out

    # ---------- approvals ----------

    def record_approval(
        self,
        draft_id: str,
        user: str,
        at: str,
        sha: str,
        accepted: list,
        *,
        actor: str | None = None,
        reason: str | None = None,
    ) -> None:
        with self._lock:
            prev = self._db.execute(
                "SELECT approved_by, approved_at, content_sha256 FROM approvals WHERE draft_id=?",
                (draft_id,),
            ).fetchone()
            old_val = (
                {
                    "approved_by": prev["approved_by"],
                    "approved_at": prev["approved_at"],
                    "content_sha256": prev["content_sha256"],
                }
                if prev is not None
                else None
            )
            self._db.execute(
                "INSERT OR REPLACE INTO approvals (draft_id, approved_by, approved_at, content_sha256,"
                " accepted) VALUES (?,?,?,?,?)",
                (draft_id, user, at, sha, json.dumps(accepted)),
            )
            self.audit(
                draft_id,
                actor or user,
                "approval_recorded",
                "content_sha256",
                old_val,
                {"approved_by": user, "approved_at": at, "content_sha256": sha},
                at=at,
                reason=reason,
            )

    def clear_approval(self, draft_id: str, *, actor: str = "system", reason: str | None = None) -> None:
        with self._lock:
            prev_appr = self._db.execute(
                "SELECT approved_by, approved_at, content_sha256 FROM approvals WHERE draft_id=?",
                (draft_id,),
            ).fetchone()
            prev_terms = self._db.execute(
                "SELECT files_sha256, without_drawing FROM approval_terms WHERE draft_id=?",
                (draft_id,),
            ).fetchone()
            self._db.execute("DELETE FROM approvals WHERE draft_id=?", (draft_id,))
            self._db.execute("DELETE FROM approval_terms WHERE draft_id=?", (draft_id,))
            if prev_appr is not None or prev_terms is not None:
                old_val = {
                    **(
                        {
                            "approved_by": prev_appr["approved_by"],
                            "approved_at": prev_appr["approved_at"],
                            "content_sha256": prev_appr["content_sha256"],
                        }
                        if prev_appr is not None
                        else {}
                    ),
                    **(
                        {
                            "files_sha256": prev_terms["files_sha256"],
                            "without_drawing": bool(prev_terms["without_drawing"]),
                        }
                        if prev_terms is not None
                        else {}
                    ),
                }
                self.audit(
                    draft_id,
                    actor,
                    "approval_cleared",
                    "content_sha256",
                    old_val,
                    None,
                    reason=reason,
                )

    def record_approval_terms(
        self,
        draft_id: str,
        files_sha256: str,
        without_drawing: bool,
        *,
        actor: str = "system",
        reason: str | None = None,
    ) -> None:
        with self._lock:
            prev = self._db.execute(
                "SELECT files_sha256, without_drawing FROM approval_terms WHERE draft_id=?",
                (draft_id,),
            ).fetchone()
            old_val = (
                {
                    "files_sha256": prev["files_sha256"],
                    "without_drawing": bool(prev["without_drawing"]),
                }
                if prev is not None
                else None
            )
            self._db.execute(
                "INSERT OR REPLACE INTO approval_terms (draft_id, files_sha256, without_drawing) VALUES (?,?,?)",
                (draft_id, files_sha256, int(bool(without_drawing))),
            )
            self.audit(
                draft_id,
                actor,
                "approval_terms_recorded",
                "without_drawing",
                old_val,
                {"files_sha256": files_sha256, "without_drawing": bool(without_drawing)},
                reason=reason,
            )

    def get_approval_terms(self, draft_id: str) -> dict | None:
        rows = self._q("SELECT files_sha256, without_drawing FROM approval_terms WHERE draft_id=?", (draft_id,))
        if not rows:
            return None
        return {"files_sha256": rows[0]["files_sha256"], "without_drawing": bool(rows[0]["without_drawing"])}

    def get_approval(self, draft_id: str) -> dict | None:
        rows = self._q("SELECT * FROM approvals WHERE draft_id=?", (draft_id,))
        if not rows:
            return None
        d = dict(rows[0])
        d["accepted"] = json.loads(d["accepted"])
        return d

    # ---------- submissions ----------

    def add_submission(self, sub_id: str, filename: str, part: dict | None = None) -> None:
        """``part``: what the upload was submitted as (part number, description, project, make/buy)."""
        t = now()
        with self._lock:
            self._db.execute("INSERT INTO submissions (id, state, filename, created_at, updated_at, part)"
                             " VALUES (?,?,?,?,?,?)", (sub_id, "pending", filename, t, t, _j(part)))

    def set_submission(self, sub_id: str, state: str, error: str | None = None) -> None:
        with self._lock:
            self._db.execute("UPDATE submissions SET state=?, error=?, updated_at=? WHERE id=?",
                             (state, error, now(), sub_id))

    @staticmethod
    def _sub_row(r: sqlite3.Row) -> dict:
        out = dict(r)
        raw = out.get("part")
        out["part"] = json.loads(raw) if raw else None
        return out

    def get_submission(self, sub_id: str) -> dict | None:
        rows = self._q("SELECT * FROM submissions WHERE id=?", (sub_id,))
        return self._sub_row(rows[0]) if rows else None

    def open_submissions(self) -> list[dict]:
        return [self._sub_row(r) for r in self._q(
            "SELECT * FROM submissions WHERE state != 'done' ORDER BY created_at DESC")]

    # ---------- jobs ----------

    def add_job(self, draft_id: str, backend: str, user: str, target: dict | None = None) -> str:
        job_id = "job_" + uuid.uuid4().hex[:12]
        t = now()
        with self._lock:
            self._db.execute("INSERT INTO jobs (id, draft_id, backend, state, requested_by,"
                             " created_at, updated_at, target) VALUES (?,?,?,?,?,?,?,?)",
                             (job_id, draft_id, backend, "queued", user, t, t, _j(target)))
        return job_id

    def set_job(self, job_id: str, state: str, result: dict | None = None,
                error: str | None = None) -> None:
        with self._lock:
            self._db.execute("UPDATE jobs SET state=?, result=?, error=?, updated_at=? WHERE id=?",
                             (state, _j(result), error, now(), job_id))

    def claim_job(self, job_id: str) -> dict | None:
        """Atomically claim a queued release job (queued -> running). Returns the job row or None."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE jobs SET state='running', updated_at=? WHERE id=? AND state='queued'",
                (now(), job_id),
            )
            if cur.rowcount != 1:
                row = self._db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row is None:
                    raise NotFound(job_id)
                return None
            return self._job_row(self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def get_job(self, job_id: str) -> dict:
        rows = self._q("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not rows:
            raise NotFound(job_id)
        return self._job_row(rows[0])

    @staticmethod
    def _job_row(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["result"] = None if d["result"] is None else json.loads(d["result"])
        d["target"] = None if d.get("target") is None else json.loads(d["target"])
        return d

    def released_part_numbers(self, part_numbers: list[str]) -> set[str]:
        """Which of these part numbers have a released draft (any revision)."""
        pns = sorted({p for p in part_numbers if p})
        if not pns:
            return set()
        rows = self._q(f"SELECT DISTINCT part_number FROM drafts WHERE status='released' AND part_number IN "
                       f"({','.join('?' * len(pns))})", tuple(pns))
        return {r["part_number"] for r in rows}

    def last_release(self, draft_id: str) -> dict | None:
        """The latest release job of this draft that finished (done), with its result."""
        rows = self._q("SELECT * FROM jobs WHERE draft_id=? AND state='done' ORDER BY updated_at DESC LIMIT 1",
                       (draft_id,))
        return self._job_row(rows[0]) if rows else None

    def list_jobs(self) -> list[dict]:
        """Every release job, newest first."""
        return [self._job_row(r) for r in self._q("SELECT * FROM jobs ORDER BY created_at DESC, id")]

    def audit_rows(self, actions: tuple[str, ...]) -> list[dict]:
        """Audit rows with one of ``actions``, across all drafts, oldest first."""
        if not actions:
            return []
        marks = ",".join("?" * len(actions))
        rows = self._q(f"SELECT * FROM audit WHERE action IN ({marks}) ORDER BY seq", actions)
        out = []
        for r in rows:
            d = dict(r)
            for k in ("old", "new", "auth"):
                d[k] = None if d.get(k) is None else json.loads(d[k])
            out.append(d)
        return out

    def actors(self) -> list[dict]:
        """Every name in the audit trail: when it last acted and how it was identified then."""
        rows = self._q(
            "SELECT a.actor, a.at AS last_at, a.auth, cnt.n"
            " FROM audit a"
            " JOIN (SELECT actor, MAX(at) AS max_at, COUNT(*) AS n FROM audit"
            "       WHERE actor != 'system' GROUP BY actor) cnt"
            "   ON a.actor = cnt.actor AND a.at = cnt.max_at"
            " ORDER BY cnt.n DESC, a.at DESC"
        )
        return [{"user": r["actor"], "last_at": r["last_at"], "actions": r["n"],
                 "auth": None if r["auth"] is None else json.loads(r["auth"])} for r in rows]

    def fail_stale(self, submissions: bool = True) -> None:
        """On startup: work that was in flight when the process died cannot finish. With the job
        runner, uploads are resumed from its queue instead (``submissions=False``)."""
        with self._lock:
            self._db.execute("UPDATE jobs SET state='failed', error='server restarted during release',"
                             " updated_at=? WHERE state IN ('queued','running')", (now(),))
            if not submissions:
                return
            self._db.execute("UPDATE submissions SET state='failed', error='server restarted while"
                             " drafting', updated_at=? WHERE state IN ('pending','running')", (now(),))
