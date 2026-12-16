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

import csv
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import uuid
import zipfile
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
from mfgr.api import projects as projects_api
from mfgr.api import shop as shop_api
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.api.compare import compare_scopes
from mfgr.api.index import SORTS, search_text
from mfgr.api.package_zip import build_project_package_zip, resolve_draft_artifact
from mfgr.api.runner import AssemblyJobManager
from mfgr.api.service import (Conflict, Invalid, Service, drawing_checker_counts, extract_drawing_waiver, flags,
                              missing_operations, pending_merges, sanitize_path_value, sanitize_payload)
from mfgr.api.store import FrozenDraft, NotFound, Store, now
from mfgr.assets import cas_path
from mfgr.model import PartInput

log = logging.getLogger(__name__)

STEP_SUFFIXES = {".step", ".stp"}
MESH_SUFFIXES = {".stl", ".obj", ".glb", ".3mf"}
PROFILE_SUFFIXES = {".dxf", ".svg"}
SUPPORTED_SUFFIXES = STEP_SUFFIXES | MESH_SUFFIXES | PROFILE_SUFFIXES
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
        if mb not in ("make", "buy", "consumable"):
            raise HTTPException(422, "make_buy must be 'make', 'buy', or 'consumable'")
        out["make_buy"] = mb
    for k in ("supplier", "mpn", "process_family", "dxf_file", "project", "customer", "variant",
              "spec", "unit", "storage_temp", "facility", "currency", "ply_schedule", "cure_cycle",
              "cut_dxf_path"):
        v = pick(k)
        if v not in (None, ""):
            s = str(v).strip()
            if k in ("dxf_file", "cut_dxf_path"):
                if ".." in Path(s.replace("\\", "/")).parts:
                    raise HTTPException(422, f"{k} must not contain parent directory traversal")
                s = sanitize_path_value(s)
            out[k] = s
    for k in ("mass_kg", "shell_thickness_mm", "cure_min"):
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
    uc = pick("unit_cost")
    if uc not in (None, ""):
        try:
            uc_f = float(uc)
        except (TypeError, ValueError):
            raise HTTPException(422, "unit_cost must be a number") from None
        if uc_f < 0:
            raise HTTPException(422, "unit_cost must be non-negative")
        out["unit_cost"] = uc_f
    kq = pick("kit_qty")
    if kq not in (None, ""):
        try:
            kq_i = int(kq)
        except (TypeError, ValueError):
            raise HTTPException(422, "kit_qty must be an integer") from None
        if kq_i <= 0:
            raise HTTPException(422, "kit_qty must be positive")
        out["kit_qty"] = kq_i
    ser = pick("serialized")
    if ser not in (None, ""):
        t = str(ser).strip().lower() if not isinstance(ser, bool) else ("true" if ser else "false")
        if t not in _TRUE | _FALSE:
            raise HTTPException(422, "serialized must be true or false")
        out["serialized"] = t in _TRUE
    sld = pick("shelf_life_days")
    if sld not in (None, ""):
        try:
            d_int = int(sld)
        except (TypeError, ValueError):
            raise HTTPException(422, "shelf_life_days must be an integer") from None
        if d_int <= 0:
            raise HTTPException(422, "shelf_life_days must be positive")
        out["shelf_life_days"] = d_int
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
        # Strip client-supplied sources to prevent provenance spoofing on untrusted ingest (test_printed_parts.py:248).
        out["print_spec"] = spec.model_copy(update={"sources": {}})
    return out


def max_upload_bytes(default_mb: int = 200) -> int:
    """Parse MFGR_MAX_UPLOAD_MB safely; bad/non-positive values warn and fall back to >=1 MiB."""
    raw = os.environ.get("MFGR_MAX_UPLOAD_MB")
    if raw is None or not raw.strip():
        mb = default_mb
    else:
        try:
            mb = int(raw.strip())
            if mb <= 0:
                raise ValueError("must be positive")
        except ValueError:
            logging.getLogger(__name__).warning(
                "invalid MFGR_MAX_UPLOAD_MB=%r; falling back to %d MiB", raw, default_mb
            )
            mb = default_mb
    return max(1, mb) * 1024 * 1024


_DEFAULT_UPLOAD_BYTES = max_upload_bytes()
MAX_UPLOAD_BYTES = _DEFAULT_UPLOAD_BYTES
MEDIA = {".glb": "model/gltf-binary", ".svg": "image/svg+xml", ".pdf": "application/pdf",
         ".dxf": "image/vnd.dxf", ".json": "application/json", ".webp": "image/webp", ".png": "image/png",
         ".step": "application/step", ".stp": "application/step", ".stl": "model/stl",
         ".obj": "text/plain", ".3mf": "model/3mf", ".csv": "text/csv", ".zip": "application/zip",
         ".qif": "application/xml", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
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
FILE_KINDS = {"glb", "svg", "pdf", "dxf", "step", "stp", "stl", "obj", "3mf"}
DRAFT_FILE_KINDS = {
    "step", "stp", "source", "dxf", "svg", "cut_dxf",
    "drawing_pdf", "drawing_svg", "drawing_dxf", "glb",
}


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
    waiver_reason: str | None = Field(None, description="substantive rationale (>= 20 chars) required when "
                                                        "approving with without_drawing=true")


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
    asm_jobs = AssemblyJobManager(max_workers=4)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        svc.startup()
        try:
            yield
        finally:
            asm_jobs.shutdown()
            svc.shutdown()

    app = FastAPI(title="OpenTraveler", version="0.1.0", lifespan=lifespan)
    app.state.service = svc
    app.state.assembly_jobs = asm_jobs
    from mfgr.plugins import discover_plugins, mount_plugin_routers

    plugin_registry = discover_plugins(service=svc)
    app.state.plugins = plugin_registry
    open_r = APIRouter()
    # every other route needs an identity in proxy mode (no-op in local mode)
    r = APIRouter(dependencies=[Depends(auth.current_identity)])

    def _shop_extra_meta() -> dict[str, Any]:
        """Read optional shop metadata (erp_label, currency) cleanly from ShopConfig or raw shop.json."""
        out: dict[str, Any] = {}
        shop = svc._shop_or_none()
        if shop is not None:
            for k in ("erp_label", "currency"):
                v = getattr(shop, k, None)
                if v:
                    out[k] = str(v)
        p = getattr(getattr(svc, "shop_file", None), "path", None)
        if p and Path(p).is_file():
            try:
                raw = json.loads(Path(p).read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k in ("erp_label", "currency"):
                        if k not in out and raw.get(k):
                            out[k] = str(raw[k])
            except (OSError, ValueError) as exc:
                log.debug("shop metadata read skipped (%s)", exc)
        return out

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
        appr = svc.store.get_approval(draft_id)
        waiver = extract_drawing_waiver(appr, svc.store.audit_trail(draft_id) if rs["without_drawing"] else None)
        if waiver and isinstance(appr, dict):
            appr = {**appr, **waiver}
        out["approval"] = appr
        out["drawing_waiver"] = waiver
        out["merges"] = pending_merges(d)
        out["decisions"] = rs["decisions"]
        out["drawing_gate"] = rs["gate"]
        crit, maj, dwg_failed = drawing_checker_counts(rs["gate"])
        out["drawing_checks_critical"] = crit
        out["drawing_checks_major"] = maj
        out["drawing_checks_failed"] = dwg_failed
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
            out.update(status="in_review", approved_by=None, approved_at=None, approval=None, drawing_waiver=None)
        # separation of duties (G047): who authored this revision, when the policy is on
        out["independent_approval"] = svc.independent_approval
        out["authors"] = sorted(svc.authors(draft_id)) if svc.independent_approval else []
        out["assets"] = asset_urls(svc.index.manifest(draft_id))
        return sanitize_payload(out)

    # ---------- health ----------

    @open_r.get("/health")
    async def health():
        auth_mode = "custom" if auth._authenticator is not None else auth.config().mode  # noqa: SLF001
        meta = _shop_extra_meta()
        erp_label = (os.environ.get("MFGR_ERP_LABEL") or meta.get("erp_label") or "ERP").strip() or "ERP"
        return {
            "ok": True,
            "carbon": svc.carbon.public(),
            "auth": auth_mode,
            "auth_mode": auth_mode,
            "erp_label": erp_label,
            "currency": meta.get("currency"),
            "independent_approval": svc.independent_approval,
        }

    @r.get("/me")
    def me(ident: Identity = Depends(auth.current_identity)):
        """Who the API thinks is acting, their roles, and the auth mode."""
        return ident.public()

    @r.get("/plugins")
    def list_plugins():
        """Registered Open-Core plugin status, mounted routers, and validation diagnostics."""
        return sanitize_payload(plugin_registry.status_summary())

    # ---------- upload + drafting ----------

    @r.post("/parts", status_code=202)
    async def post_part(background: BackgroundTasks,
                        file: UploadFile | None = File(None),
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
                        spec: str | None = Form(None),
                        unit: str | None = Form(None),
                        cure_min: str | None = Form(None),
                        shelf_life_days: str | None = Form(None),
                        storage_temp: str | None = Form(None),
                        release_after: str | None = Form(None),
                        facility: str | None = Form(None),
                        unit_cost: str | None = Form(None),
                        currency: str | None = Form(None),
                        ply_schedule: str | None = Form(None),
                        cure_cycle: str | None = Form(None),
                        kit_qty: str | None = Form(None),
                        serialized: str | None = Form(None),
                        cut_dxf_path: str | None = Form(None),
                        cut_dxf: UploadFile | None = File(None),
                        meta: UploadFile | None = File(None),
                        user: str | None = Form(None),
                        ident: Identity = Depends(auth.current_identity)):
        """A STEP, mesh (.stl/.obj/.glb/.3mf), or 2D profile (.dxf/.svg) file — or metadata only
        for a bought item or consumable — plus optional print requirements (meta.json, requirements,
        notes). Every item produces a controlled drawing or specification sheet."""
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
                           project=project, customer=customer, variant=variant, print_spec=print_spec,
                           spec=spec, unit=unit, cure_min=cure_min, shelf_life_days=shelf_life_days,
                           storage_temp=storage_temp, facility=facility, unit_cost=unit_cost, currency=currency,
                           ply_schedule=ply_schedule, cure_cycle=cure_cycle, kit_qty=kit_qty,
                           serialized=serialized, cut_dxf_path=cut_dxf_path)
        mb_eff = item.get("make_buy", "make")
        has_file = file is not None and bool(file.filename)
        if not has_file and mb_eff == "make":
            raise HTTPException(422, "upload a model file (.step, .stp, .stl, .obj, .glb, .3mf, .dxf, or .svg)")
        name = (file.filename or "part.step") if has_file else f"{part_number or mfields.get('part_number') or 'item'}.meta"
        if has_file and Path(name).suffix.lower() not in SUPPORTED_SUFFIXES:
            raise HTTPException(422, "upload a STEP (.step/.stp), mesh (.stl/.obj/.glb/.3mf), or 2D profile (.dxf/.svg) file")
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
        step_path = ""
        limit = MAX_UPLOAD_BYTES if MAX_UPLOAD_BYTES != _DEFAULT_UPLOAD_BYTES else max_upload_bytes()
        if has_file:
            dest = svc.upload_path(sub_id, name)
            size = 0
            try:
                with dest.open("wb") as fh:
                    while chunk := await file.read(1 << 20):
                        size += len(chunk)
                        if size > limit:
                            raise HTTPException(413, "model file too large")
                        fh.write(chunk)
                if size == 0:
                    raise HTTPException(422, "empty file")
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            step_path = str(dest.resolve())
        elif not (part_number or "").strip():
            raise HTTPException(422, "part_number is required when no model file is uploaded")
        if cut_dxf is not None and (cut_dxf.filename or ""):
            cut_name = Path(cut_dxf.filename).name
            if Path(cut_name).suffix.lower() != ".dxf":
                raise HTTPException(422, "cut_dxf must be a .dxf file")
            cut_dest = svc.upload_path(sub_id, cut_name)
            cut_size = 0
            try:
                with cut_dest.open("wb") as cfh:
                    while chunk := await cut_dxf.read(1 << 20):
                        cut_size += len(chunk)
                        if cut_size > limit:
                            raise HTTPException(413, "cut_dxf file too large")
                        cfh.write(chunk)
                if cut_size == 0:
                    raise HTTPException(422, "empty cut_dxf file")
            except BaseException:
                cut_dest.unlink(missing_ok=True)
                if has_file:
                    Path(step_path).unlink(missing_ok=True)
                raise
            item["cut_dxf_path"] = cut_dest.name
            item.setdefault("dxf_file", cut_dest.name)
        allowed_item = {k: v for k, v in item.items() if k in PartInput.model_fields}
        part = PartInput(part_number=(part_number or Path(name).stem).strip(), revision=revision or "A",
                         description=description or "", material=material or None, quantity=qty,
                         finish=finish or None, step_path=step_path,
                         requirements=reqs, notes=note_list,
                         release_after=[x for x in re.split(r"[;,\s]+", release_after or "") if x], **allowed_item)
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
                    make_buy: str | None = None, family: str | None = None,
                    drawing_failed: bool | None = None, pending_limit: int = 200):
        """Drafts with the work left on each, read from the precomputed index (mfgr.api.index),
        and the uploads still drafting or failed (with the part number and description they were
        submitted with, and the stage they are at).

        Without ``limit`` every matching draft is returned. With it, one page: pass the returned
        ``next_cursor`` as ``cursor`` for the next (uploads come with the first page only).
        ``sort``: updated (default), part, flags, created. Filters: ``status`` (all, review,
        approved, released, failed or a status), ``project``, ``make_buy``, ``family``,
        ``drawing_failed``, and ``q`` (words that must all appear in the part number, description,
        material, project or customer). ``version`` changes whenever anything listed changes."""
        if limit is not None and not 1 <= limit <= 1000:
            raise HTTPException(422, "limit is 1 to 1000")
        if sort not in SORTS:
            raise HTTPException(422, f"sort is one of {', '.join(SORTS)}")
        try:
            page = svc.index.page(
                limit=None if drawing_failed is not None else limit,
                cursor=None if drawing_failed is not None else cursor,
                sort=sort, status=status, project=project, q=q, make_buy=make_buy, family=family,
            )
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        draft_rows = []
        for raw_row in page["rows"]:
            item = list_row(raw_row)
            if raw_row.get("version", 1) != 0:
                try:
                    d_obj = svc.store.get_draft(raw_row["id"])
                    counts = svc.draft_drawing_counts(d_obj, wait=None)
                    item["drawing_checks_critical"] = counts["drawing_checks_critical"]
                    item["drawing_checks_major"] = counts["drawing_checks_major"]
                    item["drawing_checks_failed"] = counts["drawing_checks_failed"]
                    item["gate_pending"] = counts["gate_pending"]
                except NotFound:
                    item.setdefault("drawing_checks_critical", 0)
                    item.setdefault("drawing_checks_major", 0)
            else:
                item["drawing_checks_critical"] = None
                item["drawing_checks_major"] = None
            draft_rows.append(item)
        total = page["total"]
        next_cursor = page["next_cursor"]
        if drawing_failed is not None:
            draft_rows = [
                row for row in draft_rows
                if bool((row.get("drawing_checks_failed") or 0) > 0) is drawing_failed
            ]
            total = len(draft_rows)
            if limit is not None:
                draft_rows = draft_rows[:limit]
            next_cursor = None
        out: dict[str, Any] = {"drafts": draft_rows, "next_cursor": next_cursor,
                               "total": total, "projects": svc.index.projects(),
                               "version": _version()}
        if not cursor:
            out["pending"], out["pending_total"] = pending_rows(project, q, pending_limit,
                                                                show=status in (None, "", "all", "review", "failed"))
        else:
            out["pending"], out["pending_total"] = [], None
        return sanitize_payload(out)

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
        flight, drawing checker failure counts, project names, and the change ``version``."""
        out = svc.index.summary(project)
        _, out["pending"] = pending_rows(project, None, 0)
        page = svc.index.page(project=project, limit=None)
        dwg_failed_drafts = 0
        dwg_crit_total = 0
        dwg_maj_total = 0
        for r_row in page["rows"]:
            if r_row.get("version", 1) == 0:
                continue
            failed_n = r_row.get("drawing_checks_failed")
            if failed_n is None or int(failed_n) <= 0:
                continue
            dwg_failed_drafts += 1
            try:
                d_obj = svc.store.get_draft(r_row["id"])
            except NotFound:
                continue
            counts = svc.draft_drawing_counts(d_obj, wait=None)
            dwg_crit_total += counts["drawing_checks_critical"]
            dwg_maj_total += counts["drawing_checks_major"]
        out["drawing_checks_failed"] = dwg_failed_drafts
        out["drawing_checks_critical"] = dwg_crit_total
        out["drawing_checks_major"] = dwg_maj_total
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
        return sanitize_payload({"draft_id": draft_id, "audit": svc.store.audit_trail(draft_id)})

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
        d = svc.approve(draft_id, who, accept, body.reason,
                        without_drawing=body.without_drawing, waiver_reason=body.waiver_reason)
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

    _public_asset_exts = {".webp", ".png"}

    @open_r.get("/blobs/{name}")
    def get_asset(name: str, request: Request):
        """A thumbnail, preview mesh, model or sheet by the SHA-256 of its bytes: thumbnails are
        public, while proprietary model/mesh/drawing bytes require an authenticated session and use
        private cache headers."""
        if not ASSET_NAME.fullmatch(name):
            raise HTTPException(404, "not an asset name")
        is_thumb = Path(name).suffix.lower() in _public_asset_exts
        if not is_thumb:
            ident = auth.current_identity(request)
            _acting_or_local_anon(ident, None, "a model or drawing asset", REVIEWER)
        etag = f'"{name.split(".")[0]}"'
        cache_scope = "public" if is_thumb else "private"
        headers = {"ETag": etag, "Cache-Control": f"{cache_scope}, max-age=31536000, immutable"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        p = cas_path(svc.data_dir / "assets", name)
        if not p.is_file():
            raise HTTPException(404, "asset not found")
        return FileResponse(p, media_type=MEDIA.get(p.suffix.lower(), "application/octet-stream"), headers=headers)

    # ---------- files ----------

    def _acting_or_local_anon(ident: Identity, user: str | None, what: str, role: str,
                              *, require_named: bool = False) -> Identity:
        if not require_named and ident.mode == "local" and not ident.user and not (user or "").strip():
            ident = Identity(user="anonymous", roles=ident.roles, mode="local")
        return auth.acting(ident, user, what, role)

    @r.get("/drafts/{draft_id}/files/{kind:path}")
    def get_draft_file(draft_id: str, kind: str, request: Request,
                       ident: Identity = Depends(auth.current_identity)):
        """Read-only download of a draft's source or generated artifact (step, dxf, svg, cut_dxf,
        drawing_pdf, drawing_svg, drawing_dxf, glb) with strict workspace containment."""
        _acting_or_local_anon(ident, None, "a draft file", REVIEWER)
        if not kind or ".." in kind or "/" in kind or "\\" in kind:
            raise HTTPException(400, "invalid file kind")
        k = kind.strip().lower()
        if k not in DRAFT_FILE_KINDS:
            raise HTTPException(404, f"file kinds are {', '.join(sorted(DRAFT_FILE_KINDS))}")
        d = svc.store.get_draft(draft_id)
        p = resolve_draft_artifact(svc, d, k)
        if p is None or not p.is_file():
            raise HTTPException(404, f"{kind} not found for draft {draft_id}")
        st = p.stat()
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        headers = {"ETag": etag, "Cache-Control": "no-cache"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return FileResponse(p, media_type=MEDIA.get(p.suffix.lower(), "application/octet-stream"),
                            filename=p.name, headers=headers)

    @r.post("/drafts/{draft_id}/files/cut_dxf")
    async def upload_cut_dxf(draft_id: str, file: UploadFile = File(...), user: str | None = Form(None),
                             ident: Identity = Depends(auth.current_identity)):
        """Attach a 1:1 CNC cut profile DXF to an existing draft."""
        who = auth.acting(ident, user, "a cut_dxf attachment", REVIEWER)
        fname = sanitize_path_value(file.filename or "cut.dxf")
        if Path(fname).suffix.lower() != ".dxf":
            raise HTTPException(422, "cut_dxf must be a .dxf file")
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "cut_dxf file too large")
        if not data:
            raise HTTPException(422, "empty file")
        svc.store.get_draft(draft_id)
        base = svc.draft_dir(draft_id).resolve()
        base.mkdir(parents=True, exist_ok=True)
        safe = "".join(c for c in fname if c.isalnum() or c in "-_.") or "cut.dxf"
        dest = (base / safe).resolve()
        if not dest.is_relative_to(base):
            raise HTTPException(400, "invalid filename")
        dest.write_bytes(data)
        d = svc.answer(draft_id, {"cut_dxf_path": dest.name}, who)
        return view(d.id)

    @r.get("/files/{draft_id}/{name}")
    def get_file(draft_id: str, name: str, request: Request,
                 ident: Identity = Depends(auth.current_identity)):
        _acting_or_local_anon(ident, None, "a draft file", REVIEWER)
        if not name or ".." in name or "/" in name or "\\" in name:
            raise HTTPException(404, "invalid file name")
        d = svc.store.get_draft(draft_id)
        base = svc.draft_dir(draft_id).resolve()
        kind = name.lower().rsplit(".", 1)[-1]
        cands: list[str] = [name]
        by_kind = {"glb": d.geometry.glb_path, "svg": d.drawing.svg_path, "pdf": d.drawing.pdf_path,
                   "dxf": d.drawing.dxf_path, "step": d.part.step_path, "stp": d.part.step_path}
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
            cands += {"glb": ["model.glb"]}.get(kind, [f"drawing.{kind}"] if kind in ("svg", "pdf", "dxf") else [])
        elif kind != "json":
            raise HTTPException(404, "files are glb, svg, pdf, dxf, step, mesh or stage json")
        roots = [base]
        if kind in ("step", "stp", "stl", "obj", "3mf", "dxf", "svg"):
            roots.append((svc.data_dir / "uploads" / draft_id).resolve())
            meta = svc.store.draft_meta(draft_id)
            if meta.get("root_id") and meta["root_id"] != draft_id:
                roots.append((svc.data_dir / "uploads" / meta["root_id"]).resolve())
        for root in roots:
            for c in cands:
                p = (root / Path(c).name).resolve()
                if p.parent == root and p.is_file():
                    # revalidated by a strong validator of the bytes (a redraw rewrites the file)
                    st = p.stat()
                    etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
                    headers = {"ETag": etag, "Cache-Control": "no-cache"}
                    if request.headers.get("if-none-match") == etag:
                        return Response(status_code=304, headers=headers)
                    return FileResponse(p, media_type=MEDIA.get(p.suffix.lower(), "application/octet-stream"),
                                        filename=p.name if p.suffix.lower() in (".pdf", ".dxf", ".step", ".stp") else None,
                                        headers=headers)
        raise HTTPException(404, f"{name} not found for draft {draft_id}")

    # ---------- exports ----------

    _EXPORT_KINDS = {
        "fai": "fai_xlsx",
        "fai_csv": "fai_csv",
        "inspection": "inspection_csv",
        "inspection_csv": "inspection_csv",
        "traveler": "traveler",
        "qif": "qif",
        "quote": "quote",
        "erp": "erp_csv",
        "erp_csv": "erp_csv",
        "packet": "shop_packet",
        "shop_packet": "shop_packet",
        "print": "print",
        "handoff": "handoff_json",
        "evidence": "evidence_json",
    }

    def _render_inspection_csv(d, units: str = "mm") -> tuple[bytes, str]:
        from mfgr.exports import units as U

        buf = io.StringIO()
        cols = ["id", "feature_id", "description", "nominal", "plus", "minus", "unit", "gauge",
                "sampling", "operation_seq", "critical", "ready"]
        w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        for c in d.inspection.characteristics:
            try:
                req = U.requirement(c, units)  # type: ignore[arg-type]
                nom_s, plus_s, minus_s, unit_s = req.fmt(req.nominal), req.fmt(req.plus), req.fmt(req.minus), req.unit
            except U.UnitsError:
                try:
                    req = U.requirement(c, "mm")
                    nom_s, plus_s, minus_s, unit_s = req.fmt(req.nominal), req.fmt(req.plus), req.fmt(req.minus), req.unit
                except U.UnitsError:
                    d_mm = U.DECIMALS["mm"]
                    nom_s = f"{c.nominal:.{d_mm}f}"
                    plus_s = f"{c.plus:.{d_mm}f}"
                    minus_s = f"{c.minus:.{d_mm}f}"
                    unit_s = c.unit
            w.writerow({
                "id": c.id, "feature_id": c.feature_id or "", "description": c.label or c.description,
                "nominal": nom_s, "plus": plus_s, "minus": minus_s,
                "unit": unit_s, "gauge": c.gauge, "sampling": c.sampling.kind,
                "operation_seq": c.operation_seq or "", "critical": c.critical, "ready": c.confidence.ready,
            })
        base = f"{d.part.part_number}_rev{d.part.revision}"
        return buf.getvalue().encode("utf-8"), f"{base}_inspection.csv"

    def _render_erp_csv(d) -> tuple[bytes, str]:
        """Render routing bill-of-operations CSV (setup/run/machine minutes and part counts are
        invariant across mm and inch display units)."""
        buf = io.StringIO()
        cols = ["part_number", "revision", "make_buy", "material", "quantity", "seq", "work_center_id",
                "process_id", "description", "setup_min", "run_min_per_part", "machine_min_per_part", "status"]
        w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        for op in sorted(d.routing.operations, key=lambda o: o.seq):
            w.writerow({
                "part_number": d.part.part_number, "revision": d.part.revision, "make_buy": d.part.make_buy,
                "material": d.part.material or "", "quantity": d.part.quantity or "",
                "seq": op.seq, "work_center_id": op.work_center_id, "process_id": op.process_id,
                "description": op.description, "setup_min": op.setup_min,
                "run_min_per_part": op.run_min_per_part, "machine_min_per_part": op.machine_min_per_part,
                "status": d.status.value,
            })
        if not d.routing.operations:
            w.writerow({
                "part_number": d.part.part_number, "revision": d.part.revision, "make_buy": d.part.make_buy,
                "material": d.part.material or "", "quantity": d.part.quantity or "",
                "seq": "", "work_center_id": "", "process_id": "", "description": d.part.description,
                "setup_min": "", "run_min_per_part": "", "machine_min_per_part": "", "status": d.status.value,
            })
        base = f"{d.part.part_number}_rev{d.part.revision}"
        return buf.getvalue().encode("utf-8"), f"{base}_erp.csv"

    def _render_export(d, kind: str, units: str, shop, sha: str | None, printed) -> tuple[bytes, str, str]:
        """Render an export strictly in memory (via throwaway temp dir outside data_dir).
        Never writes to svc.data_dir or SQLite."""
        from mfgr.exports import export_all

        internal = _EXPORT_KINDS[kind]
        if internal == "inspection_csv":
            data, fname = _render_inspection_csv(d, units)
            return data, fname, "text/csv"
        if internal == "erp_csv":
            data, fname = _render_erp_csv(d)
            return data, fname, "text/csv"
        if internal in ("handoff_json", "evidence_json"):
            from mfgr.exports.handoff import (
                artifact_digest,
                build_evidence_envelope,
                build_manufacturing_handoff,
            )

            base = f"{d.part.part_number}_rev{d.part.revision}"
            arts = []
            seen_rel: set[str] = set()
            for art_kind, role in (
                ("step", "step"),
                ("drawing_pdf", "drawing"),
                ("drawing_svg", "drawing"),
                ("drawing_dxf", "drawing"),
            ):
                p = resolve_draft_artifact(svc, d, art_kind)
                if p is not None and p.name not in seen_rel:
                    seen_rel.add(p.name)
                    arts.append(artifact_digest(p, role=role))
            src_p = resolve_draft_artifact(svc, d, "source")
            if src_p is not None and src_p.suffix.lower() == ".3mf" and src_p.name not in seen_rel:
                seen_rel.add(src_p.name)
                arts.append(artifact_digest(src_p, role="3mf"))
            draft_dir = svc.draft_dir(d.id)
            if draft_dir.is_dir():
                for p in sorted(draft_dir.glob("*.3mf")):
                    if p.is_file() and p.name not in seen_rel:
                        seen_rel.add(p.name)
                        arts.append(artifact_digest(p, role="3mf"))

            if internal == "handoff_json":
                if d.status.value not in ("approved", "releasing", "released"):
                    raise Conflict(f"handoff requires an approved draft (current status={d.status.value})")
                appr = svc.store.get_approval(d.id) or {}
                auth_mode = (appr.get("auth") or {}).get("mode", "local")
                verified_via, auth_context = {
                    "proxy": ("proxy_header", "proxy_sso"),
                    "custom": ("explicit_api_token", "proxy_sso"),
                }.get(auth_mode, ("cli_os_user", "interactive_tty"))
                try:
                    handoff = build_manufacturing_handoff(
                        d,
                        shop=shop,
                        canonical_unit=units,  # type: ignore[arg-type]
                        artifacts=arts,
                        verified_via=verified_via,  # type: ignore[arg-type]
                        auth_context=auth_context,  # type: ignore[arg-type]
                    )
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                payload = (handoff.model_dump_json(indent=2, exclude_none=True) + "\n").encode("utf-8")
                return payload, f"{base}_handoff.json", "application/json"

            rs = svc.review_state(d, wait=False)
            try:
                env = build_evidence_envelope(
                    draft=d,
                    drawing_gate=rs["gate"],
                    artifacts=arts,
                )
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            payload = (env.model_dump_json(indent=2, exclude_none=True) + "\n").encode("utf-8")
            return payload, f"{base}_evidence.json", "application/json"
        if internal == "shop_packet":
            from mfgr.exports import units as U

            base = f"{d.part.part_number}_rev{d.part.revision}"
            zbuf = io.BytesIO()
            with tempfile.TemporaryDirectory(prefix="ot_pkt_") as tmp:
                pkt_kinds = ("traveler", "fai_xlsx") + (("quote",) if shop is not None else ())
                res = export_all(d, Path(tmp), shop, units, sha, kinds=pkt_kinds, printed=printed)
                for qif_units in ((units, "mm") if units != "mm" else ("mm",)):
                    try:
                        q_res = export_all(d, Path(tmp), shop, qif_units, sha, kinds=("qif",), printed=printed)
                        res["qif"] = q_res["qif"]
                        break
                    except U.UnitsError:
                        continue
                with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for paths in res.values():
                        for fp in paths:
                            zf.write(fp, fp.name)
                    insp_b, insp_n = _render_inspection_csv(d, units)
                    zf.writestr(insp_n, insp_b)
                    erp_b, erp_n = _render_erp_csv(d)
                    zf.writestr(erp_n, erp_b)
                    dwg_p = resolve_draft_artifact(svc, d, "drawing_pdf")
                    if dwg_p is not None:
                        zf.write(dwg_p, f"{base}_drawing.pdf")
            return zbuf.getvalue(), f"{base}_shop_packet.zip", "application/zip"

        with tempfile.TemporaryDirectory(prefix="ot_exp_") as tmp:
            res = export_all(d, Path(tmp), shop, units, sha, kinds=(internal,), printed=printed)
            paths = res[internal]
            if len(paths) == 1:
                p = paths[0]
                return p.read_bytes(), p.name, MEDIA.get(p.suffix.lower(), "application/octet-stream")
            zbuf = io.BytesIO()
            with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in paths:
                    zf.write(p, p.name)
            return zbuf.getvalue(), f"{d.part.part_number}_rev{d.part.revision}_{kind}.zip", "application/zip"

    _APPROVER_EXPORTS = frozenset({"quote", "erp", "erp_csv", "packet", "shop_packet"})

    def _prepare_export(draft_id: str, kind: str, units: str, user: str | None, ident: Identity,
                        *, require_named: bool = False):
        from mfgr.exports import PrintInfo

        if kind not in _EXPORT_KINDS:
            raise HTTPException(404, f"exports are {', '.join(sorted(_EXPORT_KINDS))}")
        if units not in ("mm", "in"):
            raise HTTPException(422, "units is mm or in")
        need_role = APPROVER if kind in _APPROVER_EXPORTS else REVIEWER
        actor = _acting_or_local_anon(ident, user, "an export", need_role, require_named=require_named)
        d = svc.store.get_draft(draft_id)
        appr = svc.store.get_approval(draft_id)
        shop = svc._shop_or_none()
        if kind == "quote" and shop is None:
            raise HTTPException(409, "quote needs a shop config")
        if kind == "print" and d.routing.print_spec is None:
            raise HTTPException(409, "print files are for printed parts")
        sup = svc.store.draft_meta(draft_id)["superseded_by"]
        at = now()
        printed = PrintInfo(printed_by=actor.user, printed_at=at, superseded_by=sup[-1] if sup else None)
        sha = appr["content_sha256"] if appr else None
        return d, shop, sha, actor, at, printed

    @r.get("/drafts/{draft_id}/exports/{kind}")
    def get_export(draft_id: str, kind: str, units: str = "mm", user: str | None = None,
                   ident: Identity = Depends(auth.current_identity)):
        """Read-only, idempotent export download (fai, traveler, qif, quote, print, inspection,
        erp, packet). Never writes files to disk in the workspace or mutates SQLite. Use
        ``POST /drafts/{id}/exports/{kind}`` to persist and audit an export bundle."""
        d, shop, sha, _actor, _at, printed = _prepare_export(draft_id, kind, units, user, ident)
        data, fname, media_type = _render_export(d, kind, units, shop, sha, printed)
        return Response(content=data, media_type=media_type,
                        headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    _SAFE_EXPORT_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")

    def _safe_export_dest(out_dir: Path, raw_fname: str) -> Path:
        name = str(raw_fname or "")
        if not _SAFE_EXPORT_NAME_RE.fullmatch(name) or ".." in Path(name).parts or "/" in name or "\\" in name:
            raise HTTPException(400, "invalid export filename")
        dest = (out_dir / sanitize_path_value(name)).resolve()
        if not dest.is_relative_to(out_dir.resolve()):
            raise HTTPException(400, "invalid export filename")
        return dest

    def _atomic_write_export(dest: Path, data: bytes) -> None:
        fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=f".{dest.stem}.", suffix=".tmp")
        os.close(fd)
        tmp_p = Path(tmp_name)
        try:
            tmp_p.write_bytes(data)
            os.replace(tmp_p, dest)
        except BaseException:
            tmp_p.unlink(missing_ok=True)
            raise

    @r.post("/drafts/{draft_id}/exports/{kind}")
    def post_export(draft_id: str, kind: str, units: str = "mm", user: str | None = None,
                    ident: Identity = Depends(auth.current_identity)):
        """Persist a generated export artifact under the draft directory, record an append-only
        audit entry (who, units, SHA-256), and return the file."""
        d, shop, sha, actor, at, printed = _prepare_export(draft_id, kind, units, user, ident, require_named=True)
        data, fname, media_type = _render_export(d, kind, units, shop, sha, printed)
        out_dir = svc.draft_dir(draft_id) / "exports" / units
        dest = _safe_export_dest(out_dir, fname)
        out_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(data).hexdigest()
        with svc.store.tx():
            _atomic_write_export(dest, data)
            try:
                svc.store.audit(draft_id, actor.user, "export", kind, None,
                                {"units": units, "file": dest.name, "sha256": digest, "approval_sha256": sha,
                                 "status": d.status.value, "superseded_by": printed.superseded_by},
                                at=at, auth=actor.stamp())
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
        return Response(content=data, media_type=media_type,
                        headers={"Content-Disposition": f'attachment; filename="{dest.name}"'})

    @r.post("/drafts/{draft_id}/exports")
    def post_export_bundle(draft_id: str, body: dict | None = Body(default=None),
                           ident: Identity = Depends(auth.current_identity)):
        """Persist and audit a bundle of exports for ``draft_id`` in one call."""
        b = dict(body or {})
        units = str(b.get("units") or "mm")
        if units not in ("mm", "in"):
            raise HTTPException(422, "units is mm or in")
        user = b.get("user")
        shop = svc._shop_or_none()
        req_kinds = b.get("kinds") or (["traveler", "fai", "qif"] + (["quote"] if shop is not None else []))
        if not isinstance(req_kinds, list) or not req_kinds:
            raise HTTPException(422, "kinds must be a non-empty list of export kinds")
        out_dir = svc.draft_dir(draft_id) / "exports" / units
        staged = []
        for k in req_kinds:
            ks = str(k).strip().lower()
            d, s_obj, sha, actor, at, printed = _prepare_export(draft_id, ks, units, user, ident, require_named=True)
            data, fname, _media = _render_export(d, ks, units, s_obj, sha, printed)
            dest = _safe_export_dest(out_dir, fname)
            digest = hashlib.sha256(data).hexdigest()
            staged.append((ks, d, sha, actor, at, printed, dest, data, digest))
        out_dir.mkdir(parents=True, exist_ok=True)
        files_meta = []
        written: list[Path] = []
        try:
            with svc.store.tx():
                for ks, d, sha, actor, at, printed, dest, data, digest in staged:
                    _atomic_write_export(dest, data)
                    written.append(dest)
                    svc.store.audit(draft_id, actor.user, "export", ks, None,
                                    {"units": units, "file": dest.name, "sha256": digest, "approval_sha256": sha,
                                     "status": d.status.value, "superseded_by": printed.superseded_by},
                                    at=at, auth=actor.stamp())
                    files_meta.append({"kind": ks, "filename": dest.name, "bytes": len(data), "sha256": digest})
        except BaseException:
            for written_path in written:
                written_path.unlink(missing_ok=True)
            raise
        return {"draft_id": draft_id, "units": units, "files": files_meta}

    # ---------- shop validation shortcut ----------

    @r.get("/shop/validate")
    def validate_shop():
        """Validate the current shop configuration (registered ahead of /shop/{section})."""
        from mfgr.shopconf.validate import problems

        probs = problems(svc.shop_file.load())
        return {"ok": len(probs) == 0, "count": len(probs), "errors": probs, "problems": probs}

    dec = decisions_api.Decisions(svc)
    if dec.apply not in svc.after_draft:
        svc.after_draft.append(dec.apply)
    # decisions first: its /shop/review-rules must win over the shop router's /shop/{section}
    from mfgr.api import assembly as assembly_api
    from mfgr.assembly.service import AssemblyService

    asm_svc = AssemblyService(store=svc.store, data_dir=svc.data_dir, shop_fn=svc._shop_or_none,
                              runner_fn=lambda: svc.runner)
    app.state.assemblies = asm_svc

    # ---------- projects & per-project dashboards ----------

    @r.get("/projects")
    def list_projects(project: str | None = None, sort: str = "name", q: str | None = None):
        """All projects with per-project dashboard counts (parts, drawings, assemblies, releases, shop usage)."""
        if sort not in projects_api.PROJECT_SORTS:
            raise HTTPException(422, f"sort is one of {', '.join(projects_api.PROJECT_SORTS)}")
        return projects_api.projects_overview(svc, asm_svc, project=project, sort=sort, q=q)

    @r.get("/projects/{project}/dashboard")
    def get_project_dashboard(project: str):
        """Per-project dashboard metrics for one project."""
        ov = projects_api.projects_overview(svc, asm_svc, project=project)
        if ov["selected"] is None:
            raise HTTPException(404, f"project not found: {project}")
        return ov["selected"]

    # ---------- compare & project TDP package ZIP ----------

    @r.get("/compare")
    def compare_revisions(base_project: str | None = None, target_project: str | None = None,
                          base_rev: str | None = None, target_rev: str | None = None,
                          base_draft: str | None = None, target_draft: str | None = None,
                          project: str | None = None, base: str | None = None, target: str | None = None,
                          ident: Identity = Depends(auth.current_identity)):
        """Deterministic JSON diff between two projects, revisions, or drafts."""
        actor = _acting_or_local_anon(ident, None, "compare", REVIEWER)
        return compare_scopes(
            svc, asm_svc,
            base_project=base_project, target_project=target_project,
            base_rev=base_rev, target_rev=target_rev,
            base_draft=base_draft, target_draft=target_draft,
            project=project, base=base, target=target,
            identity=actor,
        )

    def _tdp_zip_response(
        project: str,
        units: str,
        user: str | None,
        ident: Identity,
        *,
        require_named: bool,
        record_audit: bool,
    ) -> Response:
        if units not in ("mm", "in"):
            raise HTTPException(422, "units is mm or in")
        if projects_api.projects_overview(svc, asm_svc, project=project)["selected"] is None:
            raise HTTPException(404, f"project {project!r} not found")
        need_role = APPROVER if svc._shop_or_none() is not None else REVIEWER
        actor = _acting_or_local_anon(ident, user, "a project package", need_role, require_named=require_named)
        zip_bytes, manifest = build_project_package_zip(svc, project, asm_svc, printed_by=actor.user, units=units)
        if record_audit:
            digest = hashlib.sha256(zip_bytes).hexdigest()
            drafts_in_proj = svc.index.page(project=project, limit=1)["rows"]
            if drafts_in_proj:
                svc.store.audit(
                    drafts_in_proj[0]["id"],
                    actor.user,
                    "project_package",
                    "project",
                    None,
                    {"project": project, "units": units, "sha256": digest, "entries": len(manifest)},
                    auth=actor.stamp(),
                )
        safe_proj = re.sub(r"[^A-Za-z0-9._-]+", "_", project).strip("_") or "project"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{safe_proj}_TDP.zip"'},
        )

    @r.get("/projects/{project}/package.zip")
    def get_project_package_zip(project: str, units: str = "mm", user: str | None = None,
                                ident: Identity = Depends(auth.current_identity)):
        """Read-only in-memory Technical Data Package (TDP) ZIP with MANIFEST_SHA256.json."""
        return _tdp_zip_response(project, units, user, ident, require_named=False, record_audit=False)

    @r.post("/projects/{project}/package.zip")
    def post_project_package_zip(project: str, units: str = "mm", user: str | None = None,
                                 ident: Identity = Depends(auth.current_identity)):
        """Build, audit, and stream the project Technical Data Package (TDP) ZIP with MANIFEST_SHA256.json."""
        return _tdp_zip_response(project, units, user, ident, require_named=True, record_audit=True)

    asm_r = assembly_api.router(asm_svc, lambda: svc.backend_factory(svc.carbon), svc.carbon.backend,
                                jobs=asm_jobs)
    for router in (open_r, r, decisions_api.router(svc), shop_api.router(svc, asm_svc=asm_svc), ops.ops_router(svc), asm_r):
        app.include_router(router)
        app.include_router(router, prefix="/api", include_in_schema=False)

    # plugin routes get the same sign-in dependency as the core routes (r above)
    mount_plugin_routers(app, plugin_registry, service=svc, dependencies=[Depends(auth.current_identity)])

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
