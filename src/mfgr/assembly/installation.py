"""Multi-view scaled assembly & installation drawings (ASME Y14.24 / Y14.34 / Y14.3 / Y14.2M).

Extends OpenTraveler's assembly drawing pipeline with:
  - True ISO 5455 scaled third-angle orthographic views (Side, Top, Front/End) sharing exact
    projection axes (CON-02) with optional ASME Y14.2M phantom alternate-position overlays
    (e.g. retracted/stowed envelopes) and datum planes.
  - Real geometric installation, rigging and envelope dimensions clamped strictly inside the
    sheet frame with collision-checked text placement.
  - Non-orphan ASME Y14.3 detail callouts automatically projected onto the parent view so every
    Detail View (A, B, ...) has a verified callout boundary circle and letter on its parent view.
  - Z-buffer-verified smart balloon routing: every balloon anchor lands on an eroded interior
    visible pixel of its own solid (zero empty-air dots), avoids slicing across unrelated bodies,
    untangles leader crossings via 2-opt local search, and guarantees minimum balloon separation.
  - Paginated, multi-line wrapped ASME Y14.34 Parts Lists & Notes enforcing >= 2.50 mm lettering
    with zero ellipsis truncation, explicit mass/status columns, and gated release status.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Sequence

import numpy as np

from mfgr.drawing import titleblock as tb
from mfgr.drawing.export import write_dxf, write_pdf_pages, write_svg
from mfgr.drawing.scale import ISO_SHEETS
from mfgr.drawing.sheet import (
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
    rects_overlap,
    seg_hits_rect,
    text_width,
    wrap_text,
)
from mfgr.model import ShopConfig

from . import ga as ga_mod
from . import render as R
from .mesh import Mesh

INK = (0.07, 0.07, 0.07)
PHANTOM_RGB = (0.34, 0.42, 0.54)
REF_EDGE_RGB = (0.48, 0.50, 0.54)
DETAIL_RING_RGB = (0.10, 0.24, 0.46)
BAL_LEADER_CLEAR_MM = 1.5
_LOG = logging.getLogger(__name__)
_MASS_UNIT_RE = re.compile(r"\b(kg|lbs?|g)\b", re.IGNORECASE)


def _norm_mass_unit(text: str) -> str | None:
    m = _MASS_UNIT_RE.search(text or "")
    if not m:
        return None
    u = m.group(1).lower()
    return "lb" if u == "lbs" else u


# ---------------------------------------------------------------- Data model


@dataclass
class ComponentBody:
    """One named 3D solid body placed in assembly coordinates (mm)."""

    mesh: Mesh
    key: str
    find: int | None = None
    rgb: tuple[float, float, float] = (0.95, 0.96, 0.97)
    edge_rgb: tuple[float, float, float] = INK
    edge_w: float = 0.25
    is_reference: bool = False
    is_hidden_internal: bool = False
    is_conceptual: bool = False
    feature_deg: float | None = None
    two_sided: bool = False


@dataclass
class AlternateStateSpec:
    """Alternate mechanical pose (e.g. retracted/stowed) rendered in ASME phantom lines."""

    label: str
    bodies: list[ComponentBody]
    stroke_rgb: tuple[float, float, float] = PHANTOM_RGB


@dataclass(frozen=True)
class ViewDatum:
    """Datum plane drawn as a centreline across an orthographic view."""

    label: str
    axis: Literal["u", "v"]  # u = screen-horizontal model axis, v = screen-vertical model axis
    coord_mm: float
    label_side: Literal["start", "end", "mid_above"] = "end"
    extend_mm: float = 6.0
    label_offset_mm: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True)
class ViewAngleDim:
    """True angular dimension (arc, arrowheads, tangent ray & label) anchored in 3D coordinates (mm)."""

    vertex_mm: tuple[float, float, float]
    ray1_mm: tuple[float, float, float]
    ray2_mm: tuple[float, float, float]
    arc_radius_mm: float = 28.0
    label: str = ""
    draw_ray1: bool = False
    draw_ray2: bool = True
    label_offset_mm: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True)
class ViewMarker:
    """Reference point symbol (CG quartered circle or NP diamond) plotted in 3D coordinates (mm)."""

    point_mm: tuple[float, float, float]
    label: str
    symbol: Literal["cg", "target"] = "cg"
    label_dx_mm: float = 12.0
    label_dy_mm: float = 10.0


@dataclass(frozen=True)
class ViewDim:
    """Linear dimension or leader callout anchored in 3D assembly coordinates (mm)."""

    kind: Literal["h", "v", "callout"]
    p1_mm: tuple[float, float, float]
    p2_mm: tuple[float, float, float] | None = None
    offset_mm: float = 10.0  # sheet mm offset outside view (h: +above/-below, v: +right/-left)
    label: str = ""
    callout_dx_mm: float = 14.0
    callout_dy_mm: float = 10.0
    relative_to_feature: bool = False  # if True, offset_mm is relative to projected feature coords, not view box
    text_offset_mm: tuple[float, float] | None = None  # optional leader-elbow offset (dx, dy) for tight/bisected spans


_SCALE_RATIO_RE = re.compile(r"(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)")


def ratio_to_text(scale: float) -> str:
    """Format a positive numeric drawing scale factor as canonical ``1:N`` or ``N:1`` text."""
    s = float(scale)
    if not math.isfinite(s) or s <= 0.0:
        raise ValueError(f"drawing scale must be finite and positive, got {scale!r}")
    if abs(s - 1.0) <= 1e-6:
        return "1:1"
    if s < 1.0:
        den = 1.0 / s
        den_s = str(int(round(den))) if abs(den - round(den)) < 1e-4 else f"{den:g}"
        return f"1:{den_s}"
    num_s = str(int(round(s))) if abs(s - round(s)) < 1e-4 else f"{s:g}"
    return f"{num_s}:1"


def _validate_scale_ratio_text(text: str, numeric_scale: float, field_name: str) -> None:
    m = _SCALE_RATIO_RE.search(text)
    if not m:
        raise ValueError(f"{field_name} {text!r} must state scale {ratio_to_text(numeric_scale)!r}")
    parsed = float(m.group(1)) / float(m.group(2))
    if abs(parsed - float(numeric_scale)) > 1e-3 * max(1.0, float(numeric_scale)):
        raise ValueError(
            f"{field_name} {text!r} conflicts with numeric scale {numeric_scale:g} "
            f"(expected {ratio_to_text(numeric_scale)!r})"
        )


def resolve_detail_scale_text(dv: DetailViewSpec) -> str:
    """Derive or verify DetailViewSpec ``scale_text`` against ``fixed_scale``."""
    raw = (dv.scale_text or "").strip()
    if dv.fixed_scale is None:
        return raw or "NTS (ISOMETRIC)"
    base = ratio_to_text(dv.fixed_scale)
    if not raw or raw == "NTS (ISOMETRIC)":
        return f"{base} (ISOMETRIC)"
    _validate_scale_ratio_text(raw, dv.fixed_scale, f"DetailViewSpec({dv.letter}).scale_text")
    return raw


def resolve_installation_scale_text(spec: InstallationSpec) -> str:
    """Derive or verify InstallationSpec ``scale_text`` against ``ortho_scale``."""
    raw = (spec.scale_text or "").strip()
    is_kit_only = bool(getattr(spec, "is_kit_only", False)) or ((not spec.overall_bodies) and bool(spec.parts_list))
    if is_kit_only and (not raw or raw.upper() == "N/A"):
        return "N/A"
    base = ratio_to_text(spec.ortho_scale)
    if not raw:
        return base
    _validate_scale_ratio_text(raw, spec.ortho_scale, "InstallationSpec.scale_text")
    return raw


@dataclass
class DetailViewSpec:
    """Enlarged detail view strictly linked to a parent view callout circle (zero orphans)."""

    letter: str
    title: str
    parent_view: Literal["side", "top", "front", "overall_iso"]
    parent_center_mm: tuple[float, float, float]
    parent_radius_mm: float
    bodies: list[ComponentBody]
    callout_angle_deg: float = 45.0
    balloon_finds: list[int] | None = None
    camera: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None
    fixed_scale: float | None = None  # optional exact scale factor (e.g. 0.5 for 1:2); None = auto-fit
    scale_text: str = ""
    callouts: list[ViewDim] = field(default_factory=list)
    max_faces_per_body: int | None = None
    preferred_quadrants: dict[int, float] = field(default_factory=dict)  # optional find -> preferred angle deg
    balloon_subtitles: dict[int, str] = field(default_factory=dict)  # optional find -> ASME qualifier text
    preferred_anchor_pts: dict[int, tuple[float, float, float]] = field(default_factory=dict)  # find -> 3D hint mm

    def __post_init__(self) -> None:
        self.scale_text = resolve_detail_scale_text(self)


@dataclass
class InsetViewSpec:
    """Dedicated framed NTS schematic / cutaway / auxiliary view separated from scaled CAD views."""

    title: str
    subtitle: str = "NTS — SCHEMATIC BREAKDOWN (NOT IN INSTALLED POSITION)"
    bodies: list[ComponentBody] = field(default_factory=list)
    balloon_finds: list[int] | None = None
    camera: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None
    callouts: list[ViewDim] = field(default_factory=list)
    max_faces_per_body: int | None = None
    preferred_quadrants: dict[int, float] = field(default_factory=dict)
    balloon_subtitles: dict[int, str] = field(default_factory=dict)
    preferred_anchor_pts: dict[int, tuple[float, float, float]] = field(default_factory=dict)
    full_sheet: bool = False
    bal_r: float = 3.6


@dataclass
class PartsListRow:
    """One ASME Y14.34 Parts List row with explicit mass and BOM status/material."""

    find: int
    qty: float | str
    unit: str
    part_number: str
    description: str
    mass_text: str = ""
    material_spec: str = ""
    ballooned: bool = True
    row_tint: tuple[float, float, float] | None = None


@dataclass
class BalloonAudit:
    """Automated geometric verification metrics for one ballooned view."""

    view_name: str
    total: int
    empty_air_anchors: int
    overlaps: int
    leader_crossings: int
    balloon_leader_hits: int
    foreign_body_crossings: int
    finds_placed: list[int] = field(default_factory=list)
    scale_deviation: bool = False
    requested_scale: float | None = None
    effective_scale: float | None = None
    unverified_balloons: list[int] = field(default_factory=list)


@dataclass
class InstallationSpec:
    """Complete declarative specification for a multi-sheet scaled assembly installation drawing."""

    part_number: str
    revision: str
    description: str
    owner: str
    project: str
    date: str
    mass_tb: str
    mass_is_estimate: bool = False
    material_tb: str = "SEE PARTS LIST"
    finish_tb: str = "PER SPEC & NOTES"
    variant: str = ""
    drawing_type: str = "ASSEMBLY"
    drawn_by: str = ""
    checked_by: str = ""
    approved_by: str = ""
    release_status: str = ""
    revisions: list[dict] = field(default_factory=list)
    sheet_size: str = "A2"
    ortho_scale: float = 0.2  # 1:5
    scale_text: str = ""
    end_view_frame: Literal["right", "left"] = "right"  # "right" = Rear View (Looking Forward) in 3rd-angle
    side_view_title: str = ""
    top_view_title: str = ""
    end_view_title: str = ""
    iso_view_title: str = ""
    ortho_max_faces_per_body: int | None = None
    alt_max_faces_per_body: int | None = None
    overall_iso_max_faces_per_body: int | None = None
    overall_bodies: list[ComponentBody] = field(default_factory=list)
    ortho_hidden_bodies: list[ComponentBody] = field(default_factory=list)
    alternate_state: AlternateStateSpec | None = None
    side_datums: list[ViewDatum] = field(default_factory=list)
    side_dims: list[ViewDim] = field(default_factory=list)
    side_angle_dims: list[ViewAngleDim] = field(default_factory=list)
    side_markers: list[ViewMarker] = field(default_factory=list)
    top_datums: list[ViewDatum] = field(default_factory=list)
    top_dims: list[ViewDim] = field(default_factory=list)
    top_markers: list[ViewMarker] = field(default_factory=list)
    front_datums: list[ViewDatum] = field(default_factory=list)
    front_dims: list[ViewDim] = field(default_factory=list)
    front_markers: list[ViewMarker] = field(default_factory=list)
    overall_iso_camera: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None
    overall_iso_finds: list[int] | None = None
    overall_iso_callouts: list[ViewDim] = field(default_factory=list)
    overall_iso_balloon_subtitles: dict[int, str] = field(default_factory=dict)
    overall_iso_preferred_quadrants: dict[int, float] = field(default_factory=dict)
    overall_iso_preferred_anchor_pts: dict[int, tuple[float, float, float]] = field(default_factory=dict)
    overall_iso_bal_r: float = 3.6
    principal_data: list[tuple[str, str]] = field(default_factory=list)
    principal_data_title: str = "PRINCIPAL INSTALLATION & KINEMATICS DATA"
    detail_views: list[DetailViewSpec] = field(default_factory=list)
    inset_views: list[InsetViewSpec] = field(default_factory=list)
    parts_list: list[PartsListRow] = field(default_factory=list)
    parts_list_mass_header: str = "MASS (kg)"
    parts_list_summary: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    min_font_mm: float = 2.50
    unit_system: Literal["metric", "imperial"] | None = None

    def __post_init__(self) -> None:
        if self.sheet_size not in ISO_SHEETS:
            raise ValueError(f"Unknown sheet_size {self.sheet_size!r}; expected one of {tuple(ISO_SHEETS)}")
        if self.unit_system == "imperial" and self.parts_list_mass_header == "MASS (kg)":
            self.parts_list_mass_header = "MASS (lb)"
        tb_unit = _norm_mass_unit(self.mass_tb)
        hdr_unit = _norm_mass_unit(self.parts_list_mass_header)
        if tb_unit and hdr_unit and tb_unit != hdr_unit:
            raise ValueError(
                f"mass_tb unit {tb_unit!r} conflicts with parts_list_mass_header {self.parts_list_mass_header!r}"
            )
        if self.unit_system == "imperial" and tb_unit == "kg":
            raise ValueError(f"mass_tb {self.mass_tb!r} conflicts with imperial unit_system")
        if self.unit_system == "metric" and tb_unit == "lb":
            raise ValueError(f"mass_tb {self.mass_tb!r} conflicts with metric unit_system")
        self.scale_text = resolve_installation_scale_text(self)


@dataclass
class InstallationResult:
    """Rendered sheets and self-audit telemetry."""

    sheets: list[Sheet]
    sheet_titles: list[str]
    balloon_audits: list[BalloonAudit]
    detail_callouts_drawn: list[str]
    orphan_details: list[str]
    min_font_mm_actual: float
    ellipsis_count: int
    largest_view_width_share: float
    finds_ballooned: set[int]
    missing_balloon_finds: list[int]
    ortho_face_retention_ratio: float = 1.0
    alt_face_retention_ratio: float = 1.0
    view_labels: dict[str, str] = field(default_factory=dict)
    largest_view_height_share: float = 0.0
    artifact_sha256: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------- Geometry & collision helpers


def _ccw(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
    return (c[1] - a[1]) * (b[0] - a[0]) - (b[1] - a[1]) * (c[0] - a[0])


def _segments_intersect(
    p1: tuple[float, float],
    p2: tuple[float, float],
    q1: tuple[float, float],
    q2: tuple[float, float],
    eps: float = 1e-6,
) -> bool:
    """True if open-interior segments p1-p2 and q1-q2 strictly cross."""
    # Fast bbox reject
    if (max(p1[0], p2[0]) < min(q1[0], q2[0]) - eps or
            max(q1[0], q2[0]) < min(p1[0], p2[0]) - eps or
            max(p1[1], p2[1]) < min(q1[1], q2[1]) - eps or
            max(q1[1], q2[1]) < min(p1[1], p2[1]) - eps):
        return False
    l1 = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    l2 = math.hypot(q2[0] - q1[0], q2[1] - q1[1])
    if l1 <= 1e-12 or l2 <= 1e-12:
        return False
    d1 = _ccw(p1, p2, q1) / l1
    d2 = _ccw(p1, p2, q2) / l1
    d3 = _ccw(q1, q2, p1) / l2
    d4 = _ccw(q1, q2, p2) / l2
    return (d1 * d2 < -eps) and (d3 * d4 < -eps)


def _pt_seg_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    vx, vy = b[0] - a[0], b[1] - a[1]
    l2 = vx * vx + vy * vy
    if l2 < 1e-12:
        return math.hypot(pt[0] - a[0], pt[1] - a[1])
    t = max(0.0, min(1.0, ((pt[0] - a[0]) * vx + (pt[1] - a[1]) * vy) / l2))
    return math.hypot(pt[0] - (a[0] + t * vx), pt[1] - (a[1] + t * vy))


def _place_text_clear(
    x: float,
    y: float,
    s: str,
    size: float,
    anchor: str,
    bold: bool,
    frame: Rect,
    placed: list[Rect],
    nudge_dirs: Sequence[tuple[float, float]] = ((0, 0), (0, 3.8), (0, -3.8), (4.5, 0), (-4.5, 0),
                                                 (0, 7.2), (0, -7.2), (8.0, 3.8), (-8.0, 3.8)),
    avoid_segs: Sequence[tuple[float, float, float, float]] = (),
) -> tuple[float, float]:
    """Choose a position near (x, y) inside ``frame`` that avoids overlapping ``placed`` boxes
    and optional line segments ``avoid_segs``."""
    fx0, fy0, fx1, fy1 = frame
    w = text_width(s, size, bold)
    h = size
    best_pt = (x, y)
    best_hits = 10**9
    for dx, dy in nudge_dirs:
        cx, cy = x + dx, y + dy
        if anchor == "start":
            bx0, bx1 = cx, cx + w
        elif anchor == "end":
            bx0, bx1 = cx - w, cx
        else:
            bx0, bx1 = cx - w / 2.0, cx + w / 2.0
        # Clamp inside frame with 2 mm margin
        shift_x = 0.0
        if bx0 < fx0 + 2.0:
            shift_x = (fx0 + 2.0) - bx0
        elif bx1 > fx1 - 2.0:
            shift_x = (fx1 - 2.0) - bx1
        cx += shift_x
        bx0 += shift_x
        bx1 += shift_x
        if fy1 - fy0 < h + 4.0:
            _LOG.warning("Frame height %.2f mm < text height %.2f mm + margin; centering vertically", fy1 - fy0, h)
            cy = (fy0 + fy1) / 2.0
        else:
            lo_y = min(fy0 + h / 2.0 + 2.0, fy1 - h / 2.0 - 2.0)
            hi_y = max(lo_y, fy1 - h / 2.0 - 2.0)
            cy = min(max(cy, lo_y), hi_y)
        cand = (bx0 - 0.6, cy - h / 2.0 - 0.5, bx1 + 0.6, cy + h / 2.0 + 0.5)
        hits = sum(1 for r in placed if rects_overlap(cand, r))
        if avoid_segs:
            hits += sum(1 for s1, s2, s3, s4 in avoid_segs if seg_hits_rect(s1, s2, s3, s4, cand))
        if hits == 0:
            placed.append(cand)
            return (cx, cy)
        if hits < best_hits:
            best_hits = hits
            best_pt = (cx, cy)
    cx, cy = best_pt
    if anchor == "start":
        bx0, bx1 = cx, cx + w
    elif anchor == "end":
        bx0, bx1 = cx - w, cx
    else:
        bx0, bx1 = cx - w / 2.0, cx + w / 2.0
    placed.append((bx0 - 0.6, cy - h / 2.0 - 0.5, bx1 + 0.6, cy + h / 2.0 + 0.5))
    return (cx, cy)


# ---------------------------------------------------------------- Smart z-buffer balloon router


def _sample_foreign_hits(
    bx: float,
    by: float,
    ax: float,
    ay: float,
    own_body_ids: set[int],
    ref_body_ids: set[int],
    zbuf: dict,
    s: float,
    dx: float,
    dy: float,
    bal_r: float,
) -> tuple[int, int]:
    """Count samples along leader segment (balloon rim -> anchor) hitting foreign vs reference bodies."""
    if not zbuf or zbuf.get("idbuf") is None:
        return (0, 0)
    idbuf = zbuf["idbuf"]
    lo = zbuf["lo"]
    px = zbuf["px"]
    H, W = zbuf["shape"]
    vx, vy = ax - bx, ay - by
    L = math.hypot(vx, vy)
    if L < bal_r + 0.5:
        return (0, 0)
    t0 = min(0.85, (bal_r + 0.8) / L)
    ts = np.linspace(t0, 0.94, 48)
    sx = bx + vx * ts
    sy = by + vy * ts
    # Map sheet mm back to render view units
    ux = (sx - dx) / s
    uy = (sy - dy) / s
    ix = np.floor((ux - lo[0]) / px).astype(int)
    iy = np.floor((uy - lo[1]) / px).astype(int)
    inb = (ix >= 0) & (ix < W) & (iy >= 0) & (iy < H)
    if not inb.any():
        return (0, 0)
    vals = idbuf[iy[inb], ix[inb]]
    foreign = 0
    ref = 0
    for v in vals.tolist():
        if v < 0 or v in own_body_ids:
            continue
        if v in ref_body_ids:
            ref += 1
        else:
            foreign += 1
    return (foreign, ref)


def _perimeter_slots(
    ext: Rect,
    box: Rect,
    bal_r: float,
    keepouts: list[Rect],
    n_slots: int = 120,
    extra_ring: bool = False,
) -> list[tuple[float, float]]:
    """Generate evenly spaced candidate balloon positions on a rounded perimeter outside ``ext``
    and strictly inside ``box``, excluding any slot overlapping ``keepouts``."""
    rings = [max(2.6 * bal_r, 9.5)]
    if extra_ring:
        rings.append(rings[0] + max(2.6 * bal_r, 8.5))
    raw: list[tuple[float, float]] = []
    for pad in rings:
        rx0 = max(box[0] + bal_r + 1.5, ext[0] - pad)
        ry0 = max(box[1] + bal_r + 1.5, ext[1] - pad)
        rx1 = min(box[2] - bal_r - 1.5, ext[2] + pad)
        ry1 = min(box[3] - bal_r - 1.5, ext[3] + pad)
        if rx1 <= rx0 + 2 * bal_r:
            rx0, rx1 = box[0] + bal_r + 1.5, box[2] - bal_r - 1.5
        if ry1 <= ry0 + 2 * bal_r:
            ry0, ry1 = box[1] + bal_r + 1.5, box[3] - bal_r - 1.5

        w = max(rx1 - rx0, 1.0)
        h = max(ry1 - ry0, 1.0)
        per = 2.0 * (w + h)
        for k in range(n_slots):
            u = (k / n_slots) * per
            if u < w:
                pt = (rx0 + u, ry0)
            elif u < w + h:
                pt = (rx1, ry0 + (u - w))
            elif u < 2 * w + h:
                pt = (rx1 - (u - w - h), ry1)
            else:
                pt = (rx0, ry1 - (u - 2 * w - h))
            raw.append(pt)
    # Filter out slots hitting keepout rects (deduplicate close points when clamped)
    valid: list[tuple[float, float]] = []
    seen_q: set[tuple[int, int]] = set()
    for bx, by in raw:
        qk = (round(bx * 2), round(by * 2))
        if qk in seen_q:
            continue
        seen_q.add(qk)
        brect = (bx - bal_r - 1.0, by - bal_r - 1.0, bx + bal_r + 1.0, by + bal_r + 1.0)
        if any(rects_overlap(brect, ko) for ko in keepouts):
            continue
        valid.append((bx, by))
    return valid


def place_balloons_smart(
    targets: list[dict],
    zbuf: dict,
    s: float,
    dx: float,
    dy: float,
    ext: Rect,
    box: Rect,
    bal_r: float,
    *,
    view_name: str = "view",
    ref_body_ids: set[int] | None = None,
    keepouts: list[Rect] | None = None,
) -> tuple[list[tuple[int, str, tuple[float, float], tuple[float, float]]], BalloonAudit]:
    """Route balloons from real visible interior body pixels to unobstructed perimeter slots.

    Each entry in ``targets`` is a dict:
      ``{"find": int, "key": str, "body_ids": list[int], "pref_deg": float | None}``.
    Returns ``([(find, key, (ax, ay), (bx, by)), ...], BalloonAudit)``.
    """
    ref_ids = set(ref_body_ids or ())
    kos = list(keepouts or ())
    if not targets:
        return [], BalloonAudit(view_name, 0, 0, 0, 0, 0, 0, [])

    samples_map = (zbuf or {}).get("body_samples") or {}
    idbuf = (zbuf or {}).get("idbuf")
    lo = (zbuf or {}).get("lo")
    px = (zbuf or {}).get("px")
    shape = (zbuf or {}).get("shape")
    H, W = shape if shape is not None else (0, 0)

    # Build sheet-mm candidate interior anchors for each target strictly from visible z-buffer pixels
    # (or explicit hidden-solid interior samples when ``is_hidden=True``).
    clean_targets: list[dict] = []
    empty_air = 0
    unverified_finds: list[int] = []
    for tgt in targets:
        bids = list(tgt.get("body_ids") or ())
        is_hidden = bool(tgt.get("is_hidden", False))
        explicit_view = tgt.get("explicit_anchors_view")
        if explicit_view is not None:
            pts_view = list(explicit_view)
        else:
            pts_view = []
            per_body_cap = max(4, 16 // max(len(bids), 1))
            for bi in bids:
                bpts = samples_map.get(bi, [])
                if len(bpts) > per_body_cap:
                    step = max(1, len(bpts) // per_body_cap)
                    bpts = bpts[::step][:per_body_cap]
                pts_view.extend(bpts)
        pts_sheet = [(u * s + dx, v * s + dy) for u, v in pts_view]
        if not pts_sheet:
            empty_air += 1
            if bool(tgt.get("unverified", False)) or (idbuf is None and not is_hidden):
                unverified_finds.append(int(tgt["find"]))
            continue
        if bool(tgt.get("unverified", False)) or (idbuf is None and not is_hidden):
            unverified_finds.append(int(tgt["find"]))
        clean_targets.append({
            "find": int(tgt["find"]),
            "key": str(tgt["key"]),
            "body_ids": set(bids),
            "anchors": pts_sheet,
            "pref_deg": tgt.get("pref_deg"),
            "is_hidden": is_hidden,
            "pref_anchor_sheet": tgt.get("pref_anchor_sheet"),
        })

    if not clean_targets:
        return [], BalloonAudit(
            view_name, len(targets), empty_air, 0, 0, 0, 0, [],
            unverified_balloons=sorted(set(unverified_finds)),
        )

    n_req_slots = max(144, len(clean_targets) * 8) if len(clean_targets) > 16 else 144
    use_extra_ring = len(clean_targets) > 16
    slots = _perimeter_slots(ext, box, bal_r, kos, n_slots=n_req_slots, extra_ring=use_extra_ring)
    if len(slots) < len(clean_targets):
        # Relax keepouts slightly if tightly constrained
        slots = _perimeter_slots(ext, box, bal_r, [], n_slots=n_req_slots, extra_ring=True)

    n_t = len(clean_targets)
    n_s = len(slots)
    min_sep = (2.30 * bal_r) if n_t > 20 else (2.55 * bal_r)
    ecx, ecy = (ext[0] + ext[2]) / 2.0, (ext[1] + ext[3]) / 2.0

    # Precompute best (cost, anchor_xy, foreign_hits) for each (target, slot)
    cost_mat = np.full((n_t, n_s), 1e9, dtype=float)
    best_anch: list[list[tuple[float, float]]] = [[(0.0, 0.0)] * n_s for _ in range(n_t)]
    best_for: list[list[int]] = [[0] * n_s for _ in range(n_t)]

    for ti, tgt in enumerate(clean_targets):
        bids = tgt["body_ids"]
        pref_deg = tgt["pref_deg"]
        is_hidden = tgt["is_hidden"]
        pref_anch = tgt["pref_anchor_sheet"]
        # Subsample anchors to <= 12 well-spaced points for fast scoring (keep closest to pref_anch if given)
        anchs = list(tgt["anchors"])
        if len(anchs) > 12:
            step = max(1, len(anchs) // 10)
            picks = anchs[::step][:10] + [anchs[0], anchs[-1]]
            if pref_anch is not None:
                best_near = min(anchs, key=lambda p: math.hypot(p[0] - pref_anch[0], p[1] - pref_anch[1]))
                picks.append(best_near)
            anchs = list(dict.fromkeys(picks))
        for si, (bx, by) in enumerate(slots):
            s_ang = math.degrees(math.atan2(by - ecy, bx - ecx))
            pref_pen = 0.0
            if pref_deg is not None:
                diff = abs(((s_ang - pref_deg + 180.0) % 360.0) - 180.0)
                pref_pen = 0.8 * diff
            best_c = 1e9
            best_a = anchs[0]
            best_f = 999
            for ax, ay in anchs:
                dist = math.hypot(bx - ax, by - ay)
                fh, rh = _sample_foreign_hits(bx, by, ax, ay, bids, ref_ids, zbuf, s, dx, dy, bal_r)
                # Penalize leaders crossing keepouts (e.g. view title)
                ko_pen = 1800.0 if any(seg_hits_rect(bx, by, ax, ay, ko) for ko in kos) else 0.0
                # Mild penalty for near-horizontal or near-vertical leaders (ASME Y14.5 leader angle)
                ang = abs(math.degrees(math.atan2(by - ay, bx - ax))) % 90.0
                hv_pen = 12.0 if (ang < 8.0 or ang > 82.0) else 0.0
                anch_pen = (2.2 * math.hypot(ax - pref_anch[0], ay - pref_anch[1])) if pref_anch is not None else 0.0
                fh_eff = 0 if is_hidden else fh
                fh_cost = (18.0 * fh) if is_hidden else (2200.0 * fh)
                c = fh_cost + 35.0 * rh + ko_pen + 1.15 * dist + hv_pen + pref_pen + anch_pen
                if c < best_c:
                    best_c = c
                    best_a = (ax, ay)
                    best_f = fh_eff
            cost_mat[ti, si] = best_c
            best_anch[ti][si] = best_a
            best_for[ti][si] = best_f

    # Initial greedy assignment: hardest targets first (fewest zero-foreign-hit slots)
    order = sorted(
        range(n_t),
        key=lambda ti: (sum(1 for si in range(n_s) if best_for[ti][si] == 0), float(cost_mat[ti].min())),
    )
    assigned: list[int] = [-1] * n_t

    def slot_clear(si: int, ignore_ti: int = -1) -> bool:
        bx, by = slots[si]
        for tj, sj in enumerate(assigned):
            if tj == ignore_ti or sj < 0:
                continue
            ox, oy = slots[sj]
            if math.hypot(bx - ox, by - oy) < min_sep:
                return False
        return True

    used_slots: set[int] = set()
    for ti in order:
        cand_si = sorted(range(n_s), key=lambda si: cost_mat[ti, si])
        pick = next(
            (si for si in cand_si if si not in used_slots and slot_clear(si)),
            next((si for si in cand_si if si not in used_slots), cand_si[0]),
        )
        assigned[ti] = pick
        used_slots.add(pick)

    def _pair_penalty(
        bi_pt: tuple[float, float], ai_pt: tuple[float, float],
        bj_pt: tuple[float, float], aj_pt: tuple[float, float],
    ) -> float:
        p = 0.0
        if math.hypot(bi_pt[0] - bj_pt[0], bi_pt[1] - bj_pt[1]) < min_sep:
            p += 60000.0
        if _segments_intersect(bi_pt, ai_pt, bj_pt, aj_pt):
            p += 90000.0
        if _pt_seg_dist(bj_pt, bi_pt, ai_pt) < bal_r + BAL_LEADER_CLEAR_MM:
            p += 18000.0
        if _pt_seg_dist(bi_pt, bj_pt, aj_pt) < bal_r + BAL_LEADER_CLEAR_MM:
            p += 18000.0
        return p

    cur_pts = [(slots[assigned[ti]], best_anch[ti][assigned[ti]]) for ti in range(n_t)]
    cur_e = sum(float(cost_mat[ti, assigned[ti]]) for ti in range(n_t))
    for i in range(n_t):
        bi_pt, ai_pt = cur_pts[i]
        for j in range(i + 1, n_t):
            bj_pt, aj_pt = cur_pts[j]
            cur_e += _pair_penalty(bi_pt, ai_pt, bj_pt, aj_pt)

    # Incremental delta-evaluated 2-opt swap + 1-opt relocation to eliminate ALL crossings,
    # overlaps & foreign-body slices without O(n_t^4) recomputation.
    max_passes = min(30, max(6, n_t + 4))
    for _ in range(max_passes):
        improved = False
        # 2-opt pairwise swaps
        for i in range(n_t):
            for j in range(i + 1, n_t):
                si0, sj0 = assigned[i], assigned[j]
                if si0 == sj0:
                    continue
                obi, oai = cur_pts[i]
                obj, oaj = cur_pts[j]
                nbi, nai = slots[sj0], best_anch[i][sj0]
                nbj, naj = slots[si0], best_anch[j][si0]
                delta = (
                    float(cost_mat[i, sj0] - cost_mat[i, si0])
                    + float(cost_mat[j, si0] - cost_mat[j, sj0])
                    + _pair_penalty(nbi, nai, nbj, naj)
                    - _pair_penalty(obi, oai, obj, oaj)
                )
                for k in range(n_t):
                    if k == i or k == j:
                        continue
                    bk_pt, ak_pt = cur_pts[k]
                    delta += (
                        _pair_penalty(nbi, nai, bk_pt, ak_pt) - _pair_penalty(obi, oai, bk_pt, ak_pt)
                        + _pair_penalty(nbj, naj, bk_pt, ak_pt) - _pair_penalty(obj, oaj, bk_pt, ak_pt)
                    )
                if delta < -1e-6:
                    assigned[i], assigned[j] = sj0, si0
                    cur_pts[i], cur_pts[j] = (nbi, nai), (nbj, naj)
                    cur_e += delta
                    improved = True
        # 1-opt slot moves across ALL perimeter slots
        for i in range(n_t):
            orig = assigned[i]
            obi, oai = cur_pts[i]
            best_si = orig
            best_delta = 0.0
            best_pt = cur_pts[i]
            for si in range(n_s):
                if si == orig or si in assigned or not slot_clear(si, ignore_ti=i):
                    continue
                nbi, nai = slots[si], best_anch[i][si]
                delta = float(cost_mat[i, si] - cost_mat[i, orig])
                for j in range(n_t):
                    if j == i:
                        continue
                    bj_pt, aj_pt = cur_pts[j]
                    delta += _pair_penalty(nbi, nai, bj_pt, aj_pt) - _pair_penalty(obi, oai, bj_pt, aj_pt)
                if delta < best_delta - 1e-6:
                    best_delta = delta
                    best_si = si
                    best_pt = (nbi, nai)
            if best_si != orig:
                assigned[i] = best_si
                cur_pts[i] = best_pt
                cur_e += best_delta
                improved = True
        if not improved:
            break

    # Assemble final result & run exact audit
    out: list[tuple[int, str, tuple[float, float], tuple[float, float]]] = []
    foreign_total = 0
    for ti, tgt in enumerate(clean_targets):
        si = assigned[ti]
        bx, by = slots[si]
        ax, ay = best_anch[ti][si]
        # Double-check visible targets really lie on an own body pixel in idbuf
        if not tgt["is_hidden"] and idbuf is not None and lo is not None and px is not None:
            ux = (ax - dx) / s
            uy = (ay - dy) / s
            ix = int(np.clip(math.floor((ux - lo[0]) / px), 0, W - 1))
            iy = int(np.clip(math.floor((uy - lo[1]) / px), 0, H - 1))
            if int(idbuf[iy, ix]) not in tgt["body_ids"]:
                empty_air += 1
        if best_for[ti][si] > 0:
            foreign_total += 1
        out.append((tgt["find"], tgt["key"], (ax, ay), (bx, by)))

    # Sort deterministically by find number
    out.sort(key=lambda r: r[0])

    overlaps = 0
    crossings = 0
    bal_hits = 0
    for i in range(len(out)):
        _, _, ai_pt, bi_pt = out[i]
        for j in range(i + 1, len(out)):
            _, _, aj_pt, bj_pt = out[j]
            if math.hypot(bi_pt[0] - bj_pt[0], bi_pt[1] - bj_pt[1]) < min_sep - 1e-4:
                overlaps += 1
            if _segments_intersect(bi_pt, ai_pt, bj_pt, aj_pt):
                crossings += 1
            if _pt_seg_dist(bj_pt, bi_pt, ai_pt) < bal_r + BAL_LEADER_CLEAR_MM:
                bal_hits += 1
            if _pt_seg_dist(bi_pt, bj_pt, aj_pt) < bal_r + BAL_LEADER_CLEAR_MM:
                bal_hits += 1

    audit = BalloonAudit(
        view_name=view_name,
        total=len(targets),
        empty_air_anchors=empty_air,
        overlaps=overlaps,
        leader_crossings=crossings,
        balloon_leader_hits=bal_hits,
        foreign_body_crossings=foreign_total,
        finds_placed=[r[0] for r in out],
        unverified_balloons=sorted(set(unverified_finds)),
    )
    return out, audit


def _draw_balloons(
    sh: Sheet,
    placed: list[tuple[int, str, tuple[float, float], tuple[float, float]]],
    bal_r: float,
    *,
    owner: str = "balloon",
    min_font_mm: float = 2.50,
    hidden_finds: set[int] | None = None,
    conceptual_finds: set[int] | None = None,
    balloon_subtitles: dict[int, str] | None = None,
    view_center: tuple[float, float] | None = None,
    geom_rect: Rect | None = None,
    frame: Rect | None = None,
    placed_rects: list[Rect] | None = None,
) -> None:
    fs = max(3.0 if bal_r >= 3.4 else 2.6, min_font_mm)
    hid = set(hidden_finds or ())
    con = set(conceptual_finds or ())
    subs = dict(balloon_subtitles or ())
    prects = placed_rects if placed_rects is not None else []
    segs: list[tuple[float, float, float, float]] = []
    for find, key, (ax, ay), (bx, by) in placed:
        ddx, ddy = ax - bx, ay - by
        dist = math.hypot(ddx, ddy) or 1.0
        sx, sy = bx + ddx / dist * bal_r, by + ddy / dist * bal_r
        is_con = find in con
        is_hid = (find in hid) and not is_con
        if is_con:
            sh.add(Line(sx, sy, ax, ay, layer=HIDDEN, style="phantom", owner=owner, stroke_rgb=PHANTOM_RGB))
            sh.add(Circle(ax, ay, 0.85, layer=DIMS, style="medium", owner=owner, fill=False, stroke_rgb=PHANTOM_RGB))
        else:
            sh.add(Line(
                sx, sy, ax, ay,
                layer=HIDDEN if is_hid else DIMS,
                style="hidden_thin" if is_hid else "thin",
                owner=owner,
                stroke_rgb=(0.18, 0.24, 0.36) if is_hid else None,
            ))
            # Filled ASME Y14.34 surface dot (hollow ring for hidden/internal feature termination)
            sh.add(Circle(ax, ay, 0.85 if is_hid else 0.75, layer=DIMS, style="medium", owner=owner,
                          fill=not is_hid, stroke_rgb=(0.18, 0.24, 0.36) if is_hid else None))
        segs.append((sx, sy, ax, ay))
        tag = {"balloon": find, "characteristic-id": f"find-{find}-{key}"}
        sh.add(Circle(bx, by, bal_r, layer=DIMS, style="medium", owner=owner,
                      stroke_rgb=PHANTOM_RGB if is_con else None, tag=tag))
        sh.add(Text(bx, by, str(find), fs, bold=True, layer=TEXT, owner=owner, kind="balloon", tag=tag))
        prects.append((bx - bal_r - 1.0, by - bal_r - 1.0, bx + bal_r + 1.0, by + bal_r + 1.0))

    if not subs:
        return
    sub_fs = max(2.50, min_font_mm)
    pitch = sub_fs + 0.9
    f_box = frame or (14.0, 14.0, sh.width - 14.0, sh.height - 14.0)
    vcx = view_center[0] if view_center is not None else (f_box[0] + f_box[2]) / 2.0
    vcy = view_center[1] if view_center is not None else (f_box[1] + f_box[3]) / 2.0
    for find, _key, _a, (bx, by) in placed:
        stxt = subs.get(find)
        if not stxt:
            continue
        # Prefer outward side away from rendered CAD geometry; never step inward over shaded solids or leaders!
        right_pref = bx >= vcx
        up_pref = by >= vcy
        v_first, v_second = ("above", "below") if up_pref else ("below", "above")
        side_order = (
            ("right", v_first, v_second, "left") if right_pref
            else ("left", v_first, v_second, "right")
        )
        best_choice = None
        best_pen = 1e9
        for side_idx, side in enumerate(side_order):
            cands_with_lines: list[tuple[float, float, str, list[str]]] = []
            if side == "right":
                avail = min(56.0, f_box[2] - 2.0 - (bx + bal_r + 1.8))
                if avail >= 22.0:
                    lines = wrap_text(stxt, sub_fs, avail)
                    for dy_off in (0.0, 3.5, -3.5, 7.0, -7.0):
                        cands_with_lines.append((bx + bal_r + 1.8, by + dy_off, "start", lines))
            elif side == "left":
                avail = min(56.0, (bx - bal_r - 1.8) - (f_box[0] + 2.0))
                if avail >= 22.0:
                    lines = wrap_text(stxt, sub_fs, avail)
                    for dy_off in (0.0, 3.5, -3.5, 7.0, -7.0):
                        cands_with_lines.append((bx - bal_r - 1.8, by + dy_off, "end", lines))
            elif side in ("above", "below"):
                avail = min(64.0, (f_box[2] - f_box[0]) - 6.0)
                lines = wrap_text(stxt, sub_fs, avail)
                bh_tmp = len(lines) * pitch
                sgn = 1.0 if side == "above" else -1.0
                for extra_dy in (1.8, 5.2, 9.0):
                    cy = by + sgn * (bal_r + bh_tmp / 2.0 + extra_dy)
                    cands_with_lines.append((bx, cy, "middle", lines))
                    cands_with_lines.append((bx + bal_r, cy, "end", lines))
                    cands_with_lines.append((bx - bal_r, cy, "start", lines))
            for cx, cy, anch, lines in cands_with_lines:
                bw = max(text_width(ln, sub_fs) for ln in lines)
                bh = len(lines) * pitch
                if anch == "start":
                    rx0, rx1 = cx, cx + bw
                elif anch == "end":
                    rx0, rx1 = cx - bw, cx
                else:
                    rx0, rx1 = cx - bw / 2.0, cx + bw / 2.0
                # Gently shift horizontally inside frame for above/below placements
                if side in ("above", "below"):
                    if rx0 < f_box[0] + 2.0:
                        shift = (f_box[0] + 2.0) - rx0
                        cx += shift
                        rx0 += shift
                        rx1 += shift
                    elif rx1 > f_box[2] - 2.0:
                        shift = (f_box[2] - 2.0) - rx1
                        cx += shift
                        rx0 += shift
                        rx1 += shift
                ry0, ry1 = cy - bh / 2.0, cy + bh / 2.0
                if rx0 < f_box[0] + 1.5 or rx1 > f_box[2] - 1.5 or ry0 < f_box[1] + 1.5 or ry1 > f_box[3] - 1.5:
                    continue
                cand_r = (rx0 - 0.8, ry0 - 0.6, rx1 + 0.8, ry1 + 0.6)
                rect_hits = sum(1 for r in prects if rects_overlap(cand_r, r))
                seg_hits = sum(1 for s1, s2, s3, s4 in segs if seg_hits_rect(s1, s2, s3, s4, cand_r))
                geom_hit = 1 if (geom_rect is not None and rects_overlap(cand_r, geom_rect)) else 0
                pen = (
                    4000.0 * rect_hits
                    + 3000.0 * seg_hits
                    + 2500.0 * geom_hit
                    + 18.0 * side_idx
                    + 0.8 * math.hypot(cx - bx, cy - by)
                )
                if pen < best_pen:
                    best_pen = pen
                    best_choice = (cx, cy, anch, lines, cand_r, bh)
                if rect_hits == 0 and seg_hits == 0 and geom_hit == 0 and side_idx == 0:
                    break
            if best_pen < 30.0:
                break
        if best_choice is not None:
            cx, cy, anch, lines, cand_r, bh = best_choice
            y_start = cy + (bh - pitch) / 2.0
            for li, ln in enumerate(lines):
                sh.add(Text(cx, y_start - li * pitch, ln, sub_fs, anchor=anch, layer=TEXT,
                            owner=f"{owner}_sub", kind="note"))
            prects.append(cand_r)


# ---------------------------------------------------------------- Dimensions, datums & detail callouts


def _draw_dim_h(
    sh: Sheet,
    x1: float,
    x2: float,
    y1: float,
    y2: float,
    y_dim: float,
    label: str,
    *,
    frame: Rect,
    placed: list[Rect],
    owner: str = "dim",
    min_font_mm: float = 2.50,
    out_segs: list[tuple[float, float, float, float]] | None = None,
) -> None:
    fs = max(2.7, min_font_mm)
    lo, hi = (x1, x2) if x1 <= x2 else (x2, x1)
    y_lo, y_hi = (y1, y2) if x1 <= x2 else (y2, y1)
    y_dim = min(max(y_dim, frame[1] + 4.5), frame[3] - 4.5)
    sgn1 = 1.0 if y_dim >= y_lo else -1.0
    sgn2 = 1.0 if y_dim >= y_hi else -1.0
    sh.add(Line(lo, y_lo + sgn1 * 1.5, lo, y_dim + sgn1 * 2.0, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(hi, y_hi + sgn2 * 1.5, hi, y_dim + sgn2 * 2.0, layer=DIMS, style="thin", owner=owner))
    if out_segs is not None:
        out_segs.append((lo, y_lo + sgn1 * 1.5, lo, y_dim + sgn1 * 2.0))
        out_segs.append((hi, y_hi + sgn2 * 1.5, hi, y_dim + sgn2 * 2.0))
    xm = (lo + hi) / 2.0
    tw = text_width(label, fs)
    if hi - lo >= tw + 9.0:
        sh.add(Line(lo, y_dim, xm - tw / 2.0 - 1.4, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(Line(xm + tw / 2.0 + 1.4, y_dim, hi, y_dim, layer=DIMS, style="thin", owner=owner))
        if out_segs is not None:
            out_segs.append((lo, y_dim, xm - tw / 2.0 - 1.4, y_dim))
            out_segs.append((xm + tw / 2.0 + 1.4, y_dim, hi, y_dim))
        sh.add(arrowhead((lo, y_dim), (-1.0, 0.0), owner))
        sh.add(arrowhead((hi, y_dim), (1.0, 0.0), owner))
        tx, ty = _place_text_clear(xm, y_dim, label, fs, "middle", False, frame, placed,
                                   nudge_dirs=((0, 0), (0, 3.2), (0, -3.2)))
        sh.add(Text(tx, ty, label, fs, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
    else:
        # Narrow horizontal span: external ASME dimension-line tails + clear text outside arrows
        tail = 4.5
        sh.add(Line(lo - tail, y_dim, hi + tail, y_dim, layer=DIMS, style="thin", owner=owner))
        if out_segs is not None:
            out_segs.append((lo - tail, y_dim, hi + tail, y_dim))
        sh.add(arrowhead((lo, y_dim), (1.0, 0.0), owner))
        sh.add(arrowhead((hi, y_dim), (-1.0, 0.0), owner))
        # Register dimension-line band as obstacle so text NEVER lands back onto the dim line
        placed.append((lo - tail - 0.8, y_dim - 1.9, hi + tail + 0.8, y_dim + 1.9))
        sgn = 1.0 if y_dim >= (y_lo + y_hi) / 2.0 else -1.0
        # Prefer right outside arrow (standard ASME Y14.5), then left, then clear below/above
        nudge = (
            (hi + tail + 1.4 + tw / 2.0 - xm, 0.0),
            (lo - tail - 1.4 - tw / 2.0 - xm, 0.0),
            (0.0, sgn * 4.4),
            (0.0, -sgn * 4.4),
            (hi + tail + 1.4 + tw / 2.0 - xm, sgn * 3.8),
        )
        tx, ty = _place_text_clear(xm, y_dim, label, fs, "middle", False, frame, placed, nudge_dirs=nudge)
        sh.add(Text(tx, ty, label, fs, layer=DIMS, anchor="middle", owner=owner, kind="dim"))


def _emit_v_line_with_gaps(
    sh: Sheet,
    x_dim: float,
    lo: float,
    hi: float,
    gaps: Sequence[tuple[float, float]],
    *,
    owner: str,
    out_segs: list[tuple[float, float, float, float]] | None = None,
) -> None:
    """Emit a vertical dimension line from ``lo`` to ``hi`` broken cleanly around ``gaps``."""
    valid = sorted(
        (max(lo, g0), min(hi, g1))
        for g0, g1 in gaps
        if g1 > lo + 0.2 and g0 < hi - 0.2
    )
    if not valid:
        sh.add(Line(x_dim, lo, x_dim, hi, layer=DIMS, style="thin", owner=owner))
        if out_segs is not None:
            out_segs.append((x_dim, lo, x_dim, hi))
        return
    merged: list[tuple[float, float]] = [valid[0]]
    for g0, g1 in valid[1:]:
        p0, p1 = merged[-1]
        if g0 <= p1 + 0.2:
            merged[-1] = (p0, max(p1, g1))
        else:
            merged.append((g0, g1))
    cur = lo
    for g0, g1 in merged:
        if g0 > cur + 0.2:
            sh.add(Line(x_dim, cur, x_dim, g0, layer=DIMS, style="thin", owner=owner))
            if out_segs is not None:
                out_segs.append((x_dim, cur, x_dim, g0))
        cur = max(cur, g1)
    if hi > cur + 0.2:
        sh.add(Line(x_dim, cur, x_dim, hi, layer=DIMS, style="thin", owner=owner))
        if out_segs is not None:
            out_segs.append((x_dim, cur, x_dim, hi))


def _draw_dim_v(
    sh: Sheet,
    y1: float,
    y2: float,
    x1: float,
    x2: float,
    x_dim: float,
    label: str,
    *,
    frame: Rect,
    placed: list[Rect],
    owner: str = "dim",
    min_font_mm: float = 2.50,
    text_offset_mm: tuple[float, float] | None = None,
    view_box: Rect | None = None,
    other_v_xdims: Sequence[float] = (),
    avoid_text_rects: Sequence[Rect] = (),
    out_segs: list[tuple[float, float, float, float]] | None = None,
) -> None:
    fs = max(2.7, min_font_mm)
    lo, hi = (y1, y2) if y1 <= y2 else (y2, y1)
    x_lo, x_hi = (x1, x2) if y1 <= y2 else (x2, x1)
    x_dim = min(max(x_dim, frame[0] + 6.0), frame[2] - 6.0)
    sgn1 = 1.0 if x_dim >= x_lo else -1.0
    sgn2 = 1.0 if x_dim >= x_hi else -1.0
    sh.add(Line(x_lo + sgn1 * 1.5, lo, x_dim + sgn1 * 2.0, lo, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(x_hi + sgn2 * 1.5, hi, x_dim + sgn2 * 2.0, hi, layer=DIMS, style="thin", owner=owner))
    if out_segs is not None:
        out_segs.append((x_lo + sgn1 * 1.5, lo, x_dim + sgn1 * 2.0, lo))
        out_segs.append((x_hi + sgn2 * 1.5, hi, x_dim + sgn2 * 2.0, hi))
    span = hi - lo
    ym = (lo + hi) / 2.0
    # Collect vertical knockout gaps for any pre-existing label rects (e.g. WL 0) straddling x_dim
    base_gaps: list[tuple[float, float]] = []
    for tr in avoid_text_rects:
        if tr[0] - 0.8 <= x_dim <= tr[2] + 0.8 and tr[3] > lo + 1.8 and tr[1] < hi - 1.8:
            base_gaps.append((max(lo + 1.8, tr[1] - 0.6), min(hi - 1.8, tr[3] + 0.6)))
    if text_offset_mm is not None:
        _emit_v_line_with_gaps(sh, x_dim, lo, hi, base_gaps, owner=owner, out_segs=out_segs)
        if span >= 10.0:
            sh.add(arrowhead((x_dim, lo), (0.0, -1.0), owner))
            sh.add(arrowhead((x_dim, hi), (0.0, 1.0), owner))
        else:
            sh.add(arrowhead((x_dim, lo), (0.0, 1.0), owner))
            sh.add(arrowhead((x_dim, hi), (0.0, -1.0), owner))
        odx, ody = text_offset_mm
        anch = "end" if odx < 0 else "start"
        tx, ty = _place_text_clear(
            x_dim + odx, ym + ody, label, fs, anch, False, frame, placed,
            nudge_dirs=((0, 0), (0, 4.0), (0, -4.0), (-6.0, 0), (6.0, 0), (0, 8.0), (0, -8.0)),
        )
        shelf = -4.0 if anch == "end" else 4.0
        kx = tx + 1.0 if anch == "end" else tx - 1.0
        ex = kx - shelf
        sh.add(Line(x_dim, ym, ex, ty, layer=DIMS, style="thin", owner=owner))
        sh.add(Line(ex, ty, kx, ty, layer=DIMS, style="thin", owner=owner))
        sh.add(Text(tx, ty, label, fs, layer=DIMS, anchor=anch, owner=owner, kind="dim"))
        return
    if span >= 14.0:
        tw = text_width(label, fs)
        # Try clean vertical positions along the dimension line so adjacent dims & centrelines never clash
        cand_offsets = [(0.0, (f - 0.5) * span) for f in (0.50, 0.66, 0.34, 0.78, 0.22)
                        if lo + 5.0 <= lo + f * span <= hi - 5.0]
        if not cand_offsets:
            cand_offsets = [(0.0, 0.0)]
        # If centered text on a right-side dim would bleed leftward into view_box, left-align clear right of x_dim
        # whenever no outer vertical dimension line blocks that space.
        use_right_start = (
            view_box is not None
            and x_dim > view_box[2]
            and (x_dim - tw / 2.0) < view_box[2] + 1.2
            and (x_dim + 1.8 + tw) <= frame[2] - 2.0
            and not any(x_dim + 0.5 < ox_v < x_dim + 1.8 + tw + 1.5 for ox_v in other_v_xdims)
        )
        if use_right_start:
            tx, ty = _place_text_clear(x_dim + 1.8, ym, label, fs, "start", False, frame, placed,
                                       nudge_dirs=cand_offsets + [(2.5, 0.0)])
            anch_v = "start"
            tx0, tx1 = tx, tx + tw
        else:
            tx, ty = _place_text_clear(x_dim, ym, label, fs, "middle", False, frame, placed,
                                       nudge_dirs=cand_offsets + [(5.0, 0.0), (-5.0, 0.0)])
            anch_v = "middle"
            tx0, tx1 = tx - tw / 2.0, tx + tw / 2.0
        gap_h = fs * 0.85 + 1.0
        text_straddles_line = (tx0 - 1.2 <= x_dim <= tx1 + 1.2)
        gaps = list(base_gaps)
        if (abs(tx - x_dim) < 1.5 or text_straddles_line) and lo + gap_h + 2.0 < ty < hi - gap_h - 2.0:
            gaps.append((ty - gap_h, ty + gap_h))
        _emit_v_line_with_gaps(sh, x_dim, lo, hi, gaps, owner=owner, out_segs=out_segs)
        sh.add(arrowhead((x_dim, lo), (0.0, -1.0), owner))
        sh.add(arrowhead((x_dim, hi), (0.0, 1.0), owner))
        sh.add(Text(tx, ty, label, fs, layer=DIMS, anchor=anch_v, owner=owner, kind="dim"))
    else:
        # Narrow vertical span: draw external ticks & place text cleanly clear of arrowheads (>= 6.8 mm above hi)
        tail = 4.5
        _emit_v_line_with_gaps(sh, x_dim, lo - tail, hi + tail, base_gaps, owner=owner, out_segs=out_segs)
        sh.add(arrowhead((x_dim, lo), (0.0, 1.0), owner))
        sh.add(arrowhead((x_dim, hi), (0.0, -1.0), owner))
        placed.append((x_dim - 2.2, lo - tail - 0.8, x_dim + 2.2, hi + tail + 0.8))
        tw = text_width(label, fs)
        nudge = (
            (0.0, 0.0),
            (0.0, 3.2),
            (0.0, -(hi - lo + 2.0 * tail + 4.4)),
            (-tw / 2.0 - 4.0, -(hi + 6.8 - ym)),
            (tw / 2.0 + 4.0, -(hi + 6.8 - ym)),
        )
        tx, ty = _place_text_clear(x_dim, hi + 6.8, label, fs, "middle", False, frame, placed, nudge_dirs=nudge)
        sh.add(Text(tx, ty, label, fs, layer=DIMS, anchor="middle", owner=owner, kind="dim"))


def _draw_callout(
    sh: Sheet,
    ax: float,
    ay: float,
    tx_raw: float,
    ty_raw: float,
    label: str,
    *,
    frame: Rect,
    placed: list[Rect],
    owner: str = "callout",
    min_font_mm: float = 2.50,
    arrow: bool = True,
    avoid_segs: Sequence[tuple[float, float, float, float]] = (),
) -> None:
    fs = max(2.55, min_font_mm)
    anchor = "start" if tx_raw >= ax else "end"
    base_nudges = (
        (0, 0), (0, 3.8), (0, -3.8), (4.5, 0), (-4.5, 0),
        (0, 7.2), (0, -7.2), (8.0, 3.8), (-8.0, 3.8),
    )
    if avoid_segs:
        nudge_dirs = base_nudges + (
            (0, 11.5), (0, -11.5), (0, 16.0), (0, -16.0),
            (14.0, 0), (-14.0, 0), (14.0, 8.0), (-14.0, 8.0),
            (14.0, -8.0), (-14.0, -8.0),
        )
    else:
        nudge_dirs = base_nudges
    tx, ty = _place_text_clear(
        tx_raw, ty_raw, label, fs, anchor, False, frame, placed,
        nudge_dirs=nudge_dirs, avoid_segs=avoid_segs,
    )
    shelf = 4.5 if anchor == "start" else -4.5
    kx = tx - 1.0 if anchor == "start" else tx + 1.0
    ex = kx - shelf
    sh.add(Line(ax, ay, ex, ty, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(ex, ty, kx, ty, layer=DIMS, style="thin", owner=owner))
    if arrow:
        ddx, ddy = ax - ex, ay - ty
        sh.add(arrowhead((ax, ay), (ddx, ddy), owner, length=2.6, width=0.9))
    else:
        sh.add(Circle(ax, ay, 0.6, layer=DIMS, style="medium", owner=owner, fill=True))
    sh.add(Text(tx, ty, label, fs, layer=TEXT, anchor=anchor, owner=owner, kind="note"))


def draw_detail_callout(
    sh: Sheet,
    cx: float,
    cy: float,
    r_mm: float,
    letter: str,
    *,
    angle_deg: float = 45.0,
    sheet_ref: str = "",
    frame: Rect,
    placed: list[Rect],
    owner: str = "detail_callout",
    min_font_mm: float = 2.50,
) -> None:
    """ASME Y14.3 detail callout: phantom circle enclosing the enlarged zone on the parent view,
    with an angled leader to a bold letter and optional sheet cross-reference."""
    r = max(r_mm, 6.0)
    sh.add(Circle(cx, cy, r, layer=DIMS, style="phantom", owner=owner, stroke_rgb=DETAIL_RING_RGB))
    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), math.sin(rad)
    sx, sy = cx + ux * r, cy + uy * r
    lead_len = max(9.0, 0.45 * r)
    ex, ey = sx + ux * lead_len, sy + uy * lead_len
    anchor = "start" if ux >= 0 else "end"
    shelf = 4.0 if anchor == "start" else -4.0
    lbl = f"DETAIL {letter}" + (f" ({sheet_ref})" if sheet_ref else "")
    fs = max(2.8, min_font_mm)
    tx, ty = _place_text_clear(
        ex + shelf + (1.2 if anchor == "start" else -1.2), ey, lbl, fs, anchor, True,
        frame, placed,
        nudge_dirs=((0, 0), (0, 4.8), (0, -4.8), (0, 8.8), (0, -8.8),
                    (6.0, 4.8), (-6.0, 4.8), (6.0, -4.8), (-6.0, -4.8)),
    )
    kx = tx - 1.0 if anchor == "start" else tx + 1.0
    sh.add(Line(sx, sy, kx - shelf, ty, layer=DIMS, style="medium", owner=owner, stroke_rgb=DETAIL_RING_RGB))
    sh.add(Line(kx - shelf, ty, kx, ty, layer=DIMS, style="medium", owner=owner, stroke_rgb=DETAIL_RING_RGB))
    sh.add(arrowhead((sx, sy), (-ux, -uy), owner, length=2.6, width=0.9))
    sh.add(Text(tx, ty, lbl, fs, bold=True, layer=TEXT, anchor=anchor, owner=owner, kind="label"))


# ---------------------------------------------------------------- Parts List & Notes (paginated, wrapped)


def draw_notes_block_wrapped(
    sh: Sheet,
    x0: float,
    y_bot: float,
    max_w: float,
    notes: Sequence[str],
    *,
    heading: str = "NOTES (GENERAL FIRST, SPECIFIC NEXT):",
    min_font_mm: float = 2.50,
    owner: str = "notes",
) -> Rect:
    """Multi-line wrapped numbered notes block enforcing >= ``min_font_mm`` with zero truncation."""
    fs = max(2.50, min_font_mm)
    pitch = fs + 1.2
    rendered_lines: list[tuple[str, bool]] = [(heading, True)]
    for i, note in enumerate(notes, start=1):
        prefix = f"{i}. "
        pw = text_width(prefix, fs)
        wrapped = wrap_text(note, fs, max_w - pw - 2.0)
        for li, wl in enumerate(wrapped):
            rendered_lines.append((f"{prefix}{wl}" if li == 0 else f"   {wl}", False))
    total_h = len(rendered_lines) * pitch + 2.0
    y_top = y_bot + total_h
    y_cur = y_top - pitch * 0.6
    for txt, is_bold in rendered_lines:
        sh.add(Text(x0, y_cur, txt, fs, bold=is_bold, layer=TEXT, anchor="start", owner=owner, kind="note"))
        y_cur -= pitch
    return (x0, y_bot, x0 + max_w, y_top)


def _parts_list_columns(total_w: float, mass_header: str = "MASS (kg)") -> list[tuple[str, float, str]]:
    """Standard 7-column ASME Y14.34 Parts List widths summing exactly to ``total_w``."""
    w_find = 15.0
    w_qty = 19.0
    w_unit = 15.0
    w_pn = 38.0
    w_mass = 34.0
    rem = max(total_w - (w_find + w_qty + w_unit + w_pn + w_mass), 120.0)
    w_desc = round(rem * 0.55, 2)
    w_spec = round(rem - w_desc, 2)
    return [
        ("FIND", w_find, "middle"),
        ("QTY", w_qty, "middle"),
        ("UNIT", w_unit, "middle"),
        ("PART NUMBER", w_pn, "start"),
        ("DESCRIPTION", w_desc, "start"),
        (mass_header, w_mass, "middle"),
        ("MATERIAL / SPEC / BOM STATUS", w_spec, "start"),
    ]


def _measure_pl_row(
    r: PartsListRow,
    cols: list[tuple[str, float, str]],
    fs: float,
) -> tuple[list[list[str]], float]:
    qty_s = f"{r.qty:g}" if isinstance(r.qty, (int, float)) else str(r.qty)
    raw = [str(r.find), qty_s, r.unit, r.part_number, r.description, r.mass_text, r.material_spec]
    wrapped = [wrap_text(v, fs, cw - 2.6, bold=(ci in (0, 3))) for ci, ((_, cw, _), v) in enumerate(zip(cols, raw))]
    max_lines = max(len(ls) for ls in wrapped)
    pitch = fs + 1.0
    row_h = max(7.2, max_lines * pitch + 2.8)
    return wrapped, row_h


def _draw_pl_table(
    sh: Sheet,
    x0: float,
    y_top: float,
    total_w: float,
    row_items: list[tuple[PartsListRow, list[list[str]], float]],
    cols: list[tuple[str, float, str]],
    *,
    title: str,
    summary_lines: Sequence[str] = (),
    min_font_mm: float = 2.50,
    owner: str = "partslist",
) -> Rect:
    fs = max(2.50, min_font_mm)
    pitch = fs + 1.0
    title_h = 7.5
    head_h = 7.5
    sum_wrapped: list[str] = []
    for sl in summary_lines:
        sum_wrapped.extend(wrap_text(sl, fs, total_w - 4.0, bold=True))
    sum_h = (len(sum_wrapped) * pitch + 3.2) if sum_wrapped else 0.0
    rows_h = sum(rh for _, _, rh in row_items)
    total_h = title_h + head_h + rows_h + sum_h
    y_bot = y_top - total_h
    x1 = x0 + total_w

    # Header band tint
    y_hdr_top = y_top - title_h
    y_hdr_bot = y_hdr_top - head_h
    sh.add(Poly([(x0, y_hdr_bot), (x1, y_hdr_bot), (x1, y_top), (x0, y_top)],
                layer=BORDER, style="thin", fill_rgb=(0.92, 0.94, 0.97), stroke=False, owner=owner))
    sh.add(Text((x0 + x1) / 2.0, y_top - title_h / 2.0, title, max(2.9, fs), bold=True,
                layer=TEXT, owner=owner, kind="title"))
    sh.add(Line(x0, y_hdr_top, x1, y_hdr_top, layer=BORDER, style="thin", owner=owner))
    sh.add(Line(x0, y_hdr_bot, x1, y_hdr_bot, layer=BORDER, style="medium", owner=owner))

    cx = x0
    for ci, (cname, cw, _) in enumerate(cols):
        sh.add(Text(cx + cw / 2.0, y_hdr_bot + head_h / 2.0, cname, fs, bold=True,
                    layer=TEXT, owner=owner, kind="title"))
        cx += cw

    # Data rows (top-down: Find 1 at top, matching standard multi-sheet ASME Y14.34 tables)
    y_cur = y_hdr_bot
    for row, wrapped, rh in row_items:
        y_next = y_cur - rh
        if row.row_tint is not None:
            sh.add(Poly([(x0, y_next), (x1, y_next), (x1, y_cur), (x0, y_cur)],
                        layer=BORDER, style="thin", fill_rgb=row.row_tint, stroke=False, owner=owner))
        sh.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="thin", owner=owner))
        cx = x0
        yc = (y_cur + y_next) / 2.0
        for ci, ((_, cw, anch), lines) in enumerate(zip(cols, wrapped)):
            block_h = len(lines) * pitch
            y_start = yc + (block_h - pitch) / 2.0
            tx = cx + cw / 2.0 if anch == "middle" else cx + 1.4
            is_bold = ci in (0, 3)
            for li, ln in enumerate(lines):
                sh.add(Text(tx, y_start - li * pitch, ln, fs, anchor=anch, bold=is_bold,
                            layer=TEXT, owner=owner, kind="label"))
            cx += cw
        y_cur = y_next

    # Vertical column separators (stopping above the summary footer row)
    cx = x0
    for _, cw, _ in cols[:-1]:
        cx += cw
        sh.add(Line(cx, y_cur, cx, y_hdr_top, layer=BORDER, style="thin", owner=owner))

    # Optional summary / mass reconciliation footer row
    if sum_wrapped:
        sh.add(Poly([(x0, y_bot), (x1, y_bot), (x1, y_cur), (x0, y_cur)],
                    layer=BORDER, style="thin", fill_rgb=(0.95, 0.96, 0.98), stroke=False, owner=owner))
        sh.add(Line(x0, y_cur, x1, y_cur, layer=BORDER, style="medium", owner=owner))
        yc = (y_cur + y_bot) / 2.0
        block_h = len(sum_wrapped) * pitch
        y_start = yc + (block_h - pitch) / 2.0
        for li, ln in enumerate(sum_wrapped):
            sh.add(Text(x0 + 2.0, y_start - li * pitch, ln, fs, anchor="start", bold=True,
                        layer=TEXT, owner=owner, kind="label"))

    sh.add(Poly([(x0, y_bot), (x1, y_bot), (x1, y_top), (x0, y_top)],
                layer=BORDER, style="medium", closed=True, owner=owner))
    return (x0, y_bot, x1, y_top)


def _draw_principal_data_table(
    sh: Sheet,
    x0: float,
    y_bot: float,
    width: float,
    rows: Sequence[tuple[str, str]],
    *,
    title: str = "PRINCIPAL INSTALLATION & KINEMATICS DATA",
    min_font_mm: float = 2.50,
    owner: str = "principal_data",
) -> Rect:
    """Compact two-column summary table placed in free space on Sheet 1."""
    if not rows:
        return (x0, y_bot, x0, y_bot)
    fs = max(2.50, min_font_mm)
    pitch = fs + 0.9
    title_h = 6.8
    w_k = round(width * 0.44, 2)
    w_v = width - w_k
    measured: list[tuple[list[str], list[str], float]] = []
    for k, v in rows:
        kl = wrap_text(k, fs, w_k - 2.6, bold=True)
        vl = wrap_text(v, fs, w_v - 2.6, bold=False)
        rh = max(6.4, max(len(kl), len(vl)) * pitch + 2.2)
        measured.append((kl, vl, rh))
    total_h = title_h + sum(rh for _, _, rh in measured)
    y_top = y_bot + total_h
    x1 = x0 + width

    sh.add(Poly([(x0, y_top - title_h), (x1, y_top - title_h), (x1, y_top), (x0, y_top)],
                layer=BORDER, style="thin", fill_rgb=(0.92, 0.94, 0.97), stroke=False, owner=owner))
    sh.add(Text((x0 + x1) / 2.0, y_top - title_h / 2.0, title, max(2.6, fs), bold=True,
                layer=TEXT, owner=owner, kind="title"))
    sh.add(Line(x0, y_top - title_h, x1, y_top - title_h, layer=BORDER, style="medium", owner=owner))
    y_cur = y_top - title_h
    for kl, vl, rh in measured:
        y_next = y_cur - rh
        sh.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="thin", owner=owner))
        yc = (y_cur + y_next) / 2.0
        for col_x, lines, bold in ((x0 + 1.4, kl, True), (x0 + w_k + 1.4, vl, False)):
            bh = len(lines) * pitch
            ys = yc + (bh - pitch) / 2.0
            for li, ln in enumerate(lines):
                sh.add(Text(col_x, ys - li * pitch, ln, fs, anchor="start", bold=bold,
                            layer=TEXT, owner=owner, kind="label"))
        y_cur = y_next
    sh.add(Line(x0 + w_k, y_bot, x0 + w_k, y_top - title_h, layer=BORDER, style="thin", owner=owner))
    sh.add(Poly([(x0, y_bot), (x1, y_bot), (x1, y_top), (x0, y_top)],
                layer=BORDER, style="medium", closed=True, owner=owner))
    return (x0, y_bot, x1, y_top)


# ---------------------------------------------------------------- Main multi-sheet renderer


def _project_ortho_bodies(
    bodies: Sequence[ComponentBody],
    view_name: Literal["front", "top", "right", "left"],
    *,
    max_faces_per_body: int | None = None,
    resolution: int = 1200,
) -> ga_mod.OrthoProjection:
    rb = [
        R.Body(
            b.mesh,
            R.Style(
                rgb=b.rgb,
                edge=b.edge_rgb,
                edge_w=b.edge_w,
                shade=False,
                feature_deg=b.feature_deg,
                two_sided=b.two_sided,
            ),
            key=b.key,
        )
        for b in bodies
    ]
    return ga_mod.project_ortho_view(rb, view_name, max_faces_per_body=max_faces_per_body, resolution=resolution)


def _draw_angle_dims_group(
    sh: Sheet,
    proj: ga_mod.OrthoProjection,
    ox: float,
    oy: float,
    scale: float,
    angle_dims: Sequence[ViewAngleDim],
    *,
    frame: Rect,
    placed: list[Rect],
    owner: str,
    min_font_mm: float = 2.50,
    extra_avoid_segs: Sequence[tuple[float, float, float, float]] = (),
) -> None:
    """Two-pass angular dimension renderer: draws all rays & arcs first, then places every
    label clear of ALL rays, arcs, and existing boxes so nested angles never strike text."""
    segs: list[tuple[float, float, float, float]] = list(extra_avoid_segs)
    pending_labels: list[tuple[float, float, str, str, float]] = []
    fs = max(2.55, min_font_mm)
    for adim in angle_dims:
        uv, vv = proj.project_pt(adim.vertex_mm)
        u1, v1 = proj.project_pt(adim.ray1_mm)
        u2, v2 = proj.project_pt(adim.ray2_mm)
        vx, vy = ox + uv * scale, oy + vv * scale
        p1x, p1y = ox + u1 * scale, oy + v1 * scale
        p2x, p2y = ox + u2 * scale, oy + v2 * scale
        a1 = math.atan2(p1y - vy, p1x - vx)
        a2 = math.atan2(p2y - vy, p2x - vx)
        da = ((a2 - a1 + math.pi) % (2.0 * math.pi)) - math.pi
        if abs(da) < 1e-4:
            continue
        if adim.draw_ray1:
            sh.add(Line(vx, vy, p1x, p1y, layer=DIMS, style="thin", owner=owner))
            segs.append((vx, vy, p1x, p1y))
        if adim.draw_ray2:
            sh.add(Line(vx, vy, p2x, p2y, layer=HIDDEN, style="phantom", stroke_rgb=PHANTOM_RGB, owner=owner))
            sh.add(Circle(p2x, p2y, 0.7, layer=DIMS, style="medium", fill=True, owner=owner))
            segs.append((vx, vy, p2x, p2y))
        r = max(8.0, adim.arc_radius_mm)
        n_seg = 24
        ang_seq = [a1 + da * (k / n_seg) for k in range(n_seg + 1)]
        arc_pts = [(vx + r * math.cos(a), vy + r * math.sin(a)) for a in ang_seq]
        for q0, q1 in zip(arc_pts[:-1], arc_pts[1:]):
            sh.add(Line(q0[0], q0[1], q1[0], q1[1], layer=DIMS, style="thin", owner=owner))
            segs.append((q0[0], q0[1], q1[0], q1[1]))
        # Arrowheads at arc endpoints pointing along tangent toward ends
        sgn = 1.0 if da > 0 else -1.0
        t1 = (-math.sin(a1) * (-sgn), math.cos(a1) * (-sgn))
        t2 = (-math.sin(a1 + da) * sgn, math.cos(a1 + da) * sgn)
        sh.add(arrowhead(arc_pts[0], t1, owner, length=2.4, width=0.85))
        sh.add(arrowhead(arc_pts[-1], t2, owner, length=2.4, width=0.85))
        am = a1 + 0.5 * da
        odx, ody = adim.label_offset_mm
        lbl = adim.label or f"{abs(math.degrees(da)):.2f} DEG"
        anch = "start" if math.cos(am) >= 0 else "end"
        lx = vx + (r + 3.5) * math.cos(am) + odx
        ly = vy + (r + 3.5) * math.sin(am) + ody
        pending_labels.append((lx, ly, lbl, anch, am))

    for lx, ly, lbl, anch, am in pending_labels:
        ca, sa = math.cos(am), math.sin(am)
        nudges = (
            (0.0, 0.0),
            (0.0, 3.8), (0.0, -3.8),
            (5.0 * ca, 5.0 * sa), (10.0 * ca, 10.0 * sa),
            (15.0 * ca, 15.0 * sa), (20.0 * ca, 20.0 * sa),
            (12.0 * ca, -4.5), (12.0 * ca, 5.5),
            (18.0 * ca, -5.5), (18.0 * ca, 7.5),
            (0.0, 7.5), (0.0, -7.5), (0.0, 11.5), (0.0, -11.5),
        )
        tx, ty = _place_text_clear(
            lx, ly, lbl, fs, anch, False, frame, placed,
            nudge_dirs=nudges, avoid_segs=segs,
        )
        sh.add(Text(tx, ty, lbl, fs, layer=DIMS, anchor=anch, owner=owner, kind="dim"))


def _draw_marker(
    sh: Sheet,
    proj: ga_mod.OrthoProjection,
    ox: float,
    oy: float,
    scale: float,
    marker: ViewMarker,
    *,
    frame: Rect,
    placed: list[Rect],
    owner: str,
    min_font_mm: float = 2.50,
) -> None:
    """Draw a CG quartered circle or NP diamond target with a clear leader callout."""
    u, v = proj.project_pt(marker.point_mm)
    sx, sy = ox + u * scale, oy + v * scale
    if marker.symbol == "cg":
        ga_mod._draw_cg_symbol(sh, sx, sy, r=2.6, owner=owner)
    else:
        ga_mod._draw_target_symbol(sh, sx, sy, r=2.2, owner=owner)
    if marker.label:
        _draw_callout(
            sh, sx, sy, sx + marker.label_dx_mm, sy + marker.label_dy_mm, marker.label,
            frame=frame, placed=placed, owner=owner, min_font_mm=min_font_mm, arrow=False,
        )


def _draw_ortho_edges(
    sh: Sheet,
    proj: ga_mod.OrthoProjection,
    ox: float,
    oy: float,
    scale: float,
    *,
    layer: str = VISIBLE,
    style: str = "thin",
    stroke_rgb: tuple[float, float, float] | None = None,
    owner: str = "ortho",
) -> None:
    for p0, p1 in proj.edges:
        sh.add(Line(
            ox + p0[0] * scale, oy + p0[1] * scale,
            ox + p1[0] * scale, oy + p1[1] * scale,
            layer=layer, style=style, owner=owner, stroke_rgb=stroke_rgb,
        ))


def _draw_ortho_datums_and_dims(
    sh: Sheet,
    proj: ga_mod.OrthoProjection,
    ox: float,
    oy: float,
    scale: float,
    view_box: Rect,
    datums: Sequence[ViewDatum],
    dims: Sequence[ViewDim],
    *,
    frame: Rect,
    placed: list[Rect],
    owner: str,
    min_font_mm: float = 2.50,
    angle_dims: Sequence[ViewAngleDim] = (),
    markers: Sequence[ViewMarker] = (),
) -> None:
    vx0, vy0, vx1, vy1 = view_box
    fs_dat = max(2.50, min_font_mm)
    datum_text_rects: list[Rect] = []
    view_segs: list[tuple[float, float, float, float]] = []
    for dat in datums:
        odx, ody = dat.label_offset_mm
        if dat.axis == "u":
            xs = ox + dat.coord_mm * scale
            y_lo = max(frame[1] + 5.5, vy0 - dat.extend_mm)
            y_hi = min(frame[3] - 5.5, vy1 + dat.extend_mm)
            sh.add(Line(xs, y_lo, xs, y_hi, layer=CENTER, style="center", owner=owner))
            view_segs.append((xs, y_lo, xs, y_hi))
            ly = (y_hi + 2.6 if dat.label_side == "end" else y_lo - 2.8) + ody
            anch_u = "start" if odx > 1.0 else ("end" if odx < -1.0 else "middle")
            tx, ty = _place_text_clear(xs + odx, ly, dat.label, fs_dat, anch_u, False, frame, placed)
            sh.add(Text(tx, ty, dat.label, fs_dat, layer=TEXT, anchor=anch_u, owner=owner, kind="label"))
            datum_text_rects.append(placed[-1])
            # Register datum centreline band so subsequent callouts & detail labels never cross it
            placed.append((xs - 1.5, y_lo, xs + 1.5, y_hi))
        else:
            ys = oy + dat.coord_mm * scale
            x_lo = max(frame[0] + 4.0, vx0 - dat.extend_mm)
            x_hi = min(frame[2] - 4.0, vx1 + dat.extend_mm)
            sh.add(Line(x_lo, ys, x_hi, ys, layer=CENTER, style="center", owner=owner))
            view_segs.append((x_lo, ys, x_hi, ys))
            if dat.label_side == "end":
                tx, ty = _place_text_clear(x_hi + 1.8 + odx, ys + ody, dat.label, fs_dat, "start", False, frame, placed)
                anch = "start"
            elif dat.label_side == "mid_above":
                tx, ty = _place_text_clear((x_lo + x_hi) / 2.0 + odx, ys + 2.6 + ody, dat.label, fs_dat, "middle", False, frame, placed)
                anch = "middle"
            else:
                w_lbl = text_width(dat.label, fs_dat)
                if (x_lo - 1.8 + odx - w_lbl) < frame[0] + 2.0:
                    # Label would clamp rightward back onto its own dashed centreline; sit cleanly above left end
                    anch = "start"
                    tx, ty = _place_text_clear(
                        frame[0] + 2.0 + max(0.0, odx),
                        ys + fs_dat * 0.85 + 1.4 + ody,
                        dat.label, fs_dat, anch, False, frame, placed,
                        avoid_segs=[(x_lo, ys, x_hi, ys)],
                    )
                else:
                    tx, ty = _place_text_clear(x_lo - 1.8 + odx, ys + ody, dat.label, fs_dat, "end", False, frame, placed)
                    anch = "end"
            sh.add(Text(tx, ty, dat.label, fs_dat, layer=TEXT, anchor=anch, owner=owner, kind="label"))
            datum_text_rects.append(placed[-1])
            # Register datum centreline band so subsequent callouts & detail labels never cross it
            placed.append((x_lo, ys - 1.6, x_hi, ys + 1.6))

    # Precompute all vertical dimension line X coordinates keyed by dim identity
    v_xdim_by_id: dict[int, float] = {}
    all_v_xdims: list[float] = []
    for dm in dims:
        if dm.kind == "v" and dm.p2_mm is not None:
            u1, _ = proj.project_pt(dm.p1_mm)
            u2, _ = proj.project_pt(dm.p2_mm)
            sx1, sx2 = ox + u1 * scale, ox + u2 * scale
            if dm.relative_to_feature:
                xd = (max(sx1, sx2) + dm.offset_mm) if dm.offset_mm >= 0 else (min(sx1, sx2) + dm.offset_mm)
            else:
                xd = (vx1 + dm.offset_mm) if dm.offset_mm >= 0 else (vx0 + dm.offset_mm)
            x_clamped = min(max(xd, frame[0] + 6.0), frame[2] - 6.0)
            v_xdim_by_id[id(dm)] = len(all_v_xdims)
            all_v_xdims.append(x_clamped)

    for dm in dims:
        u1, v1 = proj.project_pt(dm.p1_mm)
        sx1, sy1 = ox + u1 * scale, oy + v1 * scale
        if dm.kind == "callout":
            _draw_callout(sh, sx1, sy1, sx1 + dm.callout_dx_mm, sy1 + dm.callout_dy_mm, dm.label,
                          frame=frame, placed=placed, owner=owner, min_font_mm=min_font_mm,
                          avoid_segs=view_segs)
            continue
        if dm.p2_mm is None:
            continue
        u2, v2 = proj.project_pt(dm.p2_mm)
        sx2, sy2 = ox + u2 * scale, oy + v2 * scale
        if dm.kind == "h":
            if dm.relative_to_feature:
                y_dim = (max(sy1, sy2) + dm.offset_mm) if dm.offset_mm >= 0 else (min(sy1, sy2) + dm.offset_mm)
            else:
                y_dim = (vy1 + dm.offset_mm) if dm.offset_mm >= 0 else (vy0 + dm.offset_mm)
            _draw_dim_h(sh, sx1, sx2, sy1, sy2, y_dim, dm.label, frame=frame, placed=placed,
                        owner=owner, min_font_mm=min_font_mm, out_segs=view_segs)
        elif dm.kind == "v":
            v_idx = v_xdim_by_id.get(id(dm))
            if v_idx is None:
                continue
            x_dim = all_v_xdims[v_idx]
            other_x = [xv for k, xv in enumerate(all_v_xdims) if k != v_idx]
            _draw_dim_v(sh, sy1, sy2, sx1, sx2, x_dim, dm.label, frame=frame, placed=placed,
                        owner=owner, min_font_mm=min_font_mm, text_offset_mm=dm.text_offset_mm,
                        view_box=view_box, other_v_xdims=other_x,
                        avoid_text_rects=datum_text_rects, out_segs=view_segs)

    if angle_dims:
        _draw_angle_dims_group(
            sh, proj, ox, oy, scale, angle_dims,
            frame=frame, placed=placed, owner=owner, min_font_mm=min_font_mm,
            extra_avoid_segs=view_segs,
        )

    for mk in markers:
        _draw_marker(sh, proj, ox, oy, scale, mk, frame=frame, placed=placed, owner=owner, min_font_mm=min_font_mm)


def _render_shaded_view_with_balloons(
    sh: Sheet,
    bodies: Sequence[ComponentBody],
    box: Rect,
    *,
    view_name: str,
    title: str,
    balloon_finds: set[int] | None,
    camera: tuple[np.ndarray, np.ndarray, np.ndarray] | None,
    bal_r: float,
    max_faces_per_body: int | None,
    callouts: Sequence[ViewDim],
    frame: Rect,
    placed: list[Rect],
    min_font_mm: float = 2.50,
    preferred_quadrants: dict[int, float] | None = None,
    fixed_scale: float | None = None,
    balloon_subtitles: dict[int, str] | None = None,
    preferred_anchor_pts: dict[int, tuple[float, float, float]] | None = None,
    draw_title: bool = True,
) -> tuple[BalloonAudit, tuple[float, float, float, tuple[np.ndarray, np.ndarray, np.ndarray]]]:
    """Render shaded 3D view inside ``box``, overlay any ``is_hidden_internal`` components in
    ASME dashed HIDDEN lines, place smart collision-free balloons + qualifiers, and return
    ``(BalloonAudit, (scale, dx, dy, camera))``."""
    vis_bodies = [b for b in bodies if not b.is_hidden_internal and not b.is_conceptual]
    hid_bodies = [b for b in bodies if b.is_hidden_internal and not b.is_conceptual]
    con_bodies = [b for b in bodies if b.is_conceptual]

    rbodies = [
        R.Body(
            b.mesh,
            R.Style(
                rgb=b.rgb,
                edge=REF_EDGE_RGB if b.is_reference else b.edge_rgb,
                edge_w=0.16 if b.is_reference else b.edge_w,
                alpha=0.28 if b.is_reference else 1.0,
                shade=True,
                feature_deg=b.feature_deg,
                two_sided=b.two_sided,
            ),
            key=b.key,
        )
        for b in vis_bodies
    ]
    find_to_bis: dict[int, list[int]] = {}
    find_to_key: dict[int, str] = {}
    ref_bis: set[int] = set()
    for bi, b in enumerate(vis_bodies):
        if b.is_reference:
            ref_bis.add(bi)
            continue
        if b.find is not None and (balloon_finds is None or b.find in balloon_finds):
            find_to_bis.setdefault(b.find, []).append(bi)
            find_to_key.setdefault(b.find, b.key)

    hidden_find_bodies: dict[int, list[ComponentBody]] = {}
    for b in hid_bodies:
        if b.find is not None and (balloon_finds is None or b.find in balloon_finds):
            hidden_find_bodies.setdefault(b.find, []).append(b)
            find_to_key.setdefault(b.find, b.key)

    conceptual_find_bodies: dict[int, list[ComponentBody]] = {}
    for b in con_bodies:
        if b.find is not None and (balloon_finds is None or b.find in balloon_finds):
            conceptual_find_bodies.setdefault(b.find, []).append(b)
            find_to_key.setdefault(b.find, b.key)

    cam = camera
    if cam is None:
        all_target_bis = [bi for bis in find_to_bis.values() for bi in bis]
        cam = R.choose_best_camera(rbodies, all_target_bis or list(range(len(rbodies)))) if rbodies else R.make_camera((1.0, -1.0, 0.75))

    zbuf: dict = {}
    items = R.render(rbodies, max_faces_per_body=max_faces_per_body, resolution=1200,
                     camera=cam, zbuffer_out=zbuf) if rbodies else []
    con_projected: list[list[tuple[tuple[float, float], tuple[float, float]]]] = [
        R.project_hidden_edges(cb.mesh, cam) for cb in con_bodies
    ]
    hid_projected: list[list[tuple[tuple[float, float], tuple[float, float]]]] = [
        R.project_hidden_edges(hb.mesh, cam) for hb in hid_bodies
    ]
    if not items and not any(con_projected) and not any(hid_projected):
        return BalloonAudit(view_name, 0, 0, 0, 0, 0, 0, []), (1.0, 0.0, 0.0, cam)
    has_zbuf = bool(zbuf and zbuf.get("idbuf") is not None)
    if not has_zbuf and find_to_bis:
        _LOG.warning("View %s missing zbuffer idbuf; routing %d visible balloons unverified", view_name, len(find_to_bis))

    # Reserve bottom strip inside box for wrapped view title (when draw_title=True)
    title_fs = max(2.9, min_font_mm)
    title_pitch = title_fs + 1.1
    title_lines = wrap_text(title, title_fs, max(40.0, (box[2] - box[0]) - 6.0), bold=True) if (draw_title and title) else []
    title_band_h = (len(title_lines) * title_pitch + 4.5) if title_lines else 2.0
    view_inner = (box[0], box[1] + title_band_h, box[2], box[3])
    has_balloons = bool(find_to_bis or hidden_find_bodies or conceptual_find_bodies)
    if has_balloons and balloon_subtitles and fixed_scale is None:
        margin = max(bal_r * 6.0, 26.0)
    elif has_balloons:
        margin = max(bal_r * 3.4, 13.5)
    else:
        margin = 6.0
    # Compute extent over items (+ conceptual overlays, + hidden overlays when otherwise empty)
    fit_items = list(items)
    if con_projected:
        for edge_list in con_projected:
            for p0, p1 in edge_list:
                fit_items.append(R.Item2D("edge", [p0, p1], PHANTOM_RGB, 0.0))
    if not fit_items and hid_projected:
        for edge_list in hid_projected:
            for p0, p1 in edge_list:
                fit_items.append(R.Item2D("edge", [p0, p1], (0.18, 0.24, 0.36), 0.0))
    s_fit, dx_fit, dy_fit = R.fit(fit_items, view_inner, margin=margin)
    scale_dev = False
    if fixed_scale is not None and fixed_scale <= s_fit:
        x0_i, y0_i, x1_i, y1_i = R.extent(fit_items)
        s = fixed_scale
        bw = view_inner[2] - view_inner[0] - 2 * margin
        bh = view_inner[3] - view_inner[1] - 2 * margin
        dx = view_inner[0] + margin + (bw - (x1_i - x0_i) * s) / 2.0 - x0_i * s
        dy = view_inner[1] + margin + (bh - (y1_i - y0_i) * s) / 2.0 - y0_i * s
    else:
        if fixed_scale is not None and fixed_scale > s_fit:
            scale_dev = True
            _LOG.warning("View %s requested fixed_scale=%g exceeds fit scale=%g; clamping", view_name, fixed_scale, s_fit)
        s, dx, dy = s_fit, dx_fit, dy_fit
    for it in items:
        pts = [(x * s + dx, y * s + dy) for x, y in it.pts]
        if it.kind == "tri":
            sh.add(Poly(pts, layer=VISIBLE, style="thin", fill_rgb=it.rgb, stroke=False,
                        owner=view_name, fill_alpha=it.alpha))
        else:
            st = "thin_ref" if (it.rgb == REF_EDGE_RGB or it.alpha < 0.99) else "thin"
            sh.add(Line(pts[0][0], pts[0][1], pts[1][0], pts[1][1], layer=VISIBLE, style=st,
                        owner=view_name, stroke_rgb=it.rgb if it.rgb != INK else None))

    # Overlay dashed HIDDEN outlines for internal enclosed solids (e.g. internal coil spring)
    for h_edges in hid_projected:
        for p0, p1 in h_edges:
            sh.add(Line(
                p0[0] * s + dx, p0[1] * s + dy,
                p1[0] * s + dx, p1[1] * s + dy,
                layer=HIDDEN, style="hidden_thin",
                owner=f"{view_name}_hidden",
                stroke_rgb=(0.18, 0.24, 0.36),
            ))

    # Overlay ASME phantom outlines for conceptual / no-CAD-STEP reference envelopes
    for c_edges in con_projected:
        for p0, p1 in c_edges:
            sh.add(Line(
                p0[0] * s + dx, p0[1] * s + dy,
                p1[0] * s + dx, p1[1] * s + dy,
                layer=HIDDEN, style="phantom",
                owner=f"{view_name}_conceptual",
                stroke_rgb=PHANTOM_RGB,
            ))

    ex0, ey0, ex1, ey1 = R.extent(fit_items)
    ext_s = (ex0 * s + dx, ey0 * s + dy, ex1 * s + dx, ey1 * s + dy)

    # Place wrapped view title centered below the drawn geometry
    callout_keepouts: list[Rect] = []
    if title_lines:
        tcx = (box[0] + box[2]) / 2.0
        max_tw = max(text_width(ln, title_fs, True) for ln in title_lines)
        y_top_t = box[1] + 2.4 + (len(title_lines) - 1) * title_pitch
        for li, ln in enumerate(title_lines):
            sh.add(Text(tcx, y_top_t - li * title_pitch, ln, title_fs, bold=True, layer=TEXT,
                        owner=view_name, kind="label"))
        title_rect = (
            tcx - max_tw / 2.0 - 2.0,
            box[1] + 0.8,
            tcx + max_tw / 2.0 + 2.0,
            y_top_t + title_fs / 2.0 + 1.5,
        )
        placed.append(title_rect)
        callout_keepouts.append(title_rect)

    # Optional non-balloon leader callouts (e.g., REF airframe interfaces)
    for co in callouts:
        p2 = R.project_pts(np.asarray([co.p1_mm], dtype=float), cam)[0]
        ax, ay = float(p2[0]) * s + dx, float(p2[1]) * s + dy
        n_before = len(placed)
        _draw_callout(sh, ax, ay, ax + co.callout_dx_mm, ay + co.callout_dy_mm, co.label,
                      frame=frame, placed=placed, owner=view_name, min_font_mm=min_font_mm, arrow=False)
        callout_keepouts.extend(placed[n_before:])

    # Route balloons using z-buffer interior pixels (and projected solid interior for hidden parts)
    pquads = preferred_quadrants or {}
    panchs = preferred_anchor_pts or {}
    targets: list[dict] = []
    hidden_finds: set[int] = set()
    conceptual_finds: set[int] = set()
    for f, bis in sorted(find_to_bis.items()):
        pa_sh = None
        if f in panchs:
            p2 = R.project_pts(np.asarray([panchs[f]], dtype=float), cam)[0]
            pa_sh = (float(p2[0]) * s + dx, float(p2[1]) * s + dy)
        tgt_entry: dict = {
            "find": f,
            "key": find_to_key[f],
            "body_ids": bis,
            "pref_deg": pquads.get(f),
            "is_hidden": False,
            "pref_anchor_sheet": pa_sh,
        }
        if not has_zbuf:
            fb_pts: list[tuple[float, float]] = []
            for bi in bis:
                fb_pts.extend(R.hidden_interior_samples(vis_bodies[bi].mesh, cam))
            tgt_entry["explicit_anchors_view"] = fb_pts
            tgt_entry["unverified"] = True
        targets.append(tgt_entry)
    for f, hbs in sorted(hidden_find_bodies.items()):
        if f in find_to_bis:
            continue  # visible instance already ballooned
        hpts: list[tuple[float, float]] = []
        for hb in hbs:
            hpts.extend(R.hidden_interior_samples(hb.mesh, cam))
        pa_sh = None
        if f in panchs:
            p2 = R.project_pts(np.asarray([panchs[f]], dtype=float), cam)[0]
            pa_sh = (float(p2[0]) * s + dx, float(p2[1]) * s + dy)
        hidden_finds.add(f)
        targets.append({
            "find": f,
            "key": find_to_key[f],
            "body_ids": [],
            "explicit_anchors_view": hpts,
            "pref_deg": pquads.get(f),
            "is_hidden": True,
            "pref_anchor_sheet": pa_sh,
        })
    for f, cbs in sorted(conceptual_find_bodies.items()):
        if f in find_to_bis or f in hidden_finds:
            continue
        cpts: list[tuple[float, float]] = []
        for cb in cbs:
            cpts.extend(R.hidden_interior_samples(cb.mesh, cam))
        pa_sh = None
        if f in panchs:
            p2 = R.project_pts(np.asarray([panchs[f]], dtype=float), cam)[0]
            pa_sh = (float(p2[0]) * s + dx, float(p2[1]) * s + dy)
        conceptual_finds.add(f)
        targets.append({
            "find": f,
            "key": find_to_key[f],
            "body_ids": [],
            "explicit_anchors_view": cpts,
            "pref_deg": pquads.get(f),
            "is_hidden": True,
            "pref_anchor_sheet": pa_sh,
        })
    targets.sort(key=lambda t: t["find"])

    bal_placed, audit = place_balloons_smart(
        targets, zbuf, s, dx, dy, ext_s, view_inner, bal_r,
        view_name=view_name, ref_body_ids=ref_bis, keepouts=callout_keepouts,
    )
    if scale_dev:
        audit.scale_deviation = True
        audit.requested_scale = fixed_scale
        audit.effective_scale = s
    _draw_balloons(
        sh, bal_placed, bal_r,
        owner=f"balloon_{view_name}",
        min_font_mm=min_font_mm,
        hidden_finds=hidden_finds,
        conceptual_finds=conceptual_finds,
        balloon_subtitles=balloon_subtitles,
        view_center=((ext_s[0] + ext_s[2]) / 2.0, (ext_s[1] + ext_s[3]) / 2.0),
        geom_rect=ext_s,
        frame=box,
        placed_rects=placed,
    )
    return audit, (s, dx, dy, cam)


def _draw_framed_inset_view(
    sh: Sheet,
    inset: InsetViewSpec,
    box: Rect,
    *,
    view_name: str,
    bal_r: float,
    placed: list[Rect],
    min_font_mm: float = 2.50,
) -> BalloonAudit:
    """Render a dedicated framed NTS schematic / kit-breakdown inset view strictly separated
    from scaled CAD detail views (preventing stray non-CAD solids from mingling with scaled views)."""
    x0, y0, x1, y1 = box
    w = x1 - x0
    h_box = y1 - y0
    own = view_name
    t_fs = max(2.65, min_font_mm)
    s_fs = max(2.50, min_font_mm)
    t_lines = wrap_text(inset.title, t_fs, max(12.0, w - 6.0), bold=True)
    s_lines = wrap_text(inset.subtitle, s_fs, max(12.0, w - 6.0), bold=False) if inset.subtitle else []
    t_pitch = t_fs + 1.0
    s_pitch = s_fs + 0.9
    hdr_h = len(t_lines) * t_pitch + 4.0
    sub_h = (len(s_lines) * s_pitch + 3.2) if s_lines else 0.0
    max_strip_h = max(0.0, 0.5 * h_box)
    if hdr_h + sub_h > max_strip_h:
        max_sub_lines = max(0, int((max_strip_h - hdr_h - 3.2) // s_pitch)) if hdr_h < max_strip_h else 0
        s_lines = s_lines[:max_sub_lines] if max_sub_lines > 0 else []
        sub_h = (len(s_lines) * s_pitch + 3.2) if s_lines else 0.0
        if hdr_h > max_strip_h:
            max_t_lines = max(1, int((max_strip_h - 4.0) // t_pitch))
            t_lines = t_lines[:max_t_lines]
            hdr_h = min(max_strip_h, len(t_lines) * t_pitch + 4.0)
    y_hdr_bot = y1 - hdr_h
    y_sub_bot = y_hdr_bot - sub_h

    # Tinted header strip & subtle subtitle strip
    sh.add(Poly([(x0, y_hdr_bot), (x1, y_hdr_bot), (x1, y1), (x0, y1)],
                layer=BORDER, style="thin", fill_rgb=(0.92, 0.94, 0.97), stroke=False, owner=own))
    if s_lines:
        sh.add(Poly([(x0, y_sub_bot), (x1, y_sub_bot), (x1, y_hdr_bot), (x0, y_hdr_bot)],
                    layer=BORDER, style="thin", fill_rgb=(0.98, 0.96, 0.91), stroke=False, owner=own))
        sh.add(Line(x0, y_sub_bot, x1, y_sub_bot, layer=BORDER, style="thin", owner=own))
    sh.add(Line(x0, y_hdr_bot, x1, y_hdr_bot, layer=BORDER, style="thin", owner=own))
    sh.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                layer=BORDER, style="medium", closed=True, owner=own))

    yc_t = (y1 + y_hdr_bot) / 2.0
    bh_t = len(t_lines) * t_pitch
    ys_t = yc_t + (bh_t - t_pitch) / 2.0
    for li, ln in enumerate(t_lines):
        sh.add(Text((x0 + x1) / 2.0, ys_t - li * t_pitch, ln, t_fs, bold=True, layer=TEXT,
                    owner=own, kind="title"))
    if s_lines:
        yc_s = (y_hdr_bot + y_sub_bot) / 2.0
        bh_s = len(s_lines) * s_pitch
        ys_s = yc_s + (bh_s - s_pitch) / 2.0
        for li, ln in enumerate(s_lines):
            sh.add(Text((x0 + x1) / 2.0, ys_s - li * s_pitch, ln, s_fs, bold=False, layer=TEXT,
                        owner=own, kind="label"))

    placed.append((x0, y_sub_bot - 1.0, x1, y1))
    inner_box = (x0 + 3.0, y0 + 3.0, x1 - 3.0, y_sub_bot - 2.0)
    if inner_box[2] <= inner_box[0] or inner_box[3] <= inner_box[1]:
        raise ValueError(f"Inset {view_name!r} inner_box inverted: {inner_box} from box {box}")
    ifinds = set(inset.balloon_finds) if inset.balloon_finds is not None else None
    audit, _ = _render_shaded_view_with_balloons(
        sh, inset.bodies, inner_box,
        view_name=view_name,
        title="",
        balloon_finds=ifinds,
        camera=inset.camera,
        bal_r=bal_r,
        max_faces_per_body=inset.max_faces_per_body,
        callouts=inset.callouts,
        frame=inner_box,
        placed=placed,
        min_font_mm=min_font_mm,
        preferred_quadrants=inset.preferred_quadrants,
        fixed_scale=None,
        balloon_subtitles=inset.balloon_subtitles,
        preferred_anchor_pts=inset.preferred_anchor_pts,
        draw_title=False,
    )
    return audit


def render_installation_sheets(spec: InstallationSpec, shop: ShopConfig | None = None) -> InstallationResult:
    """Render the complete multi-sheet scaled installation drawing set from ``spec``."""
    if spec.sheet_size not in ISO_SHEETS:
        raise ValueError(f"Unknown sheet_size {spec.sheet_size!r}; expected one of {tuple(ISO_SHEETS)}")
    is_kit_only = (not spec.overall_bodies) and bool(spec.parts_list)
    if not is_kit_only and (not math.isfinite(spec.ortho_scale) or spec.ortho_scale <= 0.0):
        raise ValueError(f"InstallationSpec.ortho_scale must be finite and > 0, got {spec.ortho_scale!r}")
    spec.scale_text = resolve_installation_scale_text(spec)
    for dv in spec.detail_views:
        dv.scale_text = resolve_detail_scale_text(dv)
    W, H = ISO_SHEETS[spec.sheet_size]
    owner_name = spec.owner or (shop.title_block.owner if shop and shop.title_block else "")
    min_fs = max(2.50, spec.min_font_mm)
    mass_tb_eff = spec.mass_tb
    if spec.mass_is_estimate and mass_tb_eff and "EST" not in mass_tb_eff.upper():
        mass_tb_eff = f"{mass_tb_eff} EST"

    # Pre-plan Parts List pagination using the real zoned border & continuation TB geometry
    probe_sh = Sheet(width=W, height=H, size_name=spec.sheet_size)
    probe_frame = tb.zoned_frame_rect(probe_sh)
    probe_rev = (
        tb.draw_revision_block(probe_sh, spec.revisions, frame=probe_frame, min_font_mm=min_fs)
        if spec.revisions
        else (probe_frame[2], probe_frame[3], probe_frame[2], probe_frame[3])
    )
    probe_tb_cont = tb.draw_continuation_title_block(
        probe_sh, frame=probe_frame, part_number=spec.part_number, revision=spec.revision,
        description=f"{spec.description} — PARTS LIST (CONT.)",
        owner=owner_name, project=spec.project, scale=spec.scale_text or "N/A",
        sheet_no="2 OF 2", date=spec.date, size=spec.sheet_size, min_font_mm=min_fs,
    )
    pl_w = (probe_frame[2] - probe_frame[0]) - 8.0
    pl_cols = _parts_list_columns(pl_w, mass_header=spec.parts_list_mass_header)
    measured_rows = [(r, *_measure_pl_row(r, pl_cols, min_fs)) for r in spec.parts_list]

    # Notes height on the last Parts List sheet (left of real continuation TB)
    notes_w = (probe_tb_cont[0] - 8.0) - (probe_frame[0] + 4.0)
    notes_lines_est = 1
    for n in spec.notes:
        notes_lines_est += len(wrap_text(n, min_fs, notes_w - 8.0))
    notes_h_est = notes_lines_est * (min_fs + 1.2) + 4.0
    bottom_reserve_last = max(48.0, notes_h_est + 10.0)
    rev_top_y = probe_rev[1] - 5.0 if spec.revisions else (probe_frame[3] - 6.0)
    sum_h_est = (len(spec.parts_list_summary) * (min_fs + 1.0) + 6.0) if spec.parts_list_summary else 0.0
    pl_hdr_h = 15.0

    # Paginate parts list cleanly across 1 or more sheets
    pl_pages: list[list[tuple[PartsListRow, list[list[str]], float]]] = []
    cur_page: list[tuple[PartsListRow, list[list[str]], float]] = []
    cur_h = pl_hdr_h
    kit_tb_reserve = 86.0
    max_h_mid = rev_top_y - (probe_frame[1] + 48.0) - 6.0
    max_h_last = rev_top_y - (probe_frame[1] + max(bottom_reserve_last, kit_tb_reserve if is_kit_only else 48.0)) - 6.0
    for item in measured_rows:
        rh = item[2]
        page_limit = (rev_top_y - (probe_frame[1] + kit_tb_reserve) - 6.0) if (is_kit_only and not pl_pages) else max_h_mid
        if cur_page and cur_h + rh > page_limit:
            pl_pages.append(cur_page)
            cur_page = [item]
            cur_h = pl_hdr_h + rh
        else:
            cur_page.append(item)
            cur_h += rh
    if cur_page:
        # Check whether the last page also fits the summary + notes; if not, spill tail rows
        last_lim = max_h_last if (not is_kit_only or len(pl_pages) == 0) else (rev_top_y - (probe_frame[1] + bottom_reserve_last) - 6.0)
        if cur_h + sum_h_est > last_lim and len(cur_page) > 1:
            spill: list[tuple[PartsListRow, list[list[str]], float]] = []
            while len(cur_page) > 1 and cur_h + sum_h_est > last_lim:
                popped = cur_page.pop()
                cur_h -= popped[2]
                spill.insert(0, popped)
            pl_pages.append(cur_page)
            pl_pages.append(spill)
        else:
            pl_pages.append(cur_page)

    # Plan auxiliary / detail sheets
    has_detail_views = bool(spec.detail_views)
    aux_inset_pages: list[list[InsetViewSpec]] = []
    if not has_detail_views and spec.inset_views:
        buf_insets: list[InsetViewSpec] = []
        for ins in spec.inset_views:
            if ins.full_sheet:
                if buf_insets:
                    aux_inset_pages.append(buf_insets)
                    buf_insets = []
                aux_inset_pages.append([ins])
            else:
                buf_insets.append(ins)
                if len(buf_insets) == 2:
                    aux_inset_pages.append(buf_insets)
                    buf_insets = []
        if buf_insets:
            aux_inset_pages.append(buf_insets)

    has_detail_sheet = has_detail_views
    n_aux_sheets = (1 if has_detail_sheet else 0) + len(aux_inset_pages)
    notes_on_sheet1 = (not is_kit_only) and (not spec.parts_list) and bool(spec.notes)
    total_sheets = len(pl_pages) if is_kit_only else (1 + n_aux_sheets + len(pl_pages))
    detail_sheet_no = 2 if has_detail_sheet else 1

    sheets: list[Sheet] = []
    sheet_titles: list[str] = []
    audits: list[BalloonAudit] = []
    detail_callouts_drawn: list[str] = []
    finds_ballooned: set[int] = set()
    ortho_ret = 1.0
    alt_ret = 1.0
    largest_share = 0.0
    view_labels: dict[str, str] = {}

    # ========================================================================= KIT / PARTS-LIST-ONLY MODE (ZERO CAD SOLIDS)
    if is_kit_only:
        for pi, page_rows in enumerate(pl_pages):
            s_no = pi + 1
            is_first = (pi == 0)
            is_last = (pi == len(pl_pages) - 1)
            sh_p = Sheet(width=W, height=H, size_name=spec.sheet_size)
            fp = tb.draw_zoned_border(sh_p, min_font_mm=min_fs)
            p_fx0, p_fy0, p_fx1, p_fy1 = fp
            rev_p = tb.draw_revision_block(sh_p, spec.revisions, frame=fp, min_font_mm=min_fs) if spec.revisions else (p_fx1, p_fy1, p_fx1, p_fy1)
            if is_first:
                tb_p = tb.draw_asme_title_block(
                    sh_p, frame=fp, part_number=spec.part_number, revision=spec.revision,
                    description=spec.description, owner=owner_name, project=spec.project,
                    material=spec.material_tb, finish=spec.finish_tb, scale=spec.scale_text or "N/A",
                    sheet_no=f"{s_no} OF {total_sheets}", date=spec.date, size=spec.sheet_size,
                    mass=mass_tb_eff, variant=spec.variant, drawing_type=spec.drawing_type or "KIT / PARTS LIST",
                    drawn_by=spec.drawn_by, checked_by=spec.checked_by, approved_by=spec.approved_by,
                    release_status=spec.release_status, show_third_angle=False, min_font_mm=min_fs,
                )
            else:
                tb_p = tb.draw_continuation_title_block(
                    sh_p, frame=fp, part_number=spec.part_number, revision=spec.revision,
                    description=f"{spec.description} — PARTS LIST (CONT.)",
                    owner=owner_name, project=spec.project,
                    scale="N/A (PARTS LIST)",
                    sheet_no=f"{s_no} OF {total_sheets}", date=spec.date, size=spec.sheet_size,
                    mass=mass_tb_eff, checked_by=spec.checked_by, approved_by=spec.approved_by,
                    release_status=spec.release_status, min_font_mm=min_fs,
                )
            pl_title = f"PARTS LIST — {spec.part_number} {spec.description.upper()} (ASME Y14.34)" + (
                f" — PAGE {pi + 1}/{len(pl_pages)}" if len(pl_pages) > 1 else ""
            )
            _draw_pl_table(
                sh_p,
                x0=p_fx0 + 4.0,
                y_top=rev_p[1] - 5.0,
                total_w=(p_fx1 - p_fx0) - 8.0,
                row_items=page_rows,
                cols=pl_cols,
                title=pl_title,
                summary_lines=spec.parts_list_summary if is_last else (),
                min_font_mm=min_fs,
            )
            if is_last and spec.notes:
                draw_notes_block_wrapped(
                    sh_p,
                    x0=p_fx0 + 4.0,
                    y_bot=p_fy0 + 4.0,
                    max_w=tb_p[0] - p_fx0 - 10.0,
                    notes=spec.notes,
                    min_font_mm=min_fs,
                )
            sheets.append(sh_p)
            sheet_titles.append(f"{spec.part_number} — Kit Parts List (Sheet {s_no} of {total_sheets})")

        all_texts = [t for sh in sheets for t in sh.texts()]
        return InstallationResult(
            sheets=sheets,
            sheet_titles=sheet_titles,
            balloon_audits=[],
            detail_callouts_drawn=[],
            orphan_details=[],
            min_font_mm_actual=min((t.size for t in all_texts), default=min_fs),
            ellipsis_count=sum(1 for t in all_texts if "…" in t.s),
            largest_view_width_share=0.0,
            finds_ballooned=set(),
            missing_balloon_finds=sorted({r.find for r in spec.parts_list if r.ballooned}),
            ortho_face_retention_ratio=1.0,
            alt_face_retention_ratio=1.0,
            view_labels={},
        )

    # ========================================================================= SHEET 1: INSTALLATION & ORTHOGRAPHIC
    sh1 = Sheet(width=W, height=H, size_name=spec.sheet_size)
    f1 = tb.draw_zoned_border(sh1, min_font_mm=min_fs)
    fx0, fy0, fx1, fy1 = f1
    rev1 = tb.draw_revision_block(sh1, spec.revisions, frame=f1, min_font_mm=min_fs) if spec.revisions else (fx1, fy1, fx1, fy1)
    tb1 = tb.draw_asme_title_block(
        sh1, frame=f1, part_number=spec.part_number, revision=spec.revision,
        description=spec.description, owner=owner_name, project=spec.project,
        material=spec.material_tb, finish=spec.finish_tb, scale=spec.scale_text,
        sheet_no=f"1 OF {total_sheets}", date=spec.date, size=spec.sheet_size,
        mass=mass_tb_eff, variant=spec.variant, drawing_type=spec.drawing_type,
        drawn_by=spec.drawn_by, checked_by=spec.checked_by, approved_by=spec.approved_by,
        release_status=spec.release_status, show_third_angle=True, min_font_mm=min_fs,
    )
    placed1: list[Rect] = [rev1, tb1]

    # Project 3-view orthographic assembly (Side = front X-Z, Top = X-Y, End = right or left Y-Z)
    # Default max_faces_per_body=None preserves 100% of CAD solid faces (zero vertex-clustering loss!)
    primary_bodies = [b for b in spec.overall_bodies if not b.is_reference and not b.is_conceptual]
    ref_bodies = [b for b in spec.overall_bodies if b.is_reference and not b.is_conceptual]
    con_ortho_bodies = [b for b in spec.overall_bodies if b.is_conceptual]
    all_ortho_bodies = primary_bodies + ref_bodies
    end_frame = spec.end_view_frame
    p_side = _project_ortho_bodies(all_ortho_bodies, "front", max_faces_per_body=spec.ortho_max_faces_per_body, resolution=1200)
    p_top = _project_ortho_bodies(all_ortho_bodies, "top", max_faces_per_body=spec.ortho_max_faces_per_body, resolution=1200)
    p_front = _project_ortho_bodies(all_ortho_bodies, end_frame, max_faces_per_body=spec.ortho_max_faces_per_body, resolution=1200)
    ortho_ret = (p_side.faces_used / p_side.faces_in) if p_side.faces_in > 0 else 1.0

    con_side = con_top = con_front = None
    if con_ortho_bodies:
        con_side = _project_ortho_bodies(con_ortho_bodies, "front", max_faces_per_body=spec.ortho_max_faces_per_body, resolution=900)
        con_top = _project_ortho_bodies(con_ortho_bodies, "top", max_faces_per_body=spec.ortho_max_faces_per_body, resolution=900)
        con_front = _project_ortho_bodies(con_ortho_bodies, end_frame, max_faces_per_body=spec.ortho_max_faces_per_body, resolution=900)

    alt_side = alt_top = alt_front = None
    alt_ret = 1.0
    if spec.alternate_state and spec.alternate_state.bodies:
        alt_side = _project_ortho_bodies(spec.alternate_state.bodies, "front", max_faces_per_body=spec.alt_max_faces_per_body, resolution=1200)
        alt_top = _project_ortho_bodies(spec.alternate_state.bodies, "top", max_faces_per_body=spec.alt_max_faces_per_body, resolution=1200)
        alt_front = _project_ortho_bodies(spec.alternate_state.bodies, end_frame, max_faces_per_body=spec.alt_max_faces_per_body, resolution=1200)
        alt_ret = (alt_side.faces_used / alt_side.faces_in) if alt_side.faces_in > 0 else 1.0

    # Combine primary + conceptual + alternate bounds for exact view alignment
    def _comb_bb(*projs):
        valid = [p for p in projs if p is not None and p.faces_used > 0]
        if not valid:
            return projs[0].bbox
        return (min(p.bbox[0] for p in valid), min(p.bbox[1] for p in valid),
                max(p.bbox[2] for p in valid), max(p.bbox[3] for p in valid))

    bb_s = _comb_bb(p_side, con_side, alt_side)
    bb_t = _comb_bb(p_top, con_top, alt_top)
    bb_f = _comb_bb(p_front, con_front, alt_front)

    sc = spec.ortho_scale
    sw_s = (bb_s[2] - bb_s[0]) * sc
    sh_s = (bb_s[3] - bb_s[1]) * sc
    sh_t = (bb_t[3] - bb_t[1]) * sc
    sw_f = (bb_f[2] - bb_f[0]) * sc

    # Precompute downward dimension clearances so End/Side view titles NEVER collide with dims or TB
    front_dn = max((abs(d.offset_mm) for d in spec.front_dims if d.kind == "h" and d.offset_mm < 0 and not d.relative_to_feature), default=0.0)
    side_dn = max((abs(d.offset_mm) for d in spec.side_dims if d.kind == "h" and d.offset_mm < 0 and not d.relative_to_feature), default=0.0)
    end_title_off = max(14.0, front_dn + 6.5) if front_dn > 8.5 else 14.0
    side_title_off = max(18.0, side_dn + 6.5) if side_dn > 13.5 else 18.0

    # Clamp ortho views inside Sheet 1 frame bounds if oversized
    avail_h_ortho = max(20.0, (fy1 - 8.0) - (tb1[3] + 18.0) - 11.0)
    avail_w_ortho = max(40.0, (fx1 - fx0) - 48.0 - 20.0)
    fit_ratio = 1.0
    if sh_s + sh_t > avail_h_ortho and (sh_s + sh_t) > 0:
        fit_ratio = min(fit_ratio, avail_h_ortho / (sh_s + sh_t))
    if sw_s + sw_f > avail_w_ortho and (sw_s + sw_f) > 0:
        fit_ratio = min(fit_ratio, avail_w_ortho / (sw_s + sw_f))
    if fit_ratio < 1.0:
        sc = sc * fit_ratio
        _LOG.warning("Rescaled Sheet 1 ortho views by %.3f to fit inside frame", fit_ratio)
        sw_s = (bb_s[2] - bb_s[0]) * sc
        sh_s = (bb_s[3] - bb_s[1]) * sc
        sh_t = (bb_t[3] - bb_t[1]) * sc
        sw_f = (bb_f[2] - bb_f[0]) * sc

    largest_share = max(sw_s, sw_f) / W
    largest_h_share = max(sh_s, sh_t) / H

    # Third-angle aligned origins: Side & Top share X; Side & End share Z!
    side_x0 = fx0 + 26.0
    side_y0 = tb1[3] + 22.0  # cleanly above Sheet 1 Title Block
    # Ensure Top Plan stays inside fy1 - 8 mm while preserving bottom clearance for front_dims + end title
    gap_v = min(22.0, max(15.0, (fy1 - 10.0) - (side_y0 + sh_s + sh_t)))
    top_y0 = side_y0 + sh_s + gap_v
    if top_y0 + sh_t > fy1 - 8.0:
        min_side_y0 = tb1[3] + (max(18.0, end_title_off + 3.5) if spec.front_dims else 14.0)
        shift_dn = (top_y0 + sh_t) - (fy1 - 6.0)
        side_y0 = max(min_side_y0, side_y0 - shift_dn)
        rem_gap = (fy1 - 5.0) - (side_y0 + sh_s + sh_t)
        gap_v = min(max(11.0, rem_gap), max(14.0, gap_v - 2.0))
        top_y0 = side_y0 + sh_s + gap_v
    # Final clamp ensuring Side+Top stay within frame
    if top_y0 + sh_t > fy1 - 2.0:
        excess = (top_y0 + sh_t) - (fy1 - 2.0)
        side_y0 = max(fy0 + 2.0, side_y0 - excess)
        top_y0 = min(fy1 - 2.0 - sh_t, top_y0 - excess)

    front_x0 = min(fx1 - sw_f - 22.0, max(side_x0 + sw_s + 54.0, tb1[0] - 10.0))
    front_x0 = max(fx0 + 2.0, min(front_x0, fx1 - sw_f - 2.0))

    ox_s = side_x0 - bb_s[0] * sc
    oy_s = side_y0 - bb_s[1] * sc
    ox_t = ox_s  # Exact third-angle X projection alignment!
    oy_t = top_y0 - bb_t[1] * sc
    ox_f = front_x0 - bb_f[0] * sc
    oy_f = oy_s  # Exact third-angle Z projection alignment!

    vbox_side = (side_x0, side_y0, side_x0 + sw_s, side_y0 + sh_s)
    vbox_top = (side_x0, top_y0, side_x0 + sw_s, top_y0 + sh_t)
    vbox_front = (front_x0, side_y0, front_x0 + sw_f, side_y0 + sh_s)

    # Draw phantom alternate-position overlays FIRST (behind primary visible edges)
    if spec.alternate_state:
        pc = spec.alternate_state.stroke_rgb
        for proj_a, ox_a, oy_a, own_a in (
            (alt_side, ox_s, oy_s, "alt_side"),
            (alt_top, ox_t, oy_t, "alt_top"),
            (alt_front, ox_f, oy_f, "alt_front"),
        ):
            if proj_a is not None:
                _draw_ortho_edges(sh1, proj_a, ox_a, oy_a, sc, layer=HIDDEN, style="phantom",
                                  stroke_rgb=pc, owner=own_a)

    # Draw conceptual / no-CAD-STEP envelopes in ASME phantom lines on orthographic views
    if con_ortho_bodies:
        for proj_c, ox_c, oy_c, own_c in (
            (con_side, ox_s, oy_s, "con_side"),
            (con_top, ox_t, oy_t, "con_top"),
            (con_front, ox_f, oy_f, "con_front"),
        ):
            if proj_c is not None:
                _draw_ortho_edges(sh1, proj_c, ox_c, oy_c, sc, layer=HIDDEN, style="phantom",
                                  stroke_rgb=PHANTOM_RGB, owner=own_c)

    # Draw primary orthographic edges
    _draw_ortho_edges(sh1, p_side, ox_s, oy_s, sc, layer=VISIBLE, style="thin", owner="ortho_side")
    _draw_ortho_edges(sh1, p_top, ox_t, oy_t, sc, layer=VISIBLE, style="thin", owner="ortho_top")
    _draw_ortho_edges(sh1, p_front, ox_f, oy_f, sc, layer=VISIBLE, style="thin", owner="ortho_front")

    # Optional internal hidden-feature dashed overlays on orthographic views (e.g. torsion-box webs)
    if spec.ortho_hidden_bodies:
        for v_cam_name, ox_h, oy_h, own_h in (
            ("front", ox_s, oy_s, "ortho_hid_side"),
            ("top", ox_t, oy_t, "ortho_hid_top"),
            (end_frame, ox_f, oy_f, "ortho_hid_front"),
        ):
            v_cam = ga_mod.ORTHO_FRAMES[v_cam_name]
            for hb in spec.ortho_hidden_bodies:
                for p0, p1 in R.project_hidden_edges(hb.mesh, v_cam):
                    sh1.add(
                        Line(
                            ox_h + p0[0] * sc,
                            oy_h + p0[1] * sc,
                            ox_h + p1[0] * sc,
                            oy_h + p1[1] * sc,
                            layer=HIDDEN,
                            style="hidden_thin",
                            stroke_rgb=(0.35, 0.40, 0.48),
                            owner=own_h,
                        )
                    )

    # View titles mathematically coupled to projection frame (ASME Y14.3 third-angle compliance)
    vtitle_fs = max(2.8, min_fs)
    ortho_sc_lbl = ratio_to_text(sc)
    default_end_base = "REAR VIEW (LOOKING FORWARD)" if end_frame == "right" else "FRONT VIEW (LOOKING AFT)"
    side_lbl = spec.side_view_title or f"SIDE ELEVATION — SCALE {ortho_sc_lbl}"
    top_lbl = spec.top_view_title or f"TOP PLAN VIEW — SCALE {ortho_sc_lbl}"
    end_lbl = spec.end_view_title or f"{default_end_base} — SCALE {ortho_sc_lbl}"
    view_labels = {"side": side_lbl, "top": top_lbl, "end": end_lbl}
    top_title_y = vbox_top[1] - (5.5 if gap_v < 13.0 else 6.5)
    for lbl, cx_v, cy_v in (
        (side_lbl, (vbox_side[0] + vbox_side[2]) / 2.0, vbox_side[1] - side_title_off),
        (top_lbl, (vbox_top[0] + vbox_top[2]) / 2.0, top_title_y),
        (end_lbl, (vbox_front[0] + vbox_front[2]) / 2.0, vbox_front[1] - end_title_off),
    ):
        tx, ty = _place_text_clear(cx_v, cy_v, lbl, vtitle_fs, "middle", True, f1, placed1)
        sh1.add(Text(tx, ty, lbl, vtitle_fs, bold=True, layer=TEXT, owner="view_title", kind="label"))

    # Datums, Dimensions, Angular Dimensions & Reference Markers on Side, Top, End
    _draw_ortho_datums_and_dims(sh1, p_side, ox_s, oy_s, sc, vbox_side, spec.side_datums, spec.side_dims,
                                frame=f1, placed=placed1, owner="dim_side", min_font_mm=min_fs,
                                angle_dims=spec.side_angle_dims, markers=spec.side_markers)
    _draw_ortho_datums_and_dims(sh1, p_top, ox_t, oy_t, sc, vbox_top, spec.top_datums, spec.top_dims,
                                frame=f1, placed=placed1, owner="dim_top", min_font_mm=min_fs,
                                markers=spec.top_markers)
    _draw_ortho_datums_and_dims(sh1, p_front, ox_f, oy_f, sc, vbox_front, spec.front_datums, spec.front_dims,
                                frame=f1, placed=placed1, owner="dim_front", min_font_mm=min_fs,
                                markers=spec.front_markers)

    # Phantom alternate-state legend cleanly above End View
    if spec.alternate_state:
        leg_x = vbox_front[0]
        leg_y = vbox_front[3] + 16.5
        sh1.add(Line(leg_x, leg_y, leg_x + 16.0, leg_y, layer=HIDDEN, style="phantom",
                     stroke_rgb=spec.alternate_state.stroke_rgb, owner="legend"))
        sh1.add(Text(leg_x + 18.5, leg_y, f"PHANTOM: {spec.alternate_state.label}", max(2.55, min_fs),
                     bold=True, layer=TEXT, anchor="start", owner="legend", kind="label"))
        placed1.append((leg_x - 1.0, leg_y - 2.5, fx1 - 2.0, leg_y + 2.5))

    # Shaded Isometric Pictorial in Upper-Right Quadrant (with Overall Balloons)
    iso_box = (max(vbox_top[2] + 38.0, tb1[0] - 24.0), vbox_front[3] + 22.0, fx1 - 4.0, rev1[1] - 5.0)
    iso_finds = set(spec.overall_iso_finds) if spec.overall_iso_finds is not None else None
    if spec.iso_view_title:
        iso_title = spec.iso_view_title
    elif spec.alternate_state is not None and "RETRACT" in spec.alternate_state.label.upper():
        iso_title = "ISOMETRIC VIEW — INSTALLED DOWN (NTS)"
    else:
        iso_title = "ISOMETRIC VIEW (NTS)"
    iso_xf = None
    if iso_box[2] > iso_box[0] + 10.0 and iso_box[3] > iso_box[1] + 10.0:
        iso_audit, iso_xf = _render_shaded_view_with_balloons(
            sh1, spec.overall_bodies, iso_box,
            view_name="overall_iso",
            title=iso_title,
            balloon_finds=iso_finds,
            camera=spec.overall_iso_camera,
            bal_r=spec.overall_iso_bal_r,
            max_faces_per_body=spec.overall_iso_max_faces_per_body,
            callouts=spec.overall_iso_callouts,
            frame=f1,
            placed=placed1,
            min_font_mm=min_fs,
            preferred_quadrants=spec.overall_iso_preferred_quadrants,
            balloon_subtitles=spec.overall_iso_balloon_subtitles,
            preferred_anchor_pts=spec.overall_iso_preferred_anchor_pts,
        )
        audits.append(iso_audit)
        finds_ballooned.update(iso_audit.finds_placed)
    else:
        _LOG.warning("Skipping overall_iso view: degenerate box %s", iso_box)
        audits.append(BalloonAudit("overall_iso", 0, 0, 0, 0, 0, 0, []))

    # Draw ASME Y14.3 Detail Callout Circles on their declared parent views (ZERO ORPHAN DETAILS!)
    parent_ortho_map = {
        "side": (p_side, ox_s, oy_s),
        "top": (p_top, ox_t, oy_t),
        "front": (p_front, ox_f, oy_f),
    }
    for dv in spec.detail_views:
        if dv.parent_view in parent_ortho_map:
            pr, ox_p, oy_p = parent_ortho_map[dv.parent_view]
            u, v = pr.project_pt(dv.parent_center_mm)
            cx_d, cy_d = ox_p + u * sc, oy_p + v * sc
            r_d = dv.parent_radius_mm * sc
        elif iso_xf is not None and iso_xf[3] is not None:
            s_i, dx_i, dy_i, cam_i = iso_xf
            p2 = R.project_pts(np.asarray([dv.parent_center_mm], dtype=float), cam_i)[0]
            cx_d, cy_d = float(p2[0]) * s_i + dx_i, float(p2[1]) * s_i + dy_i
            r_d = dv.parent_radius_mm * s_i
        else:
            _LOG.warning("Cannot project detail %s onto unavailable %s view", dv.letter, dv.parent_view)
            continue
        draw_detail_callout(
            sh1, cx_d, cy_d, r_d, dv.letter,
            angle_deg=dv.callout_angle_deg,
            sheet_ref=f"SHT {detail_sheet_no}" if has_detail_sheet else "",
            frame=f1, placed=placed1, min_font_mm=min_fs,
        )
        detail_callouts_drawn.append(dv.letter)

    # Principal Data table (and Sheet 1 Notes when no separate Parts List sheet is emitted)
    avail_bl_w = tb1[0] - fx0 - 10.0
    if spec.principal_data and notes_on_sheet1:
        pd_w = round(min(avail_bl_w * 0.54, 198.0), 1)
        _draw_principal_data_table(sh1, fx0 + 4.0, fy0 + 4.0, pd_w, spec.principal_data,
                                   title=spec.principal_data_title, min_font_mm=min_fs)
        n_x0 = fx0 + 4.0 + pd_w + 5.0
        n_w = max(80.0, tb1[0] - n_x0 - 5.0)
        draw_notes_block_wrapped(sh1, x0=n_x0, y_bot=fy0 + 4.0, max_w=n_w, notes=spec.notes, min_font_mm=min_fs)
    elif spec.principal_data:
        pd_w = min(tb1[0] - fx0 - 12.0, 354.0)
        _draw_principal_data_table(sh1, fx0 + 4.0, fy0 + 4.0, pd_w, spec.principal_data,
                                   title=spec.principal_data_title, min_font_mm=min_fs)
    elif notes_on_sheet1:
        draw_notes_block_wrapped(sh1, x0=fx0 + 4.0, y_bot=fy0 + 4.0, max_w=avail_bl_w, notes=spec.notes, min_font_mm=min_fs)

    sheets.append(sh1)
    sheet_titles.append(f"{spec.part_number} — Installation & Kinematics (Sheet 1 of {total_sheets})")

    # ========================================================================= SHEET 2: ENLARGED DETAIL VIEWS (+ OPTIONAL INSETS)
    if has_detail_sheet:
        sh2 = Sheet(width=W, height=H, size_name=spec.sheet_size)
        f2 = tb.draw_zoned_border(sh2, min_font_mm=min_fs)
        d_fx0, d_fy0, d_fx1, d_fy1 = f2
        rev2 = tb.draw_revision_block(sh2, spec.revisions, frame=f2, min_font_mm=min_fs) if spec.revisions else (d_fx1, d_fy1, d_fx1, d_fy1)
        uniq_scales: list[str] = []
        for dv in spec.detail_views:
            sc_s = dv.scale_text.replace("SCALE ", "").replace("ISOMETRIC", "ISO").strip()
            if sc_s and sc_s not in uniq_scales:
                uniq_scales.append(sc_s)
        if not uniq_scales:
            det_scale_tb = "NTS"
        elif len(uniq_scales) == 1:
            det_scale_tb = uniq_scales[0]
        else:
            det_scale_tb = ", ".join(
                f"{dv.letter} {dv.scale_text.replace('SCALE ', '').replace('ISOMETRIC', 'ISO').strip()}"
                for dv in spec.detail_views[:3]
            )
        if spec.inset_views and uniq_scales:
            det_scale_tb = f"{det_scale_tb}; INSET NTS"
        tb2 = tb.draw_continuation_title_block(
            sh2, frame=f2, part_number=spec.part_number, revision=spec.revision,
            description=f"{spec.description} — DETAIL VIEWS",
            owner=owner_name, project=spec.project,
            scale=det_scale_tb,
            sheet_no=f"{detail_sheet_no} OF {total_sheets}", date=spec.date, size=spec.sheet_size,
            mass=mass_tb_eff, checked_by=spec.checked_by, approved_by=spec.approved_by,
            release_status=spec.release_status, min_font_mm=min_fs,
        )
        placed2: list[Rect] = [rev2, tb2]

        # When framed inset_views exist, place them cleanly in the right-hand column between rev2 and tb2,
        # and distribute scaled detail_views across the full-height left/center zone!
        has_insets = bool(spec.inset_views)
        det_x_start = d_fx0 + 4.0
        det_x_end = (tb2[0] - 6.0) if has_insets else (d_fx1 - 4.0)
        n_det = len(spec.detail_views)
        if n_det > 0:
            col_gap = 6.0 if has_insets else 10.0
            avail_w = (det_x_end - det_x_start) - col_gap * max(n_det - 1, 0)
            # Weight column widths proportionally to projected 2D spans (with floor share so narrow views keep margin)
            weights: list[float] = []
            for dv in spec.detail_views:
                vis_m = [b.mesh.v for b in dv.bodies if not b.is_hidden_internal and len(b.mesh.v)]
                if vis_m:
                    all_p = R.project_pts(np.vstack(vis_m), dv.camera)
                    span_w = max(float(all_p[:, 0].max() - all_p[:, 0].min()), 60.0)
                else:
                    span_w = 100.0
                weights.append(span_w + 80.0)  # +80 mm balloon/subtitle allowance
            w_tot = sum(weights) or 1.0
            col_ws = [avail_w * (w_i / w_tot) for w_i in weights]
            cur_x = det_x_start
            for di, (dv, cw) in enumerate(zip(spec.detail_views, col_ws)):
                bx0 = cur_x
                bx1 = bx0 + cw
                cur_x = bx1 + col_gap
                by0 = (tb2[3] + 6.0) if bx1 > tb2[0] - 2.0 else (d_fy0 + 4.0)
                by1 = (rev2[1] - 5.0) if bx1 > rev2[0] - 2.0 else (d_fy1 - 4.0)
                if bx1 <= bx0 + 10.0 or by1 <= by0 + 10.0:
                    _LOG.warning("Skipping detail_%s: degenerate box (%s, %s, %s, %s)", dv.letter, bx0, by0, bx1, by1)
                    continue
                dfinds = set(dv.balloon_finds) if dv.balloon_finds is not None else None
                d_audit, _ = _render_shaded_view_with_balloons(
                    sh2, dv.bodies, (bx0, by0, bx1, by1),
                    view_name=f"detail_{dv.letter}",
                    title=f"DETAIL {dv.letter} (FROM SHT 1) — {dv.title} — {dv.scale_text}",
                    balloon_finds=dfinds,
                    camera=dv.camera,
                    bal_r=3.6,
                    max_faces_per_body=dv.max_faces_per_body,
                    callouts=dv.callouts,
                    frame=f2,
                    placed=placed2,
                    min_font_mm=min_fs,
                    preferred_quadrants=dv.preferred_quadrants,
                    fixed_scale=dv.fixed_scale,
                    balloon_subtitles=dv.balloon_subtitles,
                    preferred_anchor_pts=dv.preferred_anchor_pts,
                )
                audits.append(d_audit)
                finds_ballooned.update(d_audit.finds_placed)

        if has_insets:
            ins_x0 = tb2[0]
            ins_x1 = d_fx1 - 2.0
            ins_y0 = tb2[3] + 6.0
            ins_y1 = rev2[1] - 5.0
            n_ins = len(spec.inset_views)
            ins_gap = 6.0
            ins_h = ((ins_y1 - ins_y0) - ins_gap * max(n_ins - 1, 0)) / max(n_ins, 1)
            if ins_x1 <= ins_x0 + 10.0 or ins_h <= 10.0:
                _LOG.warning("Skipping inset column: degenerate dimensions ins_x0=%s ins_x1=%s ins_h=%s", ins_x0, ins_x1, ins_h)
            else:
                for ii, ins in enumerate(spec.inset_views):
                    iy1 = ins_y1 - ii * (ins_h + ins_gap)
                    iy0 = iy1 - ins_h
                    if iy1 <= iy0 + 10.0:
                        continue
                    ins_audit = _draw_framed_inset_view(
                        sh2, ins, (ins_x0, iy0, ins_x1, iy1),
                        view_name=f"inset_{ii + 1}",
                        bal_r=ins.bal_r,
                        placed=placed2,
                        min_font_mm=min_fs,
                    )
                    audits.append(ins_audit)
                    finds_ballooned.update(ins_audit.finds_placed)

        sheets.append(sh2)
        sheet_titles.append(f"{spec.part_number} — Detail Views (Sheet {detail_sheet_no} of {total_sheets})")

    # ========================================================================= FULL-WIDTH AUXILIARY / CUTAWAY VIEW SHEETS
    for ai, ins_page in enumerate(aux_inset_pages):
        a_no = (2 if has_detail_sheet else 1) + ai + 1
        sh_a = Sheet(width=W, height=H, size_name=spec.sheet_size)
        fa = tb.draw_zoned_border(sh_a, min_font_mm=min_fs)
        a_fx0, a_fy0, a_fx1, a_fy1 = fa
        rev_a = tb.draw_revision_block(sh_a, spec.revisions, frame=fa, min_font_mm=min_fs) if spec.revisions else (a_fx1, a_fy1, a_fx1, a_fy1)
        tb_a = tb.draw_continuation_title_block(
            sh_a, frame=fa, part_number=spec.part_number, revision=spec.revision,
            description=f"{spec.description} — AUXILIARY VIEWS" + (" (CONT.)" if ai > 0 else ""),
            owner=owner_name, project=spec.project,
            scale="NTS (AUXILIARY)",
            sheet_no=f"{a_no} OF {total_sheets}", date=spec.date, size=spec.sheet_size,
            mass=mass_tb_eff, checked_by=spec.checked_by, approved_by=spec.approved_by,
            release_status=spec.release_status, min_font_mm=min_fs,
        )
        placed_a: list[Rect] = [rev_a, tb_a]
        if len(ins_page) == 1:
            ins = ins_page[0]
            box_a = (a_fx0 + 4.0, tb_a[3] + 5.0, a_fx1 - 4.0, rev_a[1] - 4.0)
            ins_audit = _draw_framed_inset_view(
                sh_a, ins, box_a,
                view_name=f"aux_{ai + 1}_1",
                bal_r=ins.bal_r,
                placed=placed_a,
                min_font_mm=min_fs,
            )
            audits.append(ins_audit)
            finds_ballooned.update(ins_audit.finds_placed)
        else:
            mid_x = min((a_fx0 + a_fx1) / 2.0, tb_a[0] - 4.0)
            left_box = (a_fx0 + 4.0, a_fy0 + 4.0, mid_x - 3.0, a_fy1 - 4.0)
            right_box = (mid_x + 3.0, tb_a[3] + 5.0, a_fx1 - 4.0, rev_a[1] - 4.0)
            for ii, (ins, bx) in enumerate(zip(ins_page, (left_box, right_box)), start=1):
                ins_audit = _draw_framed_inset_view(
                    sh_a, ins, bx,
                    view_name=f"aux_{ai + 1}_{ii}",
                    bal_r=ins.bal_r,
                    placed=placed_a,
                    min_font_mm=min_fs,
                )
                audits.append(ins_audit)
                finds_ballooned.update(ins_audit.finds_placed)
        sheets.append(sh_a)
        sheet_titles.append(f"{spec.part_number} — Auxiliary Views (Sheet {a_no} of {total_sheets})")

    # ========================================================================= SHEETS ..N: ASME Y14.34 PARTS LIST & NOTES
    for pi, page_rows in enumerate(pl_pages):
        s_no = 1 + n_aux_sheets + pi + 1
        is_last = (pi == len(pl_pages) - 1)
        sh_p = Sheet(width=W, height=H, size_name=spec.sheet_size)
        fp = tb.draw_zoned_border(sh_p, min_font_mm=min_fs)
        p_fx0, p_fy0, p_fx1, p_fy1 = fp
        rev_p = tb.draw_revision_block(sh_p, spec.revisions, frame=fp, min_font_mm=min_fs) if spec.revisions else (p_fx1, p_fy1, p_fx1, p_fy1)
        tb_p = tb.draw_continuation_title_block(
            sh_p, frame=fp, part_number=spec.part_number, revision=spec.revision,
            description=f"{spec.description} — PARTS LIST" + (" (CONT.)" if pi > 0 else ""),
            owner=owner_name, project=spec.project,
            scale="NTS (PARTS LIST)",
            sheet_no=f"{s_no} OF {total_sheets}", date=spec.date, size=spec.sheet_size,
            mass=mass_tb_eff, checked_by=spec.checked_by, approved_by=spec.approved_by,
            release_status=spec.release_status, min_font_mm=min_fs,
        )
        pl_title = f"PARTS LIST — {spec.part_number} {spec.description.upper()} (ASME Y14.34)" + (
            f" — PAGE {pi + 1}/{len(pl_pages)}" if len(pl_pages) > 1 else ""
        )
        _draw_pl_table(
            sh_p,
            x0=p_fx0 + 4.0,
            y_top=rev_p[1] - 5.0,
            total_w=(p_fx1 - p_fx0) - 8.0,
            row_items=page_rows,
            cols=pl_cols,
            title=pl_title,
            summary_lines=spec.parts_list_summary if is_last else (),
            min_font_mm=min_fs,
        )
        if is_last and spec.notes:
            draw_notes_block_wrapped(
                sh_p,
                x0=p_fx0 + 4.0,
                y_bot=p_fy0 + 4.0,
                max_w=tb_p[0] - p_fx0 - 10.0,
                notes=spec.notes,
                min_font_mm=min_fs,
            )
        sheets.append(sh_p)
        sheet_titles.append(f"{spec.part_number} — Parts List (Sheet {s_no} of {total_sheets})")

    # ========================================================================= SELF-AUDIT TELEMETRY
    all_texts = [t for sh in sheets for t in sh.texts()]
    min_font_actual = min((t.size for t in all_texts), default=min_fs)
    ellipsis_cnt = sum(1 for t in all_texts if "…" in t.s)
    declared_letters = [dv.letter for dv in spec.detail_views]
    orphans = [L for L in declared_letters if L not in detail_callouts_drawn]
    expected_finds = {r.find for r in spec.parts_list if r.ballooned}
    missing_finds = sorted(expected_finds - finds_ballooned)

    return InstallationResult(
        sheets=sheets,
        sheet_titles=sheet_titles,
        balloon_audits=audits,
        detail_callouts_drawn=detail_callouts_drawn,
        orphan_details=orphans,
        min_font_mm_actual=min_font_actual,
        ellipsis_count=ellipsis_cnt,
        largest_view_width_share=largest_share,
        finds_ballooned=finds_ballooned,
        missing_balloon_finds=missing_finds,
        ortho_face_retention_ratio=round(ortho_ret, 4),
        alt_face_retention_ratio=round(alt_ret, 4),
        view_labels=view_labels,
        largest_view_height_share=round(largest_h_share, 4),
    )


def write_installation_drawings(
    spec: InstallationSpec,
    out_dir: str | Path,
    *,
    stem: str | None = None,
    shop: ShopConfig | None = None,
    metadata: dict[str, str] | None = None,
    watermark: str | None = None,
    write_svg_files: bool = True,
    write_dxf_files: bool = False,
) -> tuple[InstallationResult, dict[str, list[Path]]]:
    """Render and export multi-sheet PDF + optional per-sheet SVGs and DXFs atomically."""
    from .drawing import _contained_path, _safe

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if stem is not None:
        raw_stem = str(stem)
        if not raw_stem.strip() or "/" in raw_stem or "\\" in raw_stem or "\0" in raw_stem or ".." in raw_stem:
            raise ValueError(f"invalid output stem {stem!r}")
        base = _safe(raw_stem)
    else:
        base = f"{_safe(spec.part_number)}_{_safe(spec.revision)}"
    res = render_installation_sheets(spec, shop=shop)

    meta = dict(metadata or {})
    if shop and shop.title_block:
        t = shop.title_block
        if t.pdf_creator:
            meta.setdefault("creator", t.pdf_creator)
        if t.pdf_producer:
            meta.setdefault("producer", t.pdf_producer)
        if t.pdf_author:
            meta.setdefault("author", t.pdf_author)
    if spec.owner:
        meta.setdefault("creator", spec.owner)
        meta.setdefault("producer", spec.owner)
        meta.setdefault("author", spec.owner)
    meta.setdefault("subject", f"{spec.part_number} rev {spec.revision} — {spec.description}")

    staging = Path(tempfile.mkdtemp(prefix=f".{base}_", dir=str(out)))
    staged_pairs: list[tuple[Path, Path, str]] = []
    moved_dsts: list[Path] = []
    svgs: list[Path] = []
    dxfs: list[Path] = []
    p_pdf = _contained_path(out, f"{base}.pdf")
    try:
        if write_svg_files:
            for i, sh in enumerate(res.sheets, start=1):
                dst_svg = _contained_path(out, f"{base}_S{i}.svg")
                tmp_svg = staging / dst_svg.name
                write_svg(sh, str(tmp_svg), watermark=watermark)
                staged_pairs.append((tmp_svg, dst_svg, "svg"))
                svgs.append(dst_svg)
        if write_dxf_files:
            for i, sh in enumerate(res.sheets, start=1):
                dst_dxf = _contained_path(out, f"{base}_S{i}.dxf")
                tmp_dxf = staging / dst_dxf.name
                write_dxf(sh, str(tmp_dxf))
                staged_pairs.append((tmp_dxf, dst_dxf, "dxf"))
                dxfs.append(dst_dxf)

        tmp_pdf = staging / p_pdf.name
        write_pdf_pages(
            res.sheets,
            str(tmp_pdf),
            title=f"{spec.part_number} rev {spec.revision} — {spec.description}",
            metadata=meta,
            watermark=watermark,
        )
        pdf_bytes = tmp_pdf.read_bytes()
        if not pdf_bytes.startswith(b"%PDF"):
            raise OSError(f"Generated PDF {p_pdf.name} is invalid")
        staged_pairs.append((tmp_pdf, p_pdf, "pdf"))

        sha_map: dict[str, str] = {}
        for tmp_p, dst_p, _kind in staged_pairs:
            digest = hashlib.sha256(tmp_p.read_bytes()).hexdigest()
            os.replace(tmp_p, dst_p)
            moved_dsts.append(dst_p)
            sha_map[str(dst_p)] = digest
        res.artifact_sha256 = sha_map
    except Exception:
        for dst_p in moved_dsts:
            dst_p.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    manifest: dict[str, list[Path]] = {"pdf": [p_pdf]}
    if write_svg_files:
        manifest["svg"] = svgs
    if write_dxf_files:
        manifest["dxf"] = dxfs
    return res, manifest
