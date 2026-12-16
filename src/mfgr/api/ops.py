"""Operations views: the release register, the Carbon connection and who may approve.

Routes (mounted by :func:`mfgr.api.app.create_app`, behind the same identity check):

``GET /releases``            every release attempt across parts, newest first
``GET /releases.csv``        the same rows as CSV, for audits
``GET /settings/connection`` Carbon connection from server config (secrets never leave)
``POST /settings/connection/test``     a read-only call against Carbon (list work centers)
``POST /settings/connection/mapping``  shop work centers and materials against the mapping
``GET /settings/people``     auth mode, who may approve, names seen in the audit trail

The four settings routes are admin routes: they need the ``approver`` role and answer
403 to anyone else (a reviewer, or a request with no identity at all). Nothing is read,
no Carbon call is made and no mapping or roster is disclosed before that check.

Every release row is built from stored records only: the release job (who asked, when,
the Carbon result), the append-only audit trail (who approved, when, the signed content
hash) and refusals recorded when a release request was turned down. Nothing is sampled
or seeded; with no jobs and no refusals the register is empty.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from mfgr.api import auth
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.api.carbon import redact_error
from mfgr.api.store import NotFound, now

log = logging.getLogger(__name__)

#: audit action written when a release request is refused before a job exists
REFUSED_ACTION = "release_refused"
#: prefix of the release flag written when the approver released without the drawing
WITHHELD_PREFIX = "drawing: not released"
DEFAULT_RELEASES_LIMIT = 200
MAX_RELEASES_LIMIT = 500
MAX_TOOL_PAGES = 200


# ---------------------------------------------------------------- release register

#: an error text that reports an exception: "[step: ]SomeError: ..."
_EXC = re.compile(r"^(?:\w+: )?[A-Z]\w*(?:Error|Exception|Exhausted|Timeout|Fault|Failure)")


def _parse_ts(val: Any) -> datetime | None:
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


def _ts_gt(a: Any, b: Any) -> bool:
    da, db = _parse_ts(a), _parse_ts(b)
    if da is not None and db is not None:
        return da > db
    return str(a or "") > str(b or "")


def _ts_eq(a: Any, b: Any) -> bool:
    da, db = _parse_ts(a), _parse_ts(b)
    if da is not None and db is not None:
        return da == db
    return (a or "") == (b or "")


def record_refusal(svc, draft_id: str, actor: Identity | str, reason: str) -> None:
    """Write a refused release request to the audit trail (append-only)."""
    try:
        svc.store.get_draft(draft_id)
    except NotFound:
        return
    user = getattr(actor, "user", None) if isinstance(actor, Identity) else actor
    stamp = None
    stamp_fn = getattr(actor, "stamp", None)
    if callable(stamp_fn):
        try:
            stamp = stamp_fn()
        except Exception as exc:  # noqa: BLE001 - still record the refusal without auth metadata
            log.warning("record_refusal: actor stamp failed (%s: %s)", type(exc).__name__, exc)
    target: dict[str, Any] = {}
    carbon = getattr(svc, "carbon", None)
    target_fn = getattr(carbon, "target", None)
    if callable(target_fn):
        try:
            target = dict(target_fn() or {})
        except Exception as exc:  # noqa: BLE001 - still record the refusal without target metadata
            log.warning("record_refusal: carbon target failed (%s: %s)", type(exc).__name__, exc)
    svc.store.audit(draft_id, str(user or "unknown"), REFUSED_ACTION, "status", None,
                    {"target": target}, reason=reason, auth=stamp)


def _approval_before(trail: list[dict], at: str) -> dict:
    """The approval in force at ``at``: the last ``approve`` row at or before it, with the
    ``sign`` row (content hash) and any ``release_without_drawing`` row written with it."""
    ordered = [
        row
        for _, row in sorted(
            enumerate(trail or []),
            key=lambda it: (
                _parse_ts(it[1].get("at")) or datetime.min.replace(tzinfo=timezone.utc),
                str(it[1].get("at") or ""),
                it[0],
            ),
        )
    ]
    appr: dict[str, Any] = {}
    for row in ordered:
        row_at = row.get("at")
        if _ts_gt(row_at, at):
            break
        action = row.get("action")
        if action == "approve":
            auth_info = row.get("auth") if isinstance(row.get("auth"), dict) else {}
            appr = {"approved_by": row.get("actor"), "approved_at": row_at,
                    "auth_mode": auth_info.get("mode"), "content_sha256": None,
                    "without_drawing": None}
        elif action == "sign" and appr and _ts_eq(row_at, appr.get("approved_at")):
            appr["content_sha256"] = row.get("new")
        elif action == "release_without_drawing" and appr and _ts_eq(row_at, appr.get("approved_at")):
            appr["without_drawing"] = row.get("reason") or "released without the drawing"
        elif action in ("approval_revoked", "approval_void"):
            appr = {}
    return appr


def _doc_kind(name: str) -> str:
    n = name.lower()
    if n.endswith(".step") or n.endswith(".stp"):
        return "STEP"
    if n.endswith(".pdf"):
        return "drawing PDF"
    if n.endswith(".dxf"):
        return "drawing DXF"
    return "file"


def _attachments(result: dict | None, backend: str, appr: dict, state: str) -> dict:
    """What went to Carbon with the release, from the job's recorded result."""
    result = result or {}
    warnings = [str(w) for w in result.get("warnings") or []]
    docs = result.get("documents")
    files = [{"name": n, "kind": _doc_kind(n), "bytes": b} for n, b in sorted((docs or {}).items())]
    withheld = next((w for w in warnings if w.startswith(WITHHELD_PREFIX)), None)
    reason = None
    if withheld:
        reason = withheld.split(";", 1)[1].strip() if ";" in withheld else withheld
    elif appr.get("without_drawing"):
        reason = appr["without_drawing"]
    notes = [w.split(":", 1)[1].strip() for w in warnings if w.startswith("documents:")]
    has_drawing = any(f["kind"].startswith("drawing") for f in files)
    if reason:
        drawing = f"drawing withheld: {reason}"
    elif has_drawing:
        drawing = "attached"
    elif docs is None:
        if state in ("queued", "running"):
            drawing = "release in progress"
        elif backend == "mock":
            drawing = "not attached: the mock backend keeps no files"
        elif result.get("error"):
            drawing = "not attached: the release stopped before the file step"
        else:
            drawing = "not attached: this backend has no file step"
    else:
        drawing = "not attached" + (f": {notes[0]}" if notes else "")
    return {"files": files, "drawing": drawing, "drawing_withheld": reason, "notes": notes}


def _links(app_url: str | None, carbon: dict) -> dict:
    """Links into the Carbon web app (part details and make method). Carbon's address for an
    inspection plan is not linked: it is not a stable route we know."""
    item, mm = carbon.get("item_id"), carbon.get("make_method_id")
    if not app_url or not item:
        return {"part": None, "make_method": None, "inspection_plan": None}
    base = app_url.rstrip("/")
    return {"part": f"{base}/x/part/{item}/details",
            "make_method": f"{base}/x/part/{item}/make/{mm}" if mm else None,
            "inspection_plan": None}


def _outcome(job: dict) -> tuple[str, str | None]:
    """released | refused | failed | in_progress, and the reason or error."""
    state, res = job["state"], job.get("result") or {}
    if state in ("queued", "running"):
        return "in_progress", None
    if state == "done" and res.get("ok", True) and not res.get("readback_diff"):
        return "released", None
    err = job.get("error") or res.get("error") or "release failed"
    # the release refused itself (preflight) before the first Carbon call: nothing was written.
    # An exception (connection, Carbon error) is reported as "<step>: <Type>: ..." and is a failure.
    if (res and not res.get("calls") and not res.get("carbon_item_id") and res.get("error")
            and not _EXC.match(str(res["error"]))):
        return "refused", err
    return "failed", err


def _draft_info(svc, cache: dict, draft_id: str, *, include_trail: bool = True) -> dict:
    if draft_id not in cache:
        try:
            d = svc.store.get_draft(draft_id)
            meta = svc.store.draft_meta(draft_id)
            cache[draft_id] = {"part_number": d.part.part_number, "part_revision": d.part.revision,
                               "description": d.part.description, "project": d.part.project,
                               "draft_revision": meta["revision"], "trail": None}
        except NotFound:
            cache[draft_id] = {"part_number": None, "part_revision": None, "description": "",
                               "project": None, "draft_revision": None, "trail": []}
    entry = cache[draft_id]
    if include_trail and entry["trail"] is None:
        entry["trail"] = svc.store.audit_trail(draft_id)
    return entry


def _build_job_record(svc, cache: dict, job: dict) -> dict:
    info = _draft_info(svc, cache, job["draft_id"], include_trail=True)
    appr = _approval_before(info["trail"], job["created_at"])
    res = job.get("result") or {}
    result, reason = _outcome(job)
    target = job.get("target") or {}
    carbon = {"item_id": res.get("carbon_item_id"), "make_method_id": res.get("carbon_make_method_id"),
              "inspection_plan_id": res.get("carbon_inspection_plan_id"),
              "operations": len(res.get("carbon_operation_ids") or [])}
    return {
        "id": job["id"], "job_id": job["id"], "draft_id": job["draft_id"],
        "part_number": info["part_number"], "part_revision": info["part_revision"],
        "description": info["description"], "project": info["project"],
        "draft_revision": info["draft_revision"],
        "requested_by": job["requested_by"], "requested_at": job["created_at"],
        "approved_by": appr.get("approved_by"), "approved_at": appr.get("approved_at"),
        "approval_auth": appr.get("auth_mode"), "content_sha256": appr.get("content_sha256"),
        "released_at": job["updated_at"] if result == "released" else None,
        "finished_at": None if result == "in_progress" else job["updated_at"],
        "target": {"backend": target.get("backend") or job["backend"],
                   "instance": target.get("instance"), "app_url": target.get("app_url"),
                   "recorded": bool(target)},
        "carbon": carbon, "links": _links(target.get("app_url"), carbon),
        "result": result, "reason": reason, "state": job["state"],
        "readback_diff": list(res.get("readback_diff") or []),
        "warnings": [w for w in res.get("warnings") or [] if not str(w).startswith(WITHHELD_PREFIX)],
        "attachments": _attachments(res, target.get("backend") or job["backend"], appr, job["state"]),
    }


def _build_refusal_record(svc, cache: dict, row: dict) -> dict:
    info = _draft_info(svc, cache, row["draft_id"], include_trail=True)
    appr = _approval_before(info["trail"], row["at"])
    target = (row.get("new") or {}).get("target") or {}
    carbon = {"item_id": None, "make_method_id": None, "inspection_plan_id": None, "operations": 0}
    return {
        "id": f"refused-{row['seq']}", "job_id": None, "draft_id": row["draft_id"],
        "part_number": info["part_number"], "part_revision": info["part_revision"],
        "description": info["description"], "project": info["project"],
        "draft_revision": info["draft_revision"],
        "requested_by": row["actor"], "requested_at": row["at"],
        "approved_by": appr.get("approved_by"), "approved_at": appr.get("approved_at"),
        "approval_auth": appr.get("auth_mode"), "content_sha256": appr.get("content_sha256"),
        "released_at": None, "finished_at": row["at"],
        "target": {"backend": target.get("backend"), "instance": target.get("instance"),
                   "app_url": target.get("app_url"), "recorded": bool(target)},
        "carbon": carbon, "links": _links(None, carbon),
        "result": "refused", "reason": row.get("reason") or "release refused", "state": "refused",
        "readback_diff": [], "warnings": [],
        "attachments": {"files": [], "drawing": "not attached: the release was refused",
                        "drawing_withheld": None, "notes": []},
    }


def _release_candidates(svc) -> list[tuple[str, str, str, dict]]:
    cands: list[tuple[str, str, str, dict]] = []
    for job in svc.store.list_jobs():
        cands.append((job.get("created_at") or "", str(job["id"]), "job", job))
    for row in svc.store.audit_rows((REFUSED_ACTION,)):
        rid = f"refused-{row['seq']}"
        cands.append((row.get("at") or "", rid, "refusal", row))
    cands.sort(key=lambda c: (c[0], c[1]), reverse=True)
    return cands


def _encode_rel_cursor(offset: int) -> str:
    raw = json.dumps({"offset": offset}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_rel_cursor(cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
        off = int(data["offset"])
        if off < 0:
            raise ValueError("negative offset")
        return off
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("invalid release cursor") from exc


def release_records(svc, *, limit: int | None = None, offset: int = 0) -> list[dict]:
    """Every release attempt, newest first: release jobs plus refused requests."""
    cands = _release_candidates(svc)
    if offset:
        cands = cands[offset:]
    if limit is not None:
        cands = cands[:limit]
    cache: dict[str, dict] = {}
    out: list[dict] = []
    for _, _, kind, payload in cands:
        if kind == "job":
            out.append(_build_job_record(svc, cache, payload))
        else:
            out.append(_build_refusal_record(svc, cache, payload))
    return out


def release_page(
    svc,
    *,
    part: str | None = None,
    approver: str | None = None,
    result: str | None = None,
    project: str | None = None,
    q: str | None = None,
    sort: str = "requested",
    limit: int | None = None,
    cursor: str | None = None,
) -> dict:
    """Paginated release register view with lazy draft/audit hydration."""
    eff_limit = DEFAULT_RELEASES_LIMIT if limit is None else int(limit)
    if not 1 <= eff_limit <= MAX_RELEASES_LIMIT:
        raise HTTPException(422, f"limit must be between 1 and {MAX_RELEASES_LIMIT}")
    offset = 0
    if cursor:
        try:
            offset = _decode_rel_cursor(cursor)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    cands = _release_candidates(svc)
    total = len(cands)
    has_filters = any((part, approver, result, project, q))
    if not has_filters and sort == "requested":
        window = cands[offset : offset + eff_limit]
        cache: dict[str, dict] = {}
        shown = [
            _build_job_record(svc, cache, p) if k == "job" else _build_refusal_record(svc, cache, p)
            for _, _, k, p in window
        ]
        nxt = _encode_rel_cursor(offset + eff_limit) if offset + eff_limit < total else None
        return {"releases": shown, "total": total, "filtered_total": total, "next_cursor": nxt}

    # Filtered path still skips hydrating records that obviously mismatch result filter.
    cache = {}
    filtered_cands = cands
    if result and not any((part, approver, project, q)):
        want_res = result.strip().casefold()
        kept: list[tuple[str, str, str, dict]] = []
        for c in cands:
            kind, payload = c[2], c[3]
            cand_res = "refused" if kind == "refusal" else _outcome(payload)[0]
            if cand_res == want_res:
                kept.append(c)
        filtered_cands = kept
    if not any((part, approver, project, q)) and sort == "requested":
        window = filtered_cands[offset : offset + eff_limit]
        shown = [
            _build_job_record(svc, cache, p) if k == "job" else _build_refusal_record(svc, cache, p)
            for _, _, k, p in window
        ]
        nxt = _encode_rel_cursor(offset + eff_limit) if offset + eff_limit < len(filtered_cands) else None
        return {"releases": shown, "total": total, "filtered_total": len(filtered_cands), "next_cursor": nxt}

    rows = [
        _build_job_record(svc, cache, p) if k == "job" else _build_refusal_record(svc, cache, p)
        for _, _, k, p in filtered_cands
    ]
    matched = filter_records(rows, part, approver, result, project=project, q=q, sort=sort)
    shown = matched[offset : offset + eff_limit]
    nxt = _encode_rel_cursor(offset + eff_limit) if offset + eff_limit < len(matched) else None
    return {"releases": shown, "total": total, "filtered_total": len(matched), "next_cursor": nxt}


def filter_records(rows: list[dict], part: str | None = None, approver: str | None = None,
                   result: str | None = None, project: str | None = None,
                   q: str | None = None, sort: str = "requested") -> list[dict]:
    p, a, r = ((x or "").strip().casefold() for x in (part, approver, result))
    proj = (project or "").strip()
    words = (q or "").strip().casefold().split()
    out = [x for x in rows
           if (not p or p in (x["part_number"] or "").casefold())
           and (not a or a == (x["approved_by"] or "").casefold())
           and (not r or r == x["result"])
           and (not proj or (x.get("project") or "").strip() == proj)
           and (not words or all(
               w in " ".join(str(v or "") for v in (
                   x.get("part_number"), x.get("description"), x.get("project"),
                   x.get("approved_by"), x.get("requested_by"), x.get("reason"),
               )).casefold()
               for w in words
           ))]
    if sort == "project":
        out.sort(key=lambda x: ((x.get("project") or "").casefold(), (x.get("part_number") or "").casefold(), x["id"]))
    elif sort == "part":
        out.sort(key=lambda x: ((x.get("part_number") or "").casefold(), x["id"]))
    elif sort == "result":
        out.sort(key=lambda x: (x.get("result") or "", x.get("requested_at") or ""), reverse=False)
    else:
        out.sort(key=lambda x: (x.get("requested_at") or "", x["id"]), reverse=True)
    return out


CSV_COLUMNS = ["part_number", "part_revision", "project", "draft_id", "draft_revision", "approved_by", "approved_at",
               "approval_auth", "content_sha256", "requested_by", "requested_at", "released_at", "result",
               "reason", "backend", "instance", "carbon_item_id", "carbon_make_method_id",
               "carbon_inspection_plan_id", "carbon_operations", "files", "drawing", "readback_diff",
               "warnings", "job_id"]


def _cell(v: Any) -> str:
    """CSV cell text; a leading = + - @ or control character is quoted so a spreadsheet
    shows it as text instead of running it."""
    s = "" if v is None else str(v)
    if s and (s[0] in "=+-@" or s[0] in "\t\r\n"):
        s = "'" + s
    return s


def records_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_COLUMNS)
    for x in rows:
        flat = {**x, "backend": x["target"]["backend"], "instance": x["target"]["instance"],
                "carbon_item_id": x["carbon"]["item_id"], "carbon_make_method_id": x["carbon"]["make_method_id"],
                "carbon_inspection_plan_id": x["carbon"]["inspection_plan_id"],
                "carbon_operations": x["carbon"]["operations"],
                "files": "; ".join(f"{f['name']} ({f['bytes']} B)" for f in x["attachments"]["files"]),
                "drawing": x["attachments"]["drawing"], "readback_diff": "; ".join(x["readback_diff"]),
                "warnings": "; ".join(x["warnings"])}
        w.writerow([_cell(flat.get(c)) for c in CSV_COLUMNS])
    return buf.getvalue()


# ---------------------------------------------------------------- connection

def _shop_state(svc) -> dict:
    """Is the shop configured? Read through the shop file loader (mfgr.shopconf), the same
    file drafting, the Shop page and the Carbon release use. Configured means: the server
    points at a shop file (MFGR_SHOP_CONFIG), the shop was changed on the Shop page or by an
    import (an audit row), or the file names its own shop. The seed written on first use is
    the demo shop, not a configured one."""
    shop_file = getattr(svc, "shop_file", None)
    own_loader = shop_file is not None and getattr(svc.stages.shop, "__self__", None) is shop_file
    try:
        shop = shop_file.load() if own_loader else svc.stages.shop()
    except Exception as e:  # noqa: BLE001 - reported, not raised
        return {"configured": False, "source": "error", "error": f"{type(e).__name__}: {e}",
                "name": None, "work_centers": 0, "materials": 0}
    try:
        from mfgr.routing.shop import demo_shop

        own_name = shop.name != demo_shop().name
    except Exception:  # noqa: BLE001
        own_name = True
    explicit = bool((os.environ.get("MFGR_SHOP_CONFIG") or "").strip())
    edited = False
    store = getattr(svc, "store", None)
    if store is not None:
        from mfgr.api.shop import SHOP_ID

        try:
            edited = bool(store.audit_trail(SHOP_ID))
        except Exception:  # noqa: BLE001 - no audit table yet is "not edited"
            edited = False
    configured = explicit or edited or own_name
    return {"configured": configured, "source": "config" if configured else "demo", "name": shop.name,
            "work_centers": len(shop.work_centers), "materials": len(shop.materials)}


def _mapping_state() -> dict:
    path = os.environ.get("MFGR_CARBON_MAPPING")
    return {"file_set": bool(path), "file": os.path.basename(path) if path else None}


def connection_status(svc, last_test: dict | None) -> dict:
    cfg = svc.carbon
    return {
        "carbon": {"backend": cfg.backend, "instance": cfg.instance(), "app_url": cfg.web_url(),
                   "api_key_set": bool(cfg.api_key), "db_url_set": bool(cfg.db_url),
                   "is_mock": cfg.backend == "mock", "mapping": _mapping_state(),
                   "env": ["CARBON_BACKEND", "CARBON_API_URL", "CARBON_API_KEY", "CARBON_DB_URL",
                           "CARBON_APP_URL", "MFGR_CARBON_MAPPING"]},
        "last_test": last_test,
        "shop": _shop_state(svc),
        "onshape": {"planned": True, "enabled": False, "note": "Planned: drawings in Onshape"},
    }


def _redact(text: str, cfg) -> str:
    if not text:
        return ""
    out = redact_error(text, cfg)
    for secret in (getattr(cfg, "api_key", None), getattr(cfg, "db_url", None)):
        if secret:
            for variant in {secret, unquote(secret), quote(secret, safe="")}:
                if variant and variant in out:
                    out = out.replace(variant, "[redacted]")
    return out


def carbon_work_centers(backend) -> list[dict] | None:
    """Work centers as Carbon lists them (read-only), or None when the backend cannot list them."""
    call = getattr(backend, "call", None)
    if callable(call):  # HttpBackend
        from mfgr.carbon.http_backend import _rows

        return [{"id": r.get("id"), "name": r.get("name")} for r in _rows(call("resources/getWorkCentersList"))]
    q = getattr(backend, "_q", None)
    company = getattr(backend, "company_id", None)
    if callable(q) and company:  # DbBackend
        rows = q('SELECT "id", "name" FROM "workCenter" WHERE "companyId" = %s ORDER BY "name"', (company,))
        return [{"id": r["id"], "name": r["name"]} for r in rows]
    lister = getattr(backend, "list_work_centers", None)
    if callable(lister):
        return [dict(r) for r in lister()]
    return None


def carbon_tools(backend) -> set[str] | None:
    """Readable ids (with and without revision) of the active Tool items Carbon has, or None
    when the backend cannot list them."""
    call = getattr(backend, "call", None)
    if callable(call):  # HttpBackend
        from mfgr.carbon.http_backend import GetToolsArgs, _rows

        out: set[str] = set()
        offset, page = 0, 100
        prev_sig: tuple[Any, ...] | None = None
        for _ in range(MAX_TOOL_PAGES):
            got = _rows(call("items/getTools", GetToolsArgs(limit=page, offset=offset)))
            if not got:
                return out
            sig = tuple((r.get("readableIdWithRevision"), r.get("readableId"), r.get("id")) for r in got)
            if sig == prev_sig and offset > 0:
                log.warning("carbon_tools: pagination stalled at offset=%d", offset)
                return out
            prev_sig = sig
            out |= {str(r[k]) for r in got if r.get("active") is not False
                    for k in ("readableIdWithRevision", "readableId") if r.get(k)}
            if len(got) < page:
                return out
            offset += page
        log.warning("carbon_tools: reached page cap (%d)", MAX_TOOL_PAGES)
        return out
    q = getattr(backend, "_q", None)
    company = getattr(backend, "company_id", None)
    if callable(q) and company:  # DbBackend
        rows = q('SELECT i."readableId", i."readableIdWithRevision" FROM "item" i '
                 'WHERE i."companyId" = %s AND i."type" = \'Tool\' AND i."active" '
                 'AND EXISTS (SELECT 1 FROM "tool" t WHERE t."id" = i."readableId" AND t."companyId" = i."companyId")',
                 (company,))
        return {str(r[k]) for r in rows for k in ("readableIdWithRevision", "readableId") if r.get(k)}
    return None


def _close(backend) -> None:
    fn = getattr(backend, "close", None)
    if callable(fn):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - closing after a read-only test never fails it
            log.warning("Carbon backend close failed: %s: %s", type(exc).__name__, exc)


def run_connection_test(svc) -> dict:
    """One read-only round trip to Carbon. Never writes."""
    cfg = svc.carbon
    out: dict[str, Any] = {"at": now(), "backend": cfg.backend, "instance": cfg.instance()}
    if cfg.backend == "mock":
        return {**out, "ok": False, "mock": True,
                "message": "CARBON_BACKEND is mock: releases go to an in-memory stand-in, not a Carbon. "
                           "Set CARBON_BACKEND=http with CARBON_API_URL and CARBON_API_KEY on the server."}
    backend = None
    try:
        backend = svc.backend_factory(cfg)
        wcs = carbon_work_centers(backend)
        if wcs is None:
            return {**out, "ok": True, "work_centers": None,
                    "message": "this backend cannot list work centers"}
        return {**out, "ok": True, "work_centers": len(wcs),
                "message": f"Carbon lists {len(wcs)} work center(s)"}
    except Exception as e:  # noqa: BLE001 - shown to the admin, secrets removed
        return {**out, "ok": False, "error": _redact(f"{type(e).__name__}: {e}", cfg)[:500]}
    finally:
        if backend is not None:
            _close(backend)


def check_mapping(svc) -> dict:
    """Shop work centers, materials and cutting tools with the Carbon record each maps to (the
    shop file's Carbon ids over the mapping file's), and whether Carbon has that work center
    and tool item (when it can be reached)."""
    from mfgr.carbon.floor import parse_tool, tool_name
    from mfgr.carbon.mapping import load_mapping, with_shop

    cfg = svc.carbon
    out: dict[str, Any] = {"at": now(), "backend": cfg.backend, "mapping": _mapping_state()}
    try:
        mapping = load_mapping()
    except Exception as e:  # noqa: BLE001
        return {**out, "ok": False, "error": f"mapping file unreadable: {type(e).__name__}: {e}",
                "work_centers": [], "materials": [], "tools": []}
    try:
        shop = svc.stages.shop()
    except Exception as e:  # noqa: BLE001
        return {**out, "ok": False, "error": f"no shop config: {type(e).__name__}: {e}",
                "work_centers": [], "materials": [], "tools": []}
    mapping = with_shop(mapping, shop)
    carbon_ids: set[str] | None = None
    carbon_tool_ids: set[str] | None = None
    carbon_note = None
    if cfg.backend != "mock":
        backend = None
        try:
            backend = svc.backend_factory(cfg)
            wcs = carbon_work_centers(backend)
            carbon_ids = None if wcs is None else {str(w["id"]) for w in wcs}
            carbon_tool_ids = carbon_tools(backend)
        except Exception as e:  # noqa: BLE001
            carbon_note = _redact(f"Carbon not reached: {type(e).__name__}: {e}", cfg)[:300]
        finally:
            if backend is not None:
                _close(backend)
    else:
        carbon_note = "mock backend: mapped ids are not checked against a Carbon"
    wcs_out = []
    for wc in shop.work_centers:
        if wc.kind == "outside":
            terms = mapping.outside.get(wc.id)
            cid = terms.supplier_process_id if terms else None
            via = "outside"
        else:
            cid = mapping.work_centers.get(wc.id)
            via = "work_centers"
        exists = None if (cid is None or carbon_ids is None or via == "outside") else cid in carbon_ids
        wcs_out.append({"id": wc.id, "name": wc.name, "kind": wc.kind, "carbon_id": cid, "mapped": cid is not None,
                        "mapped_by": via, "in_carbon": exists,
                        "process_id": wc.process_id, "carbon_process_id": mapping.processes.get(wc.process_id)})
    mats_out = [{"code": m.code, "name": m.name, "carbon_id": mapping.materials.get(m.code),
                 "mapped": m.code in mapping.materials} for m in shop.materials]

    def tool_row(tid: str, name: str, kind: str, dia, via: str) -> dict:
        cid = mapping.tools.get(tid)
        return {"id": tid, "name": name, "kind": kind, "diameter_mm": dia, "carbon_item": cid,
                "mapped": cid is not None, "mapped_by": via,
                "in_carbon": None if cid is None or carbon_tool_ids is None else cid in carbon_tool_ids}

    tools_out = [tool_row(t.id, t.name or tool_name(f"{t.kind}_{t.diameter_mm:g}" if t.diameter_mm else t.kind),
                          t.kind, t.diameter_mm, "shop") for t in shop.tools]
    shop_ids = {t.id for t in shop.tools}
    for key in sorted(k for k in mapping.tools if k not in shop_ids):  # routing tool keys in the mapping file
        kind, dia = parse_tool(key)
        tools_out.append(tool_row(key, tool_name(key), kind, dia, "mapping file"))
    return {**out, "ok": True, "shop": shop.name, "carbon_checked": carbon_ids is not None, "carbon_note": carbon_note,
            "tools_checked": carbon_tool_ids is not None,
            "create_missing": mapping.create_missing, "work_centers": wcs_out, "materials": mats_out,
            "tools": tools_out,
            "unmapped": {"work_centers": [w["id"] for w in wcs_out if not w["mapped"]],
                         "materials": [m["code"] for m in mats_out if not m["mapped"]],
                         "tools": [t["id"] for t in tools_out if not t["mapped"]]}}


# ---------------------------------------------------------------- people

def people(svc) -> dict:
    cfg = auth.config()
    custom = auth._authenticator is not None  # noqa: SLF001 - same package
    mode = "custom" if custom else cfg.mode
    if mode == "proxy":
        if cfg.roles_header:
            source = {"kind": "groups_header", "header": cfg.roles_header,
                      "reviewer_group": cfg.reviewer_group, "approver_group": cfg.approver_group}
        elif cfg.static_roles:
            source = {"kind": "static_map"}
        else:
            source = {"kind": "default"}
    else:
        source = {"kind": mode}
    configured = [{"user": u, "roles": sorted(r), "may_approve": APPROVER in r}
                  for u, r in sorted(cfg.static_roles.items())] if mode == "proxy" else []
    seen = []
    for a in svc.store.actors():
        stamp = a["auth"] or {}
        roles = sorted(stamp.get("roles") or [])
        seen.append({"user": a["user"], "last_at": a["last_at"], "actions": a["actions"],
                     "mode": stamp.get("mode"), "roles": roles, "may_approve": APPROVER in roles})
    return {"mode": mode, "label": auth.LOCAL_LABEL if mode == "local" else None,
            "header": cfg.header if mode == "proxy" else None, "roles_source": source,
            "configured": configured, "seen": seen, "roles": [REVIEWER, APPROVER]}


# ---------------------------------------------------------------- router

def require_approver(ident: Identity = Depends(auth.current_identity)) -> Identity:
    """Gate for the admin/settings routes: only an approver may read the Carbon connection,
    probe Carbon, read the shop-to-Carbon mapping or the approver roster.

    Anyone without the ``approver`` role - a plain reviewer, or a request that carries no
    identity at all - gets 403 before any of that is read or any Carbon call is made.
    """
    if not ident.has(APPROVER):
        raise HTTPException(403, f"settings need the {APPROVER} role; "
                                 f"{ident.user or 'this request'} has "
                                 f"{', '.join(sorted(ident.roles)) or 'no role'}")
    return ident


def ops_router(svc) -> APIRouter:
    r = APIRouter(dependencies=[Depends(auth.current_identity)])
    state: dict[str, Any] = {"last_test": None}

    @r.get("/releases")
    def list_releases(part: str | None = None, approver: str | None = None, result: str | None = None,
                      project: str | None = None, q: str | None = None, sort: str = "requested",
                      limit: int | None = None, cursor: str | None = None):
        res = release_page(svc, part=part, approver=approver, result=result,
                           project=project, q=q, sort=sort, limit=limit, cursor=cursor)
        return {**res, "backend": svc.carbon.backend}

    @r.get("/releases.csv")
    def releases_csv(part: str | None = None, approver: str | None = None, result: str | None = None,
                     project: str | None = None, q: str | None = None, sort: str = "requested"):
        rows = filter_records(release_records(svc), part, approver, result, project=project, q=q, sort=sort)
        name = f"releases_{now()[:10]}.csv"
        return Response(chr(0xFEFF) + records_csv(rows), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @r.get("/settings/connection")
    def get_connection(ident: Identity = Depends(require_approver)):
        return connection_status(svc, state["last_test"])

    @r.post("/settings/connection/test")
    def post_test(ident: Identity = Depends(require_approver)):
        # the approver is recorded before Carbon is contacted
        log.info("Carbon connection test requested by %s (%s)", ident.user, ident.mode)
        state["last_test"] = run_connection_test(svc)
        return state["last_test"]

    @r.post("/settings/connection/mapping")
    def post_mapping(ident: Identity = Depends(require_approver)):
        return check_mapping(svc)

    @r.get("/settings/people")
    def get_people(ident: Identity = Depends(require_approver)):
        return people(svc)

    return r
