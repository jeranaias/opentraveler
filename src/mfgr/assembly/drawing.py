"""Assembly drawings: one sheet per built assembly, deepest first ending with the product.

Each sheet has an installed or exploded pictorial of the assembly's own lines (a
sub-assembly is drawn whole and ballooned once), balloons keyed to the find numbers, a parts
list table above the title block, notes (adhesives and cure, torques, callouts) and the
shop's title block. Not to scale: dimensions live on the part drawings.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

from typing import Literal

import numpy as np

from mfgr.drawing import titleblock as tb
from mfgr.drawing.export import write_dxf, write_pdf, write_pdf_pages, write_svg
from mfgr.drawing.fmt import general_block_lines, num
from mfgr.drawing.scale import choose_sheet_and_scale
from mfgr.drawing.sheet import BORDER, CENTER, DIMS, TEXT, VISIBLE, Circle, Line, Poly, Sheet, Text, text_width
from mfgr.model import ShopConfig

from . import render as R
from . import scene as scene_mod
from .mesh import Mesh
from .model import AssemblyDraft

SHEETS = {"A3": (420.0, 297.0), "A2": (594.0, 420.0)}
ROW_H = 6.0
HEAD_H = 7.0
LIST_W = tb.TB_W
FACE = (0.97, 0.97, 0.97)
INK = (0.07, 0.07, 0.07)
MIN_BALLOON_SEP_MM = 10.0
MIN_ASM_FONT_MM = 2.5
_LOG = logging.getLogger(__name__)


@dataclass
class SheetOut:
    assembly: str
    sheet: Sheet
    lines: list[dict]


def _list_cols() -> list[tuple[str, float, str]]:
    return [("FIND", 14.0, "middle"), ("PART NUMBER", 46.0, "start"), ("DESCRIPTION", 92.0, "start"),
            ("QTY", 16.0, "middle"), ("UNIT", 12.0, "middle")]


def _fit_text(s: str, size: float, maxw: float, min_size: float = MIN_ASM_FONT_MM) -> tuple[str, float]:
    """Fit single-line text down to `min_size` without ever clipping or emitting ellipsis ('…')."""
    floor = max(min_size, 1.8)
    sz = max(size, floor)
    while sz - 0.1 >= floor - 1e-9 and text_width(s, sz) > maxw:
        sz = round(sz - 0.1, 2)
    return s, max(sz, floor)


def _resolve_revision(d: AssemblyDraft, asm: str) -> str:
    """Return the assembly's actual revision (never silently hardcoded 'A' when draft carries B.1 etc.)."""
    it = d.mbom.items.get(asm)
    it_rev = (it.revision or "").strip() if it is not None else ""
    d_rev = (d.revision or "").strip()
    if it_rev and it_rev != "A":
        return it_rev
    if d_rev and d_rev != "A":
        return d_rev
    return it_rev or d_rev or "A"


def _assembly_general_notes(shop: ShopConfig | None) -> tuple[list[str], str | None]:
    """Build Note 1 (units + standard) and Note 2 (general tolerances) matching shop.drafting
    and the title block tolerance strip."""
    if shop is None or getattr(shop, "drafting", None) is None:
        return [
            "DIMENSIONS ARE IN MILLIMETERS. INTERPRET PER ASME Y14.5-2018.",
            " ".join(ln.strip() for ln in general_block_lines()),
        ], None
    dr = shop.drafting
    u = (getattr(dr, "units", None) or "mm").strip().lower()
    u_word = "INCHES" if u in ("in", "inch", "inches") else "MILLIMETERS"
    u_short = "IN" if u in ("in", "inch", "inches") else "MM"
    std = (getattr(dr, "standard", None) or "ASME Y14.5-2018").strip().upper()
    note1 = f"DIMENSIONS ARE IN {u_word}. INTERPRET PER {std}."
    lin_steps = getattr(dr, "linear", None) or []
    parts: list[str] = []
    lo = 0.0
    for st in lin_steps:
        up = getattr(st, "up_to_mm", None)
        tol = float(getattr(st, "plus_minus", 0.0))
        tol_s = f"{tol:.2f}" if tol >= 0.01 and abs(round(tol, 2) - tol) <= 1e-9 else num(tol)
        if up is None:
            parts.append(f">{num(lo)} ±{tol_s} {u}")
        else:
            parts.append(f"{num(lo)}-{num(float(up))} ±{tol_s} {u}")
            lo = float(up)
    ang_steps = getattr(dr, "angles", None) or []
    if ang_steps:
        a0 = float(getattr(ang_steps[0], "plus_minus", 0.5))
        ang_s = f"±{num(a0)}°"
    else:
        ang_s = "±0.5°"
    if parts:
        note2 = f"UNLESS OTHERWISE SPECIFIED, GENERAL TOLERANCES PER {std}: LINEAR {', '.join(parts)}, ANGLES {ang_s}."
    else:
        note2 = " ".join(ln.strip() for ln in general_block_lines())
    tb_tol = (f"UNLESS OTHERWISE SPECIFIED: DIMENSIONS IN {u_short}, "
              f"GENERAL TOLERANCES {std if 'ISO 2768' in std else 'SEE NOTE 2'}")
    return [note1, note2], tb_tol


def match_body_for_pn(pn: str, meshes: dict[str, Mesh]) -> Mesh | None:
    """Strict canonical PN-to-body lookup: match ONLY by exact canonical part ID/number
    equality — NEVER via substring or partial-token matching."""
    key = (pn or "").strip()
    if not key:
        return None
    if key in meshes:
        return meshes[key]
    return None


def prioritized_notes_for(d: AssemblyDraft, asm: str) -> list[str]:
    """Assembly notes with consumables prioritized first (compatible with drawfix), including
    direct consumable BOM children so none are ever silently dropped."""
    from .rollup import op_owner

    owner = op_owner(d)
    callouts: list[str] = []
    consumables: list[str] = []
    seen_cons_ids: set[str] = set()
    for op in d.ordered_ops():
        if owner.get(op.seq) != asm:
            continue
        for c in op.callouts:
            s = f"Op {op.seq}: {c}"
            if s not in callouts:
                callouts.append(s)
        for cons in op.consumes:
            ln = d.mbom.line(cons.line)
            it = d.mbom.items.get(ln.child) if ln else None
            if it is not None and it.kind == "consumable":
                seen_cons_ids.add(it.part_number)
                s = (f"CONSUMABLE {it.part_number} (Op {op.seq}): {it.description or it.part_number}, "
                     f"{cons.qty:g} {ln.unit}" + (f", cure {it.cure_min:g} min" if it.cure_min else ""))
                if s not in consumables:
                    consumables.append(s)
    for ln in d.mbom.children(asm):
        it = d.mbom.items.get(ln.child)
        if it is not None and it.kind == "consumable" and it.part_number not in seen_cons_ids:
            seen_cons_ids.add(it.part_number)
            s = (f"CONSUMABLE {it.part_number} (Find {ln.find}): {it.description or it.part_number}, "
                 f"{ln.qty:g} {ln.unit}" + (f", cure {it.cure_min:g} min" if it.cure_min else ""))
            consumables.append(s)
    out = consumables + callouts
    if not out:
        out.append("Fit per the work instructions.")
    return out


def notes_for(d: AssemblyDraft, asm: str, *, prioritize_consumables: bool = False) -> list[str]:
    if prioritize_consumables:
        return prioritized_notes_for(d, asm)
    from .rollup import op_owner

    owner = op_owner(d)
    out: list[str] = []
    for op in d.ordered_ops():
        if owner.get(op.seq) != asm:
            continue
        for c in op.callouts:
            s = f"Op {op.seq}: {c}"
            if s not in out:
                out.append(s)
        for cons in op.consumes:
            ln = d.mbom.line(cons.line)
            it = d.mbom.items.get(ln.child) if ln else None
            if it is not None and it.kind == "consumable":
                s = f"Op {op.seq}: {it.description or it.part_number}, {cons.qty:g} {ln.unit}" + (
                    f", cure {it.cure_min:g} min" if it.cure_min else "")
                if s not in out:
                    out.append(s)
    if not out:
        out.append("Fit per the work instructions.")
    return out


def _bodies(d: AssemblyDraft, asm: str, meshes: dict[str, Mesh], exploded: bool) -> tuple[list[R.Body], dict]:
    """Bodies for the instances under ``asm`` in the assembly's own frame, and the instance ->
    own line id map (the line of ``asm`` each instance belongs to). Uses strict exact PN equality."""
    insts = scene_mod.instances(d.mbom)
    appr: dict[str, list[float]] = {}
    for op in d.ordered_ops():
        for lid, v in op.approach.items():
            appr.setdefault(lid, v)
    out, own = [], {}
    own_ids = {ln.id for ln in d.mbom.children(asm)}
    for inst in insts:
        parts = inst.id.split("/")
        if asm != d.mbom.root:
            if asm not in inst.path:
                continue
            k = inst.path.index(asm)
            if len(parts) != len(inst.path) or k >= len(parts):
                _LOG.warning(
                    "Skipping instance %r: path length %d does not match id segments %d",
                    inst.id, len(inst.path), len(parts),
                )
                continue
            mine = parts[k]
        else:
            if not parts or not parts[0]:
                _LOG.warning("Skipping malformed root instance %r", inst.id)
                continue
            mine = parts[0]
        if mine not in own_ids:
            continue
        m = match_body_for_pn(inst.item, meshes)
        if m is None:
            continue
        M = np.asarray(inst.matrix, dtype=float).reshape(4, 4)
        if exploded:
            off = np.asarray(appr.get(mine) or [0, 0, 0], dtype=float) * 0.8  # the line of this sheet moves whole
            M = M.copy()
            M[:3, 3] += off
        out.append(R.Body(m.transformed(M.reshape(-1).tolist()),
                          R.Style(rgb=FACE, edge=INK, edge_w=0.25, shade=True), key=mine))
        own[inst.id] = mine
    return out, own


def _max_list_rows(sh: Sheet, title: tuple[float, float, float, float]) -> int:
    """Maximum Parts List rows that fit vertically above ``title`` without clipping the top border."""
    _, _, _, fy1 = tb.frame_rect(sh)
    avail = (fy1 - 10.0) - title[3] - HEAD_H
    return max(1, int(avail // ROW_H))


def _draw_parts_list_column(sh: Sheet, lx0: float, ly0: float, rows: list[dict], heading: str = "PARTS LIST",
                            row_h: float = ROW_H) -> float:
    cols = _list_cols()
    y = ly0
    font_sz = MIN_ASM_FONT_MM
    for r in rows:
        x = lx0
        vals = [str(r["find"]), r["part_number"], r["description"], f"{r['qty']:g}", r["unit"]]
        for (name, w, anchor), v in zip(cols, vals):
            maxw = w - 2.4
            wrapped = tb.wrap_title_lines(v, font_sz, maxw) if text_width(v, font_sz) > maxw else [v]
            if len(wrapped) <= 1:
                tx = x + w / 2 if anchor == "middle" else x + 1.2
                sh.add(Text(tx, y + row_h / 2, wrapped[0] if wrapped else "", font_sz,
                            anchor=anchor, owner="partslist", kind="label"))
            else:
                if len(wrapped) <= 2:
                    lines = wrapped
                else:
                    re_tail = tb.wrap_title_lines(" ".join(wrapped[1:]), font_sz, maxw)
                    lines = [wrapped[0], re_tail[0]] if len(re_tail) == 1 else (
                        wrapped[:3] if row_h >= 6.5 else wrapped[:2]
                    )
                    if len(wrapped) > len(lines):
                        _LOG.warning("Parts list cell %s wrapped %d lines; capped at %d", name, len(wrapped), len(lines))
                pitch = min(2.7, max(2.2, (row_h - 0.8) / max(len(lines), 1)))
                ymid = y + row_h / 2.0
                span = pitch * (len(lines) - 1)
                tx = x + w / 2 if anchor == "middle" else x + 1.2
                for li, ln_s in enumerate(lines):
                    yc = ymid + span / 2.0 - li * pitch
                    sh.add(Text(tx, yc, ln_s, font_sz, anchor=anchor, owner="partslist", kind="label"))
            x += w
        sh.add(Line(lx0, y + row_h, lx0 + LIST_W, y + row_h, layer=BORDER, style="thin", owner="partslist"))
        y += row_h
    head_y = y
    x = lx0
    for name, w, anchor in cols:
        sh.add(Text(x + w / 2, head_y + HEAD_H / 2, name, MIN_ASM_FONT_MM, bold=True, owner="partslist", kind="label"))
        x += w
    top = head_y + HEAD_H
    sh.add(Poly([(lx0, ly0), (lx0 + LIST_W, ly0), (lx0 + LIST_W, top), (lx0, top)], layer=BORDER, style="medium",
                closed=True, owner="partslist"))
    sh.add(Line(lx0, head_y, lx0 + LIST_W, head_y, layer=BORDER, style="medium", owner="partslist"))
    x = lx0
    for _, w, _ in cols[:-1]:
        x += w
        sh.add(Line(x, ly0, x, top, layer=BORDER, style="thin", owner="partslist"))
    sh.add(Text(lx0 + LIST_W / 2, top + 3.5, heading, 2.8, bold=True, owner="partslist", kind="label"))
    return top


def _wrap_numbered_notes(numbered: list[tuple[int, str]], max_w: float, font_sz: float = 2.6) -> list[str]:
    """Expand numbered (idx, text) notes into clean word-wrapped lines (zero ellipsis truncation)."""
    lines: list[str] = []
    for idx, text in numbered:
        prefix = f"{idx}. "
        pw = text_width(prefix, font_sz)
        wrapped = tb.wrap_title_lines(text, font_sz, max(max_w - pw, 30.0))
        if not wrapped:
            lines.append(prefix.rstrip())
            continue
        for k, sub in enumerate(wrapped):
            lines.append((prefix + sub) if k == 0 else ("   " + sub))
    return lines


def _draw_wrapped_notes_block(sh: Sheet, x0: float, y_bot: float, lines: list[str],
                              heading: str = "NOTES", font_sz: float = 2.6, pitch: float = 4.6) -> float:
    """Render wrapped note lines bottom-up from y_bot and return y coordinate of the top of the block."""
    for k, s in enumerate(reversed(lines)):
        sh.add(Text(x0, y_bot + k * pitch, s, font_sz, anchor="start", owner="notes", kind="note"))
    top = y_bot + len(lines) * pitch
    sh.add(Text(x0, top + 1.5, heading, 3.0, anchor="start", bold=True, owner="notes", kind="note"))
    return top


def _build_rows(bom, asm: str, mark_consumables: bool = False) -> list[dict]:
    rows = []
    for ln in bom.children(asm):
        it = bom.items[ln.child]
        desc = it.description or it.part_number
        if mark_consumables and it.kind == "consumable" and "NOT SHOWN" not in desc.upper():
            desc = f"{desc} (NOT SHOWN)"
        rows.append({"find": ln.find, "part_number": ln.child, "description": desc,
                     "qty": ln.qty, "unit": ln.unit, "line": ln.id})
    return rows


def assembly_sheets(d: AssemblyDraft, asm: str, meshes: dict[str, Mesh], shop: ShopConfig | None = None,
                    exploded: bool = True, date: str = "",
                    projection: Literal["iso", "ortho"] = "iso") -> list[SheetOut]:
    """One or more sheets for ``asm``: automatically splits long Parts Lists AND overflowing
    assembly notes onto continuation sheet(s) (zero silent truncation, zero border clipping),
    emits general tolerances in Note 1 & Note 2 matching `shop.drafting`, stamps real rev,
    marks non-geometric consumables 'NOT SHOWN', enforces >= 10 mm balloon separation, and
    omits the 3rd-angle projection symbol on isometric-only sheets."""
    bom = d.mbom
    rows = _build_rows(bom, asm, mark_consumables=True)
    gen_notes, _ = _assembly_general_notes(shop)
    asm_notes = prioritized_notes_for(d, asm)
    all_notes = [(i, n) for i, n in enumerate(gen_notes + asm_notes, start=1)]

    size = "A3" if len(rows) <= 30 and len(all_notes) <= 14 else "A2"
    W, H = SHEETS[size]
    probe = Sheet(width=W, height=H, size_name=size)
    extra = []
    tbo = shop.title_block if shop else None
    if tbo is not None:
        if tbo.owner:
            extra.append(("OWNER", tbo.owner))
        if tbo.show_project and d.project:
            extra.append(("PROJECT", d.project))
    token = tb.TITLE_EXTRA.set(extra)
    try:
        tbr = tb.title_rect(probe)
        cap = _max_list_rows(probe, tbr)
        fx0, fy0, _, fy1 = tb.frame_rect(probe)
    finally:
        tb.TITLE_EXTRA.reset(token)
    notes_max_w = max(80.0, tbr[0] - fx0 - 16.0)
    # Sheet 1 keeps up to ~35% of frame height for notes so the main assembly view stays spacious
    max_s1_note_lines = max(8, int(((fy1 - fy0) * 0.34 - 12.0) // 4.6))
    s1_notes: list[tuple[int, str]] = []
    overflow_notes: list[tuple[int, str]] = []
    used_lines = 0
    for item in all_notes:
        wlines = _wrap_numbered_notes([item], notes_max_w, 2.6)
        if not overflow_notes and (used_lines + len(wlines) <= max_s1_note_lines or not s1_notes):
            s1_notes.append(item)
            used_lines += len(wlines)
        else:
            overflow_notes.append(item)

    rem_rows = rows[cap:]
    cont_cap = cap * 2

    # Continuation sheet note capacity (left column of continuation sheet when free, else dedicated sheet)
    cont_note_max_lines = max(12, int(((fy1 - fy0) - 26.0) // 4.6))
    note_chunks: list[list[str]] = []
    if overflow_notes:
        cur_chunk: list[str] = []
        for item in overflow_notes:
            wlines = _wrap_numbered_notes([item], notes_max_w, 2.6)
            if cur_chunk and len(cur_chunk) + len(wlines) > cont_note_max_lines:
                note_chunks.append(cur_chunk)
                cur_chunk = []
            cur_chunk.extend(wlines)
        if cur_chunk:
            note_chunks.append(cur_chunk)

    # Determine how many continuation sheets are needed to carry BOTH remaining Parts List rows AND overflow notes
    # A continuation sheet with <= cap Parts List rows has its entire left half free for overflow notes!
    cont_specs: list[tuple[list[dict], list[str]]] = []
    r_idx = 0
    n_idx = 0
    while r_idx < len(rem_rows) or n_idx < len(note_chunks):
        if n_idx < len(note_chunks):
            # Reserve left side for notes -> right side carries up to `cap` Parts List rows
            r_chunk = rem_rows[r_idx:r_idx + cap]
            r_idx += len(r_chunk)
            n_chunk = note_chunks[n_idx]
            n_idx += 1
            cont_specs.append((r_chunk, n_chunk))
        else:
            r_chunk = rem_rows[r_idx:r_idx + cont_cap]
            r_idx += len(r_chunk)
            cont_specs.append((r_chunk, []))

    total = 1 + len(cont_specs)
    first = assembly_sheet(
        d, asm, meshes, shop, exploded, f"1/{total}", date, max_rows=cap,
        projection=projection, include_general_notes=True, prioritize_consumables=True,
        mark_consumables=True, strict_balloons=True, notes_override=s1_notes, size_override=size,
    )
    out = [first]
    it = bom.items[asm]
    rev = _resolve_revision(d, asm)
    _, tb_tol = _assembly_general_notes(shop)
    for ci, (r_chunk, n_chunk) in enumerate(cont_specs):
        sh = Sheet(width=W, height=H, size_name=size)
        token = tb.TITLE_EXTRA.set(extra)
        try:
            tb.draw_border(sh)
            suffix = "(PARTS LIST & NOTES CONT.)" if (r_chunk and n_chunk) else (
                "(PARTS LIST CONT.)" if r_chunk else "(NOTES CONT.)"
            )
            title = tb.draw_title_block(
                sh, part_number=asm, revision=rev,
                description=f"{it.description or asm} {suffix}",
                material="SEE PARTS LIST", finish="SEE NOTES", scale="NTS",
                sheet_no=f"{ci + 2}/{total}", date=date, size=size,
                show_projection=False, tol_note=tb_tol,
            )
        finally:
            tb.TITLE_EXTRA.reset(token)
        fx0_c, fy0_c, _, fy1_c = tb.frame_rect(sh)
        right_chunk = r_chunk[:cap]
        left_chunk = r_chunk[cap:]
        if right_chunk:
            _draw_parts_list_column(sh, title[0], title[3], right_chunk, heading="PARTS LIST (CONT.)")
        if left_chunk:
            _draw_parts_list_column(sh, fx0_c + 6.0, fy0_c + 6.0, left_chunk, heading="PARTS LIST (CONT.)")
        if n_chunk:
            # Place continued notes top-down on the left side of the continuation sheet
            y_start = fy1_c - 14.0
            sh.add(Text(fx0_c + 6.0, y_start + 3.0, "NOTES (CONT.)", 3.0, anchor="start", bold=True,
                        owner="notes", kind="note"))
            for k, ln_txt in enumerate(n_chunk):
                sh.add(Text(fx0_c + 6.0, y_start - 3.0 - k * 4.6, ln_txt, 2.6, anchor="start",
                            owner="notes", kind="note"))
        out.append(SheetOut(assembly=asm, sheet=sh, lines=r_chunk))
    return out


def _draw_ortho_assembly_views(sh: Sheet, bodies: list[R.Body], box: tuple[float, float, float, float]) -> tuple[str, dict[str, list[tuple[float, float]]], tuple[float, float, float, float]]:
    """Render true scaled third-angle orthographic views (Front, Top, Right) with STA / WL / BL
    datum axes inside `box`. Returns (scale_text, anchors_by_key, overall_extent_rect)."""
    from .ga import project_ortho_view

    vx0, vy0, vx1, vy1 = box
    projs = {vn: project_ortho_view(bodies, vn) for vn in ("front", "top", "right")}
    v_sizes = {vn: projs[vn].size for vn in ("front", "top", "right")}
    avail_w = max(vx1 - vx0 - 20.0, 40.0)
    avail_h = max(vy1 - vy0 - 20.0, 40.0)
    choice = choose_sheet_and_scale(
        v_sizes, layout="three_view", requested_sheet=sh.size_name,
        candidate_sheets=(sh.size_name,),
        reserve_right=max(0.0, sh.width - 20.0 - avail_w),
        reserve_bottom=max(0.0, sh.height - 20.0 - avail_h),
        title_block_w=0.0, title_block_h=0.0, band_x=16.0, band_y=16.0, view_gap=18.0,
    )
    s = choice.scale
    vgap = 18.0
    pf, pt, pr = projs["front"], projs["top"], projs["right"]
    wf, hf = pf.size[0] * s, pf.size[1] * s
    ht = pt.size[1] * s
    wr = pr.size[0] * s
    total_w = wf + vgap + wr
    total_h = hf + vgap + ht
    # Clamp scale down to next standard ISO scale if needed to fit `box` strictly
    if total_w > avail_w or total_h > avail_h:
        from mfgr.drawing.scale import STANDARD_SCALES, scale_label
        for cand in sorted(STANDARD_SCALES, reverse=True):
            if (pf.size[0] + pr.size[0]) * cand + vgap <= avail_w and (pf.size[1] + pt.size[1]) * cand + vgap <= avail_h:
                s = cand
                choice.scale = s
                choice.scale_text = scale_label(s)
                wf, hf = pf.size[0] * s, pf.size[1] * s
                ht = pt.size[1] * s
                wr = pr.size[0] * s
                total_w = wf + vgap + wr
                total_h = hf + vgap + ht
                break
    ox = vx0 + max(10.0, (vx1 - vx0 - total_w) / 2.0)
    oy = vy0 + max(10.0, (vy1 - vy0 - total_h) / 2.0)
    origins = {
        "front": (ox, oy),
        "top": (ox, oy + hf + vgap),
        "right": (ox + wf + vgap, oy),
    }

    def to_s(vn: str, u: float, v: float) -> tuple[float, float]:
        p = projs[vn]
        ox_, oy_ = origins[vn]
        return (ox_ + (u - p.bbox[0]) * s, oy_ + (v - p.bbox[1]) * s)

    for vn in ("front", "top", "right"):
        p = projs[vn]
        for a, b in p.edges:
            pa, pb = to_s(vn, a[0], a[1]), to_s(vn, b[0], b[1])
            sh.add(Line(pa[0], pa[1], pb[0], pb[1], layer=VISIBLE, style="visible", owner=f"view:{vn}"))

    # Station (STA 0), Waterline (WL 0), and Buttline (BL 0) datum axes
    all_v = np.vstack([b.mesh.v for b in bodies])
    lo3, hi3 = all_v.min(axis=0), all_v.max(axis=0)
    sta0 = float(lo3[0])
    wl0 = float(lo3[2])
    bl0 = float((lo3[1] + hi3[1]) / 2.0)
    # STA 0 vertical line on front & top
    for vn in ("front", "top"):
        sx, _ = to_s(vn, sta0, 0.0)
        ox_, oy_ = origins[vn]
        vh = projs[vn].size[1] * s
        sh.add(Line(sx, oy_ - 3.0, sx, oy_ + vh + 3.0, layer=CENTER, style="center", owner="datum:STA0"))
        if vn == "top":
            sh.add(Text(sx, oy_ + vh + 5.5, "STA 0", 2.5, bold=True, anchor="middle", owner="datum:STA0", kind="label"))
    # WL 0 horizontal line on front & right
    for vn in ("front", "right"):
        _, sy = to_s(vn, 0.0, wl0)
        ox_, oy_ = origins[vn]
        vw = projs[vn].size[0] * s
        sh.add(Line(ox_ - 3.0, sy, ox_ + vw + 3.0, sy, layer=CENTER, style="center", owner="datum:WL0"))
        if vn == "right":
            sh.add(Text(ox_ + vw + 4.0, sy, "WL 0", 2.5, bold=True, anchor="start", owner="datum:WL0", kind="label"))
    # BL 0 centerline on top (horizontal) and right (vertical)
    _, sy_bl = to_s("top", 0.0, bl0)
    sh.add(Line(origins["top"][0] - 3.0, sy_bl, origins["top"][0] + wf + 3.0, sy_bl,
                layer=CENTER, style="center", owner="datum:BL0"))
    sh.add(Text(origins["top"][0] + wf + 4.0, sy_bl, "BL 0", 2.5, bold=True, anchor="start",
                owner="datum:BL0", kind="label"))
    sx_bl, _ = to_s("right", bl0, 0.0)
    sh.add(Line(sx_bl, origins["right"][1] - 3.0, sx_bl, origins["right"][1] + hf + 3.0,
                layer=CENTER, style="center", owner="datum:BL0"))

    # Anchors on Front view for each body
    anchors: dict[str, list[tuple[float, float]]] = {}
    for b in bodies:
        lo, hi = b.mesh.bounds
        mid = (lo + hi) / 2.0
        u, v_c = pf.project_pt(mid)
        anchors.setdefault(b.key, []).append(to_s("front", u, v_c))
    ext = (ox, oy, ox + wf, oy + hf)
    return choice.scale_text, anchors, ext


def assembly_sheet(d: AssemblyDraft, asm: str, meshes: dict[str, Mesh], shop: ShopConfig | None = None,
                   exploded: bool = True, sheet_no: str = "1/1", date: str = "",
                   max_rows: int | None = None, *,
                   projection: Literal["iso", "ortho"] = "iso",
                   include_general_notes: bool = False,
                   prioritize_consumables: bool = False,
                   mark_consumables: bool = False,
                   strict_balloons: bool = False,
                   notes_override: list[tuple[int, str]] | None = None,
                   size_override: str | None = None) -> SheetOut:
    bom = d.mbom
    lines = bom.children(asm)
    all_rows = _build_rows(bom, asm, mark_consumables=mark_consumables)
    rows = all_rows[:max_rows] if max_rows is not None else all_rows
    size = size_override or ("A3" if len(all_rows) <= 30 else "A2")
    W, H = SHEETS[size]
    sh = Sheet(width=W, height=H, size_name=size)
    extra = []
    tbo = shop.title_block if shop else None
    if tbo is not None:
        if tbo.owner:
            extra.append(("OWNER", tbo.owner))
        if tbo.show_project and d.project:
            extra.append(("PROJECT", d.project))
    it = bom.items[asm]
    rev = _resolve_revision(d, asm)
    gen_notes, tb_tol = _assembly_general_notes(shop) if include_general_notes else ([], None)
    # NEVER emit a 3rd-angle orthographic projection symbol on isometric-only sheets
    is_ortho = projection == "ortho"

    # Compute notes & view box first so ortho views can determine scale before title block is stamped
    fx0, fy0, fx1, fy1 = tb.frame_rect(sh)
    token = tb.TITLE_EXTRA.set(extra)
    try:
        tbr_probe = tb.title_rect(sh)
    finally:
        tb.TITLE_EXTRA.reset(token)

    notes_max_w = max(80.0, tbr_probe[0] - fx0 - 16.0)
    if notes_override is not None:
        numbered = list(notes_override)
    else:
        eff_prio = prioritize_consumables or (max_rows is None and len(all_rows) > 30)
        raw_notes = (gen_notes + notes_for(d, asm, prioritize_consumables=eff_prio))
        numbered = [(i, n) for i, n in enumerate(raw_notes, start=1)]
    # Eliminate silent notes[:10] truncation cap: wrap cleanly with >= 2.5 mm font, zero '…'
    if len(numbered) <= 10 and not include_general_notes and not prioritize_consumables:
        note_lines = [f"{i}. {n}" for i, n in numbered]
        # Only wrap if a line genuinely exceeds available width (preserves single-line golden strings)
        wrapped_lines: list[str] = []
        for s_ln in note_lines:
            if text_width(s_ln, 2.6) <= notes_max_w:
                wrapped_lines.append(s_ln)
            else:
                wrapped_lines.extend(tb.wrap_title_lines(s_ln, 2.6, notes_max_w))
        note_lines = wrapped_lines
    else:
        note_lines = _wrap_numbered_notes(numbered, notes_max_w, 2.6)

    ny = fy0 + 6.0
    max_notes_top = fy1 - 8.0 - 20.0
    max_note_lines = max(1, int((max_notes_top - ny) // 4.6))
    if len(note_lines) > max_note_lines:
        _LOG.warning("Truncating %d note lines to %d lines to preserve view region", len(note_lines), max_note_lines)
        if max_note_lines >= 2:
            note_lines = note_lines[:max_note_lines - 1] + ["ADDITIONAL NOTES CONTINUED ON NEXT SHEET"]
        else:
            note_lines = note_lines[:1]
    notes_top = ny + len(note_lines) * 4.6
    vx0, vy0, vy1 = fx0 + 8.0, notes_top + 10.0, fy1 - 8.0

    lx0_probe, ly0_probe = tbr_probe[0], tbr_probe[3]
    avail_pl_h = (fy1 - 10.0) - ly0_probe - HEAD_H
    multi_col = bool(max_rows is None and rows and len(rows) * ROW_H > avail_pl_h)
    if multi_col:
        pl_row_h = max(5.2, avail_pl_h / len(rows))
        max_per_col = max(1, int(avail_pl_h // pl_row_h))
        all_chunks = [rows[i:i + max_per_col] for i in range(0, len(rows), max_per_col)]
        min_pl_x = max(fx0 + 8.0, vx0 + 48.0)
        cols_fit = max(1, 1 + int(max(0.0, lx0_probe - min_pl_x) // (LIST_W + 4.0)))
        if len(all_chunks) > cols_fit:
            _LOG.warning("Parts list needs %d columns; clamping to %d columns inside border", len(all_chunks), cols_fit)
        col_chunks = all_chunks[:cols_fit]
        pl_left_x = lx0_probe - (len(col_chunks) - 1) * (LIST_W + 4.0)
    else:
        pl_row_h = ROW_H
        col_chunks = [rows] if rows else []
        pl_left_x = lx0_probe

    vx1 = min(tbr_probe[0] - 8.0, pl_left_x - 8.0)
    if not (vx0 < vx1 and vy0 < vy1):
        raise ValueError(f"Invalid assembly sheet view box: ({vx0}, {vy0}, {vx1}, {vy1})")
    bodies, own = _bodies(d, asm, meshes, exploded=(exploded and not is_ortho))

    scale_str = "NTS"
    if is_ortho and bodies:
        scale_str, ortho_anchors, ortho_ext = _draw_ortho_assembly_views(sh, bodies, (vx0, vy0, vx1, vy1))
    else:
        ortho_anchors, ortho_ext = {}, (vx0, vy0, vx1, vy1)

    token = tb.TITLE_EXTRA.set(extra)
    try:
        tb.draw_border(sh)
        title = tb.draw_title_block(
            sh, part_number=asm, revision=rev,
            description=it.description or asm, material="SEE PARTS LIST",
            finish="SEE NOTES", scale=scale_str, sheet_no=sheet_no, date=date, size=size,
            show_projection=is_ortho, tol_note=tb_tol,
        )
    finally:
        tb.TITLE_EXTRA.reset(token)

    # ---- parts list, rows rising from the title block (find 1 at the bottom)
    lx0, ly0 = title[0], title[3]
    if multi_col:
        for ci, chunk in enumerate(col_chunks):
            cx0 = lx0 - ci * (LIST_W + 4.0)
            base_y = ly0 if ci == 0 else fy0 + 4.0
            _draw_parts_list_column(sh, cx0, base_y, chunk,
                                    heading="PARTS LIST" if ci == 0 else "PARTS LIST (CONT.)", row_h=pl_row_h)
    else:
        _draw_parts_list_column(sh, lx0, ly0, rows, heading="PARTS LIST")
    # ---- notes, bottom left
    _draw_wrapped_notes_block(sh, fx0 + 6.0, ny, note_lines, heading="NOTES", font_sz=2.6, pitch=4.6)

    # ---- the view & balloons
    bal_r = 4.0
    if is_ortho and bodies:
        sh.add(Text((vx0 + vx1) / 2, vy0 - 4.0, f"ORTHOGRAPHIC VIEWS  SCALE {scale_str}", 3.2,
                    bold=True, owner="view", kind="label"))
        finds = {ln.id: ln.find for ln in lines}
        pts_by = sorted(((finds[k], v[0][0], v[0][1], k) for k, v in ortho_anchors.items() if k in finds),
                        key=lambda t: t[0])
        for (find, ax, ay, lid), (bx, by) in place_balloons(
            pts_by, ortho_ext, (vx0, vy0, vx1, vy1), bal_r, min_sep=MIN_BALLOON_SEP_MM, avoid_silhouette=True
        ):
            ddx, ddy = ax - bx, ay - by
            dist = math.hypot(ddx, ddy) or 1.0
            sx, sy = bx + ddx / dist * bal_r, by + ddy / dist * bal_r
            sh.add(Line(sx, sy, ax, ay, layer=DIMS, style="thin", owner="balloon"))
            sh.add(Circle(ax, ay, 0.6, layer=DIMS, style="medium", owner="balloon"))
            tag = {"balloon": find, "characteristic-id": f"line-{lid}"}
            sh.add(Circle(bx, by, bal_r, layer=DIMS, style="medium", owner="balloon", tag=tag))
            sh.add(Text(bx, by, str(find), 3.2, layer=TEXT, owner="balloon", kind="balloon", tag=tag))
    else:
        vis_anchor: dict[int, tuple[float, float]] = {}
        zbuf: dict = {}
        items = R.render(bodies, max_faces_per_body=1800, anchors=vis_anchor, zbuffer_out=zbuf)
        label = "EXPLODED VIEW" if exploded else "INSTALLED VIEW"
        sh.add(Text((vx0 + vx1) / 2, vy0 - 4.0, label, 3.2, bold=True, owner="view", kind="label"))
        if items:
            s, dx, dy = R.fit(items, (vx0, vy0, vx1, vy1), margin=18.0)
            for it2 in items:
                pts = [(x * s + dx, y * s + dy) for x, y in it2.pts]
                if it2.kind == "tri":
                    sh.add(Poly(pts, layer=VISIBLE, style="thin", fill_rgb=it2.rgb, stroke=False, owner="view"))
                else:
                    sh.add(Line(pts[0][0], pts[0][1], pts[1][0], pts[1][1], layer=VISIBLE, style="thin", owner="view"))
            finds = {ln.id: ln.find for ln in lines}
            ex0, ey0, ex1, ey1 = R.extent(items)
            ex0, ex1, ey0, ey1 = ex0 * s + dx, ex1 * s + dx, ey0 * s + dy, ey1 * s + dy
            body_samples = zbuf.get("body_samples") or {}
            by_lid: dict[str, list[int]] = {}
            all_by_lid: dict[str, list[int]] = {}
            for bi, b in enumerate(bodies):
                if b.key in finds:
                    all_by_lid.setdefault(b.key, []).append(bi)
                    if bi in body_samples:
                        by_lid.setdefault(b.key, []).append(bi)
            anchors: dict[str, list[tuple[float, float]]] = {}
            if by_lid and zbuf.get("idbuf") is not None and not strict_balloons:
                smart_targets: list[dict] = []
                for lid, bis in sorted(all_by_lid.items(), key=lambda kv: finds[kv[0]]):
                    vis_bis = by_lid.get(lid)
                    if vis_bis:
                        smart_targets.append({"find": finds[lid], "key": lid, "body_ids": vis_bis})
                    else:
                        bi0 = bis[0]
                        if bi0 in vis_anchor:
                            c = vis_anchor[bi0]
                        else:
                            lo, hi = bodies[bi0].mesh.bounds
                            c = tuple(R.project_pts(((lo + hi) / 2)[None, :])[0])
                        smart_targets.append({
                            "find": finds[lid],
                            "key": lid,
                            "body_ids": bis,
                            "explicit_anchors_view": [(float(c[0]), float(c[1]))],
                            "is_hidden": True,
                        })
                placed_bal, _ = place_balloons_smart(
                    smart_targets, zbuf, s, dx, dy, (ex0, ey0, ex1, ey1), (vx0, vy0, vx1, vy1), bal_r,
                    view_name=asm,
                )
                for find, lid, (ax, ay), (bx, by) in placed_bal:
                    anchors.setdefault(lid, []).append((ax, ay))
                    ddx, ddy = ax - bx, ay - by
                    dist = math.hypot(ddx, ddy) or 1.0
                    sx, sy = bx + ddx / dist * bal_r, by + ddy / dist * bal_r
                    sh.add(Line(sx, sy, ax, ay, layer=DIMS, style="thin", owner="balloon"))
                    sh.add(Circle(ax, ay, 0.65, layer=DIMS, style="medium", owner="balloon", fill=True))
                    tag = {"balloon": find, "characteristic-id": f"line-{lid}"}
                    sh.add(Circle(bx, by, bal_r, layer=DIMS, style="medium", owner="balloon", tag=tag))
                    sh.add(Text(bx, by, str(find), 3.2, layer=TEXT, owner="balloon", kind="balloon", tag=tag))
            else:
                for bi, b in enumerate(bodies):
                    if b.key not in finds:
                        continue
                    if bi in vis_anchor:  # a visible point of the body; else its centre
                        c = vis_anchor[bi]
                    else:
                        lo, hi = b.mesh.bounds
                        c = tuple(R.project_pts(((lo + hi) / 2)[None, :])[0])
                    if b.key not in anchors or bi in vis_anchor:
                        anchors.setdefault(b.key, []).append((c[0] * s + dx, c[1] * s + dy))
                pts_by = sorted(
                    ((finds[k], v[0][0], v[0][1], k) for k, v in anchors.items() if k in finds),
                    key=lambda t: t[0],
                )
                placed_bals = place_balloons(
                    pts_by, (ex0, ey0, ex1, ey1), (vx0, vy0, vx1, vy1), bal_r,
                    min_sep=MIN_BALLOON_SEP_MM if strict_balloons else 0.0,
                    avoid_silhouette=strict_balloons,
                )
                for (find, ax, ay, lid), (bx, by) in placed_bals:
                    ddx, ddy = ax - bx, ay - by
                    dist = math.hypot(ddx, ddy) or 1.0
                    sx, sy = bx + ddx / dist * bal_r, by + ddy / dist * bal_r
                    sh.add(Line(sx, sy, ax, ay, layer=DIMS, style="thin", owner="balloon"))
                    sh.add(Circle(ax, ay, 0.6, layer=DIMS, style="medium", owner="balloon"))
                    tag = {"balloon": find, "characteristic-id": f"line-{lid}"}
                    sh.add(Circle(bx, by, bal_r, layer=DIMS, style="medium", owner="balloon", tag=tag))
                    sh.add(Text(bx, by, str(find), 3.2, layer=TEXT, owner="balloon", kind="balloon", tag=tag))
            missing = [
                r for r in rows
                if r["line"] not in anchors
                and ((it_m := bom.items.get(r["part_number"])) is None or it_m.kind != "consumable")
            ]
            if missing:
                sh.add(Text(vx0, vy1 - 2.0, "Not shown (no model): find " + ", ".join(str(r["find"]) for r in missing),
                            2.5, anchor="start", owner="view", kind="note"))
        else:
            sh.add(Text((vx0 + vx1) / 2, (vy0 + vy1) / 2, "No models to draw: see the parts list", 3.5,
                        owner="view", kind="note"))
    return SheetOut(assembly=asm, sheet=sh, lines=rows)


def place_balloons(anchors: list[tuple], ext: tuple, box: tuple, r: float, *,
                   min_sep: float = MIN_BALLOON_SEP_MM,
                   avoid_silhouette: bool = True) -> list[tuple[tuple, tuple[float, float]]]:
    """Balloons on an ellipse just outside the drawn extent, each at its anchor's own bearing
    from the centre, then spread apart so none overlap (leaders stay short and do not cross).
    When `min_sep > 0`, enforces >= `min_sep` mm (default 10 mm) Euclidean centre-to-centre
    separation and zero balloon-over-silhouette overlap."""
    if not anchors:
        return []
    cx, cy = (ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2
    max_rx = max(1e-3, (box[2] - box[0]) / 2 - r - 1)
    max_ry = max(1e-3, (box[3] - box[1]) / 2 - r - 1)
    rx = min(max((ext[2] - ext[0]) / 2 + 3 * r, min(4 * r, max_rx)), max_rx)
    ry = min(max((ext[3] - ext[1]) / 2 + 3 * r, min(4 * r, max_ry)), max_ry)
    lo_cx, hi_cx = box[0] + rx + r, box[2] - rx - r
    lo_cy, hi_cy = box[1] + ry + r, box[3] - ry - r
    cx = (box[0] + box[2]) / 2 if lo_cx > hi_cx else min(max(cx, lo_cx), hi_cx)
    cy = (box[1] + box[3]) / 2 if lo_cy > hi_cy else min(max(cy, lo_cy), hi_cy)
    ang = sorted(((math.atan2((a[2] - cy) / ry, (a[1] - cx) / rx), a) for a in anchors), key=lambda t: t[0])
    n = len(ang)
    per = math.pi * (rx + ry)  # ellipse perimeter (approximately)
    target_arc = max(2.6 * r, min_sep) if min_sep > 0 else 2.6 * r
    gap = min(2 * math.pi / n, 2.0 * target_arc / per * 2 * math.pi / 2)
    th = [t for t, _ in ang]
    for _ in range(250):  # relax: push neighbours apart to at least ``gap``
        moved = False
        for i in range(n):
            j = (i + 1) % n
            d = th[j] - th[i] if j else th[0] + 2 * math.pi - th[i]
            if n > 1 and d < gap - 1e-9:
                push = (gap - d) / 2
                th[i] -= push
                th[j] += push
                moved = True
        if not moved:
            break
    pts = [[cx + rx * math.cos(t), cy + ry * math.sin(t)] for t in th]
    if min_sep > 0 or avoid_silhouette:
        # Push any balloon overlapping the silhouette box radially outward, then enforce strict
        # Euclidean pair separation >= min_sep mm while staying inside `box`.
        sil_x0, sil_y0, sil_x1, sil_y1 = ext[0] - r - 1.0, ext[1] - r - 1.0, ext[2] + r + 1.0, ext[3] + r + 1.0
        lo_x, hi_x = box[0] + r + 1.0, box[2] - r - 1.0
        lo_y, hi_y = box[1] + r + 1.0, box[3] - r - 1.0
        for _ in range(120):
            changed = False
            if avoid_silhouette:
                for p in pts:
                    if sil_x0 < p[0] < sil_x1 and sil_y0 < p[1] < sil_y1:
                        # Push to nearest outside edge of silhouette keep-out
                        d_left, d_right = p[0] - sil_x0, sil_x1 - p[0]
                        d_bot, d_top = p[1] - sil_y0, sil_y1 - p[1]
                        m_d = min(d_left, d_right, d_bot, d_top)
                        if m_d == d_left and sil_x0 >= lo_x:
                            if p[0] != sil_x0:
                                p[0] = sil_x0
                                changed = True
                        elif m_d == d_right and sil_x1 <= hi_x:
                            if p[0] != sil_x1:
                                p[0] = sil_x1
                                changed = True
                        elif m_d == d_bot and sil_y0 >= lo_y:
                            if p[1] != sil_y0:
                                p[1] = sil_y0
                                changed = True
                        elif sil_y1 <= hi_y:
                            if p[1] != sil_y1:
                                p[1] = sil_y1
                                changed = True
            if min_sep > 0 and n > 1:
                for i in range(n):
                    for j in range(i + 1, n):
                        dx, dy = pts[j][0] - pts[i][0], pts[j][1] - pts[i][1]
                        dist = math.hypot(dx, dy)
                        if dist < min_sep - 1e-4:
                            ux, uy = (dx / dist, dy / dist) if dist > 1e-6 else (1.0, 0.0)
                            push = (min_sep - dist) / 2.0 + 0.05
                            old_i = (pts[i][0], pts[i][1])
                            old_j = (pts[j][0], pts[j][1])
                            pts[i][0] = min(max(pts[i][0] - ux * push, lo_x), hi_x)
                            pts[i][1] = min(max(pts[i][1] - uy * push, lo_y), hi_y)
                            pts[j][0] = min(max(pts[j][0] + ux * push, lo_x), hi_x)
                            pts[j][1] = min(max(pts[j][1] + uy * push, lo_y), hi_y)
                            if (pts[i][0], pts[i][1]) != old_i or (pts[j][0], pts[j][1]) != old_j:
                                changed = True
            if not changed:
                break
    return [(a, (p[0], p[1])) for (_, a), p in zip(ang, pts)]


def write_drawings(d: AssemblyDraft, meshes: dict[str, Mesh], out_dir: str | Path, shop: ShopConfig | None = None,
                   exploded: bool = True, date: str = "", watermark: str | None = None, *,
                   draft_watermark: bool | None = None,
                   projection: Literal["iso", "ortho"] = "iso") -> dict[str, list[Path]]:
    """One SVG and DXF per sheet (multi-sheet per assembly when Parts List or Notes overflow),
    and one multi-page PDF. Cleanly honors `draft_watermark=False`."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if draft_watermark is False:
        eff_wm = None
    elif draft_watermark is True:
        eff_wm = watermark or "DRAFT"
    else:
        eff_wm = watermark
    order = d.mbom.built_assemblies()
    sheets: list[SheetOut] = []
    for a in order:
        sheets.extend(assembly_sheets(d, a, meshes, shop, exploded=exploded, date=date, projection=projection))
    svgs, dxfs = [], []
    meta = None
    if shop and shop.title_block:
        t = shop.title_block
        meta = {"creator": t.pdf_creator, "producer": t.pdf_producer, "author": t.pdf_author}
    for i, so in enumerate(sheets, start=1):
        stem = f"assembly_{i:02d}_{_safe(so.assembly)}"
        p = _contained_path(out, f"{stem}.svg")
        write_svg(so.sheet, str(p), watermark=eff_wm)
        svgs.append(p)
        q = _contained_path(out, f"{stem}.dxf")
        write_dxf(so.sheet, str(q))
        dxfs.append(q)
    book = _contained_path(out, "assembly_drawing.pdf")
    write_pdf_pages([so.sheet for so in sheets], str(book), title=f"{d.root} assembly drawings", metadata=meta,
                    watermark=eff_wm)
    return {"svg": svgs, "dxf": dxfs, "pdf": [book], "sheets": [so.assembly for so in sheets]}


def _render_standalone_consumable_sheet(
    pn: str, rev: str, description: str, unit: str, supplier: str | None, mpn: str | None,
    cure_min: float | None, used_ops: list[str], out_dir: Path, shop: ShopConfig | None,
    date: str, watermark: str | None,
) -> dict:
    """Standalone Consumable Specification Sheet renderer (zero ellipsis, >= 2.5 mm font)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sh = Sheet(width=297.0, height=210.0, size_name="A4")
    extra: list[tuple[str, str]] = [("DOC TYPE", "CONSUMABLE SPEC")]
    tbo = shop.title_block if shop else None
    if tbo is not None and tbo.owner:
        extra.append(("OWNER", tbo.owner))
    _, tb_tol = _assembly_general_notes(shop)
    token = tb.TITLE_EXTRA.set(extra)
    try:
        tb.draw_border(sh)
        tbr = tb.draw_title_block(
            sh, part_number=pn, revision=rev, description=description,
            material="CONSUMABLE SPECIFICATION", finish="PER MANUFACTURER TDS",
            scale="NTS", sheet_no="1 OF 1", date=date, size="A4",
            show_projection=False, tol_note=tb_tol,
        )
    finally:
        tb.TITLE_EXTRA.reset(token)
    fx0, fy0, fx1, fy1 = tb.frame_rect(sh)
    sh.add(Text(fx0 + 6.0, fy1 - 8.0, f"CONSUMABLE SPECIFICATION SHEET: {pn}", 3.6, bold=True,
                anchor="start", owner="spec", kind="label"))
    rows = [
        ("PART NUMBER", pn),
        ("REVISION", rev),
        ("DESCRIPTION", description),
        ("UNIT OF MEASURE", unit),
        ("SUPPLIER", supplier or "APPROVED EQUIVALENT"),
        ("MPN / SPEC", mpn or "PER ENGINEERING BOM"),
        ("CURE TIME", f"{cure_min:g} min" if cure_min else "N/A / PER TDS"),
        ("USED IN OPS", ", ".join(used_ops) if used_ops else "SEE ASSEMBLY BOM"),
    ]
    y = fy1 - 18.0
    col1, col2 = 52.0, (fx1 - fx0 - 12.0) - 52.0
    for k_lbl, v_lbl in rows:
        lines = tb.wrap_title_lines(v_lbl, 2.6, col2 - 4.0) or [""]
        rh = max(7.0, len(lines) * 3.8 + 3.0)
        sh.add(Poly([(fx0 + 6.0, y - rh), (fx0 + 6.0 + col1 + col2, y - rh),
                     (fx0 + 6.0 + col1 + col2, y), (fx0 + 6.0, y)],
                    layer=BORDER, style="thin", closed=True, owner="spec"))
        sh.add(Line(fx0 + 6.0 + col1, y - rh, fx0 + 6.0 + col1, y, layer=BORDER, style="thin", owner="spec"))
        sh.add(Text(fx0 + 8.0, y - rh / 2.0, k_lbl, 2.6, bold=True, anchor="start", owner="spec", kind="label"))
        for li, ln_s in enumerate(lines):
            sh.add(Text(fx0 + 8.0 + col1, y - 3.5 - li * 3.8, ln_s, 2.6, anchor="start", owner="spec", kind="label"))
        y -= rh
    # Keep spec table clear above title block
    _ = tbr
    stem = _contained_path(out_dir, f"{_safe(pn)}_{_safe(rev)}")
    p_svg, p_pdf, p_dxf = str(stem) + ".svg", str(stem) + ".pdf", str(stem) + ".dxf"
    meta = None
    if tbo is not None:
        meta = {"creator": tbo.pdf_creator, "producer": tbo.pdf_producer, "author": tbo.pdf_author}
    write_svg(sh, p_svg, watermark=watermark)
    write_pdf(sh, p_pdf, title=f"{pn} rev {rev} consumable spec", metadata=meta, watermark=watermark)
    write_dxf(sh, p_dxf)
    texts_out = list(sh.texts())
    has_ellipsis = any("..." in el.s or "\u2026" in el.s for el in texts_out)
    min_font_ok = min((el.size for el in texts_out), default=MIN_ASM_FONT_MM) >= MIN_ASM_FONT_MM - 1e-6
    ready = bool(tbr) and min_font_ok and not has_ellipsis
    return {"part_number": pn, "svg": p_svg, "pdf": p_pdf, "dxf": p_dxf, "ready": ready}


def write_consumable_spec_sheets(d: AssemblyDraft, out_dir: str | Path, shop: ShopConfig | None = None,
                                 watermark: str | None = None, date: str = "") -> list[dict]:
    """Generate standalone Consumable Specification Sheets (.svg, .pdf, .dxf) for every
    consumable item in the assembly's MBOM, compatible with drawfix's special renderer when
    available and rendering natively otherwise."""
    out = Path(out_dir) / "consumables"
    out.mkdir(parents=True, exist_ok=True)
    generated: list[dict] = []

    used_in: dict[str, list[str]] = {}
    unit_for: dict[str, str] = {}
    for ln in d.mbom.lines:
        it = d.mbom.items.get(ln.child)
        if it is not None and it.kind == "consumable":
            unit_for.setdefault(it.part_number, ln.unit)
    for op in d.ordered_ops():
        for cons in op.consumes:
            ln = d.mbom.line(cons.line)
            if ln and ln.child in d.mbom.items and d.mbom.items[ln.child].kind == "consumable":
                used_in.setdefault(ln.child, []).append(f"OP {op.seq} ({(op.title or '')[:40]})")

    special_renderer = None
    try:
        from mfgr.drawing.special import draft_consumable_drawing
        from mfgr.families.plans import draft_consumable
        from mfgr.model import PartInput
        from mfgr.pipeline import drawing_options
        special_renderer = (draft_consumable_drawing, draft_consumable, PartInput, drawing_options)
    except ImportError:
        special_renderer = None

    for pn in sorted(k for k, v in d.mbom.items.items() if v.kind == "consumable"):
        it = d.mbom.items[pn]
        rev = (it.revision if it.revision and it.revision != "A" else d.revision) or "A"
        if special_renderer is not None and shop is not None:
            draft_cons_dwg, draft_cons_plan, PartInput_, drawing_opts_ = special_renderer
            shop_cfg = shop
            notes = []
            if used_in.get(pn):
                ops_txt = ", ".join(used_in[pn][:4])
                if len(used_in[pn]) > 4:
                    ops_txt += f" (+{len(used_in[pn]) - 4} MORE)"
                notes.append(f"USED IN ASSEMBLY {d.root}: {ops_txt}")
            p = PartInput_(
                part_number=it.part_number, revision=rev, description=it.description or it.part_number,
                material=it.description or it.part_number, make_buy="consumable", supplier=it.supplier,
                mpn=it.mpn, mass_kg=it.mass_kg, unit=unit_for.get(pn, "ea"), cure_min=it.cure_min,
                project=d.project, notes=notes,
            )
            _, plan, _ = draft_cons_plan(p, None, shop_cfg)
            opts = drawing_opts_(p, None, shop_cfg)
            if watermark is not None:
                opts["watermark"] = watermark
            dr = draft_cons_dwg(p, None, plan, str(_contained_path(out, _safe(pn))), notes=notes, options=opts)
            generated.append({"part_number": pn, "svg": dr.svg_path, "pdf": dr.pdf_path, "dxf": dr.dxf_path,
                              "ready": dr.confidence.ready})
        else:
            generated.append(_render_standalone_consumable_sheet(
                pn=it.part_number, rev=rev, description=it.description or it.part_number,
                unit=unit_for.get(pn, "ea"), supplier=it.supplier, mpn=it.mpn,
                cure_min=it.cure_min, used_ops=used_in.get(pn, []),
                out_dir=_contained_path(out, _safe(pn)), shop=shop, date=date, watermark=watermark,
            ))
    return generated


def _safe(s: str) -> str:
    import re

    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(s or "").strip())
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = cleaned.strip(".").lstrip("-")
    return cleaned or "item"


def _contained_path(base_dir: Path, rel: str | Path) -> Path:
    base_res = base_dir.resolve()
    cand = (base_dir / rel).resolve()
    if not cand.is_relative_to(base_res):
        raise ValueError(f"path {rel!r} escapes output directory {base_dir}")
    return cand


from .ga import (  # noqa: E402
    DatumLine,
    GaCallout,
    GaSheetOut,
    ReferencePoint,
    general_arrangement_sheet,
    write_general_arrangement,
)
from .installation import (  # noqa: E402
    AlternateStateSpec,
    BalloonAudit,
    ComponentBody,
    DetailViewSpec,
    InsetViewSpec,
    InstallationResult,
    InstallationSpec,
    PartsListRow,
    ViewAngleDim,
    ViewDatum,
    ViewDim,
    ViewMarker,
    draw_detail_callout,
    draw_notes_block_wrapped,
    place_balloons_smart,
    render_installation_sheets,
    write_installation_drawings,
)

__all__ = [
    "AlternateStateSpec",
    "BalloonAudit",
    "ComponentBody",
    "DatumLine",
    "DetailViewSpec",
    "GaCallout",
    "GaSheetOut",
    "InsetViewSpec",
    "InstallationResult",
    "InstallationSpec",
    "PartsListRow",
    "ReferencePoint",
    "SheetOut",
    "ViewAngleDim",
    "ViewDatum",
    "ViewDim",
    "ViewMarker",
    "assembly_sheet",
    "assembly_sheets",
    "draw_detail_callout",
    "draw_notes_block_wrapped",
    "general_arrangement_sheet",
    "match_body_for_pn",
    "notes_for",
    "place_balloons",
    "prioritized_notes_for",
    "place_balloons_smart",
    "render_installation_sheets",
    "write_consumable_spec_sheets",
    "write_drawings",
    "write_general_arrangement",
    "write_installation_drawings",
]
