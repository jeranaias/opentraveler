"""View-scale rule (largest view >= 40% of sheet width), automatic sheet/scale selection,
and broken views for long slender parts (ASME Y14.3 / ISO 128-34).

Shared by part drawings, general arrangements, nest layouts and wire harness formboards so
every scaled sheet obeys one standard ISO 5455 scale table and one legibility rule.
"""

from __future__ import annotations

import math
import os
import re
import uuid
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Literal, Sequence

from mfgr.model import ShopConfig

from . import titleblock as tb
from .export import write_dxf, write_pdf, write_svg
from .sheet import (CENTER, DIMS, HIDDEN, VISIBLE, Line, Poly, Sheet, Text, arrowhead, text_width)
from .views import View, ViewCircle

#: ISO A-series landscape sheets (width, height) in mm
ISO_SHEETS: dict[str, tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A0": (1189.0, 841.0),
}

ALL_SHEETS: dict[str, tuple[float, float]] = {
    **ISO_SHEETS,
    "A": (279.4, 215.9),
    "B": (431.8, 279.4),
    "C": (558.8, 431.8),
    "D": (863.6, 558.8),
}

#: ISO 5455 standard drawing scales (enlargement, full, reduction)
STANDARD_SCALES: list[float] = [20.0, 10.0, 5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01, 0.005]

#: View-scale rule: the largest principal view must span at least 40% of sheet width.
MIN_VIEW_WIDTH_SHARE: float = 0.40

#: Parts whose length-to-height ratio meets or exceeds this qualify for a broken view
#: when drawn unbroken they would become illegible or overshoot the sheet.
DEFAULT_BREAK_ASPECT: float = 6.0
MIN_READABLE_SECTION_MM: float = 12.0


def scale_label(s: float) -> str:
    """Format a scale factor as an ISO 5455 ratio string (e.g. '2:1', '1:1', '1:5')."""
    if s <= 0:
        return "NTS"
    f = Fraction(s).limit_denominator(1000)
    if f >= 1:
        return f"{f.numerator}:{f.denominator}" if f.denominator != 1 else f"{f.numerator}:1"
    inv = 1.0 / s
    txt = f"{inv:.2f}".rstrip("0").rstrip(".")
    return f"1:{txt}"


@dataclass(frozen=True)
class BreakSpan:
    """One removed uniform-cross-section span [start, end] in model-view coordinates."""

    start: float
    end: float

    @property
    def length(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass
class BreakSpec:
    """Broken-view definition along one axis of a view."""

    axis: Literal["x", "y"] = "x"
    spans: list[BreakSpan] = field(default_factory=list)
    gap_mm: float = 6.0  # gap between broken halves on the printed sheet (mm)
    style: Literal["zigzag", "scurve"] = "zigzag"  # zigzag (prismatic) or scurve (cylindrical)
    full_length: float | None = None  # true unbroken model span along `axis` (mm)

    @property
    def removed_length(self) -> float:
        return sum(s.length for s in self.spans)


@dataclass
class ScaleChoice:
    """Result of automatic sheet/scale (and optional broken-view) selection."""

    sheet_size: str
    sheet_mm: tuple[float, float]
    scale: float
    scale_text: str
    largest_view_width_mm: float
    width_share: float
    meets_width_rule: bool
    broken: BreakSpec | None = None
    note: str = ""
    tried: list[dict] = field(default_factory=list)


def _layout_extents(views: dict[str, tuple[float, float]], layout: str, scale: float,
                    view_gap: float) -> tuple[float, float, float]:
    """Return (group_w_mm, group_h_mm, largest_view_w_mm) on the sheet."""
    if not views:
        return 0.0, 0.0, 0.0
    if layout == "three_view":
        wf, hf = views.get("front", next(iter(views.values())))
        wt, ht = views.get("top", (wf, 0.0))
        wr, hr = views.get("right", (0.0, hf))
        main_w = max(wf, wt)
        has_top = "top" in views and ht > 0
        has_right = "right" in views and wr > 0
        gw = main_w * scale + (view_gap + wr * scale if has_right else 0.0)
        gh = max(hf, hr) * scale + (view_gap + ht * scale if has_top else 0.0)
        largest_w = max(w for w, _ in views.values()) * scale
        return gw, gh, largest_w
    # single-view layout
    w, h = next(iter(views.values()))
    return w * scale, h * scale, w * scale


def choose_sheet_and_scale(
    views: dict[str, tuple[float, float]] | tuple[float, float],
    *,
    layout: Literal["single", "three_view"] = "single",
    requested_sheet: str = "A3",
    candidate_sheets: Sequence[str] | None = None,
    scales: Sequence[float] = STANDARD_SCALES,
    min_width_share: float = MIN_VIEW_WIDTH_SHARE,
    max_width_share: float = 0.88,
    frame_margin: float = tb.MARGIN,
    reserve_right: float = 0.0,
    reserve_bottom: float = 0.0,
    title_block_w: float = tb.TB_W,
    title_block_h: float = tb.TB_H,
    band_x: float = 34.0,
    band_y: float = 34.0,
    view_gap: float = 20.0,
    allow_break: bool = False,
    break_aspect_ratio: float = DEFAULT_BREAK_ASPECT,
    break_style: Literal["zigzag", "scurve"] = "zigzag",
    break_keep_ends: float | None = None,
    min_section_mm: float = MIN_READABLE_SECTION_MM,
    units: str | None = None,
) -> ScaleChoice:
    """Choose ISO sheet size and ISO 5455 standard scale meeting the view-scale rule.

    The largest principal view must span at least ``min_width_share`` (default 40%) of the
    sheet width while every view and its annotation bands fit inside the frame and clear the
    title block. For long slender parts (when ``allow_break=True``), computes a broken-view
    plan when unbroken scaling would make the cross-section illegible or fail to fit cleanly.
    """
    vmap: dict[str, tuple[float, float]] = (
        {"main": views} if isinstance(views, tuple) else dict(views)
    )
    norm_requested = requested_sheet if requested_sheet in ALL_SHEETS else "A3"
    if not vmap:
        W, H = ALL_SHEETS[norm_requested]
        note = "no views supplied"
        if norm_requested != requested_sheet:
            note = f"no views supplied; normalized unknown requested_sheet {requested_sheet!r} to {norm_requested}"
        return ScaleChoice(norm_requested, (W, H), 1.0, "1:1", 0.0, 0.0, False, note=note)

    tried: list[dict] = []
    if (units or "").strip().lower() in ("in", "inch", "inches"):
        default_sheets = ["A", "B", "C", "D"]
    else:
        default_sheets = ["A4", "A3", "A2", "A1", "A0"]

    if candidate_sheets is not None:
        sheets = []
        for sz in candidate_sheets:
            if sz in ALL_SHEETS:
                if sz not in sheets:
                    sheets.append(sz)
            else:
                tried.append({"sheet": sz, "scale": None, "fits": False, "width_share": 0.0,
                              "meets_width_rule": False, "broken": False, "error": "unknown sheet size"})
        if not sheets:
            sheets = list(default_sheets)
    else:
        sheets = list(default_sheets)
    if norm_requested in ALL_SHEETS and norm_requested not in sheets:
        sheets.insert(0, norm_requested)
        if (units or "").strip().lower() in ("mm", "in", "inch", "inches"):
            tried.append({
                "sheet": norm_requested,
                "scale": None,
                "fits": False,
                "width_share": 0.0,
                "meets_width_rule": False,
                "broken": False,
                "note": f"honored explicit requested_sheet {norm_requested!r} across unit family {units!r}",
            })

    ordered_scales = sorted(set(scales), reverse=True)
    valid_unbroken: list[ScaleChoice] = []
    fit_unbroken: list[ScaleChoice] = []

    def _fits_sheet(W: float, H: float, gw: float, gh: float) -> bool:
        inner_w = W - 2 * frame_margin
        inner_h = H - 2 * frame_margin
        need_w = gw + band_x + reserve_right
        need_h = gh + band_y + reserve_bottom
        if need_w > inner_w + 1e-6 or need_h > inner_h + 1e-6:
            return False
        # When reserve_right doesn't already keep views clear of the title block column,
        # require the group to fit either left of the title block or above it.
        if reserve_right < title_block_w - 1e-6 and reserve_bottom < title_block_h - 1e-6:
            clear_left = gw + band_x <= inner_w - title_block_w - 4.0
            clear_above = gh + band_y <= inner_h - title_block_h - 6.0
            if not (clear_left or clear_above):
                return False
        return True

    for size in [sz for sz in sheets if sz in ALL_SHEETS]:
        W, H = ALL_SHEETS[size]
        for s in ordered_scales:
            gw, gh, lw = _layout_extents(vmap, layout, s, view_gap)
            fits = _fits_sheet(W, H, gw, gh)
            share = lw / W if W > 0 else 0.0
            meets = fits and share >= min_width_share - 1e-9
            tried.append({"sheet": size, "scale": s, "fits": fits, "width_share": round(share, 4),
                          "meets_width_rule": meets, "broken": False})
            if fits:
                sc = ScaleChoice(size, (W, H), s, scale_label(s), lw, share, meets,
                                 broken=None, tried=list(tried))
                fit_unbroken.append(sc)
                if meets:
                    valid_unbroken.append(sc)

    # Determine whether the main view is long & slender enough to benefit from a broken view.
    main_w, main_h = max(vmap.values(), key=lambda wh: wh[0])
    aspect = main_w / max(main_h, 1e-6)

    def _pick_unbroken(pool: list[ScaleChoice]) -> ScaleChoice:
        # Prefer candidates comfortably under max_width_share, requested sheet (when valid),
        # smaller sheet sizes (so small parts move to A4 instead of wasting A2), and larger scales.
        sheet_rank = {sz: i for i, sz in enumerate(sheets)}

        def key(c: ScaleChoice):
            over = c.width_share > max_width_share + 1e-9
            return (
                not c.meets_width_rule,
                over,
                c.sheet_size != norm_requested,
                sheet_rank.get(c.sheet_size, 99),
                -c.scale,
                -c.width_share,
            )

        return min(pool, key=key)

    best_unbroken = _pick_unbroken(valid_unbroken) if valid_unbroken else (
        _pick_unbroken(fit_unbroken) if fit_unbroken else None
    )

    # Evaluate broken view when allowed and either:
    #  - unbroken view does not meet 40% width rule / does not fit, OR
    #  - part is genuinely slender (aspect >= break_aspect_ratio) and its drawn cross-section height
    #    at the best unbroken scale is below MIN_READABLE_SECTION_MM.
    need_break = False
    if allow_break and aspect >= break_aspect_ratio:
        if best_unbroken is None or not best_unbroken.meets_width_rule:
            need_break = True
        elif main_h * best_unbroken.scale < min_section_mm:
            need_break = True

    if need_break:
        broken_choice = _choose_broken(
            vmap, layout=layout, sheets=sheets, requested_sheet=requested_sheet, scales=ordered_scales,
            min_width_share=min_width_share, max_width_share=max_width_share,
            frame_margin=frame_margin, reserve_right=reserve_right, reserve_bottom=reserve_bottom,
            title_block_w=title_block_w, title_block_h=title_block_h,
            band_x=band_x, band_y=band_y, view_gap=view_gap,
            break_style=break_style, break_keep_ends=break_keep_ends,
            min_section_mm=min_section_mm, fits_fn=_fits_sheet, tried=tried,
        )
        if broken_choice is not None:
            return broken_choice

    if best_unbroken is not None:
        if not best_unbroken.meets_width_rule:
            best_unbroken.note = (
                f"largest fitting ISO 5455 scale ({best_unbroken.scale_text} on {best_unbroken.sheet_size}) "
                f"spans {100 * best_unbroken.width_share:.1f}% of sheet width "
                f"(target >= {100 * min_width_share:.0f}%)"
            )
        return best_unbroken

    # Extreme fallback: smallest scale on largest candidate sheet
    last_size = sheets[-1]
    W, H = ALL_SHEETS[last_size]
    s = ordered_scales[-1]
    _, _, lw = _layout_extents(vmap, layout, s, view_gap)
    return ScaleChoice(last_size, (W, H), s, scale_label(s), lw, lw / W, lw / W >= min_width_share,
                       note="fallback to smallest scale on largest candidate sheet", tried=list(tried))


def _choose_broken(
    vmap: dict[str, tuple[float, float]], *, layout: str, sheets: list[str], requested_sheet: str,
    scales: list[float], min_width_share: float, max_width_share: float,
    frame_margin: float, reserve_right: float, reserve_bottom: float,
    title_block_w: float, title_block_h: float, band_x: float, band_y: float, view_gap: float,
    break_style: Literal["zigzag", "scurve"], break_keep_ends: float | None, min_section_mm: float,
    fits_fn, tried: list[dict],
) -> ScaleChoice | None:
    """Find the best (sheet, scale, BreakSpec) for a long slender part."""
    main_key, (main_w, main_h) = max(vmap.items(), key=lambda kv: kv[1][0])
    gap_mm = 6.0
    cands: list[ScaleChoice] = []
    sheet_rank = {sz: i for i, sz in enumerate(sheets)}
    norm_req = requested_sheet if requested_sheet in ALL_SHEETS else "A3"

    for size in [sz for sz in sheets if sz in ALL_SHEETS]:
        W, H = ALL_SHEETS[size]
        # Target drawn width of the broken longitudinal view: 52% of sheet width (safely >= 40%)
        target_drawn_w = max(min_width_share + 0.12, 0.52) * W
        max_drawn_w = min(max_width_share * W, W - 2 * frame_margin - reserve_right - band_x - 20.0)
        for s in scales:
            # Skip scales where the cross-section is still tiny or absurdly huge
            sec_h = main_h * s
            if sec_h < min_section_mm * 0.75:
                continue
            wr = vmap["right"][0] * s if (layout == "three_view" and "right" in vmap) else 0.0
            avail_long = max_drawn_w - (view_gap + wr if wr > 0 else 0.0)
            if avail_long < min_width_share * W:
                continue
            # Full unbroken length must exceed available space (otherwise no break needed at this scale)
            if main_w * s <= avail_long:
                continue
            drawn_w = min(target_drawn_w, avail_long)
            # Retained model length on each end
            keep_model_total = max((drawn_w - gap_mm) / s, 0.0)
            min_end = break_keep_ends if break_keep_ends is not None else min(main_w * 0.12, 60.0)
            if keep_model_total < 2.0 * min_end or keep_model_total >= main_w * 0.85:
                continue
            end_len = keep_model_total / 2.0
            span = BreakSpan(round(end_len, 2), round(main_w - end_len, 2))
            if span.length <= 0:
                continue
            broken_w_model = max(main_w - span.length + gap_mm / s, 1e-6)
            short_vmap = {
                k: (
                    (broken_w_model, h)
                    if (k == main_key or (k in ("front", "top", "main") and abs(w - main_w) <= 1e-6))
                    else (w, h)
                )
                for k, (w, h) in vmap.items()
            }
            gw, gh, lw = _layout_extents(short_vmap, layout, s, view_gap)
            fits = fits_fn(W, H, gw, gh)
            share = lw / W
            meets = fits and share >= min_width_share - 1e-9
            tried.append({"sheet": size, "scale": s, "fits": fits, "width_share": round(share, 4),
                          "meets_width_rule": meets, "broken": True})
            if meets:
                spec = BreakSpec(axis="x", spans=[span], gap_mm=gap_mm, style=break_style, full_length=main_w)
                cands.append(ScaleChoice(
                    size, (W, H), s, scale_label(s), lw, share, True, broken=spec,
                    note=f"broken view removes {span.length:g} mm uniform span to draw at {scale_label(s)} "
                         f"({100 * share:.1f}% of {size} width)",
                    tried=list(tried),
                ))
    if not cands:
        return None
    # Prefer requested sheet, smaller sheet size, and largest readable scale (avoiding gigantic > 2:1 unless tiny)
    return min(cands, key=lambda c: (
        c.sheet_size != norm_req,
        sheet_rank.get(c.sheet_size, 99),
        c.scale > 2.0,
        -c.scale,
    ))


# ---------------------------------------------------------------- Broken Views (ASME Y14.3 / ISO 128-34)


@dataclass
class BrokenView:
    """A View whose uniform middle span(s) have been collapsed across break gap(s).

    ``view`` holds the clipped, shifted geometry ready for normal rendering; ``spec`` records
    the removed spans and full unbroken length so overall dimensions keep the true value.
    """

    view: View
    spec: BreakSpec
    scale: float
    # Per break gap, in compressed view coordinates: (cut_lo, cut_hi, cross_lo, cross_hi)
    gap_bands: list[tuple[float, float, float, float]] = field(default_factory=list)

    def map_coord(self, u: float) -> float:
        """Map an unbroken model-view coordinate along ``spec.axis`` to compressed coords."""
        gap_model = self.spec.gap_mm / max(self.scale, 1e-9)
        shift = 0.0
        for sp in self.spec.spans:
            if u >= sp.end:
                shift += sp.length - gap_model
            elif u > sp.start:
                # Inside removed span: clamp to gap centre
                return sp.start - shift + gap_model / 2.0
        return u - shift

    def s(self, x: float, y: float) -> tuple[float, float]:
        """Map unbroken model-view (x, y) to sheet (sx, sy)."""
        if self.spec.axis == "x":
            return self.view.s(self.map_coord(x), y)
        return self.view.s(x, self.map_coord(y))


def detect_break_spans(
    view: View,
    *,
    axis: Literal["x", "y"] = "x",
    scale: float = 1.0,
    target_drawn_length: float | None = None,
    feature_coords: Sequence[float] = (),
    keep_margin: float = 15.0,
    gap_mm: float = 6.0,
    style: Literal["zigzag", "scurve"] = "zigzag",
) -> BreakSpec | None:
    """Find a uniform-cross-section interior span of ``view`` safe to remove for a broken view.

    A candidate span contains no interior polyline vertices (except long straight edges running
    completely across it), no circles, and no supplied ``feature_coords``.
    """
    bx0, by0, bx1, by1 = view.bbox
    lo, hi = (bx0, bx1) if axis == "x" else (by0, by1)
    full = hi - lo
    if full <= 2.0 * keep_margin + 10.0:
        return None

    idx = 0 if axis == "x" else 1
    other = 1 - idx
    # Collect coordinates where cross-section changes (circles, angled/transverse edges, short endpoints)
    busy: list[tuple[float, float]] = [(lo, lo + keep_margin), (hi - keep_margin, hi)]
    for fc in feature_coords:
        busy.append((fc - keep_margin, fc + keep_margin))
    for c in view.circles:
        cc = c.cx if axis == "x" else c.cy
        busy.append((cc - c.r - keep_margin * 0.5, cc + c.r + keep_margin * 0.5))
    for pl in view.visible + view.hidden:
        for a, b in zip(pl, pl[1:]):
            # A segment strictly parallel to the break axis (constant other coord) is uniform along its interior;
            # its endpoints and any non-parallel segment mark geometry transitions.
            if abs(a[other] - b[other]) > 0.05:
                u0, u1 = sorted((a[idx], b[idx]))
                busy.append((u0 - keep_margin * 0.5, u1 + keep_margin * 0.5))
            else:
                for pt in (a, b):
                    u = pt[idx]
                    if lo + 0.5 < u < hi - 0.5:
                        busy.append((u - keep_margin * 0.5, u + keep_margin * 0.5))

    # Merge busy intervals and find the widest clean gap
    busy.sort()
    merged: list[tuple[float, float]] = []
    for a, b in busy:
        a, b = max(lo, a), min(hi, b)
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))

    free_gaps: list[tuple[float, float]] = []
    cur = lo
    for a, b in merged:
        if a > cur + 1e-3:
            free_gaps.append((cur, a))
        cur = max(cur, b)
    if hi > cur + 1e-3:
        free_gaps.append((cur, hi))

    if not free_gaps:
        return None
    g_start, g_end = max(free_gaps, key=lambda iv: iv[1] - iv[0])
    gap_model = gap_mm / max(scale, 1e-9)
    if g_end - g_start <= gap_model + 5.0:
        return None

    if target_drawn_length is not None:
        want_remove = full - (target_drawn_length - gap_mm) / max(scale, 1e-9)
        if want_remove <= gap_model + 1.0:
            return None
        remove = min(want_remove, g_end - g_start)
        mid = (g_start + g_end) / 2.0
        s0, s1 = mid - remove / 2.0, mid + remove / 2.0
    else:
        s0, s1 = g_start, g_end

    return BreakSpec(axis=axis, spans=[BreakSpan(round(s0, 3), round(s1, 3))],
                     gap_mm=gap_mm, style=style, full_length=full)


def _clip_segment_against_spans(
    a: tuple[float, float], b: tuple[float, float], spans: list[BreakSpan], axis_idx: int,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Return sub-segments of (a, b) outside all open removed spans."""
    ua, ub = a[axis_idx], b[axis_idx]
    du = ub - ua
    # Collect parameter intervals [t0, t1] to REMOVE
    cuts: list[tuple[float, float]] = []
    for sp in spans:
        if abs(du) < 1e-12:
            if sp.start < ua < sp.end:
                return []
            continue
        t0 = (sp.start - ua) / du
        t1 = (sp.end - ua) / du
        if t0 > t1:
            t0, t1 = t1, t0
        t0, t1 = max(0.0, t0), min(1.0, t1)
        if t1 > t0 + 1e-9:
            cuts.append((t0, t1))
    if not cuts:
        return [(a, b)]
    cuts.sort()
    keep: list[tuple[float, float]] = []
    cur = 0.0
    for c0, c1 in cuts:
        if c0 > cur + 1e-9:
            keep.append((cur, c0))
        cur = max(cur, c1)
    if 1.0 > cur + 1e-9:
        keep.append((cur, 1.0))

    def pt(t: float) -> tuple[float, float]:
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

    return [(pt(t0), pt(t1)) for t0, t1 in keep]


def apply_broken_view(view: View, spec: BreakSpec, scale: float = 1.0) -> BrokenView:
    """Create a BrokenView by clipping and shifting ``view``'s geometry across ``spec.spans``."""
    spans = sorted(spec.spans, key=lambda s: s.start)
    axis_idx = 0 if spec.axis == "x" else 1
    other_idx = 1 - axis_idx
    gap_model = spec.gap_mm / max(scale, 1e-9)

    def shift_u(u: float, side: float = 0.0) -> float:
        # side: +1 when approaching from right (u == sp.end), -1 from left (u == sp.start)
        sh = 0.0
        for sp in spans:
            if u > sp.end + 1e-9 or (abs(u - sp.end) <= 1e-9 and side >= 0):
                sh += sp.length - gap_model
        return u - sh

    def shift_pt(p: tuple[float, float], side: float = 0.0) -> tuple[float, float]:
        if axis_idx == 0:
            return (shift_u(p[0], side), p[1])
        return (p[0], shift_u(p[1], side))

    def clip_polys(polys: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
        """Clip closed or open polylines against break spans and re-chain consecutive kept sub-segments."""
        out: list[list[tuple[float, float]]] = []
        for pl in polys:
            if len(pl) < 2:
                continue
            is_closed_loop = len(pl) >= 3 and math.hypot(pl[-1][0] - pl[0][0], pl[-1][1] - pl[0][1]) <= 1e-4
            edges = list(zip(pl, pl[1:]))
            if is_closed_loop and math.hypot(pl[-1][0] - pl[0][0], pl[-1][1] - pl[0][1]) > 1e-9:
                edges.append((pl[-1], pl[0]))
            loop_start_idx = len(out)
            cur_chain: list[tuple[float, float]] = []
            for a, b in edges:
                for p0, p1 in _clip_segment_against_spans(a, b, spans, axis_idx):
                    mid_u = (p0[axis_idx] + p1[axis_idx]) / 2.0
                    # Determine which side of any cut boundary each endpoint sits on
                    s0 = -1.0 if any(abs(p0[axis_idx] - sp.start) <= 1e-6 and mid_u <= sp.start + 1e-6 for sp in spans) else 1.0
                    s1 = -1.0 if any(abs(p1[axis_idx] - sp.start) <= 1e-6 and mid_u <= sp.start + 1e-6 for sp in spans) else 1.0
                    q0, q1 = shift_pt(p0, s0), shift_pt(p1, s1)
                    if math.hypot(q1[0] - q0[0], q1[1] - q0[1]) <= 1e-9:
                        continue
                    if cur_chain and math.hypot(cur_chain[-1][0] - q0[0], cur_chain[-1][1] - q0[1]) <= 1e-6:
                        cur_chain.append(q1)
                    else:
                        if len(cur_chain) >= 2:
                            out.append(cur_chain)
                        cur_chain = [q0, q1]
            if len(cur_chain) >= 2:
                # Merge seam across wrap-around start/end of a surviving closed loop
                if (
                    is_closed_loop
                    and len(out) > loop_start_idx
                    and math.hypot(cur_chain[-1][0] - out[loop_start_idx][0][0],
                                   cur_chain[-1][1] - out[loop_start_idx][0][1]) <= 1e-6
                ):
                    out[loop_start_idx] = cur_chain[:-1] + out[loop_start_idx]
                else:
                    out.append(cur_chain)
        return out

    vis = clip_polys(view.visible)
    hid = clip_polys(view.hidden)
    circs: list[ViewCircle] = []
    for c in view.circles:
        cu = c.cx if axis_idx == 0 else c.cy
        if any(sp.start < cu < sp.end for sp in spans):
            continue
        nx, ny = shift_pt((c.cx, c.cy))
        circs.append(ViewCircle(nx, ny, c.r, c.visible))

    lines_v = [(a[0], a[1], b[0], b[1]) for pl in vis for a, b in zip(pl, pl[1:])]
    all_pts = [p for pl in vis + hid for p in pl]
    if all_pts:
        xs = [p[0] for p in all_pts]
        ys = [p[1] for p in all_pts]
        bbox = (min(xs), min(ys), max(xs), max(ys))
    else:
        bbox = view.bbox

    # Local cross-section bounds at each cut gap
    gap_bands: list[tuple[float, float, float, float]] = []
    cum = 0.0
    for sp in spans:
        cut_lo = sp.start - cum
        cut_hi = cut_lo + gap_model
        cum += sp.length - gap_model
        cross_vals = []
        for pl in vis + hid:
            for p in pl:
                if abs(p[axis_idx] - cut_lo) < 0.5 or abs(p[axis_idx] - cut_hi) < 0.5:
                    cross_vals.append(p[other_idx])
        if cross_vals:
            c_lo, c_hi = min(cross_vals), max(cross_vals)
        else:
            c_lo, c_hi = (bbox[1], bbox[3]) if axis_idx == 0 else (bbox[0], bbox[2])
        gap_bands.append((cut_lo, cut_hi, c_lo, c_hi))

    nv = View(
        name=view.name, xdir=view.xdir, ydir=view.ydir, zdir=view.zdir,
        visible=vis, hidden=hid, circles=circs, lines_v=lines_v, bbox=bbox,
        scale=scale, ox=view.ox, oy=view.oy,
    )
    return BrokenView(view=nv, spec=spec, scale=scale, gap_bands=gap_bands)


def draw_break_symbols(sheet: Sheet, bv: BrokenView, owner: str = "break") -> None:
    """Draw ASME Y14.3 / ISO 128-34 break lines on both faces of each removed span."""
    v = bv.view
    horiz = bv.spec.axis == "x"
    for cut_lo, cut_hi, c_lo, c_hi in bv.gap_bands:
        if horiz:
            x_l, y0 = v.s(cut_lo, c_lo)
            x_r, y1 = v.s(cut_hi, c_hi)
            y_lo, y_hi = sorted((y0, y1))
            x_lo, x_hi = sorted((x_l, x_r))
            h = max(y_hi - y_lo, 4.0)
            if bv.spec.style == "scurve":
                _draw_scurve_pair(sheet, x_lo, x_hi, y_lo, y_hi, owner)
            else:
                _draw_zigzag_line(sheet, x_lo, y_lo, y_hi, h, owner)
                _draw_zigzag_line(sheet, x_hi, y_lo, y_hi, h, owner)
        else:
            x0, y_l = v.s(c_lo, cut_lo)
            x1, y_r = v.s(c_hi, cut_hi)
            x_lo, x_hi = sorted((x0, x1))
            y_lo, y_hi = sorted((y_l, y_r))
            w = max(x_hi - x_lo, 4.0)
            _draw_zigzag_horiz(sheet, y_lo, x_lo, x_hi, w, owner)
            _draw_zigzag_horiz(sheet, y_hi, x_lo, x_hi, w, owner)


def _draw_zigzag_line(sheet: Sheet, x: float, y0: float, y1: float, h: float, owner: str) -> None:
    """ISO 128-34 thin continuous line with zigzag break extending 2 mm past outline."""
    y0, y1 = sorted((y0, y1))
    over = min(2.5, max(1.2, 0.12 * h))
    ym = (y0 + y1) / 2.0
    zw = min(2.2, max(1.0, 0.12 * h))
    zh = min(2.4, max(1.0, 0.14 * h))
    pts = [
        (x, y0 - over),
        (x, ym - zh),
        (x - zw, ym - zh * 0.35),
        (x + zw, ym + zh * 0.35),
        (x, ym + zh),
        (x, y1 + over),
    ]
    sheet.add(Poly(pts, layer=VISIBLE, style="thin", closed=False, owner=owner))


def _draw_zigzag_horiz(sheet: Sheet, y: float, x0: float, x1: float, w: float, owner: str) -> None:
    x0, x1 = sorted((x0, x1))
    over = min(2.5, max(1.2, 0.12 * w))
    xm = (x0 + x1) / 2.0
    zw = min(2.4, max(1.0, 0.14 * w))
    zh = min(2.2, max(1.0, 0.12 * w))
    pts = [
        (x0 - over, y),
        (xm - zw, y),
        (xm - zw * 0.35, y - zh),
        (xm + zw * 0.35, y + zh),
        (xm + zw, y),
        (x1 + over, y),
    ]
    sheet.add(Poly(pts, layer=VISIBLE, style="thin", closed=False, owner=owner))


def _draw_scurve_pair(sheet: Sheet, x_l: float, x_r: float, y0: float, y1: float, owner: str) -> None:
    """ASME Y14.3 conventional cylindrical shaft S-break (double S-curves + sectioned lobe)."""
    y0, y1 = sorted((y0, y1))
    h = max(y1 - y0, 4.0)
    amp = min(2.4, max(1.0, 0.15 * h))
    ym = (y0 + y1) / 2.0
    n = 16

    def curve(x_base: float, flip: float) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        main = [
            (x_base + flip * amp * math.sin(2.0 * math.pi * i / n), y0 + h * i / n)
            for i in range(n + 1)
        ]
        # Return lobe closing the bottom half (left) or top half (right)
        if flip > 0:
            lobe = [
                (x_base - amp * math.sin(math.pi * i / 8), y0 + (h / 2.0) * i / 8)
                for i in range(9)
            ]
        else:
            lobe = [
                (x_base + amp * math.sin(math.pi * i / 8), ym + (h / 2.0) * i / 8)
                for i in range(9)
            ]
        return main, lobe

    for x_b, flip in ((x_l, 1.0), (x_r, -1.0)):
        main, lobe = curve(x_b, flip)
        sheet.add(Poly(main, layer=VISIBLE, style="visible", closed=False, owner=owner))
        sheet.add(Poly(lobe, layer=VISIBLE, style="visible", closed=False, owner=owner))
        # Subtle 45-deg hatch strokes inside the closed lobe
        for k in (2, 4, 6):
            p = lobe[k]
            q_idx = k if flip > 0 else 8 + k
            q = main[min(q_idx, len(main) - 1)]
            sheet.add(Line(p[0], p[1], q[0], q[1], layer=VISIBLE, style="thin", owner=owner))


# ---------------------------------------------------------------- Standalone Broken-View Sheet


def _draw_dim_h(sheet: Sheet, x1: float, x2: float, y_ref: float, y_dim: float, label: str,
                owner: str = "dim", true_value_underline: bool = False) -> None:
    """Horizontal linear dimension with extension lines, filled arrows and broken line for text."""
    lo, hi = sorted((x1, x2))
    sgn = 1.0 if y_dim >= y_ref else -1.0
    sheet.add(Line(lo, y_ref + sgn * 1.5, lo, y_dim + sgn * 2.0, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(hi, y_ref + sgn * 1.5, hi, y_dim + sgn * 2.0, layer=DIMS, style="thin", owner=owner))
    tw = text_width(label, 3.5)
    xm = (lo + hi) / 2.0
    if hi - lo >= tw + 10.0:
        sheet.add(Line(lo, y_dim, xm - tw / 2.0 - 1.5, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(xm + tw / 2.0 + 1.5, y_dim, hi, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((lo, y_dim), (-1.0, 0.0), owner))
        sheet.add(arrowhead((hi, y_dim), (1.0, 0.0), owner))
        sheet.add(Text(xm, y_dim, label, 3.5, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
        if true_value_underline:
            sheet.add(Line(xm - tw / 2.0, y_dim - 2.0, xm + tw / 2.0, y_dim - 2.0,
                           layer=DIMS, style="thin", owner=owner))
    else:
        sheet.add(Line(lo, y_dim, hi, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(lo - 6.0, y_dim, lo, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(hi, y_dim, hi + 8.0 + tw, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((lo, y_dim), (1.0, 0.0), owner))
        sheet.add(arrowhead((hi, y_dim), (-1.0, 0.0), owner))
        sheet.add(Text(hi + 4.5 + tw / 2.0, y_dim + 2.2, label, 3.5, layer=DIMS, anchor="middle",
                       owner=owner, kind="dim"))


def _draw_dim_v(sheet: Sheet, x_ref: float, y1: float, y2: float, x_dim: float, label: str,
                owner: str = "dim") -> None:
    """Vertical linear dimension with ASME Y14.5 unidirectional (horizontal, rot=0) text."""
    lo, hi = sorted((y1, y2))
    sgn = 1.0 if x_dim >= x_ref else -1.0
    sheet.add(Line(x_ref + sgn * 1.5, lo, x_dim + sgn * 2.0, lo, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(x_ref + sgn * 1.5, hi, x_dim + sgn * 2.0, hi, layer=DIMS, style="thin", owner=owner))
    ym = (lo + hi) / 2.0
    dim_fs = 3.5
    arrow_len = 3.2
    th_gap = dim_fs * 0.5 + 1.2
    min_inside = max(12.0, 2.0 * (arrow_len + 1.0) + 2.0 * th_gap)
    tw = text_width(label, dim_fs)
    # ASME Y14.5 unidirectional text stays horizontal (rot=0); nudge exterior label clear of x_ref if wide
    if hi - lo >= min_inside:
        sheet.add(Line(x_dim, lo, x_dim, ym - th_gap, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(x_dim, ym + th_gap, x_dim, hi, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((x_dim, lo), (0.0, -1.0), owner))
        sheet.add(arrowhead((x_dim, hi), (0.0, 1.0), owner))
        sheet.add(Text(x_dim, ym, label, dim_fs, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
    else:
        ext_out = arrow_len * 2.0
        lbl_y = hi + dim_fs * 1.5 + 2.2
        clear_off = max(0.0, (tw * 0.5 + 2.0) - abs(x_dim - x_ref))
        lbl_x = x_dim + sgn * clear_off
        sheet.add(Line(x_dim, lo - ext_out, x_dim, lo, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(x_dim, hi, x_dim, lbl_y + dim_fs * 0.7, layer=DIMS, style="thin", owner=owner))
        sheet.add(arrowhead((x_dim, lo), (0.0, 1.0), owner))
        sheet.add(arrowhead((x_dim, hi), (0.0, -1.0), owner))
        sheet.add(Text(lbl_x, lbl_y, label, dim_fs, layer=DIMS, anchor="middle", owner=owner, kind="dim"))


class DrawingInputError(ValueError):
    """Raised when part or drawing inputs fail dimensional/geometric validation."""


@dataclass
class BrokenPartSpec:
    """Synthetic/parametric definition of a long uniform-section part for a broken-view sheet."""

    part_number: str
    revision: str
    description: str
    material: str
    finish: str
    length_mm: float
    width_mm: float
    height_mm: float
    profile: Literal["rect", "round"] = "rect"
    end_hole_dia_mm: float | None = None
    end_hole_offset_mm: float = 20.0
    notes: list[str] = field(default_factory=list)


@dataclass
class BrokenSheetResult:
    sheet: Sheet
    choice: ScaleChoice
    broken_front: BrokenView
    summary: dict
    overflow: bool = False


def _validate_broken_part_spec(spec: BrokenPartSpec) -> None:
    """Validate positive finite dimensions, round cross-section symmetry, and end-hole bounds."""
    for name, val in (("length_mm", spec.length_mm), ("width_mm", spec.width_mm), ("height_mm", spec.height_mm)):
        if not math.isfinite(val) or val <= 0.0:
            raise DrawingInputError(f"{name} must be finite and > 0, got {val!r}")
    if spec.profile == "round" and abs(spec.width_mm - spec.height_mm) > 1e-6:
        raise DrawingInputError(
            f"round profile requires width_mm == height_mm, got {spec.width_mm:g} x {spec.height_mm:g}"
        )
    if spec.end_hole_dia_mm is not None:
        d = spec.end_hole_dia_mm
        off = spec.end_hole_offset_mm
        if not math.isfinite(d) or d <= 0.0:
            raise DrawingInputError(f"end_hole_dia_mm must be finite and > 0 when provided, got {d!r}")
        if not math.isfinite(off) or off <= 0.0 or off >= spec.length_mm / 2.0:
            raise DrawingInputError(
                f"end_hole_offset_mm ({off!r}) must satisfy 0 < offset < length_mm / 2 ({spec.length_mm / 2.0:g})"
            )
        if d >= spec.height_mm:
            raise DrawingInputError(
                f"end_hole_dia_mm ({d:g}) must be less than height_mm ({spec.height_mm:g})"
            )


def broken_part_sheet(
    spec: BrokenPartSpec,
    shop: ShopConfig | None = None,
    *,
    requested_sheet: str = "A3",
    date: str = "2026-01-01",
) -> BrokenSheetResult:
    """Render a native broken-view drawing for a long slender part (front broken + right end view).

    Automatically chooses ISO sheet size, ISO 5455 scale, and break span so the largest view
    covers >= 40% of sheet width and the cross-section reads clearly.
    """
    import logging

    import numpy as np

    log = logging.getLogger(__name__)
    _validate_broken_part_spec(spec)

    L, W_p, H_p = spec.length_mm, spec.width_mm, spec.height_mm
    bstyle: Literal["zigzag", "scurve"] = "scurve" if spec.profile == "round" else "zigzag"
    has_holes = spec.end_hole_dia_mm is not None
    keep_end = max(spec.end_hole_offset_mm * 2.0 + (spec.end_hole_dia_mm or 0.0), 40.0)
    choice = choose_sheet_and_scale(
        {"front": (L, H_p), "right": (W_p, H_p)},
        layout="three_view",
        requested_sheet=requested_sheet,
        allow_break=True,
        break_style=bstyle,
        break_keep_ends=keep_end,
    )
    SW, SH = choice.sheet_mm
    s = choice.scale

    # Build exact front and right View objects in model coords
    x_dir = np.array([1.0, 0.0, 0.0])
    y_dir = np.array([0.0, 0.0, 1.0])
    z_dir = np.array([0.0, -1.0, 0.0])
    front_vis = [[(0.0, 0.0), (L, 0.0), (L, H_p), (0.0, H_p), (0.0, 0.0)]]
    front_circs: list[ViewCircle] = []
    hole_coords: tuple[float, ...] = ()
    if spec.end_hole_dia_mm is not None:
        r = spec.end_hole_dia_mm / 2.0
        hole_coords = (spec.end_hole_offset_mm, L - spec.end_hole_offset_mm)
        for hx in hole_coords:
            front_circs.append(ViewCircle(hx, H_p / 2.0, r, True))
            ring = [(hx + r * math.cos(2 * math.pi * k / 32), H_p / 2.0 + r * math.sin(2 * math.pi * k / 32))
                    for k in range(33)]
            front_vis.append(ring)
    front_v = View(name="front", xdir=x_dir, ydir=y_dir, zdir=z_dir,
                   visible=front_vis, circles=front_circs, bbox=(0.0, 0.0, L, H_p))

    right_vis = []
    right_circs: list[ViewCircle] = []
    if spec.profile == "round":
        R = H_p / 2.0
        ring = [(R + R * math.cos(2 * math.pi * k / 48), R + R * math.sin(2 * math.pi * k / 48)) for k in range(49)]
        right_vis.append(ring)
        right_circs.append(ViewCircle(R, R, R, True))
        right_v = View(name="right", xdir=np.array([0.0, 1.0, 0.0]), ydir=y_dir, zdir=x_dir,
                       visible=right_vis, circles=right_circs, bbox=(0.0, 0.0, H_p, H_p))
    else:
        right_vis.append([(0.0, 0.0), (W_p, 0.0), (W_p, H_p), (0.0, H_p), (0.0, 0.0)])
        right_v = View(name="right", xdir=np.array([0.0, 1.0, 0.0]), ydir=y_dir, zdir=x_dir,
                       visible=right_vis, bbox=(0.0, 0.0, W_p, H_p))

    bspec = choice.broken
    if bspec is None:
        bspec = detect_break_spans(
            front_v,
            axis="x",
            scale=s,
            style=bstyle,
            keep_margin=keep_end,
            feature_coords=hole_coords,
        ) or BreakSpec(axis="x", spans=[], full_length=L, style=bstyle)
    bv = apply_broken_view(front_v, bspec, scale=s)

    # Check whether view group + dim/label bands fit cleanly inside target sheet frame; escalate if needed
    gap_views = 32.0
    iso_order = ["A4", "A3", "A2", "A1", "A0"]

    def _check_fit_for_sheet(sz_name: str, sc_choice: ScaleChoice, bv_cur: BrokenView, rv_cur: View) -> bool:
        W_s, H_s = ALL_SHEETS.get(sz_name, sc_choice.sheet_mm)
        sc_s = sc_choice.scale
        fw = bv_cur.view.size[0] * sc_s
        fh = bv_cur.view.size[1] * sc_s
        rw = rv_cur.size[0] * sc_s
        rh = rv_cur.size[1] * sc_s
        inner_w = W_s - 2 * tb.MARGIN
        inner_h = H_s - 2 * tb.MARGIN
        need_w = fw + gap_views + rw + 36.0
        need_h_above = max(fh, rh) + 44.0
        need_h_left = max(fh, rh) + 34.0
        clear_above = (need_w <= inner_w + 1e-6) and (need_h_above <= inner_h - tb.TB_H - 6.0 + 1e-6)
        clear_left = (need_w <= inner_w - tb.TB_W - 4.0 + 1e-6) and (need_h_left <= inner_h + 1e-6)
        return clear_above or clear_left

    if not _check_fit_for_sheet(choice.sheet_size, choice, bv, right_v) and choice.sheet_size in iso_order:
        start_i = iso_order.index(choice.sheet_size)
        for larger in iso_order[start_i + 1:]:
            alt = choose_sheet_and_scale(
                {"front": (L, H_p), "right": (W_p, H_p)},
                layout="three_view",
                requested_sheet=larger,
                candidate_sheets=iso_order[start_i + 1:],
                allow_break=True,
                break_style=bstyle,
                break_keep_ends=keep_end,
            )
            alt_bspec = alt.broken or detect_break_spans(
                front_v, axis="x", scale=alt.scale, style=bstyle,
                keep_margin=keep_end, feature_coords=hole_coords,
            ) or BreakSpec(axis="x", spans=[], full_length=L, style=bstyle)
            alt_bv = apply_broken_view(front_v, alt_bspec, scale=alt.scale)
            if _check_fit_for_sheet(alt.sheet_size, alt, alt_bv, right_v):
                choice, SW, SH, s, bspec, bv = alt, alt.sheet_mm[0], alt.sheet_mm[1], alt.scale, alt_bspec, alt_bv
                break

    # Create sheet + border + title block
    sh = Sheet(width=SW, height=SH, size_name=choice.sheet_size)
    extra = []
    if shop and shop.title_block and shop.title_block.owner:
        extra.append(("OWNER", shop.title_block.owner))
    token = tb.TITLE_EXTRA.set(extra)
    try:
        tb.draw_border(sh)
        tbr = tb.draw_title_block(
            sh, part_number=spec.part_number, revision=spec.revision, description=spec.description,
            material=spec.material, finish=spec.finish, scale=choice.scale_text,
            sheet_no="1 OF 1", date=date, size=choice.sheet_size,
        )
    finally:
        tb.TITLE_EXTRA.reset(token)

    fr = tb.frame_rect(sh)
    fw_s, fh_s = bv.view.size[0] * s, bv.view.size[1] * s
    rw_s, rh_s = right_v.size[0] * s, right_v.size[1] * s
    total_w = fw_s + gap_views + rw_s
    # Place above the title block, horizontally centred in the frame
    usable_y0 = tbr[3] + 24.0
    usable_y1 = fr[3] - 20.0
    oy = usable_y0 + max(0.0, (usable_y1 - usable_y0 - fh_s) / 2.0)
    ox = fr[0] + max(28.0, (fr[2] - fr[0] - total_w) / 2.0)

    overflow = (
        ox + total_w > fr[2] - 4.0
        or oy + max(fh_s, rh_s) > fr[3] - 4.0
        or (usable_y1 - usable_y0 < max(fh_s, rh_s) and ox + total_w > tbr[0] - 4.0)
    )
    if overflow:
        log.warning(
            "Broken-view layout overflow on %s (sheet=%s, scale=%s, total_w=%.1f, fh=%.1f)",
            spec.part_number, choice.sheet_size, choice.scale_text, total_w, fh_s,
        )

    bv.view.ox, bv.view.oy, bv.view.scale = ox, oy, s
    right_v.ox, right_v.oy, right_v.scale = ox + fw_s + gap_views, oy, s

    # Draw visible geometry
    for pl in bv.view.visible:
        sh.add(Poly([bv.view.s(*p) for p in pl], layer=VISIBLE, style="visible", owner="view:front"))
    for pl in bv.view.hidden:
        sh.add(Poly([bv.view.s(*p) for p in pl], layer=HIDDEN, style="hidden", owner="view:front"))
    if bspec.spans:
        draw_break_symbols(sh, bv, owner="break:front")

    # Axis centreline across front view & end-hole centre marks
    p_cl0 = bv.view.s(bv.view.bbox[0] - 4.0 / s, H_p / 2.0)
    p_cl1 = bv.view.s(bv.view.bbox[2] + 4.0 / s, H_p / 2.0)
    sh.add(Line(p_cl0[0], p_cl0[1], p_cl1[0], p_cl1[1], layer=CENTER, style="center", owner="cl:front"))
    for c in bv.view.circles:
        cx, cy = bv.view.s(c.cx, c.cy)
        ext = c.r * s + 2.5
        sh.add(Line(cx - ext, cy, cx + ext, cy, layer=CENTER, style="center", owner="cl:front"))
        sh.add(Line(cx, cy - ext, cx, cy + ext, layer=CENTER, style="center", owner="cl:front"))

    # Draw right end view
    for pl in right_v.visible:
        sh.add(Poly([right_v.s(*p) for p in pl], layer=VISIBLE, style="visible", owner="view:right"))
    rcx, rcy = right_v.s(right_v.size[0] / 2.0, right_v.size[1] / 2.0)
    sh.add(Line(rcx - rw_s / 2.0 - 3.0, rcy, rcx + rw_s / 2.0 + 3.0, rcy, layer=CENTER, style="center",
                owner="cl:right"))
    sh.add(Line(rcx, rcy - rh_s / 2.0 - 3.0, rcx, rcy + rh_s / 2.0 + 3.0, layer=CENTER, style="center",
                owner="cl:right"))

    # Dimensions: true unbroken overall length (below front view), height (left), width/dia (right end view),
    # and end-hole offset/diameter if present
    fr_r = bv.view.sheet_rect()
    rr_r = right_v.sheet_rect()
    _draw_dim_h(sh, fr_r[0], fr_r[2], fr_r[1], fr_r[1] - 12.0, f"{L:g}", owner="dim:overall_L",
                true_value_underline=bool(bspec.spans))
    h_lbl = f"Ø{H_p:g}" if spec.profile == "round" else f"{H_p:g}"
    _draw_dim_v(sh, fr_r[0], fr_r[1], fr_r[3], fr_r[0] - 12.0, h_lbl, owner="dim:overall_H")
    if spec.profile != "round":
        _draw_dim_h(sh, rr_r[0], rr_r[2], rr_r[1], rr_r[1] - 12.0, f"{W_p:g}", owner="dim:overall_W")
    if has_holes:
        if len(bv.view.circles) != 2:
            raise DrawingInputError(
                f"end hole(s) clipped inside broken span: expected 2 circles, got {len(bv.view.circles)}"
            )
        c0 = bv.view.circles[0]
        hx0, hy0 = bv.view.s(c0.cx, c0.cy)
        _draw_dim_h(sh, fr_r[0], hx0, fr_r[3], fr_r[3] + 10.0, f"{spec.end_hole_offset_mm:g}", owner="dim:hole_off")
        # Callout to right hole
        c1 = bv.view.circles[1]
        hx1, hy1 = bv.view.s(c1.cx, c1.cy)
        hr = c1.r * s
        tip = (hx1 + hr * 0.707, hy1 + hr * 0.707)
        elbow = (hx1 + hr + 9.0, fr_r[3] + 10.0)
        lbl = f"2X Ø{spec.end_hole_dia_mm:g} THRU"
        lw = text_width(lbl, 3.5)
        sh.add(Line(tip[0], tip[1], elbow[0], elbow[1], layer=DIMS, style="thin", owner="dim:hole"))
        sh.add(Line(elbow[0], elbow[1], elbow[0] + lw + 3.0, elbow[1], layer=DIMS, style="thin", owner="dim:hole"))
        sh.add(arrowhead(tip, (tip[0] - elbow[0], tip[1] - elbow[1]), "dim:hole"))
        sh.add(Text(elbow[0] + 1.5, elbow[1] + 2.2, lbl, 3.5, layer=DIMS, anchor="start", owner="dim:hole", kind="dim"))

    # View labels
    sh.add(Text((fr_r[0] + fr_r[2]) / 2.0, fr_r[1] - 21.0,
                "FRONT VIEW (BROKEN)" if bspec.spans else "FRONT VIEW",
                3.5, bold=True, anchor="middle", owner="label", kind="label"))
    sh.add(Text((rr_r[0] + rr_r[2]) / 2.0, rr_r[1] - 21.0, "END VIEW",
                3.5, bold=True, anchor="middle", owner="label", kind="label"))

    # Notes block bottom-left
    note_list = [
        "DIMENSIONS ARE IN MILLIMETERS. INTERPRET PER ASME Y14.5-2018.",
        "UNLESS OTHERWISE SPECIFIED: LINEAR ±0.2, ANGLES ±0.5°.",
        "REMOVE ALL BURRS. BREAK SHARP EDGES 0.2 MAX.",
    ]
    if bspec.spans:
        note_list.append(
            f"CONVENTIONAL BREAK PER ASME Y14.3: REMOVED {bspec.removed_length:g} MM UNIFORM SPAN. "
            f"OVERALL LENGTH {L:g} MM."
        )
    note_list.extend(n.upper() for n in spec.notes)
    ny = fr[1] + 5.0
    lh = 5.4
    for idx_n, line in enumerate(reversed(note_list)):
        num_i = len(note_list) - idx_n
        sh.add(Text(fr[0] + 5.0, ny + idx_n * lh, f"{num_i}. {line}", 3.5, anchor="start",
                    owner="notes", kind="note"))
    sh.add(Text(fr[0] + 5.0, ny + len(note_list) * lh + 1.5, "NOTES:", 3.5, bold=True,
                anchor="start", owner="notes", kind="note"))

    actual_share = (fr_r[2] - fr_r[0]) / SW
    summary = {
        "part_number": spec.part_number,
        "revision": spec.revision,
        "sheet": choice.sheet_size,
        "scale": choice.scale_text,
        "full_length_mm": L,
        "drawn_front_width_mm": round(fr_r[2] - fr_r[0], 2),
        "width_share": round(actual_share, 4),
        "meets_width_rule": actual_share >= MIN_VIEW_WIDTH_SHARE - 1e-9,
        "broken": bool(bspec.spans),
        "removed_mm": round(bspec.removed_length, 2),
        "break_style": bspec.style,
        "texts": sorted({t.s for t in sh.texts()}),
    }
    if overflow:
        summary["overflow"] = True
    return BrokenSheetResult(sheet=sh, choice=choice, broken_front=bv, summary=summary, overflow=overflow)


def _safe_filename_component(raw: str, fallback: str) -> str:
    """Sanitize a filename component and strip traversal tokens."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "").strip())
    cleaned = cleaned.replace("..", "_").strip("._-")
    return cleaned or fallback


def write_broken_part_sheet(
    spec: BrokenPartSpec, out_dir: str | Path, shop: ShopConfig | None = None,
    *, requested_sheet: str = "A3", date: str = "2026-01-01", watermark: str | None = None,
) -> tuple[BrokenSheetResult, dict[str, Path]]:
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    res = broken_part_sheet(spec, shop=shop, requested_sheet=requested_sheet, date=date)
    safe_pn = _safe_filename_component(spec.part_number, "part")
    safe_rev = _safe_filename_component(spec.revision, "0")
    stem = f"{safe_pn}_{safe_rev}"
    svg = (out / f"{stem}.svg").resolve()
    pdf = (out / f"{stem}.pdf").resolve()
    dxf = (out / f"{stem}.dxf").resolve()
    for path_obj in (svg, pdf, dxf):
        if not path_obj.is_relative_to(out):
            raise ValueError(f"refusing to write outside output directory {out}: {path_obj}")
    run_tag = uuid.uuid4().hex
    tmp_svg = out / f".{stem}.{run_tag}.tmp.svg"
    tmp_pdf = out / f".{stem}.{run_tag}.tmp.pdf"
    tmp_dxf = out / f".{stem}.{run_tag}.tmp.dxf"
    staged = ((tmp_svg, svg), (tmp_pdf, pdf), (tmp_dxf, dxf))
    replaced: list[Path] = []
    try:
        write_svg(res.sheet, str(tmp_svg), watermark=watermark)
        write_pdf(res.sheet, str(tmp_pdf), title=f"{spec.part_number} rev {spec.revision}", watermark=watermark)
        write_dxf(res.sheet, str(tmp_dxf))
        for tmp_p, dst_p in staged:
            os.replace(tmp_p, dst_p)
            replaced.append(dst_p)
    except Exception:
        for tmp_p, _ in staged:
            tmp_p.unlink(missing_ok=True)
        for dst_p in replaced:
            dst_p.unlink(missing_ok=True)
        raise
    return res, {"svg": svg, "pdf": pdf, "dxf": dxf}


def example_long_tiebar() -> BrokenPartSpec:
    """Synthetic 1500 mm long slender tie bar used for broken-view tests and goldens."""
    return BrokenPartSpec(
        part_number="EX-TIE-701",
        revision="A",
        description="Long tie bar",
        material="6061-T6 ALUMINIUM",
        finish="CLEAR ANODIZE",
        length_mm=1500.0,
        width_mm=24.0,
        height_mm=32.0,
        profile="rect",
        end_hole_dia_mm=10.0,
        end_hole_offset_mm=25.0,
        notes=["MATERIAL CERTIFICATION PER EN 10204 3.1."],
    )
