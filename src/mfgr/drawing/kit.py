"""Multi-body disconnected kit part drawings (ASME Y14.5-2018 / Y14.100 / Y14.3 / Y14.35).

When a single CAD part number / STEP model contains ``N >= 2`` spatially separated,
non-touching solid bodies (for example, trailing-edge closure wedges cut back across
control surfaces, or matched shelf/clip sets), projecting the combined bounding box as a
single monolithic part collapses the individual pieces into tiny specks across empty air,
shoots dimension extension lines through empty space, fabricates empty-air swept diagonal
overall dimensions, and splits a single Datum Reference Frame across disconnected solids.

This module detects disconnected multi-body kits automatically (:func:`is_disconnected_kit`),
decomposes the STEP into its individual OCCT solids (:func:`analyze_kit_solids`), preserves
true L/R coordinate handedness, and generates a complete ASME Y14.5-2018 third-angle
multi-view drawing (:func:`draft_kit_drawing`) with:

- Individual enlarged orthographic third-angle view triples (Plan + aligned Profile End
  View + aligned Elevation) per discrete piece at an ISO 5455 standard scale;
- An automatic enlarged orthographic end detail view (letter ``E``, never colliding with
  Datums A/B/C) whenever any piece has a thin cross-section;
- Direct, non-redundant unidirectional dimensions (span, inboard/outboard chord and base
  thickness, sweep and wedge angles via true angular arcs) — zero empty-air extension
  lines;
- Attached ASME Y14.5-2018 Datum Feature Symbols (A, B, C) on real planar/functional
  features of each piece and attached vector-stroked Feature Control Frames (zero floating
  FCFs, zero self-referential frames, zero orphan datums);
- A Kit Piece Schedule table with true signed aircraft/model station coordinates, envelope
  dimensions, volumes, and estimated per-piece masses;
- An Installed Arrangement Reference view showing gap zones and ``(REF)`` overall span,
  plus an Isometric Reference view and (for FDM prints) a build-orientation triad;
- ASME Y14.100 alphanumeric zoned border, ASME Y14.35 revision history block, and ASME
  Y14.100 title block enforcing the 2.50 mm minimum lettering floor (3.5 mm on sheet text)
  and honest ``CHECK PRINT`` status whenever CHECKED/APPROVED remain unsigned.
"""

from __future__ import annotations

import logging

import datetime as _dt
import math
import os
import re
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Sequence

import numpy as np

from mfgr.model import (
    Confidence,
    Drawing,
    DrawingDimension,
    InspectionPlan,
    PartGeometry,
    PartInput,
)

from . import titleblock as tb
from .export import read_dxf_texts, write_dxf, write_pdf, write_svg
from .sheet import (
    BORDER,
    DIMS,
    HIDDEN,
    TEXT,
    VISIBLE,
    Circle,
    Line,
    Poly,
    Rect,
    Sheet,
    Text,
    arrowhead,
    text_width,
)
from .views import View, project_view

ISO_SCALES: list[float] = [10.0, 5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05]
SHEET_FONT_MM = 3.50  # em size -> 2.51 mm Helvetica cap height (ASME Y14.2M + LAY-01)
LABEL_FONT_MM = 3.50
NOTE_FONT_MM = 3.50
TABLE_FONT_MM = 3.50
FCF_FONT_MM = 3.50


def _scale_str(s: float) -> str:
    if s <= 0:
        raise ValueError(f"Drawing scale must be positive, got {s}")
    f = Fraction(float(s)).limit_denominator(1000)
    if f >= 1:
        return f"{f.numerator}:{f.denominator}" if f.denominator != 1 else f"{f.numerator}:1"
    return f"{f.numerator}:{f.denominator}"


def _fmt_num(v: float, dec: int = 2) -> str:
    s = f"{v:.{dec}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
        if dec == 2 and "." not in s:
            s += ".0"
    return s


def _fmt_dim(v: float) -> str:
    """Format a linear dimension to 2 decimals when non-round, else 1 decimal (clean ASME)."""
    r2 = round(v, 2)
    if abs(r2 - round(r2, 1)) < 0.005:
        return f"{r2:.1f}"
    return f"{r2:.2f}"


def is_disconnected_kit(geo: PartGeometry | None) -> bool:
    """True when ``geo`` holds >= 2 spatially separated non-touching solid bodies with
    substantial empty space between them (excludes single bodies, touching assemblies,
    and laminated stacked composite panels)."""
    if geo is None or len(geo.members) < 2:
        return False
    try:
        from mfgr.families import stacked_bodies

        if stacked_bodies(geo):
            return False
    except ImportError as exc:
        logging.getLogger(__name__).warning("stacked_bodies check unavailable; failing closed: %s", exc)
        return False
    unit_s = str(getattr(geo, "unit", "mm") or "mm").strip().lower()
    unit_to_mm = 25.4 if unit_s in ("in", "inch", "inches") else 1.0
    ms = geo.members
    for i in range(len(ms)):
        a = ms[i].bbox
        for j in range(i + 1, len(ms)):
            b = ms[j].bbox
            touching = all(
                getattr(a.min, k) * unit_to_mm <= getattr(b.max, k) * unit_to_mm + 1.0
                and getattr(b.min, k) * unit_to_mm <= getattr(a.max, k) * unit_to_mm + 1.0
                for k in "xyz"
            )
            if touching:
                return False
    ov = [float(v) * unit_to_mm for v in geo.bbox.size]
    ov_vol = max(1e-6, ov[0] * ov[1] * ov[2])
    mem_vol = sum(
        max(1e-6, (m.bbox.size[0] * unit_to_mm) * (m.bbox.size[1] * unit_to_mm) * (m.bbox.size[2] * unit_to_mm))
        for m in ms
    )
    spread_ax = max(range(3), key=lambda k: ov[k])
    ak = "xyz"[spread_ax]
    intervals = sorted((getattr(m.bbox.min, ak) * unit_to_mm, getattr(m.bbox.max, ak) * unit_to_mm) for m in ms)
    max_gap = max((b[0] - a[1] for a, b in zip(intervals, intervals[1:])), default=0.0)
    max_span = max((hi - lo for lo, hi in intervals), default=1.0)
    return (mem_vol / ov_vol) < 0.35 or max_gap >= max(20.0, 0.5 * max_span)


@dataclass
class KitPiece:
    index: int  # 1-based (-01, -02, ...)
    code: str  # "-01", "-02", ...
    label: str  # e.g. "INBOARD", "MID", "OUTBOARD"
    solid_raw: object  # OCCT TopoDS_Shape
    bbox_min: tuple[float, float, float]
    bbox_max: tuple[float, float, float]
    volume_mm3: float
    mass_g: float
    # Station interval along spread axis (preserving true signed model coordinates!)
    sta_inb: float
    sta_out: float
    span_mm: float
    # Exact section measures (chord along -V, thickness along F)
    chord_inb: float
    chord_out: float
    height_inb: float
    height_out: float
    # Taper / wedge & sweep geometry (None when not applicable)
    wedge_angle_deg: float | None = None
    upper_slope_deg: float | None = None
    lower_slope_deg: float | None = None
    aft_sweep_deg: float | None = None
    fwd_sweep_deg: float | None = None
    has_parallel_ends: bool = False
    has_planar_fwd_face: bool = False
    # Projected third-angle views of this discrete solid
    v_plan: View | None = None
    v_end: View | None = None
    v_elev: View | None = None
    plan_length_mm: float = 0.0
    stack_span_mm: float = 0.0
    section_degraded: bool = False

    @property
    def max_dim_mm(self) -> float:
        return max(
            self.bbox_max[0] - self.bbox_min[0],
            self.bbox_max[1] - self.bbox_min[1],
            self.bbox_max[2] - self.bbox_min[2],
        )


@dataclass
class KitGeometry:
    pieces: list[KitPiece]
    spread_axis: int  # 0=X, 1=Y, 2=Z
    spread_axis_name: str  # "X", "Y", "Z"
    handed_side: str  # "LH (-Y)", "RH (+Y)", or ""
    end_view_side: str  # "right" or "left" (3rd-angle view looking at inboard face!)
    A: np.ndarray  # horizontal axis of Plan view
    V: np.ndarray  # vertical axis of Plan view
    overall_span_mm: float
    total_vol_mm3: float
    total_mass_g: float
    gaps: list[tuple[float, float]]  # (lo, hi) empty gaps along spread axis (in model coords)
    v_arr: View | None = None
    v_iso: View | None = None
    is_z_stacked_plate: bool = False


def _tighten_bbox(v: View) -> None:
    pts = [p for pl in (v.visible + v.hidden) for p in pl]
    if pts:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        v.bbox = (min(xs), min(ys), max(xs), max(ys))


def _face_planarity(fc) -> tuple[float, np.ndarray]:
    """Return (max_plane_deviation_mm, unit_normal) for a build123d Face."""
    c = fc.center()
    n_v = fc.normal_at(c)
    n = np.array([float(n_v.X), float(n_v.Y), float(n_v.Z)], dtype=float)
    nm = float(np.linalg.norm(n)) or 1.0
    n = n / nm
    cp = np.array([float(c.X), float(c.Y), float(c.Z)], dtype=float)
    verts, _ = fc.tessellate(0.05)
    if not verts:
        return 0.0, n
    dev = max(
        abs(float(np.dot(np.array([float(p.X), float(p.Y), float(p.Z)]) - cp, n)))
        for p in verts
    )
    return dev, n


def _end_section_metrics(vpts: list[tuple[float, float, float]], spread_axis: int,
                         sta_val: float, chord_ax: int, thick_ax: int) -> dict:
    """Measure exact chord, base height, and wedge apex angles at an end section."""
    ep = [p for p in vpts if abs(p[spread_axis] - sta_val) < 0.08]
    if len(ep) < 3:
        return {
            "c_min": None, "c_max": None,
            "t_min": None, "t_max": None,
            "chord": None, "height": None,
            "wedge_ang": None, "u_slope": None, "l_slope": None,
            "degraded": True,
        }
    cs = [p[chord_ax] for p in ep]
    ts = [p[thick_ax] for p in ep]
    c_min, c_max = min(cs), max(cs)
    t_min, t_max = min(ts), max(ts)
    chord = c_max - c_min
    height = t_max - t_min
    out = {
        "c_min": c_min, "c_max": c_max,
        "t_min": t_min, "t_max": t_max,
        "chord": chord, "height": height,
        "wedge_ang": None, "u_slope": None, "l_slope": None,
        "degraded": False,
    }
    if chord < 1.0 or height < 0.5:
        return out
    # Detect sharp wedge apex at either chord extreme (e.g. airfoil trailing edge)
    aft_pts = [p for p in ep if abs(p[chord_ax] - c_max) < max(0.25, 0.04 * chord)]
    fwd_pts = [p for p in ep if abs(p[chord_ax] - c_min) < max(0.25, 0.04 * chord)]
    aft_h = (max(p[thick_ax] for p in aft_pts) - min(p[thick_ax] for p in aft_pts)) if aft_pts else height
    fwd_h = (max(p[thick_ax] for p in fwd_pts) - min(p[thick_ax] for p in fwd_pts)) if fwd_pts else height
    if aft_h < 0.25 and fwd_h >= 1.0 and len(fwd_pts) >= 2:
        te = max(aft_pts, key=lambda p: p[chord_ax])
        fu = max(fwd_pts, key=lambda p: p[thick_ax])
        fl = min(fwd_pts, key=lambda p: p[thick_ax])
        vu = np.array([fu[chord_ax] - te[chord_ax], fu[thick_ax] - te[thick_ax]], dtype=float)
        vl = np.array([fl[chord_ax] - te[chord_ax], fl[thick_ax] - te[thick_ax]], dtype=float)
        nu, nl = float(np.linalg.norm(vu)), float(np.linalg.norm(vl))
        if nu > 1e-6 and nl > 1e-6:
            cos_a = max(-1.0, min(1.0, float(np.dot(vu, vl) / (nu * nl))))
            out["wedge_ang"] = math.degrees(math.acos(cos_a))
            out["u_slope"] = math.degrees(math.atan2(fu[thick_ax] - te[thick_ax], te[chord_ax] - fu[chord_ax]))
            out["l_slope"] = math.degrees(math.atan2(te[thick_ax] - fl[thick_ax], te[chord_ax] - fl[chord_ax]))
    return out


def analyze_kit_solids(step_path: str, geo: PartGeometry, declared_mass_kg: float | None = None,
                       density_g_cm3: float = 1.27) -> KitGeometry:
    """Decompose a multi-body STEP into individual solids with exact B-rep dimensions,
    true signed station coordinates, handed third-angle frames, and HLR views."""
    from build123d import import_step

    shp = import_step(step_path)
    raw_all = shp.wrapped if hasattr(shp, "wrapped") else shp
    sols = list(shp.solids())
    if not sols:
        raise ValueError(f"No solids found in {step_path}")

    ov_bb = shp.bounding_box()
    ov_size = (ov_bb.max.X - ov_bb.min.X, ov_bb.max.Y - ov_bb.min.Y, ov_bb.max.Z - ov_bb.min.Z)

    def _smin(bb, ax):
        return (bb.min.X, bb.min.Y, bb.min.Z)[ax]

    def _smax(bb, ax):
        return (bb.max.X, bb.max.Y, bb.max.Z)[ax]

    # Detect true piece-separation axis (largest actual inter-piece gap; ties broken by overall extent)
    def _axis_gap_sum(ax: int) -> float:
        iv = sorted((_smin(s.bounding_box(), ax), _smax(s.bounding_box(), ax)) for s in sols)
        return sum(max(0.0, b[0] - a[1]) for a, b in zip(iv, iv[1:]))

    gap_sums = [_axis_gap_sum(k) for k in range(3)]
    if max(gap_sums) > 1.0:
        spread_axis = max(range(3), key=lambda k: (gap_sums[k], ov_size[k]))
    else:
        spread_axis = max(range(3), key=lambda k: ov_size[k])
    axis_names = ("X", "Y", "Z")
    spread_name = axis_names[spread_axis]

    all_neg = all(_smax(s.bounding_box(), spread_axis) <= 1e-3 for s in sols)
    all_pos = all(_smin(s.bounding_box(), spread_axis) >= -1e-3 for s in sols)

    handed_side = ""
    if spread_axis == 1:
        if all_neg:
            handed_side = "LH (-Y)"
        elif all_pos:
            handed_side = "RH (+Y)"

    # Detect Z-stacked flat constant-thickness plates (e.g. upper/lower servo shelves separated along Z)
    is_z_stacked_plate = (
        spread_axis == 2
        and all(
            (s.bounding_box().max.Z - s.bounding_box().min.Z)
            < 0.45 * max(s.bounding_box().max.X - s.bounding_box().min.X,
                         s.bounding_box().max.Y - s.bounding_box().min.Y, 1e-6)
            for s in sols
        )
    )

    # Sort inboard-to-outboard when one-sided about origin (non-Z), else ascending coordinate (lower -> upper)
    if is_z_stacked_plate:
        sols.sort(key=lambda s: _smin(s.bounding_box(), 2))
    elif all_neg or all_pos:
        sols.sort(key=lambda s: min(abs(_smin(s.bounding_box(), spread_axis)), abs(_smax(s.bounding_box(), spread_axis))))
    else:
        sols.sort(key=lambda s: _smin(s.bounding_box(), spread_axis))

    # Canonical right-handed third-angle viewing frame preserving true L/R mirror symmetry
    if spread_axis == 1:
        A = np.array([0.0, 1.0, 0.0])   # +Y right (LH tip on left, root on right; RH mirrored!)
        V = np.array([-1.0, 0.0, 0.0])  # -X up (forward UP, trailing edge DOWN)
        chord_ax, thick_ax = 0, 2
        end_view_side = "left" if handed_side == "RH (+Y)" else "right"
    elif spread_axis == 0 or is_z_stacked_plate:
        A = np.array([1.0, 0.0, 0.0])   # +X right (plan length along X)
        V = np.array([0.0, 1.0, 0.0])   # +Y up (plan width along Y; thickness along Z)
        chord_ax, thick_ax = 1, 2
        end_view_side = "right"
    else:
        A = np.array([0.0, 0.0, 1.0])
        V = np.array([1.0, 0.0, 0.0])
        chord_ax, thick_ax = 0, 1
        end_view_side = "right"

    vols = [float(s.volume) for s in sols]
    tot_vol = sum(vols)
    if tot_vol <= 0.0 or any(v <= 0.0 for v in vols):
        raise ValueError(f"Degenerate zero/negative solid volume in {step_path}: {vols}")
    if declared_mass_kg and declared_mass_kg > 0:
        tot_mass_g = float(declared_mass_kg) * 1000.0
    else:
        tot_mass_g = tot_vol * density_g_cm3 / 1000.0

    if is_z_stacked_plate:
        pos_labels = {
            2: ("LOWER SHELF", "UPPER SHELF"),
            3: ("LOWER", "MID", "UPPER"),
        }.get(len(sols), tuple(f"SHELF {i + 1}" for i in range(len(sols))))
    else:
        pos_labels = {
            2: ("INBOARD", "OUTBOARD"),
            3: ("INBOARD", "MID", "OUTBOARD"),
        }.get(len(sols), tuple(f"PIECE {i + 1}" for i in range(len(sols))))

    pieces: list[KitPiece] = []
    for idx, sol in enumerate(sols, start=1):
        bb = sol.bounding_box()
        bmin = (float(bb.min.X), float(bb.min.Y), float(bb.min.Z))
        bmax = (float(bb.max.X), float(bb.max.Y), float(bb.max.Z))
        s0, s1 = bmin[spread_axis], bmax[spread_axis]
        if all_neg and not is_z_stacked_plate:
            sta_inb, sta_out = s1, s0  # e.g. -451.0 -> -471.5
        else:
            sta_inb, sta_out = s0, s1  # e.g. +451.0 -> +471.5 or Z +49.95 -> +53.30
        stack_span = abs(s1 - s0)
        if is_z_stacked_plate:
            plan_length = bmax[0] - bmin[0]
            span = plan_length  # families/plans.py binds Item span/length & C001/C004 on plan length
            vpts = [(float(v.X), float(v.Y), float(v.Z)) for v in sol.vertices()]
            e_inb = _end_section_metrics(vpts, 0, bmin[0], chord_ax, thick_ax)
            e_out = _end_section_metrics(vpts, 0, bmax[0], chord_ax, thick_ax)
            # Ensure exact broad-face thickness (avoid minor facet rounding discrepancy)
            thk_exact = round(bmax[2] - bmin[2], 3)
            if not e_inb.get("degraded"):
                e_inb["height"] = thk_exact
            if not e_out.get("degraded"):
                e_out["height"] = thk_exact
        else:
            span = stack_span
            plan_length = span
            vpts = [(float(v.X), float(v.Y), float(v.Z)) for v in sol.vertices()]
            e_inb = _end_section_metrics(vpts, spread_axis, sta_inb, chord_ax, thick_ax)
            e_out = _end_section_metrics(vpts, spread_axis, sta_out, chord_ax, thick_ax)

        sec_degraded = bool(e_inb.get("degraded") or e_out.get("degraded"))
        fallback_chord = bmax[chord_ax] - bmin[chord_ax]
        fallback_thick = round(bmax[2] - bmin[2], 3) if is_z_stacked_plate else (bmax[thick_ax] - bmin[thick_ax])
        chord_inb_v = float(e_inb["chord"]) if e_inb.get("chord") is not None else fallback_chord
        chord_out_v = float(e_out["chord"]) if e_out.get("chord") is not None else fallback_chord
        height_inb_v = float(e_inb["height"]) if e_inb.get("height") is not None else fallback_thick
        height_out_v = float(e_out["height"]) if e_out.get("height") is not None else fallback_thick

        # Face planarity inspection for Datums A (fwd plane) and B (parallel end planes)
        end_normals: list[np.ndarray] = []
        has_fwd_plane = False
        for fc in sol.faces():
            dev, n = _face_planarity(fc)
            if dev <= 0.025:
                if abs(float(n @ A)) > 0.99:
                    end_normals.append(n)
                elif abs(float(n @ V)) > 0.90:
                    has_fwd_plane = True
        has_par_ends = (
            len(end_normals) >= 2
            and any(abs(float(end_normals[i] @ end_normals[j])) > 0.999 and float(end_normals[i] @ end_normals[j]) < 0
                    for i in range(len(end_normals)) for j in range(i + 1, len(end_normals)))
        )

        if is_z_stacked_plate or sec_degraded:
            aft_sweep = None
            fwd_sweep = None
        else:
            aft_sweep = math.degrees(math.atan2(e_out["c_max"] - e_inb["c_max"], span)) if span > 1e-3 else None
            fwd_sweep = math.degrees(math.atan2(e_out["c_min"] - e_inb["c_min"], span)) if span > 1e-3 else None
            if aft_sweep is not None and abs(aft_sweep) < 0.2:
                aft_sweep = None
            if fwd_sweep is not None and abs(fwd_sweep) < 0.2:
                fwd_sweep = None

        vol = float(sol.volume)
        mass_g = tot_mass_g * (vol / tot_vol)
        s_raw = sol.wrapped if hasattr(sol, "wrapped") else sol

        v_plan = project_view(s_raw, "front", A, V, hidden=True)
        v_end = project_view(s_raw, end_view_side, A, V, hidden=True)
        v_elev = project_view(s_raw, "bottom", A, V, hidden=True)
        for vv in (v_plan, v_end, v_elev):
            _tighten_bbox(vv)

        pieces.append(KitPiece(
            index=idx,
            code=f"-{idx:02d}",
            label=pos_labels[idx - 1] if idx - 1 < len(pos_labels) else f"PIECE {idx}",
            solid_raw=s_raw,
            bbox_min=bmin,
            bbox_max=bmax,
            volume_mm3=vol,
            mass_g=mass_g,
            sta_inb=sta_inb,
            sta_out=sta_out,
            span_mm=span,
            chord_inb=chord_inb_v,
            chord_out=chord_out_v,
            height_inb=height_inb_v,
            height_out=height_out_v,
            wedge_angle_deg=None if (is_z_stacked_plate or sec_degraded) else e_inb["wedge_ang"],
            upper_slope_deg=None if (is_z_stacked_plate or sec_degraded) else e_inb["u_slope"],
            lower_slope_deg=None if (is_z_stacked_plate or sec_degraded) else e_inb["l_slope"],
            aft_sweep_deg=aft_sweep,
            fwd_sweep_deg=fwd_sweep,
            has_parallel_ends=has_par_ends,
            has_planar_fwd_face=has_fwd_plane,
            v_plan=v_plan,
            v_end=v_end,
            v_elev=v_elev,
            plan_length_mm=plan_length,
            stack_span_mm=stack_span,
            section_degraded=sec_degraded,
        ))

    # Gaps along spread axis (in ascending coordinate order)
    asc = sorted(((p.bbox_min[spread_axis], p.bbox_max[spread_axis]) for p in pieces), key=lambda t: t[0])
    gaps = [(a[1], b[0]) for a, b in zip(asc, asc[1:]) if b[0] - a[1] > 1.0]

    if is_z_stacked_plate:
        # Project X-Z side elevation so Z-stacked shelves separate cleanly across vertical gap
        A_arr = np.array([1.0, 0.0, 0.0])
        V_arr = np.array([0.0, 0.0, 1.0])
        v_arr = project_view(raw_all, "front", A_arr, V_arr, hidden=False)
    else:
        v_arr = project_view(raw_all, "front", A, V, hidden=False)
    v_iso = project_view(raw_all, "iso", A, V, hidden=False)
    _tighten_bbox(v_arr)
    _tighten_bbox(v_iso)

    return KitGeometry(
        pieces=pieces,
        spread_axis=spread_axis,
        spread_axis_name=spread_name,
        handed_side=handed_side,
        end_view_side=end_view_side,
        A=A,
        V=V,
        overall_span_mm=float(ov_size[spread_axis]),
        total_vol_mm3=tot_vol,
        total_mass_g=tot_mass_g,
        gaps=gaps,
        v_arr=v_arr,
        v_iso=v_iso,
        is_z_stacked_plate=is_z_stacked_plate,
    )


# ===================================================================== Drawing Primitives (ASME Y14.5 Unidirectional)

def _draw_view(sh: Sheet, view: View, ox: float, oy: float, sc: float,
               draw_hidden: bool = True, owner: str = "view") -> Rect:
    bx0, by0, bx1, by1 = view.bbox

    def mp(pt: tuple[float, float]) -> tuple[float, float]:
        return (ox + (pt[0] - bx0) * sc, oy + (pt[1] - by0) * sc)

    if draw_hidden:
        for pl in view.hidden:
            if len(pl) < 2:
                continue
            pts = [mp(p) for p in pl]
            if len(pts) == 2:
                if math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) > 0.15:
                    sh.add(Line(pts[0][0], pts[0][1], pts[1][0], pts[1][1], layer=HIDDEN, style="hidden", owner=owner))
            else:
                sh.add(Poly(pts, layer=HIDDEN, style="hidden", closed=False, owner=owner))
    for pl in view.visible:
        if len(pl) < 2:
            continue
        pts = [mp(p) for p in pl]
        if len(pts) == 2:
            if math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) > 0.10:
                sh.add(Line(pts[0][0], pts[0][1], pts[1][0], pts[1][1], layer=VISIBLE, style="visible", owner=owner))
        else:
            sh.add(Poly(pts, layer=VISIBLE, style="visible", closed=False, owner=owner))
    return (ox, oy, ox + (bx1 - bx0) * sc, oy + (by1 - by0) * sc)


def _dim_h(
    sh: Sheet, x1: float, x2: float, y_ref1: float, y_ref2: float, y_dim: float,
    label: str, fs: float = SHEET_FONT_MM, text_side: str = "auto", owner: str = "dim",
) -> Rect:
    """ASME Y14.5 unidirectional horizontal linear dimension (arrowheads exact on ext lines, clean break)."""
    if x1 > x2:
        x1, x2 = x2, x1
        y_ref1, y_ref2 = y_ref2, y_ref1
    s1 = 1.0 if y_dim >= y_ref1 else -1.0
    s2 = 1.0 if y_dim >= y_ref2 else -1.0
    sh.add(Line(x1, y_ref1 + s1 * 1.4, x1, y_dim + s1 * 2.0, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(x2, y_ref2 + s2 * 1.4, x2, y_dim + s2 * 2.0, layer=DIMS, style="thin", owner=owner))
    span = x2 - x1
    tw = text_width(label, fs) + 2.8
    if span >= tw + 7.2:
        mid = 0.5 * (x1 + x2)
        sh.add(Line(x1, y_dim, mid - tw / 2.0, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(Line(mid + tw / 2.0, y_dim, x2, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead((x1, y_dim), (-1.0, 0.0), owner, length=2.6, width=0.9))
        sh.add(arrowhead((x2, y_dim), (1.0, 0.0), owner, length=2.6, width=0.9))
        sh.add(Text(mid, y_dim, label, fs, anchor="middle", layer=TEXT, owner=owner, kind="dim"))
        return (mid - tw / 2.0, y_dim - fs * 0.55, mid + tw / 2.0, y_dim + fs * 0.55)
    # Narrow span: outside arrows pointing inward onto extension lines, text clear to right or left
    sh.add(Line(x1 - 5.5, y_dim, x1, y_dim, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(x2, y_dim, x2 + 5.5, y_dim, layer=DIMS, style="thin", owner=owner))
    sh.add(arrowhead((x1, y_dim), (1.0, 0.0), owner, length=2.4, width=0.85))
    sh.add(arrowhead((x2, y_dim), (-1.0, 0.0), owner, length=2.4, width=0.85))
    if text_side == "left":
        tx = x1 - 6.8
        sh.add(Text(tx, y_dim, label, fs, anchor="end", layer=TEXT, owner=owner, kind="dim"))
        return (tx - tw + 2.8, y_dim - fs * 0.55, tx, y_dim + fs * 0.55)
    tx = x2 + 6.8
    sh.add(Text(tx, y_dim, label, fs, anchor="start", layer=TEXT, owner=owner, kind="dim"))
    return (tx, y_dim - fs * 0.55, tx + tw - 2.8, y_dim + fs * 0.55)


def _dim_v(
    sh: Sheet, y1: float, y2: float, x_ref1: float, x_ref2: float, x_dim: float,
    label: str, fs: float = SHEET_FONT_MM, text_pos: str = "auto", owner: str = "dim",
) -> Rect:
    """ASME Y14.5 UNIDIRECTIONAL (rot=0!) vertical linear dimension (CON-09 compliant!)."""
    if y1 > y2:
        y1, y2 = y2, y1
        x_ref1, x_ref2 = x_ref2, x_ref1
    s1 = 1.0 if x_dim >= x_ref1 else -1.0
    s2 = 1.0 if x_dim >= x_ref2 else -1.0
    sh.add(Line(x_ref1 + s1 * 1.4, y1, x_dim + s1 * 2.0, y1, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(x_ref2 + s2 * 1.4, y2, x_dim + s2 * 2.0, y2, layer=DIMS, style="thin", owner=owner))
    span = y2 - y1
    tw = text_width(label, fs)
    th = fs + 2.2
    if span >= th + 7.2 and text_pos == "auto":
        mid = 0.5 * (y1 + y2)
        sh.add(Line(x_dim, y1, x_dim, mid - th / 2.0, layer=DIMS, style="thin", owner=owner))
        sh.add(Line(x_dim, mid + th / 2.0, x_dim, y2, layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead((x_dim, y1), (0.0, -1.0), owner, length=2.6, width=0.9))
        sh.add(arrowhead((x_dim, y2), (0.0, 1.0), owner, length=2.6, width=0.9))
        sh.add(Text(x_dim, mid, label, fs, anchor="middle", rot=0, layer=TEXT, owner=owner, kind="dim"))
        return (x_dim - tw / 2.0, mid - fs * 0.55, x_dim + tw / 2.0, mid + fs * 0.55)
    # Narrow vertical span: outside arrows pointing inward onto extension lines, upright text clear
    sh.add(Line(x_dim, y1 - 5.0, x_dim, y1, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(x_dim, y2, x_dim, y2 + 5.0, layer=DIMS, style="thin", owner=owner))
    sh.add(arrowhead((x_dim, y1), (0.0, 1.0), owner, length=2.4, width=0.85))
    sh.add(arrowhead((x_dim, y2), (0.0, -1.0), owner, length=2.4, width=0.85))
    if text_pos == "below":
        ty = y1 - 7.6
    elif text_pos == "side_left":
        sh.add(Line(x_dim, y1 - 5.0, x_dim - 3.5, y1 - 5.0, layer=DIMS, style="thin", owner=owner))
        tx = x_dim - 4.5
        ty = y1 - 5.0
        sh.add(Text(tx, ty, label, fs, anchor="end", rot=0, layer=TEXT, owner=owner, kind="dim"))
        return (tx - tw, ty - fs * 0.55, tx, ty + fs * 0.55)
    elif text_pos == "side_right":
        sh.add(Line(x_dim, y2 + 5.0, x_dim + 3.5, y2 + 5.0, layer=DIMS, style="thin", owner=owner))
        tx = x_dim + 4.5
        ty = y2 + 5.0
        sh.add(Text(tx, ty, label, fs, anchor="start", rot=0, layer=TEXT, owner=owner, kind="dim"))
        return (tx, ty - fs * 0.55, tx + tw, ty + fs * 0.55)
    else:
        ty = y2 + 7.6
    sh.add(Text(x_dim, ty, label, fs, anchor="middle", rot=0, layer=TEXT, owner=owner, kind="dim"))
    return (x_dim - tw / 2.0, ty - fs * 0.55, x_dim + tw / 2.0, ty + fs * 0.55)


def _dim_angle(
    sh: Sheet, vx: float, vy: float, ang1_deg: float, ang2_deg: float,
    radius: float, label: str, r_start1: float = 2.0, r_start2: float = 2.0,
    text_out_deg: float | None = None, fs: float = SHEET_FONT_MM, owner: str = "dim",
) -> Rect:
    """ASME Y14.5 angular dimension with true circular arc, extension rays, and minor sweep <= 180 deg."""
    a1 = math.radians(ang1_deg) % (2.0 * math.pi)
    a2 = math.radians(ang2_deg) % (2.0 * math.pi)
    delta = (a2 - a1) % (2.0 * math.pi)
    if delta > math.pi:
        a1, a2 = a2, a1
        r_start1, r_start2 = r_start2, r_start1
        delta = (a2 - a1) % (2.0 * math.pi)
    a2 = a1 + delta
    if delta <= 1e-4 or delta > math.pi + 1e-6:
        raise ValueError(f"Invalid angular sweep {math.degrees(delta):.3f} deg for {label}")
    # Extension rays from beyond geometry to radius + 2.0
    for a, rs in ((a1, r_start1), (a2, r_start2)):
        if radius + 2.0 > rs:
            sh.add(Line(vx + rs * math.cos(a), vy + rs * math.sin(a),
                        vx + (radius + 2.0) * math.cos(a), vy + (radius + 2.0) * math.sin(a),
                        layer=DIMS, style="thin", owner=owner))
    span_rad = a2 - a1
    arc_len = radius * span_rad
    tw = text_width(label, fs) + 2.5
    p1 = (vx + radius * math.cos(a1), vy + radius * math.sin(a1))
    p2 = (vx + radius * math.cos(a2), vy + radius * math.sin(a2))
    # Tangents along increasing angle at a1, a2
    t1 = (-math.sin(a1), math.cos(a1))
    t2 = (-math.sin(a2), math.cos(a2))
    if arc_len >= tw + 7.0 and text_out_deg is None:
        nseg = max(12, int(span_rad * 24))
        mid_a = 0.5 * (a1 + a2)
        half_gap = (tw * 0.52) / max(radius, 1.0)
        for lo, hi in ((a1, mid_a - half_gap), (mid_a + half_gap, a2)):
            if hi > lo + 1e-4:
                pts = [(vx + radius * math.cos(lo + (hi - lo) * k / nseg),
                        vy + radius * math.sin(lo + (hi - lo) * k / nseg)) for k in range(nseg + 1)]
                sh.add(Poly(pts, layer=DIMS, style="thin", closed=False, owner=owner))
        sh.add(arrowhead(p1, (-t1[0], -t1[1]), owner, length=2.4, width=0.85))
        sh.add(arrowhead(p2, (t2[0], t2[1]), owner, length=2.4, width=0.85))
        tx, ty = vx + radius * math.cos(mid_a), vy + radius * math.sin(mid_a)
        sh.add(Text(tx, ty, label, fs, anchor="middle", layer=TEXT, owner=owner, kind="dim"))
        return (tx - tw / 2.0, ty - fs * 0.55, tx + tw / 2.0, ty + fs * 0.55)
    # Narrow angle: external arc tails pointing inward onto rays, upright label outside
    tail = 4.5 / max(radius, 1.0)
    for lo, hi in ((a1 - tail, a1), (a2, a2 + tail)):
        pts = [(vx + radius * math.cos(lo + (hi - lo) * k / 6),
                vy + radius * math.sin(lo + (hi - lo) * k / 6)) for k in range(7)]
        sh.add(Poly(pts, layer=DIMS, style="thin", closed=False, owner=owner))
    sh.add(arrowhead(p1, (t1[0], t1[1]), owner, length=2.3, width=0.8))
    sh.add(arrowhead(p2, (-t2[0], -t2[1]), owner, length=2.3, width=0.8))
    out_a = math.radians(text_out_deg) if text_out_deg is not None else (a2 + tail + 2.5 / max(radius, 1.0))
    tx = vx + (radius + 2.2) * math.cos(out_a)
    ty = vy + (radius + 2.2) * math.sin(out_a)
    anc = "start" if math.cos(out_a) >= -0.15 else "end"
    sh.add(Text(tx, ty, label, fs, anchor=anc, layer=TEXT, owner=owner, kind="dim"))
    w = text_width(label, fs)
    return (tx if anc == "start" else tx - w, ty - fs * 0.55, tx + w if anc == "start" else tx, ty + fs * 0.55)


def _draw_datum(
    sh: Sheet, x: float, y: float, letter: str, direction: str = "up",
    stem: float = 5.5, box_s: float = 6.2, owner: str = "datum",
) -> Rect:
    """ASME Y14.5 datum feature symbol: filled triangle directly on feature/ext line + stem + boxed letter."""
    tri_h, tri_w = 2.6, 3.2
    if direction == "down":
        tri = [(x - tri_w / 2, y), (x + tri_w / 2, y), (x, y - tri_h)]
        sx, sy = x, y - stem
        bx0, by0, bx1, by1 = sx - box_s / 2, sy - box_s, sx + box_s / 2, sy
        sh.add(Line(x, y - tri_h, sx, sy, layer=DIMS, style="thin", owner=owner))
    elif direction == "up":
        tri = [(x - tri_w / 2, y), (x + tri_w / 2, y), (x, y + tri_h)]
        sx, sy = x, y + stem
        bx0, by0, bx1, by1 = sx - box_s / 2, sy, sx + box_s / 2, sy + box_s
        sh.add(Line(x, y + tri_h, sx, sy, layer=DIMS, style="thin", owner=owner))
    elif direction == "left":
        tri = [(x, y - tri_w / 2), (x, y + tri_w / 2), (x - tri_h, y)]
        sx, sy = x - stem, y
        bx0, by0, bx1, by1 = sx - box_s, sy - box_s / 2, sx, sy + box_s / 2
        sh.add(Line(x - tri_h, y, sx, sy, layer=DIMS, style="thin", owner=owner))
    else:
        tri = [(x, y - tri_w / 2), (x, y + tri_w / 2), (x + tri_h, y)]
        sx, sy = x + stem, y
        bx0, by0, bx1, by1 = sx, sy - box_s / 2, sx + box_s, sy + box_s / 2
        sh.add(Line(x + tri_h, y, sx, sy, layer=DIMS, style="thin", owner=owner))
    sh.add(Poly(tri, layer=DIMS, style="thin", closed=True, fill=True, owner=owner))
    sh.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=owner))
    sh.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                layer=DIMS, style="medium", closed=True, owner=owner))
    sh.add(Text((bx0 + bx1) / 2.0, (by0 + by1) / 2.0, letter, SHEET_FONT_MM, bold=True,
                layer=TEXT, owner=owner, kind="dim"))
    return (min(x, bx0), min(y, by0), max(x, bx1), max(y, by1))


def _draw_datum_at_angle(
    sh: Sheet, x: float, y: float, letter: str,
    tangent: tuple[float, float], outward_normal: tuple[float, float],
    stem: float = 5.5, box_s: float = 6.0, owner: str = "datum",
) -> Rect:
    """ASME Y14.5 datum feature symbol whose filled triangle base sits 100% flush along
    ``tangent`` at ``(x, y)``, apex pointing outward along ``outward_normal``, with an
    upright horizontal boxed capital letter (zero gap on sloped planar/profile features)."""
    tlen = math.hypot(tangent[0], tangent[1]) or 1.0
    tx, ty = tangent[0] / tlen, tangent[1] / tlen
    nlen = math.hypot(outward_normal[0], outward_normal[1]) or 1.0
    nx, ny = outward_normal[0] / nlen, outward_normal[1] / nlen
    tri_w, tri_h = 3.4, 2.6  # base 3.4 > leg 3.106 -> unambiguous base detection in TOL-09
    b0 = (x - 0.5 * tri_w * tx, y - 0.5 * tri_w * ty)
    b1 = (x + 0.5 * tri_w * tx, y + 0.5 * tri_w * ty)
    apex = (x + tri_h * nx, y + tri_h * ny)
    sx, sy = x + stem * nx, y + stem * ny
    if abs(ny) >= abs(nx):
        if ny >= 0.0:
            bx0, by0, bx1, by1 = sx - box_s / 2.0, sy, sx + box_s / 2.0, sy + box_s
        else:
            bx0, by0, bx1, by1 = sx - box_s / 2.0, sy - box_s, sx + box_s / 2.0, sy
    else:
        if nx >= 0.0:
            bx0, by0, bx1, by1 = sx, sy - box_s / 2.0, sx + box_s, sy + box_s / 2.0
        else:
            bx0, by0, bx1, by1 = sx - box_s, sy - box_s / 2.0, sx, sy + box_s / 2.0
    sh.add(Line(apex[0], apex[1], sx, sy, layer=DIMS, style="thin", owner=owner))
    sh.add(Poly([b0, b1, apex], layer=DIMS, style="thin", closed=True, fill=True, owner=owner))
    sh.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=owner))
    sh.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                layer=DIMS, style="medium", closed=True, owner=owner))
    sh.add(Text((bx0 + bx1) / 2.0, (by0 + by1) / 2.0, letter, SHEET_FONT_MM, bold=True,
                layer=TEXT, owner=owner, kind="dim"))
    return (min(x, b0[0], b1[0], bx0), min(y, b0[1], b1[1], by0),
            max(x, b0[0], b1[0], bx1), max(y, b0[1], b1[1], by1))


def _sample_profile_curve(
    v_end: View, r_end: Rect, sc: float,
    apex: tuple[float, float], top_pt: tuple[float, float],
    side: str, t: float,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Sample exact ``((x, y), unit_tangent, outward_normal)`` at fraction ``t`` (0=apex, 1=top)
    directly on the drawn visible End View polyline connecting ``apex`` to ``top_pt``."""
    bx0, by0 = v_end.bbox[0], v_end.bbox[1]
    best_pts: list[tuple[float, float]] | None = None
    best_err = 1e9
    match_tol = max(0.35, 1.2 * max(sc, 0.5))
    for pl in v_end.visible:
        if len(pl) < 2:
            continue
        pts = [(r_end[0] + (q[0] - bx0) * sc, r_end[1] + (q[1] - by0) * sc) for q in pl]
        e_fwd = math.hypot(pts[0][0] - apex[0], pts[0][1] - apex[1]) + math.hypot(pts[-1][0] - top_pt[0], pts[-1][1] - top_pt[1])
        e_rev = math.hypot(pts[-1][0] - apex[0], pts[-1][1] - apex[1]) + math.hypot(pts[0][0] - top_pt[0], pts[0][1] - top_pt[1])
        if e_fwd < best_err and e_fwd < match_tol:
            best_err = e_fwd
            best_pts = pts
        if e_rev < best_err and e_rev < match_tol:
            best_err = e_rev
            best_pts = list(reversed(pts))
    if not best_pts:
        best_pts = [apex, top_pt]

    seglens = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(best_pts, best_pts[1:])]
    tot = sum(seglens) or 1.0
    target = max(0.0, min(1.0, t)) * tot
    acc = 0.0
    px, py = best_pts[0]
    tx, ty = best_pts[-1][0] - best_pts[0][0], best_pts[-1][1] - best_pts[0][1]
    for (a, b), sl in zip(zip(best_pts, best_pts[1:]), seglens):
        if acc + sl >= target - 1e-9 or sl <= 0.0:
            frac = (target - acc) / sl if sl > 1e-9 else 0.0
            px = a[0] + frac * (b[0] - a[0])
            py = a[1] + frac * (b[1] - a[1])
            tx, ty = b[0] - a[0], b[1] - a[1]
            break
        acc += sl
    tlen = math.hypot(tx, ty)
    if tlen <= 1e-9:
        tx, ty = top_pt[0] - apex[0], top_pt[1] - apex[1]
        tlen = math.hypot(tx, ty)
        if tlen <= 1e-9:
            raise ValueError("Degenerate zero-length profile curve tangent between identical endpoints")
    tx, ty = tx / tlen, ty / tlen
    # Pick outward normal strictly pointing away from solid interior
    n1 = (ty, -tx)
    n2 = (-ty, tx)
    if side == "right":
        nx, ny = n1 if n1[0] >= n2[0] else n2
    else:
        nx, ny = n1 if n1[0] <= n2[0] else n2
    if math.hypot(nx, ny) <= 1e-9:
        raise ValueError("Degenerate zero-length profile curve normal")
    return (px, py), (tx, ty), (nx, ny)


def _measure_fcf(cells: Sequence[str], h: float = 6.2, fs: float = FCF_FONT_MM) -> tuple[float, float]:
    ws = [max(h, text_width(c, fs) + 3.0) for c in cells]
    return sum(ws), h


def _draw_fcf_box(sh: Sheet, x: float, y: float, cells: Sequence[str],
                  h: float = 6.2, fs: float = FCF_FONT_MM, owner: str = "fcf") -> Rect:
    """Draw ASME Y14.5 Feature Control Frame box at bottom-left (x, y) using vector-stroked SYMBOLS."""
    ws = [max(h, text_width(c, fs) + 3.0) for c in cells]
    tot_w = sum(ws)
    sh.add(Poly([(x, y), (x + tot_w, y), (x + tot_w, y + h), (x, y + h)],
                layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=owner))
    sh.add(Poly([(x, y), (x + tot_w, y), (x + tot_w, y + h), (x, y + h)],
                layer=DIMS, style="thin", closed=True, owner=owner))
    cx = x
    for i, (cell, cw) in enumerate(zip(cells, ws)):
        if i > 0:
            sh.add(Line(cx, y, cx, y + h, layer=DIMS, style="thin", owner=owner))
        sh.add(Text(cx + cw / 2.0, y + h / 2.0, cell, fs, layer=TEXT, anchor="middle", owner=owner, kind="dim"))
        cx += cw
    return (x, y, x + tot_w, y + h)


def _draw_fcf_leader(
    sh: Sheet, ax: float, ay: float, kx: float, ky: float, cells: Sequence[str],
    sub_label: str | None = None, h: float = 6.2, fs: float = FCF_FONT_MM,
    side: str = "auto", owner: str = "fcf",
) -> Rect:
    """ASME Y14.5 Feature Control Frame ATTACHED via inclined leader arrow directly to (ax, ay)."""
    go_right = (side == "right") if side in ("left", "right") else (kx >= ax)
    fw, fh = _measure_fcf(cells, h=h, fs=fs)
    sh_len = 4.0 if go_right else -4.0
    ex = kx + sh_len
    sh.add(Line(ax, ay, kx, ky, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(kx, ky, ex, ky, layer=DIMS, style="thin", owner=owner))
    sh.add(arrowhead((ax, ay), (ax - kx, ay - ky), owner, length=2.6, width=0.9))
    fx = ex if go_right else (ex - fw)
    fy = ky - fh / 2.0
    r = _draw_fcf_box(sh, fx, fy, cells, h=h, fs=fs, owner=owner)
    bx0, by0, bx1, by1 = r
    if sub_label:
        tx = fx if go_right else (fx + fw)
        anc = "start" if go_right else "end"
        ty = fy - 3.6
        sh.add(Text(tx, ty, sub_label, fs, anchor=anc, layer=TEXT, owner=owner, kind="dim"))
        sw = text_width(sub_label, fs)
        bx0 = min(bx0, tx if anc == "start" else tx - sw)
        bx1 = max(bx1, tx + sw if anc == "start" else tx)
        by0 = min(by0, ty - fs * 0.55)
    return (bx0, by0, bx1, by1)


def _draw_leader_text(
    sh: Sheet, ax: float, ay: float, kx: float, ky: float, lines: Sequence[str],
    fs: float = SHEET_FONT_MM, owner: str = "dim",
) -> Rect:
    """Inclined leader arrow from feature (ax, ay) to knee (kx, ky) + horizontal shoulder + lines."""
    go_right = kx >= ax
    ex = kx + (4.5 if go_right else -4.5)
    sh.add(Line(ax, ay, kx, ky, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(kx, ky, ex, ky, layer=DIMS, style="thin", owner=owner))
    sh.add(arrowhead((ax, ay), (ax - kx, ay - ky), owner, length=2.4, width=0.85))
    anc = "start" if go_right else "end"
    tx = ex + (1.4 if go_right else -1.4)
    lh = fs * 1.38
    mw = 0.0
    for i, ln in enumerate(lines):
        sh.add(Text(tx, ky - i * lh, ln, fs, anchor=anc, layer=TEXT, owner=owner, kind="dim"))
        mw = max(mw, text_width(ln, fs))
    bx0 = tx if go_right else tx - mw
    bx1 = tx + mw if go_right else tx
    return (bx0, ky - (len(lines) - 0.5) * lh, bx1, ky + 0.6 * lh)


def _draw_balloon(sh: Sheet, cx: float, cy: float, no: int, cid: str, r: float = 3.8) -> Rect:
    """Tagged FAI inspection balloon (INS-01..07 compliant, 3.5 mm text)."""
    tag = {"balloon": no, "characteristic-id": cid}
    sh.add(Circle(cx, cy, r, layer=DIMS, style="medium", owner="balloon", tag=tag))
    sh.add(Text(cx, cy, str(no), SHEET_FONT_MM, bold=True, anchor="middle", layer=TEXT,
                owner="balloon", kind="balloon", tag=tag))
    return (cx - r, cy - r, cx + r, cy + r)


def _draw_build_triad(sh: Sheet, x: float, y: float, title: str, up_label: str = "+Z_BUILD (LAYERS)",
                      fs: float = SHEET_FONT_MM, owner: str = "build_dir") -> Rect:
    """Compact print orientation triad for FDM polymer kits (>= 3.5 mm)."""
    L = 12.0
    sh.add(Line(x, y, x + L, y, layer=DIMS, style="medium", owner=owner))
    sh.add(arrowhead((x + L, y), (1.0, 0.0), owner, length=2.4, width=0.85))
    sh.add(Text(x + L + 2.4, y, "BED X", fs, bold=True, anchor="start", layer=TEXT, owner=owner, kind="label"))
    sh.add(Line(x, y, x, y + L, layer=DIMS, style="medium", owner=owner))
    sh.add(arrowhead((x, y + L), (0.0, 1.0), owner, length=2.4, width=0.85))
    sh.add(Text(x + 2.0, y + L + 3.0, up_label, fs, bold=True, anchor="start", layer=TEXT, owner=owner, kind="label"))
    dy_x, dy_y = L * 0.65, L * 0.55
    sh.add(Line(x, y, x + dy_x, y + dy_y, layer=DIMS, style="medium", owner=owner))
    sh.add(arrowhead((x + dy_x, y + dy_y), (dy_x, dy_y), owner, length=2.4, width=0.85))
    sh.add(Text(x + dy_x + 2.4, y + dy_y + 0.8, "BED Y", fs, bold=True, anchor="start", layer=TEXT, owner=owner, kind="label"))
    sh.add(Text(x, y - 4.8, title, fs, bold=True, anchor="start", layer=TEXT, owner=owner, kind="label"))
    return (x, y - 6.8, x + max(text_width(title, fs, True), L + 20.0), y + L + 5.5)


def _wrap_notes(notes: Sequence[str], max_w: float, fs: float = NOTE_FONT_MM) -> list[str]:
    out: list[str] = []
    for idx, raw in enumerate(notes, start=1):
        txt = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not txt:
            continue
        prefix = f"{idx}. "
        indent = "    "
        words = txt.split()
        cur = prefix
        first = True
        for w in words:
            cand = (cur + w) if cur.endswith(" ") else (cur + " " + w)
            if not first and text_width(cand, fs) > max_w:
                out.append(cur.rstrip())
                cur = indent + w
            else:
                cur = cand
                first = False
        if cur.strip():
            out.append(cur.rstrip())
    return out


# ===================================================================== Main Kit Sheet Drafter

def _choose_detail_scale(kit: KitGeometry, grid_w: float, grid_h: float, use_asymmetric_3: bool = False) -> float:
    """Pick the largest ISO 5455 standard scale that fits every piece's 3-view block cleanly."""
    n_pcs = len(kit.pieces)
    n_cols = 1 if (kit.is_z_stacked_plate and n_pcs == 2) else 2
    n_rows = max(1, math.ceil(n_pcs / n_cols))
    for sc in ISO_SCALES:
        if use_asymmetric_3 and n_pcs == 3:
            row_h_top = grid_h * 0.54
            row_h_bot = grid_h - row_h_top - 5.0
            # Check top row (pieces 0 & 1 side by side) and bottom row (piece 2 + Detail E)
            need_w0 = kit.pieces[0].v_plan.size[0] * sc + kit.pieces[0].v_end.size[0] * sc + 114.0
            need_w1 = kit.pieces[1].v_plan.size[0] * sc + kit.pieces[1].v_end.size[0] * sc + 74.0
            need_w2 = kit.pieces[2].v_plan.size[0] * sc + kit.pieces[2].v_end.size[0] * sc + 86.0
            need_h0 = kit.pieces[0].v_plan.size[1] * sc + kit.pieces[0].v_elev.size[1] * sc + 58.0
            need_h1 = kit.pieces[1].v_plan.size[1] * sc + kit.pieces[1].v_elev.size[1] * sc + 54.0
            need_h2 = kit.pieces[2].v_plan.size[1] * sc + kit.pieces[2].v_elev.size[1] * sc + 52.0
            if (need_w0 + need_w1 + 6.0 <= grid_w
                    and need_w2 + 106.0 <= grid_w
                    and max(need_h0, need_h1) <= row_h_top
                    and need_h2 <= row_h_bot):
                return sc
            continue
        cell_w = (grid_w - 6.0 * (n_cols - 1)) / n_cols
        cell_h = (grid_h - 6.0 * (n_rows - 1)) / n_rows
        fits_all = True
        for p in kit.pieces:
            pw, ph = p.v_plan.size
            ew, _ = p.v_end.size
            _, elh = p.v_elev.size
            pad_h = 68.0 if kit.is_z_stacked_plate else 54.0
            if (pw * sc + ew * sc + 78.0) > cell_w or (ph * sc + elh * sc + pad_h) > cell_h:
                fits_all = False
                break
        if fits_all:
            return sc
    return 1.0


def _piece_plan_corners(p: KitPiece, rect: Rect, sc: float) -> dict[str, tuple[float, float]]:
    """Derive exact extreme Plan view corner sheet coordinates directly from visible polylines."""
    v = p.v_plan
    bx0, by0 = v.bbox[0], v.bbox[1]
    vsh = [(rect[0] + (q[0] - bx0) * sc, rect[1] + (q[1] - by0) * sc)
           for pl in v.visible for q in pl]
    xs = [q[0] for q in vsh] or [rect[0], rect[2]]
    xmin, xmax = min(xs), max(xs)
    left_pts = [q for q in vsh if abs(q[0] - xmin) < 0.35]
    right_pts = [q for q in vsh if abs(q[0] - xmax) < 0.35]
    return {
        "l_top": max(left_pts, key=lambda q: q[1]) if left_pts else (rect[0], rect[3]),
        "l_bot": min(left_pts, key=lambda q: q[1]) if left_pts else (rect[0], rect[1]),
        "r_top": max(right_pts, key=lambda q: q[1]) if right_pts else (rect[2], rect[3]),
        "r_bot": min(right_pts, key=lambda q: q[1]) if right_pts else (rect[2], rect[1]),
    }


def _end_view_key_pts(p: KitPiece, rect: Rect, sc: float) -> dict[str, tuple[float, float]]:
    """Exact sheet coordinates of top-left, top-right, and apex (bottom) in Profile End View."""
    v = p.v_end
    bx0, by0 = v.bbox[0], v.bbox[1]
    vsh = [(rect[0] + (q[0] - bx0) * sc, rect[1] + (q[1] - by0) * sc)
           for pl in v.visible for q in pl]
    if not vsh:
        return {"top_l": (rect[0], rect[3]), "top_r": (rect[2], rect[3]),
                "bot_apex": (0.5 * (rect[0] + rect[2]), rect[1]),
                "inb_top_l": (rect[0], rect[3]), "inb_top_r": (rect[2], rect[3]),
                "inb_bot": (0.5 * (rect[0] + rect[2]), rect[1])}
    ymax = max(q[1] for q in vsh)
    pts_inb = [q for q in vsh if abs(q[0] - rect[0]) < 0.35 or abs(q[0] - rect[2]) < 0.35]
    inb_y_top = max((q[1] for q in pts_inb), default=ymax)
    return {
        "top_l": (rect[0], inb_y_top),
        "top_r": (rect[2], inb_y_top),
        "bot_apex": min(vsh, key=lambda q: q[1]),
    }


def _project_inb_profile_pts(
    p: KitPiece, v: View, rect: Rect, sc: float, spread_axis: int, *, unit: str = "mm",
) -> dict[str, tuple[float, float]]:
    """Exact sheet coords of the inboard end face triangle/rectangle vertices in view `v`."""
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.BRep import BRep_Tool

    bx0, by0 = v.bbox[0], v.bbox[1]
    pts_inb: list[tuple[float, float]] = []
    pts_out: list[tuple[float, float]] = []
    seen_inb: set[tuple[int, int]] = set()
    seen_out: set[tuple[int, int]] = set()
    sta_tol = 0.15 / (25.4 if str(unit).lower() in ("in", "inch", "inches") else 1.0)
    exp = TopExp_Explorer(p.solid_raw, TopAbs_VERTEX)
    to_v = getattr(TopoDS, "Vertex_s", TopoDS.Vertex)
    while exp.More():
        vt = to_v(exp.Current())
        gp = BRep_Tool.Pnt_s(vt)
        xyz = (float(gp.X()), float(gp.Y()), float(gp.Z()))
        u, w = v.project(xyz)
        sp = (rect[0] + (u - bx0) * sc, rect[1] + (w - by0) * sc)
        key = (round(sp[0] * 20), round(sp[1] * 20))
        if abs(xyz[spread_axis] - p.sta_inb) < sta_tol:
            if key not in seen_inb:
                seen_inb.add(key)
                pts_inb.append(sp)
        elif abs(xyz[spread_axis] - p.sta_out) < sta_tol:
            if key not in seen_out:
                seen_out.add(key)
                pts_out.append(sp)
        exp.Next()

    if not pts_inb:
        return {"top_l": (rect[0], rect[3]), "top_r": (rect[2], rect[3]),
                "apex": (0.5 * (rect[0] + rect[2]), rect[1]),
                "out_top_l": (rect[0], rect[3]), "out_top_r": (rect[2], rect[3]),
                "out_apex": (0.5 * (rect[0] + rect[2]), rect[1])}

    top_y = max(q[1] for q in pts_inb)
    top_pts = [q for q in pts_inb if abs(q[1] - top_y) < 0.25]
    apex = min(pts_inb, key=lambda q: q[1])
    out_top_y = max((q[1] for q in pts_out), default=top_y)
    out_top_pts = [q for q in pts_out if abs(q[1] - out_top_y) < 0.25] or top_pts
    out_apex = min(pts_out, key=lambda q: q[1]) if pts_out else apex
    return {
        "top_l": min(top_pts, key=lambda q: q[0]),
        "top_r": max(top_pts, key=lambda q: q[0]),
        "apex": apex,
        "out_top_l": min(out_top_pts, key=lambda q: q[0]),
        "out_top_r": max(out_top_pts, key=lambda q: q[0]),
        "out_apex": out_apex,
    }


def _draw_piece_block(
    sh: Sheet,
    p: KitPiece,
    kit: KitGeometry,
    box: Rect,
    sc: float,
    *,
    show_datums: bool = True,
    show_fcf: bool = True,
    show_wedge_angle: bool = True,
    add_detail_circle: str | None = None,
    balloons: dict[str, tuple[int, str]] | None = None,
) -> list[tuple[str, str, int | None, str | None]]:
    """Draw one discrete kit piece's aligned 3rd-angle view triple (Plan + Profile End + Elevation)
    with complete ASME Y14.5 dimensions and attached GD&T inside `box`.

    Returns list of ``(char_id_or_None, dim_text, balloon_no_or_None, view_name)``.
    """
    dim_records: list[tuple[str, str, int | None, str | None]] = []
    bx0, by0, bx1, by1 = box
    box_w, box_h = max(10.0, bx1 - bx0), max(10.0, by1 - by0)
    end_right = (kit.end_view_side == "right")

    is_wedge_gdt = bool(show_datums and show_fcf and p.wedge_angle_deg is not None and add_detail_circle is None)
    gap_x = (
        34.0 if kit.is_z_stacked_plate
        else (26.0 if show_datums else (22.0 if add_detail_circle is not None else 20.0))
    )
    gap_y = 25.0 if (show_datums and kit.is_z_stacked_plate) else (20.0 if show_datums else 16.0)
    top_pad = 27.0

    # Ensure views + dimension/callouts stay strictly inside `box` (shrink `sc` if needed)
    def _layout_fit(scale_cand: float):
        pw_c, ph_c = p.v_plan.size[0] * scale_cand, p.v_plan.size[1] * scale_cand
        ew_c, eh_c = p.v_end.size[0] * scale_cand, p.v_end.size[1] * scale_cand
        elw_c, elh_c = p.v_elev.size[0] * scale_cand, p.v_elev.size[1] * scale_cand
        det_r_c = (max(ew_c, eh_c) * 0.55 + 3.0) if add_detail_circle is not None else 0.0
        ch_off_c = 35.0 if is_wedge_gdt else (max(12.0, det_r_c - ew_c * 0.5 + 8.0) if add_detail_circle is not None else 12.0)
        tot_vw_c = pw_c + gap_x + ew_c
        n_left_c = (ch_off_c + 20.0) if not end_right else 28.0
        n_right_c = (ch_off_c + 20.0) if end_right else 28.0
        fits_w = (n_left_c + tot_vw_c + n_right_c) <= box_w + 1.0
        fits_h = (top_pad + ph_c + gap_y + elh_c + 14.0) <= box_h + 1.0
        return fits_w and fits_h, pw_c, ph_c, ew_c, eh_c, elw_c, elh_c, ch_off_c, tot_vw_c, n_left_c, n_right_c

    eff_sc = sc
    ok_fit, pw, ph, ew, eh, elw, elh, ch_off, tot_vw, need_left, need_right = _layout_fit(eff_sc)
    if not ok_fit:
        for cand_sc in sorted({*ISO_SCALES, 0.25, 0.02, 0.01}, reverse=True):
            if cand_sc < sc:
                tup = _layout_fit(cand_sc)
                eff_sc = cand_sc
                _, pw, ph, ew, eh, elw, elh, ch_off, tot_vw, need_left, need_right = tup
                if tup[0]:
                    break
        if eff_sc == sc:
            raw_w = max(1e-6, p.v_plan.size[0] + p.v_end.size[0])
            raw_h = max(1e-6, p.v_plan.size[1] + p.v_elev.size[1])
            ratio = min((box_w - gap_x - 48.0) / raw_w, (box_h - top_pad - gap_y - 14.0) / raw_h)
            if ratio > 0.01 and ratio < eff_sc:
                eff_sc = ratio
                _, pw, ph, ew, eh, elw, elh, ch_off, tot_vw, need_left, need_right = _layout_fit(eff_sc)
    sc = eff_sc

    avail_pad = max(0.0, box_w - tot_vw)
    left_pad = max(need_left, avail_pad * (0.24 if end_right else 0.68))
    if left_pad + tot_vw + need_right > box_w:
        left_pad = max(8.0, min(left_pad, box_w - tot_vw - need_right))
    if left_pad + tot_vw > box_w - 4.0:
        left_pad = max(2.0, 0.5 * (box_w - tot_vw))

    if end_right:
        plan_ox = bx0 + left_pad
        end_ox = plan_ox + pw + gap_x
    else:
        end_ox = bx0 + left_pad
        plan_ox = end_ox + ew + gap_x

    plan_oy = by1 - top_pad - ph
    end_oy = plan_oy  # EXACT 3rd-angle horizontal alignment with Plan!
    elev_ox = plan_ox  # EXACT 3rd-angle vertical alignment with Plan!
    elev_oy = max(by0 + 12.0, plan_oy - gap_y - elh)

    # Subtle item section title at top-left of block
    if kit.is_z_stacked_plate:
        sta_lo_s = f"{p.sta_inb:+.2f}"
        sta_hi_s = f"{p.sta_out:+.2f}"
    else:
        sta_lo_s = f"{p.sta_inb:+.1f}" if kit.handed_side else f"{p.sta_inb:.1f}"
        sta_hi_s = f"{p.sta_out:+.1f}" if kit.handed_side else f"{p.sta_out:.1f}"
    hdr = f"ITEM {p.code} ({p.label})  {kit.spread_axis_name} {sta_lo_s} TO {sta_hi_s}  —  SCALE {_scale_str(sc)}"
    sh.add(Text(bx0 + 2.0, by1 - 3.0, hdr, LABEL_FONT_MM, bold=True, anchor="start",
                layer=TEXT, owner=f"piece_{p.index}", kind="label"))
    sh.add(Line(bx0 + 2.0, by1 - 5.6, min(bx1 - 2.0, bx0 + 2.0 + text_width(hdr, LABEL_FONT_MM, True)),
                by1 - 5.6, layer=DIMS, style="thin", owner=f"piece_{p.index}"))

    r_plan = _draw_view(sh, p.v_plan, plan_ox, plan_oy, sc, draw_hidden=True, owner=f"view_p{p.index}")
    r_end = _draw_view(sh, p.v_end, end_ox, end_oy, sc, draw_hidden=True, owner=f"view_p{p.index}")
    r_elev = _draw_view(sh, p.v_elev, elev_ox, elev_oy, sc, draw_hidden=True, owner=f"view_p{p.index}")

    corners = _piece_plan_corners(p, r_plan, sc)
    inb_pts = (
        {"top_l": (r_end[0], r_end[3]), "top_r": (r_end[2], r_end[3]),
         "apex": (r_end[2], r_end[1]),
         "out_top_l": (r_end[0], r_end[3]), "out_top_r": (r_end[2], r_end[3]),
         "out_apex": (r_end[2], r_end[1])}
        if kit.is_z_stacked_plate
        else _project_inb_profile_pts(p, p.v_end, r_end, sc, kit.spread_axis)
    )
    bmap = balloons or {}

    def _maybe_balloon(key: str, bx: float, by: float, dim_txt: str, vname: str) -> None:
        idx_suffix = f"_{p.index}"
        base_key = key[:-len(idx_suffix)] if key.endswith(idx_suffix) else key
        resolved_key = key
        if resolved_key not in bmap:
            if f"{base_key}_{p.index}" in bmap:
                resolved_key = f"{base_key}_{p.index}"
            elif base_key in bmap and p.index == 1:
                resolved_key = base_key
            else:
                dim_records.append((None, dim_txt, None, vname))
                return
        if resolved_key in bmap:
            bno, cid = bmap[resolved_key]
            _draw_balloon(sh, bx, by, bno, cid)
            dim_records.append((cid, dim_txt, bno, vname))
        else:
            dim_records.append((None, dim_txt, None, vname))

    # 1. SPAN / PLAN LENGTH dimension above Plan View (balloon sits cleanly ABOVE text, clear of dim & ext lines!)
    plan_span_val = (p.plan_length_mm or p.span_mm) if kit.is_z_stacked_plate else p.span_mm
    span_lbl = _fmt_dim(plan_span_val)
    y_span_dim = r_plan[3] + 8.5
    rb_span = _dim_h(sh, r_plan[0], r_plan[2], corners["l_top"][1], corners["r_top"][1], y_span_dim,
                     span_lbl, text_side="left" if end_right else "right")
    _maybe_balloon(f"span_{p.index}", 0.5 * (rb_span[0] + rb_span[2]), y_span_dim + 6.4,
                   span_lbl, f"item_{p.code}_plan")

    # 2. INBOARD CHORD on the outboard side of Profile End View (outside Detail E circle / FCF bay!)
    ch_inb_lbl = _fmt_dim(p.chord_inb)
    if end_right:
        x_ch = r_end[2] + ch_off
        rb_ch = _dim_v(sh, inb_pts["apex"][1], inb_pts["top_r"][1], inb_pts["apex"][0], inb_pts["top_r"][0],
                       x_ch, ch_inb_lbl, text_pos="auto")
        _maybe_balloon(f"chord_{p.index}", rb_ch[2] + 5.6, 0.5 * (rb_ch[1] + rb_ch[3]),
                       ch_inb_lbl, f"item_{p.code}_end")
    else:
        x_ch = r_end[0] - ch_off
        rb_ch = _dim_v(sh, inb_pts["apex"][1], inb_pts["top_l"][1], inb_pts["apex"][0], inb_pts["top_l"][0],
                       x_ch, ch_inb_lbl, text_pos="auto")
        _maybe_balloon(f"chord_{p.index}", rb_ch[0] - 5.6, 0.5 * (rb_ch[1] + rb_ch[3]),
                       ch_inb_lbl, f"item_{p.code}_end")

    # 3. OUTBOARD / AFT WIDTH (REF) on the narrow tapered edge of Plan View (only when noticeably tapered > 0.15 mm)
    if abs(p.chord_inb - p.chord_out) >= 0.15:
        ch_out_lbl = f"({_fmt_dim(p.chord_out)})"
        if kit.is_z_stacked_plate:
            # Match chord_out strictly to whichever vertical Plan edge (left or right) actually spans chord_out
            # so a narrow aft width (e.g. 17.69 mm) is NEVER placed on the wider forward edge (e.g. 26.28 mm).
            l_span = corners["l_top"][1] - corners["l_bot"][1]
            r_span = corners["r_top"][1] - corners["r_bot"][1]
            if abs((r_span / sc) - p.chord_out) <= abs((l_span / sc) - p.chord_out):
                _dim_v(sh, corners["r_bot"][1], corners["r_top"][1], corners["r_bot"][0], corners["r_top"][0],
                       r_plan[2] + 15.0, ch_out_lbl,
                       text_pos="auto" if r_span >= 14.0 else "side_right")
            else:
                _dim_v(sh, corners["l_bot"][1], corners["l_top"][1], corners["l_bot"][0], corners["l_top"][0],
                       r_plan[0] - 12.0, ch_out_lbl,
                       text_pos="auto" if l_span >= 14.0 else "side_left")
        elif end_right:
            _dim_v(sh, corners["l_bot"][1], corners["l_top"][1], corners["l_bot"][0], corners["l_top"][0],
                   r_plan[0] - 12.0, ch_out_lbl,
                   text_pos="auto" if (corners["l_top"][1] - corners["l_bot"][1]) >= 14.0 else "side_left")
        else:
            _dim_v(sh, corners["r_bot"][1], corners["r_top"][1], corners["r_bot"][0], corners["r_top"][0],
                   r_plan[2] + 12.0, ch_out_lbl,
                   text_pos="auto" if (corners["r_top"][1] - corners["r_bot"][1]) >= 14.0 else "side_right")

    # 4. BASE HEIGHT (INBOARD) on Elevation View
    h_inb_lbl = _fmt_dim(p.height_inb)
    if end_right:
        x_h = r_elev[2] + 11.0
        tpos_h = "auto" if elh >= 13.5 else "side_right"
        rb_h = _dim_v(sh, r_elev[1], r_elev[3], r_elev[2], r_elev[2], x_h, h_inb_lbl, text_pos=tpos_h)
        _maybe_balloon(f"height_{p.index}", rb_h[2] + 5.6, 0.5 * (rb_h[1] + rb_h[3]),
                       h_inb_lbl, f"item_{p.code}_elev")
    else:
        x_h = r_elev[0] - 11.0
        tpos_h = "auto" if elh >= 13.5 else "side_left"
        rb_h = _dim_v(sh, r_elev[1], r_elev[3], r_elev[0], r_elev[0], x_h, h_inb_lbl, text_pos=tpos_h)
        _maybe_balloon(f"height_{p.index}", rb_h[0] - 5.6, 0.5 * (rb_h[1] + rb_h[3]),
                       h_inb_lbl, f"item_{p.code}_elev")

    # 5. OUTBOARD HEIGHT (REF) on opposite end of Elevation when tapered > 0.15 mm and legible
    if abs(p.height_inb - p.height_out) >= 0.15 and pw >= 35.0:
        h_out_lbl = f"({_fmt_dim(p.height_out)})"
        v_el = p.v_elev
        ex0, ey0 = v_el.bbox[0], v_el.bbox[1]
        el_pts = [(r_elev[0] + (q[0] - ex0) * sc, r_elev[1] + (q[1] - ey0) * sc) for pl in v_el.visible for q in pl]
        if end_right:
            lp = [q[1] for q in el_pts if abs(q[0] - r_elev[0]) < 0.5]
            if len(lp) >= 2:
                _dim_v(sh, min(lp), max(lp), r_elev[0], r_elev[0], r_elev[0] - 11.0, h_out_lbl,
                       text_pos="auto" if (max(lp) - min(lp)) >= 13.5 else "side_left")
        else:
            rp = [q[1] for q in el_pts if abs(q[0] - r_elev[2]) < 0.5]
            if len(rp) >= 2:
                _dim_v(sh, min(rp), max(rp), r_elev[2], r_elev[2], r_elev[2] + 11.0, h_out_lbl,
                       text_pos="auto" if (max(rp) - min(rp)) >= 13.5 else "side_right")

    # 6. TRAILING-EDGE SWEEP ANGLE (REF — controlled by 3D CAD STEP + Profile FCF -> INS-09 clean!)
    if p.aft_sweep_deg is not None and pw >= 60.0:
        if end_right:
            vx, vy = corners["r_bot"]
            ang_te = math.degrees(math.atan2(corners["l_bot"][1] - vy, corners["l_bot"][0] - vx))
            _dim_angle(sh, vx, vy, ang_te, 180.0, radius=min(42.0, pw * 0.55),
                       label=f"({abs(p.aft_sweep_deg):.1f}°)", r_start1=pw * 0.35, r_start2=2.0,
                       text_out_deg=180.0 + 9.0)
        else:
            vx, vy = corners["l_bot"]
            ang_te = math.degrees(math.atan2(corners["r_bot"][1] - vy, corners["r_bot"][0] - vx))
            _dim_angle(sh, vx, vy, 0.0, ang_te, radius=min(42.0, pw * 0.55),
                       label=f"({abs(p.aft_sweep_deg):.1f}°)", r_start1=2.0, r_start2=pw * 0.35,
                       text_out_deg=-9.0)

    # 7. WEDGE INCLUDED ANGLE (REF) on Profile End View only when no enlarged Detail E covers it
    if show_wedge_angle and p.wedge_angle_deg is not None and add_detail_circle is None and eh >= 44.0 and not show_fcf:
        ax_p, ay_p = inb_pts["apex"]
        ang_l = math.degrees(math.atan2(inb_pts["top_l"][1] - ay_p, inb_pts["top_l"][0] - ax_p))
        ang_r = math.degrees(math.atan2(inb_pts["top_r"][1] - ay_p, inb_pts["top_r"][0] - ax_p))
        a_lo, a_hi = min(ang_l, ang_r), max(ang_l, ang_r)
        out_deg = (a_hi - 180.0) + 18.0 if end_right else (a_lo - 180.0) - 18.0
        _dim_angle(sh, ax_p, ay_p, a_lo - 180.0, a_hi - 180.0, radius=14.0,
                   label=f"({p.wedge_angle_deg:.1f}°)", r_start1=1.5, r_start2=1.5,
                   text_out_deg=out_deg)

    # 8. ATTACHED ASME Y14.5 DATUMS & ATTACHED FEATURE CONTROL FRAMES (ZERO floating FCFs!)
    if show_datums and kit.is_z_stacked_plate:
        # Flat constant-thickness routed sandwich panel (legal ASME Y14.5-2018 5-DOF planar frame):
        #   - Primary Datum A on BROAD PLANAR SANDWICH FACE (bottom horizontal edge of Elevation View, 3 DOF)
        #   - Flatness [⏥ | 0.25] legally attached ONLY to that broad planar sandwich face (NEVER curved edge!)
        #   - Secondary Datum B on planar forward cut edge (left vertical edge of Plan View, 2 DOF)
        #   - Do NOT place a Feature-of-Size centerplane Datum C on a tapered/curved airfoil envelope
        #     (curved non-parallel flanks are not a Regular Feature of Size per ASME Y14.5-2018 §3.33 / §7.6).
        #   - Profile [⌓ | 0.40 | A | B] cleanly attached to routed perimeter in open Plan space!
        cx_da = 0.5 * (r_elev[0] + r_elev[2])
        _draw_datum(sh, cx_da, r_elev[1], "A", direction="down", stem=5.5, box_s=6.0)
        if show_fcf:
            fl_ax = r_elev[0] + 0.20 * (r_elev[2] - r_elev[0])
            fl_ay = r_elev[1]
            kx_fl = r_elev[0] - 2.0
            ky_fl = r_elev[1] - 13.0
            r_fl = _draw_fcf_leader(
                sh, fl_ax, fl_ay, kx_fl, ky_fl, ["⏥", "0.25"],
                sub_label="BROAD PLANAR FACE", h=6.0, side="right",
            )
            _maybe_balloon(f"flatness_{p.index}", r_fl[2] + 5.6, ky_fl, "⏥ 0.25", f"item_{p.code}_elev")

        # Secondary Datum B on planar forward end edge (left vertical edge of Plan View)
        bx_db = r_plan[0]
        by_ext_top = corners["l_bot"][1] - 1.4
        by_db = r_plan[1] - 8.5
        sh.add(Line(bx_db, by_ext_top, bx_db, by_db - 2.5, layer=DIMS, style="thin", owner="datum"))
        _draw_datum(sh, bx_db, by_db, "B", direction="left", stem=4.5, box_s=6.0)

        if show_fcf:
            # Profile [⌓ | 0.40 | A | B] snapped directly onto actual drawn bottom visible edge of Plan View,
            # routed cleanly into the open bay below Profile End View (zero crossing of Elevation View,
            # (chord_out) dimension, or 3.35 dim!)
            tx_t = r_plan[0] + 0.88 * (r_plan[2] - r_plan[0])
            ty_t = r_plan[1]
            vbx0, vby0 = p.v_plan.bbox[0], p.v_plan.bbox[1]
            pf_ax, pf_ay = tx_t, ty_t
            best_d2 = float("inf")
            for pl in p.v_plan.visible:
                pts_s = [(r_plan[0] + (q[0] - vbx0) * sc, r_plan[1] + (q[1] - vby0) * sc) for q in pl]
                for a_p, b_p in zip(pts_s, pts_s[1:]):
                    dx_s, dy_s = b_p[0] - a_p[0], b_p[1] - a_p[1]
                    l2 = dx_s * dx_s + dy_s * dy_s
                    t_s = 0.0 if l2 < 1e-12 else max(0.0, min(1.0, ((tx_t - a_p[0]) * dx_s + (ty_t - a_p[1]) * dy_s) / l2))
                    qx, qy = a_p[0] + t_s * dx_s, a_p[1] + t_s * dy_s
                    d2 = (qx - tx_t) ** 2 + (qy - ty_t) ** 2
                    if d2 < best_d2:
                        best_d2 = d2
                        pf_ax, pf_ay = qx, qy
            kx_pf = max(r_end[2] + 4.0, r_elev[2] + 36.0)
            ky_pf = r_plan[1] - 9.0
            r_pf = _draw_fcf_leader(
                sh, pf_ax, pf_ay, kx_pf, ky_pf,
                ["⌓", "0.40", "A", "B"],
                sub_label="ROUTED PERIMETER", h=6.0, side="right",
            )
            _maybe_balloon(f"profile_{p.index}", r_pf[2] + 5.6, ky_pf, "⌓ 0.40 A B", f"item_{p.code}_plan")
    elif show_datums:
        # Datum A + [⏥ | 0.25] on Plan View true edge view of forward planar bonding face F2!
        # Extend a thin collinear ASME extension line along F2 into the Plan-End gap (zero piercing
        # of foreshortened End View face, zero interference with the span dimension above Plan View).
        if end_right:
            p_start, p_end = corners["l_top"], corners["r_top"]
        else:
            p_start, p_end = corners["r_top"], corners["l_top"]
        dx_f = p_end[0] - p_start[0]
        dy_f = p_end[1] - p_start[1]
        flen = math.hypot(dx_f, dy_f) or 1.0
        ux_f, uy_f = dx_f / flen, dy_f / flen  # unit tangent along F2 into the Plan-End gap
        # Outward normal pointing strictly UP (away from solid)
        n1_f, n2_f = (-uy_f, ux_f), (uy_f, -ux_f)
        nx_f, ny_f = n1_f if n1_f[1] >= n2_f[1] else n2_f
        ext0 = (p_end[0] + 1.4 * ux_f, p_end[1] + 1.4 * uy_f)
        ext1 = (p_end[0] + 16.5 * ux_f, p_end[1] + 16.5 * uy_f)
        sh.add(Line(ext0[0], ext0[1], ext1[0], ext1[1], layer=DIMS, style="thin", owner="datum"))
        # Filled Datum A triangle sits 100% flush on the collinear F2 extension line
        da_pt = (p_end[0] + 6.5 * ux_f, p_end[1] + 6.5 * uy_f)
        _draw_datum_at_angle(sh, da_pt[0], da_pt[1], "A", (ux_f, uy_f), (nx_f, ny_f), stem=5.5, box_s=6.0)
        if show_fcf:
            # Flatness [⏥ | 0.25] legally attached via inclined leader onto the same F2 collinear ext line
            fl_pt = (p_end[0] + 13.0 * ux_f, p_end[1] + 13.0 * uy_f)
            kx_f = p_end[0] + (19.0 if end_right else -19.0)
            ky_f = r_plan[3] + 8.5
            r_fl = _draw_fcf_leader(
                sh, fl_pt[0], fl_pt[1], kx_f, ky_f, ["⏥", "0.25"],
                h=6.0, side="right" if end_right else "left",
            )
            if end_right:
                _maybe_balloon(f"flatness_{p.index}", r_fl[2] + 5.6, ky_f, "⏥ 0.25", f"item_{p.code}_plan")
            else:
                _maybe_balloon(f"flatness_{p.index}", r_fl[0] - 5.6, ky_f, "⏥ 0.25", f"item_{p.code}_plan")

        # Datum B on extension line dropping cleanly from inboard planar end face F3 into Plan-Elevation gap!
        if end_right:
            bx_db = r_plan[2]
            by_ext_top = corners["r_bot"][1] - 1.4
            by_db = r_plan[1] - 8.5
            sh.add(Line(bx_db, by_ext_top, bx_db, by_db - 2.5, layer=DIMS, style="thin", owner="datum"))
            _draw_datum(sh, bx_db, by_db, "B", direction="right", stem=4.5, box_s=6.0)
        else:
            bx_db = r_plan[0]
            by_ext_top = corners["l_bot"][1] - 1.4
            by_db = r_plan[1] - 8.5
            sh.add(Line(bx_db, by_ext_top, bx_db, by_db - 2.5, layer=DIMS, style="thin", owner="datum"))
            _draw_datum(sh, bx_db, by_db, "B", direction="left", stem=4.5, box_s=6.0)

        if p.wedge_angle_deg is not None:
            # Wedge / airfoil kit: Elevation bottom is a sharp 1D edge, NOT a functional plane.
            # Establish Datum C cleanly on the lower airfoil bonding surface F1 (End View outer profile,
            # matching print-bed & lower-skin contact), paired with form-only [⌓ | 0.25] (zero self-ref),
            # and apply [⌓ | 0.40 | A | B | C] exclusively to the upper airfoil surface F0!
            low_side = "right" if end_right else "left"
            up_side = "left" if end_right else "right"
            low_top = inb_pts["top_r"] if low_side == "right" else inb_pts["top_l"]
            up_top = inb_pts["top_l"] if up_side == "left" else inb_pts["top_r"]

            # Datum C flush on outer visible profile of lower airfoil face F1 (t=0.65)
            dc_pt, dc_tan, dc_nrm = _sample_profile_curve(p.v_end, r_end, sc, inb_pts["apex"], low_top, low_side, 0.65)
            _draw_datum_at_angle(sh, dc_pt[0], dc_pt[1], "C", dc_tan, dc_nrm, stem=5.5, box_s=6.0)

            if show_fcf and add_detail_circle is None:
                # Form-only profile [⌓ | 0.25] on lower airfoil face F1 (t=0.28, inside open chord bay!)
                lf_pt, _, _ = _sample_profile_curve(p.v_end, r_end, sc, inb_pts["apex"], low_top, low_side, 0.28)
                kx_l = lf_pt[0] + (5.5 if low_side == "right" else -5.5)
                ky_l = lf_pt[1] - 0.8
                fw_l, _ = _measure_fcf(["⌓", "0.25"], h=6.0)
                _draw_fcf_leader(
                    sh, lf_pt[0], lf_pt[1], kx_l, ky_l, ["⌓", "0.25"],
                    sub_label="LOWER AIRFOIL", h=6.0, side=low_side,
                )
                # Place balloon snugly beside the [⌓ | 0.25] box (clear above LOWER AIRFOIL sub-label!)
                if low_side == "right":
                    _maybe_balloon(f"lower_profile_{p.index}", kx_l + 4.0 + fw_l + 5.2, ky_l + 0.8, "⌓ 0.25", f"item_{p.code}_end")
                else:
                    _maybe_balloon(f"lower_profile_{p.index}", kx_l - 4.0 - fw_l - 5.2, ky_l + 0.8, "⌓ 0.25", f"item_{p.code}_end")

                # Surface profile [⌓ | 0.40 | A | B | C] on UPPER airfoil face F0 ONLY (zero self-ref!)
                uf_pt, _, _ = _sample_profile_curve(p.v_end, r_end, sc, inb_pts["apex"], up_top, up_side, 0.24)
                if up_side == "left":
                    kx_p = min(uf_pt[0] - 2.0, inb_pts["apex"][0] - 3.5)
                    ky_p = r_end[1] - 10.5
                    r_pf = _draw_fcf_leader(
                        sh, uf_pt[0], uf_pt[1], kx_p, ky_p, ["⌓", "0.40", "A", "B", "C"],
                        sub_label="UPPER AIRFOIL", side="right",
                    )
                    _maybe_balloon(f"profile_{p.index}", r_pf[2] + 5.6, ky_p, "⌓ 0.40 A B C", f"item_{p.code}_end")
                else:
                    kx_p = max(uf_pt[0] + 2.0, inb_pts["apex"][0] + 3.5)
                    ky_p = r_end[1] - 10.5
                    r_pf = _draw_fcf_leader(
                        sh, uf_pt[0], uf_pt[1], kx_p, ky_p, ["⌓", "0.40", "A", "B", "C"],
                        sub_label="UPPER AIRFOIL", side="left",
                    )
                    _maybe_balloon(f"profile_{p.index}", r_pf[0] - 5.6, ky_p, "⌓ 0.40 A B C", f"item_{p.code}_end")
        else:
            # Prismatic flat-bottom kit: bottom of Elevation View is a planar seating face -> Datum C valid here
            cx_dc = 0.5 * (r_elev[0] + r_elev[2])
            cy_dc = r_elev[1]
            _draw_datum(sh, cx_dc, cy_dc, "C", direction="down", stem=5.5, box_s=6.0)
            if show_fcf and add_detail_circle is None:
                t_pf = 0.24
                if end_right:
                    mid_x = (1.0 - t_pf) * inb_pts["apex"][0] + t_pf * inb_pts["top_l"][0]
                    mid_y = (1.0 - t_pf) * inb_pts["apex"][1] + t_pf * inb_pts["top_l"][1]
                    kx_p = min(mid_x - 2.0, inb_pts["apex"][0] - 3.5)
                    ky_p = r_end[1] - 10.5
                    r_pf = _draw_fcf_leader(sh, mid_x, mid_y, kx_p, ky_p, ["⌓", "0.40", "A", "B", "C"],
                                            sub_label="TOP SURFACE", side="right")
                    _maybe_balloon(f"profile_{p.index}", r_pf[2] + 5.6, ky_p, "⌓ 0.40 A B C", f"item_{p.code}_end")
                else:
                    mid_x = (1.0 - t_pf) * inb_pts["apex"][0] + t_pf * inb_pts["top_r"][0]
                    mid_y = (1.0 - t_pf) * inb_pts["apex"][1] + t_pf * inb_pts["top_r"][1]
                    kx_p = max(mid_x + 2.0, inb_pts["apex"][0] + 3.5)
                    ky_p = r_end[1] - 10.5
                    r_pf = _draw_fcf_leader(sh, mid_x, mid_y, kx_p, ky_p, ["⌓", "0.40", "A", "B", "C"],
                                            sub_label="TOP SURFACE", side="left")
                    _maybe_balloon(f"profile_{p.index}", r_pf[0] - 5.6, ky_p, "⌓ 0.40 A B C", f"item_{p.code}_end")

    # 9. Detail Callout Circle E (cleanly around thin piece's Profile End View, clear of all dims!)
    if add_detail_circle is not None:
        dcx = 0.5 * (r_end[0] + r_end[2])
        dcy = 0.5 * (r_end[1] + r_end[3])
        dr = max(ew, eh) * 0.55 + 3.0
        sh.add(Circle(dcx, dcy, dr, layer=DIMS, style="hidden", owner="detail"))
        lx = dcx
        ly = dcy + dr + 4.0
        sh.add(Text(lx, ly, f"DETAIL {add_detail_circle}", LABEL_FONT_MM, bold=True, anchor="middle",
                    layer=TEXT, owner="detail", kind="label"))

    return dim_records


def _draw_enlarged_end_detail(
    sh: Sheet, p: KitPiece, kit: KitGeometry, box: Rect, letter: str, det_sc: float,
) -> None:
    """Draw enlarged orthographic End View DETAIL E (e.g. SCALE 5:1) for thin wedge sections."""
    bx0, by0, bx1, by1 = box
    ew, eh = p.v_end.size[0] * det_sc, p.v_end.size[1] * det_sc
    hdr = f"DETAIL {letter} — ITEM {p.code} END VIEW  (SCALE {_scale_str(det_sc)})"
    sh.add(Text(bx0 + 2.0, by1 - 3.0, hdr, LABEL_FONT_MM, bold=True, anchor="start",
                layer=TEXT, owner="detail", kind="label"))
    sh.add(Line(bx0 + 2.0, by1 - 5.6, min(bx1 - 2.0, bx0 + 2.0 + text_width(hdr, LABEL_FONT_MM, True)),
                by1 - 5.6, layer=DIMS, style="thin", owner="detail"))

    ox = bx0 + max(54.0, (bx1 - bx0 - ew) * 0.58)
    oy = by0 + max(24.0, (by1 - by0 - eh - 18.0) * 0.48)
    r_det = _draw_view(sh, p.v_end, ox, oy, det_sc, draw_hidden=True, owner="detail")
    pts = _project_inb_profile_pts(p, p.v_end, r_det, det_sc, kit.spread_axis)

    # Top base height (e.g. 3.71 mm -> 18.6 mm drawn!)
    _dim_h(sh, pts["top_l"][0], pts["top_r"][0], pts["top_l"][1], pts["top_r"][1],
           r_det[3] + 8.5, f"({_fmt_dim(p.height_inb)})", text_side="right")

    # Right chord (e.g. 13.00 mm -> 65.0 mm drawn!)
    _dim_v(sh, pts["apex"][1], pts["top_r"][1], pts["apex"][0], pts["top_r"][0],
           r_det[2] + 12.0, f"({_fmt_dim(p.chord_inb)})", text_pos="auto")

    # Wedge included angle (REF) & practical FDM tip callout anchored directly at the TE tip vertex!
    if p.wedge_angle_deg is not None:
        ax_p, ay_p = pts["apex"]
        ang_l = math.degrees(math.atan2(pts["top_l"][1] - ay_p, pts["top_l"][0] - ax_p))
        ang_r = math.degrees(math.atan2(pts["top_r"][1] - ay_p, pts["top_r"][0] - ax_p))
        a_lo, a_hi = min(ang_l, ang_r), max(ang_l, ang_r)
        same_ang = (
            len(kit.pieces) > 1
            and all(q.wedge_angle_deg is not None and abs(q.wedge_angle_deg - p.wedge_angle_deg) < 0.5 for q in kit.pieces)
        )
        ang_lbl = f"({p.wedge_angle_deg:.1f}°) TYP" if same_ang else f"({p.wedge_angle_deg:.1f}°)"
        _dim_angle(sh, ax_p, ay_p, a_lo - 180.0, a_hi - 180.0, radius=13.5,
                   label=ang_lbl, r_start1=1.5, r_start2=1.5,
                   text_out_deg=(a_hi - 180.0) + 18.0)

        # Anchor arrowhead directly to the sharp trailing-edge tip vertex (ax_p, ay_p)
        _draw_leader_text(
            sh, ax_p, ay_p, r_det[0] - 8.5, ay_p + 14.0,
            ["TE KNIFE EDGE:", "PRINT 0.4-0.6 mm TIP", "FAIR ON ASSY"],
            fs=SHEET_FONT_MM, owner="detail",
        )


def _draw_kit_schedule_table(
    sh: Sheet, kit: KitGeometry, x0: float, y_top: float, width: float, max_height: float | None = None,
) -> Rect:
    """ASME Y14.34-style Kit Piece Schedule table (>= 3.50 mm font, zero truncation)."""
    own = "kittable"
    dim_hdr = "CHORD (X) x WIDTH (Y) x THK (Z)" if kit.is_z_stacked_plate else "SPAN x CHORD x H"
    base_cols = [
        ("ITEM", 18.0, "middle"),
        (f"{kit.spread_axis_name} STA (mm)", 52.0, "middle"),
        (dim_hdr, 64.0, "middle"),
        ("VOL", 22.0, "middle"),
        ("MASS EST", 24.0, "middle"),
        ("QTY", max(14.0, width - 180.0), "middle"),
    ]
    if width >= 194.0:
        cols = base_cols
    else:
        col_scale = max(60.0, width) / 194.0
        cols = [(nm, cw * col_scale, anc) for nm, cw, anc in base_cols]
    x1 = x0 + sum(c[1] for c in cols)
    hdr_h, col_h, row_h, foot_h = 7.0, 6.8, 7.0, 7.2
    shown_pieces = list(kit.pieces)
    if max_height is not None and max_height > hdr_h + col_h + foot_h + 6.0:
        avail_rows_h = max_height - hdr_h - col_h - foot_h
        if len(shown_pieces) * row_h > avail_rows_h:
            row_h = max(4.8, avail_rows_h / max(1, len(shown_pieces)))
            max_rows = max(1, int(avail_rows_h // row_h))
            shown_pieces = shown_pieces[:max_rows]
    tot_h = hdr_h + col_h + len(shown_pieces) * row_h + foot_h
    y0 = y_top - tot_h

    sh.add(Poly([(x0, y0), (x1, y0), (x1, y_top), (x0, y_top)],
                layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=own))
    sh.add(Poly([(x0, y_top - hdr_h), (x1, y_top - hdr_h), (x1, y_top), (x0, y_top)],
                layer=VISIBLE, style="thin", fill_rgb=(0.94, 0.95, 0.97), stroke=False, owner=own))
    side_tag = f" ({kit.handed_side})" if kit.handed_side else ""
    t_str = f"KIT PIECE SCHEDULE{side_tag}  [mm / mm³ / g]"
    sh.add(Text(0.5 * (x0 + x1), y_top - hdr_h / 2.0, t_str, TABLE_FONT_MM, bold=True,
                anchor="middle", layer=TEXT, owner=own, kind="label"))
    y = y_top - hdr_h
    sh.add(Line(x0, y, x1, y, layer=BORDER, style="medium", owner=own))

    y_next = y - col_h
    cx = x0
    for cname, cw, _ in cols:
        sh.add(Text(cx + cw / 2.0, 0.5 * (y + y_next), cname, TABLE_FONT_MM, bold=True,
                    anchor="middle", layer=TEXT, owner=own, kind="label"))
        cx += cw
    sh.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="medium", owner=own))
    y = y_next

    eq_vol = (
        len(kit.pieces) >= 2
        and max(abs(p.volume_mm3 - kit.pieces[0].volume_mm3) for p in kit.pieces) < 1.0
    )
    for p in shown_pieces:
        y_next = y - row_h
        if kit.is_z_stacked_plate:
            s_lo = f"{p.sta_inb:+.2f}"
            s_hi = f"{p.sta_out:+.2f}"
            sta_txt = f"{s_lo}..{s_hi}"
            env_txt = f"{(p.plan_length_mm or p.span_mm):.1f} x {p.chord_inb:.1f} x {_fmt_dim(p.height_inb)}"
        else:
            s_lo = f"{p.sta_inb:+.1f}" if kit.handed_side else f"{p.sta_inb:.1f}"
            s_hi = f"{p.sta_out:+.1f}" if kit.handed_side else f"{p.sta_out:.1f}"
            sta_txt = f"{s_lo}..{s_hi}"
            env_txt = f"{p.span_mm:.1f} x {p.chord_inb:.1f} x {p.height_inb:.1f}"
        vol_txt = f"{p.volume_mm3:.0f}"
        m_txt = f"{p.mass_g:.2f}" if (p.mass_g < 1.0 or (kit.is_z_stacked_plate and eq_vol)) else f"{p.mass_g:.1f}"
        vals = [p.code, sta_txt, env_txt, vol_txt, m_txt, "1"]
        cx = x0
        for (_, cw, anc), val in zip(cols, vals):
            tx = cx + cw / 2.0 if anc == "middle" else cx + 1.5
            sh.add(Text(tx, 0.5 * (y + y_next), val, TABLE_FONT_MM, anchor=anc,
                        layer=TEXT, owner=own, kind="label"))
            cx += cw
        sh.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="thin", owner=own))
        y = y_next

    # Vertical column dividers
    cx = x0
    for _, cw, _ in cols[:-1]:
        cx += cw
        sh.add(Line(cx, y, cx, y_top - hdr_h, layer=BORDER, style="thin", owner=own))

    # Footer totals row (no hardcoded note number — always accurate!)
    sh.add(Poly([(x0, y0), (x1, y0), (x1, y), (x0, y)],
                layer=VISIBLE, style="thin", fill_rgb=(0.97, 0.97, 0.96), stroke=False, owner=own))
    foot_txt = (f"TOTAL ({len(kit.pieces)} PCS): VOL {kit.total_vol_mm3:.0f} mm³ | "
                f"CAD/BOM {kit.total_mass_g:.1f} g (ESTIMATE)")
    sh.add(Text(x0 + 2.0, 0.5 * (y0 + y), foot_txt, TABLE_FONT_MM, bold=True,
                anchor="start", layer=TEXT, owner=own, kind="label"))
    sh.add(Poly([(x0, y0), (x1, y0), (x1, y_top), (x0, y_top)],
                layer=BORDER, style="medium", closed=True, owner=own))
    return (x0, y0, x1, y_top)


def _choose_arr_scale(kit: KitGeometry, w_box: float, h_box: float) -> float | None:
    aw, ah = kit.v_arr.size
    for sc in (0.5, 0.25, 0.2, 0.1, 0.05, 0.02, 0.01):
        if aw * sc <= w_box - 26.0 and ah * sc <= h_box - 44.0:
            return sc
    return None


def _axis_vector_label(vec: np.ndarray, *, role: str) -> str:
    """Format unit view-axis vector cleanly into coordinate triad label."""
    k = int(np.argmax(np.abs(vec)))
    ax_c = "XYZ"[k]
    sgn = "+" if float(vec[k]) >= 0.0 else "-"
    if role == "h":
        return f"{sgn}{ax_c}"
    if ax_c == "X" and sgn == "-":
        return "FWD (-X)"
    return f"{sgn}{ax_c}"


def _draw_installed_arrangement(sh: Sheet, kit: KitGeometry, box: Rect) -> float | None:
    """Reference view showing the relative installed positions of all discrete pieces,
    gap cut-back zones, item leaders (strictly inside box!), and (REF) overall span."""
    bx0, by0, bx1, by1 = box
    w_box, h_box = bx1 - bx0, by1 - by0
    v = kit.v_arr
    aw, ah = v.size
    arr_sc = _choose_arr_scale(kit, w_box, h_box)

    sh.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                layer=BORDER, style="thin", closed=True, owner="arrange"))
    if arr_sc is None:
        sh.add(Text(0.5 * (bx0 + bx1), 0.5 * (by0 + by1),
                    "INSTALLED ARRANGEMENT OMITTED (DOES NOT FIT BAY)",
                    LABEL_FONT_MM, bold=True, anchor="middle", layer=TEXT, owner="arrange", kind="label"))
        return None
    side_str = f" — {kit.handed_side}" if kit.handed_side else ""
    view_tag = "X-Z ELEV" if kit.is_z_stacked_plate else "REF"
    hdr = (
        f"INSTALLED ARRANGEMENT ({view_tag}{side_str}) — SCALE {_scale_str(arr_sc)}"
        if kit.is_z_stacked_plate
        else f"INSTALLED ARRANGEMENT (REF{side_str}) — SCALE {_scale_str(arr_sc)}"
    )
    sh.add(Text(0.5 * (bx0 + bx1), by1 - 4.8, hdr, LABEL_FONT_MM, bold=True,
                anchor="middle", layer=TEXT, owner="arrange", kind="label"))

    if kit.is_z_stacked_plate:
        # Vertically Z-stacked pieces in X-Z elevation: center slightly left to leave clean right leader bay
        ox = bx0 + max(42.0, 0.42 * (w_box - aw * arr_sc))
        oy = by0 + 18.0 + max(0.0, (h_box - 34.0 - ah * arr_sc) * 0.5)
        vbx0, vby0 = v.bbox[0], v.bbox[1]
        for gi, (glo, ghi) in enumerate(kit.gaps):
            gy0 = oy + (glo - vby0) * arr_sc
            gy1 = oy + (ghi - vby0) * arr_sc
            if gy1 - gy0 > 6.0:
                sh.add(Poly([(ox - 2.0, gy0), (ox + aw * arr_sc + 2.0, gy0),
                             (ox + aw * arr_sc + 2.0, gy1), (ox - 2.0, gy1)],
                            layer=VISIBLE, style="thin", fill_rgb=(0.95, 0.96, 0.98),
                            stroke=False, owner="arrange"))
                sh.add(Text(ox + aw * arr_sc * 0.5, 0.5 * (gy0 + gy1),
                            f"GAP {gi + 1} ({ghi - glo:.1f})",
                            LABEL_FONT_MM, anchor="middle", layer=TEXT, owner="arrange", kind="label"))

        r_arr = _draw_view(sh, v, ox, oy, arr_sc, draw_hidden=False, owner="arrange")
        # Overall vertical Z span (REF) on left of X-Z elevation
        _dim_v(sh, r_arr[1], r_arr[3], r_arr[0], r_arr[0], r_arr[0] - 12.0,
               f"({kit.overall_span_mm:.1f}) REF", text_pos="auto")

        # Horizontal leaders strictly to the right of each Z-stacked shelf (zero collision, zero off-page!)
        placed_ys: list[float] = []
        for p in kit.pieces:
            c3d = (
                p.bbox_max[0],
                0.5 * (p.bbox_min[1] + p.bbox_max[1]),
                0.5 * (p.bbox_min[2] + p.bbox_max[2]),
            )
            u_p, w_p = v.project(c3d)
            px = max(r_arr[0], min(r_arr[2], ox + (u_p - vbx0) * arr_sc))
            py = max(r_arr[1], min(r_arr[3], oy + (w_p - vby0) * arr_sc))
            ky = py
            for prev_y in placed_ys:
                if abs(ky - prev_y) < 8.0:
                    ky = prev_y + 8.0
            ky = max(by0 + 6.0, min(by1 - 12.0, ky))
            placed_ys.append(ky)
            kx = min(bx1 - 46.0, r_arr[2] + 9.0)
            _draw_leader_text(sh, px, py, kx, ky, [f"ITEM {p.code} ({p.label.split()[0]})"],
                              fs=SHEET_FONT_MM, owner="arrange")

        # Coordinate triad driven dynamically from arrangement view axes
        ax_x0, ax_y0 = bx0 + 8.0, by0 + 6.0
        sh.add(Line(ax_x0, ax_y0, ax_x0 + 14.0, ax_y0, layer=DIMS, style="thin", owner="arrange"))
        sh.add(arrowhead((ax_x0 + 14.0, ax_y0), (1.0, 0.0), "arrange", length=2.2, width=0.8))
        sh.add(Text(ax_x0 + 16.0, ax_y0, f"{_axis_vector_label(v.xdir, role='h')} (SPAN)", SHEET_FONT_MM, anchor="start",
                    layer=TEXT, owner="arrange", kind="label"))
        sh.add(Line(ax_x0, ax_y0, ax_x0, ax_y0 + 10.0, layer=DIMS, style="thin", owner="arrange"))
        sh.add(arrowhead((ax_x0, ax_y0 + 10.0), (0.0, 1.0), "arrange", length=2.2, width=0.8))
        sh.add(Text(ax_x0 + 2.5, ax_y0 + 10.5, f"{_axis_vector_label(v.ydir, role='v')} (UP)", SHEET_FONT_MM, anchor="start",
                    layer=TEXT, owner="arrange", kind="label"))
        return arr_sc

    ox = bx0 + 0.5 * (w_box - aw * arr_sc)
    oy = by0 + 24.0 + max(0.0, (h_box - 48.0 - ah * arr_sc) * 0.5)

    # Lightly shade empty gap zones (e.g. elevon cut-backs) BEFORE drawing visible pieces
    vbx0, vby0 = v.bbox[0], v.bbox[1]
    for gi, (glo, ghi) in enumerate(kit.gaps):
        gx0 = ox + (glo - vbx0) * arr_sc
        gx1 = ox + (ghi - vbx0) * arr_sc
        if gx1 - gx0 > 6.0:
            sh.add(Poly([(gx0, oy - 2.0), (gx1, oy - 2.0), (gx1, oy + ah * arr_sc + 2.0), (gx0, oy + ah * arr_sc + 2.0)],
                        layer=VISIBLE, style="thin", fill_rgb=(0.95, 0.96, 0.98), stroke=False, owner="arrange"))
            sh.add(Text(0.5 * (gx0 + gx1), oy + ah * arr_sc * 0.5, f"GAP {gi + 1} ({ghi - glo:.0f})",
                        LABEL_FONT_MM, anchor="middle", layer=TEXT, owner="arrange", kind="label"))

    r_arr = _draw_view(sh, v, ox, oy, arr_sc, draw_hidden=False, owner="arrange")

    # Overall (REF) span dimension ABOVE arrangement (short ext lines at outer ends only!)
    _dim_h(sh, r_arr[0], r_arr[2], r_arr[3], r_arr[3], r_arr[3] + 8.5,
           f"({kit.overall_span_mm:.1f}) REF")

    # Leader callouts pointing strictly INWARD inside box (zero frame/border overflow!)
    mid_x = 0.5 * (bx0 + bx1)
    vis_sheet_segs: list[tuple[float, float, float, float]] = []
    for pl in v.visible:
        for a, b in zip(pl, pl[1:]):
            vis_sheet_segs.append((
                ox + (a[0] - vbx0) * arr_sc,
                oy + (a[1] - vby0) * arr_sc,
                ox + (b[0] - vbx0) * arr_sc,
                oy + (b[1] - vby0) * arr_sc,
            ))
    for p in kit.pieces:
        if kit.spread_axis == 1:
            c3d = (
                p.bbox_max[0],
                0.5 * (p.bbox_min[1] + p.bbox_max[1]),
                0.5 * (p.bbox_min[2] + p.bbox_max[2]),
            )
        else:
            c3d = (
                0.5 * (p.bbox_min[0] + p.bbox_max[0]),
                0.5 * (p.bbox_min[1] + p.bbox_max[1]),
                0.5 * (p.bbox_min[2] + p.bbox_max[2]),
            )
        up, wp = v.project(c3d)
        px = max(r_arr[0], min(r_arr[2], ox + (up - vbx0) * arr_sc))
        py = max(r_arr[1], min(r_arr[3], oy + (wp - vby0) * arr_sc))
        # Snap leader tip directly onto the nearest projected visible edge of this piece
        best_d2 = float("inf")
        snap_pt = (px, py)
        for x1, y1, x2, y2 in vis_sheet_segs:
            dx, dy = x2 - x1, y2 - y1
            l2 = dx * dx + dy * dy
            t = 0.0 if l2 < 1e-12 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
            qx, qy = x1 + t * dx, y1 + t * dy
            d2 = (qx - px) ** 2 + (qy - py) ** 2
            if d2 < best_d2:
                best_d2 = d2
                snap_pt = (qx, qy)
        if best_d2 <= 9.0:
            px, py = snap_pt
        # Leftmost piece -> point RIGHT (inward); rightmost piece -> point LEFT (inward); center -> point RIGHT
        go_right = (px <= mid_x + 4.0)
        kx = px + (8.0 if go_right else -8.0)
        ky = oy - 10.5
        _draw_leader_text(sh, px, py, kx, ky, [f"ITEM {p.code}"], fs=SHEET_FONT_MM, owner="arrange")

    # Coordinate direction triad driven dynamically from view axes
    ax_x0, ax_y0 = bx0 + 8.0, by0 + 6.0
    sh.add(Line(ax_x0, ax_y0, ax_x0 + 14.0, ax_y0, layer=DIMS, style="thin", owner="arrange"))
    sh.add(arrowhead((ax_x0 + 14.0, ax_y0), (1.0, 0.0), "arrange", length=2.2, width=0.8))
    sh.add(Text(ax_x0 + 16.0, ax_y0, f"+{kit.spread_axis_name}", SHEET_FONT_MM, anchor="start",
                layer=TEXT, owner="arrange", kind="label"))
    sh.add(Line(ax_x0, ax_y0, ax_x0, ax_y0 + 10.0, layer=DIMS, style="thin", owner="arrange"))
    sh.add(arrowhead((ax_x0, ax_y0 + 10.0), (0.0, 1.0), "arrange", length=2.2, width=0.8))
    v_lbl = _axis_vector_label(kit.V, role="v")
    sh.add(Text(ax_x0 + 2.5, ax_y0 + 10.5, v_lbl,
                SHEET_FONT_MM, anchor="start", layer=TEXT, owner="arrange", kind="label"))
    return arr_sc


def _draw_composite_warp_block(
    sh: Sheet, x0: float, y0: float, width: float,
    warp_label: str = "0° WARP (SHELF +X, ±3°)",
    ply_lines: Sequence[str] = (),
    fs: float = LABEL_FONT_MM,
) -> Rect:
    """Compact composite ``0° WARP`` reference arrow + ply schedule box for routed sandwich kits."""
    own = "composite_warp"
    lh = fs * 1.32
    h_box = 14.5 + len(ply_lines) * lh
    x1, y1 = x0 + width, y0 + h_box
    sh.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                layer=BORDER, style="thin", closed=True, fill_rgb=(0.96, 0.99, 0.96), stroke=True, owner=own))
    # Warp arrow across top row
    ay = y1 - 5.5
    ax0, ax1 = x0 + 4.5, x0 + 36.0
    w_rgb = (0.08, 0.42, 0.18)
    sh.add(Line(ax0, ay, ax1, ay, layer=VISIBLE, style="visible", stroke_rgb=w_rgb, owner=own))
    sh.add(Line(ax0, ay - 2.0, ax0, ay + 2.0, layer=VISIBLE, style="medium", stroke_rgb=w_rgb, owner=own))
    ah = arrowhead((ax1, ay), (1.0, 0.0), own, length=3.2, width=1.3)
    ah.stroke_rgb = w_rgb
    sh.add(ah)
    sh.add(Text(ax1 + 3.5, ay, warp_label, fs, bold=True, anchor="start", layer=TEXT, owner=own, kind="label"))
    yc = ay - 5.5
    for ln in ply_lines:
        sh.add(Text(x0 + 3.5, yc, ln, fs, anchor="start", layer=TEXT, owner=own, kind="label"))
        yc -= lh
    return (x0, y0, x1, y1)


def _resolve_bed_dims_mm(part: PartInput, opts: dict) -> tuple[float, float, float] | None:
    """Resolve printer bed max (X, Y, Z) in mm from options or PrintSpec, or None if unconfigured."""
    raw = opts.get("bed_max_mm") or opts.get("bed_mm")
    if raw is None:
        ps = opts.get("print_spec") or getattr(part, "print_spec", None)
        raw = getattr(ps, "bed_max_mm", None) if ps is not None else None
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return (v, v, v) if v > 0 else None
    vals = [float(x) for x in raw]
    if len(vals) >= 3 and all(v > 0 for v in vals[:3]):
        return (vals[0], vals[1], vals[2])
    if len(vals) == 2 and all(v > 0 for v in vals):
        return (vals[0], vals[1], max(vals))
    return None


def _build_kit_notes(
    part: PartInput,
    kit: KitGeometry,
    step_name: str,
    family: str | None,
    extra_notes: Sequence[str] | None,
    bed_mm: float | tuple[float, float, float] | None = None,
) -> list[str]:
    """Assemble clean ASME Y14.100 numbered notes (General first, Specific next; TOL-08 & TBN-03 clean!)."""
    is_print = (family == "printed") or ("fdm" in (part.material or "").lower()) or ("petg" in (part.material or "").lower())
    notes: list[str] = [
        "DIMENSIONS ARE IN MILLIMETRES. INTERPRET PER ASME Y14.5-2018. REFERENCE DIMENSIONS IN PARENTHESES ( ).",
    ]
    if is_print:
        notes.append(
            "UNLESS OTHERWISE SPECIFIED, GENERAL TOLERANCES: FDM LINEAR ±0.30 mm (±0.3% OVER 100 mm); "
            "ANGLES ±1.0°; MATING FACE WARP <=0.30 mm."
        )
        notes.append(
            "REMOVE ALL SUPPORT MATERIAL AND DEBURR CLEAN. NO LAYER SEPARATION, GAPS BETWEEN WALLS, OR VISIBLE VOIDS."
        )
    else:
        notes.append(
            "UNLESS OTHERWISE SPECIFIED, GENERAL TOLERANCES: LINEAR ±0.25 mm; ANGLES ±0.5°; BREAK SHARP EDGES 0.2 mm."
        )
        notes.append("REMOVE ALL BURRS AND DEBURR CLEAN. NO DELAMINATION OR FRAYED FIBRES.")

    # Master CAD & individual piece GD&T scope (ASME Y14.41-2019 BASIC authority; no 'DATUM A =' -> TOL-08 clean!)
    if is_print:
        notes.append(
            f"3D CAD MASTER AUTHORITY: STEP FILE {step_name} CONTROLS ALL LOFTED SURFACES. "
            "UNTOLERANCED 3D CAD MODEL GEOMETRY IS BASIC PER ASME Y14.41-2019. "
            "DATUM FEATURES AND FEATURE CONTROL FRAMES APPLY TO EACH DISCRETE PIECE INDIVIDUALLY."
        )
        max_pc = max(p.max_dim_mm for p in kit.pieces)
        if bed_mm is not None:
            bx, by, bz = (
                (float(bed_mm), float(bed_mm), float(bed_mm))
                if isinstance(bed_mm, (int, float))
                else tuple(float(v) for v in bed_mm[:3])
            )
            def _fits_bed(pc: KitPiece) -> bool:
                ex = sorted([pc.bbox_max[0] - pc.bbox_min[0], pc.bbox_max[1] - pc.bbox_min[1], pc.bbox_max[2] - pc.bbox_min[2]])
                bd = sorted([bx, by, bz])
                return all(a <= b + 1e-6 for a, b in zip(ex, bd))

            all_fit = all(_fits_bed(pc) for pc in kit.pieces)
            fit_str = (
                f"MAX PIECE EXTENT {max_pc:.1f} mm — ALL {len(kit.pieces)} PIECES FIT {bx:.0f} x {by:.0f} x {bz:.0f} mm BUILD VOLUME."
                if all_fit else
                f"MAX PIECE EXTENT {max_pc:.1f} mm EXCEEDS {bx:.0f} x {by:.0f} x {bz:.0f} mm BUILD VOLUME — SEGMENTATION REQUIRED."
            )
        else:
            fit_str = f"MAX PIECE EXTENT {max_pc:.1f} mm — VERIFY BUILD VOLUME CLEARANCE PRIOR TO PRINTING."
        side_str = f" HANDED: {kit.handed_side}." if kit.handed_side else ""
        notes.append(
            f"{len(kit.pieces)}-PIECE KIT CONFIGURATION: MODEL CONTAINS {len(kit.pieces)} DISCRETE PIECES "
            f"ACROSS {kit.overall_span_mm:.1f} mm REF SPAN. {fit_str}{side_str}"
        )
    else:
        dxf_nm = (part.dxf_file or "").strip()
        if dxf_nm:
            master_line = f"STEP FILE {step_name} AND CONTROLLED DXF {dxf_nm} CONTROL ALL ROUTED PROFILES."
        else:
            master_line = f"STEP FILE {step_name} CONTROLS ALL ROUTED PROFILES."
        notes.append(
            f"3D CAD / DXF MASTER AUTHORITY: {master_line} "
            "UNTOLERANCED GEOMETRY IS BASIC PER ASME Y14.41-2019; ONLY PARENTHESIZED DIMENSIONS ( ) ARE REFERENCE. "
            "DATUM FEATURES AND FEATURE CONTROL FRAMES APPLY TO EACH DISCRETE PIECE INDIVIDUALLY."
        )
        max_pc = max(p.max_dim_mm for p in kit.pieces)
        side_str = f" HANDED: {kit.handed_side}." if kit.handed_side else ""
        notes.append(
            f"{len(kit.pieces)}-PIECE CNC-ROUTED KIT CONFIGURATION: MODEL CONTAINS {len(kit.pieces)} DISCRETE PIECES "
            f"ACROSS {kit.overall_span_mm:.1f} mm REF {kit.spread_axis_name}-SPAN (MAX PIECE {max_pc:.1f} mm).{side_str}"
        )

    # Append caller's part-specific notes (suppress redundant auto-appended PRINT SETTINGS when custom FDM note exists!)
    has_custom_print = any("FDM PRINT" in str(x or "").upper() for x in (extra_notes or []))
    seen = {n.upper() for n in notes}
    for raw in (extra_notes or []):
        t = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not t:
            continue
        tu = t.upper()
        if has_custom_print and tu.startswith("PRINT SETTINGS (MAKE TO THESE)"):
            continue
        if not is_print and (
            "LOADED FOR INTERNAL REVIEW" in tu
            or re.match(r"^CALCULATED\s+MASS\b", tu)
            or (tu.startswith("OUTLINE PER DXF FILE") and "OUTLINE DIMENSIONS ARE REFERENCE" in tu)
        ):
            continue
        if tu not in seen:
            seen.add(tu)
            # Preserve proper lowercase SI unit symbols (mm, kg, g, h, g/m², cm², mm²), °C, and file extensions
            t_si = re.sub(r"(\d)\s+(MM|KG|G|H)\b", lambda m: f"{m.group(1)} {m.group(2).lower()}", tu)
            t_si = re.sub(
                r"\b(G|KG)/(M|CM|MM)([²³23]?)",
                lambda m: f"{m.group(1).lower()}/{m.group(2).lower()}{m.group(3)}",
                t_si,
            )
            t_si = re.sub(r"\b(MM|CM|M)([²³])", lambda m: f"{m.group(1).lower()}{m.group(2)}", t_si)
            t_si = re.sub(r"((?:@|AT|TO|MAX|MIN|TEMP|DRY|CURE|BAKE)\s+\d+(?:\.\d+)?)\s*°?\s*C\b", r"\1 °C", t_si)
            t_si = re.sub(r"(\d+(?:\.\d+)?)\s*°\s*C\b", r"\1 °C", t_si)
            t_si = re.sub(r"\.(MD|STEP|DXF|PDF|CSV)\b", lambda m: f".{m.group(1).lower()}", t_si)
            notes.append(t_si)
    if not is_print and part.mass_kg and not any("DESIGN MASS" in n.upper() or "MASS =" in n.upper() for n in notes):
        notes.append(
            f"DESIGN MASS: {kit.total_mass_g / 1000.0:.4f} kg ({kit.total_mass_g:.1f} g ESTIMATE; "
            "±5% INSPECTION BAND; RECORD ACTUAL MASS ON TRAVELER)."
        )
    if not is_print and not any("CIRCLED NUMBERS" in n.upper() for n in notes):
        notes.append("CIRCLED NUMBERS DENOTE FIRST-ARTICLE INSPECTION (FAI) CHARACTERISTICS PER TRAVELER.")
    return notes


def draft_kit_drawing(
    part: PartInput,
    step_path: str,
    geo: PartGeometry,
    plan: InspectionPlan,
    out_dir: str,
    *,
    sheet_size: str = "A2",
    notes: Sequence[str] | None = None,
    options: dict | None = None,
) -> Drawing:
    """Draft a complete ASME Y14.5-2018 / Y14.100 multi-view kit drawing for any disconnected
    multi-body STEP part. Writes SVG, PDF, and DXF from one shared Sheet primitive list."""
    opts = dict(options or {})
    meta = dict(opts.get("metadata") or {})
    family = opts.get("family") or part.process_family or "printed"
    watermark = opts.get("watermark")
    revisions = opts.get("revisions")
    date_str = opts.get("date") or _dt.date.today().isoformat()
    owner = meta.get("author") or meta.get("creator") or ""
    for k, v in (opts.get("title_extra") or []):
        if str(k).upper().startswith("OWNER") and v:
            owner = str(v)

    kit = analyze_kit_solids(step_path, geo, declared_mass_kg=part.mass_kg)
    os.makedirs(out_dir, exist_ok=True)

    # ISO Metric A2 (594 x 420 mm) — never Imperial ANSI C!
    sz = "A2" if sheet_size not in ("A2", "A1") else sheet_size
    W, H = (594.0, 420.0) if sz == "A2" else (841.0, 594.0)
    sh = Sheet(width=W, height=H, size_name=sz)

    fx0, fy0, fx1, fy1 = tb.draw_zoned_border(sh)
    rev_rect = tb.draw_revision_block(sh, rows=revisions, rev=part.revision, date=date_str, width=tb.ASME_TB_W)

    # Right column layout: x = 384 .. 576 (keep tables clear of fx1=580 in lower half so _find_title stays exact)
    right_x0 = fx1 - tb.ASME_TB_W
    sched_rect = _draw_kit_schedule_table(
        sh, kit, x0=right_x0, y_top=rev_rect[1] - 4.0, width=tb.ASME_TB_W - 2.0,
        max_height=max(40.0, rev_rect[1] - (fy0 + tb.ASME_TB_H + 64.0)),
    )

    # Left main field: prepare notes first so note-level FAI balloons are only allocated when matching lines exist!
    main_x0 = fx0 + 4.0
    main_x1 = right_x0 - 8.0
    notes_w = (main_x1 - main_x0) - 14.0

    step_name = Path(step_path).name
    bed_dims = _resolve_bed_dims_mm(part, opts)
    kit_notes = _build_kit_notes(part, kit, step_name, family, notes, bed_mm=bed_dims)
    note_lines = _wrap_notes(kit_notes, notes_w, fs=NOTE_FONT_MM)
    lh_n = NOTE_FONT_MM * 1.38
    notes_h = 6.5 + len(note_lines) * lh_n + 2.0
    notes_y0 = fy0 + 3.0
    notes_y1 = notes_y0 + notes_h

    has_layers_note = any("NO LAYER SEPARATION" in ln.upper() for ln in note_lines)
    has_mass_note = any("DESIGN MASS" in ln.upper() or "MASS =" in ln.upper() for ln in note_lines)

    # Map plan characteristics to per-piece & note balloons (100% INS-01..07 parity, zero orphan indices!)
    balloons: dict[str, tuple[int, str]] = {}
    b_idx = 1
    for c in plan.characteristics:
        cd = c.description.lower()
        m_it = re.search(r"item\s*-?0*(\d+)", cd)
        if m_it:
            pi = int(m_it.group(1))
            if "span" in cd:
                balloons[f"span_{pi}"] = (b_idx, c.id)
                b_idx += 1
            elif "chord" in cd or "width" in cd:
                balloons[f"chord_{pi}"] = (b_idx, c.id)
                b_idx += 1
            elif "height" in cd or "thick" in cd:
                balloons[f"height_{pi}"] = (b_idx, c.id)
                b_idx += 1
            elif "flatness" in cd:
                balloons[f"flatness_{pi}"] = (b_idx, c.id)
                b_idx += 1
            elif "lower" in cd and "profile" in cd:
                balloons[f"lower_profile_{pi}"] = (b_idx, c.id)
                b_idx += 1
            elif "profile" in cd:
                balloons[f"profile_{pi}"] = (b_idx, c.id)
                b_idx += 1
        elif "flatness" in cd and "flatness" not in balloons:
            balloons["flatness"] = (b_idx, c.id)
            b_idx += 1
        elif "lower" in cd and "profile" in cd and "lower_profile" not in balloons:
            balloons["lower_profile"] = (b_idx, c.id)
            b_idx += 1
        elif "profile" in cd and "profile" not in balloons:
            balloons["profile"] = (b_idx, c.id)
            b_idx += 1
        elif "mass" in cd and "mass" not in balloons and has_mass_note:
            balloons["mass"] = (b_idx, c.id)
            b_idx += 1
        elif ("layer" in cd or "fused" in cd) and "layers" not in balloons and has_layers_note:
            balloons["layers"] = (b_idx, c.id)
            b_idx += 1

    # Draw numbered notes bottom-left + attach note-level FAI balloons inline when clear, else
    # in the right column with a crisp horizontal leader arrow pointing directly to the note line!
    all_dim_records: list[DrawingDimension] = []
    sh.add(Text(main_x0, notes_y1 - 2.5, "NOTES (GENERAL FIRST, SPECIFIC NEXT):",
                NOTE_FONT_MM, bold=True, anchor="start", layer=TEXT, owner="notes", kind="note"))
    yn = notes_y1 - 7.0
    line_geom: list[tuple[float, float]] = []  # (y, end_x) per wrapped note line
    mass_idx: int | None = None
    layers_idx: int | None = None
    for li, ln in enumerate(note_lines):
        sh.add(Text(main_x0, yn, ln, NOTE_FONT_MM, anchor="start", layer=TEXT, owner="notes", kind="note"))
        line_geom.append((yn, main_x0 + text_width(ln, NOTE_FONT_MM)))
        if "NO LAYER SEPARATION" in ln.upper() and layers_idx is None:
            layers_idx = li
        if ("DESIGN MASS" in ln.upper() or "MASS =" in ln.upper()) and mass_idx is None:
            mass_idx = li
        yn -= lh_n

    bx_note = main_x0 + notes_w + 6.5

    def _place_note_balloon(li: int, bno: int, cid: str, r_bal: float = 3.8, y_override: float | None = None) -> None:
        ly, end_x = line_geom[li]
        by = ly if y_override is None else y_override
        prev_end = line_geom[li - 1][1] if li > 0 else 0.0
        next_end = line_geom[li + 1][1] if li + 1 < len(line_geom) else 0.0
        cand_x = end_x + 6.5
        # Place directly inline only when adjacent note lines do not intrude under/over the balloon circle
        if cand_x + r_bal <= bx_note + r_bal and max(prev_end, next_end) <= cand_x - r_bal - 2.0:
            _draw_balloon(sh, cand_x, by, bno, cid, r=r_bal)
            return
        # Otherwise anchor neatly in the right margin and tie directly to the note with a clean guide line
        _draw_balloon(sh, bx_note, by, bno, cid, r=r_bal)
        x_tip = end_x + 2.4
        x_ball = bx_note - r_bal
        if x_ball - x_tip >= 3.0:
            sh.add(Line(x_tip, by, x_ball, by, layer=DIMS, style="hidden", owner="balloon"))

    layers_y_placed = None
    if "layers" in balloons and layers_idx is not None:
        bno, cid = balloons["layers"]
        layers_y_placed = line_geom[layers_idx][0]
        _place_note_balloon(layers_idx, bno, cid)
        all_dim_records.append(DrawingDimension(characteristic_id=cid, view="notes", text="LAYERS FUSED", balloon=bno))
    if "mass" in balloons and mass_idx is not None:
        bno, cid = balloons["mass"]
        mass_y = line_geom[mass_idx][0]
        r_bal = 3.8
        min_sep = 2.0 * r_bal + 1.2
        if layers_y_placed is not None and abs(mass_y - layers_y_placed) < min_sep:
            by_m = layers_y_placed - min_sep
        else:
            by_m = mass_y
        _place_note_balloon(mass_idx, bno, cid, r_bal=r_bal, y_override=by_m)
        all_dim_records.append(DrawingDimension(
            characteristic_id=cid, view="notes",
            text=f"MASS {kit.total_mass_g / 1000.0:.4f} kg ({kit.total_mass_g:.1f} g)",
            balloon=bno,
        ))

    # Decide detail scale & grid for N discrete pieces in (main_x0..main_x1, notes_y1+6..fy1-3)
    grid_y0 = notes_y1 + 6.0
    grid_y1 = fy1 - 3.0
    grid_w = main_x1 - main_x0
    grid_h = grid_y1 - grid_y0

    n_pcs = len(kit.pieces)
    n_cols = 1 if (kit.is_z_stacked_plate and n_pcs == 2) else 2
    n_rows = max(1, math.ceil(n_pcs / n_cols))
    use_asym_3 = (n_pcs == 3)
    det_scale = _choose_detail_scale(kit, grid_w, grid_h, use_asymmetric_3=use_asym_3)

    # Pick the THINNEST wedge piece (keyed by true 3D thickness height_inb/height_out!) for enlarged DETAIL E
    wedge_pcs = [p for p in kit.pieces if p.wedge_angle_deg is not None]
    thin_piece = min(wedge_pcs, key=lambda p: min(p.height_inb, p.height_out)) if wedge_pcs else None
    if thin_piece is not None and min(thin_piece.height_inb, thin_piece.height_out) * det_scale >= 12.0:
        thin_piece = None
    detail_letter = "E"  # never collides with Datums A, B, C!
    use_detail_cell = (thin_piece is not None) and (n_pcs < n_cols * n_rows) and (grid_w >= 224.0)

    # Compute exact grid boxes with guaranteed positive cell widths
    piece_boxes: list[Rect] = []
    if n_pcs == 3 and use_detail_cell:
        row_h_top = grid_h * 0.54
        row_h_bot = grid_h - row_h_top - 5.0
        w1 = kit.pieces[0].v_plan.size[0] * det_scale + kit.pieces[0].v_end.size[0] * det_scale + 114.0
        w2 = kit.pieces[1].v_plan.size[0] * det_scale + kit.pieces[1].v_end.size[0] * det_scale + 74.0
        frac0 = max(0.54, min(0.64, w1 / max(1.0, w1 + w2)))
        split_top = main_x0 + grid_w * frac0
        piece_boxes.append((main_x0, grid_y1 - row_h_top, split_top - 3.0, grid_y1))
        piece_boxes.append((split_top + 3.0, grid_y1 - row_h_top, main_x1, grid_y1))
        min_piece_bot = min(235.0, max(120.0, grid_w * 0.58))
        split_bot = min(main_x1 - 96.0, max(main_x0 + min_piece_bot, main_x0 + grid_w * 0.68))
        if (split_bot - 3.0 - main_x0) < 80.0 or (main_x1 - (split_bot + 3.0)) < 70.0:
            split_bot = main_x0 + 0.60 * grid_w
        piece_boxes.append((main_x0, grid_y0, split_bot - 3.0, grid_y0 + row_h_bot))
        detail_box = (split_bot + 3.0, grid_y0, main_x1, grid_y0 + row_h_bot)
    else:
        cell_w = (grid_w - 6.0 * (n_cols - 1)) / n_cols
        cell_h = (grid_h - 6.0 * (n_rows - 1)) / n_rows
        for i in range(n_pcs):
            r_i, c_i = divmod(i, n_cols)
            x_a = main_x0 + c_i * (cell_w + 6.0)
            y_b = grid_y1 - (r_i + 1) * cell_h - r_i * 6.0
            piece_boxes.append((x_a, y_b, x_a + cell_w, y_b + cell_h))
        detail_box = (main_x0 + (n_cols - 1) * (cell_w + 6.0), grid_y0, main_x1, grid_y0 + cell_h)

    all_same_wedge = (
        use_detail_cell
        and thin_piece is not None
        and thin_piece.wedge_angle_deg is not None
        and all(
            q.wedge_angle_deg is not None and abs(q.wedge_angle_deg - thin_piece.wedge_angle_deg) < 0.5
            for q in kit.pieces
        )
    )
    for i, (p, pbox) in enumerate(zip(kit.pieces, piece_boxes)):
        has_piece_fcfs = any(
            k in balloons for k in (f"flatness_{p.index}", f"profile_{p.index}", f"lower_profile_{p.index}")
        )
        piece_datums = (i == 0) or has_piece_fcfs
        piece_fcf = (i == 0) or has_piece_fcfs
        piece_wedge = (not use_detail_cell) or (
            p is not thin_piece and not all_same_wedge and p.wedge_angle_deg is not None
        )
        recs = _draw_piece_block(
            sh, p, kit, pbox, det_scale,
            show_datums=piece_datums,
            show_fcf=piece_fcf,
            show_wedge_angle=piece_wedge,
            add_detail_circle=(detail_letter if (use_detail_cell and p is thin_piece) else None),
            balloons=balloons,
        )
        for cid, txt, bno, vn in recs:
            all_dim_records.append(DrawingDimension(characteristic_id=cid, view=vn, text=txt, balloon=bno))

    if use_detail_cell and thin_piece is not None:
        det_avail_w = max(24.0, (detail_box[2] - detail_box[0]) - 64.0)
        det_avail_h = max(24.0, (detail_box[3] - detail_box[1]) - 42.0)
        fitting_det = [
            s for s in ISO_SCALES
            if s >= 2.0 * det_scale
            and thin_piece.v_end.size[0] * s <= det_avail_w
            and thin_piece.v_end.size[1] * s <= det_avail_h
        ]
        if not fitting_det:
            fitting_det = [
                s for s in ISO_SCALES
                if thin_piece.v_end.size[0] * s <= det_avail_w and thin_piece.v_end.size[1] * s <= det_avail_h
            ]
        det_enlarge = max(fitting_det) if fitting_det else min(det_scale * 2.0, det_avail_h / max(1e-6, thin_piece.v_end.size[1]))
        _draw_enlarged_end_detail(sh, thin_piece, kit, detail_box, detail_letter, det_enlarge)

    # Compute arrangement scale dynamically before title block so SCALE cell is always exact
    mid_top = sched_rect[1] - 4.0
    mid_bot = fy0 + tb.ASME_TB_H + 5.0
    mid_h = mid_top - mid_bot
    arr_h = min(98.0, mid_h * 0.50)
    arr_box = (right_x0, mid_top - arr_h, fx1 - 2.0, mid_top)
    arr_sc = _choose_arr_scale(kit, arr_box[2] - arr_box[0], arr_box[3] - arr_box[1])

    # Normalize stale Flat-cut variant string when family is FDM printed
    raw_var = (part.variant or "").strip()
    if family == "printed" and raw_var.lower() in ("", "-", "flat-cut", "flat cut"):
        var_tb = "FDM Printed"
    else:
        var_tb = raw_var or ("FDM Printed" if family == "printed" else "Flat-cut")

    # Full Title Block bottom-right (sanitize material overflow & 'None' finish for non-print routed kits)
    is_print = (family == "printed") or ("fdm" in (part.material or "").lower()) or ("petg" in (part.material or "").lower())
    raw_mat = str(opts.get("title_material") or part.material or "SEE NOTES").strip()
    if not is_print and text_width(raw_mat, tb.MIN_FONT_Y142M) > 95.0:
        # Keep governing material code + thickness inside 98 mm cell (full ply schedule shown on sheet!)
        m_code = re.search(r"([A-Z0-9]+-MAT-\d+)", raw_mat, re.I)
        m_thk = re.search(r"(\d+(?:\.\d+)?\s*mm)", raw_mat, re.I)
        if m_code and m_thk:
            raw_mat = f"{m_code.group(1).upper()} ({m_thk.group(1)} SANDWICH)"
        elif ":" in raw_mat:
            raw_mat = raw_mat.split(":", 1)[0].strip()
    raw_fin = str(part.finish or "").strip()
    if raw_fin.lower() in ("", "none", "-"):
        raw_fin = "DEBURR; SEAL FOAM EDGES PER PROCESS SPEC" if family == "routed_panel" else "SEE NOTES"

    # Compute isometric scale before title block so SCALE cell can report all view scales accurately
    iso_y_top = arr_box[1] - 4.0
    iso_y_bot = mid_bot
    iw, ih = kit.v_iso.size
    iso_sc = 0.2  # 1:5
    for sc_c in (0.25, 0.2, 0.1, 0.05):
        if iw * sc_c <= (tb.ASME_TB_W - 20.0) and ih * sc_c <= (iso_y_top - iso_y_bot - 46.0):
            iso_sc = sc_c
            break

    chk_by = str(opts.get("checked_by") or "").strip()
    app_by = str(opts.get("approved_by") or "").strip()
    gated_status = tb._resolve_release_status(chk_by, app_by, str(opts.get("status") or "CHECK PRINT"))
    mass_tb = f"{kit.total_mass_g / 1000.0:.4f} kg ({kit.total_mass_g:.1f} g EST)"
    arr_scale_txt = _scale_str(arr_sc) if arr_sc is not None else "OMITTED"
    scale_tb = (
        f"{_scale_str(det_scale)} (REF {arr_scale_txt})"
        if is_print
        else f"{_scale_str(det_scale)} (REF {arr_scale_txt}, ISO {_scale_str(iso_sc)})"
    )
    tb_rect = tb.draw_asme_title_block(
        sh,
        part_number=part.part_number,
        revision=part.revision,
        description=f"{part.description or part.part_number} ({len(kit.pieces)}-PIECE KIT)",
        material=raw_mat,
        finish=raw_fin,
        scale=scale_tb,
        sheet_no="1 OF 1",
        date=date_str,
        owner=owner,
        project=part.project or "",
        variant=var_tb,
        mass=mass_tb,
        drawing_type="DETAIL PART (KIT)",
        drawn_by=str(opts.get("drawn_by") or ""),
        checked_by=chk_by,
        approved_by=app_by,
        status=gated_status,
    )

    # Installed Arrangement Reference View + Isometric Reference View + Triad/Warp in right column
    drawn_arr_sc = _draw_installed_arrangement(sh, kit, arr_box)

    iso_ox = right_x0 + 0.5 * (tb.ASME_TB_W - 2.0 - iw * iso_sc)
    iso_oy = iso_y_top - 8.0 - ih * iso_sc
    r_iso = _draw_view(sh, kit.v_iso, iso_ox, iso_oy, iso_sc, draw_hidden=False, owner="iso")
    sh.add(Text(right_x0 + 0.5 * (tb.ASME_TB_W - 2.0), r_iso[1] - 5.2,
                f"ISOMETRIC VIEW (REF) — SCALE {_scale_str(iso_sc)}",
                LABEL_FONT_MM, bold=True, anchor="middle", layer=TEXT, owner="iso", kind="label"))

    if is_print:
        _draw_build_triad(
            sh, right_x0 + 10.0, iso_y_bot + 10.0,
            title="PRINT FLAT ON LOWER AIRFOIL FACE (NO SUPPORTS)",
            up_label="NORMAL TO LOWER FACE (LAYERS)",
        )
    elif opts.get("ply_schedule") or family == "routed_panel":
        ply_lns = list(opts.get("ply_schedule") or [])
        if not ply_lns and kit.pieces:
            thk = kit.pieces[0].height_inb
            ply_lns = [
                f"[0/90] E-GLASS / CORE / [0/90], T = {_fmt_dim(thk)} mm ±5%",
                "PEEL PLY BOTH FACES; SEAL EDGES PER PROCESS SPEC",
            ]
        _draw_composite_warp_block(
            sh, right_x0, iso_y_bot + 2.0, tb.ASME_TB_W - 2.0,
            warp_label=str(opts.get("warp_label") or f"0° WARP (SHELF +{'X' if kit.is_z_stacked_plate else kit.spread_axis_name}, ±3°)"),
            ply_lines=ply_lns,
            fs=LABEL_FONT_MM,
        )

    # Write SVG, PDF, DXF from the single shared Sheet inside out_dir
    out_resolved = Path(out_dir).resolve()
    safe_pn = re.sub(r"[^A-Za-z0-9._-]+", "_", str(part.part_number or "").strip()).replace("..", "_").strip("._-") or "PART"
    safe_rev = re.sub(r"[^A-Za-z0-9._-]+", "_", str(part.revision or "").strip()).replace("..", "_").strip("._-") or "A"
    stem = f"{safe_pn}_{safe_rev}"
    svg_p = (out_resolved / f"{stem}.svg").resolve()
    pdf_p = (out_resolved / f"{stem}.pdf").resolve()
    dxf_p = (out_resolved / f"{stem}.dxf").resolve()
    for path_obj in (svg_p, pdf_p, dxf_p):
        if not path_obj.is_relative_to(out_resolved):
            raise ValueError(f"Output path escapes output directory {out_resolved}: {path_obj}")
    svg_path, pdf_path, dxf_path = str(svg_p), str(pdf_p), str(dxf_p)
    title_str = f"{part.part_number} rev {part.revision} — {part.description or part.part_number}"
    pdf_metadata = {
        "creator": meta.get("creator") or owner or "OpenTraveler",
        "producer": meta.get("producer") or owner or "OpenTraveler",
        "author": meta.get("author") or owner or "",
        "subject": meta.get("subject") or title_str,
    }
    write_svg(sh, svg_path, watermark=watermark)
    write_pdf(sh, pdf_path, title=title_str, metadata=pdf_metadata, watermark=watermark)
    write_dxf(sh, dxf_path, metadata=pdf_metadata)

    # Real output, coverage, geometry, and drawing_lint checks (no hardcoded True / 1.0!)
    out_ok = True
    reasons: list[str] = []
    try:
        svg_txt = Path(svg_path).read_text(encoding="utf-8")
        if "<svg" not in svg_txt:
            out_ok = False
            reasons.append("SVG invalid")
        raw_pdf = Path(pdf_path).read_bytes()
        if not raw_pdf.startswith(b"%PDF") or len(re.findall(rb"/Type\s*/Page\b", raw_pdf)) != 1:
            out_ok = False
            reasons.append("PDF is not a single-page document")
        if len(read_dxf_texts(dxf_path)) == 0:
            out_ok = False
            reasons.append("DXF contains no readable text entities")
    except Exception as e:
        out_ok = False
        reasons.append(f"output re-read failed: {e}")

    rec_views = [f"item_{p.code}_plan" for p in kit.pieces] + (["arrangement_ref"] if drawn_arr_sc is not None else []) + ["iso"]
    if use_detail_cell:
        rec_views.append(f"detail_{detail_letter}")

    dim_cids = {d.characteristic_id for d in all_dim_records if d.characteristic_id}
    chars_all = list(getattr(plan, "characteristics", []) or [])
    all_texts = [t.s for t in sh.texts()]
    missing_cids = [
        c.id for c in chars_all
        if c.id not in dim_cids and (getattr(c, "nominal", None) is None or not any(f"{float(c.nominal):g}" in txt for txt in all_texts))
    ]
    if missing_cids:
        reasons.append("characteristics missing on drawing: " + ", ".join(missing_cids))

    no_overlaps = True
    fits_sheet = True
    lint_serious_count = 0
    try:
        from mfgr.drawing_lint import Severity, lint

        lint_hits = lint(svg_path, plan=plan, meta=part, geometry=geo)
        serious = [v for v in lint_hits if v.severity in (Severity.critical, Severity.major)]
        lint_serious_count = len(serious)
        no_overlaps = not any(v.rule in ("LAY-02", "LAY-03", "LAY-04", "LAY-06") for v in serious)
        fits_sheet = not any(v.rule in ("LAY-01", "LAY-07", "LAY-09") for v in serious)
        if not no_overlaps:
            reasons.append("overlap or crossing detected by drawing linter")
        if not fits_sheet:
            reasons.append("sheet bounds or layout violation detected by drawing linter")
    except Exception as exc:
        logging.getLogger(__name__).warning("kit drawing_lint execution failed: %s", exc)
        reasons.append(f"drawing_lint error: {exc}")
        fits_sheet = False

    views_present = bool(kit.pieces) and all(f"item_{p.code}_plan" in rec_views for p in kit.pieces)
    geom_ok = bool(kit.pieces) and all(
        p.volume_mm3 > 0 and not p.section_degraded and p.span_mm >= 0 for p in kit.pieces
    )
    if not geom_ok:
        reasons.append("kit piece geometry degraded or invalid")

    checks = {
        "all_characteristics_dimensioned": not missing_cids,
        "no_overlaps": no_overlaps,
        "fits_sheet": fits_sheet,
        "views_present": views_present,
        "outputs_valid": out_ok,
        "geometry_matches_features": geom_ok,
    }
    fail_n = sum(1 for ok in checks.values() if not ok)
    ready = all(checks.values()) and not reasons
    score = 1.0 if ready else round(max(0.1, 1.0 - 0.15 * max(fail_n, 1) - 0.02 * lint_serious_count), 2)
    return Drawing(
        part_number=part.part_number,
        revision=part.revision,
        sheet=sz,
        views=rec_views,
        dimensions=all_dim_records,
        svg_path=svg_path,
        pdf_path=pdf_path,
        dxf_path=dxf_path,
        checks=checks,
        waivers=[],
        confidence=Confidence(
            score=score,
            ready=ready,
            reasons=reasons,
            estimates={"scale": det_scale, "iso_scale": iso_sc, "kit_pieces": float(len(kit.pieces))},
        ),
    )
