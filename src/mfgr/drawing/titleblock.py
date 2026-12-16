"""Sheet border, title block and third-angle projection symbol."""

from __future__ import annotations

from collections.abc import Sequence
import contextvars

from .fmt import GENERAL_TOL_NAME
from .sheet import BORDER, TEXT, VISIBLE, Circle, Line, Poly, Rect, Sheet, Text, text_width, wrap_text

TB_W = 180.0
TB_H = 56.0
MARGIN = 10.0
EXTRA_ROW_H = 8.0
MIN_TITLE_FONT = 2.5
#: extra title-block fields from the shop config [(label, value)] for the sheet being drawn
#: (owner / IP holder, mass, variant, project): one more row on top of the block, up to 4 fields
TITLE_EXTRA: contextvars.ContextVar[tuple[tuple[str, str], ...]] = contextvars.ContextVar(
    "TITLE_EXTRA", default=()
)


def _resolve_extra(extra: Sequence[tuple[str, str]] | None = None) -> list[tuple[str, str]]:
    src = TITLE_EXTRA.get() if extra is None else extra
    return list(src or ())[:4]


def _extra_field_maxw(cw: float) -> float:
    return max(cw - 3.8, 4.0)


def _extra_col_widths(extra: list[tuple[str, str]]) -> list[float]:
    """Allocate proportional widths across TB_W so long PROJECT strings get room without overprinting."""
    if not extra:
        return []
    n = len(extra)
    if n == 1:
        return [TB_W]
    raw = [max(text_width(str(lbl).upper(), MIN_TITLE_FONT), text_width(str(val), MIN_TITLE_FONT)) + 4.0 for lbl, val in extra]
    # Keep short fields compact (floor 24 mm) and give remaining width proportionally to longer fields
    if max(raw) <= TB_W / n:
        return [TB_W / n] * n
    min_w = 24.0
    # Clamp weights so one very long field cannot crush neighbours below min_w
    ws = [max(min_w, r) for r in raw]
    tot = sum(ws)
    if tot <= TB_W:
        rem = TB_W - tot
        return [w + rem / n for w in ws]
    # Reserve min_w for each column, distribute (TB_W - n * min_w) by excess weight
    spare = max(0.0, TB_W - n * min_w)
    excess = [max(0.0, r - min_w) for r in raw]
    ex_sum = sum(excess) or 1.0
    return [min_w + spare * (e / ex_sum) for e in excess]


def _extra_row_height(extra: list[tuple[str, str]], val_fs: float = MIN_TITLE_FONT) -> float:
    """Return 8.0 mm when every extra field fits on one line, or expand cleanly for wrapped multi-line fields."""
    if not extra:
        return 0.0
    ws = _extra_col_widths(extra)
    max_lines = 1
    for (_, val), cw in zip(extra, ws):
        v = str(val or "").strip()
        if not v:
            continue
        maxw = _extra_field_maxw(cw)
        if text_width(v, val_fs) <= maxw:
            continue
        lines = wrap_title_lines(v, val_fs, maxw)
        max_lines = max(max_lines, len(lines))
    if max_lines <= 1:
        return EXTRA_ROW_H
    # 2.5 mm caption + gap + max_lines * pitch + bottom padding
    return round(max(EXTRA_ROW_H, 4.2 + max_lines * (val_fs * 1.25)), 2)


def tb_height(extra: Sequence[tuple[str, str]] | None = None) -> float:
    return TB_H + _extra_row_height(_resolve_extra(extra))


def frame_rect(sheet: Sheet) -> Rect:
    return (MARGIN, MARGIN, sheet.width - MARGIN, sheet.height - MARGIN)


def title_rect(sheet: Sheet, extra: Sequence[tuple[str, str]] | None = None) -> Rect:
    f = frame_rect(sheet)
    return (f[2] - TB_W, f[1], f[2], f[1] + tb_height(extra=extra))


def _fit(s: str, size: float, maxw: float, bold: bool = False, min_size: float = 2.0,
         floor: float | None = None) -> float:
    eff_floor = max(floor if floor is not None else min_size, 0.5)
    sz = max(size, eff_floor)
    while sz - 0.1 >= eff_floor - 1e-9 and text_width(s, sz, bold) > maxw:
        sz = round(sz - 0.1, 2)
    return max(sz, eff_floor)


def _split_long_token(tok: str, size: float, maxw: float, bold: bool) -> list[str]:
    """Break a single overlong token cleanly at hyphen/slash or character boundaries without ellipsis."""
    if text_width(tok, size, bold) <= maxw:
        return [tok]
    out: list[str] = []
    cur = ""
    for ch in tok:
        trial = cur + ch
        if cur and text_width(trial, size, bold) > maxw:
            out.append(cur)
            cur = ch
        else:
            cur = trial
    if cur:
        out.append(cur)
    return out


def wrap_title_lines(s: str, size: float, maxw: float, bold: bool = False) -> list[str]:
    """Wrap `s` across multiple lines at word boundaries so every line fits `maxw` at `size`
    (never clips or appends ellipsis)."""
    text = " ".join(str(s or "").split())
    if not text:
        return []
    if text_width(text, size, bold) <= maxw:
        return [text]
    words: list[str] = []
    for w in text.split(" "):
        words.extend(_split_long_token(w, size, maxw, bold))
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}" if cur else w
        if cur and text_width(trial, size, bold) > maxw:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def draw_border(sheet: Sheet) -> None:
    f = frame_rect(sheet)
    sheet.add(Poly([(f[0], f[1]), (f[2], f[1]), (f[2], f[3]), (f[0], f[3])], layer=BORDER, style="border",
                   closed=True, owner="border"))
    # centring marks at mid sides
    mx, my = sheet.width / 2, sheet.height / 2
    for x1, y1, x2, y2 in ((mx, 0, mx, f[1]), (mx, f[3], mx, sheet.height), (0, my, f[0], my),
                           (f[2], my, sheet.width, my)):
        sheet.add(Line(x1, y1, x2, y2, layer=BORDER, style="medium", owner="border"))


def third_angle_symbol(sheet: Sheet, x: float, y: float, h: float = 9.0) -> None:
    """Truncated cone: end view (two circles) left, side view right, small end
    toward the circles (third-angle)."""
    own = "title"
    R, r = h / 2, h / 4
    cx, cy = x + R, y + R
    sheet.add(Circle(cx, cy, R, layer=BORDER, style="medium", owner=own))
    sheet.add(Circle(cx, cy, r, layer=BORDER, style="medium", owner=own))
    x0 = cx + R + 3.0
    L = 1.3 * h
    sheet.add(Poly([(x0, cy - r), (x0 + L, cy - R), (x0 + L, cy + R), (x0, cy + r)], layer=BORDER,
                   style="medium", closed=True, owner=own))
    # centre lines (bounded so vertical centerline never protrudes across cell divider)
    ov = min(1.5, max(0.35, h * 0.12))
    sheet.add(Line(cx - R - ov, cy, x0 + L + ov, cy, layer=BORDER, style="center", owner=own))
    sheet.add(Line(cx, cy - R - ov, cx, cy + R + ov, layer=BORDER, style="center", owner=own))


def draw_title_block(sheet: Sheet, *, part_number: str, revision: str, description: str, material: str,
                     finish: str, scale: str, sheet_no: str, date: str, size: str,
                     show_projection: bool = True, tol_note: str | None = None,
                     tolerance_note: str | None = None,
                     drawn_by: str = "", checked_by: str = "", approved_by: str = "",
                     extra: Sequence[tuple[str, str]] | None = None) -> Rect:
    extra_items = _resolve_extra(extra)
    tb = title_rect(sheet, extra=extra_items)
    x0, y0, x1, y1 = tb
    own = "title"

    def box(a, b, c, d):
        sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)], layer=BORDER, style="medium", closed=True, owner=own))

    def field(a, b, c, d, label, value, vsize=3.5, bold=False):
        box(a, b, c, d)
        lbl_sz = MIN_TITLE_FONT
        lbl_y = d - 1.55
        sheet.add(Text(a + 1.2, lbl_y, label, lbl_sz, layer=TEXT, anchor="start", owner=own, kind="title"))
        if not value:
            return
        maxw = _extra_field_maxw(c - a)
        val_top = lbl_y - 0.55 * lbl_sz
        val_bot = b + 0.5
        avail_h = max(val_top - val_bot, MIN_TITLE_FONT)
        max_single = min(vsize, max(MIN_TITLE_FONT, avail_h - 0.6))
        s = _fit(value, max_single, maxw, bold, floor=MIN_TITLE_FONT)
        if text_width(value, s, bold) <= maxw:
            sheet.add(Text(a + 1.2, (val_bot + val_top) / 2.0, value, s, layer=TEXT, anchor="start", bold=bold,
                           owner=own, kind="title"))
            return
        best_fs = MIN_TITLE_FONT
        best_lines = wrap_title_lines(value, MIN_TITLE_FONT, maxw, bold=bold)
        if len(best_lines) == 1:
            yc = (val_bot + val_top) / 2.0
            sheet.add(Text(a + 1.2, yc, best_lines[0], best_fs, layer=TEXT, anchor="start", bold=bold,
                           owner=own, kind="title"))
            return
        y_hi = val_top - 0.50 * best_fs
        y_lo = val_bot + 0.50 * best_fs
        usable_span = max(y_hi - y_lo, 0.4)
        pitch = min(best_fs * 1.15, usable_span / (len(best_lines) - 1))
        span = pitch * (len(best_lines) - 1)
        y_mid = (y_hi + y_lo) / 2.0
        y_start = min(y_hi, y_mid + span / 2.0)
        for li, ln in enumerate(best_lines):
            yc = max(b + 0.5 * best_fs + 0.1, min(val_top - 0.5 * best_fs, y_start - li * pitch))
            sheet.add(Text(a + 1.2, yc, ln, best_fs, layer=TEXT, anchor="start", bold=bold,
                           owner=own, kind="title"))

    box(x0, y0, x1, y1)
    if extra_items:
        # the shop's extra fields: one row on top (proportional widths, expanding cleanly if wrapped)
        ytop = y1
        y1 = y1 - _extra_row_height(extra_items)
        ws = _extra_col_widths(extra_items)
        cx = x0
        for (label, value), cw in zip(extra_items, ws):
            field(cx, y1, cx + cw, ytop, str(label).upper(), str(value), vsize=3.0)
            cx += cw
    rows = [y0, y0 + 8, y0 + 16, y0 + 24, y0 + 34, y0 + 46, y1]
    # top: description (title)
    title_val = (description or "").strip().upper() or part_number
    field(x0, rows[5], x1, rows[6], "TITLE", title_val, vsize=5.0, bold=True)
    # part number / revision
    field(x0, rows[4], x1 - 30, rows[5], "PART NUMBER", part_number, vsize=5.0, bold=True)
    field(x1 - 30, rows[4], x1, rows[5], "REV", revision, vsize=5.0, bold=True)
    # material / finish
    field(x0, rows[3], x0 + 110, rows[4], "MATERIAL", material)
    field(x0 + 110, rows[3], x1, rows[4], "FINISH", finish)
    # tolerances + optional projection symbol (omitted on isometric-only sheets)
    eff_tol = tol_note if tol_note is not None else tolerance_note
    tol = eff_tol if eff_tol is not None else f"UNLESS OTHERWISE SPECIFIED: DIMENSIONS IN MM, GENERAL TOLERANCES {GENERAL_TOL_NAME}"
    tol_x1 = x1 - 40 if show_projection else x1
    box(x0, rows[2], tol_x1, rows[3])
    tol_maxw = (tol_x1 - x0) - 2.4
    tol_lines = wrap_title_lines(tol, MIN_TITLE_FONT, tol_maxw, bold=False)
    if len(tol_lines) == 1:
        sheet.add(Text(x0 + 1.2, (rows[2] + rows[3]) / 2.0, tol_lines[0], MIN_TITLE_FONT, layer=TEXT,
                       anchor="start", owner=own, kind="title"))
    else:
        n = len(tol_lines)
        pitch = min(MIN_TITLE_FONT * 1.12, (rows[3] - rows[2] - 1.6) / max(n, 1))
        ymid = (rows[2] + rows[3]) / 2.0
        span = pitch * (n - 1)
        for idx, line in enumerate(tol_lines):
            yc = ymid + span / 2.0 - idx * pitch
            sheet.add(Text(x0 + 1.2, yc, line, MIN_TITLE_FONT, layer=TEXT, anchor="start", owner=own, kind="title"))
    if show_projection:
        box(x1 - 40, rows[2], x1, rows[3])
        third_angle_symbol(sheet, x1 - 40 + 6, rows[2] + 1.0, h=6.0)
    # scale / size / sheet / date
    w4 = TB_W / 4
    field(x0, rows[1], x0 + w4, rows[2], "SCALE", scale)
    field(x0 + w4, rows[1], x0 + 2 * w4, rows[2], "SIZE", size)
    field(x0 + 2 * w4, rows[1], x0 + 3 * w4, rows[2], "SHEET", sheet_no)
    field(x0 + 3 * w4, rows[1], x1, rows[2], "DATE", date)
    # drawn / checked / approved (left blank until genuine sign-off exists)
    w3 = TB_W / 3
    field(x0, rows[0], x0 + w3, rows[1], "DRAWN", drawn_by)
    field(x0 + w3, rows[0], x0 + 2 * w3, rows[1], "CHECKED", checked_by)
    field(x0 + 2 * w3, rows[0], x1, rows[1], "APPROVED", approved_by)
    return tb


# ---------------------------------------------------------------- ASME Y14.1 / Y14.35 / Y14.100 blocks
OUTER_MARGIN_ZONED = 8.0
ZONE_BAND = 6.0
INNER_MARGIN_ZONED = OUTER_MARGIN_ZONED + ZONE_BAND  # 14.0 mm
MIN_FONT_Y142M = 2.50
ASME_TB_W = 196.0
ASME_TB_H = 80.0


def zoned_frame_rect(sheet: Sheet) -> Rect:
    """Drawable inner frame inside the ASME Y14.100 alphanumeric zone channel."""
    m = INNER_MARGIN_ZONED
    return (m, m, sheet.width - m, sheet.height - m)


def _fit_floor(s: str, size: float, maxw: float, bold: bool = False, floor: float = 2.50) -> float:
    cur = max(size, floor)
    while cur > floor and text_width(s, cur, bold) > maxw:
        cur = max(floor, round(cur - 0.08, 3))
    return max(cur, floor)


def _fit_y142m(s: str, size: float, maxw: float, bold: bool = False) -> float:
    """Shrink font size down to ASME Y14.2M 2.50 mm minimum floor (never below 2.50 mm)."""
    return _fit_floor(s, size, maxw, bold=bold, floor=MIN_FONT_Y142M)


def draw_zoned_border(
    sheet: Sheet,
    *,
    outer_margin: float = OUTER_MARGIN_ZONED,
    zone_band: float = ZONE_BAND,
    zones_x: int | None = None,
    zones_y: int | None = None,
    min_font_mm: float | None = None,
) -> Rect:
    """ASME Y14.1 / Y14.100 zoned sheet border: outer trim box, inner frame, numbered horizontal
    zones (right-to-left 1..N) and lettered vertical zones (bottom-to-top A..D/F), plus centring
    marks. Returns the usable inner frame rect (fx0, fy0, fx1, fy1)."""
    ox0, oy0 = outer_margin, outer_margin
    ox1, oy1 = sheet.width - outer_margin, sheet.height - outer_margin
    fx0, fy0 = ox0 + zone_band, oy0 + zone_band
    fx1, fy1 = ox1 - zone_band, oy1 - zone_band
    is_inst = min_font_mm is not None
    own = "border"
    sheet.add(Poly([(ox0, oy0), (ox1, oy0), (ox1, oy1), (ox0, oy1)], layer=BORDER,
                   style="medium" if is_inst else "thin", closed=True, owner=own))
    sheet.add(Poly([(fx0, fy0), (fx1, fy0), (fx1, fy1), (fx0, fy1)], layer=BORDER, style="border",
                   closed=True, owner=own))
    nx = zones_x if zones_x is not None else (
        8 if is_inst else (12 if sheet.width >= 800.0 else (8 if sheet.width >= 500.0 else 6))
    )
    ny = zones_y if zones_y is not None else (
        4 if is_inst else (6 if sheet.height >= 550.0 else 4)
    )
    z_fs = max(2.6, min_font_mm) if is_inst else 2.7
    z_own = "border" if is_inst else "zone"
    z_kind = "label" if is_inst else "title"
    dx = (fx1 - fx0) / nx
    for i in range(nx):
        xc = fx0 + (i + 0.5) * dx
        lbl = str(nx - i)  # ASME Y14.1: right-to-left 1..N
        if i > 0:
            xt = fx0 + i * dx
            sheet.add(Line(xt, oy0, xt, fy0, layer=BORDER, style="thin", owner=own))
            sheet.add(Line(xt, fy1, xt, oy1, layer=BORDER, style="thin", owner=own))
        sheet.add(Text(xc, oy0 + zone_band / 2.0, lbl, z_fs, bold=True, layer=TEXT, owner=z_own, kind=z_kind))
        sheet.add(Text(xc, fy1 + zone_band / 2.0, lbl, z_fs, bold=True, layer=TEXT, owner=z_own, kind=z_kind))
    dy = (fy1 - fy0) / ny
    for j in range(ny):
        yc = fy0 + (j + 0.5) * dy
        lbl = chr(ord("A") + j)  # ASME Y14.1: bottom-to-top A..D/F
        if j > 0:
            yt = fy0 + j * dy
            sheet.add(Line(ox0, yt, fx0, yt, layer=BORDER, style="thin", owner=own))
            sheet.add(Line(fx1, yt, ox1, yt, layer=BORDER, style="thin", owner=own))
        sheet.add(Text(ox0 + zone_band / 2.0, yc, lbl, z_fs, bold=True, layer=TEXT, owner=z_own, kind=z_kind))
        sheet.add(Text(fx1 + zone_band / 2.0, yc, lbl, z_fs, bold=True, layer=TEXT, owner=z_own, kind=z_kind))
    # Mid-edge centring ticks extending into the trim margin
    mx, my = sheet.width / 2.0, sheet.height / 2.0
    for x1, y1, x2, y2 in ((mx, 0.0, mx, oy0), (mx, oy1, mx, sheet.height),
                           (0.0, my, ox0, my), (ox1, my, sheet.width, my)):
        sheet.add(Line(x1, y1, x2, y2, layer=BORDER, style="medium", owner=own))
    return (fx0, fy0, fx1, fy1)


def _rev_columns(eff_width: float) -> list[tuple[str, float, str]]:
    """Return positive, bounded revision-table columns totaling ``eff_width``."""
    eff = max(20.0, float(eff_width))
    base = [("REV", 22.0, "middle"), ("ZONE", 18.0, "middle"), ("DESCRIPTION", 40.0, "start"), ("DATE", 28.0, "middle"), ("APPR", 22.0, "middle")]
    if eff >= 130.0:
        return [
            ("REV", 22.0, "middle"),
            ("ZONE", 18.0, "middle"),
            ("DESCRIPTION", eff - 90.0, "start"),
            ("DATE", 28.0, "middle"),
            ("APPR", 22.0, "middle"),
        ]
    scale = eff / 130.0
    return [(cname, cw * scale, anch) for cname, cw, anch in base]


def _wrap_rev_cell(val: str, fs: float, cw: float, *, bold: bool = False) -> tuple[float, list[str]]:
    maxw = max(cw - 2.4, 3.0)
    eff_fs = _fit_floor(val, fs, maxw, bold=bold, floor=MIN_FONT_Y142M)
    if text_width(val, eff_fs, bold=bold) <= maxw:
        return eff_fs, [val]
    return eff_fs, wrap_title_lines(val, eff_fs, maxw, bold=bold)


def _draw_revision_block_rows(
    sheet: Sheet,
    rows: list[tuple[str, str, str, str, str]] | None = None,
    rev: str = "A",
    date: str = "",
    width: float = ASME_TB_W,
) -> Rect:
    """ASME Y14.35 Revision History Block anchored top-right inside the zoned frame (tuple-rows style)."""
    fx0, fy0, fx1, fy1 = zoned_frame_rect(sheet)
    if rows is None:
        rows = [(rev, "ALL", f"Rev {rev} baseline (pending sign-off)", date, "")]
    own = "revblock"
    eff_w = min(float(width), max(20.0, fx1 - fx0))
    cols = _rev_columns(eff_w)
    w_tot = sum(c[1] for c in cols)
    x0, x1 = fx1 - w_tot, fx1
    hdr1_h, hdr2_h = 6.0, 5.4
    fs = 2.55
    pitch = MIN_FONT_Y142M + 0.9
    rendered_rows: list[tuple[list[tuple[float, list[str]]], float]] = []
    for r_row in rows:
        vals = list(r_row) + [""] * max(0, 5 - len(r_row))
        cells = [
            _wrap_rev_cell(str(v), fs, cw, bold=(cname == "REV")) if v else (MIN_FONT_Y142M, [])
            for (cname, cw, _), v in zip(cols, vals[:5])
        ]
        max_l = max((len(lns) for _, lns in cells), default=1)
        rh = max(5.8, max_l * pitch + 2.2)
        rendered_rows.append((cells, rh))
    tot_h = hdr1_h + hdr2_h + sum(rh for _, rh in rendered_rows)
    y1, y0 = fy1, fy1 - tot_h

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=VISIBLE, style="thin", fill_rgb=(1.0, 1.0, 1.0), stroke=False, owner=own))
    sheet.add(Poly([(x0, y1 - hdr1_h), (x1, y1 - hdr1_h), (x1, y1), (x0, y1)],
                   layer=VISIBLE, style="thin", fill_rgb=(0.94, 0.95, 0.97), stroke=False, owner=own))
    sheet.add(Text((x0 + x1) / 2.0, y1 - hdr1_h / 2.0, "REVISIONS", 2.8, bold=True, layer=TEXT, owner=own, kind="title"))
    y_cur = y1 - hdr1_h
    sheet.add(Line(x0, y_cur, x1, y_cur, layer=BORDER, style="medium", owner=own))

    y_col_bot = y_cur - hdr2_h
    cx = x0
    for cname, cw, _ in cols:
        hdr_fs = _fit_y142m(cname, MIN_FONT_Y142M, max(cw - 1.6, 3.0), bold=True)
        sheet.add(Text(cx + cw / 2.0, (y_cur + y_col_bot) / 2.0, cname, hdr_fs, bold=True,
                       layer=TEXT, owner=own, kind="title"))
        cx += cw
    sheet.add(Line(x0, y_col_bot, x1, y_col_bot, layer=BORDER, style="medium", owner=own))

    y_row = y_col_bot
    for cells, rh in rendered_rows:
        y_next = y_row - rh
        yc = (y_row + y_next) / 2.0
        cx = x0
        for (cname, cw, anc), (cfs, lns) in zip(cols, cells):
            if lns:
                tx = cx + cw / 2.0 if anc == "middle" else cx + 1.2
                blk_h = len(lns) * pitch
                y_start = yc + (blk_h - pitch) / 2.0
                for li, ln in enumerate(lns):
                    sheet.add(Text(tx, y_start - li * pitch, ln, cfs, bold=(cname == "REV"),
                                   anchor=anc, layer=TEXT, owner=own, kind="title"))
            cx += cw
        sheet.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="thin", owner=own))
        y_row = y_next

    cx = x0
    for _, cw, _ in cols[:-1]:
        cx += cw
        sheet.add(Line(cx, y0, cx, y1 - hdr1_h, layer=BORDER, style="thin", owner=own))
    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=BORDER, style="medium", closed=True, owner=own))
    return (x0, y0, x1, y1)


def draw_revision_block(
    sheet: Sheet,
    revisions: list[dict] | None = None,
    *,
    frame: Rect | None = None,
    rows: list[tuple[str, str, str, str, str]] | None = None,
    rev: str = "A",
    date: str = "",
    width: float = ASME_TB_W,
    min_font_mm: float = 2.50,
) -> Rect:
    """ASME Y14.35 revision history table anchored to the upper-right corner of ``frame`` (or zoned
    frame when ``frame`` is omitted). Supports both dict-list ``revisions`` (wrapped multi-line
    descriptions) and tuple-list ``rows`` call patterns."""
    if frame is None and revisions is None:
        return _draw_revision_block_rows(sheet, rows=rows, rev=rev, date=date, width=width)
    if revisions is None:
        revisions = [
            {"rev": r[0], "zone": r[1], "description": r[2], "date": r[3], "appr": r[4] if len(r) > 4 else ""}
            for r in (rows or [(rev, "ALL", f"Rev {rev} baseline (pending sign-off)", date, "")])
        ]
    fx0, _, fx1, fy1 = frame if frame is not None else zoned_frame_rect(sheet)
    eff_w = min(float(width), max(20.0, fx1 - fx0))
    cols = _rev_columns(eff_w)
    x0, x1 = fx1 - eff_w, fx1
    own = "revblock"
    fs = max(2.50, min_font_mm)
    title_h = 6.5
    head_h = 6.5
    line_pitch = fs + 1.0
    row_specs: list[tuple[list[tuple[float, list[str]]], float]] = []
    for r in revisions:
        vals = [
            str(r.get("rev", "")),
            str(r.get("zone", "ALL")),
            str(r.get("description") or r.get("desc") or ""),
            str(r.get("date", "")),
            str(r.get("appr", "")),
        ]
        cells = [
            _wrap_rev_cell(v, fs, cw, bold=(ci == 0)) if v else (MIN_FONT_Y142M, [])
            for ci, ((_, cw, _), v) in enumerate(zip(cols, vals))
        ]
        max_l = max((len(lns) for _, lns in cells), default=1)
        rh = max(6.8, max_l * line_pitch + 2.6)
        row_specs.append((cells, rh))
    total_h = title_h + head_h + sum(rh for _, rh in row_specs)
    y0, y1 = fy1 - total_h, fy1

    # Header band tint
    hdr_bot = y1 - title_h - head_h
    sheet.add(Poly([(x0, hdr_bot), (x1, hdr_bot), (x1, y1), (x0, y1)],
                   layer=BORDER, style="thin", fill_rgb=(0.93, 0.95, 0.97), stroke=False, owner=own))
    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer=BORDER, style="medium", closed=True, owner=own))
    sheet.add(Text((x0 + x1) / 2.0, y1 - title_h / 2.0, "REVISIONS", max(2.6, fs), bold=True,
                   layer=TEXT, owner=own, kind="title"))
    y_hdr = y1 - title_h
    sheet.add(Line(x0, y_hdr, x1, y_hdr, layer=BORDER, style="thin", owner=own))
    sheet.add(Line(x0, hdr_bot, x1, hdr_bot, layer=BORDER, style="medium", owner=own))
    cx = x0
    for idx, (cname, cw, _) in enumerate(cols):
        hdr_fs = _fit_floor(cname, fs, max(cw - 1.6, 3.0), bold=True, floor=MIN_FONT_Y142M)
        sheet.add(Text(cx + cw / 2.0, hdr_bot + head_h / 2.0, cname, hdr_fs, bold=True,
                       layer=TEXT, owner=own, kind="title"))
        if idx > 0:
            sheet.add(Line(cx, y0, cx, y_hdr, layer=BORDER, style="thin", owner=own))
        cx += cw
    y_cur = hdr_bot
    for cells, rh in row_specs:
        y_next = y_cur - rh
        sheet.add(Line(x0, y_next, x1, y_next, layer=BORDER, style="thin", owner=own))
        yc = (y_cur + y_next) / 2.0
        cx = x0
        for ci, ((_, cw, anch), (vfs, lns)) in enumerate(zip(cols, cells)):
            if lns:
                tx = cx + cw / 2.0 if anch == "middle" else cx + 1.5
                block_h = len(lns) * line_pitch
                y_start = yc + (block_h - line_pitch) / 2.0
                for li, ln in enumerate(lns):
                    sheet.add(Text(tx, y_start - li * line_pitch, ln, vfs, anchor=anch, bold=(ci == 0),
                                   layer=TEXT, owner=own, kind="title"))
            cx += cw
        y_cur = y_next
    return (x0, y0, x1, y1)


_PRE_RELEASE_MARKERS = (
    "PRE-RELEASE",
    "PRERELEASE",
    "CHECK PRINT",
    "DRAFT",
    "PENDING",
    "WIP",
    "HOLD",
    "PRELIM",
    "UNAPPROVED",
)
_RELEASED_TOKENS = ("ISSUED", "RELEASED", "APPROVED", "SHIPPED", "PRODUCTION", "SIGNED")


def _resolve_release_status(checked_by: str, approved_by: str, release_status: str) -> str:
    """Gate ISSUED/RELEASED/APPROVED status behind non-empty CHECKED and APPROVED sign-offs."""
    signed = bool(str(checked_by or "").strip()) and bool(str(approved_by or "").strip())
    req = str(release_status or "").strip()
    up = req.upper()
    if signed:
        return req or "ISSUED"
    is_explicit_pre = bool(req) and any(m in up for m in _PRE_RELEASE_MARKERS) and not any(
        r in up for r in _RELEASED_TOKENS
    )
    if is_explicit_pre:
        return req
    return "PRE-RELEASE — CHECK PRINT"


def _status_fill_rgb(checked_by: str, approved_by: str, status_text: str) -> tuple[float, float, float]:
    signed = bool(str(checked_by or "").strip()) and bool(str(approved_by or "").strip())
    up = str(status_text or "").strip().upper()
    is_released = (
        signed
        and any(tok in up for tok in _RELEASED_TOKENS)
        and not any(pre in up for pre in _PRE_RELEASE_MARKERS)
    )
    return (0.92, 0.96, 0.92) if is_released else (0.98, 0.95, 0.88)


def _draw_tb_field(
    sheet: Sheet,
    a: float,
    b: float,
    c: float,
    d: float,
    label: str,
    value: str,
    *,
    vsize: float = 2.8,
    bold: bool = False,
    min_font_mm: float = 2.50,
    owner: str = "title",
    fill_rgb: tuple[float, float, float] | None = None,
) -> None:
    if fill_rgb is not None:
        sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)], layer=BORDER, style="thin",
                       fill_rgb=fill_rgb, stroke=False, owner=owner))
    sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)], layer=BORDER, style="medium", closed=True, owner=owner))
    lbl_fs = max(2.50, min_font_mm)
    lbl_y = d - lbl_fs * 0.72 - 0.6
    sheet.add(Text(a + 1.4, lbl_y, label, lbl_fs, layer=TEXT, anchor="start", owner=owner, kind="title"))
    if not value:
        return
    max_w = max((c - a) - 2.8, 4.0)
    val_top = lbl_y - lbl_fs * 0.55 - 0.6
    val_bot = b + 0.8
    avail_h = max(val_top - val_bot, lbl_fs)
    # Try single line at shrunk-to-floor font first; if still wider than cell, wrap across lines
    single_fs = _fit_floor(value, vsize, max_w, bold=bold, floor=lbl_fs)
    if text_width(value, single_fs, bold) <= max_w:
        sheet.add(Text(a + 1.4, (val_top + val_bot) / 2.0, value, single_fs, layer=TEXT,
                       anchor="start", bold=bold, owner=owner, kind="title"))
    else:
        lines = wrap_text(value, lbl_fs, max_w, bold=bold)
        pitch = min(lbl_fs + 0.7, avail_h / max(len(lines), 1))
        block_h = len(lines) * pitch
        y_mid = (val_top + val_bot) / 2.0
        y0 = y_mid + (block_h - pitch) / 2.0
        for li, ln in enumerate(lines):
            sheet.add(Text(a + 1.4, y0 - li * pitch, ln, lbl_fs, layer=TEXT,
                           anchor="start", bold=bold, owner=owner, kind="title"))


def _draw_asme_title_block_detail(
    sheet: Sheet,
    *,
    part_number: str,
    revision: str,
    description: str,
    material: str,
    finish: str,
    scale: str,
    sheet_no: str,
    date: str,
    size: str | None = None,
    owner: str = "",
    project: str = "",
    variant: str = "",
    mass: str = "-",
    drawing_type: str = "DETAIL PART",
    drawn_by: str = "",
    checked_by: str = "",
    approved_by: str = "",
    status: str | None = None,
) -> Rect:
    """ASME Y14.100 detail-part title block (80 mm tall, >= 2.50 mm lettering, CHECK PRINT gating)."""
    fx0, fy0, fx1, fy1 = zoned_frame_rect(sheet)
    eff_w = min(ASME_TB_W, max(20.0, fx1 - fx0))
    sc_x = eff_w / ASME_TB_W
    x0, y0, x1, y1 = fx1 - eff_w, fy0, fx1, fy0 + ASME_TB_H
    own = "title"

    def _sx(dx: float) -> float:
        return x0 + dx * sc_x

    def box(a: float, b: float, c: float, d: float, style: str = "thin", fill_rgb=None) -> None:
        if fill_rgb is not None:
            sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)],
                           layer=VISIBLE, style="thin", fill_rgb=fill_rgb, stroke=False, owner=own))
        sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)],
                       layer=BORDER, style=style, closed=True, owner=own))

    def field(a: float, b: float, c: float, d: float, label: str, value: str,
              vsize: float = 3.0, bold: bool = False, fill_rgb=None) -> None:
        box(a, b, c, d, style="thin", fill_rgb=fill_rgb)
        lfs = _fit_y142m(label, MIN_FONT_Y142M, max((c - a) - 2.0, 4.0), bold=False)
        sheet.add(Text(a + 1.2, d - 2.1, label, lfs, layer=TEXT, anchor="start", owner=own, kind="title"))
        if value:
            sfs = _fit_y142m(value, max(MIN_FONT_Y142M, vsize), max((c - a) - 2.4, 4.0), bold=bold)
            sheet.add(Text(a + 1.2, b + (d - b - 3.8) / 2.0 + 0.3, value, sfs,
                           layer=TEXT, anchor="start", bold=bold, owner=own, kind="title"))

    box(x0, y0, x1, y1, style="border", fill_rgb=(1.0, 1.0, 1.0))

    r = [y0, y0 + 10.5, y0 + 21.0, y0 + 32.5, y0 + 44.0, y0 + 56.5, y0 + 69.0, y0 + 80.0]

    top_cols = [
        ("OWNER / IP", owner or "-", 52.0 * sc_x),
        ("PROJECT", project or "-", 64.0 * sc_x),
        ("VARIANT", variant or "-", 36.0 * sc_x),
        ("MASS", mass or "-", eff_w - (52.0 + 64.0 + 36.0) * sc_x),
    ]
    cx = x0
    for lbl, val, cw in top_cols:
        field(cx, r[6], cx + cw, r[7], lbl, val, vsize=2.7, fill_rgb=(0.96, 0.97, 0.98))
        cx += cw

    title_val = (description or "").strip().upper() or part_number
    field(x0, r[5], x1 - 52.0 * sc_x, r[6], "TITLE", title_val, vsize=3.8, bold=True)
    field(x1 - 52.0 * sc_x, r[5], x1, r[6], "TYPE (Y14.24)", drawing_type.upper(), vsize=2.65, bold=True)

    field(x0, r[4], x1 - 40.0 * sc_x, r[5], "DRAWING / PART NUMBER", part_number, vsize=4.2, bold=True)
    field(x1 - 40.0 * sc_x, r[4], x1, r[5], "REV", revision, vsize=3.8, bold=True)

    field(x0, r[3], _sx(98.0), r[4], "MATERIAL / SPEC", material or "SEE NOTES", vsize=2.7)
    field(_sx(98.0), r[3], x1, r[4], "FINISH / PROCESS", finish or "SEE NOTES", vsize=2.65)

    tol_right = x1 - 38.0 * sc_x
    box(x0, r[2], tol_right, r[3], style="thin")
    t1 = "UNLESS NOTED: DIMS IN mm. THIRD-ANGLE PROJECTION."
    t2 = "ASME Y14.5-2018. GENERAL TOLERANCES PER NOTE 2."
    max_tw = max((tol_right - x0) - 2.4, 4.0)
    sheet.add(Text(x0 + 1.2, r[2] + 8.0, t1, _fit_y142m(t1, 2.55, max_tw), layer=TEXT, anchor="start", owner=own, kind="title"))
    sheet.add(Text(x0 + 1.2, r[2] + 3.2, t2, _fit_y142m(t2, 2.55, max_tw), layer=TEXT, anchor="start", owner=own, kind="title"))
    box(tol_right, r[2], x1, r[3], style="thin")
    third_angle_symbol(sheet, tol_right + 6.5 * sc_x, r[2] + 2.0, h=min(7.5, 7.5 * sc_x + 1.0))

    chk = str(checked_by or "").strip()
    app = str(approved_by or "").strip()
    eff_status = _resolve_release_status(chk, app, status or "")
    status_fill = _status_fill_rgb(chk, app, eff_status)
    eff_size = str(size or "").strip() or sheet.size_name
    field(x0, r[1], _sx(56.0), r[2], "SCALE", scale, vsize=2.85, bold=True)
    field(_sx(56.0), r[1], _sx(80.0), r[2], "SIZE", eff_size, vsize=2.85, bold=True)
    field(_sx(80.0), r[1], _sx(114.0), r[2], "SHEET", sheet_no, vsize=2.85, bold=True)
    field(_sx(114.0), r[1], _sx(152.0), r[2], "DATE", date, vsize=2.80)
    field(_sx(152.0), r[1], x1, r[2], "STATUS", eff_status, vsize=2.65, bold=True, fill_rgb=status_fill)

    drawn_str = str(drawn_by or "").strip() or "AUTO"
    field(x0, r[0], _sx(84.0), r[1], "DRAWN", drawn_str, vsize=2.55)
    field(_sx(84.0), r[0], _sx(140.0), r[1], "CHECKED", chk or "PENDING", vsize=2.55)
    field(_sx(140.0), r[0], x1, r[1], "APPROVED", app or "PENDING", vsize=2.55)

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                   layer=BORDER, style="border", closed=True, owner=own))
    return (x0, y0, x1, y1)


def draw_asme_title_block(
    sheet: Sheet,
    *,
    frame: Rect | None = None,
    part_number: str,
    revision: str,
    description: str,
    material: str,
    finish: str,
    scale: str,
    sheet_no: str,
    date: str,
    size: str | None = None,
    owner: str = "",
    project: str = "",
    mass: str = "",
    variant: str = "",
    drawing_type: str = "ASSEMBLY",
    drawn_by: str = "",
    checked_by: str = "",
    approved_by: str = "",
    release_status: str = "",
    status: str | None = None,
    tolerance_lines: tuple[str, ...] = (
        "UNLESS NOTED: DIMS IN mm, THIRD-ANGLE (ASME Y14.5-2018).",
        "GEN TOL: LINEAR +/-0.5, ANG +/-0.5 DEG; PART TOL PER DWG.",
    ),
    show_third_angle: bool = True,
    width: float = ASME_TB_W,
    min_font_mm: float = 2.50,
) -> Rect:
    """Full ASME Y14.100 Sheet 1 Title Block with strict >=2.50 mm lettering, zero ellipsis
    truncation, explicit mass/variant fields, and automated release-status gating. Dispatches
    between the framed installation/assembly block (when ``frame`` is given) and the detail-part
    block (when ``frame`` is omitted)."""
    if frame is None:
        return _draw_asme_title_block_detail(
            sheet,
            part_number=part_number,
            revision=revision,
            description=description,
            material=material,
            finish=finish,
            scale=scale,
            sheet_no=sheet_no,
            date=date,
            size=size,
            owner=owner,
            project=project,
            variant=variant,
            mass=mass or "-",
            drawing_type=drawing_type,
            drawn_by=drawn_by,
            checked_by=checked_by,
            approved_by=approved_by,
            status=status or release_status or None,
        )
    fx0, fy0, fx1, _ = frame
    eff_w = min(float(width), max(20.0, fx1 - fx0))
    sc_x = eff_w / ASME_TB_W
    x0, x1 = fx1 - eff_w, fx1

    def _sx(dx: float) -> float:
        return x0 + dx * sc_x

    # Bottom-up row heights (every row >= 10.0 mm so 2.50 mm labels + values never collide)
    heights = [10.0, 10.0, 11.5, 10.5, 12.0, 14.0, 10.5]  # total 78.5 mm
    ys = [fy0]
    for h in heights:
        ys.append(ys[-1] + h)
    y0, y1 = ys[0], ys[-1]
    chk = str(checked_by or "").strip()
    app = str(approved_by or "").strip()
    eff_status = _resolve_release_status(chk, app, release_status or (status or ""))
    status_fill = _status_fill_rgb(chk, app, eff_status)
    own = "title"

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer=BORDER, style="border", closed=True, owner=own))
    # Row 7 (top): OWNER | PROJECT | VARIANT | MASS
    _draw_tb_field(sheet, x0, ys[6], _sx(52.0), ys[7], "OWNER / IP", owner,
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(52.0), ys[6], _sx(110.0), ys[7], "PROJECT", project,
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(110.0), ys[6], _sx(144.0), ys[7], "VARIANT", variant,
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(144.0), ys[6], x1, ys[7], "MASS", mass,
                   vsize=2.6, bold=True, min_font_mm=min_font_mm, owner=own)
    # Row 6: TITLE | TYPE
    title_val = (description or "").strip().upper() or part_number
    _draw_tb_field(sheet, x0, ys[5], x1 - 44.0 * sc_x, ys[6], "TITLE", title_val,
                   vsize=3.6, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, x1 - 44.0 * sc_x, ys[5], x1, ys[6], "TYPE (Y14.24)", drawing_type.upper(),
                   vsize=2.8, bold=True, min_font_mm=min_font_mm, owner=own)
    # Row 5: DRAWING / PART NUMBER | REV | RELEASE STATUS
    _draw_tb_field(sheet, x0, ys[4], _sx(88.0), ys[5], "DRAWING / PART NUMBER", part_number,
                   vsize=4.2, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(88.0), ys[4], _sx(114.0), ys[5], "REV", revision,
                   vsize=4.0, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(114.0), ys[4], x1, ys[5], "RELEASE STATUS", eff_status,
                   vsize=2.6, bold=True, min_font_mm=min_font_mm, owner=own, fill_rgb=status_fill)
    # Row 4: MATERIAL / SPEC | FINISH / PROCESS
    _draw_tb_field(sheet, x0, ys[3], _sx(104.0), ys[4], "MATERIAL / SPEC", material,
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(104.0), ys[3], x1, ys[4], "FINISH / PROCESS", finish,
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    # Row 3: TOLERANCES + THIRD-ANGLE PROJECTION SYMBOL
    proj_x = x1 - 44.0 * sc_x
    sheet.add(Poly([(x0, ys[2]), (proj_x, ys[2]), (proj_x, ys[3]), (x0, ys[3])],
                   layer=BORDER, style="medium", closed=True, owner=own))
    tfs = max(2.50, min_font_mm)
    tol_norm = [str(ln).strip() for ln in (tolerance_lines or ()) if str(ln).strip()]
    max_tol_w = max((proj_x - x0) - 3.0, 4.0)
    if tol_norm:
        t0 = _fit_floor(tol_norm[0], tfs, max_tol_w, floor=tfs)
        sheet.add(Text(x0 + 1.5, ys[3] - 3.6, tol_norm[0], t0, layer=TEXT, anchor="start", owner=own, kind="title"))
    if len(tol_norm) > 1:
        t1 = _fit_floor(tol_norm[1], tfs, max_tol_w, floor=tfs)
        sheet.add(Text(x0 + 1.5, ys[2] + 3.4, tol_norm[1], t1, layer=TEXT, anchor="start", owner=own, kind="title"))
    sheet.add(Poly([(proj_x, ys[2]), (x1, ys[2]), (x1, ys[3]), (proj_x, ys[3])],
                   layer=BORDER, style="medium", closed=True, owner=own))
    if show_third_angle:
        third_angle_symbol(sheet, proj_x + 10.5 * sc_x, ys[2] + 1.8, h=min(7.8, 7.8 * sc_x + 1.0))
    else:
        sheet.add(Text((proj_x + x1) / 2.0, (ys[2] + ys[3]) / 2.0, "PICTORIAL", tfs,
                       layer=TEXT, anchor="middle", owner=own, kind="title"))
    # Row 2: SCALE | SIZE | SHEET | DATE
    _draw_tb_field(sheet, x0, ys[1], _sx(68.0), ys[2], "SCALE", scale,
                   vsize=2.8, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(68.0), ys[1], _sx(96.0), ys[2], "SIZE", (size or "").strip() or sheet.size_name,
                   vsize=2.8, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(96.0), ys[1], _sx(142.0), ys[2], "SHEET", sheet_no,
                   vsize=2.8, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(142.0), ys[1], x1, ys[2], "DATE", date,
                   vsize=2.8, min_font_mm=min_font_mm, owner=own)
    # Row 1 (bottom): DRAWN | CHECKED | APPROVED
    _draw_tb_field(sheet, x0, ys[0], _sx(80.0), ys[1], "DRAWN", str(drawn_by or "").strip() or "AUTO",
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(80.0), ys[0], _sx(138.0), ys[1], "CHECKED", chk or "PENDING",
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(138.0), ys[0], x1, ys[1], "APPROVED", app or "PENDING",
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    return (x0, y0, x1, y1)


def draw_continuation_title_block(
    sheet: Sheet,
    *,
    frame: Rect,
    part_number: str,
    revision: str,
    description: str,
    owner: str,
    project: str,
    scale: str,
    sheet_no: str,
    date: str,
    size: str,
    mass: str = "",
    checked_by: str = "",
    approved_by: str = "",
    release_status: str = "",
    status: str | None = None,
    width: float = ASME_TB_W,
    min_font_mm: float = 2.50,
) -> Rect:
    """ASME Y14.100 Continuation Title Block for Sheets 2..N carrying PN, Rev, wrapped Title,
    Mass cross-check, Scale, Sheet, Date, and gated Release Status (>=2.50 mm, zero ellipsis)."""
    fx0, fy0, fx1, _ = frame
    eff_w = min(float(width), max(20.0, fx1 - fx0))
    sc_x = eff_w / ASME_TB_W
    x0, x1 = fx1 - eff_w, fx1

    def _sx(dx: float) -> float:
        return x0 + dx * sc_x

    heights = [10.0, 11.0, 11.0, 10.0]  # total 42.0 mm
    ys = [fy0]
    for h in heights:
        ys.append(ys[-1] + h)
    y0, y1 = ys[0], ys[-1]
    chk = str(checked_by or "").strip()
    app = str(approved_by or "").strip()
    eff_status = _resolve_release_status(chk, app, release_status or (status or ""))
    status_fill = _status_fill_rgb(chk, app, eff_status)
    own = "title"

    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer=BORDER, style="border", closed=True, owner=own))
    # Row 4 (top): OWNER | PROJECT | MASS
    _draw_tb_field(sheet, x0, ys[3], _sx(56.0), ys[4], "OWNER / IP", owner,
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(56.0), ys[3], _sx(136.0), ys[4], "PROJECT", project,
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(136.0), ys[3], x1, ys[4], "MASS", mass or "SEE SHT 1",
                   vsize=2.6, bold=True, min_font_mm=min_font_mm, owner=own)
    # Row 3: PART NUMBER | REV | STATUS
    _draw_tb_field(sheet, x0, ys[2], _sx(84.0), ys[3], "DRAWING / PART NUMBER", part_number,
                   vsize=3.8, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(84.0), ys[2], _sx(110.0), ys[3], "REV", revision,
                   vsize=3.6, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(110.0), ys[2], x1, ys[3], "RELEASE STATUS", eff_status,
                   vsize=2.5, bold=True, min_font_mm=min_font_mm, owner=own, fill_rgb=status_fill)
    # Row 2: TITLE (CONT.)
    title_val = (description or "").strip().upper() or part_number
    _draw_tb_field(sheet, x0, ys[1], x1, ys[2], "TITLE (CONT.)", title_val,
                   vsize=2.9, bold=True, min_font_mm=min_font_mm, owner=own)
    # Row 1 (bottom): SCALE | SIZE | SHEET | DATE | CHK/APPR
    _draw_tb_field(sheet, x0, ys[0], _sx(52.0), ys[1], "SCALE", scale,
                   vsize=2.6, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(52.0), ys[0], _sx(74.0), ys[1], "SIZE", size,
                   vsize=2.6, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(74.0), ys[0], _sx(112.0), ys[1], "SHEET", sheet_no,
                   vsize=2.6, bold=True, min_font_mm=min_font_mm, owner=own)
    _draw_tb_field(sheet, _sx(112.0), ys[0], _sx(152.0), ys[1], "DATE", date,
                   vsize=2.6, min_font_mm=min_font_mm, owner=own)
    chk_txt = f"{chk}/{app}" if (chk and app) else "PENDING"
    _draw_tb_field(sheet, _sx(152.0), ys[0], x1, ys[1], "CHK / APPR", chk_txt,
                   vsize=2.5, min_font_mm=min_font_mm, owner=own)
    return (x0, y0, x1, y1)
