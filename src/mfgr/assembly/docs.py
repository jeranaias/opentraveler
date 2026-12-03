"""Shop-floor documents for an assembly: the work-instruction booklet (HTML and PDF, one page
per op with a step picture), kitting sheets (pick lists per op, by partner) and the traveler
packet of a serial (ops, sign-offs, measured values, NCR references).

Step pictures: parts already built are grey, parts added at the step are coloured and drawn
part-way along their explode path (with an arrow to where they go), fixtures are shown
see-through, parts worked on again are amber, and later parts are not drawn.
"""

from __future__ import annotations

import html
from pathlib import Path

import numpy as np

from mfgr.model import ShopConfig

from . import render as R
from . import scene as scene_mod
from .draft import kits as kits_of
from .mesh import Mesh
from .model import AssemblyDraft, SerialUnit

GREY = (0.80, 0.81, 0.83)
NEW = [(0.20, 0.47, 0.85), (0.90, 0.49, 0.13), (0.18, 0.62, 0.40), (0.62, 0.32, 0.75), (0.85, 0.25, 0.35),
       (0.10, 0.60, 0.70)]
AMBER = (0.95, 0.70, 0.20)
FIXTURE = (0.40, 0.55, 0.75)

CSS = """
body{font-family:Inter,"Segoe UI",Helvetica,Arial,sans-serif;color:#1b1d21;margin:0;background:#f4f5f7}
.page{background:#fff;max-width:1000px;margin:18px auto;padding:28px 34px;border-radius:10px;
box-shadow:0 1px 3px rgba(0,0,0,.08);page-break-after:always}
h1{font-size:22px;margin:0 0 4px} h2{font-size:18px;margin:0 0 6px} .muted{color:#667085;font-size:13px}
.hdr{display:flex;justify-content:space-between;align-items:baseline;border-bottom:1px solid #e4e7ec;padding-bottom:10px;
margin-bottom:14px} .tag{display:inline-block;padding:2px 8px;border-radius:99px;background:#eef2f7;font-size:12px;
margin-right:6px} table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}
th{text-align:left;color:#475467;font-weight:600;border-bottom:1px solid #d0d5dd;padding:6px}
td{border-bottom:1px solid #eaecf0;padding:6px;vertical-align:top} .box{width:16px;height:16px;border:1.5px solid #98a2b3;
border-radius:3px;display:inline-block} .img{border:1px solid #eaecf0;border-radius:8px;background:#fafbfc}
.grid{display:grid;grid-template-columns:1.35fr 1fr;gap:18px} .call{background:#fff8e6;border:1px solid #fde4a6;
border-radius:6px;padding:6px 10px;margin:4px 0;font-size:13px} .waiver{background:#fff1f0;border:1px solid #f5c2be;
border-left:4px solid #b42318;border-radius:6px;padding:7px 11px;margin:6px 0;font-size:13px} .stamp{color:#b42318;font-weight:700}
.sig{height:22px;border-bottom:1px solid #98a2b3;min-width:90px;display:inline-block}
@media print{body{background:#fff}.page{box-shadow:none;margin:0;border-radius:0;max-width:none}}
"""


# ---------------------------------------------------------------- step pictures

def step_bodies(d: AssemblyDraft, seq: int, meshes: dict[str, Mesh], fly: float = 0.55) -> tuple[list[R.Body], list]:
    """Bodies for the picture of op ``seq`` and the arrows (from, to) of the parts it adds."""
    sc = scene_mod.scene(d, {pn: m.bounds for pn, m in meshes.items()})
    op = d.op(seq)
    works = set(op.works_on) if op else set()
    prefix = _owner_prefix(d, seq, sc["instances"])
    bodies, arrows, colour_of = [], [], {}
    for inst in sc["instances"]:
        if prefix and not inst["id"].startswith(prefix):
            continue  # a sub-assembly step shows that sub-assembly (its first occurrence) only
        st = inst["step"]
        m = meshes.get(inst["item"])
        if m is None or st is None or st > seq:
            continue
        M = np.asarray(inst["matrix"], dtype=float).reshape(4, 4)
        if st == seq:
            lid = inst["line"]
            col = colour_of.setdefault(lid, NEW[len(colour_of) % len(NEW)])
            off = np.asarray(inst["approach"], dtype=float) * fly
            M2 = M.copy()
            M2[:3, 3] += off
            mm = m.transformed(M2.reshape(-1).tolist())
            bodies.append(R.Body(mm, R.Style(rgb=col, edge=(0.1, 0.1, 0.12), edge_w=0.22), key=lid))
            lo, hi = mm.bounds
            c = (lo + hi) / 2
            arrows.append((c, c - off, lid))
        else:
            hit = inst["line"] in works or any(x in works for x in inst["id"].split("/"))
            bodies.append(R.Body(m.transformed(M.reshape(-1).tolist()),
                                 R.Style(rgb=AMBER if hit else GREY, edge=(0.35, 0.36, 0.40), edge_w=0.15),
                                 key=inst["line"]))
    for f in (op.fixtures if op else []):
        m = meshes.get(f)
        if m is not None:
            bodies.append(R.Body(m, R.Style(rgb=FIXTURE, edge=(0.3, 0.4, 0.6), edge_w=0.12, alpha=0.35), key=f))
    return bodies, arrows


def _owner_prefix(d: AssemblyDraft, seq: int | None, insts: list) -> str:
    """Instance-id prefix of the first occurrence of the sub-assembly op ``seq`` builds
    ("" for the top level)."""
    from .rollup import op_owner

    owner = op_owner(d).get(seq) if seq is not None else None
    if not owner or owner == d.root:
        return ""
    lines = {ln.id for ln in d.mbom.lines if ln.child == owner}
    for inst in insts:
        parts = (inst["id"] if isinstance(inst, dict) else inst.id).split("/")
        for k, lid in enumerate(parts[:-1]):
            if lid in lines:
                return "/".join(parts[:k + 1]) + "/"
    return ""


def finished_bodies(d: AssemblyDraft, meshes: dict[str, Mesh], seq: int | None = None) -> list[R.Body]:
    out = []
    insts = scene_mod.instances(d.mbom)
    prefix = _owner_prefix(d, seq, insts)
    for inst in insts:
        if prefix and not inst.id.startswith(prefix):
            continue
        m = meshes.get(inst.item)
        if m is not None:
            out.append(R.Body(m.transformed(inst.matrix), R.Style(rgb=GREY), key=inst.line.id))
    return out


def _op_orientation(d: AssemblyDraft, seq: int) -> tuple[str, str, np.ndarray]:
    """Return ``(orientation_name, label, 3x3 rotation matrix)`` active at op ``seq``."""
    from . import support as sup

    owners = sup.op_owners(d)
    orient_by_ctx: dict[str, str] = {}
    name = "upright"
    for o in d.ordered_ops():
        ctx = owners.get(o.seq, d.root)
        try:
            cur = sup.normal_orientation(o.orientation) or orient_by_ctx.get(ctx, "upright")
        except ValueError:
            cur = orient_by_ctx.get(ctx, "upright")
        orient_by_ctx[ctx] = cur
        if o.seq == seq:
            name = cur
            break
    return name, sup.ORIENTATION_LABEL.get(name, name), sup.orientation_matrix(name)


def step_view_dir(d: AssemblyDraft, seq: int) -> np.ndarray:
    """Builder's-side camera direction (world frame, from the work toward the eye) for op ``seq``."""
    from . import collide

    op = d.op(seq)
    if op is not None and op.camera:
        side = op.camera.get("side")
        if side and str(side).lower() in collide.SIDES:
            return np.asarray(collide.SIDES[str(side).lower()], dtype=float)
        frm = op.camera.get("from")
        if frm and len(frm) == 3:
            return np.asarray(frm, dtype=float)
    if op is not None and op.paths:
        sx, sy = 0.0, 0.0
        for pts in op.paths.values():
            if pts and len(pts[0]) == 3:
                n = float(np.hypot(pts[0][0], pts[0][1]))
                if n > 1.0:
                    sx += pts[0][0] / n
                    sy += pts[0][1] / n
        hn = float(np.hypot(sx, sy))
        if hn >= 0.5:
            return np.array([sx / hn + 0.35 * (sy / hn), sy / hn - 0.35 * (sx / hn), 0.9], dtype=float)
    return np.array([1.0, -1.25, 0.95], dtype=float)


def _orient_bodies(bodies: list[R.Body], rot: np.ndarray) -> list[R.Body]:
    if np.allclose(rot, np.eye(3)):
        return bodies
    M = np.eye(4)
    M[:3, :3] = rot
    m_list = M.reshape(-1).tolist()
    return [R.Body(b.mesh.transformed(m_list), b.style, key=b.key) for b in bodies]


def step_svg(d: AssemblyDraft, seq: int, meshes: dict[str, Mesh], width: int = 620, height: int = 420) -> str:
    bodies, arrows = step_bodies(d, seq, meshes)
    if not bodies:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
                f'height="{height}"><text x="50%" y="50%" text-anchor="middle" fill="#98a2b3" '
                'font-family="Helvetica" font-size="14">No models for this step</text></svg>')
    _, _, rot = _op_orientation(d, seq)
    vdir = step_view_dir(d, seq)
    obodies = _orient_bodies(bodies, rot)
    ofin = _orient_bodies(finished_bodies(d, meshes, seq), rot)
    anchors: dict[int, tuple[float, float]] = {}
    items = R.render(obodies, max_faces_per_body=1500, resolution=900, anchors=anchors, view_dir=vdir)
    fit_items = R.render(ofin + obodies, max_faces_per_body=200, resolution=200, view_dir=vdir)
    finds = {ln.id: ln.find for ln in d.mbom.lines}
    labels, seen = [], set()
    for bi, b in enumerate(obodies):
        if bi in anchors and b.key in finds and b.key not in seen and any(a[2] == b.key for a in arrows):
            seen.add(b.key)
            labels.append((anchors[bi][0], anchors[bi][1], str(finds[b.key])))
    svg = R.to_svg(items, width, height, pad=16, labels=labels, fit_items=fit_items)
    # arrows from where a new part is drawn to where it goes (in the oriented world frame)
    s, dx, dy = R.fit(fit_items, (0, 0, width, height), 16)
    marks = []
    for a, b, _ in arrows:
        pa, pb = R.project_pts(np.asarray([rot @ np.asarray(a), rot @ np.asarray(b)]), view_dir=vdir)
        x1, y1 = pa[0] * s + dx, height - (pa[1] * s + dy)
        x2, y2 = pb[0] * s + dx, height - (pb[1] * s + dy)
        if abs(x2 - x1) + abs(y2 - y1) < 6:
            continue
        marks.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#2f6fd6" '
                     'stroke-width="1.4" stroke-dasharray="5 4" marker-end="url(#ah)"/>')
    defs = ('<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#2f6fd6"/></marker></defs>')
    i = svg.find(">") + 1
    j = svg.rfind("</svg>")
    return svg[:i] + defs + svg[i:j] + "".join(marks) + svg[j:]


# ---------------------------------------------------------------- shared rows

def op_rows(d: AssemblyDraft, seq: int) -> list[dict]:
    op = d.op(seq)
    kit_by_line = {}
    for k in kits_of(d):
        if k["seq"] == seq:
            kit_by_line = {r["line"]: r for r in k["rows"]}
            break
    out = []
    for c in op.consumes if op else []:
        ln = d.mbom.line(c.line)
        if ln is None:
            continue
        it = d.mbom.items[ln.child]
        loc = op.locate.get(ln.id)
        kr = kit_by_line.get(ln.id, {})
        out.append({"find": ln.find, "part_number": it.part_number, "description": it.description, "qty": c.qty,
                    "unit": ln.unit, "kind": it.kind, "line": ln.id,
                    "location": kr.get("location") or it.location or "stores",
                    "basis": kr.get("basis"),
                    "located": loc.sentence().removeprefix("Located by: ") if loc else ""})
    return out


def _wc_name(shop: ShopConfig | None, wc: str) -> str:
    w = next((x for x in (shop.work_centers if shop else []) if x.id == wc), None)
    return f"{wc} {w.name}" if w else (wc or "no work centre")


def _status(d: AssemblyDraft) -> str:
    if d.status in ("approved", "released"):
        return f"Approved by {d.approved_by} at {d.approved_at[:16].replace('T', ' ')} (content {d.approval_sha256[:12]})"
    return "NOT APPROVED: review copy, not for the floor"


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _waiver_html(w) -> str:
    scope = f"op {w.op}" if w.op is not None else (w.ref or "assembly-wide")
    return (f'<div class="waiver"><span class="stamp">WAIVER {_e(w.id)} ({_e(w.gate)})</span> '
            f'[{_e(scope)}]: {_e(w.reason)} &mdash; waived by <b>{_e(w.by)}</b> '
            f'<span class="muted">({_e(w.at[:10])})</span></div>')


def _waivers_summary_html(d: AssemblyDraft) -> str:
    if not d.waivers:
        return ""
    rows = "".join(
        f"<tr><td><b>{_e(w.id)}</b></td><td>{_e(w.gate)}</td>"
        f"<td>{_e(f'op {w.op}' if w.op is not None else (w.ref or 'assembly-wide'))}</td>"
        f"<td>{_e(w.reason)}</td><td>{_e(w.by)}</td><td>{_e(w.at[:10])}</td></tr>"
        for w in d.waivers
    )
    return ("<h3>Release gate waivers</h3><table><tr><th>ID</th><th>Gate</th><th>Scope</th>"
            f"<th>Reason</th><th>Waived by</th><th>Date</th></tr>{rows}</table>")


# ---------------------------------------------------------------- work instructions

def booklet_html(d: AssemblyDraft, meshes: dict[str, Mesh], shop: ShopConfig | None = None,
                 assembly: str | None = None) -> str:
    """The work instructions; ``assembly``: only the ops that build that sub-assembly."""
    from .checks import waivers_for_op
    from .rollup import op_owner

    owner = op_owner(d)
    ops = [o for o in d.ordered_ops() if assembly is None or owner[o.seq] == assembly]
    root = d.mbom.items[d.root]
    stamp = "" if d.status in ("approved", "released") else '<div class="stamp">NOT APPROVED</div>'
    pages = [f'<div class="page"><div class="hdr"><div><h1>Work instructions: {_e(root.description or d.root)}</h1>'
             f'<div class="muted">{_e(d.root)} rev {_e(d.revision)} &middot; {len(ops)} ops &middot; '
             f'{_e(_status(d))}</div></div>{stamp}</div>'
             f'<div class="img">{_finished_svg(d, meshes)}</div>'
             + _waivers_summary_html(d)
             + '<table><tr><th>Op</th><th>Step</th><th>Work centre</th><th>Partner</th><th>Parts</th></tr>'
             + "".join(f"<tr><td>{o.seq}</td><td>{_e(o.title)}</td><td>{_e(_wc_name(shop, o.work_center_id))}</td>"
                       f"<td>{_e(o.partner or '')}</td><td>{len(o.consumes)}</td></tr>" for o in ops)
             + "</table></div>"]
    for o in ops:
        rows = op_rows(d, o.seq)
        _, orient_lbl, _ = _op_orientation(d, o.seq)
        fx_rows = "".join(
            f"<tr><td>-</td><td>{_e(f)}</td><td>{_e(d.mbom.items[f].description if f in d.mbom.items else f)} "
            "<span class='tag'>fixture</span></td><td>1 ea</td><td>tooling</td><td></td></tr>"
            for f in o.fixtures
        )
        parts = "".join(
            f"<tr><td>{r['find']}</td><td>{_e(r['part_number'])}</td><td>{_e(r['description'])}</td>"
            f"<td>{r['qty']:g} {_e(r['unit'])}"
            + (f" <span class='muted'>by {_e(r['basis'])}</span>" if r.get("basis") and r["basis"] != "each" else "")
            + f"</td><td>{_e(r['location'])}</td><td>{_e(r['located'])}</td></tr>"
            for r in rows
        ) + fx_rows or '<tr><td colspan="6" class="muted">No parts or fixtures kitted at this step</td></tr>'
        ips = "".join(f"<tr><td>{_e(ip.id)}</td><td>{_e(ip.characteristic)}</td><td>{_e(ip.method or '')}</td>"
                      f"<td>{_e(ip.limit_label())}</td></tr>" for ip in o.inspection)
        fx = ", ".join(_e(f"{f} {d.mbom.items[f].description}" if f in d.mbom.items else f) for f in o.fixtures)
        calls = "".join(f'<div class="call">{_e(c)}</div>' for c in o.callouts)
        waivs = "".join(_waiver_html(w) for w in waivers_for_op(d, o.seq))
        meth = "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in (o.method.rows() if o.method else []))
        mins = o.setup_min + o.run_min(d.mbom)
        pages.append(
            f'<div class="page"><div class="hdr"><div><h2>Op {o.seq} &middot; {_e(o.title)}</h2>'
            f'<span class="tag">{_e(_wc_name(shop, o.work_center_id))}</span>'
            f'<span class="tag">Orientation: {_e(orient_lbl)}</span>'
            + (f'<span class="tag">{_e(o.partner)}</span>' if o.partner else "")
            + f'<span class="tag">{mins:.0f} min</span></div>{stamp}</div>'
            f'<div class="grid"><div class="img">{step_svg(d, o.seq, meshes)}</div><div>'
            + (f"<p>{_e(o.text)}</p>" if o.text else "")
            + calls
            + waivs
            + (f"<p><b>Fixtures:</b> {fx}</p>" if fx else ("<p class='muted'>Free-hand (no fixture)</p>"
                                                           if o.freehand else ""))
            + (f"<h3>Method</h3><table class='method'>{meth}</table>" if meth else "")
            + "</div></div>"
            f"<h3>Kit list &amp; parts added</h3><table><tr><th>Find</th><th>Part number</th><th>Description</th>"
            f"<th>Qty</th><th>Location</th><th>Located by</th></tr>{parts}</table>"
            + (f"<h3>Inspection</h3><table><tr><th>Id</th><th>Check</th><th>Method</th><th>Limit</th></tr>{ips}"
               "</table>" if ips else "")
            + "</div>")
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>Work instructions {_e(d.root)}</title>"
            f"<style>{CSS}</style></head><body>{''.join(pages)}</body></html>")


def _finished_svg(d: AssemblyDraft, meshes: dict[str, Mesh]) -> str:
    b = finished_bodies(d, meshes)
    if not b:
        return ""
    return R.to_svg(R.render(b, max_faces_per_body=1500, resolution=900), 900, 380, pad=14)


def _pdf_canvas(path: Path, title: str, shop: ShopConfig | None):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=landscape(A4))
    c.setTitle(title)
    t = shop.title_block if shop else None
    c.setCreator((t.pdf_creator if t else None) or "mfgr assembly")
    if t and t.pdf_producer:
        c.setProducer(t.pdf_producer)
    if t and t.pdf_author:
        c.setAuthor(t.pdf_author)
    return c, landscape(A4)


def _watermark(c, W, H, text: str) -> None:
    c.saveState()
    c.setFillColorRGB(0.75, 0.0, 0.0, alpha=0.10)
    c.setFont("Helvetica-Bold", 90)
    c.translate(W / 2, H / 2)
    c.rotate(28)
    c.drawCentredString(0, -30, text)
    c.restoreState()


def _table(c, x, y, cols: list[tuple[str, float]], rows: list[list[str]], size: float = 8.5, lh: float = 13.0,
           y_min: float = 40.0) -> float:
    from reportlab.pdfbase.pdfmetrics import stringWidth

    c.setFont("Helvetica-Bold", size)
    xx = x
    for name, w in cols:
        c.drawString(xx + 2, y, name)
        xx += w
    c.setStrokeColorRGB(0.8, 0.82, 0.85)
    c.line(x, y - 4, x + sum(w for _, w in cols), y - 4)
    y -= lh
    c.setFont("Helvetica", size)
    for r in rows:
        if y < y_min:
            c.drawString(x + 2, y, "... (continued in the HTML booklet)")
            return y - lh
        xx = x
        for (name, w), v in zip(cols, r):
            s = str(v)
            while stringWidth(s, "Helvetica", size) > w - 4 and len(s) > 2:
                s = s[:-2] + "…"
            c.drawString(xx + 2, y, s)
            xx += w
        c.line(x, y - 4, x + sum(w for _, w in cols), y - 4)
        y -= lh
    return y


def booklet_pdf(d: AssemblyDraft, meshes: dict[str, Mesh], path: str | Path, shop: ShopConfig | None = None) -> Path:
    path = Path(path)
    c, (W, H) = _pdf_canvas(path, f"Work instructions {d.root}", shop)
    approved = d.status in ("approved", "released")
    root = d.mbom.items[d.root]
    fit_all = R.render(finished_bodies(d, meshes), max_faces_per_body=200, resolution=200)

    def footer():
        c.setFont("Helvetica", 7.5)
        c.setFillColorRGB(0.4, 0.42, 0.47)
        c.drawString(28, 18, f"{d.root} rev {d.revision} | assembly {d.id} | {_status(d)}")
        c.drawRightString(W - 28, 18, f"page {c.getPageNumber()}")
        c.setFillColorRGB(0.1, 0.1, 0.12)
        if not approved:
            _watermark(c, W, H, "NOT APPROVED")

    c.setFont("Helvetica-Bold", 18)
    c.drawString(28, H - 44, f"Work instructions: {root.description or d.root}")
    c.setFont("Helvetica", 9)
    c.drawString(28, H - 60, f"{d.root} rev {d.revision}  |  {len(d.operations)} ops")
    if fit_all:
        R.draw_reportlab(c, R.render(finished_bodies(d, meshes), 1500, 900), (28, H - 330, W - 28, H - 72))
    y_cov = _table(c, 28, H - 350, [("Op", 40), ("Step", 330), ("Work centre", 170), ("Partner", 120), ("Parts", 50)],
                   [[o.seq, o.title, o.work_center_id, o.partner or "", len(o.consumes)] for o in d.ordered_ops()],
                   y_min=40)
    if d.waivers and y_cov > 72:
        c.setFont("Helvetica-Bold", 9)
        c.setFillColorRGB(0.71, 0.14, 0.09)
        c.drawString(28, y_cov - 10, "Release gate waivers")
        c.setFillColorRGB(0.1, 0.1, 0.12)
        _table(c, 28, y_cov - 24, [("ID", 44), ("Gate", 54), ("Scope", 80), ("Reason", 340), ("Waived by", 110), ("Date", 72)],
               [[w.id, w.gate, f"op {w.op}" if w.op is not None else (w.ref or "assembly"), w.reason, w.by, w.at[:10]]
                for w in d.waivers], size=8, lh=12, y_min=36)
    footer()
    c.showPage()
    from .checks import waivers_for_op

    for o in d.ordered_ops():
        _, orient_lbl, rot = _op_orientation(d, o.seq)
        vdir = step_view_dir(d, o.seq)
        c.setFont("Helvetica-Bold", 14)
        c.drawString(28, H - 40, f"Op {o.seq}  {o.title}"[:110])
        c.setFont("Helvetica", 9)
        c.drawString(28, H - 55, f"{_wc_name(shop, o.work_center_id)}   |   Orientation: {orient_lbl}   "
                                 f"{f'|   {o.partner}   ' if o.partner else ''}|   "
                                 f"{o.setup_min + o.run_min(d.mbom):.0f} min")
        bodies, _ = step_bodies(d, o.seq, meshes)
        if bodies:
            obodies = _orient_bodies(bodies, rot)
            ofin = _orient_bodies(finished_bodies(d, meshes, o.seq), rot)
            fit_op = R.render(ofin + obodies, max_faces_per_body=200, resolution=200, view_dir=vdir)
            R.draw_reportlab(c, R.render(obodies, 1200, 800, view_dir=vdir), (28, 200, W * 0.6, H - 66),
                             fit_items=fit_op or fit_all or None)
        x = W * 0.6 + 14
        y = H - 80
        c.setFont("Helvetica", 9)
        for line in _wrap(o.text, 60) + [f"> {cl}" for cl in o.callouts]:
            c.drawString(x, y, line)
            y -= 12
        for w in waivers_for_op(d, o.seq):
            c.setFont("Helvetica-Bold", 8.5)
            c.setFillColorRGB(0.71, 0.14, 0.09)
            for line in _wrap(f"WAIVER {w.id} ({w.gate}): {w.reason} -- {w.by} ({w.at[:10]})", 56):
                c.drawString(x, y, line)
                y -= 11
            c.setFillColorRGB(0.1, 0.1, 0.12)
            c.setFont("Helvetica", 9)
        if o.fixtures:
            c.drawString(x, y, "Fixtures: " + ", ".join(o.fixtures))
            y -= 12
        elif o.freehand:
            c.drawString(x, y, "Free-hand (no fixture)")
            y -= 12
        if o.method:
            y -= 6
            for k, v in o.method.rows():
                c.setFont("Helvetica-Bold", 9)
                c.drawString(x, y, k)
                c.setFont("Helvetica", 9)
                for line in _wrap(v, 46) or [""]:
                    c.drawString(x + 70, y, line)
                    y -= 12
        located = [(r["description"], r["located"]) for r in op_rows(d, o.seq) if r["located"]]
        if located:
            y -= 6
            c.setFont("Helvetica-Bold", 9)
            c.drawString(x, y, "Located by")
            y -= 12
            c.setFont("Helvetica", 9)
            for what, how in located:
                for line in _wrap(f"{what}: {how}", 60):
                    c.drawString(x, y, line)
                    y -= 12
        if o.inspection:
            y -= 6
            y = _table(c, x, y, [("Id", 60), ("Check", 150), ("Limit", 90)],
                       [[ip.id, ip.characteristic, ip.limit_label()] for ip in o.inspection], y_min=210)
        kit_rows = [[r["find"], r["part_number"], r["description"], f"{r['qty']:g} {r['unit']}", r["location"]]
                    for r in op_rows(d, o.seq)]
        kit_rows += [["-", f, f"{d.mbom.items[f].description if f in d.mbom.items else f} (fixture)", "1 ea", "tooling"]
                     for f in o.fixtures]
        _table(c, 28, 186, [("Find", 36), ("Part number", 130), ("Description", 290), ("Qty", 64), ("Location", 120)],
               kit_rows or [["", "", "No parts or fixtures kitted at this step", "", ""]], y_min=36)
        footer()
        c.showPage()
    c.save()
    return path


def _wrap(text: str, n: int) -> list[str]:
    out, line = [], ""
    for w in (text or "").split():
        if len(line) + len(w) + 1 > n:
            out.append(line)
            line = w
        else:
            line = f"{line} {w}".strip()
    if line:
        out.append(line)
    return out


# ---------------------------------------------------------------- kitting sheets

def kits_html(d: AssemblyDraft, shop: ShopConfig | None = None, partner: str | None = None) -> str:
    ks = [k for k in kits_of(d) if (partner is None or k["partner"] == partner) and (k["rows"] or k["fixtures"])]
    by: dict[str, list[dict]] = {}
    for k in ks:
        by.setdefault(k["partner"] or "Unassigned", []).append(k)
    pages = []
    for who, group in by.items():
        body = []
        for k in group:
            rows = "".join(
                f"<tr><td><span class='box'></span></td><td>{r['find']}</td><td>{_e(r['part_number'])}</td>"
                f"<td>{_e(r['description'])}</td><td>{r['qty']:g} {_e(r['unit'])}"
                + (f" <span class='muted'>by {r['basis']}</span>" if r.get('basis') and r['basis'] != 'each' else "")
                + f"</td><td>{_e(r['location'])}</td></tr>" for r in k["rows"])
            fx = "".join(f"<tr><td><span class='box'></span></td><td>-</td><td>{_e(f['part_number'])}</td>"
                         f"<td>{_e(f['description'])} <span class='tag'>fixture</span></td><td>1</td><td>tooling</td></tr>"
                         for f in k["fixtures"])
            body.append(f"<h3>Op {k['seq']} &middot; {_e(k['title'])} <span class='muted'>"
                        f"{_e(_wc_name(shop, k['work_center_id']))}</span></h3><table><tr><th></th><th>Find</th>"
                        f"<th>Part number</th><th>Description</th><th>Qty</th><th>Location</th></tr>{rows}{fx}</table>")
        pages.append(f'<div class="page"><div class="hdr"><div><h1>Kitting sheets: {_e(who)}</h1><div class="muted">'
                     f'{_e(d.root)} rev {_e(d.revision)} &middot; {len(group)} kits &middot; {_e(_status(d))}</div>'
                     f'</div></div>{"".join(body)}<p class="muted">Picked by <span class="sig"></span> date '
                     f'<span class="sig"></span> checked by <span class="sig"></span></p></div>')
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>Kits {_e(d.root)}</title><style>{CSS}</style>"
            f"</head><body>{''.join(pages) or '<div class=page>No kits</div>'}</body></html>")


def kits_pdf(d: AssemblyDraft, path: str | Path, shop: ShopConfig | None = None) -> Path:
    path = Path(path)
    c, (W, H) = _pdf_canvas(path, f"Kitting sheets {d.root}", shop)
    approved = d.status in ("approved", "released")
    for k in kits_of(d):
        if not k["rows"] and not k["fixtures"]:
            continue
        c.setFont("Helvetica-Bold", 14)
        c.drawString(28, H - 40, f"Kit for op {k['seq']}: {k['title']}"[:100])
        c.setFont("Helvetica", 9)
        c.drawString(28, H - 55, f"{d.root} rev {d.revision}   {_wc_name(shop, k['work_center_id'])}   "
                                 f"partner: {k['partner'] or 'unassigned'}")
        rows = [["[  ]", r["find"], r["part_number"], r["description"], f"{r['qty']:g} {r['unit']}", r["location"]]
                for r in k["rows"]]
        rows += [["[  ]", "-", f["part_number"], f"{f['description']} (fixture)", "1", "tooling"] for f in k["fixtures"]]
        y = _table(c, 28, H - 80, [("Pick", 40), ("Find", 40), ("Part number", 150), ("Description", 300),
                                   ("Qty", 70), ("Location", 180)], rows, size=9, lh=15)
        c.drawString(28, max(y - 20, 40), "Picked by ____________   date ________   checked by ____________")
        c.setFont("Helvetica", 7.5)
        c.drawString(28, 18, f"{d.root} rev {d.revision} | assembly {d.id} | {_status(d)}")
        if not approved:
            _watermark(c, W, H, "NOT APPROVED")
        c.showPage()
    c.save()
    return path


# ---------------------------------------------------------------- traveler packet

def traveler_html(d: AssemblyDraft, unit: SerialUnit, shop: ShopConfig | None = None) -> str:
    from .checks import waivers_for_op

    root = d.mbom.items[d.root]
    stale = bool(unit.mbom_sha256 and d.approval_sha256 and unit.mbom_sha256 != d.approval_sha256)
    rows = []
    tot_plan = 0.0
    tot_act = 0.0
    any_act = False
    for o in d.ordered_ops():
        so = unit.ops.get(str(o.seq))
        st = so.status if so else "open"
        plan = o.setup_min + o.run_min(d.mbom)
        tot_plan += plan
        if so and so.actual_min is not None:
            tot_act += so.actual_min
            any_act = True
            time_cell = f"<b>{so.actual_min:g}</b> <span class='muted'>/ {plan:.0f} min</span>"
        else:
            time_cell = f"<span class='sig' style='min-width:44px'></span> <span class='muted'>/ {plan:.0f} min</span>"
        ips = "".join(f"<div>{_e(ip.id)} {_e(ip.characteristic)} <span class='muted'>[{_e(ip.limit_label())}]</span> "
                      f"= <b>{_e((so.values.get(ip.id) if so else '') or '')}</b>"
                      f"{' <span class=stamp>OUT</span>' if so and ip.id in so.out_of_limit else ''}"
                      + ("" if so and so.values.get(ip.id) else " <span class='sig'></span>") + "</div>"
                      for ip in o.inspection)
        wops = "".join(_waiver_html(w) for w in waivers_for_op(d, o.seq))
        sig = f"{_e(so.by)}<br><span class='muted'>{_e((so.at or '')[:16].replace('T', ' '))}</span>" \
            if so and so.by else "<span class='sig'></span>"
        rows.append(f"<tr><td>{o.seq}</td><td><b>{_e(o.title)}</b><br><span class='muted'>"
                    f"{_e(_wc_name(shop, o.work_center_id))}</span>{wops}{ips}</td><td>{time_cell}</td>"
                    f"<td>{_e(st)}</td><td>{sig}</td><td>{_e(so.ncr if so and so.ncr else '')}</td></tr>")
    warn = "<div class='stamp'>SUPERSEDED: built to an earlier approval</div>" if stale else ""
    act_summary = f" &middot; actual {tot_act:g} / {tot_plan:.0f} min" if any_act else f" &middot; planned {tot_plan:.0f} min"
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>Traveler {_e(d.root)} SN {_e(unit.serial)}"
            f"</title><style>{CSS}</style></head><body><div class='page'><div class='hdr'><div><h1>Traveler: "
            f"{_e(root.description or d.root)}</h1><div class='muted'>{_e(d.root)} rev {_e(d.revision)} &middot; "
            f"serial <b>{_e(unit.serial)}</b> &middot; built to approval {_e(unit.mbom_sha256[:12])} &middot; "
            f"{unit.done()}/{len(d.operations)} ops signed{act_summary}</div></div>{warn}</div>"
            f"{_waivers_summary_html(d)}<table><tr><th>Op</th><th>Step and "
            f"checks</th><th>Actual / Plan</th><th>Status</th><th>Signed</th><th>NCR</th></tr>{''.join(rows)}</table>"
            "</div></body></html>")


def traveler_pdf(d: AssemblyDraft, unit: SerialUnit, path: str | Path, shop: ShopConfig | None = None) -> Path:
    from .checks import waivers_for_op

    path = Path(path)
    c, (W, H) = _pdf_canvas(path, f"Traveler {d.root} SN {unit.serial}", shop)
    root = d.mbom.items[d.root]
    tot_plan = sum(o.setup_min + o.run_min(d.mbom) for o in d.ordered_ops())
    tot_act = sum(so.actual_min for so in unit.ops.values() if so.actual_min is not None)
    has_act = any(so.actual_min is not None for so in unit.ops.values())

    def head():
        c.setFont("Helvetica-Bold", 15)
        c.drawString(28, H - 40, f"Traveler: {root.description or d.root}   SN {unit.serial}")
        c.setFont("Helvetica", 9)
        t_str = f"   actual {tot_act:g} / {tot_plan:.0f} min" if has_act else f"   planned {tot_plan:.0f} min"
        c.drawString(28, H - 55, f"{d.root} rev {d.revision}   built to approval {unit.mbom_sha256[:12]}   "
                                 f"{unit.done()}/{len(d.operations)} ops signed{t_str}")
        c.setFont("Helvetica", 7.5)
        c.drawString(28, 18, f"{d.root} rev {d.revision} | SN {unit.serial} | assembly {d.id} | {_status(d)}")

    head()
    y = H - 80
    if d.waivers:
        c.setFont("Helvetica-Bold", 9)
        c.setFillColorRGB(0.71, 0.14, 0.09)
        c.drawString(28, y, "Release gate waivers")
        c.setFillColorRGB(0.1, 0.1, 0.12)
        y = _table(c, 28, y - 13, [("ID", 44), ("Gate", 54), ("Scope", 80), ("Reason", 370), ("Waived by", 120), ("Date", 72)],
                   [[w.id, w.gate, f"op {w.op}" if w.op is not None else (w.ref or "assembly"), w.reason, w.by, w.at[:10]]
                    for w in d.waivers], size=8, lh=12, y_min=140) - 8
    cols = [("Op", 32), ("Step", 250), ("Checks (limit = measured)", 230), ("Actual/Plan", 74), ("Status", 48),
            ("Signed", 112), ("NCR", 40)]
    c.setFont("Helvetica-Bold", 8.5)
    xx = 28
    for name, w in cols:
        c.drawString(xx + 2, y, name)
        xx += w
    y -= 14
    c.setFont("Helvetica", 8.5)
    for o in d.ordered_ops():
        so = unit.ops.get(str(o.seq))
        plan = o.setup_min + o.run_min(d.mbom)
        time_txt = f"{so.actual_min:g} / {plan:.0f}m" if (so and so.actual_min is not None) else f"___ / {plan:.0f}m"
        checks = [f"{ip.id} [{ip.limit_label()}] = {(so.values.get(ip.id) if so else '') or '______'}"
                  for ip in o.inspection] or ["-"]
        wlines = [f"WAIVER {w.id} ({w.gate}): {w.reason} -- {w.by}" for w in waivers_for_op(d, o.seq)]
        step_lines = [o.title[:52]] + [wl[:52] for wl in wlines]
        need = 14 * max(len(step_lines), len(checks))
        if y - need < 34:
            c.showPage()
            head()
            y = H - 80
            c.setFont("Helvetica", 8.5)
        c.drawString(30, y, str(o.seq))
        c.drawString(62, y, step_lines[0])
        if len(step_lines) > 1:
            c.setFillColorRGB(0.71, 0.14, 0.09)
            for k, wl in enumerate(step_lines[1:], start=1):
                c.drawString(62, y - 14 * k, wl)
            c.setFillColorRGB(0.1, 0.1, 0.12)
        for k, ch in enumerate(checks):
            c.drawString(312, y - 14 * k, ch[:46])
        c.drawString(542, y, time_txt[:15])
        c.drawString(616, y, so.status if so else "open")
        c.drawString(664, y, (f"{so.by} {(so.at or '')[:10]}" if so and so.by else "__________")[:24])
        c.drawString(776, y, (so.ncr if so and so.ncr else "")[:8])
        c.setStrokeColorRGB(0.85, 0.86, 0.88)
        c.line(28, y - need + 9, W - 28, y - need + 9)
        y -= need
    c.showPage()
    c.save()
    return path
