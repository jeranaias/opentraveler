"""Print files for printed parts: an STL per part in its build orientation, build plates
nested from the shop's plate sizes, and a 3MF per plate with each part's settings.

* **STL** (binary): the part turned so its build-orientation axis points up (+Z), resting
  on the plate (z = 0), centred in x and y.
* **Plates**: parts that print together share a plate: the same process, material and
  grade, nozzle, layer height and printer (the plate-level settings; walls, infill and
  the rest are per object). Each part's lot quantity is placed as copies. The nest is a
  simple 2D footprint shelf pack: footprints (the oriented bounding box plus the shop's
  ``plate_spacing_mm``) sorted by depth, laid in rows, turned 90 degrees when that is the
  only way a part fits; a full plate starts the next. A part bigger than the plate is
  reported, never squeezed.
* **3MF** (3MF Core Specification 1.3, written with the standard library: a zip with the
  OPC content types, the root relationship and ``3D/3dmodel.model``): one object per part
  carrying its print settings as namespaced object metadata (``ot:layer_mm`` ...), and one
  build item per copy at its nested position. Slicers that do not read the metadata still
  load the geometry and positions.

    write_print_files([draft, ...], out_dir, shop) -> {"stl": [...], "3mf": [...], "plates": [...]}
    python -m mfgr.exports.printfiles draft1.json [draft2.json ...] --out DIR [--shop shop.json]
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import struct
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from mfgr.model import Draft, PrintSpec, ShopConfig

_LOG = logging.getLogger(__name__)

CORE_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
OT_NS = "urn:opentraveler:print-settings:1"
XS_NS = "http://www.w3.org/2001/XMLSchema"
DEFAULT_PLATE_MM = (250.0, 250.0)
MESH_TOL_MM = 0.05


class PrintSpecError(ValueError):
    """Invalid print specification, orientation, mesh geometry, or STEP input."""


Vec = tuple[float, float, float]
Mesh = tuple[list[Vec], list[tuple[int, int, int]]]


# ---------------------------------------------------------------- orientation and mesh

_ORIENTATIONS = {
    "+z": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    "-z": ((1, 0, 0), (0, -1, 0), (0, 0, -1)),
    "+x": ((0, 0, -1), (0, 1, 0), (1, 0, 0)),
    "-x": ((0, 0, 1), (0, 1, 0), (-1, 0, 0)),
    "+y": ((1, 0, 0), (0, 0, -1), (0, 1, 0)),
    "-y": ((1, 0, 0), (0, 0, 1), (0, -1, 0)),
}


def up_rotation(orientation: str | None):
    """The 3x3 rotation taking the named model axis to +Z (rows)."""
    o = (orientation or "+z").strip().lower()
    try:
        return _ORIENTATIONS[o]
    except KeyError:
        raise PrintSpecError(f"unknown build orientation {orientation!r}") from None


def orient(mesh: Mesh, orientation: str | None) -> Mesh:
    """The mesh turned to its build orientation, on the plate (min z = 0), centred in x, y."""
    if not mesh[0] or not mesh[1]:
        raise PrintSpecError("empty mesh has no vertices or triangles")
    r = up_rotation(orientation)
    pts = [tuple(sum(r[i][k] * p[k] for k in range(3)) for i in range(3)) for p in mesh[0]]
    lo = [min(p[i] for p in pts) for i in range(3)]
    hi = [max(p[i] for p in pts) for i in range(3)]
    c = ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2])
    return [(p[0] - c[0], p[1] - c[1], p[2] - c[2]) for p in pts], mesh[1]  # type: ignore[misc]


def bounds(mesh: Mesh) -> tuple[Vec, Vec]:
    pts = mesh[0]
    if not pts:
        raise PrintSpecError("empty mesh has no vertices")
    return (tuple(min(p[i] for p in pts) for i in range(3)),  # type: ignore[return-value]
            tuple(max(p[i] for p in pts) for i in range(3)))


def mesh_of(step_path: str, tol: float = MESH_TOL_MM) -> Mesh:
    """A closed triangle mesh of the STEP model: faces tessellated, vertices welded so the
    edges are shared (a 3MF mesh must be manifold)."""
    from build123d import import_step

    shape = import_step(step_path)
    verts, tris = shape.tessellate(tol, 0.2)
    key: dict[tuple[int, int, int], int] = {}
    out_v: list[Vec] = []
    remap = []
    for v in verts:
        k = (round(v.X * 1e5), round(v.Y * 1e5), round(v.Z * 1e5))
        if k not in key:
            key[k] = len(out_v)
            out_v.append((float(v.X), float(v.Y), float(v.Z)))
        remap.append(key[k])
    out_t = []
    for a, b, c in tris:
        t = (remap[a], remap[b], remap[c])
        if len(set(t)) == 3:
            out_t.append(t)
    if not out_v or not out_t:
        raise PrintSpecError(f"{Path(step_path).name}: tessellation produced an empty mesh")
    return out_v, out_t


def write_stl(mesh: Mesh, path: Path, name: str = "part") -> Path:
    verts, tris = mesh
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(name.encode("ascii", "replace")[:80].ljust(80, b" "))
            f.write(struct.pack("<I", len(tris)))
            for a, b, c in tris:
                p, q, r = verts[a], verts[b], verts[c]
                u = (q[0] - p[0], q[1] - p[1], q[2] - p[2])
                w = (r[0] - p[0], r[1] - p[1], r[2] - p[2])
                n = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
                ln = math.sqrt(sum(x * x for x in n)) or 1.0
                f.write(struct.pack("<12fH", n[0] / ln, n[1] / ln, n[2] / ln, *p, *q, *r, 0))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return path
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            _LOG.debug("failed to unlink temp STL %s: %s", tmp, exc)
        raise


# ---------------------------------------------------------------- plates

@dataclass
class Placement:
    part: str  # part number + revision
    copy: int
    x: float  # centre of the footprint on the plate, mm (plate origin at its front-left corner)
    y: float
    turned: bool  # turned 90 degrees about Z


@dataclass
class Plate:
    group: str
    printer: str | None
    size: tuple[float, float]
    placements: list[Placement] = field(default_factory=list)


@dataclass
class Item:
    key: str
    w: float  # footprint x, mm (no spacing)
    d: float  # footprint y
    h: float
    copies: int
    group: str
    printer: str | None
    plate: tuple[float, float]


def group_key(sp: PrintSpec) -> str:
    """Parts with the same key print on one plate (the plate-level settings)."""
    bits = [sp.process or "FDM", sp.material or "?", sp.grade or "", f"{sp.nozzle_mm:g}" if sp.nozzle_mm else "",
            f"{sp.layer_mm:g}" if sp.layer_mm else "", sp.printer or ""]
    return " | ".join(bits)


def nest(items: list[Item], spacing: float) -> tuple[list[Plate], list[str]]:
    """Shelf-pack every copy of every item onto plates, one group at a time. Returns the
    plates and the parts that fit no plate."""
    plates: list[Plate] = []
    too_big: list[str] = []
    by_group: dict[str, list[Item]] = {}
    for it in items:
        by_group.setdefault(it.group, []).append(it)
    for g, its in by_group.items():
        pw, pd = its[0].plate
        copies: list[tuple[Item, int, float, float, bool]] = []
        for it in its:
            fits = [(w, d, t) for w, d, t in ((it.w, it.d, False), (it.d, it.w, True)) if w <= pw and d <= pd]
            if not fits:
                too_big.append(f"{it.key}: footprint {it.w:.0f} x {it.d:.0f} mm does not fit the "
                               f"{pw:.0f} x {pd:.0f} mm plate")
                continue
            w, d, t = fits[0]  # as modelled when it fits, else turned
            copies += [(it, n + 1, w, d, t) for n in range(it.copies)]
        copies.sort(key=lambda c: (-c[3], -c[2], c[0].key, c[1]))
        plate: Plate | None = None
        x = y = row_d = 0.0
        for it, n, w, d, t in copies:
            if plate is not None and x + w > pw:  # next row
                x, y, row_d = 0.0, y + row_d + spacing, 0.0
            if plate is None or y + d > pd:  # next plate
                plate = Plate(group=g, printer=it.printer, size=(pw, pd))
                plates.append(plate)
                x = y = row_d = 0.0
            plate.placements.append(Placement(part=it.key, copy=n, x=round(x + w / 2, 2), y=round(y + d / 2, 2),
                                              turned=t))
            x += w + spacing
            row_d = max(row_d, d)
    return plates, too_big


def plate_size(sp: PrintSpec, shop: ShopConfig | None) -> tuple[tuple[float, float], str | None]:
    from mfgr.families.printing import printing

    ps = printing(shop)
    pr = next((p for p in ps.printers if p.id == sp.printer), None) or next(
        (p for p in ps.printers if p.process == (sp.process or "FDM")), None)
    if pr is None:
        return DEFAULT_PLATE_MM, None
    return (float(pr.plate_mm[0]), float(pr.plate_mm[1])), pr.id


# ---------------------------------------------------------------- 3MF

def _meta(sp: PrintSpec) -> list[tuple[str, str, str]]:
    out = []
    for f in ("printer", "process", "material", "grade", "nozzle_mm", "layer_mm", "walls", "top_layers",
              "bottom_layers", "infill_pct", "infill_pattern", "orientation", "supports"):
        v = getattr(sp, f)
        if v is None or v == "":
            continue
        if isinstance(v, bool):
            typ, val_s = "xs:boolean", ("true" if v else "false")
        elif isinstance(v, float):
            typ, val_s = "xs:double", f"{v:g}"
        elif isinstance(v, int):
            typ, val_s = "xs:integer", str(v)
        else:
            typ, val_s = "xs:string", str(v)
        out.append((f"ot:{f}", typ, val_s))
    if sp.post:
        out.append(("ot:post", "xs:string", "; ".join(sp.post)))
    if sp.structural:
        out.append(("ot:structural", "xs:boolean", "true"))
    return out


def write_3mf(path: Path, objects: list[tuple[str, Mesh, PrintSpec]], items: list[tuple[int, float, float, bool]],
              title: str) -> Path:
    """``objects``: (name, oriented mesh, spec); ``items``: (object index, x, y, turned)."""
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             f'<model unit="millimeter" xml:lang="en-US" xmlns="{CORE_NS}" xmlns:ot="{OT_NS}" xmlns:xs="{XS_NS}">',
             f'  <metadata name="Title">{escape(title)}</metadata>',
             '  <metadata name="Application">OpenTraveler</metadata>', "  <resources>"]
    for i, (name, (verts, tris), sp) in enumerate(objects, start=1):
        lines.append(f'    <object id="{i}" type="model" name={quoteattr(name)}>')
        lines.append("      <metadatagroup>")
        for n, typ, v in _meta(sp):
            lines.append(f'        <metadata name="{n}" type="{typ}">{escape(v)}</metadata>')
        lines.append("      </metadatagroup>")
        lines.append("      <mesh>\n        <vertices>")
        lines += [f'          <vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>' for x, y, z in verts]
        lines.append("        </vertices>\n        <triangles>")
        lines += [f'          <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in tris]
        lines.append("        </triangles>\n      </mesh>\n    </object>")
    lines.append("  </resources>\n  <build>")
    for oi, x, y, turned in items:
        m = "0 1 0 -1 0 0 0 0 1" if turned else "1 0 0 0 1 0 0 0 1"
        lines.append(f'    <item objectid="{oi + 1}" transform="{m} {x:.3f} {y:.3f} 0"/>')
    lines.append("  </build>\n</model>")
    ct = ('<?xml version="1.0" encoding="UTF-8"?>\n'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
          "</Types>")
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for name, body in (("[Content_Types].xml", ct), ("_rels/.rels", rels),
                               ("3D/3dmodel.model", "\n".join(lines) + "\n")):
                zi = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))  # reproducible bytes
                zi.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(zi, body)
        with tmp.open("rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        return path
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            _LOG.debug("failed to unlink temp 3MF %s: %s", tmp, exc)
        raise


# ---------------------------------------------------------------- entry point

_STEP_EXTS = frozenset({".step", ".stp"})


def _validate_step_candidate(raw: str, step_root: Path | None) -> Path:
    if not raw or "\x00" in raw:
        raise PrintSpecError(f"invalid STEP path {raw!r}")
    p = Path(raw)
    if ".." in p.parts:
        raise PrintSpecError(f"STEP path must not contain traversal '..': {raw!r}")
    if p.suffix.lower() not in _STEP_EXTS:
        raise PrintSpecError(f"STEP path must have .step/.stp extension: {raw!r}")
    resolved = p.resolve()
    if step_root is not None and not resolved.is_relative_to(step_root):
        raise PrintSpecError(f"STEP path {raw!r} escapes allowed root {step_root}")
    return p


def _step_of(d: Draft, step_root: str | Path | None = None) -> str:
    root_res = Path(step_root).resolve() if step_root is not None else None
    src_raw = (d.geometry.source_file or "").strip()
    if src_raw:
        src = Path(src_raw)
        if src.name.startswith("prepared_"):
            # Only accept prepared_ files as a safe basename (or inside glb_path's dir / step_root).
            if "\x00" in src_raw or ".." in src.parts or src.suffix.lower() not in _STEP_EXTS:
                raise PrintSpecError(f"invalid prepared STEP source_file {src_raw!r}")
            cands: list[Path] = []
            if d.geometry.glb_path:
                cands.append(Path(d.geometry.glb_path).parent / src.name)
            if src_raw == src.name:
                cands.append(src)
            elif root_res is not None:
                cands.append(src)
            else:
                raise PrintSpecError(f"untrusted directory in prepared source_file {src_raw!r}")
            for cand in cands:
                if cand.is_file():
                    res = cand.resolve()
                    if root_res is not None and not res.is_relative_to(root_res):
                        raise PrintSpecError(f"prepared STEP {cand} escapes allowed root {root_res}")
                    return str(cand)
    step_raw = (d.part.step_path or "").strip()
    _validate_step_candidate(step_raw, root_res)
    return step_raw


_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validated_key(part_number: str, revision: str) -> str:
    pn = part_number or ""
    rev = revision or ""
    if not pn or any(sep in s or ".." in s or "\x00" in s for s in (pn, rev) for sep in ("/", "\\", ":")):
        raise ValueError(f"invalid part_number/revision for print output filename: {pn!r} rev {rev!r}")
    key = f"{pn}_rev{rev}"
    if key.startswith(".") or ".." in key or not _SAFE_KEY_RE.fullmatch(key):
        raise ValueError(f"invalid print output filename key: {key!r}")
    return key


def _contained_path(out_resolved: Path, target: Path) -> Path:
    if not target.resolve().is_relative_to(out_resolved):
        raise ValueError(f"print output path escapes output directory: {target}")
    return target


def write_print_files(drafts: list[Draft], out_dir: str | Path, shop: ShopConfig | None = None,
                      mesher=mesh_of, *, step_root: str | Path | None = None) -> dict[str, list[Path]]:
    """STL per printed part, the plates (plates.json) and a 3MF per plate. Drafts that are
    not printed parts or fail validation/meshing are isolated and recorded in plates.json."""
    from mfgr.families.printing import printing

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    out_resolved = out.resolve()
    meshes: dict[str, tuple[Mesh, PrintSpec]] = {}
    items: list[Item] = []
    skipped: list[str] = []
    errors: list[dict[str, str]] = []
    res: dict[str, list[Path]] = {"stl": [], "3mf": [], "plates": []}
    for d in drafts:
        sp = d.routing.print_spec
        key = _validated_key(d.part.part_number, d.part.revision)
        if sp is None:
            skipped.append(f"{key}: not a printed part")
            continue
        if key in meshes:
            msg = f"duplicate print part key {key!r} (draft {d.id})"
            errors.append({"key": key, "draft_id": d.id, "error": msg})
            skipped.append(f"{key}: {msg}")
            continue
        stl_path = _contained_path(out_resolved, out / f"{key}.stl")
        try:
            step_path = _step_of(d, step_root=step_root)
            m = orient(mesher(step_path), sp.orientation)
            lo, hi = bounds(m)
            size, pid = plate_size(sp, shop)
            write_stl(m, stl_path, key)
        except Exception as exc:
            if stl_path.exists():
                try:
                    stl_path.unlink()
                except OSError as uexc:
                    _LOG.debug("failed to unlink failed STL %s: %s", stl_path, uexc)
            err_msg = f"{type(exc).__name__}: {exc}"
            errors.append({"key": key, "draft_id": d.id, "error": err_msg})
            skipped.append(f"{key}: error ({err_msg})")
            continue
        meshes[key] = (m, sp)
        res["stl"].append(stl_path)
        items.append(Item(key=key, w=hi[0] - lo[0], d=hi[1] - lo[1], h=hi[2] - lo[2],
                          copies=max(1, d.part.quantity or 1), group=group_key(sp), printer=pid, plate=size))
    spacing = printing(shop).plate_spacing_mm
    plates, too_big = nest(items, spacing)
    summary: dict = {"spacing_mm": spacing, "plates": [], "too_big": too_big, "skipped": skipped, "errors": errors}
    for i, pl in enumerate(plates, start=1):
        keys = list(dict.fromkeys(p.part for p in pl.placements))
        objs = [(k, meshes[k][0], meshes[k][1]) for k in keys]
        its = [(keys.index(p.part), p.x, p.y, p.turned) for p in pl.placements]
        name = f"plate_{i:02d}.3mf"
        mf_path = _contained_path(out_resolved, out / name)
        res["3mf"].append(write_3mf(mf_path, objs, its, f"Plate {i}: {pl.group}"))
        summary["plates"].append({"file": name, "group": pl.group, "printer": pl.printer, "plate_mm": list(pl.size),
                                  "parts": len(pl.placements),
                                  "placements": [p.__dict__ for p in pl.placements]})
    pj = _contained_path(out_resolved, out / "plates.json")
    tmp_pj = out / f".plates.json.{uuid.uuid4().hex}.tmp"
    try:
        with tmp_pj.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(summary, indent=1))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_pj, pj)
    except BaseException:
        try:
            tmp_pj.unlink(missing_ok=True)
        except OSError as uexc:
            _LOG.debug("failed to unlink temp plates.json %s: %s", tmp_pj, uexc)
        raise
    res["plates"].append(pj)
    return res


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m mfgr.exports.printfiles")
    ap.add_argument("drafts", nargs="+", help="draft.json files written by the pipeline")
    ap.add_argument("--out", required=True)
    ap.add_argument("--shop", help="ShopConfig JSON (default: MFGR_SHOP_CONFIG or the demo shop)")
    a = ap.parse_args(argv)
    ds = [Draft.model_validate_json(Path(p).read_text(encoding="utf-8")) for p in a.drafts]
    if a.shop:
        shop = ShopConfig.model_validate_json(Path(a.shop).read_text(encoding="utf-8"))
    else:
        from mfgr.pipeline import load_shop

        shop = load_shop()
    for kind, paths in write_print_files(ds, a.out, shop).items():
        for p in paths:
            print(f"{kind}: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
