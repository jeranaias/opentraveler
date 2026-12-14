"""REST routes for assemblies (mounted by mfgr.api.app at /assemblies and /api/assemblies).

Edits and proposals need the reviewer role; answers are a person's (reviewer role, never
an agent: the MCP tools only propose); approval and release need the approver role. Every
change is audited and returns the assembly view.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import inspect
import io
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from mfgr.api import auth
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.api.package_zip import render_assembly_preview_traveler_pdf
from mfgr.api.runner import AssemblyJobManager
from mfgr.api.service import MIN_WAIVER_REASON, sanitize_payload
from mfgr.assembly import bom_io
from mfgr.assembly import checks as checks_mod
from mfgr.assembly import dfa as dfa_mod
from mfgr.assembly import docs as docs_mod
from mfgr.assembly import mbom as mbom_mod
from mfgr.assembly import scene as scene_mod
from mfgr.assembly import support as support_mod
from mfgr.assembly.bom_io import to_rows
from mfgr.assembly.draft import kits
from mfgr.assembly.model import approval_hash, approval_hash_matches
from mfgr.assembly.service import AsmConflict, AsmInvalid, AsmNotFound, AssemblyService

MAX_BYTES = 200 * 1024 * 1024


_SAFE_CD_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_header_filename(stem: str, suffix: str) -> str:
    """Return a clean, Content-Disposition-safe filename with no CR/LF/quote/path separators."""
    clean = _SAFE_CD_RE.sub("_", str(stem or "")).strip("._-") or "assembly"
    return f"{clean}{suffix}"


def _bom_csv_response(d, kind: str) -> Response:
    rows = to_rows(d.ebom if kind == "ebom" else d.mbom)
    buf = io.StringIO()
    if rows:
        cols = list(dict.fromkeys([*rows[0].keys(), "phantom", "origin"]))
    else:
        cols = ["level", "find", "part_number", "revision", "description", "qty", "unit", "phantom", "origin"]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for row in rows:
        w.writerow(row)
    return Response(
        buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{_safe_header_filename(d.root, f"_{kind}.csv")}"'},
    )


def _kits_csv_bytes(d, group_by: str) -> str:
    cols = [
        "group", "partner", "op_seq", "op_title", "work_center_id",
        "item_type", "find", "part_number", "description", "qty", "unit", "basis", "location",
    ]
    flat: list[dict[str, Any]] = []
    for k in kits(d):
        partner = k.get("partner") or "Unassigned"
        grp = partner if group_by == "partner" else f"Op {k['seq']}"
        for r in k.get("rows") or []:
            flat.append({
                "group": grp,
                "partner": partner,
                "op_seq": k["seq"],
                "op_title": k["title"],
                "work_center_id": k.get("work_center_id") or "",
                "item_type": "part",
                "find": r.get("find", ""),
                "part_number": r["part_number"],
                "description": r.get("description", ""),
                "qty": r.get("qty", 1),
                "unit": r.get("unit", "ea"),
                "basis": r.get("basis") or "each",
                "location": r.get("location", ""),
            })
        for f in k.get("fixtures_stage") or []:
            flat.append({
                "group": grp,
                "partner": partner,
                "op_seq": k["seq"],
                "op_title": k["title"],
                "work_center_id": k.get("work_center_id") or "",
                "item_type": "fixture_stage",
                "find": "FX+",
                "part_number": f["part_number"],
                "description": f.get("description", ""),
                "qty": 1,
                "unit": "ea",
                "basis": "each",
                "location": "tooling (stage)",
            })
        for f in k.get("fixtures_return") or []:
            flat.append({
                "group": grp,
                "partner": partner,
                "op_seq": k["seq"],
                "op_title": k["title"],
                "work_center_id": k.get("work_center_id") or "",
                "item_type": "fixture_return",
                "find": "FX-",
                "part_number": f["part_number"],
                "description": f.get("description", ""),
                "qty": 1,
                "unit": "ea",
                "basis": "each",
                "location": "tooling (return)",
            })
    if group_by == "partner":
        flat.sort(key=lambda r: (r["partner"], int(r["op_seq"]), r["item_type"], str(r["find"]), r["part_number"]))
    else:
        flat.sort(key=lambda r: (int(r["op_seq"]), r["item_type"], str(r["find"]), r["part_number"]))
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    for row in flat:
        w.writerow(row)
    return buf.getvalue()


def _validate_waypoints(raw: Any) -> list[list[float]]:
    if not isinstance(raw, list) or not raw:
        raise HTTPException(422, "path must be a non-empty list of [x, y, z] waypoints (mm)")
    pts: list[list[float]] = []
    for p in raw:
        if not isinstance(p, (list, tuple)) or len(p) != 3:
            raise HTTPException(422, "each waypoint must be a 3-element [x, y, z] coordinate")
        try:
            pts.append([float(p[0]), float(p[1]), float(p[2])])
        except (TypeError, ValueError):
            raise HTTPException(422, "waypoint coordinates must be numbers") from None
    if any(abs(c) > 1e-9 for c in pts[-1]):
        pts.append([0.0, 0.0, 0.0])
    return pts


def view(svc: AssemblyService, asm_id: str) -> dict:
    d = svc.get(asm_id)
    out = d.model_dump(mode="json")
    out["bom_rows"] = {"ebom": to_rows(d.ebom), "mbom": to_rows(d.mbom)}
    out["diff"] = mbom_mod.diff(d)
    out["kits"] = kits(d)
    out["approval_valid"] = approval_hash_matches(d, d.approval_sha256)
    job = svc.last_release(asm_id) if d.status == "released" else None
    out["release"] = None if not job else {"backend": job["backend"], "by": job["requested_by"],
                                           "at": job["updated_at"], "result": job.get("result")}
    shop = svc.shop()
    out["shop_work_centers"] = [{"id": w.id, "name": w.name, "kind": w.kind} for w in (shop.work_centers if shop else [])]
    out["release_summary"] = checks_mod.release_summary(d, shop)
    out["dfa"] = dfa_mod.analyse_dfa(d, shop=shop).model_dump(mode="json")
    from mfgr.assembly.rollup import rollup
    out["rollup"] = d.rollup or rollup(d, shop, svc.bounds(d))
    return sanitize_payload(out)


def _who(ident: Identity, user: str | None, what: str, role: str = REVIEWER) -> str:
    return auth.acting(ident, user, what, role).user


def router(svc: AssemblyService, backend_factory, backend_name: str, target_fn=None,
           jobs: AssemblyJobManager | None = None) -> APIRouter:
    r = APIRouter(dependencies=[Depends(auth.current_identity)])
    job_mgr = jobs or AssemblyJobManager(max_workers=4)

    def guard(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except AsmNotFound as e:
            raise HTTPException(404, f"not found: {e.args[0] if e.args else ''}") from None
        except AsmInvalid as e:
            raise HTTPException(422, str(e)) from None
        except AsmConflict as e:
            raise HTTPException(409, e.detail) from None

    @r.get("/assemblies")
    def list_assemblies(project: str | None = None, q: str | None = None,
                        status: str | None = None, sort: str = "updated"):
        return svc.list(project=project, q=q, status=status, sort=sort)

    @r.get("/assemblies/jobs")
    def list_assembly_jobs():
        return {"jobs": job_mgr.list_jobs()}

    @r.get("/assemblies/jobs/{job_id}")
    def get_assembly_job(job_id: str):
        rec = job_mgr.get(job_id)
        if rec is None:
            raise HTTPException(404, f"unknown assembly job {job_id}")
        return rec

    @r.post("/assemblies", status_code=202)
    async def create(request: Request,
                     bom: UploadFile = File(...), sequence: UploadFile | None = File(None),
                     step: UploadFile | None = File(None), meshes_: list[UploadFile] = File(default=[], alias="meshes"),
                     project: str | None = Form(None), declared_mass_kg: float | None = Form(None),
                     declared_cg_mm: str | None = Form(None), fixtures: str | None = Form(None),
                     release_after: str | None = Form(None), process_pack: str | None = Form(None),
                     user: str | None = Form(None), sync: bool | None = None,
                     ident: Identity = Depends(auth.current_identity)):
        """An indented BOM (csv / xlsx / json), with an optional build sequence (json), an
        assembly STEP (placements), item meshes (stl / glb) and fixture items (json list).

        Dispatches heavy mesh/collision analysis onto a bounded background worker pool (<= 4
        threads) so the FastAPI event loop stays responsive. ``POST /api/assemblies`` returns
        ``202 Accepted`` with ``{job_id, assembly_id, status}`` by default (pass ``?sync=true``
        for synchronous test creation). Legacy ``POST /assemblies`` runs off the event loop and
        returns ``201`` unless ``?sync=false`` is given."""
        who = _who(ident, user, "an assembly import")
        total = 0

        async def read(f: UploadFile | None) -> bytes | None:
            nonlocal total
            if f is None:
                return None
            b = await f.read()
            total += len(b)
            if total > MAX_BYTES:
                raise HTTPException(413, "upload too large")
            return b

        bb = await read(bom)
        seq = await read(sequence)
        st = await read(step)
        ms = {}
        for f in meshes_ or []:
            ms[Path(f.filename or "mesh").name] = await read(f)
        cg = None
        if declared_cg_mm:
            try:
                cg = tuple(float(x) for x in json.loads(declared_cg_mm))
                assert len(cg) == 3
            except (ValueError, AssertionError, TypeError):
                raise HTTPException(422, "declared_cg_mm is a JSON list of three numbers") from None
        fx = None
        if fixtures:
            try:
                fx = json.loads(fixtures)
                assert isinstance(fx, list)
            except (ValueError, AssertionError):
                raise HTTPException(422, "fixtures is a JSON list of items") from None

        bom_name = bom.filename or "bom.csv"
        # Fast pre-validation of BOM & sequence so malformed uploads fail immediately with 422
        try:
            bom_io.load_bom(bb or b"", bom_name)
            if seq:
                bom_io.load_sequence(seq)
        except (bom_io.BomError, ValueError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from None

        rel_after = [x for x in re.split(r"[;,\s]+", release_after or "") if x]

        def _execute() -> tuple[str, dict[str, Any]]:
            d = svc.create(bb, bom_name, who, sequence=seq, step=st, meshes=ms,
                           project=project, declared_mass_kg=declared_mass_kg, declared_cg_mm=cg, fixtures=fx,
                           release_after=rel_after, process_pack=process_pack)
            return d.id, view(svc, d.id)

        raw_path = request.url.path or ""
        mount_prefix = raw_path.rsplit("/assemblies", 1)[0].rstrip("/") if "/assemblies" in raw_path else ""
        root_prefix = (request.scope.get("root_path") or "").rstrip("/")
        if root_prefix and not mount_prefix.startswith(root_prefix):
            status_prefix = f"{root_prefix}{mount_prefix}"
        else:
            status_prefix = mount_prefix
        is_api_prefix = mount_prefix == "/api" or raw_path.startswith("/api/")
        run_sync = sync if sync is not None else (not is_api_prefix)
        if run_sync:
            loop = asyncio.get_running_loop()
            fut = job_mgr.submit_future(_execute)
            try:
                _asm_id, res_view = await asyncio.wrap_future(fut, loop=loop)
            except AsmNotFound as e:
                raise HTTPException(404, f"not found: {e.args[0] if e.args else ''}") from None
            except AsmInvalid as e:
                raise HTTPException(422, str(e)) from None
            except AsmConflict as e:
                raise HTTPException(409, e.detail) from None
            return JSONResponse(res_view, status_code=201)

        rec = job_mgr.submit(_execute)
        return JSONResponse(
            {
                "job_id": rec["job_id"],
                "assembly_id": rec["assembly_id"],
                "status": rec["status"],
                "status_url": f"{status_prefix}/assemblies/jobs/{rec['job_id']}",
            },
            status_code=202,
        )

    @r.get("/assemblies/{asm_id}")
    def get_one(asm_id: str):
        return guard(view, svc, asm_id)

    @r.get("/assemblies/{asm_id}/scene")
    def get_scene(asm_id: str):
        d = guard(svc.get, asm_id)
        bounds = svc.bounds(d)
        sc = scene_mod.scene(d, bounds)
        sc["ops"] = [{"seq": o.seq, "title": o.title, "kind": o.kind, "fixtures": o.fixtures,
                      "fixtures_after_insert": list(getattr(o, "fixtures_after_insert", ()) or ()),
                      "works_on": o.works_on, "partner": o.partner} for o in d.ordered_ops()]
        # item meshes as immutable content-addressed assets (fetched once, cached for good)
        sc["blobs"] = svc.blob_urls(d)
        sc["support"] = support_mod.scene_support(d)
        from mfgr.assembly import collide

        sc["steps"] = collide.scene_steps(d, bounds=bounds)
        return sc

    @r.get("/assemblies/{asm_id}/mesh/{pn}")
    def get_mesh(asm_id: str, pn: str):
        pn = pn[:-4] if pn.endswith(".glb") else pn
        p = guard(svc.mesh_path, asm_id, pn)
        if p is None:
            raise HTTPException(404, f"no mesh for {pn}")
        url = svc.blob_urls(svc.get(asm_id)).get(pn)
        if url:  # the immutable copy under /blobs (relative: the API root is the router's prefix)
            return RedirectResponse(f"../../..{url}", status_code=307)
        return FileResponse(p, media_type="model/gltf-binary")

    @r.get("/assemblies/{asm_id}/history")
    def history(asm_id: str):
        return guard(svc.history, asm_id)

    @r.get("/assemblies/{asm_id}/kits")
    def get_kits(asm_id: str):
        return kits(guard(svc.get, asm_id))

    @r.get("/assemblies/{asm_id}/dfa")
    def get_dfa(asm_id: str):
        d = guard(svc.get, asm_id)
        return dfa_mod.analyse_dfa(d, shop=svc.shop()).model_dump(mode="json")

    @r.get("/assemblies/{asm_id}/dfa/change-requests")
    def get_dfa_change_requests(asm_id: str):
        d = guard(svc.get, asm_id)
        rep = dfa_mod.analyse_dfa(d, shop=svc.shop())
        payload = json.dumps(dfa_mod.change_requests(rep), indent=2)
        return Response(payload, media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{_safe_header_filename(d.root, "_dfa_change_requests.json")}"'})

    @r.get("/assemblies/{asm_id}/dfa/change-requests/{finding_id}")
    def get_dfa_change_request_one(asm_id: str, finding_id: str):
        d = guard(svc.get, asm_id)
        rep = dfa_mod.analyse_dfa(d, shop=svc.shop())
        cr = dfa_mod.change_request_for(rep, finding_id)
        if cr is None:
            raise HTTPException(404, f"no DFA finding {finding_id}")
        fn = _safe_header_filename(d.root, f"_{cr['id']}.json")
        return Response(json.dumps(cr, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{fn}"'})

    @r.post("/assemblies/{asm_id}/mbom/{action}")
    def mbom_edit(asm_id: str, action: str, body: dict[str, Any] = Body(...),
                  ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "an MBOM change")
        guard(svc.mbom_edit, asm_id, action, body, who, str(body.get("reason") or ""))
        return view(svc, asm_id)

    @r.patch("/assemblies/{asm_id}/operations/{seq}")
    def edit_op(asm_id: str, seq: int, body: dict[str, Any] = Body(...),
                ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "an op edit")
        guard(svc.edit_op, asm_id, seq, dict(body.get("changes") or {}), who, body.get("reason"))
        return view(svc, asm_id)

    def _update_op_path_impl(asm_id: str, seq: int, body: dict[str, Any], ident: Identity) -> dict:
        who = _who(ident, body.get("user"), "editing insertion path waypoints")
        d = guard(svc.get, asm_id)
        op = d.op(seq)
        if op is None:
            raise HTTPException(404, f"no op {seq}")
        reason = str(body.get("reason") or "updated insertion path waypoints").strip()

        def _resolve_line(key: str) -> str:
            if any(c.line == key for c in op.consumes):
                return key
            # Also match by child part_number on this op's consumed lines
            for c in op.consumes:
                ln = d.mbom.line(c.line)
                if ln is not None and ln.child == key:
                    return c.line
            return key

        updates: dict[str, list[list[float]]] = {}
        if isinstance(body.get("paths"), dict) and body["paths"]:
            for raw_k, raw_pts in body["paths"].items():
                updates[_resolve_line(str(raw_k))] = _validate_waypoints(raw_pts)
        else:
            raw_pts = body.get("path") if body.get("path") is not None else body.get("waypoints")
            if raw_pts is None:
                raise HTTPException(422, "send {line, path: [[x,y,z], ...]} or {paths: {line: [[x,y,z], ...]}}")
            pts = _validate_waypoints(raw_pts)
            target_line = body.get("line") or body.get("part_ref")
            if not target_line:
                if len(op.consumes) == 1:
                    target_line = op.consumes[0].line
                else:
                    raise HTTPException(422, "specify line (or part_ref) when op consumes multiple lines")
            updates[_resolve_line(str(target_line))] = pts

        updater = getattr(svc, "update_op_path", None)
        if callable(updater):
            params = inspect.signature(updater).parameters
            if "paths" in params:
                guard(updater, asm_id, seq, paths=updates, who=who, reason=reason)
            else:
                for lid, pts in updates.items():
                    guard(updater, asm_id, seq, lid, pts, who, reason)
        else:
            merged = {**dict(op.paths or {}), **updates}
            guard(svc.edit_op, asm_id, seq, {"paths": merged}, who, reason)
        return view(svc, asm_id)

    @r.patch("/assemblies/{asm_id}/ops/{seq}/path")
    def patch_op_path(asm_id: str, seq: int, body: dict[str, Any] = Body(...),
                      ident: Identity = Depends(auth.current_identity)):
        """Update insertion path waypoints on an operation without deleting MBOM lines."""
        return _update_op_path_impl(asm_id, seq, body, ident)

    @r.patch("/assemblies/{asm_id}/operations/{seq}/path")
    def patch_operation_path(asm_id: str, seq: int, body: dict[str, Any] = Body(...),
                             ident: Identity = Depends(auth.current_identity)):
        """Alias for ``PATCH /assemblies/{asm_id}/ops/{seq}/path``."""
        return _update_op_path_impl(asm_id, seq, body, ident)

    @r.post("/assemblies/{asm_id}/operations/reorder")
    def reorder(asm_id: str, body: dict[str, Any] = Body(...), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "reordering ops")
        raw_order = body.get("order")
        if raw_order is None or not isinstance(raw_order, list):
            raise HTTPException(422, "order must be a list of operation sequence integers")
        order: list[int] = []
        for x in raw_order:
            if isinstance(x, bool):
                raise HTTPException(422, "order entries must be integers")
            try:
                order.append(int(x))
            except (TypeError, ValueError):
                raise HTTPException(422, "order entries must be integers") from None
        guard(svc.reorder, asm_id, order, who, str(body.get("reason") or ""))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/operations")
    def add_op(asm_id: str, body: dict[str, Any] = Body(...), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "adding an op")
        guard(svc.add_op, asm_id, body.get("after"), str(body.get("title") or ""), str(body.get("kind") or "bench"),
              who, body.get("reason"))
        return view(svc, asm_id)

    @r.delete("/assemblies/{asm_id}/operations/{seq}")
    def delete_op(asm_id: str, seq: int, body: dict[str, Any] = Body(default={}),
                  ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "deleting an op")
        guard(svc.delete_op, asm_id, seq, who, str(body.get("reason") or ""))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/consume")
    def consume(asm_id: str, body: dict[str, Any] = Body(...), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "moving a part to another op")
        guard(svc.move_consume, asm_id, str(body.get("line")), int(body.get("to")), who, body.get("reason"),
              body.get("qty"))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/sequence")
    async def redraft(asm_id: str, sequence: UploadFile | None = File(None), reason: str = Form(...),
                      user: str | None = Form(None), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, user, "re-drafting the routing")
        data = await sequence.read() if sequence is not None else None
        guard(svc.redraft_sequence, asm_id, who, data, reason)
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/declared")
    def declared(asm_id: str, body: dict[str, Any] = Body(...), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "the declared mass")
        guard(svc.set_declared, asm_id, who, str(body.get("reason") or ""), body.get("mass_kg"), body.get("cg_mm"))
        return view(svc, asm_id)

    @r.get("/assemblies/{asm_id}/questions")
    def questions(asm_id: str, open_only: bool = True):
        d = guard(svc.get, asm_id)
        return [q.model_dump(mode="json") for q in d.questions if not open_only or q.status != "answered"]

    @r.post("/assemblies/{asm_id}/questions/{qid:path}/propose")
    def propose(asm_id: str, qid: str, body: dict[str, Any] = Body(...),
                ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "a proposed answer")
        guard(svc.propose, asm_id, qid, dict(body.get("value") or {}), who, body.get("reason"))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/questions/{qid:path}/answer")
    def answer(asm_id: str, qid: str, body: dict[str, Any] = Body(...),
               ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "an answer")
        guard(svc.answer, asm_id, qid, body.get("value"), who, body.get("reason"),
              bool(body.get("accept_proposal")))
        return view(svc, asm_id)

    @r.get("/assemblies/{asm_id}/contacts")
    def get_contacts(asm_id: str, orientation: str = "upright"):
        from mfgr.assembly import propose as propose_mod

        d = guard(svc.get, asm_id)
        try:
            return propose_mod.contact_graph(d, orientation)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None

    @r.post("/assemblies/{asm_id}/propose")
    def run_proposer(asm_id: str, body: dict[str, Any] = Body(default={}),
                     ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "running the deterministic proposer")
        guard(svc.propose_plan, asm_id, who, body.get("reason"))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/suggestions/confirm-all")
    def confirm_all_suggestions(asm_id: str, body: dict[str, Any] = Body(default={}),
                                ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "confirming proposer suggestions")
        guard(svc.confirm_all_suggestions, asm_id, who, body.get("reason"))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/suggestions/{sid:path}/confirm")
    def confirm_suggestion(asm_id: str, sid: str, body: dict[str, Any] = Body(default={}),
                           ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "confirming a suggestion")
        guard(svc.confirm_suggestion, asm_id, sid, who, body.get("reason"))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/suggestions/{sid:path}/reject")
    def reject_suggestion(asm_id: str, sid: str, body: dict[str, Any] = Body(...),
                          ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "rejecting a suggestion")
        guard(svc.reject_suggestion, asm_id, sid, who, str(body.get("reason") or ""))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/waivers")
    def add_waiver(asm_id: str, body: dict[str, Any] = Body(...), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "waiving a release gate", APPROVER)
        op_val = body.get("op") if body.get("op") is not None else body.get("op_seq")
        op_seq: int | None = None
        if op_val is not None and str(op_val).strip() != "":
            if isinstance(op_val, bool):
                raise HTTPException(422, "op_seq must be an integer")
            try:
                op_seq = int(op_val)
            except (TypeError, ValueError):
                raise HTTPException(422, "op_seq must be an integer") from None
        ref_val = body.get("ref") or body.get("part_ref")
        guard(svc.waive_gate, asm_id, str(body.get("gate") or ""), str(body.get("reason") or ""), who,
              ref=ref_val, op=op_seq)
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/gates/{gate}/waive")
    def waive_gate_targeted(asm_id: str, gate: str, body: dict[str, Any] = Body(...),
                            ident: Identity = Depends(auth.current_identity)):
        """Record a substantive, targeted waiver for a release gate (requires reason >= 20 chars).
        Accepts ``{reason, role?, op_seq?, part_ref?, user?}``."""
        who = _who(ident, body.get("user"), "waiving a release gate", APPROVER)
        why = str(body.get("reason") or "").strip()
        if len(why) < MIN_WAIVER_REASON:
            raise HTTPException(
                422,
                f"gate waiver reason must be at least {MIN_WAIVER_REASON} characters",
            )
        op_val = body.get("op_seq") if body.get("op_seq") is not None else body.get("op")
        op_seq: int | None = None
        if op_val is not None and str(op_val).strip() != "":
            try:
                op_seq = int(op_val)
            except (TypeError, ValueError):
                raise HTTPException(422, "op_seq must be an integer") from None
        part_ref = str(body.get("part_ref") or body.get("ref") or "").strip() or None
        role = str(body.get("role") or "").strip() or None

        params = inspect.signature(svc.waive_gate).parameters
        kwargs: dict[str, Any] = {}
        if "role" in params:
            kwargs["role"] = role
        if "op_seq" in params:
            kwargs["op_seq"] = op_seq
        elif "op" in params:
            kwargs["op"] = op_seq
        if "part_ref" in params:
            kwargs["part_ref"] = part_ref
        elif "ref" in params:
            if op_seq is not None and part_ref and not part_ref.startswith("op:"):
                kwargs["ref"] = f"op:{op_seq}:{part_ref}"
            else:
                kwargs["ref"] = part_ref
        guard(svc.waive_gate, asm_id, gate, why, who, **kwargs)
        out = view(svc, asm_id)
        if role and out.get("waivers"):
            # Surface role on the newest waiver record when a legacy GateWaiver lacks the field
            latest = out["waivers"][-1]
            latest.setdefault("role", role)
            if part_ref:
                latest.setdefault("part_ref", part_ref)
            if op_seq is not None:
                latest.setdefault("op_seq", op_seq)
        return out

    @r.delete("/assemblies/{asm_id}/waivers/{waiver_id}")
    def delete_waiver(asm_id: str, waiver_id: str, body: dict[str, Any] = Body(default={}),
                      ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "revoking a gate waiver", APPROVER)
        guard(svc.revoke_waiver, asm_id, waiver_id, str(body.get("reason") or ""), who)
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/approve")
    def approve(asm_id: str, body: dict[str, Any] = Body(default={}), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "approval", APPROVER)
        guard(svc.approve, asm_id, who, body.get("reason"))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/release", status_code=202)
    def release(asm_id: str, background: BackgroundTasks, body: dict[str, Any] = Body(default={}),
                ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "release", APPROVER)
        job = guard(svc.start_release, asm_id, who, backend_name, target_fn() if target_fn else None)
        background.add_task(lambda: svc.run_release(job, backend_factory()))
        return {"job_id": job, "assembly_id": asm_id, "backend": backend_name, "status_url": f"/jobs/{job}"}

    @r.post("/assemblies/{asm_id}/serials")
    def serials(asm_id: str, body: dict[str, Any] = Body(default={}), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "making serials")
        guard(svc.add_serials, asm_id, who, body.get("serials"), body.get("count"))
        return view(svc, asm_id)

    @r.post("/assemblies/{asm_id}/serials/{serial}/ops/{seq}")
    def signoff(asm_id: str, serial: str, seq: int, body: dict[str, Any] = Body(...),
                ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "a traveler sign-off")
        act = body.get("actual_min")
        if act is not None and str(act).strip() == "":
            act = None
        guard(svc.signoff, asm_id, serial, seq, who, str(body.get("status") or "done"), body.get("values"),
              body.get("ncr"), body.get("note"), actual_min=act)
        return view(svc, asm_id)

    # ---------- documents (direct read-only routes + legacy /outputs) ----------

    @r.get("/assemblies/{asm_id}/traveler/preview.pdf")
    def traveler_preview_pdf(asm_id: str):
        """Stream a DRAFT-watermarked assembly traveler PDF even before assembly approval."""
        d = guard(svc.get, asm_id)
        pdf_bytes = render_assembly_preview_traveler_pdf(d, svc.shop())
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{_safe_header_filename(d.root, "_traveler_preview.pdf")}"'},
        )

    @r.get("/assemblies/{asm_id}/kits.pdf")
    def kits_pick_pdf(asm_id: str, group_by: str = "op"):
        """Stream a Kit Pick List PDF (``group_by=op`` or ``group_by=partner``)."""
        if group_by not in ("op", "partner"):
            raise HTTPException(422, "group_by must be 'op' or 'partner'")
        d = guard(svc.get, asm_id)
        shop = svc.shop()
        with tempfile.TemporaryDirectory(prefix="ot_kits_") as tmp:
            out_pdf = Path(tmp) / "kits.pdf"
            params = inspect.signature(docs_mod.kits_pdf).parameters
            if "group_by" in params:
                docs_mod.kits_pdf(d, out_pdf, shop=shop, group_by=group_by)
            else:
                target_d = d
                if group_by == "partner":
                    ordered = sorted(d.ordered_ops(), key=lambda o: (o.partner or "Unassigned", o.seq))
                    target_d = d.model_copy(update={"operations": ordered})
                docs_mod.kits_pdf(target_d, out_pdf, shop=shop)
            pdf_bytes = out_pdf.read_bytes()
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{_safe_header_filename(d.root, f"_kits_{group_by}.pdf")}"'},
        )

    @r.get("/assemblies/{asm_id}/kits.csv")
    def kits_pick_csv(asm_id: str, group_by: str = "op"):
        """Stream a Kit Pick List CSV (``group_by=op`` or ``group_by=partner``)."""
        if group_by not in ("op", "partner"):
            raise HTTPException(422, "group_by must be 'op' or 'partner'")
        d = guard(svc.get, asm_id)
        csv_text = _kits_csv_bytes(d, group_by)
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{_safe_header_filename(d.root, f"_kits_{group_by}.csv")}"'},
        )

    @r.get("/assemblies/{asm_id}/ebom.csv")
    def get_ebom_csv(asm_id: str):
        """Stream the assembly EBOM as CSV."""
        return _bom_csv_response(guard(svc.get, asm_id), "ebom")

    @r.get("/assemblies/{asm_id}/mbom.csv")
    def get_mbom_csv(asm_id: str):
        """Stream the assembly MBOM as CSV."""
        return _bom_csv_response(guard(svc.get, asm_id), "mbom")

    def _out(asm_id: str) -> Path:
        p = svc.dir(asm_id) / "outputs"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _key(d) -> str:
        body = json.dumps({"c": approval_hash(d), "s": d.status, "a": d.approved_by}, sort_keys=True)
        return hashlib.sha256(body.encode()).hexdigest()[:16]

    def _evict_stale_outputs(out: Path, current_key: str) -> None:
        """Evict cached output folders and files belonging to superseded approval-hash keys."""
        if not out.is_dir():
            return
        for entry in out.iterdir():
            nm = entry.name
            if nm.startswith("drawing_") and entry.is_dir():
                if not nm.startswith(f"drawing_{current_key}"):
                    shutil.rmtree(entry, ignore_errors=True)
            elif entry.is_file() and entry.suffix in (".html", ".pdf") and nm.startswith(
                ("instructions_", "kits_", "dfa_")
            ):
                _, _, key_part = entry.stem.rpartition("_")
                if key_part and key_part != current_key:
                    entry.unlink(missing_ok=True)

    @r.get("/assemblies/{asm_id}/outputs/{name}")
    def output(asm_id: str, name: str, exploded: bool = True):
        """drawing.pdf, drawing-<n>.svg, drawing-<n>.dxf, instructions.html, instructions.pdf,
        kits.html, kits.pdf, traveler-<serial>.html / .pdf, ebom.csv, mbom.csv."""
        d = guard(svc.get, asm_id)
        out = _out(asm_id)
        shop = svc.shop()
        k = _key(d)
        mark = None if d.status in ("approved", "released") else "DRAFT"

        def doc(kind: str, dest: Path, **kw) -> None:
            """Build a document in a worker process (the request waits; a crash fails only it)."""
            guard(svc.work, "document", {"draft": d.model_dump_json(), "kind": kind, "dest": str(dest),
                                         "meshes_dir": str(svc.dir(asm_id) / "meshes"),
                                         "shop": shop.model_dump_json() if shop is not None else None, **kw},
                  f"building {kind} for {d.root}")
        if name.startswith("drawing"):
            tag = f"{k}{'x' if exploded else 'i'}"
            folder = out / f"drawing_{tag}"
            if not (folder / "assembly_drawing.pdf").is_file():
                doc("drawing", folder, exploded=exploded, watermark=mark)
                _evict_stale_outputs(out, k)
            if name == "drawing.pdf":
                return FileResponse(folder / "assembly_drawing.pdf", media_type="application/pdf",
                                    filename=_safe_header_filename(d.root, "_assembly_drawing.pdf"))
            stem, _, ext = name.partition(".")
            try:
                n = int(stem.split("-", 1)[1])
            except (IndexError, ValueError):
                raise HTTPException(404, "drawing sheets are drawing-<n>.svg or .dxf") from None
            files = sorted(folder.glob(f"assembly_{n:02d}_*.{ext}"))
            if not files:
                raise HTTPException(404, f"no sheet {n}")
            media = {"svg": "image/svg+xml", "dxf": "application/dxf"}.get(ext, "application/octet-stream")
            return FileResponse(files[0], media_type=media)
        if name in ("instructions.html", "kits.html", "dfa.html"):
            p = out / f"{name.split('.')[0]}_{k}.html"
            if not p.is_file():
                doc(name, p)
                _evict_stale_outputs(out, k)
            return HTMLResponse(p.read_text(encoding="utf-8"))
        if name in ("instructions.pdf", "kits.pdf", "dfa.pdf"):
            p = out / f"{name.split('.')[0]}_{k}.pdf"
            if not p.is_file():
                doc(name, p)
                _evict_stale_outputs(out, k)
            return FileResponse(p, media_type="application/pdf", filename=_safe_header_filename(d.root, f"_{name}"))
        if name == "dfa-change-requests.json":
            rep = dfa_mod.analyse_dfa(d, shop=shop)
            return Response(json.dumps(dfa_mod.change_requests(rep), indent=2), media_type="application/json",
                            headers={"Content-Disposition": f'attachment; filename="{_safe_header_filename(d.root, "_dfa_change_requests.json")}"'})
        if name == "traveler-preview.pdf":
            pdf_bytes = render_assembly_preview_traveler_pdf(d, shop)
            return Response(content=pdf_bytes, media_type="application/pdf",
                            headers={"Content-Disposition": f'attachment; filename="{_safe_header_filename(d.root, "_traveler_preview.pdf")}"'})
        if name.startswith("traveler-"):
            sn, _, ext = name[len("traveler-"):].rpartition(".")
            unit = next((s for s in d.serials if s.serial == sn), None)
            if unit is None:
                raise HTTPException(404, f"no serial {sn}")
            if ext == "html":
                return HTMLResponse(docs_mod.traveler_html(d, unit, shop))
            if ext == "pdf":
                safe_sn = _safe_header_filename(sn, "")
                p = (out / f"traveler_{safe_sn}.pdf").resolve()
                if not p.is_relative_to(out.resolve()):
                    raise HTTPException(400, "invalid serial filename")
                doc("traveler.pdf", p, serial=sn, watermark=mark)
                return FileResponse(p, media_type="application/pdf",
                                    filename=_safe_header_filename(d.root, f"_SN{safe_sn}_traveler.pdf"))
        if name in ("ebom.csv", "mbom.csv"):
            return _bom_csv_response(d, name[:-4])
        raise HTTPException(404, f"unknown output {name}")

    return r

