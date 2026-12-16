"""General ASME Y14.100 / Y14.5-2018 / Y14.2M / Y14.3 / Y14.35 / ISO 5455 drawing generator
for thin-walled cylindrical and filament-wound composite shell parts.

Architecture:
  1. ``analyze_cylindrical_shell(shape)`` inspects any OCCT B-rep solid with coaxial outer/inner
     cylindrical faces and automatically extracts:
       - exact CAD length, OD, ID, wall thickness, volume, and surface area;
       - exact cutout-free 360-degree intact ring axial spans (used to place full-ring sections
         truthfully and to gate ASME Y14.3 broken views strictly to uniform cross-sections);
       - exact coordinates of top cutouts (hatches), bottom cutouts (wells), side slots (wings),
         and lower-side pockets (gear bays).
  2. ``extract_section_edges(shape, x_station)`` cuts an exact OCCT B-rep planar cross-section
     (``BRepAlgoAPI_Section``) so section views render 100% real B-rep geometry at exact true
     scale (never exaggerating thin walls silently, and never faking a closed ring through slots).
  3. ``draft_cylindrical_shell_sheet(spec)`` composes a complete ISO A1/A2 third-angle drawing
     using ISO 5455 preferred scales (largest view >= 40% sheet width), unidirectional ASME
     dimensions >= 3.5 mm em (>= 2.5 mm cap height), leader/extension-attached ASME Y14.5 FCFs
     and datums, true-scale sections, true isotropic enlarged wall/band detail, composite winding
     schedule, revision history, honest unsigned release status gating (PRE-RELEASE / CHECK PRINT
     when CHECKED or APPROVED is blank), and full text/metadata hygiene.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Sequence

import numpy as np

from .export import write_dxf, write_pdf, write_svg
from .scale import ISO_SHEETS, MIN_VIEW_WIDTH_SHARE, STANDARD_SCALES, scale_label
from .sheet import (
    BORDER,
    CENTER,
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
from .titleblock import third_angle_symbol
from .views import View, project_view

_log = logging.getLogger(__name__)


class SectionExtractionError(RuntimeError):
    """Raised when OCCT section slicing fails, is out of bounds, or yields zero edges."""

# ASME Y14.2M / OpenTraveler LAY-01: >= 3.5 mm em gives >= 2.51 mm actual cap height in Helvetica.
MIN_SHEET_FONT_MM: float = 3.50
MIN_TITLE_LABEL_MM: float = 2.50

OUTER_MARGIN: float = 8.0
ZONE_BAND: float = 6.0
INNER_MARGIN: float = OUTER_MARGIN + ZONE_BAND  # 14.0 mm


# ===================================================================== Data Model


@dataclass(frozen=True)
class ShellCutout:
    """One cutout feature detected directly from a cylindrical shell B-rep."""

    kind: Literal["top", "bottom", "side_slot", "lower_side_pocket"]
    x0: float
    x1: float
    y0: float
    y1: float
    z0: float
    z1: float
    half_angle_deg: float = 0.0
    arc_oml_mm: float = 0.0
    peak_x: float = 0.0
    peak_z: float = 0.0
    fwd_z_lo: float = 0.0
    fwd_z_hi: float = 0.0
    aft_z_lo: float = 0.0
    aft_z_hi: float = 0.0
    fwd_y: float = 0.0
    aft_y: float = 0.0
    symmetric: bool = True

    @property
    def length(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def chord_width(self) -> float:
        return max(0.0, self.y1 - self.y0)


@dataclass
class CylindricalShellGeometry:
    """B-rep geometry summary extracted automatically from a cylindrical shell STEP solid."""

    x_min: float
    x_max: float
    r_out: float
    r_in: float
    volume_mm3: float
    area_mm2: float
    intact_ring_spans: list[tuple[float, float]] = field(default_factory=list)
    top_cutouts: list[ShellCutout] = field(default_factory=list)
    bottom_cutouts: list[ShellCutout] = field(default_factory=list)
    side_slots: list[ShellCutout] = field(default_factory=list)
    lower_side_pockets: list[ShellCutout] = field(default_factory=list)
    discrete_opening_count: int = 0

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


@dataclass(frozen=True)
class SectionSlice:
    """Exact 2D B-rep planar cross-section at an axial station X (coordinates in (Y, Z) mm)."""

    x_station: float
    polylines: list[tuple[list[tuple[float, float]], str]]  # (pts, kind: 'outer'|'inner'|'cap')
    is_closed_ring: bool
    r_out: float
    r_in: float
    y_upper_edge: float | None = None
    z_upper_min: float | None = None
    z_lower_max: float | None = None
    y_lower_edge: float | None = None
    z_lower_edge: float | None = None


@dataclass(frozen=True)
class HoopBandSpec:
    """Axial reinforcement band zone along the cylinder axis (model X mm)."""

    x0: float
    x1: float
    label: str
    thickness_min_mm: float = 0.80
    thickness_max_mm: float = 1.00
    is_estimate: bool = False


@dataclass(frozen=True)
class LaminateRow:
    """One row of the winding / ply schedule table."""

    ply_id: str
    material: str
    orientation: str
    thickness_mm: str
    stations: str = ""


@dataclass(frozen=True)
class RevisionRow:
    """One row of the ASME Y14.35 revision block."""

    rev: str
    zone: str
    description: str
    date: str
    approved: str = ""


@dataclass
class CylindricalShellSpec:
    """General input specification for a thin-walled cylindrical / wound shell drawing."""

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
    mass_is_estimate: bool = True
    date: str | None = None
    drawn_by: str = ""
    checked_by: str = ""
    approved_by: str = ""
    length_tol_mm: float = 1.1
    od_tol_mm: float = 0.4
    cutout_tol_mm: float = 0.5
    wall_tol_pct: float = 10.0
    mandrel_id_callout: str = ""
    iml_bore_note: str = ""
    datum_c_callout_lines: list[str] = field(default_factory=list)
    straightness_per_m_mm: float = 1.0
    end_perp_mm: float = 0.50
    cutout_profile_mm: float = 1.0
    fibre_axis_label: str = "0° TUBE AXIS (+X) / ±45° HELICAL WIND"
    datum_a_desc: str = "FORWARD TRIMMED END FACE"
    datum_b_desc: str = "INNER BORE AXIS (IML MANDREL CYLINDER)"
    datum_c_desc: str = "TOP DEAD CENTRE (TDC) CLOCKING PLANE (BL 0)"
    top_cutout_names: list[str] = field(default_factory=list)
    bottom_cutout_names: list[str] = field(default_factory=list)
    side_slot_name: str = "WING SLOT (2X SYM)"
    lower_pocket_name: str = "MAIN GEAR BAY (2X SYM)"
    hoop_bands: list[HoopBandSpec] = field(default_factory=list)
    hoop_band_width_note: str = "25.0 ±3.0 (ESTIMATE)"
    winding_title: str = "WINDING SCHEDULE"
    winding_rows: list[LaminateRow] = field(default_factory=list)
    winding_footer: str = ""
    revisions: list[RevisionRow] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    section_a_x: float | None = None
    section_b_x: float | None = None
    sheet_size: Literal["A1", "A2"] = "A1"
    watermark: str | None = None  # auto-populated when checked_by/approved_by blank
    content_hash: str = ""
    signer_record: dict | None = None


def compute_cylindrical_content_hash(spec: CylindricalShellSpec) -> str:
    """Compute a deterministic SHA-256 content hash covering spec inputs and STEP geometry."""
    step_p = Path(spec.step_path)
    step_digest = ""
    if step_p.is_file():
        h_file = hashlib.sha256()
        with step_p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h_file.update(chunk)
        step_digest = h_file.hexdigest()
    payload = {
        "part_number": spec.part_number,
        "revision": spec.revision,
        "description": spec.description,
        "material": spec.material,
        "finish": spec.finish,
        "step_sha256": step_digest or str(spec.step_path),
        "length_tol_mm": spec.length_tol_mm,
        "od_tol_mm": spec.od_tol_mm,
        "cutout_tol_mm": spec.cutout_tol_mm,
        "wall_tol_pct": spec.wall_tol_pct,
        "hoop_bands": [
            (hb.x0, hb.x1, hb.label, hb.thickness_min_mm, hb.thickness_max_mm)
            for hb in spec.hoop_bands
        ],
        "winding_rows": [
            (rw.ply_id, rw.material, rw.orientation, rw.thickness_mm, rw.stations)
            for rw in spec.winding_rows
        ],
        "notes": list(spec.notes),
    }
    raw_bytes = json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw_bytes).hexdigest()


def _is_verified_cylindrical_release(spec: CylindricalShellSpec) -> bool:
    """Verify independent checker/approver identities, revision match, and SHA-256 content integrity."""
    chk = spec.checked_by.strip()
    app = spec.approved_by.strip()
    if not chk or not app or chk.lower() == app.lower():
        return False
    rec = spec.signer_record
    if not isinstance(rec, dict):
        return False
    if str(rec.get("rev") or spec.revision).strip() != spec.revision.strip():
        return False
    rec_chk = str(rec.get("checked_by") or "").strip()
    rec_app = str(rec.get("approved_by") or "").strip()
    if rec_chk != chk or rec_app != app:
        return False
    rec_hash = str(rec.get("content_hash") or "").strip()
    spec_hash = spec.content_hash.strip()
    expected = compute_cylindrical_content_hash(spec)
    if rec_hash != expected:
        return False
    if spec_hash and spec_hash != expected:
        return False
    return True


@dataclass
class CylindricalShellResult:
    """Output bundle from ``draft_cylindrical_shell_sheet``."""

    sheet: Sheet
    geometry: CylindricalShellGeometry
    section_a: SectionSlice
    section_b: SectionSlice | None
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


# ===================================================================== B-rep Analysis


def _cast(shape, kind: str):
    from OCP.TopoDS import TopoDS

    fn = getattr(TopoDS, kind, None) or getattr(TopoDS, kind + "_s")
    return fn(shape)


def _sample_edge_xyz(edge, n: int = 36) -> np.ndarray:
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    c = BRepAdaptor_Curve(edge)
    u0, u1 = c.FirstParameter(), c.LastParameter()
    pts = []
    for u in np.linspace(u0, u1, n):
        p = c.Value(u)
        pts.append((p.X(), p.Y(), p.Z()))
    return np.asarray(pts, dtype=float)


def analyze_cylindrical_shell(shape) -> CylindricalShellGeometry:
    """Automatically extract outer/inner cylinder radii, axial span, intact 360-degree rings,
    and all top/bottom/side/lower-side cutouts from an OCCT cylindrical shell B-rep."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GeomAbs import GeomAbs_Cylinder
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer

    vp = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, vp)
    ap = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, ap)

    cyl_faces: list[tuple[float, float, np.ndarray, np.ndarray, object]] = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        f = _cast(exp.Current(), "Face")
        exp.Next()
        s = BRepAdaptor_Surface(f)
        if s.GetType() == GeomAbs_Cylinder:
            cyl = s.Cylinder()
            ax = cyl.Axis()
            d = ax.Direction()
            dv = np.array([float(d.X()), float(d.Y()), float(d.Z())], dtype=float)
            dv /= max(float(np.linalg.norm(dv)), 1e-12)
            for comp in dv:
                if abs(comp) > 1e-6:
                    if comp < 0:
                        dv = -dv
                    break
            loc = ax.Location()
            loc_v = np.array([float(loc.X()), float(loc.Y()), float(loc.Z())], dtype=float)
            fap = GProp_GProps()
            BRepGProp.SurfaceProperties_s(f, fap)
            cyl_faces.append((float(cyl.Radius()), float(fap.Mass()), loc_v, dv, f))

    if not cyl_faces:
        raise ValueError("No cylindrical faces found in B-rep solid")

    # Group faces by coaxial shell centerline so transverse bolt holes or fillets never masquerade as barrel radii
    families: list[dict] = []
    for rad, area, loc_v, dv, f in cyl_faces:
        perp_pt = loc_v - float(np.dot(loc_v, dv)) * dv
        matched = None
        for fam in families:
            if abs(float(np.dot(fam["axis_dir"], dv))) > 0.999 and float(np.linalg.norm(fam["perp_pt"] - perp_pt)) <= 0.5:
                matched = fam
                break
        if matched is None:
            families.append({"axis_dir": dv, "perp_pt": perp_pt, "area": area, "faces": [(rad, area, f)]})
        else:
            matched["area"] += area
            matched["faces"].append((rad, area, f))

    main_fam = max(families, key=lambda fm: fm["area"])
    fam_faces = main_fam["faces"]
    r_out = max(r for r, _, _ in fam_faces)
    inner_radii = [r for r, _, _ in fam_faces if r < r_out - 0.05]
    if not inner_radii:
        raise ValueError(f"Cylindrical shell solid has no coaxial inner bore face (only r_out={r_out:.3f} mm found)")
    r_in = max(inner_radii)
    if r_in <= 0.0 or r_out <= r_in:
        raise ValueError(f"Invalid cylindrical shell radii: r_in={r_in:.3f}, r_out={r_out:.3f}")

    # Sample all edges on the primary coaxial outer cylinder face(s)
    outer_pts_list: list[np.ndarray] = []
    for r, _, f in fam_faces:
        if abs(r - r_out) <= 0.02:
            eexp = TopExp_Explorer(f, TopAbs_EDGE)
            while eexp.More():
                e = _cast(eexp.Current(), "Edge")
                eexp.Next()
                outer_pts_list.append(_sample_edge_xyz(e, n=180))
    P = np.vstack(outer_pts_list)
    x_min = float(P[:, 0].min())
    x_max = float(P[:, 0].max())

    # 1. Detect intact 360-degree closed-ring axial spans AND discrete routed openings
    #    by inspecting non-cylindrical cutout wall faces (excluding the two trimmed end faces).
    cut_faces_info: list[tuple[float, float, float, float, float, float]] = []
    cut_face_pts: list[np.ndarray] = []
    exp_nc = TopExp_Explorer(shape, TopAbs_FACE)
    while exp_nc.More():
        f = _cast(exp_nc.Current(), "Face")
        exp_nc.Next()
        s = BRepAdaptor_Surface(f)
        if s.GetType() == GeomAbs_Cylinder:
            continue
        fpts = []
        eexp = TopExp_Explorer(f, TopAbs_EDGE)
        while eexp.More():
            fpts.append(_sample_edge_xyz(_cast(eexp.Current(), "Edge"), n=12))
            eexp.Next()
        if not fpts:
            continue
        Q = np.vstack(fpts)
        fx0, fx1 = float(Q[:, 0].min()), float(Q[:, 0].max())
        # Skip the two trimmed end faces of the cylinder
        if (abs(fx0 - x_min) < 0.5 and abs(fx1 - x_min) < 0.5) or (
            abs(fx0 - x_max) < 0.5 and abs(fx1 - x_max) < 0.5
        ):
            continue
        cut_faces_info.append(
            (fx0, fx1, float(Q[:, 1].min()), float(Q[:, 1].max()), float(Q[:, 2].min()), float(Q[:, 2].max()))
        )
        cut_face_pts.append(Q)

    # Count discrete routed openings via 3D connected components of cutout wall faces (<= 1.0 mm proximity)
    discrete_opening_count = 0
    if cut_face_pts:
        nf = len(cut_face_pts)
        adj: list[list[int]] = [[] for _ in range(nf)]
        fbbs = [(q.min(axis=0), q.max(axis=0)) for q in cut_face_pts]
        try:
            from scipy.spatial import cKDTree  # type: ignore

            trees = [cKDTree(q) for q in cut_face_pts]
        except ImportError:
            trees = None
        for i in range(nf):
            for j in range(i + 1, nf):
                if np.any(fbbs[i][0] > fbbs[j][1] + 1.0) or np.any(fbbs[j][0] > fbbs[i][1] + 1.0):
                    continue
                if trees is not None:
                    dists, _ = trees[j].query(cut_face_pts[i], k=1, distance_upper_bound=1.0001)
                    close = bool(np.any(dists <= 1.0))
                else:
                    pi = cut_face_pts[i]
                    pj = cut_face_pts[j]
                    close = False
                    for s0 in range(0, len(pi), 64):
                        chunk = pi[s0:s0 + 64]
                        d2_min = float(((chunk[:, None, :] - pj[None, :, :]) ** 2).sum(axis=-1).min())
                        if d2_min <= 1.0:
                            close = True
                            break
                if close:
                    adj[i].append(j)
                    adj[j].append(i)
        seen_f = [False] * nf
        for i in range(nf):
            if seen_f[i]:
                continue
            discrete_opening_count += 1
            st_f = [i]
            seen_f[i] = True
            while st_f:
                u = st_f.pop()
                for v in adj[u]:
                    if not seen_f[v]:
                        seen_f[v] = True
                        st_f.append(v)

    # Merge occupied cutout X intervals -> complement inside [x_min, x_max] gives intact 360-deg rings!
    # Keep every interior cut face (widening axially thin faces so circumferential grooves always split spans).
    eps_x = 0.5
    intervals = sorted(
        (
            max(x_min, c[0] - eps_x) if c[1] - c[0] <= 0.5 else c[0],
            min(x_max, c[1] + eps_x) if c[1] - c[0] <= 0.5 else c[1],
        )
        for c in cut_faces_info
    )
    merged: list[tuple[float, float]] = []
    for a, b in intervals:
        if not merged or a > merged[-1][1] + 0.2:
            merged.append((a, b))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))

    intact_spans: list[tuple[float, float]] = []
    cur = x_min
    for a, b in merged:
        if a - cur >= 8.0:
            intact_spans.append((round(cur, 2), round(a, 2)))
        cur = max(cur, b)
    if x_max - cur >= 8.0:
        intact_spans.append((round(cur, 2), round(x_max, 2)))

    # 2. Classify top cutouts (Z > 0.5 * r_out, vertical walls clustered in X)
    top_faces = [c for c in cut_faces_info if c[4] > 0.45 * r_out and c[1] - c[0] < 0.7 * (x_max - x_min)]
    top_cutouts: list[ShellCutout] = []
    if top_faces:
        top_faces.sort(key=lambda c: c[0])
        clusters: list[list[tuple[float, float, float, float, float, float]]] = []
        for cf in top_faces:
            if not clusters or cf[0] > max(k[1] for k in clusters[-1]) + 5.0:
                clusters.append([cf])
            else:
                clusters[-1].append(cf)
        for cl in clusters:
            cx0 = min(k[0] for k in cl)
            cx1 = max(k[1] for k in cl)
            cy0 = min(k[2] for k in cl)
            cy1 = max(k[3] for k in cl)
            cz0 = min(k[4] for k in cl)
            cz1 = max(k[5] for k in cl)
            if cx1 - cx0 >= 10.0 and cy1 - cy0 >= 10.0:
                is_sym = abs(abs(cy0) - abs(cy1)) <= 1.0
                if is_sym:
                    hw = max(abs(cy0), abs(cy1))
                    half_deg = math.degrees(math.asin(min(0.9999, hw / r_out)))
                    arc_oml = 2.0 * math.radians(half_deg) * r_out
                else:
                    a0 = math.asin(max(-0.9999, min(0.9999, cy0 / r_out)))
                    a1 = math.asin(max(-0.9999, min(0.9999, cy1 / r_out)))
                    span_rad = abs(a1 - a0)
                    half_deg = 0.5 * math.degrees(span_rad)
                    arc_oml = span_rad * r_out
                top_cutouts.append(
                    ShellCutout(
                        kind="top",
                        x0=cx0,
                        x1=cx1,
                        y0=cy0,
                        y1=cy1,
                        z0=cz0,
                        z1=cz1,
                        half_angle_deg=half_deg,
                        arc_oml_mm=arc_oml,
                        symmetric=is_sym,
                    )
                )

    # 3. Classify bottom belly cutouts (Z_max < -0.75 * r_out, straddling/near BL 0, NOT outboard symmetric gear pockets)
    bot_faces = [
        c for c in cut_faces_info
        if c[5] < -0.75 * r_out and abs(c[2]) < 0.35 * r_out and abs(c[3]) < 0.35 * r_out
    ]
    bottom_cutouts: list[ShellCutout] = []
    if bot_faces:
        bot_faces.sort(key=lambda c: c[0])
        bclusters: list[list[tuple[float, float, float, float, float, float]]] = []
        for cf in bot_faces:
            if not bclusters or cf[0] > max(k[1] for k in bclusters[-1]) + 15.0:
                bclusters.append([cf])
            else:
                bclusters[-1].append(cf)
        for cl in bclusters:
            cx0 = min(k[0] for k in cl)
            cx1 = max(k[1] for k in cl)
            cy0 = min(k[2] for k in cl)
            cy1 = max(k[3] for k in cl)
            cz0 = min(k[4] for k in cl)
            cz1 = max(k[5] for k in cl)
            if cx1 - cx0 >= 15.0 and cy1 - cy0 >= 10.0:
                bottom_cutouts.append(
                    ShellCutout(
                        kind="bottom",
                        x0=cx0,
                        x1=cx1,
                        y0=cy0,
                        y1=cy1,
                        z0=cz0,
                        z1=cz1,
                        symmetric=abs(abs(cy0) - abs(cy1)) <= 1.0,
                    )
                )

    # 4. Classify lower-side pockets (outboard belly pockets) using exact outer-cylinder B-rep edge chains
    #    so merged pockets walk all the way to the true transition corner vertex where they meet a side slot!
    inner_P = P[(P[:, 0] > x_min + 0.5) & (P[:, 0] < x_max - 0.5)]
    side_slots: list[ShellCutout] = []
    lower_side_pockets: list[ShellCutout] = []

    outer_edges: list[dict] = []
    for r, _, f in fam_faces:
        if abs(r - r_out) <= 0.02:
            eexp = TopExp_Explorer(f, TopAbs_EDGE)
            while eexp.More():
                e = _cast(eexp.Current(), "Edge")
                eexp.Next()
                epts = _sample_edge_xyz(e, n=32)
                ex0, ex1 = float(epts[:, 0].min()), float(epts[:, 0].max())
                if (abs(ex0 - x_min) < 0.25 and abs(ex1 - x_min) < 0.25) or (
                    abs(ex0 - x_max) < 0.25 and abs(ex1 - x_max) < 0.25
                ):
                    continue
                if float(np.abs(epts[:, 1]).max()) < 0.5 and (ex1 - ex0) > 0.9 * (x_max - x_min):
                    continue
                p0, p1 = epts[0], epts[-1]
                dx_e = abs(float(p1[0] - p0[0]))
                dz_e = abs(float(p1[2] - p0[2]))
                outer_edges.append({
                    "pts": epts,
                    "p0": p0,
                    "p1": p1,
                    "y0": float(epts[:, 1].min()),
                    "y1": float(epts[:, 1].max()),
                    "z0": float(epts[:, 2].min()),
                    "dx": dx_e,
                    "slope": dz_e / max(dx_e, 1e-6),
                })

    def _is_gentle_side_slot_edge(ei: dict) -> bool:
        return ei["dx"] >= 25.0 and ei["slope"] <= 0.22 and ei["z0"] > -0.58 * r_out

    def _collect_lower_pocket(edges: list[dict]) -> np.ndarray | None:
        seeds = [i for i, ei in enumerate(edges) if ei["z0"] < -0.60 * r_out]
        if not seeds:
            return None
        vis_e = set(seeds)
        stk_e = list(seeds)
        while stk_e:
            u = stk_e.pop()
            eu = edges[u]
            for v, ev in enumerate(edges):
                if v in vis_e or _is_gentle_side_slot_edge(ev):
                    continue
                if min(
                    float(np.linalg.norm(eu["p0"] - ev["p0"])),
                    float(np.linalg.norm(eu["p0"] - ev["p1"])),
                    float(np.linalg.norm(eu["p1"] - ev["p0"])),
                    float(np.linalg.norm(eu["p1"] - ev["p1"])),
                ) <= 0.25:
                    vis_e.add(v)
                    stk_e.append(v)
        pts = np.vstack([edges[i]["pts"] for i in vis_e])
        return pts if len(pts) > 10 else None

    stbd_lo_edges = [ei for ei in outer_edges if ei["y0"] > 0.25 * r_out and ei["z0"] < -0.25 * r_out]
    port_lo_edges = [ei for ei in outer_edges if ei["y1"] < -0.25 * r_out and ei["z0"] < -0.25 * r_out]
    mg_pts_stbd = _collect_lower_pocket(stbd_lo_edges)
    mg_pts_port = _collect_lower_pocket(port_lo_edges)
    mg_pts = mg_pts_stbd if mg_pts_stbd is not None else mg_pts_port

    mg_x0 = x_max + 1.0
    if mg_pts is not None:
        idx_x0 = int(np.argmin(mg_pts[:, 0]))
        idx_x1 = int(np.argmax(mg_pts[:, 0]))
        idx_low = int(np.argmin(mg_pts[:, 2]))
        mg_x0 = float(mg_pts[idx_x0, 0])
        pocket_sym = False
        if mg_pts_stbd is not None and mg_pts_port is not None:
            pocket_sym = (
                abs(float(mg_pts_stbd[:, 0].min()) - float(mg_pts_port[:, 0].min())) <= 1.5
                and abs(float(mg_pts_stbd[:, 0].max()) - float(mg_pts_port[:, 0].max())) <= 1.5
                and abs(float(mg_pts_stbd[:, 2].min()) - float(mg_pts_port[:, 2].min())) <= 1.5
                and abs(abs(float(mg_pts_stbd[:, 1].max())) - abs(float(mg_pts_port[:, 1].min()))) <= 1.5
            )
        lower_side_pockets.append(
            ShellCutout(
                kind="lower_side_pocket",
                x0=mg_x0,
                x1=float(mg_pts[idx_x1, 0]),
                y0=float(mg_pts[:, 1].min()),
                y1=float(mg_pts[:, 1].max()),
                z0=float(mg_pts[:, 2].min()),
                z1=float(mg_pts[:, 2].max()),
                peak_x=float(mg_pts[idx_low, 0]),
                peak_z=float(mg_pts[idx_low, 2]),
                fwd_y=float(mg_pts[idx_x0, 1]),
                aft_y=float(mg_pts[idx_x1, 1]),
                symmetric=pocket_sym,
            )
        )

    ws_stbd = inner_P[(inner_P[:, 1] > 0.65 * r_out) & (inner_P[:, 2] > -0.65 * r_out) & (inner_P[:, 2] < 0.72 * r_out)]
    ws_port = inner_P[(inner_P[:, 1] < -0.65 * r_out) & (inner_P[:, 2] > -0.65 * r_out) & (inner_P[:, 2] < 0.72 * r_out)]
    ws_primary = ws_stbd if len(ws_stbd) > 20 else (ws_port if len(ws_port) > 20 else None)
    if ws_primary is not None:
        is_port_only = len(ws_stbd) <= 20
        wx0 = float(ws_primary[:, 0].min())
        wx1 = x_max if float(ws_primary[:, 0].max()) > x_max - 15.0 else float(ws_primary[:, 0].max())
        ws_clean = ws_primary[ws_primary[:, 0] < mg_x0 - 5.0]
        wz0 = float(ws_clean[:, 2].min()) if len(ws_clean) else float(ws_primary[:, 2].min())
        wz1 = float(ws_primary[:, 2].max())
        idx_pk = int(np.argmax(ws_primary[:, 2]))
        pk_x, pk_z = float(ws_primary[idx_pk, 0]), float(ws_primary[idx_pk, 2])

        fwd_m = ws_primary[ws_primary[:, 0] <= wx0 + 2.5]
        fwd_zlo = float(fwd_m[:, 2].min()) if len(fwd_m) else wz0
        fwd_zhi = float(fwd_m[:, 2].max()) if len(fwd_m) else wz1

        aft_zlo, aft_zhi = 0.0, 0.0
        aft_y_filter = (P[:, 1] < -0.35 * r_out) if is_port_only else (P[:, 1] > 0.35 * r_out)
        aft_pts = P[(np.abs(P[:, 0] - x_max) < 0.25) & aft_y_filter]
        if len(aft_pts) >= 4:
            zs = np.sort(aft_pts[:, 2])
            diffs = np.diff(zs)
            gi = int(np.argmax(diffs))
            if diffs[gi] > 15.0:
                aft_zlo, aft_zhi = float(zs[gi]), float(zs[gi + 1])

        slot_sym = False
        if len(ws_stbd) > 20 and len(ws_port) > 20:
            slot_sym = (
                abs(float(ws_stbd[:, 0].min()) - float(ws_port[:, 0].min())) <= 1.5
                and abs(float(ws_stbd[:, 0].max()) - float(ws_port[:, 0].max())) <= 1.5
                and abs(float(ws_stbd[:, 2].max()) - float(ws_port[:, 2].max())) <= 1.5
                and abs(float(ws_stbd[:, 2].min()) - float(ws_port[:, 2].min())) <= 1.5
            )

        side_slots.append(
            ShellCutout(
                kind="side_slot",
                x0=wx0,
                x1=wx1,
                y0=float(ws_primary[:, 1].min()),
                y1=float(ws_primary[:, 1].max()),
                z0=wz0,
                z1=wz1,
                peak_x=pk_x,
                peak_z=pk_z,
                fwd_z_lo=fwd_zlo,
                fwd_z_hi=fwd_zhi,
                aft_z_lo=aft_zlo,
                aft_z_hi=aft_zhi,
                symmetric=slot_sym,
            )
        )

    return CylindricalShellGeometry(
        x_min=x_min,
        x_max=x_max,
        r_out=r_out,
        r_in=r_in,
        volume_mm3=float(vp.Mass()),
        area_mm2=float(ap.Mass()),
        intact_ring_spans=intact_spans,
        top_cutouts=top_cutouts,
        bottom_cutouts=bottom_cutouts,
        side_slots=side_slots,
        lower_side_pockets=lower_side_pockets,
        discrete_opening_count=discrete_opening_count,
    )


def _unreinforced_intact_spans(
    intact_spans: Sequence[tuple[float, float]],
    hoop_bands: Sequence[HoopBandSpec],
    min_width: float = 6.0,
) -> list[tuple[float, float]]:
    """Subtract axial hoop-band zones from intact 360-degree ring spans so a bare-barrel
    full-ring cross-section never cuts silently through a thicker reinforced hoop band."""
    if not intact_spans:
        return []
    bands = sorted((hb.x0, hb.x1) for hb in hoop_bands)
    out: list[tuple[float, float]] = []
    for a, b in intact_spans:
        segs = [(a, b)]
        for ba, bb in bands:
            nxt: list[tuple[float, float]] = []
            for sa, sb in segs:
                if bb <= sa or ba >= sb:
                    nxt.append((sa, sb))
                else:
                    if ba > sa:
                        nxt.append((sa, ba))
                    if bb < sb:
                        nxt.append((bb, sb))
            segs = nxt
        for sa, sb in segs:
            if sb - sa >= min_width:
                out.append((round(sa, 2), round(sb, 2)))
    return out


def extract_section_edges(shape, x_station: float, r_out: float, r_in: float) -> SectionSlice:
    """Cut an exact OCCT B-rep planar section at axial station ``x_station`` (normal +X)
    and return 2D (Y, Z) polylines classified into outer, inner, and wall end-cap edges."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.GeomAbs import GeomAbs_Circle
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer

    pln = gp_Pln(gp_Pnt(float(x_station), 0.0, 0.0), gp_Dir(1.0, 0.0, 0.0))
    sec = BRepAlgoAPI_Section(shape, pln)
    sec.Build()
    if not sec.IsDone():
        raise SectionExtractionError(f"OCCT BRepAlgoAPI_Section failed at station X={x_station:.3f}")
    res = sec.Shape()
    if res is None or (hasattr(res, "IsNull") and res.IsNull()):
        raise SectionExtractionError(f"OCCT section returned null shape at station X={x_station:.3f}")

    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    polys: list[tuple[list[tuple[float, float]], str]] = []
    outer_pts_all: list[tuple[float, float]] = []
    outer_intervals: list[tuple[float, float]] = []
    inner_intervals: list[tuple[float, float]] = []
    outer_arc_len = 0.0
    inner_arc_len = 0.0
    cap_count = 0

    def _edge_angle_span(pts_yz: list[tuple[float, float]]) -> tuple[float, float]:
        angs = [math.atan2(z, y) for y, z in pts_yz]
        a0 = angs[0]
        unwrapped = [a0]
        for ang in angs[1:]:
            d = (ang - unwrapped[-1] + math.pi) % (2.0 * math.pi) - math.pi
            unwrapped.append(unwrapped[-1] + d)
        return min(unwrapped), max(unwrapped)

    def _cov_fraction(intervals: list[tuple[float, float]]) -> float:
        two_pi = 2.0 * math.pi
        segs_2pi: list[tuple[float, float]] = []
        for lo, hi in intervals:
            span = abs(hi - lo)
            if span >= two_pi - 1e-4:
                return 1.0
            a = lo % two_pi
            b = a + span
            if b <= two_pi:
                segs_2pi.append((a, b))
            else:
                segs_2pi.append((a, two_pi))
                segs_2pi.append((0.0, b - two_pi))
        if not segs_2pi:
            return 0.0
        segs_2pi.sort()
        merged = [segs_2pi[0]]
        for s_ang, e_ang in segs_2pi[1:]:
            if s_ang <= merged[-1][1] + 1e-4:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e_ang))
            else:
                merged.append((s_ang, e_ang))
        return sum(e - s for s, e in merged) / two_pi

    exp = TopExp_Explorer(res, TopAbs_EDGE)
    while exp.More():
        e = _cast(exp.Current(), "Edge")
        exp.Next()
        c = BRepAdaptor_Curve(e)
        u0, u1 = c.FirstParameter(), c.LastParameter()
        is_circ = c.GetType() == GeomAbs_Circle
        n_pts = 96 if (is_circ and abs(u1 - u0) > 4.0) else 40
        pts = [(float(c.Value(u).Y()), float(c.Value(u).Z())) for u in np.linspace(u0, u1, n_pts)]
        rs = [math.hypot(y, z) for y, z in pts]
        rmax, rmin = max(rs), min(rs)
        lp = GProp_GProps()
        BRepGProp.LinearProperties_s(e, lp)
        true_len = float(lp.Mass())
        if abs(rmax - r_out) < 0.08 and abs(rmin - r_out) < 0.08:
            kind = "outer"
            outer_pts_all.extend(pts)
            outer_arc_len += true_len
            outer_intervals.append(_edge_angle_span(pts))
        elif abs(rmax - r_in) < 0.08 and abs(rmin - r_in) < 0.08:
            kind = "inner"
            inner_arc_len += true_len
            inner_intervals.append(_edge_angle_span(pts))
        else:
            kind = "cap"
            cap_count += 1
        polys.append((pts, kind))

    if not polys:
        raise SectionExtractionError(f"Section cut at station X={x_station:.3f} yielded zero edges")

    outer_len_cov = outer_arc_len / (2.0 * math.pi * r_out) if r_out > 0 else 0.0
    if r_in <= 0.0:
        inner_cov = 1.0
        inner_ok = True
    else:
        inner_len_cov = inner_arc_len / (2.0 * math.pi * r_in)
        inner_cov = max(_cov_fraction(inner_intervals), inner_len_cov)
        inner_ok = _cov_fraction(inner_intervals) >= 0.9999 and inner_cov >= 0.9999
    outer_cov = max(_cov_fraction(outer_intervals), outer_len_cov)
    is_closed = (
        _cov_fraction(outer_intervals) >= 0.9999
        and inner_ok
        and cap_count == 0
        and outer_cov >= 0.9999
    )
    y_upper_edge = None
    z_upper_min = None
    z_lower_max = None
    y_lower_edge = None
    z_lower_edge = None

    if not is_closed and outer_pts_all:
        up_pts = [(y, z) for y, z in outer_pts_all if z >= 0.0]
        lo_pts = [(y, z) for y, z in outer_pts_all if z <= 0.0]
        if up_pts:
            stbd_up = [(y, z) for y, z in up_pts if y >= 0.0]
            if stbd_up:
                bot_stbd = min(stbd_up, key=lambda p: (p[1], -p[0]))
                y_upper_edge, z_upper_min = bot_stbd[0], bot_stbd[1]
            else:
                z_upper_min = min(z for _, z in up_pts)
        if lo_pts:
            z_lower_max = max(z for _, z in lo_pts)
            stbd_lo = [(y, z) for y, z in lo_pts if y >= 0.0]
            if stbd_lo:
                top_stbd = max(stbd_lo, key=lambda p: (p[1], p[0]))
                y_lower_edge, z_lower_edge = top_stbd[0], top_stbd[1]

    return SectionSlice(
        x_station=float(x_station),
        polylines=polys,
        is_closed_ring=is_closed,
        r_out=r_out,
        r_in=r_in,
        y_upper_edge=y_upper_edge,
        z_upper_min=z_upper_min,
        z_lower_max=z_lower_max,
        y_lower_edge=y_lower_edge,
        z_lower_edge=z_lower_edge,
    )


# ===================================================================== Drawing Primitives (ASME Y14.100 / Y14.5)


def _inner_frame(sheet: Sheet) -> Rect:
    return (INNER_MARGIN, INNER_MARGIN, sheet.width - INNER_MARGIN, sheet.height - INNER_MARGIN)


def _fit_font_no_ellipsis(s: str, size: float, maxw: float, bold: bool = False,
                          min_size: float = MIN_TITLE_LABEL_MM) -> float:
    fs = max(min_size, size)
    while fs > min_size and text_width(s, fs, bold) > maxw:
        fs = max(min_size, round(fs - 0.1, 2))
    return fs


def _wrap_lines(s: str, maxw: float, fs: float, bold: bool = False) -> list[str]:
    """Word-wrap text cleanly to fit ``maxw`` at font size ``fs`` with ZERO ellipsis truncation."""
    s = re.sub(r"\s+", " ", s).strip()
    if not s or text_width(s, fs, bold) <= maxw:
        return [s] if s else []
    words = s.split(" ")
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if text_width(cand, fs, bold) <= maxw or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _draw_zoned_border(sheet: Sheet) -> Rect:
    """ASME Y14.1 zoned sheet border (12x6 zones on A1, 8x4 zones on A2)."""
    W, H = sheet.width, sheet.height
    om = OUTER_MARGIN
    fx0, fy0, fx1, fy1 = _inner_frame(sheet)
    own = "border"

    sheet.add(Poly([(om, om), (W - om, om), (W - om, H - om), (om, H - om)],
                   layer=BORDER, style="thin", closed=True, owner=own))
    sheet.add(Poly([(fx0, fy0), (fx1, fy0), (fx1, fy1), (fx0, fy1)],
                   layer=BORDER, style="border", closed=True, owner=own))

    n_cols = 12 if W >= 700.0 else 8
    n_rows = 6 if H >= 500.0 else 4
    col_w = (fx1 - fx0) / n_cols
    row_h = (fy1 - fy0) / n_rows
    z_fs = MIN_SHEET_FONT_MM

    for i in range(n_cols):
        lbl = str(n_cols - i)
        xc = fx0 + (i + 0.5) * col_w
        sheet.add(Text(xc, om + ZONE_BAND / 2.0, lbl, z_fs, layer=BORDER, owner=own, kind="title"))
        sheet.add(Text(xc, fy1 + ZONE_BAND / 2.0, lbl, z_fs, layer=BORDER, owner=own, kind="title"))
        if i > 0:
            xt = fx0 + i * col_w
            sheet.add(Line(xt, om, xt, fy0, layer=BORDER, style="thin", owner=own))
            sheet.add(Line(xt, fy1, xt, H - om, layer=BORDER, style="thin", owner=own))

    for j in range(n_rows):
        lbl = chr(ord("A") + j)
        yc = fy0 + (j + 0.5) * row_h
        sheet.add(Text(om + ZONE_BAND / 2.0, yc, lbl, z_fs, layer=BORDER, owner=own, kind="title"))
        sheet.add(Text(fx1 + ZONE_BAND / 2.0, yc, lbl, z_fs, layer=BORDER, owner=own, kind="title"))
        if j > 0:
            yt = fy0 + j * row_h
            sheet.add(Line(om, yt, fx0, yt, layer=BORDER, style="thin", owner=own))
            sheet.add(Line(fx1, yt, W - om, yt, layer=BORDER, style="thin", owner=own))

    # Centring marks
    mx, my = W / 2.0, H / 2.0
    for a, b, c, d in ((mx, 0.0, mx, fx0), (mx, fy1, mx, H), (0.0, my, fx0, my), (fx1, my, W, my)):
        sheet.add(Line(a, b, c, d, layer=BORDER, style="medium", owner=own))
    return (fx0, fy0, fx1, fy1)


def _draw_full_title_block(sheet: Sheet, spec: CylindricalShellSpec, scale_str: str,
                           release_status: str, *, date_str: str | None = None) -> Rect:
    """ASME Y14.100 full title block anchored bottom-right inside inner frame.
    Never truncates cells with ellipsis; gates RELEASE STATUS honestly when unsigned."""
    _, fy0, fx1, _ = _inner_frame(sheet)
    tb_w = 210.0 if sheet.width >= 700.0 else 196.0
    tb_h = 86.0
    x0, y0, x1, y1 = fx1 - tb_w, fy0, fx1, fy0 + tb_h
    own = "title"

    def box(a: float, b: float, c: float, d: float, style: str = "thin", fill_rgb=None) -> None:
        if fill_rgb is not None:
            sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)],
                           layer=VISIBLE, style="thin", fill_rgb=fill_rgb, stroke=False, owner=own))
        sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)],
                       layer=BORDER, style=style, closed=True, owner=own))

    def field(a: float, b: float, c: float, d: float, label: str, value: str,
              vsize: float = 3.2, bold: bool = False, fill_rgb=None) -> None:
        box(a, b, c, d, style="thin", fill_rgb=fill_rgb)
        lfs = _fit_font_no_ellipsis(label, 2.50, (c - a) - 2.0, min_size=2.0)
        sheet.add(Text(a + 1.4, d - 2.0, label, lfs, layer=TEXT, anchor="start", owner=own, kind="title"))
        if value:
            maxw = (c - a) - 2.8
            vfs = _fit_font_no_ellipsis(value, vsize, maxw, bold=bold, min_size=2.2)
            if text_width(value, vfs, bold) <= maxw:
                sheet.add(Text(a + 1.4, b + (d - b - 3.2) / 2.0 + 0.3, value, vfs,
                               layer=TEXT, anchor="start", bold=bold, owner=own, kind="title"))
            else:
                wfs = min(vfs, 2.35)
                lines = _wrap_lines(value, maxw, wfs, bold=bold)
                while len(lines) > 2 and wfs > 2.05:
                    wfs = round(wfs - 0.1, 2)
                    lines = _wrap_lines(value, maxw, wfs, bold=bold)
                val_top = d - 3.2
                val_bot = b + 0.6
                pitch = max(wfs * 1.18, min(wfs * 1.35, (val_top - val_bot - wfs) / max(1, len(lines) - 1))) if len(lines) > 1 else 0.0
                span = pitch * (len(lines) - 1)
                y_start = (val_top + val_bot) / 2.0 + span / 2.0
                for li, ln in enumerate(lines):
                    sheet.add(Text(a + 1.4, y_start - li * pitch, ln, wfs,
                                   layer=TEXT, anchor="start", bold=bold, owner=own, kind="title"))

    box(x0, y0, x1, y1, style="border", fill_rgb=(1.0, 1.0, 1.0))
    # 8 rows bottom-to-top summing to 86 mm: [10, 10, 11, 11, 11, 12, 10, 11]
    r = [y0, y0 + 10.0, y0 + 20.0, y0 + 31.0, y0 + 42.0, y0 + 53.0, y0 + 65.0, y0 + 75.0, y1]

    # Row 7 (top): Release Status banner (strictly gated when unsigned)
    is_unsigned = not _is_verified_cylindrical_release(spec)
    eff_release_status = release_status
    if is_unsigned:
        up_rel = str(release_status or "").strip().upper()
        if not up_rel or not any(tok in up_rel for tok in ("PRE-RELEASE", "CHECK PRINT", "DRAFT", "HOLD", "PENDING")):
            eff_release_status = "PRE-RELEASE / CHECK PRINT — PENDING SIGN-OFF"
    status_bg = (0.99, 0.94, 0.93) if is_unsigned else (0.93, 0.97, 0.94)
    field(x0, r[7], x1, r[8], "RELEASE STATUS", eff_release_status, vsize=3.2, bold=True, fill_rgb=status_bg)

    # Row 6: Owner / Project / Variant / Mass
    c_ow = 58.0
    c_pr = 68.0
    c_vr = 48.0
    c_ms = tb_w - c_ow - c_pr - c_vr
    if spec.mass_kg is not None:
        mass_str = f"{spec.mass_kg:.3f} kg (EST)" if spec.mass_is_estimate else f"{spec.mass_kg:.3f} kg"
    else:
        mass_str = "TBD — SEE NOTES"
    cx = x0
    for lbl, val, cw in (
        ("OWNER / IP", spec.owner, c_ow),
        ("PROJECT", spec.project or "—", c_pr),
        ("VARIANT", spec.variant, c_vr),
        ("MASS", mass_str, c_ms),
    ):
        field(cx, r[6], cx + cw, r[7], lbl, val, vsize=2.8, fill_rgb=(0.96, 0.97, 0.98))
        cx += cw

    # Row 5: Title + Type (Y14.24)
    field(x0, r[5], x1 - 50.0, r[6], "TITLE", spec.description.upper(), vsize=4.0, bold=True)
    field(x1 - 50.0, r[5], x1, r[6], "TYPE (Y14.24)", spec.drawing_type.upper(), vsize=2.8, bold=True)

    # Row 4: Drawing / Part Number + Rev
    field(x0, r[4], x1 - 42.0, r[5], "DRAWING / PART NUMBER", spec.part_number, vsize=4.4, bold=True)
    field(x1 - 42.0, r[4], x1, r[5], "REV", spec.revision, vsize=4.0, bold=True)

    # Row 3: Material + Finish
    field(x0, r[3], x0 + 114.0, r[4], "MATERIAL / SPEC", spec.material, vsize=2.8)
    field(x0 + 114.0, r[3], x1, r[4], "FINISH / PROCESS", spec.finish, vsize=2.7)

    # Row 2: General Tolerance + Third-Angle Projection Symbol
    box(x0, r[2], x1 - 38.0, r[3], style="thin")
    tol1 = "UNLESS OTHERWISE SPECIFIED: GENERAL TOLERANCES PER NOTE 2."
    tol2 = "DIMENSIONS IN MILLIMETRES. THIRD-ANGLE. ASME Y14.5-2018."
    max_tw = (x1 - 38.0 - x0) - 2.8
    sheet.add(Text(x0 + 1.4, r[2] + 7.6, tol1, _fit_font_no_ellipsis(tol1, 2.55, max_tw, min_size=2.2),
                   layer=TEXT, anchor="start", owner=own, kind="title"))
    sheet.add(Text(x0 + 1.4, r[2] + 3.2, tol2, _fit_font_no_ellipsis(tol2, 2.55, max_tw, min_size=2.2),
                   layer=TEXT, anchor="start", owner=own, kind="title"))
    box(x1 - 38.0, r[2], x1, r[3], style="thin")
    third_angle_symbol(sheet, x1 - 38.0 + 7.0, r[2] + 1.8, h=7.4)

    # Row 1: Scale / Size / Sheet / Date
    resolved_date = (date_str if date_str is not None else (spec.date or "")).strip()
    field(x0, r[1], x0 + 52.0, r[2], "SCALE", scale_str, vsize=3.0, bold=True)
    field(x0 + 52.0, r[1], x0 + 88.0, r[2], "SIZE", sheet.size_name, vsize=3.0, bold=True)
    field(x0 + 88.0, r[1], x0 + 144.0, r[2], "SHEET", "1 OF 1", vsize=3.0, bold=True)
    field(x0 + 144.0, r[1], x1, r[2], "DATE", resolved_date, vsize=2.9)

    # Row 0: Drawn / Checked / Approved (never forge sign-offs!)
    drawn_val = spec.drawn_by.strip() or (f"{spec.owner} {resolved_date}".strip() or "AUTO")
    field(x0, r[0], x0 + 82.0, r[1], "DRAWN", drawn_val, vsize=2.6)
    field(x0 + 82.0, r[0], x0 + 146.0, r[1], "CHECKED", spec.checked_by or "PENDING", vsize=2.6)
    field(x0 + 146.0, r[0], x1, r[1], "APPROVED", spec.approved_by or "PENDING", vsize=2.6)

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=BORDER, style="border", closed=True, owner=own))
    return (x0, y0, x1, y1)


def _draw_revision_block(sheet: Sheet, rows: Sequence[RevisionRow], width: float = 242.0) -> Rect:
    """ASME Y14.35 Revision Block anchored top-right inside inner frame (>=3.5 mm font, zero ellipsis)."""
    _, _, fx1, fy1 = _inner_frame(sheet)
    own = "revblock"
    fs = MIN_SHEET_FONT_MM
    cols = [
        ("REV", 24.0, "middle"),
        ("ZONE", 18.0, "middle"),
        ("DESCRIPTION", width - 102.0, "start"),
        ("DATE", 34.0, "middle"),
        ("APPR", 26.0, "middle"),
    ]
    x0, x1 = fx1 - width, fx1
    hdr1_h = 6.8
    hdr2_h = 6.2
    line_h = 5.0

    # Wrap descriptions so ZERO strings are truncated with ellipsis!
    wrapped_rows: list[tuple[RevisionRow, list[str], float]] = []
    for rv in rows:
        dlines = _wrap_lines(rv.description, cols[2][1] - 3.4, fs)
        rh = max(6.8, len(dlines) * line_h + 2.4)
        wrapped_rows.append((rv, dlines, rh))

    tot_h = hdr1_h + hdr2_h + sum(rh for _, _, rh in wrapped_rows)
    y1 = fy1
    y0 = fy1 - tot_h

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=own))
    sheet.add(Poly([(x0, y1 - hdr1_h), (x1, y1 - hdr1_h), (x1, y1), (x0, y1)],
                   layer=VISIBLE, style="thin", fill_rgb=(0.94, 0.95, 0.97), stroke=False, owner=own))
    sheet.add(Text((x0 + x1) / 2.0, y1 - hdr1_h / 2.0, "REVISIONS", 3.8, bold=True, layer=TEXT, owner=own, kind="title"))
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
        dx0 = x0 + cols[0][1] + cols[1][1] + 1.6
        y_top_txt = ym + (len(dlines) - 1) * line_h / 2.0
        for li, dl in enumerate(dlines):
            sheet.add(Text(dx0, y_top_txt - li * line_h, dl, fs, anchor="start", layer=TEXT, owner=own, kind="title"))
        date_cx = x0 + cols[0][1] + cols[1][1] + cols[2][1] + cols[3][1] / 2.0
        sheet.add(Text(date_cx, ym, rv.date, fs, layer=TEXT, owner=own, kind="title"))
        if rv.approved:
            appr_cx = x1 - cols[4][1] / 2.0
            sheet.add(Text(appr_cx, ym, rv.approved, fs, layer=TEXT, owner=own, kind="title"))
        sheet.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="thin", owner=own))
        y_row = y_next

    cx = x0
    for _, cw, _ in cols[:-1]:
        cx += cw
        sheet.add(Line(cx, y0, cx, y1 - hdr1_h, layer=BORDER, style="thin", owner=own))
    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=BORDER, style="medium", closed=True, owner=own))
    return (x0, y0, x1, y1)


def _draw_winding_table(sheet: Sheet, x0: float, y_top: float, width: float,
                        title: str, rows: Sequence[LaminateRow], footer: str) -> Rect:
    """Structured composite winding/ply schedule table (>=3.5 mm font, multi-line wrapping, zero ellipsis)."""
    own = "plytable"
    fs = MIN_SHEET_FONT_MM
    has_sta = any(r.stations for r in rows)
    if has_sta:
        cols = [
            ("ZONE", 26.0, "middle"),
            ("MATERIAL / LAY-UP", width - 142.0, "start"),
            ("ORIENT.", 24.0, "middle"),
            ("THK (mm)", 30.0, "middle"),
            ("AXIAL STATIONS", 62.0, "start"),
        ]
    else:
        cols = [
            ("ZONE", 28.0, "middle"),
            ("MATERIAL / LAY-UP", width - 92.0, "start"),
            ("ORIENT.", 30.0, "middle"),
            ("THK (mm)", 34.0, "middle"),
        ]
    hdr_h = 6.8
    col_h = 6.2
    line_h = 4.9

    row_layouts = []
    for r in rows:
        mlines = _wrap_lines(r.material, cols[1][1] - 3.0, fs)
        slines = _wrap_lines(r.stations, cols[4][1] - 3.0, fs) if has_sta else []
        n_l = max(1, len(mlines), len(slines))
        rh = max(6.8, n_l * line_h + 2.4)
        row_layouts.append((r, mlines, slines, rh))

    foot_lines = _wrap_lines(footer, width - 4.0, fs, bold=True) if footer else []
    foot_h = max(6.8, len(foot_lines) * line_h + 2.6) if foot_lines else 0.0

    tot_h = hdr_h + col_h + sum(x[3] for x in row_layouts) + foot_h
    y0 = y_top - tot_h
    x1 = x0 + width

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y_top), (x0, y_top)],
                   layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=own))
    sheet.add(Poly([(x0, y_top - hdr_h), (x1, y_top - hdr_h), (x1, y_top), (x0, y_top)],
                   layer=VISIBLE, style="thin", fill_rgb=(0.94, 0.95, 0.97), stroke=False, owner=own))
    sheet.add(Text((x0 + x1) / 2.0, y_top - hdr_h / 2.0, title, 3.6, bold=True, layer=TEXT, owner=own, kind="title"))
    yc = y_top - hdr_h
    sheet.add(Line(x0, yc, x1, yc, layer=BORDER, style="medium", owner=own))

    ycb = yc - col_h
    cx = x0
    for cname, cw, _ in cols:
        sheet.add(Text(cx + cw / 2.0, (yc + ycb) / 2.0, cname, fs, bold=True, layer=TEXT, owner=own, kind="title"))
        cx += cw
    sheet.add(Line(x0, ycb, x1, ycb, layer=BORDER, style="medium", owner=own))

    yr = ycb
    for r, mlines, slines, rh in row_layouts:
        yn = yr - rh
        ym = (yr + yn) / 2.0
        sheet.add(Text(x0 + cols[0][1] / 2.0, ym, r.ply_id, fs, bold=True, layer=TEXT, owner=own, kind="title"))
        mx0 = x0 + cols[0][1] + 1.5
        y_mtop = ym + (len(mlines) - 1) * line_h / 2.0
        for li, ml in enumerate(mlines):
            sheet.add(Text(mx0, y_mtop - li * line_h, ml, fs, anchor="start", layer=TEXT, owner=own, kind="title"))
        ox = x0 + cols[0][1] + cols[1][1] + cols[2][1] / 2.0
        sheet.add(Text(ox, ym, r.orientation, fs, layer=TEXT, owner=own, kind="title"))
        tx = x0 + cols[0][1] + cols[1][1] + cols[2][1] + cols[3][1] / 2.0
        sheet.add(Text(tx, ym, r.thickness_mm, fs, layer=TEXT, owner=own, kind="title"))
        if has_sta and slines:
            sx0 = x0 + cols[0][1] + cols[1][1] + cols[2][1] + cols[3][1] + 1.5
            y_stop = ym + (len(slines) - 1) * line_h / 2.0
            for li, sl in enumerate(slines):
                sheet.add(Text(sx0, y_stop - li * line_h, sl, fs, anchor="start", layer=TEXT, owner=own, kind="title"))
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
            sheet.add(Text(x0 + 2.0, y_ftop - li * line_h, fl, fs, bold=True, anchor="start",
                           layer=TEXT, owner=own, kind="title"))

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y_top), (x0, y_top)],
                   layer=BORDER, style="medium", closed=True, owner=own))
    return (x0, y0, x1, y_top)


def _draw_dim_h(sheet: Sheet, x1: float, x2: float, y_ref1: float, y_ref2: float, y_dim: float,
                label: str, fs: float = MIN_SHEET_FONT_MM, owner: str = "dim",
                text_side: Literal["auto", "left", "right"] = "auto") -> Rect:
    """Horizontal ASME unidirectional linear dimension."""
    if x1 > x2:
        x1, x2 = x2, x1
        y_ref1, y_ref2 = y_ref2, y_ref1
    s1 = 1.0 if y_dim >= y_ref1 else -1.0
    s2 = 1.0 if y_dim >= y_ref2 else -1.0
    sheet.add(Line(x1, y_ref1 + s1 * 1.5, x1, y_dim + s1 * 2.2, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(x2, y_ref2 + s2 * 1.5, x2, y_dim + s2 * 2.2, layer=DIMS, style="thin", owner=owner))
    span = x2 - x1
    tw = text_width(label, fs) + 3.2
    if span >= tw + 8.0 and text_side == "auto":
        mid = (x1 + x2) / 2.0
        sheet.add(Line(x1, y_dim, mid - tw / 2.0, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(mid + tw / 2.0, y_dim, x2, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((x1, y_dim), (-1.0, 0.0), owner, length=2.8, width=0.95))
        sheet.add(arrowhead((x2, y_dim), (1.0, 0.0), owner, length=2.8, width=0.95))
        sheet.add(Text(mid, y_dim, label, fs, layer=TEXT, anchor="middle", owner=owner, kind="dim"))
        return (mid - tw / 2.0, y_dim - fs * 0.6, mid + tw / 2.0, y_dim + fs * 0.6)
    # Place text outside with crisp external arrows
    if text_side == "left":
        sheet.add(Line(x1 - 7.0, y_dim, x1, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(x2, y_dim, x2 + 6.0, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((x1, y_dim), (1.0, 0.0), owner, length=2.6, width=0.9))
        sheet.add(arrowhead((x2, y_dim), (-1.0, 0.0), owner, length=2.6, width=0.9))
        tx = x1 - 8.2
        sheet.add(Text(tx, y_dim, label, fs, layer=TEXT, anchor="end", owner=owner, kind="dim"))
        return (tx - tw, y_dim - fs * 0.6, tx, y_dim + fs * 0.6)
    sheet.add(Line(x1 - 6.0, y_dim, x1, y_dim, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(x2, y_dim, x2 + 7.0, y_dim, layer=DIMS, style="thin", owner=owner))
    sheet.add(arrowhead((x1, y_dim), (1.0, 0.0), owner, length=2.6, width=0.9))
    sheet.add(arrowhead((x2, y_dim), (-1.0, 0.0), owner, length=2.6, width=0.9))
    tx = x2 + 8.2
    sheet.add(Text(tx, y_dim, label, fs, layer=TEXT, anchor="start", owner=owner, kind="dim"))
    return (tx, y_dim - fs * 0.6, tx + tw, y_dim + fs * 0.6)


def _draw_dim_v(sheet: Sheet, y1: float, y2: float, x_ref1: float, x_ref2: float, x_dim: float,
                label: str, fs: float = MIN_SHEET_FONT_MM, owner: str = "dim",
                text_side: Literal["auto", "top", "bottom"] = "auto") -> Rect:
    """Vertical ASME unidirectional (rot=0) linear dimension — strictly compliant with CON-09."""
    if y1 > y2:
        y1, y2 = y2, y1
        x_ref1, x_ref2 = x_ref2, x_ref1
    s1 = 1.0 if x_dim >= x_ref1 else -1.0
    s2 = 1.0 if x_dim >= x_ref2 else -1.0
    sheet.add(Line(x_ref1 + s1 * 1.5, y1, x_dim + s1 * 2.2, y1, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(x_ref2 + s2 * 1.5, y2, x_dim + s2 * 2.2, y2, layer=DIMS, style="thin", owner=owner))
    span = y2 - y1
    tw = text_width(label, fs) + 2.0
    if span >= fs * 3.0 + 8.0 and text_side == "auto":
        mid = (y1 + y2) / 2.0
        gap = fs * 0.85 + 1.2
        sheet.add(Line(x_dim, y1, x_dim, mid - gap, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(x_dim, mid + gap, x_dim, y2, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((x_dim, y1), (0.0, -1.0), owner, length=2.8, width=0.95))
        sheet.add(arrowhead((x_dim, y2), (0.0, 1.0), owner, length=2.8, width=0.95))
        sheet.add(Text(x_dim, mid, label, fs, layer=TEXT, anchor="middle", rot=0, owner=owner, kind="dim"))
        return (x_dim - tw / 2.0, mid - fs * 0.6, x_dim + tw / 2.0, mid + fs * 0.6)
    if text_side == "bottom":
        sheet.add(Line(x_dim, y1 - 6.5, x_dim, y1, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(x_dim, y2, x_dim, y2 + 5.5, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((x_dim, y1), (0.0, 1.0), owner, length=2.6, width=0.9))
        sheet.add(arrowhead((x_dim, y2), (0.0, -1.0), owner, length=2.6, width=0.9))
        ty = y1 - 9.0
        sheet.add(Text(x_dim, ty, label, fs, layer=TEXT, anchor="middle", rot=0, owner=owner, kind="dim"))
        return (x_dim - tw / 2.0, ty - fs * 0.6, x_dim + tw / 2.0, ty + fs * 0.6)
    sheet.add(Line(x_dim, y1 - 5.5, x_dim, y1, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(x_dim, y2, x_dim, y2 + 6.5, layer=DIMS, style="thin", owner=owner))
    sheet.add(arrowhead((x_dim, y1), (0.0, 1.0), owner, length=2.6, width=0.9))
    sheet.add(arrowhead((x_dim, y2), (0.0, -1.0), owner, length=2.6, width=0.9))
    ty = y2 + 9.0
    sheet.add(Text(x_dim, ty, label, fs, layer=TEXT, anchor="middle", rot=0, owner=owner, kind="dim"))
    return (x_dim - tw / 2.0, ty - fs * 0.6, x_dim + tw / 2.0, ty + fs * 0.6)


def _fcf_cell_widths(cells: Sequence[str], h: float = 7.2, fs: float = MIN_SHEET_FONT_MM) -> list[float]:
    return [max(h, text_width(c, fs, bold=False) + 3.4) for c in cells]


def _measure_fcf(cells: Sequence[str], h: float = 7.2, fs: float = MIN_SHEET_FONT_MM) -> tuple[float, float]:
    widths = _fcf_cell_widths(cells, h=h, fs=fs)
    return (sum(widths), h)


def _draw_fcf(sheet: Sheet, x: float, y: float, cells: Sequence[str],
              h: float = 7.2, fs: float = MIN_SHEET_FONT_MM, owner: str = "fcf",
              widths: Sequence[float] | None = None) -> Rect:
    """Draw ASME Y14.5-2018 Feature Control Frame (bottom-left at x, y) using vector stroke glyphs."""
    cell_widths = list(widths) if widths is not None else _fcf_cell_widths(cells, h=h, fs=fs)
    tot_w = sum(cell_widths)
    sheet.add(Poly([(x, y), (x + tot_w, y), (x + tot_w, y + h), (x, y + h)],
                   layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=owner))
    sheet.add(Poly([(x, y), (x + tot_w, y), (x + tot_w, y + h), (x, y + h)],
                   layer=DIMS, style="thin", closed=True, owner=owner))
    cx = x
    for idx, (c, cw) in enumerate(zip(cells, cell_widths)):
        if idx > 0:
            sheet.add(Line(cx, y, cx, y + h, layer=DIMS, style="thin", owner=owner))
        sheet.add(Text(cx + cw / 2.0, y + h / 2.0, c, fs, layer=TEXT, anchor="middle", owner=owner, kind="dim"))
        cx += cw
    return (x, y, x + tot_w, y + h)


def _draw_datum_symbol(sheet: Sheet, x: float, y: float, letter: str,
                       direction: Literal["up", "down", "left", "right"] = "down",
                       stem: float = 8.0, box_s: float = 7.0, owner: str = "datum") -> Rect:
    """ASME Y14.5-2018 datum feature symbol with triangle BASE flush on the feature/extension line."""
    tri_h = 3.0
    tri_w = 3.8
    if direction == "down":
        tri = [(x - tri_w / 2.0, y), (x + tri_w / 2.0, y), (x, y - tri_h)]
        sx, sy = x, y - stem
        bx0, by0, bx1, by1 = sx - box_s / 2.0, sy - box_s, sx + box_s / 2.0, sy
        sheet.add(Line(x, y - tri_h, sx, sy, layer=DIMS, style="thin", owner=owner))
    elif direction == "up":
        tri = [(x - tri_w / 2.0, y), (x + tri_w / 2.0, y), (x, y + tri_h)]
        sx, sy = x, y + stem
        bx0, by0, bx1, by1 = sx - box_s / 2.0, sy, sx + box_s / 2.0, sy + box_s
        sheet.add(Line(x, y + tri_h, sx, sy, layer=DIMS, style="thin", owner=owner))
    elif direction == "left":
        tri = [(x, y - tri_w / 2.0), (x, y + tri_w / 2.0), (x - tri_h, y)]
        sx, sy = x - stem, y
        bx0, by0, bx1, by1 = sx - box_s, sy - box_s / 2.0, sx, sy + box_s / 2.0
        sheet.add(Line(x - tri_h, y, sx, sy, layer=DIMS, style="thin", owner=owner))
    else:
        tri = [(x, y - tri_w / 2.0), (x, y + tri_w / 2.0), (x + tri_h, y)]
        sx, sy = x + stem, y
        bx0, by0, bx1, by1 = sx, sy - box_s / 2.0, sx + box_s, sy + box_s / 2.0
        sheet.add(Line(x + tri_h, y, sx, sy, layer=DIMS, style="thin", owner=owner))

    sheet.add(Poly(tri, layer=DIMS, style="thin", closed=True, fill=True, owner=owner))
    sheet.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                   layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=owner))
    sheet.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                   layer=DIMS, style="medium", closed=True, owner=owner))
    sheet.add(Text((bx0 + bx1) / 2.0, (by0 + by1) / 2.0, letter, 3.8, bold=True, layer=TEXT, owner=owner, kind="dim"))
    return (min(x, bx0), min(y, by0), max(x, bx1), max(y, by1))


def _draw_leader_with_fcf(
    sheet: Sheet,
    ax: float,
    ay: float,
    kx: float,
    ky: float,
    lines: Sequence[str],
    *,
    fcf_cells: Sequence[str] | None = None,
    datum_letter: str | None = None,
    datum_dir: Literal["down", "up"] = "down",
    fs: float = MIN_SHEET_FONT_MM,
    owner: str = "dim",
    draw_arrow: bool = True,
) -> Rect:
    """Leader from feature (ax, ay) to knee (kx, ky) with horizontal shoulder, multi-line text,
    optional directly-attached Feature Control Frame, and optional Datum Feature Symbol attached
    directly to the FCF or horizontal shoulder (ASME Y14.5-2018 Fig. 4-11 / §6.4 / §7.4)."""
    go_right = kx >= ax
    sh_len = 6.0 if go_right else -6.0
    ex = kx + sh_len
    sheet.add(Line(ax, ay, kx, ky, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(kx, ky, ex, ky, layer=DIMS, style="thin", owner=owner))
    if draw_arrow:
        sheet.add(arrowhead((ax, ay), (ax - kx, ay - ky), owner, length=2.8, width=0.95))

    anchor = "start" if go_right else "end"
    tx = ex + (1.4 if go_right else -1.4)
    lh = fs * 1.45
    max_w = 0.0
    for i, ln in enumerate(lines):
        sheet.add(Text(tx, ky - i * lh, ln, fs, layer=TEXT, anchor=anchor, owner=owner, kind="dim"))
        max_w = max(max_w, text_width(ln, fs))

    bx0 = tx if go_right else tx - max_w
    bx1 = tx + max_w if go_right else tx
    by0 = ky - max(0, len(lines) - 1) * lh - fs * 0.6
    by1 = ky + fs * 0.6

    inner = _inner_frame(sheet)

    if fcf_cells:
        fcf_widths = _fcf_cell_widths(fcf_cells, h=7.2, fs=fs)
        fw, fh = sum(fcf_widths), 7.2
        if lines:
            fx = ex if go_right else ex - fw
            fy = by0 - fh - 1.5
            # Connect shoulder down to FCF side so TOL-18 verifies explicit geometric attachment!
            sheet.add(Line(ex, ky, ex, fy + fh / 2.0, layer=DIMS, style="thin", owner=owner))
        else:
            fx = ex if go_right else ex - fw
            fy = ky - fh / 2.0
        _draw_fcf(sheet, fx, fy, fcf_cells, h=fh, fs=fs, owner="fcf", widths=fcf_widths)
        bx0, by0, bx1, by1 = min(bx0, fx), min(by0, fy), max(bx1, fx + fw), max(by1, fy + fh)
        if datum_letter:
            stem_d, box_d = 6.5, 6.8
            if fy - (stem_d + box_d) < inner[1] + 1.0:
                dr = _draw_datum_symbol(sheet, fx + fw / 2.0, fy + fh, datum_letter, direction="up", stem=stem_d, box_s=box_d)
            else:
                dr = _draw_datum_symbol(sheet, fx + fw / 2.0, fy, datum_letter, direction="down", stem=stem_d, box_s=box_d)
            bx0, by0, bx1, by1 = min(bx0, dr[0]), min(by0, dr[1]), max(bx1, dr[2]), max(by1, dr[3])
    elif datum_letter:
        if datum_dir == "up" or (ky - 13.5 < inner[1] + 1.0):
            dx_att = 0.5 * (kx + ex)
            dr = _draw_datum_symbol(sheet, dx_att, ky, datum_letter, direction="up", stem=6.0, box_s=6.8)
        elif len(lines) > 1:
            # Drop vertical extension below stacked text lines so datum box never overlaps line 2+
            dy_att = by0 - 1.8
            if dy_att - 12.5 < inner[1] + 1.0:
                dx_att = 0.5 * (kx + ex)
                dr = _draw_datum_symbol(sheet, dx_att, ky, datum_letter, direction="up", stem=6.0, box_s=6.8)
            else:
                sheet.add(Line(ex, ky, ex, dy_att, layer=DIMS, style="thin", owner=owner))
                dr = _draw_datum_symbol(sheet, ex, dy_att, datum_letter, direction="down", stem=5.5, box_s=6.8)
        else:
            dr = _draw_datum_symbol(sheet, ex, ky, datum_letter, direction="down", stem=6.5, box_s=6.8)
        bx0, by0, bx1, by1 = min(bx0, dr[0]), min(by0, dr[1]), max(bx1, dr[2]), max(by1, dr[3])

    return (bx0, by0, bx1, by1)


def _draw_cutting_plane(sheet: Sheet, x_sheet: float, y_lo: float, y_hi: float,
                        label: str, look_left: bool = True, owner: str = "sec") -> None:
    """ASME Y14.3 / ISO 128 cutting-plane line + thick end strokes + thin viewing-direction shafts + arrows."""
    over = 6.0
    ya, yb = y_lo - over, y_hi + over
    sheet.add(Line(x_sheet, ya, x_sheet, yb, layer=DIMS, style="cutting", owner=owner))
    sgn = -1.0 if look_left else 1.0
    arr_len = 9.5
    for y_end, y_sgn in ((ya, -1.0), (yb, 1.0)):
        # Short thick end stroke per ISO 128 / OpenTraveler _cut_arrows convention
        sheet.add(Line(x_sheet, y_end - y_sgn * 3.5, x_sheet, y_end, layer=DIMS, style="border", owner=owner))
        x_tip = x_sheet + sgn * arr_len
        sheet.add(Line(x_sheet, y_end, x_tip, y_end, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((x_tip, y_end), (sgn, 0.0), owner, length=3.4, width=1.25))
        sheet.add(Text(x_tip + sgn * 3.8, y_end, label, 4.0, bold=True, layer=TEXT, owner=owner, kind="label"))


def _draw_fibre_arrow(sheet: Sheet, cx: float, cy: float, length: float, label: str,
                      fs: float = MIN_SHEET_FONT_MM, owner: str = "fibre") -> Rect:
    """Horizontal composite wind/fibre-axis orientation double-headed arrow."""
    x1, x2 = cx - length / 2.0, cx + length / 2.0
    sheet.add(Line(x1, cy, x2, cy, layer=DIMS, style="medium", owner=owner))
    sheet.add(arrowhead((x1, cy), (-1.0, 0.0), owner, length=3.0, width=1.1))
    sheet.add(arrowhead((x2, cy), (1.0, 0.0), owner, length=3.0, width=1.1))
    sheet.add(Line(cx, cy - 2.6, cx, cy + 2.6, layer=DIMS, style="thin", owner=owner))
    ly = cy + 4.8
    sheet.add(Text(cx, ly, label, fs, bold=True, layer=TEXT, anchor="middle", owner=owner, kind="label"))
    tw = text_width(label, fs, True)
    return (min(x1, cx - tw / 2.0), cy - 2.6, max(x2, cx + tw / 2.0), ly + fs * 0.6)


def _draw_projected_view(sheet: Sheet, view: View, ox: float, oy: float, scale: float,
                         owner: str = "view") -> Rect:
    """Render an HLR View onto ``sheet`` mapping model (x, y) -> (ox + (x - x0)*scale, oy + (y - y0)*scale)."""
    x0, y0, x1, y1 = view.bbox
    for pl in view.visible:
        if len(pl) >= 2:
            pts = [(ox + (px - x0) * scale, oy + (py - y0) * scale) for px, py in pl]
            sheet.add(Poly(pts, layer=VISIBLE, style="visible", closed=False, owner=owner))
    for pl in view.hidden:
        if len(pl) >= 2:
            pts = [(ox + (px - x0) * scale, oy + (py - y0) * scale) for px, py in pl]
            sheet.add(Poly(pts, layer=HIDDEN, style="hidden", closed=False, owner=owner))
    return (ox, oy, ox + (x1 - x0) * scale, oy + (y1 - y0) * scale)


def _snap_to_view_edge(view: View, ox: float, oy: float, scale: float,
                       target_sx: float, target_sy: float) -> tuple[float, float]:
    """Return the exact closest point on any visible polyline segment of ``view`` (in sheet mm)
    so every leader arrowhead terminates flush on real projected B-rep geometry."""
    x0, y0, _, _ = view.bbox
    best_pt = (target_sx, target_sy)
    best_d2 = math.inf
    for pl in view.visible:
        if len(pl) < 2:
            continue
        spts = [(ox + (px - x0) * scale, oy + (py - y0) * scale) for px, py in pl]
        for (ax, ay), (bx, by) in zip(spts, spts[1:]):
            dx, dy = bx - ax, by - ay
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((target_sx - ax) * dx + (target_sy - ay) * dy) / L2))
            qx, qy = ax + t * dx, ay + t * dy
            d2 = (qx - target_sx) ** 2 + (qy - target_sy) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_pt = (qx, qy)
    return best_pt


def _draw_section_slice(sheet: Sheet, sl: SectionSlice, cx: float, cy: float, scale: float,
                        owner: str = "section") -> tuple[bool, float]:
    """Draw a real OCCT B-rep SectionSlice at EXACT true scale (never silently exaggerating!).
    Returns ``(is_true_scale, wall_sheet_mm)``."""
    wall_mm = sl.r_out - sl.r_in
    wall_sh = wall_mm * scale
    # For thin shells where wall_sh >= 0.20 mm, render exact true-scale radii using crisp thin/hairline strokes
    # so inner & outer walls separate visually with ZERO geometric exaggeration!
    outer_style = "visible" if wall_sh >= 0.65 else ("thin" if wall_sh >= 0.24 else "hatch")
    inner_style = "visible" if wall_sh >= 0.65 else "hairline"

    if sl.is_closed_ring:
        sheet.add(Circle(cx, cy, sl.r_out * scale, layer=VISIBLE, style=outer_style, owner=owner))
        sheet.add(Circle(cx, cy, sl.r_in * scale, layer=VISIBLE, style=inner_style, owner=owner))
        # Orthographic centerlines (3.5 mm overrun past closed ring per ASME Y14.2M / CON-04)
        r_sh = sl.r_out * scale
        sheet.add(Line(cx - r_sh - 3.5, cy, cx + r_sh + 3.5, cy, layer=CENTER, style="center", owner=owner))
        sheet.add(Line(cx, cy - r_sh - 3.5, cx, cy + r_sh + 3.5, layer=CENTER, style="center", owner=owner))
    else:
        for pts, kind in sl.polylines:
            if len(pts) < 2:
                continue
            spts = [(cx + y * scale, cy + z * scale) for y, z in pts]
            st = outer_style if kind == "outer" else (inner_style if kind == "inner" else "hairline")
            sheet.add(Poly(spts, layer=VISIBLE, style=st, closed=False, owner=owner))
        # Reference OML pitch circle (thin phantom) + clean axis center cross + TDC/BDC axis ticks
        r_sh = sl.r_out * scale
        sheet.add(Circle(cx, cy, r_sh, layer=CENTER, style="phantom", owner=owner))
        sheet.add(Line(cx - 12.0, cy, cx + 12.0, cy, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(cx, cy - 12.0, cx, cy + 12.0, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(cx, cy + r_sh - 4.0, cx, cy + r_sh + 3.5, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(cx, cy - r_sh - 3.5, cx, cy - r_sh + 4.0, layer=DIMS, style="thin", owner=owner))
    return (True, wall_sh)


def _draw_detail_wall_band(
    sheet: Sheet,
    cx: float,
    cy: float,
    wall_mm: float,
    hoop_min_mm: float,
    hoop_max_mm: float,
    band_width_mm: float,
    scale: float,
    iml_label: str,
    band_width_label: str,
    wall_tol_pct: float,
) -> Rect:
    """Draw Detail D — Wall & Local 90-deg Hoop Reinforcement Band at TRUE ISOTROPIC SCALE
    (e.g. 5:1 -> 0.55 mm = 2.75 mm, 0.90 mm = 4.50 mm, 25.0 mm = 125.0 mm, ZERO axial break!)."""
    own = "detail"
    if wall_mm <= 0.0 or scale <= 0.0:
        raise ValueError(f"Detail D requires positive wall_mm ({wall_mm}) and scale ({scale})")
    t_bar = wall_mm * scale
    t_hoop_nom = 0.5 * (hoop_min_mm + hoop_max_mm) * scale
    w_band = band_width_mm * scale
    w_stub = 3.2 * scale  # barrel lead-in each side
    ramp = 1.5 * scale
    if t_hoop_nom <= t_bar:
        raise ValueError(
            f"Detail D hoop nominal ({0.5 * (hoop_min_mm + hoop_max_mm):.3f} mm) must exceed barrel wall ({wall_mm:.3f} mm)"
        )
    if w_band <= 2.0 * ramp:
        raise ValueError(
            f"Detail D band width ({band_width_mm:.2f} mm) must exceed 2x scarf ramp ({3.0:.2f} mm)"
        )

    x_b0 = cx - w_band / 2.0
    x_b1 = cx + w_band / 2.0
    x_l = x_b0 - w_stub
    x_r = x_b1 + w_stub
    y_in = cy

    # Barrel laminate body (light tint + crisp visible outline + 45-deg hatching)
    bar_poly = [(x_l, y_in), (x_r, y_in), (x_r, y_in + t_bar), (x_l, y_in + t_bar)]
    sheet.add(Poly(bar_poly, layer=VISIBLE, style="thin", fill_rgb=(0.92, 0.94, 0.96), stroke=False, owner=own))
    sheet.add(Poly(bar_poly, layer=VISIBLE, style="visible", closed=True, owner=own))

    # Local 90-deg hoop reinforcement band with smooth scarf ramps at both ends
    hoop_poly = [
        (x_b0, y_in + t_bar),
        (x_b1, y_in + t_bar),
        (x_b1 - ramp, y_in + t_hoop_nom),
        (x_b0 + ramp, y_in + t_hoop_nom),
    ]
    sheet.add(Poly(hoop_poly, layer=VISIBLE, style="thin", fill_rgb=(0.82, 0.87, 0.93), stroke=False, owner=own))
    sheet.add(Poly(hoop_poly, layer=VISIBLE, style="visible", closed=True, owner=own))

    # Fine 45-deg laminate cross-hatch strokes inside barrel (exact outline-to-outline) and opposing hatch in hoop
    step_h = 3.6
    xh = x_l + 2.0
    while xh + t_bar < x_r - 1.0:
        sheet.add(Line(xh, y_in, xh + t_bar, y_in + t_bar, layer=DIMS, style="hatch", owner=own))
        xh += step_h
    dh = abs(t_hoop_nom - t_bar)
    if dh > 1e-4 and w_band > 2.0 * ramp:
        sgn_dh = 1.0 if t_hoop_nom >= t_bar else -1.0
        xh = x_b0 + ramp + dh + 1.0
        while xh < x_b1 - ramp - 1.0:
            sheet.add(Line(xh, y_in + t_bar, xh - sgn_dh * dh, y_in + t_hoop_nom, layer=DIMS, style="hatch", owner=own))
            xh += step_h

    # Clean partial-section end break lines at x_l and x_r (showing barrel continues beyond stub)
    for xb in (x_l, x_r):
        pts = [(xb, y_in - 2.0), (xb - 1.2, y_in + t_bar * 0.35), (xb + 1.2, y_in + t_bar * 0.70), (xb, y_in + t_bar + 2.2)]
        sheet.add(Poly(pts, layer=DIMS, style="thin", closed=False, owner=own))

    # Dimension: full band width (TRUE 5:1!) cleanly above the wall-thickness callouts
    _draw_dim_h(sheet, x_b0, x_b1, y_in + t_hoop_nom, y_in + t_hoop_nom, y_in + t_hoop_nom + 24.5,
                band_width_label, fs=MIN_SHEET_FONT_MM, owner=own)

    # Dimension: barrel thickness on left (labels strictly left of extension line x_b0 — zero crossings!)
    sheet.add(Line(x_l - 1.5, y_in, x_l - 12.0, y_in, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_l - 1.5, y_in + t_bar, x_l - 12.0, y_in + t_bar, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_l - 9.5, y_in - 6.0, x_l - 9.5, y_in, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_l - 9.5, y_in + t_bar, x_l - 9.5, y_in + t_bar + 10.0, layer=DIMS, style="thin", owner=own))
    sheet.add(arrowhead((x_l - 9.5, y_in), (0.0, 1.0), own, length=2.4, width=0.85))
    sheet.add(arrowhead((x_l - 9.5, y_in + t_bar), (0.0, -1.0), own, length=2.4, width=0.85))
    sheet.add(Text(x_l - 11.5, y_in + t_bar + 7.5, f"{wall_mm:.2f} ±{wall_tol_pct:g}%", MIN_SHEET_FONT_MM,
                   layer=TEXT, anchor="end", owner=own, kind="dim"))
    sheet.add(Text(x_l - 11.5, y_in + t_bar + 12.5, "BARREL (±45°)", MIN_SHEET_FONT_MM,
                   layer=TEXT, anchor="end", owner=own, kind="dim"))

    # Dimension: total hoop-band wall thickness on right (cleanly inside x_b1..x_r+12, below band-width dim!)
    sheet.add(Line(x_r + 1.5, y_in, x_r + 12.0, y_in, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_b1 - ramp + 1.5, y_in + t_hoop_nom, x_r + 12.0, y_in + t_hoop_nom, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_r + 9.5, y_in - 6.0, x_r + 9.5, y_in, layer=DIMS, style="thin", owner=own))
    sheet.add(Line(x_r + 9.5, y_in + t_hoop_nom, x_r + 9.5, y_in + t_hoop_nom + 8.0, layer=DIMS, style="thin", owner=own))
    sheet.add(arrowhead((x_r + 9.5, y_in), (0.0, 1.0), own, length=2.4, width=0.85))
    sheet.add(arrowhead((x_r + 9.5, y_in + t_hoop_nom), (0.0, -1.0), own, length=2.4, width=0.85))
    sheet.add(Text(x_r + 11.5, y_in + t_hoop_nom + 10.5, f"{hoop_min_mm:.2f}-{hoop_max_mm:.2f}", MIN_SHEET_FONT_MM,
                   layer=TEXT, anchor="end", owner=own, kind="dim"))
    sheet.add(Text(x_r + 11.5, y_in + t_hoop_nom + 15.2, "HOOP (90°)", MIN_SHEET_FONT_MM,
                   layer=TEXT, anchor="end", owner=own, kind="dim"))

    # IML mandrel face label & view title below
    sheet.add(Text(cx, y_in - 6.5, iml_label, MIN_SHEET_FONT_MM, layer=TEXT, anchor="middle", owner=own, kind="dim"))
    sc_lbl = scale_label(scale)
    sheet.add(Text(cx, y_in - 13.5, f"DETAIL D — AXIAL WALL & 90° HOOP BAND (TRUE SCALE {sc_lbl})",
                   3.8, bold=True, layer=TEXT, anchor="middle", owner=own, kind="label"))
    return (x_l - 14.0, y_in - 16.0, x_r + 14.0, y_in + t_hoop_nom + 22.0)


def _draw_notes_columns(sheet: Sheet, x0: float, y_bot: float, max_w: float, max_h: float,
                        notes: Sequence[str], fs: float = MIN_SHEET_FONT_MM, n_cols: int = 2) -> Rect:
    """ASME Y14.100 numbered notes block balanced cleanly across 1 or 2 columns with ZERO truncation."""
    if max_w <= 12.0 or max_h <= 10.0 or not notes:
        return (x0, y_bot, x0, y_bot)
    own = "notes"
    lh = fs * 1.48
    gap = 12.0
    eff_cols = 1 if (max_w < 90.0 or n_cols <= 1) else n_cols
    col_w = max(24.0, (max_w - gap * (eff_cols - 1)) / eff_cols)

    entries: list[list[str]] = []
    for idx, n in enumerate(notes, start=1):
        prefix = f"{idx}. "
        pw = text_width(prefix, fs)
        lines = _wrap_lines(n, max(12.0, col_w - pw - 2.0), fs)
        if not lines:
            continue
        entries.append([prefix + lines[0]] + [f"    {ln}" for ln in lines[1:]])

    total_lines = sum(len(e) for e in entries)
    target_per_col = max(4, (total_lines + eff_cols - 1) // eff_cols)
    max_per_col = min(max(4, int((max_h - 8.0) // lh)), target_per_col + 2)
    cols_lines: list[list[str]] = [[] for _ in range(eff_cols)]
    ci = 0
    for ent in entries:
        if ci < eff_cols - 1 and cols_lines[ci] and len(cols_lines[ci]) + len(ent) > max_per_col:
            ci += 1
        cols_lines[ci].extend(ent)

    used_rows = max(len(c) for c in cols_lines)
    top_y = y_bot + used_rows * lh + 3.0
    for cidx, clines in enumerate(cols_lines):
        if not clines:
            continue
        cx = x0 + cidx * (col_w + gap)
        hdr = "NOTES (GENERAL FIRST, SPECIFIC NEXT):" if cidx == 0 else "NOTES (CONT.):"
        sheet.add(Text(cx, top_y + 2.5, hdr, 3.8, bold=True, anchor="start", layer=TEXT, owner=own, kind="note"))
        for li, line in enumerate(clines):
            yy = top_y - (li + 0.6) * lh
            sheet.add(Text(cx, yy, line, fs, anchor="start", layer=TEXT, owner=own, kind="note"))
    return (x0, y_bot, x0 + max_w, top_y + 6.0)


# ===================================================================== Main General Composer


def draft_cylindrical_shell_sheet(spec: CylindricalShellSpec) -> CylindricalShellResult:
    """Generate a complete ASME Y14.100 / Y14.5-2018 drawing sheet for ANY thin-walled
    cylindrical shell STEP solid."""
    from build123d import import_step

    shp = import_step(str(spec.step_path))
    raw = shp.wrapped if hasattr(shp, "wrapped") else shp
    geo = analyze_cylindrical_shell(raw)

    # Strict ASME third-angle axes: X along tube (+X right), Z up in side elevation
    A = np.array([1.0, 0.0, 0.0])
    V = np.array([0.0, 0.0, 1.0])
    v_side = project_view(raw, "front", A, V, hidden=False)
    v_top = project_view(raw, "top", A, V, hidden=False)
    v_bot = project_view(raw, "bottom", A, V, hidden=False)
    v_iso = project_view(raw, "iso", A, V, hidden=False)

    # Tighten orthographic and isometric view bboxes directly from projected vertices
    for vw in (v_side, v_top, v_bot, v_iso):
        vw_pts = [pt for pl in (*vw.visible, *vw.hidden) for pt in pl]
        if vw_pts:
            vw.bbox = (
                min(p[0] for p in vw_pts),
                min(p[1] for p in vw_pts),
                max(p[0] for p in vw_pts),
                max(p[1] for p in vw_pts),
            )

    # Pick Section E-E station automatically from the widest UNREINFORCED intact 360-deg bare-barrel span!
    bare_intact_spans = _unreinforced_intact_spans(geo.intact_ring_spans, spec.hoop_bands)
    if spec.section_a_x is not None:
        sec_a_x = float(spec.section_a_x)
        in_band = any(hb.x0 <= sec_a_x <= hb.x1 for hb in spec.hoop_bands)
        if in_band:
            raise ValueError(
                f"section_a_x={sec_a_x:.1f} cuts through a local hoop reinforcement band; "
                f"place bare-barrel full-ring section inside unreinforced span {bare_intact_spans}"
            )
    elif bare_intact_spans:
        best_span = max(bare_intact_spans, key=lambda sp: sp[1] - sp[0])
        mid = 0.5 * (best_span[0] + best_span[1])
        cand = round(mid)
        sec_a_x = float(cand) if (best_span[0] + 2.0 <= cand <= best_span[1] - 2.0) else round(mid, 1)
    elif geo.intact_ring_spans:
        best_span = max(geo.intact_ring_spans, key=lambda sp: sp[1] - sp[0])
        sec_a_x = round(0.5 * (best_span[0] + best_span[1]), 1)
    else:
        sec_a_x = round(geo.x_min + 0.1 * geo.length_mm, 1)
    if not (geo.x_min <= sec_a_x <= geo.x_max):
        raise ValueError(f"section_a_x={sec_a_x:.2f} outside solid X range [{geo.x_min:.2f}, {geo.x_max:.2f}]")
    sec_a_in_band = any(hb.x0 <= sec_a_x <= hb.x1 for hb in spec.hoop_bands)
    sec_a = extract_section_edges(raw, sec_a_x, geo.r_out, geo.r_in)

    # Pick Section B-B station automatically through the deepest lower-side pocket or peak side slot
    sec_b: SectionSlice | None = None
    sec_b_x = spec.section_b_x
    if sec_b_x is None:
        if geo.lower_side_pockets:
            sec_b_x = round(geo.lower_side_pockets[0].peak_x, 1)
        elif geo.side_slots:
            sec_b_x = round(geo.side_slots[0].peak_x, 1)
    if sec_b_x is not None:
        sec_b_x = float(sec_b_x)
        if not (geo.x_min <= sec_b_x <= geo.x_max):
            raise ValueError(f"section_b_x={sec_b_x:.2f} outside solid X range [{geo.x_min:.2f}, {geo.x_max:.2f}]")
        sec_b = extract_section_edges(raw, sec_b_x, geo.r_out, geo.r_in)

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

    # Sheet size & ISO 5455 standard scales using shared STANDARD_SCALES / MIN_VIEW_WIDTH_SHARE
    sz = spec.sheet_size
    W, H = ISO_SHEETS[sz]
    usable_w = (W - 2.0 * INNER_MARGIN) - (242.0 if W >= 700.0 else 196.0) - 48.0
    max_vw_budget = min(0.58 * W, max(40.0, usable_w))
    down_scales = [c for c in STANDARD_SCALES if c <= 1.0]
    conformance_warnings: list[str] = []

    sc = None
    for cand in down_scales:
        vw = geo.length_mm * cand
        vh = geo.od_mm * cand
        if MIN_VIEW_WIDTH_SHARE * W <= vw <= max_vw_budget and vh <= 0.16 * H:
            sc = cand
            break
    if sc is None:
        fitting = [c for c in down_scales if geo.length_mm * c <= max_vw_budget and geo.od_mm * c <= 0.16 * H]
        if fitting:
            sc = fitting[0]
        else:
            # Largest scale that fits inside sheet inner frame if height/width limits are tight
            frame_fit = [c for c in down_scales if geo.length_mm * c <= usable_w and 3.0 * geo.od_mm * c <= H - 2.0 * INNER_MARGIN - 120.0]
            sc = frame_fit[0] if frame_fit else down_scales[-1]
            conformance_warnings.append(f"principal_scale_tight:{scale_label(sc)}")
    sc_str = scale_label(sc)

    sec_scales = [c for c in STANDARD_SCALES if c <= 1.0]
    sec_sc = next((c for c in sec_scales if geo.od_mm * c <= (160.0 if W >= 700.0 else 100.0)), sec_scales[-1])
    sec_sc_str = scale_label(sec_sc)

    det_sc = 5.0
    det_sc_str = scale_label(det_sc)

    iso_w_raw = max(1e-6, v_iso.bbox[2] - v_iso.bbox[0])
    iso_scales = [c for c in STANDARD_SCALES if c <= 0.5]
    iso_sc = next((c for c in iso_scales if iso_w_raw * c <= 170.0), iso_scales[-1])
    iso_sc_str = scale_label(iso_sc)

    is_unsigned = not _is_verified_cylindrical_release(spec)
    release_status = (
        "PRE-RELEASE / CHECK PRINT — PENDING SIGN-OFF"
        if is_unsigned
        else "RELEASED FOR PRODUCTION"
    )
    watermark = spec.watermark
    if watermark is None and is_unsigned:
        watermark = "PRE-RELEASE — CHECK PRINT"

    sh = Sheet(width=W, height=H, size_name=sz)
    fx0, fy0, fx1, fy1 = _draw_zoned_border(sh)
    right_col_w = 242.0 if W >= 700.0 else 196.0
    tb_rect = _draw_full_title_block(sh, spec, sc_str, release_status, date_str=eff_date)

    revs = list(spec.revisions) or [
        RevisionRow(spec.revision, "ALL", "Pre-release check print — pending sign-off", eff_date, "")
    ]
    rev_rect = _draw_revision_block(sh, revs, width=right_col_w)

    ply_rect = rev_rect
    if spec.winding_rows:
        ply_rect = _draw_winding_table(
            sh,
            x0=fx1 - right_col_w,
            y_top=rev_rect[1] - 4.0,
            width=right_col_w,
            title=spec.winding_title,
            rows=spec.winding_rows,
            footer=spec.winding_footer,
        )

    # ===================================================================== Principal Unbroken Orthographic Views
    vw_sh = geo.length_mm * sc
    vh_sh = geo.od_mm * sc
    ox_main = fx0 + 48.0  # leaves clean 48 mm band on left for OD dim + Datum A + Perp FCF

    # Vertical stack of strict Third-Angle views: TOP PLAN (top), SIDE ELEVATION (middle), BOTTOM PLAN (bottom)
    n_top_c = len(geo.top_cutouts)
    top_headroom = max(56.0, 26.0 + n_top_c * 11.5 + 16.0)
    top_footroom = max(78.0, 22.0 + n_top_c * 9.5 + 32.0)
    y_top_lo = fy1 - top_headroom - vh_sh
    y_side_lo = y_top_lo - top_footroom - vh_sh
    y_bot_lo = y_side_lo - 74.0 - vh_sh

    ox_top = ox_main + (v_top.bbox[0] - geo.x_min) * sc
    oy_top = y_top_lo + (v_top.bbox[1] + geo.r_out) * sc
    ox_side = ox_main + (v_side.bbox[0] - geo.x_min) * sc
    oy_side = y_side_lo + (v_side.bbox[1] + geo.r_out) * sc
    ox_bot = ox_main + (v_bot.bbox[0] - geo.x_min) * sc
    oy_bot = y_bot_lo + (v_bot.bbox[1] + geo.r_out) * sc

    def mx(x_mod: float) -> float:
        return ox_side + (x_mod - v_side.bbox[0]) * sc

    def my_top(y_mod: float) -> float:
        return oy_top + (y_mod - v_top.bbox[1]) * sc

    def my_side(z_mod: float) -> float:
        return oy_side + (z_mod - v_side.bbox[1]) * sc

    def my_bot(y_mod: float) -> float:
        # In bottom view, ydir = [0, -1, 0], so py = -y_mod
        return oy_bot + (-y_mod - v_bot.bbox[1]) * sc

    top_rect = _draw_projected_view(sh, v_top, ox_top, oy_top, sc, owner="view:top")
    side_rect = _draw_projected_view(sh, v_side, ox_side, oy_side, sc, owner="view:side")
    bot_rect = _draw_projected_view(sh, v_bot, ox_bot, oy_bot, sc, owner="view:bottom")

    # Centerlines on all three principal views (3.5 mm overrun per CON-04; flush aft on open-slot side view)
    has_aft_open_slot = bool(geo.side_slots and geo.side_slots[0].x1 >= geo.x_max - 1.0)
    for r_idx, rect in enumerate((top_rect, side_rect, bot_rect)):
        ym = 0.5 * (rect[1] + rect[3])
        r_over = -0.5 if (r_idx == 1 and has_aft_open_slot) else 3.5
        sh.add(Line(rect[0] - 3.5, ym, rect[2] + r_over, ym, layer=CENTER, style="center", owner="center"))

    # Orientation markers cleanly 8 mm right of view
    sh.add(Text(top_rect[2] + 8.0, top_rect[3] - 4.0, "STBD (+Y)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="label", kind="label"))
    sh.add(Text(top_rect[2] + 8.0, top_rect[1] + 4.0, "PORT (-Y)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="label", kind="label"))
    sh.add(Text(top_rect[2] + 8.0, 0.5 * (top_rect[1] + top_rect[3]), "BL 0", MIN_SHEET_FONT_MM,
                bold=True, anchor="start", layer=TEXT, owner="label", kind="label"))

    sh.add(Text(side_rect[2] + 8.0, side_rect[3] - 4.0, "TDC (+Z)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="label", kind="label"))
    sh.add(Text(side_rect[2] + 8.0, side_rect[1] + 4.0, "BDC (-Z)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="label", kind="label"))
    sh.add(Text(side_rect[2] + 8.0, 0.5 * (side_rect[1] + side_rect[3]), "WL 0 (B)", MIN_SHEET_FONT_MM,
                bold=True, anchor="start", layer=TEXT, owner="label", kind="label"))

    sh.add(Text(bot_rect[2] + 8.0, bot_rect[3] - 4.0, "PORT (-Y)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="label", kind="label"))
    sh.add(Text(bot_rect[2] + 8.0, bot_rect[1] + 4.0, "STBD (+Y)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="label", kind="label"))
    sh.add(Text(bot_rect[2] + 8.0, 0.5 * (bot_rect[1] + bot_rect[3]), "BL 0", MIN_SHEET_FONT_MM,
                bold=True, anchor="start", layer=TEXT, owner="label", kind="label"))

    # View titles cleanly centered below each view's dimension band
    top_title_dy = max(28.0, 12.0 + n_top_c * 9.5 + 8.5)
    sh.add(Text(0.5 * (top_rect[0] + top_rect[2]), top_rect[1] - top_title_dy,
                f"TOP PLAN VIEW (LOOKING DOWN FROM TDC) — SCALE {sc_str}",
                3.8, bold=True, layer=TEXT, owner="label", kind="label"))
    sh.add(Text(0.5 * (side_rect[0] + side_rect[2]), side_rect[1] - 38.0,
                f"SIDE ELEVATION (LOOKING AT PORT SIDE, UNBROKEN) — SCALE {sc_str}",
                3.8, bold=True, layer=TEXT, owner="label", kind="label"))
    sh.add(Text(0.5 * (bot_rect[0] + bot_rect[2]), bot_rect[1] - 42.0,
                f"BOTTOM PLAN VIEW (LOOKING UP FROM BDC) — SCALE {sc_str}",
                3.8, bold=True, layer=TEXT, owner="label", kind="label"))

    # ===================================================================== TOP VIEW DIMENSIONS & ATTACHED CUTOUT FCF
    x0_sh = mx(geo.x_min)
    x1_sh = mx(geo.x_max)
    ctol = spec.cutout_tol_mm

    # Conflict-free ASME Y14.3 / G-09 letter assignment: skip Datums (A, B, C) & confusing letters (I, O, Q, S, X, Z)
    detail_letter = "D"
    sec_a_letter = "E"
    sec_b_letter = "F"

    # Coordinate origin & axis indicator cleanly in open space strictly ABOVE all top_off tiers!
    y_origin = top_rect[3] + 22.0 + max(1, n_top_c) * 11.5 + 6.5
    sh.add(Text(x0_sh, y_origin, f"ORIGIN: X=0 AT DATUM A (STA {geo.x_min:.0f}), +X AFT, +Y STBD, +Z TDC",
                MIN_SHEET_FONT_MM, bold=True, anchor="start", layer=TEXT, owner="origin", kind="label"))

    for idx, tc in enumerate(geo.top_cutouts):
        xa, xb = mx(tc.x0), mx(tc.x1)
        tname = spec.top_cutout_names[idx] if idx < len(spec.top_cutout_names) else f"HATCH {idx + 1}"
        # Real toleranced axial cutout length (concise inside narrow spans so adjacent hatches never collide!)
        full_lbl = f"{tc.length:.1f} ±{ctol:g} ({tname})"
        short_lbl = f"{tc.length:.1f} ±{ctol:g}"
        dim_lbl = full_lbl if (xb - xa) >= text_width(full_lbl, MIN_SHEET_FONT_MM) + 12.0 else short_lbl
        _draw_dim_h(sh, xa, xb, top_rect[3], top_rect[3], top_rect[3] + 11.0,
                    dim_lbl, fs=MIN_SHEET_FONT_MM, owner=f"dim:top_len_{idx}")
        # Real toleranced axial offset from Datum A (staggered tiers so zero overlap!)
        y_off = top_rect[3] + 22.0 + idx * 11.5
        offset_a = tc.x0 - geo.x_min
        _draw_dim_h(
            sh, x0_sh, xa, top_rect[3], top_rect[3], y_off,
            f"{offset_a:.1f} ±{ctol:g} FROM A",
            fs=MIN_SHEET_FONT_MM,
            owner=f"dim:top_off_{idx}",
            text_side="right" if (xa - x0_sh) < 42.0 else "auto",
        )
        # Real toleranced chord width (symmetric about BL 0), staggered so left leader runs below right leader (ZERO crossing!)
        ax_e, ay_e = _snap_to_view_edge(v_top, ox_top, oy_top, sc, 0.5 * (xa + xb), my_top(tc.y0))
        n_top = len(geo.top_cutouts)
        tier_idx = (n_top - 1 - idx)
        ky_e = top_rect[1] - (8.5 + tier_idx * 9.5)
        kx_e = ax_e + 8.0
        sym_suffix = " SYM BL 0" if tc.symmetric else ""
        _draw_leader_with_fcf(
            sh, ax_e, ay_e, kx_e, ky_e,
            [f"{tname}: {tc.chord_width:.1f} ±{ctol:g} CHORD ({2.0 * tc.half_angle_deg:.1f}° / ARC {tc.arc_oml_mm:.1f}){sym_suffix}"],
            fs=MIN_SHEET_FONT_MM,
            owner=f"dim:top_w_{idx}",
        )

    # Attached ASME Y14.5 Profile FCF [⌓ | 1.0 | A | B | C] leadered cleanly onto the straight aft
    # contour edge of the last top cutout (clear of corner vertices!) with exact B-rep opening count.
    if geo.top_cutouts:
        target_tc = geo.top_cutouts[-1]
        # Land strictly on the straight aft edge clear of both corner vertices (Y = 0.50 * y1)
        ax_fcf, ay_fcf = _snap_to_view_edge(
            v_top, ox_top, oy_top, sc, mx(target_tc.x1), my_top(0.50 * target_tc.y1)
        )
        n_open = geo.discrete_opening_count
        parts_desc: list[str] = []
        if geo.top_cutouts:
            parts_desc.append(f"{len(geo.top_cutouts)} HATCH{'ES' if len(geo.top_cutouts) != 1 else ''}")
        if geo.bottom_cutouts:
            b_lbl = "NOSE GEAR" if len(geo.bottom_cutouts) == 1 and spec.bottom_cutout_names and "NOSE" in spec.bottom_cutout_names[0].upper() else "BOTTOM"
            parts_desc.append(f"{len(geo.bottom_cutouts)} {b_lbl}")
        if geo.side_slots:
            n_slots = sum(2 if s.symmetric else 1 for s in geo.side_slots)
            s_lbl = "WING-SLOT" if geo.lower_side_pockets else "SIDE SLOTS"
            parts_desc.append(f"{n_slots} {s_lbl}")
        if geo.lower_side_pockets:
            n_pockets = sum(2 if p.symmetric else 1 for p in geo.lower_side_pockets)
            p_lbl = "MAIN-GEAR POCKETS" if geo.side_slots else "LOWER POCKETS"
            parts_desc.append(f"{n_pockets} {p_lbl}")
        open_word = "OPENING" if n_open == 1 else "OPENINGS"
        fcf_lines = [f"ALL ROUTED CUTOUT CONTOURS ({n_open} {open_word} — NOTE 5)"]
        if parts_desc:
            fcf_lines.append(f"({', '.join(parts_desc)})")
        # Route leader cleanly UP-RIGHT into open pocket above aft bare barrel (y = top_rect[3] + 22,
        # 30+ mm below Section E-E's IML BORE leader and right of all top_off dims -> zero overlap!)
        _draw_leader_with_fcf(
            sh,
            ax_fcf,
            ay_fcf,
            ax_fcf + 14.0,
            top_rect[3] + 20.0,
            fcf_lines,
            fcf_cells=["⌓", f"{spec.cutout_profile_mm:.1f}", "A", "B", "C"],
            fs=MIN_SHEET_FONT_MM,
            owner="fcf:cutouts",
        )

    # Composite wind/fibre axis arrow cleanly below the TOP PLAN VIEW title (100% clear of all hatch chord callouts!)
    # Fibre / 0° axis arrow placed cleanly in wide-open white space ABOVE right half of Bottom Plan View
    # (zero overlap with Top Plan cutout callouts, FCFs, or 5X 90° HOOP BANDS!)
    _draw_fibre_arrow(sh, mx(geo.x_min + 0.72 * geo.length_mm), bot_rect[3] + 18.0,
                      length=44.0, label=spec.fibre_axis_label, fs=MIN_SHEET_FONT_MM)

    # ===================================================================== SIDE ELEVATION DIMENSIONS, HOOP BANDS, DATUM A & CUTTING PLANES
    # Overall length below Side Elevation (unbroken true scale!)
    _draw_dim_h(sh, x0_sh, x1_sh, side_rect[1], side_rect[1], side_rect[1] - 28.0,
                f"{geo.length_mm:.1f} ±{spec.length_tol_mm:g}", fs=MIN_SHEET_FONT_MM, owner="dim:overall_L")

    # Overall OD left of Side Elevation (centerline stops at -4.5 mm -> 100% clear of OD dim at -18 mm!)
    _draw_dim_v(sh, side_rect[1], side_rect[3], x0_sh, x0_sh, x0_sh - 18.0,
                f"Ø{geo.od_mm:.1f} ±{spec.od_tol_mm:g}", fs=MIN_SHEET_FONT_MM, owner="dim:overall_OD")

    # Datum A squarely attached to the VERTICAL extension line of forward trimmed end face (X = x_min)
    # + [⟂ | 0.50 | B] attached directly via leader to the forward trimmed end face (ZERO floating FCF!)
    y_ext_a_top = side_rect[3] + 24.0
    sh.add(Line(x0_sh, side_rect[3] + 1.5, x0_sh, y_ext_a_top, layer=DIMS, style="thin", owner="datum:A_ext"))
    _draw_datum_symbol(sh, x0_sh, side_rect[3] + 13.0, "A", direction="left", stem=7.0, box_s=7.0, owner="datum:A")
    _draw_leader_with_fcf(
        sh,
        x0_sh,
        side_rect[3] + 21.0,
        x0_sh + 14.0,
        side_rect[3] + 29.0,
        [],
        fcf_cells=["⟂", f"{spec.end_perp_mm:.2f}", "B"],
        fs=MIN_SHEET_FONT_MM,
        owner="fcf:perp_A",
    )

    # Local 90-deg hoop reinforcement bands: phantom boundary lines across cylinder + axial dimensions!
    if spec.hoop_bands:
        for bi, hb in enumerate(spec.hoop_bands):
            xba, xbb = mx(hb.x0), mx(hb.x1)
            sh.add(Poly(
                [(xba, side_rect[1]), (xbb, side_rect[1]), (xbb, side_rect[3]), (xba, side_rect[3])],
                layer=VISIBLE, style="thin", fill_rgb=(0.94, 0.96, 0.99), stroke=False, owner=f"band:{bi}",
            ))
            sh.add(Line(xba, side_rect[1] - 1.5, xba, side_rect[3] + 1.5, layer=CENTER, style="phantom", owner=f"band:{bi}"))
            sh.add(Line(xbb, side_rect[1] - 1.5, xbb, side_rect[3] + 1.5, layer=CENTER, style="phantom", owner=f"band:{bi}"))
        # Re-stroke side view visible geometry cleanly on top of subtle band shading
        _draw_projected_view(sh, v_side, ox_side, oy_side, sc, owner="view:side_top")
        # Leader pointing cleanly to the aft-end hoop band, listing all axial stations right on Side Elevation!
        hb_aft = spec.hoop_bands[-1]
        ax_hb, ay_hb = _snap_to_view_edge(v_side, ox_side, oy_side, sc, mx(0.5 * (hb_aft.x0 + hb_aft.x1)), side_rect[3])
        sta_summary = ", ".join(f"{hb.x0 - geo.x_min:.0f}-{hb.x1 - geo.x_min:.0f}" for hb in spec.hoop_bands)
        _draw_leader_with_fcf(
            sh,
            ax_hb,
            ay_hb,
            ax_hb - 18.0,
            side_rect[3] + 25.0,
            [f"{len(spec.hoop_bands)}X 90° HOOP BANDS ({spec.hoop_band_width_note})",
             f"X FROM A: {sta_summary} (DETAIL D)"],
            fs=MIN_SHEET_FONT_MM,
            owner="dim:hoop_bands",
        )

    # Slot axial start (real toleranced) and aft run to trimmed end (REF to avoid closed dimension chain)
    if geo.side_slots:
        ws = geo.side_slots[0]
        x_ws0 = mx(ws.x0)
        x_ws1 = mx(ws.x1)
        _draw_dim_h(sh, x0_sh, x_ws0, side_rect[1], side_rect[1], side_rect[1] - 16.5,
                    f"{ws.x0 - geo.x_min:.1f} ±{ctol:g} TO WING SLOT", fs=MIN_SHEET_FONT_MM, owner="dim:ws_start")
        ws_len_lbl = (
            f"({ws.length:.1f}) ({spec.side_slot_name})"
            if ws.x1 >= geo.x_max - 1.0
            else f"{ws.length:.1f} ±{ctol:g} ({spec.side_slot_name})"
        )
        _draw_dim_h(sh, x_ws0, x_ws1, side_rect[1], side_rect[1], side_rect[1] - 16.5,
                    ws_len_lbl, fs=MIN_SHEET_FONT_MM, owner="dim:ws_len")
        # Peak upper wing-slot Z above WL 0 + forward/aft opening heights
        ax_pk, ay_pk = _snap_to_view_edge(v_side, ox_side, oy_side, sc, mx(ws.peak_x), my_side(ws.peak_z))
        _draw_leader_with_fcf(
            sh,
            ax_pk,
            ay_pk,
            ax_pk - 18.0,
            side_rect[3] + 25.0,
            [f"WING SLOT PEAK Z +{ws.peak_z:.1f} ±{ctol:g} (X {ws.peak_x - geo.x_min:.1f} FROM A)",
             f"MIN Z {ws.z0:.1f} | FWD H {ws.fwd_z_hi - ws.fwd_z_lo:.1f} | AFT H {ws.aft_z_hi - ws.aft_z_lo:.1f}"],
            fs=MIN_SHEET_FONT_MM,
            owner="dim:ws_peak",
        )

    # Cutting Plane E-E (unreinforced intact closed ring!) and Cutting Plane F-F (wing slot + main gear bay!)
    _draw_cutting_plane(sh, mx(sec_a_x), side_rect[1], side_rect[3], sec_a_letter, look_left=True, owner=f"sec:{sec_a_letter}")
    if sec_b is not None and sec_b_x is not None:
        _draw_cutting_plane(sh, mx(sec_b_x), side_rect[1], side_rect[3], sec_b_letter, look_left=True, owner=f"sec:{sec_b_letter}")

    # Dashed Detail D callout circle on the axial Side Elevation (same X-R plane as Detail D per ASME Y14.3 §4.6!)
    # Prefer an interior hoop band clear of both tube ends and cutting planes E-E / F-F so both barrel stubs match Detail D.
    best_hb: HoopBandSpec | None = None
    if spec.hoop_bands:
        sec_xs_sh = [mx(sec_a_x)] + ([mx(sec_b_x)] if (sec_b is not None and sec_b_x is not None) else [])
        interior_bands = [
            hb for hb in spec.hoop_bands
            if hb.x0 > geo.x_min + 10.0 and hb.x1 < geo.x_max - 10.0
        ]
        cand_bands = interior_bands or list(spec.hoop_bands)
        best_hb = max(
            cand_bands,
            key=lambda hb: min(abs(mx(0.5 * (hb.x0 + hb.x1)) - sx) for sx in sec_xs_sh),
        )
        det_circle_x = mx(0.5 * (best_hb.x0 + best_hb.x1))
        det_circle_y = side_rect[3]
        det_lbl_dy = 7.0
        # Prefer whichever wall (top TDC or bottom BDC) has uninterrupted barrel on BOTH sides of the band
        # (matching Detail D's symmetric barrel stubs) and stays clear of Datum A!
        top_cut_near = any(
            not (tc.x1 < best_hb.x0 - 8.0 or tc.x0 > best_hb.x1 + 8.0) for tc in geo.top_cutouts
        )
        bot_cut_near = any(
            not (bc.x1 < best_hb.x0 - 8.0 or bc.x0 > best_hb.x1 + 8.0) for bc in geo.bottom_cutouts
        )
        if (best_hb.x0 <= geo.x_min + 10.0) or (top_cut_near and not bot_cut_near):
            det_circle_y = side_rect[1]
            det_lbl_dy = -6.5
        det_r_sh = 6.5
        sh.add(Circle(det_circle_x, det_circle_y, det_r_sh, layer=DIMS, style="hidden", owner="detail:circle"))
        sh.add(Text(det_circle_x + det_r_sh + 3.5, det_circle_y + det_lbl_dy, detail_letter, 4.2, bold=True,
                    layer=TEXT, owner="detail:circle", kind="label"))

    # ===================================================================== BOTTOM VIEW DIMENSIONS (NOSE & MAIN GEAR OPENINGS)
    for bi, bc in enumerate(geo.bottom_cutouts):
        xa, xb = mx(bc.x0), mx(bc.x1)
        bname = spec.bottom_cutout_names[bi] if bi < len(spec.bottom_cutout_names) else f"BOTTOM OPENING {bi + 1}"
        _draw_dim_h(sh, xa, xb, bot_rect[1], bot_rect[1], bot_rect[1] - 11.0,
                    f"{bc.length:.1f} ±{ctol:g} ({bname})", fs=MIN_SHEET_FONT_MM, owner=f"dim:bot_len_{bi}")
        _draw_dim_h(sh, x0_sh, xa, bot_rect[1], bot_rect[1], bot_rect[1] - 21.5,
                    f"{bc.x0 - geo.x_min:.1f} ±{ctol:g} FROM A", fs=MIN_SHEET_FONT_MM, owner=f"dim:bot_off_{bi}")
        # Explicitly show asymmetric PORT / STBD width about BL 0, snapped cleanly to visible cutout edge!
        ax_b, ay_b = _snap_to_view_edge(v_bot, ox_bot, oy_bot, sc, 0.5 * (xa + xb), my_bot(bc.y0))
        _draw_leader_with_fcf(
            sh,
            ax_b,
            ay_b,
            ax_b + 8.0,
            bot_rect[3] + 15.0,
            [f"{bc.chord_width:.1f} ±{ctol:g} WIDE (ASYM: {abs(bc.y0):.1f} PORT / {abs(bc.y1):.1f} STBD FROM BL 0)"],
            fs=MIN_SHEET_FONT_MM,
            owner=f"dim:bot_w_{bi}",
        )

    if geo.lower_side_pockets:
        mg = geo.lower_side_pockets[0]
        xa, xb = mx(mg.x0), mx(mg.x1)
        y_mg_fwd = my_bot(mg.fwd_y) if mg.fwd_y > 0 else bot_rect[1]
        y_mg_aft = my_bot(mg.aft_y) if mg.aft_y > 0 else bot_rect[1]
        _draw_dim_h(sh, xa, xb, y_mg_fwd, y_mg_aft, bot_rect[1] - 11.0,
                    f"{mg.length:.1f} ±{ctol:g}", fs=MIN_SHEET_FONT_MM, owner="dim:mg_len")
        _draw_dim_h(sh, x0_sh, xa, bot_rect[1], y_mg_fwd, bot_rect[1] - 32.0,
                    f"{mg.x0 - geo.x_min:.1f} ±{ctol:g} TO {spec.lower_pocket_name}",
                    fs=MIN_SHEET_FONT_MM, owner="dim:mg_off")
        # Inboard belly reach from BL 0: reference only (primary keel width is controlled on Section F-F),
        # snapped to the NEAR (upper / PORT -Y) bay edge so the leader never crosses BL 0 or opposite bay!
        ax_mg, ay_mg = _snap_to_view_edge(v_bot, ox_bot, oy_bot, sc, mx(mg.peak_x), my_bot(-abs(mg.y0)))
        _draw_leader_with_fcf(
            sh,
            ax_mg,
            ay_mg,
            ax_mg + 10.0,
            bot_rect[3] + 15.0,
            [f"(2X {abs(mg.y0):.1f} INBOARD FROM BL 0, Z {mg.z0:.1f})"],
            fs=MIN_SHEET_FONT_MM,
            owner="dim:mg_inb",
        )

    # Section E-E positioned cleanly clear of right tables (`fx1 - right_col_w`) and bottom frame
    sec_avail_left = ox_main + vw_sh + 12.0
    sec_avail_right = fx1 - right_col_w - 8.0
    label_pad_r = 46.0
    max_sec_span = max(30.0, sec_avail_right - sec_avail_left - label_pad_r - 20.0)
    if geo.od_mm * sec_sc > max_sec_span:
        shorter_scales = [c for c in STANDARD_SCALES if c < sec_sc and geo.od_mm * c <= max_sec_span]
        if shorter_scales:
            sec_sc = shorter_scales[0]
            sec_sc_str = scale_label(sec_sc)
    r_sec_sh = geo.r_out * sec_sc
    r_in_sh = geo.r_in * sec_sc
    sec_a_cx = min(sec_avail_right - r_sec_sh - label_pad_r, ox_main + vw_sh + 110.0)
    sec_a_cx = max(sec_avail_left + r_sec_sh + 18.0, sec_a_cx)
    sec_a_cy = max(fy0 + r_sec_sh + 26.0, min(fy1 - r_sec_sh - 34.0, fy1 - r_sec_sh - 76.0))
    _draw_section_slice(sh, sec_a, sec_a_cx, sec_a_cy, sec_sc, owner="section:A")

    # Centerline orientation labels on Section E-E
    sh.add(Text(sec_a_cx - 4.0, sec_a_cy + r_sec_sh + 7.5, "BL 0 (TDC)", MIN_SHEET_FONT_MM,
                bold=True, anchor="end", layer=TEXT, owner="section:A", kind="label"))
    sh.add(Text(sec_a_cx + r_sec_sh + 6.0, sec_a_cy, "STBD (+Y)", MIN_SHEET_FONT_MM,
                anchor="start", layer=TEXT, owner="section:A", kind="label"))

    # Physical IML TDC witness mark at 12 o'clock (Y=0, Z=+r_in) + Datum C attached via leader (never floating!)
    w_x, w_y = sec_a_cx, sec_a_cy + r_in_sh
    sh.add(Poly(
        [(w_x - 1.2, w_y), (w_x, w_y - 1.6), (w_x + 1.2, w_y)],
        layer=VISIBLE, style="thin", closed=False, owner="datum:C_mark",
    ))
    datum_c_lines = list(spec.datum_c_callout_lines) or [
        "IML TDC WITNESS LINE",
        "(BL 0, MANDREL, NOTE 6)",
    ]
    _draw_leader_with_fcf(
        sh,
        w_x,
        w_y,
        sec_a_cx + 6.0,
        sec_a_cy + r_sec_sh + 34.0,
        datum_c_lines,
        datum_letter="C",
        datum_dir="up",
        fs=MIN_SHEET_FONT_MM,
        owner="datum:C",
    )

    # Unambiguous IML Bore diameter dimension (collinear diametral ray at 120° / 300° with internal opposing
    # arrowheads on r_in) carrying cylindrical axis straightness FCF [⎯ | Ø1.0/1000] (ASME Y14.5 §8.4.1.2) + Datum B!
    a_bore = math.radians(120.0)
    ca_b, sa_b = math.cos(a_bore), math.sin(a_bore)
    p_in1 = (sec_a_cx + r_in_sh * ca_b, sec_a_cy + r_in_sh * sa_b)
    p_in2 = (sec_a_cx - r_in_sh * ca_b, sec_a_cy - r_in_sh * sa_b)
    sh.add(Line(p_in2[0], p_in2[1], p_in1[0], p_in1[1], layer=DIMS, style="thin", owner="dim:secE_bore"))
    sh.add(arrowhead(p_in1, (ca_b, sa_b), "dim:secE_bore", length=2.8, width=0.95))
    sh.add(arrowhead(p_in2, (-ca_b, -sa_b), "dim:secE_bore", length=2.8, width=0.95))

    bore_lines = [f"Ø{geo.id_mm:.2f} IML BORE (CAD)"]
    if spec.iml_bore_note:
        bore_lines.append(spec.iml_bore_note)
    elif spec.mandrel_id_callout:
        bore_lines.append(spec.mandrel_id_callout)
    ray_ext = r_sec_sh + 71.0
    _draw_leader_with_fcf(
        sh,
        p_in1[0],
        p_in1[1],
        sec_a_cx + ray_ext * ca_b,
        sec_a_cy + ray_ext * sa_b,
        bore_lines,
        fcf_cells=["⎯", f"Ø{spec.straightness_per_m_mm:.1f}/1000"],
        datum_letter="B",
        fs=MIN_SHEET_FONT_MM,
        owner="dim:secE_bore",
        draw_arrow=False,
    )

    # Separate OD callout pointing unambiguously inward onto outer circle r_out (lower-right 318°)
    a_od = math.radians(-42.0)
    _draw_leader_with_fcf(
        sh,
        sec_a_cx + r_sec_sh * math.cos(a_od),
        sec_a_cy + r_sec_sh * math.sin(a_od),
        sec_a_cx + 68.0,
        sec_a_cy - 66.0,
        [f"Ø{geo.od_mm:.1f} ±{spec.od_tol_mm:g} OD"],
        fs=MIN_SHEET_FONT_MM,
        owner="dim:secE_od",
    )

    ring_kind = "FULL RING" if sec_a.is_closed_ring else "PARTIAL SECTION (CUTOUT ZONE)"
    sh.add(Text(sec_a_cx, sec_a_cy - r_sec_sh - 12.0,
                f"SECTION {sec_a_letter}-{sec_a_letter} (STA {sec_a_x:.1f} — {ring_kind}, TRUE SCALE {sec_sc_str})",
                3.6, bold=True, layer=TEXT, owner="section:E", kind="label"))
    sec_e_sub = (
        f"WALL {geo.wall_mm:.2f} mm DRAWN AT TRUE {sec_sc_str} SCALE — UNREINFORCED BARREL"
        if (not sec_a_in_band and sec_a.is_closed_ring)
        else (
            f"WALL DRAWN AT TRUE {sec_sc_str} CAD SCALE (REINFORCED ZONE)"
            if sec_a_in_band
            else f"WALL {geo.wall_mm:.2f} mm DRAWN AT TRUE {sec_sc_str} SCALE — NON-CLOSED SECTION"
        )
    )
    sh.add(Text(sec_a_cx, sec_a_cy - r_sec_sh - 17.5, sec_e_sub,
                MIN_SHEET_FONT_MM, layer=TEXT, owner="section:E", kind="label"))

    # Section F-F (real B-rep wing-slot + main-gear-bay cross-section, TRUE SCALE!)
    if sec_b is not None and sec_b_x is not None:
        sec_b_cx = fx1 - right_col_w / 2.0 + 10.0
        sec_b_cy = ply_rect[1] - r_sec_sh - 16.0
        _draw_section_slice(sh, sec_b, sec_b_cx, sec_b_cy, sec_sc, owner="section:F")
        sh.add(Text(sec_b_cx, sec_b_cy + r_sec_sh + 8.5, "BL 0 (TDC)", MIN_SHEET_FONT_MM,
                    bold=True, layer=TEXT, owner="section:F", kind="label"))
        # Explicit WL 0 horizontal reference line & label so the vertical upper-slot dimension origin is unambiguous!
        sh.add(Line(sec_b_cx - r_sec_sh - 3.5, sec_b_cy, sec_b_cx - 12.0, sec_b_cy,
                    layer=DIMS, style="thin", owner="section:F"))
        sh.add(Text(sec_b_cx - r_sec_sh - 5.5, sec_b_cy, "WL 0", MIN_SHEET_FONT_MM,
                    bold=True, anchor="end", layer=TEXT, owner="section:F", kind="label"))
        # Dimension real B-rep upper crown & lower belly cutout edges on Section F-F!
        if sec_b.z_upper_min is not None:
            zu_sh = sec_b_cy + sec_b.z_upper_min * sec_sc
            y_u_ref = sec_b.y_upper_edge if sec_b.y_upper_edge is not None else geo.r_out
            x_u_ref = sec_b_cx + y_u_ref * sec_sc
            _draw_dim_v(sh, sec_b_cy, zu_sh, sec_b_cx + 12.0, x_u_ref, sec_b_cx + r_sec_sh + 16.0,
                        f"{sec_b.z_upper_min:.1f} ±{ctol:g}", fs=MIN_SHEET_FONT_MM, owner="dim:secF_zu")
        if sec_b.y_lower_edge is not None and sec_b.z_lower_edge is not None:
            yl_l = sec_b_cx - sec_b.y_lower_edge * sec_sc
            yl_r = sec_b_cx + sec_b.y_lower_edge * sec_sc
            zl_sh = sec_b_cy + sec_b.z_lower_edge * sec_sc
            _draw_dim_h(sh, yl_l, yl_r, zl_sh, zl_sh, sec_b_cy - r_sec_sh - 10.0,
                        f"{2.0 * sec_b.y_lower_edge:.1f} ±{ctol:g} KEEL (SYM BL 0)", fs=MIN_SHEET_FONT_MM, owner="dim:secF_keel")
        sh.add(Text(sec_b_cx, sec_b_cy - r_sec_sh - 20.0,
                    f"SECTION {sec_b_letter}-{sec_b_letter} (STA {sec_b_x:.1f} — SLOT & BAY, TRUE SCALE {sec_sc_str})",
                    3.6, bold=True, layer=TEXT, owner="section:F", kind="label"))

    # Detail D (TRUE ISOTROPIC wall & 90-deg hoop reinforcement band) cleanly above Title Block
    det_cx = fx1 - 102.0
    det_cy = tb_rect[3] + 34.0
    if best_hb is not None:
        bw_nom = best_hb.x1 - best_hb.x0
        hmin = best_hb.thickness_min_mm
        hmax = best_hb.thickness_max_mm
        eff_det_sc = det_sc
        half_band_span = bw_nom * 0.5 + 3.2
        if half_band_span * eff_det_sc + 14.0 > 100.0:
            avail_det_w = max(90.0, (fx1 - tb_rect[0]) - 20.0)
            cands_det = [c for c in sorted(STANDARD_SCALES, reverse=True) if c <= det_sc and half_band_span * 2.0 * c + 28.0 <= avail_det_w]
            if cands_det:
                eff_det_sc = cands_det[0]
            else:
                eff_det_sc = max(0.5, min(det_sc, (avail_det_w - 28.0) / max(1.0, half_band_span * 2.0)))
            det_cx = fx1 - 14.0 - half_band_span * eff_det_sc
        iml_lbl = f"IML (CAD Ø{geo.id_mm:.2f} / MANDREL SPEC SEE NOTE 3)"
        _draw_detail_wall_band(
            sh,
            cx=det_cx,
            cy=det_cy,
            wall_mm=geo.wall_mm,
            hoop_min_mm=hmin,
            hoop_max_mm=hmax,
            band_width_mm=bw_nom,
            scale=eff_det_sc,
            iml_label=iml_lbl,
            band_width_label=spec.hoop_band_width_note,
            wall_tol_pct=spec.wall_tol_pct,
        )

    # Isometric reference view cleanly placed between main views & Detail D, below Section A-A
    iso_w = (v_iso.bbox[2] - v_iso.bbox[0]) * iso_sc
    iso_h = (v_iso.bbox[3] - v_iso.bbox[1]) * iso_sc
    iso_cx = sec_a_cx - 8.0
    iso_cy = det_cy + 78.0
    iso_rect = _draw_projected_view(sh, v_iso, iso_cx - iso_w / 2.0, iso_cy - iso_h / 2.0, iso_sc, owner="view:iso")
    sh.add(Text(iso_cx, iso_rect[1] - 7.5, f"ISOMETRIC VIEW (REF) — SCALE {iso_sc_str}",
                3.6, bold=True, layer=TEXT, owner="view:iso", kind="label"))

    # ===================================================================== NOTES BLOCK (BOTTOM-LEFT)
    notes_list = list(spec.notes)
    if spec.mass_kg is None and not any("MASS" in str(n).upper() for n in notes_list):
        notes_list.append(f"MASS: TBD — ESTIMATE PENDING FOR REV {spec.revision}.")
    raw_notes_w = tb_rect[0] - fx0 - 16.0
    raw_notes_h = bot_rect[1] - 48.0 - fy0
    if raw_notes_w <= 12.0 or raw_notes_h <= 10.0:
        conformance_warnings.append(f"notes_area_cramped:{raw_notes_w:.1f}x{raw_notes_h:.1f}")
    notes_max_w = max(40.0, raw_notes_w)
    notes_max_h = max(24.0, raw_notes_h)
    _draw_notes_columns(sh, x0=fx0 + 6.0, y_bot=fy0 + 4.0, max_w=notes_max_w, max_h=notes_max_h,
                        notes=notes_list, fs=MIN_SHEET_FONT_MM, n_cols=2)

    width_share = vw_sh / W
    meets_width = width_share >= MIN_VIEW_WIDTH_SHARE - 1e-9
    if not meets_width:
        conformance_warnings.append(
            f"view_width_share_{width_share:.3f}_below_{MIN_VIEW_WIDTH_SHARE:.2f}"
        )
    summary = {
        "part_number": spec.part_number,
        "revision": spec.revision,
        "date": eff_date,
        "date_provenance": date_provenance,
        "sheet": sz,
        "scale": sc_str,
        "section_scale": sec_sc_str,
        "detail_scale": det_sc_str,
        "iso_scale": iso_sc_str,
        "largest_view_width_mm": round(vw_sh, 2),
        "width_share": round(width_share, 4),
        "meets_width_rule": meets_width,
        "conformance_warnings": conformance_warnings,
        "detail_d_omitted": best_hb is None,
        "broken": False,
        "cad_length_mm": round(geo.length_mm, 3),
        "cad_od_mm": round(geo.od_mm, 3),
        "cad_id_mm": round(geo.id_mm, 3),
        "cad_wall_mm": round(geo.wall_mm, 4),
        "section_a_x": sec_a_x,
        "section_a_closed_ring": sec_a.is_closed_ring,
        "section_a_in_hoop_band": sec_a_in_band,
        "unreinforced_intact_spans": bare_intact_spans,
        "section_a_wall_sheet_mm": round(geo.wall_mm * sec_sc, 4),
        "section_b_x": sec_b_x,
        "release_status": release_status,
        "discrete_opening_count": geo.discrete_opening_count,
        "top_cutouts": len(geo.top_cutouts),
        "bottom_cutouts": len(geo.bottom_cutouts),
        "side_slots": len(geo.side_slots),
        "lower_side_pockets": len(geo.lower_side_pockets),
        "lower_side_pocket_span_mm": (
            [round(geo.lower_side_pockets[0].x0, 3), round(geo.lower_side_pockets[0].x1, 3), round(geo.lower_side_pockets[0].length, 3)]
            if geo.lower_side_pockets
            else None
        ),
        "hoop_bands": len(spec.hoop_bands),
    }

    return CylindricalShellResult(
        sheet=sh,
        geometry=geo,
        section_a=sec_a,
        section_b=sec_b,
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


def _safe_filename_slug(raw: str, fallback: str) -> str:
    """Sanitize a filename component and strip path traversal tokens."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "").strip())
    cleaned = cleaned.replace("..", "_").strip("._-")
    return cleaned or fallback


def write_cylindrical_shell_drawing(
    spec: CylindricalShellSpec,
    out_dir: str | Path,
    *,
    png_dpi: int | None = 200,
) -> tuple[CylindricalShellResult, dict[str, Path]]:
    """Generate and export SVG, PDF (with explicit neutral owner metadata), DXF, and optional PNG."""
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    res = draft_cylindrical_shell_sheet(spec)
    safe_pn = _safe_filename_slug(spec.part_number, "part")
    safe_rev = _safe_filename_slug(spec.revision, "0")
    stem = f"{safe_pn}_{safe_rev}"
    svg_p = (out / f"{stem}.svg").resolve()
    pdf_p = (out / f"{stem}.pdf").resolve()
    dxf_p = (out / f"{stem}.dxf").resolve()
    for path_obj in (svg_p, pdf_p, dxf_p):
        if not path_obj.is_relative_to(out):
            raise ValueError(f"refusing to write outside output directory {out}: {path_obj}")

    meta = {
        "author": spec.owner,
        "creator": spec.owner,
        "producer": spec.owner,
        "subject": f"{spec.part_number} Rev {spec.revision} — {spec.description}",
    }
    write_svg(res.sheet, str(svg_p), watermark=res.watermark)
    write_pdf(res.sheet, str(pdf_p), title=f"{spec.part_number} Rev {spec.revision} — {spec.description}",
              metadata=meta, watermark=res.watermark)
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
            _log.debug("PyMuPDF (fitz) unavailable; falling back to pdftoppm")
        except Exception as exc:
            _log.warning("PyMuPDF PNG render failed (%s); falling back to pdftoppm", exc)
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
                    _log.warning("pdftoppm PNG render failed (%s); preserving SVG/PDF/DXF outputs", exc)
                finally:
                    if tmp_png.exists():
                        tmp_png.unlink()
        if rendered:
            files["png"] = png_p
    return res, files
