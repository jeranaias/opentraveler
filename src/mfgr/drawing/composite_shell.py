"""Composite bonded-shell / flat-pattern envelope detail drawings (ASME Y14.5 / Y14.37 / Y14.100).

Generates clean, shop-ready ASME Y14.100 A2 drawings directly from live 3D STEP geometry for
composite airfoil/shell parts whose multi-body CAD models represent a bonded envelope bundling
multiple flat-cut sub-components (skins, ribs, spar webs) across controlled CNC nest sheets:

- True mirrored outboard OML elevation (RH ``+Y`` vs LH ``-Y`` genuine mirrored projection)
  with dihedral-filtered crisp silhouette & cutout edges (zero faceted hidden-line black bands);
- Clean true-scale ``SECTION A-A`` airfoil cross-section sliced directly from live OCCT B-rep
  with explicit skin wall thickness callout and single bushed torque-tube bore dimension
  (zero machined ``SLOT`` depth or airfoil leading-edge chamfer false callouts);
- Zero orphaned/broken GD&T datums (ASME Y14.41 CAD/DXF general profile control);
- ASME Y14.37 Laminate / Ply Schedule table + explicit ``0° WARP`` fiber-direction arrow;
- Bundled sub-component schedule cross-referencing exact controlled CNC nest sheets & codes;
- ASME Y14.100 zoned border, ASME Y14.35 Revision Block, ``STATUS: CHECK PRINT`` title block,
  explicit ``ESTIMATE`` mass tagging, >= 2.50 mm lettering everywhere, and zero ellipsis.
"""

from __future__ import annotations

import datetime as _dt
import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

import numpy as np

from . import titleblock as tb
from .export import read_dxf_texts, write_dxf, write_pdf, write_svg
from .kit import (
    ISO_SCALES,
    LABEL_FONT_MM,
    SHEET_FONT_MM,
    _dim_h,
    _dim_v,
    _draw_leader_text,
    _fmt_dim,
    _scale_str,
    _wrap_notes,
)
from .sheet import (
    BORDER,
    CENTER,
    DIMS,
    HIDDEN,
    TEXT,
    VISIBLE,
    Line,
    Poly,
    Rect,
    Sheet,
    Text,
    arrowhead,
    wrap_text,
)
from .views import View, project_view

_log = logging.getLogger(__name__)


@dataclass
class SubComponentRow:
    """One flat-cut sub-component bundled inside a composite shell envelope."""

    item_no: str
    name: str
    material_code: str
    thickness_mm: float
    qty: int
    nest_sheet: str
    nest_codes: str


@dataclass
class LaminateSpecRow:
    """One ASME Y14.37 laminate / ply-schedule specification row."""

    mat_code: str
    plies: str
    core: str
    thickness_spec: str
    peel_ply: str


@dataclass
class CutoutFeature:
    """Detected through-cutout opening on the trailing edge of a composite fin/shell."""

    x_cut: float
    chord_depth_mm: float
    z_min: float
    z_max: float

    @property
    def height_mm(self) -> float:
        return self.z_max - self.z_min


@dataclass
class BoreFeature:
    """Detected cylindrical through-bore in a composite fin/shell."""

    cx: float
    cy: float
    z_min: float
    z_max: float
    diameter_mm: float


@dataclass
class CompositeShellGeometry:
    """Live B-rep geometric measurements and crisp projected views of a composite shell envelope."""

    x_min: float
    x_max: float
    y_min: float
    y_max: float
    z_min: float
    z_max: float
    volume_mm3: float
    handed_side: str  # "RH (+Y)" or "LH (-Y)"
    y_center_mm: float
    cutouts: list[CutoutFeature]
    bores: list[BoreFeature]
    section_z_mm: float
    section_loop_xy: list[tuple[float, float]]  # closed (x, y_rel) airfoil cross-section polygon
    elev_edges_uv: list[tuple[tuple[float, float], tuple[float, float]]]  # crisp dihedral-filtered edges
    elev_bbox: Rect
    v_iso: View

    @property
    def chord_mm(self) -> float:
        return self.x_max - self.x_min

    @property
    def thickness_mm(self) -> float:
        return self.y_max - self.y_min

    @property
    def height_mm(self) -> float:
        return self.z_max - self.z_min


@dataclass
class CompositeShellSpec:
    """Complete input specification for a composite bonded-shell envelope drawing."""

    part_number: str
    revision: str
    description: str
    step_path: str
    dxf_file: str = ""
    project: str = ""
    owner: str = ""
    variant: str = "Bonded Shell"
    drawing_type: str = "BONDED SHELL"
    material_title: str = "COMPOSITE LAMINATE"
    finish: str = "OML SMOOTH / INNER PEEL PLY; SEAL EDGES"
    mass_kg: float = 0.0
    mass_tol_pct: float = 5.0
    skin_thickness_mm: float = 0.68
    skin_tol_pct: float = 5.0
    opposite_pn: str = ""
    warp_label: str = "0° WARP (SPAN / SPAR AXIS +Z, ±3°)"
    bore_note: str = "BUSHED BORE FOR Ø6 TORQUE TUBE"
    section_subtitle: str = ""
    sub_components: list[SubComponentRow] = field(default_factory=list)
    laminate_rows: list[LaminateSpecRow] = field(default_factory=list)
    revisions: list[tuple[str, str, str, str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    date: str = ""
    status: str = "CHECK PRINT"


@dataclass
class CompositeShellResult:
    """Outputs and verification summary of a generated composite shell drawing."""

    part_number: str
    revision: str
    sheet_size: str
    scale_text: str
    iso_scale_text: str
    svg_path: str
    pdf_path: str
    dxf_path: str
    geometry: CompositeShellGeometry
    outputs_valid: bool
    lint_ok: bool = True
    notes_dropped: int = 0
    issues: list[str] = field(default_factory=list)
    lint_findings: list[str] = field(default_factory=list)


def _extract_crisp_elev_edges(shp, is_rh: bool, dihedral_deg: float = 18.0) -> tuple[
    list[tuple[tuple[float, float], tuple[float, float]]], Rect
]:
    """Extract clean outboard OML elevation edges directly from build123d B-rep faces by keeping
    only sharp feature edges (dihedral >= ``dihedral_deg``) plus outer LE/TE silhouette edges —
    eliminating tessellated airfoil-facet vertical striping while preserving exact cutouts and outline.

    RH (``+Y``): looks inboard from ``+Y`` toward ``-Y`` -> horizontal ``u = -X`` (LE right, cutouts left).
    LH (``-Y``): looks inboard from ``-Y`` toward ``+Y`` -> horizontal ``u = +X`` (LE left, cutouts right).
    """
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.TopoDS import TopoDS

    bb = shp.bounding_box()
    x_min, x_max = float(bb.min.X), float(bb.max.X)
    y_min, y_max = float(bb.min.Y), float(bb.max.Y)
    z_min, z_max = float(bb.min.Z), float(bb.max.Z)
    y_span = max(0.0, y_max - y_min)
    to_f = getattr(TopoDS, "Face_s", TopoDS.Face)

    def _proj(x: float, z: float) -> tuple[float, float]:
        return (-x if is_rh else x, z)

    def _is_interior_bore_cyl(fc, fbb) -> bool:
        if "CYLINDER" not in str(fc.geom_type).upper():
            return False
        if not (float(fbb.min.X) > x_min + 2.0 and float(fbb.max.X) < x_max - 2.0):
            return False
        try:
            raw_fc = fc.wrapped if hasattr(fc, "wrapped") else fc
            surf = BRepAdaptor_Surface(to_f(raw_fc))
            if surf.GetType() != GeomAbs_Cylinder:
                return False
            cyl = surf.Cylinder()
            rad = float(cyl.Radius())
            ax_dir = cyl.Axis().Direction()
            if abs(float(ax_dir.Z())) < 0.9:
                return False
            return rad <= 25.0 and (y_span <= 0.0 or rad < 0.5 * y_span)
        except Exception as exc:
            _log.warning("Failed cylinder check in _extract_crisp_elev_edges: %s", exc)
            return False

    # Map canonical 3D edge endpoint pairs -> (p0, p1, adjacent face unit normals, interior-bore flags)
    edge_adj: dict[
        tuple[int, int, int, int, int, int],
        tuple[tuple[float, float, float], tuple[float, float, float], list[tuple[float, float, float]], list[bool]],
    ] = {}
    for fc in shp.faces():
        c_pt = fc.center()
        nv = fc.normal_at(c_pt)
        nlen = math.sqrt(nv.X * nv.X + nv.Y * nv.Y + nv.Z * nv.Z) or 1.0
        n_unit = (float(nv.X) / nlen, float(nv.Y) / nlen, float(nv.Z) / nlen)
        fbb = fc.bounding_box()
        is_bore_cyl = _is_interior_bore_cyl(fc, fbb)
        for ed in fc.edges():
            if ed.length < 0.2:
                continue
            p0 = ed.position_at(0.0)
            p1 = ed.position_at(1.0)
            t0 = (float(p0.X), float(p0.Y), float(p0.Z))
            t1 = (float(p1.X), float(p1.Y), float(p1.Z))
            k0 = (round(t0[0] * 20), round(t0[1] * 20), round(t0[2] * 20))
            k1 = (round(t1[0] * 20), round(t1[1] * 20), round(t1[2] * 20))
            key = (*k0, *k1) if k0 <= k1 else (*k1, *k0)
            if key not in edge_adj:
                edge_adj[key] = (t0, t1, [n_unit], [is_bore_cyl])
            else:
                edge_adj[key][2].append(n_unit)
                edge_adj[key][3].append(is_bore_cyl)

    cos_thresh = math.cos(math.radians(dihedral_deg))
    segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    seen_2d: set[tuple[int, int, int, int]] = set()

    for t0, t1, norms, bore_flags in edge_adj.values():
        # Skip edges owned purely by interior cylindrical bore faces (drawn via hidden + centerlines)
        # without suppressing edges shared with planar end caps or cutout faces.
        if bore_flags and all(bore_flags):
            continue
        keep = len(norms) <= 1
        if not keep:
            for i in range(len(norms)):
                for j in range(i + 1, len(norms)):
                    dot = abs(norms[i][0] * norms[j][0] + norms[i][1] * norms[j][1] + norms[i][2] * norms[j][2])
                    if dot <= cos_thresh:
                        keep = True
                        break
                if keep:
                    break
        if not keep:
            # Always keep LE / TE / top / bottom outer silhouette edges
            if (
                (abs(t0[0] - x_min) < 0.05 and abs(t1[0] - x_min) < 0.05)
                or (abs(t0[0] - x_max) < 0.05 and abs(t1[0] - x_max) < 0.05)
                or (abs(t0[2] - z_min) < 0.05 and abs(t1[2] - z_min) < 0.05)
                or (abs(t0[2] - z_max) < 0.05 and abs(t1[2] - z_max) < 0.05)
            ):
                keep = True
        if not keep:
            continue
        q0 = _proj(t0[0], t0[2])
        q1 = _proj(t1[0], t1[2])
        if math.hypot(q1[0] - q0[0], q1[1] - q0[1]) < 0.25:
            continue
        k1_2d = (round(q0[0] * 10), round(q0[1] * 10), round(q1[0] * 10), round(q1[1] * 10))
        k2_2d = (k1_2d[2], k1_2d[3], k1_2d[0], k1_2d[1])
        if k1_2d in seen_2d or k2_2d in seen_2d:
            continue
        seen_2d.add(k1_2d)
        segs.append((q0, q1))

    all_pts = [p for s in segs for p in s]
    if all_pts:
        xs = [p[0] for p in all_pts]
        zs = [p[1] for p in all_pts]
        eb = (min(xs), min(zs), max(xs), max(zs))
    else:
        eb = (-x_max if is_rh else x_min, float(bb.min.Z), -x_min if is_rh else x_max, float(bb.max.Z))
    return segs, eb


def _extract_airfoil_section_loop(shp, z_sec: float, is_rh: bool) -> list[tuple[float, float]]:
    """Slice ``shp`` horizontally at ``Z = z_sec`` and return ordered closed 2D ``(u, y_rel)``
    airfoil contour points matching the elevation horizontal axis ``u``."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    raw = shp.wrapped if hasattr(shp, "wrapped") else shp
    bb = shp.bounding_box()
    y_mid = 0.5 * (float(bb.min.Y) + float(bb.max.Y))
    pln = gp_Pln(gp_Pnt(0.0, 0.0, z_sec), gp_Dir(0.0, 0.0, 1.0))
    face = BRepBuilderAPI_MakeFace(pln, -5000.0, 5000.0, -5000.0, 5000.0).Face()
    sec = BRepAlgoAPI_Section(raw, face, False)
    sec.Build()

    segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    to_e = getattr(TopoDS, "Edge_s", TopoDS.Edge)
    exp = TopExp_Explorer(sec.Shape(), TopAbs_EDGE)
    while exp.More():
        e = to_e(exp.Current())
        c = BRepAdaptor_Curve(e)
        p0, p1 = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        u0 = (-float(p0.X()) if is_rh else float(p0.X()))
        u1 = (-float(p1.X()) if is_rh else float(p1.X()))
        # Keep outboard OML upward in Section A-A
        v0 = (float(p0.Y()) - y_mid) if is_rh else (y_mid - float(p0.Y()))
        v1 = (float(p1.Y()) - y_mid) if is_rh else (y_mid - float(p1.Y()))
        if math.hypot(u1 - u0, v1 - v0) > 0.05:
            segs.append(((u0, v0), (u1, v1)))
        exp.Next()

    if not segs:
        return []

    # Chain segments from both ends and return only the largest genuinely closed loop
    unused = list(segs)
    loops: list[list[tuple[float, float]]] = []
    while unused:
        a, b = unused.pop(0)
        chain = [a, b]
        changed = True
        while changed:
            changed = False
            for idx, (s0, s1) in enumerate(unused):
                if math.hypot(s0[0] - chain[-1][0], s0[1] - chain[-1][1]) < 0.15:
                    chain.append(s1)
                    unused.pop(idx)
                    changed = True
                    break
                if math.hypot(s1[0] - chain[-1][0], s1[1] - chain[-1][1]) < 0.15:
                    chain.append(s0)
                    unused.pop(idx)
                    changed = True
                    break
                if math.hypot(s1[0] - chain[0][0], s1[1] - chain[0][1]) < 0.15:
                    chain.insert(0, s0)
                    unused.pop(idx)
                    changed = True
                    break
                if math.hypot(s0[0] - chain[0][0], s0[1] - chain[0][1]) < 0.15:
                    chain.insert(0, s1)
                    unused.pop(idx)
                    changed = True
                    break
        loops.append(chain)

    def _span_u(lp: list[tuple[float, float]]) -> float:
        us = [p[0] for p in lp]
        return max(us) - min(us)

    closed_loops = [
        lp for lp in loops
        if len(lp) >= 3 and math.hypot(lp[0][0] - lp[-1][0], lp[0][1] - lp[-1][1]) < 0.2
    ]
    if not closed_loops:
        _log.warning("Composite shell Section A-A at Z=%.2f produced no closed loop (%d open fragments)", z_sec, len(loops))
        return []
    return max(closed_loops, key=_span_u)


def _merge_angle_coverage(intervals: list[tuple[float, float]]) -> float:
    """Compute covered radians in [0, 2*pi] from wrapped angular intervals."""
    norm: list[tuple[float, float]] = []
    two_pi = 2.0 * math.pi
    for a, b in intervals:
        span = abs(b - a)
        if span >= two_pi - 1e-4:
            return two_pi
        lo = min(a, b) % two_pi
        hi = lo + span
        if hi <= two_pi:
            norm.append((lo, hi))
        else:
            norm.append((lo, two_pi))
            norm.append((0.0, hi - two_pi))
    if not norm:
        return 0.0
    norm.sort()
    merged = [norm[0]]
    for s, e in norm[1:]:
        ps, pe = merged[-1]
        if s <= pe + 1e-3:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return sum(e - s for s, e in merged)


def analyze_composite_shell(step_path: str) -> CompositeShellGeometry:
    """Analyze a composite shell/tip-fin STEP solid for true dimensions, cutouts, bores,
    mirrored elevation edges, and clean airfoil cross-section."""
    from build123d import import_step
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.TopoDS import TopoDS

    shp = import_step(step_path)
    raw = shp.wrapped if hasattr(shp, "wrapped") else shp
    bb = shp.bounding_box()
    x_min, x_max = float(bb.min.X), float(bb.max.X)
    y_min, y_max = float(bb.min.Y), float(bb.max.Y)
    z_min, z_max = float(bb.min.Z), float(bb.max.Z)
    y_mid = 0.5 * (y_min + y_max)
    is_rh = y_mid >= 0.0
    handed = "RH (+Y)" if is_rh else "LH (-Y)"

    # Detect full-360 cylindrical through-bores (coaxial face grouping) and aft planar through-cutouts
    cyl_groups: list[dict] = []
    cutouts: list[CutoutFeature] = []
    to_f = getattr(TopoDS, "Face_s", TopoDS.Face)
    for fc in shp.faces():
        gt = str(fc.geom_type).upper()
        fbb = fc.bounding_box()
        if "CYLINDER" in gt:
            try:
                raw_fc = fc.wrapped if hasattr(fc, "wrapped") else fc
                surf = BRepAdaptor_Surface(to_f(raw_fc))
                if surf.GetType() != GeomAbs_Cylinder:
                    continue
                cyl = surf.Cylinder()
                radius = float(cyl.Radius())
                ax_dir = cyl.Axis().Direction()
                if abs(float(ax_dir.Z())) < 0.9:
                    continue  # through-bores run normal to the Z section plane
                loc = cyl.Axis().Location()
                cx, cy = float(loc.X()), float(loc.Y())
                xd = cyl.XAxis().Direction()
                yd = cyl.YAxis().Direction()
                u0, u1 = float(surf.FirstUParameter()), float(surf.LastUParameter())
                base_ang = math.atan2(float(xd.Y()), float(xd.X()))
                sense = 1.0 if (float(xd.X()) * float(yd.Y()) - float(xd.Y()) * float(yd.X())) >= 0.0 else -1.0
                th0 = base_ang + sense * u0
                th1 = base_ang + sense * u1
                zlo_f, zhi_f = float(fbb.min.Z), float(fbb.max.Z)
            except Exception as exc:
                _log.warning("Failed to inspect cylindrical face for bore detection: %s", exc)
                continue
            grp = next(
                (
                    g for g in cyl_groups
                    if math.hypot(g["cx"] - cx, g["cy"] - cy) < 0.5 and abs(g["r"] - radius) < 0.25
                ),
                None,
            )
            if grp is None:
                cyl_groups.append({
                    "cx": cx,
                    "cy": cy,
                    "r": radius,
                    "z_min": zlo_f,
                    "z_max": zhi_f,
                    "intervals": [(th0, th1)],
                })
            else:
                grp["z_min"] = min(grp["z_min"], zlo_f)
                grp["z_max"] = max(grp["z_max"], zhi_f)
                grp["intervals"].append((th0, th1))
        elif "PLANE" in gt:
            dx = float(fbb.max.X - fbb.min.X)
            dz = float(fbb.max.Z - fbb.min.Z)
            # Vertical X-normal cutout back wall strictly inside chord (not LE/TE)
            if dx < 0.05 and dz > 20.0 and x_min + 20.0 < float(fbb.min.X) < x_max - 10.0:
                xc = float(fbb.min.X)
                zlo, zhi = float(fbb.min.Z), float(fbb.max.Z)
                if not any(abs(c.x_cut - xc) < 0.5 and abs(c.z_min - zlo) < 0.5 for c in cutouts):
                    cutouts.append(CutoutFeature(
                        x_cut=xc,
                        chord_depth_mm=round(x_max - xc, 3),
                        z_min=zlo,
                        z_max=zhi,
                    ))

    bores: list[BoreFeature] = []
    for grp in cyl_groups:
        if _merge_angle_coverage(grp["intervals"]) >= 2.0 * math.pi - 0.1:
            bores.append(BoreFeature(
                cx=grp["cx"],
                cy=grp["cy"],
                z_min=grp["z_min"],
                z_max=grp["z_max"],
                diameter_mm=round(2.0 * grp["r"], 3),
            ))
    bores.sort(key=lambda b: (round(b.z_min, 3), round(b.cx, 3), round(b.cy, 3), round(b.diameter_mm, 3)))
    cutouts.sort(key=lambda c: (round(c.z_min, 3), round(c.z_max, 3), round(c.x_cut, 3)))

    def _in_cutout(z_val: float) -> bool:
        return any((c.z_min - 0.5) <= z_val <= (c.z_max + 0.5) for c in cutouts)

    # Candidate Z stations: bore midpoint (outside cutouts), solid bridges between cutouts, and mid-Z
    candidate_zs: list[float] = []
    if bores:
        bz = 0.5 * (bores[0].z_min + bores[0].z_max)
        if not _in_cutout(bz):
            candidate_zs.append(bz)
    if cutouts:
        bounds = [z_min] + [v for c in cutouts for v in (c.z_min, c.z_max)] + [z_max]
        for k in range(0, len(bounds) - 1, 2):
            if bounds[k + 1] - bounds[k] > 2.0:
                zm = 0.5 * (bounds[k] + bounds[k + 1])
                if not _in_cutout(zm) and all(abs(zm - p) > 0.2 for p in candidate_zs):
                    candidate_zs.append(zm)
    mid_z = 0.5 * (z_min + z_max)
    if all(abs(mid_z - p) > 0.2 for p in candidate_zs):
        candidate_zs.append(mid_z)

    elev_edges, elev_bbox = _extract_crisp_elev_edges(shp, is_rh=is_rh)
    z_sec = candidate_zs[0]
    sec_loop: list[tuple[float, float]] = []
    for z_try in candidate_zs:
        loop_try = _extract_airfoil_section_loop(shp, z_sec=z_try, is_rh=is_rh)
        if loop_try:
            z_sec = z_try
            sec_loop = loop_try
            break
    if not sec_loop:
        _log.warning("Unable to extract closed airfoil section loop across candidate Z stations %s", candidate_zs)

    # True mirrored isometric orientation (viewing from outboard +Y for RH, -Y for LH)
    A_iso = np.array([-1.0, 0.0, 0.0]) if is_rh else np.array([1.0, 0.0, 0.0])
    V_iso = np.array([0.0, 0.0, 1.0])
    v_iso = project_view(raw, "iso", A_iso, V_iso, hidden=False)
    iso_pts = [p for pl in v_iso.visible for p in pl]
    if iso_pts:
        v_iso.bbox = (
            min(p[0] for p in iso_pts), min(p[1] for p in iso_pts),
            max(p[0] for p in iso_pts), max(p[1] for p in iso_pts),
        )

    return CompositeShellGeometry(
        x_min=x_min, x_max=x_max,
        y_min=y_min, y_max=y_max,
        z_min=z_min, z_max=z_max,
        volume_mm3=float(shp.volume),
        handed_side=handed,
        y_center_mm=y_mid,
        cutouts=cutouts,
        bores=bores,
        section_z_mm=z_sec,
        section_loop_xy=sec_loop,
        elev_edges_uv=elev_edges,
        elev_bbox=elev_bbox,
        v_iso=v_iso,
    )


def _draw_compact_table(
    sh: Sheet,
    x0: float,
    y_top: float,
    title: str,
    cols: Sequence[tuple[str, float, str]],
    rows: Sequence[Sequence[str]],
    *,
    fs: float = 2.55,
    owner: str = "table",
) -> Rect:
    """Draw a zero-ellipsis wrapped ASME table anchored at top-left ``(x0, y_top)``."""
    tw = sum(w for _, w, _ in cols)
    th = 6.2
    hh = 5.8
    sh.add(Poly([(x0, y_top - th), (x0 + tw, y_top - th), (x0 + tw, y_top), (x0, y_top)],
                layer=BORDER, style="medium", closed=True,
                fill_rgb=(0.93, 0.95, 0.97), stroke=True, owner=owner))
    sh.add(Text(x0 + 2.0, y_top - th / 2.0, title, max(2.6, fs), bold=True,
                anchor="start", layer=TEXT, owner=owner, kind="label"))
    hy = y_top - th - hh
    cx = x0
    for cname, cw, _ in cols:
        sh.add(Text(cx + cw / 2.0, hy + hh / 2.0, cname, fs, bold=True,
                    anchor="middle", layer=TEXT, owner=owner, kind="label"))
        cx += cw
    sh.add(Line(x0, hy, x0 + tw, hy, layer=BORDER, style="medium", owner=owner))

    y = hy
    pitch = fs * 1.28
    for ri, row in enumerate(rows):
        wrapped_cols: list[list[str]] = []
        max_l = 1
        for (_, cw, _), val in zip(cols, row):
            lns = wrap_text(str(val), fs, max(8.0, cw - 2.2)) or [""]
            wrapped_cols.append(lns)
            max_l = max(max_l, len(lns))
        rh = max(5.6, max_l * pitch + 2.0)
        yn = y - rh
        if ri % 2 == 1:
            sh.add(Poly([(x0, yn), (x0 + tw, yn), (x0 + tw, y), (x0, y)],
                        layer=BORDER, style="thin", closed=True,
                        fill_rgb=(0.985, 0.988, 0.992), stroke=False, owner=owner))
        cx = x0
        for (_, cw, anch), lns in zip(cols, wrapped_cols):
            tx = cx + cw / 2.0 if anch == "middle" else (cx + cw - 1.2 if anch == "end" else cx + 1.2)
            blk_h = len(lns) * pitch
            y_st = yn + rh / 2.0 + (blk_h - pitch) / 2.0
            for li, ln in enumerate(lns):
                sh.add(Text(tx, y_st - li * pitch, ln, fs, anchor=anch, layer=TEXT, owner=owner, kind="label"))
            cx += cw
        sh.add(Line(x0, yn, x0 + tw, yn, layer=BORDER, style="thin", owner=owner))
        y = yn

    sh.add(Poly([(x0, y), (x0 + tw, y), (x0 + tw, y_top - th), (x0, y_top - th)],
                layer=BORDER, style="medium", closed=True, owner=owner))
    cx = x0
    for _, cw, _ in cols[:-1]:
        cx += cw
        sh.add(Line(cx, y, cx, y_top - th, layer=BORDER, style="thin", owner=owner))
    return (x0, y, x0 + tw, y_top)


def draft_composite_shell_drawing(
    spec: CompositeShellSpec,
    out_dir: str | Path,
    *,
    metadata: dict[str, str] | None = None,
) -> CompositeShellResult:
    """Render an ASME Y14.100 / Y14.37 A2 composite bonded-shell envelope drawing (SVG/PDF/DXF)."""
    geo = analyze_composite_shell(spec.step_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    W, H = 594.0, 420.0
    sh = Sheet(width=W, height=H, size_name="A2")
    date_str = spec.date or _dt.date.today().isoformat()
    fx0, fy0, fx1, fy1 = tb.draw_zoned_border(sh)

    right_x0 = fx1 - tb.ASME_TB_W  # 384.0
    rev_rows = spec.revisions or [
        (spec.revision, "ALL", f"Rev {spec.revision} bonded shell envelope (pending sign-off)", date_str, "")
    ]
    rev_rect = tb.draw_revision_block(sh, rows=rev_rows, rev=spec.revision, date=date_str, width=tb.ASME_TB_W)

    # Right column tables: Sub-Component Schedule + Laminate/Ply Schedule + Isometric View
    y_cur = rev_rect[1] - 3.5
    if spec.sub_components:
        sub_cols = [
            ("ITEM", 13.0, "middle"),
            ("SUB-PART", 56.0, "start"),
            ("MATL", 31.0, "middle"),
            ("THK", 16.0, "middle"),
            ("QTY", 12.0, "middle"),
            ("NEST / CODES", tb.ASME_TB_W - 128.0, "start"),
        ]
        sub_rows = [
            [r.item_no, r.name, r.material_code, f"{r.thickness_mm:g}", str(r.qty),
             f"{r.nest_sheet} ({r.nest_codes})"]
            for r in spec.sub_components
        ]
        total_pcs = sum(int(r.qty) for r in spec.sub_components)
        sub_r = _draw_compact_table(
            sh, right_x0, y_cur,
            f"BUNDLED SUB-COMPONENTS ({total_pcs} PCS / {len(spec.sub_components)} ITEMS — REV {spec.revision} HOLD)",
            sub_cols, sub_rows, fs=2.5, owner="subparts",
        )
        y_cur = sub_r[1] - 3.5

    if spec.laminate_rows:
        lam_cols = [
            ("MATL", 31.0, "start"),
            ("PLIES / ORIENT", 54.0, "start"),
            ("CORE", 32.0, "start"),
            ("CURED THK", 33.0, "middle"),
            ("PEEL PLY", tb.ASME_TB_W - 150.0, "start"),
        ]
        lam_rows = [
            [r.mat_code, r.plies, r.core, r.thickness_spec, r.peel_ply]
            for r in spec.laminate_rows
        ]
        lam_r = _draw_compact_table(
            sh, right_x0, y_cur,
            "LAMINATE / PLY SCHEDULE (ASME Y14.37)",
            lam_cols, lam_rows, fs=2.5, owner="plysched",
        )
        y_cur = lam_r[1] - 3.5

    # Choose principal view scale based on measured left-bay horizontal & vertical budgets
    main_x0, main_x1 = fx0 + 4.0, right_x0 - 8.0
    is_rh = geo.handed_side.startswith("RH")
    eb0, eb1, eb2, eb3 = geo.elev_bbox
    elev_w_mm = max(1.0, eb2 - eb0)
    elev_h_mm = max(1.0, eb3 - eb1)
    sec_h_mm = max(0.0, geo.thickness_mm) if geo.section_loop_xy else 0.0
    left_margin = 62.0 if is_rh else 42.0
    right_margin = 24.0
    avail_left_w = max(40.0, (main_x1 - main_x0) - left_margin - right_margin)
    has_sec_sub = bool(geo.section_loop_xy and (spec.section_subtitle.strip() or spec.sub_components))
    # Top banner/dims (34) + gap to section (28) + section caption/dim (36.5/30) + minimum notes reserve (34)
    vert_overhead = 34.0 + (28.0 + (36.5 if has_sec_sub else 30.0) if geo.section_loop_xy else 12.0) + 34.0
    avail_left_h = max(40.0, (fy1 - fy0) - vert_overhead)

    cand_scales = tuple(sorted({*ISO_SCALES, 0.05, 0.02, 0.01}, reverse=True))
    sc = cand_scales[-1]
    scale_fits = False
    for cand in cand_scales:
        if cand <= 1.0 and elev_w_mm * cand <= avail_left_w and (elev_h_mm + sec_h_mm) * cand <= avail_left_h:
            sc = cand
            scale_fits = True
            break

    # Isometric scale inside remaining right-column bay above Title Block (decided BEFORE title block!)
    iso_y_top = y_cur
    iso_y_bot = fy0 + tb.ASME_TB_H + 4.0
    iw, ih = geo.v_iso.size
    iso_sc = 0.0
    draw_iso = False
    if iso_y_top - iso_y_bot >= 28.0 and iw > 0 and ih > 0:
        iso_avail_w = max(10.0, tb.ASME_TB_W - 24.0)
        iso_avail_h = max(10.0, iso_y_top - iso_y_bot - 16.0)
        for cand in (0.25, 0.2, 0.1, 0.05, 0.02, 0.01):
            if iw * cand <= iso_avail_w and ih * cand <= iso_avail_h:
                iso_sc = cand
                draw_iso = True
                break

    # Title Block bottom-right (explicit ESTIMATE mass tag, CHECK PRINT status, clean FINISH)
    tol_kg = round(spec.mass_kg * (spec.mass_tol_pct / 100.0), 3)
    mass_tb = (
        f"{spec.mass_kg:.3f} kg EST (±{tol_kg:.3f} kg)"
        if spec.mass_kg > 0
        else "-"
    )
    tb_scale_str = f"{_scale_str(sc)} (ISO {_scale_str(iso_sc)})" if draw_iso else _scale_str(sc)
    tb.draw_asme_title_block(
        sh,
        part_number=spec.part_number,
        revision=spec.revision,
        description=spec.description,
        material=spec.material_title,
        finish=spec.finish,
        scale=tb_scale_str,
        sheet_no="1 OF 1",
        date=date_str,
        owner=spec.owner,
        project=spec.project,
        variant=spec.variant,
        mass=mass_tb,
        drawing_type=spec.drawing_type,
        drawn_by=f"{spec.owner} {date_str}".strip(),
        checked_by="",
        approved_by="",
        status=spec.status,
    )

    # Draw Isometric Reference View in lower-right bay only when bay and scale actually fit
    if draw_iso:
        bx0_i, by0_i = geo.v_iso.bbox[0], geo.v_iso.bbox[1]
        iso_ox = right_x0 + 0.5 * (tb.ASME_TB_W - iw * iso_sc)
        iso_oy = iso_y_bot + 10.0 + 0.5 * ((iso_y_top - iso_y_bot - 14.0) - ih * iso_sc)
        for pl in geo.v_iso.visible:
            if len(pl) >= 2:
                pts = [(iso_ox + (p[0] - bx0_i) * iso_sc, iso_oy + (p[1] - by0_i) * iso_sc) for p in pl]
                sh.add(Poly(pts, layer=VISIBLE, style="thin", closed=False, owner="iso"))
        sh.add(Text(right_x0 + 0.5 * tb.ASME_TB_W, iso_y_bot + 4.5,
                    f"ISOMETRIC VIEW ({geo.handed_side}) — SCALE {_scale_str(iso_sc)}",
                    2.6, bold=True, anchor="middle", layer=TEXT, owner="iso", kind="label"))

    # ---- LEFT ZONE: Principal Outboard OML Elevation (true mirrored!) + SECTION A-A + 0° WARP + NOTES
    ew_s = (eb2 - eb0) * sc
    eh_s = (eb3 - eb1) * sc

    # Place Principal Elevation cleanly in upper-left with generous dim & callout margins
    elev_ox = main_x0 + (62.0 if is_rh else 42.0)
    elev_oy = fy1 - 34.0 - eh_s
    r_elev = (elev_ox, elev_oy, elev_ox + ew_s, elev_oy + eh_s)

    def E(u: float, z: float) -> tuple[float, float]:
        return (elev_ox + (u - eb0) * sc, elev_oy + (z - eb1) * sc)

    # View title banner
    hand_txt = f"Y = {geo.y_center_mm:+.1f} mm ({geo.handed_side})"
    opp_txt = f"  |  OPPOSITE HAND: {spec.opposite_pn}" if spec.opposite_pn else ""
    sh.add(Text(main_x0, fy1 - 4.5,
                f"OUTBOARD OML ELEVATION — {hand_txt} — SCALE {_scale_str(sc)}{opp_txt}",
                LABEL_FONT_MM, bold=True, anchor="start", layer=TEXT, owner="view:elev", kind="label"))

    # Draw crisp dihedral-filtered elevation edges
    for a, b in geo.elev_edges_uv:
        p0, p1 = E(*a), E(*b)
        sh.add(Line(p0[0], p0[1], p1[0], p1[1], layer=VISIBLE, style="visible", owner="view:elev"))

    # Draw dashed internal torque-tube bore axis in Elevation View
    for br in geo.bores:
        bu = -br.cx if is_rh else br.cx
        bx_sh = E(bu, br.z_min)[0]
        by0_sh = E(bu, br.z_min)[1]
        by1_sh = E(bu, br.z_max)[1]
        half_r = (br.diameter_mm * 0.5) * sc
        sh.add(Line(bx_sh - half_r, by0_sh, bx_sh - half_r, by1_sh, layer=HIDDEN, style="hidden_thin", owner="view:elev"))
        sh.add(Line(bx_sh + half_r, by0_sh, bx_sh + half_r, by1_sh, layer=HIDDEN, style="hidden_thin", owner="view:elev"))
        sh.add(Line(bx_sh, by0_sh - 3.5, bx_sh, by1_sh + 3.5, layer=CENTER, style="center", owner="view:elev"))

    # Cutting plane A-A across Elevation View (ASME Y14.3 heavy cutting-plane line + arrows looking down!)
    y_cut = E(eb0, geo.section_z_mm)[1]
    sh.add(Line(r_elev[0] - 10.0, y_cut, r_elev[2] + 10.0, y_cut, layer=DIMS, style="cutting", owner="secplane"))
    for ax_c in (r_elev[0] - 10.0, r_elev[2] + 10.0):
        sh.add(Line(ax_c, y_cut, ax_c, y_cut - 9.0, layer=DIMS, style="medium", owner="secplane"))
        sh.add(arrowhead((ax_c, y_cut - 9.0), (0.0, -1.0), "secplane", length=3.2, width=1.3))
        sh.add(Text(ax_c, y_cut + 3.8, "A", 4.0, bold=True, anchor="middle", layer=TEXT, owner="secplane", kind="label"))

    # Principal Elevation Dimensions (ZERO false SLOT depth or airfoil chamfer!)
    drawn_chord = eb2 - eb0
    drawn_height = eb3 - eb1
    if abs(drawn_chord - geo.chord_mm) > 0.5 or abs(drawn_height - geo.height_mm) > 0.5:
        _log.warning(
            "Composite shell elev_bbox span (%.2f x %.2f) differs from solid envelope (%.2f x %.2f)",
            drawn_chord, drawn_height, geo.chord_mm, geo.height_mm,
        )
    chord_x0 = E(-geo.x_max if is_rh else geo.x_min, geo.z_max)[0]
    chord_x1 = E(-geo.x_min if is_rh else geo.x_max, geo.z_max)[0]
    height_y0 = E(eb0, geo.z_min)[1]
    height_y1 = E(eb0, geo.z_max)[1]
    # 1. Overall chord anchored to true solid LE/TE X coordinates
    _dim_h(sh, chord_x0, chord_x1, r_elev[3], r_elev[3], r_elev[3] + 9.0, _fmt_dim(geo.chord_mm), fs=SHEET_FONT_MM)

    # 2. Overall height anchored to true solid Z min/max on the Leading-Edge side (right for RH, left for LH)
    if is_rh:
        _dim_v(sh, height_y0, height_y1, chord_x1, chord_x1, max(r_elev[2], chord_x1) + 14.0, _fmt_dim(geo.height_mm), fs=SHEET_FONT_MM)
    else:
        _dim_v(sh, height_y0, height_y1, chord_x0, chord_x0, min(r_elev[0], chord_x0) - 14.0, _fmt_dim(geo.height_mm), fs=SHEET_FONT_MM)

    # 3. Rudder through-cutout heights & chordwise depth on Trailing-Edge cutout side (left for RH, right for LH)
    if geo.cutouts:
        te_side_left = is_rh
        for ct in geo.cutouts:
            u_cut = -ct.x_cut if is_rh else ct.x_cut
            x_cut_sh = E(u_cut, ct.z_min)[0]
            y_lo_sh = E(u_cut, ct.z_min)[1]
            y_hi_sh = E(u_cut, ct.z_max)[1]
            if te_side_left:
                _dim_v(sh, y_lo_sh, y_hi_sh, r_elev[0], r_elev[0], r_elev[0] - 15.0,
                       _fmt_dim(ct.height_mm), fs=SHEET_FONT_MM)
            else:
                _dim_v(sh, y_lo_sh, y_hi_sh, r_elev[2], r_elev[2], r_elev[2] + 15.0,
                       _fmt_dim(ct.height_mm), fs=SHEET_FONT_MM)

        x_te_sh = r_elev[0] if te_side_left else r_elev[2]
        n_cut = len(geo.cutouts)
        ref_depth = geo.cutouts[0].chord_depth_mm
        same_depth = all(abs(c.chord_depth_mm - ref_depth) <= 0.1 for c in geo.cutouts)
        if same_depth:
            ct_last = geo.cutouts[-1]
            u_cut = -ct_last.x_cut if is_rh else ct_last.x_cut
            x_cut_sh = E(u_cut, ct_last.z_max)[0]
            y_hi_sh = E(u_cut, ct_last.z_max)[1]
            tag = "THRU CUTOUT" if n_cut == 1 else f"{n_cut}X THRU CUTOUT"
            _dim_h(sh, min(x_te_sh, x_cut_sh), max(x_te_sh, x_cut_sh),
                   y_hi_sh, y_hi_sh, r_elev[3] + 18.0,
                   f"{_fmt_dim(ct_last.chord_depth_mm)} ({tag})", fs=SHEET_FONT_MM)
        else:
            for ci, ct in enumerate(geo.cutouts):
                u_cut = -ct.x_cut if is_rh else ct.x_cut
                x_cut_sh = E(u_cut, ct.z_max)[0]
                y_hi_sh = E(u_cut, ct.z_max)[1]
                _dim_h(sh, min(x_te_sh, x_cut_sh), max(x_te_sh, x_cut_sh),
                       y_hi_sh, y_hi_sh, r_elev[3] + 18.0 + ci * 7.5,
                       f"{_fmt_dim(ct.chord_depth_mm)} (THRU CUTOUT)", fs=SHEET_FONT_MM)

    # Explicit 0° WARP composite fiber direction arrow + FWD axis (with fallback placement when elevation is wide)
    def _draw_warp_and_fwd(wx: float, wy0: float, wy1: float) -> None:
        w_rgb = (0.08, 0.42, 0.18)
        sh.add(Line(wx, wy0, wx, wy1, layer=VISIBLE, style="visible", stroke_rgb=w_rgb, owner="warp"))
        sh.add(Line(wx - 2.4, wy0, wx + 2.4, wy0, layer=VISIBLE, style="medium", stroke_rgb=w_rgb, owner="warp"))
        ah_w = arrowhead((wx, wy1), (0.0, 1.0), "warp", length=3.8, width=1.5)
        ah_w.stroke_rgb = w_rgb
        sh.add(ah_w)
        sh.add(Text(wx + 4.0, wy1 - 6.0, "0° WARP", SHEET_FONT_MM, bold=True,
                    anchor="start", layer=TEXT, owner="warp", kind="label"))
        sh.add(Text(wx + 4.0, wy1 - 12.0, "SPAN / SPAR +Z", 2.8, bold=True,
                    anchor="start", layer=TEXT, owner="warp", kind="label"))
        sh.add(Text(wx + 4.0, wy1 - 17.0, "(±3° TOL)", 2.8,
                    anchor="start", layer=TEXT, owner="warp", kind="label"))
        ax_y = wy0 - 10.0
        dx_le = 16.0 if is_rh else -16.0
        ax_x0 = wx if is_rh else wx + 16.0
        sh.add(Line(ax_x0, ax_y, ax_x0 + dx_le, ax_y, layer=DIMS, style="thin", owner="coord"))
        sh.add(arrowhead((ax_x0 + dx_le, ax_y), (1.0 if is_rh else -1.0, 0.0), "coord", length=2.4, width=0.9))
        sh.add(Text(wx, ax_y - 5.5, "FWD (-X) ->" if is_rh else "<- FWD (-X)", 2.8, bold=True,
                    anchor="start", layer=TEXT, owner="coord", kind="label"))

    warp_x = r_elev[2] + (30.0 if is_rh else 42.0)
    if warp_x + 36.0 <= main_x1:
        _draw_warp_and_fwd(warp_x, r_elev[1] + 22.0, r_elev[1] + 82.0)
    else:
        fb_wx = max(main_x0 + 4.0, main_x1 - 38.0)
        fb_wy1 = max(fy0 + 45.0, r_elev[1] - 6.0)
        fb_wy0 = max(fy0 + 20.0, fb_wy1 - 36.0)
        _draw_warp_and_fwd(fb_wx, fb_wy0, fb_wy1)

    # ---- SECTION A-A (TRUE AIRFOIL CROSS-SECTION) aligned directly beneath Elevation View
    sec_cy = r_elev[1] - 28.0
    sec_h_s = geo.thickness_mm * sc
    if geo.section_loop_xy:
        sec_pts = [(elev_ox + (u - eb0) * sc, sec_cy + v * sc) for u, v in geo.section_loop_xy]
        sh.add(Poly(sec_pts, layer=VISIBLE, style="visible", closed=True,
                    fill_rgb=(0.95, 0.96, 0.98), stroke=True, owner="view:secAA"))
        # Clean 45° section hatch clipped inside airfoil polygon via scanlines
        sx0 = min(p[0] for p in sec_pts)
        sx1 = max(p[0] for p in sec_pts)
        sy0 = min(p[1] for p in sec_pts)
        sy1 = max(p[1] for p in sec_pts)
        # Draw subtle cross-hatch strokes inside outer airfoil envelope (step 5.0 mm, skip actual bore interiors)
        bore_sh = [
            (
                elev_ox + ((-br.cx if is_rh else br.cx) - eb0) * sc,
                sec_cy + (((br.cy - geo.y_center_mm) if is_rh else (geo.y_center_mm - br.cy)) * sc),
                (br.diameter_mm * 0.5) * sc,
            )
            for br in geo.bores
        ]
        n_lp = len(sec_pts)
        d_val = (sx0 - sy1) + 3.0
        while d_val < (sx1 - sy0):
            # Line y = x - d_val intersects polygon edges
            xs_hit: list[float] = []
            for k in range(n_lp):
                p1, p2 = sec_pts[k], sec_pts[(k + 1) % n_lp]
                f1 = p1[1] - (p1[0] - d_val)
                f2 = p2[1] - (p2[0] - d_val)
                if (f1 <= 0.0 < f2) or (f2 <= 0.0 < f1):
                    t = -f1 / (f2 - f1)
                    xs_hit.append(p1[0] + t * (p2[0] - p1[0]))
            xs_hit.sort()
            for hi in range(0, len(xs_hit) - 1, 2):
                xa, xb = xs_hit[hi], xs_hit[hi + 1]
                ya, yb = xa - d_val, xb - d_val
                xm, ym = 0.5 * (xa + xb), 0.5 * (ya + yb)
                if any(math.hypot(xm - bcx, ym - bcy) < br_r + 0.4 for bcx, bcy, br_r in bore_sh):
                    continue
                if math.hypot(xb - xa, yb - ya) > 0.6:
                    sh.add(Line(xa, ya, xb, yb, layer=DIMS, style="hatch", owner="view:secAA"))
            d_val += 5.0

        # Draw torque-tube bore circle + centermark ONCE in Section A-A at true offset Y
        for bi, br in enumerate(geo.bores):
            bu = -br.cx if is_rh else br.cx
            bv = (br.cy - geo.y_center_mm) if is_rh else (geo.y_center_mm - br.cy)
            bcx = elev_ox + (bu - eb0) * sc
            bcy = sec_cy + bv * sc
            br_r = (br.diameter_mm * 0.5) * sc
            sh.add(Poly(
                [(bcx + br_r * math.cos(2 * math.pi * k / 24), bcy + br_r * math.sin(2 * math.pi * k / 24))
                 for k in range(24)],
                layer=VISIBLE, style="visible", closed=True, fill_rgb=(1.0, 1.0, 1.0), stroke=True, owner="view:secAA",
            ))
            sh.add(Line(bcx - br_r - 2.5, bcy, bcx + br_r + 2.5, bcy, layer=CENTER, style="center", owner="view:secAA"))
            sh.add(Line(bcx, bcy - br_r - 2.5, bcx, bcy + br_r + 2.5, layer=CENTER, style="center", owner="view:secAA"))
            kx_b = bcx + (-22.0 if is_rh else 22.0)
            ky_b = min(bcy - br_r - 8.0, sec_cy - sec_h_s * 0.5 - 12.0 - bi * 8.0)
            _draw_leader_text(
                sh, bcx, bcy - br_r, kx_b, ky_b,
                [f"Ø{_fmt_dim(br.diameter_mm)} THRU ({spec.bore_note})",
                 f"STA X {br.cx:.1f} / Y {br.cy:+.1f}"],
                fs=2.8, owner="dim:bore",
            )

        # Single overall airfoil thickness dim 32.4 on Section A-A (NO duplicate 16.2!)
        if is_rh:
            _dim_v(sh, sy0, sy1, sx1, sx1, sx1 + 14.0, _fmt_dim(geo.thickness_mm), fs=SHEET_FONT_MM)
        else:
            _dim_v(sh, sy0, sy1, sx0, sx0, sx0 - 14.0, _fmt_dim(geo.thickness_mm), fs=SHEET_FONT_MM)

        # Explicit 0.68 +/-0.034 mm skin wall thickness leader on airfoil upper OML contour
        top_pt = max(sec_pts, key=lambda q: q[1])
        sk_tol = round(spec.skin_thickness_mm * (spec.skin_tol_pct / 100.0), 3)
        kx_sk = top_pt[0] + (18.0 if not is_rh else -18.0)
        ky_sk = sy1 + 8.5
        _draw_leader_text(
            sh, top_pt[0], top_pt[1], kx_sk, ky_sk,
            [f"SKIN WALL {spec.skin_thickness_mm:.2f} ±{sk_tol:.3f} mm (2X OML)"],
            fs=2.8, owner="dim:skin",
        )

        # Section A-A caption cleanly below section + solid-envelope clarification subtitle
        y_sec_cap = sy0 - 18.0 if not geo.bores else sy0 - 24.0
        sh.add(Text(0.5 * (sx0 + sx1), y_sec_cap,
                    f"SECTION A-A (AT Z = {geo.section_z_mm:+.1f} mm) — SCALE {_scale_str(sc)}",
                    LABEL_FONT_MM, bold=True, anchor="middle", layer=TEXT, owner="view:secAA", kind="label"))
        sec_sub = spec.section_subtitle.strip()
        if not sec_sub and spec.sub_components:
            sec_sub = (
                f"(FROZEN REV {spec.revision} CAD ENVELOPE SHOWN SOLID — ACTUAL BUILD IS HOLLOW "
                f"{spec.skin_thickness_mm:.2f} mm SKINS + INTERNAL RIBS & SPAR WEB PER SCHEDULE)"
            )
        if sec_sub:
            sh.add(Text(0.5 * (sx0 + sx1), y_sec_cap - 5.2, sec_sub,
                        2.6, anchor="middle", layer=TEXT, owner="view:secAA", kind="label"))

    # ---- BOTTOM-LEFT: Numbered NOTES block (ASME Y14.100, zero ellipsis, zero conflicting wording)
    has_sec_sub = bool(geo.section_loop_xy and (spec.section_subtitle.strip() or spec.sub_components))
    extra_bore_drop = max(0, len(geo.bores) - 1) * 8.0
    notes_top = (sec_cy - sec_h_s * 0.5 - (36.5 if has_sec_sub else 30.0) - extra_bore_drop)
    notes_list = _build_composite_shell_notes(spec, geo)
    notes_w = main_x1 - main_x0
    n_fs = 2.75
    while True:
        wrapped = _wrap_notes(notes_list, notes_w, fs=n_fs)
        lh_n = n_fs * 1.38
        if 6.5 + len(wrapped) * lh_n <= (notes_top - (fy0 + 3.0)) or n_fs <= 2.50:
            break
        n_fs = max(2.50, round(n_fs - 0.1, 2))
    lh_n = n_fs * 1.38
    sh.add(Text(main_x0, notes_top - 2.0, "NOTES:", max(n_fs, 2.8), bold=True,
                anchor="start", layer=TEXT, owner="notes", kind="note"))
    yn = notes_top - 6.5
    notes_rendered = 0
    for ln in wrapped:
        if yn - n_fs * 0.5 < fy0 + 2.5:
            break
        sh.add(Text(main_x0, yn, ln, n_fs, anchor="start", layer=TEXT, owner="notes", kind="note"))
        yn -= lh_n
        notes_rendered += 1
    notes_dropped = max(0, len(wrapped) - notes_rendered)
    if notes_dropped > 0:
        _log.warning("Composite shell notes overflowed by %d lines on %s", notes_dropped, spec.part_number)

    def _safe_stem_part(val: str, fallback: str) -> str:
        raw_s = str(val or "").strip()
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_s)
        cleaned = re.sub(r"\.{2,}", "_", cleaned).strip("._-")
        return cleaned or fallback

    # Export SVG, PDF, DXF from one shared primitive list inside out_dir
    safe_pn = _safe_stem_part(spec.part_number, "PART")
    safe_rev = _safe_stem_part(spec.revision, "A")
    stem = f"{safe_pn}_{safe_rev}"
    svg_p = str(out / f"{stem}.svg")
    pdf_p = str(out / f"{stem}.pdf")
    dxf_p = str(out / f"{stem}.dxf")
    out_resolved = out.resolve()
    for candidate_p in (svg_p, pdf_p, dxf_p):
        if not Path(candidate_p).resolve().is_relative_to(out_resolved):
            raise ValueError(f"Output path escapes output directory: {candidate_p}")
    title_str = f"{spec.part_number} rev {spec.revision} — {spec.description}"
    meta = dict(metadata or {})
    pdf_meta = {
        "author": meta.get("author") or spec.owner,
        "creator": meta.get("creator") or spec.owner,
        "producer": meta.get("producer") or spec.owner,
        "subject": meta.get("subject") or (f"{title_str} ({spec.project})" if spec.project else title_str),
    }
    write_svg(sh, svg_p)
    write_pdf(sh, pdf_p, title=title_str, metadata=pdf_meta)
    write_dxf(sh, dxf_p, metadata=pdf_meta)

    issues: list[str] = []
    if not scale_fits:
        issues.append(f"principal_scale_overflow:{_scale_str(sc)}")
    if notes_dropped > 0:
        issues.append(f"notes_dropped:{notes_dropped}")
    small_texts = [t.s for t in sh.texts() if t.size < 2.50 - 1e-6]
    if small_texts:
        issues.append(f"sub_2_5mm_text:{len(small_texts)}")
    ellipses = [t.s for t in sh.texts() if "…" in t.s or "..." in t.s]
    if ellipses:
        issues.append(f"ellipsis_truncation:{len(ellipses)}")

    out_ok = True
    try:
        svg_txt = Path(svg_p).read_text(encoding="utf-8")
        if "<svg" not in svg_txt:
            out_ok = False
            issues.append("invalid_svg")
        raw_pdf = Path(pdf_p).read_bytes()
        if not raw_pdf.startswith(b"%PDF") or len(re.findall(rb"/Type\s*/Page\b", raw_pdf)) != 1:
            out_ok = False
            issues.append("invalid_pdf")
        dxf_texts = read_dxf_texts(dxf_p)
        if not dxf_texts:
            out_ok = False
            issues.append("empty_dxf_texts")
    except Exception as exc:
        _log.warning("Composite shell output verification failed: %s", exc)
        out_ok = False
        issues.append(f"output_verify_error:{exc}")

    lint_ok = True
    lint_findings: list[str] = []
    try:
        from mfgr.drawing_lint import Severity, lint

        lint_viols = lint(svg_p)
        lint_findings = [f"{v.severity.value}:{v.rule}:{v.message}" for v in lint_viols]
        serious = [v for v in lint_viols if v.severity in (Severity.critical, Severity.major)]
        lint_ok = len(serious) == 0
        crit_count = sum(1 for v in lint_viols if v.severity == Severity.critical)
        if crit_count > 0:
            issues.append(f"lint_critical:{crit_count}")
    except Exception as exc:
        _log.warning("Composite shell drawing_lint execution failed: %s", exc)
        lint_ok = False
        issues.append(f"lint_error:{exc}")

    if issues:
        out_ok = False

    return CompositeShellResult(
        part_number=spec.part_number,
        revision=spec.revision,
        sheet_size="A2",
        scale_text=_scale_str(sc),
        iso_scale_text=_scale_str(iso_sc) if draw_iso else "-",
        svg_path=svg_p,
        pdf_path=pdf_p,
        dxf_path=dxf_p,
        geometry=geo,
        outputs_valid=out_ok,
        lint_ok=lint_ok,
        notes_dropped=notes_dropped,
        issues=issues,
        lint_findings=lint_findings,
    )


def _build_composite_shell_notes(spec: CompositeShellSpec, geo: CompositeShellGeometry) -> list[str]:
    step_name = Path(spec.step_path).name
    tol_kg = round(spec.mass_kg * (spec.mass_tol_pct / 100.0), 3)
    notes: list[str] = [
        "DIMENSIONS ARE IN MILLIMETRES. INTERPRET PER ASME Y14.5-2018. REFERENCE DIMENSIONS IN PARENTHESES ( ).",
        "UNLESS OTHERWISE SPECIFIED, GENERAL TOLERANCES: LINEAR ±0.4 mm (120–400 mm), ±0.25 mm (30–120 mm); "
        "ANGLES ±0.5°; AIRFOIL PROFILE ±0.4 mm TO CAD/DXF MASTER PER ASME Y14.41-2019.",
        f"CAD / DXF MASTER AUTHORITY: 3D ENVELOPE PER {step_name}; FLAT-CUT SUB-PART PROFILES PER "
        f"{spec.dxf_file or (spec.part_number + '_' + spec.revision + '.dxf')}.",
    ]
    if spec.mass_kg > 0:
        sub_qty = sum(int(r.qty) for r in spec.sub_components) if spec.sub_components else 0
        if sub_qty > 0:
            scope_txt = f"COVERS ALL {sub_qty} BONDED SUB-COMPONENTS"
        else:
            scope_txt = "COVERS COMPLETE BONDED ASSEMBLY"
        notes.append(
            f"ESTIMATED TOTAL BONDED ASSEMBLY MASS: {spec.mass_kg:.3f} kg ESTIMATE "
            f"(±{tol_kg:.3f} kg / ±{spec.mass_tol_pct:g}%; {scope_txt}, NOT SINGLE {spec.skin_thickness_mm:g} mm SKIN)."
        )
    if spec.opposite_pn:
        notes.append(
            f"HANDED PART: {geo.handed_side} SHOWN AT Y = {geo.y_center_mm:+.1f} mm; "
            f"MIRROR OPPOSITE HAND PART IS {spec.opposite_pn}."
        )
    seen = {n.upper() for n in notes}
    for raw in spec.notes:
        s = re.sub(r"\s+", " ", str(raw or "")).strip()
        if s and s.upper() not in seen:
            seen.add(s.upper())
            notes.append(s)
    return notes
