"""Assembly work that runs in the job runner's worker processes (mfgr.jobs.pool): turning the
uploaded item meshes into viewer GLBs, and building the documents (assembly drawing, work
instructions, kitting sheets, travelers). A crash or a memory blow-up there fails the one
request, never the server. Each handler takes ``(args: dict, progress)`` and returns plain
data; nothing here touches the database.

Without a runner (tests, a single-process server) the service calls the same functions in
its own process.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Callable

Progress = Callable[[str], None]

#: largest face count kept per item mesh for the viewer and the drawings
VIEWER_MAX_FACES = 60000


def _safe_task_path(raw: str | Path, *, job_root: str | Path | None = None, label: str = "path") -> Path:
    """Validate task path inputs: reject traversal segments and confine to ``job_root`` when given."""
    if raw is None or not str(raw).strip():
        raise ValueError(f"empty {label}")
    p = Path(raw)
    if ".." in p.parts:
        raise ValueError(f"path traversal ('..') rejected in {label}: {raw!r}")
    if job_root is not None:
        root = Path(job_root).resolve()
        resolved = (p if p.is_absolute() else (root / p)).resolve()
        if not resolved.is_relative_to(root):
            raise ValueError(f"{label} escapes job_root {root}: {raw!r}")
        return resolved
    return p


def _atomic_write_text(dest: Path, text: str) -> None:
    """Atomically write ``text`` to ``dest`` via a unique sibling temporary file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_path, dest)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def convert_meshes(
    jobs: list[dict],
    progress: Progress | None = None,
    *,
    job_root: str | Path | None = None,
) -> dict:
    """``jobs``: [{pn, src, dest}] -> {"meshes": {pn: dest name}, "errors": {pn: message}}.
    Each source (STL, OBJ, PLY, GLB) is read, decimated to VIEWER_MAX_FACES and written as GLB."""
    from mfgr.assembly import bvh as bvh_mod
    from mfgr.assembly import mesh as mesh_mod

    validated_jobs: list[tuple[str, Path, Path]] = []
    for j in jobs:
        pn = str(j["pn"])
        src = _safe_task_path(j["src"], job_root=job_root, label=f"src({pn})")
        dest = _safe_task_path(j["dest"], job_root=job_root, label=f"dest({pn})")
        validated_jobs.append((pn, src, dest))

    ok: dict[str, str] = {}
    bad: dict[str, str] = {}
    for i, (pn, src, dest) in enumerate(validated_jobs, start=1):
        if progress is not None and (i == 1 or i % 25 == 0):
            progress(f"reading meshes ({i}/{len(validated_jobs)})")
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=f".{dest.name}.", suffix=".tmp")
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            m = mesh_mod.read_mesh(src)
            if len(m.f) > VIEWER_MAX_FACES:
                was_closed = bvh_mod.is_closed_mesh(m.f)
                # Preserve watertightness when voxel decimation would open moderate closed manifolds:
                # only decimate open meshes or extreme (>4x) face counts so decimation isn't wasted.
                if (not was_closed) or len(m.f) > VIEWER_MAX_FACES * 4:
                    m = mesh_mod.decimate(m, VIEWER_MAX_FACES)
            m = mesh_mod.orient_outward(m)
            mesh_mod.write_glb(m, tmp)
            os.replace(tmp, dest)
            ok[pn] = dest.name
        except Exception as e:  # noqa: BLE001 - isolate bad mesh jobs without dropping valid outputs
            bad[pn] = f"{type(e).__name__}: {e}"
            continue
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError as cleanup_err:
                    if pn in bad:
                        bad[pn] = f"{bad[pn]} (temp cleanup failed: {cleanup_err})"
                    elif pn in ok:
                        ok.pop(pn, None)
                        bad[pn] = f"temp cleanup failed: {cleanup_err}"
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
                   progress: Progress | None = None, job_root: str | Path | None = None) -> str:
    """Write one document and return its path. ``kind``: drawing (``dest`` is a folder that
    gets every sheet as SVG and DXF plus the multi-page PDF), instructions.html,
    instructions.pdf, kits.html, kits.pdf, traveler.pdf (with ``serial``)."""
    from mfgr.assembly import docs as docs_mod
    from mfgr.assembly import drawing as drawing_mod

    dest = _safe_task_path(dest, job_root=job_root, label="dest")
    meshes_path = _safe_task_path(meshes_dir, job_root=job_root, label="meshes_dir")
    say = progress or (lambda s: None)
    if kind == "drawing":
        say("drawing the assembly sheets")
        drawing_mod.write_drawings(d, load_meshes(d, meshes_path), dest, shop, exploded=exploded,
                                   date=(d.approved_at or d.created_at)[:10], watermark=watermark)
        return str(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if kind == "instructions.html":
        say("drawing the step pictures")
        _atomic_write_text(dest, docs_mod.booklet_html(d, load_meshes(d, meshes_path), shop))
    elif kind == "instructions.pdf":
        say("drawing the step pictures")
        docs_mod.booklet_pdf(d, load_meshes(d, meshes_path), dest, shop)
    elif kind == "kits.html":
        _atomic_write_text(dest, docs_mod.kits_html(d, shop))
    elif kind == "kits.pdf":
        docs_mod.kits_pdf(d, dest, shop)
    elif kind == "dfa.html":
        from mfgr.assembly import dfa as dfa_mod

        rep = dfa_mod.analyse_dfa(d, shop=shop)
        _atomic_write_text(dest, dfa_mod.dfa_html(d, rep, shop))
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
    return convert_meshes(args["jobs"], progress, job_root=args.get("job_root"))


def document(args: dict, progress: Progress) -> dict:
    from mfgr.assembly.model import AssemblyDraft
    from mfgr.model import ShopConfig

    d = AssemblyDraft.model_validate_json(args["draft"])
    raw_shop = args.get("shop")
    if not raw_shop:
        raise ValueError("missing required 'shop' configuration in document task args")
    shop = ShopConfig.model_validate_json(raw_shop) if isinstance(raw_shop, str) else ShopConfig.model_validate(raw_shop)
    shop_sha256 = hashlib.sha256(shop.model_dump_json().encode("utf-8")).hexdigest()[:16]
    path = build_document(
        d,
        args["kind"],
        args["dest"],
        args["meshes_dir"],
        shop,
        exploded=args.get("exploded", True),
        watermark=args.get("watermark"),
        serial=args.get("serial"),
        progress=progress,
        job_root=args.get("job_root"),
    )
    return {"path": path, "shop_sha256": shop_sha256}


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
    job_root = args.get("job_root")
    contacts_path = (
        _safe_task_path(args["contacts_path"], job_root=job_root, label="contacts_path")
        if args.get("contacts_path")
        else (dest.parent / f"contacts_{ck}.json")
    )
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

    job_root = args.get("job_root")
    d = AssemblyDraft.model_validate_json(args["draft"])
    dest = _safe_task_path(args["dest"], job_root=job_root, label="dest")
    mdir = _safe_task_path(args["meshes_dir"], job_root=job_root, label="meshes_dir")
    ck = _require_fresh_contacts(args, d, dest)
    progress("reading the meshes")
    meshes_map, missing = load_meshes_checked(d, mdir)
    if missing:
        raise ValueError(f"missing meshes for MBOM item(s): {', '.join(missing)}")
    progress(f"checking interference and insertion paths ({len(meshes_map)} meshes)")
    c = collide.analyse(d, meshes_map, ck)
    _atomic_write_text(dest, c.model_dump_json())
    return {"path": str(dest), "clashes": len(c.clashes), "missing_meshes": missing}


def contacts(args: dict, progress: Progress) -> dict:
    """What touches what (mfgr.assembly.support.compute_contacts), written to ``dest``."""
    from mfgr.assembly import support
    from mfgr.assembly.model import AssemblyDraft

    job_root = args.get("job_root")
    d = AssemblyDraft.model_validate_json(args["draft"])
    dest = _safe_task_path(args["dest"], job_root=job_root, label="dest")
    mdir = _safe_task_path(args["meshes_dir"], job_root=job_root, label="meshes_dir")
    progress("reading the meshes")
    meshes_map, missing = load_meshes_checked(d, mdir)
    missing_declared = [pn for pn in missing if d.mbom.items[pn].mesh]
    if missing_declared or (missing and any(it.mesh for it in d.mbom.items.values())):
        raise ValueError(f"missing meshes for MBOM item(s): {', '.join(missing)}")
    progress(f"finding what touches what ({len(meshes_map)} meshes)")
    c = support.compute_contacts(d, meshes_map)
    _atomic_write_text(dest, c.model_dump_json())
    return {"path": str(dest), "pairs": len(c.pairs), "missing_meshes": missing}


def feasibility(args: dict, progress: Progress) -> dict:
    """Assembly feasibility & topological threading (mfgr.assembly.feasibility.analyse), written to ``dest``."""
    from mfgr.assembly import feasibility as feas_mod
    from mfgr.assembly.model import AssemblyDraft

    job_root = args.get("job_root")
    d = AssemblyDraft.model_validate_json(args["draft"])
    dest = _safe_task_path(args["dest"], job_root=job_root, label="dest")
    mdir = _safe_task_path(args["meshes_dir"], job_root=job_root, label="meshes_dir")
    ck = _require_fresh_contacts(args, d, dest)
    progress("reading the meshes")
    meshes_map, missing = load_meshes_checked(d, mdir)
    if missing:
        raise ValueError(f"missing meshes for MBOM item(s): {', '.join(missing)}")
    progress(f"checking assembly feasibility and threading ({len(meshes_map)} meshes)")
    rep = feas_mod.analyse(d, meshes_map, ck)
    _atomic_write_text(dest, rep.model_dump_json())
    return {"path": str(dest), "findings": len(rep.findings), "missing_meshes": missing}
