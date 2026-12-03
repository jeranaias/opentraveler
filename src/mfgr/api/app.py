"""REST API for the review workflow.

Run:  uvicorn mfgr.api.app:app --port 8000

All routes are served at ``/`` and again under ``/api`` (for the web UI behind
the same origin). The built web UI in ``web/dist`` (or ``MFGR_WEB_DIST``) is
served at ``/`` when present.

Config (env): MFGR_DATA_DIR (default ./out/data), MFGR_SHOP_CONFIG,
CARBON_BACKEND / CARBON_API_URL / CARBON_API_KEY / CARBON_DB_URL, and the
identity settings in :mod:`mfgr.api.auth` (MFGR_AUTH_HEADER and friends; unset =
local single-user mode).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import (APIRouter, BackgroundTasks, Body, Depends, FastAPI, File, Form, HTTPException,
                     Request, UploadFile)
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from mfgr.api import auth, ops
from mfgr.api import decisions as decisions_api
from mfgr.api import shop as shop_api
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.api.service import (Conflict, Invalid, Service, flags, missing_operations, pending_merges)
from mfgr.api.index import SORTS, search_text
from mfgr.api.store import FrozenDraft, NotFound, Store, now
from mfgr.assets import cas_path
from mfgr.model import PartInput

STEP_SUFFIXES = {".step", ".stp"}
MAX_META_BYTES = 1024 * 1024


def print_requirements(meta: dict | None, requirements: str | None, notes: str | None) -> tuple[list, list[str], dict]:
    """The part's print requirements from an optional meta.json (the examples/hero
    *.meta.json schema that pipeline.part_from_meta reads) and the form's own rows.

    `requirements`: JSON list of {feature, nominal, plus, minus, unit?, critical?, note?};
    a row for a feature the meta also names replaces the meta's. `notes`: JSON list of
    strings, or plain text with one note per line (datums go here as "Datum A = ...").
    Returns (requirements, notes, meta fields for the part)."""
    from mfgr.pipeline import part_from_meta

    meta = dict(meta or {})
    rows = list(meta.get("tolerances") or [])
    if requirements not in (None, ""):
        try:
            extra = json.loads(requirements)
        except ValueError:
            raise HTTPException(422, "requirements must be a JSON list of rows") from None
        if not isinstance(extra, list) or not all(isinstance(r, dict) for r in extra):
            raise HTTPException(422, "requirements must be a JSON list of rows")
        names = {str(r.get("feature", "")).strip().lower() for r in extra}
        rows = [r for r in rows if str(r.get("feature", "")).strip().lower() not in names] + extra
    note_list = [str(n) for n in meta.get("notes") or []]
    if notes not in (None, ""):
        try:
            got = json.loads(notes)
            if not isinstance(got, list):
                raise ValueError
            note_list += [str(n) for n in got]
        except ValueError:
            note_list += [ln.strip() for ln in str(notes).splitlines() if ln.strip()]
    for r in rows:
        if not str(r.get("feature", "")).strip():
            raise HTTPException(422, "every requirement needs a feature name")
        for k in ("nominal", "plus", "minus"):
            v = r.get(k)
            if v in (None, ""):  # a row with no nominal is skipped, as part_from_meta does
                continue
            try:
                f = float(v)
            except (TypeError, ValueError):
                raise HTTPException(422, f"requirement '{r.get('feature')}': {k} must be a number") from None
            if k != "nominal" and f < 0:
                raise HTTPException(422, f"requirement '{r.get('feature')}': {k} is a deviation, give it as a positive number")
    try:
        part = part_from_meta({"part_number": "x", **meta, "tolerances": rows, "notes": note_list}, "x.step")
    except Exception as e:  # noqa: BLE001 - bad meta values
        raise HTTPException(422, f"print requirements: {e}") from None
    fields = {k: meta.get(k) for k in ("part_number", "revision", "description", "material", "quantity", "finish")
              if meta.get(k) not in (None, "")}
    return part.requirements, list(dict.fromkeys(note_list)), fields


_TRUE = {"1", "true", "yes", "on", "y"}
_FALSE = {"0", "false", "no", "off", "n", ""}


def item_fields(meta: dict, **form) -> dict:
    """The item fields of a submission (make/buy, supplier, MPN, family, DXF control, shell
    thickness, project, customer, variant), form values over the meta file's, validated."""
    def pick(k):
        v = form.get(k)
        return v if v not in (None, "") else meta.get(k)

    out: dict[str, Any] = {}
    mb = pick("make_buy")
    if mb not in (None, ""):
        mb = str(mb).strip().lower()
        if mb not in ("make", "buy"):
            raise HTTPException(422, "make_buy must be 'make' or 'buy'")
        out["make_buy"] = mb
    for k in ("supplier", "mpn", "process_family", "dxf_file", "project", "customer", "variant"):
        v = pick(k)
        if v not in (None, ""):
            out[k] = str(v).strip()
    for k in ("mass_kg", "shell_thickness_mm"):
        v = pick(k)
        if v in (None, ""):
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise HTTPException(422, f"{k} must be a number") from None
        if f <= 0:
            raise HTTPException(422, f"{k} must be positive")
        out[k] = f
    dxf = pick("dxf_controlled")
    if dxf not in (None, ""):
        t = str(dxf).strip().lower() if not isinstance(dxf, bool) else ("true" if dxf else "false")
        if t not in _TRUE | _FALSE:
            raise HTTPException(422, "dxf_controlled must be true or false")
        out["dxf_controlled"] = t in _TRUE
    rc = pick("receiving_checks")
    if rc not in (None, ""):
        if isinstance(rc, list):
            out["receiving_checks"] = [str(x).strip() for x in rc if str(x).strip()]
        else:
            try:
                got = json.loads(rc)
                if not isinstance(got, list):
                    raise ValueError
                out["receiving_checks"] = [str(x).strip() for x in got if str(x).strip()]
            except ValueError:
                out["receiving_checks"] = [ln.strip() for ln in str(rc).splitlines() if ln.strip()]
    ps = form.get("print_spec")
    ps = ps if ps not in (None, "") else meta.get("print", meta.get("print_spec"))
    if ps not in (None, ""):
        from pydantic import ValidationError

        from mfgr.model import PrintSpec

        try:
            spec = PrintSpec.model_validate(json.loads(ps) if isinstance(ps, str) else ps)
        except (ValueError, ValidationError) as e:
            raise HTTPException(422, f"print_spec: {str(e).splitlines()[0]}") from None
        out["print_spec"] = spec.model_copy(update={"sources": {}})
    return out


MAX_UPLOAD_BYTES = int(os.environ.get("MFGR_MAX_UPLOAD_MB", "200")) * 1024 * 1024
MEDIA = {".glb": "model/gltf-binary", ".svg": "image/svg+xml", ".pdf": "application/pdf",
         ".dxf": "image/vnd.dxf", ".json": "application/json", ".webp": "image/webp", ".png": "image/png"}
ASSET_NAME = re.compile(r"[0-9a-f]{64}\.(glb|svg|pdf|dxf|webp|png)")


def asset_urls(manifest: dict | None) -> dict:
    """The asset manifest of a draft as URLs under /blobs (relative to the API root)."""
    return {k: f"/blobs/{v}" for k, v in (manifest or {}).items() if isinstance(v, str) and ASSET_NAME.fullmatch(v)}


LIST_FIELDS = ("id", "root_id", "revision", "status", "part_number", "part_revision", "description", "project",
               "customer", "make_buy", "family", "created_at", "updated_at", "decision_count", "flag_count",
               "question_count", "drawing_checks_failed", "material", "quantity", "finish", "ops", "chars",
               "setup_min", "run_min", "machine_min")


def list_row(r: dict) -> dict:
    """An index row as the parts list sends it: the old list fields, the facts the cards show,
    and thumbnail / preview URLs when the worker has made them."""
    out = {k: r.get(k) for k in LIST_FIELDS}
    out["gate_pending"] = bool(r.get("gate_pending"))
    try:
        man = json.loads(r.get("assets") or "{}")
    except ValueError:
        man = {}
    urls = asset_urls(man)
    out["thumb"] = ({"light": urls["thumb_light"], "dark": urls.get("thumb_dark", urls["thumb_light"])}
                    if "thumb_light" in urls else None)
    out["glb_lod"] = urls.get("glb_lod")
    for k in ("decision_count", "flag_count", "drawing_checks_failed"):
        if r.get("version", 1) == 0:  # basic backfill row: not counted yet
            out[k] = None
    return out
FILE_KINDS = {"glb", "svg", "pdf", "dxf"}


class AcceptItem(BaseModel):
    ref: str = Field(description="flag ref: op:<seq>, char:<id> or drawing")
    reason: str | None = Field(None, description="why this line is accepted as drafted")
    confirm: bool = Field(False, description="explicit per-line confirmation; required for critical "
                                             "characteristics, print-required lines and the drawing")


class ApproveBody(BaseModel):
    user: str | None = None
    accept: list[str | AcceptItem] = Field(
        default_factory=list, description="flagged lines accepted as drafted: refs, or items with "
                                          "their own reason and confirmation")
    reason: str | None = Field(None, description="reason shared by accepted ordinary lines that give none")
    without_drawing: bool = Field(False, description="release without the drawing: required when the sheet "
                                                     "has not passed the checker gate; the release then "
                                                     "carries the STEP only")


class UserBody(BaseModel):
    user: str | None = None


class AnswersBody(BaseModel):
    user: str | None = None
    answers: dict[str, Any]


def default_service() -> Service:
    data = Path(os.environ.get("MFGR_DATA_DIR", "out/data"))
    return Service(store=Store(data / "mfgr.sqlite3"), data_dir=data)


def _find_web_dist() -> Path | None:
    env = os.environ.get("MFGR_WEB_DIST")
    cands = [Path(env)] if env else []
    cands += [Path.cwd() / "web" / "dist", Path(__file__).resolve().parents[3] / "web" / "dist"]
    return next((p for p in cands if (p / "index.html").is_file()), None)


class SPAStatic(StaticFiles):
    """Static files with index.html fallback so client-side routes deep-link."""

    async def get_response(self, path, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as e:
            if e.status_code == 404 and "." not in Path(path).name:
                return await super().get_response("index.html", scope)
            raise




def create_app(service: Service | None = None, web_dist: Path | str | None | bool = None) -> FastAPI:
    """``web_dist=False`` disables the UI; ``None`` looks for web/dist."""
    svc = service or default_service()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        svc.startup()
        try:
            yield
        finally:
            svc.shutdown()

    app = FastAPI(title="OpenTraveler", version="0.1.0", lifespan=lifespan)
    app.state.service = svc
    open_r = APIRouter()
    # every other route needs an identity in proxy mode (no-op in local mode)
    r = APIRouter(dependencies=[Depends(auth.current_identity)])

    def view(draft_id: str, wait: bool = True) -> dict:
        """The draft as the review page shows it. ``wait=False`` (a plain GET) never runs the
        sheet checker on the request: a verdict not yet in is reported pending."""
        d = svc.store.get_draft(draft_id)
        rs = svc.review_state(d, wait=wait)
        svc.index.heal(d, rs["status"])  # files changed on disk behind the store: the list row follows
        out = d.model_dump(mode="json")
        out["flags"] = flags(d)
        shop_api.annotate_view(svc, out, d)  # shop_fix on flags, shop_findings (Shop page links)
        out["lineage"] = svc.store.draft_meta(draft_id)
        out["approval"] = svc.store.get_approval(draft_id)
        out["merges"] = pending_merges(d)
        out["decisions"] = rs["decisions"]
        out["drawing_gate"] = rs["gate"]
        out["approval_void"] = svc.approval_void(draft_id, d)
        out["release_without_drawing"] = rs["without_drawing"]
        out["missing_operations"] = missing_operations(d)
        # what the target system returned for the last successful release: its ids, who, when
        job = svc.store.last_release(draft_id) if d.status.value == "released" else None
        res = (job or {}).get("result") or {}
        out["release"] = None if not job else {
            "backend": job["backend"], "requested_by": job["requested_by"], "at": job["updated_at"],
            "carbon_item_id": res.get("carbon_item_id"), "carbon_make_method_id": res.get("carbon_make_method_id"),
            "carbon_operation_ids": res.get("carbon_operation_ids") or [],
            "carbon_inspection_plan_id": res.get("carbon_inspection_plan_id"),
            "warnings": res.get("warnings") or [], "part_url": svc.carbon.part_url(res.get("carbon_item_id"))}
        if rs["stale"]:
            out.update(status="in_review", approved_by=None, approved_at=None, approval=None)
        # separation of duties (G047): who authored this revision, when the policy is on
        out["independent_approval"] = svc.independent_approval
        out["authors"] = sorted(svc.authors(draft_id)) if svc.independent_approval else []
        out["assets"] = asset_urls(svc.index.manifest(draft_id))
        return out

    # ---------- health ----------

    @open_r.get("/health")
    def health():
        return {"ok": True, "carbon": svc.carbon.public(), "auth": auth.config().mode,
                "independent_approval": svc.independent_approval}

    @r.get("/me")
    def me(ident: Identity = Depends(auth.current_identity)):
        """Who the API thinks is acting, their roles, and the auth mode."""
        return ident.public()

    # ---------- upload + drafting ----------

    @r.post("/parts", status_code=202)
    async def post_part(background: BackgroundTasks,
                        file: UploadFile = File(...),
                        part_number: str | None = Form(None),
                        revision: str = Form("A"),
                        description: str = Form(""),
                        material: str | None = Form(None),
                        quantity: str | None = Form(None),
                        finish: str | None = Form(None),
                        requirements: str | None = Form(None),
                        notes: str | None = Form(None),
                        make_buy: str | None = Form(None),
                        supplier: str | None = Form(None),
                        mpn: str | None = Form(None),
                        mass_kg: str | None = Form(None),
                        receiving_checks: str | None = Form(None),
                        process_family: str | None = Form(None),
                        dxf_controlled: str | None = Form(None),
                        dxf_file: str | None = Form(None),
                        shell_thickness_mm: str | None = Form(None),
                        project: str | None = Form(None),
                        customer: str | None = Form(None),
                        variant: str | None = Form(None),
                        print_spec: str | None = Form(None),
                        release_after: str | None = Form(None),
                        meta: UploadFile | None = File(None),
                        user: str | None = Form(None),
                        ident: Identity = Depends(auth.current_identity)):
        """A STEP file plus, optionally, the print's requirements: a meta.json (the same
        schema as examples/hero/*.meta.json) and/or `requirements` rows and `notes`.
        Characteristics with a print requirement take its limits; the rest are flagged.

        Item fields (form or meta.json; all optional): `make_buy` ("make" | "buy"), `supplier`,
        `mpn`, `mass_kg`, `receiving_checks` (JSON list or one per line), `process_family`
        (machined, routed_panel, printed, moulded_shell, wound_tube or a shop family; empty ==
        detected), `dxf_controlled` (true: the outline is the cut file's), `dxf_file`,
        `shell_thickness_mm`, `project`, `customer`, `variant`, `print_spec` (a printed part's
        print settings as JSON; the meta file's `print` block)."""
        name = file.filename or "part.step"
        if Path(name).suffix.lower() not in STEP_SUFFIXES:
            raise HTTPException(422, "upload a STEP file (.step or .stp)")
        meta_obj = None
        if meta is not None and (meta.filename or ""):
            raw = await meta.read(MAX_META_BYTES + 1)
            if len(raw) > MAX_META_BYTES:
                raise HTTPException(413, "meta.json too large")
            try:
                meta_obj = json.loads(raw.decode("utf-8-sig"))
            except (UnicodeDecodeError, ValueError):
                raise HTTPException(422, "meta file is not valid JSON") from None
            if not isinstance(meta_obj, dict):
                raise HTTPException(422, "meta file must be a JSON object")
        reqs, note_list, mfields = print_requirements(meta_obj, requirements, notes)
        item = item_fields(meta_obj or {}, make_buy=make_buy, supplier=supplier, mpn=mpn, mass_kg=mass_kg,
                           receiving_checks=receiving_checks, process_family=process_family,
                           dxf_controlled=dxf_controlled, dxf_file=dxf_file, shell_thickness_mm=shell_thickness_mm,
                           project=project, customer=customer, variant=variant, print_spec=print_spec)
        if item.get("process_family"):
            from mfgr.families import catalogue

            known = catalogue(svc.shop_file.load())
            if item["process_family"] not in known:
                raise HTTPException(422, f"process_family must be one of {', '.join(sorted(known))}")
        # form fields win over the meta file's
        part_number = part_number or mfields.get("part_number")
        description = description or mfields.get("description", "")
        material = material or mfields.get("material")
        finish = finish or mfields.get("finish")
        if revision in (None, "", "A") and mfields.get("revision"):
            revision = str(mfields["revision"])
        if quantity in (None, "") and mfields.get("quantity") is not None:
            quantity = str(mfields["quantity"])
        qty: int | None = None
        if quantity not in (None, ""):
            try:
                qty = int(quantity)
            except ValueError:
                raise HTTPException(422, "quantity must be an integer") from None
            if qty < 1:
                raise HTTPException(422, "quantity must be positive")
        sub_id = uuid.uuid4().hex[:12]
        dest = svc.upload_path(sub_id, name)
        size = 0
        with dest.open("wb") as fh:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    fh.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(413, "STEP file too large")
                fh.write(chunk)
        if size == 0:
            raise HTTPException(422, "empty file")
        part = PartInput(part_number=(part_number or Path(name).stem).strip(), revision=revision or "A",
                         description=description or "", material=material or None, quantity=qty,
                         finish=finish or None, step_path=str(dest.resolve()),
                         requirements=reqs, notes=note_list,
                         release_after=[x for x in re.split(r"[;,\s]+", release_after or "") if x], **item)
        if ident.mode == "local" and not ident.user and not (user or "").strip():
            ident = Identity(user="anonymous", roles=ident.roles, mode="local")
        who = auth.acting(ident, user, "an upload", REVIEWER)
        svc.store.add_submission(sub_id, name, {"part_number": part.part_number, "description": part.description,
                                                "project": part.project, "make_buy": part.make_buy})
        if svc.runner is not None:  # the supervised worker pool, from the persistent queue
            svc.runner.submit_draft(sub_id, part, who)
        else:
            background.add_task(svc.run_submission, sub_id, part, who)
        return {"draft_id": sub_id, "state": "pending", "status_url": f"/parts/{sub_id}"}

    @r.get("/parts/{sub_id}")
    def get_part(sub_id: str):
        sub = svc.store.get_submission(sub_id)
        if sub is None:
            raise HTTPException(404, "unknown upload")
        return {"draft_id": sub_id, **sub}

    # ---------- drafts ----------

    @r.get("/drafts")
    def list_drafts(project: str | None = None, limit: int | None = None, cursor: str | None = None,
                    sort: str = "updated", status: str | None = None, q: str | None = None,
                    make_buy: str | None = None, family: str | None = None, pending_limit: int = 200):
        """Drafts with the work left on each, read from the precomputed index (mfgr.api.index),
        and the uploads still drafting or failed (with the part number and description they were
        submitted with, and the stage they are at).

        Without ``limit`` every matching draft is returned. With it, one page: pass the returned
        ``next_cursor`` as ``cursor`` for the next (uploads come with the first page only).
        ``sort``: updated (default), part, flags, created. Filters: ``status`` (all, review,
        approved, released, failed or a status), ``project``, ``make_buy``, ``family``, and ``q``
        (words that must all appear in the part number, description, material, project or
        customer). ``version`` changes whenever anything listed changes (see /queue)."""
        if limit is not None and not 1 <= limit <= 1000:
            raise HTTPException(422, "limit is 1 to 1000")
        if sort not in SORTS:
            raise HTTPException(422, f"sort is one of {', '.join(SORTS)}")
        try:
            page = svc.index.page(limit=limit, cursor=cursor, sort=sort, status=status, project=project, q=q,
                                  make_buy=make_buy, family=family)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        out: dict[str, Any] = {"drafts": [list_row(r) for r in page["rows"]], "next_cursor": page["next_cursor"],
                               "total": page["total"], "projects": svc.index.projects(),
                               "version": _version()}
        if not cursor:
            out["pending"], out["pending_total"] = pending_rows(project, q, pending_limit,
                                                                show=status in (None, "", "all", "review", "failed"))
        else:
            out["pending"], out["pending_total"] = [], None
        return out

    def _version() -> int:
        rows = svc.store._q("SELECT value FROM kv WHERE key='version'")
        return int(rows[0]["value"]) if rows else 0

    def pending_rows(project: str | None, q: str | None, limit: int, show: bool = True) -> tuple[list, int]:
        if not show:
            return [], 0
        rows = svc.store._q(
            "SELECT * FROM submissions WHERE state != 'done' ORDER BY CASE state WHEN 'running' THEN 0"
            " WHEN 'failed' THEN 1 ELSE 2 END, created_at DESC")
        out = []
        for r in rows:
            s = svc.store._sub_row(r)
            p = {"id": s["id"], "state": s["state"], "filename": s["filename"], "error": s["error"],
                 "created_at": s["created_at"], **(s.get("part") or {})}
            if project and (p.get("project") or "") != project:
                continue
            if q and not all(w in search_text(p.get("part_number"), p.get("description"), p.get("project"),
                                              p.get("filename")) for w in q.lower().split()):
                continue
            out.append(p)
        total = len(out)
        out = out[:max(0, limit)]
        if svc.runner is not None and out:
            stages = svc.runner.queue.stages([p["id"] for p in out])
            for p in out:
                if p["id"] in stages:
                    p["stage"] = stages[p["id"]]
        return out, total

    @r.get("/drafts/summary")
    def drafts_summary(project: str | None = None):
        """Counts for the page header and filters, from the index: drafts by status, open
        decisions on open drafts (``exact`` false while some are not counted yet), uploads in
        flight, project names, and the change ``version``."""
        out = svc.index.summary(project)
        _, out["pending"] = pending_rows(project, None, 0)
        out["version"] = _version()
        return out

    def releasing() -> int:
        """Releases in flight (parts and assemblies): the web polls fast while any run."""
        n = svc.store._q("SELECT COUNT(*) AS n FROM drafts WHERE status='releasing'")[0]["n"]
        if svc.store._q("SELECT name FROM sqlite_master WHERE type='table' AND name='assemblies'"):
            n += svc.store._q("SELECT COUNT(*) AS n FROM assemblies WHERE status='releasing'")[0]["n"]
        return int(n)

    @r.get("/queue")
    def queue_status():
        """The job runner: workers (alive, busy, what each is doing and for how long, crashes,
        timeouts), the queue by state, and the change ``version``. Cheap: poll it."""
        if svc.runner is None:
            subs = {r["state"]: r["n"] for r in svc.store._q("SELECT state, COUNT(*) AS n FROM submissions GROUP BY state")}
            return {"runner": False, "releasing": releasing(),
                    "queue": {"queued": subs.get("pending", 0), "running": subs.get("running", 0),
                                               "done": subs.get("done", 0), "failed": subs.get("failed", 0)},
                    "workers": None, "version": _version()}
        st = svc.runner.status()
        return {"runner": True, **st, "releasing": releasing()}

    @r.get("/drafts/{draft_id}")
    def get_draft(draft_id: str):
        try:
            return view(draft_id, wait=False)
        except NotFound:
            sub = svc.store.get_submission(draft_id)
            if sub is None:
                raise
            code = 202 if sub["state"] in ("pending", "running") else 200
            return JSONResponse({"id": draft_id, "state": sub["state"], "error": sub["error"]},
                                status_code=code)

    @r.get("/drafts/{draft_id}/flags")
    def get_flags(draft_id: str):
        d = svc.store.get_draft(draft_id)
        return {"draft_id": draft_id, "status": d.status.value, "flags": flags(d)}

    @r.get("/drafts/{draft_id}/audit")
    def get_audit(draft_id: str):
        svc.store.get_draft(draft_id)
        return {"draft_id": draft_id, "audit": svc.store.audit_trail(draft_id)}

    def _edit_body(body: dict | None, ident: Identity) -> tuple[dict, Identity, str | None]:
        body = dict(body or {})
        who = auth.acting(ident, body.pop("user", None), "an edit", REVIEWER)
        reason = body.pop("reason", None)
        body.pop("accept", None)  # older clients: an empty edit with accept=true confirms the line
        return body, who, reason

    @r.patch("/drafts/{draft_id}/routing/operations/{seq}")
    def patch_operation(draft_id: str, seq: int, body: dict | None = Body(None),
                        ident: Identity = Depends(auth.current_identity)):
        """Edit fields of an operation (the line becomes engineer confirmed). An edit that
        changes nothing confirms the line unchanged and needs ``reason``."""
        changes, who, reason = _edit_body(body, ident)
        d = svc.edit_operation(draft_id, seq, changes, who, reason)
        return view(d.id)

    @r.patch("/drafts/{draft_id}/inspection/{char_id}")
    def patch_characteristic(draft_id: str, char_id: str, body: dict | None = Body(None),
                             ident: Identity = Depends(auth.current_identity)):
        changes, who, reason = _edit_body(body, ident)
        d = svc.edit_characteristic(draft_id, char_id, changes, who, reason)
        return view(d.id)

    @r.post("/drafts/{draft_id}/answers")
    def post_answers(draft_id: str, body: AnswersBody, ident: Identity = Depends(auth.current_identity)):
        who = auth.acting(ident, body.user, "an answer", REVIEWER)
        d = svc.answer(draft_id, body.answers, who)
        return view(d.id)

    @r.post("/drafts/{draft_id}/drawing/attachment")
    async def post_drawing_attachment(draft_id: str, file: UploadFile = File(...), user: str | None = Form(None),
                                      ident: Identity = Depends(auth.current_identity)):
        """Attach the shop's own drawing PDF: it is released in place of the generated sheet."""
        who = auth.acting(ident, user, "a drawing attachment", REVIEWER)
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "PDF too large")
        if not data:
            raise HTTPException(422, "empty file")
        d = svc.attach_drawing(draft_id, data, file.filename or "drawing.pdf", who)
        return view(d.id)

    @r.delete("/drafts/{draft_id}/drawing/attachment")
    def delete_drawing_attachment(draft_id: str, body: UserBody | None = None,
                                  ident: Identity = Depends(auth.current_identity)):
        who = auth.acting(ident, (body or UserBody()).user, "a drawing attachment", REVIEWER)
        d = svc.attach_drawing(draft_id, b"", "", who)
        return view(d.id)

    @r.post("/drafts/{draft_id}/approve")
    def approve(draft_id: str, body: ApproveBody | None = None,
                ident: Identity = Depends(auth.current_identity)):
        body = body or ApproveBody()
        who = auth.acting(ident, body.user, "approval", APPROVER)
        accept = [a if isinstance(a, str) else a.model_dump() for a in body.accept]
        d = svc.approve(draft_id, who, accept, body.reason, without_drawing=body.without_drawing)
        return view(d.id)

    @r.post("/drafts/{draft_id}/withdraw")
    def withdraw(draft_id: str, body: dict | None = Body(None), ident: Identity = Depends(auth.current_identity)):
        b = dict(body or {})
        who = auth.acting(ident, b.get("user"), "withdrawing a draft", REVIEWER)
        d = svc.withdraw(draft_id, who, b.get("reason"))
        return view(d.id)

    @r.post("/drafts/{draft_id}/release", status_code=202)
    def release(draft_id: str, background: BackgroundTasks,
                body: UserBody | None = None,
                ident: Identity = Depends(auth.current_identity)):
        body = body or UserBody()
        who = auth.acting(ident, body.user, "release", APPROVER)
        try:
            job_id = svc.request_release(draft_id, who)
        except Conflict as e:  # a refused attempt is still an attempt: it goes into the register
            ops.record_refusal(svc, draft_id, who, e.args[0] if e.args else str(e))
            raise
        background.add_task(svc.run_release, job_id)
        return {"job_id": job_id, "draft_id": draft_id, "backend": svc.carbon.backend,
                "status_url": f"/jobs/{job_id}"}

    @r.get("/jobs/{job_id}")
    def get_job(job_id: str):
        return svc.store.get_job(job_id)

    # ---------- assets (content-addressed, immutable) ----------

    @open_r.get("/blobs/{name}")
    def get_asset(name: str, request: Request):
        """A thumbnail, preview mesh, model or sheet by the SHA-256 of its bytes: the bytes behind
        a name never change, so it is cached for a year (no auth: the name is unguessable)."""
        if not ASSET_NAME.fullmatch(name):
            raise HTTPException(404, "not an asset name")
        etag = f'"{name.split(".")[0]}"'
        headers = {"ETag": etag, "Cache-Control": "public, max-age=31536000, immutable"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        p = cas_path(svc.data_dir / "assets", name)
        if not p.is_file():
            raise HTTPException(404, "asset not found")
        return FileResponse(p, media_type=MEDIA.get(p.suffix.lower(), "application/octet-stream"), headers=headers)

    # ---------- files ----------

    @r.get("/files/{draft_id}/{name}")
    def get_file(draft_id: str, name: str, request: Request):
        d = svc.store.get_draft(draft_id)
        base = svc.draft_dir(draft_id).resolve()
        kind = name.lower().rsplit(".", 1)[-1]
        cands: list[str] = [name]
        by_kind = {"glb": d.geometry.glb_path, "svg": d.drawing.svg_path, "pdf": d.drawing.pdf_path,
                   "dxf": d.drawing.dxf_path}
        if name == "shop_drawing.pdf" and d.part.drawing_pdf:
            by_kind["pdf"] = d.part.drawing_pdf
        if kind in FILE_KINDS:
            if by_kind.get(kind):
                cands.append(Path(by_kind[kind]).name)
            if kind in ("svg", "pdf") and name != "shop_drawing.pdf" and d.status.value not in ("approved",
                                                                                                "releasing",
                                                                                                "released"):
                # the DRAFT-stamped review copy, while the shop asks for one (it is never signed
                # or released: the clean sheet is)
                own = Path(by_kind.get(kind) or f"drawing.{kind}")
                cands.insert(0, own.stem + ".draft" + own.suffix)
            cands += {"glb": ["model.glb"]}.get(kind, [f"drawing.{kind}"])
        elif kind != "json":
            raise HTTPException(404, "files are glb, svg, pdf, dxf or the stage json")
        for c in cands:
            p = (base / Path(c).name).resolve()
            if p.parent == base and p.is_file():
                # revalidated by a strong validator of the bytes (a redraw rewrites the file)
                st = p.stat()
                etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
                headers = {"ETag": etag, "Cache-Control": "no-cache"}
                if request.headers.get("if-none-match") == etag:
                    return Response(status_code=304, headers=headers)
                return FileResponse(p, media_type=MEDIA.get(p.suffix.lower(), "application/octet-stream"),
                                    filename=p.name if p.suffix.lower() in (".pdf", ".dxf") else None,
                                    headers=headers)
        raise HTTPException(404, f"{name} not found for draft {draft_id}")

    # ---------- exports ----------

    @r.get("/drafts/{draft_id}/exports/{kind}")
    def get_export(draft_id: str, kind: str, units: str = "mm", user: str | None = None,
                   ident: Identity = Depends(auth.current_identity)):
        """fai (AS9102 Forms 1-3 .xlsx), traveler (.pdf), qif (QIF 3 .qif), quote (.csv), print
        (a printed part's STL, 3MF per build plate and plates.json, zipped).
        Unapproved drafts export with a NOT APPROVED stamp, superseded ones with SUPERSEDED.
        Every export is written to the audit trail (who, units, file hash) and the documents
        carry who printed them and when."""
        from mfgr.exports import PrintInfo, export_all, file_sha256

        kinds = {"fai": "fai_xlsx", "traveler": "traveler", "qif": "qif", "quote": "quote", "print": "print"}
        if kind not in kinds:
            raise HTTPException(404, f"exports are {', '.join(kinds)}")
        if units not in ("mm", "in"):
            raise HTTPException(422, "units is mm or in")
        d = svc.store.get_draft(draft_id)
        appr = svc.store.get_approval(draft_id)
        shop = svc._shop_or_none()
        if kind == "quote" and shop is None:
            raise HTTPException(409, "quote needs a shop config")
        if kind == "print" and d.routing.print_spec is None:
            raise HTTPException(409, "print files are for printed parts")
        who = ident.user or ((user or "").strip() if ident.mode == "local" else "") or "unnamed (local mode)"
        sup = svc.store.draft_meta(draft_id)["superseded_by"]
        at = now()
        printed = PrintInfo(printed_by=who, printed_at=at, superseded_by=sup[-1] if sup else None)
        sha = appr["content_sha256"] if appr else None
        out = svc.draft_dir(draft_id) / "exports" / units
        res = export_all(d, out, shop, units, sha, kinds=(kinds[kind],), printed=printed)
        p = res[kinds[kind]][0]
        svc.store.audit(draft_id, who, "export", kind, None,
                        {"units": units, "file": p.name, "sha256": file_sha256(p), "approval_sha256": sha,
                         "status": d.status.value, "superseded_by": printed.superseded_by},
                        at=at, auth=ident.stamp())
        media = {".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                 ".pdf": "application/pdf", ".qif": "application/xml", ".csv": "text/csv", ".zip": "application/zip"}
        return FileResponse(p, media_type=media.get(p.suffix, "application/octet-stream"), filename=p.name)

    dec = decisions_api.Decisions(svc)
    if dec.apply not in svc.after_draft:
        svc.after_draft.append(dec.apply)
    # decisions first: its /shop/review-rules must win over the shop router's /shop/{section}
    from mfgr.api import assembly as assembly_api
    from mfgr.assembly.service import AssemblyService

    asm_svc = AssemblyService(store=svc.store, data_dir=svc.data_dir, shop_fn=svc._shop_or_none,
                              runner_fn=lambda: svc.runner)
    app.state.assemblies = asm_svc
    asm_r = assembly_api.router(asm_svc, lambda: svc.backend_factory(svc.carbon), svc.carbon.backend)
    for router in (open_r, r, decisions_api.router(svc), shop_api.router(svc), ops.ops_router(svc), asm_r):
        app.include_router(router)
        app.include_router(router, prefix="/api", include_in_schema=False)

    # ---------- errors ----------

    @app.exception_handler(NotFound)
    async def _nf(_: Request, e: NotFound):
        return JSONResponse({"detail": f"not found: {e.args[0] if e.args else ''}"}, status_code=404)

    @app.exception_handler(Conflict)
    async def _cf(_: Request, e: Conflict):
        return JSONResponse({"detail": e.detail}, status_code=409)

    @app.exception_handler(FrozenDraft)
    async def _fz(_: Request, e: FrozenDraft):
        return JSONResponse({"detail": str(e)}, status_code=409)

    @app.exception_handler(Invalid)
    async def _iv(_: Request, e: Invalid):
        return JSONResponse({"detail": e.detail}, status_code=422)

    # ---------- web UI ----------

    if web_dist is not False:
        dist = Path(web_dist) if web_dist else _find_web_dist()
        if dist and (dist / "index.html").is_file():
            app.mount("/", SPAStatic(directory=str(dist), html=True), name="web")

    return app


_app: FastAPI | None = None


def __getattr__(name: str):
    """``mfgr.api.app:app`` is built on first access, so importing this module has no side effects."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
