"""The Shop page's API: read and edit the shop file, by section, with validation, an
audit row per change, CSV import/export, time-history stats and import, and re-drafting
the drafts a change addresses.

Routes (also under ``/api``):

    GET  /shop                         the shop, its version, problems and the page's pick lists
    PUT  /shop                         {shop, base_version?, reason?}: the whole shop
    GET  /shop/{section}               work_centers | materials | processes | finishes | drafting | general
    PUT  /shop/{section}               {value, base_version?, reason?}
    GET  /shop/history?section=        the audit rows of shop changes, newest last
    GET  /shop/export/{sheet}.csv      work_centers | materials, the mfgr.shopio sheets
    POST /shop/import/{sheet}          {csv, mode: merge|replace, dry_run?}
    GET  /shop/time-history            history rows per work center (calibration status)
    POST /shop/time-history/import     {csv, dry_run?}: an actuals sheet (mfgr.shopio.history_csv)
    GET  /shop/affected?section=&rows= drafts whose flags a change of that section/rows addresses
    POST /shop/redraft/{draft_id}      re-run routing, inspection and drawing with the current shop

Every write needs the approver role (shop data prices and routes every part); a re-draft
needs reviewer. ``base_version`` (from GET) makes a save from a stale page a 409 instead
of overwriting a newer shop. Problems come back as 422 ``{message, problems: [{section,
row, field, message}]}``; problems the shop already had before the save are returned as
``warnings`` and do not block it.
"""

from __future__ import annotations

import io
import json
import logging
import os
import tempfile
import types
from pathlib import Path
from typing import Any, Union, get_args, get_origin, get_type_hints

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import PlainTextResponse

from mfgr.api import auth
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.api.service import Conflict, Invalid, Service, carry_review, clean_reason, flags
from mfgr.api.store import NotFound, content_hash, now
from mfgr.model import DraftStatus, ShopConfig
from mfgr.shopconf import csvio, links
from mfgr.shopconf.store import SECTIONS, changed_rows, diff_section, get_section, is_empty, normalize, version
from mfgr.shopconf.validate import P, parse_section, problems, with_section

log = logging.getLogger(__name__)

SHOP_ID = "shop"  # the audit trail's key for shop changes
OPEN = (DraftStatus.drafted, DraftStatus.in_review)
OUTSIDE_KIND = "outside"


def _carbon(svc: Service) -> bool:
    return svc.carbon.backend != "mock"


def annotate_view(svc: Service, out: dict, d) -> dict:
    """Shop fixes on a draft view's flags, and the shop findings (see mfgr.shopconf.links)."""
    try:
        shop = svc.stages.shop()
    except Exception:  # noqa: BLE001 - a broken shop file must not break the draft view
        shop = None
    return links.annotate(out, d, shop, _carbon(svc))


def meta() -> dict:
    """Pick lists and field definitions for the Shop page."""
    import dataclasses

    from mfgr.model import StockKind, ToolKind
    from mfgr.routing.calibration import MIN_ROWS_MODEL, MIN_ROWS_WC
    from mfgr.routing.shop import CUTTING_DATA, WorkCenterData
    from mfgr.shopio.shop_csv import KINDS

    hints = get_type_hints(WorkCenterData)
    phys = []
    for f in dataclasses.fields(WorkCenterData):
        hint = hints.get(f.name, f.type)
        origin = get_origin(hint)
        if origin is Union or isinstance(hint, types.UnionType):
            non_none = [a for a in get_args(hint) if a is not type(None)]
            base_type = non_none[0] if len(non_none) == 1 else hint
        else:
            base_type = hint
        base_origin = get_origin(base_type) or base_type
        if base_origin is dict or base_type is dict:
            ftype = "map"
        elif base_type is bool:
            ftype = "bool"
        else:
            ftype = "number"
        if f.default is not dataclasses.MISSING:
            d = f.default
        elif f.default_factory is not dataclasses.MISSING:
            d = f.default_factory()
        else:
            d = None
        phys.append({"key": f.name, "default": None if isinstance(d, dict) else d, "type": ftype})
    from mfgr.families import BUILTIN_KINDS, catalogue

    return {"kinds": list(dict.fromkeys([*KINDS, *BUILTIN_KINDS])),
            "families": [{"id": f.id, "name": f.name} for f in catalogue(None).values()],
            "stock_forms": [k.value for k in StockKind],
            "cutting_classes": [{"code": k, "group": v.group} for k, v in CUTTING_DATA.items()],
            "cost_bases": ["per_part", "per_lot", "per_kg", "per_m2"], "physics": phys,
            "min_rows_wc": MIN_ROWS_WC, "min_rows_model": MIN_ROWS_MODEL, "sections": list(SECTIONS),
            "tool_kinds": list(get_args(ToolKind))}


class ShopApi:
    def __init__(self, svc: Service):
        self.svc = svc

    # ---------- read ----------

    def shop(self) -> ShopConfig:
        return self.svc.shop_file.load()

    def view(self) -> dict:
        s = self.shop()
        return {"shop": s.model_dump(mode="json"), "version": version(s), "file": self.svc.shop_file.path.name,
                "problems": problems(s), "carbon": _carbon(self.svc), "meta": meta()}

    def history(self, section: str | None = None) -> list[dict]:
        rows = self.svc.store.audit_trail(SHOP_ID)
        return [r for r in rows if section is None or r["field"] == section]

    # ---------- write ----------

    def _commit(self, actor, section: str | None, make, base_version: str | None,
                reason: str | None, action: str = "shop_edit", dry_run: bool = False) -> dict:
        """Validate and write ``make(current shop)``; one audit row per section it changes."""
        svc = self.svc
        with svc._acting(actor) as who, svc._lock:
            old = self.shop()
            if base_version and base_version != version(old):
                raise Conflict("the shop changed since this page loaded it; reload, then save again",
                               {"message": "the shop changed since this page loaded it; reload, then save again",
                                "version": version(old)})
            new = normalize(make(old))
            before, after = problems(old), problems(new)
            blocking = [p for p in after if p not in before]
            if blocking:
                msg = f"{len(blocking)} problem(s) in the shop; nothing was saved"
                raise Invalid(msg, {"message": msg, "problems": blocking})
            diffs = {s: diff_section(old, new, s) for s in SECTIONS}
            diffs = {s: d for s, d in diffs.items() if not is_empty(d)}
            out = {"version": version(new), "changed": bool(diffs), "diff": diffs,
                   "warnings": [p for p in after if p in before]}
            if dry_run or not diffs:
                out["version"] = version(old) if not diffs else out["version"]
                out["affected"] = []
                return out
            # Compute affected drafts before mutating shop_file or SQLite so exceptions leave no partial commit.
            affected = self.affected({s: changed_rows(d) for s, d in diffs.items()}, old)
            shop_path = svc.shop_file.path
            had_file = shop_path.is_file()
            old_bytes = shop_path.read_bytes() if had_file else None
            svc.shop_file.write(new)
            at, why = now(), clean_reason(reason)
            try:
                with svc.store.tx():
                    for s, d in diffs.items():
                        svc.store.audit(SHOP_ID, who, action, s, {"version": version(old)},
                                        {"version": out["version"], "diff": d}, at=at, reason=why)
            except BaseException:
                try:
                    if had_file and old_bytes is not None:
                        shop_path.write_bytes(old_bytes)
                    elif not had_file and shop_path.exists():
                        shop_path.unlink()
                except Exception:
                    log.exception("failed to restore shop_file %s after audit failure", shop_path)
                raise
            out["affected"] = affected
            out["shop"] = new.model_dump(mode="json")
            if section is not None:
                out["section"] = section
            return out

    def save_section(self, actor, section: str, value: Any, base_version: str | None = None,
                     reason: str | None = None) -> dict:
        typed, probs = parse_section(section, value)
        if probs:
            msg = f"{len(probs)} problem(s) in {section}; nothing was saved"
            raise Invalid(msg, {"message": msg, "problems": probs})
        return self._commit(actor, section, lambda old: with_section(old, section, typed), base_version, reason)

    def save_all(self, actor, value: Any, base_version: str | None = None, reason: str | None = None) -> dict:
        try:
            new = ShopConfig.model_validate(value)
        except Exception as e:  # pydantic
            raise Invalid("the shop is not valid", {"message": "the shop is not valid",
                                                     "problems": [P("general", None, None, str(e))]}) from e
        return self._commit(actor, None, lambda old: new, base_version, reason)

    def import_sheet(self, actor, sheet: str, text: str, mode: str = "merge", dry_run: bool = False,
                     base_version: str | None = None) -> dict:
        if sheet not in csvio.SHEETS:
            raise NotFound(f"sheet {sheet}")
        def make(old: ShopConfig) -> ShopConfig:
            rows, probs = csvio.import_csv(old, sheet, text, mode)
            if probs:
                msg = f"{len(probs)} problem(s) in the {sheet} sheet; nothing was imported"
                raise Invalid(msg, {"message": msg, "problems": [P(sheet, None, None, p) for p in probs]})
            return with_section(old, sheet, rows)

        return self._commit(actor, sheet, make, base_version, f"CSV import ({mode})", action="shop_import",
                            dry_run=dry_run)

    # ---------- drafts a change addresses ----------

    def _open_drafts(self, project: str | None = None):
        st = self.svc.store
        q_fn = getattr(st, "_q", None)
        proj_filter = (project or "").strip() if project else ""
        if callable(q_fn):
            from mfgr.model import Draft

            where = ["status IN (?, ?)"]
            args: list[Any] = [DraftStatus.drafted.value, DraftStatus.in_review.value]
            if proj_filter:
                where.append("COALESCE(CAST(json_extract(data, '$.part.project') AS TEXT), '') = ?")
                args.append(proj_filter)
            rows = q_fn(
                f"SELECT id, root_id, revision, data FROM drafts WHERE {' AND '.join(where)} ORDER BY created_at DESC",
                tuple(args),
            )
            max_rev = {
                r["root_id"]: int(r["max_rev"] or 0)
                for r in q_fn("SELECT root_id, MAX(revision) AS max_rev FROM drafts GROUP BY root_id")
            }
            for r in rows:
                if int(r["revision"] or 0) < max_rev.get(r["root_id"], 0):
                    continue
                d_obj = Draft.model_validate_json(r["data"])
                if proj_filter and (d_obj.part.project or "").strip() != proj_filter:
                    continue
                yield d_obj
            return
        for row in st.list_drafts():
            if row["status"] not in {s.value for s in OPEN}:
                continue
            if proj_filter and (row.get("project") or "").strip() != proj_filter:
                continue
            if st.draft_meta(row["id"])["superseded_by"]:
                continue
            yield st.get_draft(row["id"])

    def affected(self, changes: dict[str, set[str]], shop: ShopConfig | None = None,
                 project: str | None = None) -> list[dict]:
        """Open drafts (drafted / in review, not superseded) with a flag or finding whose
        shop fix one of ``changes`` (section -> changed row ids) addresses."""
        shop = shop or self.shop()
        proj_filter = (project or "").strip()
        out = []
        for d in self._open_drafts(project=proj_filter or None):
            if proj_filter and (d.part.project or "").strip() != proj_filter:
                continue
            view = links.annotate({"flags": flags(d)}, d, shop, _carbon(self.svc))
            hits = [fx for fx in links.draft_fixes(view)
                    if any(links.touches(fx, s, rows) for s, rows in changes.items())]
            if hits:
                out.append({"draft_id": d.id, "part_number": d.part.part_number, "revision": d.part.revision,
                            "project": d.part.project, "status": d.status.value, "fixes": [h["label"] for h in hits]})
        return out

    def redraft(self, draft_id: str, actor) -> dict:
        """Re-run routing, inspection and drawing with the current shop. The engineer's
        reviewed lines are carried as for an answer (merges where the re-draft moved one)."""
        svc = self.svc
        with svc._acting(actor) as who, svc._lock, svc.store.tx():
            cur = svc.store.get_draft(draft_id)
            if cur.status not in OPEN:
                raise Conflict(f"only a drafted or in-review draft is re-drafted for a shop change "
                               f"(this one is {cur.status.value})")
            prior_status = cur.status.value
            prior_sha256 = content_hash(cur)
            d = svc._editable(draft_id, who)
            before = flags(d)
            prev = svc._pipeline_values(d)
            new = svc.redraft_draft(d)  # in a worker when the job runner is on
            at = now()
            # Transition via the validated state returned by svc._editable rather than blindly forcing status.
            new = new.model_copy(update={"status": d.status})
            new, carried, merges = carry_review(d, new, prev, who, at)
            actor_roles = sorted(actor.roles) if isinstance(actor, Identity) else None
            if carried["unconfirmed"] and isinstance(actor, Identity) and not actor.has(APPROVER):
                raise HTTPException(
                    403,
                    f"re-draft dropping confirmed confirmation(s) needs the {APPROVER} role; "
                    f"{actor.user or 'this request'} has {', '.join(actor_roles) or 'no role'}",
                )
            if carried["char"]:
                new = svc._redraw(new, who)
            after = flags(new)
            after_sha256 = content_hash(new)
            audit_new: dict[str, Any] = {
                "flags": len(after), "questions": new.routing.questions,
                "kept_lines": sorted(carried["op"] + carried["char"]),
                "confirmation_dropped": carried["unconfirmed"], "merges": len(merges),
                "status": new.status.value, "content_sha256": after_sha256,
            }
            if actor_roles is not None:
                audit_new["actor_roles"] = actor_roles
            svc.store.audit(new.id, who, "redraft", "routing,inspection,drawing",
                            {"flags": len(before), "status": prior_status, "content_sha256": prior_sha256},
                            audit_new, at=at, reason="shop configuration changed")
            for m in merges:
                svc.store.audit(new.id, who, "merge_needed", f"{m['path']}.{m['field']}",
                                {"before": m["before"], "redrafted": m["redrafted"]}, m["engineer"], at=at,
                                reason="re-draft after a shop change moved a reviewed value")
            svc.store.save_draft(new)
        svc._after_draft(new.id)
        after = flags(svc.store.get_draft(new.id))
        gone = sorted({f["label"] for f in before} - {f["label"] for f in after})
        return {"draft_id": new.id, "flags_before": len(before), "flags_after": len(after), "cleared": gone}

    # ---------- time history ----------

    def time_history(self) -> dict:
        import os

        from mfgr.routing.calibration import MIN_ROWS_MODEL, MIN_ROWS_WC
        from mfgr.shopio.history_csv import load_history

        rows = load_history(self.svc.history_path, include_edits=True)
        edits_used = os.environ.get("MFGR_HISTORY_EDITS") == "1"
        per: dict[str, dict] = {}
        dates = sorted(r["date"] for r in rows if r.get("date"))
        for r in rows:
            p = per.setdefault(r.get("work_center_id", ""), {"actual": 0, "engineer_edit": 0})
            p["engineer_edit" if r.get("source") == "engineer_edit" else "actual"] += 1
        shop = self.shop()
        out = []
        for w in shop.work_centers:
            p = per.pop(w.id, {"actual": 0, "engineer_edit": 0})
            used = p["actual"] + (p["engineer_edit"] if edits_used else 0)
            out.append({"work_center_id": w.id, "name": w.name, "kind": w.kind, **p, "rows": used,
                        "calibrated": used >= MIN_ROWS_WC and w.kind != OUTSIDE_KIND})
        for wid, p in per.items():  # history for a work center no longer in the shop
            used = p["actual"] + (p["engineer_edit"] if edits_used else 0)
            out.append({"work_center_id": wid, "name": None, "kind": None, **p, "rows": used, "calibrated": False,
                        "unknown": True})
        used_total = sum(x["rows"] for x in out)
        unknown_rows = sum(x["rows"] for x in out if x.get("unknown"))
        return {"file": self.svc.history_path.name, "total": len(rows), "used": used_total,
                "unknown_rows": unknown_rows, "edits_used": edits_used,
                "min_rows_wc": MIN_ROWS_WC, "min_rows_model": MIN_ROWS_MODEL,
                "model": used_total >= MIN_ROWS_MODEL, "first_date": dates[0] if dates else None,
                "last_date": dates[-1] if dates else None, "work_centers": out}

    def import_history(self, actor, text: str, dry_run: bool = False) -> dict:
        from mfgr.shopio.history_csv import rows_from_actuals
        from mfgr.shopio.shop_csv import _rows

        svc = self.svc
        with svc._acting(actor) as who, svc._lock:
            csv_keys = {
                (r.get("part_number", ""), r.get("revision", "") or "A")
                for r in _rows(io.StringIO(text))
                if r.get("part_number")
            }
            drafts = {}
            if csv_keys:
                wanted_pns = {pn for pn, _ in csv_keys}
                for row in svc.store.list_drafts()[::-1]:  # oldest first: the latest draft per part wins
                    if row["part_number"] not in wanted_pns:
                        continue
                    row_rev = row.get("part_revision") or "A"
                    if (row["part_number"], row_rev) not in csv_keys:
                        continue
                    d = svc.store.get_draft(row["id"])
                    drafts[(d.part.part_number, d.part.revision)] = d
            shop = self.shop()
            imp = rows_from_actuals(io.StringIO(text), drafts, shop)
            out = {"summary": imp.summary(), "imported": len(imp.rows), "skipped": imp.skipped, "dry_run": dry_run}
            if dry_run or not imp.rows:
                out["affected"] = []
                return out
            wcs = sorted({r["work_center_id"] for r in imp.rows})
            affected = self.affected({"time_history": set(wcs)}, shop)
            hist_path = Path(svc.history_path)
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            had_file = hist_path.is_file()
            old_bytes = hist_path.read_bytes() if had_file else b""
            sep = b"\n" if old_bytes and not old_bytes.endswith(b"\n") else b""
            new_lines = "".join(json.dumps(r) + "\n" for r in imp.rows).encode("utf-8")
            fd, tmp_name = tempfile.mkstemp(prefix=".hist_", suffix=".tmp", dir=str(hist_path.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(old_bytes + sep + new_lines)
                    fh.flush()
                    os.fsync(fh.fileno())
                with svc.store.tx():
                    svc.store.audit(SHOP_ID, who, "history_import", "time_history", None,
                                    {"rows": len(imp.rows), "work_centers": wcs, "skipped": len(imp.skipped)},
                                    reason="actuals CSV import")
                    os.replace(tmp_path, hist_path)
            except BaseException:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                    if had_file:
                        hist_path.write_bytes(old_bytes)
                    elif hist_path.exists():
                        hist_path.unlink()
                except Exception:
                    log.exception("failed to restore history file %s after import rollback", hist_path)
                raise
            out["affected"] = affected
            return out


def router(svc: Service, asm_svc=None) -> APIRouter:
    api = ShopApi(svc)
    r = APIRouter(dependencies=[Depends(auth.current_identity)])

    def body_of(body: dict | None) -> dict:
        return dict(body or {})

    def writer(ident: Identity, body: dict, role: str = APPROVER, what: str = "a shop change") -> Identity:
        return auth.acting(ident, body.get("user"), what, role)

    @r.get("/shop")
    def get_shop():
        return api.view()

    @r.put("/shop")
    def put_shop(body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = writer(ident, b)
        if "shop" not in b:
            raise HTTPException(422, "send {shop, base_version?, reason?}")
        return api.save_all(who, b["shop"], b.get("base_version"), b.get("reason"))

    @r.get("/shop/history")
    def get_history(section: str | None = None):
        return {"history": api.history(section)}

    @r.get("/shop/time-history")
    def get_time_history():
        return api.time_history()

    @r.post("/shop/time-history/import")
    def post_time_history(body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = writer(ident, b, what="a time-history import")
        if not isinstance(b.get("csv"), str) or not b["csv"].strip():
            raise HTTPException(422, "send {csv: <actuals sheet text>, dry_run?}")
        return api.import_history(who, b["csv"], bool(b.get("dry_run")))

    @r.get("/shop/export/{name}")
    def export(name: str):
        sheet = name[:-4] if name.endswith(".csv") else name
        if sheet not in csvio.SHEETS:
            raise HTTPException(404, f"sheets are {', '.join(csvio.SHEETS)}")
        return PlainTextResponse(csvio.export_csv(api.shop(), sheet), media_type="text/csv",
                                 headers={"Content-Disposition": f'attachment; filename="{sheet}.csv"'})

    @r.post("/shop/import/{sheet}")
    def import_sheet(sheet: str, body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = writer(ident, b, what="a shop import")
        if not isinstance(b.get("csv"), str):
            raise HTTPException(422, "send {csv, mode: merge|replace, dry_run?, base_version?}")
        return api.import_sheet(who, sheet, b["csv"], b.get("mode") or "merge", bool(b.get("dry_run")),
                                b.get("base_version"))

    @r.get("/shop/usage")
    def get_usage(project: str | None = None):
        """Work center, material, finish, and family usage across all projects or one project."""
        from mfgr.api.projects import shop_usage

        return shop_usage(svc, asm_svc, project=project)

    @r.get("/shop/affected")
    def get_affected(section: str, rows: str = "", project: str | None = None):
        if section not in SECTIONS and section != "time_history":
            raise HTTPException(404, f"unknown section {section}")
        return {"affected": api.affected({section: {x for x in rows.split(",") if x}}, project=project)}

    @r.post("/shop/redraft/{draft_id}")
    def post_redraft(draft_id: str, body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        b = body_of(body)
        who = writer(ident, b, REVIEWER, "a re-draft")
        return api.redraft(draft_id, who)

    @r.get("/shop/{section}")
    def get_section_(section: str):
        if section not in SECTIONS:
            raise HTTPException(404, f"sections are {', '.join(SECTIONS)}")
        s = api.shop()
        return {"section": section, "value": get_section(s, section), "version": version(s),
                "problems": [p for p in problems(s) if p["section"] == section]}

    @r.put("/shop/{section}")
    def put_section(section: str, body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        if section not in SECTIONS:
            raise HTTPException(404, f"sections are {', '.join(SECTIONS)}")
        b = body_of(body)
        who = writer(ident, b)
        if "value" not in b:
            raise HTTPException(422, "send {value, base_version?, reason?}")
        return api.save_section(who, section, b["value"], b.get("base_version"), b.get("reason"))

    return r
