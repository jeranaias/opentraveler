"""In-process analysis: STEP -> PartGeometry. Call through `mfgr.geometry.analyze`,
which runs this in a sandboxed subprocess."""

from __future__ import annotations

import math
import os
import re

import numpy as np

from mfgr.model import BBox, Feature, FeatureKind, Member, PartGeometry, PmiAnnotation, StockKind, Tolerance, Vec3

from . import _features as fx
from . import _grooves as gv
from ._glb import export_glb
from ._occ import AxisLine, bbox, build_records, count_solids, mesh_only_share, mesh_volume, sub_shapes, volume
from ._step import PmiItem, load_step, thread_callout

KIND_ORDER = [
    FeatureKind.through_hole,
    FeatureKind.blind_hole,
    FeatureKind.threaded_hole,
    FeatureKind.counterbore,
    FeatureKind.pocket,
    FeatureKind.slot,
    FeatureKind.step,
    FeatureKind.turned_diameter,
    FeatureKind.bend,
    FeatureKind.gusset,
    FeatureKind.weld,
    FeatureKind.chamfer,
    FeatureKind.fillet,
    FeatureKind.outer_profile,
    FeatureKind.planar_face,
    FeatureKind.plate,  # last: the other features keep their ids
]

# stock allowances (mm)
ROUND_DIA_ALLOW = 2.0  # on diameter, then up to the next stock size
ROUND_LEN_ALLOW = 5.0  # facing both ends + part-off
PLATE_XY_ALLOW = 6.0  # 3 mm per side for the saw cut / outer profile
PLATE_T_ALLOW = 2.0  # 1 mm per side for facing
BAR_LEN_ALLOW = 5.0
BAR_SECTION_ALLOW = 2.0
SHEET_BORDER = 10.0  # 5 mm skeleton border around the blank
STD_ROUND = [
    3, 4, 5, 6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 28, 30, 32, 35, 38, 40, 45, 50, 55, 60, 65, 70,
    75, 80, 85, 90, 95, 100, 110, 120, 130, 140, 150, 160, 170, 180, 190, 200, 220, 250, 280, 300,
]


def _v(a) -> Vec3:
    return Vec3(x=float(a[0]), y=float(a[1]), z=float(a[2]))


def _vr(a) -> Vec3:
    return Vec3(x=round(float(a[0]), 6) + 0.0, y=round(float(a[1]), 6) + 0.0, z=round(float(a[2]), 6) + 0.0)


def _up(x: float) -> float:
    return float(math.ceil(x - 1e-9))


def _round_stock(d: float) -> float:
    for s in STD_ROUND:
        if s >= d - 1e-9:
            return float(s)
    return _up(d / 10.0) * 10.0


# the parameter a size dimension measures, per feature kind
_SIZE_PARAM = {
    FeatureKind.through_hole: ("diameter",), FeatureKind.blind_hole: ("diameter",),
    FeatureKind.threaded_hole: ("diameter", "thread_nominal"),
    FeatureKind.counterbore: ("diameter", "cbore_diameter"),
    FeatureKind.turned_diameter: ("diameter",), FeatureKind.fillet: ("radius",),
    FeatureKind.pocket: ("width", "length"), FeatureKind.slot: ("width",),
}


def _attach_pmi(feats: list[Feature], pmi: list[PmiItem]) -> list[PmiAnnotation]:
    """Map every PMI item onto the features whose faces it references, and put a size
    tolerance onto the feature it sizes. A tolerance only goes onto a feature when the
    PMI value equals that feature's size parameter (a distance between two faces is
    never read as a diameter)."""
    out: list[PmiAnnotation] = []
    for item in pmi:
        matches = [f for f in feats if set(f.face_ids) & set(item.face_ids)]
        if item.kind == "dimension":
            if item.value is None or item.value <= 0:
                continue  # a location with no value carries nothing to inspect
            if item.type_name.startswith("Size") and item.plus is not None and item.minus is not None:
                for f in sorted(matches, key=lambda f: KIND_ORDER.index(f.kind)):
                    keys = _SIZE_PARAM.get(f.kind, ())
                    hit = next((k for k in keys if abs(f.params.get(k, -1.0) - item.value) < 1e-3), None)
                    if hit is None and "Radius" in item.type_name:
                        hit = next((k for k in keys if abs(f.params.get(k, -1.0) - 2 * item.value) < 1e-3), None)
                    if hit is None:
                        continue
                    if f.tolerance is None and hit == keys[0]:
                        f.tolerance = Tolerance(plus=float(item.plus), minus=float(item.minus), source="pmi")
                    f.params.setdefault("pmi_nominal", float(item.value))
                    break
        elif item.kind == "geom_tolerance":
            key = "gdt_" + re.sub(r"[^a-z0-9]+", "_", item.type_name.lower()).strip("_")
            if item.value is not None:
                for f in matches:
                    f.params[key] = float(item.value)
        call = thread_callout(item.name)
        if call:
            for f in matches:
                if f.kind in (FeatureKind.through_hole, FeatureKind.blind_hole):
                    f.kind = FeatureKind.threaded_hole
                    m = re.match(r"M(\d+(?:[.,]\d+)?)(?:\s*[xX]\s*(\d+(?:[.,]\d+)?))?", call)
                    if m:
                        f.params["thread_nominal"] = float(m.group(1).replace(",", "."))
                        if m.group(2):
                            f.params["pitch"] = float(m.group(2).replace(",", "."))
        kind = {"dimension": "dimension", "geom_tolerance": "geometric_tolerance", "datum": "datum"}[item.kind]
        out.append(PmiAnnotation(
            kind=kind, type=item.type_name, name=item.name, value=item.value,
            plus=item.plus, minus=item.minus, unit="deg" if item.unit == "deg" else "mm", zone=item.zone,
            datums=list(item.datums), face_ids=sorted(set(item.face_ids)),
            feature_ids=sorted({f.id for f in matches})))
    return out


DOMINANT_SHARE = 0.85  # one body with this share of the volume ...
HARDWARE_SIZE = 0.25  # ... and the others no longer than this share of it: hardware (inserts, pins)


def _members(shape) -> list[Member]:
    """Each solid of a multi-body model with its envelope and a coarse kind: a plate is
    thin (a rectangle or a profile such as a gusset), a bar is full and not thin, a tube
    is a long hollow section. When one body holds DOMINANT_SHARE of the volume the small
    ones are 'hardware' (inserts, pins, fasteners modelled in place), not weld members."""
    from OCP.TopAbs import TopAbs_SOLID

    out: list[Member] = []
    for i, sol in enumerate(sub_shapes(shape, TopAbs_SOLID)):
        try:
            lo, hi = bbox(sol)
            v = abs(volume(sol))
        except Exception:
            continue
        dims = sorted(float(x) for x in hi - lo)
        env = max(dims[0] * dims[1] * dims[2], 1e-9)
        fill = v / env
        if fill >= 0.4 and dims[0] <= 0.4 * dims[1]:
            kind = "plate"  # thin: a plate, rectangular or profile-cut (gusset)
        elif fill >= 0.8:
            kind = "bar"
        elif fill < 0.6 and dims[2] >= 3 * dims[1]:
            kind = "tube"
        else:
            kind = "other"
        out.append(Member(index=i, kind=kind, bbox=BBox(min=_v(lo), max=_v(hi)), volume_mm3=round(v, 3),
                          thickness_mm=round(dims[0], 4)))
    return _mark_hardware(out)


def _mark_hardware(ms: list[Member]) -> list[Member]:
    total = sum(m.volume_mm3 for m in ms)
    if len(ms) < 2 or total <= 0:
        return ms
    big = max(ms, key=lambda m: m.volume_mm3)
    if big.volume_mm3 < DOMINANT_SHARE * total:
        return ms

    def span(m: Member) -> float:
        return max(m.bbox.max.x - m.bbox.min.x, m.bbox.max.y - m.bbox.min.y, m.bbox.max.z - m.bbox.min.z)

    if any(span(m) > HARDWARE_SIZE * span(big) for m in ms if m is not big):
        return ms  # a gusset or rib beside a big base plate is a weld member, not hardware
    return [m if m is big else m.model_copy(update={"kind": "hardware"}) for m in ms]


def _dominant_solid(shape, members: list[Member]):
    """The one body to analyse when the others are hardware, else None."""
    from OCP.TopAbs import TopAbs_SOLID

    if not members or not any(m.kind == "hardware" for m in members):
        return None
    big = next(m for m in members if m.kind != "hardware")
    sols = sub_shapes(shape, TopAbs_SOLID)
    return sols[big.index] if big.index < len(sols) else None


def _mesh_only(step_path: str, out_dir: str, shape, lo, hi, n_solids: int, warnings: list[str],
               write_glb: bool) -> PartGeometry:
    """A tessellated-only model (mesh faces, no exact surfaces): no feature can be
    recognised, so the geometry carries only its envelope and a warning that every
    downstream line must flag."""
    warnings = warnings + ["the model is tessellated only (mesh faces, no exact B-rep surfaces): no features "
                           "were recognised and stock/volume are from the mesh; supply an exact (B-rep) STEP"]
    try:
        vol = mesh_volume(shape)
    except Exception:
        vol = 0.0
    a, b, c = sorted((float(x) for x in hi - lo), reverse=True)
    stock_size = (_up(a + BAR_LEN_ALLOW), _up(b + BAR_SECTION_ALLOW), _up(c + BAR_SECTION_ALLOW))
    glb_path = None
    if write_glb:
        try:
            os.makedirs(out_dir, exist_ok=True)
            glb_path = os.path.join(out_dir, "model.glb")
            export_glb(shape, glb_path)
        except Exception:
            glb_path = None
    return PartGeometry(
        source_file=os.path.abspath(step_path), bbox=BBox(min=_v(lo), max=_v(hi)), volume_mm3=vol,
        surface_area_mm2=0.0, face_count=0, is_rotational=False, is_sheet_metal=False,
        stock=StockKind.bar_rect, stock_size_mm=stock_size,
        removed_volume_mm3=max(0.0, stock_size[0] * stock_size[1] * stock_size[2] - vol),
        features=[], has_pmi=False, glb_path=glb_path, bodies=n_solids, warnings=warnings)


FACETED_MIN_FACES = 1000  # a solid with at least this many faces ...
FACETED_SHARE = 0.9  # ... of which this share are small planar facets (3-4 edges): a mesh-derived solid
FACETED_WARNING = ("faceted model ({n} planar facets, a mesh-derived solid): feature recognition was skipped; sizes "
                   "are from the envelope")


def faceted_faces(shape) -> int:
    """Face count when the solid is a sewn triangle / quad mesh (FACETED_SHARE of at least
    FACETED_MIN_FACES faces are planar with at most 4 edges), else 0. Recognising features
    on such a model takes minutes and finds nothing a print would dimension."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer

    from ._occ import face_list

    faces = face_list(shape)
    if len(faces) < FACETED_MIN_FACES:
        return 0
    flat = 0
    for f in faces:
        try:
            if BRepAdaptor_Surface(f).GetType() != GeomAbs_Plane:
                continue
        except Exception:  # noqa: BLE001 - an unreadable face is not a facet
            continue
        n = 0
        exp = TopExp_Explorer(f, TopAbs_EDGE)
        while exp.More() and n <= 4:
            n += 1
            exp.Next()
        if n <= 4:
            flat += 1
    return len(faces) if flat >= FACETED_SHARE * len(faces) else 0


def _faceted(step_path: str, out_dir: str, shape, lo, hi, n_solids: int, n_faces: int, warnings: list[str],
             write_glb: bool) -> PartGeometry:
    """A faceted solid: exact volume and area, envelope stock, no features (fast path)."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    warnings = warnings + [FACETED_WARNING.format(n=n_faces)]
    vol = abs(volume(shape))
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    area = float(props.Mass())
    a, b, c = sorted((float(x) for x in hi - lo), reverse=True)
    stock_size = (_up(a + BAR_LEN_ALLOW), _up(b + BAR_SECTION_ALLOW), _up(c + BAR_SECTION_ALLOW))
    glb_path = None
    if write_glb:
        os.makedirs(out_dir, exist_ok=True)
        glb_path = os.path.join(out_dir, "model.glb")
        export_glb(shape, glb_path)
    members = _members(shape) if n_solids > 1 else []
    return PartGeometry(
        source_file=os.path.abspath(step_path), bbox=BBox(min=_v(lo), max=_v(hi)), volume_mm3=vol,
        surface_area_mm2=area, face_count=n_faces, is_rotational=False, is_sheet_metal=False,
        stock=StockKind.bar_rect, stock_size_mm=stock_size,
        removed_volume_mm3=max(0.0, stock_size[0] * stock_size[1] * stock_size[2] - vol),
        features=[], has_pmi=False, glb_path=glb_path, bodies=n_solids, members=members, warnings=warnings)


def analyze_in_process(step_path: str, out_dir: str, write_glb: bool = True) -> PartGeometry:
    loaded = load_step(step_path)
    shape = loaded.shape
    n_solids = count_solids(shape)
    if n_solids == 0:
        raise ValueError("STEP file has no solid body (surfaces or wireframe only); a moulded shell modelled as a "
                         "surface is accepted with its laminate thickness (shell_thickness_mm)")
    warnings: list[str] = []
    if loaded.pmi_error:
        warnings.append(f"PMI could not be read ({loaded.pmi_error}); tolerances are defaults")
    if loaded.pmi_issues:
        n = len(loaded.pmi_issues)
        more = f"; and {n - 3} more" if n > 3 else ""
        warnings.append(f"PMI partly read: {n} value{'s' if n > 1 else ''} could not be read "
                        f"({'; '.join(loaded.pmi_issues[:3])}{more}); check those tolerances against the print")
    lo, hi = bbox(shape)
    if mesh_only_share(shape) > 0.5:
        return _mesh_only(step_path, out_dir, shape, lo, hi, n_solids, warnings, write_glb)
    n_facets = faceted_faces(shape)
    if n_facets:
        return _faceted(step_path, out_dir, shape, lo, hi, n_solids, n_facets, warnings, write_glb)
    members = _members(shape) if n_solids > 1 else []
    full_shape = shape
    main = _dominant_solid(shape, members)
    if main is not None:  # features and stock from the main body; the small bodies are listed as hardware
        hw = [m for m in members if m.kind == "hardware"]
        warnings.append(f"{len(hw)} small solid bod{'y' if len(hw) == 1 else 'ies'} beside the main body "
                        f"(inserts / pins / fasteners?) were left out of the feature analysis; confirm on the print")
        shape = main
        lo, hi = bbox(shape)
    vol = abs(volume(shape))
    recs, edges = build_records(shape)
    ctx = fx.Ctx(shape=shape, recs=recs, edges=edges, bb_min=lo, bb_max=hi)

    rot_axis: AxisLine | None = fx.rotational_axis(ctx)
    sheet = None if rot_axis is not None else fx.sheet_analysis(ctx)
    is_sheet = rot_axis is None and fx.is_sheet(sheet, ctx)

    gv.find_face_grooves(ctx)
    gv.find_keyed_bores(ctx)
    fx.find_holes(ctx)
    if rot_axis is not None:
        fx.find_turned(ctx, rot_axis)
        gv.find_shaft_keyseats(ctx, rot_axis)
        gv.find_shaft_flats(ctx, rot_axis)
        fx.find_chamfers(ctx, planar=True)
        fx.find_fillets(ctx)
        fx.find_planar_extremes(ctx, rot_axis.dv)
    elif is_sheet:
        fx.find_bends(ctx, sheet)
        fx.find_sheet_openings(ctx, sheet)
        fx.find_sheet_profile(ctx, sheet)
    else:
        fx.find_split_bores(ctx)
        fx.find_welds(ctx)
        fx.find_gussets(ctx)
        fx.find_plates(ctx)
        fx.find_depressions(ctx)
        gv.find_full_radius_slots(ctx)  # after: an end-milled slot's round ends are not full-radius slots
        fx.find_through_cutouts(ctx)
        fx.find_chamfers(ctx, planar=True)
        fx.find_fillets(ctx)
        fx.find_outer_profile(ctx)
        fx.find_planar_extremes(ctx, ctx.primary_axis)

    # stock
    if rot_axis is not None:
        pts = [p for e in edges.values() for p in e.samples] or [v for r in recs for v in r.vertices]
        rmax = max(float(np.linalg.norm(rot_axis.radial(p))) for p in pts)
        ts = [rot_axis.t(p) for p in pts]
        length = max(ts) - min(ts)
        dia = _round_stock(2 * rmax + ROUND_DIA_ALLOW)
        slen = _up(length + ROUND_LEN_ALLOW)
        stock, stock_size = StockKind.bar_round, (slen, dia, dia)
        stock_vol = math.pi * dia * dia / 4.0 * slen
    elif is_sheet:
        fl, fw = fx.flat_pattern(ctx, sheet)
        fl, fw = max(fl, fw), min(fl, fw)
        t = sheet.thickness
        stock, stock_size = StockKind.sheet, (_up(fl + SHEET_BORDER), _up(fw + SHEET_BORDER), round(t, 3))
        stock_vol = stock_size[0] * stock_size[1] * t
    else:
        a, b, c = sorted((float(x) for x in hi - lo), reverse=True)  # length >= width >= thickness
        if a >= 3.0 * b:
            stock = StockKind.bar_rect
            stock_size = (_up(a + BAR_LEN_ALLOW), _up(b + BAR_SECTION_ALLOW), _up(c + BAR_SECTION_ALLOW))
        elif c <= 0.5 * b:
            stock = StockKind.plate
            stock_size = (_up(a + PLATE_XY_ALLOW), _up(b + PLATE_XY_ALLOW), _up(c + PLATE_T_ALLOW))
        else:
            stock = StockKind.bar_rect
            stock_size = (_up(a + BAR_LEN_ALLOW), _up(b + BAR_SECTION_ALLOW), _up(c + BAR_SECTION_ALLOW))
        stock_vol = stock_size[0] * stock_size[1] * stock_size[2]

    # stable ids: by kind, then by lowest face id
    raw = sorted(ctx.feats, key=lambda f: (KIND_ORDER.index(f.kind), min(f.face_ids) if f.face_ids else -1))
    feats = [
        Feature(
            id=f"F{n:03d}",
            kind=f.kind,
            face_ids=sorted(f.face_ids),
            params=dict(f.params),
            axis=_vr(f.axis) if f.axis is not None else None,
            location=_vr(f.location) if f.location is not None else None,
        )
        for n, f in enumerate(raw, start=1)
    ]
    annotations: list[PmiAnnotation] = []
    if loaded.pmi:
        try:
            annotations = _attach_pmi(feats, loaded.pmi)
        except Exception as exc:  # never fail the geometry on PMI; say so instead
            warnings.append(f"PMI present but could not be mapped onto features ({type(exc).__name__}: {exc})")
    has_pmi = bool(annotations)

    glb_path = None
    if write_glb:
        os.makedirs(out_dir, exist_ok=True)
        glb_path = os.path.join(out_dir, "model.glb")
        export_glb(full_shape, glb_path)

    area = sum(r.area for r in recs)
    return PartGeometry(
        source_file=os.path.abspath(step_path),
        bbox=BBox(min=_v(lo), max=_v(hi)),
        volume_mm3=vol,
        surface_area_mm2=area,
        face_count=len(recs),
        is_rotational=rot_axis is not None,
        is_sheet_metal=is_sheet,
        sheet_thickness_mm=round(sheet.thickness, 6) if is_sheet else None,
        stock=stock,
        stock_size_mm=tuple(float(x) for x in stock_size),
        removed_volume_mm3=max(0.0, stock_vol - vol),
        features=feats,
        has_pmi=has_pmi,
        glb_path=glb_path,
        pmi=annotations,
        bodies=n_solids,
        members=members,
        warnings=warnings,
    )
