"""Draft the hero parts (examples/hero) through the real pipeline stages and write
mock data for the web UI: <out>/<name>/{draft.json, model.glb, drawing.svg,
thumb.png, thumb_dark.png}.

Geometry, routing, the inspection plan and the drawing come from the real stages,
with the part built as the pipeline builds it (pipeline.part_from_meta: the meta's
print tolerances become requirements, its notes go on the sheet). If the drawing
stage fails for a part, the sheet falls back to a hidden-line projection with one
balloon per characteristic, and the draft says so.

Runs on the test machine (web/scripts/jheromock.sh), from the repo root:
    uv run python web/scripts/hero_mock.py web-hero-out
"""

from __future__ import annotations

import json
import math
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERO = ROOT / "examples" / "hero"
sys.path.insert(0, str(HERO))
sys.path.insert(0, str(ROOT / "src"))

PARTS = [
    "robot_elbow_bracket", "gearbox_housing", "quad_motor_mount", "spindle_shaft",
    "sheet_enclosure", "heatsink_block", "pump_hub", "welded_bracket",
]
COLORS = {
    "spindle_shaft": (0.56, 0.61, 0.68), "pump_hub": (0.78, 0.76, 0.72),
    "welded_bracket": (0.56, 0.61, 0.68), "gearbox_housing": (0.76, 0.78, 0.81),
}

INK = "#1b1f24"

# The demo shop knows these material codes; parts whose material it does not
# stock keep the text from the meta file and get the pipeline's question.
SHOP_MATERIAL = {
    "robot_elbow_bracket": "AL6061-T6", "quad_motor_mount": "AL7075-T6", "spindle_shaft": "AS4140",
}
# finishes as the engineer would enter them for the demo shop's routable processes
FINISH = {
    "robot_elbow_bracket": "Clear anodize", "quad_motor_mount": "Black anodize",
}
# the hero draft leaves the lot size open so the review has a question to answer
NO_QTY = {"robot_elbow_bracket"}
LOTS = [5, 10, 20, 25, 40, 50, 100, 200, 250, 500]


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- drawing

def _sample_edge(e):
    from build123d import GeomType
    try:
        line = e.geom_type == GeomType.LINE
    except Exception:  # noqa: BLE001
        line = False
    n = 2 if line else int(min(24, max(4, e.length / 2.0)))
    pts = []
    for i in range(n):
        p = e.position_at(i / (n - 1))
        pts.append((p.X, p.Y))
    return pts


def _project(shape, origin, up):
    """Hidden-line projection. Returns (visible polylines, hidden polylines) in view 2D."""
    vis, hid = shape.project_to_viewport(origin, up, (0, 0, 0))
    return [_sample_edge(e) for e in vis], [_sample_edge(e) for e in hid]


def _bounds(lines):
    xs = [p[0] for ln in lines for p in ln]
    ys = [p[1] for ln in lines for p in ln]
    return min(xs), min(ys), max(xs), max(ys)


VIEWS = {
    # name: (camera direction from the part, up)
    "top": ((0, 0, 1), (0, 1, 0)),
    "front": ((0, -1, 0), (0, 0, 1)),
    "right": ((1, 0, 0), (0, 0, 1)),
    "iso": ((1, -1, 0.8), (0, 0, 1)),
}


def _basis(d, up):
    import numpy as np
    d = np.asarray(d, float); d /= np.linalg.norm(d)
    u = np.asarray(up, float)
    r = np.cross(u, d); r /= np.linalg.norm(r)
    u = np.cross(d, r)
    return r, u


def draw_sheet(shape, part, geo, plan, path: Path):
    import numpy as np
    bb = shape.bounding_box()
    c = bb.center()
    shape = shape.translate((-c.X, -c.Y, -c.Z))
    verts = np.array([[v.X, v.Y, v.Z] for v in shape.vertices()])
    if verts.size == 0:
        verts = np.zeros((1, 3), dtype=float)
    feats = {f.id: f for f in geo.features}

    proj = {}
    for name, (d, up) in VIEWS.items():
        dist = 1000.0
        origin = tuple(np.asarray(d, float) / np.linalg.norm(d) * dist)
        vis, hid = _project(shape, origin, up)
        if not vis:
            continue
        # match the HLR 2D frame to our own basis (sign of each axis), so feature
        # locations can be placed on the view
        r, u = _basis(d, up)
        mine = np.stack([verts @ r, verts @ u], axis=1) if len(verts) > 1 else np.zeros((1, 2), dtype=float)
        x0, y0, x1, y1 = _bounds(vis)
        if len(verts) > 1:
            sx = 1 if abs(mine[:, 0].min() - x0) + abs(mine[:, 0].max() - x1) <= abs(-mine[:, 0].max() - x0) + abs(-mine[:, 0].min() - x1) else -1
            sy = 1 if abs(mine[:, 1].min() - y0) + abs(mine[:, 1].max() - y1) <= abs(-mine[:, 1].max() - y0) + abs(-mine[:, 1].min() - y1) else -1
        else:
            sx, sy = 1, 1
        proj[name] = dict(vis=vis, hid=hid, box=(x0, y0, x1, y1), r=r * sx, u=u * sy)

    # layout: top-left = top view above front, right view beside front, iso top-right
    W, H = 420.0, 297.0
    if not proj:
        path.write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W:g} {H:g}" width="{W:g}mm" height="{H:g}mm">'
            f'<rect x="0" y="0" width="{W:g}" height="{H:g}" fill="#fff"/></svg>',
            encoding="utf-8",
        )
        return [], [], 1.0, 0
    area = (14, 14, 406, 248)  # x0, y0, x1, y1 usable above the title block
    sz = {k: (max(1e-6, v["box"][2] - v["box"][0]), max(1e-6, v["box"][3] - v["box"][1])) for k, v in proj.items()}
    fw, fh = sz.get("front", (1, 1))
    tw, th = sz.get("top", (1, 1))
    rw, rh = sz.get("right", (1, 1))
    gap = 28.0  # room for the balloon ring between views
    need_w = max(fw, tw, 1e-6) + max(rw, 1e-6) + gap * 3
    need_h = max(th + fh, 1e-6) + gap * 3
    # the orthographic views get the sheet; the iso takes whichever corner is left
    scale = min((area[2] - area[0]) / need_w, (area[3] - area[1]) / need_h)
    nice = [5, 4, 3, 2.5, 2, 1.5, 1, 0.75, 0.5, 0.4, 0.3, 0.25, 0.2, 0.15, 0.1]
    scale = next((s for s in nice if s <= scale), scale)

    left = area[0] + gap
    col_w = max(fw, tw) * scale
    front_bot = area[1] + gap * 1.6 + th * scale + fh * scale
    places = {
        "top": (left + col_w / 2, area[1] + gap * 0.6 + th * scale / 2),
        "front": (left + col_w / 2, front_bot - fh * scale / 2),
        "right": (left + col_w + gap + rw * scale / 2, front_bot - fh * scale / 2),
    }
    raw_iso_w, raw_iso_h = sz.get("iso", (1.0, 1.0))
    iso_w, iso_h = max(1e-6, raw_iso_w), max(1e-6, raw_iso_h)
    rooms = [
        (left + col_w + gap * 1.5, area[1] + 4, area[2] - 6, area[1] + gap * 1.6 + th * scale - 8),  # top right
        (left + col_w + gap * 1.5 + rw * scale + gap, area[1] + 4, area[2] - 6, area[3] - 6),  # right column
        (area[0] + gap, front_bot + gap * 1.2, area[2] - 6, area[3] - 4),  # below the front view
    ]

    def fit(room):
        w, h = max(1e-6, room[2] - room[0]), max(1e-6, room[3] - room[1])
        return min(w / iso_w, h / iso_h, scale * 1.1) if w > 30 and h > 30 else 0.0

    iso_room = max(rooms, key=fit)
    iso_s = fit(iso_room) or scale * 0.5
    places["iso"] = ((iso_room[0] + iso_room[2]) / 2, (iso_room[1] + iso_room[3]) / 2)

    def to_sheet(view, x, y, s=None):
        s = s or (iso_s if view == "iso" else scale)
        bx0, by0, bx1, by1 = proj[view]["box"]
        cx, cy = places[view]
        return cx + (x - (bx0 + bx1) / 2) * s, cy - (y - (by0 + by1) / 2) * s

    out = []
    for view, p in proj.items():
        out.append(f'<g class="view" data-view="{view}">')
        for ln in p["hid"]:
            if view == "iso":
                continue
            pts = " ".join(f"{a:.1f},{b:.1f}" for a, b in (to_sheet(view, *q) for q in ln))
            out.append(f'<polyline points="{pts}" class="hid" stroke="{INK}" stroke-width="0.18" stroke-dasharray="1.6 0.9" fill="none"/>')
        for ln in p["vis"]:
            pts = " ".join(f"{a:.1f},{b:.1f}" for a, b in (to_sheet(view, *q) for q in ln))
            out.append(f'<polyline points="{pts}" class="vis" stroke="{INK}" stroke-width="{0.3 if view == "iso" else 0.42}" fill="none" stroke-linejoin="round"/>')
        x0, y0, x1, y1 = p["box"]
        s = iso_s if view == "iso" else scale
        lx, ly = to_sheet(view, (x0 + x1) / 2, y0)
        out.append(f'<text x="{lx:.1f}" y="{ly + 9:.1f}" font-size="3.6" text-anchor="middle" font-weight="600" letter-spacing="0.6">{view.upper()}</text>')
        out.append("</g>")

    # overall size dimensions on the front and top views
    def dim_h(view, y_side, label):
        x0, y0, x1, y1 = proj[view]["box"]
        a = to_sheet(view, x0, y1 if y_side == "top" else y0)
        b = to_sheet(view, x1, y1 if y_side == "top" else y0)
        yy = a[1] - 8 if y_side == "top" else a[1] + 14
        return (f'<g class="dim"><line x1="{a[0]:.2f}" y1="{a[1]:.2f}" x2="{a[0]:.2f}" y2="{yy:.2f}" stroke="{INK}" stroke-width="0.15"/>'
                f'<line x1="{b[0]:.2f}" y1="{b[1]:.2f}" x2="{b[0]:.2f}" y2="{yy:.2f}" stroke="{INK}" stroke-width="0.15"/>'
                f'<line x1="{a[0]:.2f}" y1="{yy:.2f}" x2="{b[0]:.2f}" y2="{yy:.2f}" stroke="{INK}" stroke-width="0.15" marker-start="url(#arr)" marker-end="url(#arr)"/>'
                f'<text x="{(a[0] + b[0]) / 2:.2f}" y="{yy - 1.2:.2f}" font-size="3.2" text-anchor="middle">{label}</text></g>')

    def dim_v(view, label):
        x0, y0, x1, y1 = proj[view]["box"]
        a = to_sheet(view, x1, y1)
        b = to_sheet(view, x1, y0)
        xx = a[0] + 8
        my = (a[1] + b[1]) / 2
        return (f'<g class="dim"><line x1="{a[0]:.2f}" y1="{a[1]:.2f}" x2="{xx:.2f}" y2="{a[1]:.2f}" stroke="{INK}" stroke-width="0.15"/>'
                f'<line x1="{b[0]:.2f}" y1="{b[1]:.2f}" x2="{xx:.2f}" y2="{b[1]:.2f}" stroke="{INK}" stroke-width="0.15"/>'
                f'<line x1="{xx:.2f}" y1="{a[1]:.2f}" x2="{xx:.2f}" y2="{b[1]:.2f}" stroke="{INK}" stroke-width="0.15" marker-start="url(#arr)" marker-end="url(#arr)"/>'
                f'<text x="{xx + 1.6:.2f}" y="{my:.2f}" font-size="3.2" text-anchor="middle" transform="rotate(-90 {xx + 1.6:.2f} {my:.2f})">{label}</text></g>')

    size = (bb.size.X, bb.size.Y, bb.size.Z)
    if "front" in proj:
        out.append(dim_h("front", "bottom", f"{size[0]:.2f}"))
        out.append(dim_v("front", f"{size[2]:.2f}"))
    if "top" in proj:
        out.append(dim_v("top", f"{size[1]:.2f}"))

    # balloons: one per characteristic, at its feature's location in the view
    # that looks along the feature's access axis
    # balloons are laid out around each view in angle order so leaders do not cross
    dims = []
    view_for_axis = {"z": "top", "y": "front", "x": "right"}
    per_view: dict[str, list] = {}
    placed_balloons = 0
    for n, ch in enumerate(plan.characteristics, start=1):
        f = feats.get(ch.feature_id) if ch.feature_id else None
        view = "front"
        if f is not None and f.axis is not None:
            a = (abs(f.axis.x), abs(f.axis.y), abs(f.axis.z))
            view = view_for_axis["xyz"[a.index(max(a))]]
        if view not in proj:
            view = next((k for k in proj if k != "iso"), next(iter(proj), None))
        if view is None:
            continue
        p = proj[view]
        x0, y0, x1, y1 = p["box"]
        if f is not None and f.location is not None:
            loc = np.array([f.location.x - c.X, f.location.y - c.Y, f.location.z - c.Z])
            ax, ay = float(loc @ p["r"]), float(loc @ p["u"])
            ax, ay = min(max(ax, x0), x1), min(max(ay, y0), y1)
        else:
            ax, ay = x1, (y0 + y1) / 2
        sx, sy = to_sheet(view, ax, ay)
        per_view.setdefault(view, []).append((n, ch, sx, sy))
        dims.append({"characteristic_id": ch.id, "view": view, "text": ch.description, "balloon": n})
        placed_balloons += 1

    R = 3.4
    for view, items in per_view.items():
        x0, y0, x1, y1 = proj[view]["box"]
        (ax0, ay0), (ax1, ay1) = to_sheet(view, x0, y1), to_sheet(view, x1, y0)
        m = 9.0
        rx0, ry0, rx1, ry1 = ax0 - m, ay0 - m, ax1 + m, ay1 + m
        w, h = rx1 - rx0, ry1 - ry0
        P = 2 * (w + h)
        cx, cy = (rx0 + rx1) / 2, (ry0 + ry1) / 2

        def ring_t(px, py):
            dx, dy = px - cx, py - cy
            if abs(dx) < 1e-9 and abs(dy) < 1e-9:
                dx = 1.0
            k = min(w / 2 / abs(dx) if dx else math.inf, h / 2 / abs(dy) if dy else math.inf)
            qx, qy = cx + dx * k, cy + dy * k
            if abs(qy - ry0) < 1e-6:
                return qx - rx0
            if abs(qx - rx1) < 1e-6:
                return w + (qy - ry0)
            if abs(qy - ry1) < 1e-6:
                return w + h + (rx1 - qx)
            return 2 * w + h + (ry1 - qy)

        def ring_xy(t):
            t %= P
            if t < w:
                return rx0 + t, ry0
            if t < w + h:
                return rx1, ry0 + (t - w)
            if t < 2 * w + h:
                return rx1 - (t - w - h), ry1
            return rx0, ry1 - (t - 2 * w - h)

        ts = sorted(((ring_t(sx, sy), n, ch, sx, sy) for n, ch, sx, sy in items), key=lambda r: r[0])
        d = min(2 * R + 1.4, P / max(1, len(ts)))
        pos = [t for t, *_ in ts]
        for _ in range(60):  # relax: keep at least d apart, in order around the ring
            for i in range(1, len(pos)):
                if pos[i] - pos[i - 1] < d:
                    pos[i] = pos[i - 1] + d
            over = pos[-1] - (pos[0] + P - d) if len(pos) > 1 else 0
            if over <= 0:
                break
            pos = [q - over * (i + 1) / len(pos) for i, q in enumerate(pos)]
        for (t, n, ch, sx, sy), pt in zip(ts, pos):
            bx, by = ring_xy(pt)
            bx = min(max(bx, area[0] + R + 1), area[2] - R - 1)
            by = min(max(by, area[1] + R + 1), area[3] - R)
            crit = ' data-critical="1"' if ch.critical else ""
            out.append(
                f'<g class="balloon" data-balloon="{n}" data-characteristic-id="{ch.id}"{crit}>'
                f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{bx:.1f}" y2="{by:.1f}" stroke="{INK}" stroke-width="0.2"/>'
                f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="0.55" fill="{INK}"/>'
                f'<circle cx="{bx:.1f}" cy="{by:.1f}" r="{R}" fill="#fff" stroke="{INK}" stroke-width="0.32"/>'
                f'<text x="{bx:.1f}" y="{by + 1.2:.1f}" font-size="{3.4 if n < 100 else 2.7}" text-anchor="middle">{n}</text></g>')

    def tb(x, y, w, h, label, value, size=4.0):
        value = (value or "—").replace("&", "&amp;").replace("<", "&lt;")
        return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" stroke="{INK}" stroke-width="0.35" fill="none"/>'
                f'<text x="{x + 1.5}" y="{y + 3}" font-size="2.2" fill="#555">{label}</text>'
                f'<text x="{x + 1.5}" y="{y + h - 2}" font-size="{size}">{value}</text>')

    desc = part.description.upper()
    if len(desc) > 58:
        desc = desc[:56] + "…"
    mat = part.material or "—"
    if len(mat) > 26:
        mat = mat[:25] + "…"
    title = "".join([
        tb(250, 254, 160, 12, "TITLE", desc, 3.6),
        tb(250, 266, 60, 10, "PART NUMBER", part.part_number),
        tb(310, 266, 20, 10, "REV", part.revision),
        tb(330, 266, 80, 10, "MATERIAL", mat, 3.0),
        tb(250, 276, 40, 10, "SCALE", f"{scale:g}:1"),
        tb(290, 276, 30, 10, "SHEET", "A3"),
        tb(320, 276, 90, 10, "UNLESS NOTED", "mm, ±0.10, angles ±0.5°", 3.2),
    ])
    notes = (f'<text x="20" y="262" font-size="3.5" font-weight="600">NOTES</text>'
             f'<text x="20" y="268" font-size="3.2">1. Break sharp edges 0.2 max.</text>'
             f'<text x="20" y="273" font-size="3.2">2. Ballooned characteristics per inspection plan ({len(dims)}).</text>'
             f'<text x="20" y="278" font-size="3.2">3. Third-angle projection.</text>')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W:g} {H:g}" width="{W:g}mm" height="{H:g}mm" '
           f'font-family="Helvetica, Arial, sans-serif" fill="{INK}">'
           f'<defs><marker id="arr" viewBox="0 0 6 4" refX="5.6" refY="2" markerWidth="6" markerHeight="4" orient="auto-start-reverse">'
           f'<path d="M0,0 L6,2 L0,4 Z" fill="{INK}"/></marker></defs>'
           f'<rect x="0" y="0" width="{W:g}" height="{H:g}" fill="#fff"/>'
           f'<rect x="10" y="10" width="400" height="277" stroke="{INK}" stroke-width="0.7" fill="none"/>'
           + "".join(out) + notes + title + "</svg>")
    path.write_text(svg, encoding="utf-8")
    return dims, [v for v in ("top", "front", "right", "iso") if v in proj], scale, placed_balloons


# ---------------------------------------------------------------- main

def main() -> int:
    import importlib

    from mfgr.api.service import lint_drawing
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.drawing import draft_drawing
    from mfgr.model import Confidence, Draft, DraftStatus, Drawing
    from mfgr.pipeline import part_from_meta
    from mfgr.routing import draft_routing
    from mfgr.shopconf.store import seed_shop
    from _common import save
    from render import render

    out = Path(sys.argv[1] if len(sys.argv) > 1 else "web-hero-out").resolve()
    out.mkdir(parents=True, exist_ok=True)
    steps = out / "_step"
    steps.mkdir(exist_ok=True)
    raw_only = [s.strip() for s in sys.argv[2].split(",") if s.strip()] if len(sys.argv) > 2 else PARTS
    unknown_parts = [p for p in raw_only if p not in PARTS]
    if unknown_parts:
        log(f"ERROR unknown part(s): {', '.join(unknown_parts)}. Valid parts: {', '.join(PARTS)}")
        return 2
    only = raw_only
    # the shop the mock's Shop page shows (web/src/mock/shopSeed.ts is generated from the same
    # seed by web/scripts/shop_seed.py): the configured sample shop, with its outside-finish
    # suppliers, lead times and costs and its fixture rules, so the drafts don't ask for them
    shop = seed_shop(sample=True)
    # synthetic shop history for that shop, so times carry calibrated
    # estimates (history model, nearest past part, P10-P90) next to physics
    from mfgr.routing import Calibrator
    from mfgr.routing.synthetic import synthetic_history
    t = time.time()
    cal = Calibrator(synthetic_history(shop, n_parts=400, seed=1))
    log(f"history model fitted in {time.time() - t:.1f} s")
    summary = {}
    failures = 0
    for name in [p for p in PARTS if p in only]:
        t0 = time.time()
        try:
            meta = json.loads((HERO / f"{name}.meta.json").read_text())
            mod = importlib.import_module(name)
            shape = mod.build()
            step = save(shape, name, steps)
            d = out / name
            d.mkdir(exist_ok=True)
            qty = None if name in NO_QTY else meta.get("quantity")
            part = part_from_meta(meta, str(step)).model_copy(update={
                "material": SHOP_MATERIAL.get(name, meta.get("material")),
                "finish": FINISH.get(name, meta.get("finish")), "quantity": qty,
                "step_path": f"out/_step/{name}.step"})
            t = time.time()
            geo = analyze(str(step), str(d))
            t_geo = time.time() - t
            glb_exists = (d / "model.glb").is_file()
            geo = geo.model_copy(update={
                "glb_path": f"out/{name}/model.glb" if glb_exists else None,
                "source_file": f"{name}.step",
            })
            t = time.time()
            routing = draft_routing(part, geo, shop, cal)
            plan = draft_plan(part, geo, routing)
            t_plan = time.time() - t
            t = time.time()
            scale = None
            try:
                real = draft_drawing(part, str(step), geo, plan, str(steps / f"{name}-drawing"), notes=part.notes)
                (d / "drawing.svg").write_bytes(Path(real.svg_path).read_bytes())
                pdf_rel = None
                if getattr(real, "pdf_path", None) and Path(real.pdf_path).is_file():
                    (d / "drawing.pdf").write_bytes(Path(real.pdf_path).read_bytes())
                    pdf_rel = f"out/{name}/drawing.pdf"
                dxf_rel = None
                if getattr(real, "dxf_path", None) and Path(real.dxf_path).is_file():
                    (d / "drawing.dxf").write_bytes(Path(real.dxf_path).read_bytes())
                    dxf_rel = f"out/{name}/drawing.dxf"
                drawing = real.model_copy(update={
                    "svg_path": f"out/{name}/drawing.svg",
                    "pdf_path": pdf_rel,
                    "dxf_path": dxf_rel,
                })
                views = drawing.views
            except Exception as e:  # noqa: BLE001
                log(f"  drawing stage failed for {name}: {e}; using the projection sheet")
                traceback.print_exc()
                placed_balloons = 0
                try:
                    dims, views, scale, placed_balloons = draw_sheet(shape, part, geo, plan, d / "drawing.svg")
                    dconf = Confidence(score=0.3, ready=False,
                                       reasons=[f"Drawing stage failed ({type(e).__name__}); sheet is a projection."])
                except Exception as e2:  # noqa: BLE001
                    log(f"  projection failed for {name}: {e2}")
                    (d / "drawing.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 297"><rect width="420" height="297" fill="#fff"/></svg>')
                    dims, views, scale, placed_balloons = [], [], 1, 0
                    dconf = Confidence(score=0.0, ready=False, reasons=["Drawing failed; sheet is empty."])
                drawing = Drawing(
                    part_number=part.part_number, revision=part.revision, sheet="A3", views=views,
                    dimensions=dims, svg_path=f"out/{name}/drawing.svg", pdf_path=None,
                    dxf_path=None,
                    checks={"all_characteristics_dimensioned": placed_balloons == len(plan.characteristics) and placed_balloons > 0},
                    confidence=dconf,
                )
            t_draw = time.time() - t
            draft = Draft(id=name, part=part, geometry=geo, routing=routing, inspection=plan,
                          drawing=drawing, status=DraftStatus.drafted)
            # the checker gate on this sheet, as the API computes it (0 critical, 0 major, <=2 minor)
            checker = lint_drawing(draft.model_copy(update={"drawing": drawing.model_copy(
                update={"svg_path": str(d / "drawing.svg")})}))
            checker = {**checker, "linted_svg": drawing.svg_path}
            data = json.loads(draft.model_dump_json())
            data["drawing_checker"] = checker
            (d / "draft.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
            if name in NO_QTY:
                # the same part re-drafted with common lot sizes, for answering the lot question
                red = {}
                for q in LOTS:
                    p2 = part.model_copy(update={"quantity": q})
                    r2 = draft_routing(p2, geo, shop, cal)
                    red[str(q)] = {"routing": r2.model_dump(), "inspection": draft_plan(p2, geo, r2).model_dump()}
                (d / "redraft.json").write_text(json.dumps(red, separators=(",", ":")), encoding="utf-8")
            # thumbnails, transparent background
            rs = shape
            for axis, angle in getattr(mod, "RENDER_ROTATE", []):
                rs = rs.rotate(axis, angle)
            render(rs, d / "thumb.png", view=getattr(mod, "VIEW", (1, -1.3, 1)), size=(520, 390), ss=2,
                   color=COLORS.get(name, (0.80, 0.83, 0.87)), dark_variant=d / "thumb_dark.png")
            for junk in d.glob("*.json"):
                if junk.name not in ("draft.json", "redraft.json"):
                    junk.unlink()
            glb_path = d / "model.glb"
            info = {
                "faces": geo.face_count, "features": len(geo.features), "ops": len(routing.operations),
                "chars": len(plan.characteristics),
                "flagged_ops": sum(not o.confidence.ready for o in routing.operations),
                "flagged_chars": sum(not c.confidence.ready for c in plan.characteristics),
                "ready_chars": sum(c.confidence.ready for c in plan.characteristics),
                "drawing_ready": drawing.confidence.ready,
                "drawing_checks_failed": sorted(k for k, v in drawing.checks.items() if not v),
                "drawing_checker": checker,
                "questions": len(routing.questions), "views": views, "scale": scale,
                "glb_kb": round(glb_path.stat().st_size / 1024) if glb_path.is_file() else 0,
                "s": {"geometry": round(t_geo, 2), "routing+plan": round(t_plan, 2), "drawing": round(t_draw, 2),
                      "total": round(time.time() - t0, 1)},
            }
            summary[name] = info
            log(f"OK   {name}: {json.dumps(info)}")
        except Exception:  # noqa: BLE001
            failures += 1
            log(f"FAIL {name}\n{traceback.format_exc()}")
    (out / "summary.json").write_text(json.dumps(summary, indent=1))
    log(f"SUMMARY {len(summary)}/{len(only)}")
    return 1 if (failures or len(summary) < len(only)) else 0


if __name__ == "__main__":
    raise SystemExit(main())
