"""Precision machined metal & tubular link drawings (ASME Y14.5-2018 / Y14.41-2019 / Y14.35-2014).

Renders exact OCCT HLR orthographic, sectioned, detail, and isometric views (with dihedral-angle
smooth-edge suppression for polygonized STEP contours) plus controlled-FAI synchronized balloons,
aligned & angular center-to-center dimensions, boss radii, attached Profile-of-a-Surface FCFs,
ASME Y14.5 Datum A/B feature symbols, ASME Y14.35 Revision Block, and honest upstream hold notes.
"""

from __future__ import annotations

import csv
import datetime as _dt
import logging
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from mfgr.model import Confidence, Drawing, DrawingDimension, InspectionPlan, PartGeometry, PartInput

from .export import read_dxf_texts, write_dxf, write_pdf, write_svg
from .fmt import general_block_lines
from .layout import ARROW, BALLOON_R, BALLOON_TS, EXT_GAP, EXT_OVER, TS, balloon_groups, balloon_label, balloon_width
from .section import hatch_lines, section_view
from .sheet import (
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
from .titleblock import TITLE_EXTRA, draw_border, draw_revision_block, draw_title_block, frame_rect
from .views import View, project_view

_log = logging.getLogger(__name__)
DEFAULT_PIN_SPAN_MM = 118.94
DEFAULT_CLEVIS_LENGTH_ALLOWANCE_MM = 30.0

SHEETS_ISO: dict[str, tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
}


@dataclass
class FaiCharacteristic:
    """One controlled First-Article Inspection (FAI) row parsed from a package FAI CSV."""

    char_id: str
    balloon: int
    description: str
    nominal: float
    plus: float
    minus: float
    unit: str = "mm"
    method: str = ""
    critical: bool = False


def load_fai_csv(csv_path: str | Path) -> list[FaiCharacteristic]:
    """Load controlled FAI characteristics (``C01``..``C0N``) from a standard CSV table."""
    out: list[FaiCharacteristic] = []
    seen_cids: set[str] = set()
    seen_balloons: dict[int, str] = {}
    with Path(csv_path).open(encoding="utf-8", newline="") as fp:
        for row in csv.DictReader(fp):
            cid = (row.get("char") or "").strip()
            if not cid:
                continue
            if cid in seen_cids:
                raise ValueError(f"Duplicate FAI char_id {cid!r} in {csv_path}")
            seen_cids.add(cid)
            m = re.search(r"(\d+)", cid)
            bno = int(m.group(1)) if m else len(out) + 1
            if bno in seen_balloons:
                raise ValueError(
                    f"Duplicate FAI balloon number {bno} for {cid!r} (already mapped to {seen_balloons[bno]!r})"
                )
            seen_balloons[bno] = cid
            out.append(
                FaiCharacteristic(
                    char_id=cid,
                    balloon=bno,
                    description=(row.get("characteristic") or "").strip(),
                    nominal=float(row.get("nominal") or 0.0),
                    plus=float(row.get("plus") or 0.0),
                    minus=float(row.get("minus") or 0.0),
                    unit=(row.get("unit") or "mm").strip(),
                    method=(row.get("method") or "").strip(),
                    critical=(row.get("critical") or "").strip().upper() in ("Y", "YES", "TRUE", "1"),
                )
            )
    return out


@dataclass
class MachinedPlateSpec:
    """Structured specification for a flat CNC-machined precision plate / bellcrank / link."""

    sheet_size: str = "A3"
    scale: float = 2.0
    iso_scale: float = 1.0
    primary_datum: str = "A"
    pivot_datum: str = "B"
    pivot_origin: tuple[float, float] = (0.0, 0.0)
    tertiary_datum: str | None = None
    tertiary_origin: tuple[float, float] | None = None
    hole_callout: str = ""
    hole_callout_target: tuple[float, float] = (0.0, 0.0)
    hole_callout_radius: float = 3.0
    hole_callout_fai: list[int] = field(default_factory=list)
    hole_labels: dict[str, tuple[float, float]] = field(default_factory=dict)
    pin_spans: list[dict] = field(default_factory=list)
    angle_dims: list[dict] = field(default_factory=list)
    overall_x: tuple[str, list[int]] | None = None
    overall_y: tuple[str, list[int]] | None = None
    thickness_z: tuple[str, list[int]] | None = None
    boss_radii: list[dict] = field(default_factory=list)
    arm_width: dict | None = None
    profile_fcf: dict | None = None
    extra_callouts: list[dict] = field(default_factory=list)
    revisions: list[dict] = field(default_factory=list)
    notes: list[tuple[str, list[int]]] = field(default_factory=list)
    drawn_by: str = ""
    date: str = ""
    mass_text: str = ""
    fai_chars: list[FaiCharacteristic] = field(default_factory=list)


@dataclass
class MachinedTubeSpec:
    """Structured specification for a tubular machined / welded link drawing."""

    sheet_size: str = "A3"
    scale: float = 2.0
    iso_scale: float = 1.0
    detail_scale: float = 5.0
    od_label: str = ""
    od_fai: list[int] = field(default_factory=list)
    id_label: str = ""
    id_fai: list[int] = field(default_factory=list)
    wall_label: str = ""
    length_label: str = ""
    length_fai: list[int] = field(default_factory=list)
    # Optional clevis-weldment extensions (None/False preserves legacy plain-tube layout identically)
    tube_od_mm: float | None = None
    tube_id_mm: float | None = None
    pin_span_mm: float | None = None
    oal_label: str = ""
    clevis_outer_w_mm: float | None = None
    clevis_slot_mm: float | None = None
    clevis_slot_depth_mm: float | None = None
    clevis_cheek_mm: float | None = None
    socket_depth_mm: float | None = None
    clevis_width_label: str = ""
    clevis_bore_label: str = ""
    weld_leg_mm: float | None = None
    tube_cut_label: str = ""
    pin_span_basic: bool = False
    add_plan_view: bool = False
    add_weldment_datums: bool = False
    revisions: list[dict] = field(default_factory=list)
    notes: list[tuple[str, list[int]]] = field(default_factory=list)
    drawn_by: str = ""
    date: str = ""
    mass_text: str = ""
    fai_chars: list[FaiCharacteristic] = field(default_factory=list)


def _scale_label(s: float) -> str:
    if s <= 0.0:
        raise ValueError(f"Drawing scale must be positive, got {s}")
    if s >= 1.0:
        n = round(s, 3)
        return f"{int(n)}:1" if abs(n - int(n)) < 1e-6 else f"{n:g}:1"
    inv = round(1.0 / s, 3)
    return f"1:{int(inv)}" if abs(inv - int(inv)) < 1e-6 else f"1:{inv:g}"


def _resolve_title_extra(part: PartInput, spec, opts: dict) -> list[tuple[str, str]]:
    extra = list(opts.get("title_extra") or [])
    mass_val = spec.mass_text or (f"{part.mass_kg:.3f} kg EST" if part.mass_kg else "")
    if not extra:
        if spec.drawn_by:
            extra.append(("OWNER / IP", spec.drawn_by))
        if part.project:
            extra.append(("PROJECT", part.project))
        if part.variant:
            extra.append(("VARIANT", part.variant))
        if mass_val:
            extra.append(("MASS", mass_val))
    else:
        if spec.mass_text:
            extra = [(k, spec.mass_text if k.upper() == "MASS" else v) for k, v in extra]
        if mass_val and not any(k.upper() == "MASS" for k, _ in extra):
            extra.append(("MASS", mass_val))
    return extra


def _clean_finish(finish: str | None) -> str:
    s = (finish or "").strip()
    return "" if s.lower() in ("none", "null") else s


def _load_ocp_shape(step_path: str):
    from build123d import import_step

    shp = import_step(step_path)
    return shp.wrapped if hasattr(shp, "wrapped") else shp


def _char_id_map(fai_chars: list[FaiCharacteristic]) -> dict[int, str]:
    out: dict[int, str] = {}
    for c in fai_chars:
        if c.balloon in out and out[c.balloon] != c.char_id:
            raise ValueError(
                f"Duplicate balloon number {c.balloon} in FAI characteristics: {out[c.balloon]!r} vs {c.char_id!r}"
            )
        out[c.balloon] = c.char_id
    return out


def _balloon_group_width(nums: list[int] | None, *, gap: float = 1.2) -> float:
    if not nums:
        return 0.0
    groups = balloon_groups(nums)
    if not groups:
        return 0.0
    return sum(balloon_width(g) for g in groups) + gap * max(0, len(groups) - 1)


def _draw_balloon_group(
    sheet: Sheet,
    cx: float,
    cy: float,
    nums: list[int],
    cid_by_no: dict[int, str],
    owner: str,
) -> Rect:
    """Draw one or more FAI balloons (merging consecutive numbers into range stadiums)
    centred horizontally on ``cx`` and vertically on ``cy``."""
    groups = balloon_groups(nums)
    if not groups:
        return (cx, cy, cx, cy)
    widths = [balloon_width(g) for g in groups]
    gap = 1.2
    tot_w = sum(widths) + gap * (len(groups) - 1)
    x_cur = cx - tot_w / 2.0
    for g, bw in zip(groups, widths):
        lbl = balloon_label(g)
        cids_list: list[str] = []
        for n in range(g[0], g[1] + 1):
            cid_val = cid_by_no.get(n)
            if cid_val is None:
                _log.warning("Balloon %d has no mapped FAI characteristic_id", n)
                cids_list.append(f"UNMAPPED:{n}")
            else:
                cids_list.append(cid_val)
        cids = " ".join(cids_list)
        tag = {"balloon": lbl, "characteristic-id": cids}
        gx = x_cur + bw / 2.0
        if g[0] == g[1]:
            sheet.add(Circle(gx, cy, BALLOON_R, layer=DIMS, style="medium", owner=owner, tag=tag))
        else:
            r = BALLOON_R
            half = max(0.0, bw / 2.0 - r)
            pts: list[tuple[float, float]] = []
            for k in range(13):
                ang = -math.pi / 2.0 + math.pi * k / 12.0
                pts.append((gx + half + r * math.cos(ang), cy + r * math.sin(ang)))
            for k in range(13):
                ang = math.pi / 2.0 + math.pi * k / 12.0
                pts.append((gx - half + r * math.cos(ang), cy + r * math.sin(ang)))
            sheet.add(Poly(pts, layer=DIMS, style="medium", closed=True, owner=owner, tag=tag))
        sheet.add(Text(gx, cy, lbl, BALLOON_TS, layer=DIMS, anchor="middle", owner=owner, kind="balloon", tag=tag))
        x_cur += bw + gap
    return (cx - tot_w / 2.0, cy - BALLOON_R, cx + tot_w / 2.0, cy + BALLOON_R)


def _draw_view_geometry(sheet: Sheet, v: View, *, hidden: bool = True, clip: tuple[float, float, float] | None = None) -> None:
    """Emit all visible/hidden polylines of ``v`` onto ``sheet``."""
    own = f"view:{v.name}"
    if clip is not None:
        from .layout import clip_circle

        c = v.s(clip[0], clip[1])
        R = clip[2] * v.scale
        for pl in v.visible:
            for run in clip_circle([v.s(*p) for p in pl], c, R):
                sheet.add(Poly(run, layer=VISIBLE, style="visible", owner=own))
        if v.hatch:
            for loops in v.hatch:
                sl = [[v.s(*p) for p in lp] for lp in loops]
                for x1, y1, x2, y2 in hatch_lines(sl, pitch=2.8):
                    for run in clip_circle([(x1, y1), (x2, y2)], c, R):
                        sheet.add(Line(run[0][0], run[0][1], run[-1][0], run[-1][1], layer=VISIBLE, style="thin", owner=own))
        sheet.add(Circle(c[0], c[1], R, layer=VISIBLE, style="thin", owner=own))
        return

    for pl in v.visible:
        sheet.add(Poly([v.s(*p) for p in pl], layer=VISIBLE, style="visible", owner=own))
    if hidden:
        for pl in v.hidden:
            sheet.add(Poly([v.s(*p) for p in pl], layer=HIDDEN, style="hidden", owner=own))
    if v.hatch:
        for loops in v.hatch:
            sl = [[v.s(*p) for p in lp] for lp in loops]
            for x1, y1, x2, y2 in hatch_lines(sl, pitch=3.0):
                sheet.add(Line(x1, y1, x2, y2, layer=VISIBLE, style="thin", owner=own))


def _draw_centermark(sheet: Sheet, v: View, cx: float, cy: float, r_model: float, owner: str) -> None:
    """ASME Y14.2 centre mark (cross + dashed extension beyond circle radius)."""
    sx, sy = v.s(cx, cy)
    rs = r_model * v.scale
    ext = rs + 2.5
    c = min(2.2, max(1.2, 0.35 * rs))
    g = 1.2
    sheet.add(Line(sx - c, sy, sx + c, sy, layer=CENTER, style="thin", owner=owner))
    sheet.add(Line(sx, sy - c, sx, sy + c, layer=CENTER, style="thin", owner=owner))
    if ext > c + g + 0.5:
        sheet.add(Line(sx + c + g, sy, sx + ext, sy, layer=CENTER, style="thin", owner=owner))
        sheet.add(Line(sx - ext, sy, sx - c - g, sy, layer=CENTER, style="thin", owner=owner))
        sheet.add(Line(sx, sy + c + g, sx, sy + ext, layer=CENTER, style="thin", owner=owner))
        sheet.add(Line(sx, sy - ext, sx, sy - c - g, layer=CENTER, style="thin", owner=owner))


def _draw_linear_dim(
    sheet: Sheet,
    p1_s: tuple[float, float],
    p2_s: tuple[float, float],
    *,
    orient: str,
    dim_pos: float,
    label: str,
    owner: str,
    fai_nums: list[int] | None = None,
    cid_by_no: dict[int, str] | None = None,
    gap1: float = EXT_GAP,
    gap2: float = EXT_GAP,
    balloon_side: str = "auto",
    text_offset_along: float = 0.0,
    basic: bool = False,
) -> Rect:
    """Draw a clean horizontal ('h') or vertical ('v') ASME Y14.5 linear dimension."""
    horiz = orient == "h"
    if horiz:
        sign = 1.0 if dim_pos >= max(p1_s[1], p2_s[1]) else -1.0
        for (px, py), gap in ((p1_s, gap1), (p2_s, gap2)):
            y0 = py + sign * gap
            if (dim_pos - y0) * sign > 0.2:
                sheet.add(Line(px, y0, px, dim_pos + sign * EXT_OVER, layer=DIMS, style="thin", owner=owner))
        lo, hi = sorted((p1_s[0], p2_s[0]))
        w = text_width(label, TS)
        bw = _balloon_group_width(fai_nums)
        inline_ball = bool(fai_nums) and balloon_side in ("right", "left")
        span_need = w + (bw + 2.4 if inline_ball else 0.0)
        inside = (hi - lo) >= (span_need + 2.0 * ARROW + 3.0)
        if inside:
            tm = (lo + hi) / 2.0 + text_offset_along
            if inline_ball and balloon_side == "right":
                blk_lo = tm - span_need / 2.0
                blk_hi = tm + span_need / 2.0
                tx = blk_lo + w / 2.0
                bcx = blk_hi - bw / 2.0
            elif inline_ball and balloon_side == "left":
                blk_lo = tm - span_need / 2.0
                blk_hi = tm + span_need / 2.0
                bcx = blk_lo + bw / 2.0
                tx = blk_hi - w / 2.0
            else:
                blk_lo = tm - w / 2.0
                blk_hi = tm + w / 2.0
                tx = tm
                bcx = tm
            sheet.add(Line(lo, dim_pos, blk_lo - 1.4, dim_pos, layer=DIMS, style="thin", owner=owner))
            sheet.add(Line(blk_hi + 1.4, dim_pos, hi, dim_pos, layer=DIMS, style="thin", owner=owner))
            sheet.add(arrowhead((lo, dim_pos), (-1.0, 0.0), owner))
            sheet.add(arrowhead((hi, dim_pos), (1.0, 0.0), owner))
        else:
            tx = hi + ARROW + 2.0 + w / 2.0 + text_offset_along
            bcx = tx + w / 2.0 + bw / 2.0 + 2.0
            sheet.add(Line(lo - ARROW - 2.0, dim_pos, lo, dim_pos, layer=DIMS, style="thin", owner=owner))
            sheet.add(Line(hi, dim_pos, tx - w / 2.0 - 1.0, dim_pos, layer=DIMS, style="thin", owner=owner))
            sheet.add(arrowhead((lo, dim_pos), (1.0, 0.0), owner))
            sheet.add(arrowhead((hi, dim_pos), (-1.0, 0.0), owner))
        t = Text(tx, dim_pos, label, TS, layer=DIMS, anchor="middle", owner=owner, kind="dim")
        sheet.add(t)
        tb = t.bbox()
        if basic:
            pad_b = 1.0
            sheet.add(Poly(
                [(tb[0] - pad_b, tb[1] - pad_b), (tb[2] + pad_b, tb[1] - pad_b),
                 (tb[2] + pad_b, tb[3] + pad_b), (tb[0] - pad_b, tb[3] + pad_b)],
                layer=DIMS, style="thin", closed=True, owner=owner,
            ))
            tb = (tb[0] - pad_b, tb[1] - pad_b, tb[2] + pad_b, tb[3] + pad_b)
        if fai_nums:
            if inline_ball:
                _draw_balloon_group(sheet, bcx, dim_pos, fai_nums, cid_by_no or {}, owner)
            elif balloon_side == "below":
                _draw_balloon_group(sheet, tx, dim_pos - TS / 2.0 - BALLOON_R - 1.4, fai_nums, cid_by_no or {}, owner)
            else:
                _draw_balloon_group(sheet, tx, dim_pos + sign * (TS / 2.0 + BALLOON_R + 1.4), fai_nums, cid_by_no or {}, owner)
        return tb

    # Vertical linear dimension
    sign = 1.0 if dim_pos >= max(p1_s[0], p2_s[0]) else -1.0
    for (px, py), gap in ((p1_s, gap1), (p2_s, gap2)):
        x0 = px + sign * gap
        if (dim_pos - x0) * sign > 0.2:
            sheet.add(Line(x0, py, dim_pos + sign * EXT_OVER, py, layer=DIMS, style="thin", owner=owner))
    lo, hi = sorted((p1_s[1], p2_s[1]))
    w = text_width(label, TS)
    ref_edge_x = max(p1_s[0], p2_s[0]) if sign > 0 else min(p1_s[0], p2_s[0])
    clear_to_edge = abs(dim_pos - ref_edge_x)
    inside = (hi - lo) >= (TS + 2.0 * ARROW + 3.0)
    if inside and (w / 2.0 + 1.8) <= clear_to_edge:
        tm = (lo + hi) / 2.0 + text_offset_along
        sheet.add(Line(dim_pos, lo, dim_pos, tm - TS / 2.0 - 1.2, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(dim_pos, tm + TS / 2.0 + 1.2, dim_pos, hi, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((dim_pos, lo), (0.0, -1.0), owner))
        sheet.add(arrowhead((dim_pos, hi), (0.0, 1.0), owner))
        t = Text(dim_pos, tm, label, TS, layer=DIMS, anchor="middle", owner=owner, kind="dim")
    elif inside:
        # Unbroken dimension line with wide horizontal text strictly outboard of dim_pos (never crossing view!)
        tm = (lo + hi) / 2.0 + text_offset_along
        sheet.add(Line(dim_pos, lo, dim_pos, hi, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((dim_pos, lo), (0.0, -1.0), owner))
        sheet.add(arrowhead((dim_pos, hi), (0.0, 1.0), owner))
        tx = dim_pos + sign * (w / 2.0 + 2.4)
        t = Text(tx, tm, label, TS, layer=DIMS, anchor="middle", owner=owner, kind="dim")
    else:
        # Place horizontal unidirectional text neatly outboard of the dimension line
        tm = (lo + hi) / 2.0 + text_offset_along
        sheet.add(Line(dim_pos, lo - ARROW - 2.0, dim_pos, lo, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(dim_pos, hi, dim_pos, hi + ARROW + 2.0, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((dim_pos, lo), (0.0, 1.0), owner))
        sheet.add(arrowhead((dim_pos, hi), (0.0, -1.0), owner))
        tx = dim_pos + sign * (w / 2.0 + 2.2)
        t = Text(tx, tm, label, TS, layer=DIMS, anchor="middle", owner=owner, kind="dim")
    sheet.add(t)
    tb = t.bbox()
    if basic:
        pad_b = 1.0
        sheet.add(Poly(
            [(tb[0] - pad_b, tb[1] - pad_b), (tb[2] + pad_b, tb[1] - pad_b),
             (tb[2] + pad_b, tb[3] + pad_b), (tb[0] - pad_b, tb[3] + pad_b)],
            layer=DIMS, style="thin", closed=True, owner=owner,
        ))
        tb = (tb[0] - pad_b, tb[1] - pad_b, tb[2] + pad_b, tb[3] + pad_b)
    if fai_nums:
        bw = _balloon_group_width(fai_nums)
        bs = balloon_side
        if bs == "left" or (bs == "auto" and sign < 0):
            _draw_balloon_group(sheet, tb[0] - bw / 2.0 - 1.8, t.y, fai_nums, cid_by_no or {}, owner)
        elif bs == "right" or (bs == "auto" and sign > 0):
            _draw_balloon_group(sheet, tb[2] + bw / 2.0 + 1.8, t.y, fai_nums, cid_by_no or {}, owner)
        elif bs == "above":
            _draw_balloon_group(sheet, (tb[0] + tb[2]) / 2.0, tb[3] + BALLOON_R + 1.4, fai_nums, cid_by_no or {}, owner)
        else:
            _draw_balloon_group(sheet, (tb[0] + tb[2]) / 2.0, tb[1] - BALLOON_R - 1.4, fai_nums, cid_by_no or {}, owner)
    return tb


def _draw_aligned_dim(
    sheet: Sheet,
    p1_s: tuple[float, float],
    p2_s: tuple[float, float],
    *,
    offset_mm: float,
    label: str,
    owner: str,
    side_sign: float = -1.0,
    gap1: float = 7.5,
    gap2: float = 7.5,
    fai_nums: list[int] | None = None,
    cid_by_no: dict[int, str] | None = None,
    basic: bool = False,
) -> Rect:
    """ASME Y14.5 aligned linear dimension parallel to an oblique feature axis ``p1_s -> p2_s``
    with unidirectional horizontal text."""
    dx, dy = p2_s[0] - p1_s[0], p2_s[1] - p1_s[1]
    L = math.hypot(dx, dy)
    if L < 1e-6:
        return (p1_s[0], p1_s[1], p1_s[0], p1_s[1])
    ux, uy = dx / L, dy / L
    # Unit normal perpendicular to p1->p2
    nx, ny = -uy * side_sign, ux * side_sign
    q1 = (p1_s[0] + nx * offset_mm, p1_s[1] + ny * offset_mm)
    q2 = (p2_s[0] + nx * offset_mm, p2_s[1] + ny * offset_mm)
    for p_base, q_dim, gap in ((p1_s, q1, gap1), (p2_s, q2, gap2)):
        if offset_mm + EXT_OVER > gap + 0.2:
            e0 = (p_base[0] + nx * gap, p_base[1] + ny * gap)
            e1 = (q_dim[0] + nx * EXT_OVER, q_dim[1] + ny * EXT_OVER)
            sheet.add(Line(e0[0], e0[1], e1[0], e1[1], layer=DIMS, style="thin", owner=owner))

    mx, my = (q1[0] + q2[0]) / 2.0, (q1[1] + q2[1]) / 2.0
    w = text_width(label, TS)
    # Break dimension line neatly around horizontal text box
    half_break = min(L * 0.42, (w / 2.0) * abs(ux) + (TS / 2.0) * abs(uy) + 2.2)
    b1 = (mx - ux * half_break, my - uy * half_break)
    b2 = (mx + ux * half_break, my + uy * half_break)
    if L >= 2.0 * (half_break + ARROW + 1.5):
        sheet.add(Line(q1[0], q1[1], b1[0], b1[1], layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(b2[0], b2[1], q2[0], q2[1], layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead(q1, (-ux, -uy), owner))
        sheet.add(arrowhead(q2, (ux, uy), owner))
        tx, ty = mx, my
    else:
        sheet.add(Line(q1[0], q1[1], q2[0], q2[1], layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead(q1, (-ux, -uy), owner))
        sheet.add(arrowhead(q2, (ux, uy), owner))
        tx, ty = mx + nx * (TS + 2.5), my + ny * (TS + 2.5)
    t = Text(tx, ty, label, TS, layer=DIMS, anchor="middle", owner=owner, kind="dim")
    sheet.add(t)
    tb = t.bbox()
    if basic:
        pad_b = 1.0
        sheet.add(Poly(
            [(tb[0] - pad_b, tb[1] - pad_b), (tb[2] + pad_b, tb[1] - pad_b),
             (tb[2] + pad_b, tb[3] + pad_b), (tb[0] - pad_b, tb[3] + pad_b)],
            layer=DIMS, style="thin", closed=True, owner=owner,
        ))
        tb = (tb[0] - pad_b, tb[1] - pad_b, tb[2] + pad_b, tb[3] + pad_b)
    if fai_nums:
        bx = mx + nx * (BALLOON_R + TS / 2.0 + 2.0)
        by = my + ny * (BALLOON_R + TS / 2.0 + 2.0)
        _draw_balloon_group(sheet, bx, by, fai_nums, cid_by_no or {}, owner)
    return tb


def _draw_angular_dim(
    sheet: Sheet,
    v: View,
    center_m: tuple[float, float],
    a0_deg: float,
    a1_deg: float,
    radius_m: float,
    *,
    label: str,
    owner: str,
    fai_nums: list[int] | None = None,
    cid_by_no: dict[int, str] | None = None,
    start_ext_m: tuple[float, float] = (10.0, 10.0),
    basic: bool = False,
) -> Rect:
    """Draw an ASME Y14.5 angular dimension arc between rays ``a0_deg`` and ``a1_deg`` from
    ``center_m`` with crisp radial extension lines, tangent arrows, and horizontal text."""
    if a1_deg < a0_deg:
        a0_deg, a1_deg = a1_deg, a0_deg
    c_s = v.s(*center_m)
    r_s = radius_m * v.scale
    # Radial extension lines along a0 and a1
    for ang_deg, r_start_m in ((a0_deg, start_ext_m[0]), (a1_deg, start_ext_m[1])):
        rad = math.radians(ang_deg)
        p0 = v.s(center_m[0] + r_start_m * math.cos(rad), center_m[1] + r_start_m * math.sin(rad))
        p1 = (c_s[0] + (r_s + EXT_OVER) * math.cos(rad), c_s[1] + (r_s + EXT_OVER) * math.sin(rad))
        sheet.add(Line(p0[0], p0[1], p1[0], p1[1], layer=DIMS, style="thin", owner=owner))

    # Dimension arc
    n_seg = max(16, int(abs(a1_deg - a0_deg)))
    pts = [
        (
            c_s[0] + r_s * math.cos(math.radians(a0_deg + (a1_deg - a0_deg) * k / n_seg)),
            c_s[1] + r_s * math.sin(math.radians(a0_deg + (a1_deg - a0_deg) * k / n_seg)),
        )
        for k in range(n_seg + 1)
    ]
    sheet.add(Poly(pts, layer=DIMS, style="thin", closed=False, owner=owner))
    # Tangent arrowheads at arc ends
    arc_len = r_s * math.radians(a1_deg - a0_deg)
    if arc_len >= 2.0 * ARROW + 3.0:
        sheet.add(arrowhead(pts[0], (pts[0][0] - pts[1][0], pts[0][1] - pts[1][1]), owner))
        sheet.add(arrowhead(pts[-1], (pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]), owner))
    else:
        sheet.add(arrowhead(pts[0], (pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]), owner))
        sheet.add(arrowhead(pts[-1], (pts[-2][0] - pts[-1][0], pts[-2][1] - pts[-1][1]), owner))

    # Place text cleanly outboard of arc — optionally offset below lower ray to clear view geometry
    mid_deg = 0.5 * (a0_deg + a1_deg)
    mid_rad = math.radians(mid_deg)
    if a1_deg - a0_deg < 22.0 and a0_deg < 0.0:
        # Extend arc smoothly below lower ray into open space below the horizontal arm
        ext_deg = a0_deg - 6.5
        n_ext = 6
        ext_pts = [
            (
                c_s[0] + r_s * math.cos(math.radians(a0_deg + (ext_deg - a0_deg) * k / n_ext)),
                c_s[1] + r_s * math.sin(math.radians(a0_deg + (ext_deg - a0_deg) * k / n_ext)),
            )
            for k in range(n_ext + 1)
        ]
        sheet.add(Poly(ext_pts, layer=DIMS, style="thin", closed=False, owner=owner))
        end_pt = ext_pts[-1]
        sh_end = (end_pt[0] + 4.0, end_pt[1])
        sheet.add(Line(end_pt[0], end_pt[1], sh_end[0], sh_end[1], layer=DIMS, style="thin", owner=owner))
        tx, ty = sh_end[0] + 1.4, sh_end[1]
        anchor = "start"
    else:
        tx = c_s[0] + (r_s + 3.0) * math.cos(mid_rad)
        ty = c_s[1] + (r_s + 3.0) * math.sin(mid_rad)
        anchor = "start" if math.cos(mid_rad) >= 0.0 else "end"
    t = Text(tx, ty, label, TS, layer=DIMS, anchor=anchor, owner=owner, kind="dim")
    sheet.add(t)
    tb = t.bbox()
    if basic:
        pad_b = 1.0
        sheet.add(Poly(
            [(tb[0] - pad_b, tb[1] - pad_b), (tb[2] + pad_b, tb[1] - pad_b),
             (tb[2] + pad_b, tb[3] + pad_b), (tb[0] - pad_b, tb[3] + pad_b)],
            layer=DIMS, style="thin", closed=True, owner=owner,
        ))
        tb = (tb[0] - pad_b, tb[1] - pad_b, tb[2] + pad_b, tb[3] + pad_b)
    if fai_nums:
        bw = _balloon_group_width(fai_nums)
        bx = (tb[2] + bw / 2.0 + 1.8) if anchor == "start" else (tb[0] - bw / 2.0 - 1.8)
        _draw_balloon_group(sheet, bx, ty, fai_nums, cid_by_no or {}, owner)
    return tb


def _draw_leader_callout(
    sheet: Sheet,
    tip_s: tuple[float, float],
    elbow_s: tuple[float, float],
    lines: list[str],
    *,
    owner: str,
    shoulder_len: float = 5.0,
    fai_nums: list[int] | None = None,
    cid_by_no: dict[int, str] | None = None,
    basic: bool = False,
) -> Rect:
    """ASME Y14.2 leader callout with arrowhead at ``tip_s``, shoulder at ``elbow_s``, and 3.5 mm text."""
    right = elbow_s[0] >= tip_s[0]
    sgn = 1.0 if right else -1.0
    sh_end = (elbow_s[0] + sgn * shoulder_len, elbow_s[1])
    sheet.add(Line(tip_s[0], tip_s[1], elbow_s[0], elbow_s[1], layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(elbow_s[0], elbow_s[1], sh_end[0], sh_end[1], layer=DIMS, style="thin", owner=owner))
    sheet.add(arrowhead(tip_s, (tip_s[0] - elbow_s[0], tip_s[1] - elbow_s[1]), owner))
    if not lines:
        return (sh_end[0], sh_end[1], sh_end[0], sh_end[1])
    tx = sh_end[0] + sgn * 1.4
    anchor = "start" if right else "end"
    pitch = 1.45 * TS
    boxes: list[Rect] = []
    for i, ln in enumerate(lines):
        t = Text(tx, sh_end[1] - i * pitch, ln, TS, layer=DIMS, anchor=anchor, owner=owner, kind="dim")
        sheet.add(t)
        boxes.append(t.bbox())
    bx0 = min(b[0] for b in boxes)
    by0 = min(b[1] for b in boxes)
    bx1 = max(b[2] for b in boxes)
    by1 = max(b[3] for b in boxes)
    if fai_nums:
        bw = _balloon_group_width(fai_nums)
        bcx = (boxes[0][2] + bw / 2.0 + 1.8) if right else (boxes[0][0] - bw / 2.0 - 1.8)
        _draw_balloon_group(sheet, bcx, sh_end[1], fai_nums, cid_by_no or {}, owner)
    return (bx0, by0, bx1, by1)


def _draw_datum_symbol(
    sheet: Sheet,
    tip_s: tuple[float, float],
    dir_s: tuple[float, float],
    stem_len: float,
    letter: str,
    owner: str,
) -> Rect:
    """ASME Y14.5-2018 Datum Feature Symbol: filled base triangle resting directly on the feature
    at ``tip_s``, thin stem along unit vector ``dir_s``, and boxed capital datum letter."""
    L = math.hypot(dir_s[0], dir_s[1]) or 1.0
    ux, uy = dir_s[0] / L, dir_s[1] / L
    px, py = -uy, ux  # tangent along surface
    tri_h = 2.6
    tri_half = 1.8
    b1 = (tip_s[0] - px * tri_half, tip_s[1] - py * tri_half)
    b2 = (tip_s[0] + px * tri_half, tip_s[1] + py * tri_half)
    apex = (tip_s[0] + ux * tri_h, tip_s[1] + uy * tri_h)
    sheet.add(Poly([b1, b2, apex], layer=DIMS, style="thin", closed=True, fill=True, owner=owner))

    box_h = 6.2
    box_w = 6.2
    end = (tip_s[0] + ux * stem_len, tip_s[1] + uy * stem_len)
    sheet.add(Line(apex[0], apex[1], end[0], end[1], layer=DIMS, style="thin", owner=owner))

    # Position datum box cleanly flush against the stem endpoint
    if abs(uy) >= abs(ux):
        cx = end[0]
        cy = end[1] + (box_h / 2.0 if uy > 0 else -box_h / 2.0)
    else:
        cy = end[1]
        cx = end[0] + (box_w / 2.0 if ux > 0 else -box_w / 2.0)
    x0, y0, x1, y1 = cx - box_w / 2.0, cy - box_h / 2.0, cx + box_w / 2.0, cy + box_h / 2.0
    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer=DIMS, style="thin", closed=True, owner=owner))
    sheet.add(Text(cx, cy, letter, TS, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
    return (x0, y0, x1, y1)


def _draw_profile_fcf(
    sheet: Sheet,
    tip_s: tuple[float, float],
    elbow_s: tuple[float, float],
    tol: str,
    datums: list[str],
    owner: str,
    *,
    all_around: bool = True,
    sub_note: str | None = None,
) -> Rect:
    """ASME Y14.5-2018 attached Profile-of-a-Surface Feature Control Frame with ``⌓`` symbol,
    explicit cell dividers, leader touching box edge (TOL-18 compliant), and optional
    all-around circle at the leader bend."""
    tol_s = str(tol or "").strip()
    clean_datums = [str(d or "").strip() for d in (datums or [])]
    if not tol_s or not clean_datums or any(not d for d in clean_datums):
        raise ValueError(f"Profile FCF requires non-empty tolerance and datums; got tol={tol!r}, datums={datums!r}")
    right = elbow_s[0] >= tip_s[0]
    sgn = 1.0 if right else -1.0
    cells = ["⌓", tol_s] + clean_datums
    cell_ws = [max(6.2, text_width(c, TS) + 3.0) for c in cells]
    box_h = 6.2
    tot_w = sum(cell_ws)
    sh_len = 5.0
    sh_end = (elbow_s[0] + sgn * sh_len, elbow_s[1])
    x0 = sh_end[0] if right else sh_end[0] - tot_w
    x1 = x0 + tot_w
    y0 = sh_end[1] - box_h / 2.0
    y1 = sh_end[1] + box_h / 2.0

    # Leader from tip to elbow to box edge (meets TOL-18 endpoint-on-border rule)
    sheet.add(Line(tip_s[0], tip_s[1], elbow_s[0], elbow_s[1], layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(elbow_s[0], elbow_s[1], sh_end[0], sh_end[1], layer=DIMS, style="thin", owner=owner))
    sheet.add(arrowhead(tip_s, (tip_s[0] - elbow_s[0], tip_s[1] - elbow_s[1]), owner))
    if all_around:
        sheet.add(Circle(elbow_s[0], elbow_s[1], 1.4, layer=DIMS, style="thin", owner=owner))

    # FCF rectangle and compartment walls
    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer=DIMS, style="thin", closed=True, owner=owner))
    cx = x0
    for idx, (c_txt, cw) in enumerate(zip(cells, cell_ws)):
        if idx > 0:
            sheet.add(Line(cx, y0, cx, y1, layer=DIMS, style="thin", owner=owner))
        sheet.add(Text(cx + cw / 2.0, sh_end[1], c_txt, TS, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
        cx += cw
    if sub_note:
        sheet.add(Text(x0, y0 - 2.8, sub_note, TS, layer=DIMS, anchor="start", owner=owner, kind="dim"))
        return (x0, y0 - 5.0, max(x1, x0 + text_width(sub_note, TS)), y1)
    return (x0, y0, x1, y1)


def _draw_notes(
    sheet: Sheet,
    x0: float,
    y_top: float,
    max_w: float,
    notes: list[tuple[str, list[int]]],
    cid_by_no: dict[int, str],
    *,
    fs: float = TS,
    line_pitch: float = 4.9,
) -> Rect:
    """Draw sequential numbered ``NOTES:`` block at ``fs`` (>= 3.5 mm) with clean word wrapping
    and optional FAI balloons parked right of the last/first line without overlap."""
    y = y_top - fs / 2.0
    sheet.add(Text(x0, y, "NOTES:", fs, layer=TEXT, anchor="start", bold=True, owner="notes", kind="note"))
    y_min = y - fs / 2.0
    x_max = x0 + text_width("NOTES:", fs, True)
    for idx, (raw, fai_nums) in enumerate(notes, start=1):
        prefix = f"{idx}. "
        indent = "     "
        reserve = (_balloon_group_width(fai_nums) + 4.0) if fai_nums else 0.0
        wrapped_all: list[str] = []
        for sub_i, para in enumerate(raw.split("\n")):
            p_lead = prefix if sub_i == 0 else indent
            words = para.strip().split()
            cur = p_lead
            line_idx = 0
            for wd in words:
                trial = (cur + wd) if cur.endswith(" ") else (cur + " " + wd)
                lim = max(12.0, max_w - (reserve if (sub_i == 0 and line_idx < 2) else 0.0))
                if text_width(trial, fs) > lim:
                    if cur.strip() and cur != p_lead:
                        wrapped_all.append(cur)
                        cur = indent + wd
                        line_idx += 1
                    else:
                        # Split overlong single token at character boundaries when it alone exceeds lim
                        piece = ""
                        for ch in wd:
                            if piece and text_width(indent + piece + ch, fs) > lim:
                                wrapped_all.append((cur if line_idx == 0 and not wrapped_all else indent) + piece)
                                line_idx += 1
                                piece = ch
                            else:
                                piece += ch
                        cur = indent + piece
                else:
                    cur = trial
            if cur.strip():
                wrapped_all.append(cur)
        if fai_nums and idx > 1:
            # Extra breathing room if balloon radius exceeds half line pitch
            y -= max(0.0, BALLOON_R - line_pitch / 2.0 + 0.6)
        first_y = None
        first_w = 0.0
        for li, ln in enumerate(wrapped_all):
            y -= line_pitch
            t = Text(x0, y, ln, fs, layer=TEXT, anchor="start", owner=f"note:{idx}", kind="note")
            sheet.add(t)
            w = text_width(ln, fs)
            x_max = max(x_max, x0 + w)
            if li == 0:
                first_y = y
                first_w = w
            elif li == 1 and fai_nums:
                first_w = max(first_w, w)
            y_min = min(y_min, y - fs / 2.0)
        if fai_nums and first_y is not None:
            bw = _balloon_group_width(fai_nums)
            bcx = x0 + first_w + bw / 2.0 + 2.4
            br = _draw_balloon_group(sheet, bcx, first_y, fai_nums, cid_by_no, f"note:{idx}")
            x_max = max(x_max, br[2])
            y_min = min(y_min, br[1])
            if len(wrapped_all) == 1:
                y -= max(0.0, BALLOON_R - line_pitch / 2.0 + 0.6)
    return (x0, y_min, x_max, y_top)


def _build_general_notes(extra_notes: list[tuple[str, list[int]]]) -> list[tuple[str, list[int]]]:
    """Prepend standard ASME Y14.5 units, general tolerance table, and deburr notes."""
    base: list[tuple[str, list[int]]] = [
        ("DIMENSIONS ARE IN MILLIMETERS. INTERPRET PER ASME Y14.5-2018.", []),
        ("\n".join(general_block_lines()), []),
        ("REMOVE ALL BURRS. BREAK SHARP EDGES 0.1-0.3 UNLESS OTHERWISE SPECIFIED.", []),
    ]
    return base + list(extra_notes)


def _record_dimensions(
    fai_chars: list[FaiCharacteristic],
    view_map: dict[int, str],
    note_balloons: set[int] | None = None,
) -> list[DrawingDimension]:
    dims: list[DrawingDimension] = []
    notes_set = note_balloons or set()
    for fc in fai_chars:
        tol_txt = f"±{fc.plus:g}" if abs(fc.plus - fc.minus) < 1e-9 else f"+{fc.plus:g}/-{fc.minus:g}"
        if fc.balloon in view_map:
            v_src = view_map[fc.balloon]
        elif fc.balloon in notes_set:
            v_src = "notes"
        else:
            v_src = "unmapped"
            _log.warning("FAI characteristic %s (balloon %d) not placed on any view or note", fc.char_id, fc.balloon)
        dims.append(
            DrawingDimension(
                characteristic_id=fc.char_id,
                view=v_src,
                text=f"{fc.description}: {fc.nominal:g} {tol_txt} {fc.unit}",
                balloon=fc.balloon,
            )
        )
    return dims


def _safe_machined_slug(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "").strip())
    cleaned = cleaned.replace("..", "_").strip("._-")
    return cleaned or fallback


def _safe_machined_export(
    sheet: Sheet,
    out_dir: str | Path,
    part_number: str,
    revision: str,
    title_str: str,
    meta: dict | None,
) -> tuple[str, str, str]:
    """Sanitize output paths against traversal and remove any partial outputs on write error."""
    out_resolved = Path(out_dir).resolve()
    out_resolved.mkdir(parents=True, exist_ok=True)
    safe_pn = _safe_machined_slug(part_number, "PART")
    safe_rev = _safe_machined_slug(revision, "A")
    stem = f"{safe_pn}_{safe_rev}"
    svg_p = (out_resolved / f"{stem}.svg").resolve()
    pdf_p = (out_resolved / f"{stem}.pdf").resolve()
    dxf_p = (out_resolved / f"{stem}.dxf").resolve()
    for p_out in (svg_p, pdf_p, dxf_p):
        if not p_out.is_relative_to(out_resolved):
            raise ValueError(f"Output path escapes output directory {out_resolved}: {p_out}")
    try:
        write_svg(sheet, str(svg_p))
        write_pdf(sheet, str(pdf_p), title=title_str, metadata=meta)
        write_dxf(sheet, str(dxf_p), metadata=meta)
    except Exception:
        for p_out in (svg_p, pdf_p, dxf_p):
            if p_out.exists():
                p_out.unlink()
        raise
    return str(svg_p), str(pdf_p), str(dxf_p)


def _finalize_machined_drawing(
    *,
    sheet: Sheet,
    part: PartInput,
    geo: PartGeometry,
    plan: InspectionPlan,
    size_name: str,
    drawn_views: list[str],
    dims: list[DrawingDimension],
    svg_p: str,
    pdf_p: str,
    dxf_p: str,
    estimates: dict[str, float],
    geom_ok: bool = True,
    extra_reasons: list[str] | None = None,
) -> Drawing:
    """Verify SVG/PDF/DXF outputs, FAI coverage, unmapped balloons, and drawing_lint checks."""
    reasons: list[str] = list(extra_reasons or [])
    out_ok = True
    try:
        svg_txt = Path(svg_p).read_text(encoding="utf-8")
        if "<svg" not in svg_txt:
            out_ok = False
            reasons.append("SVG invalid")
        raw_pdf = Path(pdf_p).read_bytes()
        if not raw_pdf.startswith(b"%PDF") or len(re.findall(rb"/Type\s*/Page\b", raw_pdf)) != 1:
            out_ok = False
            reasons.append("PDF is not a single-page document")
        if len(read_dxf_texts(dxf_p)) == 0:
            out_ok = False
            reasons.append("DXF contains no readable text entities")
    except Exception as exc:
        out_ok = False
        reasons.append(f"output re-read failed: {exc}")

    # Detect unmapped balloon tokens synthesized instead of valid characteristic IDs
    unmapped_tags = [
        el.tag.get("characteristic-id")
        for el in getattr(sheet, "prims", [])
        if getattr(el, "tag", None) and "UNMAPPED:" in str(el.tag.get("characteristic-id", ""))
    ]
    unmapped_dims = [d.characteristic_id for d in dims if d.view == "unmapped"]
    if unmapped_tags:
        reasons.append(f"unmapped balloon numbers present: {sorted(set(unmapped_tags))}")
    if unmapped_dims:
        reasons.append(f"unplaced FAI characteristics: {unmapped_dims}")

    # Check inspection plan characteristic coverage when plan carries characteristics
    plan_chars = list(getattr(plan, "characteristics", []) or [])
    dim_cids = {d.characteristic_id for d in dims if d.view != "unmapped"}
    all_texts = [t.s for t in sheet.texts()]
    missing_plan = [
        c.id for c in plan_chars
        if c.id not in dim_cids
        and (getattr(c, "nominal", None) is None or not any(f"{float(c.nominal):g}" in txt for txt in all_texts))
    ]
    if missing_plan:
        reasons.append("plan characteristics not matched: " + ", ".join(missing_plan))

    all_dim_ok = not unmapped_tags and not unmapped_dims and not missing_plan

    no_overlaps = True
    fits_sheet = True
    serious_count = 0
    try:
        from mfgr.drawing_lint import Severity, lint

        probe_dwg = Drawing(
            part_number=part.part_number,
            revision=part.revision,
            sheet=size_name,
            views=list(drawn_views),
            dimensions=dims,
            svg_path=svg_p,
            pdf_path=pdf_p,
            dxf_path=dxf_p,
        )
        lint_hits = lint(svg_p, meta=part, drawing=probe_dwg, geometry=geo)
        serious = [v for v in lint_hits if v.severity in (Severity.critical, Severity.major)]
        serious_count = len(serious)
        no_overlaps = not any(v.rule in ("LAY-02", "LAY-03", "LAY-04", "LAY-06") for v in serious)
        fits_sheet = not any(v.rule in ("LAY-01", "LAY-07", "LAY-09") for v in serious)
        if not no_overlaps:
            reasons.append("overlap or crossing detected by drawing linter")
        if not fits_sheet:
            reasons.append("sheet bounds or layout violation detected by drawing linter")
    except Exception as exc:
        _log.warning("machined drawing_lint check failed: %s", exc)
        fits_sheet = False
        reasons.append(f"drawing_lint error: {exc}")

    views_present = len(drawn_views) >= 2 and "iso" in drawn_views
    if not views_present:
        reasons.append("required drawing views missing")
    if not geom_ok and "geometry" not in " ".join(reasons).lower():
        reasons.append("geometry verification failed")

    checks = {
        "all_characteristics_dimensioned": all_dim_ok,
        "no_overlaps": no_overlaps,
        "fits_sheet": fits_sheet,
        "views_present": views_present,
        "outputs_valid": out_ok,
        "geometry_matches_features": geom_ok,
    }
    fail_n = sum(1 for ok in checks.values() if not ok)
    ready = all(checks.values()) and not reasons
    score = 1.0 if ready else round(max(0.1, 1.0 - 0.15 * max(fail_n, 1) - 0.02 * serious_count), 2)
    return Drawing(
        part_number=part.part_number,
        revision=part.revision,
        sheet=size_name,
        views=list(drawn_views),
        dimensions=dims,
        svg_path=svg_p,
        pdf_path=pdf_p,
        dxf_path=dxf_p,
        checks=checks,
        confidence=Confidence(score=score, ready=ready, reasons=reasons, estimates=estimates),
    )


def draft_machined_plate_drawing(
    part: PartInput,
    step_path: str,
    geo: PartGeometry,
    plan: InspectionPlan,
    out_dir: str,
    spec: MachinedPlateSpec,
    options: dict | None = None,
) -> Drawing:
    """Draft a precision CNC-machined flat plate / bellcrank / link sheet (2 ortho views + iso,
    smooth-edge HLR filtering, Datum A/B, aligned & angular center-to-center dims, boss radii,
    attached Profile-of-a-Surface FCF, Revision Block, and 1-to-1 FAI balloons)."""
    os.makedirs(out_dir, exist_ok=True)
    opts = dict(options or {})
    size_name = spec.sheet_size if spec.sheet_size in SHEETS_ISO else "A3"
    W, H = SHEETS_ISO[size_name]
    if spec.scale <= 0.0 or spec.iso_scale <= 0.0:
        raise ValueError(f"MachinedPlateSpec scales must be positive: scale={spec.scale}, iso_scale={spec.iso_scale}")
    s = spec.scale

    shape = _load_ocp_shape(step_path)
    # Primary plate orientation: X along length, Z vertical (thickness), Y in plan view
    A_vec = (1.0, 0.0, 0.0)
    V_vec = (0.0, 0.0, 1.0)
    v_top = project_view(shape, "top", A_vec, V_vec, hidden=False, smooth_angle_deg=15.0)
    v_front = project_view(shape, "front", A_vec, V_vec, hidden=True, smooth_angle_deg=15.0)
    v_iso = project_view(shape, "iso", A_vec, V_vec, hidden=False, smooth_angle_deg=15.0)

    # Setup title extra row (with EST mass tagging)
    extra = _resolve_title_extra(part, spec, opts)
    token = TITLE_EXTRA.set(extra)
    try:
        sheet = Sheet(W, H, size_name)
        draw_border(sheet)
        frame = frame_rect(sheet)
        tb = draw_title_block(
            sheet,
            part_number=part.part_number,
            revision=part.revision,
            description=part.description,
            material=part.material or "SEE NOTES",
            finish=_clean_finish(part.finish),
            scale=_scale_label(s),
            sheet_no="1 OF 1",
            date=spec.date or _dt.date.today().isoformat(),
            size=size_name,
            drawn_by=spec.drawn_by or str(opts.get("drawn_by") or ""),
        )
        rev_rect = None
        if spec.revisions:
            rev_rect = draw_revision_block(
                sheet,
                revisions=spec.revisions,
                frame=frame,
                width=min(148.0, 0.42 * (frame[2] - frame[0])),
                min_font_mm=2.50,
            )

        # Third-Angle Projection placement: Top Plan View directly above Front Edge View
        # (strictly aligned in X; >=18 mm clearance below top inner border for overall_x dim)
        top_w, top_h = v_top.size[0] * s, v_top.size[1] * s
        fr_h = v_front.size[1] * s
        ox = frame[0] + 32.0
        oy_front = 136.0
        oy_top = oy_front + fr_h + 38.0  # clear band between Plan & Front; keeps overall_x well inside top border

        v_top.scale, v_top.ox, v_top.oy = s, ox, oy_top
        v_front.scale, v_front.ox, v_front.oy = s, ox, oy_front

        # Isometric View: place cleanly in right column above Title Block, scaled strictly within bay
        iso_avail_x0 = ox + top_w + 32.0
        iso_avail_x1 = frame[2] - 8.0
        iso_avail_y0 = tb[3] + 16.0
        iso_avail_y1 = oy_top - 14.0
        avail_w = max(20.0, iso_avail_x1 - iso_avail_x0)
        avail_h = max(20.0, iso_avail_y1 - iso_avail_y0)
        iw, ih = max(1e-6, v_iso.size[0]), max(1e-6, v_iso.size[1])
        iso_s = spec.iso_scale
        extra_reasons: list[str] = []
        if iw * iso_s > avail_w or ih * iso_s > avail_h:
            fitted = None
            for cand in (2.0, 1.0, 0.5, 0.25, 0.2, 0.1, 0.05, 0.02, 0.01):
                if cand <= spec.iso_scale and iw * cand <= avail_w and ih * cand <= avail_h:
                    fitted = cand
                    break
            if fitted is not None:
                iso_s = fitted
            else:
                iso_s = max(0.01, min(avail_w / iw, avail_h / ih))
                if iw * iso_s > avail_w + 1e-3 or ih * iso_s > avail_h + 1e-3:
                    extra_reasons.append("iso_view_overflows_bay")
        v_iso.scale = iso_s
        v_iso.ox = (iso_avail_x0 + iso_avail_x1) / 2.0 - iw * iso_s / 2.0
        v_iso.oy = iso_avail_y0 + 4.0

        # Render projected geometry
        _draw_view_geometry(sheet, v_top, hidden=False)
        _draw_view_geometry(sheet, v_front, hidden=True)
        _draw_view_geometry(sheet, v_iso, hidden=False)
        ir = v_iso.sheet_rect()
        sheet.add(
            Text(
                (ir[0] + ir[2]) / 2.0,
                ir[1] - 6.0,
                f"ISOMETRIC VIEW  SCALE {_scale_label(iso_s)}",
                TS,
                layer=TEXT,
                anchor="middle",
                owner="label",
                kind="label",
            )
        )

        # Centermarks for all visible circles in Top View & bore centerlines in Front View
        for c in v_top.circles:
            if c.visible:
                _draw_centermark(sheet, v_top, c.cx, c.cy, c.r, owner="cl:top")
                # Corresponding vertical bore centerline in Front View
                sx, _ = v_front.s(c.cx, 0.0)
                fy0, fy1 = v_front.sheet_rect()[1], v_front.sheet_rect()[3]
                sheet.add(Line(sx, fy0 - 2.2, sx, fy1 + 2.2, layer=CENTER, style="center", owner="cl:front"))

        cid_by_no = _char_id_map(spec.fai_chars)
        top_r = v_top.sheet_rect()
        front_r = v_front.sheet_rect()
        view_map: dict[int, str] = {}

        # Subtle center-axis chain lines between pivot origin and other pin centers in Plan View
        if len(spec.hole_labels) >= 2:
            p_piv0 = spec.pivot_origin
            for name, p_end in spec.hole_labels.items():
                if math.hypot(p_end[0] - p_piv0[0], p_end[1] - p_piv0[1]) < 1e-3:
                    continue
                s0, s1 = v_top.s(*p_piv0), v_top.s(*p_end)
                sheet.add(Line(s0[0], s0[1], s1[0], s1[1], layer=CENTER, style="center", owner=f"cl:axis:{name}"))

        # Pivot center labels positioned clearly clear of leaders and centermarks
        label_offsets = {
            "A": (-6.5, 6.0),
            "K": (-6.5, 5.5),
            "H": (-7.5, -3.5),
            "P1": (-7.5, 6.5),
            "P2": (-7.5, 6.0),
            "P3": (-8.0, -4.0),
        }
        for lbl, (mx, my) in spec.hole_labels.items():
            px, py = v_top.s(mx, my)
            dx_l, dy_l = label_offsets.get(lbl, (5.0, 5.0))
            sheet.add(Text(px + dx_l, py + dy_l, lbl, TS, layer=DIMS, anchor="middle", bold=True, owner=f"lbl:{lbl}", kind="dim"))

        # Pin-to-pin center dimensions (horizontal & aligned)
        for idx, sp in enumerate(spec.pin_spans):
            p1_s = v_top.s(*sp["p1"])
            p2_s = v_top.s(*sp["p2"])
            fais = list(sp.get("fai") or [])
            for fn in fais:
                view_map[fn] = "top"
            if sp.get("mode") == "aligned":
                _draw_aligned_dim(
                    sheet,
                    p1_s,
                    p2_s,
                    offset_mm=float(sp.get("offset_mm", 21.0)),
                    label=sp["label"],
                    owner=f"dim:pin:{idx}",
                    side_sign=float(sp.get("side_sign", -1.0)),
                    gap1=float(sp.get("gap1", 8.0)),
                    gap2=float(sp.get("gap2", 8.0)),
                    fai_nums=fais,
                    cid_by_no=cid_by_no,
                    basic=bool(sp.get("basic", False)),
                )
            else:
                row_off = float(sp.get("offset_mm", 12.0))
                dim_y = (top_r[3] + row_off) if sp.get("side", "top") == "top" else (top_r[1] - row_off)
                _draw_linear_dim(
                    sheet,
                    p1_s,
                    p2_s,
                    orient="h",
                    dim_pos=dim_y,
                    label=sp["label"],
                    owner=f"dim:pin:{idx}",
                    fai_nums=fais,
                    cid_by_no=cid_by_no,
                    gap1=float(sp.get("gap1", 7.0)),
                    gap2=float(sp.get("gap2", 7.0)),
                    balloon_side=sp.get("balloon_side", "right"),
                    basic=bool(sp.get("basic", False)),
                )

        # Overall length (top row 2), overall width (left of Plan), thickness (left of Front)
        if spec.overall_x:
            lbl_x, fai_x = spec.overall_x
            for fn in fai_x:
                view_map[fn] = "top"
            # Leftmost point on R9 boss & rightmost point on R7 boss
            p_l = v_top.s(v_top.bbox[0], 0.0)
            p_r = v_top.s(v_top.bbox[2], 0.0)
            _draw_linear_dim(
                sheet,
                p_l,
                p_r,
                orient="h",
                dim_pos=top_r[3] + 27.0,
                label=lbl_x,
                owner="dim:ovx",
                fai_nums=fai_x,
                cid_by_no=cid_by_no,
                gap1=1.5,
                gap2=1.5,
                balloon_side="right",
            )
        if spec.overall_y:
            lbl_y, fai_y = spec.overall_y
            for fn in fai_y:
                view_map[fn] = "top"
            ovy_anchor_x = spec.hole_labels["H"][0] if "H" in spec.hole_labels else 0.5 * (v_top.bbox[0] + v_top.bbox[2])
            p_b = v_top.s(ovy_anchor_x, v_top.bbox[1])
            p_t = v_top.s(0.0, v_top.bbox[3])
            _draw_linear_dim(
                sheet,
                p_b,
                p_t,
                orient="v",
                dim_pos=top_r[0] - 11.0,
                label=lbl_y,
                owner="dim:ovy",
                fai_nums=fai_y,
                cid_by_no=cid_by_no,
                gap1=1.5,
                gap2=1.5,
                balloon_side="left",
            )
        if spec.thickness_z:
            lbl_z, fai_z = spec.thickness_z
            for fn in fai_z:
                view_map[fn] = "front"
            p_zb = (front_r[0], front_r[1])
            p_zt = (front_r[0], front_r[3])
            _draw_linear_dim(
                sheet,
                p_zb,
                p_zt,
                orient="v",
                dim_pos=front_r[0] - 11.0,
                label=lbl_z,
                owner="dim:thk",
                fai_nums=fai_z,
                cid_by_no=cid_by_no,
                gap1=1.5,
                gap2=1.5,
                balloon_side="left",
            )

        # Arm width dimension (right of Plan View, extension lines starting cleanly right of boss)
        if spec.arm_width:
            aw = spec.arm_width
            pa1 = v_top.s(float(aw["x_model"]), float(aw["y1"]))
            pa2 = v_top.s(float(aw["x_model"]), float(aw["y2"]))
            ext_gap = max(1.5, (top_r[2] - pa1[0]) + 1.5)
            _draw_linear_dim(
                sheet,
                pa1,
                pa2,
                orient="v",
                dim_pos=top_r[2] + 11.0,
                label=str(aw["label"]),
                owner="dim:armw",
                gap1=ext_gap,
                gap2=ext_gap,
            )

        # Angular dimensions (e.g., horn angle 13.45 deg +/-0.2 deg)
        for idx, ad in enumerate(spec.angle_dims):
            fais = list(ad.get("fai") or [])
            for fn in fais:
                view_map[fn] = "top"
            _draw_angular_dim(
                sheet,
                v_top,
                tuple(ad["center"]),
                float(ad["a0_deg"]),
                float(ad["a1_deg"]),
                float(ad["radius_model"]),
                label=str(ad["label"]),
                owner=f"ang:{idx}",
                fai_nums=fais,
                cid_by_no=cid_by_no,
                start_ext_m=tuple(ad.get("start_ext_m", (42.0, 42.0))),
                basic=bool(ad.get("basic", False)),
            )

        # Hole callout (3X Ø6.0 H7 (+0.012/-0.000) REAM THRU) pointing cleanly down-right from Knee bore K
        # into open space above Isometric View and strictly below arm width '14' with zero crossings
        if spec.hole_callout:
            hx, hy = spec.hole_callout_target
            hr = spec.hole_callout_radius
            ang = math.radians(-50.0)
            tip = v_top.s(hx + hr * math.cos(ang), hy + hr * math.sin(ang))
            elbow = (top_r[2] + 20.0, top_r[1] - 4.0)
            lines = spec.hole_callout.split("\n")
            for fn in spec.hole_callout_fai:
                view_map[fn] = "top"
            _draw_leader_callout(
                sheet,
                tip,
                elbow,
                lines,
                owner="call:holes",
                shoulder_len=5.0,
                fai_nums=spec.hole_callout_fai,
                cid_by_no=cid_by_no,
            )

        # Concentric boss radii callouts (R9, R7, R6)
        for idx, br in enumerate(spec.boss_radii):
            cx, cy = br["center"]
            rr = float(br["radius"])
            ang = math.radians(float(br["angle_deg"]))
            tip = v_top.s(cx + rr * math.cos(ang), cy + rr * math.sin(ang))
            len_s = float(br.get("leader_mm", 13.0))
            elbow = (tip[0] + len_s * math.cos(ang), tip[1] + len_s * math.sin(ang))
            _draw_leader_callout(
                sheet,
                tip,
                elbow,
                [str(br["label"])],
                owner=f"call:rad:{idx}",
                shoulder_len=4.0,
            )

        # Datum A on primary flat face (bottom of Front View)
        da_tip = ((front_r[0] + front_r[2]) / 2.0, front_r[1])
        _draw_datum_symbol(sheet, da_tip, (0.0, -1.0), stem_len=6.5, letter=spec.primary_datum, owner="datum:A")

        # Datum B directly on Pivot bore A (0, 0) in Plan View: leader to bore circle + horizontal
        # shoulder with datum triangle base resting flush on shoulder per ASME Y14.5-2018 §6.3.2
        p_piv = spec.pivot_origin
        piv_r = spec.hole_callout_radius
        ang_b = math.radians(-135.0)
        db_tip = v_top.s(p_piv[0] + piv_r * math.cos(ang_b), p_piv[1] + piv_r * math.sin(ang_b))
        db_elbow = (db_tip[0] + 13.5 * math.cos(ang_b), db_tip[1] + 13.5 * math.sin(ang_b))
        db_sh_end = (db_elbow[0] - 8.5, db_elbow[1])
        sheet.add(Line(db_tip[0], db_tip[1], db_elbow[0], db_elbow[1], layer=DIMS, style="thin", owner="datum:B"))
        sheet.add(Line(db_elbow[0], db_elbow[1], db_sh_end[0], db_sh_end[1], layer=DIMS, style="thin", owner="datum:B"))
        sheet.add(arrowhead(db_tip, (-math.cos(ang_b), -math.sin(ang_b)), "datum:B"))
        db_tri_base = ((db_elbow[0] + db_sh_end[0]) / 2.0, db_elbow[1])
        _draw_datum_symbol(sheet, db_tri_base, (0.0, -1.0), stem_len=4.8, letter=spec.pivot_datum, owner="datum:B")

        # Optional tertiary Datum C on secondary clocking bore (e.g. P2)
        if spec.tertiary_datum and spec.tertiary_origin is not None:
            p_ter = spec.tertiary_origin
            ang_c = math.radians(-115.0)
            dc_tip = v_top.s(p_ter[0] + piv_r * math.cos(ang_c), p_ter[1] + piv_r * math.sin(ang_c))
            dc_elbow = (dc_tip[0] + 12.0 * math.cos(ang_c), dc_tip[1] + 12.0 * math.sin(ang_c))
            dc_sh_end = (dc_elbow[0] - 8.5, dc_elbow[1])
            sheet.add(Line(dc_tip[0], dc_tip[1], dc_elbow[0], dc_elbow[1], layer=DIMS, style="thin", owner="datum:C"))
            sheet.add(Line(dc_elbow[0], dc_elbow[1], dc_sh_end[0], dc_sh_end[1], layer=DIMS, style="thin", owner="datum:C"))
            sheet.add(arrowhead(dc_tip, (-math.cos(ang_c), -math.sin(ang_c)), "datum:C"))
            dc_tri_base = ((dc_elbow[0] + dc_sh_end[0]) / 2.0, dc_elbow[1])
            _draw_datum_symbol(sheet, dc_tri_base, (0.0, -1.0), stem_len=4.8, letter=spec.tertiary_datum, owner="datum:C")

        # Attached Profile-of-a-Surface FCF on outer contour
        if spec.profile_fcf:
            pf = spec.profile_fcf
            pt_tip = v_top.s(*pf["target_model"])
            pt_elbow = (pt_tip[0] + float(pf.get("dx_mm", 8.0)), pt_tip[1] + float(pf.get("dy_mm", -16.0)))
            _draw_profile_fcf(
                sheet,
                pt_tip,
                pt_elbow,
                str(pf["tol"]),
                list(pf.get("datums") or [spec.primary_datum, spec.pivot_datum]),
                owner="fcf:profile",
                all_around=bool(pf.get("all_around", True)),
                sub_note=pf.get("sub_note"),
            )

        # Optional Mode-1 feature callouts (e.g. integral stop lug, secondary arm width)
        for idx, ec in enumerate(spec.extra_callouts):
            etip = v_top.s(*ec["target_model"])
            eelbow = (etip[0] + float(ec.get("dx_mm", 10.0)), etip[1] + float(ec.get("dy_mm", 10.0)))
            _draw_leader_callout(
                sheet,
                etip,
                eelbow,
                list(ec["lines"]),
                owner=f"call:extra:{idx}",
                shoulder_len=float(ec.get("shoulder_len", 5.0)),
            )

        # Notes block in bottom-left clear space (x in [14, 224], y below Front View / Datum A)
        all_notes = _build_general_notes(spec.notes)
        _draw_notes(
            sheet,
            x0=frame[0] + 4.5,
            y_top=oy_front - 14.5,
            max_w=tb[0] - frame[0] - 11.0,
            notes=all_notes,
            cid_by_no=cid_by_no,
            fs=TS,
            line_pitch=4.45,
        )
        note_balloons = {fn for _, fais in all_notes for fn in fais}
        meta = opts.get("metadata")
        svg_p, pdf_p, dxf_p = _safe_machined_export(
            sheet, out_dir, part.part_number, part.revision, f"{part.part_number} rev {part.revision}", meta
        )
        dims = _record_dimensions(spec.fai_chars, view_map, note_balloons=note_balloons)
        return _finalize_machined_drawing(
            sheet=sheet,
            part=part,
            geo=geo,
            plan=plan,
            size_name=size_name,
            drawn_views=["top", "front", "iso"],
            dims=dims,
            svg_p=svg_p,
            pdf_p=pdf_p,
            dxf_p=dxf_p,
            estimates={"scale": s, "iso_scale": iso_s},
            geom_ok=bool(v_top.visible and v_front.visible),
            extra_reasons=extra_reasons,
        )
    finally:
        TITLE_EXTRA.reset(token)


def _resolve_tube_bore_r(v_right: View, spec: MachinedTubeSpec) -> float | None:
    """Resolve inner bore radius cleanly from spec or qualifying right-view circles without negative fallback."""
    od_r = v_right.size[0] / 2.0
    if spec.tube_id_mm is not None and spec.tube_id_mm > 0.0:
        cand = float(spec.tube_id_mm) / 2.0
        if 0.0 < cand < od_r - 0.02:
            return cand
    qualifying = [float(c.r) for c in v_right.circles if 0.05 < float(c.r) < od_r - 0.1]
    return max(qualifying) if qualifying else None


def draft_machined_tube_drawing(
    part: PartInput,
    step_path: str,
    geo: PartGeometry,
    plan: InspectionPlan,
    out_dir: str,
    spec: MachinedTubeSpec,
    options: dict | None = None,
) -> Drawing:
    """Draft a precision tubular link / weldment check-print sheet: full axial ``SECTION A-A``,
    End View with cutting plane ``A-A``, enlarged ``DETAIL B`` wall section (5:1), Isometric View,
    ASME Y14.35 Revision Block, honest upstream CAD hold disclosures, and 1-to-1 FAI balloons."""
    os.makedirs(out_dir, exist_ok=True)
    opts = dict(options or {})
    size_name = spec.sheet_size if spec.sheet_size in SHEETS_ISO else "A3"
    W, H = SHEETS_ISO[size_name]
    if spec.scale <= 0.0 or spec.iso_scale <= 0.0 or spec.detail_scale <= 0.0:
        raise ValueError(
            f"MachinedTubeSpec scales must be positive: scale={spec.scale}, "
            f"iso_scale={spec.iso_scale}, detail_scale={spec.detail_scale}"
        )
    s = spec.scale

    shape = _load_ocp_shape(step_path)
    # Orient primary axis along the tube's longest bbox dimension (supports X-, Y-, or Z-aligned CAD)
    dims = (
        abs(geo.bbox.max.x - geo.bbox.min.x),
        abs(geo.bbox.max.y - geo.bbox.min.y),
        abs(geo.bbox.max.z - geo.bbox.min.z),
    )
    if dims[2] >= dims[0] and dims[2] >= dims[1]:
        A_vec, V_vec = (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)
    elif dims[1] >= dims[0]:
        A_vec, V_vec = (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
    else:
        A_vec, V_vec = (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)
    v_front_raw = project_view(shape, "front", A_vec, V_vec, hidden=True, smooth_angle_deg=15.0)
    v_sec = section_view(shape, "front", A_vec, V_vec, depth=0.0, frame_of=v_front_raw)
    sec_derived = v_sec is not None
    if not sec_derived:
        v_sec = v_front_raw
    v_top_plan = project_view(shape, "top", A_vec, V_vec, hidden=True, smooth_angle_deg=15.0) if spec.add_plan_view else None
    v_right = project_view(shape, "right", A_vec, V_vec, hidden=bool(spec.add_plan_view), smooth_angle_deg=15.0)
    v_iso = project_view(shape, "iso", A_vec, V_vec, hidden=False, smooth_angle_deg=15.0)

    extra = _resolve_title_extra(part, spec, opts)
    token = TITLE_EXTRA.set(extra)
    try:
        sheet = Sheet(W, H, size_name)
        draw_border(sheet)
        frame = frame_rect(sheet)
        tb = draw_title_block(
            sheet,
            part_number=part.part_number,
            revision=part.revision,
            description=part.description,
            material=part.material or "SEE NOTES",
            finish=_clean_finish(part.finish),
            scale=_scale_label(s),
            sheet_no="1 OF 1",
            date=spec.date or _dt.date.today().isoformat(),
            size=size_name,
            drawn_by=spec.drawn_by or str(opts.get("drawn_by") or ""),
        )
        rev_rect = None
        if spec.revisions:
            rev_rect = draw_revision_block(
                sheet,
                revisions=spec.revisions,
                frame=frame,
                width=min(176.0, 0.46 * (frame[2] - frame[0])),
                min_font_mm=2.50,
            )

        # Third-Angle alignment: SECTION A-A (left) & End View (right) share exact Y band
        bad_tube_spec = (spec.tube_od_mm is not None or spec.tube_id_mm is not None) and not (
            spec.tube_od_mm is not None
            and spec.tube_id_mm is not None
            and float(spec.tube_od_mm) > float(spec.tube_id_mm) > 0.0
        )
        is_weldment = (
            spec.tube_od_mm is not None
            and spec.tube_id_mm is not None
            and float(spec.tube_od_mm) > float(spec.tube_id_mm) > 0.0
        )
        sec_w = v_sec.size[0] * s
        sec_h = v_sec.size[1] * s
        ox_sec = frame[0] + (48.0 if is_weldment else 44.0)
        oy_sec = 162.0 if v_top_plan is not None else 198.0
        ox_right = ox_sec + sec_w + (64.0 if is_weldment else 54.0)

        v_sec.scale, v_sec.ox, v_sec.oy = s, ox_sec, oy_sec
        v_right.scale, v_right.ox, v_right.oy = s, ox_right, oy_sec

        if v_top_plan is not None:
            v_top_plan.scale = s
            v_top_plan.ox = ox_sec
            v_top_plan.oy = oy_sec + sec_h + 30.0

        # Isometric View placement & scale clamped cleanly inside available sheet region
        iw, ih = max(1e-6, v_iso.size[0]), max(1e-6, v_iso.size[1])
        iso_s = spec.iso_scale
        extra_reasons: list[str] = []
        if v_top_plan is not None:
            iso_x0 = ox_right + v_right.size[0] * s + 16.0
            iso_x1 = frame[2] - 8.0
            iso_y0 = oy_sec + sec_h + 14.0
            iso_y1 = (rev_rect[1] - 8.0) if rev_rect is not None else (frame[3] - 8.0)
            if iso_x1 - iso_x0 < 50.0:
                iso_x0 = frame[0] + 18.0
                iso_x1 = ox_sec + sec_w * 0.45
                iso_y0 = v_top_plan.oy + v_top_plan.size[1] * s + 14.0
                iso_y1 = frame[3] - 6.0
        else:
            iso_x0, iso_x1 = frame[0] + 16.0, (rev_rect[0] - 12.0) if rev_rect is not None else (frame[2] - 16.0)
            iso_y0, iso_y1 = oy_sec + sec_h + 12.0, frame[3] - 6.0
        avail_w = max(20.0, iso_x1 - iso_x0)
        avail_h = max(20.0, iso_y1 - iso_y0)
        if iw * iso_s > avail_w or ih * iso_s > avail_h:
            fitted_iso = None
            for cand in (2.0, 1.0, 0.5, 0.25, 0.2, 0.1, 0.05, 0.02, 0.01):
                if cand <= spec.iso_scale and iw * cand <= avail_w and ih * cand <= avail_h:
                    fitted_iso = cand
                    break
            if fitted_iso is not None:
                iso_s = fitted_iso
            else:
                iso_s = max(0.01, min(avail_w / iw, avail_h / ih))
                if iw * iso_s > avail_w + 1e-3 or ih * iso_s > avail_h + 1e-3:
                    extra_reasons.append("iso_view_overflows_bay")
        v_iso.scale = iso_s
        v_iso.ox = (iso_x0 + iso_x1) / 2.0 - iw * iso_s / 2.0
        v_iso.oy = (iso_y0 + iso_y1) / 2.0 - ih * iso_s / 2.0 + 3.0

        # Enlarged DETAIL view only when Section cut succeeded cleanly
        import copy

        draw_detail = bool(sec_derived and not bad_tube_spec)
        det_s = spec.detail_scale
        det_center_x = tb[0] + 108.0
        det_center_y = tb[3] + 44.0
        mid_x_m = (v_sec.bbox[0] + v_sec.bbox[2]) / 2.0
        mid_y_m = (v_sec.bbox[1] + v_sec.bbox[3]) / 2.0
        det_cx_m = mid_x_m
        det_cy_m = mid_y_m
        det_r_m = 4.6
        det_r_s = det_r_m * det_s
        v_det = None
        if draw_detail:
            v_det = copy.copy(v_sec)
            v_det.name = "detail_b"
            if is_weldment:
                det_cx_m = mid_x_m
                det_cy_m = mid_y_m + 0.5 * (float(spec.tube_od_mm) / 2.0 + float(spec.tube_id_mm) / 2.0)
                det_r_m = 4.2
            else:
                det_cx_m = v_sec.bbox[2] - 3.0
                det_cy_m = mid_y_m + v_sec.size[1] * 0.42
                det_r_m = 4.6
            det_r_s = det_r_m * det_s
            v_det.bbox = (det_cx_m - det_r_m, det_cy_m - det_r_m, det_cx_m + det_r_m, det_cy_m + det_r_m)
            v_det.scale = det_s
            v_det.ox = det_center_x - det_r_s
            v_det.oy = det_center_y - det_r_s

        # Render views
        _draw_view_geometry(sheet, v_sec, hidden=not sec_derived)
        if v_top_plan is not None:
            _draw_view_geometry(sheet, v_top_plan, hidden=True)
        _draw_view_geometry(sheet, v_right, hidden=bool(spec.add_plan_view))
        _draw_view_geometry(sheet, v_iso, hidden=False)
        if v_det is not None:
            _draw_view_geometry(sheet, v_det, hidden=False, clip=(det_cx_m, det_cy_m, det_r_m))

        sec_r = v_sec.sheet_rect()
        right_r = v_right.sheet_rect()
        iso_r = v_iso.sheet_rect()

        # Centerline through SECTION/FRONT, Plan View, and End View
        ym_sec = (sec_r[1] + sec_r[3]) / 2.0
        sheet.add(Line(sec_r[0] - 2.5, ym_sec, sec_r[2] + 3.5, ym_sec, layer=CENTER, style="center", owner="cl:sec"))
        if v_top_plan is not None:
            top_r = v_top_plan.sheet_rect()
            ym_top = (top_r[1] + top_r[3]) / 2.0
            sheet.add(Line(top_r[0] - 2.5, ym_top, top_r[2] + 3.5, ym_top, layer=CENTER, style="center", owner="cl:top"))
            for c in v_top_plan.circles:
                if c.visible:
                    _draw_centermark(sheet, v_top_plan, c.cx, c.cy, c.r, owner="cl:top_bore")
        rcx = (v_right.bbox[0] + v_right.bbox[2]) / 2.0
        rcy = (v_right.bbox[1] + v_right.bbox[3]) / 2.0
        _draw_centermark(sheet, v_right, rcx, rcy, v_right.size[0] / 2.0, owner="cl:right")

        # Cutting plane + Detail callout only when genuine section cut was derived
        sec_ltr = "C" if (is_weldment and spec.add_weldment_datums) else "A"
        det_ltr = "D" if (is_weldment and spec.add_weldment_datums) else "B"
        if sec_derived:
            cpx = (right_r[0] + right_r[2]) / 2.0
            for sgn, edge_y in ((1.0, right_r[3]), (-1.0, right_r[1])):
                oy_cp = edge_y + sgn * (12.0 if (is_weldment and sgn > 0) else 5.5)
                iy_cp = edge_y + sgn * 1.5
                sheet.add(Line(cpx, oy_cp, cpx, iy_cp, layer=VISIBLE, style="border", owner=f"cut:{sec_ltr}"))
                ax_cp = cpx - 7.0
                sheet.add(Line(cpx, oy_cp, ax_cp, oy_cp, layer=DIMS, style="thin", owner=f"cut:{sec_ltr}"))
                sheet.add(arrowhead((ax_cp, oy_cp), (-1.0, 0.0), f"cut:{sec_ltr}", length=ARROW, width=1.0))
                sheet.add(Text(ax_cp - 3.5, oy_cp, sec_ltr, TS, layer=DIMS, anchor="middle", bold=True, owner=f"cut:{sec_ltr}", kind="label"))

        if draw_detail:
            db_c = v_sec.s(det_cx_m, det_cy_m)
            db_rs = det_r_m * s
            sheet.add(Circle(db_c[0], db_c[1], db_rs, layer=DIMS, style="thin", owner=f"det:{det_ltr}"))
            sheet.add(Text(db_c[0] + db_rs + 3.5, db_c[1] + db_rs + 2.5, det_ltr, TS, layer=DIMS, anchor="middle", bold=True, owner=f"det:{det_ltr}", kind="label"))

        # View captions (honest caption when section is not derived)
        if v_top_plan is not None and iso_r[0] < ox_right:
            sheet.add(Text((iso_r[0] + iso_r[2]) / 2.0, iso_r[3] + 4.5, f"ISOMETRIC VIEW  SCALE {_scale_label(iso_s)}",
                           TS, layer=TEXT, anchor="middle", owner="label", kind="label"))
        else:
            sheet.add(Text((iso_r[0] + iso_r[2]) / 2.0, iso_r[1] - 5.5, f"ISOMETRIC VIEW  SCALE {_scale_label(iso_s)}",
                           TS, layer=TEXT, anchor="middle", owner="label", kind="label"))
        sec_caption = (
            f"SECTION {sec_ltr}-{sec_ltr}"
            if sec_derived
            else f"FRONT VIEW (SECTION NOT DERIVED)  SCALE {_scale_label(s)}"
        )
        sheet.add(Text((sec_r[0] + sec_r[2]) / 2.0, sec_r[1] - (27.0 if is_weldment else 28.0), sec_caption,
                       TS, layer=TEXT, anchor="middle", owner="label", kind="label"))
        if v_top_plan is not None:
            top_r = v_top_plan.sheet_rect()
            sheet.add(Text((top_r[0] + top_r[2]) / 2.0, top_r[1] - 6.0, f"TOP PLAN VIEW  SCALE {_scale_label(s)}",
                           TS, layer=TEXT, anchor="middle", owner="label", kind="label"))
        if draw_detail:
            sheet.add(Text(det_center_x, det_center_y - det_r_s - 6.0, f"DETAIL {det_ltr}  SCALE {_scale_label(det_s)}",
                           TS, layer=TEXT, anchor="middle", owner="label", kind="label"))

        cid_by_no = _char_id_map(spec.fai_chars)
        view_map: dict[int, str] = {}
        sec_view_key = f"section_{sec_ltr.lower()}" if sec_derived else "front"
        det_view_key = f"detail_{det_ltr.lower()}"
        valid_bore = True

        if bad_tube_spec:
            extra_reasons.append("invalid tube_od_mm / tube_id_mm specification (require 0 < ID < OD)")
        elif not sec_derived:
            extra_reasons.append("section cut failed; suppressed SECTION and DETAIL wall callouts")

        if is_weldment and not bad_tube_spec:
            od_r_m = float(spec.tube_od_mm) / 2.0
            id_r_m = float(spec.tube_id_mm) / 2.0
            eff_pin_span = (
                float(spec.pin_span_mm)
                if (spec.pin_span_mm is not None and float(spec.pin_span_mm) > 0.0)
                else DEFAULT_PIN_SPAN_MM
            )
            exp_half = (eff_pin_span - DEFAULT_CLEVIS_LENGTH_ALLOWANCE_MM) / 2.0
            for fn in spec.od_fai:
                view_map[fn] = sec_view_key
            for fn in spec.id_fai:
                view_map[fn] = sec_view_key
            for fn in spec.length_fai:
                view_map[fn] = sec_view_key
            # Depict true machined weld sockets inside both clevises on SECTION C-C (matches Note 5)
            if spec.socket_depth_mm and spec.socket_depth_mm > 0.0:
                sd = float(spec.socket_depth_mm)
                for sgn_s in (-1.0, 1.0):
                    x_j0 = mid_x_m + sgn_s * exp_half
                    x_j1 = mid_x_m + sgn_s * (exp_half + sd)
                    for r_wall, sty in ((od_r_m, "visible"), (id_r_m, "visible")):
                        for sy_s in (-1.0, 1.0):
                            pa = v_sec.s(x_j0, mid_y_m + sy_s * r_wall)
                            pb = v_sec.s(x_j1, mid_y_m + sy_s * r_wall)
                            sheet.add(Line(pa[0], pa[1], pb[0], pb[1], layer=VISIBLE, style=sty, owner="geom:socket"))
                    # Socket bottom wall vertical closure + clear white interior over section hatch
                    p_tl = v_sec.s(min(x_j0, x_j1), mid_y_m + id_r_m)
                    p_br = v_sec.s(max(x_j0, x_j1), mid_y_m - id_r_m)
                    sheet.add(Poly(
                        [(p_tl[0], p_br[1]), (p_br[0], p_br[1]), (p_br[0], p_tl[1]), (p_tl[0], p_tl[1])],
                        layer=VISIBLE, style="thin", closed=True, fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner="geom:socket_fill",
                    ))
                    p_b0 = v_sec.s(x_j1, mid_y_m - od_r_m)
                    p_b1 = v_sec.s(x_j1, mid_y_m + od_r_m)
                    sheet.add(Line(p_b0[0], p_b0[1], p_b1[0], p_b1[1], layer=VISIBLE, style="visible", owner="geom:socket"))
                # Dimension socket depth cleanly below right socket, shifted right clear of pin-span extension line
                ps0 = v_sec.s(mid_x_m + exp_half, mid_y_m - od_r_m)
                ps1 = v_sec.s(mid_x_m + exp_half + sd, mid_y_m - od_r_m)
                _draw_linear_dim(
                    sheet, ps0, ps1, orient="h", dim_pos=sec_r[1] - 5.5,
                    label=f"2X {sd:g} SOCKET", owner="dim:socket", gap1=1.5, gap2=1.5, text_offset_along=22.0,
                )
            # Tube OD dimension cleanly on LEFT of SECTION C-C (zero overlap with clevis width!)
            y_od0 = ym_sec - od_r_m * s
            y_od1 = ym_sec + od_r_m * s
            if spec.od_label:
                _draw_linear_dim(
                    sheet,
                    (sec_r[0], y_od0),
                    (sec_r[0], y_od1),
                    orient="v",
                    dim_pos=sec_r[0] - 11.0,
                    label=spec.od_label,
                    owner="dim:od",
                    gap1=2.0,
                    gap2=2.0,
                )
            # Clevis outer width (16.0 ±0.2) cleanly LEFT of End View (clear of cutting plane & Tube OD!)
            if spec.clevis_outer_w_mm is not None:
                _draw_linear_dim(
                    sheet,
                    (right_r[0], right_r[1]),
                    (right_r[0], right_r[3]),
                    orient="v",
                    dim_pos=right_r[0] - 10.0,
                    label=f"{spec.clevis_outer_w_mm:.1f} ±0.2",
                    owner="dim:clevis_w",
                    gap1=1.5,
                    gap2=1.5,
                )
            # Clevis slot depth cleanly BELOW left clevis (100% clear of left weld symbol arrow above!)
            if spec.clevis_slot_depth_mm is not None:
                p_sd0 = (sec_r[0], sec_r[1])
                p_sd1 = v_sec.s(v_sec.bbox[0] + float(spec.clevis_slot_depth_mm), v_sec.bbox[1])
                _draw_linear_dim(
                    sheet, p_sd0, p_sd1, orient="h", dim_pos=sec_r[1] - 5.5,
                    label=f"2X {spec.clevis_slot_depth_mm:.1f} SLOT DEEP", owner="dim:slot_depth", gap1=1.5, gap2=1.5, text_offset_along=14.0,
                )
            # Tube ID dimension attached accurately to tube inner bore walls, cleanly right of right clevis
            y_id0 = ym_sec - id_r_m * s
            y_id1 = ym_sec + id_r_m * s
            if spec.id_label:
                _draw_linear_dim(
                    sheet,
                    (sec_r[2], y_id0),
                    (sec_r[2], y_id1),
                    orient="v",
                    dim_pos=sec_r[2] + 9.0,
                    label=spec.id_label,
                    owner="dim:id",
                    gap1=2.0,
                    gap2=2.0,
                )
            # Clevis slot & cheeks on End View (right of right view, outboard text clear of End View)
            if spec.clevis_slot_mm is not None:
                y_sl0 = ym_sec - (spec.clevis_slot_mm / 2.0) * s
                y_sl1 = ym_sec + (spec.clevis_slot_mm / 2.0) * s
                _draw_linear_dim(
                    sheet,
                    (right_r[2], y_sl0),
                    (right_r[2], y_sl1),
                    orient="v",
                    dim_pos=right_r[2] + 9.0,
                    label=f"{spec.clevis_slot_mm:.1f} +0.2/-0.0 SLOT",
                    owner="dim:slot",
                    gap1=1.5,
                    gap2=1.5,
                )
            if spec.clevis_cheek_mm is not None:
                y_ck0 = right_r[3] - spec.clevis_cheek_mm * s
                _draw_linear_dim(
                    sheet,
                    (right_r[2], y_ck0),
                    (right_r[2], right_r[3]),
                    orient="v",
                    dim_pos=right_r[2] + 9.0,
                    label=f"2X {spec.clevis_cheek_mm:.1f} CHEEK",
                    owner="dim:cheek",
                    gap1=1.5,
                    gap2=1.5,
                    text_offset_along=5.5,
                )
            # Pin-to-pin span anchored EXACTLY on the two pin centers (boxed BASIC when pin_span_basic=True)
            if spec.pin_span_mm is not None:
                px_l = v_sec.s(mid_x_m - spec.pin_span_mm / 2.0, v_sec.bbox[1])
                px_r = v_sec.s(mid_x_m + spec.pin_span_mm / 2.0, v_sec.bbox[1])
                _draw_linear_dim(
                    sheet,
                    px_l,
                    px_r,
                    orient="h",
                    dim_pos=sec_r[1] - 11.5,
                    label=spec.length_label or f"{spec.pin_span_mm:.2f}",
                    owner="dim:pin_span",
                    gap1=1.5,
                    gap2=1.5,
                    basic=bool(spec.pin_span_basic),
                )
            if spec.oal_label:
                _draw_linear_dim(
                    sheet,
                    (sec_r[0], sec_r[1]),
                    (sec_r[2], sec_r[1]),
                    orient="h",
                    dim_pos=sec_r[1] - 21.0,
                    label=spec.oal_label,
                    owner="dim:oal",
                    gap1=1.5,
                    gap2=1.5,
                )
            # Plan view callouts: 2X Ø6.000 H7 bores, R7.0, 14.0 width, Datum B, Position FCF
            if v_top_plan is not None:
                top_r = v_top_plan.sheet_rect()
                pin_x_l = mid_x_m - eff_pin_span / 2.0
                pin_x_r = mid_x_m + eff_pin_span / 2.0
                pin_y_m = (v_top_plan.bbox[1] + v_top_plan.bbox[3]) / 2.0
                if spec.clevis_width_label:
                    _draw_linear_dim(
                        sheet,
                        (top_r[0], top_r[1]),
                        (top_r[0], top_r[3]),
                        orient="v",
                        dim_pos=top_r[0] - 9.0,
                        label=spec.clevis_width_label,
                        owner="dim:clevis_plan_w",
                        gap1=1.5,
                        gap2=1.5,
                    )
                if spec.clevis_bore_label:
                    tip_b = v_top_plan.s(pin_x_r + 3.0 * math.cos(math.radians(45)), pin_y_m + 3.0 * math.sin(math.radians(45)))
                    elb_b = (top_r[2] + 10.0, top_r[3] + 8.0)
                    _draw_leader_callout(
                        sheet, tip_b, elb_b, spec.clevis_bore_label.split("\n"),
                        owner="call:clevis_bores", shoulder_len=5.0,
                    )
                if spec.tube_cut_label:
                    # Exposed tube span cleanly above Plan View
                    p_t1 = v_top_plan.s(mid_x_m - exp_half, v_top_plan.bbox[3])
                    p_t2 = v_top_plan.s(mid_x_m + exp_half, v_top_plan.bbox[3])
                    _draw_linear_dim(
                        sheet, p_t1, p_t2, orient="h", dim_pos=top_r[3] + 11.0,
                        label=spec.tube_cut_label, owner="dim:tube_exposed", gap1=1.5, gap2=1.5,
                    )
                # Weldment Datums A (clevis slot centerplane) & B (left pin bore)
                if spec.add_weldment_datums:
                    _draw_datum_symbol(sheet, ((right_r[0] + right_r[2]) / 2.0, right_r[1]), (0.0, -1.0),
                                       stem_len=6.0, letter="A", owner="datum:A")
                    db_tip = v_top_plan.s(pin_x_l, pin_y_m + 3.0)
                    db_elb = (db_tip[0] - 8.0, top_r[3] + 8.0)
                    db_sh = (db_elb[0] - 8.0, db_elb[1])
                    sheet.add(Line(db_tip[0], db_tip[1], db_elb[0], db_elb[1], layer=DIMS, style="thin", owner="datum:B"))
                    sheet.add(Line(db_elb[0], db_elb[1], db_sh[0], db_sh[1], layer=DIMS, style="thin", owner="datum:B"))
                    sheet.add(arrowhead(db_tip, (0.5, -0.866), "datum:B"))
                    _draw_datum_symbol(sheet, ((db_elb[0] + db_sh[0]) / 2.0, db_elb[1]), (0.0, 1.0),
                                       stem_len=4.5, letter="B", owner="datum:B")
            # AWS A2.4 circumferential fillet weld symbols at BOTH tube-to-clevis junctions on SECTION C-C
            if spec.weld_leg_mm is not None:
                for wi, sgn_w in enumerate((-1.0, 1.0)):
                    wtip = v_sec.s(mid_x_m + sgn_w * exp_half, mid_y_m + od_r_m)
                    welb = (wtip[0] + sgn_w * 8.0, sec_r[3] + 14.0)
                    wref = (welb[0] + sgn_w * 26.0, welb[1])
                    sheet.add(Line(wtip[0], wtip[1], welb[0], welb[1], layer=DIMS, style="thin", owner=f"weld:{wi}"))
                    sheet.add(Line(welb[0], welb[1], wref[0], wref[1], layer=DIMS, style="thin", owner=f"weld:{wi}"))
                    dv = (wtip[0] - welb[0], wtip[1] - welb[1])
                    dl = max(math.hypot(*dv), 1e-6)
                    sheet.add(arrowhead(wtip, (dv[0] / dl, dv[1] / dl), f"weld:{wi}"))
                    # All-around circle at knee per AWS A2.4
                    sheet.add(Circle(welb[0], welb[1], 1.6, layer=DIMS, style="thin", owner=f"weld:{wi}"))
                    # Fillet weld triangle below reference line (arrow side) + leg size + GTAW tail on BOTH
                    xm_w = (welb[0] + wref[0]) / 2.0
                    sheet.add(Poly([(xm_w - 1.5, welb[1]), (xm_w - 1.5, welb[1] - 3.2), (xm_w + 1.8, welb[1])],
                                   layer=DIMS, style="thin", closed=True, owner=f"weld:{wi}"))
                    sheet.add(Text(xm_w - 4.2, welb[1] - 2.0, f"{spec.weld_leg_mm:g}", TS,
                                   layer=DIMS, anchor="end", owner=f"weld:{wi}", kind="dim"))
                    sheet.add(Line(wref[0], wref[1], wref[0] + sgn_w * 3.0, wref[1] + 2.6, layer=DIMS, style="thin", owner=f"weld:{wi}"))
                    sheet.add(Line(wref[0], wref[1], wref[0] + sgn_w * 3.0, wref[1] - 2.6, layer=DIMS, style="thin", owner=f"weld:{wi}"))
                    sheet.add(Text(wref[0] + sgn_w * 3.8, wref[1], "GTAW/ER70S-2", TS,
                                   layer=DIMS, anchor="start" if sgn_w > 0 else "end", owner=f"weld:{wi}", kind="dim"))
            # Accurate 4:1 wall thickness inside DETAIL B anchored directly on tube ID/OD walls!
            if draw_detail and v_det is not None and spec.wall_label:
                pw_in = v_det.s(det_cx_m, mid_y_m + id_r_m)
                pw_out = v_det.s(det_cx_m, mid_y_m + od_r_m)
                _draw_linear_dim(
                    sheet,
                    pw_in,
                    pw_out,
                    orient="v",
                    dim_pos=det_center_x + det_r_s + 8.0,
                    label=spec.wall_label,
                    owner="dim:wall",
                    gap1=2.0,
                    gap2=2.0,
                )
        elif not bad_tube_spec:
            # Plain-tube dimensioning with safe bore radius resolution
            bore_r = _resolve_tube_bore_r(v_right, spec)
            if spec.od_label:
                for fn in spec.od_fai:
                    view_map[fn] = sec_view_key
                _draw_linear_dim(
                    sheet,
                    (sec_r[0], sec_r[1]),
                    (sec_r[0], sec_r[3]),
                    orient="v",
                    dim_pos=sec_r[0] - 13.0,
                    label=spec.od_label,
                    owner="dim:od",
                    fai_nums=spec.od_fai,
                    cid_by_no=cid_by_no,
                    balloon_side="left",
                )
            if spec.id_label:
                if bore_r is not None:
                    for fn in spec.id_fai:
                        view_map[fn] = sec_view_key
                    y_b0 = ym_sec - bore_r * s
                    y_b1 = ym_sec + bore_r * s
                    _draw_linear_dim(
                        sheet,
                        (sec_r[2], y_b0),
                        (sec_r[2], y_b1),
                        orient="v",
                        dim_pos=sec_r[2] + 14.0,
                        label=spec.id_label,
                        owner="dim:id",
                        fai_nums=spec.id_fai,
                        cid_by_no=cid_by_no,
                        gap1=1.5,
                        gap2=1.5,
                    )
                else:
                    valid_bore = False
                    extra_reasons.append("no qualifying inner bore circle for ID dimension")
            if spec.length_label:
                for fn in spec.length_fai:
                    view_map[fn] = sec_view_key
                _draw_linear_dim(
                    sheet,
                    (sec_r[0], sec_r[1]),
                    (sec_r[2], sec_r[1]),
                    orient="h",
                    dim_pos=sec_r[1] - 12.0,
                    label=spec.length_label,
                    owner="dim:len",
                    fai_nums=spec.length_fai,
                    cid_by_no=cid_by_no,
                    balloon_side="right",
                )
            if draw_detail and v_det is not None and spec.wall_label:
                if bore_r is not None:
                    od_r = v_right.size[0] / 2.0
                    pw_in = v_det.s(v_sec.bbox[2], bore_r)
                    pw_out = v_det.s(v_sec.bbox[2], od_r)
                    _draw_linear_dim(
                        sheet,
                        pw_in,
                        pw_out,
                        orient="v",
                        dim_pos=det_center_x + det_r_s + 8.0,
                        label=spec.wall_label,
                        owner="dim:wall",
                        gap1=2.0,
                        gap2=2.0,
                    )
                else:
                    valid_bore = False
                    extra_reasons.append("no qualifying inner bore circle for wall thickness dimension")

        # Notes block in generous bottom-left zone (include hold disclosure if section or tube spec failed)
        extra_note_rows = list(spec.notes)
        if bad_tube_spec:
            extra_note_rows.append(("HOLD: INVALID TUBE OD/ID SPECIFICATION ON THIS REV.", []))
        elif not sec_derived:
            extra_note_rows.append(("HOLD: SECTION NOT DERIVED — DO NOT RELEASE.", []))
        all_notes = _build_general_notes(extra_note_rows)
        _draw_notes(
            sheet,
            x0=frame[0] + 4.5,
            y_top=oy_sec - (33.0 if is_weldment else 34.0),
            max_w=tb[0] - frame[0] - 11.0,
            notes=all_notes,
            cid_by_no=cid_by_no,
            fs=TS,
            line_pitch=4.25 if is_weldment else 4.55,
        )
        note_balloons = {fn for _, fais in all_notes for fn in fais}
        meta = opts.get("metadata")
        svg_p, pdf_p, dxf_p = _safe_machined_export(
            sheet, out_dir, part.part_number, part.revision, f"{part.part_number} rev {part.revision}", meta
        )
        drawn_views = [sec_view_key, "right"]
        if v_top_plan is not None:
            drawn_views.append("top_plan")
        if draw_detail:
            drawn_views.append(det_view_key)
        drawn_views.append("iso")
        dims = _record_dimensions(spec.fai_chars, view_map, note_balloons=note_balloons)
        return _finalize_machined_drawing(
            sheet=sheet,
            part=part,
            geo=geo,
            plan=plan,
            size_name=size_name,
            drawn_views=drawn_views,
            dims=dims,
            svg_p=svg_p,
            pdf_p=pdf_p,
            dxf_p=dxf_p,
            estimates={"scale": s, "iso_scale": iso_s, "detail_scale": det_s},
            geom_ok=bool(sec_derived and not bad_tube_spec and valid_bore),
            extra_reasons=extra_reasons,
        )
    finally:
        TITLE_EXTRA.reset(token)


__all__ = [
    "FaiCharacteristic",
    "MachinedPlateSpec",
    "MachinedTubeSpec",
    "draft_machined_plate_drawing",
    "draft_machined_tube_drawing",
    "load_fai_csv",
]
