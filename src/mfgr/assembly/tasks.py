"""Assembly work that runs in the job runner's worker processes (mfgr.jobs.pool): turning the
uploaded item meshes into viewer GLBs, and building the documents (assembly drawing, work
instructions, kitting sheets, travelers). A crash or a memory blow-up there fails the one
request, never the server. Each handler takes ``(args: dict, progress)`` and returns plain
data; nothing here touches the database.

Without a runner (tests, a single-process server) the service calls the same functions in
its own process.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

Progress = Callable[[str], None]

#: largest face count kept per item mesh for the viewer and the drawings
VIEWER_MAX_FACES = 60000


def convert_meshes(jobs: list[dict], progress: Progress | None = None) -> dict:
    """``jobs``: [{pn, src, dest}] -> {"meshes": {pn: dest name}, "errors": {pn: message}}.
    Each source (STL, OBJ, PLY, GLB) is read, decimated to VIEWER_MAX_FACES and written as GLB."""
    from mfgr.assembly import bvh as bvh_mod
    from mfgr.assembly import mesh as mesh_mod

    ok: dict[str, str] = {}
    bad: dict[str, str] = {}
    for i, j in enumerate(jobs, start=1):
        if progress is not None and (i == 1 or i % 25 == 0):
            progress(f"reading meshes ({i}/{len(jobs)})")
        pn = str(j["pn"])
        dest = Path(j["dest"])
        tmp = dest.with_name(f".{dest.name}.tmp")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            m = mesh_mod.read_mesh(Path(j["src"]))
            m = mesh_mod.orient_outward(m)
            if len(m.f) > VIEWER_MAX_FACES:
                was_closed = bvh_mod.is_closed_mesh(m.f)
                m_dec = mesh_mod.decimate(m, VIEWER_MAX_FACES)
                # Preserve watertightness when voxel decimation opens a closed manifold:
                # open meshes disable O(log F) BVH ray-casting in collide.py and fall back
                # to O(N*M) generalized winding. Only force-decimate extreme (>4x) meshes.
                if (not was_closed) or bvh_mod.is_closed_mesh(m_dec.f) or len(m.f) > VIEWER_MAX_FACES * 4:
                    m = m_dec
            m = mesh_mod.orient_outward(m)
            mesh_mod.write_glb(m, tmp)
            tmp.replace(dest)
            ok[pn] = dest.name
        except Exception as e:  # noqa: BLE001 - isolate bad mesh jobs without dropping valid outputs
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError as cleanup_err:
                    bad[pn] = f"{type(e).__name__}: {e} (temp cleanup failed: {cleanup_err})"
                    continue
            bad[pn] = f"{type(e).__name__}: {e}"
            continue
    return {"meshes": ok, "errors": bad}


def load_meshes_checked(d, meshes_dir: str | Path) -> tuple[dict, list[str]]:
    """Load viewer GLBs from ``meshes_dir`` and return ``(meshes, missing_pns)``."""
    from mfgr.assembly import mesh as mesh_mod

    base = Path(meshes_dir)
    out = {}
    missing: list[str] = []
    for pn, it in sorted(d.mbom.items.items()):
        if it.mesh:
            p = base / Path(it.mesh).name
            if p.is_file():
                out[pn] = mesh_mod.read_glb(p)
            else:
                missing.append(pn)
        elif it.kind in ("part", "buy"):
            missing.append(pn)
    return out, missing


def load_meshes(d, meshes_dir: str | Path) -> dict:
    out, _ = load_meshes_checked(d, meshes_dir)
    return out


def build_document(d, kind: str, dest: str | Path, meshes_dir: str | Path, shop, *, exploded: bool = True,
                   watermark: str | None = None, serial: str | None = None,
                   progress: Progress | None = None) -> str:
    """Write one document and return its path. ``kind``: drawing (``dest`` is a folder that
    gets every sheet as SVG and DXF plus the multi-page PDF), instructions.html,
    instructions.pdf, kits.html, kits.pdf, traveler.pdf (with ``serial``)."""
    from mfgr.assembly import docs as docs_mod
    from mfgr.assembly import drawing as drawing_mod

    dest = Path(dest)
    say = progress or (lambda s: None)
    if kind == "drawing":
        say("drawing the assembly sheets")
        drawing_mod.write_drawings(d, load_meshes(d, meshes_dir), dest, shop, exploded=exploded,
                                   date=(d.approved_at or d.created_at)[:10], watermark=watermark)
        return str(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if kind == "instructions.html":
        say("drawing the step pictures")
        dest.write_text(docs_mod.booklet_html(d, load_meshes(d, meshes_dir), shop), encoding="utf-8")
    elif kind == "instructions.pdf":
        say("drawing the step pictures")
        docs_mod.booklet_pdf(d, load_meshes(d, meshes_dir), dest, shop)
    elif kind == "kits.html":
        dest.write_text(docs_mod.kits_html(d, shop), encoding="utf-8")
    elif kind == "kits.pdf":
        docs_mod.kits_pdf(d, dest, shop)
    elif kind == "dfa.html":
        from mfgr.assembly import dfa as dfa_mod

        rep = dfa_mod.analyse_dfa(d, shop=shop)
        dest.write_text(dfa_mod.dfa_html(d, rep, shop), encoding="utf-8")
    elif kind == "dfa.pdf":
        from mfgr.assembly import dfa as dfa_mod

        rep = dfa_mod.analyse_dfa(d, shop=shop)
        dfa_mod.dfa_pdf(d, rep, dest, shop)
    elif kind == "traveler.pdf":
        unit = next((s for s in d.serials if s.serial == serial), None)
        if unit is None:
            raise ValueError(f"no serial {serial}")
        docs_mod.traveler_pdf(d, unit, dest, shop)
    else:
        raise ValueError(f"unknown document {kind}")
    return str(dest)


# ---------- worker handlers ----------

def meshes(args: dict, progress: Progress) -> dict:
    return convert_meshes(args["jobs"], progress)


def document(args: dict, progress: Progress) -> dict:
    from mfgr.assembly.model import AssemblyDraft
    from mfgr.model import ShopConfig

    d = AssemblyDraft.model_validate_json(args["draft"])
    shop = ShopConfig.model_validate_json(args["shop"]) if args.get("shop") else None
    path = build_document(d, args["kind"], args["dest"], args["meshes_dir"], shop, exploded=args.get("exploded", True),
                          watermark=args.get("watermark"), serial=args.get("serial"), progress=progress)
    return {"path": path}


def _require_fresh_contacts(args: dict, d, dest: Path) -> str:
    """Validate non-empty contacts_key matches draft hash and exists cleanly on disk."""
    from mfgr.assembly import support
    from mfgr.assembly.model import Contacts

    ck = str(args.get("contacts_key") or "").strip()
    if not ck:
        raise ValueError("missing required non-empty contacts_key")
    expected = support.contacts_key(d)
    if ck != expected:
        raise ValueError(f"stale or mismatched contacts_key {ck!r} (expected {expected!r})")
    contacts_path = Path(args["contacts_path"]) if args.get("contacts_path") else (dest.parent / f"contacts_{ck}.json")
    if not contacts_path.is_file():
        raise FileNotFoundError(f"missing contacts file {contacts_path.name} for contacts_key {ck!r}")
    loaded = Contacts.model_validate_json(contacts_path.read_text(encoding="utf-8"))
    if loaded.key != ck:
        raise ValueError(f"stale contacts file {contacts_path.name}: key {loaded.key!r} != {ck!r}")
    return ck


def collisions(args: dict, progress: Progress) -> dict:
    """Interference and insertion paths (mfgr.assembly.collide.analyse), written to ``dest``."""
    from mfgr.assembly import collide
    from mfgr.assembly.model import AssemblyDraft

    d = AssemblyDraft.model_validate_json(args["draft"])
    dest = Path(args["dest"])
    ck = _require_fresh_contacts(args, d, dest)
    progress("reading the meshes")
    meshes, missing = load_meshes_checked(d, args["meshes_dir"])
    if missing:
        raise ValueError(f"missing meshes for MBOM item(s): {', '.join(missing)}")
    progress(f"checking interference and insertion paths ({len(meshes)} meshes)")
    c = collide.analyse(d, meshes, ck)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(c.model_dump_json(), encoding="utf-8")
    tmp.replace(dest)
    return {"path": str(dest), "clashes": len(c.clashes), "missing_meshes": missing}


def contacts(args: dict, progress: Progress) -> dict:
    """What touches what (mfgr.assembly.support.compute_contacts), written to ``dest``."""
    from mfgr.assembly import support
    from mfgr.assembly.model import AssemblyDraft

    d = AssemblyDraft.model_validate_json(args["draft"])
    progress("reading the meshes")
    meshes, missing = load_meshes_checked(d, args["meshes_dir"])
    missing_declared = [pn for pn in missing if d.mbom.items[pn].mesh]
    if missing_declared or (missing and any(it.mesh for it in d.mbom.items.values())):
        raise ValueError(f"missing meshes for MBOM item(s): {', '.join(missing)}")
    progress(f"finding what touches what ({len(meshes)} meshes)")
    c = support.compute_contacts(d, meshes)
    dest = Path(args["dest"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(c.model_dump_json(), encoding="utf-8")
    tmp.replace(dest)
    return {"path": str(dest), "pairs": len(c.pairs), "missing_meshes": missing}


def feasibility(args: dict, progress: Progress) -> dict:
    """Assembly feasibility & topological threading (mfgr.assembly.feasibility.analyse), written to ``dest``."""
    from mfgr.assembly import feasibility as feas_mod
    from mfgr.assembly.model import AssemblyDraft

    d = AssemblyDraft.model_validate_json(args["draft"])
    dest = Path(args["dest"])
    ck = _require_fresh_contacts(args, d, dest)
    progress("reading the meshes")
    meshes, missing = load_meshes_checked(d, args["meshes_dir"])
    if missing:
        raise ValueError(f"missing meshes for MBOM item(s): {', '.join(missing)}")
    progress(f"checking assembly feasibility and threading ({len(meshes)} meshes)")
    rep = feas_mod.analyse(d, meshes, ck)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(rep.model_dump_json(), encoding="utf-8")
    tmp.replace(dest)
    return {"path": str(dest), "findings": len(rep.findings), "missing_meshes": missing}
