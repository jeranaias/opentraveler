"""A small hidden-surface renderer for assembly pictures (numpy, painter's algorithm): shaded
faces plus feature edges, in an isometric view. One scene list feeds three outputs: sheet
primitives (the assembly drawing), SVG (HTML booklets) and reportlab (PDF booklets).

Edges are drawn with the face they belong to, so a nearer face drawn later hides them:
hidden lines disappear without a separate visibility pass.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass, field

import numpy as np

from .mesh import Mesh, decimate

#: camera direction (from the object toward the eye), screen right and up: a classic isometric
VIEW_DIR = np.array([1.0, -1.0, 1.0]) / math.sqrt(3)
RIGHT = np.array([1.0, 1.0, 0.0]) / math.sqrt(2)
UP = np.cross(VIEW_DIR, RIGHT)
LIGHT = np.array([0.45, -0.25, 0.85]) / np.linalg.norm([0.45, -0.25, 0.85])
FEATURE_DEG = 28.0


@dataclass
class Style:
    rgb: tuple[float, float, float] = (0.86, 0.87, 0.89)
    edge: tuple[float, float, float] = (0.12, 0.12, 0.14)
    edge_w: float = 0.18  # mm on the sheet / px-ish in SVG units
    alpha: float = 1.0
    shade: bool = True


@dataclass
class Body:
    mesh: Mesh  # already in the product frame
    style: Style = field(default_factory=Style)
    key: str = ""  # instance id (for balloons)


@dataclass
class Item2D:
    kind: str  # "tri" | "edge"
    pts: list[tuple[float, float]]
    rgb: tuple[float, float, float]
    depth: float
    width: float = 0.0
    alpha: float = 1.0


def feature_edges(m: Mesh) -> list[tuple[int, int, int]]:
    """(face, v0, v1) for edges on the boundary or between faces meeting at a sharp angle."""
    if len(m.f) == 0:
        return []
    fn = np.cross(m.v[m.f[:, 1]] - m.v[m.f[:, 0]], m.v[m.f[:, 2]] - m.v[m.f[:, 0]])
    ln = np.linalg.norm(fn, axis=1, keepdims=True)
    fn = fn / np.where(ln == 0, 1, ln)
    edges: dict[tuple[int, int], list[int]] = {}
    for fi, (a, b, c) in enumerate(m.f.tolist()):
        for u, v in ((a, b), (b, c), (c, a)):
            edges.setdefault((min(u, v), max(u, v)), []).append(fi)
    cos_t = math.cos(math.radians(FEATURE_DEG))
    out = []
    for (u, v), fs in edges.items():
        if len(fs) == 1:
            out.append((fs[0], u, v))
        elif len(fs) == 2 and float(fn[fs[0]] @ fn[fs[1]]) < cos_t:
            out.append((fs[0], u, v))
            out.append((fs[1], u, v))
    return out


def camera_basis(view_dir: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Orthonormal ``(view_dir, right, up)`` camera frame (world +Z up); defaults to isometric."""
    if view_dir is None:
        return VIEW_DIR, RIGHT, UP
    v = np.asarray(view_dir, dtype=float)
    n = float(np.linalg.norm(v))
    if n < 1e-9:
        return VIEW_DIR, RIGHT, UP
    v = v / n
    z = np.array([0.0, 0.0, 1.0])
    if abs(float(v @ z)) > 0.98:
        z = np.array([0.0, 1.0, 0.0])
    r = np.cross(z, v)
    r = r / float(np.linalg.norm(r))
    u = np.cross(v, r)
    return v, r, u


def project_pts(p: np.ndarray, view_dir: np.ndarray | None = None) -> np.ndarray:
    _, right, up = camera_basis(view_dir)
    return np.stack([p @ right, p @ up], axis=-1)


def _subdivide(tri: np.ndarray, idx: np.ndarray, lmax: float, cap: int = 6000) -> tuple[np.ndarray, np.ndarray]:
    """Bisect the longest edge of every triangle longer than ``lmax`` until none is, so the
    painter's sort by centroid holds between a big face and a small part beside it."""
    out, ids = tri, idx
    for _ in range(14):
        el = np.linalg.norm(out - np.roll(out, -1, axis=1), axis=2)  # edge k: vertex k -> k+1
        big = el.max(axis=1) > lmax
        if not big.any() or len(out) + int(big.sum()) > cap:
            break
        t, ti = out[big], ids[big]
        k = el[big].argmax(axis=1)
        r = np.arange(len(t))
        a, b, c = t[r, k], t[r, (k + 1) % 3], t[r, (k + 2) % 3]
        mid = (a + b) / 2
        out = np.concatenate([out[~big], np.stack([a, mid, c], 1), np.stack([mid, b, c], 1)])
        ids = np.concatenate([ids[~big], ti, ti])
    return out, ids


def _zbuffer(tris2: np.ndarray, depth3: np.ndarray, lo: np.ndarray, px: float, shape: tuple[int, int],
             owner: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Nearest depth per pixel (larger == nearer) of the given triangles (projected corners
    ``tris2`` (n, 3, 2) and per-corner depths ``depth3`` (n, 3)), and which body owns each
    pixel (``owner`` per triangle; -1 == background)."""
    H, W = shape
    buf = np.full((H, W), -np.inf)
    ids = np.full((H, W), -1, dtype=np.int64)
    P = (tris2 - lo) / px
    own = owner if owner is not None else np.zeros(len(P), dtype=np.int64)
    for t, dz, oi in zip(P, depth3, own):
        x0, y0 = np.floor(t.min(axis=0)).astype(int)
        x1, y1 = np.ceil(t.max(axis=0)).astype(int)
        x0, y0 = max(x0, 0), max(y0, 0)
        x1, y1 = min(x1, W - 1), min(y1, H - 1)
        if x1 < x0 or y1 < y0:
            continue
        xs, ys = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        (ax, ay), (bx, by), (cx, cy) = t
        den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(den) < 1e-12:
            continue
        w0 = ((by - cy) * (xs - cx) + (cx - bx) * (ys - cy)) / den
        w1 = ((cy - ay) * (xs - cx) + (ax - cx) * (ys - cy)) / den
        w2 = 1 - w0 - w1
        inside = (w0 >= -1e-3) & (w1 >= -1e-3) & (w2 >= -1e-3)
        if not inside.any():
            continue
        z = np.where(inside, w0 * dz[0] + w1 * dz[1] + w2 * dz[2], -np.inf)
        sub = buf[y0:y1 + 1, x0:x1 + 1]
        win = z > sub
        sub[win] = z[win]
        ids[y0:y1 + 1, x0:x1 + 1][win] = oi
    return buf, ids


#: after render(): body index -> a visible point (view units) to hang a balloon or label on
LAST_ANCHORS: dict[int, tuple[float, float]] = {}


def render(bodies: list[Body], max_faces_per_body: int = 2500, resolution: int = 1400,
           anchors: dict | None = None, view_dir: np.ndarray | None = None) -> list[Item2D]:
    """Faces sorted far to near (painter's), then only the visible parts of the feature and
    silhouette edges, tested against a depth buffer of every face. View units are model mm."""
    vdir, right, up = camera_basis(view_dir)
    # key light slightly above and right of the camera so the builder's side is always well lit
    light = (0.55 * vdir + 0.25 * right + 0.80 * up) if view_dir is not None else LIGHT
    light = light / max(float(np.linalg.norm(light)), 1e-9)

    def _proj(pts: np.ndarray) -> np.ndarray:
        return np.stack([pts @ right, pts @ up], axis=-1)

    faces: list[Item2D] = []
    meshes = [(bi, b, decimate(b.mesh, max_faces_per_body)) for bi, b in enumerate(bodies)]
    meshes = [(bi, b, m) for bi, b, m in meshes if len(m.f)]
    if not meshes:
        return []
    all_t2, all_dz, all_own, segs, seg_style = [], [], [], [], []
    allv = np.vstack([m.v for _, _, m in meshes])
    lmax = max(float(np.max(allv.max(axis=0) - allv.min(axis=0))) / 14.0, 1e-6)
    cap = max(300, 20000 // len(meshes))
    for bi, b, m in meshes:
        tri = m.v[m.f]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        ln = np.linalg.norm(n, axis=1, keepdims=True)
        n = n / np.where(ln == 0, 1, ln)
        facing = n @ vdir
        two_sided = b.style.alpha < 1.0
        k = (0.62 + 0.38 * np.abs(n @ light)) if b.style.shade else np.ones(len(tri))
        rgb = np.minimum(1.0, np.outer(k, np.asarray(b.style.rgb)))
        p2 = _proj(tri)
        dz = tri @ vdir
        area = np.abs((p2[:, 1, 0] - p2[:, 0, 0]) * (p2[:, 2, 1] - p2[:, 0, 1])
                      - (p2[:, 2, 0] - p2[:, 0, 0]) * (p2[:, 1, 1] - p2[:, 0, 1]))
        show = (area > 1e-9) & ((facing >= -1e-6) | two_sided)
        sel = np.nonzero(show)[0]
        sub, sid = _subdivide(tri[sel], sel, lmax, cap=max(cap, len(sel)))
        sp2, sdz = _proj(sub), (sub @ vdir).mean(axis=1)
        for q, dd, fi in zip(sp2.tolist(), sdz.tolist(), sid.tolist()):
            faces.append(Item2D("tri", [tuple(x) for x in q], tuple(rgb[fi]), dd, alpha=b.style.alpha))
        if b.style.alpha >= 1.0:  # see-through bodies hide nothing
            all_t2.append(p2[area > 1e-9])
            all_dz.append(dz[area > 1e-9])
            all_own.append(np.full(int((area > 1e-9).sum()), bi, dtype=np.int64))
        # feature edges, plus silhouettes (an edge between a front and a back face)
        edges: dict[tuple[int, int], list[int]] = {}
        for fi, (a, bb, c) in enumerate(m.f.tolist()):
            for u, v in ((a, bb), (bb, c), (c, a)):
                edges.setdefault((min(u, v), max(u, v)), []).append(fi)
        feat = {(u, v) for _, u, v in feature_edges(m)}
        for (u, v), fs in edges.items():
            sil = len(fs) == 2 and (facing[fs[0]] >= 0) != (facing[fs[1]] >= 0)
            front = any(facing[f] >= -1e-6 for f in fs) or two_sided
            if ((u, v) in feat and front) or sil:
                segs.append((m.v[u], m.v[v]))
                seg_style.append(b.style)
    faces.sort(key=lambda it: it.depth)
    t2 = np.concatenate(all_t2) if all_t2 else np.zeros((0, 3, 2))
    d3 = np.concatenate(all_dz) if all_dz else np.zeros((0, 3))
    pts = np.concatenate([t2.reshape(-1, 2)] + [_proj(np.asarray(s_)) for s_ in segs[:1]]) if len(t2) else \
        np.zeros((1, 2))
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    span = float(max(hi - lo)) or 1.0
    px = span / resolution
    lo = lo - 2 * px
    shape = (int((hi[1] - lo[1]) / px) + 4, int((hi[0] - lo[0]) / px) + 4)
    own = np.concatenate(all_own) if all_own else np.zeros(0, dtype=np.int64)
    buf, idbuf = _zbuffer(t2, d3, lo, px, shape, own)
    if anchors is not None:
        # a balloon anchor per body: the visible pixel nearest the centre of its visible pixels
        anchors.clear()
        ys, xs = np.nonzero(idbuf >= 0)
        if len(ys):
            ids = idbuf[ys, xs]
            for bi in np.unique(ids).tolist():
                sel = ids == bi
                bx, by = xs[sel], ys[sel]
                # stay off the body's edge: prefer pixels whose 4 neighbours are the body too
                inner = (idbuf[np.clip(by + 1, 0, shape[0] - 1), bx] == bi) & \
                    (idbuf[np.clip(by - 1, 0, shape[0] - 1), bx] == bi) & \
                    (idbuf[by, np.clip(bx + 1, 0, shape[1] - 1)] == bi) & \
                    (idbuf[by, np.clip(bx - 1, 0, shape[1] - 1)] == bi)
                if inner.any():
                    bx, by = bx[inner], by[inner]
                mx, my = bx.mean(), by.mean()
                k = int(np.argmin((bx - mx) ** 2 + (by - my) ** 2))
                anchors[bi] = (lo[0] + (bx[k] + 0.5) * px, lo[1] + (by[k] + 0.5) * px)
    dspan = float(d3.max() - d3.min()) if len(d3) else 1.0
    eps = max(2.5 * px, 0.004 * dspan)
    edges_out: list[Item2D] = []
    for (a, c), st in zip(segs, seg_style):
        pa, pc = _proj(a), _proj(c)
        L = float(np.linalg.norm(pc - pa))
        n = max(2, int(L / px) + 1)
        t = np.linspace(0.0, 1.0, n)
        q2 = pa + (pc - pa) * t[:, None]
        qd = float(a @ vdir) + (float(c @ vdir) - float(a @ vdir)) * t
        ix = np.clip(((q2[:, 0] - lo[0]) / px).astype(int), 0, shape[1] - 1)
        iy = np.clip(((q2[:, 1] - lo[1]) / px).astype(int), 0, shape[0] - 1)
        # a sample is visible when nothing in its pixel (or a neighbour: edges sit on borders) is nearer
        near = buf[iy, ix]
        for ddx, ddy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            near = np.minimum(near, buf[np.clip(iy + ddy, 0, shape[0] - 1), np.clip(ix + ddx, 0, shape[1] - 1)])
        vis = qd >= near - eps
        # runs of visible samples become segments
        k = 0
        while k < n:
            if not vis[k]:
                k += 1
                continue
            j = k
            while j + 1 < n and vis[j + 1]:
                j += 1
            if j > k:
                edges_out.append(Item2D("edge", [tuple(q2[k]), tuple(q2[j])], st.edge, 1e9, width=st.edge_w,
                                        alpha=st.alpha))
            k = j + 1
    return faces + edges_out


def extent(items: list[Item2D]) -> tuple[float, float, float, float]:
    if not items:
        return (0.0, 0.0, 1.0, 1.0)
    xs = [p[0] for it in items for p in it.pts]
    ys = [p[1] for it in items for p in it.pts]
    return (min(xs), min(ys), max(xs), max(ys))


def fit(items: list[Item2D], box: tuple[float, float, float, float],
        margin: float = 0.0) -> tuple[float, float, float]:
    """(scale, dx, dy) mapping view units into box (x0, y0, x1, y1), centred."""
    x0, y0, x1, y1 = extent(items)
    w, h = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
    bw, bh = box[2] - box[0] - 2 * margin, box[3] - box[1] - 2 * margin
    s = min(bw / w, bh / h)
    dx = box[0] + margin + (bw - w * s) / 2 - x0 * s
    dy = box[1] + margin + (bh - h * s) / 2 - y0 * s
    return s, dx, dy


def to_svg(items: list[Item2D], width: float = 640, height: float = 420, pad: float = 12,
           background: str | None = None, labels: list[tuple[float, float, str]] | None = None,
           fit_items: list[Item2D] | None = None) -> str:
    """A standalone SVG (y up in the view becomes y down on screen). ``labels``: callouts at
    view points. ``fit_items``: fit the frame to these (e.g. the finished product) instead."""
    s, dx, dy = fit(fit_items or items, (0, 0, width, height), pad)

    def X(x):
        return x * s + dx

    def Y(y):
        return height - (y * s + dy)

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width:.0f} {height:.0f}" '
           f'width="{width:.0f}" height="{height:.0f}">']
    if background:
        out.append(f'<rect width="100%" height="100%" fill="{background}"/>')
    out.append('<g stroke-linejoin="round" stroke-linecap="round">')
    for it in items:
        col = "#%02x%02x%02x" % tuple(int(round(c * 255)) for c in it.rgb)
        op = f' opacity="{it.alpha:.2f}"' if it.alpha < 1 else ""
        if it.kind == "tri":
            pts = " ".join(f"{X(x):.2f},{Y(y):.2f}" for x, y in it.pts)
            out.append(f'<polygon points="{pts}" fill="{col}" stroke="{col}" stroke-width="0.35"{op}/>')
        else:
            (a, b), (c, d) = it.pts
            out.append(f'<line x1="{X(a):.2f}" y1="{Y(b):.2f}" x2="{X(c):.2f}" y2="{Y(d):.2f}" stroke="{col}" '
                       f'stroke-width="{max(0.5, it.width * 4):.2f}"{op}/>')
    out.append("</g>")
    for x, y, text in labels or []:
        out.append(f'<g font-family="Helvetica, Arial, sans-serif" font-size="11"><circle cx="{X(x):.1f}" '
                   f'cy="{Y(y):.1f}" r="9" fill="#fff" stroke="#222" stroke-width="1"/><text x="{X(x):.1f}" '
                   f'y="{Y(y) + 3.8:.1f}" text-anchor="middle" fill="#222">{html.escape(text)}</text></g>')
    out.append("</svg>")
    return "\n".join(out)


def draw_reportlab(c, items: list[Item2D], box: tuple[float, float, float, float], pad: float = 4.0,
                   fit_items: list[Item2D] | None = None) -> tuple[float, float, float]:
    """Draw into a reportlab canvas box (points, y up). Returns the (scale, dx, dy) used."""
    s, dx, dy = fit(fit_items or items, box, pad)
    c.saveState()
    c.setLineJoin(1)
    c.setLineCap(1)
    for it in items:
        if it.kind == "tri":
            c.setFillColorRGB(*it.rgb, alpha=it.alpha)
            c.setStrokeColorRGB(*it.rgb, alpha=it.alpha)
            c.setLineWidth(0.25)
            p = c.beginPath()
            p.moveTo(it.pts[0][0] * s + dx, it.pts[0][1] * s + dy)
            for x, y in it.pts[1:]:
                p.lineTo(x * s + dx, y * s + dy)
            p.close()
            c.drawPath(p, stroke=1, fill=1)
        else:
            c.setStrokeColorRGB(*it.rgb, alpha=it.alpha)
            c.setLineWidth(max(0.3, it.width * 2.2))
            (a, b), (x2, y2) = it.pts
            c.line(a * s + dx, b * s + dy, x2 * s + dx, y2 * s + dy)
    c.restoreState()
    return s, dx, dy
