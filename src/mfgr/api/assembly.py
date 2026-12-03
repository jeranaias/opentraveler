"""REST routes for assemblies (mounted by mfgr.api.app at /assemblies and /api/assemblies).

Edits and proposals need the reviewer role; answers are a person's (reviewer role, never
an agent: the MCP tools only propose); approval and release need the approver role. Every
change is audited and returns the assembly view.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from mfgr.api import auth
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.assembly import checks as checks_mod
from mfgr.assembly import dfa as dfa_mod
from mfgr.assembly import docs as docs_mod
from mfgr.assembly import mbom as mbom_mod
from mfgr.assembly import scene as scene_mod
from mfgr.assembly import support as support_mod
from mfgr.assembly.bom_io import to_rows
from mfgr.assembly.draft import kits
from mfgr.assembly.model import approval_hash
from mfgr.assembly.service import AsmConflict, AsmInvalid, AsmNotFound, AssemblyService

MAX_BYTES = 200 * 1024 * 1024


def view(svc: AssemblyService, asm_id: str) -> dict:
    d = svc.get(asm_id)
    out = d.model_dump(mode="json")
    out["bom_rows"] = {"ebom": to_rows(d.ebom), "mbom": to_rows(d.mbom)}
    out["diff"] = mbom_mod.diff(d)
    out["kits"] = kits(d)
    out["approval_valid"] = bool(d.approval_sha256 and d.approval_sha256 == approval_hash(d))
    job = svc.last_release(asm_id) if d.status == "released" else None
    out["release"] = None if not job else {"backend": job["backend"], "by": job["requested_by"],
                                           "at": job["updated_at"], "result": job.get("result")}
    shop = svc.shop()
    out["shop_work_centers"] = [{"id": w.id, "name": w.name, "kind": w.kind} for w in (shop.work_centers if shop else [])]
    out["release_summary"] = checks_mod.release_summary(d, shop)
    out["dfa"] = dfa_mod.analyse_dfa(d, shop=shop).model_dump(mode="json")
    from mfgr.assembly.rollup import rollup
    out["rollup"] = d.rollup or rollup(d, shop, svc.bounds(d))
    return out


def _who(ident: Identity, user: str | None, what: str, role: str = REVIEWER) -> str:
    return auth.acting(ident, user, what, role).user


def router(svc: AssemblyService, backend_factory, backend_name: str, target_fn=None) -> APIRouter:
    r = APIRouter(dependencies=[Depends(auth.current_identity)])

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
    def list_assemblies():
        return svc.list()

    @r.post("/assemblies", status_code=201)
    async def create(bom: UploadFile = File(...), sequence: UploadFile | None = File(None),
                     step: UploadFile | None = File(None), meshes_: list[UploadFile] = File(default=[], alias="meshes"),
                     project: str | None = Form(None), declared_mass_kg: float | None = Form(None),
                     declared_cg_mm: str | None = Form(None), fixtures: str | None = Form(None),
                     release_after: str | None = Form(None), process_pack: str | None = Form(None),
                     user: str | None = Form(None), ident: Identity = Depends(auth.current_identity)):
        """An indented BOM (csv / xlsx / json), with an optional build sequence (json), an
        assembly STEP (placements), item meshes (stl / glb) and fixture items (json list)."""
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
        d = guard(svc.create, bb, bom.filename or "bom.csv", who, sequence=seq, step=st, meshes=ms,
                  project=project, declared_mass_kg=declared_mass_kg, declared_cg_mm=cg, fixtures=fx,
                  release_after=[x for x in re.split(r"[;,\s]+", release_after or "") if x],
                  process_pack=process_pack)
        return view(svc, d.id)

    @r.get("/assemblies/{asm_id}")
    def get_one(asm_id: str):
        return guard(view, svc, asm_id)

    @r.get("/assemblies/{asm_id}/scene")
    def get_scene(asm_id: str):
        d = guard(svc.get, asm_id)
        sc = scene_mod.scene(d, svc.bounds(d))
        sc["ops"] = [{"seq": o.seq, "title": o.title, "kind": o.kind, "fixtures": o.fixtures, "works_on": o.works_on,
                      "partner": o.partner} for o in d.ordered_ops()]
        # item meshes as immutable content-addressed assets (fetched once, cached for good)
        sc["blobs"] = svc.blob_urls(d)
        sc["support"] = support_mod.scene_support(d)
        from mfgr.assembly import collide

        sc["steps"] = collide.scene_steps(d)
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
                        headers={"Content-Disposition": f'attachment; filename="{d.root}_dfa_change_requests.json"'})

    @r.get("/assemblies/{asm_id}/dfa/change-requests/{finding_id}")
    def get_dfa_change_request_one(asm_id: str, finding_id: str):
        d = guard(svc.get, asm_id)
        rep = dfa_mod.analyse_dfa(d, shop=svc.shop())
        cr = dfa_mod.change_request_for(rep, finding_id)
        if cr is None:
            raise HTTPException(404, f"no DFA finding {finding_id}")
        return Response(json.dumps(cr, indent=2), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{d.root}_{cr["id"]}.json"'})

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

    @r.post("/assemblies/{asm_id}/operations/reorder")
    def reorder(asm_id: str, body: dict[str, Any] = Body(...), ident: Identity = Depends(auth.current_identity)):
        who = _who(ident, body.get("user"), "reordering ops")
        guard(svc.reorder, asm_id, [int(x) for x in body.get("order") or []], who, str(body.get("reason") or ""))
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
        op_val = body.get("op")
        op_seq = int(op_val) if op_val is not None and str(op_val).strip() != "" else None
        guard(svc.waive_gate, asm_id, str(body.get("gate") or ""), str(body.get("reason") or ""), who,
              ref=body.get("ref"), op=op_seq)
        return view(svc, asm_id)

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

    # ---------- documents ----------

    def _out(asm_id: str) -> Path:
        p = svc.dir(asm_id) / "outputs"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _key(d) -> str:
        body = json.dumps({"c": approval_hash(d), "s": d.status, "a": d.approved_by}, sort_keys=True)
        return hashlib.sha256(body.encode()).hexdigest()[:16]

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
            if name == "drawing.pdf":
                return FileResponse(folder / "assembly_drawing.pdf", media_type="application/pdf",
                                    filename=f"{d.root}_assembly_drawing.pdf")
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
            return HTMLResponse(p.read_text(encoding="utf-8"))
        if name in ("instructions.pdf", "kits.pdf", "dfa.pdf"):
            p = out / f"{name.split('.')[0]}_{k}.pdf"
            if not p.is_file():
                doc(name, p)
            return FileResponse(p, media_type="application/pdf", filename=f"{d.root}_{name}")
        if name == "dfa-change-requests.json":
            rep = dfa_mod.analyse_dfa(d, shop=shop)
            return Response(json.dumps(dfa_mod.change_requests(rep), indent=2), media_type="application/json",
                            headers={"Content-Disposition": f'attachment; filename="{d.root}_dfa_change_requests.json"'})
        if name.startswith("traveler-"):
            sn, _, ext = name[len("traveler-"):].rpartition(".")
            unit = next((s for s in d.serials if s.serial == sn), None)
            if unit is None:
                raise HTTPException(404, f"no serial {sn}")
            if ext == "html":
                return HTMLResponse(docs_mod.traveler_html(d, unit, shop))
            if ext == "pdf":
                p = out / f"traveler_{sn}.pdf"
                doc("traveler.pdf", p, serial=sn)
                return FileResponse(p, media_type="application/pdf", filename=f"{d.root}_SN{sn}_traveler.pdf")
        if name in ("ebom.csv", "mbom.csv"):
            import csv
            import io

            rows = to_rows(d.ebom if name == "ebom.csv" else d.mbom)
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()) + ["phantom", "origin"], extrasaction="ignore",
                               lineterminator="\n")
            w.writeheader()
            for row in rows:
                w.writerow(row)
            return Response(buf.getvalue(), media_type="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="{d.root}_{name}"'})
        raise HTTPException(404, f"unknown output {name}")

    return r

