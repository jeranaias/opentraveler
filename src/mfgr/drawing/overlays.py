"""Optional ASME Y14.37 / FDM drawing overlays for standard single-part orthographic sheets:
- Composite Ply Schedule table (ASME Y14.37)
- 0-degree Fiber / Warp Orientation arrow aligned to projected view axes
- Model-axis indicator (+X/+Y/+Z) and FDM Build-Orientation triad (BED X / BED Y / build axis)

Every primitive uses >= 3.50 mm sheet lettering (2.5 mm cap height, LAY-01 compliant) and
places itself in verified free sheet space (Layout.free) registered as a keepout obstacle.
"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np

from .sheet import (
    BORDER,
    DIMS,
    TEXT,
    VISIBLE,
    Line,
    Poly,
    Rect,
    Sheet,
    Text,
    arrowhead,
    rect_inflate,
    text_width,
    wrap_text,
)

OVERLAY_FONT_MM = 3.50


def _find_free_spot(lay, frame: Rect, w: float, h: float, preferred: Sequence[tuple[float, float]],
                    pad: float = 2.5, step: float = 6.0, bounds: Rect | None = None) -> Rect | None:
    """Return the first collision-free rectangle of size (w, h) strictly inside ``frame`` (and ``bounds`` if set)."""
    fx0, fy0, fx1, fy1 = frame[0] + 4.0, frame[1] + 4.0, frame[2] - 4.0, frame[3] - 4.0
    if bounds is not None:
        fx0 = max(fx0, bounds[0])
        fy0 = max(fy0, bounds[1])
        fx1 = min(fx1, bounds[2])
        fy1 = min(fy1, bounds[3])
    for x, y in preferred:
        rr = (x, y, x + w, y + h)
        if rr[0] >= fx0 and rr[1] >= fy0 and rr[2] <= fx1 and rr[3] <= fy1 and lay.free(rr, pad=pad):
            return rr
    # Grid scan: top-right downward, then bottom-left upward
    y = fy1 - h
    while y >= fy0:
        x = fx1 - w
        while x >= fx0:
            rr = (x, y, x + w, y + h)
            if lay.free(rr, pad=pad):
                return rr
            x -= step
        y -= step
    return None


def draw_ply_schedule_table(
    sheet: Sheet,
    lay,
    frame: Rect,
    tb: Rect,
    rows: Sequence[dict],
    rev_rect: Rect | None = None,
    fs: float = OVERLAY_FONT_MM,
) -> Rect | None:
    """Render an ASME Y14.37 Composite Ply Schedule table in free sheet space and register it
    as a keepout obstacle in ``lay``. Returns the placed Rect or None if ``rows`` is empty."""
    if not rows:
        return None
    own = "ply_table"
    cols_def = [
        ("PLY", "ply", "middle", 14.0),
        ("MATERIAL / FABRIC", "material", "start", 48.0),
        ("ANGLE", "angle", "middle", 22.0),
        ("RESIN", "resin", "middle", 20.0),
        ("THK (mm)", "thickness", "middle", 28.0),
    ]
    # Measure exact widths at fs so nothing truncates or collides with vertical dividers
    col_w: list[float] = []
    max_col_w = [24.0, 96.0, 34.0, 34.0, 44.0]
    for idx, (hdr, key, _, min_w) in enumerate(cols_def):
        w = max(min_w, text_width(hdr, fs, True) + 5.0)
        for r in rows:
            val = str(r.get(key, "") or "-")
            w = max(w, min(max_col_w[idx], text_width(val, fs) + 5.0))
        col_w.append(round(w, 1))
    tot_w = sum(col_w)
    # If wider than available frame width, compress material column first
    avail_w = (frame[2] - frame[0]) - 12.0
    if tot_w > avail_w:
        shrink = tot_w - avail_w
        col_w[1] = max(44.0, col_w[1] - shrink)
        tot_w = sum(col_w)

    title_h = 7.4
    head_h = 7.2
    line_pitch = fs + 1.3
    wrapped_rows: list[tuple[list[list[str]], float]] = []
    for r in rows:
        cells: list[list[str]] = []
        max_lines = 1
        for (_, key, _, _), cw in zip(cols_def, col_w):
            val = str(r.get(key, "") or "-")
            lines = wrap_text(val, fs, cw - 4.0) or ["-"]
            cells.append(lines)
            max_lines = max(max_lines, len(lines))
        rh = max(7.4, max_lines * line_pitch + 3.0)
        wrapped_rows.append((cells, rh))
    tot_h = title_h + head_h + sum(rh for _, rh in wrapped_rows)

    # Preferred corners: top-right below rev block (or top-right), above title block, top-left, bottom-left
    top_right_y = (rev_rect[1] - 4.0 - tot_h) if rev_rect is not None else (frame[3] - 4.0 - tot_h)
    preferred = [
        (frame[2] - 4.0 - tot_w, top_right_y),
        (tb[0], tb[3] + 4.0),
        (frame[2] - 4.0 - tot_w, tb[3] + 4.0),
        (frame[0] + 5.0, frame[3] - 5.0 - tot_h),
        (frame[0] + 5.0, frame[1] + 5.0),
        (tb[0] - tot_w - 6.0, frame[1] + 5.0),
    ]
    rect = _find_free_spot(lay, frame, tot_w, tot_h, preferred, pad=2.5)
    if rect is None:
        return None

    x0, y0, x1, y1 = rect
    hdr_bot = y1 - title_h - head_h
    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=own))
    sheet.add(Poly([(x0, hdr_bot), (x1, hdr_bot), (x1, y1), (x0, y1)],
                   layer=VISIBLE, style="thin", fill_rgb=(0.94, 0.95, 0.97), stroke=False, owner=own))
    sheet.add(Text((x0 + x1) / 2.0, y1 - title_h / 2.0, "PLY SCHEDULE (ASME Y14.37)", fs,
                   bold=True, anchor="middle", layer=TEXT, owner=own, kind="label"))
    y_hdr = y1 - title_h
    sheet.add(Line(x0, y_hdr, x1, y_hdr, layer=BORDER, style="thin", owner=own))
    sheet.add(Line(x0, hdr_bot, x1, hdr_bot, layer=BORDER, style="medium", owner=own))

    cx = x0
    for idx, ((hdr, _, _, _), cw) in enumerate(zip(cols_def, col_w)):
        sheet.add(Text(cx + cw / 2.0, hdr_bot + head_h / 2.0, hdr, fs,
                       bold=True, anchor="middle", layer=TEXT, owner=own, kind="label"))
        if idx > 0:
            sheet.add(Line(cx, y0, cx, y_hdr, layer=BORDER, style="thin", owner=own))
        cx += cw

    y_cur = hdr_bot
    for cells, rh in wrapped_rows:
        y_next = y_cur - rh
        sheet.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="thin", owner=own))
        yc = (y_cur + y_next) / 2.0
        cx = x0
        for (_, _, anch, _), cw, lines in zip(cols_def, col_w, cells):
            block_h = len(lines) * line_pitch
            y_start = yc + (block_h - line_pitch) / 2.0
            tx = cx + cw / 2.0 if anch == "middle" else cx + 2.0
            for li, ln in enumerate(lines):
                sheet.add(Text(tx, y_start - li * line_pitch, ln, fs, anchor=anch,
                               layer=TEXT, owner=own, kind="label"))
            cx += cw
        y_cur = y_next

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=BORDER, style="medium", closed=True, owner=own))
    lay.rects.append((rect_inflate(rect, 1.5), "keepout"))
    return rect


def _parse_world_axis(label: str) -> np.ndarray:
    """Extract a 3D unit vector from a direction string like '+X (FUSELAGE AXIS)' or '-y'."""
    u = (label or "").upper()
    for tok, vec in (("-X", (-1.0, 0.0, 0.0)), ("+X", (1.0, 0.0, 0.0)),
                     ("-Y", (0.0, -1.0, 0.0)), ("+Y", (0.0, 1.0, 0.0)),
                     ("-Z", (0.0, 0.0, -1.0)), ("+Z", (0.0, 0.0, 1.0))):
        if tok in u:
            return np.array(vec, dtype=float)
    return None


def draw_warp_arrow(
    sheet: Sheet,
    lay,
    frame: Rect,
    views: dict,
    names: Sequence[str],
    warp_label: str,
    fs: float = OVERLAY_FONT_MM,
) -> Rect | None:
    """Draw an ASME Y14.37 0-degree fiber/warp reference arrow aligned with the actual
    projected structural axis of the Plan/Front view, placed in verified free space."""
    if not warp_label:
        return None
    own = "warp_dir"
    wvec = _parse_world_axis(warp_label)
    if wvec is None:
        return None
    # Pick the principal view where wvec lies in-plane (largest projected length)
    best_v = None
    best_proj = (1.0, 0.0)
    best_mag = -1.0
    for vn in ("top", "front", "right"):
        if vn not in names or vn not in views:
            continue
        v = views[vn]
        dx = float(np.dot(wvec, v.xdir))
        dy = float(np.dot(wvec, v.ydir))
        mag = math.hypot(dx, dy)
        if mag > best_mag + 1e-6:
            best_mag = mag
            best_v = v
            best_proj = (dx / mag, dy / mag) if mag > 1e-6 else (1.0, 0.0)
    if best_v is None:
        return None

    ux, uy = best_proj
    # Normalize text to start with "0°" so LAY-05 recognizes it as an axis/orientation arrow
    clean_lbl = warp_label.strip().upper()
    if not clean_lbl.startswith("0°"):
        clean_lbl = f"0° WARP — {clean_lbl}" if "(" in clean_lbl else f"0° WARP ({clean_lbl})"

    arrow_len = 24.0
    tw = text_width(clean_lbl, fs, True)
    horizontal = abs(ux) >= abs(uy)
    if horizontal:
        box_w = arrow_len + 3.0 + tw + 4.0
        box_h = 8.5
    else:
        box_w = max(tw + 6.0, 18.0)
        box_h = arrow_len + 8.5

    vr = best_v.sheet_rect()
    preferred = [
        (vr[0], vr[3] + 16.0),
        (vr[2] - box_w, vr[3] + 16.0),
        (vr[0], vr[1] - box_h - 14.0),
        (vr[2] + 10.0, vr[3] - box_h),
        (frame[0] + 6.0, frame[3] - 6.0 - box_h),
    ]
    rect = _find_free_spot(lay, frame, box_w, box_h, preferred, pad=2.0)
    if rect is None:
        return None

    x0, y0, x1, y1 = rect
    if horizontal:
        ym = (y0 + y1) / 2.0
        if ux >= 0:
            ax0, ax1 = x0 + 2.0, x0 + 2.0 + arrow_len
            tx, anc = ax1 + 2.4, "start"
        else:
            ax1, ax0 = x1 - 2.0, x1 - 2.0 - arrow_len
            tx, anc = ax0 - 2.4, "end"
        sheet.add(Line(ax0, ym, ax1, ym, layer=DIMS, style="medium", owner=own))
        sheet.add(arrowhead((ax1, ym), (1.0 if ux >= 0 else -1.0, 0.0), own, length=2.8, width=1.0))
        sheet.add(Text(tx, ym, clean_lbl, fs, bold=True, anchor=anc, layer=TEXT, owner=own, kind="label"))
    else:
        xm = x0 + 5.0
        if uy >= 0:
            ay0, ay1 = y0 + 2.0, y0 + 2.0 + arrow_len
            ty = ay1 + 3.2
        else:
            ay0, ay1 = y1 - 2.0, y1 - 2.0 - arrow_len
            ty = ay1 - 4.0
        sheet.add(Line(xm, ay0, xm, ay1, layer=DIMS, style="medium", owner=own))
        sheet.add(arrowhead((xm, ay1), (0.0, 1.0 if uy >= 0 else -1.0), own, length=2.8, width=1.0))
        sheet.add(Text(xm - 2.0, ty, clean_lbl, fs, bold=True, anchor="start", layer=TEXT, owner=own, kind="label"))

    lay.rects.append((rect_inflate(rect, 1.5), "keepout"))
    return rect


def _axis_label(vec: np.ndarray) -> str:
    """Return '+X', '-X', '+Y', '-Y', '+Z', '-Z' for a principal axis vector."""
    k = int(np.argmax(np.abs(vec)))
    sign = "+" if float(vec[k]) >= 0 else "-"
    return f"{sign}{'XYZ'[k]}"


def draw_build_orientation_triads(
    sheet: Sheet,
    lay,
    frame: Rect,
    tb: Rect,
    views: dict,
    names: Sequence[str],
    print_spec,
    fs: float = OVERLAY_FONT_MM,
) -> list[Rect]:
    """Draw (1) a 2D CAD model-axis triad (+X/+Y or +X/+Z) beside the primary orthographic view
    so the coordinate frame is unambiguous on the views, and (2) an FDM Build-Plate Orientation
    Triad (BED X, BED Y, build-up axis + short build-plate instruction) in verified free space."""
    placed_rects: list[Rect] = []
    if print_spec is None:
        return placed_rects

    # 1. Model-axis reference indicator beside Top and Front views (shows all 3 axes X/Y/Z on 3-view sheets)
    ref_views = [vn for vn in ("top", "front") if vn in names and vn in views]
    for ref_name in ref_views:
        v = views[ref_name]
        lx = _axis_label(v.xdir)
        ly = _axis_label(v.ydir)
        L = 11.0
        bw = L + text_width(lx, fs, True) + 8.0
        bh = L + 9.0
        vr = v.sheet_rect()
        pref_ax = [
            (vr[2] + 6.0, vr[1]),
            (vr[0] - bw - 6.0, vr[1]),
            (vr[0], vr[3] + 15.0),
            (vr[2] - bw, vr[3] + 15.0),
            (vr[0], vr[1] - bh - 12.0),
        ]
        # Keep each view's model-axis triad strictly anchored to its own view (never jump onto another view!)
        by0 = vr[1] - bh - 20.0
        by1 = vr[3] + bh + 22.0
        if ref_name == "top" and "front" in views:
            fr = views["front"].sheet_rect()
            by0 = max(by0, 0.5 * (vr[1] + fr[3]))
        elif ref_name == "front" and "top" in views:
            tr = views["top"].sheet_rect()
            by1 = min(by1, 0.5 * (vr[3] + tr[1]))
        local_bounds = (vr[0] - bw - 26.0, by0, vr[2] + bw + 26.0, by1)
        ra = _find_free_spot(lay, frame, bw, bh, pref_ax, pad=2.0, step=4.0, bounds=local_bounds)
        if ra is not None:
            own = f"model_axes:{ref_name}"
            ox, oy = ra[0] + 2.0, ra[1] + 2.0
            sheet.add(Line(ox, oy, ox + L, oy, layer=DIMS, style="medium", owner=own))
            sheet.add(arrowhead((ox + L, oy), (1.0, 0.0), own, length=2.4, width=0.85))
            sheet.add(Text(ox + L + 2.2, oy, lx, fs, bold=True, anchor="start", layer=TEXT, owner=own, kind="label"))
            sheet.add(Line(ox, oy, ox, oy + L, layer=DIMS, style="medium", owner=own))
            sheet.add(arrowhead((ox, oy + L), (0.0, 1.0), own, length=2.4, width=0.85))
            sheet.add(Text(ox + 1.5, oy + L + 2.8, ly, fs, bold=True, anchor="start", layer=TEXT, owner=own, kind="label"))
            lay.rects.append((rect_inflate(ra, 1.5), "keepout"))
            placed_rects.append(ra)

    # 2. Build-plate orientation triad (BED X / BED Y / UP AXIS + caption)
    orient_raw = (getattr(print_spec, "orientation", None) or "+z").strip().upper()
    _VALID_AXES = {"+X", "-X", "+Y", "-Y", "+Z", "-Z"}
    if orient_raw not in _VALID_AXES:
        orient_raw = "+Z"
    orient_note = (getattr(print_spec, "orientation_note", None) or "").strip()
    orient_u = orient_note.upper()
    if "LOWER AIRFOIL" in orient_u or "FLAT ON LOWER" in orient_u:
        up_lbl = "NORMAL TO LOWER FACE (LAYERS)"
    elif "INBOARD" in orient_u or "LE AXIS" in orient_u:
        up_lbl = "NORMAL TO INBOARD FACE (LAYERS)"
    else:
        up_lbl = f"{orient_raw} UP (LAYERS)"
    caption = orient_note.upper() if orient_note else f"BUILD ORIENTATION: {orient_raw} UP"
    cap_lines = wrap_text(caption, fs, 76.0, bold=True) or [caption]

    L = 12.0
    tri_w = max(
        L + 3.0 + text_width("BED X", fs, True),
        L * 0.65 + 3.0 + text_width("BED Y", fs, True),
        2.0 + text_width(up_lbl, fs, True),
        max(text_width(ln, fs, True) for ln in cap_lines),
    ) + 4.0
    cap_pitch = fs + 1.3
    cap_h = len(cap_lines) * cap_pitch + 2.0
    tri_h = L + 6.5 + cap_h

    if "iso" in views:
        iso_r = views["iso"].sheet_rect()
    else:
        _iw = min(80.0, frame[2] - frame[0] - 12.0)
        _ih = min(80.0, frame[3] - frame[1] - 12.0)
        iso_r = (max(frame[0] + 6.0, frame[2] - _iw),
                 max(frame[1] + 6.0, frame[3] - _ih),
                 min(frame[2] - 6.0, frame[2] - 6.0),
                 min(frame[3] - 6.0, frame[3] - 6.0))
    pref_tri = [
        (iso_r[0], iso_r[1] - tri_h - 10.0),
        (tb[0], tb[3] + 4.0),
        (frame[2] - 5.0 - tri_w, tb[3] + 4.0),
        (frame[0] + 6.0, frame[1] + 6.0),
        (frame[0] + 6.0, frame[3] - 6.0 - tri_h),
        (frame[2] - 5.0 - tri_w, frame[3] - 6.0 - tri_h),
    ]
    rt = _find_free_spot(lay, frame, tri_w, tri_h, pref_tri, pad=2.5)
    if rt is not None:
        own = "build_dir"
        x = rt[0] + 2.0
        y = rt[1] + cap_h + 1.5
        sheet.add(Line(x, y, x + L, y, layer=DIMS, style="medium", owner=own))
        sheet.add(arrowhead((x + L, y), (1.0, 0.0), own, length=2.4, width=0.85))
        sheet.add(Text(x + L + 2.4, y, "BED X", fs, bold=True, anchor="start", layer=TEXT, owner=own, kind="label"))
        sheet.add(Line(x, y, x, y + L, layer=DIMS, style="medium", owner=own))
        sheet.add(arrowhead((x, y + L), (0.0, 1.0), own, length=2.4, width=0.85))
        sheet.add(Text(x + 2.0, y + L + 2.8, up_lbl, fs, bold=True, anchor="start", layer=TEXT, owner=own, kind="label"))
        dy_x, dy_y = L * 0.65, L * 0.55
        sheet.add(Line(x, y, x + dy_x, y + dy_y, layer=DIMS, style="medium", owner=own))
        sheet.add(arrowhead((x + dy_x, y + dy_y), (dy_x, dy_y), own, length=2.4, width=0.85))
        sheet.add(Text(x + dy_x + 2.4, y + dy_y + 0.8, "BED Y", fs, bold=True, anchor="start",
                       layer=TEXT, owner=own, kind="label"))
        for li, ln in enumerate(cap_lines):
            sheet.add(Text(x, y - 4.4 - li * cap_pitch, ln, fs, bold=True, anchor="start",
                           layer=TEXT, owner=own, kind="label"))
        lay.rects.append((rect_inflate(rt, 1.5), "keepout"))
        placed_rects.append(rt)

    return placed_rects
