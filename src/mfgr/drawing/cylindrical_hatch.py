"""General ASME Y14.100 / Y14.5-2018 / Y14.2M / Y14.3 / Y14.35 / Y14.37 / Y14.41 / ISO 5455
drawing generator for partial-arc thin-walled cylindrical shell / curved hatch parts.

Complements :mod:`mfgr.drawing.cylindrical` (which handles full 360-degree cylindrical shells
and tubes) without altering any full-tube drawing layout.

Architecture:
  1. ``is_cylindrical_segment(shape_or_path)`` detects a single thin-walled curved cylindrical
     segment solid (coaxial outer & inner cylindrical faces spanning >= 85% of total surface
     area with outer angular sweep < 330 deg — never misclassified as a turned shaft).
  2. ``analyze_cylindrical_segment(shape)`` extracts exact B-rep axial length, outer/inner radii,
     wall thickness, chord width, included arc angle, OML/IML arc lengths, shell rise (sagitta),
     radial cut-plane verification, volume, and surface area directly from OpenCASCADE.
  3. ``draft_cylindrical_hatch_sheet(spec)`` composes a complete ISO A3/A2 third-angle drawing
     with Top Plan View, true-scale B-rep Section E-E (end cross-section), true isotropic 5:1
     Detail D (wall & radial trim edge), Isometric reference view, ASME Y14.37 composite winding
     schedule + 0-deg fibre-axis arrow, ASME Y14.41 CAD master profile FCF & datums A/B/C,
     ASME Y14.35 revision block, ASME Y14.100 title block with honest unsigned check-print
     gating, and clean client-facing metadata hygiene.
"""

from __future__ import annotations

import datetime as _dt
import logging
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Sequence

import numpy as np

from .cylindrical import (
    INNER_MARGIN,
    MIN_SHEET_FONT_MM,
    LaminateRow,
    RevisionRow,
    SectionExtractionError,
    SectionSlice,
    _cast,
    _draw_cutting_plane,
    _draw_datum_symbol,
    _draw_dim_h,
    _draw_dim_v,
    _draw_fibre_arrow,
    _draw_leader_with_fcf,
    _draw_projected_view,
    _draw_zoned_border,
    _fit_font_no_ellipsis,
    _inner_frame,
    _sample_edge_xyz,
    _snap_to_view_edge,
    _wrap_lines,
    extract_section_edges,
)
from .export import write_dxf, write_pdf, write_svg
from .scale import ISO_SHEETS, STANDARD_SCALES, scale_label
from .sheet import (
    BORDER,
    CENTER,
    DIMS,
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
from .titleblock import third_angle_symbol
from .views import project_view

_LOG = logging.getLogger(__name__)

# Title-block & compact-table typography floors on ISO A3 (>= 2.0 mm captions, >= 2.8 mm tables, 3.5 mm sheet/notes)
A3_CAPTION_MIN_MM: float = 2.00
A3_VALUE_MIN_MM: float = 2.50
A3_TABLE_FONT_MM: float = 2.80

_INTERNAL_TITLE_SUFFIX_RE = re.compile(
    r"\s*\((?:[^)]*\b(?:CAD\s+RENAME|RENAME\s+ITEM|DCR[- ]|ECO[- ]|HOLD|TBD|WIP)\b[^)]*)\)\s*",
    re.IGNORECASE,
)


def sanitize_drawing_title(description: str, *, suffix: str = "") -> str:
    """Strip internal revision-tracking parentheticals (e.g. ``(Rev B.1 CAD rename item)``)
    from client-facing drawing titles and PDF subjects."""
    clean = _INTERNAL_TITLE_SUFFIX_RE.sub(" ", (description or "").strip())
    clean = re.sub(r"\s+", " ", clean).strip(" -—–")
    if suffix and suffix.lower() not in clean.lower():
        clean = f"{clean} ({suffix})" if clean else suffix
    return clean


# ===================================================================== Data Model


@dataclass(frozen=True)
class CylindricalSegmentGeometry:
    """Exact B-rep geometry extracted from a partial-arc cylindrical shell STEP solid."""

    x_min: float
    x_max: float
    y_min: float
    y_max: float
    z_min: float
    z_max: float
    r_out: float
    r_in: float
    included_angle_deg: float
    oml_arc_length_mm: float
    iml_arc_length_mm: float
    oml_chord_width_mm: float
    oml_z_edge: float
    iml_z_edge: float
    sagitta_mm: float
    volume_mm3: float
    area_mm2: float
    radial_cut_edges: bool
    symmetric_chord: bool
    axis_origin: tuple[float, float, float]
    axis_dir: tuple[float, float, float]
    crown_dir: tuple[float, float, float]

    @property
    def length_mm(self) -> float:
        return self.x_max - self.x_min

    @property
    def od_mm(self) -> float:
        return 2.0 * self.r_out

    @property
    def id_mm(self) -> float:
        return 2.0 * self.r_in

    @property
    def wall_mm(self) -> float:
        return self.r_out - self.r_in

    @property
    def x_mid(self) -> float:
        return 0.5 * (self.x_min + self.x_max)


@dataclass
class CylindricalHatchSpec:
    """General input specification for a partial-arc cylindrical shell / curved hatch drawing."""

    step_path: str | Path
    part_number: str
    revision: str
    description: str
    material: str
    finish: str
    owner: str = ""
    project: str = ""
    variant: str = "Filament-Wound"
    drawing_type: str = "DETAIL PART"
    mass_kg: float | None = None
    density_g_cm3: float = 1.90
    mass_is_estimate: bool = True
    date: str | None = None
    drawn_by: str = ""
    checked_by: str = ""
    approved_by: str = ""
    length_tol_mm: float = 0.5
    chord_tol_mm: float = 0.5
    radius_tol_mm: float = 0.2
    od_tol_mm: float = 0.4
    wall_tol_pct: float = 10.0
    profile_tol_mm: float = 1.0
    mating_part: str = ""
    mating_gap_mm: float | None = None
    iml_hold_tag: str = "IML HOLD"
    fibre_axis_label: str = "0° TUBE AXIS (+X) / ±45° HELICAL WIND"
    winding_title: str = "WINDING SCHEDULE — FILAMENT-WOUND TUBE"
    winding_rows: list[LaminateRow] = field(default_factory=list)
    winding_footer: str = ""
    revisions: list[RevisionRow] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    section_x: float | None = None
    sheet_size: Literal["A3", "A2"] = "A3"
    watermark: str | None = None


@dataclass
class CylindricalHatchResult:
    """Output bundle from :func:`draft_cylindrical_hatch_sheet`."""

    sheet: Sheet
    geometry: CylindricalSegmentGeometry
    section: SectionSlice
    scale: float
    scale_text: str
    section_scale: float
    section_scale_text: str
    detail_scale: float
    detail_scale_text: str
    iso_scale: float
    iso_scale_text: str
    width_share: float
    release_status: str
    watermark: str | None
    summary: dict


# ===================================================================== B-rep Detection & Analysis


def _load_ocp_shape(shape_or_path):
    if isinstance(shape_or_path, (str, Path)):
        from build123d import import_step

        shp = import_step(str(shape_or_path))
        return shp.wrapped if hasattr(shp, "wrapped") else shp
    return shape_or_path.wrapped if hasattr(shape_or_path, "wrapped") else shape_or_path


def _axis_ortho_basis(axis_dir: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ax = axis_dir / max(float(np.linalg.norm(axis_dir)), 1e-12)
    ref = np.array([1.0, 0.0, 0.0]) if abs(float(ax[0])) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(ax, ref)
    e1 /= max(float(np.linalg.norm(e1)), 1e-12)
    e2 = np.cross(ax, e1)
    e2 /= max(float(np.linalg.norm(e2)), 1e-12)
    return e1, e2


def _cyl_world_interval_deg(
    u0: float,
    u1: float,
    xd: np.ndarray,
    yd: np.ndarray,
    e1: np.ndarray,
    e2: np.ndarray,
) -> tuple[float, float]:
    span = math.degrees(abs(u1 - u0))
    if span >= 360.0 - 1e-4:
        return (0.0, 360.0)
    du = u1 - u0
    steps = 4
    angs: list[float] = []
    for k in range(steps + 1):
        u = u0 + du * (k / steps)
        rv = math.cos(u) * xd + math.sin(u) * yd
        angs.append(math.degrees(math.atan2(float(np.dot(rv, e2)), float(np.dot(rv, e1)))))
    unwrapped = [angs[0]]
    for a in angs[1:]:
        delta = (a - unwrapped[-1] + 180.0) % 360.0 - 180.0
        unwrapped.append(unwrapped[-1] + delta)
    return (min(unwrapped), max(unwrapped))


def _merge_deg_intervals(intervals: list[tuple[float, float]]) -> float:
    segs: list[tuple[float, float]] = []
    for lo, hi in intervals:
        span = abs(hi - lo)
        if span >= 360.0 - 1e-4:
            return 360.0
        a = lo % 360.0
        b = a + span
        if b <= 360.0:
            segs.append((a, b))
        else:
            segs.append((a, 360.0))
            segs.append((0.0, b - 360.0))
    if not segs:
        return 0.0
    segs.sort()
    merged = [segs[0]]
    for s, e in segs[1:]:
        if s <= merged[-1][1] + 1e-3:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return min(360.0, sum(e - s for s, e in merged))


def is_cylindrical_segment(shape_or_path, *, max_sweep_deg: float = 330.0, min_cyl_area_share: float = 0.85) -> bool:
    """Return True iff the B-rep is a single solid thin-walled partial-arc cylindrical shell
    (coaxial outer & inner cylindrical faces, wall <= 15% of outer radius, sweep < 330 deg)."""
    try:
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.BRepGProp import BRepGProp
        from OCP.GeomAbs import GeomAbs_Cylinder
        from OCP.GProp import GProp_GProps
        from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
        from OCP.TopExp import TopExp_Explorer

        raw = _load_ocp_shape(shape_or_path)
        n_solids = 0
        sexp = TopExp_Explorer(raw, TopAbs_SOLID)
        while sexp.More():
            n_solids += 1
            sexp.Next()
        if n_solids != 1:
            return False

        cyls: list[tuple[float, tuple[float, float, np.ndarray, np.ndarray], float, np.ndarray, np.ndarray]] = []
        total_area = 0.0
        exp = TopExp_Explorer(raw, TopAbs_FACE)
        while exp.More():
            f = _cast(exp.Current(), "Face")
            exp.Next()
            ap = GProp_GProps()
            BRepGProp.SurfaceProperties_s(f, ap)
            area = float(ap.Mass())
            total_area += area
            s = BRepAdaptor_Surface(f)
            if s.GetType() == GeomAbs_Cylinder:
                c = s.Cylinder()
                ax = c.Axis()
                loc = ax.Location()
                d = ax.Direction()
                xd = c.XAxis().Direction()
                yd = c.YAxis().Direction()
                cyls.append((
                    float(c.Radius()),
                    (
                        float(s.FirstUParameter()),
                        float(s.LastUParameter()),
                        np.array([xd.X(), xd.Y(), xd.Z()], dtype=float),
                        np.array([yd.X(), yd.Y(), yd.Z()], dtype=float),
                    ),
                    area,
                    np.array([loc.X(), loc.Y(), loc.Z()], dtype=float),
                    np.array([d.X(), d.Y(), d.Z()], dtype=float),
                ))
        if len(cyls) < 2 or total_area <= 1e-6:
            return False
        r_out = max(c[0] for c in cyls)
        outer = [c for c in cyls if abs(c[0] - r_out) <= 0.05]
        inner = [c for c in cyls if c[0] < r_out - 0.05]
        if not outer or not inner:
            return False
        r_in = max(c[0] for c in inner)
        wall = r_out - r_in
        if wall <= 0.05 or wall > 0.15 * r_out:
            return False
        d0 = outer[0][4]
        d0 = d0 / max(float(np.linalg.norm(d0)), 1e-12)
        e1, e2 = _axis_ortho_basis(d0)
        p0 = outer[0][3]
        coax_area = 0.0
        outer_intervals: list[tuple[float, float]] = []
        for r, uframe, area, loc, dv in cyls:
            dv_u = dv / max(float(np.linalg.norm(dv)), 1e-12)
            if float(np.linalg.norm(np.cross(d0, dv_u))) > 1e-3:
                continue
            dp = loc - p0
            perp = dp - float(np.dot(dp, d0)) * d0
            if float(np.linalg.norm(perp)) > 0.05:
                continue
            if abs(r - r_out) <= 0.05 or abs(r - r_in) <= 0.05:
                coax_area += area
            if abs(r - r_out) <= 0.05:
                outer_intervals.append(_cyl_world_interval_deg(*uframe, e1, e2))
        if coax_area / total_area < min_cyl_area_share:
            return False
        outer_sweep = _merge_deg_intervals(outer_intervals)
        return 5.0 <= outer_sweep < max_sweep_deg
    except Exception as exc:  # noqa: BLE001
        _LOG.debug("is_cylindrical_segment probe failed: %s", exc)
        return False


def analyze_cylindrical_segment(shape) -> CylindricalSegmentGeometry:
    """Extract exact radii, axial span, chord width, arc angle/length, sagitta, radial cut check,
    volume, and area from a partial-arc cylindrical shell B-rep."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer

    raw = _load_ocp_shape(shape)
    vp = GProp_GProps()
    BRepGProp.VolumeProperties_s(raw, vp)
    ap = GProp_GProps()
    BRepGProp.SurfaceProperties_s(raw, ap)

    cyl_faces: list[tuple[float, tuple[float, float, np.ndarray, np.ndarray], np.ndarray, np.ndarray, object]] = []
    plane_faces: list[tuple[np.ndarray, np.ndarray]] = []
    exp = TopExp_Explorer(raw, TopAbs_FACE)
    while exp.More():
        f = _cast(exp.Current(), "Face")
        exp.Next()
        s = BRepAdaptor_Surface(f)
        st = s.GetType()
        if st == GeomAbs_Cylinder:
            c = s.Cylinder()
            ax = c.Axis()
            loc = ax.Location()
            d = ax.Direction()
            dv = np.array([d.X(), d.Y(), d.Z()], dtype=float)
            dv /= max(float(np.linalg.norm(dv)), 1e-12)
            # Canonicalize axial direction (+X / +Y / +Z positive)
            for comp in dv:
                if abs(comp) > 1e-6:
                    if comp < 0:
                        dv = -dv
                    break
            xd = c.XAxis().Direction()
            yd = c.YAxis().Direction()
            cyl_faces.append((
                float(c.Radius()),
                (
                    float(s.FirstUParameter()),
                    float(s.LastUParameter()),
                    np.array([xd.X(), xd.Y(), xd.Z()], dtype=float),
                    np.array([yd.X(), yd.Y(), yd.Z()], dtype=float),
                ),
                np.array([loc.X(), loc.Y(), loc.Z()], dtype=float),
                dv,
                f,
            ))
        elif st == GeomAbs_Plane:
            pl = s.Plane()
            n = pl.Axis().Direction()
            loc = pl.Location()
            nv = np.array([n.X(), n.Y(), n.Z()], dtype=float)
            nv /= max(float(np.linalg.norm(nv)), 1e-12)
            plane_faces.append((nv, np.array([loc.X(), loc.Y(), loc.Z()], dtype=float)))

    if not cyl_faces:
        raise ValueError("No cylindrical faces found in B-rep solid")

    r_out = max(c[0] for c in cyl_faces)
    inner_r = [c[0] for c in cyl_faces if c[0] < r_out - 0.05]
    if not inner_r:
        raise ValueError(f"Degenerate cylindrical segment: missing coaxial inner face (r_out={r_out:.3f} mm)")
    r_in = max(inner_r)
    if r_in <= 0.0 or (r_out - r_in) <= 0.05:
        raise ValueError(f"Degenerate cylindrical segment wall: r_in={r_in:.3f}, r_out={r_out:.3f}")
    outer_cyls = [c for c in cyl_faces if abs(c[0] - r_out) <= 0.05]
    axis_dir = outer_cyls[0][3]
    p_ref = outer_cyls[0][2]
    axis_origin = p_ref - float(np.dot(p_ref, axis_dir)) * axis_dir

    # Sample all outer-cylinder and all-solid edges
    outer_pts_list: list[np.ndarray] = []
    for _, _, _, _, f in outer_cyls:
        eexp = TopExp_Explorer(f, TopAbs_EDGE)
        while eexp.More():
            outer_pts_list.append(_sample_edge_xyz(_cast(eexp.Current(), "Edge"), n=96))
            eexp.Next()
    P_out = np.vstack(outer_pts_list)

    all_pts_list: list[np.ndarray] = []
    eexp_all = TopExp_Explorer(raw, TopAbs_EDGE)
    while eexp_all.More():
        all_pts_list.append(_sample_edge_xyz(_cast(eexp_all.Current(), "Edge"), n=64))
        eexp_all.Next()
    P_all = np.vstack(all_pts_list)

    # Compute local cylindrical frame: A = axis_dir, V = radial bisector (crown direction), U = V x A
    rel_out = P_out - axis_origin
    ax_proj_out = rel_out @ axis_dir
    rad_vecs = rel_out - np.outer(ax_proj_out, axis_dir)
    mean_rad = rad_vecs.mean(axis=0)
    crown_dir = mean_rad / max(float(np.linalg.norm(mean_rad)), 1e-12)
    # Snap crown_dir to exact +Z/-Z/+Y/-Y if within 0.05 deg (clean aircraft coordinates)
    for card in (
        np.array([0.0, 0.0, 1.0]),
        np.array([0.0, 0.0, -1.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, -1.0, 0.0]),
        np.array([1.0, 0.0, 0.0]),
        np.array([-1.0, 0.0, 0.0]),
    ):
        if abs(float(np.dot(card, axis_dir))) < 1e-4 and float(np.dot(crown_dir, card)) > 0.99999:
            crown_dir = card
            break
    chord_dir = np.cross(crown_dir, axis_dir)
    chord_dir /= max(float(np.linalg.norm(chord_dir)), 1e-12)

    # Local coordinates (axial X, chord Y, radial crown Z)
    rel_all = P_all - axis_origin
    xs = rel_all @ axis_dir
    ys = rel_all @ chord_dir
    zs = rel_all @ crown_dir

    x_min, x_max = float(xs.min()), float(xs.max())
    y_min, y_max = float(ys.min()), float(ys.max())
    z_min = float(zs.min())
    z_max = max(float(zs.max()), r_out)

    # Exact outer arc sweep (union of world-azimuth intervals), OML chord width, and OML/IML elevations
    ys_out = rel_out @ chord_dir
    zs_out = rel_out @ crown_dir
    oml_chord_width = float(ys_out.max() - ys_out.min())
    oml_z_edge = float(zs_out.min())
    e1, e2 = _axis_ortho_basis(axis_dir)
    sweep_deg = _merge_deg_intervals([_cyl_world_interval_deg(*c[1], e1, e2) for c in outer_cyls])
    if sweep_deg <= 0.1 or sweep_deg >= 360.0:
        angs = np.mod(np.arctan2(ys_out, zs_out), 2.0 * math.pi)
        angs.sort()
        if len(angs) >= 2:
            gaps = np.empty_like(angs)
            gaps[:-1] = np.diff(angs)
            gaps[-1] = (angs[0] + 2.0 * math.pi) - angs[-1]
            sweep_deg = min(360.0, float(math.degrees(max(0.0, 2.0 * math.pi - float(gaps.max())))))
        else:
            sweep_deg = 0.0
    sweep_rad = math.radians(sweep_deg)
    oml_arc_len = sweep_rad * r_out
    iml_arc_len = sweep_rad * r_in
    iml_z_edge = r_in * math.cos(0.5 * sweep_rad)
    sagitta = r_out - z_min

    # Verify whether the longitudinal side trim planes pass through the cylinder axis (radial cuts)
    side_planes = [pl for pl in plane_faces if abs(float(np.dot(pl[0], axis_dir))) < 1e-3]
    radial_cuts = bool(side_planes) and all(
        abs(float(np.dot(pl[0], pl[1] - axis_origin))) <= 0.05 for pl in side_planes
    )

    return CylindricalSegmentGeometry(
        x_min=x_min,
        x_max=x_max,
        y_min=y_min,
        y_max=y_max,
        z_min=z_min,
        z_max=z_max,
        r_out=r_out,
        r_in=r_in,
        included_angle_deg=sweep_deg,
        oml_arc_length_mm=oml_arc_len,
        iml_arc_length_mm=iml_arc_len,
        oml_chord_width_mm=oml_chord_width,
        oml_z_edge=oml_z_edge,
        iml_z_edge=iml_z_edge,
        sagitta_mm=sagitta,
        volume_mm3=float(vp.Mass()),
        area_mm2=float(ap.Mass()),
        radial_cut_edges=radial_cuts,
        symmetric_chord=abs(abs(y_min) - abs(y_max)) <= 0.5,
        axis_origin=(float(axis_origin[0]), float(axis_origin[1]), float(axis_origin[2])),
        axis_dir=(float(axis_dir[0]), float(axis_dir[1]), float(axis_dir[2])),
        crown_dir=(float(crown_dir[0]), float(crown_dir[1]), float(crown_dir[2])),
    )


def _extract_segment_section_local(shape, geo: CylindricalSegmentGeometry, x_local: float) -> SectionSlice:
    """Cut an exact OCCT B-rep planar section normal to ``geo.axis_dir`` at axial coord ``x_local``
    and project every point into local (chord Y, crown Z) coordinates."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Shape

    raw = _load_ocp_shape(shape)
    if not isinstance(raw, TopoDS_Shape):
        raise TypeError(f"Expected TopoDS_Shape, STEP Path, or build123d Shape; got {type(shape).__name__}")

    # Fast path when aligned with canonical +X axis and +Z crown (exact reuse of extract_section_edges)
    if (
        abs(geo.axis_dir[0] - 1.0) < 1e-4
        and abs(geo.crown_dir[2] - 1.0) < 1e-4
        and math.hypot(geo.axis_origin[1], geo.axis_origin[2]) < 1e-3
    ):
        return extract_section_edges(raw, x_local, geo.r_out, geo.r_in)

    ax = np.array(geo.axis_dir, dtype=float)
    cr = np.array(geo.crown_dir, dtype=float)
    ch = np.cross(cr, ax)
    ch /= max(float(np.linalg.norm(ch)), 1e-12)
    orig = np.array(geo.axis_origin, dtype=float)
    p_cut = orig + x_local * ax
    pln = gp_Pln(gp_Pnt(*map(float, p_cut)), gp_Dir(*map(float, ax)))
    sec = BRepAlgoAPI_Section(raw, pln)
    sec.Build()
    if not sec.IsDone():
        raise SectionExtractionError(f"OCCT section cut failed at station x_local={x_local:.2f}")
    res = sec.Shape()
    if res is None or (hasattr(res, "IsNull") and res.IsNull()):
        raise SectionExtractionError(f"OCCT section cut returned null shape at x_local={x_local:.2f}")

    polys: list[tuple[list[tuple[float, float]], str]] = []
    outer_pts_all: list[tuple[float, float]] = []
    cap_count = 0
    outer_closed = True
    inner_closed = True
    has_outer = False
    has_inner = False
    exp = TopExp_Explorer(res, TopAbs_EDGE)
    while exp.More():
        e = _cast(exp.Current(), "Edge")
        exp.Next()
        c = BRepAdaptor_Curve(e)
        u0, u1 = c.FirstParameter(), c.LastParameter()
        pts = []
        rs = []
        for u in np.linspace(u0, u1, 48):
            p = c.Value(u)
            v = np.array([p.X(), p.Y(), p.Z()], dtype=float) - orig
            yy = float(v @ ch)
            zz = float(v @ cr)
            pts.append((yy, zz))
            rs.append(math.hypot(yy, zz))
        rmax, rmin = max(rs), min(rs)
        if abs(rmax - geo.r_out) < 0.08 and abs(rmin - geo.r_out) < 0.08:
            kind = "outer"
            has_outer = True
            outer_pts_all.extend(pts)
            if len(pts) < 3 or math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 0.08:
                outer_closed = False
        elif abs(rmax - geo.r_in) < 0.08 and abs(rmin - geo.r_in) < 0.08:
            kind = "inner"
            has_inner = True
            if len(pts) < 3 or math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 0.08:
                inner_closed = False
        else:
            kind = "cap"
            cap_count += 1
        polys.append((pts, kind))
    if not polys:
        raise SectionExtractionError(f"OCCT section cut at x_local={x_local:.2f} yielded zero edges")
    is_closed = bool(has_outer and has_inner and cap_count == 0 and outer_closed and inner_closed)
    return SectionSlice(
        x_station=float(x_local),
        polylines=polys,
        is_closed_ring=is_closed,
        r_out=geo.r_out,
        r_in=geo.r_in,
    )


# ===================================================================== A3 Drawing Blocks


def _draw_a3_title_block(
    sheet: Sheet,
    spec: CylindricalHatchSpec,
    scale_str: str,
    release_status: str,
    mass_kg: float,
    *,
    date_str: str | None = None,
) -> Rect:
    """Compact ASME Y14.100 Title Block for ISO A3/A2 (158 x 62 mm on A3).
    All static field captions >= 2.00 mm; all values >= 2.30 mm; ZERO ellipsis truncation."""
    _, fy0, fx1, _ = _inner_frame(sheet)
    tb_w = 158.0 if sheet.width < 500.0 else 196.0
    tb_h = 62.0 if sheet.width < 500.0 else 78.0
    x0, y0, x1, y1 = fx1 - tb_w, fy0, fx1, fy0 + tb_h
    own = "title"
    sc_y = tb_h / 62.0

    def box(a: float, b: float, c: float, d: float, style: str = "thin", fill_rgb=None) -> None:
        if fill_rgb is not None:
            sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)],
                           layer=VISIBLE, style="thin", fill_rgb=fill_rgb, stroke=False, owner=own))
        sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)],
                       layer=BORDER, style=style, closed=True, owner=own))

    def field(a: float, b: float, c: float, d: float, label: str, value: str,
              vsize: float = 2.75, bold: bool = False, fill_rgb=None) -> None:
        box(a, b, c, d, style="thin", fill_rgb=fill_rgb)
        lfs = _fit_font_no_ellipsis(label, 2.05 * min(1.15, sc_y), (c - a) - 2.0, min_size=A3_CAPTION_MIN_MM)
        sheet.add(Text(a + 1.1, d - 1.55 * sc_y, label, lfs, layer=TEXT, anchor="start", owner=own, kind="title"))
        if value:
            maxw = (c - a) - 2.2
            vfs = _fit_font_no_ellipsis(value, max(vsize, A3_VALUE_MIN_MM) * min(1.15, sc_y), maxw, bold=bold,
                                        min_size=A3_VALUE_MIN_MM)
            if text_width(value, vfs, bold) <= maxw:
                sheet.add(Text(a + 1.1, b + (d - b - 2.5 * sc_y) / 2.0 + 0.15, value, vfs,
                               layer=TEXT, anchor="start", bold=bold, owner=own, kind="title"))
            else:
                # Choose largest wrap font in [A3_CAPTION_MIN_MM, A3_VALUE_MIN_MM] that fits height without overlap
                val_top = d - 2.6 * sc_y
                val_bot = b + 0.45
                avail_h = max(2.2, val_top - val_bot)
                chosen_fs = A3_CAPTION_MIN_MM
                chosen_lines = _wrap_lines(value, maxw, chosen_fs)
                for cand_fs in (A3_VALUE_MIN_MM, 2.25, A3_CAPTION_MIN_MM):
                    cand_lines = _wrap_lines(value, maxw, cand_fs)
                    req_h = cand_fs + max(0, len(cand_lines) - 1) * (cand_fs * 1.16)
                    if req_h <= avail_h + 0.15:
                        chosen_fs = cand_fs
                        chosen_lines = cand_lines
                        break
                    if len(cand_lines) < len(chosen_lines):
                        chosen_fs = cand_fs
                        chosen_lines = cand_lines
                # Keep at most 2 clean lines inside a narrow title-block cell; shrink slightly if 3rd line overflows
                while len(chosen_lines) > 2 and chosen_fs > 2.00:
                    chosen_fs = max(2.00, round(chosen_fs - 0.1, 2))
                    chosen_lines = _wrap_lines(value, maxw, chosen_fs)
                y_hi = val_top - 0.50 * chosen_fs
                y_lo = val_bot + 0.50 * chosen_fs
                min_pitch = chosen_fs * 1.14
                if len(chosen_lines) > 1:
                    pitch = max(min_pitch, (y_hi - y_lo) / (len(chosen_lines) - 1))
                    pitch = min(pitch, chosen_fs * 1.30)
                else:
                    pitch = 0.0
                span = pitch * (len(chosen_lines) - 1)
                y_start = (y_hi + y_lo) / 2.0 + span / 2.0
                for li, ln in enumerate(chosen_lines):
                    yc = y_start - li * pitch
                    sheet.add(Text(a + 1.1, yc, ln, chosen_fs,
                                   layer=TEXT, anchor="start", bold=bold, owner=own, kind="title"))

    box(x0, y0, x1, y1, style="border", fill_rgb=(1.0, 1.0, 1.0))
    # 8 rows bottom-to-top summing to 62.0 mm (Row 3 Material/Finish enlarged to 10.0 mm for crisp 2-line wrap)
    row_hs = [h * sc_y for h in (6.5, 6.5, 8.0, 10.0, 8.0, 8.0, 7.5, 7.5)]
    r = [y0]
    for h in row_hs:
        r.append(r[-1] + h)

    # Row 7 (top): Release Status banner strictly gated behind checked_by & approved_by
    chk = str(spec.checked_by or "").strip()
    app = str(spec.approved_by or "").strip()
    is_unsigned = not (chk and app)
    eff_status = release_status
    if is_unsigned:
        up_rel = str(release_status or "").strip().upper()
        if not up_rel or not any(tok in up_rel for tok in ("PRE-RELEASE", "CHECK PRINT", "DRAFT", "HOLD", "PENDING", "UNSIGNED")):
            eff_status = "PRE-RELEASE / CHECK PRINT — PENDING SIGN-OFF"
    status_bg = (0.99, 0.94, 0.93) if is_unsigned else (0.93, 0.97, 0.94)
    field(x0, r[7], x1, r[8], "RELEASE STATUS", eff_status, vsize=2.70, bold=True, fill_rgb=status_bg)

    # Row 6: Owner / Project / Variant / Mass
    c_ow = tb_w * 0.28
    c_pr = tb_w * 0.32
    c_vr = tb_w * 0.20
    c_ms = tb_w - c_ow - c_pr - c_vr
    mass_str = f"{mass_kg:.3f} kg (EST)" if spec.mass_is_estimate else f"{mass_kg:.3f} kg"
    cx = x0
    for lbl, val, cw in (
        ("OWNER / IP", spec.owner, c_ow),
        ("PROJECT", spec.project or "—", c_pr),
        ("VARIANT", spec.variant, c_vr),
        ("MASS", mass_str, c_ms),
    ):
        field(cx, r[6], cx + cw, r[7], lbl, val, vsize=2.45, fill_rgb=(0.96, 0.97, 0.98))
        cx += cw

    # Row 5: Title + Type (Y14.24)
    clean_title = sanitize_drawing_title(spec.description)
    c_type = 34.0 * (tb_w / 158.0)
    field(x0, r[5], x1 - c_type, r[6], "TITLE", clean_title.upper(), vsize=3.20, bold=True)
    field(x1 - c_type, r[5], x1, r[6], "TYPE (Y14.24)", spec.drawing_type.upper(), vsize=2.50, bold=True)

    # Row 4: Drawing / Part Number + Rev
    c_rev = 30.0 * (tb_w / 158.0)
    field(x0, r[4], x1 - c_rev, r[5], "DRAWING / PART NUMBER", spec.part_number, vsize=3.60, bold=True)
    field(x1 - c_rev, r[4], x1, r[5], "REV", spec.revision, vsize=3.40, bold=True)

    # Row 3: Material + Finish
    c_mat = tb_w * 0.51
    field(x0, r[3], x0 + c_mat, r[4], "MATERIAL / SPEC", spec.material, vsize=2.35)
    field(x0 + c_mat, r[3], x1, r[4], "FINISH / PROCESS", spec.finish, vsize=2.30)

    # Row 2: General Tolerance + Third-Angle Projection Symbol
    c_proj = 28.0 * (tb_w / 158.0)
    box(x0, r[2], x1 - c_proj, r[3], style="thin")
    tol1 = "UNLESS OTHERWISE SPECIFIED: GENERAL TOLERANCES PER NOTE 2."
    tol2 = "UNLESS NOTED: DIMS IN MM. THIRD-ANGLE. ASME Y14.5-2018."
    max_tw = (x1 - c_proj - x0) - 2.2
    sheet.add(Text(x0 + 1.1, r[2] + 5.4 * sc_y, tol1,
                   _fit_font_no_ellipsis(tol1, 2.50, max_tw, min_size=A3_CAPTION_MIN_MM),
                   layer=TEXT, anchor="start", owner=own, kind="title"))
    sheet.add(Text(x0 + 1.1, r[2] + 2.3 * sc_y, tol2,
                   _fit_font_no_ellipsis(tol2, 2.50, max_tw, min_size=A3_CAPTION_MIN_MM),
                   layer=TEXT, anchor="start", owner=own, kind="title"))
    box(x1 - c_proj, r[2], x1, r[3], style="thin")
    third_angle_symbol(sheet, x1 - c_proj + 4.5, r[2] + 1.4 * sc_y, h=5.2 * sc_y)

    # Row 1: Scale / Size / Sheet / Date
    resolved_date = (date_str if date_str is not None else (spec.date or "")).strip()
    c_sc = tb_w * 0.22
    c_sz = tb_w * 0.16
    c_sh = tb_w * 0.27
    field(x0, r[1], x0 + c_sc, r[2], "SCALE", scale_str, vsize=2.65, bold=True)
    field(x0 + c_sc, r[1], x0 + c_sc + c_sz, r[2], "SIZE", sheet.size_name, vsize=2.65, bold=True)
    field(x0 + c_sc + c_sz, r[1], x0 + c_sc + c_sz + c_sh, r[2], "SHEET", "1 OF 1", vsize=2.65, bold=True)
    field(x0 + c_sc + c_sz + c_sh, r[1], x1, r[2], "DATE", resolved_date, vsize=2.55)

    # Row 0: Drawn / Checked / Approved (never forge sign-offs or fabricate DRAWN from owner+date)
    c_dr = tb_w * 0.44
    c_ck = tb_w * 0.28
    drawn_val = str(spec.drawn_by or "").strip() or "AUTO"
    field(x0, r[0], x0 + c_dr, r[1], "DRAWN", drawn_val, vsize=2.30)
    field(x0 + c_dr, r[0], x0 + c_dr + c_ck, r[1], "CHECKED", chk or "PENDING", vsize=2.35)
    field(x0 + c_dr + c_ck, r[0], x1, r[1], "APPROVED", app or "PENDING", vsize=2.35)

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=BORDER, style="border", closed=True, owner=own))
    return (x0, y0, x1, y1)


def _draw_a3_revision_block(
    sheet: Sheet,
    rows: Sequence[RevisionRow],
    width: float = 152.0,
    max_height: float | None = None,
) -> Rect:
    """Compact ASME Y14.35 Revision Block anchored top-right inside inner frame (zero ellipsis)."""
    if width < 90.0:
        raise ValueError(f"Revision block width must be >= 90.0 mm (got {width:.1f})")
    fx0, fy0, fx1, fy1 = _inner_frame(sheet)
    eff_w = min(float(width), max(90.0, fx1 - fx0))
    own = "revblock"
    fs = A3_TABLE_FONT_MM
    desc_w = max(20.0, eff_w - 70.0)
    cols = [
        ("REV", 14.0, "middle"),
        ("ZONE", 14.0, "middle"),
        ("DESCRIPTION", desc_w, "start"),
        ("DATE", 26.0, "middle"),
        ("APPR", 16.0, "middle"),
    ]
    x0, x1 = fx1 - eff_w, fx1
    hdr1_h = 5.4
    hdr2_h = 4.8
    line_h = 3.8
    avail_h = max_height if max_height is not None else max(24.0, fy1 - fy0 - 66.0)

    wrapped_rows: list[tuple[RevisionRow, list[str], float]] = []
    for rv in rows:
        dlines = _wrap_lines(rv.description, max(12.0, cols[2][1] - 2.6), fs)
        rh = max(5.4, len(dlines) * line_h + 1.8)
        wrapped_rows.append((rv, dlines, rh))

    # Clamp height to inner frame / above title block by keeping most recent rows
    kept_rows = list(wrapped_rows)
    while len(kept_rows) > 1 and (hdr1_h + hdr2_h + sum(rh for _, _, rh in kept_rows)) > avail_h:
        kept_rows.pop(0)
    wrapped_rows = kept_rows

    tot_h = hdr1_h + hdr2_h + sum(rh for _, _, rh in wrapped_rows)
    y1 = fy1
    y0 = max(fy0, fy1 - tot_h)

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=own))
    sheet.add(Poly([(x0, y1 - hdr1_h), (x1, y1 - hdr1_h), (x1, y1), (x0, y1)],
                   layer=VISIBLE, style="thin", fill_rgb=(0.94, 0.95, 0.97), stroke=False, owner=own))
    sheet.add(Text((x0 + x1) / 2.0, y1 - hdr1_h / 2.0, "REVISIONS", 3.1, bold=True, layer=TEXT, owner=own, kind="title"))
    y_cur = y1 - hdr1_h
    sheet.add(Line(x0, y_cur, x1, y_cur, layer=BORDER, style="medium", owner=own))

    y_col_bot = y_cur - hdr2_h
    cx = x0
    for cname, cw, _ in cols:
        sheet.add(Text(cx + cw / 2.0, (y_cur + y_col_bot) / 2.0, cname, fs, bold=True, layer=TEXT, owner=own, kind="title"))
        cx += cw
    sheet.add(Line(x0, y_col_bot, x1, y_col_bot, layer=BORDER, style="medium", owner=own))

    y_row = y_col_bot
    for rv, dlines, rh in wrapped_rows:
        y_next = y_row - rh
        ym = (y_row + y_next) / 2.0
        sheet.add(Text(x0 + cols[0][1] / 2.0, ym, rv.rev, fs, bold=True, layer=TEXT, owner=own, kind="title"))
        sheet.add(Text(x0 + cols[0][1] + cols[1][1] / 2.0, ym, rv.zone, fs, layer=TEXT, owner=own, kind="title"))
        dx0 = x0 + cols[0][1] + cols[1][1] + 1.3
        y_top_txt = ym + (len(dlines) - 1) * line_h / 2.0
        for li, dl in enumerate(dlines):
            sheet.add(Text(dx0, y_top_txt - li * line_h, dl, fs, anchor="start", layer=TEXT, owner=own, kind="title"))
        date_cx = x0 + cols[0][1] + cols[1][1] + cols[2][1] + cols[3][1] / 2.0
        sheet.add(Text(date_cx, ym, rv.date, fs, layer=TEXT, owner=own, kind="title"))
        if rv.approved:
            sheet.add(Text(x1 - cols[4][1] / 2.0, ym, rv.approved, fs, layer=TEXT, owner=own, kind="title"))
        sheet.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="thin", owner=own))
        y_row = y_next

    cx = x0
    for _, cw, _ in cols[:-1]:
        cx += cw
        sheet.add(Line(cx, y0, cx, y1 - hdr1_h, layer=BORDER, style="thin", owner=own))
    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=BORDER, style="medium", closed=True, owner=own))
    return (x0, y0, x1, y1)


def _draw_a3_winding_table(
    sheet: Sheet,
    x0: float,
    y_top: float,
    width: float,
    title: str,
    rows: Sequence[LaminateRow],
    footer: str,
) -> Rect:
    """Compact ASME Y14.37 Winding Schedule anchored top-right directly beneath Revisions."""
    own = "plytable"
    fs = A3_TABLE_FONT_MM
    cols = [
        ("ZONE", 20.0, "middle"),
        ("MATERIAL / LAY-UP", width - 66.0, "start"),
        ("ORIENT.", 20.0, "middle"),
        ("THK (mm)", 26.0, "middle"),
    ]
    hdr_h = 5.4
    col_h = 4.8
    line_h = 3.8

    row_layouts = []
    for r in rows:
        mlines = _wrap_lines(r.material, cols[1][1] - 2.4, fs)
        rh = max(5.4, max(1, len(mlines)) * line_h + 1.8)
        row_layouts.append((r, mlines, rh))

    foot_lines = _wrap_lines(footer, width - 3.4, fs, bold=True) if footer else []
    foot_h = max(5.4, len(foot_lines) * line_h + 2.0) if foot_lines else 0.0

    tot_h = hdr_h + col_h + sum(x[2] for x in row_layouts) + foot_h
    y0 = y_top - tot_h
    x1 = x0 + width

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y_top), (x0, y_top)],
                   layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=own))
    sheet.add(Poly([(x0, y_top - hdr_h), (x1, y_top - hdr_h), (x1, y_top), (x0, y_top)],
                   layer=VISIBLE, style="thin", fill_rgb=(0.94, 0.95, 0.97), stroke=False, owner=own))
    tfs = _fit_font_no_ellipsis(title, 3.0, width - 3.0, bold=True, min_size=2.4)
    sheet.add(Text((x0 + x1) / 2.0, y_top - hdr_h / 2.0, title, tfs, bold=True, layer=TEXT, owner=own, kind="title"))
    yc = y_top - hdr_h
    sheet.add(Line(x0, yc, x1, yc, layer=BORDER, style="medium", owner=own))

    ycb = yc - col_h
    cx = x0
    for cname, cw, _ in cols:
        sheet.add(Text(cx + cw / 2.0, (yc + ycb) / 2.0, cname, fs, bold=True, layer=TEXT, owner=own, kind="title"))
        cx += cw
    sheet.add(Line(x0, ycb, x1, ycb, layer=BORDER, style="medium", owner=own))

    yr = ycb
    for r, mlines, rh in row_layouts:
        yn = yr - rh
        ym = (yr + yn) / 2.0
        sheet.add(Text(x0 + cols[0][1] / 2.0, ym, r.ply_id, fs, bold=True, layer=TEXT, owner=own, kind="title"))
        mx0 = x0 + cols[0][1] + 1.2
        y_mtop = ym + (len(mlines) - 1) * line_h / 2.0
        for li, ml in enumerate(mlines):
            sheet.add(Text(mx0, y_mtop - li * line_h, ml, fs, anchor="start", layer=TEXT, owner=own, kind="title"))
        ox = x0 + cols[0][1] + cols[1][1] + cols[2][1] / 2.0
        sheet.add(Text(ox, ym, r.orientation, fs, layer=TEXT, owner=own, kind="title"))
        tx = x0 + cols[0][1] + cols[1][1] + cols[2][1] + cols[3][1] / 2.0
        sheet.add(Text(tx, ym, r.thickness_mm, fs, layer=TEXT, owner=own, kind="title"))
        sheet.add(Line(x0, yn, x1, yn, layer=BORDER, style="thin", owner=own))
        yr = yn

    cx = x0
    for _, cw, _ in cols[:-1]:
        cx += cw
        sheet.add(Line(cx, y0 + foot_h, cx, y_top - hdr_h, layer=BORDER, style="thin", owner=own))

    if foot_lines:
        sheet.add(Poly([(x0, y0), (x1, y0), (x1, y0 + foot_h), (x0, y0 + foot_h)],
                       layer=VISIBLE, style="thin", fill_rgb=(0.97, 0.98, 0.99), stroke=False, owner=own))
        fy_m = y0 + foot_h / 2.0
        y_ftop = fy_m + (len(foot_lines) - 1) * line_h / 2.0
        for li, fl in enumerate(foot_lines):
            sheet.add(Text(x0 + 1.6, y_ftop - li * line_h, fl, fs, bold=True, anchor="start",
                           layer=TEXT, owner=own, kind="title"))

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y_top), (x0, y_top)],
                   layer=BORDER, style="medium", closed=True, owner=own))
    return (x0, y0, x1, y_top)


def _layout_notes_lines(notes: Sequence[str], max_w: float, fs: float) -> list[str]:
    """Wrap numbered ASME notes cleanly to fit ``max_w`` at font size ``fs`` with ZERO ellipsis."""
    lines_all: list[str] = []
    for idx, n in enumerate(notes, start=1):
        prefix = f"{idx}. "
        pw = text_width(prefix, fs)
        wrapped = _wrap_lines(n, max_w - pw - 1.5, fs)
        if not wrapped:
            continue
        lines_all.append(prefix + wrapped[0])
        for cont in wrapped[1:]:
            lines_all.append(f"    {cont}")
    return lines_all


def _draw_a3_notes_block(
    sheet: Sheet,
    x0: float,
    y_bot: float,
    max_w: float,
    notes: Sequence[str],
    fs: float = MIN_SHEET_FONT_MM,
) -> Rect:
    """Single-column ASME Y14.100 numbered notes block at ``>= 3.5 mm`` em (``>= 2.5 mm`` cap height)."""
    own = "notes"
    lh = fs * 1.19  # 4.165 mm on 3.50 mm font -> crisp leading, zero LAY-02 overlap
    lines_all = _layout_notes_lines(notes, max_w, fs)
    top_y = y_bot + len(lines_all) * lh + 1.8
    sheet.add(Text(x0, top_y + 2.3, "NOTES (GENERAL FIRST, SPECIFIC NEXT):",
                   3.6, bold=True, anchor="start", layer=TEXT, owner=own, kind="note"))
    for li, line in enumerate(lines_all):
        yy = top_y - (li + 0.55) * lh
        sheet.add(Text(x0, yy, line, fs, anchor="start", layer=TEXT, owner=own, kind="note"))
    return (x0, y_bot, x0 + max_w, top_y + 4.5)


# ===================================================================== Section E-E & Detail D


def _draw_hatch_section_e(
    sheet: Sheet,
    sl: SectionSlice,
    geo: CylindricalSegmentGeometry,
    spec: CylindricalHatchSpec,
    cx: float,
    y_arc_bot: float,
    scale: float,
    *,
    sec_letter: str = "E",
    detail_letter: str = "D",
) -> Rect:
    """Draw true-scale B-rep Section E-E (curved arc cross-section) with:
      - real OCCT outer, inner, and radial cap edges (ZERO silent wall exaggeration);
      - tightly clipped BL 0 centerline (3.5 mm overrun per CON-04 — never crosses other views);
      - radial OML curvature dimension R150.0 ±0.2 (Ø300.0 ±0.4 REF TUBE);
      - horizontal chord width dimension (SYM BL 0);
      - vertical reference rise/sagitta dimension WITHOUT Ø symbol;
      - attached Datum B (IML inner cylindrical surface) and Datum C (BL 0 TDC symmetry);
      - dashed Detail D callout circle on the right radial cut edge.
    """
    own = "section:E"
    wall_sh = geo.wall_mm * scale
    outer_style = "visible" if wall_sh >= 0.50 else ("thin" if wall_sh >= 0.24 else "hatch")
    inner_style = "visible" if wall_sh >= 0.70 else ("thin" if wall_sh >= 0.50 else "hairline")

    # Map local (Y, Z) -> sheet (cx + Y*scale, y_arc_bot + (Z - geo.z_min)*scale)
    def sx(y_mod: float) -> float:
        return cx + y_mod * scale

    def sz(z_mod: float) -> float:
        return y_arc_bot + (z_mod - geo.z_min) * scale

    y_crown_out = sz(geo.r_out)
    y_crown_in = sz(geo.r_in)
    x_left_oml = sx(geo.y_min)
    x_right_oml = sx(geo.y_max)
    y_oml_edge = sz(geo.oml_z_edge)

    for pts, kind in sl.polylines:
        if len(pts) < 2:
            continue
        spts = [(sx(py), sz(pz)) for py, pz in pts]
        st = outer_style if kind == "outer" else (inner_style if kind == "inner" else "hairline")
        sheet.add(Poly(spts, layer=VISIBLE, style=st, closed=False, owner=own))

    # Tightly clipped vertical BL 0 TDC axis mark (uses style="center" when outer arc is "visible" so CON-04
    # measures exact 3.5 mm overrun; uses thin TDC axis tick when true-scale thin wall renders at thin/hairline)
    cl_style = "center" if outer_style == "visible" else "thin"
    cl_layer = CENTER if outer_style == "visible" else DIMS
    sheet.add(Line(cx, y_crown_in - 3.5, cx, y_crown_out + 3.5, layer=cl_layer, style=cl_style, owner="center:secE"))

    # Physical IML TDC witness mark at 12 o'clock + Datum C attached via leader going up-left
    sheet.add(Poly(
        [(cx - 0.9, y_crown_in), (cx, y_crown_in - 1.2), (cx + 0.9, y_crown_in)],
        layer=VISIBLE, style="thin", closed=False, owner="datum:C_mark",
    ))
    _draw_leader_with_fcf(
        sheet,
        cx,
        y_crown_in,
        cx - 12.0,
        y_crown_out + 11.5,
        ["BL 0 (TDC)"],
        datum_letter="C",
        datum_dir="up",
        fs=MIN_SHEET_FONT_MM,
        owner="datum:C",
    )

    # Radial OML curvature callout pointing radially inward onto the outer arc (bounded away from 0° TDC)
    if geo.included_angle_deg <= 0.5:
        raise ValueError(f"Cylindrical segment included_angle_deg={geo.included_angle_deg} too narrow to draft")
    ang_deg = min(22.0, max(min(5.0, 0.45 * geo.included_angle_deg), 0.45 * geo.included_angle_deg))
    if geo.included_angle_deg >= 12.0:
        ang_deg = max(5.0, ang_deg)
    ang_r = math.radians(ang_deg)
    ax_r = sx(geo.r_out * math.sin(ang_r))
    ay_r = sz(geo.r_out * math.cos(ang_r))
    kx_r = min(ax_r + 10.0 * math.sin(ang_r) + 5.0, sheet.width - INNER_MARGIN - 44.0)
    ky_r = y_crown_out + 13.5
    _draw_leader_with_fcf(
        sheet,
        ax_r,
        ay_r,
        kx_r,
        ky_r,
        [f"R{geo.r_out:.1f} ±{spec.radius_tol_mm:g} OML",
         f"(Ø{geo.od_mm:.1f} ±{spec.od_tol_mm:g} REF)"],
        fs=MIN_SHEET_FONT_MM,
        owner="dim:secE_R",
    )

    # Datum B attached cleanly to inner cylindrical arc (IML) inside the open pocket under the arch.
    # Place the Datum B triangle centered on the horizontal shoulder midpoint (0.5*(kx+ex)) so its entire
    # base sits flush on the shoulder line (zero overhang -> passes LAY-05 & TOL-09 cleanly).
    ang_b = math.radians(-min(10.0, 0.25 * geo.included_angle_deg))
    ax_b = sx(geo.r_in * math.sin(ang_b))
    ay_b = sz(geo.r_in * math.cos(ang_b))
    kx_b = cx - 4.0
    ky_b = y_arc_bot + 2.0
    _draw_leader_with_fcf(
        sheet,
        ax_b,
        ay_b,
        kx_b,
        ky_b,
        [f"R{geo.r_in:.2f} IML"],
        datum_letter=None,
        fs=MIN_SHEET_FONT_MM,
        owner="datum:B",
    )
    sh_b_mid = kx_b + (3.0 if kx_b >= ax_b else -3.0)
    _draw_datum_symbol(sheet, sh_b_mid, ky_b, "B", direction="down", stem=5.5, box_s=6.4, owner="datum:B")

    # Vertical reference rise/sagitta dimension on LEFT of arc — EXPLICITLY NO Ø SYMBOL!
    x_dim_v = x_left_oml - 11.0
    _draw_dim_v(
        sheet,
        y_arc_bot,
        y_crown_out,
        x_left_oml,
        cx,
        x_dim_v,
        f"({geo.sagitta_mm:.1f})",
        fs=MIN_SHEET_FONT_MM,
        owner="dim:secE_rise",
        text_side="top",
    )

    # Horizontal chord width dimension cleanly BELOW arc & Datum B box, clamped clear of bottom frame
    _, fy0_sh, _, _ = _inner_frame(sheet)
    y_dim_chord = max(fy0_sh + 16.0, y_arc_bot - 17.5)
    chord_lbl = f"{geo.oml_chord_width_mm:.1f} ±{spec.chord_tol_mm:g} CHORD"
    _draw_dim_h(
        sheet,
        x_left_oml,
        x_right_oml,
        y_oml_edge,
        y_oml_edge,
        y_dim_chord,
        chord_lbl,
        fs=MIN_SHEET_FONT_MM,
        owner="dim:secE_chord",
    )

    # Dashed Detail D callout circle on the RIGHT radial cut edge (same Y-Z plane as Detail D per ASME Y14.3 §4.6!)
    det_r = 4.6
    sheet.add(Circle(x_right_oml, y_oml_edge, det_r, layer=DIMS, style="hidden", owner="detail:circle"))
    sheet.add(Text(x_right_oml + det_r + 3.2, y_oml_edge + 3.0, detail_letter, 3.8, bold=True,
                   layer=TEXT, owner="detail:circle", kind="label"))

    # Section title & derived reference arc/angle subtitle (no over-constrained closed tolerance chain!)
    sc_lbl = scale_label(scale)
    sheet.add(Text(
        cx,
        y_dim_chord - 7.5,
        f"SECTION {sec_letter}-{sec_letter} (STA {sl.x_station:.1f} — TRUE SCALE {sc_lbl})",
        3.6,
        bold=True,
        layer=TEXT,
        owner=own,
        kind="label",
    ))
    sym_tag = "SYM BL 0" if geo.symmetric_chord else "ASYM"
    sheet.add(Text(
        cx,
        y_dim_chord - 12.2,
        f"({geo.included_angle_deg:.2f}° ARC / {geo.oml_arc_length_mm:.1f} OML ARC, {sym_tag})",
        MIN_SHEET_FONT_MM,
        layer=TEXT,
        owner=own,
        kind="label",
    ))
    return (x_dim_v - 10.0, y_dim_chord - 15.0, x_right_oml + det_r + 8.0, ky_r + 6.0)


def _draw_detail_hatch_wall(
    sheet: Sheet,
    geo: CylindricalSegmentGeometry,
    spec: CylindricalHatchSpec,
    cx: float,
    cy: float,
    scale: float = 5.0,
    *,
    detail_letter: str = "D",
) -> Rect:
    """Draw Detail D — Wall & Radial Trim Edge at TRUE ISOTROPIC SCALE (5:1: 0.55 mm -> 2.75 mm).
    Renders the true curved OML/IML arcs and radial cut edge (rotated locally horizontal for clarity)
    with 45-deg laminate cross-hatching, wall thickness ±10% dimension, and edge-seal/gap callout."""
    own = "detail:D"
    t_sh = geo.wall_mm * scale
    r_out_sh = geo.r_out * scale
    r_in_sh = geo.r_in * scale
    stub_sh = 44.0  # 8.8 mm true arc stub at 5:1 (compact, generous label room)
    dtheta = stub_sh / r_out_sh
    n_arc = 28

    # Arc runs from theta = -dtheta (left break end) to theta = 0.0 (right radial trim face)
    # Place center of curvature below (cx_arc, cy_arc) so right radial face is cleanly vertical at x = x_edge!
    x_edge = cx + 18.0
    y_iml_edge = cy
    y_oml_edge = cy + t_sh
    cy_center = y_oml_edge - r_out_sh

    outer_pts = [
        (x_edge + r_out_sh * math.sin(th), cy_center + r_out_sh * math.cos(th))
        for th in np.linspace(-dtheta, 0.0, n_arc)
    ]
    inner_pts = [
        (x_edge + r_in_sh * math.sin(th), cy_center + r_in_sh * math.cos(th))
        for th in np.linspace(0.0, -dtheta, n_arc)
    ]
    wall_poly = outer_pts + inner_pts

    sheet.add(Poly(wall_poly, layer=VISIBLE, style="thin", fill_rgb=(0.91, 0.94, 0.97), stroke=False, owner=own))
    sheet.add(Poly(wall_poly, layer=VISIBLE, style="visible", closed=True, owner=own))

    # Crisp 45-deg laminate cross-hatch strokes strictly between true inner and outer arcs
    x_l = outer_pts[0][0]
    step_h = 3.2
    xh = x_l + 2.2
    while xh < x_edge - 1.2:
        # Interpolate local arc Y at xh (bottom) and xh + t_sh (top); skip invalid points outside circle
        dx_bot = xh - x_edge
        x_top = min(x_edge, xh + t_sh)
        dx_top = x_top - x_edge
        inner_arg = r_in_sh * r_in_sh - dx_bot * dx_bot
        outer_arg = r_out_sh * r_out_sh - dx_top * dx_top
        if inner_arg <= 1e-6 or outer_arg <= 1e-6:
            xh += step_h
            continue
        y_bot = cy_center + math.sqrt(inner_arg)
        y_top = cy_center + math.sqrt(outer_arg)
        if x_top > xh + 0.5:
            sheet.add(Line(xh, y_bot, x_top, y_top, layer=DIMS, style="hatch", owner=own))
        xh += step_h

    # Jagged partial-section break line at left continuation end
    y_l_in = inner_pts[-1][1]
    y_l_out = outer_pts[0][1]
    sheet.add(Poly(
        [
            (x_l, y_l_in - 2.0),
            (x_l - 1.1, y_l_in + t_sh * 0.35),
            (x_l + 1.1, y_l_in + t_sh * 0.70),
            (x_l, y_l_out + 2.2),
        ],
        layer=DIMS,
        style="thin",
        closed=False,
        owner=own,
    ))

    # True radial wall thickness dimension on RIGHT of the vertical radial trim face (ZERO crossings!)
    x_ext_end = x_edge + 12.5
    x_arr = x_edge + 9.5
    sheet.add(Line(x_edge + 1.5, y_iml_edge, x_ext_end, y_iml_edge, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_edge + 1.5, y_oml_edge, x_ext_end, y_oml_edge, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_arr, y_iml_edge - 5.5, x_arr, y_iml_edge, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_arr, y_oml_edge, x_arr, y_oml_edge + 7.5, layer=DIMS, style="thin", owner=own))
    sheet.add(arrowhead((x_arr, y_iml_edge), (0.0, 1.0), own, length=2.4, width=0.85))
    sheet.add(arrowhead((x_arr, y_oml_edge), (0.0, -1.0), own, length=2.4, width=0.85))
    sheet.add(Text(x_arr + 2.2, y_oml_edge + 5.5, f"{geo.wall_mm:.2f} ±{spec.wall_tol_pct:g}%",
                   MIN_SHEET_FONT_MM, anchor="start", layer=TEXT, owner=own, kind="dim"))
    sheet.add(Text(x_arr + 2.2, y_oml_edge + 10.5, "WALL (±45°)",
                   MIN_SHEET_FONT_MM, anchor="start", layer=TEXT, owner=own, kind="dim"))

    # OML & IML surface callouts cleanly above & below the curved stub
    x_mid_arc = 0.5 * (x_l + x_edge)
    y_mid_out = outer_pts[n_arc // 2][1]
    y_mid_in = inner_pts[n_arc // 2][1]
    sheet.add(Text(x_mid_arc, y_mid_out + 5.8, f"OML (R{geo.r_out:.1f} ±{spec.radius_tol_mm:g})",
                   MIN_SHEET_FONT_MM, anchor="middle", layer=TEXT, owner=own, kind="dim"))
    iml_tag = f" / {spec.iml_hold_tag}" if spec.iml_hold_tag else ""
    sheet.add(Text(x_mid_arc, y_mid_in - 6.0, f"IML (R{geo.r_in:.2f} CAD{iml_tag})",
                   MIN_SHEET_FONT_MM, anchor="middle", layer=TEXT, owner=own, kind="dim"))

    # Radial cut edge & mating gap callout below IML label
    gap_txt = (
        f"RADIAL TRIM EDGE ({spec.mating_gap_mm:g} NOM GAP TO {spec.mating_part})"
        if spec.mating_part and spec.mating_gap_mm is not None
        else "RADIAL TRIM EDGE — DEBURR & SEAL"
    )
    sheet.add(Text(cx + 8.0, y_iml_edge - 12.0, gap_txt,
                   MIN_SHEET_FONT_MM, anchor="middle", layer=TEXT, owner=own, kind="dim"))

    sc_lbl = scale_label(scale)
    sheet.add(Text(cx + 8.0, y_iml_edge - 17.5,
                   f"DETAIL {detail_letter} — WALL & TRIM EDGE (TRUE SCALE {sc_lbl})",
                   3.6, bold=True, anchor="middle", layer=TEXT, owner=own, kind="label"))
    return (x_l - 4.0, y_iml_edge - 20.0, x_arr + 34.0, y_oml_edge + 14.0)


# ===================================================================== Main Composer


def draft_cylindrical_hatch_sheet(spec: CylindricalHatchSpec) -> CylindricalHatchResult:
    """Compose a complete ASME Y14.100 / Y14.5-2018 / Y14.37 / Y14.41 ISO A3/A2 drawing sheet
    for ANY thin-walled partial-arc cylindrical shell / curved hatch STEP solid."""
    raw = _load_ocp_shape(spec.step_path)
    geo = analyze_cylindrical_segment(raw)

    A = np.array(geo.axis_dir, dtype=float)
    V = np.array(geo.crown_dir, dtype=float)
    v_top = project_view(raw, "top", A, V, hidden=False)
    v_iso = project_view(raw, "iso", A, V, hidden=False)

    # Tighten projected bboxes directly from visible vertices
    for vw in (v_top, v_iso):
        pts = [p for pl in vw.visible for p in pl]
        if pts:
            vw.bbox = (
                min(p[0] for p in pts),
                min(p[1] for p in pts),
                max(p[0] for p in pts),
                max(p[1] for p in pts),
            )

    sec_x = float(spec.section_x) if spec.section_x is not None else round(geo.x_mid, 1)
    sec = _extract_segment_section_local(raw, geo, sec_x)

    # Bare CAD mass computed live from B-rep volume unless explicitly overridden
    bare_mass_kg = geo.volume_mm3 * (spec.density_g_cm3 / 1e6)
    mass_kg = spec.mass_kg if spec.mass_kg is not None else bare_mass_kg

    # Resolve date deterministically: spec.date -> latest RevisionRow.date -> UTC today
    date_provenance = "spec.date"
    eff_date = (spec.date or "").strip()
    if not eff_date:
        rev_dates = [r.date.strip() for r in spec.revisions if getattr(r, "date", "") and r.date.strip()]
        if rev_dates:
            eff_date = rev_dates[-1]
            date_provenance = "revisions"
        else:
            eff_date = _dt.datetime.now(_dt.timezone.utc).date().isoformat()
            date_provenance = "utc_today"

    # Sheet size & ISO 5455 standard scales
    sz = spec.sheet_size
    W, H = ISO_SHEETS[sz]
    sh = Sheet(width=W, height=H, size_name=sz)
    fx0, fy0, fx1, fy1 = _draw_zoned_border(sh)

    is_unsigned = not (spec.checked_by.strip() and spec.approved_by.strip())
    release_status = (
        "PRE-RELEASE / CHECK PRINT — PENDING SIGN-OFF"
        if is_unsigned
        else "RELEASED FOR PRODUCTION"
    )
    watermark = spec.watermark
    if watermark is None and is_unsigned:
        watermark = "PRE-RELEASE — CHECK PRINT"

    # Choose principal plan scale (ISO 5455) so Top Plan View fits cleanly left of right tables and above notes
    plan_w_raw = max(1e-6, v_top.bbox[2] - v_top.bbox[0])
    plan_h_raw = max(1e-6, v_top.bbox[3] - v_top.bbox[1])
    right_tbl_w = 152.0 if W < 500.0 else 196.0
    max_plan_w = (fx1 - right_tbl_w) - fx0 - 16.0  # ~224 mm on A3
    # Notes block sits bottom-left: compute its exact height BEFORE placing views!
    tb_w = 158.0 if W < 500.0 else 196.0
    notes_max_w = (fx1 - tb_w) - fx0 - 5.0  # 229 mm on A3
    notes_rect = _draw_a3_notes_block(sh, x0=fx0 + 2.5, y_bot=fy0 + 2.0, max_w=notes_max_w,
                                      notes=spec.notes, fs=MIN_SHEET_FONT_MM)
    max_plan_h = max(24.0, (fy1 - 22.0) - (notes_rect[3] + 12.0))

    plan_scales = [c for c in STANDARD_SCALES if c <= 2.0]
    sc = plan_scales[-1]
    plan_scale_fits = False
    for cand in plan_scales:
        if plan_w_raw * cand <= max_plan_w + 1.0 and plan_h_raw * cand <= max_plan_h:
            sc = cand
            plan_scale_fits = True
            break
    if not plan_scale_fits:
        _LOG.warning("No ISO 5455 scale <= 2:1 fits plan view %gx%g into %gx%g; using %s",
                     plan_w_raw, plan_h_raw, max_plan_w, max_plan_h, scale_label(sc))
    sc_str = scale_label(sc)

    # Section E-E scale: prefer 1:1 when arc fits cleanly in right column, else shrink from STANDARD_SCALES
    sec_avail_w = max(40.0, (fx1 - (fx0 + 8.0 + plan_w_raw * sc + 30.0)) - 18.0)
    sec_scales = [c for c in STANDARD_SCALES if c <= 1.0]
    if geo.oml_chord_width_mm * 1.0 <= sec_avail_w and geo.oml_chord_width_mm <= 165.0 and sc >= 1.0:
        sec_sc = 1.0
    else:
        sec_sc = next(
            (c for c in sec_scales if c <= 0.5 and geo.oml_chord_width_mm * c <= min(115.0, sec_avail_w)),
            sec_scales[-1],
        )
    sec_sc_str = scale_label(sec_sc)

    det_sc = 5.0
    det_sc_str = scale_label(det_sc)

    iso_w_raw = max(1e-6, v_iso.bbox[2] - v_iso.bbox[0])
    iso_h_raw = max(1e-6, v_iso.bbox[3] - v_iso.bbox[1])
    iso_scales = [c for c in STANDARD_SCALES if c <= 0.5]
    iso_sc = iso_scales[-1]
    iso_scale_fits = False
    for cand_iso in iso_scales:
        if iso_w_raw * cand_iso <= 95.0 and iso_h_raw * cand_iso <= 54.0:
            iso_sc = cand_iso
            iso_scale_fits = True
            break
    iso_sc_str = scale_label(iso_sc)

    # Fixed blocks: Title Block (bottom-right), Revisions + Winding Schedule (top-right)
    tb_rect = _draw_a3_title_block(sh, spec, sc_str, release_status, mass_kg, date_str=eff_date)
    revs = list(spec.revisions) or [
        RevisionRow(spec.revision, "ALL", "Initial Rev check print (pending sign-off)", eff_date, "")
    ]
    rev_rect = _draw_a3_revision_block(
        sh, revs, width=right_tbl_w, max_height=max(24.0, fy1 - tb_rect[3] - 40.0)
    )
    ply_rect = rev_rect
    if spec.winding_rows:
        ply_rect = _draw_a3_winding_table(
            sh,
            x0=fx1 - right_tbl_w,
            y_top=rev_rect[1] - 2.5,
            width=right_tbl_w,
            title=spec.winding_title,
            rows=spec.winding_rows,
            footer=spec.winding_footer,
        )

    # ===================================================================== TOP PLAN VIEW (UPPER-LEFT)
    vw_sh = plan_w_raw * sc
    vh_sh = plan_h_raw * sc
    ox_plan = fx0 + 8.0
    tall_plan = vh_sh > 120.0
    if tall_plan:
        # Sit cleanly between Notes top + title band and top axial dim + Origin (keeps clusters unbridged for LAY-07)
        y_plan_lo = min(fy1 - 22.5 - vh_sh, notes_rect[3] + 16.5)
        y_plan_lo = max(notes_rect[3] + 14.5, y_plan_lo)
    else:
        y_plan_lo = fy1 - 25.0 - vh_sh

    top_rect = _draw_projected_view(sh, v_top, ox_plan, y_plan_lo, sc, owner="view:top")

    # Horizontal BL 0 centerline across Top Plan View (exact 3.5 mm overrun per CON-04!)
    ym_top = 0.5 * (top_rect[1] + top_rect[3])
    sh.add(Line(top_rect[0] - 3.5, ym_top, top_rect[2] + 3.5, ym_top,
                layer=CENTER, style="center", owner="center:top"))

    # Orientation markers inside Top Plan View (cleanly clear of outlines, centerline & cutting plane!)
    sh.add(Text(top_rect[0] + 4.0, top_rect[3] - 4.5, "STBD (+Y)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="label:top", kind="label"))
    sh.add(Text(top_rect[0] + 4.0, top_rect[1] + 4.5, "PORT (-Y)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="label:top", kind="label"))
    sh.add(Text(top_rect[0] + 4.0, ym_top + 3.8, "BL 0", MIN_SHEET_FONT_MM,
                bold=True, anchor="start", layer=TEXT, owner="label:top", kind="label"))

    # Horizontal axial length dimension cleanly above Top Plan View & cutting plane top arrow E
    y_dim_len = top_rect[3] + 9.4
    _draw_dim_h(sh, top_rect[0], top_rect[2], top_rect[3], top_rect[3], y_dim_len,
                f"{geo.length_mm:.1f} ±{spec.length_tol_mm:g}", fs=MIN_SHEET_FONT_MM, owner="dim:top_L")

    # Datum A squarely attached to forward trimmed end face (X = x_min) vertical extension line (never crossing Origin!)
    y_a_ext = min(fy1 - 2.0, y_dim_len + 6.5)
    sh.add(Line(top_rect[0], y_dim_len + 2.2, top_rect[0], y_a_ext, layer=DIMS, style="thin", owner="datum:A_ext"))
    _draw_datum_symbol(sh, top_rect[0], min(fy1 - 4.0, y_dim_len + 4.2), "A", direction="right",
                       stem=4.5, box_s=6.0, owner="datum:A")

    # Coordinate origin strictly RIGHT of Datum A box & ABOVE axial dimension (zero crossings!)
    origin_y = min(fy1 - 3.6, y_dim_len + 9.0)
    sh.add(Text(top_rect[0] + 15.5, origin_y,
                f"ORIGIN: X=0 AT DATUM A (STA {geo.x_min:.1f}), +X AFT, +Y STBD, +Z TDC",
                MIN_SHEET_FONT_MM, bold=True, anchor="start", layer=TEXT, owner="origin", kind="label"))

    # Cutting Plane E-E across mid-length of Top Plan View (matches Section E-E per CON-06 / G-09!)
    x_sec_sh = top_rect[0] + (sec_x - geo.x_min) * sc
    _draw_cutting_plane(sh, x_sec_sh, top_rect[1], top_rect[3], "E", look_left=True, owner="sec:E")

    # Attached ASME Y14.5 Profile FCF [⌓ | 1.0 | A | B | C] + View Title + Fibre Arrow (ZERO crossings!)
    if tall_plan or vw_sh < 140.0:
        if tall_plan:
            # Tall 1:1 plan (e.g. 106-F): leader inward from right contour edge into open upper-right quadrant
            # (strictly clear of cutting plane E-E, BL 0 centerline, and outer frame; keeps cluster tight for LAY-07!)
            ax_fcf, ay_fcf = _snap_to_view_edge(v_top, ox_plan, y_plan_lo, sc, top_rect[2], top_rect[3] - 20.0)
            _draw_leader_with_fcf(
                sh,
                ax_fcf,
                ay_fcf,
                top_rect[2] - 12.0,
                top_rect[3] - 32.0,
                ["CONTOUR (NOTE 4)"],
                fcf_cells=["⌓", f"{spec.profile_tol_mm:.1f}", "A", "B", "C"],
                fs=MIN_SHEET_FONT_MM,
                owner="fcf:profile",
            )
        else:
            ax_fcf, ay_fcf = _snap_to_view_edge(v_top, ox_plan, y_plan_lo, sc, top_rect[2], top_rect[3] - 18.0)
            _draw_leader_with_fcf(
                sh,
                ax_fcf,
                ay_fcf,
                top_rect[2] + 9.0,
                top_rect[3] - 4.0,
                ["CONTOUR", "(NOTE 4)"],
                fcf_cells=["⌓", f"{spec.profile_tol_mm:.1f}", "A", "B", "C"],
                fs=MIN_SHEET_FONT_MM,
                owner="fcf:profile",
            )
        # View title cleanly below Top Plan View, starting strictly RIGHT of cutting-plane bottom arrow E!
        sh.add(Text(x_sec_sh + 3.5, top_rect[1] - 7.5,
                    f"TOP PLAN VIEW (LOOKING DOWN FROM TDC) — SCALE {sc_str}",
                    3.6, bold=True, anchor="start", layer=TEXT, owner="label:top", kind="label"))
        # Composite fibre axis arrow cleanly centered in the open lower-right quadrant (strictly right of E-E!)
        if tall_plan:
            _draw_fibre_arrow(sh, 0.5 * (x_sec_sh + top_rect[2]), top_rect[1] + 28.0,
                              length=34.0, label=spec.fibre_axis_label, fs=MIN_SHEET_FONT_MM)
        else:
            _draw_fibre_arrow(sh, top_rect[2] + 38.0, top_rect[1] + 24.0,
                              length=34.0, label=spec.fibre_axis_label, fs=MIN_SHEET_FONT_MM)
    else:
        # Wide 1:2 plan (e.g. 101-F): Top Plan View title strictly BELOW cutting plane E (-13 mm),
        # Fibre arrow cleanly below title (-26 mm), Profile FCF leadered off far bottom-right edge clear of title & iso!
        title_cx = 0.5 * (top_rect[0] + top_rect[2]) + 28.0
        sh.add(Text(title_cx, top_rect[1] - 13.0,
                    f"TOP PLAN VIEW (LOOKING DOWN FROM TDC) — SCALE {sc_str}",
                    3.6, bold=True, anchor="middle", layer=TEXT, owner="label:top", kind="label"))
        _draw_fibre_arrow(sh, title_cx + 4.0, top_rect[1] - 26.5,
                          length=38.0, label=spec.fibre_axis_label, fs=MIN_SHEET_FONT_MM)
        ax_fcf, ay_fcf = _snap_to_view_edge(v_top, ox_plan, y_plan_lo, sc, top_rect[2] - 8.0, top_rect[1])
        _draw_leader_with_fcf(
            sh,
            ax_fcf,
            ay_fcf,
            ax_fcf - 6.0,
            top_rect[1] - 39.0,
            ["CONTOUR / TRIM EDGES (NOTE 4)"],
            fcf_cells=["⌓", f"{spec.profile_tol_mm:.1f}", "A", "B", "C"],
            fs=MIN_SHEET_FONT_MM,
            owner="fcf:profile",
        )

    # ===================================================================== DETAIL D (LOWER-RIGHT ABOVE TITLE BLOCK)
    det_cx = tb_rect[0] + 64.0 if tall_plan else tb_rect[0] + 58.0
    det_cy = tb_rect[3] + 24.0
    det_rect = _draw_detail_hatch_wall(sh, geo, spec, det_cx, det_cy, scale=det_sc, detail_letter="D")

    # ===================================================================== SECTION E-E (MIDDLE-RIGHT, clamped inside frame & clear of Detail D / tables)
    sec_w_sh = geo.oml_chord_width_mm * sec_sc
    sec_h_sh = geo.sagitta_mm * sec_sc
    min_sec_cx = max(top_rect[2] + 18.0, fx0 + 24.0) + sec_w_sh / 2.0
    max_sec_cx = fx1 - 14.0 - sec_w_sh / 2.0
    if tall_plan and sec_sc >= 1.0:
        raw_sec_cx = fx1 - 14.0 - sec_w_sh / 2.0
    else:
        raw_sec_cx = fx1 - right_tbl_w / 2.0 - 2.0
    sec_cx = max(min_sec_cx, min(max_sec_cx, raw_sec_cx)) if max_sec_cx >= min_sec_cx else 0.5 * (min_sec_cx + max_sec_cx)
    sec_bot_floor = max(fy0 + 34.0, det_rect[3] + 34.0)
    sec_bot_ceil = ply_rect[1] - sec_h_sh - 25.0
    y_sec_arc_bot = min(sec_bot_ceil, 174.0)
    y_sec_arc_bot = max(min(sec_bot_floor, sec_bot_ceil), y_sec_arc_bot)
    _draw_hatch_section_e(sh, sec, geo, spec, sec_cx, y_sec_arc_bot, sec_sc, sec_letter="E", detail_letter="D")

    # ===================================================================== ISOMETRIC VIEW (REF, clamped non-overlapping within frame)
    iso_w = iso_w_raw * iso_sc
    iso_h = iso_h_raw * iso_sc

    def _rects_overlap(a: Rect, b: Rect, pad: float = 2.0) -> bool:
        return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])

    iso_omitted = False
    if tall_plan:
        iso_x0 = max(fx0 + 6.0, top_rect[2] + 15.0)
        iso_y0 = max(tb_rect[3] + 37.0, notes_rect[3] + 24.0, det_rect[3] + 16.0)
        iso_x0 = min(iso_x0, fx1 - iso_w - 6.0)
        iso_y0 = min(iso_y0, fy1 - iso_h - 6.0)
    else:
        iso_x0 = fx0 + 10.0
        iso_y0 = notes_rect[3] + 13.0
        if iso_y0 + iso_h > top_rect[1] - 7.5:
            iso_y0 = max(notes_rect[3] + 11.5, top_rect[1] - 7.5 - iso_h)
        iso_x0 = min(iso_x0, fx1 - tb_w - iso_w - 4.0)
    iso_cand: Rect = (iso_x0, iso_y0 - 11.0, iso_x0 + iso_w, iso_y0 + iso_h)
    blockers = (top_rect, notes_rect, tb_rect, det_rect)
    if iso_cand[0] < fx0 or iso_cand[2] > fx1 or iso_cand[1] < fy0 or iso_cand[3] > fy1 or any(
        _rects_overlap(iso_cand, blk, pad=1.0) for blk in blockers
    ):
        for cand_s in [c for c in STANDARD_SCALES if c < iso_sc and c >= 0.05]:
            iw_c, ih_c = iso_w_raw * cand_s, iso_h_raw * cand_s
            cx_c = max(fx0 + 6.0, min(fx1 - iw_c - 6.0, iso_x0))
            cy_c = max(fy0 + 14.0, min(fy1 - ih_c - 6.0, iso_y0))
            cand_r = (cx_c, cy_c - 11.0, cx_c + iw_c, cy_c + ih_c)
            if not any(_rects_overlap(cand_r, blk, pad=1.0) for blk in blockers):
                iso_sc, iso_w, iso_h, iso_x0, iso_y0 = cand_s, iw_c, ih_c, cx_c, cy_c
                iso_sc_str = scale_label(iso_sc)
                break
        else:
            if not (fx0 <= iso_x0 and iso_x0 + iso_w <= fx1 and fy0 + 11.0 <= iso_y0 and iso_y0 + iso_h <= fy1):
                iso_omitted = True
                iso_sc_str = "-"

    if not iso_omitted:
        iso_rect = _draw_projected_view(sh, v_iso, iso_x0, iso_y0, iso_sc, owner="view:iso")
        iso_cx = 0.5 * (iso_rect[0] + iso_rect[2])
        if tall_plan:
            sh.add(Text(iso_cx, iso_rect[1] - 5.2, "ISOMETRIC VIEW (REF)",
                        3.5, bold=True, layer=TEXT, owner="view:iso", kind="label"))
            sh.add(Text(iso_cx, iso_rect[1] - 9.8, f"SCALE {iso_sc_str}",
                        3.5, bold=True, layer=TEXT, owner="view:iso", kind="label"))
        else:
            sh.add(Text(iso_cx, iso_rect[1] - 5.0,
                        f"ISOMETRIC VIEW (REF) — SCALE {iso_sc_str}",
                        3.5, bold=True, layer=TEXT, owner="view:iso", kind="label"))

    width_share = vw_sh / W
    summary = {
        "part_number": spec.part_number,
        "revision": spec.revision,
        "date": eff_date,
        "date_provenance": date_provenance,
        "plan_scale_fits": plan_scale_fits,
        "iso_scale_fits": iso_scale_fits,
        "iso_omitted": iso_omitted,
        "description": sanitize_drawing_title(spec.description),
        "sheet": sz,
        "scale": sc_str,
        "section_scale": sec_sc_str,
        "detail_scale": det_sc_str,
        "iso_scale": iso_sc_str,
        "largest_view_width_mm": round(vw_sh, 2),
        "width_share": round(width_share, 4),
        "cad_length_mm": round(geo.length_mm, 3),
        "cad_chord_width_mm": round(geo.oml_chord_width_mm, 3),
        "cad_sagitta_mm": round(geo.sagitta_mm, 3),
        "cad_r_out_mm": round(geo.r_out, 3),
        "cad_r_in_mm": round(geo.r_in, 3),
        "cad_wall_mm": round(geo.wall_mm, 4),
        "cad_included_angle_deg": round(geo.included_angle_deg, 3),
        "cad_oml_arc_mm": round(geo.oml_arc_length_mm, 3),
        "cad_volume_mm3": round(geo.volume_mm3, 2),
        "cad_bare_mass_kg": round(bare_mass_kg, 5),
        "sheet_mass_kg": round(mass_kg, 5),
        "section_x": sec_x,
        "release_status": release_status,
    }

    return CylindricalHatchResult(
        sheet=sh,
        geometry=geo,
        section=sec,
        scale=sc,
        scale_text=sc_str,
        section_scale=sec_sc,
        section_scale_text=sec_sc_str,
        detail_scale=det_sc,
        detail_scale_text=det_sc_str,
        iso_scale=iso_sc,
        iso_scale_text=iso_sc_str,
        width_share=width_share,
        release_status=release_status,
        watermark=watermark,
        summary=summary,
    )


def _safe_hatch_slug(raw: str, fallback: str) -> str:
    """Sanitize a filename component and strip traversal segments."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "").strip())
    cleaned = cleaned.replace("..", "_").strip("._-")
    return cleaned or fallback


def write_cylindrical_hatch_drawing(
    spec: CylindricalHatchSpec,
    out_dir: str | Path,
    *,
    png_dpi: int | None = 150,
) -> tuple[CylindricalHatchResult, dict[str, Path]]:
    """Generate and export SVG, PDF (with clean owner metadata & Subject), DXF, and optional PNG."""
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    res = draft_cylindrical_hatch_sheet(spec)
    safe_pn = _safe_hatch_slug(spec.part_number, "part")
    safe_rev = _safe_hatch_slug(spec.revision, "0")
    stem = f"{safe_pn}_{safe_rev}"
    svg_p = (out / f"{stem}.svg").resolve()
    pdf_p = (out / f"{stem}.pdf").resolve()
    dxf_p = (out / f"{stem}.dxf").resolve()
    for p_out in (svg_p, pdf_p, dxf_p):
        if not p_out.is_relative_to(out):
            raise ValueError(f"refusing to write outside output directory {out}: {p_out}")

    clean_desc = sanitize_drawing_title(spec.description)
    subj = f"{spec.part_number} Rev {spec.revision} — {clean_desc}"
    meta = {
        "author": spec.owner,
        "creator": spec.owner,
        "producer": spec.owner,
        "subject": subj,
    }
    write_svg(res.sheet, str(svg_p), watermark=res.watermark)
    write_pdf(res.sheet, str(pdf_p), title=subj, metadata=meta, watermark=res.watermark)
    write_dxf(res.sheet, str(dxf_p), metadata=meta)

    files: dict[str, Path] = {"svg": svg_p, "pdf": pdf_p, "dxf": dxf_p}
    if png_dpi:
        png_p = (out / f"{stem}.png").resolve()
        if not png_p.is_relative_to(out):
            raise ValueError(f"refusing to write PNG outside output directory {out}: {png_p}")
        rendered = False
        try:
            import fitz

            with fitz.open(str(pdf_p)) as doc:
                if doc.page_count:
                    pix = doc[0].get_pixmap(dpi=png_dpi)
                    pix.save(str(png_p))
                    rendered = True
        except ImportError:
            _LOG.debug("PyMuPDF (fitz) unavailable; falling back to pdftoppm")
        except Exception as exc:
            _LOG.warning("PyMuPDF PNG render failed (%s); falling back to pdftoppm", exc)
        if not rendered:
            import shutil
            import subprocess

            pdftoppm = shutil.which("pdftoppm")
            if pdftoppm:
                tmp_stem = (out / f"{stem}_render").resolve()
                tmp_png = (out / f"{stem}_render.png").resolve()
                if not tmp_stem.is_relative_to(out) or not tmp_png.is_relative_to(out):
                    raise ValueError(f"refusing temporary render outside output directory {out}")
                if tmp_png.exists():
                    tmp_png.unlink()
                try:
                    subprocess.run(
                        [pdftoppm, "-png", "-r", str(int(png_dpi)), "-singlefile", str(pdf_p), str(tmp_stem)],
                        check=True,
                        timeout=30,
                        capture_output=True,
                    )
                    if tmp_png.exists():
                        if png_p.exists():
                            png_p.unlink()
                        tmp_png.rename(png_p)
                        rendered = True
                except (subprocess.SubprocessError, OSError) as exc:
                    _LOG.warning("pdftoppm PNG render failed (%s); preserving SVG/PDF/DXF outputs", exc)
                finally:
                    if tmp_png.exists():
                        tmp_png.unlink()
        if rendered:
            files["png"] = png_p
    return res, files


_DENSITY_TABLE_G_CM3: tuple[tuple[tuple[str, ...], float], ...] = (
    (("titanium", "ti-6al", "ti6al"), 4.43),
    (("stainless", "steel", "4130", "304", "316", "17-4"), 7.85),
    (("aluminum", "aluminium", "6061", "7075", "2024"), 2.70),
    (("carbon", "cfrp", "graphite", "prepreg"), 1.55),
    (("aramid", "kevlar"), 1.38),
    (("e-glass", "glass", "fiberglass", "gfrp", "roving"), 1.90),
    (("petg", "pla", "abs", "nylon", "pa12", "asa", "peek"), 1.25),
)


def _resolve_material_density_g_cm3(material: str, opts: dict) -> float:
    """Resolve nominal laminate/material density (g/cm^3) from options, Vf, or material description."""
    explicit = opts.get("density_g_cm3")
    if explicit is not None and float(explicit) > 0.0:
        return float(explicit)
    low = (material or "").lower()
    base = 1.90
    for tokens, rho in _DENSITY_TABLE_G_CM3:
        if any(tok in low for tok in tokens):
            base = rho
            break
    vf = opts.get("vf")
    if vf is not None:
        vf_f = float(vf)
        if vf_f > 1.0:
            vf_f /= 100.0
        vf_f = max(0.25, min(0.80, vf_f))
        if any(t in low for t in ("carbon", "cfrp", "graphite")):
            return round(vf_f * 1.78 + (1.0 - vf_f) * 1.18, 4)
        if any(t in low for t in ("e-glass", "glass", "fiberglass", "gfrp")):
            return round(vf_f * 2.55 + (1.0 - vf_f) * 1.18, 4)
    return base


def _extract_bom_wall_mm(mat_raw: str) -> float | None:
    """Extract unit-aware wall thickness (mm) from material BOM text without latching onto OD/ID/radius."""
    s = str(mat_raw or "")
    unit_scale = {"mm": 1.0, "in": 25.4, "inch": 25.4, "inches": 25.4}
    # 1. Prefer explicitly labeled wall/thickness tokens
    for pat in (
        r"(?:wall|thk|thickness)\s*(?:[:=]|of|is)?\s*(\d+(?:\.\d+)?)\s*(mm|inches|inch|in)\b",
        r"\b(\d+(?:\.\d+)?)\s*(mm|inches|inch|in)\s*(?:wall|thk|thickness)\b",
    ):
        m = re.search(pat, s, re.IGNORECASE)
        if m:
            return float(m.group(1)) * unit_scale[m.group(2).lower()]
    # 2. Fallback to standalone dimension tokens only if not preceded/followed by OD/ID/DIA/radius/length
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(mm|inches|inch|in)\b", s, re.IGNORECASE):
        ctx_pre = s[max(0, m.start() - 12):m.start()].upper()
        ctx_post = s[m.end():min(len(s), m.end() + 12)].upper()
        if re.search(r"(?:OD|ID|DIA|RADIUS|RAD|LEN|LENGTH|Ø|R)\s*[:=]?\s*$", ctx_pre):
            continue
        if re.match(r"\s*(?:OD|ID|DIA|RADIUS|RAD|LEN|LENGTH)\b", ctx_post):
            continue
        return float(m.group(1)) * unit_scale[m.group(2).lower()]
    return None


# ===================================================================== Pipeline Adapter


def draft_cylindrical_hatch_from_part(
    part,
    step_path: str,
    geo,
    plan,
    out_dir: str,
    *,
    sheet_size: Literal["A3", "A2"] = "A3",
    notes: Sequence[str] | None = None,
    options: dict | None = None,
):
    """Adapter allowing :func:`mfgr.drawing.draft.draft_drawing` and :func:`mfgr.pipeline.run`
    to seamlessly produce a curved cylindrical-shell drawing for any partial-arc wound shell."""
    from mfgr.model import Confidence, Drawing

    opts = dict(options or {})
    meta = dict(opts.get("metadata") or {})
    owner = meta.get("author") or ""
    clean_desc = sanitize_drawing_title(part.description or part.part_number, suffix="Filament-Wound")
    raw = _load_ocp_shape(step_path)
    seg = analyze_cylindrical_segment(raw)
    mat_input = (part.material or "Filament-wound E-glass / epoxy laminate").strip()
    density_g_cm3 = _resolve_material_density_g_cm3(mat_input, opts)
    bare_kg = seg.volume_mm3 * (density_g_cm3 / 1e6)
    bare_g = bare_kg * 1000.0
    step_name = Path(step_path).name

    # Filter out stale internal review notes & raw calculated-mass duplicates if inherited from legacy drafts
    user_notes: list[str] = []
    for n in (notes or []):
        ns = str(n).strip()
        up = ns.upper()
        if not ns:
            continue
        if "LOADED FOR INTERNAL REVIEW" in up or up.startswith("CALCULATED MASS"):
            continue
        if up.startswith("OWNER:") or up.startswith("RELEASE STATUS:"):
            continue
        user_notes.append(ns.rstrip("."))

    # Build complete ASME Y14.5 / Y14.37 / Y14.41 notes directly from live CAD geometry
    sheet_notes = [
        "DIMENSIONS IN MILLIMETRES. INTERPRET PER ASME Y14.5-2018. REF DIMS IN PARENTHESES ( ).",
        "UNLESS OTHERWISE SPECIFIED: LINEAR ±0.5, RADIUS ±0.2, ANGLES ±0.5°, WALL PER WINDING TABLE.",
        f"CAD MASTER AUTHORITY (ASME Y14.41): CURVED SHELL CONTOUR & RADIAL TRIM EDGES GOVERNED BY STEP FILE {step_name} WITHIN CONTOUR FCF ON TOP PLAN VIEW.",
        f"DATUM FEATURES: A = FORWARD TRIMMED END FACE (STA {seg.x_min:.1f}); B = INNER CYLINDRICAL SURFACE (IML, R{seg.r_in:.2f} CAD); C = CLOCKING PLANE AT BL 0 (TDC).",
        "FABRICATION & EDGE FINISH: TRIM, DEBURR & SEAL ALL CUT EDGES PER PROCESS SPEC. NO FRAYED FIBRES OR DELAMINATION.",
        f"INSPECTION: ULTRASONIC WALL THICKNESS AT 8 POINTS ({seg.wall_mm:.2f} ±10%); 100% TAP TEST (ZERO DELAMINATIONS OR DRY FIBRE); VERIFY OML R{seg.r_out:.1f} & CHORD {seg.oml_chord_width_mm:.1f} FIT.",
    ]
    if part.mass_kg and abs(part.mass_kg - bare_kg) / max(bare_kg, 1e-6) > 0.10:
        sheet_notes.append(
            f"DESIGN MASS (ESTIMATE) CONTRADICTION: BARE {seg.wall_mm:.2f} mm CAD SHELL IS {bare_kg:.3f} kg "
            f"({bare_g:.1f} g ESTIMATE, ±10% BARE BAND); BOM/PART INPUT LISTS {part.mass_kg:.4f} kg "
            f"({part.mass_kg * 1000.0:.1f} g ESTIMATE) — RECONCILE UNMODELED HARDWARE ALLOWANCE PRIOR TO RELEASE."
        )
    else:
        sheet_notes.append(
            f"DESIGN MASS (ESTIMATE): {bare_kg:.3f} kg ({bare_g:.1f} g ESTIMATE, ±10% BARE SHELL INSPECTION BAND; "
            f"RECORD ACTUAL WEIGHED MASS ON TRAVELER). UNSIGNED PRE-RELEASE CHECK PRINT."
        )
    for un in user_notes:
        if un and not any(un.upper()[:28] in sn.upper() for sn in sheet_notes):
            sheet_notes.append(un.upper() + ".")

    finish_raw = (part.finish or "").strip()
    finish_clean = (
        "TRIM, DEBURR & SEAL CUT EDGES PER PROCESS SPEC"
        if not finish_raw or finish_raw.lower() == "none"
        else finish_raw
    )
    mat_raw = mat_input
    bom_wall = _extract_bom_wall_mm(mat_raw)
    if bom_wall is not None and bom_wall > 0.1 and abs(seg.wall_mm - bom_wall) / max(bom_wall, 1e-6) > 0.15:
        mat_raw = f"FILAMENT-WOUND E-GLASS / EPOXY (CAD WALL: {seg.wall_mm:.2f} mm)"
        sheet_notes.insert(
            2,
            f"LAMINATE WALL CONTRADICTION: CAD STEP WALL IS {seg.wall_mm:.2f} ±10% "
            f"(R{seg.r_out:.2f} OML / R{seg.r_in:.2f} IML) VS BOM TEXT {bom_wall:.2f} mm — RECONCILE PRIOR TO RELEASE.",
        )

    winding_rows = [
        LaminateRow(
            "SHELL",
            "Continuous E-Glass Direct Roving / Winding Epoxy",
            "±45°",
            f"{seg.wall_mm:.2f} ±10%",
        ),
    ]

    opt_date = str(opts.get("date") or "").strip()
    eff_date_opt = opt_date or _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    spec = CylindricalHatchSpec(
        step_path=step_path,
        part_number=part.part_number,
        revision=part.revision,
        description=clean_desc,
        material=mat_raw,
        finish=finish_clean,
        owner=owner,
        project=part.project or "",
        variant=part.variant or "Filament-Wound",
        mass_kg=bare_kg,
        density_g_cm3=density_g_cm3,
        mass_is_estimate=True,
        date=opt_date or None,
        drawn_by=str(opts.get("drawn_by") or ""),
        checked_by=str(opts.get("checked_by") or ""),
        approved_by=str(opts.get("approved_by") or ""),
        winding_title="WINDING SCHEDULE — FILAMENT-WOUND TUBE",
        winding_rows=winding_rows,
        winding_footer=f"WALL {seg.wall_mm:.2f} ±10% | Vf >=55% | SEAL ALL CUT EDGES",
        revisions=[
            RevisionRow(
                part.revision,
                "ALL",
                "Initial check print — pending human sign-off",
                eff_date_opt,
                "",
            )
        ],
        notes=sheet_notes,
        sheet_size=sheet_size if sheet_size in ("A3", "A2") else "A3",
    )

    os.makedirs(out_dir, exist_ok=True)
    res, files = write_cylindrical_hatch_drawing(spec, out_dir, png_dpi=None)

    from mfgr.drawing.export import read_dxf_texts
    from mfgr.drawing_lint import lint
    from mfgr.model import DrawingDimension

    owners = {getattr(el, "owner", "") or "" for el in res.sheet.prims}
    present_views: list[str] = []
    for label, prefix in (("top", "view:top"), ("section_E", "section:E"), ("detail_D", "detail:"), ("iso", "iso")):
        if any(o == prefix or o.startswith(prefix) for o in owners):
            present_views.append(label)

    dim_texts = [t for t in res.sheet.texts() if t.kind == "dim"]
    dims: list[DrawingDimension] = []
    missing: list[str] = []
    chars = list(getattr(plan, "characteristics", []) or [])
    if chars:
        rendered_vals = [t.s for t in dim_texts] + [t.s for t in res.sheet.texts() if t.kind == "note"]
        for c in chars:
            nom_s = f"{float(c.nominal):g}" if getattr(c, "nominal", None) is not None else ""
            match_txt = next((s for s in rendered_vals if nom_s and nom_s in s), None)
            if match_txt:
                dims.append(DrawingDimension(characteristic_id=c.id, view="top", text=match_txt))
            else:
                missing.append(c.id)
    else:
        for dt in dim_texts:
            dims.append(DrawingDimension(characteristic_id=None, view=(dt.owner or "sheet"), text=dt.s))

    reasons: list[str] = []
    if missing:
        reasons.append("characteristics not matched on drawing: " + ", ".join(missing))

    lint_hits = lint(str(files["svg"]))
    crit_or_major = [v for v in lint_hits if v.severity.value in ("critical", "major")]
    no_overlaps = not any(v.rule in ("LAY-02", "LAY-03", "LAY-04", "LAY-06") for v in crit_or_major)
    fits_sheet = not any(v.rule in ("LAY-01", "LAY-07", "LAY-09") for v in crit_or_major)
    if not no_overlaps:
        reasons.append("overlap or crossing violation detected by drawing linter")
    if not fits_sheet:
        reasons.append("sheet bounds or layout fit violation detected by drawing linter")

    out_ok = files["svg"].is_file() and files["pdf"].is_file() and files["dxf"].is_file()
    if out_ok:
        try:
            pdf_bytes = files["pdf"].read_bytes()
            if not pdf_bytes.startswith(b"%PDF") or not re.findall(rb"/Type\s*/Page\b", pdf_bytes):
                out_ok = False
                reasons.append("PDF verification failed")
            if len(read_dxf_texts(str(files["dxf"]))) == 0:
                out_ok = False
                reasons.append("DXF contains no readable text entities")
        except Exception as exc:
            out_ok = False
            reasons.append(f"output verification failed: {exc}")
    else:
        reasons.append("missing generated output artifact")

    views_present = len(present_views) >= 2
    if not views_present:
        reasons.append("expected orthographic/section views missing on sheet")

    geom_ok = seg.r_out > seg.r_in > 0.0 and seg.length_mm > 0.0 and 0.0 < seg.included_angle_deg < 360.0
    if not geom_ok:
        reasons.append("cylindrical segment geometry invariant failed")

    checks = {
        "all_characteristics_dimensioned": not missing,
        "no_overlaps": no_overlaps,
        "fits_sheet": fits_sheet,
        "views_present": views_present,
        "outputs_valid": out_ok,
        "geometry_matches_features": geom_ok,
    }
    fail_n = sum(1 for ok in checks.values() if not ok)
    ready = all(checks.values()) and not reasons
    score = 1.0 if ready else round(max(0.1, 1.0 - 0.15 * max(fail_n, 1)), 2)

    return Drawing(
        part_number=part.part_number,
        revision=part.revision,
        sheet=res.sheet.size_name,
        views=present_views,
        dimensions=dims,
        svg_path=str(files["svg"]),
        pdf_path=str(files["pdf"]),
        dxf_path=str(files["dxf"]),
        checks=checks,
        confidence=Confidence(
            score=score,
            ready=ready,
            reasons=reasons,
            estimates={"scale": res.scale, "section_scale": res.section_scale, "detail_scale": res.detail_scale},
        ),
    )
