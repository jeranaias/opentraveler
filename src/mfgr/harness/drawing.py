"""ASME Y14.44 wire harness drawing generator on OpenTraveler's Sheet primitives.

Produces a 3-sheet drawing set (SVG, DXF, and combined multi-page PDF):
  Sheet 1: Wiring diagram (connector symbols, pin numbers, splice & shield symbols,
           orthogonal Manhattan wire routing) + Connector pin-out tables + Domain legend.
  Sheet 2: True-scale formboard assembly view (ISO 5455 scale >= 40% sheet width) with
           dimensioned branch lengths, clamp points, exclusion zones, BOM balloons & notes.
  Sheet 3: Wire list (from/to/gauge/colour/spec/length) + Harness BOM + Summary & checks.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path

from mfgr.drawing import titleblock as tb
from mfgr.drawing.export import write_dxf, write_pdf_pages, write_svg
from mfgr.drawing.scale import ISO_SHEETS, ScaleChoice, choose_sheet_and_scale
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
    rect_inflate,
    rects_overlap,
    seg_hits_rect,
    text_width,
)
from mfgr.model import ShopConfig

from .checks import check_harness
from .model import (
    BomItem,
    Connector,
    HarnessCheck,
    HarnessSpec,
    Splice,
    Wire,
    estimate_mass_kg,
    harness_bom,
    total_wire_length_m,
)

_log = logging.getLogger(__name__)


@dataclass
class HarnessDrawingOut:
    spec: HarnessSpec
    sheets: list[Sheet]
    sheet_names: list[str]
    bom: list[BomItem]
    checks: list[HarnessCheck]
    formboard_choice: ScaleChoice
    summary: dict


def _fit_text(s: str, size: float, maxw: float, bold: bool = False) -> tuple[str, float]:
    while size > 1.7 and text_width(s, size, bold) > maxw:
        size = round(size - 0.1, 2)
    return s, size


def _setup_sheet(spec: HarnessSpec, size: str, sheet_title: str, scale_str: str,
                 sheet_no: str, date: str, shop: ShopConfig | None) -> tuple[Sheet, Rect, Rect]:
    W, H = ISO_SHEETS[size]
    sh = Sheet(width=W, height=H, size_name=size)
    extra: list[tuple[str, str]] = []
    tbo = shop.title_block if shop else None
    if tbo is not None:
        if tbo.owner:
            extra.append(("OWNER", tbo.owner))
        if tbo.show_project and spec.project:
            extra.append(("PROJECT", spec.project))
        if tbo.show_mass:
            extra.append(("MASS", f"{estimate_mass_kg(spec):.3f} KG"))
    token = tb.TITLE_EXTRA.set(extra)
    try:
        tb.draw_border(sh)
        tbr = tb.draw_title_block(
            sh,
            part_number=spec.part_number,
            revision=spec.revision,
            description=f"{spec.description or spec.part_number} - {sheet_title}",
            material="SEE HARNESS BOM",
            finish=spec.standard,
            scale=scale_str,
            sheet_no=sheet_no,
            date=date,
            size=size,
        )
    finally:
        tb.TITLE_EXTRA.reset(token)
    return sh, tb.frame_rect(sh), tbr


def _draw_table(
    sh: Sheet,
    x0: float,
    y_top: float,
    title: str,
    cols: list[tuple[str, float, str]],
    rows: list[list[str]],
    *,
    row_h: float = 5.4,
    head_h: float = 6.2,
    font_size: float = 2.3,
    owner: str = "table",
) -> float:
    """Draw a top-down engineering table with title banner. Returns bottom y coordinate."""
    total_w = sum(w for _, w, _ in cols)
    title_h = 6.0 if title else 0.0
    if title:
        sh.add(Poly([(x0, y_top - title_h), (x0 + total_w, y_top - title_h),
                     (x0 + total_w, y_top), (x0, y_top)],
                    layer=BORDER, style="medium", closed=True,
                    fill_rgb=(0.94, 0.95, 0.97), stroke=True, owner=owner))
        s_t, fs_t = _fit_text(title, 2.8, total_w - 4.0, bold=True)
        sh.add(Text(x0 + 2.0, y_top - title_h / 2.0, s_t, fs_t, bold=True, anchor="start",
                    owner=owner, kind="label"))
    hy_top = y_top - title_h
    hy_bot = hy_top - head_h
    x = x0
    for cname, cw, _ in cols:
        s_h, fs_h = _fit_text(cname, 2.2, cw - 1.6, bold=True)
        sh.add(Text(x + cw / 2.0, hy_bot + head_h / 2.0, s_h, fs_h, bold=True, anchor="middle",
                    owner=owner, kind="label"))
        x += cw
    sh.add(Line(x0, hy_bot, x0 + total_w, hy_bot, layer=BORDER, style="medium", owner=owner))

    y = hy_bot
    for idx_r, row in enumerate(rows):
        y_next = y - row_h
        if idx_r % 2 == 1:
            sh.add(Poly([(x0, y_next), (x0 + total_w, y_next), (x0 + total_w, y), (x0, y)],
                        layer=BORDER, style="thin", closed=True,
                        fill_rgb=(0.985, 0.985, 0.99), stroke=False, owner=owner))
        x = x0
        for (_, cw, anchor), val in zip(cols, row):
            s_v, fs_v = _fit_text(str(val), font_size, cw - 2.0)
            tx = x + cw / 2.0 if anchor == "middle" else (x + cw - 1.2 if anchor == "end" else x + 1.2)
            sh.add(Text(tx, y_next + row_h / 2.0, s_v, fs_v, anchor=anchor, owner=owner, kind="label"))
            x += cw
        sh.add(Line(x0, y_next, x0 + total_w, y_next, layer=BORDER, style="thin", owner=owner))
        y = y_next

    y_bot = y
    sh.add(Poly([(x0, y_bot), (x0 + total_w, y_bot), (x0 + total_w, hy_top), (x0, hy_top)],
                layer=BORDER, style="medium", closed=True, owner=owner))
    x = x0
    for _, cw, _ in cols[:-1]:
        x += cw
        sh.add(Line(x, y_bot, x, hy_top, layer=BORDER, style="thin", owner=owner))
    return y_bot


def _pin_wire_lookup_with_conflicts(
    spec: HarnessSpec,
) -> tuple[dict[tuple[str, str], tuple[Wire, str]], dict[tuple[str, str], list[str]]]:
    """Map (connector_id, pin) -> (wire, remote_endpoint_label) while tracking duplicate assignments."""
    out: dict[tuple[str, str], tuple[Wire, str]] = {}
    conflicts: dict[tuple[str, str], list[str]] = {}
    for w in spec.wires:
        for ref, pin, remote in (
            (w.from_ref, w.from_pin, w.to_label),
            (w.to_ref, w.to_pin, w.from_label),
        ):
            if not pin:
                continue
            key = (ref, pin)
            if key in out:
                first_w = out[key][0].id
                wids = conflicts.setdefault(key, [first_w])
                if w.id not in wids:
                    wids.append(w.id)
                _log.warning("Duplicate cavity assignment on %s:%s (%s)", ref, pin, ", ".join(wids))
            else:
                out[key] = (w, remote)
    return out, conflicts


def _pin_wire_lookup(spec: HarnessSpec) -> dict[tuple[str, str], tuple[Wire, str]]:
    """Map (connector_id, pin) -> (wire, remote_endpoint_label)."""
    out, _ = _pin_wire_lookup_with_conflicts(spec)
    return out


# ---------------------------------------------------------------- Sheet 1: Wiring Diagram + Pin-Out Tables


def _draw_connector_symbol(
    sh: Sheet,
    conn: Connector,
    x0: float,
    y_top: float,
    box_w: float,
    pin_pitch: float,
    side: str,  # "right" (pins exit right) | "left" (pins exit left)
) -> dict[str, tuple[float, float]]:
    """Draw an ASME Y14.44 / IEEE 315 connector symbol with mating chevrons & numbered pins.

    Returns {pin_id: (wire_attach_x, wire_attach_y)}.
    """
    pins = conn.pins
    n = max(len(pins), 1)
    head_h = 8.0
    body_h = n * pin_pitch + 4.0
    y_bot = y_top - head_h - body_h
    own = f"conn:{conn.id}"

    # Connector outer shell
    sh.add(Poly([(x0, y_bot), (x0 + box_w, y_bot), (x0 + box_w, y_top), (x0, y_top)],
                layer=VISIBLE, style="visible", closed=True,
                fill_rgb=(0.98, 0.985, 0.995), stroke=True, owner=own))
    # Header divider
    sh.add(Line(x0, y_top - head_h, x0 + box_w, y_top - head_h, layer=VISIBLE, style="medium", owner=own))
    key_tag = f" [KEY {conn.key_code}]" if conn.key_code else ""
    hdr = f"{conn.id}{key_tag}"
    s_h, fs_h = _fit_text(hdr, 2.7, box_w - 2.4, bold=True)
    sh.add(Text(x0 + box_w / 2.0, y_top - 2.6, s_h, fs_h, bold=True, anchor="middle", owner=own, kind="label"))
    sub = conn.name or conn.part_number
    s_sub, fs_sub = _fit_text(sub, 1.9, box_w - 2.4)
    sh.add(Text(x0 + box_w / 2.0, y_top - 6.0, s_sub, fs_sub, anchor="middle", owner=own, kind="label"))

    # Part number footer just below shell
    pn_lbl = f"{conn.part_number}" + (f" ({conn.mpn})" if conn.mpn else "")
    s_pn, fs_pn = _fit_text(pn_lbl, 1.9, box_w + 16.0)
    sh.add(Text(x0 + box_w / 2.0, y_bot - 2.6, s_pn, fs_pn, anchor="middle", owner=own, kind="label"))

    anchors: dict[str, tuple[float, float]] = {}
    is_plug = "plug" in conn.gender
    stub_len = 5.5
    for idx, pin in enumerate(pins):
        py = y_top - head_h - 2.0 - (idx + 0.5) * pin_pitch
        if side == "right":
            ex = x0 + box_w
            ax = ex + stub_len
            # Pin number & signal inside shell
            sh.add(Text(ex - 1.4, py, pin.pin, 2.2, bold=True, anchor="end", owner=own, kind="label"))
            sig_s, sig_fs = _fit_text(pin.signal or ("PLUG" if pin.plugged else ""), 2.0, box_w - 8.5)
            sh.add(Text(x0 + 1.5, py, sig_s, sig_fs, anchor="start", owner=own, kind="label"))
            # Contact symbol: plug pin chevron '>' vs receptacle socket '<'
            sh.add(Line(ex, py, ax, py, layer=VISIBLE, style="medium", owner=own))
            if is_plug:
                sh.add(Poly([(ex + 1.2, py + 1.1), (ex + 3.0, py), (ex + 1.2, py - 1.1)],
                            layer=VISIBLE, style="medium", closed=False, owner=own))
            else:
                sh.add(Poly([(ex + 3.2, py + 1.1), (ex + 1.4, py), (ex + 3.2, py - 1.1)],
                            layer=VISIBLE, style="medium", closed=False, owner=own))
            if pin.plugged:
                sh.add(Line(ax - 1.0, py - 1.0, ax + 1.0, py + 1.0, layer=VISIBLE, style="thin", owner=own))
                sh.add(Line(ax - 1.0, py + 1.0, ax + 1.0, py - 1.0, layer=VISIBLE, style="thin", owner=own))
            anchors[pin.pin] = (ax, py)
        else:
            ex = x0
            ax = ex - stub_len
            sh.add(Text(ex + 1.4, py, pin.pin, 2.2, bold=True, anchor="start", owner=own, kind="label"))
            sig_s, sig_fs = _fit_text(pin.signal or ("PLUG" if pin.plugged else ""), 2.0, box_w - 8.5)
            sh.add(Text(x0 + box_w - 1.5, py, sig_s, sig_fs, anchor="end", owner=own, kind="label"))
            sh.add(Line(ex, py, ax, py, layer=VISIBLE, style="medium", owner=own))
            if is_plug:
                sh.add(Poly([(ex - 1.2, py + 1.1), (ex - 3.0, py), (ex - 1.2, py - 1.1)],
                            layer=VISIBLE, style="medium", closed=False, owner=own))
            else:
                sh.add(Poly([(ex - 3.2, py + 1.1), (ex - 1.4, py), (ex - 3.2, py - 1.1)],
                            layer=VISIBLE, style="medium", closed=False, owner=own))
            if pin.plugged:
                sh.add(Line(ax - 1.0, py - 1.0, ax + 1.0, py + 1.0, layer=VISIBLE, style="thin", owner=own))
                sh.add(Line(ax - 1.0, py + 1.0, ax + 1.0, py - 1.0, layer=VISIBLE, style="thin", owner=own))
            anchors[pin.pin] = (ax, py)
    return anchors


def _draw_splice_symbol(sh: Sheet, sp: Splice, cx: float, cy: float) -> tuple[float, float]:
    """ASME Y14.44 inline splice symbol: barrel outline + central junction dot."""
    own = f"splice:{sp.id}"
    rx, ry = 4.2, 2.2
    sh.add(Poly([(cx - rx, cy - ry), (cx + rx, cy - ry), (cx + rx, cy + ry), (cx - rx, cy + ry)],
                layer=VISIBLE, style="medium", closed=True,
                fill_rgb=(1.0, 1.0, 1.0), stroke=True, owner=own))
    sh.add(Circle(cx, cy, 0.9, layer=VISIBLE, style="visible", owner=own))
    sh.add(Text(cx, cy + ry + 2.4, sp.id, 2.3, bold=True, anchor="middle", owner=own, kind="label"))
    return (cx, cy)


def _find_unrouted_wires(spec: HarnessSpec) -> list[tuple[Wire, list[str]]]:
    """Identify any wires whose from/to connector-pin or splice endpoints do not resolve."""
    pin_keys = {(c.id, pin.pin) for c in spec.connectors for pin in c.pins}
    splice_keys = {sp.id for sp in spec.splices}
    unrouted: list[tuple[Wire, list[str]]] = []
    for w in spec.wires:
        missing: list[str] = []
        if not ((w.from_ref, w.from_pin) in pin_keys or w.from_ref in splice_keys):
            missing.append(f"{w.from_ref}:{w.from_pin}")
        if not ((w.to_ref, w.to_pin) in pin_keys or w.to_ref in splice_keys):
            missing.append(f"{w.to_ref}:{w.to_pin}")
        if missing:
            unrouted.append((w, missing))
    return unrouted


def _safe_harness_slug(raw: str, fallback: str) -> str:
    """Sanitize a filename component and strip traversal segments."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "").strip())
    cleaned = cleaned.replace("..", "_").strip("._-")
    return cleaned or fallback


def _sheet1_wiring_diagram(spec: HarnessSpec, shop: ShopConfig | None, date: str, total_sheets: int) -> list[Sheet]:
    total_pins = sum(max(len(c.pins), 1) for c in spec.connectors)
    conns = list(spec.connectors)
    if len(conns) <= 1:
        left_conns, right_conns = conns, []
    else:
        primary = max(conns, key=lambda c: len(c.pins))
        left_conns = [primary]
        right_conns = [c for c in conns if c.id != primary.id]

    def _stack_height(cs: list[Connector], pitch_v: float, gap_v: float = 12.0) -> float:
        if not cs:
            return 0.0
        return (
            sum(max(len(c.pins), 1) * pitch_v + 12.0 for c in cs)
            + max(0, len(cs) - 1) * gap_v
            + 4.0
        )

    candidates = ("A3", "A2", "A1", "A0") if (total_pins <= 26 and len(conns) <= 6) else ("A2", "A1", "A0")
    size = candidates[-1]
    for cand_sz in candidates:
        _, cand_h = ISO_SHEETS[cand_sz]
        est_avail_h = (cand_h - 20.0) - 72.0
        if max(_stack_height(left_conns, 4.2, 8.0), _stack_height(right_conns, 4.2, 8.0)) <= est_avail_h:
            size = cand_sz
            break

    sh, fr, tbr = _setup_sheet(spec, size, "WIRING DIAGRAM & PIN-OUTS", "NTS",
                               f"1 OF {total_sheets}", date, shop)
    fx0, fy0, fx1, fy1 = fr

    # Pin-out tables occupy the right column above the title block
    pin_table_w = tb.TB_W - 14.0  # 166 mm aligned with title block right edge
    pt_x0 = fx1 - pin_table_w - 4.0
    diag_x0 = fx0 + 6.0
    diag_x1 = pt_x0 - 8.0
    diag_y_top = fy1 - 6.0
    diag_y_bot = fy0 + 58.0  # leave room bottom-left for Domain & Legend panel

    # Section heading
    sh.add(Text(diag_x0, diag_y_top - 2.0, "WIRING DIAGRAM (ASME Y14.44)", 3.2, bold=True,
                anchor="start", owner="heading", kind="label"))
    diag_top = diag_y_top - 8.0

    # Compute pitch/gap so both left and right stacks stay strictly inside [diag_y_bot, diag_top]
    avail_h = diag_top - diag_y_bot
    n_left = sum(max(len(c.pins), 1) for c in left_conns)
    n_right = sum(max(len(c.pins), 1) for c in right_conns)
    pitch = min(7.8, max(5.2, (avail_h - 14.0 * max(len(left_conns), len(right_conns))) / max(n_left, n_right, 1)))
    gap = 12.0
    if max(_stack_height(left_conns, pitch, gap), _stack_height(right_conns, pitch, gap)) > avail_h:
        gap = 8.0
        # Solve tight pitch if 5.2 exceeds avail_h; clamp cleanly down to 3.2 before rebalancing
        for test_cs in (left_conns, right_conns):
            if not test_cs:
                continue
            overhead = len(test_cs) * 12.0 + max(0, len(test_cs) - 1) * gap + 4.0
            n_side = sum(max(len(c.pins), 1) for c in test_cs)
            max_pitch_here = (avail_h - overhead) / max(n_side, 1)
            pitch = min(pitch, max_pitch_here)
        pitch = max(3.2, pitch)
        # Rebalance columns only if single-primary/rest stacking still overflows avail_h
        if max(_stack_height(left_conns, pitch, gap), _stack_height(right_conns, pitch, gap)) > avail_h and len(conns) > 2:
            l_tmp: list[Connector] = []
            r_tmp: list[Connector] = []
            lh_tmp = rh_tmp = 0.0
            for c in sorted(conns, key=lambda x: len(x.pins), reverse=True):
                ch = max(len(c.pins), 1) * pitch + 12.0 + gap
                if lh_tmp <= rh_tmp:
                    l_tmp.append(c)
                    lh_tmp += ch
                else:
                    r_tmp.append(c)
                    rh_tmp += ch
            left_conns, right_conns = l_tmp, r_tmp
    box_w = 40.0

    # Place left connectors
    pin_pos: dict[tuple[str, str], tuple[float, float]] = {}
    left_h_tot = _stack_height(left_conns, pitch, gap)
    ly = diag_top - max(0.0, (avail_h - left_h_tot) / 2.0)
    for c in left_conns:
        anch = _draw_connector_symbol(sh, c, diag_x0 + 2.0, ly, box_w, pitch, "right")
        for p, xy in anch.items():
            pin_pos[(c.id, p)] = xy
        ly -= max(len(c.pins), 1) * pitch + 12.0 + gap

    # Place right connectors
    right_h_tot = _stack_height(right_conns, pitch, gap)
    ry = diag_top - max(0.0, (avail_h - right_h_tot) / 2.0)
    rx0 = diag_x1 - box_w - 2.0
    for c in right_conns:
        anch = _draw_connector_symbol(sh, c, rx0, ry, box_w, pitch, "left")
        for p, xy in anch.items():
            pin_pos[(c.id, p)] = xy
        ry -= max(len(c.pins), 1) * pitch + 12.0 + gap

    # Place splices in the middle routing zone, vertically centred among their connected pins
    chan_x0 = diag_x0 + box_w + 11.0
    chan_x1 = rx0 - 9.0
    splice_pos: dict[str, tuple[float, float]] = {}
    mid_x = (chan_x0 + chan_x1) / 2.0
    for si, sp in enumerate(spec.splices):
        ys = []
        for w in spec.wires:
            if w.from_ref == sp.id and (w.to_ref, w.to_pin) in pin_pos:
                ys.append(pin_pos[(w.to_ref, w.to_pin)][1])
            elif w.to_ref == sp.id and (w.from_ref, w.from_pin) in pin_pos:
                ys.append(pin_pos[(w.from_ref, w.from_pin)][1])
        sy = sum(ys) / len(ys) if ys else (diag_y_bot + diag_top) / 2.0 - si * 18.0
        splice_pos[sp.id] = _draw_splice_symbol(sh, sp, mid_x, sy)

    # Pass 1: route all wires orthogonally and record their geometry so wire labels never cross vertical trunks
    n_wires = max(len(spec.wires), 1)
    ch_span = max(chan_x1 - chan_x0 - 10.0, 20.0)
    routed_wires: list[tuple[Wire, list[tuple[float, float]]]] = []
    unrouted_wires: list[tuple[Wire, list[str]]] = []
    vert_segs: list[tuple[float, float, float, float]] = []
    shield_pts: dict[str, list[tuple[float, float]]] = {}
    for wi, w in enumerate(spec.wires):
        p0 = pin_pos.get((w.from_ref, w.from_pin)) or splice_pos.get(w.from_ref)
        p1 = pin_pos.get((w.to_ref, w.to_pin)) or splice_pos.get(w.to_ref)
        if p0 is None or p1 is None:
            missing: list[str] = []
            if p0 is None:
                missing.append(f"{w.from_ref}:{w.from_pin}")
            if p1 is None:
                missing.append(f"{w.to_ref}:{w.to_pin}")
            unrouted_wires.append((w, missing))
            continue
        x_a, y_a = p0
        x_b, y_b = p1
        frac = (wi + 1) / (n_wires + 1)
        if abs(x_b - x_a) > 20.0:
            lo_x, hi_x = min(x_a, x_b) + 12.0, max(x_a, x_b) - 12.0
            x_ch = lo_x + (hi_x - lo_x) * (0.22 + 0.56 * frac)
        else:
            x_ch = chan_x0 + 5.0 + ch_span * frac
        for sid, (sx, sy) in splice_pos.items():
            if sid not in (w.from_ref, w.to_ref) and abs(x_ch - sx) < 6.0:
                x_ch = sx + 8.0 if x_ch >= sx else sx - 8.0

        pts = [(x_a, y_a), (x_ch, y_a), (x_ch, y_b), (x_b, y_b)] if abs(y_a - y_b) > 0.5 else [(x_a, y_a), (x_b, y_b)]
        sh.add(Poly(pts, layer=VISIBLE, style="thin", closed=False, owner=f"wire:{w.id}"))
        routed_wires.append((w, pts))
        for a_pt, b_pt in zip(pts, pts[1:]):
            if abs(a_pt[0] - b_pt[0]) < 0.05:
                vert_segs.append((a_pt[0], min(a_pt[1], b_pt[1]), a_pt[0], max(a_pt[1], b_pt[1])))
        if w.shield_group:
            shield_pts.setdefault(w.shield_group, []).append((x_a + 14.0, y_a))

    # Draw dashed shield loops around shielded cable groups before label placement
    placed_labels: list[Rect] = []
    for p in sh.prims:
        if isinstance(p, Text) and (p.owner or "").startswith(("conn:", "splice:")):
            placed_labels.append(rect_inflate(p.bbox(), 0.8))

    for sg_name, pts_sg in shield_pts.items():
        if len(pts_sg) < 2:
            continue
        sx = min(p[0] for p in pts_sg) + 4.0
        y_lo = min(p[1] for p in pts_sg) - 2.4
        y_hi = max(p[1] for p in pts_sg) + 2.4
        rx = 2.6
        cy = (y_lo + y_hi) / 2.0
        ry = (y_hi - y_lo) / 2.0
        oval = [(sx + rx * math.cos(2 * math.pi * k / 24), cy + ry * math.sin(2 * math.pi * k / 24))
                for k in range(25)]
        sh.add(Poly(oval, layer=HIDDEN, style="hidden", closed=True, owner=f"shield:{sg_name}"))
        # Drain tie dot at bottom-most conductor (shield drain wire)
        sh.add(Circle(sx, min(p[1] for p in pts_sg), 0.75, layer=VISIBLE, style="visible", owner=f"shield:{sg_name}"))
        sh.add(Text(sx, y_lo - 2.4, f"SHLD {sg_name}", 1.9, anchor="middle", owner=f"shield:{sg_name}", kind="label"))
        placed_labels.append((sx - rx - 1.5, y_lo - 4.0, sx + rx + 1.5, y_hi + 1.0))

    # Pass 2: place wire labels cleanly clear of all other labels AND all vertical wire trunks
    for w, pts in routed_wires:
        awg_s = f"{w.gauge_awg}G" if w.gauge_awg else (f"{w.gauge_mm2:g}" if w.gauge_mm2 else "")
        tag_s = f"{w.id} {awg_s} {w.color}".strip()
        ts = 2.0
        tw = text_width(tag_s, ts)
        h_segs = [(a_pt[0], b_pt[0], a_pt[1]) for a_pt, b_pt in zip(pts, pts[1:]) if abs(a_pt[1] - b_pt[1]) < 0.05]
        h_segs.sort(key=lambda seg: -abs(seg[1] - seg[0]))
        cand_spots: list[tuple[float, float]] = []
        for s_x0, s_x1, s_y in h_segs:
            lo, hi = min(s_x0, s_x1), max(s_x0, s_x1)
            if hi - lo >= tw + 2.0:
                for f_x in (0.2, 0.5, 0.8, 0.35, 0.65, 0.1, 0.9):
                    cx = lo + tw / 2.0 + 1.0 + (hi - lo - tw - 2.0) * f_x
                    cand_spots.append((cx, s_y + 1.6))
                    cand_spots.append((cx, s_y - 1.6))
        chosen_xy = None
        for require_clear_v in (True, False):
            for cx, cy in cand_spots:
                t_cand = Text(cx, cy, tag_s, ts, anchor="middle", owner=f"wirelbl:{w.id}", kind="label")
                bb = rect_inflate(t_cand.bbox(), 0.45)
                if any(rects_overlap(bb, ob) for ob in placed_labels):
                    continue
                if require_clear_v and any(seg_hits_rect(*vs, bb) for vs in vert_segs):
                    continue
                chosen_xy = (cx, cy)
                placed_labels.append(bb)
                break
            if chosen_xy is not None:
                break
        if chosen_xy is None and h_segs:
            lo, hi, s_y = min(h_segs[0][0], h_segs[0][1]), max(h_segs[0][0], h_segs[0][1]), h_segs[0][2]
            chosen_xy = ((lo + hi) / 2.0, s_y + 1.6)
            placed_labels.append(rect_inflate(Text(*chosen_xy, tag_s, ts).bbox(), 0.45))
        if chosen_xy is not None:
            # Subtle white halo prevents any incidental line from striking through label characters
            t_lbl = Text(chosen_xy[0], chosen_xy[1], tag_s, ts, anchor="middle",
                         owner=f"wirelbl:{w.id}", kind="label")
            bx0, by0, bx1, by1 = rect_inflate(t_lbl.bbox(), 0.35)
            sh.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                        layer=BORDER, style="thin", closed=True, fill_rgb=(1.0, 1.0, 1.0), stroke=False,
                        owner=f"wirelbl:{w.id}"))
            sh.add(t_lbl)

    if unrouted_wires:
        miss_desc = ", ".join(f"{w.id} ({'/'.join(m)})" for w, m in unrouted_wires)
        sh.add(Text(
            fx0 + 6.0,
            fy0 + 6.0,
            f"UNROUTED / MISSING ENDPOINTS: {miss_desc}",
            2.4,
            bold=True,
            anchor="start",
            owner="warning:unrouted",
            kind="note",
        ))

    # ---- Right column: Connector Pin-Out Tables (stacked top-down, paginated clear of title block)
    pw_map, pin_conflicts = _pin_wire_lookup_with_conflicts(spec)
    py = fy1 - 6.0
    sh.add(Text(pt_x0, py - 2.0, "CONNECTOR PIN-OUT TABLES", 3.0, bold=True,
                anchor="start", owner="pinout", kind="label"))
    py -= 6.5
    p_cols = [
        ("PIN", 12.0, "middle"),
        ("SIGNAL", 34.0, "start"),
        ("WIRE", 18.0, "middle"),
        ("GAUGE", 22.0, "middle"),
        ("COL", 18.0, "middle"),
        ("TO / DEST", pin_table_w - 104.0, "start"),
    ]
    base_row_h = 4.6 if total_pins > 20 else 5.2
    pin_floor = tbr[3] + 4.0
    est_pin_h = sum(6.0 + 5.2 + max(len(c.pins), 0) * base_row_h + 4.2 for c in spec.connectors)
    avail_pin_col_h = max(py - pin_floor, 20.0)
    if est_pin_h > avail_pin_col_h and total_pins > 0:
        row_h = max(3.6, min(base_row_h, (avail_pin_col_h - len(spec.connectors) * 15.4) / total_pins))
    else:
        row_h = base_row_h

    pinout_sheets: list[Sheet] = [sh]
    cur_sh = sh
    cur_tbr = tbr
    cur_x0 = pt_x0
    cur_py = py
    cur_floor = cur_tbr[3] + 4.0
    for c in spec.connectors:
        p_rows: list[list[str]] = []
        for pin in c.pins:
            conflict_wids = pin_conflicts.get((c.id, pin.pin))
            hit = pw_map.get((c.id, pin.pin))
            if conflict_wids:
                w, dest = hit  # type: ignore[misc]
                wids_s = ", ".join(conflict_wids)
                p_rows.append([
                    pin.pin,
                    pin.signal or w.signal,
                    wids_s,
                    w.gauge_label,
                    w.color,
                    f"DUPLICATE CAVITY ({wids_s}) -> {dest}",
                ])
            elif hit is not None:
                w, dest = hit
                p_rows.append([pin.pin, pin.signal or w.signal, w.id, w.gauge_label, w.color, dest])
            else:
                p_rows.append([pin.pin, pin.signal or "SPARE", "-", "-", "-",
                               "CAVITY PLUG" if pin.plugged else "NC"])
        k_s = f" | KEY {c.key_code}" if c.key_code else ""
        tbl_title = f"{c.id} - {c.name or c.part_number} ({c.part_number}{k_s})"
        row_idx = 0
        while row_idx < len(p_rows) or (len(p_rows) == 0 and row_idx == 0):
            avail_here = cur_py - cur_floor
            max_fit = int((avail_here - 11.2) // row_h) if avail_here > 11.2 else 0
            if (len(p_rows) > 0 and max_fit <= 0) or (len(p_rows) == 0 and avail_here < 11.2):
                if len(pinout_sheets) == 1:
                    cur_sh.add(Text(
                        cur_x0, cur_floor + 0.5,
                        "PIN-OUT TABLES CONTINUED ON NEXT SHEET",
                        2.1, bold=True, anchor="start", owner="pinout:cont", kind="note",
                    ))
                cont_sh, cont_fr, cont_tbr = _setup_sheet(
                    spec, size, "CONNECTOR PIN-OUT TABLES (CONT.)", "NTS",
                    f"1 OF {total_sheets}", date, shop,
                )
                pinout_sheets.append(cont_sh)
                cur_sh = cont_sh
                cur_tbr = cont_tbr
                cur_x0 = cont_fr[0] + 6.0
                cur_py = cont_fr[3] - 6.0
                cur_sh.add(Text(cur_x0, cur_py - 2.0, "CONNECTOR PIN-OUT TABLES (CONTINUED)", 3.0, bold=True,
                                anchor="start", owner="pinout", kind="label"))
                cur_py -= 6.5
                cur_floor = cur_tbr[3] + 4.0
                avail_here = cur_py - cur_floor
                max_fit = max(1, int((avail_here - 11.2) // row_h))
            chunk = p_rows[row_idx : row_idx + max_fit] if p_rows else []
            title_here = tbl_title if row_idx == 0 else f"{tbl_title} (CONT.)"
            cur_py = _draw_table(cur_sh, cur_x0, cur_py, title_here, p_cols, chunk,
                                 row_h=row_h, head_h=5.2, font_size=2.0, owner=f"pinout:{c.id}")
            cur_py -= 4.2
            if not p_rows:
                break
            row_idx += len(chunk)

    if pin_conflicts:
        conf_msg = "; ".join(f"{cid}:{pin} ({', '.join(wids)})" for (cid, pin), wids in sorted(pin_conflicts.items()))
        sh.add(Text(
            fx0 + 6.0,
            fy0 + (10.0 if unrouted_wires else 6.0),
            f"DUPLICATE PIN ASSIGNMENTS: {conf_msg}",
            2.3,
            bold=True,
            anchor="start",
            owner="warning:pin_conflict",
            kind="note",
        ))

    # ---- Bottom-left: Electrical Isolation Domains table & Symbol Legend
    dom_w = min(206.0, tbr[0] - fx0 - 12.0)
    dom_y = fy0 + 50.0
    if spec.domains:
        d_cols = [
            ("DOMAIN", 28.0, "start"),
            ("DESCRIPTION", 52.0, "start"),
            ("VOLTS", 20.0, "middle"),
            ("RETURN", 42.0, "start"),
            ("SEGREGATION", dom_w - 142.0, "start"),
        ]
        d_rows = [
            [
                d.id,
                d.name,
                f"{d.nominal_voltage_v:g} V" if d.nominal_voltage_v is not None else "-",
                d.return_topology,
                (f">= {d.min_separation_mm:g} mm from {', '.join(d.segregated_from)}"
                 if d.segregated_from else "Standard"),
            ]
            for d in spec.domains
        ]
        y_after = _draw_table(sh, fx0 + 6.0, dom_y, "ELECTRICAL ISOLATION DOMAINS", d_cols, d_rows,
                              row_h=5.0, head_h=5.4, font_size=2.1, owner="domains")
    else:
        y_after = dom_y

    # Compact legend strip under domains table
    leg_y = max(fy0 + 8.0, y_after - 7.5)
    sh.add(Text(fx0 + 6.0, leg_y,
                "LEGEND:  > PLUG PIN   < RECEPTACLE SOCKET   [o] INLINE SPLICE   --- SHIELDED GROUP   X CAVITY PLUG",
                2.2, anchor="start", owner="legend", kind="note"))
    return pinout_sheets


# ---------------------------------------------------------------- Sheet 2: Formboard Assembly View


def _formboard_bounds(spec: HarnessSpec) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for b in spec.bundles:
        for br in b.branches:
            for x, y in br.points_xy:
                xs.append(x)
                ys.append(y)
        for cl in b.clamps:
            xs.append(cl.at_xy[0])
            ys.append(cl.at_xy[1])
    for c in spec.connectors:
        if c.formboard_xy is not None:
            xs.append(c.formboard_xy[0])
            ys.append(c.formboard_xy[1])
    for sp in spec.splices:
        if sp.formboard_xy is not None:
            xs.append(sp.formboard_xy[0])
            ys.append(sp.formboard_xy[1])
    for ez in spec.exclusion_zones:
        xs.extend((ez.rect_xy[0], ez.rect_xy[2]))
        ys.extend((ez.rect_xy[1], ez.rect_xy[3]))
    if not xs:
        return (0.0, 0.0, 400.0, 150.0)
    return (min(xs), min(ys), max(xs), max(ys))


def _draw_dim_segment(
    sh: Sheet,
    p1: tuple[float, float],
    p2: tuple[float, float],
    offset: float,
    label: str,
    owner: str,
) -> None:
    """Aligned linear dimension line offset perpendicular to segment p1->p2 by ``offset`` mm."""
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    L = math.hypot(dx, dy)
    if L < 4.0:
        return
    ux, uy = dx / L, dy / L
    # Left normal
    nx, ny = -uy, ux
    sgn = 1.0 if offset >= 0 else -1.0
    off = abs(offset)
    a1 = (p1[0] + nx * sgn * 2.0, p1[1] + ny * sgn * 2.0)
    b1 = (p1[0] + nx * sgn * (off + 2.0), p1[1] + ny * sgn * (off + 2.0))
    a2 = (p2[0] + nx * sgn * 2.0, p2[1] + ny * sgn * 2.0)
    b2 = (p2[0] + nx * sgn * (off + 2.0), p2[1] + ny * sgn * (off + 2.0))
    d1 = (p1[0] + nx * sgn * off, p1[1] + ny * sgn * off)
    d2 = (p2[0] + nx * sgn * off, p2[1] + ny * sgn * off)
    sh.add(Line(a1[0], a1[1], b1[0], b1[1], layer=DIMS, style="thin", owner=owner))
    sh.add(Line(a2[0], a2[1], b2[0], b2[1], layer=DIMS, style="thin", owner=owner))
    mx, my = (d1[0] + d2[0]) / 2.0, (d1[1] + d2[1]) / 2.0
    tw = text_width(label, 3.0)
    if L >= tw + 9.0:
        half = tw / 2.0 + 1.5
        sh.add(Line(d1[0], d1[1], mx - ux * half, my - uy * half, layer=DIMS, style="thin", owner=owner))
        sh.add(Line(mx + ux * half, my + uy * half, d2[0], d2[1], layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead(d1, (-ux, -uy), owner, length=2.6, width=0.9))
        sh.add(arrowhead(d2, (ux, uy), owner, length=2.6, width=0.9))
        sh.add(Text(mx, my, label, 3.0, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
    else:
        sh.add(Line(d1[0], d1[1], d2[0], d2[1], layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead(d1, (-ux, -uy), owner, length=2.4, width=0.8))
        sh.add(arrowhead(d2, (ux, uy), owner, length=2.4, width=0.8))
        sh.add(Text(mx + nx * sgn * 3.5, my + ny * sgn * 3.5, label, 3.0, layer=DIMS,
                    anchor="middle", owner=owner, kind="dim"))


def _sheet2_formboard(
    spec: HarnessSpec, bom: list[BomItem], shop: ShopConfig | None, date: str, total_sheets: int,
) -> tuple[Sheet, ScaleChoice]:
    bx0, by0, bx1, by1 = _formboard_bounds(spec)
    fb_w = max(bx1 - bx0, 50.0)
    fb_h = max(by1 - by0, 30.0)
    # Auto sheet & ISO 5455 scale meeting largest view >= 40% sheet width
    choice = choose_sheet_and_scale(
        {"formboard": (fb_w, fb_h)},
        layout="single",
        requested_sheet="A3",
        candidate_sheets=("A3", "A2", "A1", "A0"),
        reserve_bottom=82.0,
        band_x=76.0,
        band_y=52.0,
    )
    sh, fr, tbr = _setup_sheet(spec, choice.sheet_size, "FORMBOARD ASSEMBLY VIEW",
                               choice.scale_text, f"2 OF {total_sheets}", date, shop)
    fx0, fy0, fx1, fy1 = fr
    s = choice.scale

    # Position formboard centred horizontally in frame, comfortably above title block and notes
    view_y0 = max(tbr[3] + 28.0, fy0 + 92.0)
    view_y1 = fy1 - 22.0
    avail_w = max((fx1 - fx0) - 64.0, 20.0)
    avail_h = max(view_y1 - view_y0, 20.0)
    drawn_w, drawn_h = fb_w * s, fb_h * s
    if drawn_w > avail_w or drawn_h > avail_h:
        # Escalate / re-request tighter scale with full clearance bands before falling back
        retry = choose_sheet_and_scale(
            {"formboard": (fb_w, fb_h)},
            layout="single",
            requested_sheet=choice.sheet_size,
            candidate_sheets=("A2", "A1", "A0"),
            reserve_bottom=92.0,
            band_x=84.0,
            band_y=114.0,
        )
        if retry.sheet_size != choice.sheet_size or retry.scale < choice.scale:
            choice = retry
            sh, fr, tbr = _setup_sheet(spec, choice.sheet_size, "FORMBOARD ASSEMBLY VIEW",
                                       choice.scale_text, f"2 OF {total_sheets}", date, shop)
            fx0, fy0, fx1, fy1 = fr
            s = choice.scale
            view_y0 = max(tbr[3] + 28.0, fy0 + 92.0)
            view_y1 = fy1 - 22.0
            avail_w = max((fx1 - fx0) - 64.0, 20.0)
            avail_h = max(view_y1 - view_y0, 20.0)
            drawn_w, drawn_h = fb_w * s, fb_h * s
        if drawn_w > avail_w or drawn_h > avail_h:
            fit_scale = min(avail_w / fb_w, avail_h / fb_h)
            std_cands = (1.0, 0.5, 0.2, 0.1, 0.05, 0.04, 0.02, 0.01, 0.005, 0.002, 0.001)
            picked = next((sc for sc in std_cands if sc <= fit_scale), None)
            if picked is None:
                _log.warning(
                    "Formboard (%g x %g mm) exceeds smallest standard scale on %s; clamping scale to fit",
                    fb_w, fb_h, choice.sheet_size,
                )
                s = fit_scale
                scale_txt = f"1:{1.0 / max(s, 1e-9):.1f}"
            else:
                s = picked
                scale_txt = "1:1" if s >= 1.0 else f"1:{round(1.0 / s)}"
            choice = replace(
                choice,
                scale=s,
                scale_text=scale_txt,
                width_share=(fb_w * s) / max(fx1 - fx0, 1.0),
            )
            sh, fr, tbr = _setup_sheet(spec, choice.sheet_size, "FORMBOARD ASSEMBLY VIEW",
                                       choice.scale_text, f"2 OF {total_sheets}", date, shop)
            fx0, fy0, fx1, fy1 = fr
            view_y0 = max(tbr[3] + 28.0, fy0 + 92.0)
            view_y1 = fy1 - 22.0
            drawn_w, drawn_h = fb_w * s, fb_h * s

    ox = max(fx0 + 32.0, min(fx1 - 32.0 - drawn_w, fx0 + max(32.0, (fx1 - fx0 - drawn_w) / 2.0)))
    oy = max(view_y0, min(view_y1 - drawn_h, view_y0 + max(0.0, (view_y1 - view_y0 - drawn_h) / 2.0)))

    def S(x: float, y: float) -> tuple[float, float]:
        return (ox + (x - bx0) * s, oy + (y - by0) * s)

    sh.add(Text(fx0 + 6.0, fy1 - 6.0, f"FORMBOARD ASSEMBLY VIEW  (SCALE {choice.scale_text})",
                3.4, bold=True, anchor="start", owner="heading", kind="label"))

    # Find-number map from BOM for balloons
    ref_find: dict[str, int] = {}
    for item in bom:
        for r in item.ref_des.split(","):
            rk = r.strip()
            if rk and rk not in ref_find:
                ref_find[rk] = item.find

    placed_boxes: list[Rect] = [rect_inflate(tbr, 2.0)]

    def _add_clear_text(x: float, y: float, text_s: str, size: float = 2.6, bold: bool = False,
                        owner: str = "label", offsets: tuple[tuple[float, float], ...] = ((0, 0),)) -> tuple[float, float]:
        for dx, dy in offsets:
            t = Text(x + dx, y + dy, text_s, size, bold=bold, anchor="middle", owner=owner, kind="label")
            bb = rect_inflate(t.bbox(), 0.4)
            if (bb[0] >= fx0 + 2 and bb[2] <= fx1 - 2 and bb[1] >= fy0 + 2 and bb[3] <= fy1 - 2
                    and not any(rects_overlap(bb, ob) for ob in placed_boxes)):
                sh.add(t)
                placed_boxes.append(bb)
                return (x + dx, y + dy)
        t = Text(x + offsets[0][0], y + offsets[0][1], text_s, size, bold=bold, anchor="middle",
                 owner=owner, kind="label")
        sh.add(t)
        placed_boxes.append(rect_inflate(t.bbox(), 0.4))
        return (x + offsets[0][0], y + offsets[0][1])

    # ---- Exclusion zones (drawn first, behind bundles)
    for ez in spec.exclusion_zones:
        rx0, rx1 = sorted((float(ez.rect_xy[0]), float(ez.rect_xy[2])))
        ry0, ry1 = sorted((float(ez.rect_xy[1]), float(ez.rect_xy[3])))
        ex0, ey0 = S(rx0, ry0)
        ex1, ey1 = S(rx1, ry1)
        ex0, ex1 = sorted((ex0, ex1))
        ey0, ey1 = sorted((ey0, ey1))
        if ex1 - ex0 < 1e-6 or ey1 - ey0 < 1e-6:
            _log.warning("Skipping degenerate exclusion zone %s (%s)", ez.id, ez.name)
            continue
        sh.add(Poly([(ex0, ey0), (ex1, ey0), (ex1, ey1), (ex0, ey1)],
                    layer=HIDDEN, style="hidden", closed=True,
                    fill_rgb=(0.97, 0.94, 0.94), stroke=True, owner=f"ez:{ez.id}"))
        # Diagonal keep-out hatch lines inside exclusion zone
        step = 6.0
        span = (ex1 - ex0) + (ey1 - ey0)
        d = step
        while d < span:
            xa = max(ex0, ex0 + d - (ey1 - ey0))
            ya = ey0 + (d - (xa - ex0))
            xb = min(ex1, ex0 + d)
            yb = ey0 + (d - (xb - ex0))
            if abs(xb - xa) > 0.5:
                sh.add(Line(xa, ya, xb, yb, layer=HIDDEN, style="thin", owner=f"ez:{ez.id}"))
            d += step
        # Place exclusion label below or centred with clean white mask box
        emx, emy = (ex0 + ex1) / 2.0, (ey0 + ey1) / 2.0
        lbl = f"KEEP-OUT: {ez.name}"
        ls, lfs = _fit_text(lbl, 2.2, max(ex1 - ex0 - 4.0, 20.0), bold=True)
        lw = text_width(ls, lfs, bold=True) + 2.4
        sh.add(Poly([(emx - lw / 2, emy - 2.0), (emx + lw / 2, emy - 2.0),
                     (emx + lw / 2, emy + 2.0), (emx - lw / 2, emy + 2.0)],
                    layer=BORDER, style="thin", closed=True, fill_rgb=(1.0, 1.0, 1.0), stroke=False,
                    owner=f"ez:{ez.id}"))
        sh.add(Text(emx, emy, ls, lfs, bold=True, anchor="middle", owner=f"ez:{ez.id}", kind="label"))
        # Register FULL exclusion zone rect as an obstacle so clamp labels never land on its border
        placed_boxes.append(rect_inflate((ex0, ey0, ex1, ey1), 3.0))

    # ---- Bundles and Branches (double-wall harness envelope + centreline + branch length dims)
    multi_seg_totals: list[str] = []
    for b_idx, bundle in enumerate(spec.bundles):
        for br_idx, br in enumerate(bundle.branches):
            if len(br.points_xy) < 2:
                continue
            spts = [S(x, y) for x, y in br.points_xy]
            half_w = max(1.4, min(3.4, br.diameter_mm * s * 0.45))
            # Draw parallel outer sleeve edges per segment
            for a, b_pt in zip(spts, spts[1:]):
                dx, dy = b_pt[0] - a[0], b_pt[1] - a[1]
                L = math.hypot(dx, dy)
                if L < 1e-6:
                    continue
                nx, ny = -dy / L * half_w, dx / L * half_w
                sh.add(Line(a[0] + nx, a[1] + ny, b_pt[0] + nx, b_pt[1] + ny,
                            layer=VISIBLE, style="visible", owner=f"view:formboard:{br.id}"))
                sh.add(Line(a[0] - nx, a[1] - ny, b_pt[0] - nx, b_pt[1] - ny,
                            layer=VISIBLE, style="visible", owner=f"view:formboard:{br.id}"))
                sh.add(Line(a[0], a[1], b_pt[0], b_pt[1],
                            layer=CENTER, style="center", owner=f"cl:{br.id}"))

            # Dimension the longest straight segment with true segment length; emit separate total when multi-segment
            seg_idx, (p_a, p_b) = max(
                enumerate(zip(br.points_xy, br.points_xy[1:])),
                key=lambda item: math.hypot(item[1][1][0] - item[1][0][0], item[1][1][1] - item[1][0][1]),
            )
            a_s, b_s = spts[seg_idx], spts[seg_idx + 1]
            seg_len = round(math.hypot(p_b[0] - p_a[0], p_b[1] - p_a[1]), 1)
            # Put upper bundle dimensions above, lower bundle dimensions below
            mid_y = (a_s[1] + b_s[1]) / 2.0
            dim_off = 12.0 if mid_y >= oy + drawn_h * 0.45 else -12.0
            if abs(b_s[0] - a_s[0]) < abs(b_s[1] - a_s[1]):
                dim_off = -12.0
            blen = br.computed_length_mm()
            is_multi = len(br.points_xy) > 2 or abs(seg_len - blen) > 0.5
            if is_multi:
                dim_lbl = f"{br.id} SEG: {seg_len:g} mm"
                multi_seg_totals.append(f"{br.id}={blen:g} mm")
            else:
                dim_lbl = f"{br.id}: {blen:g} mm"
            _draw_dim_segment(sh, a_s, b_s, dim_off, dim_lbl, owner=f"dim:{br.id}")
            # Register branch dim text box so clamp labels AND leader shafts stay completely clear
            dm_x = (a_s[0] + b_s[0]) / 2.0
            dm_y = (a_s[1] + b_s[1]) / 2.0 + dim_off
            dm_hw = text_width(dim_lbl, 3.0) / 2.0 + 3.0
            placed_boxes.append((dm_x - dm_hw, dm_y - 3.5, dm_x + dm_hw, dm_y + 3.5))

        # ---- Clamp / tie-wrap / grommet points along the bundle
        from mfgr.drawing.sheet import seg_hits_rect as _seg_hits

        for cl in bundle.clamps:
            cx, cy = S(cl.at_xy[0], cl.at_xy[1])
            own = f"clamp:{cl.id}"
            if cl.kind == "p_clamp":
                sh.add(Circle(cx, cy, 3.0, layer=VISIBLE, style="medium", owner=own))
                sh.add(Line(cx - 3.8, cy, cx + 3.8, cy, layer=VISIBLE, style="thin", owner=own))
                sh.add(Line(cx, cy - 3.8, cx, cy + 3.8, layer=VISIBLE, style="thin", owner=own))
            elif cl.kind == "grommet":
                sh.add(Poly([(cx - 2.2, cy - 3.6), (cx + 2.2, cy - 3.6), (cx + 1.2, cy),
                             (cx + 2.2, cy + 3.6), (cx - 2.2, cy + 3.6), (cx - 1.2, cy)],
                            layer=VISIBLE, style="medium", closed=True, owner=own))
            else:
                sh.add(Line(cx - 0.9, cy - 3.2, cx - 0.9, cy + 3.2, layer=VISIBLE, style="medium", owner=own))
                sh.add(Line(cx + 0.9, cy - 3.2, cx + 0.9, cy + 3.2, layer=VISIBLE, style="medium", owner=own))
            sta_s = f" STA {cl.station_mm:g}" if cl.station_mm is not None else ""
            cl_lbl = f"{cl.id} ({cl.kind.replace('_', ' ').upper()}){sta_s}"
            go_up = cy >= oy + drawn_h * 0.45
            ly_dir = -1.0 if go_up else 1.0
            # Candidate offsets (dx, dy) from clamp centre — prefer clear box AND non-crossing leader
            cands = [
                (6.0, ly_dir * 16.0),
                (-16.0, ly_dir * 16.0),
                (18.0, ly_dir * 14.0),
                (-28.0, ly_dir * 14.0),
                (26.0, -ly_dir * 21.0),
                (-26.0, -ly_dir * 21.0),
                (34.0, -ly_dir * 19.0),
                (-34.0, -ly_dir * 19.0),
                (6.0, -ly_dir * 21.0),
                (-30.0, ly_dir * 22.0),
                (30.0, ly_dir * 22.0),
            ]
            chosen_cl: tuple[float, float] | None = None
            for check_leader in (True, False):
                for ddx, ddy in cands:
                    tx, ty = cx + ddx, cy + ddy
                    t_c = Text(tx, ty, cl_lbl, 2.3, anchor="middle", owner=own, kind="label")
                    bb = rect_inflate(t_c.bbox(), 0.8)
                    if bb[0] < fx0 + 2 or bb[2] > fx1 - 2 or bb[1] < fy0 + 2 or bb[3] > fy1 - 2:
                        continue
                    if any(rects_overlap(bb, ob) for ob in placed_boxes):
                        continue
                    lsx, lsy = cx, cy + (3.0 if ty > cy else -3.0)
                    lex, ley = tx, ty - (1.8 if ty > cy else -1.8)
                    if check_leader and any(_seg_hits(lsx, lsy, lex, ley, ob) for ob in placed_boxes):
                        continue
                    chosen_cl = (tx, ty)
                    sh.add(t_c)
                    placed_boxes.append(bb)
                    break
                if chosen_cl is not None:
                    break
            if chosen_cl is None:
                chosen_cl = _add_clear_text(cx + 6.0, cy + ly_dir * 16.0, cl_lbl, size=2.3, owner=own,
                                            offsets=((0, 0), (0, -ly_dir * 34.0)))
            lx, ly = chosen_cl
            sh.add(Line(cx, cy + (3.0 if ly > cy else -3.0), lx, ly - (1.8 if ly > cy else -1.8),
                        layer=DIMS, style="thin", owner=own))

    # ---- Connector physical blocks + BOM balloons at formboard tips
    bal_r = 3.6
    for c in spec.connectors:
        if c.formboard_xy is None:
            continue
        cx, cy = S(c.formboard_xy[0], c.formboard_xy[1])
        own = f"view:formboard:{c.id}"
        hw, hh = 7.5, max(5.0, min(14.0, len(c.pins) * 1.1 + 3.0))
        sh.add(Poly([(cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)],
                    layer=VISIBLE, style="visible", closed=True,
                    fill_rgb=(0.95, 0.96, 0.98), stroke=True, owner=own))
        # Keying notch on top edge
        sh.add(Poly([(cx - 2.0, cy + hh), (cx, cy + hh - 2.0), (cx + 2.0, cy + hh)],
                    layer=VISIBLE, style="medium", closed=False, owner=own))
        sh.add(Text(cx, cy + 1.2, c.id, 2.8, bold=True, anchor="middle", owner=own, kind="label"))
        if c.key_code:
            sh.add(Text(cx, cy - 2.0, f"KEY {c.key_code}", 2.0, anchor="middle", owner=own, kind="label"))
        placed_boxes.append((cx - hw - 1.0, cy - hh - 1.0, cx + hw + 1.0, cy + hh + 1.0))

        # Place connector name callout & BOM find balloon cleanly outside housing
        on_left = cx <= ox + drawn_w * 0.25
        bx = cx - hw - 10.0 if on_left else cx + hw + 10.0
        by = cy + hh + 6.0
        find_no = ref_find.get(c.id)
        if find_no is not None:
            tag = {"balloon": find_no, "characteristic-id": f"bom-{c.id}"}
            ax, ay = cx + (-hw if on_left else hw), cy + hh * 0.5
            ddx, ddy = ax - bx, ay - by
            dist = math.hypot(ddx, ddy) or 1.0
            sx_l, sy_l = bx + ddx / dist * bal_r, by + ddy / dist * bal_r
            sh.add(Line(sx_l, sy_l, ax, ay, layer=DIMS, style="thin", owner="balloon"))
            sh.add(Circle(bx, by, bal_r, layer=DIMS, style="medium", owner="balloon", tag=tag))
            sh.add(Text(bx, by, str(find_no), 3.0, layer=TEXT, owner="balloon", kind="balloon", tag=tag))
            placed_boxes.append((bx - bal_r - 1, by - bal_r - 1, bx + bal_r + 1, by + bal_r + 1))

    # ---- Splice physical markers + balloons on formboard
    for sp in spec.splices:
        if sp.formboard_xy is None:
            continue
        sx, sy = S(sp.formboard_xy[0], sp.formboard_xy[1])
        own = f"view:formboard:{sp.id}"
        sh.add(Poly([(sx - 4.5, sy - 2.5), (sx + 4.5, sy - 2.5), (sx + 4.5, sy + 2.5), (sx - 4.5, sy + 2.5)],
                    layer=VISIBLE, style="medium", closed=True,
                    fill_rgb=(1.0, 1.0, 1.0), stroke=True, owner=own))
        sh.add(Circle(sx, sy, 0.9, layer=VISIBLE, style="visible", owner=own))
        _add_clear_text(sx, sy - 6.0, sp.id, size=2.4, bold=True, owner=own,
                        offsets=((0, 0), (0, 11.5), (10, -6.0)))
        find_no = ref_find.get(sp.id)
        if find_no is not None:
            bx, by = sx - 12.0, sy - 14.0
            tag = {"balloon": find_no, "characteristic-id": f"bom-{sp.id}"}
            ax, ay = sx - 3.0, sy - 2.5
            ddx, ddy = ax - bx, ay - by
            dist = math.hypot(ddx, ddy) or 1.0
            sx_l, sy_l = bx + ddx / dist * bal_r, by + ddy / dist * bal_r
            sh.add(Line(sx_l, sy_l, ax, ay, layer=DIMS, style="thin", owner="balloon"))
            sh.add(Circle(bx, by, bal_r, layer=DIMS, style="medium", owner="balloon", tag=tag))
            sh.add(Text(bx, by, str(find_no), 3.0, layer=TEXT, owner="balloon", kind="balloon", tag=tag))
            placed_boxes.append((bx - bal_r - 1, by - bal_r - 1, bx + bal_r + 1, by + bal_r + 1))

    # ---- Discrete components (fuses, relays, breakers, etc.) + BOM balloons on formboard (HAR-09)
    for comp in spec.components:
        if comp.formboard_xy is None:
            continue
        cx, cy = S(comp.formboard_xy[0], comp.formboard_xy[1])
        own = f"view:formboard:{comp.id}"
        hw, hh = 6.0, 4.0
        sh.add(Poly([(cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)],
                    layer=VISIBLE, style="medium", closed=True,
                    fill_rgb=(0.98, 0.96, 0.90), stroke=True, owner=own))
        sh.add(Text(cx, cy, comp.id, 2.5, bold=True, anchor="middle", owner=own, kind="label"))
        placed_boxes.append((cx - hw - 1.0, cy - hh - 1.0, cx + hw + 1.0, cy + hh + 1.0))
        find_no = ref_find.get(comp.id)
        if find_no is not None:
            bx, by = cx + hw + 9.0, cy + hh + 7.0
            tag = {"balloon": find_no, "characteristic-id": f"bom-{comp.id}"}
            ax, ay = cx + hw, cy + hh * 0.5
            ddx, ddy = ax - bx, ay - by
            dist = math.hypot(ddx, ddy) or 1.0
            sx_l, sy_l = bx + ddx / dist * bal_r, by + ddy / dist * bal_r
            sh.add(Line(sx_l, sy_l, ax, ay, layer=DIMS, style="thin", owner="balloon"))
            sh.add(Circle(bx, by, bal_r, layer=DIMS, style="medium", owner="balloon", tag=tag))
            sh.add(Text(bx, by, str(find_no), 3.0, layer=TEXT, owner="balloon", kind="balloon", tag=tag))
            placed_boxes.append((bx - bal_r - 1, by - bal_r - 1, bx + bal_r + 1, by + bal_r + 1))

    # ---- Overall formboard length & width dimensions
    _draw_dim_segment(sh, (ox, oy), (ox + drawn_w, oy), -26.0, f"OVERALL {fb_w:g} mm", owner="dim:overall_L")
    _draw_dim_segment(sh, (ox, oy), (ox, oy + drawn_h), 24.0, f"{fb_h:g}", owner="dim:overall_W")

    # ---- ASME Y14.44 General Harness Notes (bottom-left)
    notes = [
        f"FABRICATE AND INSPECT PER {spec.standard}.",
        f"DIMENSIONS IN MILLIMETERS. BRANCH LENGTH TOLERANCE +/- {spec.length_tol_mm:g} MM UNLESS NOTED.",
        "CRIMP CONTACTS WITH CALIBRATED TOOL; PULL-TEST SAMPLE PER IPC/WHMA-A-620.",
        "BALLOON NUMBERS CORRESPOND TO FIND NUMBERS IN HARNESS BOM (SHEET 3).",
    ]
    if multi_seg_totals:
        notes.append("TOTAL MULTI-SEGMENT BRANCH LENGTHS: " + ", ".join(multi_seg_totals) + ".")
    notes += [n.upper() for n in spec.notes]
    ny = fy0 + 5.0
    lh = 4.6
    max_nw = tbr[0] - fx0 - 16.0
    notes_ceil = min(fy1 - 10.0, oy - 4.0)
    if notes_ceil < fy0 + 24.0:
        notes_ceil = fy1 - 10.0
    avail_nh = max(notes_ceil - ny - 3.5, lh)
    if len(notes) * lh > avail_nh:
        lh = max(3.4, min(lh, avail_nh / max(len(notes), 1)))
    max_lines = max(1, int(avail_nh // lh))
    if len(notes) > max_lines:
        omitted = len(notes) - (max_lines - 1)
        _log.warning("Formboard notes (%d lines) exceed frame ceiling; omitting %d trailing lines", len(notes), omitted)
        notes = notes[: max_lines - 1] + [
            f"ADDITIONAL {omitted} SPEC NOTE(S) OMITTED DUE TO SHEET FRAME HEIGHT."
        ]
    base_fs = 2.5 if lh >= 4.0 else 2.1
    for idx_n, line in enumerate(reversed(notes)):
        num_i = len(notes) - idx_n
        txt, fs = _fit_text(f"{num_i}. {line}", base_fs, max_nw)
        sh.add(Text(fx0 + 6.0, ny + idx_n * lh, txt, fs, anchor="start", owner="notes", kind="note"))
    sh.add(Text(fx0 + 6.0, ny + len(notes) * lh + 1.5, "NOTES (ASME Y14.44):", 2.9, bold=True,
                anchor="start", owner="notes", kind="note"))

    return sh, choice


# ---------------------------------------------------------------- Sheet 3: Wire List & Harness BOM


def _draw_sheet3_summary(
    sh: Sheet,
    fr: Rect,
    tbr: Rect,
    spec: HarnessSpec,
    checks: list[HarnessCheck],
) -> None:
    """Draw bottom-left Summary & Automated Checks block strictly from finalized checks."""
    x0 = fr[0] + 6.0
    sum_w = tbr[0] - x0 - 6.0
    sum_top = tbr[3]
    all_ok = all(c.ok for c in checks)
    s_cols = [("PARAMETER", 68.0, "start"), ("VALUE", sum_w - 68.0, "start")]
    unrouted = _find_unrouted_wires(spec)
    s_rows = [
        ["TOTAL WIRES / CONDUCTOR LENGTH", f"{len(spec.wires)} wires  /  {total_wire_length_m(spec):.3f} m"],
        ["CONNECTORS / SPLICES / BUNDLES",
         f"{len(spec.connectors)} connectors, {len(spec.splices)} splices, {len(spec.bundles)} bundles"],
        ["ESTIMATED HARNESS MASS", f"{estimate_mass_kg(spec):.4f} kg  (incl. {spec.wire_waste_pct:g}% wire allowance in BOM)"],
        ["AUTOMATED CHECKS (HAR-01..06)",
         "ALL PASS" if all_ok else ", ".join(f"{c.id} FAIL" for c in checks if not c.ok)],
        ["GOVERNING STANDARD", spec.standard],
    ]
    if unrouted:
        s_rows.append([
            "WIRES NOT SHOWN (SHEET 1)",
            ", ".join(f"{w.id} (missing {'/'.join(m)})" for w, m in unrouted),
        ])
    _draw_table(sh, x0, sum_top, "HARNESS SUMMARY & VERIFICATION", s_cols, s_rows,
                row_h=5.2, head_h=5.4, font_size=2.1, owner="summary")


def _build_sheet3_pages(
    spec: HarnessSpec,
    bom: list[BomItem],
    shop: ShopConfig | None,
    date: str,
    total_sheets: int,
) -> tuple[list[Sheet], Rect, Rect]:
    """Build Sheet 3 (and continuation sheets if needed), stopping all tables >= tbr[3] + 6.0."""
    size = "A3" if len(spec.wires) <= 18 and len(bom) <= 18 else "A2"
    pages: list[Sheet] = []

    def _new_page(subtitle: str) -> tuple[Sheet, Rect, Rect]:
        sh_p, fr_p, tbr_p = _setup_sheet(spec, size, subtitle, "NTS", f"3 OF {total_sheets}", date, shop)
        pages.append(sh_p)
        return sh_p, fr_p, tbr_p

    sh, fr, tbr = _new_page("WIRE LIST & HARNESS BOM")
    fx0, fy0, fx1, fy1 = fr
    full_w = (fx1 - fx0) - 12.0
    x0 = fx0 + 6.0
    y_cur = fy1 - 6.0
    y_floor = tbr[3] + 6.0

    # ---- Table 1: Wire List (From-To Run Schedule), paginated above summary/title block
    w_cols = [
        ("WIRE", 20.0, "middle"),
        ("FROM", 26.0, "middle"),
        ("TO", 26.0, "middle"),
        ("GAUGE", 24.0, "middle"),
        ("COLOUR", 22.0, "middle"),
        ("SPECIFICATION", 48.0, "start"),
        ("LENGTH (mm)", 26.0, "end"),
        ("SHIELD", 20.0, "middle"),
        ("BUNDLE", 22.0, "middle"),
        ("DOMAIN", 32.0, "start"),
        ("SIGNAL", full_w - 266.0, "start"),
    ]
    w_rows = [
        [
            w.id,
            w.from_label,
            w.to_label,
            w.gauge_label,
            w.color,
            w.spec,
            f"{w.length_mm:g}",
            w.shield_group or ("YES" if w.shielded else "-"),
            w.bundle_id or "-",
            w.domain or "-",
            w.signal,
        ]
        for w in sorted(spec.wires, key=lambda x: x.id)
    ]
    wire_row_h = 5.2
    if not w_rows:
        y_cur = _draw_table(
            sh, x0, y_cur, "WIRE LIST (FROM-TO RUN SCHEDULE)", w_cols, [],
            row_h=wire_row_h, head_h=6.0, font_size=2.2, owner="wirelist",
        )
        y_cur -= 6.0
    else:
        w_idx = 0
        while w_idx < len(w_rows):
            avail = y_cur - y_floor
            fit_n = int((avail - 12.0) // wire_row_h) if avail > 12.0 else 0
            if fit_n <= 0:
                sh, fr, tbr = _new_page("WIRE LIST & HARNESS BOM (CONT.)")
                fx0, fy0, fx1, fy1 = fr
                full_w = (fx1 - fx0) - 12.0
                x0 = fx0 + 6.0
                y_cur = fy1 - 6.0
                y_floor = tbr[3] + 6.0
                fit_n = max(1, int((y_cur - y_floor - 12.0) // wire_row_h))
            chunk = w_rows[w_idx : w_idx + fit_n]
            w_title = "WIRE LIST (FROM-TO RUN SCHEDULE)" if w_idx == 0 else "WIRE LIST (FROM-TO RUN SCHEDULE - CONT.)"
            y_cur = _draw_table(
                sh, x0, y_cur, w_title, w_cols, chunk,
                row_h=wire_row_h, head_h=6.0, font_size=2.2, owner="wirelist",
            )
            y_cur -= 6.0
            w_idx += len(chunk)

    # ---- Table 2: Harness Bill of Materials, paginated strictly above tbr[3] + 6.0
    b_cols = [
        ("FIND", 14.0, "middle"),
        ("PART NUMBER", 42.0, "start"),
        ("DESCRIPTION", 112.0, "start"),
        ("SPEC / MPN", 58.0, "start"),
        ("QTY", 20.0, "end"),
        ("UNIT", 16.0, "middle"),
        ("REF DES", full_w - 262.0, "start"),
    ]
    b_rows = [
        [str(it.find), it.part_number, it.description, it.spec_or_mpn, f"{it.qty:g}", it.unit, it.ref_des]
        for it in bom
    ]
    avail_bom_h = y_cur - y_floor
    if not b_rows:
        if avail_bom_h < 18.0:
            sh, fr, tbr = _new_page("WIRE LIST & HARNESS BOM (CONT.)")
            fx0, fy0, fx1, fy1 = fr
            x0 = fx0 + 6.0
            y_cur = fy1 - 6.0
        _draw_table(sh, x0, y_cur, "HARNESS BILL OF MATERIALS (BOM)", b_cols, [],
                    row_h=5.2, head_h=5.8, font_size=2.1, owner="bom")
    elif avail_bom_h >= 12.0 + len(b_rows) * 3.8:
        bom_row_h = min(5.4, max(3.8, (avail_bom_h - 12.0) / max(len(bom), 1)))
        _draw_table(sh, x0, y_cur, "HARNESS BILL OF MATERIALS (BOM)", b_cols, b_rows,
                    row_h=bom_row_h, head_h=5.8, font_size=2.1, owner="bom")
    else:
        bom_row_h = 4.6
        b_idx = 0
        while b_idx < len(b_rows):
            avail = y_cur - y_floor
            fit_n = int((avail - 11.8) // bom_row_h) if avail > 11.8 else 0
            if fit_n <= 0:
                sh, fr, tbr = _new_page("WIRE LIST & HARNESS BOM (CONT.)")
                fx0, fy0, fx1, fy1 = fr
                x0 = fx0 + 6.0
                y_cur = fy1 - 6.0
                y_floor = tbr[3] + 6.0
                fit_n = max(1, int((y_cur - y_floor - 11.8) // bom_row_h))
            chunk = b_rows[b_idx : b_idx + fit_n]
            b_title = "HARNESS BILL OF MATERIALS (BOM)" if b_idx == 0 else "HARNESS BILL OF MATERIALS (BOM - CONT.)"
            y_cur = _draw_table(sh, x0, y_cur, b_title, b_cols, chunk,
                                row_h=bom_row_h, head_h=5.8, font_size=2.1, owner="bom")
            y_cur -= 6.0
            b_idx += len(chunk)

    return pages, fr, tbr


def _sheet3_wire_list_and_bom(
    spec: HarnessSpec, bom: list[BomItem], checks: list[HarnessCheck],
    shop: ShopConfig | None, date: str, total_sheets: int,
) -> Sheet:
    pages, last_fr, last_tbr = _build_sheet3_pages(spec, bom, shop, date, total_sheets)
    _draw_sheet3_summary(pages[-1], last_fr, last_tbr, spec, checks)
    return pages[-1]


def _renumber_sheets(sheets: list[Sheet], initial_total: int) -> None:
    """Update title-block 'i OF N' sheet numbers when overflow spawns continuation pages."""
    total = len(sheets)
    if total == initial_total:
        return
    pat = re.compile(rf"^\d+\s+OF\s+{initial_total}$")
    for idx, sh in enumerate(sheets, start=1):
        for p in sh.prims:
            if isinstance(p, Text) and (p.owner or "") == "title" and pat.fullmatch(p.s.strip()):
                p.s = f"{idx} OF {total}"


def harness_sheets(
    spec: HarnessSpec,
    shop: ShopConfig | None = None,
    *,
    date: str = "2026-01-01",
    parent_mass_budget_kg: float | None = None,
    include_all_checks: bool = False,
) -> HarnessDrawingOut:
    """Generate the ASME Y14.44 wire harness drawing package (3+ sheets)."""
    bom = harness_bom(spec)
    initial_total = 3
    s1_pages = _sheet1_wiring_diagram(spec, shop, date, initial_total)
    s2, choice = _sheet2_formboard(spec, bom, shop, date, initial_total)
    s3_pages, s3_last_fr, s3_last_tbr = _build_sheet3_pages(spec, bom, shop, date, initial_total)
    sheets = [*s1_pages, s2, *s3_pages]
    _renumber_sheets(sheets, initial_total)

    # Single check_harness pass across ALL sheets (including Sheet 3 Wire List & BOM) before drawing Summary
    all_checks = check_harness(
        spec, sheets, parent_mass_budget_kg=parent_mass_budget_kg, include_extended=True,
    )
    unrouted = _find_unrouted_wires(spec)
    if unrouted:
        unrouted_msgs = [
            f"wire {w.id} dropped from sheet 1 wiring diagram: unresolved endpoint(s) {', '.join(m)}"
            for w, m in unrouted
        ]
        har02_f = next((c for c in all_checks if c.id == "HAR-02"), None)
        if har02_f is not None:
            har02_f.ok = False
            for msg in unrouted_msgs:
                if msg not in har02_f.findings:
                    har02_f.findings.append(msg)
        else:
            all_checks.append(HarnessCheck(id="HAR-02", name="Wire continuity", ok=False,
                                           severity="critical", findings=unrouted_msgs))

    # Render finalized check status into the Sheet 3 Summary & Verification table
    s3_last = s3_pages[-1]
    _draw_sheet3_summary(s3_last, s3_last_fr, s3_last_tbr, spec, all_checks)

    # Keep HAR-07..09 in checks whenever any fails, or bulkheads/components are defined, or caller opts in
    ext_active = (
        include_all_checks
        or bool(spec.bulkheads)
        or bool(spec.components)
        or any(not c.ok for c in all_checks if c.id in ("HAR-07", "HAR-08", "HAR-09"))
    )
    checks = all_checks if ext_active else [c for c in all_checks if c.id not in ("HAR-07", "HAR-08", "HAR-09")]

    names = [
        *(["wiring_diagram"] if len(s1_pages) == 1 else [
            "wiring_diagram" if i == 0 else f"wiring_diagram_cont{i}" for i in range(len(s1_pages))
        ]),
        "formboard",
        *(["wire_list_bom"] if len(s3_pages) == 1 else [
            "wire_list_bom" if i == 0 else f"wire_list_bom_cont{i}" for i in range(len(s3_pages))
        ]),
    ]
    summary = {
        "doc_type": "wire_harness",
        "standard": spec.standard,
        "part_number": spec.part_number,
        "revision": spec.revision,
        "sheet_count": len(sheets),
        "sheets": [
            {"index": i + 1, "name": nm, "size": sh.size_name, "texts": sorted({t.s for t in sh.texts()})}
            for i, (nm, sh) in enumerate(zip(names, sheets))
        ],
        "formboard_scale": choice.scale_text,
        "formboard_width_share": round(choice.width_share, 4),
        "meets_width_rule": choice.meets_width_rule,
        "wire_count": len(spec.wires),
        "total_wire_length_m": total_wire_length_m(spec),
        "estimated_mass_kg": estimate_mass_kg(spec),
        "bom": [b.model_dump() for b in bom],
        "checks": [c.model_dump() for c in checks],
    }
    return HarnessDrawingOut(
        spec=spec, sheets=sheets, sheet_names=names, bom=bom, checks=checks,
        formboard_choice=choice, summary=summary,
    )


def write_harness_drawings(
    spec: HarnessSpec,
    out_dir: str | Path,
    shop: ShopConfig | None = None,
    *,
    date: str = "2026-01-01",
    watermark: str | None = None,
    parent_mass_budget_kg: float | None = None,
    include_all_checks: bool = False,
) -> tuple[HarnessDrawingOut, dict[str, list[Path] | Path]]:
    """Write per-sheet SVG and DXF files plus one combined multi-page PDF."""
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    res = harness_sheets(
        spec,
        shop=shop,
        date=date,
        parent_mass_budget_kg=parent_mass_budget_kg,
        include_all_checks=include_all_checks,
    )
    safe_pn = _safe_harness_slug(spec.part_number, "harness")
    safe_rev = _safe_harness_slug(spec.revision, "0")
    meta = None
    if shop and shop.title_block:
        t = shop.title_block
        meta = {"creator": t.pdf_creator, "producer": t.pdf_producer, "author": t.pdf_author}
    svgs: list[Path] = []
    dxfs: list[Path] = []
    for i, (sh, nm) in enumerate(zip(res.sheets, res.sheet_names), start=1):
        stem = f"{safe_pn}_{safe_rev}_sheet{i}_{nm}"
        p_svg = (out / f"{stem}.svg").resolve()
        p_dxf = (out / f"{stem}.dxf").resolve()
        if not p_svg.is_relative_to(out) or not p_dxf.is_relative_to(out):
            raise ValueError(f"refusing to write outside output directory {out}: {stem}")
        write_svg(sh, str(p_svg), watermark=watermark)
        write_dxf(sh, str(p_dxf))
        svgs.append(p_svg)
        dxfs.append(p_dxf)
    p_pdf = (out / f"{safe_pn}_{safe_rev}_harness.pdf").resolve()
    if not p_pdf.is_relative_to(out):
        raise ValueError(f"refusing to write PDF outside output directory {out}: {p_pdf}")
    write_pdf_pages(res.sheets, str(p_pdf), title=f"{spec.part_number} rev {spec.revision} wire harness",
                    metadata=meta, watermark=watermark)
    return res, {"svg": svgs, "dxf": dxfs, "pdf": p_pdf}
