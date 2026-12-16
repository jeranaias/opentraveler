"""In-process analysis: STEP -> PartGeometry. Call through `mfgr.geometry.analyze`,
which runs this in a sandboxed subprocess."""

from __future__ import annotations

import dataclasses
import logging
import math
import os
import re
from typing import Literal

import numpy as np

from mfgr.model import BBox, Feature, FeatureKind, Member, PartGeometry, PmiAnnotation, StockKind, Tolerance, Vec3

from . import _features as fx
from . import _grooves as gv
from ._glb import export_glb
from ._occ import (
    AxisLine,
    bbox,
    build_records,
    count_solids,
    mesh_only_share,
    mesh_volume,
    sub_shapes,
    unit,
    vertices_of,
    volume,
)
from ._step import PmiItem, load_step, thread_callout

log = logging.getLogger(__name__)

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


_PMI_KIND_MAP: dict[str, str] = {
    "dimension": "dimension",
    "geom_tolerance": "geometric_tolerance",
    "geometric_tolerance": "geometric_tolerance",
    "datum": "datum",
}


def _has_valid_normal(rec) -> bool:
    n = getattr(rec, "normal", None)
    if n is None or getattr(rec, "normal_undefined", False):
        return False
    arr = np.asarray(n, dtype=float)
    return bool(np.all(np.isfinite(arr))) and float(np.linalg.norm(arr)) > 1e-12


_PMI_UNIT_SCALE: dict[str, tuple[float, Literal["mm", "deg"]]] = {
    "mm": (1.0, "mm"),
    "um": (0.001, "mm"),
    "µm": (0.001, "mm"),
    "cm": (10.0, "mm"),
    "m": (1000.0, "mm"),
    "in": (25.4, "mm"),
    "inch": (25.4, "mm"),
    "inches": (25.4, "mm"),
    "ft": (304.8, "mm"),
    "foot": (304.8, "mm"),
    "feet": (304.8, "mm"),
    "deg": (1.0, "deg"),
    "degree": (1.0, "deg"),
    "degrees": (1.0, "deg"),
    "rad": (180.0 / math.pi, "deg"),
    "radian": (180.0 / math.pi, "deg"),
    "radians": (180.0 / math.pi, "deg"),
}


def _normalize_pmi_unit(raw_unit: str | None) -> tuple[float, Literal["mm", "deg"]] | None:
    u = (raw_unit or "mm").strip().lower()
    if not u:
        return (1.0, "mm")
    return _PMI_UNIT_SCALE.get(u)


def _attach_pmi(
    feats: list[Feature],
    pmi: list[PmiItem],
    warnings: list[str] | None = None,
) -> list[PmiAnnotation]:
    """Map every PMI item onto the features whose faces it references, and put a size
    tolerance onto the feature it sizes. A tolerance only goes onto a feature when the
    PMI value equals that feature's size parameter (a distance between two faces is
    never read as a diameter)."""
    out: list[PmiAnnotation] = []
    for item in pmi:
        kind = _PMI_KIND_MAP.get(item.kind)
        if kind is None:
            log.warning(
                "unsupported PMI kind %r (type=%r, name=%r); skipping annotation",
                item.kind,
                item.type_name,
                item.name,
            )
            if warnings is not None:
                warnings.append(f"skipped unsupported PMI item of kind {item.kind!r}")
            continue
        unit_info = _normalize_pmi_unit(item.unit)
        if unit_info is None:
            log.warning("unrecognized PMI unit %r on item %r; skipping annotation", item.unit, item.name)
            if warnings is not None:
                warnings.append(f"skipped PMI item {item.name!r} with unrecognized unit {item.unit!r}")
            continue
        scale, target_unit = unit_info
        val = float(item.value) * scale if item.value is not None else None
        plus = float(item.plus) * scale if item.plus is not None else None
        minus = abs(float(item.minus)) * scale if item.minus is not None else None
        matches = [f for f in feats if set(f.face_ids) & set(item.face_ids)]
        if item.kind == "dimension":
            if val is None or val <= 0:
                continue  # a location with no value carries nothing to inspect
            if item.type_name.startswith("Size") and plus is not None and minus is not None:
                for f in sorted(matches, key=lambda f: KIND_ORDER.index(f.kind)):
                    keys = _SIZE_PARAM.get(f.kind, ())
                    hit = next((k for k in keys if abs(f.params.get(k, -1.0) - val) < 1e-3), None)
                    if hit is None and "Radius" in item.type_name:
                        hit = next((k for k in keys if abs(f.params.get(k, -1.0) - 2 * val) < 1e-3), None)
                    if hit is None:
                        continue
                    if f.tolerance is None and hit == keys[0]:
                        f.tolerance = Tolerance(plus=plus, minus=minus, source="pmi")
                    f.params.setdefault("pmi_nominal", val)
                    break
        elif item.kind in ("geom_tolerance", "geometric_tolerance"):
            key = "gdt_" + re.sub(r"[^a-z0-9]+", "_", item.type_name.lower()).strip("_")
            if val is not None:
                for f in matches:
                    f.params[key] = val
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
        out.append(PmiAnnotation(
            kind=kind, type=item.type_name, name=item.name, value=val,
            plus=plus, minus=minus, unit=target_unit, zone=item.zone,
            datums=list(item.datums), face_ids=sorted(set(item.face_ids)),
            feature_ids=sorted({f.id for f in matches})))
    return out


DOMINANT_SHARE = 0.85  # one body with this share of the volume ...
HARDWARE_SIZE = 0.25  # ... and the others no longer than this share of it: hardware (inserts, pins)


# ---------------------------------------------------------------- OBB & shape metadata

def _convex_hull_2d(pts: np.ndarray) -> np.ndarray:
    """Andrew's monotone chain 2D convex hull (CCW). Returns (H, 2) array."""
    if len(pts) <= 2:
        return pts
    order = np.lexsort((pts[:, 1], pts[:, 0]))
    sorted_pts = pts[order]
    uniq = [sorted_pts[0]]
    for p in sorted_pts[1:]:
        if abs(p[0] - uniq[-1][0]) > 1e-7 or abs(p[1] - uniq[-1][1]) > 1e-7:
            uniq.append(p)
    if len(uniq) <= 2:
        return np.asarray(uniq, dtype=float)

    def cross(o, a, b) -> float:
        return float((a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]))

    lower = []
    for p in uniq:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0.0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(uniq):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0.0:
            upper.pop()
        upper.append(p)
    return np.asarray(lower[:-1] + upper[:-1], dtype=float)


def _min_area_rect_2d(pts: np.ndarray) -> tuple[float, float]:
    """Exact minimum-area enclosing rectangle of 2D points via convex-hull edge directions."""
    if len(pts) == 0:
        return (0.0, 0.0)
    hull = _convex_hull_2d(pts)
    if len(hull) < 3:
        span = pts.max(axis=0) - pts.min(axis=0)
        return (float(max(span[0], span[1])), float(min(span[0], span[1])))
    edges = np.roll(hull, -1, axis=0) - hull
    lens = np.hypot(edges[:, 0], edges[:, 1])
    cand_dirs: list[tuple[float, float]] = [(1.0, 0.0)]
    for i in range(len(hull)):
        if lens[i] > 1e-9:
            cand_dirs.append((float(edges[i, 0] / lens[i]), float(edges[i, 1] / lens[i])))
    hx, hy = hull[:, 0], hull[:, 1]
    best_area = float("inf")
    best_dims = (0.0, 0.0)
    for ux, uy in cand_dirs:
        px = hx * ux + hy * uy
        py = -hx * uy + hy * ux
        w = float(px.max() - px.min())
        h = float(py.max() - py.min())
        area = w * h
        if area < best_area - 1e-9:
            best_area = area
            best_dims = (max(w, h), min(w, h))
    return best_dims


def _obb_along_normal(pts: np.ndarray, normal: np.ndarray) -> tuple[float, float, float]:
    """OBB extents sorted (L, W, T) with one axis fixed to `normal` and minimum-area 2D box perpendicular."""
    n = unit(normal)
    ref = np.array([1.0, 0.0, 0.0]) if abs(float(n[0])) < 0.9 else np.array([0.0, 1.0, 0.0])
    u = unit(np.cross(n, ref))
    v = unit(np.cross(n, u))
    pn = pts @ n
    t = float(pn.max() - pn.min())
    p2 = np.column_stack([pts @ u, pts @ v])
    a, b = _min_area_rect_2d(p2)
    dims = sorted((a, b, t), reverse=True)
    return (round(dims[0], 4), round(dims[1], 4), round(dims[2], 4))


def compute_obb_from_points(pts: np.ndarray, fallback_size: tuple[float, float, float] | None = None
                            ) -> tuple[float, float, float]:
    """Minimum-volume Oriented Bounding Box dimensions sorted (L, W, T) via PCA + world axes
    + 2D convex-hull rotating calipers perpendicular to each candidate principal axis."""
    if len(pts) < 4:
        if fallback_size is not None:
            d = sorted((float(x) for x in fallback_size), reverse=True)
            return (round(d[0], 4), round(d[1], 4), round(d[2], 4))
        return (0.0, 0.0, 0.0)
    # Downsample very dense point clouds deterministically for PCA while keeping exact hull extents
    centered = pts - pts.mean(axis=0)
    cov = (centered.T @ centered) / max(len(pts), 1)
    try:
        _, eigvecs = np.linalg.eigh(cov)
        axes = [eigvecs[:, 0], eigvecs[:, 1], eigvecs[:, 2]]
    except np.linalg.LinAlgError:
        axes = []
    axes.extend([np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])])
    best_vol = float("inf")
    best_dims = (0.0, 0.0, 0.0)
    for ax in axes:
        dims = _obb_along_normal(pts, ax)
        vol = dims[0] * dims[1] * max(dims[2], 1e-6)
        if vol < best_vol - 1e-6:
            best_vol = vol
            best_dims = dims
    return best_dims


def _dominant_cap_pair(recs) -> tuple[np.ndarray, float, float] | None:
    """Find the opposing parallel planar face pair carrying the largest combined area.
    Returns (unit_normal, separation_mm, combined_area_share) or None."""
    total_area = sum(r.area for r in recs)
    if total_area <= 1e-9:
        return None
    # Group coplanar faces by quantized signed normal & plane offset
    groups: dict[tuple[int, int, int, int], list] = {}
    for r in recs:
        if r.stype != "plane" or r.area <= 1e-9 or not _has_valid_normal(r):
            continue
        n = unit(r.normal)
        d = float(np.dot(n, r.point))
        key = (int(round(float(n[0]) * 500.0)), int(round(float(n[1]) * 500.0)),
               int(round(float(n[2]) * 500.0)), int(round(d * 20.0)))
        groups.setdefault(key, []).append(r)
    if len(groups) < 2:
        return None
    # Summarize each coplanar plane group: (area, weighted unit normal, representative point)
    planes = []
    for grp in groups.values():
        area = sum(r.area for r in grp)
        if area <= 1e-9:
            continue
        n_sum = sum(r.area * unit(r.normal) for r in grp)
        n_len = float(np.linalg.norm(n_sum))
        if n_len < 1e-12:
            continue
        n = n_sum / n_len
        d = sum(r.area * float(np.dot(n, r.point)) for r in grp) / area
        planes.append((area, n, d))
    planes.sort(key=lambda x: -x[0])
    # Only the top plane groups can form the dominant cap pair
    top = planes[:24]
    best = None
    best_area = 0.0
    for i, (a1, n1, d1) in enumerate(top):
        for a2, n2, d2 in top[i + 1:]:
            if float(np.dot(n1, n2)) > -0.9995:
                continue
            # Opposing outward cap planes satisfy d1 + d2 = dot(p1 - p2, n1) > 0
            sep = d1 + d2
            if sep <= 1e-3:
                continue
            comb = a1 + a2
            if comb > best_area + 1e-6:
                best_area = comb
                best = (n1, sep, comb / total_area)
    return best


def _arc_sweep_deg(recs) -> float | None:
    """Dominant cylindrical surface angular sweep in degrees (0..360), or None when the
    solid is not predominantly cylindrical."""
    total_area = sum(r.area for r in recs)
    if total_area <= 1e-9:
        return None
    cyls = [r for r in recs if r.stype == "cylinder" and r.axis is not None and r.area > 1e-9]
    if not cyls:
        return None
    # Group coaxial cylinders by (axis, concave) and measure total u_span
    groups: list[list] = []
    for r in cyls:
        for g in groups:
            if g[0].concave == r.concave and g[0].axis.same(r.axis, tol=0.5) and abs(g[0].radius - r.radius) < 0.5:
                g.append(r)
                break
        else:
            groups.append([r])
    if not groups:
        return None
    # Prefer outer (convex) cylindrical groups; fall back to any cylindrical group
    outer_groups = [g for g in groups if g[0].concave is False]
    pool = outer_groups or groups
    best = max(pool, key=lambda g: sum(r.area for r in g))
    # Only report arc sweep when cylindrical surfaces are a major share of the solid
    cyl_share = sum(r.area for r in cyls) / total_area
    if cyl_share < 0.30:
        return None
    # Sum u_span of non-overlapping axial bands on the same radius (take max axial band span)
    # Coaxial split shells share the same t_range; bands along the axis don't add angles.
    bands: list[list] = []
    for r in best:
        for b in bands:
            t0 = max(b[0].t_range[0], r.t_range[0])
            t1 = min(b[0].t_range[1], r.t_range[1])
            if t1 - t0 > 1e-2:
                b.append(r)
                break
        else:
            bands.append([r])
    dom_band = max(bands, key=lambda b: sum(r.area for r in b))
    span_rad = min(2.0 * math.pi, sum(r.u_span for r in dom_band))
    return round(math.degrees(span_rad), 2)


AxisSign = Literal["+x", "-x", "+y", "-y", "+z", "-z"]


def _build_orientation_and_supports(recs, lo: np.ndarray, hi: np.ndarray) -> tuple[AxisSign | None, bool | None]:
    """Choose the build-up axis (+x/-x/+y/-y/+z/-z) that places the largest flat extreme
    face on the build plate (Z = 0), and estimate whether overhangs exceed the support threshold."""
    if not recs:
        return None, None
    total_area = sum(r.area for r in recs)
    if total_area <= 1e-9:
        return None, None
    axes: tuple[tuple[AxisSign, np.ndarray, float, float, int], ...] = (
        ("+z", np.array([0.0, 0.0, 1.0]), float(lo[2]), float(hi[2] - lo[2]), 0),
        ("-z", np.array([0.0, 0.0, -1.0]), float(-hi[2]), float(hi[2] - lo[2]), 1),
        ("+y", np.array([0.0, 1.0, 0.0]), float(lo[1]), float(hi[1] - lo[1]), 2),
        ("-y", np.array([0.0, -1.0, 0.0]), float(-hi[1]), float(hi[1] - lo[1]), 3),
        ("+x", np.array([1.0, 0.0, 0.0]), float(lo[0]), float(hi[0] - lo[0]), 4),
        ("-x", np.array([-1.0, 0.0, 0.0]), float(-hi[0]), float(hi[0] - lo[0]), 5),
    )
    scores = []
    for label, up, plate_t, height, tie in axes:
        contact_area = 0.0
        overhang_area = 0.0
        for r in recs:
            if r.area <= 1e-9 or not _has_valid_normal(r):
                continue
            n = unit(r.normal)
            dn = float(np.dot(n, up))
            if r.stype == "plane" and dn < -0.999 and abs(float(np.dot(r.point, up)) - plate_t) <= 0.15:
                contact_area += r.area
            elif dn < -0.7071:
                if r.stype == "cylinder" and r.concave and r.radius <= 4.0:
                    continue  # small horizontal holes self-bridge without supports
                v_projs = [float(np.dot(v, up)) for v in r.vertices] if r.vertices else [float(np.dot(r.point, up))]
                if min(v_projs) > plate_t + 0.5:
                    overhang_area += r.area
        scores.append((label, contact_area, overhang_area, height, tie))
    max_contact = max(s[1] for s in scores)
    if max_contact <= 1e-3:
        return None, None
    # Prefer largest flat contact area (within 1% tie band), then smallest overhang, then smallest height
    near_max = [s for s in scores if s[1] >= 0.99 * max_contact]
    best = min(near_max, key=lambda s: (round(s[2], 2), round(s[3], 2), s[4]))
    needs_sup = best[2] > max(15.0, 0.01 * total_area)
    return best[0], bool(needs_sup)


def _analyze_obb_and_meta(shape, recs, edges, lo: np.ndarray, hi: np.ndarray):
    """Compute true OBB dimensions, dominant cap normal, planarity flag, arc sweep,
    flat build orientation, and overhang support requirement."""
    pts_list = [v for r in recs for v in r.vertices]
    pts_list.extend(p for e in edges.values() for p in e.samples)
    pts_list.extend(r.point for r in recs if r.stype != "plane")
    if not pts_list:
        pts_list = vertices_of(shape)
    pts = np.asarray(pts_list, dtype=float) if pts_list else np.zeros((0, 3), dtype=float)
    aabb_size = tuple(float(x) for x in hi - lo)
    cap = _dominant_cap_pair(recs)
    obb_normal = None
    is_planar_const = False
    if cap is not None and len(pts) >= 4:
        n_cap, sep, share = cap
        pn = pts @ n_cap
        ext = float(pn.max() - pn.min())
        if share >= 0.40 and abs(ext - sep) <= max(0.15, 0.02 * sep):
            obb_size = _obb_along_normal(pts, n_cap)
            obb_normal = n_cap
            # Constant-thickness flat panel guard: opposing parallel caps bound the solid
            # and thickness is thin relative to the panel's planar width.
            is_planar_const = obb_size[2] <= 0.35 * obb_size[1] + 0.1
        else:
            obb_size = compute_obb_from_points(pts, aabb_size)
    else:
        obb_size = compute_obb_from_points(pts, aabb_size)
    sweep = _arc_sweep_deg(recs)
    flat_ax, needs_sup = _build_orientation_and_supports(recs, lo, hi)
    return obb_size, obb_normal, is_planar_const, sweep, flat_ax, needs_sup


def _members(shape, warnings: list[str] | None = None) -> list[Member]:
    """Each solid of a multi-body model with its envelope and a coarse kind: a plate is
    thin (a rectangle or a profile such as a gusset), a bar is full and not thin, a tube
    is a long hollow section. When one body holds DOMINANT_SHARE of the volume the small
    ones are 'hardware' (inserts, pins, fasteners modelled in place), not weld members."""
    from OCP.TopAbs import TopAbs_SOLID

    out: list[Member] = []
    skipped: list[int] = []
    for i, sol in enumerate(sub_shapes(shape, TopAbs_SOLID)):
        try:
            lo, hi = bbox(sol)
            v = abs(volume(sol))
        except Exception as exc:
            log.warning("member solid %d unreadable: %s", i, exc)
            skipped.append(i)
            continue
        dims = sorted(float(x) for x in hi - lo)
        env = max(dims[0] * dims[1] * dims[2], 1e-9)
        fill = v / env
        # Use OBB thickness when the member is a tilted plate or strip
        sverts = vertices_of(sol)
        if 4 <= len(sverts) <= 4000:
            obb_t = compute_obb_from_points(np.asarray(sverts, dtype=float), tuple(dims))[2]
        else:
            obb_t = dims[0]
        if fill >= 0.4 and dims[0] <= 0.4 * dims[1]:
            kind = "plate"  # thin: a plate, rectangular or profile-cut (gusset)
        elif fill >= 0.8:
            kind = "bar"
        elif fill < 0.6 and dims[2] >= 3 * dims[1]:
            kind = "tube"
        else:
            kind = "other"
        out.append(Member(index=i, kind=kind, bbox=BBox(min=_v(lo), max=_v(hi)), volume_mm3=round(v, 3),
                          thickness_mm=round(min(dims[0], obb_t) if obb_t > 0 else dims[0], 4)))
    if skipped and warnings is not None:
        warnings.append(
            f"{len(skipped)} solid bod{'y' if len(skipped) == 1 else 'ies'} unreadable "
            f"(indices {skipped[:5]}{'...' if len(skipped) > 5 else ''}), excluded from member analysis"
        )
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
    except Exception as exc:
        log.warning("mesh-only volume could not be computed: %s", exc)
        warnings.append(f"mesh volume could not be computed ({type(exc).__name__}: {exc}); using 0")
        vol = 0.0
    a, b, c = sorted((float(x) for x in hi - lo), reverse=True)
    stock_size = (_up(a + BAR_LEN_ALLOW), _up(b + BAR_SECTION_ALLOW), _up(c + BAR_SECTION_ALLOW))
    glb_path = None
    if write_glb:
        try:
            os.makedirs(out_dir, exist_ok=True)
            glb_path = os.path.join(out_dir, "model.glb")
            export_glb(shape, glb_path)
            from ._sources import write_glb_meta

            write_glb_meta(glb_path, step_path)
        except Exception as exc:
            log.warning("GLB export failed on mesh-only model: %s", exc)
            warnings.append(f"GLB export failed ({type(exc).__name__}: {exc}); continuing without viewer mesh")
            glb_path = None
    return PartGeometry(
        source_file=os.path.basename(step_path), bbox=BBox(min=_v(lo), max=_v(hi)), volume_mm3=vol,
        surface_area_mm2=0.0, face_count=0, is_rotational=False, is_sheet_metal=False,
        stock=StockKind.bar_rect, stock_size_mm=stock_size,
        removed_volume_mm3=max(0.0, stock_size[0] * stock_size[1] * stock_size[2] - vol),
        features=[], has_pmi=False, glb_path=glb_path, bodies=n_solids, warnings=warnings)


FACETED_MIN_FACES = 1000  # a solid with at least this many faces ...
FACETED_SHARE = 0.9  # ... of which this share are small planar facets (3-4 edges): a mesh-derived solid
FACETED_WARNING = ("faceted model ({n} planar facets, a mesh-derived solid): feature recognition was skipped; sizes "
                   "are from the envelope")
PRISMATIC_POLY_MIN_SIDE_FACES = 12  # polygonalized contour/bores have >= 12 orthogonal planar side facets
PRISMATIC_POLY_MAX_FACES = 15000  # guard against huge sewn 3D meshes


@dataclasses.dataclass(frozen=True, slots=True)
class _PolyFaceInfo:
    is_planar: bool
    area: float
    edge_count: int
    normal: np.ndarray | None
    d_off: float


def _inspect_poly_faces(faces, *, need_mass: bool) -> list[_PolyFaceInfo]:
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer

    infos: list[_PolyFaceInfo] = []
    for f in faces:
        try:
            ad = BRepAdaptor_Surface(f)
            is_pl = ad.GetType() == GeomAbs_Plane
        except Exception:  # noqa: BLE001 - unreadable face counts as non-planar
            is_pl = False
        area = 0.0
        if need_mass:
            props = GProp_GProps()
            BRepGProp.SurfaceProperties_s(f, props)
            area = float(props.Mass())
        ec = 0
        e_exp = TopExp_Explorer(f, TopAbs_EDGE)
        while e_exp.More() and ec <= 5:
            ec += 1
            e_exp.Next()
        normal: np.ndarray | None = None
        d_off = 0.0
        if is_pl and need_mass:
            try:
                pln = ad.Plane()
                d_vec = pln.Axis().Direction()
                raw_n = np.array([d_vec.X(), d_vec.Y(), d_vec.Z()], dtype=float)
                if f.Orientation() == TopAbs_REVERSED:
                    raw_n = -raw_n
                n_len = float(np.linalg.norm(raw_n))
                if n_len >= 1e-12:
                    normal = raw_n / n_len
                    loc = pln.Location()
                    d_off = float(normal[0] * loc.X() + normal[1] * loc.Y() + normal[2] * loc.Z())
            except Exception as exc:
                log.debug("failed reading plane frame on face: %s", exc)
                normal = None
        infos.append(_PolyFaceInfo(is_planar=is_pl, area=area, edge_count=ec, normal=normal, d_off=d_off))
    return infos


def _prismatic_from_info(shape, infos: list[_PolyFaceInfo]) -> bool:
    nf = len(infos)
    if nf < PRISMATIC_POLY_MIN_SIDE_FACES + 2 or nf > PRISMATIC_POLY_MAX_FACES:
        return False
    non_planar = 0
    max_non_planar = max(2, int(0.10 * nf))
    planes: list[tuple[np.ndarray, float, float, int]] = []
    total_area = 0.0
    for info in infos:
        total_area += info.area
        if not info.is_planar or info.normal is None:
            non_planar += 1
            if non_planar > max_non_planar:
                return False
            continue
        planes.append((info.normal, info.d_off, info.area, info.edge_count))

    if total_area <= 1e-9 or len(planes) < PRISMATIC_POLY_MIN_SIDE_FACES + 2:
        return False

    # Group coplanar faces by quantized signed normal & plane offset
    groups: dict[tuple[int, int, int, int], list[int]] = {}
    for idx_p, (n, d_off, _a, _ec) in enumerate(planes):
        key = (int(round(float(n[0]) * 500.0)), int(round(float(n[1]) * 500.0)),
               int(round(float(n[2]) * 500.0)), int(round(d_off * 10.0)))
        groups.setdefault(key, []).append(idx_p)

    # Summarize plane groups and pick opposing parallel pair with maximum combined area
    g_info = []
    for key, idxs in groups.items():
        area = sum(planes[i][2] for i in idxs)
        if area <= 1e-9:
            continue
        n_sum = sum(planes[i][2] * planes[i][0] for i in idxs)
        n_len = float(np.linalg.norm(n_sum))
        if n_len < 1e-12:
            continue
        n = n_sum / n_len
        d_off = sum(planes[i][2] * planes[i][1] for i in idxs) / area
        g_info.append((area, n, d_off, key))
    g_info.sort(key=lambda x: -x[0])
    top = g_info[:16]
    best = None
    best_cap_area = 0.0
    for i, (a1, n1, d1, k1) in enumerate(top):
        for a2, n2, d2, k2 in top[i + 1:]:
            if float(np.dot(n1, n2)) > -0.999:
                continue
            sep = d1 + d2
            if sep <= 0.05:
                continue
            if a1 + a2 > best_cap_area:
                best_cap_area = a1 + a2
                best = (n1, sep, k1, k2)
    if best is None or best_cap_area / total_area < 0.50:
        return False

    n_cap, sep, k1, k2 = best
    # Distinguish intact 2.5D extruded cap planes (1-4 multi-edge planar cap faces) from a
    # triangulated mesh plate whose caps are shattered into dozens/hundreds of 3-edge triangles.
    if len(groups[k1]) > 4 or len(groups[k2]) > 4:
        return False
    if max(planes[i][3] for i in groups[k1]) <= 4 or max(planes[i][3] for i in groups[k2]) <= 4:
        return False
    cap_idxs = set(groups[k1]) | set(groups[k2])
    side_total_area = 0.0
    side_ortho_area = 0.0
    side_count = 0
    side_ortho_count = 0
    side_tri_count = 0
    for idx_p, (n, _d, area, ec) in enumerate(planes):
        if idx_p in cap_idxs:
            continue
        side_count += 1
        side_total_area += area
        if ec <= 3:
            side_tri_count += 1
        if abs(float(np.dot(n, n_cap))) <= 0.015:
            side_ortho_count += 1
            side_ortho_area += area

    if side_ortho_count < PRISMATIC_POLY_MIN_SIDE_FACES:
        return False
    if side_tri_count > 0.25 * max(side_count, 1):
        return False
    if side_total_area <= 1e-9 or side_ortho_area / side_total_area < 0.95:
        return False
    if side_ortho_count / max(side_count, 1) < 0.90:
        return False

    # Verify constant thickness along cap normal (all vertices lie between the two caps)
    verts = vertices_of(shape)
    if verts:
        projs = np.asarray(verts, dtype=float) @ n_cap
        ext = float(projs.max() - projs.min())
        if abs(ext - sep) > max(0.15, 0.02 * sep):
            return False
    return True


def _faceted_from_info(shape, infos: list[_PolyFaceInfo], prismatic: bool) -> int:
    nf = len(infos)
    if nf < FACETED_MIN_FACES:
        return 0
    flat = sum(1 for info in infos if info.is_planar and info.edge_count <= 4)
    if flat < FACETED_SHARE * nf:
        return 0
    if prismatic:
        return 0
    return nf


def _classify_faceted_and_prismatic(shape) -> tuple[int, bool]:
    from ._occ import face_list

    faces = face_list(shape)
    nf = len(faces)
    if nf < PRISMATIC_POLY_MIN_SIDE_FACES + 2:
        return 0, False
    need_mass = nf <= PRISMATIC_POLY_MAX_FACES
    infos = _inspect_poly_faces(faces, need_mass=need_mass)
    prismatic = _prismatic_from_info(shape, infos) if need_mass else False
    return _faceted_from_info(shape, infos, prismatic), prismatic


def is_prismatic_polygonal(shape) -> bool:
    """True when ``shape`` is a constant-thickness 2.5D prismatic extrusion whose curved
    outline/bores were polygonalized into planar side quads (two parallel opposing cap
    planes hold >= 50% of total surface area, >= 95% of remaining face area consists of
    planar side walls orthogonal to the cap normal, and vertex extent along the cap normal
    matches the cap separation). Such solids are NOT arbitrary triangle meshes and should
    run through normal B-rep feature extraction so circular bores and dimensions are kept."""
    from ._occ import face_list

    faces = face_list(shape)
    if len(faces) < PRISMATIC_POLY_MIN_SIDE_FACES + 2 or len(faces) > PRISMATIC_POLY_MAX_FACES:
        return False
    return _prismatic_from_info(shape, _inspect_poly_faces(faces, need_mass=True))


def faceted_faces(shape) -> int:
    """Face count when the solid is a sewn triangle / quad mesh (FACETED_SHARE of at least
    FACETED_MIN_FACES faces are planar with at most 4 edges, and NOT a constant-thickness
    2.5D prismatic polygonal extrusion), else 0. Recognising features on an arbitrary sewn
    mesh takes minutes and finds nothing a print would dimension, whereas prismatic 2.5D
    extrusions preserve genuine through-bores and sheet dimensions through B-rep analysis."""
    n_facets, _ = _classify_faceted_and_prismatic(shape)
    return n_facets


def _shape_mesh(shape, lo: np.ndarray, hi: np.ndarray, glb_path: str | None):
    from ._sources import Mesh, read_cad_glb

    if glb_path and os.path.isfile(glb_path):
        return read_cad_glb(glb_path)
    from OCP.BRepMesh import BRepMesh_IncrementalMesh

    from ._glb import _face_mesh
    from ._occ import face_list

    diag = float(np.linalg.norm(hi - lo)) or 1.0
    BRepMesh_IncrementalMesh(shape, max(0.01, diag * 1e-3), False, 0.35, True)
    vs, fs = [], []
    offset = 0
    for face in face_list(shape):
        fm = _face_mesh(face)
        if fm is None:
            continue
        pts, idx = fm
        vs.append(pts)
        fs.append(idx + offset)
        offset += len(pts)
    return Mesh(
        v=np.vstack(vs) if vs else np.zeros((0, 3), dtype=float),
        f=np.vstack(fs) if fs else np.zeros((0, 3), dtype=np.int32),
    )


def _mesh_orientation_and_supports(mesh, lo: np.ndarray, hi: np.ndarray) -> tuple[AxisSign | None, bool | None]:
    if len(mesh.f) == 0 or len(mesh.v) == 0:
        return None, None
    tri = mesh.v[mesh.f]
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    twice_area = np.linalg.norm(cross, axis=1)
    valid = twice_area > 1e-12
    if not np.any(valid):
        return None, None
    areas = 0.5 * twice_area[valid]
    total_area = float(areas.sum())
    if total_area <= 1e-9:
        return None, None
    normals = cross[valid] / twice_area[valid, None]
    tri_valid = tri[valid]
    centroids = tri_valid.mean(axis=1)
    axes: tuple[tuple[AxisSign, np.ndarray, float, float, int], ...] = (
        ("+z", np.array([0.0, 0.0, 1.0]), float(lo[2]), float(hi[2] - lo[2]), 0),
        ("-z", np.array([0.0, 0.0, -1.0]), float(-hi[2]), float(hi[2] - lo[2]), 1),
        ("+y", np.array([0.0, 1.0, 0.0]), float(lo[1]), float(hi[1] - lo[1]), 2),
        ("-y", np.array([0.0, -1.0, 0.0]), float(-hi[1]), float(hi[1] - lo[1]), 3),
        ("+x", np.array([1.0, 0.0, 0.0]), float(lo[0]), float(hi[0] - lo[0]), 4),
        ("-x", np.array([-1.0, 0.0, 0.0]), float(-hi[0]), float(hi[0] - lo[0]), 5),
    )
    scores = []
    for label, up, plate_t, height, tie in axes:
        dn = normals @ up
        c_proj = centroids @ up
        contact_area = float(areas[(dn < -0.999) & (np.abs(c_proj - plate_t) <= 0.15)].sum())
        v_min = (tri_valid @ up).min(axis=1)
        overhang_area = float(areas[(dn < -0.7071) & (v_min > plate_t + 0.5)].sum())
        scores.append((label, contact_area, overhang_area, height, tie))
    max_contact = max(s[1] for s in scores)
    if max_contact <= 1e-3:
        return None, None
    near_max = [s for s in scores if s[1] >= 0.99 * max_contact]
    best = min(near_max, key=lambda s: (round(s[2], 2), round(s[3], 2), s[4]))
    needs_sup = best[2] > max(15.0, 0.01 * total_area)
    return best[0], bool(needs_sup)


def _faceted(step_path: str, out_dir: str, shape, lo, hi, n_solids: int, n_faces: int, warnings: list[str],
             write_glb: bool, pmi_items: list[PmiItem] | None = None) -> PartGeometry:
    """A faceted solid: exact volume and area, envelope stock, no features (fast path)."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    warnings = list(warnings) + [FACETED_WARNING.format(n=n_faces)]
    try:
        vol = abs(volume(shape))
        props = GProp_GProps()
        BRepGProp.SurfaceProperties_s(shape, props)
        area = float(props.Mass())
    except Exception as exc:
        log.warning("faceted mass properties failed on %s: %s", step_path, exc)
        warnings.append(f"faceted mass properties could not be computed ({type(exc).__name__}: {exc}); using envelope only")
        vol = 0.0
        area = 0.0
    a, b, c = sorted((float(x) for x in hi - lo), reverse=True)
    stock_size = (_up(a + BAR_LEN_ALLOW), _up(b + BAR_SECTION_ALLOW), _up(c + BAR_SECTION_ALLOW))
    glb_path = None
    if write_glb:
        try:
            os.makedirs(out_dir, exist_ok=True)
            glb_path = os.path.join(out_dir, "model.glb")
            export_glb(shape, glb_path)
            from ._sources import write_glb_meta

            write_glb_meta(glb_path, step_path)
        except Exception as exc:
            log.warning("GLB export failed on faceted model %s: %s", step_path, exc)
            warnings.append(f"GLB export failed ({type(exc).__name__}: {exc}); continuing without viewer mesh")
            glb_path = None
    members = _members(shape, warnings=warnings) if n_solids > 1 else []
    holes: list[Feature] = []
    obb_size: tuple[float, float, float] | None = None
    flat_axis: AxisSign | None = None
    needs_sup: bool | None = None
    try:
        from ._sources import extract_mesh_holes

        mesh = _shape_mesh(shape, lo, hi, glb_path)
        if len(mesh.v) >= 4:
            obb_size = compute_obb_from_points(mesh.v, (a, b, c))
        flat_axis, needs_sup = _mesh_orientation_and_supports(mesh, lo, hi)
        if n_faces <= 12000:
            holes = extract_mesh_holes(mesh)
        else:
            warnings.append(f"mesh hole extraction skipped: faceted model has {n_faces} faces (> 12000 limit)")
    except Exception as exc:
        log.warning("mesh hole/OBB extraction failed on faceted model %s: %s", step_path, exc)
        warnings.append(f"mesh hole extraction skipped ({type(exc).__name__}: {exc})")
        holes = []
    annotations: list[PmiAnnotation] = []
    if pmi_items:
        try:
            annotations = _attach_pmi(holes, pmi_items, warnings=warnings)
        except Exception as exc:
            warnings.append(f"PMI present but could not be mapped onto features ({type(exc).__name__}: {exc})")
    return PartGeometry(
        source_file=os.path.basename(step_path), bbox=BBox(min=_v(lo), max=_v(hi)), volume_mm3=vol,
        surface_area_mm2=area, face_count=n_faces, is_rotational=False, is_sheet_metal=False,
        stock=StockKind.bar_rect, stock_size_mm=stock_size,
        removed_volume_mm3=max(0.0, stock_size[0] * stock_size[1] * stock_size[2] - vol),
        features=holes, has_pmi=bool(annotations), glb_path=glb_path, pmi=annotations, bodies=n_solids,
        members=members, warnings=warnings, obb_size_mm=obb_size, is_planar_constant_thickness=False,
        largest_flat_axis=flat_axis, needs_supports=needs_sup)


def analyze_in_process(step_path: str, out_dir: str, write_glb: bool = True,
                       thickness_mm: float | None = None, material: str | None = None) -> PartGeometry:
    ext = os.path.splitext(step_path)[1].lower()
    if ext in (".dxf", ".svg"):
        from ._sources import analyze_profile

        return analyze_profile(step_path, out_dir, thickness_mm=thickness_mm, material=material, write_glb=write_glb)
    if ext in (".stl", ".obj", ".glb", ".3mf"):
        from ._sources import analyze_mesh

        return analyze_mesh(step_path, out_dir, write_glb=write_glb)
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
    n_facets, prismatic_poly = _classify_faceted_and_prismatic(shape)
    if n_facets:
        return _faceted(step_path, out_dir, shape, lo, hi, n_solids, n_facets, warnings, write_glb,
                        pmi_items=loaded.pmi)
    members = _members(shape, warnings=warnings) if n_solids > 1 else []
    full_shape = shape
    main = _dominant_solid(shape, members)
    if main is not None:  # features and stock from the main body; the small bodies are listed as hardware
        hw = [m for m in members if m.kind == "hardware"]
        warnings.append(
            f"{len(hw)} small solid bod{'y' if len(hw) == 1 else 'ies'} beside the main body "
            "(inserts / pins / fasteners?) were left out of the feature analysis; "
            f"bbox, volume, surface area and stock exclude these {len(hw)} hardware "
            f"bod{'y' if len(hw) == 1 else 'ies'} — confirm on the print"
        )
        shape = main
        lo, hi = bbox(shape)
    vol = abs(volume(shape))
    recs, edges = build_records(shape)
    undef_faces = [r.idx for r in recs if not _has_valid_normal(r)]
    if undef_faces:
        warnings.append(
            f"{len(undef_faces)} degenerate face(s) had undefined surface normals and were excluded from surface classification"
        )
        ctx_recs = [
            dataclasses.replace(r, stype="other", axis=None, concave=False, normal=np.zeros(3))
            if not _has_valid_normal(r)
            else r
            for r in recs
        ]
    else:
        ctx_recs = recs
    obb_size, obb_normal, is_planar_const, sweep_deg, flat_axis, needs_sup = _analyze_obb_and_meta(
        shape, recs, edges, lo, hi
    )
    ctx = fx.Ctx(
        shape=shape, recs=ctx_recs, edges=edges, bb_min=lo, bb_max=hi,
        obb_normal=obb_normal, prismatic_polygonal=prismatic_poly,
    )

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
        if not pts:
            pts = vertices_of(shape)
        if not pts:
            pts = [
                np.array([float(x), float(y), float(z)], dtype=float)
                for x in (lo[0], hi[0])
                for y in (lo[1], hi[1])
                for z in (lo[2], hi[2])
            ]
            warnings.append("rotational stock: no sampled edge or vertex points; derived stock bounds from bounding box")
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
            annotations = _attach_pmi(feats, loaded.pmi, warnings=warnings)
        except Exception as exc:  # never fail the geometry on PMI; say so instead
            warnings.append(f"PMI present but could not be mapped onto features ({type(exc).__name__}: {exc})")
    has_pmi = bool(annotations)

    glb_path = None
    if write_glb:
        os.makedirs(out_dir, exist_ok=True)
        glb_path = os.path.join(out_dir, "model.glb")
        export_glb(full_shape, glb_path)
        from ._sources import write_glb_meta

        write_glb_meta(glb_path, step_path)

    area = sum(r.area for r in recs)
    return PartGeometry(
        source_file=os.path.basename(step_path),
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
        obb_size_mm=obb_size,
        prismatic_polygonal=prismatic_poly,
        arc_sweep_deg=sweep_deg,
        is_planar_constant_thickness=is_planar_const,
        largest_flat_axis=flat_axis,
        needs_supports=needs_sup,
    )
