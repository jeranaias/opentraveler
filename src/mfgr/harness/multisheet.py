"""Reusable ASME Y14.44 / Y14.35 / Y14.3 multi-sheet harness drafting primitives.

Eliminates systemic wire-harness drafting defects across complex multi-domain harnesses:
  - Zero hard string slicing and zero ellipsis truncation (full multi-line wrapping at >= 2.50 mm).
  - Conductor-by-conductor From-To Wire List rows (no collapsed multi-leg splice rows or inverted pin ranges).
  - 100% complete connector pin-out tables (never defers pin maps to external JSON).
  - 100% complete procurable Harness BOM pagination (zero catch-all MISC rows).
  - Deterministic BOM Find lookup by reference designator for accurate formboard balloons.
  - ASME Y14.3 cutting-plane arrows (Section X-X) and detail callout circles (Detail X).
"""

from __future__ import annotations

import math
import re
from typing import Callable, Sequence

from mfgr.drawing.sheet import (
    BORDER,
    CENTER,
    DIMS,
    HIDDEN,
    TEXT,
    VISIBLE,
    Line,
    Poly,
    Sheet,
    Text,
    arrowhead,
    text_width,
    wrap_text,
)

from .model import BomItem, HarnessSpec, Wire

MIN_FONT_MM = 2.50
MIN_WRAP_MM = MIN_FONT_MM * 2.0
TINT_HDR = (0.92, 0.94, 0.97)
TINT_SUBHDR = (0.96, 0.97, 0.98)
DEFAULT_BODY_HEIGHT_MM = 200.0

_COLOR_ALIASES: dict[str, str] = {
    "YL": "YE",
    "YEL": "YE",
    "YELLOW": "YE",
    "BL": "BU",
    "BLU": "BU",
    "BLUE": "BU",
    "BLK": "BK",
    "BLACK": "BK",
    "RED": "RD",
    "GRN": "GN",
    "GREEN": "GN",
    "ORG": "OG",
    "ORANGE": "OG",
    "WHT": "WH",
    "WHITE": "WH",
    "BRN": "BN",
    "BROWN": "BN",
    "VIO": "VT",
    "VIOLET": "VT",
    "GRY": "GY",
    "GREY": "GY",
    "GRAY": "GY",
    "PINK": "PK",
}


def normalize_color_code(color: str) -> str:
    """Normalize wire insulation colour codes to IEC 60757 / MIL-STD-681 using '-' for stripes."""
    raw = (color or "").strip().upper()
    if not raw:
        return ""
    parts = [p.strip() for p in re.split(r"[-/\s]+", raw) if p.strip()]
    norm = [_COLOR_ALIASES.get(p, p) for p in parts]
    return "-".join(norm)


def format_length_with_tol(spec: HarnessSpec, length_mm: float) -> str:
    """Format conductor cut length with asymmetric (+plus/-minus) or symmetric (+/-tol) tolerance."""
    p = spec.length_tol_plus_mm
    m = spec.length_tol_minus_mm
    if p is not None or m is not None:
        parts: list[str] = []
        if p is not None:
            parts.append(f"+{p:g}")
        if m is not None:
            parts.append(f"-{m:g}")
        return f"{length_mm:.0f} {'/'.join(parts)}"
    return f"{length_mm:.0f} +/-{spec.length_tol_mm:g}"


def rect_box(
    sh: Sheet,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    *,
    style: str = "medium",
    fill_rgb: tuple[float, float, float] | None = None,
    layer: str = BORDER,
    owner: str = "sym",
) -> None:
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if fill_rgb is not None:
        sh.add(Poly(pts, layer=VISIBLE, style="thin", fill_rgb=fill_rgb, stroke=False, owner=owner))
    sh.add(Poly(pts, layer=layer, style=style, closed=True, owner=owner))


def _validate_col_width(cname: str, cw: float) -> float:
    wrap_w = cw - 2.2
    if wrap_w < MIN_WRAP_MM:
        raise ValueError(
            f"table column {cname!r} width {cw:g} mm leaves wrap width {wrap_w:g} mm < {MIN_WRAP_MM:g} mm"
        )
    return wrap_w


def measure_wrapped_row(
    cols: Sequence[tuple[str, float, str]],
    row: Sequence[str],
    *,
    fs: float = MIN_FONT_MM,
    min_row_h: float = 5.0,
    line_h: float = 3.1,
    scrubber: Callable[[str], str] | None = None,
) -> tuple[list[list[str]], float]:
    """Compute wrapped cell lines and exact row height (mm) with zero truncation."""
    n = len(cols)
    vals = list(row)
    if len(vals) < n:
        vals = vals + ["-"] * (n - len(vals))
    elif len(vals) > n:
        vals = vals[:n]
    wrapped: list[list[str]] = []
    for (cname, cw, _), val in zip(cols, vals):
        wrap_w = _validate_col_width(cname, cw)
        txt = scrubber(str(val)) if scrubber else str(val)
        wrapped.append(wrap_text(txt, fs, wrap_w))
    max_lines = max((len(wc) for wc in wrapped), default=1)
    rh = max(min_row_h, max_lines * line_h + 1.6)
    return wrapped, rh


def draw_wrapped_table(
    sh: Sheet,
    x0: float,
    y_top: float,
    cols: Sequence[tuple[str, float, str]],
    rows: Sequence[Sequence[str]],
    title: str,
    *,
    fs: float = MIN_FONT_MM,
    min_row_h: float = 5.0,
    line_h: float = 3.1,
    hdr_h: float = 5.6,
    title_h: float = 5.8,
    owner: str = "tbl",
    scrubber: Callable[[str], str] | None = None,
) -> float:
    """Draw a zero-ellipsis wrapped ASME table strictly >= 2.50 mm font. Returns bottom y."""
    for cname, cw, _ in cols:
        _validate_col_width(cname, cw)
    fs_eff = max(MIN_FONT_MM, fs)
    w = sum(cw for _, cw, _ in cols)
    y = y_top
    if title:
        rect_box(sh, x0, y - title_h, x0 + w, y, style="medium", fill_rgb=TINT_HDR, owner=owner)
        t_str = scrubber(title) if scrubber else title
        sh.add(Text(x0 + w / 2.0, y - title_h / 2.0, t_str, fs_eff, bold=True, layer=TEXT, owner=owner, kind="label"))
        y -= title_h
    rect_box(sh, x0, y - hdr_h, x0 + w, y, style="medium", fill_rgb=TINT_SUBHDR, owner=owner)
    cx = x0
    for cname, cw, _ in cols:
        sh.add(Line(cx, y - hdr_h, cx, y, layer=BORDER, style="thin", owner=owner))
        sh.add(Text(cx + cw / 2.0, y - hdr_h / 2.0, cname, fs_eff, bold=True, layer=TEXT, owner=owner, kind="label"))
        cx += cw
    y -= hdr_h

    for ri, rvals in enumerate(rows):
        wrapped_cells, rh = measure_wrapped_row(
            cols, rvals, fs=fs_eff, min_row_h=min_row_h, line_h=line_h, scrubber=scrubber,
        )
        bg = (0.985, 0.988, 0.992) if (ri % 2 == 1) else (1.0, 1.0, 1.0)
        rect_box(sh, x0, y - rh, x0 + w, y, style="thin", fill_rgb=bg, owner=owner)
        cx = x0
        for (_, cw, align), lines in zip(cols, wrapped_cells):
            sh.add(Line(cx, y - rh, cx, y, layer=BORDER, style="thin", owner=owner))
            tot_th = (len(lines) - 1) * line_h
            y_mid = y - rh / 2.0
            for li, ln in enumerate(lines):
                ly = y_mid + tot_th / 2.0 - li * line_h
                tx = cx + cw / 2.0 if align == "middle" else (cx + cw - 1.1 if align == "end" else cx + 1.1)
                sh.add(Text(tx, ly, ln, fs_eff, anchor=align, layer=TEXT, owner=owner, kind="note"))
            cx += cw
        y -= rh

    rect_box(sh, x0, y, x0 + w, y_top, style="medium", owner=owner)
    return y


def paginate_rows(
    cols: Sequence[tuple[str, float, str]],
    rows: Sequence[Sequence[str]],
    max_body_heights: Sequence[float],
    *,
    fs: float = MIN_FONT_MM,
    min_row_h: float = 5.0,
    line_h: float = 3.1,
    scrubber: Callable[[str], str] | None = None,
) -> list[list[list[str]]]:
    """Pack wrapped rows into successive panels/pages with given body heights (mm).

    If rows exceed the explicitly supplied ``max_body_heights``, the last height is reused
    for additional continuation panels until 100% of rows are placed.
    """
    if not rows:
        return []
    heights = list(max_body_heights) if max_body_heights else [DEFAULT_BODY_HEIGHT_MM]
    pages: list[list[list[str]]] = []
    idx_h = 0
    cur_h = heights[0]
    cur_rows: list[list[str]] = []
    used = 0.0
    for r in rows:
        scrubbed_row = [scrubber(str(v)) if scrubber else str(v) for v in r]
        _, rh = measure_wrapped_row(cols, scrubbed_row, fs=max(MIN_FONT_MM, fs), min_row_h=min_row_h, line_h=line_h)
        if cur_rows and used + rh > cur_h:
            pages.append(cur_rows)
            idx_h = min(idx_h + 1, len(heights) - 1)
            cur_h = heights[idx_h]
            cur_rows = []
            used = 0.0
        cur_rows.append(scrubbed_row)
        used += rh
    if cur_rows:
        pages.append(cur_rows)
    return pages


def individual_wire_list_rows(spec: HarnessSpec) -> list[list[str]]:
    """Build conductor-by-conductor From-To Wire List rows directly from ``spec.wires``.

    Columns: [WIRE ID, FROM, TO, SIGNAL, GAUGE, COLOUR, SPEC, LENGTH (mm), DOMAIN / ROUTE]
    """
    rows: list[list[str]] = []
    for w in spec.wires:
        g_lbl = _compact_gauge(w)
        col_lbl = normalize_color_code(w.color)
        sh_txt = "SHLD " if w.shielded else ""
        route = f"{sh_txt}{w.domain} {w.bundle_id or '-'}".strip()
        rows.append([
            w.id,
            w.from_label,
            w.to_label,
            w.signal or "-",
            g_lbl,
            col_lbl,
            w.spec,
            format_length_with_tol(spec, w.length_mm),
            route,
        ])
    return rows


def _compact_gauge(w: Wire) -> str:
    sp_u = (w.spec or "").upper()
    m_rg = re.search(r"\bRG-?(\d+(?:[A-Z]*(?:/U)?)?)\b", sp_u)
    if m_rg:
        rg = f"RG-{m_rg.group(1)}"
        m_imp = re.search(r"\b(\d+)\s*(?:OHM|R)\b", sp_u)
        imp = f"{m_imp.group(1)}R " if m_imp else ("50R " if rg.startswith("RG-316") else "")
        return f"{imp}{rg}"
    if "M17/113" in sp_u or "M17/172" in sp_u:
        return "50R RG-316"
    if w.gauge_awg is not None:
        return f"{w.gauge_awg} AWG"
    if w.gauge_mm2 is not None:
        return f"{w.gauge_mm2:g} mm2"
    if "MIL-DTL-17" in sp_u:
        return "COAX"
    return "-"


def connector_pin_usage(spec: HarnessSpec) -> dict[tuple[str, str], list[str]]:
    """Map (connector_id, pin) -> list of wire IDs connected to that cavity."""
    used: dict[tuple[str, str], list[str]] = {}
    for w in spec.wires:
        if w.from_pin:
            used.setdefault((w.from_ref, w.from_pin), []).append(w.id)
        if w.to_pin:
            used.setdefault((w.to_ref, w.to_pin), []).append(w.id)
    return used


def full_connector_pinout_rows(
    spec: HarnessSpec,
    cids: Sequence[str],
    *,
    include_mating: bool = False,
) -> list[list[str]]:
    """Build complete pin-by-pin connector rows with ZERO deferral to external JSON.

    Every single cavity (wired, unwired NC, and plugged spare) is explicitly listed.
    """
    used = connector_pin_usage(spec)
    rows: list[list[str]] = []
    for cid in cids:
        c = spec.connector(cid)
        if c is None:
            continue
        wired_cnt = sum(1 for p in c.pins if (c.id, p.pin) in used)
        active_tokens: list[str] = []
        sealed_spares: list[str] = []
        open_spares: list[str] = []
        for p in c.pins:
            if p.plugged:
                if p.seal_pn:
                    sealed_spares.append(p.pin)
                else:
                    open_spares.append(p.pin)
            else:
                tag = "" if (c.id, p.pin) in used else " [NC]"
                active_tokens.append(f"{p.pin}:{p.signal}{tag}")
        cap = c.cavity_count or len(c.pins)
        declared = {p.pin for p in c.pins}
        unlisted_cavities: list[str] = []
        if cap > len(c.pins):
            missing_needed = cap - len(c.pins)
            for idx in range(1, cap + 1):
                if len(unlisted_cavities) >= missing_needed:
                    break
                tok = str(idx)
                if tok not in declared:
                    unlisted_cavities.append(tok)
        pin_txt = ", ".join(active_tokens) if active_tokens else "NONE"
        if sealed_spares:
            pin_txt += f" | PLUGGED SPARE PINS (SEALED): {', '.join(sealed_spares)}"
        if open_spares:
            pin_txt += f" | OPEN SPARE PINS: {', '.join(open_spares)}"
        if unlisted_cavities:
            pin_txt += f" | UNLISTED CAVITY: {', '.join(unlisted_cavities)}"
        if include_mating:
            mate = c.mating_with or "-"
            if c.mating_mpn:
                mate = f"{mate} ({c.mating_mpn})"
            rows.append([
                f"{c.id} ({cap}P)",
                c.mpn or c.part_number,
                mate,
                f"{wired_cnt}/{cap}",
                c.key_code or "-",
                pin_txt,
            ])
        else:
            rows.append([
                f"{c.id} ({cap}P)",
                c.mpn or c.part_number,
                f"{wired_cnt}/{cap}",
                f"{c.key_code or '-'} ({c.bay})",
                pin_txt,
            ])
    return rows


def bom_table_rows(bom_items: Sequence[BomItem]) -> list[list[str]]:
    """Format 100% of Harness BOM items with zero truncation and zero catch-all bundling."""
    rows: list[list[str]] = []
    for b in bom_items:
        qty_s = f"{b.qty:g}" if b.unit != "m" else f"{b.qty:.2f}"
        rows.append([
            str(b.find),
            qty_s,
            b.unit.upper(),
            b.part_number,
            b.description,
            b.spec_or_mpn or "-",
        ])
    return rows


def draw_cutting_plane(
    sh: Sheet,
    x: float,
    y_bot: float,
    y_top: float,
    label: str = "A",
    *,
    arrow_dir: float = 1.0,  # +1 looks right, -1 looks left
    ext: float = 9.0,
    owner: str = "sec_plane",
) -> None:
    """Draw a vertical ASME Y14.3 cutting-plane line with viewing arrows and section letters."""
    y0 = y_bot - ext
    y1 = y_top + ext
    sh.add(Line(x, y0, x, y1, layer=CENTER, style="cutting", owner=owner))
    tail_len = 8.0
    for y_end in (y0, y1):
        # Thick corner leg turning in viewing direction
        x_tip = x + arrow_dir * tail_len
        sh.add(Line(x, y_end, x_tip, y_end, layer=VISIBLE, style="border", owner=owner))
        sh.add(arrowhead((x_tip, y_end), (arrow_dir, 0.0), owner, length=3.2, width=1.4))
        ly = y_end + (3.6 if y_end == y1 else -3.8)
        sh.add(Text(x_tip + arrow_dir * 2.2, ly, label, 3.0, bold=True, layer=TEXT, owner=owner, kind="label"))


def draw_text_with_halo(
    sh: Sheet,
    x: float,
    y: float,
    s: str,
    size: float = MIN_FONT_MM,
    *,
    bold: bool = False,
    anchor: str = "middle",
    pad_x: float = 1.1,
    pad_y: float = 0.7,
    fill_rgb: tuple[float, float, float] = (1.0, 1.0, 1.0),
    border: bool = False,
    layer: str = TEXT,
    owner: str = "note",
    kind: str = "note",
) -> None:
    """Draw text over an opaque halo rectangle so background centerlines never bleed through."""
    w = text_width(s, size, bold)
    if anchor == "start":
        x0, x1 = x - pad_x, x + w + pad_x
    elif anchor == "end":
        x0, x1 = x - w - pad_x, x + pad_x
    else:
        x0, x1 = x - w / 2.0 - pad_x, x + w / 2.0 + pad_x
    y0, y1 = y - size / 2.0 - pad_y, y + size / 2.0 + pad_y
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    sh.add(Poly(pts, layer=VISIBLE, style="thin", fill_rgb=fill_rgb, stroke=False, owner=owner))
    if border:
        sh.add(Poly(pts, layer=BORDER, style="thin", closed=True, owner=owner))
    sh.add(Text(x, y, s, size, bold=bold, anchor=anchor, layer=layer, owner=owner, kind=kind))


def draw_detail_callout(
    sh: Sheet,
    cx: float,
    cy: float,
    radius: float,
    label: str,
    lx: float,
    ly: float,
    *,
    owner: str = "det_callout",
) -> None:
    """Draw an ASME Y14.3 dashed detail circle with leader and bold DETAIL X label."""
    pts = [(cx + radius * math.cos(2 * math.pi * k / 32), cy + radius * math.sin(2 * math.pi * k / 32)) for k in range(33)]
    sh.add(Poly(pts, layer=HIDDEN, style="hidden", closed=True, owner=owner))
    dx, dy = lx - cx, ly - cy
    d = math.hypot(dx, dy) or 1.0
    sx, sy = cx + dx / d * radius, cy + dy / d * radius
    tw = text_width(label, 2.7, True) + 2.6
    # Stop leader neatly at edge of label box
    sh.add(Line(sx, sy, lx, ly, layer=DIMS, style="thin", owner=owner))
    rect_box(sh, lx - tw / 2.0, ly - 1.9, lx + tw / 2.0, ly + 1.9, style="thin", fill_rgb=(1.0, 1.0, 1.0), layer=BORDER, owner=owner)
    sh.add(Text(lx, ly, label, 2.7, bold=True, layer=TEXT, owner=owner, kind="label"))
