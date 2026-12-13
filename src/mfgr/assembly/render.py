"""A small hidden-surface renderer for assembly pictures (numpy, painter's algorithm): shaded
faces plus feature edges, in an isometric view. One scene list feeds three outputs: sheet
primitives (the assembly drawing), SVG (HTML booklets) and reportlab (PDF booklets).

Edges are drawn with the face they belong to, so a nearer face drawn later hides them:
hidden lines disappear without a separate visibility pass.
"""

from __future__ import annotations

import html
import logging
import math
import threading
import weakref
from dataclasses import dataclass, field

import numpy as np

from .mesh import Mesh, decimate

_LOG = logging.getLogger(__name__)
_TOPO_LOCK = threading.RLock()
_TOPO_CACHE: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

#: camera direction (from the object toward the eye), screen right and up: a classic isometric
VIEW_DIR = np.array([1.0, -1.0, 1.0]) / math.sqrt(3)
RIGHT = np.array([1.0, 1.0, 0.0]) / math.sqrt(2)
UP = np.cross(VIEW_DIR, RIGHT)
LIGHT = np.array([0.45, -0.25, 0.85]) / np.linalg.norm([0.45, -0.25, 0.85])
FEATURE_DEG = 35.0
SMOOTH_CREASE_DEG = 35.0


@dataclass
class Style:
    rgb: tuple[float, float, float] = (0.86, 0.87, 0.89)
    edge: tuple[float, float, float] = (0.12, 0.12, 0.14)
    edge_w: float = 0.18  # mm on the sheet / px-ish in SVG units
    alpha: float = 1.0
    shade: bool = True
    feature_deg: float | None = None
    two_sided: bool = False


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


def _decimate_for_render(m: Mesh, max_faces: int) -> Mesh:
    """Decimate a mesh for rendering without tearing thin curved composite shells.
    Standard 3D voxel clustering merges opposite faces of a 0.68 mm thin skin and uses a
    3D cube-root cell size; for thin shells we cluster vertices by (voxel, signed_normal_bucket)
    using a 2D surface-area cell size and preserve original face winding."""
    nf = len(m.f)
    if nf <= max_faces:
        return m
    tri = m.v[m.f]
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = 0.5 * float(np.linalg.norm(cr, axis=1).sum())
    if area < 1e-6:
        return decimate(m, max_faces)
    vol, _ = m.volume_centroid()
    is_thin = vol <= 1e-6 or (2.0 * vol / area) < 4.0
    if not is_thin:
        return decimate(m, max_faces)

    # Accumulate area-weighted vertex normals so outer (+N) and inner (-N) skin faces never merge
    vn = np.zeros_like(m.v)
    np.add.at(vn, m.f[:, 0], cr)
    np.add.at(vn, m.f[:, 1], cr)
    np.add.at(vn, m.f[:, 2], cr)
    dom = np.argmax(np.abs(vn), axis=1)
    sgn = (vn[np.arange(len(vn)), dom] >= 0.0).astype(np.int64)
    bucket = dom * 2 + sgn

    lo, hi = m.bounds
    span = float(max(hi - lo))
    if span <= 1e-9:
        return m
    # 2D shell scaling: target ~max_faces triangles across the shell surface
    grid = max(8.0, math.sqrt(max(max_faces, 100) / 1.5))
    cell = span / grid
    q = np.floor((m.v - lo) / cell).astype(np.int64)
    keys = np.column_stack([q, bucket])
    _, inv = np.unique(keys, axis=0, return_inverse=True)
    n_new = int(inv.max()) + 1
    new_v = np.zeros((n_new, 3), dtype=float)
    cnt = np.zeros(n_new, dtype=float)
    np.add.at(new_v, inv, m.v)
    np.add.at(cnt, inv, 1.0)
    new_v /= np.maximum(cnt[:, None], 1.0)

    nf_idx = inv[m.f]
    keep = (nf_idx[:, 0] != nf_idx[:, 1]) & (nf_idx[:, 1] != nf_idx[:, 2]) & (nf_idx[:, 0] != nf_idx[:, 2])
    if not keep.any():
        return m
    nf_idx = nf_idx[keep]
    old_cr = cr[keep]
    nt = new_v[nf_idx]
    new_cr = np.cross(nt[:, 1] - nt[:, 0], nt[:, 2] - nt[:, 0])
    # Drop zero-area slivers and repair any triangle whose winding flipped under clustering
    good_area = np.linalg.norm(new_cr, axis=1) > 1e-9
    nf_idx = nf_idx[good_area]
    flipped = np.einsum("ij,ij->i", new_cr[good_area], old_cr[good_area]) < 0.0
    if flipped.any():
        nf_idx = nf_idx.copy()
        nf_idx[flipped, 1], nf_idx[flipped, 2] = nf_idx[flipped, 2].copy(), nf_idx[flipped, 1].copy()
    return Mesh(new_v, nf_idx)


def smooth_face_normals(m: Mesh, face_normals: np.ndarray, crease_deg: float = SMOOTH_CREASE_DEG) -> np.ndarray:
    """Angle-weighted smooth shading normal per face across curved facets whose dihedral angle
    is within ``crease_deg``, preserving crisp shading across sharp edges (> ``crease_deg``)."""
    nf = len(m.f)
    if nf == 0:
        return face_normals
    tri = m.v[m.f]
    # Corner angles at vertices 0, 1, 2 of each triangle
    e01 = tri[:, 1] - tri[:, 0]
    e02 = tri[:, 2] - tri[:, 0]
    e12 = tri[:, 2] - tri[:, 1]
    l01 = np.maximum(np.linalg.norm(e01, axis=1), 1e-12)
    l02 = np.maximum(np.linalg.norm(e02, axis=1), 1e-12)
    l12 = np.maximum(np.linalg.norm(e12, axis=1), 1e-12)
    a0 = np.arccos(np.clip(np.einsum("ij,ij->i", e01, e02) / (l01 * l02), -1.0, 1.0))
    a1 = np.arccos(np.clip(np.einsum("ij,ij->i", -e01, e12) / (l01 * l12), -1.0, 1.0))
    a2 = np.maximum(0.0, math.pi - a0 - a1)
    angles = np.stack([a0, a1, a2], axis=1)

    cos_t = math.cos(math.radians(crease_deg))
    vf = m.f.ravel()
    ff = np.repeat(np.arange(nf, dtype=np.int64), 3)
    af = angles.ravel()
    order = np.argsort(vf, kind="mergesort")
    vs = vf[order]
    fs = ff[order]
    angs = af[order]
    chg = np.flatnonzero(vs[1:] != vs[:-1]) + 1
    starts = np.concatenate([[0], chg])
    ends = np.concatenate([chg, [len(vs)]])
    counts = ends - starts

    acc_face = np.zeros((nf, 3), dtype=np.float64)
    c1 = counts == 1
    if c1.any():
        f1 = fs[starts[c1]]
        np.add.at(acc_face, f1, face_normals[f1])

    max_batch_k = int(counts[counts <= 24].max()) if (counts <= 24).any() else 0
    for k in range(2, max_batch_k + 1):
        gk = counts == k
        if not gk.any():
            continue
        s = starts[gk]
        idx = s[:, None] + np.arange(k, dtype=np.int64)[None, :]
        gf = fs[idx]
        ga = angs[idx]
        gn = face_normals[gf]
        dots = np.einsum("mik,mjk->mij", gn, gn) >= cos_t
        w = np.where(dots, ga[:, None, :], 0.0)
        acc_v = np.einsum("mij,mjd->mid", w, gn)
        lv = np.linalg.norm(acc_v, axis=2, keepdims=True)
        unit_v = np.where(lv > 1e-12, acc_v / np.where(lv > 1e-12, lv, 1.0), gn)
        np.add.at(acc_face, gf.ravel(), unit_v.reshape(-1, 3))

    for s_idx, e_idx in zip(starts[counts > 24].tolist(), ends[counts > 24].tolist()):
        gf = fs[s_idx:e_idx]
        ga = angs[s_idx:e_idx]
        gn = face_normals[gf]
        dots = (gn @ gn.T) >= cos_t
        w = np.where(dots, ga[None, :], 0.0)
        acc_v = w @ gn
        lv = np.linalg.norm(acc_v, axis=1, keepdims=True)
        unit_v = np.where(lv > 1e-12, acc_v / np.where(lv > 1e-12, lv, 1.0), gn)
        np.add.at(acc_face, gf, unit_v)

    lf = np.linalg.norm(acc_face, axis=1, keepdims=True)
    return np.where(lf > 1e-12, acc_face / np.where(lf > 1e-12, lf, 1.0), face_normals)


def feature_edges(m: Mesh, feature_deg: float = FEATURE_DEG) -> list[tuple[int, int, int]]:
    """(face, v0, v1) for edges on the boundary or between faces meeting at a sharp angle."""
    if len(m.f) == 0:
        return []
    fn, _, edges = _mesh_render_topo(m)
    cos_t = math.cos(math.radians(feature_deg))
    out: list[tuple[int, int, int]] = []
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


def make_camera(view_dir, up_hint=(0.0, 0.0, 1.0)) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build an orthonormal camera triple ``(vdir, right, up)`` where ``vdir`` points from
    the object toward the eye, ``right`` points screen-right, and ``up`` points screen-up."""
    vd = np.asarray(view_dir, dtype=float)
    vd = vd / (np.linalg.norm(vd) or 1.0)
    uh = np.asarray(up_hint, dtype=float)
    if abs(float(vd @ uh)) > 0.99:
        uh = np.array([0.0, 1.0, 0.0])
    rt = np.cross(uh, vd)
    rt = rt / (np.linalg.norm(rt) or 1.0)
    up = np.cross(vd, rt)
    up = up / (np.linalg.norm(up) or 1.0)
    return vd, rt, up


def project_pts(p: np.ndarray, camera=None, *, view_dir: np.ndarray | None = None) -> np.ndarray:
    if view_dir is not None:
        _, right, up = camera_basis(view_dir)
        return np.stack([p @ right, p @ up], axis=-1)
    if camera is None:
        return np.stack([p @ RIGHT, p @ UP], axis=-1)
    if isinstance(camera, tuple) and len(camera) == 3 and isinstance(camera[0], np.ndarray):
        _, rt, up = camera
        return np.stack([p @ rt, p @ up], axis=-1)
    _, right, up = camera_basis(camera)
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


def _mesh_render_topo(m: Mesh) -> tuple[np.ndarray, np.ndarray, dict[tuple[int, int], list[int]]]:
    """Cached per-mesh face normals, smooth shading normals, and edge->faces map.
    Translation-invariant; recomputed automatically if vertex/face counts change."""
    sig = (len(m.v), len(m.f))
    with _TOPO_LOCK:
        try:
            cached = _TOPO_CACHE.get(m)
        except TypeError:
            cached = None
        if cached is not None and cached[0] == sig:
            return cached[1], cached[2], cached[3]
    tri = m.v[m.f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = n / np.where(ln == 0, 1, ln)
    sn = smooth_face_normals(m, n, SMOOTH_CREASE_DEG)
    edges: dict[tuple[int, int], list[int]] = {}
    for fi, (a, bb, c) in enumerate(m.f.tolist()):
        e0 = (a, bb) if a < bb else (bb, a)
        e1 = (bb, c) if bb < c else (c, bb)
        e2 = (c, a) if c < a else (a, c)
        for e in (e0, e1, e2):
            lst = edges.get(e)
            if lst is None:
                edges[e] = [fi]
            else:
                lst.append(fi)
    with _TOPO_LOCK:
        try:
            _TOPO_CACHE[m] = (sig, n, sn, edges)
        except TypeError:  # non-weakrefable custom mesh proxy
            _LOG.debug("Skipping _TOPO_CACHE insert for non-weakrefable %s", type(m).__name__)
    return n, sn, edges


def _zbuffer(tris2: np.ndarray, depth3: np.ndarray, lo: np.ndarray, px: float, shape: tuple[int, int],
             owner: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Nearest depth per pixel (larger == nearer) of the given triangles (projected corners
    ``tris2`` (n, 3, 2) and per-corner depths ``depth3`` (n, 3)), and which body owns each
    pixel (``owner`` per triangle; -1 == background)."""
    H, W = shape
    buf = np.full((H, W), -np.inf)
    ids = np.full((H, W), -1, dtype=np.int64)
    if len(tris2) == 0:
        return buf, ids
    P = (tris2 - lo) / px
    own = owner if owner is not None else np.zeros(len(P), dtype=np.int64)

    # Vectorized screen-space bounds & signed-area pre-filter (eliminates 100k+ Python calls)
    ax, ay = P[:, 0, 0], P[:, 0, 1]
    bx, by = P[:, 1, 0], P[:, 1, 1]
    cx, cy = P[:, 2, 0], P[:, 2, 1]
    dens = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    x0s = np.maximum(np.floor(np.minimum(np.minimum(ax, bx), cx)).astype(np.int64), 0)
    y0s = np.maximum(np.floor(np.minimum(np.minimum(ay, by), cy)).astype(np.int64), 0)
    x1s = np.minimum(np.ceil(np.maximum(np.maximum(ax, bx), cx)).astype(np.int64), W - 1)
    y1s = np.minimum(np.ceil(np.maximum(np.maximum(ay, by), cy)).astype(np.int64), H - 1)
    valid = (np.abs(dens) >= 1e-12) & (x1s >= x0s) & (y1s >= y0s)
    if not valid.any():
        return buf, ids

    inv_den = 1.0 / dens[valid]
    ax, ay = ax[valid], ay[valid]
    bx, by = bx[valid], by[valid]
    cx, cy = cx[valid], cy[valid]
    x0s, y0s, x1s, y1s = x0s[valid].tolist(), y0s[valid].tolist(), x1s[valid].tolist(), y1s[valid].tolist()
    dz0 = depth3[valid, 0].tolist()
    dz1 = depth3[valid, 1].tolist()
    dz2 = depth3[valid, 2].tolist()
    own_l = own[valid].tolist()
    ax_l, ay_l, bx_l, by_l, cx_l, cy_l, iden_l = (
        ax.tolist(), ay.tolist(), bx.tolist(), by.tolist(), cx.tolist(), cy.tolist(), inv_den.tolist()
    )
    by_cy_l = (by - cy).tolist()
    cx_bx_l = (cx - bx).tolist()
    cy_ay_l = (cy - ay).tolist()
    ax_cx_l = (ax - cx).tolist()
    arange_w = np.arange(W, dtype=np.float64) + 0.5
    arange_h = (np.arange(H, dtype=np.float64) + 0.5)[:, None]

    for i in range(len(x0s)):
        x0, x1, y0, y1 = x0s[i], x1s[i], y0s[i], y1s[i]
        ide = iden_l[i]
        by_cy, cx_bx = by_cy_l[i], cx_bx_l[i]
        cy_ay, ax_cx = cy_ay_l[i], ax_cx_l[i]
        cxi, cyi = cx_l[i], cy_l[i]
        d0, d1, d2 = dz0[i], dz1[i], dz2[i]
        oi = own_l[i]
        if x0 == x1 and y0 == y1:
            pxc, pyc = x0 + 0.5, y0 + 0.5
            w0 = (by_cy * (pxc - cxi) + cx_bx * (pyc - cyi)) * ide
            if w0 >= -1e-3:
                w1 = (cy_ay * (pxc - cxi) + ax_cx * (pyc - cyi)) * ide
                if w1 >= -1e-3 and (1.0 - w0 - w1) >= -1e-3:
                    z = w0 * d0 + w1 * d1 + (1.0 - w0 - w1) * d2
                    if z > buf[y0, x0]:
                        buf[y0, x0] = z
                        ids[y0, x0] = oi
            continue
        xs = arange_w[x0:x1 + 1] - cxi
        ys = arange_h[y0:y1 + 1] - cyi
        w0 = (by_cy * xs + cx_bx * ys) * ide
        w1 = (cy_ay * xs + ax_cx * ys) * ide
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-3) & (w1 >= -1e-3) & (w2 >= -1e-3)
        if not inside.any():
            continue
        z = np.where(inside, w0 * d0 + w1 * d1 + w2 * d2, -np.inf)
        sub = buf[y0:y1 + 1, x0:x1 + 1]
        win = z > sub
        if win.any():
            sub[win] = z[win]
            sub_ids = ids[y0:y1 + 1, x0:x1 + 1]
            sub_ids[win] = oi
    return buf, ids


#: after render(): body index -> a visible point (view units) to hang a balloon or label on
LAST_ANCHORS: dict[int, tuple[float, float]] = {}


def render(bodies: list[Body], max_faces_per_body: int | None = 2500, resolution: int = 1400,
           anchors: dict | None = None, view_dir: np.ndarray | None = None,
           camera: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
           zbuffer_out: dict | None = None) -> list[Item2D]:
    """Faces sorted far to near (painter's), then only the visible parts of the feature and
    silhouette edges, tested against a depth buffer of every face. View units are model mm."""
    if camera is not None:
        vdir, right, up = camera
        light = 0.30 * right + 0.55 * up + 0.78 * vdir
        light = light / (np.linalg.norm(light) or 1.0)
    elif view_dir is not None:
        vdir, right, up = camera_basis(view_dir)
        light = 0.55 * vdir + 0.25 * right + 0.80 * up
        light = light / max(float(np.linalg.norm(light)), 1e-9)
    else:
        vdir, right, up = VIEW_DIR, RIGHT, UP
        light = LIGHT

    def _proj(pts: np.ndarray) -> np.ndarray:
        return np.stack([pts @ right, pts @ up], axis=-1)

    use_exact_flat = (camera is not None) or (zbuffer_out is not None)
    faces: list[Item2D] = []
    meshes = [
        (bi, b, b.mesh if (max_faces_per_body is None or max_faces_per_body <= 0)
         else (decimate(b.mesh, max_faces_per_body) if use_exact_flat
               else _decimate_for_render(b.mesh, max_faces_per_body)))
        for bi, b in enumerate(bodies)
    ]
    meshes = [(bi, b, m) for bi, b, m in meshes if len(m.f)]
    if not meshes:
        return []
    all_t2, all_dz, all_own, segs, seg_style = [], [], [], [], []
    allv = np.vstack([m.v for _, _, m in meshes])
    lmax = max(float(np.max(allv.max(axis=0) - allv.min(axis=0))) / 14.0, 1e-6)
    cap = max(300, 20000 // len(meshes))
    for bi, b, m in meshes:
        tri = m.v[m.f]
        n, sn, edges = _mesh_render_topo(m)
        facing = n @ vdir
        smooth_facing = sn @ vdir
        two_sided = (b.style.alpha < 1.0) or b.style.two_sided
        shade_n = n if use_exact_flat else sn
        k = (0.62 + 0.38 * np.abs(shade_n @ light)) if b.style.shade else np.ones(len(tri))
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
        # feature edges, plus smooth silhouettes (single pass over cached edges map)
        fdeg = b.style.feature_deg if b.style.feature_deg is not None else FEATURE_DEG
        cos_feat = math.cos(math.radians(fdeg))
        cos_smooth = math.cos(math.radians(SMOOTH_CREASE_DEG))
        mv = m.v
        for (u, v), fs in edges.items():
            nfs = len(fs)
            if nfs == 1:
                is_feat = True
                sil = False
            elif nfs == 2:
                f0, f1 = fs[0], fs[1]
                dot_n = float(n[f0] @ n[f1])
                is_feat = dot_n < cos_feat
                if dot_n >= cos_smooth:
                    sf0, sf1 = smooth_facing[f0], smooth_facing[f1]
                    sil = (sf0 >= 0) != (sf1 >= 0) and abs(float(sf0 - sf1)) > 0.04
                else:
                    sil = (facing[f0] >= 0) != (facing[f1] >= 0)
            else:
                is_feat = False
                sil = False
            if is_feat or sil:
                front = two_sided or any(facing[f] >= -1e-6 for f in fs)
                if (is_feat and front) or sil:
                    segs.append((mv[u], mv[v]))
                    seg_style.append(b.style)
    faces.sort(key=lambda it: it.depth)
    t2 = np.concatenate(all_t2) if all_t2 else np.zeros((0, 3, 2))
    d3 = np.concatenate(all_dz) if all_dz else np.zeros((0, 3))
    bbox_parts = []
    if len(t2):
        bbox_parts.append(t2.reshape(-1, 2))
    if segs:
        bbox_parts.append(_proj(np.asarray(segs, dtype=float).reshape(-1, 3)))
    pts = np.concatenate(bbox_parts) if bbox_parts else np.zeros((1, 2))
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    span = float(max(hi - lo)) or 1.0
    px = span / resolution
    lo = lo - 2 * px
    shape = (int((hi[1] - lo[1]) / px) + 4, int((hi[0] - lo[0]) / px) + 4)
    own = np.concatenate(all_own) if all_own else np.zeros(0, dtype=np.int64)
    buf, idbuf = _zbuffer(t2, d3, lo, px, shape, own)
    body_samples: dict[int, list[tuple[float, float]]] = {}
    body_pixel_counts: dict[int, int] = {}
    if anchors is not None or zbuffer_out is not None:
        if anchors is not None:
            anchors.clear()
        ys, xs = np.nonzero(idbuf >= 0)
        if len(ys):
            ids = idbuf[ys, xs]
            for bi in np.unique(ids).tolist():
                sel = ids == bi
                bx, by = xs[sel], ys[sel]
                body_pixel_counts[bi] = int(len(bx))
                # stay off the body's edge: prefer pixels whose 4 neighbours are the body too
                inner = (idbuf[np.clip(by + 1, 0, shape[0] - 1), bx] == bi) & \
                    (idbuf[np.clip(by - 1, 0, shape[0] - 1), bx] == bi) & \
                    (idbuf[by, np.clip(bx + 1, 0, shape[1] - 1)] == bi) & \
                    (idbuf[by, np.clip(bx - 1, 0, shape[1] - 1)] == bi)
                if inner.any():
                    bx, by = bx[inner], by[inner]
                mx, my = bx.mean(), by.mean()
                k = int(np.argmin((bx - mx) ** 2 + (by - my) ** 2))
                ctr_pt = (float(lo[0] + (bx[k] + 0.5) * px), float(lo[1] + (by[k] + 0.5) * px))
                if anchors is not None:
                    anchors[bi] = ctr_pt
                if zbuffer_out is not None:
                    # Up to 24 evenly distributed interior pixels including the centroid + extrema
                    n_px = len(bx)
                    if n_px <= 24:
                        picks = list(range(n_px))
                    else:
                        step = max(1, n_px // 20)
                        picks = list(range(0, n_px, step))[:20]
                        picks.extend([
                            k,
                            int(np.argmin(bx)), int(np.argmax(bx)),
                            int(np.argmin(by)), int(np.argmax(by)),
                        ])
                        picks = list(dict.fromkeys(picks))
                    body_samples[bi] = [
                        (float(lo[0] + (bx[i] + 0.5) * px), float(lo[1] + (by[i] + 0.5) * px))
                        for i in picks
                    ]
    if zbuffer_out is not None:
        zbuffer_out.clear()
        zbuffer_out.update({
            "idbuf": idbuf,
            "lo": lo,
            "px": px,
            "shape": shape,
            "camera": (vdir, right, up),
            "body_samples": body_samples,
            "body_pixel_counts": body_pixel_counts,
        })
    dspan = float(d3.max() - d3.min()) if len(d3) else 1.0
    eps = max(2.5 * px, 0.004 * dspan)
    # Precompute 5-point eroded depth buffer once (O(H*W)) instead of 4 neighbor clips per edge sample
    H, W = shape
    min_buf = buf.copy()
    if H > 1:
        min_buf[1:, :] = np.minimum(min_buf[1:, :], buf[:-1, :])
        min_buf[:-1, :] = np.minimum(min_buf[:-1, :], buf[1:, :])
    if W > 1:
        min_buf[:, 1:] = np.minimum(min_buf[:, 1:], buf[:, :-1])
        min_buf[:, :-1] = np.minimum(min_buf[:, :-1], buf[:, 1:])

    edges_out: list[Item2D] = []
    if segs:
        seg_arr = np.asarray(segs, dtype=np.float64)  # (E, 2, 3)
        pa_all = _proj(seg_arr[:, 0, :])
        pc_all = _proj(seg_arr[:, 1, :])
        da_all = seg_arr[:, 0, :] @ vdir
        dc_all = seg_arr[:, 1, :] @ vdir
        L_all = np.linalg.norm(pc_all - pa_all, axis=1)
        inv_px = 1.0 / px
        lo0, lo1 = float(lo[0]), float(lo[1])
        w_max, h_max = W - 1, H - 1
        for ei, st in enumerate(seg_style):
            pa = pa_all[ei]
            pc = pc_all[ei]
            n = max(2, int(L_all[ei] * inv_px) + 1)
            t = np.linspace(0.0, 1.0, n)
            q2x = pa[0] + (pc[0] - pa[0]) * t
            q2y = pa[1] + (pc[1] - pa[1]) * t
            qd = da_all[ei] + (dc_all[ei] - da_all[ei]) * t
            ix = np.clip(((q2x - lo0) * inv_px).astype(np.int64), 0, w_max)
            iy = np.clip(((q2y - lo1) * inv_px).astype(np.int64), 0, h_max)
            vis = qd >= min_buf[iy, ix] - eps
            if not vis.any():
                continue
            if vis.all():
                edges_out.append(Item2D("edge", [(float(pa[0]), float(pa[1])), (float(pc[0]), float(pc[1]))],
                                        st.edge, 1e9, width=st.edge_w, alpha=st.alpha))
                continue
            k = 0
            while k < n:
                if not vis[k]:
                    k += 1
                    continue
                j = k
                while j + 1 < n and vis[j + 1]:
                    j += 1
                if j > k:
                    edges_out.append(Item2D("edge", [(float(q2x[k]), float(q2y[k])), (float(q2x[j]), float(q2y[j]))],
                                            st.edge, 1e9, width=st.edge_w, alpha=st.alpha))
                k = j + 1
    return faces + edges_out


def project_hidden_edges(
    m: Mesh,
    camera: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
    feature_deg: float = FEATURE_DEG,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Project feature and silhouette edges of an internal solid ``m`` through ``camera`` without
    occlusion culling, for ASME Y14.2 dashed HIDDEN overlays of enclosed components."""
    if len(m.f) == 0:
        return []
    vdir = camera[0] if camera is not None else VIEW_DIR
    tri = m.v[m.f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = n / np.where(ln == 0, 1.0, ln)
    facing = n @ vdir
    edges_map: dict[tuple[int, int], list[int]] = {}
    for fi, (a, b, c) in enumerate(m.f.tolist()):
        for u, v in ((a, b), (b, c), (c, a)):
            edges_map.setdefault((min(u, v), max(u, v)), []).append(fi)
    feat = {(min(u, v), max(u, v)) for _, u, v in feature_edges(m, feature_deg=feature_deg)}
    pv = project_pts(m.v, camera)
    out: list[tuple[tuple[float, float], tuple[float, float]]] = []
    seen: set[tuple[int, int, int, int]] = set()
    for (u, v), fs in edges_map.items():
        sil = len(fs) == 2 and ((facing[fs[0]] >= 0) != (facing[fs[1]] >= 0))
        if (u, v) in feat or sil:
            p0 = (float(pv[u][0]), float(pv[u][1]))
            p1 = (float(pv[v][0]), float(pv[v][1]))
            if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) > 0.20:
                k = (round(p0[0] * 4), round(p0[1] * 4), round(p1[0] * 4), round(p1[1] * 4))
                rk = (k[2], k[3], k[0], k[1])
                if k not in seen and rk not in seen:
                    seen.add(k)
                    out.append((p0, p1))
    return out


def hidden_interior_samples(
    m: Mesh,
    camera: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None,
    resolution: int = 160,
    max_samples: int = 16,
) -> list[tuple[float, float]]:
    """Return interior 2D projected points strictly inside ``m``'s projected silhouette (for
    anchoring dashed ASME Y14.34 balloons to hidden/internal components without hitting empty air)."""
    if len(m.f) == 0:
        return []
    vdir = camera[0] if camera is not None else VIEW_DIR
    tri = m.v[m.f]
    p2 = project_pts(tri, camera)
    dz = tri @ vdir
    pts = p2.reshape(-1, 2)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    span = float(max(hi - lo)) or 1.0
    px = span / max(resolution, 32)
    lo_b = lo - 2.0 * px
    shape = (int((hi[1] - lo_b[1]) / px) + 5, int((hi[0] - lo_b[0]) / px) + 5)
    _, idbuf = _zbuffer(p2, dz, lo_b, px, shape)
    ys, xs = np.nonzero(idbuf >= 0)
    if len(ys) == 0:
        c = pts.mean(axis=0)
        return [(float(c[0]), float(c[1]))]
    inner = (
        (idbuf[np.clip(ys + 1, 0, shape[0] - 1), xs] >= 0)
        & (idbuf[np.clip(ys - 1, 0, shape[0] - 1), xs] >= 0)
        & (idbuf[ys, np.clip(xs + 1, 0, shape[1] - 1)] >= 0)
        & (idbuf[ys, np.clip(xs - 1, 0, shape[1] - 1)] >= 0)
    )
    if inner.any():
        xs, ys = xs[inner], ys[inner]
    mx, my = xs.mean(), ys.mean()
    k = int(np.argmin((xs - mx) ** 2 + (ys - my) ** 2))
    n_px = len(xs)
    if n_px <= max_samples:
        picks = list(range(n_px))
    else:
        step = max(1, n_px // (max_samples - 4))
        picks = list(range(0, n_px, step))[:max_samples - 4]
        picks.extend([k, int(np.argmin(xs)), int(np.argmax(xs)), int(np.argmin(ys)), int(np.argmax(ys))])
        picks = list(dict.fromkeys(picks))
    return [(float(lo_b[0] + (xs[i] + 0.5) * px), float(lo_b[1] + (ys[i] + 0.5) * px)) for i in picks]


def choose_best_camera(
    bodies: list[Body],
    target_indices: list[int],
    candidates: list[tuple[np.ndarray, np.ndarray, np.ndarray]] | None = None,
    resolution: int = 320,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Select a deterministic 3/4 camera maximizing visibility across ``target_indices``."""
    cams = candidates or [
        make_camera((1.0, -1.0, 0.75)),
        make_camera((0.65, -0.85, 0.45)),
        make_camera((-0.65, -0.85, 0.45)),
        make_camera((0.85, 0.65, 0.45)),
        make_camera((-0.85, 0.65, 0.45)),
        make_camera((0.35, -0.95, 0.30)),
    ]
    best_cam = cams[0]
    best_score = (-1, -1, -1.0)
    for cam in cams:
        zb: dict = {}
        render(bodies, max_faces_per_body=600, resolution=resolution, camera=cam, zbuffer_out=zb)
        counts = zb.get("body_pixel_counts") or {}
        vis = [counts.get(i, 0) for i in target_indices]
        n_vis = sum(1 for c in vis if c >= 4)
        min_px = min(vis) if vis else 0
        sum_sqrt = sum(math.sqrt(c) for c in vis)
        score = (n_vis, min_px, sum_sqrt)
        if score > best_score:
            best_score = score
            best_cam = cam
    return best_cam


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
