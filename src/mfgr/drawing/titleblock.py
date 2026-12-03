"""Sheet border, title block and third-angle projection symbol."""

from __future__ import annotations

import contextvars

from .fmt import GENERAL_TOL_NAME
from .sheet import BORDER, TEXT, Circle, Line, Poly, Rect, Sheet, Text, text_width

TB_W = 180.0
TB_H = 56.0
MARGIN = 10.0
EXTRA_ROW_H = 8.0
#: extra title-block fields from the shop config [(label, value)] for the sheet being drawn
#: (owner / IP holder, mass, variant, project): one more row on top of the block, up to 4 fields
TITLE_EXTRA: contextvars.ContextVar[list] = contextvars.ContextVar("TITLE_EXTRA", default=[])


def tb_height() -> float:
    return TB_H + (EXTRA_ROW_H if TITLE_EXTRA.get() else 0.0)


def frame_rect(sheet: Sheet) -> Rect:
    return (MARGIN, MARGIN, sheet.width - MARGIN, sheet.height - MARGIN)


def title_rect(sheet: Sheet) -> Rect:
    f = frame_rect(sheet)
    return (f[2] - TB_W, f[1], f[2], f[1] + tb_height())


def _fit(s: str, size: float, maxw: float, bold: bool = False) -> float:
    while size > 1.6 and text_width(s, size, bold) > maxw:
        size -= 0.1
    return size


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
    # centre lines
    sheet.add(Line(cx - R - 1.5, cy, x0 + L + 1.5, cy, layer=BORDER, style="center", owner=own))
    sheet.add(Line(cx, cy - R - 1.5, cx, cy + R + 1.5, layer=BORDER, style="center", owner=own))


def draw_title_block(sheet: Sheet, *, part_number: str, revision: str, description: str, material: str,
                     finish: str, scale: str, sheet_no: str, date: str, size: str) -> Rect:
    tb = title_rect(sheet)
    x0, y0, x1, y1 = tb
    own = "title"

    def box(a, b, c, d):
        sheet.add(Poly([(a, b), (c, b), (c, d), (a, d)], layer=BORDER, style="medium", closed=True, owner=own))

    def field(a, b, c, d, label, value, vsize=3.5, bold=False):
        box(a, b, c, d)
        sheet.add(Text(a + 1.2, d - 1.6, label, 1.8, layer=TEXT, anchor="start", owner=own, kind="title"))
        if value:
            s = _fit(value, vsize, (c - a) - 2.5, bold)
            sheet.add(Text(a + 1.2, b + (d - b - 2.6) / 2 + 0.2, value, s, layer=TEXT, anchor="start", bold=bold,
                           owner=own, kind="title"))

    box(x0, y0, x1, y1)
    extra = list(TITLE_EXTRA.get())[:4]
    if extra:
        # the shop's extra fields: one row on top, the standard block below it unchanged
        ytop = y1
        y1 = y1 - EXTRA_ROW_H
        w = TB_W / len(extra)
        for i, (label, value) in enumerate(extra):
            field(x0 + i * w, y1, x0 + (i + 1) * w, ytop, str(label).upper(), str(value), vsize=3.0)
    rows = [y0, y0 + 8, y0 + 16, y0 + 24, y0 + 34, y0 + 46, y1]
    # top: description (title)
    field(x0, rows[5], x1, rows[6], "TITLE", description.upper() or part_number, vsize=5.0, bold=True)
    # part number / revision
    field(x0, rows[4], x1 - 30, rows[5], "PART NUMBER", part_number, vsize=5.0, bold=True)
    field(x1 - 30, rows[4], x1, rows[5], "REV", revision, vsize=5.0, bold=True)
    # material / finish
    field(x0, rows[3], x0 + 110, rows[4], "MATERIAL", material)
    field(x0 + 110, rows[3], x1, rows[4], "FINISH", finish)
    # tolerances + projection
    box(x0, rows[2], x1 - 40, rows[3])
    tol = f"UNLESS OTHERWISE SPECIFIED: DIMENSIONS IN MM, GENERAL TOLERANCES {GENERAL_TOL_NAME}"
    s = _fit(tol, 2.2, (x1 - 40 - x0) - 2.5)
    sheet.add(Text(x0 + 1.2, (rows[2] + rows[3]) / 2, tol, s, layer=TEXT, anchor="start", owner=own, kind="title"))
    box(x1 - 40, rows[2], x1, rows[3])
    third_angle_symbol(sheet, x1 - 40 + 6, rows[2] + 0.5, h=7.0)
    # scale / size / sheet / date
    w4 = TB_W / 4
    field(x0, rows[1], x0 + w4, rows[2], "SCALE", scale)
    field(x0 + w4, rows[1], x0 + 2 * w4, rows[2], "SIZE", size)
    field(x0 + 2 * w4, rows[1], x0 + 3 * w4, rows[2], "SHEET", sheet_no)
    field(x0 + 3 * w4, rows[1], x1, rows[2], "DATE", date)
    # drawn / checked / approved (left empty for the reviewer)
    w3 = TB_W / 3
    field(x0, rows[0], x0 + w3, rows[1], "DRAWN", "")
    field(x0 + w3, rows[0], x0 + 2 * w3, rows[1], "CHECKED", "")
    field(x0 + 2 * w3, rows[0], x1, rows[1], "APPROVED", "")
    return tb
