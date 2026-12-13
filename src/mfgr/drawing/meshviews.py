"""Orthographic view projection for triangle meshes, faceted STEP solids and 2D flat profiles.

Unlike naive B-rep HLR on a faceted solid (which draws every triangle diagonal and can take
minutes), ``project_mesh_view`` extracts only geometric feature edges (boundary, non-manifold,
sharp creases above ``crease_deg`` and view-dependent silhouettes), removes coplanar triangle
diagonals, tests edge visibility against a fast orthographic depth buffer, deduplicates
coincident edges (ASME Y14.2 precedence of visible over hidden lines), chains segments into
clean polylines, and recovers true circular hole records for center marks.

``project_profile_views`` projects exact 2D DXF/SVG profiles into plan, edge-thickness and
extruded isometric ``View`` objects directly from the 2D vector geometry.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from mfgr.assembly.mesh import Mesh, decimate
from mfgr.geometry._sources import Profile2D, _fit_circle_2d, _weld_mesh, extrude_profile_mesh

from .views import View, ViewCircle, frame_for

# Maximum triangles sent into the orthographic depth buffer before lightweight clustering
ZBUF_MAX_TRIS = 14000
# Maximum edge segments projected per view (caps pathological high-poly meshes)
MAX_DRAW_EDGES = 6000


@dataclass
class _MeshEdgeData:
    v: np.ndarray  # (Nv, 3)
    f: np.ndarray  # (Nf, 3)
    n: np.ndarray  # (Nf, 3) unit face normals
    edge_u: np.ndarray  # (Ne,) int
    edge_v: np.ndarray  # (Ne,) int
    edge_f0: np.ndarray  # (Ne,) int
    edge_f1: np.ndarray  # (Ne,) int (-1 if boundary, -2 if non-manifold >2 faces)
    is_crease: np.ndarray  # (Ne,) bool


def prepare_mesh_edges(mesh: Mesh, crease_deg: float = 20.0) -> _MeshEdgeData:
    """Weld mesh vertices, compute face normals and classify boundary / crease / interior edges."""
    V, F, N = _weld_mesh(mesh, decimals=3)
    if len(F) == 0:
        empty_i = np.zeros(0, dtype=np.int64)
        return _MeshEdgeData(V, F, N, empty_i, empty_i, empty_i, empty_i, np.zeros(0, dtype=bool))

    # Build undirected edge table with vectorized numpy sorting
    nf = len(F)
    e_raw = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    f_raw = np.tile(np.arange(nf, dtype=np.int64), 3)
    lo = np.minimum(e_raw[:, 0], e_raw[:, 1])
    hi = np.maximum(e_raw[:, 0], e_raw[:, 1])
    nv = max(int(len(V)), 1)
    keys = lo.astype(np.int64) * nv + hi.astype(np.int64)
    order = np.argsort(keys, kind="mergesort")
    keys_s = keys[order]
    lo_s = lo[order]
    hi_s = hi[order]
    f_s = f_raw[order]

    # Run-length encode sorted edge keys
    change = np.empty(len(keys_s) + 1, dtype=bool)
    change[0] = True
    change[-1] = True
    change[1:-1] = keys_s[1:] != keys_s[:-1]
    starts = np.flatnonzero(change[:-1])
    counts = np.diff(np.flatnonzero(change))

    eu = lo_s[starts]
    ev = hi_s[starts]
    ef0 = f_s[starts]
    ef1 = np.full(len(starts), -1, dtype=np.int64)
    two = counts == 2
    ef1[two] = f_s[starts[two] + 1]
    ef1[counts > 2] = -2

    cos_t = math.cos(math.radians(crease_deg))
    is_crease = counts != 2
    if np.any(two):
        dots = np.einsum("ij,ij->i", N[ef0[two]], N[ef1[two]])
        # Absolute dot guards against inconsistent winding on open/imported meshes
        is_crease[two] = np.abs(dots) < cos_t

    return _MeshEdgeData(V, F, N, eu, ev, ef0, ef1, is_crease)


def _rasterize_zbuf(v2: np.ndarray, vz: np.ndarray, F: np.ndarray, N_dot_z: np.ndarray,
                    lo2: np.ndarray, px: float, W: int, H: int) -> np.ndarray:
    """Fast orthographic nearest-depth buffer (larger z = closer to viewer)."""
    buf = np.full((H, W), -np.inf, dtype=np.float64)
    # Keep triangles not nearly edge-on to viewer
    keep = np.abs(N_dot_z) > 1e-4
    fk = F[keep]
    if len(fk) == 0:
        return buf
    pts = (v2[fk] - lo2) / px  # (M, 3, 2)
    z3 = vz[fk]  # (M, 3)

    x0s = np.maximum(0, np.floor(pts[:, :, 0].min(axis=1)).astype(np.int64))
    y0s = np.maximum(0, np.floor(pts[:, :, 1].min(axis=1)).astype(np.int64))
    x1s = np.minimum(W - 1, np.ceil(pts[:, :, 0].max(axis=1)).astype(np.int64))
    y1s = np.minimum(H - 1, np.ceil(pts[:, :, 1].max(axis=1)).astype(np.int64))

    ax, ay = pts[:, 0, 0], pts[:, 0, 1]
    bx, by = pts[:, 1, 0], pts[:, 1, 1]
    cx, cy = pts[:, 2, 0], pts[:, 2, 1]
    den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)

    valid = (x1s >= x0s) & (y1s >= y0s) & (np.abs(den) > 1e-9)
    idxs = np.flatnonzero(valid)
    # Sort front-to-back? Not needed for max-z, iterate compactly over valid triangles
    for i in idxs:
        x0, x1, y0, y1 = int(x0s[i]), int(x1s[i]), int(y0s[i]), int(y1s[i])
        d = float(den[i])
        if x0 == x1 and y0 == y1:
            zmax = float(z3[i].max())
            if zmax > buf[y0, x0]:
                buf[y0, x0] = zmax
            continue
        xs = np.arange(x0, x1 + 1, dtype=np.float64) + 0.5
        ys = np.arange(y0, y1 + 1, dtype=np.float64) + 0.5
        gx, gy = np.meshgrid(xs, ys)
        w0 = ((by[i] - cy[i]) * (gx - cx[i]) + (cx[i] - bx[i]) * (gy - cy[i])) / d
        w1 = ((cy[i] - ay[i]) * (gx - cx[i]) + (ax[i] - cx[i]) * (gy - cy[i])) / d
        w2 = 1.0 - w0 - w1
        mask = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not np.any(mask):
            continue
        z = w0 * z3[i, 0] + w1 * z3[i, 1] + w2 * z3[i, 2]
        sub = buf[y0:y1 + 1, x0:x1 + 1]
        better = mask & (z > sub)
        if np.any(better):
            sub[better] = z[better]
    return buf


def _simplify_polyline(pts: list[tuple[float, float]], closed: bool = False, tol: float = 0.02
                       ) -> list[tuple[float, float]]:
    """Remove redundant nearly-collinear interior vertices from a 2D polyline."""
    if len(pts) <= 2:
        return pts
    out = [pts[0]]
    for p in pts[1:]:
        if math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-4:
            out.append(p)
    if len(out) <= 2:
        return out
    changed = True
    while changed and len(out) > (3 if closed else 2):
        changed = False
        nxt = [out[0]]
        for i in range(1, len(out) - 1):
            a, b, c = nxt[-1], out[i], out[i + 1]
            dx, dy = c[0] - a[0], c[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 1e-6:
                changed = True
                continue
            perp = abs(dx * (b[1] - a[1]) - dy * (b[0] - a[0])) / L
            # Also confirm b projects between a and c (no foldback)
            t = ((b[0] - a[0]) * dx + (b[1] - a[1]) * dy) / (L * L)
            if perp <= tol and -0.01 <= t <= 1.01:
                changed = True
                continue
            nxt.append(b)
        nxt.append(out[-1])
        out = nxt
    return out


def _chain_2d_edges(segs: list[tuple[float, float, float, float]], tol: float = 0.05
                    ) -> list[list[tuple[float, float]]]:
    """Chain 2D line segments into continuous polylines and simplify collinear runs."""
    if not segs:
        return []
    q = 1.0 / max(tol, 1e-4)

    def key(x: float, y: float) -> tuple[int, int]:
        return (int(round(x * q)), int(round(y * q)))

    adj: dict[tuple[int, int], list[int]] = {}
    pts_of: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for i, (x0, y0, x1, y1) in enumerate(segs):
        p0, p1 = (x0, y0), (x1, y1)
        pts_of.append((p0, p1))
        adj.setdefault(key(x0, y0), []).append(i)
        adj.setdefault(key(x1, y1), []).append(i)

    used = [False] * len(segs)
    polylines: list[list[tuple[float, float]]] = []

    def walk(start_edge: int) -> list[tuple[float, float]]:
        used[start_edge] = True
        p0, p1 = pts_of[start_edge]
        chain = [p0, p1]
        # Extend forward from chain[-1]
        while True:
            k = key(*chain[-1])
            cands = [ei for ei in adj.get(k, []) if not used[ei]]
            if len(cands) != 1:
                break
            ei = cands[0]
            used[ei] = True
            a, b = pts_of[ei]
            if math.hypot(a[0] - chain[-1][0], a[1] - chain[-1][1]) <= math.hypot(b[0] - chain[-1][0], b[1] - chain[-1][1]):
                chain.append(b)
            else:
                chain.append(a)
        # Extend backward from chain[0]
        while True:
            k = key(*chain[0])
            cands = [ei for ei in adj.get(k, []) if not used[ei]]
            if len(cands) != 1:
                break
            ei = cands[0]
            used[ei] = True
            a, b = pts_of[ei]
            if math.hypot(b[0] - chain[0][0], b[1] - chain[0][1]) <= math.hypot(a[0] - chain[0][0], a[1] - chain[0][1]):
                chain.insert(0, a)
            else:
                chain.insert(0, b)
        closed = len(chain) >= 4 and key(*chain[0]) == key(*chain[-1])
        return _simplify_polyline(chain, closed=closed)

    # Start from non-degree-2 vertices first (corners / junctions), then remaining closed loops
    for i in range(len(segs)):
        if used[i]:
            continue
        p0, p1 = pts_of[i]
        if len(adj.get(key(*p0), [])) != 2 or len(adj.get(key(*p1), [])) != 2:
            pl = walk(i)
            if len(pl) >= 2:
                polylines.append(pl)
    for i in range(len(segs)):
        if not used[i]:
            pl = walk(i)
            if len(pl) >= 2:
                polylines.append(pl)
    return polylines


def _detect_view_circles(polylines: list[list[tuple[float, float]]], view_span: float, visible: bool = True
                         ) -> list[ViewCircle]:
    """Identify closed visible loops that represent true circular holes / bosses."""
    out: list[ViewCircle] = []
    for pl in polylines:
        if len(pl) < 8:
            continue
        closed = math.hypot(pl[0][0] - pl[-1][0], pl[0][1] - pl[-1][1]) < 0.2
        if not closed:
            continue
        pts = np.asarray(pl[:-1], dtype=float)
        fit = _fit_circle_2d(pts)
        if fit is None:
            continue
        cx, cy, r, err = fit
        if r < 0.6 or 2.0 * r > 0.92 * max(view_span, 1.0):
            continue
        if err > max(0.08, 0.015 * r):
            continue
        if not any(math.hypot(c.cx - cx, c.cy - cy) < 0.15 and abs(c.r - r) < 0.15 for c in out):
            out.append(ViewCircle(cx, cy, r, visible))
    return out


def project_mesh_view(mesh: Mesh, name: str, A, V, hidden: bool = True, crease_deg: float = 20.0,
                      prepared: _MeshEdgeData | None = None) -> View:
    """Project a triangle mesh into a third-angle orthographic (or isometric) ``View`` with
    clean crease + silhouette lines and z-buffer hidden-line removal (no triangle diagonals)."""
    xdir, ydir, zdir = frame_for(name, A, V)
    view = View(name=name, xdir=xdir, ydir=ydir, zdir=zdir)
    if len(mesh.v) == 0 or len(mesh.f) == 0:
        return view

    # Lightweight decimation only for very dense meshes (e.g. 50k+ face engines)
    work_mesh = mesh
    if prepared is None and len(mesh.f) > ZBUF_MAX_TRIS * 2:
        work_mesh = decimate(mesh, max_faces=ZBUF_MAX_TRIS)
    ed = prepared if prepared is not None else prepare_mesh_edges(work_mesh, crease_deg=crease_deg)
    if len(ed.f) == 0:
        return view

    pts3 = ed.v
    u = pts3 @ xdir
    v = pts3 @ ydir
    z = pts3 @ zdir
    v2 = np.column_stack([u, v])
    umin, vmin = float(u.min()), float(v.min())
    umax, vmax = float(u.max()), float(v.max())
    zmin, zmax = float(z.min()), float(z.max())
    view.bbox = (umin, vmin, umax, vmax)
    span_u = max(umax - umin, 1e-3)
    span_v = max(vmax - vmin, 1e-3)
    span_max = max(span_u, span_v)
    depth_span = max(zmax - zmin, 1e-3)

    # Select crease edges + view-dependent silhouette edges
    nz = ed.n @ zdir
    sil = np.zeros(len(ed.edge_u), dtype=bool)
    two = ed.edge_f1 >= 0
    if np.any(two):
        n0 = nz[ed.edge_f0[two]]
        n1 = nz[ed.edge_f1[two]]
        # True silhouette: adjacent faces straddle the viewer plane (ignoring edge-on coplanar pairs)
        sil[two] = ((n0 > 1e-4) & (n1 <= 1e-4)) | ((n1 > 1e-4) & (n0 <= 1e-4))
    sel = ed.is_crease | sil
    sel_idx = np.flatnonzero(sel)
    if len(sel_idx) == 0:
        return view

    eu = ed.edge_u[sel_idx]
    ev = ed.edge_v[sel_idx]
    p0 = v2[eu]
    p1 = v2[ev]
    z0 = z[eu]
    z1 = z[ev]

    # Drop edges that project to a single 2D point (parallel to viewing direction)
    seg_len2d = np.hypot(p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1])
    min_len = max(0.02, span_max * 2e-4)
    keep = seg_len2d > min_len
    p0, p1, z0, z1 = p0[keep], p1[keep], z0[keep], z1[keep]
    seg_len2d = seg_len2d[keep]
    if len(p0) == 0:
        return view

    # Deduplicate coincident 2D projected edges, keeping highest-z (closest to viewer)
    # This enforces ASME Y14.2 line precedence and eliminates back-face duplicates on flat plates.
    q_step = max(0.05, span_max * 3e-4)
    q0x = np.round(p0[:, 0] / q_step).astype(np.int64)
    q0y = np.round(p0[:, 1] / q_step).astype(np.int64)
    q1x = np.round(p1[:, 0] / q_step).astype(np.int64)
    q1y = np.round(p1[:, 1] / q_step).astype(np.int64)
    swap = (q1x < q0x) | ((q1x == q0x) & (q1y < q0y))
    a_x = np.where(swap, q1x, q0x)
    a_y = np.where(swap, q1y, q0y)
    b_x = np.where(swap, q0x, q1x)
    b_y = np.where(swap, q0y, q1y)
    z_mid = 0.5 * (z0 + z1)

    order_z = np.lexsort((-z_mid, b_y, b_x, a_y, a_x))
    keys_s = np.column_stack([a_x[order_z], a_y[order_z], b_x[order_z], b_y[order_z]])
    first = np.empty(len(order_z), dtype=bool)
    first[0] = True
    first[1:] = np.any(keys_s[1:] != keys_s[:-1], axis=1)
    keep_idx = order_z[first]
    if len(keep_idx) > MAX_DRAW_EDGES:
        # Keep the longest projected feature edges when a mesh is extremely dense
        order_len = np.argsort(-seg_len2d[keep_idx])[:MAX_DRAW_EDGES]
        keep_idx = keep_idx[order_len]
    p0, p1, z0, z1 = p0[keep_idx], p1[keep_idx], z0[keep_idx], z1[keep_idx]

    # Build orthographic depth buffer for visibility (hidden-line removal)
    res = 420 if len(ed.f) > 8000 else 560
    pad = max(span_max * 0.015, 0.2)
    px = (span_max + 2.0 * pad) / res
    lo2 = np.array([umin - pad, vmin - pad], dtype=np.float64)
    W = max(8, int(math.ceil((span_u + 2.0 * pad) / px)) + 2)
    H = max(8, int(math.ceil((span_v + 2.0 * pad) / px)) + 2)
    zbuf = _rasterize_zbuf(v2, z, ed.f, nz, lo2, px, W, H)

    # Precompute 3x3 neighborhood finiteness & minimum z once per view for vectorized queries.
    z_pad = np.pad(zbuf, 1, mode="edge")
    fin_pad = np.isfinite(z_pad)
    all_fin_3x3 = np.ones((H, W), dtype=bool)
    min_z_3x3 = np.full((H, W), np.inf, dtype=np.float64)
    for dy in range(3):
        for dx in range(3):
            sl_z = z_pad[dy:dy + H, dx:dx + W]
            sl_f = fin_pad[dy:dy + H, dx:dx + W]
            all_fin_3x3 &= sl_f
            min_z_3x3 = np.minimum(min_z_3x3, np.where(sl_f, sl_z, np.inf))

    # Test edge visibility at sample points along each segment (vectorized across sub-segments).
    eps = max(0.25, depth_span * 0.008, px * 0.8)
    edge_len = np.hypot(p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1])
    n_subs = np.clip(np.ceil(edge_len / max(span_max * 0.08, 1.0)).astype(np.int64), 1, 8)
    total_subs = int(n_subs.sum())
    e_idx = np.repeat(np.arange(len(p0), dtype=np.int64), n_subs)
    # Offset within each edge: k / n_sub, (k + 1) / n_sub
    group_starts = np.cumsum(n_subs) - n_subs
    local_k = np.arange(total_subs, dtype=np.int64) - np.repeat(group_starts, n_subs)
    denom = np.repeat(n_subs, n_subs).astype(np.float64)
    t0_arr = local_k / denom
    t1_arr = (local_k + 1) / denom
    tm_arr = 0.5 * (t0_arr + t1_arr)

    dx_e = p1[e_idx, 0] - p0[e_idx, 0]
    dy_e = p1[e_idx, 1] - p0[e_idx, 1]
    dz_e = z1[e_idx] - z0[e_idx]
    mx = p0[e_idx, 0] + dx_e * tm_arr
    my = p0[e_idx, 1] + dy_e * tm_arr
    mz = z0[e_idx] + dz_e * tm_arr

    ix = np.clip(np.rint((mx - lo2[0]) / px - 0.5).astype(np.int64), 0, W - 1)
    iy = np.clip(np.rint((my - lo2[1]) / px - 0.5).astype(np.int64), 0, H - 1)
    is_vis = (~all_fin_3x3[iy, ix]) | (mz >= min_z_3x3[iy, ix] - eps)

    sx0 = p0[e_idx, 0] + dx_e * t0_arr
    sy0 = p0[e_idx, 1] + dy_e * t0_arr
    sx1 = p0[e_idx, 0] + dx_e * t1_arr
    sy1 = p0[e_idx, 1] + dy_e * t1_arr

    vis_segs = list(zip(sx0[is_vis].tolist(), sy0[is_vis].tolist(), sx1[is_vis].tolist(), sy1[is_vis].tolist()))
    if hidden and name != "iso":
        hid_mask = ~is_vis
        hid_segs = list(zip(sx0[hid_mask].tolist(), sy0[hid_mask].tolist(), sx1[hid_mask].tolist(), sy1[hid_mask].tolist()))
    else:
        hid_segs = []

    # Avoid black hidden-line clutter on super-complex organic meshes (>1200 hidden segments)
    if len(hid_segs) > 1200:
        hid_segs = []

    view.visible = _chain_2d_edges(vis_segs, tol=max(0.05, span_max * 4e-4))
    view.hidden = _chain_2d_edges(hid_segs, tol=max(0.05, span_max * 4e-4)) if hid_segs else []

    # Populate straight visible segments for dimension extension-line snapping
    for pl in view.visible:
        if len(pl) == 2:
            view.lines_v.append((pl[0][0], pl[0][1], pl[1][0], pl[1][1]))
        else:
            for k in range(len(pl) - 1):
                a, b = pl[k], pl[k + 1]
                if math.hypot(b[0] - a[0], b[1] - a[1]) >= max(1.0, span_max * 0.01):
                    view.lines_v.append((a[0], a[1], b[0], b[1]))

    if name != "iso":
        view.circles = _detect_view_circles(view.visible, span_max, visible=True)

    return view


def project_mesh_views(mesh: Mesh, orient, crease_deg: float = 20.0) -> dict[str, View]:
    """Project front, top, right and iso views from a triangle Mesh."""
    work_mesh = decimate(mesh, max_faces=ZBUF_MAX_TRIS) if len(mesh.f) > ZBUF_MAX_TRIS * 2 else mesh
    ed = prepare_mesh_edges(work_mesh, crease_deg=crease_deg)
    views = {
        name: project_mesh_view(work_mesh, name, orient.A, orient.V, hidden=True, crease_deg=crease_deg, prepared=ed)
        for name in ("front", "top", "right")
    }
    views["iso"] = project_mesh_view(work_mesh, "iso", orient.A, orient.V, hidden=False, crease_deg=crease_deg,
                                     prepared=ed)
    return views


# ---------------------------------------------------------------- 2D Profile views (DXF & SVG)

def project_profile_views(profile: Profile2D, orient) -> dict[str, View]:
    """Build exact orthographic views (front, top, right, iso) directly from a 2D flat profile
    in the XY plane extruded to ``z in [0, thickness_mm]``."""
    x0, y0, x1, y1 = profile.bbox_2d()
    T = profile.thickness_mm
    mesh = extrude_profile_mesh(profile)

    def _profile_plan_view(name: str, xdir: np.ndarray, ydir: np.ndarray, zdir: np.ndarray) -> View:
        v = View(name=name, xdir=xdir, ydir=ydir, zdir=zdir)

        def proj2(px: float, py: float) -> tuple[float, float]:
            p = np.array([px, py, T / 2.0])
            return (float(p @ xdir), float(p @ ydir))

        for lp in profile.outer_loops + profile.inner_loops:
            if len(lp) < 3:
                continue
            pts = [proj2(x, y) for x, y in lp]
            pts.append(pts[0])
            v.visible.append(pts)
            for k in range(len(pts) - 1):
                v.lines_v.append((pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1]))
        for seg in profile.open_polylines:
            if len(seg) < 2:
                continue
            pts = [proj2(x, y) for x, y in seg]
            v.visible.append(pts)
        for c in profile.circles:
            ang = np.linspace(0.0, 2.0 * math.pi, 49)
            pts = [proj2(c.cx + c.r * math.cos(a), c.cy + c.r * math.sin(a)) for a in ang]
            v.visible.append(pts)
            cc = proj2(c.cx, c.cy)
            v.circles.append(ViewCircle(cc[0], cc[1], c.r, visible=True))
        corners = [(a, b, c) for a in (x0, x1) for b in (y0, y1) for c in (0.0, T)]
        pr = [v.project(q) for q in corners]
        v.bbox = (min(p[0] for p in pr), min(p[1] for p in pr), max(p[0] for p in pr), max(p[1] for p in pr))
        return v

    def _profile_edge_view(name: str, xdir: np.ndarray, ydir: np.ndarray, zdir: np.ndarray) -> View:
        v = View(name=name, xdir=xdir, ydir=ydir, zdir=zdir)
        corners = [(a, b, c) for a in (x0, x1) for b in (y0, y1) for c in (0.0, T)]
        pr = [v.project(q) for q in corners]
        u0, u1 = min(p[0] for p in pr), max(p[0] for p in pr)
        v0, v1 = min(p[1] for p in pr), max(p[1] for p in pr)
        v.bbox = (u0, v0, u1, v1)
        rect = [(u0, v0), (u1, v0), (u1, v1), (u0, v1), (u0, v0)]
        v.visible.append(rect)
        for k in range(4):
            v.lines_v.append((rect[k][0], rect[k][1], rect[k + 1][0], rect[k + 1][1]))
        # Show through holes as hidden lines across thickness
        # Determine which view coordinate is thickness (along Z)
        z_along_y = abs(float(ydir[2])) > 0.9
        for c in profile.circles:
            if z_along_y:
                c0 = v.project((c.cx, c.cy, 0.0))
                for du in (-c.r, c.r):
                    v.hidden.append([(c0[0] + du, v0), (c0[0] + du, v1)])
            else:
                c0 = v.project((c.cx, c.cy, 0.0))
                for dv in (-c.r, c.r):
                    v.hidden.append([(u0, c0[1] + dv), (u1, c0[1] + dv)])
        return v

    views: dict[str, View] = {}
    for name in ("front", "top", "right"):
        xdir, ydir, zdir = frame_for(name, orient.A, orient.V)
        if abs(float(zdir[2])) > 0.9:
            views[name] = _profile_plan_view(name, xdir, ydir, zdir)
        else:
            views[name] = _profile_edge_view(name, xdir, ydir, zdir)
    work_mesh = decimate(mesh, max_faces=ZBUF_MAX_TRIS) if len(mesh.f) > ZBUF_MAX_TRIS * 2 else mesh
    ed = prepare_mesh_edges(work_mesh)
    views["iso"] = project_mesh_view(work_mesh, "iso", orient.A, orient.V, hidden=False, prepared=ed)
    return views
