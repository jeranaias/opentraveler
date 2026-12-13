"""Storage and state changes for assemblies, used by the API (and by scripts).

Assembly drafts live in the same SQLite file as the part drafts (table ``assemblies``) and
share its append-only audit trail, keyed by the assembly id. Files (meshes as GLB, the
inputs, the drawings and documents) live in ``<data>/assemblies/<id>/``.

Rules: every MBOM and routing edit is audited with who, when and why; an edit to an
approved assembly voids the approval; approval needs a person, no open question and no
failing critical or major check; release needs a valid approval; an agent may propose an
answer, only a person answers.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import re
import shutil
import threading
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from mfgr.api.store import ACTING_AUTH
from mfgr.model import ShopConfig, approver_problem

from . import bom_io, checks as checks_mod, draft as draft_mod, mbom as mbom_mod
from . import mesh as mesh_mod
from . import support as support_mod
from .model import (AsmItem, AsmOp, AssemblyDraft, Bom, Consume, Decision, GateWaiver, InspectionPoint, OpSignoff,
                    SerialUnit, approval_hash)

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS assemblies (
    id TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    status TEXT NOT NULL,
    data TEXT NOT NULL,
    seeds TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT OR IGNORE INTO kv (key, value) VALUES ('version', 0);
"""

#: work in a worker process is given this long before the request fails
POOL_TIMEOUT_S = 900.0
CACHE_SCHEMA_VERSION = 2
MAX_SERIALS_PER_CALL = 1000
_SERIAL_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")


#: minimum substantive rationale length for gate waivers
WAIVER_MIN_CHARS = 20
#: placeholder words that do not constitute an engineering waiver rationale
_WAIVER_PLACEHOLDERS = frozenset({
    "ok", "okay", "waive", "waived", "waiver", "approve", "approved", "pass", "passed",
    "skip", "skipped", "ignore", "ignored", "none", "na", "tbd", "todo", "test", "testing",
    "temp", "yes", "fine", "good", "done", "fixed", "later", "confirm", "confirmed",
})
_DRAFT_STATUS_RANK = {"released": 0, "approved": 1, "in_review": 2, "drafted": 3}


def _reason_digest(reason: str) -> str:
    norm = " ".join(re.findall(r"[a-z0-9]+", (reason or "").lower()))
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _validate_waiver_reason(reason: str) -> str:
    why = (reason or "").strip()
    if len(why) < WAIVER_MIN_CHARS:
        raise AsmInvalid(
            f"a gate waiver requires a substantive rationale of at least {WAIVER_MIN_CHARS} characters"
        )
    words = re.findall(r"[a-z]{2,}", why.lower())
    substantive = [w for w in words if w not in _WAIVER_PLACEHOLDERS]
    distinct = {w for w in substantive if len(w) >= 3}
    if len(distinct) < 3:
        raise AsmInvalid(
            "waiver rationale must state the engineering/quality justification (placeholder text is not accepted)"
        )
    if len(substantive) >= 4 and Counter(substantive).most_common(1)[0][1] > len(substantive) // 2:
        raise AsmInvalid(
            "waiver rationale must not consist primarily of repeated words"
        )
    return why


def _normalize_waypoints(waypoints: list) -> list[list[float]]:
    try:
        pts = [[float(x) for x in p] for p in waypoints]
        if not pts or any(len(p) != 3 for p in pts):
            raise ValueError("each waypoint must be [x, y, z]")
    except (TypeError, ValueError):
        raise AsmInvalid(
            "a path is a non-empty list of [x, y, z] offsets (mm, world frame) from the final position, staging first"
        ) from None
    if any(abs(x) > 1e-9 for x in pts[-1]):
        pts.append([0.0, 0.0, 0.0])
    return [[round(x, 3) for x in p] for p in pts]


class AsmNotFound(KeyError):
    pass


class AsmConflict(Exception):
    def __init__(self, message: str, detail=None):
        super().__init__(message)
        self.detail = detail if detail is not None else message


class AsmInvalid(ValueError):
    pass


def now() -> str:
    return draft_mod.now()


def release_order(bom, release_after: list[str] | None) -> list[str]:
    """The part numbers released before this assembly: as given, with ``fixtures`` standing for every
    fixture item in the BOM (the tools its routing uses)."""
    out: list[str] = []
    for pn in release_after or []:
        pn = str(pn).strip()
        names = sorted(p for p, it in bom.items.items() if it.kind == "fixture") if pn.lower() == "fixtures" else [pn]
        out += [n for n in names if n and n not in out]
    return out


def _normalize_bom_floats(bom: Bom) -> None:
    """Coerce numeric transform/dimension entries to ``float`` so hashes match JSON round-trips."""
    for it in bom.items.values():
        if it.placement is not None:
            it.placement = [float(x) for x in it.placement]
        if it.box_mm is not None:
            it.box_mm = (float(it.box_mm[0]), float(it.box_mm[1]), float(it.box_mm[2]))
    for ln in bom.lines:
        if ln.placement is not None:
            ln.placement = [float(x) for x in ln.placement]


_NON_PERSON_ACTORS = frozenset({"system", "auto", "bot", "agent", "anonymous"})
_ASM_LOCKS_GUARD = threading.Lock()
_ASM_LOCKS: dict[tuple[object, str], threading.RLock] = {}


def _person_problem(who: str | None) -> str | None:
    raw = (who or "").strip()
    bad = approver_problem(raw)
    low = raw.lower()
    if not bad and (low in _NON_PERSON_ACTORS or low.startswith(("agent:", "bot:", "system:"))):
        bad = f"{who!r} is not a named person"
    return bad


def _require_named_person(who: str | None, *, verb: str) -> str:
    bad = _person_problem(who)
    if bad:
        raise AsmConflict(f"{verb} refused: {bad}")
    return (who or "").strip()


def _resolved_actor_role(client_role: str | None) -> str:
    auth = ACTING_AUTH.get()
    auth_role = str((auth or {}).get("role") or "").strip() if isinstance(auth, dict) else ""
    req_role = (client_role or "").strip()
    if auth_role:
        if req_role and req_role.lower() != auth_role.lower():
            raise AsmConflict(f"waiver refused: requested role {req_role!r} does not match authenticated role {auth_role!r}")
        return auth_role[:80]
    return re.sub(r"[\r\n\t]+", " ", req_role)[:80]


def _validate_serial_label(label: str) -> str:
    clean = str(label or "").strip()
    if not _SERIAL_RE.fullmatch(clean):
        raise AsmInvalid(f"serial_label {label!r} must match [A-Za-z0-9._-]{{1,40}}")
    return clean


def _csv_cell(val: object) -> str:
    if val is None:
        return ""
    s = str(val).replace("\r", " ").replace("\n", " ")
    if s and s[0] in ("=", "+", "-", "@", "\t"):
        return "'" + s
    return s


def _next_updated_at(prev_ts: str | None) -> str:
    cur = now()
    if prev_ts and cur <= prev_ts:
        try:
            dt = datetime.fromisoformat(prev_ts) + timedelta(microseconds=1)
            return dt.isoformat(timespec="microseconds")
        except ValueError:
            return prev_ts + "1"
    return cur


def _ref_split(ref: str, min_parts: int, maxsplit: int = -1) -> list[str]:
    parts = (ref or "").split(":", maxsplit)
    if len(parts) < min_parts or any(not p for p in parts[:min_parts]):
        raise AsmInvalid(f"malformed question ref {ref!r}")
    return parts


def _ref_int(ref: str, idx: int) -> int:
    parts = (ref or "").split(":")
    if idx >= len(parts) or not parts[idx]:
        raise AsmInvalid(f"malformed question ref {ref!r}")
    try:
        return int(parts[idx])
    except ValueError:
        raise AsmInvalid(f"malformed question ref {ref!r}") from None


def _remap_op_ref(ref: str, seq_map: dict[int, int]) -> str:
    parts = ref.split(":", 2)
    if len(parts) >= 2 and parts[0] == "op" and parts[1].isdigit():
        old = int(parts[1])
        if old in seq_map:
            parts[1] = str(seq_map[old])
            return ":".join(parts)
    return ref


def _remap_qid(qid: str, seq_map: dict[int, int]) -> str:
    code, sep, ref = qid.partition(":")
    if not sep:
        return qid
    return f"{code}:{_remap_op_ref(ref, seq_map)}"


def _remap_suggestion_id(sid: str, seq_map: dict[int, int]) -> str:
    parts = sid.split(":", 3)
    if len(parts) >= 3 and parts[0] == "sug" and parts[1] != "seq" and parts[2].isdigit():
        old = int(parts[2])
        if old in seq_map:
            parts[2] = str(seq_map[old])
            return ":".join(parts)
    return sid


def _remap_op_refs(d: AssemblyDraft, seq_map: dict[int, int]) -> None:
    """Rewrite question ids/refs, decision keys, suggestions, waivers, and access checks via ``seq_map``."""
    d.decisions = {_remap_qid(k, seq_map): v for k, v in d.decisions.items()}
    d.proposals = {_remap_qid(k, seq_map): v for k, v in d.proposals.items()}
    d.questions = [
        q.model_copy(update={"id": _remap_qid(q.id, seq_map), "ref": _remap_op_ref(q.ref, seq_map)})
        for q in d.questions
    ]
    for sug in d.suggestions:
        if sug.op is not None and sug.op in seq_map:
            sug.op = seq_map[sug.op]
        sug.id = _remap_suggestion_id(sug.id, seq_map)
        if isinstance(sug.value, dict):
            if isinstance(sug.value.get("op"), int) and sug.value["op"] in seq_map:
                sug.value["op"] = seq_map[sug.value["op"]]
            if isinstance(sug.value.get("ops"), list):
                sug.value["ops"] = [seq_map.get(x, x) if isinstance(x, int) else x for x in sug.value["ops"]]
    for w in d.waivers:
        if w.op is not None and w.op in seq_map:
            w.op = seq_map[w.op]
        if w.op_seq is not None and w.op_seq in seq_map:
            w.op_seq = seq_map[w.op_seq]
        if w.ref:
            w.ref = _remap_op_ref(w.ref, seq_map)
    for acc in d.access_checks:
        if acc.op in seq_map:
            acc.op = seq_map[acc.op]


@dataclass
class AssemblyService:
    store: object  # mfgr.api.store.Store
    data_dir: Path
    shop_fn: object = None  # () -> ShopConfig | None
    #: () -> the API's job runner (mfgr.api.runner.JobRunner) or None: heavy work (meshes,
    #: documents) then runs in its worker processes instead of this one
    runner_fn: object = None
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _bounds: dict = field(default_factory=dict)
    _blobs: dict = field(default_factory=dict)
    _tls: threading.local = field(default_factory=threading.local)

    def _store_lock_key(self) -> object:
        sp = getattr(self.store, "path", None)
        if not sp or sp == ":memory:":
            return (":memory:", id(self.store))
        try:
            return str(Path(sp).resolve())
        except OSError:
            return str(sp)

    def _lock_for(self, asm_id: str) -> threading.RLock:
        key = (self._store_lock_key(), asm_id)
        with _ASM_LOCKS_GUARD:
            lk = _ASM_LOCKS.get(key)
            if lk is None:
                lk = threading.RLock()
                _ASM_LOCKS[key] = lk
            return lk

    @contextlib.contextmanager
    def _asm_lock(self, asm_id: str):
        lk = self._lock_for(asm_id)
        depths = getattr(self._tls, "depths", None)
        if depths is None:
            depths = {}
            self._tls.depths = depths
        exp = getattr(self._tls, "expected_at", None)
        if exp is None:
            exp = {}
            self._tls.expected_at = exp
        lk.acquire()
        depths[asm_id] = depths.get(asm_id, 0) + 1
        try:
            yield
        finally:
            rem = depths.get(asm_id, 1) - 1
            if rem <= 0:
                depths.pop(asm_id, None)
                exp.pop(asm_id, None)
            else:
                depths[asm_id] = rem
            lk.release()

    def __post_init__(self):
        self.data_dir = Path(self.data_dir)
        asm_root = self.data_dir / "assemblies"
        if asm_root.is_dir():
            for stale_in in asm_root.glob("*/meshes/_in"):
                if stale_in.is_dir():
                    shutil.rmtree(stale_in, ignore_errors=True)
        # a release cut off by a restart did not finish: back to approved/in_review, and fail orphaned running jobs
        # inside one locked transaction so concurrent startups never double-recover or double-audit.
        from .model import approval_problems

        recovered: list[tuple[str, str]] = []
        with self.store._lock:
            db = self.store._db
            db.executescript(SCHEMA)
            own_tx = not db.in_transaction
            if own_tx:
                db.execute("BEGIN IMMEDIATE")
            try:
                rows = db.execute("SELECT id, data, updated_at FROM assemblies WHERE status='releasing'").fetchall()
                for r in rows:
                    aid = r["id"]
                    loaded_at = r["updated_at"]
                    d = AssemblyDraft.model_validate_json(r["data"])
                    if d.status != "releasing":
                        continue
                    new_status = "approved" if not approval_problems(d) else "in_review"
                    d.status = new_status
                    ts = _next_updated_at(loaded_at)
                    cur = db.execute(
                        "UPDATE assemblies SET status=?, data=?, updated_at=? WHERE id=? AND status='releasing' AND updated_at=?",
                        (new_status, d.model_dump_json(), ts, aid, loaded_at),
                    )
                    if cur.rowcount != 1:
                        continue
                    db.execute(
                        "UPDATE jobs SET state='failed', error=?, updated_at=? WHERE draft_id=? AND state='running'",
                        ("the server restarted during the release", ts, aid),
                    )
                    db.execute("UPDATE kv SET value = value + 1 WHERE key='version'")
                    recovered.append((aid, new_status))
                if own_tx:
                    db.execute("COMMIT")
            except BaseException:
                if own_tx and db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        for aid, new_status in recovered:
            self.audit(aid, "system", "release_failed", "status", "releasing", new_status,
                       "the server restarted during the release; release it again")

    # ------------------------------------------------------------ worker processes

    def work(self, name: str, args: dict, label: str) -> dict:
        """Run ``mfgr.assembly.tasks.<name>`` in the job runner's pool (interactive lane, the
        request waits), or here when there is no runner. A worker crash or timeout is an
        AsmInvalid for this request; the server carries on."""
        runner = self.runner_fn() if self.runner_fn else None
        if runner is None:
            from . import tasks

            return getattr(tasks, name)(args, lambda s: None)
        from mfgr.jobs.pool import Task, TaskFailed

        fut = runner.pool.submit(Task(f"mfgr.assembly.tasks:{name}", args, timeout_s=POOL_TIMEOUT_S,
                                      interactive=True, label=label))
        try:
            return fut.result()
        except TaskFailed as e:
            raise AsmInvalid(f"{label}: {e}") from None

    @property
    def assets_dir(self) -> Path:
        return self.data_dir / "assets"

    def blob_urls(self, d: AssemblyDraft) -> dict[str, str]:
        """{part number: "/blobs/<sha256>.glb"}: each item mesh as an immutable,
        content-addressed asset (served by the API's /blobs route, cached for good)."""
        from mfgr.assets import publish

        out: dict[str, str] = {}
        base = self.dir(d.id) / "meshes"
        for pn, it in d.mbom.items.items():
            if not it.mesh:
                continue
            p = base / Path(it.mesh).name
            try:
                st = p.stat()
            except OSError:
                continue
            key = (str(p), st.st_mtime_ns, st.st_size)
            name = self._blobs.get(key)
            if name is None:
                with self._lock:  # publish's temp name is per process: one publisher at a time
                    name = self._blobs.get(key) or publish(p, self.assets_dir)
                    self._blobs[key] = name
            out[pn] = f"/blobs/{name}"
        return out

    # ------------------------------------------------------------ storage

    def shop(self) -> ShopConfig | None:
        try:
            return self.shop_fn() if self.shop_fn else None
        except Exception:  # noqa: BLE001 - a missing shop file drafts without work centres
            return None

    def dir(self, asm_id: str) -> Path:
        if not re.fullmatch(r"asm_[0-9a-f]{6,32}", asm_id):
            raise AsmNotFound(asm_id)
        p = self.data_dir / "assemblies" / asm_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _row(self, asm_id: str):
        rows = self.store._q("SELECT data, seeds, updated_at FROM assemblies WHERE id=?", (asm_id,))
        if not rows:
            raise AsmNotFound(asm_id)
        return rows[0]

    def get(self, asm_id: str) -> AssemblyDraft:
        return AssemblyDraft.model_validate_json(self._row(asm_id)["data"])

    def _get_versioned(self, asm_id: str) -> tuple[AssemblyDraft, str]:
        row = self._row(asm_id)
        updated_at = row["updated_at"]
        exp = getattr(self._tls, "expected_at", None)
        depths = getattr(self._tls, "depths", None)
        if exp is not None and depths and asm_id in depths:
            exp[asm_id] = updated_at
        return AssemblyDraft.model_validate_json(row["data"]), updated_at

    def seeds(self, asm_id: str) -> list[dict]:
        return json.loads(self._row(asm_id)["seeds"])

    def _save(
        self,
        d: AssemblyDraft,
        seeds: list[dict] | None = None,
        insert: bool = False,
        expected_updated_at: str | None = None,
    ) -> None:
        exp_map = getattr(self._tls, "expected_at", None)
        depths = getattr(self._tls, "depths", None)
        if expected_updated_at is None and not insert and exp_map is not None and d.id in exp_map:
            expected_updated_at = exp_map[d.id]
        with self.store._lock:
            db = self.store._db
            own_tx = not db.in_transaction
            if own_tx:
                db.execute("BEGIN IMMEDIATE")
            try:
                if insert:
                    ts = now()
                    db.execute(
                        "INSERT INTO assemblies (id, root, status, data, seeds, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (d.id, d.root, d.status, d.model_dump_json(), json.dumps(seeds or []), ts, ts),
                    )
                else:
                    cur_row = db.execute("SELECT updated_at FROM assemblies WHERE id=?", (d.id,)).fetchone()
                    if cur_row is None:
                        raise AsmNotFound(d.id)
                    cur_ts = cur_row["updated_at"]
                    if expected_updated_at is not None and cur_ts != expected_updated_at:
                        raise AsmConflict(
                            f"{d.id} was modified concurrently (expected {expected_updated_at}, got {cur_ts}); retry"
                        )
                    ts = _next_updated_at(cur_ts)
                    if seeds is None:
                        cur = db.execute(
                            "UPDATE assemblies SET status=?, data=?, updated_at=? WHERE id=? AND updated_at=?",
                            (d.status, d.model_dump_json(), ts, d.id, cur_ts),
                        )
                    else:
                        cur = db.execute(
                            "UPDATE assemblies SET status=?, data=?, seeds=?, updated_at=? WHERE id=? AND updated_at=?",
                            (d.status, d.model_dump_json(), json.dumps(seeds), ts, d.id, cur_ts),
                        )
                    if cur.rowcount != 1:
                        raise AsmConflict(f"{d.id} was modified concurrently; retry")
                # the store version /queue reports: open pages refetch when it moves
                db.execute("UPDATE kv SET value = value + 1 WHERE key='version'")
                if own_tx:
                    db.execute("COMMIT")
            except BaseException:
                if own_tx and db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        if exp_map is not None and depths and d.id in depths:
            exp_map[d.id] = ts

    def list(
        self,
        *,
        project: str | None = None,
        q: str | None = None,
        status: str | None = None,
        sort: str = "updated",
    ) -> list[dict]:
        proj_filter = (project or "").strip()
        status_filter = (status or "").strip().lower()
        words = (q or "").strip().lower().split()
        clauses: list[str] = []
        params: list[object] = []
        if status_filter and status_filter != "all":
            if status_filter == "review":
                clauses.append("status IN ('drafted', 'in_review')")
            elif status_filter == "approved":
                clauses.append("status IN ('approved', 'releasing')")
            else:
                clauses.append("status = ?")
                params.append(status_filter)
        if proj_filter:
            clauses.append("trim(COALESCE(json_extract(data, '$.project'), '')) = ?")
            params.append(proj_filter)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT id, root, status, data, updated_at FROM assemblies{where_sql} ORDER BY created_at DESC"
        out = []
        for r in self.store._q(sql, tuple(params)):
            payload = json.loads(r["data"])
            mbom_d = payload.get("mbom") or {}
            items_d = mbom_d.get("items") or {}
            lines_l = mbom_d.get("lines") or []
            root_pn = str(payload.get("root") or r["root"] or "")
            root_item = items_d.get(root_pn) or {}
            desc = str(root_item.get("description") or "")
            if words:
                haystack = " ".join(
                    [
                        str(r["id"]),
                        root_pn,
                        str(payload.get("revision") or ""),
                        desc,
                        str(payload.get("project") or ""),
                        *(f"{pn} {it.get('description') or ''}" for pn, it in items_d.items()),
                    ]
                ).lower()
                if not all(w in haystack for w in words):
                    continue
            raw_checks = payload.get("checks") or []
            chk_total = len(raw_checks)
            chk_passed = sum(1 for c in raw_checks if c.get("ok"))
            chk_waived = sum(1 for c in raw_checks if not c.get("ok") and c.get("waived"))
            blocking = sum(
                1
                for c in raw_checks
                if not c.get("ok")
                and c.get("mode", "block") != "warn"
                and not c.get("waived")
                and c.get("severity") in ("critical", "major")
            )
            open_q = sum(1 for qq in (payload.get("questions") or []) if qq.get("status") != "answered")
            out.append({
                "id": r["id"],
                "root": root_pn,
                "revision": payload.get("revision"),
                "description": desc,
                "project": payload.get("project"),
                "status": r["status"],
                "open_questions": open_q,
                "checks_failed": blocking,
                "checks_total": chk_total,
                "checks_passed": chk_passed,
                "checks_waived": chk_waived,
                "checks": [
                    {
                        "id": c.get("id"),
                        "name": c.get("name"),
                        "ok": bool(c.get("ok")),
                        "waived": bool(c.get("waived")),
                        "severity": c.get("severity"),
                        "findings": len(c.get("findings") or ()),
                    }
                    for c in raw_checks
                ],
                "ops": len(payload.get("operations") or []),
                "parts": len(lines_l),
                "serials": len(payload.get("serials") or []),
                "updated_at": r["updated_at"],
                "sequence_source": payload.get("sequence_source"),
            })
        if sort == "project":
            out.sort(key=lambda x: ((x.get("project") or "").lower(), (x.get("root") or "").lower(), x["id"]))
        elif sort == "root":
            out.sort(key=lambda x: ((x.get("root") or "").lower(), x["id"]))
        elif sort == "checks":
            out.sort(key=lambda x: (-int(x["checks_failed"]), -int(x["open_questions"]), (x.get("root") or "").lower()))
        elif sort == "ops":
            out.sort(key=lambda x: (-int(x["ops"]), (x.get("root") or "").lower()))
        else:
            out.sort(key=lambda x: (x.get("updated_at") or "", x["id"]), reverse=True)
        return out

    def audit(self, asm_id: str, who: str, action: str, field_: str | None = None, old=None, new=None,
              reason: str | None = None) -> None:
        self.store.audit(asm_id, who, action, field_, old, new, reason=reason)

    def history(self, asm_id: str) -> list[dict]:
        self.get(asm_id)
        return self.store.audit_trail(asm_id)

    # ------------------------------------------------------------ geometry

    def bounds(self, d: AssemblyDraft) -> dict:
        key = d.id
        cached = self._bounds.get(key)
        names = tuple(sorted((pn, it.mesh or "") for pn, it in d.mbom.items.items()))
        if cached and cached[0] == names:
            return cached[1]
        out = {}
        base = self.dir(d.id) / "meshes"
        for pn, it in d.mbom.items.items():
            if it.mesh and (base / it.mesh).is_file():
                m = mesh_mod.read_glb(base / it.mesh)
                if len(m.v):
                    out[pn] = m.bounds
        self._bounds[key] = (names, out)
        return out

    def _cache_input_sha(self, d: AssemblyDraft, kind: str, key: str) -> str:
        h = hashlib.sha256()
        h.update(f"v{CACHE_SCHEMA_VERSION}:{kind}:{key}:".encode("utf-8"))
        meshes_dir = self.dir(d.id) / "meshes"
        for pn, it in sorted(d.mbom.items.items()):
            if it.mesh:
                mp = meshes_dir / Path(it.mesh).name
                if mp.is_file():
                    h.update(f"{pn}:{mp.name}:".encode("utf-8"))
                    h.update(mp.read_bytes())
                else:
                    h.update(f"{pn}:{mp.name}:MISSING".encode("utf-8"))
        return h.hexdigest()

    @staticmethod
    def _write_cache_json(path: Path, model_obj: object, cache_sha: str) -> None:
        payload = {
            "_cache_version": CACHE_SCHEMA_VERSION,
            "_cache_sha256": cache_sha,
            **model_obj.model_dump(mode="json"),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    @staticmethod
    def _read_cache_json(path: Path, model_cls, cache_sha: str):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return None
            if raw.get("_cache_version") != CACHE_SCHEMA_VERSION or raw.get("_cache_sha256") != cache_sha:
                return None
            return model_cls.model_validate(raw)
        except (OSError, ValueError, TypeError) as e:
            log.info("cache %s invalid (%s); recomputing", path.name, e)
            return None

    def contacts(self, d: AssemblyDraft):
        """What touches what (mfgr.assembly.support), from the meshes and placements: kept on
        the draft, cached on disk by its key, computed in a worker process when they change."""
        from .model import Contacts

        _normalize_bom_floats(d.mbom)
        key = support_mod.contacts_key(d)
        sha = self._cache_input_sha(d, "contacts", key)
        p = self.dir(d.id) / f"contacts_{key}.json"
        if d.contacts is not None and d.contacts.key == key:
            if not p.is_file() and any(it.mesh or (it.kind == "fixture" and it.box_mm) for it in d.mbom.items.values()):
                self._write_cache_json(p, d.contacts, sha)
            return d.contacts
        if p.is_file():
            hit = self._read_cache_json(p, Contacts, sha)
            if hit is not None:
                return hit
            log.info("contacts cache %s stale/unversioned; recomputing", p.name)
        if not any(it.mesh or (it.kind == "fixture" and it.box_mm) for it in d.mbom.items.values()):
            return None
        res = self.work("contacts", {"draft": d.model_dump_json(exclude={"contacts"}),
                                     "meshes_dir": str(self.dir(d.id) / "meshes"), "dest": str(p)},
                        f"finding what touches what in {d.root}")
        c = Contacts.model_validate_json(Path(res["path"]).read_text(encoding="utf-8"))
        self._write_cache_json(p, c, sha)
        return c

    def collisions(self, d: AssemblyDraft):
        """Interference and insertion paths (mfgr.assembly.collide), from the meshes, the order
        and the paths: kept on the draft, cached on disk by its key, computed in a worker."""
        from . import collide
        from .model import Collisions

        _normalize_bom_floats(d.mbom)
        ck = support_mod.contacts_key(d)
        key = collide.collisions_key(d, ck)
        if d.collisions is not None and d.collisions.key == key:
            return d.collisions
        sha = self._cache_input_sha(d, "collisions", key)
        p = self.dir(d.id) / f"collisions_{key}.json"
        if p.is_file():
            hit = self._read_cache_json(p, Collisions, sha)
            if hit is not None:
                return hit
            log.info("collisions cache %s stale/unversioned; recomputing", p.name)
        if not any(it.mesh for it in d.mbom.items.values()):
            return None
        if not (self.dir(d.id) / f"contacts_{ck}.json").is_file():
            d.contacts = self.contacts(d)
        res = self.work("collisions", {"draft": d.model_dump_json(exclude={"contacts", "collisions", "feasibility"}),
                                       "meshes_dir": str(self.dir(d.id) / "meshes"), "dest": str(p),
                                       "contacts_key": ck},
                        f"checking interference and insertion paths in {d.root}")
        c = Collisions.model_validate_json(Path(res["path"]).read_text(encoding="utf-8"))
        self._write_cache_json(p, c, sha)
        return c

    def feasibility(self, d: AssemblyDraft):
        """Assembly feasibility and topological threading (mfgr.assembly.feasibility), cached on disk."""
        from . import feasibility as feas_mod
        from .model import FeasibilityReport

        _normalize_bom_floats(d.mbom)
        ck = support_mod.contacts_key(d)
        key = feas_mod.feasibility_key(d, ck)
        if d.feasibility is not None and d.feasibility.key == key:
            return d.feasibility
        sha = self._cache_input_sha(d, "feasibility", key)
        p = self.dir(d.id) / f"feasibility_{key}.json"
        if p.is_file():
            hit = self._read_cache_json(p, FeasibilityReport, sha)
            if hit is not None:
                return hit
            log.info("feasibility cache %s stale/unversioned; recomputing", p.name)
        if not any(it.mesh for it in d.mbom.items.values()):
            return None
        if not (self.dir(d.id) / f"contacts_{ck}.json").is_file():
            d.contacts = self.contacts(d)
        res = self.work("feasibility", {"draft": d.model_dump_json(exclude={"contacts", "feasibility"}),
                                        "meshes_dir": str(self.dir(d.id) / "meshes"), "dest": str(p),
                                        "contacts_key": ck},
                        f"checking assembly feasibility and threading in {d.root}")
        rep = FeasibilityReport.model_validate_json(Path(res["path"]).read_text(encoding="utf-8"))
        self._write_cache_json(p, rep, sha)
        return rep

    def _load_meshes(self, d: AssemblyDraft) -> dict:
        from . import tasks

        return tasks.load_meshes(d, self.dir(d.id) / "meshes")

    def _auto_link_drafts(self, bom: Bom) -> int:
        """Auto-link ``item.draft_id`` by matching ``(part_number, revision)`` against existing
        part drafts in the shop store (preferring released > approved > newest)."""
        try:
            rows = self.store._q(
                "SELECT id, part_number, status, data, updated_at FROM drafts ORDER BY updated_at DESC"
            )
        except Exception as e:  # noqa: BLE001 - stores without a drafts table still work
            log.debug("drafts table unavailable for auto-linking: %s", e)
            return 0
        best: dict[tuple[str, str], tuple[int, str]] = {}
        for r in rows:
            pn = str(r["part_number"] or "").strip().lower()
            if not pn:
                continue
            rev = "a"
            try:
                payload = json.loads(r["data"])
                rev = str((payload.get("part") or {}).get("revision") or "A").strip().lower()
            except (ValueError, TypeError) as e:
                log.debug("could not read part revision for draft %s: %s", r["id"], e)
            rank = _DRAFT_STATUS_RANK.get(str(r["status"] or "").lower(), 9)
            key = (pn, rev)
            if key not in best or rank < best[key][0]:
                best[key] = (rank, str(r["id"]))
        linked = 0
        for pn, it in list(bom.items.items()):
            if it.kind in ("assembly", "fixture") or it.draft_id:
                continue
            key = (pn.strip().lower(), (it.revision or "A").strip().lower())
            hit = best.get(key)
            if hit is not None:
                bom.items[pn] = it.model_copy(update={"draft_id": hit[1]})
                linked += 1
        return linked

    def _unapproved_child_make_drafts(self, d: AssemblyDraft) -> list[dict]:
        """Return linked child ``make`` part drafts whose status is not approved/released."""
        out: list[dict] = []
        for pn, it in sorted(d.mbom.items.items()):
            if it.kind in ("assembly", "fixture", "consumable") or it.make_buy != "make":
                continue
            if not it.draft_id or d.mbom.units(pn) <= 0:
                continue
            rows = self.store._q("SELECT id, status FROM drafts WHERE id=?", (it.draft_id,))
            if not rows:
                continue
            st = str(rows[0]["status"] or "")
            if st not in ("approved", "released"):
                out.append({
                    "part_number": pn,
                    "revision": it.revision,
                    "draft_id": it.draft_id,
                    "status": st,
                })
        return out

    def _refresh(self, d: AssemblyDraft, seeds: list[dict] | None) -> None:
        from . import propose as propose_mod

        self._auto_link_drafts(d.mbom)
        d.contacts = self.contacts(d)
        d.collisions = self.collisions(d)
        d.feasibility = self.feasibility(d)
        shop = self.shop()
        if any(it.mesh for it in d.mbom.items.values()):
            d.access_checks = propose_mod.check_access(d, self._load_meshes(d), shop)
        else:
            d.access_checks = []
        draft_mod.refresh(d, shop, self.bounds(d), seeds)

    def mesh_path(self, asm_id: str, pn: str) -> Path | None:
        d = self.get(asm_id)
        it = d.mbom.items.get(pn)
        if it is None or not it.mesh:
            return None
        p = self.dir(asm_id) / "meshes" / Path(it.mesh).name
        return p if p.is_file() else None

    def _store_meshes(self, asm_id: str, bom: Bom, files: dict[str, bytes]) -> list[str]:
        """Meshes matched to items by the BOM's mesh column, or by file stem == part number /
        description. Stored as GLB (decimated for the viewer). Returns notes."""
        base = self.dir(asm_id) / "meshes"
        base.mkdir(parents=True, exist_ok=True)
        notes: list[str] = []
        by_name = {Path(n).name.lower(): b for n, b in files.items()}
        by_stem = {Path(n).stem.lower(): (n, b) for n, b in files.items()}
        tmp = base / "_in"
        tmp.mkdir(parents=True, exist_ok=True)
        matched = 0
        jobs: list[dict] = []
        try:
            for pn, it in bom.items.items():
                if it.kind == "assembly":
                    continue
                src = None
                if it.mesh and Path(it.mesh).name.lower() in by_name:
                    src = (Path(it.mesh).name, by_name[Path(it.mesh).name.lower()])
                else:
                    for k in (pn.lower(), _slug(it.description)):
                        if k and k in by_stem:
                            src = by_stem[k]
                            break
                if src is None:
                    if it.mesh:
                        notes.append(f"{pn}: mesh {it.mesh} was not uploaded")
                    bom.items[pn] = it.model_copy(update={"mesh": None})
                    continue
                fname, data = src
                p = tmp / f"{len(jobs):04d}_{Path(fname).name}"
                p.write_bytes(data)
                jobs.append({"pn": pn, "src": str(p), "dest": str(base / f"{_safe(pn)}.glb")})
            if jobs:
                res = self.work("meshes", {"jobs": jobs}, f"reading {len(jobs)} item meshes")
                for pn, msg in (res.get("errors") or {}).items():
                    job_src = next((Path(j["src"]).name for j in jobs if j["pn"] == pn), None)
                    src_name = job_src.split("_", 1)[1] if (job_src and "_" in job_src) else (job_src or str(pn))
                    notes.append(f"{pn}: {src_name} is not a readable mesh ({msg})")
                    if pn in bom.items:
                        bom.items[pn] = bom.items[pn].model_copy(update={"mesh": None})
                for pn, name in (res.get("meshes") or {}).items():
                    if pn in bom.items:
                        bom.items[pn] = bom.items[pn].model_copy(update={"mesh": name})
                matched = len(res.get("meshes") or {})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        if files:
            notes.append(f"{matched} item mesh(es) stored")
        return notes

    # ------------------------------------------------------------ create

    def create(self, bom_bytes: bytes, bom_name: str, actor: str, *, sequence: bytes | None = None,
               step: bytes | None = None, meshes: dict[str, bytes] | None = None, project: str | None = None,
               declared_mass_kg: float | None = None, declared_cg_mm: tuple[float, float, float] | None = None,
               fixtures: list[dict] | None = None, release_after: list[str] | None = None,
               process_pack: str | None = None) -> AssemblyDraft:
        try:
            ebom = bom_io.load_bom(bom_bytes, bom_name)
            steps = bom_io.load_sequence(sequence) if sequence else None
            meta = bom_io.sequence_meta(sequence) if sequence else {}
        except (bom_io.BomError, ValueError, KeyError) as e:
            raise AsmInvalid(str(e)) from None
        asm_id = "asm_" + uuid.uuid4().hex[:10]
        base = self.dir(asm_id)
        (base / "inputs").mkdir(exist_ok=True)
        (base / "inputs" / Path(bom_name).name).write_bytes(bom_bytes)
        if sequence:
            (base / "inputs" / "sequence.json").write_bytes(sequence)
        for f in fixtures or []:
            it = AsmItem.model_validate({**f, "kind": "fixture", "make_buy": f.get("make_buy", "make")})
            ebom.items.setdefault(it.part_number, it)
        linked = self._auto_link_drafts(ebom)
        notes = self._store_meshes(asm_id, ebom, meshes or {})
        if linked:
            notes.append(f"{linked} MBOM item(s) auto-linked to existing part drafts")
        placements = "bom" if any(ln.placement for ln in ebom.lines) else "none"
        if step:
            p = base / "inputs" / "assembly.step"
            p.write_bytes(step)
            try:
                n, more = bom_io.apply_placements(ebom, bom_io.placements_from_step(p))
            except bom_io.BomError as e:
                raise AsmInvalid(str(e)) from None
            notes += [f"{n} placement(s) read from the assembly STEP"] + more
            placements = "step"
        shop = self.shop()
        _normalize_bom_floats(ebom)
        with self._asm_lock(asm_id):
            d, seeds = draft_mod.draft_assembly(asm_id, ebom, shop, {}, steps=steps, project=project,
                                                declared_mass_kg=declared_mass_kg, declared_cg_mm=declared_cg_mm,
                                                placements_source=placements)
            self._save(d, seeds, insert=True)
            # now the meshes are in place: draft again with geometry (contacts, sequence/paths/locators/access)
            bounds = self.bounds(d)
            contacts = self.contacts(d)
            loaded = self._load_meshes(d) if any(it.mesh for it in ebom.items.values()) else {}
            d2, seeds = draft_mod.draft_assembly(asm_id, ebom, shop, bounds, steps=steps, project=project,
                                                 declared_mass_kg=declared_mass_kg, declared_cg_mm=declared_cg_mm,
                                                 placements_source=placements, contacts=contacts)
            d2.created_at = d.created_at
            d2.notes = notes + d2.notes
            d2.release_after = release_order(ebom, release_after)
            d2.process_pack = (process_pack or meta.get("process_pack") or "").strip() or None
            if meta:
                d2.tolerances, d2.allow_overlap = meta.get("tolerances", {}), meta.get("allow_overlap", [])
                d2.sequence_schema = meta.get("schema")
            from . import propose as propose_mod

            if steps is None and loaded:
                ops_p, sugs_p, acc_p, seeds = propose_mod.propose_assembly(d2, loaded, shop, contacts)
                d2.operations = ops_p
                d2.suggestions = sugs_p
                d2.access_checks = acc_p
                draft_mod.fill_approach(d2, bounds)
                draft_mod.assign_partners(d2)
                draft_mod.assign_work_centres(d2, shop, bounds)
            elif loaded:
                d2.access_checks = propose_mod.check_access(d2, loaded, shop)
            d2.collisions = self.collisions(d2)
            d2.feasibility = self.feasibility(d2)
            draft_mod.refresh(d2, shop, bounds, seeds)
            self._save(d2, seeds)
            self.audit(asm_id, actor, "import", None, None,
                       {"bom": bom_name, "items": len(ebom.items), "lines": len(ebom.lines), "sequence": bool(sequence),
                        "step": bool(step), "meshes": len(meshes or {}), "ops": len(d2.operations)})
            return d2

    def redraft_sequence(self, asm_id: str, actor: str, sequence: bytes | None, reason: str) -> AssemblyDraft:
        """Replace the routing with one drafted from a new sequence (or a proposed order)."""
        if not (reason or "").strip():
            raise AsmInvalid("re-drafting the routing needs a reason")
        with self._asm_lock(asm_id):
            d = self._editable(asm_id)
            try:
                steps = bom_io.load_sequence(sequence) if sequence else None
                meta = bom_io.sequence_meta(sequence) if sequence else {}
            except (bom_io.BomError, ValueError) as e:
                raise AsmInvalid(str(e)) from None
            shop, bounds = self.shop(), self.bounds(d)
            d.contacts = self.contacts(d)
            old = len(d.operations)
            if steps:
                ops, seeds, notes = draft_mod.ops_from_sequence(d.mbom, steps, shop, bounds)
                d.suggestions = []
            else:
                loaded = self._load_meshes(d)
                if loaded:
                    from . import propose as propose_mod

                    ops, sugs, acc, seeds = propose_mod.propose_assembly(d, loaded, shop, d.contacts)
                    d.suggestions = sugs
                    d.access_checks = acc
                    notes = []
                else:
                    ops, seeds = draft_mod.propose_ops(d.mbom, shop, bounds, d.contacts)
                    d.suggestions = []
                    notes = []
            d.operations, d.sequence_source, d.notes = ops, ("imported" if steps else "proposed"), notes
            d.tolerances, d.allow_overlap = meta.get("tolerances", {}), meta.get("allow_overlap", [])
            d.sequence_schema = meta.get("schema")
            draft_mod.fill_approach(d, bounds)
            draft_mod.assign_partners(d)
            draft_mod.assign_work_centres(d, shop, bounds)
            self._finish(d, actor, "redraft_routing", None, {"ops_before": old, "ops": len(ops)}, reason, seeds)
            if sequence:
                (self.dir(asm_id) / "inputs" / "sequence.json").write_bytes(sequence)
            return d

    # ------------------------------------------------------------ edits

    def _editable(self, asm_id: str, who: str | None = None) -> AssemblyDraft:
        d, _ = self._get_versioned(asm_id)
        if d.status in ("releasing", "released"):
            raise AsmConflict(f"{asm_id} is {d.status}; it cannot change (import it again for a new revision)")
        return d

    def _finish(self, d: AssemblyDraft, who: str, action: str, old, new, reason: str | None,
                seeds: list[dict] | None = None) -> AssemblyDraft:
        if d.status == "approved":
            d.status, d.approved_by, d.approved_at, d.approval_sha256 = "in_review", None, None, None
            self.audit(d.id, who, "approval_void", "status", "approved", "in_review",
                       f"content changed after approval ({action})")
        elif d.status == "drafted":
            d.status = "in_review"
        sd = self.seeds(d.id) if seeds is None else seeds
        self._refresh(d, sd)
        self._save(d, seeds)
        self.audit(d.id, who, action, None, old, new, reason)
        return d

    def mbom_edit(self, asm_id: str, action: str, body: dict, who: str, reason: str) -> AssemblyDraft:
        with self._asm_lock(asm_id):
            d = self._editable(asm_id)
            at = now()
            try:
                if action == "regroup":
                    ch = mbom_mod.regroup(d, list(body["lines"]), str(body["part_number"]),
                                          str(body.get("description", "")), who, at, reason)
                elif action == "phantom":
                    ch = mbom_mod.set_phantom(d, str(body["line"]), bool(body.get("on", True)), who, at, reason)
                elif action == "add":
                    it = d.mbom.items.get(str(body.get("part_number"))) or AsmItem.model_validate(body["item"])
                    ch = mbom_mod.add_line(d, str(body["parent"]), it, float(body["qty"]),
                                           str(body.get("unit") or it.unit), who, at, reason, body.get("notes"))
                elif action == "add_item":
                    ch = mbom_mod.add_item(d, AsmItem.model_validate(body["item"]), who, at, reason)
                elif action == "item":
                    ch = mbom_mod.edit_item(d, str(body["part_number"]), dict(body["changes"]), who, at, reason)
                elif action == "remove":
                    ch = mbom_mod.remove_line(d, str(body["line"]), who, at, reason)
                elif action == "qty":
                    ch = mbom_mod.set_qty(d, str(body["line"]), float(body["qty"]), who, at, reason)
                elif action == "move":
                    ch = mbom_mod.move_line(d, str(body["line"]), str(body["parent"]), who, at, reason)
                else:
                    raise AsmInvalid(f"MBOM edits are regroup, phantom, add, add_item, item, remove, qty, move; "
                                     f"not {action!r}")
            except (mbom_mod.MbomError, KeyError, TypeError, ValueError) as e:
                raise AsmInvalid(str(e) if not isinstance(e, KeyError) else f"missing field {e}") from None
            return self._finish(d, who, f"mbom_{action}", ch.before, ch.after, reason)

    OP_FIELDS = {"title", "text", "kind", "work_center_id", "fixtures", "fixtures_after_insert", "freehand",
                 "fit_min_per_part", "fixed_min", "setup_min", "unattended_cure_min", "partner", "assembly",
                 "callouts", "inspection", "approach", "orientation", "held", "mounts",
                 "paths", "locate", "method", "camera", "move_with"}

    def set_op_path(
        self,
        asm_id: str,
        seq: int,
        line_id: str,
        waypoints: list[list[float]],
        who: str,
        reason: str | None = None,
    ) -> AssemblyDraft:
        """Update insertion path waypoints for ``line_id`` (or part number) on op ``seq``.
        A named person applies the path and clears matching ``path_blocked`` question / confirms
        matching path suggestion; non-person actors only record a proposal without answering."""
        from .model import Suggestion

        pts = _normalize_waypoints(waypoints)
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            op = d.op(seq)
            if op is None:
                raise AsmInvalid(f"no op {seq}")
            target_lid = line_id
            if not any(c.line == target_lid for c in op.consumes):
                # Allow resolving by part number consumed on this op
                matched = next(
                    (c.line for c in op.consumes
                     if (ln := d.mbom.line(c.line)) is not None and ln.child == line_id),
                    None,
                )
                if matched is None:
                    raise AsmInvalid(f"op {seq} does not consume line or part {line_id!r}")
                target_lid = matched
            t_now = now()
            qids = {f"path_blocked:op:{seq}:{target_lid}", f"feasibility_blocked:op:{seq}:{target_lid}"}
            dec = Decision(value={"path": pts}, by=who, at=t_now, reason=reason)
            if _person_problem(who):
                recorded = False
                for q in d.questions:
                    if q.id in qids and q.status != "answered":
                        d.proposals[q.id] = dec
                        q.status = "proposed"
                        q.proposal = dec
                        recorded = True
                matched_sug = [
                    s for s in d.suggestions
                    if s.kind == "path" and s.op == seq and s.line == target_lid
                ]
                if matched_sug:
                    for s in matched_sug:
                        if s.status != "confirmed":
                            s.status = "suggested"
                        s.value = {"op": seq, "line": target_lid, "path": pts}
                        s.reason = reason or s.reason
                    recorded = True
                if not recorded:
                    d.suggestions.append(Suggestion(
                        id=f"sug:path:{seq}:{target_lid}",
                        kind="path",
                        op=seq,
                        line=target_lid,
                        summary=f"Proposed insertion path for {target_lid} at op {seq}",
                        value={"op": seq, "line": target_lid, "path": pts},
                        reason=reason or "proposed by non-person actor",
                        status="suggested",
                    ))
                self._refresh(d, self.seeds(asm_id))
                self._save(d)
                self.audit(
                    asm_id, who, "propose_op_path",
                    f"op:{seq}:{target_lid}",
                    {"seq": seq, "line": target_lid, "path": op.paths.get(target_lid)},
                    {"seq": seq, "line": target_lid, "path": pts},
                    reason or "proposed insertion path waypoints",
                )
                return d
            before = op.paths.get(target_lid)
            op.paths[target_lid] = pts
            op.source = "engineer"
            for qid in qids:
                if any(q.id == qid for q in d.questions):
                    d.decisions[qid] = dec
                    d.proposals.pop(qid, None)
            if any(q.id in qids for q in d.questions):
                d.questions = [draft_mod.answered_question(q, dec) if q.id in qids else q for q in d.questions]
            for s in d.suggestions:
                if s.status == "suggested" and s.kind == "path" and s.op == seq and s.line == target_lid:
                    s.status, s.confirmed_by, s.confirmed_at = "confirmed", who, t_now
            return self._finish(
                d, who, "set_op_path",
                {"seq": seq, "line": target_lid, "path": before},
                {"seq": seq, "line": target_lid, "path": pts},
                reason or "updated insertion path waypoints",
            )

    def edit_op(self, asm_id: str, seq: int, changes: dict, who: str, reason: str | None) -> AssemblyDraft:
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            op = d.op(seq)
            if op is None:
                raise AsmInvalid(f"no op {seq}")
            bad = set(changes) - self.OP_FIELDS
            if bad:
                raise AsmInvalid(f"op fields {', '.join(sorted(bad))} cannot be edited")
            before = {k: getattr(op, k) for k in changes}
            before = json.loads(json.dumps(before, default=lambda o: o.model_dump() if hasattr(o, "model_dump")
                                           else str(o)))
            upd = dict(changes)
            if "orientation" in upd:
                try:
                    upd["orientation"] = support_mod.normal_orientation(upd["orientation"])
                except ValueError as e:
                    raise AsmInvalid(str(e)) from None
            if "inspection" in upd:
                upd["inspection"] = [InspectionPoint.model_validate(x) for x in upd["inspection"]]
            try:
                new = AsmOp.model_validate({**op.model_dump(), **{k: (v if k != "inspection" else
                                                                       [x.model_dump() for x in v])
                                                                   for k, v in upd.items()}})
            except ValueError as e:
                raise AsmInvalid(str(e)) from None
            new.source = "engineer"
            d.operations = [new if o.seq == seq else o for o in d.operations]
            # manual edits to paths / locate / method confirm matching proposer suggestions on that op
            t_now = now()
            for s in d.suggestions:
                if s.status == "suggested" and s.op == seq:
                    if (s.kind == "path" and "paths" in changes) or (s.kind == "locate" and "locate" in changes) \
                            or (s.kind == "method" and "method" in changes) \
                            or (s.kind == "orientation" and "orientation" in changes):
                        s.status, s.confirmed_by, s.confirmed_at = "confirmed", who, t_now
            return self._finish(d, who, "edit_op", {"seq": seq, **before}, {"seq": seq, **changes}, reason)

    def reorder(self, asm_id: str, order: list[int], who: str, reason: str) -> AssemblyDraft:
        """Put the ops in ``order`` (every op seq once) and renumber 10, 20, 30 ..."""
        if not (reason or "").strip():
            raise AsmInvalid("reordering ops needs a reason")
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            have = sorted(o.seq for o in d.operations)
            if sorted(order) != have:
                raise AsmInvalid("order must list every op seq exactly once")
            seq_map = {s: i * 10 for i, s in enumerate(order, start=1)}
            by = {o.seq: o for o in d.operations}
            ops = []
            for i, s in enumerate(order, start=1):
                o = by[s].model_copy(deep=True)
                o.seq = i * 10
                ops.append(o)
            d.operations = ops
            _remap_op_refs(d, seq_map)
            return self._finish(d, who, "reorder_ops", {"order": have}, {"order": order}, reason)

    def move_consume(self, asm_id: str, line: str, to_seq: int, who: str, reason: str | None,
                     qty: float | None = None) -> AssemblyDraft:
        """Consume a line (or ``qty`` of it) at op ``to_seq`` instead of where it is now."""
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            ln = d.mbom.line(line)
            target = d.op(to_seq)
            if ln is None or target is None:
                raise AsmInvalid(f"no line {line}" if ln is None else f"no op {to_seq}")
            taken = qty if qty is not None else ln.qty
            frm = []
            appr = None
            for op in d.operations:
                for c in list(op.consumes):
                    if c.line == line and op.seq != to_seq:
                        frm.append(op.seq)
                        op.consumes.remove(c)
                        appr = op.approach.pop(line, appr)
            have = next((c for c in target.consumes if c.line == line), None)
            if have:
                have.qty = taken
            else:
                target.consumes.append(Consume(line=line, qty=taken))
            if appr is not None:
                target.approach[line] = appr
            return self._finish(d, who, "move_consume", {"line": line, "from": frm}, {"line": line, "to": to_seq,
                                                                                      "qty": taken}, reason)

    def add_op(self, asm_id: str, after: int | None, title: str, kind: str, who: str, reason: str | None) -> AssemblyDraft:
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            ops = d.ordered_ops()
            idx = len(ops) if after is None else next((i + 1 for i, o in enumerate(ops) if o.seq == after), len(ops))
            op = AsmOp(seq=0, title=title.strip() or "New op", kind=kind, source="engineer")
            draft_mod.apply_times(op, d.mbom, draft_mod.asm_kinds(self.shop()))
            ops.insert(idx, op)
            seq_map: dict[int, int] = {}
            for i, o in enumerate(ops, start=1):
                new_seq = i * 10
                if o.seq > 0 and o.seq != new_seq:
                    seq_map[o.seq] = new_seq
                o.seq = new_seq
            d.operations = ops
            if seq_map:
                _remap_op_refs(d, seq_map)
            return self._finish(d, who, "add_op", None, {"seq": op.seq, "title": op.title, "kind": kind}, reason)

    def delete_op(self, asm_id: str, seq: int, who: str, reason: str) -> AssemblyDraft:
        if not (reason or "").strip():
            raise AsmInvalid("deleting an op needs a reason")
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            op = d.op(seq)
            if op is None:
                raise AsmInvalid(f"no op {seq}")
            if op.consumes:
                raise AsmInvalid(f"op {seq} consumes {len(op.consumes)} line(s); move them first")
            d.operations = [o for o in d.operations if o.seq != seq]
            return self._finish(d, who, "delete_op", op.model_dump(mode="json"), None, reason)

    def set_declared(self, asm_id: str, who: str, reason: str, mass_kg: float | None = None,
                     cg_mm: list[float] | None = None) -> AssemblyDraft:
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            before = {"mass_kg": d.declared_mass_kg, "cg_mm": d.declared_cg_mm}
            d.declared_mass_kg = mass_kg
            d.declared_cg_mm = tuple(cg_mm) if cg_mm else None
            for op in d.operations:  # the weigh point follows the declared value
                for ip in op.inspection:
                    if ip.kind == "mass_cg":
                        ip.nominal = ip.plus = ip.minus = None
            return self._finish(d, who, "declared_mass", before, {"mass_kg": mass_kg, "cg_mm": cg_mm}, reason)

    # ------------------------------------------------------------ questions

    def _question(self, d: AssemblyDraft, qid: str):
        q = next((q for q in d.questions if q.id == qid), None)
        if q is None:
            raise AsmInvalid(f"no question {qid}")
        return q

    def propose(self, asm_id: str, qid: str, value: dict, who: str, reason: str | None) -> AssemblyDraft:
        """An agent (or a reviewer) proposes an answer; nothing changes until a person answers."""
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            q = self._question(d, qid)
            if q.status == "answered":
                raise AsmConflict(f"{qid} is already answered")
            d.proposals[qid] = Decision(value=value, by=who, at=now(), reason=reason)
            self._refresh(d, self.seeds(asm_id))
            self._save(d)
            self.audit(asm_id, who, "propose_answer", qid, None, value, reason)
            return d

    def answer(self, asm_id: str, qid: str, value: dict | None, who: str, reason: str | None,
               accept_proposal: bool = False) -> AssemblyDraft:
        """A person answers (or accepts the proposal as it stands). The answer is applied to
        the content where it changes it (a fixture, a cure time, an op for a part)."""
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            q = self._question(d, qid)
            if accept_proposal:
                prop = d.proposals.get(qid)
                if prop is None:
                    raise AsmInvalid(f"{qid} has no proposal to accept")
                value = prop.value
                reason = reason or prop.reason
            if not isinstance(value, dict) or not value:
                raise AsmInvalid("an answer is an object, e.g. {\"confirm\": true}")
            self._apply_answer(d, q, value, who, reason)
            dec = Decision(value=value, by=who, at=now(), reason=reason)
            d.decisions[qid] = dec
            d.proposals.pop(qid, None)
            d.questions = [draft_mod.answered_question(x, dec) if x.id == qid else x for x in d.questions]
            return self._finish(d, who, "answer", qid, value, reason)

    def _apply_answer(self, d: AssemblyDraft, q, value: dict, who: str, reason: str | None) -> None:
        code, ref = q.code, q.ref
        at = now()
        why = reason or f"answer to {q.id}"
        if code == "no_fixture":
            op = d.op(_ref_int(ref, 1))
            if op is None:
                raise AsmInvalid(f"{ref} no longer exists")
            if value.get("freehand"):
                op.freehand = True
                return
            pn = str(value.get("fixture") or "").strip()
            if not pn:
                raise AsmInvalid("answer {\"fixture\": part number} or {\"freehand\": true}")
            if pn not in d.mbom.items:
                mbom_mod.add_item(d, AsmItem(part_number=pn, description=str(value.get("description") or pn),
                                             kind="fixture", origin="mbom"), who, at, why)
            elif d.mbom.items[pn].kind != "fixture":
                raise AsmInvalid(f"{pn} is not a fixture item")
            if pn not in op.fixtures:
                op.fixtures.append(pn)
        elif code in ("unsupported", "unrested"):
            parts = _ref_split(ref, 2)
            op = d.op(_ref_int(ref, 1))
            lid = parts[2] if len(parts) > 2 and parts[2] else None
            if op is None:
                raise AsmInvalid(f"{ref} no longer exists")
            if lid and value.get("held"):
                if lid not in op.held:
                    op.held.append(lid)
                return
            if lid and value.get("op") is not None:
                try:
                    to = d.op(int(value["op"]))
                except (TypeError, ValueError):
                    to = None
                if to is None:
                    raise AsmInvalid(f"no op {value['op']}")
                for c in list(op.consumes):
                    if c.line == lid:
                        op.consumes.remove(c)
                        to.consumes.append(c)
                        if lid in op.approach:
                            to.approach[lid] = op.approach.pop(lid)
                return
            pn = str(value.get("fixture") or "").strip()
            if not pn or pn not in d.mbom.items or d.mbom.items[pn].kind != "fixture":
                raise AsmInvalid("answer {\"fixture\": a fixture's part number}"
                                 + (", {\"op\": seq} or {\"held\": true}" if lid else ""))
            if pn not in op.fixtures:
                op.fixtures.append(pn)
        elif code == "cure_time":
            kind, _ = _ref_split(ref, 2, 1)
            try:
                mins = float(value["cure_min"])
            except (KeyError, TypeError, ValueError):
                raise AsmInvalid("answer {\"cure_min\": minutes}") from None
            if mins <= 0:
                raise AsmInvalid("a cure time is above zero")
            if kind == "item":
                _, key = ref.split(":", 1)
                mbom_mod.edit_item(d, key, {"cure_min": mins}, who, at, why)
                for o in d.operations:
                    if o.kind == "cure" and o.fixed_min <= 0:
                        o.fixed_min = mins
                        o.callouts.append(f"Cure {mins:g} min")
            else:
                op = d.op(_ref_int(ref, 1))
                if op is None:
                    raise AsmInvalid(f"{ref} no longer exists")
                op.fixed_min = mins
                op.callouts.append(f"Cure {mins:g} min")
        elif code in ("never_consumed", "unassigned_consumable"):
            _, lid = _ref_split(ref, 2, 1)
            if value.get("remove"):
                mbom_mod.remove_line(d, lid, who, at, why)
                return
            try:
                seq = int(value["op"])
            except (KeyError, TypeError, ValueError):
                raise AsmInvalid("answer {\"op\": seq} or {\"remove\": true}") from None
            op, ln = d.op(seq), d.mbom.line(lid)
            if op is None or ln is None:
                raise AsmInvalid(f"no op {seq}" if op is None else f"no line {lid}")
            op.consumes.append(Consume(line=lid, qty=ln.qty))
        elif code == "unknown_fixture":
            parts = _ref_split(ref, 3, 2)
            seq, bad_ref = _ref_int(ref, 1), parts[2]
            if value.get("ignore"):
                return
            op = d.op(seq)
            if op is None:
                raise AsmInvalid(f"no op {seq}")
            pn = str(value.get("fixture") or "").strip()
            if not pn:
                raise AsmInvalid("answer {\"fixture\": part number} or {\"ignore\": true}")
            if pn not in d.mbom.items:
                mbom_mod.add_item(d, AsmItem(part_number=pn, description=str(value.get("description") or pn),
                                             kind="fixture", origin="mbom"), who, at, why)
            elif d.mbom.items[pn].kind != "fixture":
                raise AsmInvalid(f"{pn} is not a fixture item")
            op.fixtures = [pn if f == bad_ref else f for f in op.fixtures]
            if pn not in op.fixtures:
                op.fixtures.append(pn)
            for loc in op.locate.values():
                if f"fx:{bad_ref}" in loc.by:
                    loc.by = [f"fx:{pn}" if x == f"fx:{bad_ref}" else x for x in loc.by]
                elif bad_ref in loc.by:
                    loc.by = [f"fx:{pn}" if x == bad_ref else x for x in loc.by]
        elif code == "work_center":
            _, kind = _ref_split(ref, 2, 1)
            wc = str(value.get("work_center_id") or "")
            shop = self.shop()
            if not shop or not any(w.id == wc for w in shop.work_centers):
                raise AsmInvalid(f"{wc!r} is not a work centre of the shop")
            for o in d.operations:
                if o.kind == kind and not o.work_center_id:
                    o.work_center_id = wc
        elif code == "inspection_limit":
            _, ipid = _ref_split(ref, 2, 1)
            ip = next((p for o in d.operations for p in o.inspection if p.id == ipid), None)
            if ip is None:
                raise AsmInvalid(f"{ref} no longer exists")
            for k in ("method", "nominal", "plus", "minus", "unit", "limit_text"):
                if k in value:
                    setattr(ip, k, value[k])
            if not ip.method or not ip.has_limit():
                raise AsmInvalid("the point still has no method or no limit")
        elif code == "unknown_part":
            seq = _ref_int(ref, 1)
            if value.get("ignore"):
                return
            pn = str(value.get("part_number") or "")
            op = d.op(seq)
            lns = [ln for ln in d.mbom.consumable_lines() if ln.child == pn]
            if op is None or not lns:
                raise AsmInvalid(f"{pn!r} is not a consumable line of the MBOM")
            consumed = {c.line for o in d.operations for c in o.consumes}
            ln = next((x for x in lns if x.id not in consumed), lns[0])
            op.consumes.append(Consume(line=ln.id, qty=ln.qty))
        elif code in ("path_blocked", "feasibility_blocked"):
            parts = _ref_split(ref, 3, 2)
            seq_i, lid = _ref_int(ref, 1), parts[2]
            op = d.op(seq_i)
            if op is None or not any(c.line == lid for c in op.consumes):
                raise AsmInvalid(f"{ref} no longer exists")
            if value.get("remove"):
                raise AsmInvalid(
                    f"{code} cannot be resolved by deleting from the MBOM; "
                    "provide {\"path\": [[x, y, z], ...]} waypoints or {\"op\": seq}"
                )
            raw_path = value.get("path") if value.get("path") is not None else value.get("waypoints")
            if raw_path is not None:
                op.paths[lid] = _normalize_waypoints(raw_path)
                return
            if value.get("approach") is not None:
                pts, why_p = draft_mod._path({"approach": value["approach"]}, op.orientation)
                if why_p or not pts:
                    raise AsmInvalid(why_p or "invalid approach vector")
                op.paths[lid] = pts
                return
            try:
                to = d.op(int(value["op"]))
            except (KeyError, TypeError, ValueError):
                to = None
            if to is None:
                raise AsmInvalid("answer {\"op\": the op that fits it instead} or {\"path\": [[x, y, z], ...]}")
            for c in list(op.consumes):
                if c.line == lid:
                    op.consumes.remove(c)
                    to.consumes.append(c)
                    for attr in ("approach", "paths", "locate"):
                        m = getattr(op, attr)
                        if lid in m:
                            getattr(to, attr)[lid] = m.pop(lid)
        elif code in ("sequence_guess", "unclassified"):
            if not value.get("confirm"):
                raise AsmInvalid("answer {\"confirm\": true}, or edit the routing")

    # ------------------------------------------------------------ deterministic proposer & suggestions

    def propose_plan(self, asm_id: str, who: str, reason: str | None = None) -> AssemblyDraft:
        """Run the deterministic proposer (contact graph, sequence search, insertion path search,
        geometric locator detection, access check) and mark all guesses as suggestions."""
        from . import propose as propose_mod

        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            shop, bounds = self.shop(), self.bounds(d)
            d.contacts = self.contacts(d)
            loaded = self._load_meshes(d)
            ops, sugs, acc, seeds = propose_mod.propose_assembly(d, loaded, shop, d.contacts)
            old = len(d.operations)
            d.operations = ops
            d.sequence_source = "proposed"
            d.suggestions = sugs
            d.access_checks = acc
            draft_mod.fill_approach(d, bounds)
            draft_mod.assign_partners(d)
            draft_mod.assign_work_centres(d, shop, bounds)
            return self._finish(d, who, "propose_plan", {"ops_before": old},
                                {"ops": len(ops), "suggestions": len(sugs)},
                                reason or "deterministic proposer run", seeds)

    def confirm_suggestion(self, asm_id: str, suggestion_id: str, who: str,
                           reason: str | None = None) -> AssemblyDraft:
        """A person confirms one proposer suggestion (audited)."""
        bad = _person_problem(who)
        if bad:
            raise AsmInvalid(f"confirming a suggestion refused: {bad}")
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            sug = next((s for s in d.suggestions if s.id == suggestion_id), None)
            if sug is None:
                raise AsmInvalid(f"no suggestion {suggestion_id}")
            if sug.status == "confirmed":
                return d
            sug.status, sug.confirmed_by, sug.confirmed_at = "confirmed", who, now()
            return self._finish(d, who, "confirm_suggestion", {"id": suggestion_id, "status": "suggested"},
                                {"id": suggestion_id, "status": "confirmed"}, reason or sug.summary)

    def confirm_all_suggestions(self, asm_id: str, who: str, reason: str | None = None) -> AssemblyDraft:
        """A person confirms every pending proposer suggestion on the assembly (audited)."""
        bad = _person_problem(who)
        if bad:
            raise AsmInvalid(f"confirming suggestions refused: {bad}")
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            pending = [s for s in d.suggestions if s.status == "suggested"]
            if not pending:
                return d
            at = now()
            for s in pending:
                s.status, s.confirmed_by, s.confirmed_at = "confirmed", who, at
            return self._finish(d, who, "confirm_suggestions", {"pending": len(pending)},
                                {"confirmed": [s.id for s in pending]},
                                reason or f"confirmed {len(pending)} proposer suggestion(s)")

    def reject_suggestion(self, asm_id: str, suggestion_id: str, who: str, reason: str) -> AssemblyDraft:
        """A person rejects one proposer suggestion: clears its guessed value from the op so a
        person supplies their own (or waives the gate)."""
        why = (reason or "").strip()
        if len(why) < 3:
            raise AsmInvalid("rejecting a suggestion needs a reason")
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, who)
            sug = next((s for s in d.suggestions if s.id == suggestion_id), None)
            if sug is None:
                raise AsmInvalid(f"no suggestion {suggestion_id}")
            sug.status, sug.confirmed_by, sug.confirmed_at = "rejected", who, now()
            op = d.op(sug.op) if sug.op is not None else None
            if op is not None:
                if sug.kind == "path" and sug.line:
                    op.paths.pop(sug.line, None)
                elif sug.kind == "locate" and sug.line:
                    op.locate.pop(sug.line, None)
                elif sug.kind == "method":
                    op.method = None
            return self._finish(d, who, "reject_suggestion", {"id": suggestion_id, "kind": sug.kind},
                                {"id": suggestion_id, "status": "rejected"}, why)

    # ------------------------------------------------------------ waivers

    def _next_waiver_num(self, asm_id: str, d: AssemblyDraft) -> int:
        max_live = max((int(w.id[1:]) for w in d.waivers if w.id.startswith("W") and w.id[1:].isdigit()), default=0)
        max_audit = 0
        for row in self.store._q("SELECT new FROM audit WHERE draft_id=? AND action='waive_gate'", (asm_id,)):
            raw = row["new"]
            try:
                obj = json.loads(raw) if isinstance(raw, str) else raw
            except (ValueError, TypeError):
                obj = None
            wid = obj.get("id", "") if isinstance(obj, dict) else ""
            if isinstance(wid, str) and wid.startswith("W") and wid[1:].isdigit():
                max_audit = max(max_audit, int(wid[1:]))
        kv_key = f"waiver_seq:{asm_id}"
        with self.store._lock:
            db = self.store._db
            own_tx = not db.in_transaction
            if own_tx:
                db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT value FROM kv WHERE key=?", (kv_key,)).fetchone()
                cur_kv = int(row["value"]) if row is not None else 0
                nxt = max(max_live, max_audit, cur_kv) + 1
                db.execute(
                    "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (kv_key, nxt),
                )
                if own_tx:
                    db.execute("COMMIT")
            except BaseException:
                if own_tx and db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            return nxt

    def waive_gate(
        self,
        asm_id: str,
        gate: str,
        reason: str,
        who: str,
        *,
        ref: str | None = None,
        op: int | None = None,
        op_seq: int | None = None,
        part_ref: str = "",
        role: str = "",
    ) -> AssemblyDraft:
        """Record a named, substantive reasoned waiver on a release gate (ASM-08..ASM-13).
        Supports gate-level and per-op / per-ref targeted waivers (``op_seq``, ``part_ref``),
        enforces >= 20-char non-placeholder rationale, records ``by`` + ``role`` + timestamp."""
        actor = _require_named_person(who, verb="waiver")
        eff_role = _resolved_actor_role(role)
        why = _validate_waiver_reason(reason)
        why_digest = _reason_digest(why)
        gate_id = (gate or "").strip().upper()
        if gate_id not in checks_mod.WAIVABLE_GATES:
            raise AsmInvalid(f"only release gates {', '.join(checks_mod.WAIVABLE_GATES)} can be waived (not {gate_id!r})")
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, actor)
            if any(w.gate == gate_id and _reason_digest(w.reason) == why_digest for w in d.waivers):
                raise AsmInvalid(
                    f"duplicate waiver rationale for {gate_id}: each waiver must state its own specific justification"
                )
            clean_ref = (ref or "").strip() or None
            clean_part = (part_ref or "").strip()
            eff_op = op_seq if op_seq is not None else op
            if eff_op is None and clean_ref and clean_ref.startswith("op:"):
                parts = clean_ref.split(":")
                if len(parts) >= 2 and parts[1].isdigit():
                    eff_op = int(parts[1])
                if not clean_part and len(parts) >= 3:
                    clean_part = parts[2]
            if eff_op is not None and d.op(eff_op) is None:
                raise AsmInvalid(f"no op {eff_op}")
            if clean_ref is None:
                if eff_op is not None and clean_part:
                    clean_ref = f"op:{eff_op}:{clean_part}"
                elif eff_op is not None:
                    clean_ref = f"op:{eff_op}"
                elif clean_part:
                    clean_ref = clean_part
            n = self._next_waiver_num(asm_id, d)
            waiver = GateWaiver(
                id=f"W{n:03d}",
                gate=gate_id,
                ref=clean_ref,
                op=eff_op,
                op_seq=eff_op,
                part_ref=clean_part,
                reason=why,
                by=actor,
                role=eff_role,
                at=now(),
            )
            d.waivers.append(waiver)
            return self._finish(d, actor, "waive_gate", None, waiver.model_dump(mode="json"), why)

    def revoke_waiver(self, asm_id: str, waiver_id: str, reason: str, who: str) -> AssemblyDraft:
        """Remove an existing gate waiver (audited, voids prior approval)."""
        actor = _require_named_person(who, verb="revoking a waiver")
        why = (reason or "").strip()
        if len(why) < 3:
            raise AsmInvalid("revoking a waiver needs a reason")
        with self._asm_lock(asm_id):
            d = self._editable(asm_id, actor)
            old = next((w for w in d.waivers if w.id == waiver_id), None)
            if old is None:
                raise AsmInvalid(f"no waiver {waiver_id}")
            d.waivers = [w for w in d.waivers if w.id != waiver_id]
            return self._finish(d, actor, "revoke_waiver", old.model_dump(mode="json"), None, why)

    # ------------------------------------------------------------ approval / release

    def approve(self, asm_id: str, who: str, reason: str | None) -> AssemblyDraft:
        with self._asm_lock(asm_id):
            d, _ = self._get_versioned(asm_id)
            if d.status in ("releasing", "released"):
                raise AsmConflict(f"{asm_id} is already {d.status}")
            actor = _require_named_person(who, verb="approval")
            self._refresh(d, self.seeds(asm_id))
            openq = d.open_questions()
            if openq:
                raise AsmConflict(f"approval refused: {len(openq)} open question(s)",
                                  {"questions": [q.id for q in openq]})
            pending_sugs = [s for s in d.suggestions if s.status == "suggested"]
            if pending_sugs:
                raise AsmConflict(f"approval refused: {len(pending_sugs)} unconfirmed proposer suggestion(s)",
                                  {"suggestions": [s.id for s in pending_sugs]})
            blk = checks_mod.blocking(d)
            if blk:
                raise AsmConflict(f"approval refused: {', '.join(c.id for c in blk)} failing",
                                  {"checks": [c.model_dump() for c in blk]})
            pol = checks_mod.gate_policy(d, self.shop())
            allow_unapproved_children = bool(pol and pol.gates.get("CHILD-DRAFTS") == "warn")
            if not allow_unapproved_children:
                unapp = self._unapproved_child_make_drafts(d)
                if unapp:
                    pns = ", ".join(f"{u['part_number']} ({u['status']})" for u in unapp[:6])
                    raise AsmConflict(
                        f"approval refused: {len(unapp)} linked child make part draft(s) not approved: {pns}",
                        {"unapproved_children": unapp},
                    )
            d.status, d.approved_by, d.approved_at = "approved", actor, now()
            d.approval_sha256 = approval_hash(d)
            self._save(d)
            self.audit(asm_id, actor, "approve", "status", "in_review", "approved", reason)
            return d

    def start_release(self, asm_id: str, who: str, backend_name: str = "mock", target: dict | None = None) -> str:
        from .model import approval_problems

        with self._asm_lock(asm_id):
            d, _ = self._get_versioned(asm_id)
            if d.status != "approved":
                raise AsmConflict(f"only an approved assembly is released; {asm_id} is {d.status}")
            probs = approval_problems(d)
            if probs:
                raise AsmConflict("release refused: " + "; ".join(probs))
            blk = checks_mod.blocking(d)
            if blk:
                raise AsmConflict(f"release refused: {', '.join(c.id for c in blk)} failing",
                                  {"checks": [c.model_dump() for c in blk]})
            waiting = sorted(set(d.release_after) - self.store.released_part_numbers(d.release_after))
            if waiting:
                raise AsmConflict("release order: release " + ", ".join(waiting) + " first (this assembly is "
                                  "released after them)")
            job = self.store.add_job(asm_id, backend_name, who, target=target)
            d.status = "releasing"
            self._save(d)
            self.audit(asm_id, who, "release_requested", "status", "approved", "releasing")
            return job

    def _claim_release_job(self, job_id: str) -> dict:
        job = self.store.get_job(job_id)
        with self.store._lock:
            db = self.store._db
            own_tx = not db.in_transaction
            if own_tx:
                db.execute("BEGIN IMMEDIATE")
            try:
                cur = db.execute(
                    "UPDATE jobs SET state=?, updated_at=? WHERE id=? AND state IN ('queued', 'pending')",
                    ("running", now(), job_id),
                )
                if cur.rowcount != 1:
                    row = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
                    st = row["state"] if row is not None else "missing"
                    raise AsmConflict(f"release job {job_id} cannot be claimed (state={st!r})")
                if own_tx:
                    db.execute("COMMIT")
            except BaseException:
                if own_tx and db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        return job

    def run_release(self, job_id: str, backend) -> dict:
        from .model import approval_problems
        from .release import AssemblyRelease, release as do_release

        job = self._claim_release_job(job_id)
        asm_id = job["draft_id"]
        pre_sha: str | None = None
        pre_mbom_json: str | None = None
        try:
            with self._asm_lock(asm_id):
                d = self.get(asm_id)
                if d.status != "releasing":
                    raise AsmConflict(f"assembly {asm_id} is {d.status!r}, expected 'releasing'")
                probs = approval_problems(d)
                if probs:
                    raise AsmConflict("release refused: " + "; ".join(probs))
                blk = checks_mod.blocking(d)
                if blk:
                    raise AsmConflict(f"release refused: {', '.join(c.id for c in blk)} failing")
                pre_sha = d.approval_sha256
                pre_mbom_json = d.mbom.model_dump_json()
            res = do_release(d, backend, self.shop())
        except Exception as e:  # noqa: BLE001 - reported on the job and cleaned up
            res = AssemblyRelease(assembly_id=asm_id, ok=False, error=f"{type(e).__name__}: {e}")
            with self._asm_lock(asm_id):
                try:
                    d_cur, loaded_at = self._get_versioned(asm_id)
                except AsmNotFound:
                    self.store.set_job(job_id, "failed", res.model_dump(mode="json"), res.error)
                    self.audit(asm_id, "system", "release_failed", "status", "releasing", "releasing", res.error)
                    return {"job_id": job_id, "result": res.model_dump(mode="json")}
                prev_status = d_cur.status
                if d_cur.status == "releasing":
                    d_cur.status = "approved" if not approval_problems(d_cur) else "in_review"
                    self._save(d_cur, expected_updated_at=loaded_at)
                self.store.set_job(job_id, "failed", res.model_dump(mode="json"), res.error)
                self.audit(asm_id, "system", "release_failed", "status", prev_status, d_cur.status, res.error)
            return {"job_id": job_id, "result": res.model_dump(mode="json")}

        with self._asm_lock(asm_id):
            d_cur, loaded_at = self._get_versioned(asm_id)
            stale_reason: str | None = None
            if d_cur.status != "releasing":
                stale_reason = f"stale approval state: status changed to {d_cur.status!r} during release"
            elif not pre_sha or not d_cur.approval_sha256 or d_cur.approval_sha256 != pre_sha:
                stale_reason = "stale approval: approval hash changed or was voided during release"
            elif d_cur.approval_sha256 != approval_hash(d_cur) or d_cur.mbom.model_dump_json() != pre_mbom_json:
                stale_reason = "stale approval: assembly content or MBOM changed during release"
            elif approval_problems(d_cur) or checks_mod.blocking(d_cur):
                stale_reason = "stale approval: approval checks no longer hold"

            if stale_reason:
                prev_status = d_cur.status
                if d_cur.status == "releasing":
                    d_cur.status = "in_review"
                    d_cur.approved_by = None
                    d_cur.approved_at = None
                    d_cur.approval_sha256 = None
                    self._save(d_cur, expected_updated_at=loaded_at)
                res.ok = False
                res.error = f"{res.error}; {stale_reason}" if res.error else stale_reason
                self.store.set_job(job_id, "failed", res.model_dump(mode="json"), res.error)
                self.audit(asm_id, "system", "release_failed", "status", prev_status, d_cur.status, res.error)
                return {"job_id": job_id, "result": res.model_dump(mode="json")}

            d_cur.status = "released" if res.ok else ("approved" if not approval_problems(d_cur) else "in_review")
            self._save(d_cur, expected_updated_at=loaded_at)
            self.store.set_job(job_id, "done" if res.ok else "failed", res.model_dump(mode="json"), res.error)
            self.audit(asm_id, "system", "released" if res.ok else "release_failed", "status", "releasing",
                       d_cur.status, None if res.ok else res.error)
        return {"job_id": job_id, "result": res.model_dump(mode="json")}

    def release(self, asm_id: str, who: str, backend, backend_name: str = "mock") -> dict:
        """Start and run a release in one call (scripts and tests)."""
        return self.run_release(self.start_release(asm_id, who, backend_name), backend)

    def last_release(self, asm_id: str) -> dict | None:
        return self.store.last_release(asm_id)

    # ------------------------------------------------------------ serials and travelers

    def add_serials(self, asm_id: str, who: str, serials: list[str] | None = None, count: int | None = None) -> AssemblyDraft:
        if serials is not None:
            if len(serials) == 0:
                raise AsmInvalid("serials list must not be empty")
            if len(serials) > MAX_SERIALS_PER_CALL:
                raise AsmInvalid(f"cannot create more than {MAX_SERIALS_PER_CALL} serials per call")
        elif count is not None:
            try:
                cnt = int(count)
            except (TypeError, ValueError):
                raise AsmInvalid("count must be a positive integer") from None
            if cnt <= 0 or cnt > MAX_SERIALS_PER_CALL:
                raise AsmInvalid(f"count must be between 1 and {MAX_SERIALS_PER_CALL}")
        with self._asm_lock(asm_id):
            d, _ = self._get_versioned(asm_id)
            if d.status not in ("approved", "released"):
                raise AsmConflict("serials are made from an approved MBOM")
            if not (d.approval_sha256 or "").strip() or d.approval_sha256 != approval_hash(d):
                raise AsmConflict("serials require a valid, non-empty approval hash (re-approve the assembly)")
            have_str = {s.serial for s in d.serials}
            have_int = {int(s.serial) for s in d.serials if s.serial.isdigit()}
            if serials is None:
                n = int(count) if count is not None else 1
                start = max(have_int or {0}) + 1
                raw_serials = [f"{i:03d}" for i in range(start, start + n)]
            else:
                raw_serials = list(serials)
            validated: list[str] = []
            seen_str: set[str] = set()
            seen_int: set[int] = set()
            for sn in raw_serials:
                clean = str(sn).strip()
                if not _SERIAL_RE.fullmatch(clean):
                    raise AsmInvalid(f"serial {clean!r} is not valid")
                if clean in have_str or clean in seen_str:
                    raise AsmInvalid(f"serial {clean!r} already exists or is duplicated")
                if clean.isdigit():
                    num = int(clean)
                    if num in have_int or num in seen_int:
                        raise AsmInvalid(f"serial {clean!r} collides numerically with an existing serial")
                    seen_int.add(num)
                seen_str.add(clean)
                validated.append(clean)
            ts = now()
            op_seqs = [str(o.seq) for o in d.ordered_ops()]
            units = [
                SerialUnit(
                    serial=sn,
                    mbom_sha256=d.approval_sha256,
                    created_at=ts,
                    created_by=who,
                    ops={s: OpSignoff() for s in op_seqs},
                )
                for sn in validated
            ]
            d.serials.extend(units)
            self._save(d)
            self.audit(asm_id, who, "serials", None, None, {"serials": validated})
            return d

    def signoff(
        self,
        asm_id: str,
        serial: str,
        seq: int,
        who: str,
        status: str,
        values: dict | None = None,
        ncr: str | None = None,
        note: str | None = None,
        actual_min: float | None = None,
        *,
        part_serial_lots: dict[str, str] | None = None,
        adhesive_batch: str | None = None,
        adhesive_expiry: str | None = None,
        ambient_temp_c: float | None = None,
        ambient_rh_pct: float | None = None,
        cure_log: str | None = None,
        witness_coupon_id: str | None = None,
        calibrated_tool_ids: list[str] | None = None,
        tech_signoff: str | None = None,
        qa_signoff: str | None = None,
    ) -> AssemblyDraft:
        if actual_min is not None:
            try:
                act_val = float(actual_min)
            except (TypeError, ValueError):
                raise AsmInvalid("actual_min must be a finite non-negative number") from None
            if not math.isfinite(act_val) or act_val < 0:
                raise AsmInvalid("actual_min must be a finite non-negative number")
            actual_min = round(act_val, 2)
        with self._asm_lock(asm_id):
            d, _ = self._get_versioned(asm_id)
            unit = next((s for s in d.serials if s.serial == serial), None)
            op = d.op(seq)
            if unit is None or op is None:
                raise AsmInvalid(f"no serial {serial}" if unit is None else f"no op {seq}")
            if status not in ("open", "done", "ncr"):
                raise AsmInvalid("status is open, done or ncr")
            if (
                not unit.mbom_sha256
                or not d.approval_sha256
                or unit.mbom_sha256 != d.approval_sha256
                or d.approval_sha256 != approval_hash(d)
            ):
                raise AsmConflict(
                    f"serial {serial} has a missing or stale approval hash; its traveler sign-off is closed"
                )
            values = {str(k): str(v) for k, v in (values or {}).items()}
            ips = {ip.id: ip for ip in op.inspection}
            unknown = set(values) - set(ips)
            if unknown:
                raise AsmInvalid(f"op {seq} has no inspection point {', '.join(sorted(unknown))}")
            out = [k for k, v in values.items() if ips[k].within(v) is False]
            unverified = [
                k for k, v in values.items()
                if ips[k].within(v) is None and (
                    ips[k].nominal is not None or v.strip().lower() in ("fail", "failed", "ng", "no", "reject")
                )
            ]
            out_all = list(dict.fromkeys([*out, *unverified]))
            ncr_clean = (ncr or "").strip() or None
            if status in ("done", "ncr"):
                missing = [k for k, ip in ips.items() if ip.nominal is not None and not values.get(k, "").strip()]
                if missing:
                    raise AsmInvalid(f"op {seq}: record {', '.join(missing)} before signing off")
                prior = [o.seq for o in d.ordered_ops() if o.seq < seq
                         and unit.ops.get(str(o.seq), OpSignoff()).status == "open"]
                if prior:
                    raise AsmInvalid(f"op {seq}: ops {', '.join(map(str, prior))} are not signed off yet")
            if status == "done" and out_all and not ncr_clean:
                raise AsmInvalid(
                    f"op {seq}: {', '.join(out_all)} out of limit or unverified; raise an NCR and give its number"
                )
            if status == "ncr" and not ncr_clean:
                raise AsmInvalid(f"op {seq}: status 'ncr' requires a non-empty NCR reference")
            prev = unit.ops.get(str(seq), OpSignoff())
            before = prev.model_dump()
            t_now = now()
            unit.ops[str(seq)] = OpSignoff(
                status=status,
                by=who if status != "open" else None,
                at=t_now if status != "open" else None,
                actual_min=actual_min if status != "open" else None,
                values=values,
                out_of_limit=out_all,
                ncr=ncr_clean,
                note=note,
                part_serial_lots={str(k): str(v) for k, v in (part_serial_lots or prev.part_serial_lots).items()},
                adhesive_batch=adhesive_batch if adhesive_batch is not None else prev.adhesive_batch,
                adhesive_expiry=adhesive_expiry if adhesive_expiry is not None else prev.adhesive_expiry,
                ambient_temp_c=ambient_temp_c if ambient_temp_c is not None else prev.ambient_temp_c,
                ambient_rh_pct=ambient_rh_pct if ambient_rh_pct is not None else prev.ambient_rh_pct,
                cure_log=cure_log if cure_log is not None else prev.cure_log,
                witness_coupon_id=witness_coupon_id if witness_coupon_id is not None else prev.witness_coupon_id,
                calibrated_tool_ids=list(calibrated_tool_ids) if calibrated_tool_ids is not None else list(prev.calibrated_tool_ids),
                tech_signoff=tech_signoff if tech_signoff is not None else (who if status != "open" else prev.tech_signoff),
                qa_signoff=qa_signoff if qa_signoff is not None else prev.qa_signoff,
            )
            self._save(d)
            self.audit(asm_id, who, "signoff", f"{serial}:{seq}", before, unit.ops[str(seq)].model_dump(), note)
            return d

    # ------------------------------------------------------------ preview traveler & kit-list helpers

    def preview_traveler_unit(self, d: AssemblyDraft, serial_label: str = "DRAFT-PREVIEW") -> SerialUnit:
        """Build a non-persistent preview SerialUnit for pre-approval DRAFT traveler rendering."""
        clean_label = _validate_serial_label(serial_label)
        return SerialUnit(
            serial=clean_label,
            mbom_sha256=(d.approval_sha256 or ""),
            created_at=d.created_at or now(),
            created_by="preview",
            ops={str(o.seq): OpSignoff() for o in d.ordered_ops()},
        )

    def preview_traveler_html(self, asm_id: str, *, serial_label: str = "DRAFT-PREVIEW") -> str:
        """Render a DRAFT-watermarked HTML preview traveler regardless of approval status."""
        from . import docs as docs_mod

        clean_label = _validate_serial_label(serial_label)
        d = self.get(asm_id)
        unit = self.preview_traveler_unit(d, serial_label=clean_label)
        return docs_mod.traveler_html(d, unit, self.shop(), draft_preview=True)

    def preview_traveler_pdf(self, asm_id: str, dest: str | Path, *, serial_label: str = "DRAFT-PREVIEW") -> Path:
        """Render a DRAFT-watermarked PDF preview traveler regardless of approval status."""
        from . import docs as docs_mod

        clean_label = _validate_serial_label(serial_label)
        d = self.get(asm_id)
        unit = self.preview_traveler_unit(d, serial_label=clean_label)
        return docs_mod.traveler_pdf(d, unit, dest, self.shop(), draft_preview=True)

    def kits_pick_list(self, asm_id: str, *, partner: str | None = None) -> list[dict]:
        """Return delta-fixture kitting sheets, optionally filtered by ``partner``."""
        d = self.get(asm_id)
        ks = draft_mod.kits(d)
        if partner is not None:
            p_low = partner.strip().lower()
            ks = [k for k in ks if (k.get("partner") or "").strip().lower() == p_low]
        return ks

    def kits_csv(self, asm_id: str, *, partner: str | None = None) -> str:
        """Export delta-fixture kit pick list as CSV (grouped by partner, op sequence)."""
        import csv
        import io

        ks = self.kits_pick_list(asm_id, partner=partner)
        buf = io.StringIO()
        cols = ["partner", "seq", "op_title", "work_center_id", "action", "find", "part_number",
                "revision", "description", "qty", "unit", "location", "lot_or_serial"]
        w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        for k in sorted(ks, key=lambda x: ((x.get("partner") or "Unassigned"), int(x.get("seq") or 0))):
            base = {
                "partner": _csv_cell(k.get("partner") or "Unassigned"),
                "seq": k.get("seq", ""),
                "op_title": _csv_cell(k.get("title") or ""),
                "work_center_id": _csv_cell(k.get("work_center_id") or ""),
                "lot_or_serial": "",
            }
            for r in (k.get("rows") or []):
                w.writerow({
                    **base,
                    "action": "pick",
                    "find": _csv_cell(r.get("find", "")),
                    "part_number": _csv_cell(r.get("part_number", "")),
                    "revision": _csv_cell(r.get("revision") or ""),
                    "description": _csv_cell(r.get("description") or ""),
                    "qty": r.get("qty", ""),
                    "unit": _csv_cell(r.get("unit") or ""),
                    "location": _csv_cell(r.get("location") or ""),
                })
            for fx in (k.get("fixtures_stage") or []):
                w.writerow({
                    **base,
                    "action": "stage_fixture",
                    "find": "FX+",
                    "part_number": _csv_cell(fx.get("part_number", "")),
                    "revision": "",
                    "description": _csv_cell(fx.get("description") or ""),
                    "qty": 1,
                    "unit": "ea",
                    "location": "tooling (stage)",
                })
            for fx in (k.get("fixtures_return") or []):
                w.writerow({
                    **base,
                    "action": "return_fixture",
                    "find": "FX-",
                    "part_number": _csv_cell(fx.get("part_number", "")),
                    "revision": "",
                    "description": _csv_cell(fx.get("description") or ""),
                    "qty": 1,
                    "unit": "ea",
                    "location": "tooling (return)",
                })
        return buf.getvalue()


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (s or "").lower()).strip("_")


def _safe(pn: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", pn)


def mesh_bounds_array(b) -> list:
    return [np.asarray(b[0]).tolist(), np.asarray(b[1]).tolist()]
