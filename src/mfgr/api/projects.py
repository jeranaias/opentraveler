"""Multi-project overview, per-project dashboards, and shop usage telemetry.

Routes (mounted by :func:`mfgr.api.app.create_app`, under both ``/`` and ``/api``):

    GET /projects                       all projects with counts, readiness dashboards, and global totals
    GET /projects/{project}/dashboard   single project's dashboard metrics (404 if unknown)

Strictly read-only: reads from ``draft_index``, ``drafts``, ``submissions``, ``assemblies``,
``jobs``, and ``audit`` without mutating SQLite or workspace files. Results are cached in
memory keyed by the store's monotonic change version so switching projects in the web UI
is instant even with hundreds of parts across many projects.
"""

from __future__ import annotations

import logging
import threading
import weakref
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any

from mfgr.api import ops
from mfgr.api.service import Service, drawing_checker_counts
from mfgr.assembly import checks as checks_mod
from mfgr.assembly.model import AssemblyDraft
from mfgr.model import Draft

log = logging.getLogger(__name__)

PROJECT_SORTS = ("name", "parts", "updated", "readiness", "decisions")


def drawing_accepted(gate: dict | None) -> bool:
    """True when a draft's drawing is accepted for release (passed checker gate, attached, or not required)."""
    if not gate:
        return False
    if gate.get("not_required") or gate.get("attached"):
        return True
    checker = gate.get("checker") or {}
    return not (gate.get("checks_failed") or ()) and checker.get("ok") is True


def _empty_bucket(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "parts": {
            "total": 0,
            "drafted": 0,
            "in_review": 0,
            "review": 0,
            "approved": 0,
            "releasing": 0,
            "released": 0,
            "failed": 0,
            "pending": 0,
            "decisions": 0,
            "questions": 0,
        },
        "drawings": {
            "total": 0,
            "accepted": 0,
            "attached": 0,
            "not_required": 0,
            "checking": 0,
            "pending": 0,
            "critical": 0,
            "major": 0,
        },
        "assemblies": {
            "total": 0,
            "drafted": 0,
            "in_review": 0,
            "approved": 0,
            "releasing": 0,
            "released": 0,
            "failed": 0,
            "other": 0,
            "ops": 0,
            "parts": 0,
            "checks_total": 0,
            "checks_passed": 0,
            "checks_waived": 0,
            "checks_failed": 0,
            "checks_blocking": 0,
            "open_questions": 0,
            "items": [],
        },
        "releases": {
            "total": 0,
            "released": 0,
            "refused": 0,
            "failed": 0,
            "in_progress": 0,
            "other": 0,
        },
        "shop": {
            "work_centers": [],
            "materials": [],
            "finishes": [],
            "families": [],
            "work_center_counts": {},
            "material_counts": {},
            "finish_counts": {},
        },
        "updated_at": None,
    }


def _parse_ts(val: str | None) -> datetime | None:
    if not val or not isinstance(val, str):
        return None
    s = val.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _ts_sort_key(val: str | None) -> tuple[int, datetime, str]:
    if not val:
        return (0, datetime.min.replace(tzinfo=timezone.utc), "")
    dt = _parse_ts(val)
    if dt is not None:
        return (2, dt, val)
    return (1, datetime.min.replace(tzinfo=timezone.utc), val)


def _bump_ts(bucket: dict[str, Any], ts: str | None) -> None:
    if not ts:
        return
    cur = bucket["updated_at"]
    if cur is None or _ts_sort_key(ts) > _ts_sort_key(cur):
        bucket["updated_at"] = ts


def _readiness_score(p: dict[str, Any]) -> float:
    """0..100 composite readiness score (parts approved/released, drawings accepted, assembly checks passed)."""
    scores: list[float] = []
    pt = p["parts"]["total"]
    if pt > 0:
        scores.append(100.0 * (p["parts"]["approved"] + p["parts"]["released"]) / pt)
        scores.append(100.0 * p["drawings"]["accepted"] / pt)
    at = p["assemblies"]["checks_total"]
    if at > 0:
        scores.append(100.0 * (p["assemblies"]["checks_passed"] + p["assemblies"]["checks_waived"]) / at)
    elif p["assemblies"]["total"] > 0:
        scores.append(100.0 if p["assemblies"]["checks_blocking"] == 0 else 0.0)
    return round(sum(scores) / len(scores), 1) if scores else 0.0


def _cache_key(svc: Service, asm_svc: Any = None) -> tuple:
    """Lightweight fingerprint that changes whenever drafts, assemblies, submissions, jobs, gate_cache, or audit change."""
    kv_rows = svc.store._q("SELECT value FROM kv WHERE key='version'")
    kv = int(kv_rows[0]["value"]) if kv_rows else 0
    dr_row = svc.store._q(
        "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), '') AS m, COALESCE(SUM(LENGTH(data)), 0) AS sz FROM drafts"
    )[0]
    di_row = svc.store._q("SELECT COUNT(*) AS n, COALESCE(MAX(indexed_at), '') AS m FROM draft_index")[0]
    sub_row = svc.store._q(
        "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), '') AS m,"
        " COALESCE(SUM(CASE WHEN state='pending' THEN 1 ELSE 0 END), 0) AS p,"
        " COALESCE(SUM(CASE WHEN state='running' THEN 1 ELSE 0 END), 0) AS r,"
        " COALESCE(SUM(CASE WHEN state='failed' THEN 1 ELSE 0 END), 0) AS f"
        " FROM submissions"
    )[0]
    job_row = svc.store._q(
        "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), '') AS m,"
        " COALESCE(SUM(CASE WHEN state='done' THEN 1 ELSE 0 END), 0) AS d,"
        " COALESCE(SUM(CASE WHEN state='failed' THEN 1 ELSE 0 END), 0) AS f,"
        " COALESCE(SUM(CASE WHEN state IN ('queued','running') THEN 1 ELSE 0 END), 0) AS p"
        " FROM jobs"
    )[0]
    aud_row = svc.store._q("SELECT COUNT(*) AS n, COALESCE(MAX(seq), 0) AS m FROM audit")[0]
    gc_row = svc.store._q(
        "SELECT COUNT(*) AS n, COALESCE(MAX(at), '') AS m, COALESCE(SUM(LENGTH(result)), 0) AS sz FROM gate_cache"
    )[0]
    asm_store = getattr(asm_svc, "store", None) if asm_svc is not None else svc.store
    has_asm = bool(
        asm_store is not None
        and asm_store._q("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assemblies'")
    )
    if has_asm:
        asm_row = asm_store._q(
            "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at), '') AS m, COALESCE(SUM(LENGTH(data)), 0) AS sz"
            " FROM assemblies"
        )[0]
        asm_sig = (int(asm_row["n"]), str(asm_row["m"] or ""), int(asm_row["sz"] or 0))
    else:
        asm_sig = (0, "", 0)
    return (
        kv,
        (int(dr_row["n"]), str(dr_row["m"] or ""), int(dr_row["sz"] or 0)),
        (int(di_row["n"]), str(di_row["m"] or "")),
        (int(sub_row["n"]), str(sub_row["m"] or ""), int(sub_row["p"]), int(sub_row["r"]), int(sub_row["f"])),
        (int(job_row["n"]), str(job_row["m"] or ""), int(job_row["d"]), int(job_row["f"]), int(job_row["p"])),
        (int(aud_row["n"]), int(aud_row["m"] or 0)),
        (int(gc_row["n"]), str(gc_row["m"] or ""), int(gc_row["sz"] or 0)),
        asm_sig,
    )


class _Cache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: weakref.WeakKeyDictionary[object, dict[str, Any]] = weakref.WeakKeyDictionary()
        self._fallback: dict[int, tuple[object, dict[str, Any]]] = {}

    def _slot(self, store: object) -> dict[str, Any]:
        with self._lock:
            try:
                slot = self._entries.get(store)
                if slot is None:
                    slot = {"lock": threading.Lock(), "key": None, "val": None}
                    self._entries[store] = slot
                return slot
            except TypeError:
                sid = id(store)
                hit = self._fallback.get(sid)
                if hit is not None and hit[0] is store:
                    return hit[1]
                if len(self._fallback) > 16:
                    self._fallback.clear()
                slot = {"lock": threading.Lock(), "key": None, "val": None}
                self._fallback[sid] = (store, slot)
                return slot

    def build_lock(self, store: object) -> threading.Lock:
        return self._slot(store)["lock"]

    def get(self, store: object, key: tuple) -> dict[str, Any] | None:
        slot = self._slot(store)
        with self._lock:
            if slot["key"] == key and slot["val"] is not None:
                return slot["val"]
            return None

    def put(self, store: object, key: tuple, val: dict[str, Any]) -> None:
        slot = self._slot(store)
        with self._lock:
            slot["key"] = key
            slot["val"] = val


_SNAPSHOT_CACHE = _Cache()


def _batch_fetch_drafts(store, ids: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if not ids:
        return out
    for i in range(0, len(ids), 400):
        chunk = ids[i : i + 400]
        marks = ",".join("?" * len(chunk))
        for r in store._q(f"SELECT id, data FROM drafts WHERE id IN ({marks})", tuple(chunk)):
            out[r["id"]] = r["data"]
    return out


def _build_snapshot(svc: Service, asm_svc) -> dict[str, Any]:
    """Compute per-project dashboards, global totals, and shop usage map in one pass."""
    totals = _empty_bucket("")
    buckets: dict[str, dict[str, Any]] = {}
    unassigned = {"parts": 0, "assemblies": 0, "releases": 0}

    # Shop usage across all projects: key -> {count, parts, assemblies, projects: set[str]}
    wc_use: dict[str, dict[str, Any]] = {}
    mat_use: dict[str, dict[str, Any]] = {}
    fin_use: dict[str, dict[str, Any]] = {}
    fam_use: dict[str, dict[str, Any]] = {}

    def _get(name: str) -> dict[str, Any]:
        if name not in buckets:
            buckets[name] = _empty_bucket(name)
        return buckets[name]

    def _track(tbl: dict[str, dict[str, Any]], key: str, proj: str, kind: str) -> None:
        k = (key or "").strip()
        if not k:
            return
        entry = tbl.setdefault(k, {"count": 0, "parts": 0, "assemblies": 0, "projects": set()})
        entry["count"] += 1
        entry[kind] += 1
        if proj:
            entry["projects"].add(proj)

    asm_store = getattr(asm_svc, "store", None) if asm_svc is not None else None
    with ExitStack() as stack:
        stack.enter_context(svc.store.tx())
        if asm_store is not None and asm_store is not svc.store:
            stack.enter_context(asm_store.tx())

        # 1. Drafts (from draft_index + batch-fetched Draft JSON for gate + shop usage)
        idx_rows = svc.store._q(
            "SELECT id, status, project, material, finish, family, decision_count, flag_count,"
            " question_count, updated_at, version FROM draft_index WHERE status != 'withdrawn'"
        )
        draft_blobs = _batch_fetch_drafts(svc.store, [r["id"] for r in idx_rows])
        for r in idx_rows:
            proj = (r["project"] or "").strip()
            targets = [totals]
            if proj:
                targets.append(_get(proj))
            else:
                unassigned["parts"] += 1

            status = r["status"] or "drafted"
            is_open = status in ("drafted", "in_review")
            dec_n = int(r["decision_count"] if r["decision_count"] is not None else (r["flag_count"] or 0))
            q_n = int(r["question_count"] or 0)
            ts = r["updated_at"]

            gate: dict[str, Any] | None = None
            wcs_for_draft: set[str] = set()
            mat_val = (r["material"] or "").strip()
            fin_val = (r["finish"] or "").strip()
            fam_val = (r["family"] or "").strip()
            raw_blob = draft_blobs.get(r["id"])
            if raw_blob:
                try:
                    d_obj = Draft.model_validate_json(raw_blob)
                    gate = svc.drawing_gate(d_obj, wait=None)
                    for op in d_obj.routing.operations:
                        if op.work_center_id:
                            wcs_for_draft.add(op.work_center_id)
                    if not mat_val and d_obj.part.material:
                        mat_val = d_obj.part.material.strip()
                    if not fin_val and d_obj.part.finish:
                        fin_val = d_obj.part.finish.strip()
                    if not fam_val and d_obj.routing.family:
                        fam_val = d_obj.routing.family.strip()
                except Exception as exc:  # noqa: BLE001 - corrupt/unreadable draft must not break dashboard
                    log.warning("projects: skipping unreadable draft %s (%s: %s)", r["id"], type(exc).__name__, exc)
                    gate = None

            crit, maj, _failed = drawing_checker_counts(gate)
            checker = (gate or {}).get("checker") or {}
            is_pending_gate = bool(checker.get("pending"))
            is_accepted = drawing_accepted(gate)
            is_attached = bool((gate or {}).get("attached"))
            is_not_req = bool((gate or {}).get("not_required"))

            for wc_id in wcs_for_draft:
                _track(wc_use, wc_id, proj, "parts")
            if mat_val:
                _track(mat_use, mat_val, proj, "parts")
            if fin_val:
                _track(fin_use, fin_val, proj, "parts")
            if fam_val:
                _track(fam_use, fam_val, proj, "parts")

            for b in targets:
                _bump_ts(b, ts)
                bp = b["parts"]
                bp["total"] += 1
                if status == "drafted":
                    bp["drafted"] += 1
                    bp["review"] += 1
                elif status == "in_review":
                    bp["in_review"] += 1
                    bp["review"] += 1
                elif status == "approved":
                    bp["approved"] += 1
                elif status == "releasing":
                    bp["approved"] += 1
                    bp["releasing"] += 1
                elif status == "released":
                    bp["released"] += 1
                elif status == "failed":
                    bp["failed"] += 1
                if is_open:
                    bp["decisions"] += dec_n
                    bp["questions"] += q_n

                bd = b["drawings"]
                bd["total"] += 1
                if is_accepted:
                    bd["accepted"] += 1
                elif is_pending_gate:
                    bd["pending"] += 1
                else:
                    bd["checking"] += 1
                if is_attached:
                    bd["attached"] += 1
                if is_not_req:
                    bd["not_required"] += 1
                bd["critical"] += crit
                bd["major"] += maj

                bs = b["shop"]
                for wc_id in wcs_for_draft:
                    bs["work_center_counts"][wc_id] = bs["work_center_counts"].get(wc_id, 0) + 1
                if mat_val:
                    bs["material_counts"][mat_val] = bs["material_counts"].get(mat_val, 0) + 1
                if fin_val:
                    bs["finish_counts"][fin_val] = bs["finish_counts"].get(fin_val, 0) + 1
                if fam_val and fam_val not in bs["families"]:
                    bs["families"].append(fam_val)

        # 2. Pending / failed submissions
        for r in svc.store._q("SELECT state, part, created_at FROM submissions WHERE state != 'done'"):
            try:
                s = svc.store._sub_row(r)
            except Exception as exc:  # noqa: BLE001 - corrupt submission must not abort overview
                log.warning("projects: skipping unreadable submission (%s: %s)", type(exc).__name__, exc)
                continue
            proj = ((s.get("part") or {}).get("project") or "").strip()
            targets = [totals]
            if proj:
                targets.append(_get(proj))
            else:
                unassigned["parts"] += 1
            for b in targets:
                b["parts"]["pending"] += 1
                _bump_ts(b, s.get("created_at"))

        # 3. Assemblies
        if asm_store is not None and asm_store._q(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='assemblies'"
        ):
            for r in asm_store._q("SELECT id, data, updated_at FROM assemblies ORDER BY created_at DESC"):
                try:
                    d = AssemblyDraft.model_validate_json(r["data"])
                except Exception as exc:  # noqa: BLE001
                    log.warning("projects: skipping unreadable assembly %s (%s)", r["id"], exc)
                    continue
                proj = (d.project or "").strip()
                targets = [totals]
                if proj:
                    targets.append(_get(proj))
                else:
                    unassigned["assemblies"] += 1

                blocking = len(checks_mod.blocking(d))
                chk_total = len(d.checks)
                chk_passed = sum(1 for c in d.checks if c.ok)
                chk_waived = sum(1 for c in d.checks if not c.ok and getattr(c, "waived", False))
                chk_failed = sum(1 for c in d.checks if not c.ok and not getattr(c, "waived", False))
                open_q = len(d.open_questions())
                root_item = d.mbom.items.get(d.root)
                item_summary = {
                    "id": d.id,
                    "root": d.root,
                    "revision": d.revision,
                    "description": root_item.description if root_item else "",
                    "project": d.project,
                    "status": d.status,
                    "ops": len(d.operations),
                    "parts": len(d.mbom.lines),
                    "open_questions": open_q,
                    "checks_total": chk_total,
                    "checks_passed": chk_passed,
                    "checks_waived": chk_waived,
                    "checks_failed": blocking,
                    "checks_unwaived_failed": chk_failed,
                    "updated_at": r["updated_at"],
                    "checks": [
                        {
                            "id": c.id,
                            "name": c.name,
                            "ok": bool(c.ok),
                            "waived": bool(getattr(c, "waived", False)),
                            "severity": c.severity,
                            "findings": len(c.findings or ()),
                        }
                        for c in d.checks
                    ],
                }

                asm_wcs = {op.work_center_id for op in d.operations if op.work_center_id}
                for wc_id in asm_wcs:
                    _track(wc_use, wc_id, proj, "assemblies")

                for b in targets:
                    _bump_ts(b, r["updated_at"])
                    ba = b["assemblies"]
                    ba["total"] += 1
                    if d.status in ("drafted", "in_review", "approved", "releasing", "released", "failed"):
                        ba[d.status] += 1
                    else:
                        ba["other"] += 1
                    ba["ops"] += len(d.operations)
                    ba["parts"] += len(d.mbom.lines)
                    ba["checks_total"] += chk_total
                    ba["checks_passed"] += chk_passed
                    ba["checks_waived"] += chk_waived
                    ba["checks_failed"] += chk_failed
                    ba["checks_blocking"] += blocking
                    ba["open_questions"] += open_q
                    ba["items"].append(item_summary)
                    for wc_id in asm_wcs:
                        b["shop"]["work_center_counts"][wc_id] = b["shop"]["work_center_counts"].get(wc_id, 0) + 1

        # 4. Releases
        for rec in ops.release_records(svc):
            proj = (rec.get("project") or "").strip()
            targets = [totals]
            if proj:
                targets.append(_get(proj))
            else:
                unassigned["releases"] += 1
            res = rec.get("result") or "failed"
            for b in targets:
                br = b["releases"]
                br["total"] += 1
                if res in ("released", "refused", "failed", "in_progress"):
                    br[res] += 1
                else:
                    br["other"] += 1
                _bump_ts(b, rec.get("requested_at"))

    # Finalize sorted lists & readiness scores
    for b in [totals, *buckets.values()]:
        bs = b["shop"]
        bs["work_centers"] = sorted(bs["work_center_counts"])
        bs["materials"] = sorted(bs["material_counts"])
        bs["finishes"] = sorted(bs["finish_counts"])
        bs["families"] = sorted(bs["families"])
        b["readiness_pct"] = _readiness_score(b)

    def _ser_usage(tbl: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return {
            k: {
                "count": v["count"],
                "parts": v["parts"],
                "assemblies": v["assemblies"],
                "projects": sorted(v["projects"]),
            }
            for k, v in sorted(tbl.items())
        }

    return {
        "buckets": buckets,
        "totals": totals,
        "unassigned": unassigned,
        "usage": {
            "work_centers": _ser_usage(wc_use),
            "materials": _ser_usage(mat_use),
            "finishes": _ser_usage(fin_use),
            "families": _ser_usage(fam_use),
        },
    }


def get_snapshot(svc: Service, asm_svc) -> dict[str, Any]:
    with _SNAPSHOT_CACHE.build_lock(svc.store):
        key_before = _cache_key(svc, asm_svc)
        hit = _SNAPSHOT_CACHE.get(svc.store, key_before)
        if hit is not None:
            return hit
        snap = _build_snapshot(svc, asm_svc)
        key_after = _cache_key(svc, asm_svc)
        if key_after == key_before:
            _SNAPSHOT_CACHE.put(svc.store, key_after, snap)
        return snap


def projects_overview(
    svc: Service,
    asm_svc,
    *,
    project: str | None = None,
    sort: str = "name",
    q: str | None = None,
) -> dict[str, Any]:
    """Return all project dashboards, global totals, and optional single-project selection."""
    snap = get_snapshot(svc, asm_svc)
    items = list(snap["buckets"].values())
    if q and q.strip():
        words = q.strip().lower().split()
        items = [p for p in items if all(w in p["name"].lower() for w in words)]

    if sort == "parts":
        items.sort(key=lambda p: (-p["parts"]["total"], p["name"].lower()))
    elif sort == "updated":
        items.sort(key=lambda p: p["name"].lower())
        items.sort(key=lambda p: _ts_sort_key(p["updated_at"]), reverse=True)
    elif sort == "readiness":
        items.sort(key=lambda p: (-p["readiness_pct"], p["name"].lower()))
    elif sort == "decisions":
        items.sort(key=lambda p: (-p["parts"]["decisions"], p["name"].lower()))
    else:
        items.sort(key=lambda p: p["name"].lower())

    sel = snap["buckets"].get(project.strip()) if project and project.strip() else None
    return {
        "projects": items,
        "totals": snap["totals"],
        "unassigned": snap["unassigned"],
        "selected": sel,
        "count": len(items),
    }


def shop_usage(svc: Service, asm_svc, *, project: str | None = None) -> dict[str, Any]:
    """Shop work-center, material, finish, and family usage across all projects or one project."""
    snap = get_snapshot(svc, asm_svc)
    proj = (project or "").strip() or None
    projects = sorted(snap["buckets"].keys())
    if proj is None:
        return {
            "project": None,
            "projects": projects,
            **snap["usage"],
        }

    def _filter_tbl(tbl: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for k, v in tbl.items():
            if proj in v["projects"]:
                out[k] = v
        return out

    bucket = snap["buckets"].get(proj)
    wc_counts = bucket["shop"]["work_center_counts"] if bucket else {}
    mat_counts = bucket["shop"]["material_counts"] if bucket else {}
    fin_counts = bucket["shop"]["finish_counts"] if bucket else {}
    out_wc = {
        k: {**v, "project_count": wc_counts.get(k, 0)}
        for k, v in _filter_tbl(snap["usage"]["work_centers"]).items()
    }
    out_mat = {
        k: {**v, "project_count": mat_counts.get(k, 0)}
        for k, v in _filter_tbl(snap["usage"]["materials"]).items()
    }
    out_fin = {
        k: {**v, "project_count": fin_counts.get(k, 0)}
        for k, v in _filter_tbl(snap["usage"]["finishes"]).items()
    }
    return {
        "project": proj,
        "projects": projects,
        "work_centers": out_wc,
        "materials": out_mat,
        "finishes": out_fin,
        "families": _filter_tbl(snap["usage"]["families"]),
    }
