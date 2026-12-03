"""Assembly drawings: one sheet per built assembly, deepest first ending with the product.

Each sheet has an installed or exploded pictorial of the assembly's own lines (a
sub-assembly is drawn whole and ballooned once), balloons keyed to the find numbers, a parts
list table above the title block, notes (adhesives and cure, torques, callouts) and the
shop's title block. Not to scale: dimensions live on the part drawings.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mfgr.drawing import titleblock as tb
from mfgr.drawing.export import write_dxf, write_pdf_pages, write_svg
from mfgr.drawing.sheet import BORDER, DIMS, TEXT, VISIBLE, Circle, Line, Poly, Sheet, Text, text_width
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


@dataclass
class SheetOut:
    assembly: str
    sheet: Sheet
    lines: list[dict]


def _list_cols() -> list[tuple[str, float, str]]:
    return [("FIND", 14.0, "middle"), ("PART NUMBER", 46.0, "start"), ("DESCRIPTION", 92.0, "start"),
            ("QTY", 16.0, "middle"), ("UNIT", 12.0, "middle")]


def _fit_text(s: str, size: float, maxw: float) -> tuple[str, float]:
    while size > 1.8 and text_width(s, size) > maxw:
        size -= 0.1
    while text_width(s, size) > maxw and len(s) > 3:
        s = s[:-2] + "…"
    return s, size


def notes_for(d: AssemblyDraft, asm: str) -> list[str]:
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
    own line id map (the line of ``asm`` each instance belongs to)."""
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
            mine = parts[k]
        else:
            mine = parts[0]
        if mine not in own_ids:
            continue
        m = meshes.get(inst.item)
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


def assembly_sheet(d: AssemblyDraft, asm: str, meshes: dict[str, Mesh], shop: ShopConfig | None = None,
                   exploded: bool = True, sheet_no: str = "1/1", date: str = "") -> SheetOut:
    bom = d.mbom
    lines = bom.children(asm)
    rows = [{"find": ln.find, "part_number": ln.child, "description": bom.items[ln.child].description,
             "qty": ln.qty, "unit": ln.unit, "line": ln.id} for ln in lines]
    size = "A3" if len(rows) <= 30 else "A2"
    W, H = SHEETS[size]
    sh = Sheet(width=W, height=H, size_name=size)
    extra = []
    tbo = shop.title_block if shop else None
    if tbo is not None:
        if tbo.owner:
            extra.append(("OWNER", tbo.owner))
        if tbo.show_project and d.project:
            extra.append(("PROJECT", d.project))
    token = tb.TITLE_EXTRA.set(extra)
    try:
        tb.draw_border(sh)
        it = bom.items[asm]
        title = tb.draw_title_block(sh, part_number=asm, revision=it.revision,
                                    description=it.description or asm, material="SEE PARTS LIST",
                                    finish="SEE NOTES", scale="NTS", sheet_no=sheet_no, date=date, size=size)
    finally:
        tb.TITLE_EXTRA.reset(token)
    fx0, fy0, fx1, fy1 = tb.frame_rect(sh)
    # ---- parts list, rows rising from the title block (find 1 at the bottom)
    lx0, ly0 = title[0], title[3]
    cols = _list_cols()
    y = ly0
    for r in rows:
        x = lx0
        vals = [str(r["find"]), r["part_number"], r["description"], f"{r['qty']:g}", r["unit"]]
        for (name, w, anchor), v in zip(cols, vals):
            s, fs = _fit_text(v, 2.5, w - 2.5)
            tx = x + w / 2 if anchor == "middle" else x + 1.2
            sh.add(Text(tx, y + ROW_H / 2, s, fs, anchor=anchor, owner="partslist", kind="label"))
            x += w
        sh.add(Line(lx0, y + ROW_H, lx0 + LIST_W, y + ROW_H, layer=BORDER, style="thin", owner="partslist"))
        y += ROW_H
    head_y = y
    x = lx0
    for name, w, anchor in cols:
        sh.add(Text(x + w / 2, head_y + HEAD_H / 2, name, 2.4, bold=True, owner="partslist", kind="label"))
        x += w
    top = head_y + HEAD_H
    sh.add(Poly([(lx0, ly0), (lx0 + LIST_W, ly0), (lx0 + LIST_W, top), (lx0, top)], layer=BORDER, style="medium",
                closed=True, owner="partslist"))
    sh.add(Line(lx0, head_y, lx0 + LIST_W, head_y, layer=BORDER, style="medium", owner="partslist"))
    x = lx0
    for _, w, _ in cols[:-1]:
        x += w
        sh.add(Line(x, ly0, x, top, layer=BORDER, style="thin", owner="partslist"))
    sh.add(Text(lx0 + LIST_W / 2, top + 4.0, "PARTS LIST", 3.0, bold=True, owner="partslist", kind="label"))
    # ---- notes, bottom left
    notes = notes_for(d, asm)
    ny = fy0 + 6.0
    note_lines = []
    for i, n in enumerate(notes[:10], start=1):
        note_lines.append(f"{i}. {n}")
    for k, s in enumerate(reversed(note_lines)):
        sh.add(Text(fx0 + 6.0, ny + k * 4.6, _fit_text(s, 2.6, title[0] - fx0 - 16)[0], 2.6, anchor="start",
                    owner="notes", kind="note"))
    notes_top = ny + len(note_lines) * 4.6
    sh.add(Text(fx0 + 6.0, notes_top + 1.5, "NOTES", 3.0, anchor="start", bold=True, owner="notes", kind="note"))
    # ---- the view
    vx0, vy0, vx1, vy1 = fx0 + 8.0, notes_top + 10.0, title[0] - 8.0, fy1 - 8.0
    bodies, own = _bodies(d, asm, meshes, exploded)
    vis_anchor: dict[int, tuple[float, float]] = {}
    items = R.render(bodies, max_faces_per_body=1800, anchors=vis_anchor)
    label = "EXPLODED VIEW" if exploded else "INSTALLED VIEW"
    sh.add(Text((vx0 + vx1) / 2, vy0 - 4.0, label, 3.2, bold=True, owner="view", kind="label"))
    if items:
        bal_r = 4.0
        s, dx, dy = R.fit(items, (vx0, vy0, vx1, vy1), margin=18.0)
        for it2 in items:
            pts = [(x * s + dx, y * s + dy) for x, y in it2.pts]
            if it2.kind == "tri":
                sh.add(Poly(pts, layer=VISIBLE, style="thin", fill_rgb=it2.rgb, stroke=False, owner="view"))
            else:
                sh.add(Line(pts[0][0], pts[0][1], pts[1][0], pts[1][1], layer=VISIBLE, style="thin", owner="view"))
        # anchors: the projected centre of each line's bodies
        anchors: dict[str, list[tuple[float, float]]] = {}
        for bi, b in enumerate(bodies):
            if bi in vis_anchor:  # a visible point of the body; else its centre
                c = vis_anchor[bi]
            else:
                lo, hi = b.mesh.bounds
                c = tuple(R.project_pts(((lo + hi) / 2)[None, :])[0])
            if b.key not in anchors or bi in vis_anchor:
                anchors.setdefault(b.key, []).append((c[0] * s + dx, c[1] * s + dy))
        finds = {ln.id: ln.find for ln in lines}
        pts_by = sorted(((finds[k], v[0][0], v[0][1], k) for k, v in anchors.items()), key=lambda t: t[0])
        ex0, ey0, ex1, ey1 = R.extent(items)
        ex0, ex1, ey0, ey1 = ex0 * s + dx, ex1 * s + dx, ey0 * s + dy, ey1 * s + dy
        for (find, ax, ay, lid), (bx, by) in place_balloons(pts_by, (ex0, ey0, ex1, ey1), (vx0, vy0, vx1, vy1),
                                                            bal_r):
            ddx, ddy = ax - bx, ay - by
            dist = math.hypot(ddx, ddy) or 1.0
            sx, sy = bx + ddx / dist * bal_r, by + ddy / dist * bal_r
            sh.add(Line(sx, sy, ax, ay, layer=DIMS, style="thin", owner="balloon"))
            sh.add(Circle(ax, ay, 0.6, layer=DIMS, style="medium", owner="balloon"))
            tag = {"balloon": find, "characteristic-id": f"line-{lid}"}
            sh.add(Circle(bx, by, bal_r, layer=DIMS, style="medium", owner="balloon", tag=tag))
            sh.add(Text(bx, by, str(find), 3.2, layer=TEXT, owner="balloon", kind="balloon", tag=tag))
        missing = [r for r in rows if r["line"] not in anchors and bom.items[r["part_number"]].kind != "consumable"]
        if missing:
            sh.add(Text(vx0, vy1 - 2.0, "Not shown (no model): find " + ", ".join(str(r["find"]) for r in missing),
                        2.4, anchor="start", owner="view", kind="note"))
    else:
        sh.add(Text((vx0 + vx1) / 2, (vy0 + vy1) / 2, "No models to draw: see the parts list", 3.5,
                    owner="view", kind="note"))
    return SheetOut(assembly=asm, sheet=sh, lines=rows)


def place_balloons(anchors: list[tuple], ext: tuple, box: tuple, r: float) -> list[tuple[tuple, tuple[float, float]]]:
    """Balloons on an ellipse just outside the drawn extent, each at its anchor's own bearing
    from the centre, then spread apart so none overlap (leaders stay short and do not cross)."""
    if not anchors:
        return []
    cx, cy = (ext[0] + ext[2]) / 2, (ext[1] + ext[3]) / 2
    rx = min((ext[2] - ext[0]) / 2 + 3 * r, (box[2] - box[0]) / 2 - r - 1)
    ry = min((ext[3] - ext[1]) / 2 + 3 * r, (box[3] - box[1]) / 2 - r - 1)
    rx, ry = max(rx, 4 * r), max(ry, 4 * r)
    cx = min(max(cx, box[0] + rx + r), box[2] - rx - r)
    cy = min(max(cy, box[1] + ry + r), box[3] - ry - r)
    ang = sorted(((math.atan2((a[2] - cy) / ry, (a[1] - cx) / rx), a) for a in anchors), key=lambda t: t[0])
    n = len(ang)
    per = math.pi * (rx + ry)  # ellipse perimeter (approximately)
    gap = min(2 * math.pi / n, 2.0 * (2.6 * r) / per * 2 * math.pi / 2)
    th = [t for t, _ in ang]
    for _ in range(200):  # relax: push neighbours apart to at least ``gap``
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
    out = []
    for t, (_, a) in zip(th, ang):
        out.append((a, (cx + rx * math.cos(t), cy + ry * math.sin(t))))
    return out


def write_drawings(d: AssemblyDraft, meshes: dict[str, Mesh], out_dir: str | Path, shop: ShopConfig | None = None,
                   exploded: bool = True, date: str = "", watermark: str | None = None) -> dict[str, list[Path]]:
    """One SVG and DXF per sheet, and one multi-page PDF. Returns the paths."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    order = d.mbom.built_assemblies()
    sheets = [assembly_sheet(d, a, meshes, shop, exploded, f"{i}/{len(order)}", date)
              for i, a in enumerate(order, start=1)]
    svgs, dxfs = [], []
    meta = None
    if shop and shop.title_block:
        t = shop.title_block
        meta = {"creator": t.pdf_creator, "producer": t.pdf_producer, "author": t.pdf_author}
    for i, so in enumerate(sheets, start=1):
        stem = f"assembly_{i:02d}_{_safe(so.assembly)}"
        p = out / f"{stem}.svg"
        write_svg(so.sheet, str(p), watermark=watermark)
        svgs.append(p)
        q = out / f"{stem}.dxf"
        write_dxf(so.sheet, str(q))
        dxfs.append(q)
    book = out / "assembly_drawing.pdf"
    write_pdf_pages([so.sheet for so in sheets], str(book), title=f"{d.root} assembly drawings", metadata=meta,
                    watermark=watermark)
    return {"svg": svgs, "dxf": dxfs, "pdf": [book], "sheets": [so.assembly for so in sheets]}


def _safe(s: str) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)
