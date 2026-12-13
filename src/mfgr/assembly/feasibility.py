"""Assembly feasibility check (ASM-13): strict current-state swept paths (including target mates
and ``allow_overlap`` pairs), staging-cavity reachability, and topological enclosure / axial
threading verification.

Why ASM-13 exists alongside ASM-09 (static interference) and ASM-10 (basic insertion paths):

1. **Current-state swept paths including target mates**: ``ASM-10`` excludes ``allow_overlap``
   pairs across the entire sweep and skips zero-length paths. ``ASM-13`` sweeps every moving part
   against ALL currently placed solids and active fixtures — including the part's own target
   mates and ``allow_overlap`` pairs outside their final seating engagement zone — and flags
   degenerate/zero-move teleports (unless explicitly declared ``formed_in_place``) as well as
   parts staged inside a sealed closed cavity with no unobstructed entry from outside.
2. **Topological enclosure / threading check (``threading blocked``)**: if a moving body encloses
   an already-placed body (a closed ring, bulkhead, collar, closed-window rib, or near-closed
   hairline-slit ring around a keel/rod/spar), or an already-placed body encloses the moving
   body, the moving body MUST arrive along the enclosed body's axis from beyond an unobstructed
   end with a clear axial corridor — otherwise ``ASM-13`` flags ``threading blocked``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
from pathlib import Path
from typing import Iterable

import numpy as np

from . import bvh as bvh_mod
from . import collide
from .model import AssemblyDraft, FeasibilityFinding, FeasibilityReport
from .support import _mesh_content_digest, fixture_key, normal_orientation, op_owners, orientation_matrix

#: minimum rigid-body insertion travel (mm) before flagging a degenerate/teleport path
MIN_PATH_LEN_MM = 5.0
#: radial ray count in the 2D slice plane for enclosure detection (360 => 1 deg resolution)
ENCLOSURE_RAYS = 360
#: minimum blocked rays (out of 360) for a near-closed hairline-slit ring (345/360 = 345 deg)
HAIRLINE_MIN_BLOCKED = 345
#: maximum extra slit clearance (mm above inner transverse thickness) to classify an open gap as a hairline slit
HAIRLINE_CLEARANCE_MM = 2.5
#: maximum final micro-seating step (mm) allowed after a full unobstructed axial thread
MICRO_SEAT_MM = 5.0
#: minimum |dot(arrival_dir, axis)| to qualify as axial threading (~32 deg cone)
AXIAL_COS_MIN = 0.85
#: minimum axial overlap (mm) between enclosing and enclosed bodies to test slice enclosure
MIN_AXIAL_OVERLAP_MM = 0.5
#: minimum protrusion (mm) beyond BOTH ends of a formed_in_place body to flag a through-hole trap
PROTRUSION_MM = 5.0

# 14 escape directions for trapped-staging reachability (6 cardinals + 8 octant diagonals)
_CARDINAL_DIRS = np.array([
    [0.0, 0.0, 1.0],
    [0.0, 0.0, -1.0],
    [1.0, 0.0, 0.0],
    [-1.0, 0.0, 0.0],
    [0.0, 1.0, 0.0],
    [0.0, -1.0, 0.0],
], dtype=np.float64)

_DIAG_DIRS = np.array([
    [sx, sy, sz]
    for sx in (-1.0, 1.0)
    for sy in (-1.0, 1.0)
    for sz in (-1.0, 1.0)
], dtype=np.float64) / math.sqrt(3.0)

_RAY_ANGLES = (np.arange(ENCLOSURE_RAYS, dtype=np.float64) + 0.37) * (2.0 * math.pi / ENCLOSURE_RAYS)
_RAY_COS = np.cos(_RAY_ANGLES)
_RAY_SIN = np.sin(_RAY_ANGLES)


def feasibility_key(
    d: AssemblyDraft,
    contacts_key: str = "",
    *,
    meshes: dict | None = None,
    meshes_dir: Path | str | None = None,
) -> str:
    body: dict[str, object] = {
        "c": contacts_key,
        "t": collide._canon_key_value(d.tolerances),
        "w": collide._canon_key_value(d.allow_overlap),
        "items": [
            (pn, it.mesh, it.placement, it.box_mm)
            for pn, it in sorted(d.mbom.items.items())
            if it.mesh or it.placement or it.box_mm
        ],
        "fip_tags": sorted(
            pn for pn, it in d.mbom.items.items()
            if "formed_in_place" in (getattr(it, "tags", None) or ())
        ),
        "o": [
            (
                o.seq,
                [c.line for c in o.consumes],
                list(o.fixtures),
                list(getattr(o, "fixtures_after_insert", ()) or ()),
                o.orientation,
                collide._canon_key_value(o.paths),
                collide._canon_key_value(o.move_with),
                list(getattr(o, "formed_in_place", ()) or ()),
            )
            for o in d.ordered_ops()
        ],
        "v": 1,
    }
    if meshes is not None or meshes_dir is not None:
        body["md"] = sorted(_mesh_content_digest(d, meshes=meshes, meshes_dir=meshes_dir).items())
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def _orthonormal_basis(u: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return unit vectors ``(v1, v2)`` forming a right-handed basis with unit vector ``u``."""
    u = u / float(np.linalg.norm(u))
    ref = np.array([1.0, 0.0, 0.0]) if abs(u[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
    v1 = np.cross(u, ref)
    v1 = v1 / float(np.linalg.norm(v1))
    v2 = np.cross(u, v1)
    return v1, v2


def _candidate_axes(inner: collide.Body) -> list[np.ndarray]:
    """World cardinal axes plus the major PCA axis of ``inner`` when oblique."""
    axes = [
        np.array([1.0, 0.0, 0.0], dtype=np.float64),
        np.array([0.0, 1.0, 0.0], dtype=np.float64),
        np.array([0.0, 0.0, 1.0], dtype=np.float64),
    ]
    if len(inner.v) >= 4:
        c = inner.v - inner.v.mean(axis=0)
        cov = (c.T @ c) / float(len(inner.v))
        eigvals, eigvecs = np.linalg.eigh(cov)
        major = eigvecs[:, int(np.argmax(eigvals))]
        n = float(np.linalg.norm(major))
        if n > 1e-9:
            major = major / n
            if all(abs(float(major @ ax)) < 0.98 for ax in axes):
                axes.append(major)
    return axes


def _slice_mesh_segments(
    v: np.ndarray,
    f: np.ndarray,
    u: np.ndarray,
    v1: np.ndarray,
    v2: np.ndarray,
    s0: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Intersect mesh triangles with the plane ``x . u == s0`` and project the resulting 2D
    segments into ``(v1, v2)``. Returns ``(seg_a, seg_b)`` each of shape ``(S, 2)``."""
    if len(f) == 0 or len(v) == 0:
        z = np.zeros((0, 2), dtype=np.float64)
        return z, z
    d = v @ u - s0
    d0 = d[f[:, 0]]
    d1 = d[f[:, 1]]
    d2 = d[f[:, 2]]
    mn = np.minimum(np.minimum(d0, d1), d2)
    mx = np.maximum(np.maximum(d0, d1), d2)
    cross = (mn <= 0.0) & (mx >= 0.0) & ~((mn == 0.0) & (mx == 0.0))
    if not cross.any():
        z = np.zeros((0, 2), dtype=np.float64)
        return z, z

    fc = f[cross]
    s0c = d0[cross]
    s1c = d1[cross]
    s2c = d2[cross]
    p0 = v[fc[:, 0]]
    p1 = v[fc[:, 1]]
    p2 = v[fc[:, 2]]

    # Collect edge crossings for edges (0,1), (1,2), (2,0)
    # Using strict sign split (>= 0 vs < 0) ensures every crossing triangle yields exactly 2 edges.
    b0 = s0c >= 0.0
    b1 = s1c >= 0.0
    b2 = s2c >= 0.0
    e01 = b0 != b1
    e12 = b1 != b2
    e20 = b2 != b0

    nt = len(fc)
    pts_a = np.empty((nt, 3), dtype=np.float64)
    pts_b = np.empty((nt, 3), dtype=np.float64)
    valid = np.zeros(nt, dtype=bool)

    def _lerp(pa: np.ndarray, pb: np.ndarray, da: np.ndarray, db: np.ndarray) -> np.ndarray:
        den = da - db
        t = np.where(np.abs(den) > 1e-15, da / np.where(np.abs(den) > 1e-15, den, 1.0), 0.5)
        return pa + t[:, None] * (pb - pa)

    # Case 1: edges (0,1) and (1,2)
    m1 = e01 & e12
    if m1.any():
        pts_a[m1] = _lerp(p0[m1], p1[m1], s0c[m1], s1c[m1])
        pts_b[m1] = _lerp(p1[m1], p2[m1], s1c[m1], s2c[m1])
        valid[m1] = True
    # Case 2: edges (1,2) and (2,0)
    m2 = e12 & e20 & ~m1
    if m2.any():
        pts_a[m2] = _lerp(p1[m2], p2[m2], s1c[m2], s2c[m2])
        pts_b[m2] = _lerp(p2[m2], p0[m2], s2c[m2], s0c[m2])
        valid[m2] = True
    # Case 3: edges (2,0) and (0,1)
    m3 = e20 & e01 & ~(m1 | m2)
    if m3.any():
        pts_a[m3] = _lerp(p2[m3], p0[m3], s2c[m3], s0c[m3])
        pts_b[m3] = _lerp(p0[m3], p1[m3], s0c[m3], s1c[m3])
        valid[m3] = True

    if not valid.any():
        z = np.zeros((0, 2), dtype=np.float64)
        return z, z

    pa = pts_a[valid]
    pb = pts_b[valid]
    a2 = np.column_stack([pa @ v1, pa @ v2])
    b2 = np.column_stack([pb @ v1, pb @ v2])
    lens = np.linalg.norm(b2 - a2, axis=1)
    keep = lens > 1e-7
    return a2[keep], b2[keep]


def _ray_hits_2d(
    origin: np.ndarray,
    seg_a: np.ndarray,
    seg_b: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Cast ``ENCLOSURE_RAYS`` radial rays from ``origin`` (shape ``(2,)``) against 2D segments
    ``(seg_a, seg_b)``. Returns ``(hit_mask, hit_counts, min_t)`` each of shape ``(ENCLOSURE_RAYS,)``."""
    if len(seg_a) == 0:
        return (
            np.zeros(ENCLOSURE_RAYS, dtype=bool),
            np.zeros(ENCLOSURE_RAYS, dtype=np.int32),
            np.full(ENCLOSURE_RAYS, np.inf, dtype=np.float64),
        )
    qa = seg_a - origin[None, :]  # (S, 2)
    e = seg_b - seg_a  # (S, 2)
    dx = _RAY_COS[:, None]
    dy = _RAY_SIN[:, None]
    ex = e[None, :, 0]
    ey = e[None, :, 1]
    qax = qa[None, :, 0]
    qay = qa[None, :, 1]

    det = dx * ey - dy * ex  # (R, S)
    ok_det = np.abs(det) > 1e-12
    safe_det = np.where(ok_det, det, 1.0)
    t = (qax * ey - qay * ex) / safe_det
    w = (qax * dy - qay * dx) / safe_det
    hit = ok_det & (t >= 1e-5) & (w >= -1e-7) & (w <= 1.0 + 1e-7)
    counts = hit.sum(axis=1).astype(np.int32)
    t_masked = np.where(hit, t, np.inf)
    min_t = t_masked.min(axis=1)
    return counts > 0, counts, min_t


def _point_in_2d_slice(pt: np.ndarray, seg_a: np.ndarray, seg_b: np.ndarray) -> bool:
    """True when 2D point ``pt`` lies inside the closed 2D cross-section ``(seg_a, seg_b)``
    (odd ray-crossing parity along majority of 5 non-axis directions)."""
    if len(seg_a) < 3:
        return False
    # 5 irrational-angle test rays to avoid vertex degeneracies
    angles = (0.314159, 1.47123, 2.5891, 3.9123, 5.1234)
    qa = seg_a - pt[None, :]
    e = seg_b - seg_a
    ex, ey = e[:, 0], e[:, 1]
    qax, qay = qa[:, 0], qa[:, 1]
    seg_len = np.hypot(ex, ey)
    odd_votes = 0
    for ang in angles:
        dx, dy = math.cos(ang), math.sin(ang)
        det = dx * ey - dy * ex
        ok = np.abs(det) > np.maximum(1e-9, 1e-9 * seg_len)
        if not ok.any():
            continue
        t = (qax[ok] * ey[ok] - qay[ok] * ex[ok]) / det[ok]
        w = (qax[ok] * dy - qay[ok] * dx) / det[ok]
        max_t = max(1e6, 100.0 * float(seg_len[ok].max(initial=1.0)))
        cnt = int(np.sum((t > 1e-6) & (t < max_t) & (w >= -1e-9) & (w < 1.0)))
        if cnt % 2 == 1:
            odd_votes += 1
    return odd_votes >= 3


def _slice_test_points(
    i_seg_a: np.ndarray,
    i_seg_b: np.ndarray,
    e_seg_a: np.ndarray,
    e_seg_b: np.ndarray,
    e_lo2: np.ndarray,
    e_hi2: np.ndarray,
) -> list[np.ndarray]:
    """Select representative 2D points that lie on/inside ``inner``'s actual solid material in the
    slice plane (never an empty concave shell center!) and strictly outside solid ``outer``."""
    if len(i_seg_a) == 0:
        return []
    mids = 0.5 * (i_seg_a + i_seg_b)
    in_e_box = (
        (mids[:, 0] > e_lo2[0] + 1e-3) & (mids[:, 0] < e_hi2[0] - 1e-3)
        & (mids[:, 1] > e_lo2[1] + 1e-3) & (mids[:, 1] < e_hi2[1] - 1e-3)
    )
    if not in_e_box.any():
        return []

    cands: list[np.ndarray] = []
    # 1) Centroid of inner slice ONLY IF it actually lies inside solid inner material
    cent = mids[in_e_box].mean(axis=0)
    if _point_in_2d_slice(cent, i_seg_a, i_seg_b) and not _point_in_2d_slice(cent, e_seg_a, e_seg_b):
        cands.append(cent)

    # 2) Interior points nudged inward from inner slice segment midpoints (handles thin/concave rods & keels)
    sub_a = i_seg_a[in_e_box]
    sub_b = i_seg_b[in_e_box]
    sub_m = mids[in_e_box]
    # Pick up to 8 spread-out segments (min/max along both axes + evenly spaced)
    n_sub = len(sub_m)
    pick_idx: list[int] = [
        int(np.argmin(sub_m[:, 0])),
        int(np.argmax(sub_m[:, 0])),
        int(np.argmin(sub_m[:, 1])),
        int(np.argmax(sub_m[:, 1])),
    ]
    if n_sub > 4:
        step = max(1, n_sub // 6)
        pick_idx.extend(range(0, n_sub, step))
    seen_i: set[int] = set()
    for idx in pick_idx:
        if idx in seen_i:
            continue
        seen_i.add(idx)
        edge = sub_b[idx] - sub_a[idx]
        elen = float(np.linalg.norm(edge))
        if elen <= 1e-7:
            continue
        # Test small inward normal offsets on both sides; keep whichever is inside inner & outside outer
        nrm = np.array([-edge[1], edge[0]], dtype=np.float64) / elen
        pt_m = sub_m[idx]
        added = False
        for eps in (0.15, 0.05):
            for sign in (1.0, -1.0):
                q = pt_m + sign * eps * nrm
                if _point_in_2d_slice(q, i_seg_a, i_seg_b) and not _point_in_2d_slice(q, e_seg_a, e_seg_b):
                    cands.append(q)
                    added = True
                    break
            if added:
                break
        if not added and not _point_in_2d_slice(pt_m, e_seg_a, e_seg_b):
            # Open thin-sheet inner body: surface midpoint itself
            cands.append(pt_m)
        if len(cands) >= 6:
            break
    return cands


def _detect_piece_enclosure(
    outer: collide.Body,
    inner: collide.Body,
) -> tuple[np.ndarray, int, np.ndarray | None, np.ndarray] | None:
    """Check whether connected body ``outer`` encloses connected body ``inner`` along any
    principal/oblique axis ``u``.

    Returns ``(u, n_blocked, gap_dir_3d, sample_pt_3d)`` for the strongest enclosure with
    ``n_blocked >= HAIRLINE_MIN_BLOCKED`` (out of ``ENCLOSURE_RAYS = 360``), else ``None``.
    """
    # Necessary broad-phase condition: outer and inner AABBs must overlap on all 3 axes
    if np.any(outer.lo > inner.hi - 0.1) or np.any(inner.lo > outer.hi - 0.1):
        return None

    best: tuple[int, float, np.ndarray, np.ndarray | None, np.ndarray] | None = None
    for u in _candidate_axes(inner):
        ep = outer.v @ u
        ip = inner.v @ u
        e_lo, e_hi = float(ep.min()), float(ep.max())
        i_lo, i_hi = float(ip.min()), float(ip.max())
        ov_lo = max(e_lo, i_lo)
        ov_hi = min(e_hi, i_hi)
        ov_span = ov_hi - ov_lo
        if ov_span < MIN_AXIAL_OVERLAP_MM:
            continue

        v1, v2 = _orthonormal_basis(u)
        # Test mid-plane first, then quarter planes if needed
        for frac in (0.50, 0.25, 0.75):
            s0 = ov_lo + frac * ov_span + 1.37e-4
            if s0 <= ov_lo or s0 >= ov_hi:
                s0 = 0.5 * (ov_lo + ov_hi)
            e_a, e_b = _slice_mesh_segments(outer.v, outer.f, u, v1, v2, s0)
            if len(e_a) < 3:
                continue
            i_a, i_b = _slice_mesh_segments(inner.v, inner.f, u, v1, v2, s0)
            if len(i_a) == 0:
                continue

            e_pts = np.vstack([e_a, e_b])
            e_lo2 = e_pts.min(axis=0)
            e_hi2 = e_pts.max(axis=0)
            pts2 = _slice_test_points(i_a, i_b, e_a, e_b, e_lo2, e_hi2)
            if not pts2:
                continue

            for p2 in pts2:
                hit_mask, _counts, min_t = _ray_hits_2d(p2, e_a, e_b)
                n_blk = int(hit_mask.sum())
                if n_blk < HAIRLINE_MIN_BLOCKED:
                    continue
                # Double-check in 3D that this test point is NOT inside solid `outer`
                p3 = s0 * u + p2[0] * v1 + p2[1] * v2
                if outer.is_closed and len(outer.f) > 0:
                    w_out, amb_out = outer.tri_bvh.ray_inside_batch(p3.reshape(1, 3))
                    if w_out[0] >= 1 and not amb_out[0]:
                        continue
                gap_dir_3d: np.ndarray | None = None
                if n_blk < ENCLOSURE_RAYS:
                    open_ang = _RAY_ANGLES[~hit_mask]
                    gx = float(np.cos(open_ang).mean())
                    gy = float(np.sin(open_ang).mean())
                    gn = math.hypot(gx, gy)
                    if gn > 1e-6:
                        g2 = np.array([gx / gn, gy / gn], dtype=np.float64)
                        gap_dir_3d = g2[0] * v1 + g2[1] * v2
                        # Distinguish a true hairline slit from a wide access hatch / open bay:
                        # compute linear opening width at the outer wall vs inner's transverse width.
                        perp2 = np.array([-g2[1], g2[0]], dtype=np.float64)
                        i_pts2 = np.vstack([i_a, i_b])
                        inner_w = float(np.ptp(i_pts2 @ perp2))
                        finite_t = min_t[hit_mask & np.isfinite(min_t)]
                        r_wall = float(np.median(finite_t)) if len(finite_t) > 0 else 0.0
                        open_rad = (ENCLOSURE_RAYS - n_blk) * (2.0 * math.pi / ENCLOSURE_RAYS)
                        gap_width_mm = 2.0 * r_wall * math.sin(0.5 * open_rad)
                        if gap_width_mm > inner_w + HAIRLINE_CLEARANCE_MM and gap_width_mm > 15.0:
                            continue
                # Prefer 360-deg closed loops, then longer axial span of inner along u
                score_len = i_hi - i_lo
                if best is None or (n_blk, score_len) > (best[0], best[1]):
                    best = (n_blk, score_len, u, gap_dir_3d, p3)
            if best is not None and best[0] == ENCLOSURE_RAYS:
                break
        if best is not None and best[0] == ENCLOSURE_RAYS:
            break

    if best is None:
        return None
    return best[2], best[0], best[3], best[4]


def _detect_enclosure(
    outer: collide.Body,
    inner: collide.Body,
) -> tuple[np.ndarray, int, np.ndarray | None, np.ndarray, collide.Body, collide.Body] | None:
    """Piece-aware enclosure detection between ``outer`` and ``inner``.
    Returns ``(u, n_blocked, gap_dir_3d, sample_pt_3d, outer_piece, inner_piece)``."""
    if np.any(outer.lo > inner.hi - 0.1) or np.any(inner.lo > outer.hi - 0.1):
        return None
    best: tuple[int, np.ndarray, np.ndarray | None, np.ndarray, collide.Body, collide.Body] | None = None
    for po in outer.pieces:
        for pi in inner.pieces:
            res = _detect_piece_enclosure(po, pi)
            if res is None:
                continue
            u, n_blk, gap_dir, p3 = res
            if best is None or n_blk > best[0]:
                best = (n_blk, u, gap_dir, p3, po, pi)
            if n_blk == ENCLOSURE_RAYS:
                return u, n_blk, gap_dir, p3, po, pi
    if best is None:
        return None
    return best[1], best[0], best[2], best[3], best[4], best[5]


def _path_product_points(path_world: list[list[float]], R: np.ndarray) -> list[np.ndarray]:
    return [R.T @ np.asarray(p, dtype=np.float64) for p in path_world]


def _path_length(pts_prod: list[np.ndarray]) -> float:
    if len(pts_prod) < 2:
        return 0.0
    return sum(float(np.linalg.norm(pts_prod[i + 1] - pts_prod[i])) for i in range(len(pts_prod) - 1))


def _final_arrival_dir(pts_prod: list[np.ndarray]) -> tuple[np.ndarray | None, np.ndarray]:
    """Return ``(unit_dir, seg_start)`` for the primary arrival segment into ``pts_prod[-1]``.
    If a multi-segment path ends with a tiny seating drop (``<= MICRO_SEAT_MM = 5 mm``) after a
    long straight approach (e.g. sliding 600 mm down a tube then dropping 3 mm onto a frame),
    uses the main preceding segment as the threading approach."""
    if len(pts_prod) < 2:
        return None, (pts_prod[0] if pts_prod else np.zeros(3))
    # Collect non-zero segments
    segs: list[tuple[np.ndarray, np.ndarray, float]] = []
    for i in range(len(pts_prod) - 1):
        v = pts_prod[i + 1] - pts_prod[i]
        n = float(np.linalg.norm(v))
        if n > 1e-6:
            segs.append((pts_prod[i], v / n, n))
    if not segs:
        return None, pts_prod[0]
    if len(segs) >= 2 and segs[-1][2] <= MICRO_SEAT_MM and segs[-2][2] >= 5.0 * segs[-1][2]:
        return segs[-2][1], segs[-2][0]
    return segs[-1][1], segs[-1][0]


def _ensure_exact_env(b: collide.Body) -> None:
    """Attach exact ``tri_bvh`` as ``_env_bvh`` without expensive decimation Hausdorff bounds."""
    for p in b.pieces:
        if p._env_bvh is None:
            p.decimation_error_mm = 0.0
            p._env_bvh = p.tri_bvh


MICRO_SEAT_MM = 0.5


def _engagement_tol(tol: float, d_seat: float, in_engage: bool) -> float:
    """Cap engagement-zone tolerance so mis-placed parts never disable swept collision detection."""
    if not in_engage:
        return tol
    return max(tol, min(d_seat + MICRO_SEAT_MM, 2.0 * tol + MICRO_SEAT_MM))


def _sweep_segment_hits(
    bk: collide.Body,
    obstacles: Iterable[str],
    bodies: dict[str, collide.Body],
    obs_tree: bvh_mod.AABBTree,
    obs_tuple: tuple[str, ...],
    off_start: np.ndarray,
    off_end: np.ndarray,
    tol: float,
    step_mm: float,
    *,
    skip_near_seat: dict[str, tuple[float, float]] | None = None,
    include_end: bool = False,
    check_tunneling: bool = True,
) -> tuple[str, float, np.ndarray | None, float] | None:
    """Sweep body ``bk`` linearly from ``off_start`` to ``off_end`` against ``obs_tuple``.
    Returns ``(obs_key, depth_mm, at_pt, frac)`` on first hit, else ``None``."""
    delta = off_end - off_start
    seg_len = float(np.linalg.norm(delta))
    if seg_len <= 1e-9:
        return None
    d_hat = np.abs(delta) / seg_len
    sw_lo = np.minimum(off_start, off_end)
    sw_hi = np.maximum(off_start, off_end)
    bk_ext_d = float(d_hat @ (bk.hi - bk.lo))
    # Partition long diagonal sweeps into conservative directional slabs using d_hat
    n_off_axes = int(np.count_nonzero(d_hat > 0.1))
    if n_off_axes >= 2 and seg_len > max(2.0 * max(bk_ext_d, 1.0), 50.0):
        n_slabs = min(8, max(2, int(math.ceil(seg_len / max(float(np.max(bk.hi - bk.lo)), 50.0)))))
        cand_set: set[int] = set()
        for si in range(n_slabs):
            sa = off_start + (si / float(n_slabs)) * delta
            sb = off_start + ((si + 1) / float(n_slabs)) * delta
            slab_lo = np.minimum(sa, sb)
            slab_hi = np.maximum(sa, sb)
            hits_idx = obs_tree.query_box(bk.lo + slab_lo, bk.hi + slab_hi, tol=tol)
            if len(hits_idx):
                cand_set.update(int(x) for x in hits_idx)
        cand_idx = np.array(sorted(cand_set), dtype=np.int32)
    else:
        cand_idx = obs_tree.query_box(bk.lo + sw_lo, bk.hi + sw_hi, tol=tol)
    if len(cand_idx) == 0:
        return None
    cand_obs = [obs_tuple[int(i)] for i in cand_idx]
    _ensure_exact_env(bk)
    for o in cand_obs:
        _ensure_exact_env(bodies[o])
    cand_obs = [o for o in cand_obs if collide._pair_swept_may_overlap(bk, bodies[o], sw_lo, sw_hi, tol)]
    if not cand_obs:
        return None

    n_steps = max(2, int(math.ceil(seg_len / max(step_mm, 1.0))))
    end_idx = n_steps + 1 if include_end else n_steps
    prev_off: np.ndarray | None = None
    prev_frac: float | None = None
    for si in range(end_idx):
        frac = si / float(n_steps)
        off = off_start + frac * delta
        dist_seat = float(np.linalg.norm(off))
        k_lo = bk.lo + off
        k_hi = bk.hi + off
        for o in cand_obs:
            bo = bodies[o]
            d_seat = 0.0
            engage = 0.0
            if skip_near_seat and o in skip_near_seat:
                d_seat, engage = skip_near_seat[o]
            in_engage = engage > 0.0 and dist_seat <= engage
            eff_tol = _engagement_tol(tol, d_seat, in_engage)
            if not (np.any(k_lo > bo.hi - eff_tol) or np.any(bo.lo > k_hi - eff_tol)):
                dep, at = collide.overlap(bk, bo, eff_tol, shift=off, early_exit=True)
                if dep > 0.0:
                    return o, dep, at, frac
            if check_tunneling and prev_off is not None and prev_frac is not None:
                step_d = float(np.linalg.norm(off - prev_off))
                thresh = step_d + 2.0 * eff_tol
                bo_ext_d = float(d_hat @ (bo.hi - bo.lo))
                if (
                    bk.min_dim_mm > 0.0
                    and bo.min_dim_mm > 0.0
                    and bk_ext_d < thresh
                    and bo_ext_d < thresh
                ):
                    sub_step = max(0.5, 0.5 * min(bk.min_dim_mm, bo.min_dim_mm))
                    dep, at, sub_f = collide._thin_wall_bisect_hit(
                        bk, bo, eff_tol, prev_off, off, prev_frac, frac, sub_step, max_depth=3
                    )
                    if dep > 0.0:
                        return o, dep, at, sub_f
        prev_off = off
        prev_frac = frac
    return None


def _staging_is_trapped(
    bk: collide.Body,
    off_start: np.ndarray,
    arr_dir: np.ndarray | None,
    obs_tuple: tuple[str, ...],
    bodies: dict[str, collide.Body],
    obs_tree: bvh_mod.AABBTree,
    asm_lo: np.ndarray,
    asm_hi: np.ndarray,
    tol: float,
) -> str | None:
    """Return a blocking obstacle key if ``bk + off_start`` is completely trapped inside a closed
    cavity of ``obs_tuple`` (cannot translate straight out past ``[asm_lo, asm_hi]`` along any of
    14+ directions without colliding), else ``None``."""
    s_lo = bk.lo + off_start
    s_hi = bk.hi + off_start
    # Already outside the overall assembly AABB on at least one axis -> trivially reachable
    if np.any(s_lo >= asm_hi - tol) or np.any(s_hi <= asm_lo + tol):
        return None

    raw_dirs: list[np.ndarray] = []
    if arr_dir is not None and float(np.linalg.norm(arr_dir)) > 1e-6:
        raw_dirs.append(-arr_dir / float(np.linalg.norm(arr_dir)))
    for d_vec in _CARDINAL_DIRS:
        raw_dirs.append(d_vec)
    for d_vec in _DIAG_DIRS:
        raw_dirs.append(d_vec)

    # Pre-score every candidate escape direction by (AABB candidate count, escape distance):
    # Any direction with 0 obstacle AABB hits escapes IMMEDIATELY in <0.01 ms with zero BVH/overlap work!
    scored: list[tuple[int, float, np.ndarray, np.ndarray]] = []
    for d_esc in raw_dirs:
        dists: list[float] = []
        for ax in range(3):
            c = float(d_esc[ax])
            if c > 1e-6:
                dists.append(max(0.0, (asm_hi[ax] - s_lo[ax]) / c))
            elif c < -1e-6:
                dists.append(max(0.0, (s_hi[ax] - asm_lo[ax]) / (-c)))
        if not dists:
            continue
        L_esc = min(dists) + 10.0
        off_out = off_start + L_esc * d_esc
        sw_lo = np.minimum(off_start, off_out)
        sw_hi = np.maximum(off_start, off_out)
        cand_idx = obs_tree.query_box(bk.lo + sw_lo, bk.hi + sw_hi, tol=tol)
        if len(cand_idx) == 0:
            return None  # Zero obstacles along this straight escape corridor!
        scored.append((len(cand_idx), L_esc, off_out, d_esc))

    scored.sort(key=lambda item: (item[0], item[1]))
    first_blocker: str | None = None
    eff_min_dim = bk.min_dim_mm if bk.min_dim_mm > 0.0 else float(np.min(bk.hi - bk.lo))
    step_esc = min(20.0, max(2.0, 0.5 * max(eff_min_dim, 2.0)))
    for _ncand, _lesc, off_out, _d_esc in scored:
        hit = _sweep_segment_hits(
            bk,
            obs_tuple,
            bodies,
            obs_tree,
            obs_tuple,
            off_start,
            off_out,
            tol,
            step_esc,
            include_end=True,
            check_tunneling=bool(bk.is_thin),
        )
        if hit is None:
            return None  # Found a clean straight escape ray from staging to outside the assembly!
        if first_blocker is None:
            first_blocker = hit[0]
    return first_blocker or (obs_tuple[0] if obs_tuple else "")


def _check_strict_swept_path(
    op_seq: int,
    lead: str,
    keys: list[str],
    obs_tuple: tuple[str, ...],
    bodies: dict[str, collide.Body],
    obs_tree: bvh_mod.AABBTree,
    path_world: list[list[float]],
    R: np.ndarray,
    tol: float,
    step_mm: float,
    allow_map: dict[tuple[str, str], tuple[float, float]],
    d: AssemblyDraft,
) -> FeasibilityFinding | None:
    """Strict swept path check: sweeps EVERY station (including StepPlayer
    frames) against ALL currently placed solids + active fixtures, INCLUDING target mates and
    ``allow_overlap`` pairs outside their final seating engagement zone."""
    stations = collide._stations(path_world, R, step_mm)
    if not stations or not obs_tuple:
        return None
    offs = np.asarray([of for _, of in stations], dtype=np.float64)
    fracs = [fr for fr, _ in stations]
    min_off = offs.min(axis=0)
    max_off = offs.max(axis=0)

    key_obs: list[tuple[str, list[str]]] = []
    for k in keys:
        bk = bodies[k]
        cand_idx = obs_tree.query_box(bk.lo + min_off, bk.hi + max_off, tol=tol)
        if len(cand_idx) == 0:
            continue
        obs_list = [obs_tuple[int(i)] for i in cand_idx]
        key_obs.append((k, obs_list))
    if not key_obs:
        return None

    stride = max(1, int(round(max(collide.COARSE_STEP_MM, step_mm) / max(step_mm, 1e-6))))
    n_st = len(offs)
    for s0 in range(0, n_st, stride):
        s1 = min(n_st - 1, s0 + stride - 1)
        lo_i = max(0, s0 - 1)
        sub = offs[lo_i:s1 + 1]
        c_lo = sub.min(axis=0)
        c_hi = sub.max(axis=0)

        flagged: list[tuple[str, list[str]]] = []
        for k, obs_list in key_obs:
            bk = bodies[k]
            _ensure_exact_env(bk)
            for o in obs_list:
                _ensure_exact_env(bodies[o])
            cand_o = [o for o in obs_list if collide._pair_swept_may_overlap(bk, bodies[o], c_lo, c_hi, tol)]
            if cand_o:
                flagged.append((k, cand_o))
        if not flagged:
            continue

        for si in range(s0, s1 + 1):
            off = offs[si]
            dist_seat = float(np.linalg.norm(off))
            prev_off = offs[si - 1] if si > 0 else None
            prev_frac = fracs[si - 1] if si > 0 else None
            for k, cand_o in flagged:
                bk = bodies[k]
                k_lo = bk.lo + off
                k_hi = bk.hi + off
                for o in cand_o:
                    bo = bodies[o]
                    d_seat, engage = allow_map.get((k, o), (0.0, 0.0))
                    in_engage = engage > 0.0 and dist_seat <= engage
                    eff_tol = _engagement_tol(tol, d_seat, in_engage)
                    if not (np.any(k_lo > bo.hi - eff_tol) or np.any(bo.lo > k_hi - eff_tol)):
                        dep, at = collide.overlap(bk, bo, eff_tol, shift=off, early_exit=True)
                        if dep > 0.0:
                            pct = round(fracs[si] * 100.0)
                            note = " (target mate / allow_overlap transit pass-through)" if (k, o) in allow_map else ""
                            return FeasibilityFinding(
                                kind="path_through_solid",
                                op=op_seq,
                                a=lead,
                                b=o,
                                depth_mm=round(float(dep), 2),
                                fraction=round(float(fracs[si]), 3),
                                at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                                detail=(
                                    f"Op {op_seq}: {collide._label(d, lead)} insertion path passes through "
                                    f"{collide._label(d, o)} at {pct} % of move ({dep:.2f} mm overlap){note}"
                                ),
                            )
                    if prev_off is not None and prev_frac is not None:
                        delta_s = off - prev_off
                        seg_len = float(np.linalg.norm(delta_s))
                        if seg_len > 1e-6:
                            d_hat = np.abs(delta_s) / seg_len
                            thresh = seg_len + 2.0 * eff_tol
                            bk_ext_d = float(d_hat @ (bk.hi - bk.lo))
                            bo_ext_d = float(d_hat @ (bo.hi - bo.lo))
                            if (
                                bk.min_dim_mm > 0.0
                                and bo.min_dim_mm > 0.0
                                and bk_ext_d < thresh
                                and bo_ext_d < thresh
                            ):
                                sub_step = max(0.5, 0.5 * min(bk.min_dim_mm, bo.min_dim_mm))
                                dep, at, sub_f = collide._thin_wall_bisect_hit(
                                    bk, bo, eff_tol, prev_off, off, prev_frac, fracs[si], sub_step, max_depth=3
                                )
                                if dep > 0.0:
                                    pct = round(sub_f * 100.0)
                                    return FeasibilityFinding(
                                        kind="path_through_solid",
                                        op=op_seq,
                                        a=lead,
                                        b=o,
                                        depth_mm=round(float(dep), 2),
                                        fraction=round(float(sub_f), 3),
                                        at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                                        detail=(
                                            f"Op {op_seq}: {collide._label(d, lead)} insertion path tunnels through "
                                            f"{collide._label(d, o)} at {pct} % of move ({dep:.2f} mm overlap)"
                                        ),
                                    )
    return None


def _check_axial_threading(
    op_seq: int,
    lead: str,
    k: str,
    o: str,
    role: str,
    u: np.ndarray,
    n_blk: int,
    gap_dir: np.ndarray | None,
    sample_pt: np.ndarray,
    pts_prod: list[np.ndarray],
    bodies: dict[str, collide.Body],
    obs_tuple: tuple[str, ...],
    obs_tree: bvh_mod.AABBTree,
    tol: float,
    step_mm: float,
    is_formed_in_place: bool,
    d: AssemblyDraft,
    path_already_clear: bool = False,
    moving_piece: collide.Body | None = None,
    mate_piece: collide.Body | None = None,
) -> FeasibilityFinding | None:
    """Validate that an enclosed/enclosing pair ``(k, o)`` along axis ``u`` arrives axially from
    an unobstructed end (or cleanly through a non-binding open slit), else return a
    ``threading_blocked`` finding."""
    bk = bodies[k]
    bo = bodies[o]
    mk = moving_piece if moving_piece is not None else bk
    mo = mate_piece if mate_piece is not None else bo
    enc_deg = round(360.0 * n_blk / ENCLOSURE_RAYS, 1)

    m_proj = mk.v @ u
    o_proj = mo.v @ u
    m_lo, m_hi = float(m_proj.min()), float(m_proj.max())
    o_lo, o_hi = float(o_proj.min()), float(o_proj.max())

    # Local transverse footprint bounds of `mo` within `mk`'s (v1, v2) footprint:
    # Shrink slightly inward (-0.2 mm) so an adjacent perpendicular wall touching the outer edge
    # of `mk` (e.g. a perpendicular flange beside a seated tray) is not mistaken for
    # a post protruding through the hole.
    v1, v2 = _orthonormal_basis(u)
    m_v1, m_v2 = mk.v @ v1, mk.v @ v2
    pad1 = min(0.2, 0.05 * float(m_v1.max() - m_v1.min()))
    pad2 = min(0.2, 0.05 * float(m_v2.max() - m_v2.min()))
    m1_lo, m1_hi = float(m_v1.min()) + pad1, float(m_v1.max()) - pad1
    m2_lo, m2_hi = float(m_v2.min()) + pad2, float(m_v2.max()) - pad2
    o_pts = mo.pts if len(mo.pts) > 0 else mo.v
    o_p1, o_p2 = o_pts @ v1, o_pts @ v2
    in_fp = (o_p1 >= m1_lo) & (o_p1 <= m1_hi) & (o_p2 >= m2_lo) & (o_p2 <= m2_hi)
    if in_fp.any():
        o_local = o_pts[in_fp] @ u
        o_lo_req, o_hi_req = float(o_local.min()), float(o_local.max())
    else:
        o_lo_req, o_hi_req = o_lo, o_hi

    # Formed-in-place wrap/layup exception (e.g. flat sheet folded around internal skeleton):
    # allowed ONLY if the already-placed body does not protrude out BOTH ends of the wrap along u
    # (which would mean a rigid spar/rod already pierces through a closed hole in the wrap).
    if is_formed_in_place and role == "placed_encloses_moving":
        # Wet lay-up / flexible plies applied inside an enclosing shell (e.g. edge frame / splice)
        return None
    if is_formed_in_place and role == "moving_encloses_placed":
        protrudes_both = (o_lo < m_lo - PROTRUSION_MM) and (o_hi > m_hi + PROTRUSION_MM)
        if not protrudes_both:
            return None
        return FeasibilityFinding(
            kind="threading_blocked",
            op=op_seq,
            a=lead,
            b=o,
            at=tuple(round(float(x), 1) for x in sample_pt),
            axis=tuple(round(float(x), 3) for x in u),
            enclosure_deg=enc_deg,
            detail=(
                f"Op {op_seq}: {collide._label(d, lead)} threading blocked — already-placed "
                f"{collide._label(d, o)} protrudes through a closed hole ({enc_deg:g} deg) on both sides "
                f"along axis [{u[0]:.2f}, {u[1]:.2f}, {u[2]:.2f}]; install {collide._label(d, lead)} before "
                f"{collide._label(d, o)}"
            ),
        )

    arr_dir, seg_start = _final_arrival_dir(pts_prod)
    who_enc = (
        f"{collide._label(d, lead)} encloses {collide._label(d, o)}"
        if role == "moving_encloses_placed"
        else f"{collide._label(d, o)} encloses {collide._label(d, lead)}"
    )

    def _fail(reason: str) -> FeasibilityFinding:
        return FeasibilityFinding(
            kind="threading_blocked",
            op=op_seq,
            a=lead,
            b=o,
            at=tuple(round(float(x), 1) for x in sample_pt),
            axis=tuple(round(float(x), 3) for x in u),
            enclosure_deg=enc_deg,
            detail=f"Op {op_seq}: {who_enc} ({enc_deg:g} deg) — threading blocked: {reason}",
        )

    if arr_dir is None:
        return _fail("no insertion motion along the enclosed axis")

    # Small internal component entering a hollow enclosing shell from OUTSIDE through an open
    # access hatch along a verified collision-free multi-segment path (e.g., drop through a top
    # access hatch, then slide forward onto an internal mounting face). Never applies to moving_encloses_placed rings.
    if role == "placed_encloses_moving" and path_already_clear and len(pts_prod) >= 3:
        s0 = pts_prod[0]
        # Require staging outside mate AABB (not merely grazing) AND verified clear entry outside engagement
        strictly_outside = bool(np.any(bk.lo + s0 >= bo.hi + tol) or np.any(bk.hi + s0 <= bo.lo - tol))
        if strictly_outside:
            hatch_hit = _sweep_segment_hits(
                bk, (o,), bodies, bvh_mod.AABBTree.build(bo.lo[None], bo.hi[None]), (o,),
                s0, pts_prod[1], tol, step_mm, skip_near_seat=None, include_end=True,
            )
            if hatch_hit is None:
                return None

    # Helper: check whether pure axial threading from an unobstructed end succeeds
    def _axial_check() -> str | None:
        cos_u = float(arr_dir @ u)
        if abs(cos_u) < AXIAL_COS_MIN:
            return (
                f"arrives along [{arr_dir[0]:.2f}, {arr_dir[1]:.2f}, {arr_dir[2]:.2f}] instead of "
                f"axially along [{u[0]:.2f}, {u[1]:.2f}, {u[2]:.2f}]"
            )
        # Arrival moving along -u (cos_u < 0) must start beyond +u end of mate;
        # arrival moving along +u (cos_u > 0) must start beyond -u end of mate.
        wp_proj = float(seg_start @ u)
        if cos_u < 0.0:
            # Moving toward -u => start must clear +u end: (m_lo + wp_proj) >= o_hi_req - 1.0
            if m_lo + wp_proj < o_hi_req - 1.0:
                need = (o_hi_req - m_lo)
                got = wp_proj
                return (
                    f"staging/final-approach start is still overlapping {collide._label(d, o)} along +axis "
                    f"(offset {got:.1f} mm < required {need:.1f} mm to clear unobstructed end)"
                )
        else:
            # Moving toward +u => start must clear -u end: (m_hi + wp_proj) <= o_lo_req + 1.0
            if m_hi + wp_proj > o_lo_req + 1.0:
                need = (m_hi - o_lo_req)
                got = -wp_proj
                return (
                    f"staging/final-approach start is still overlapping {collide._label(d, o)} along -axis "
                    f"(offset {got:.1f} mm < required {need:.1f} mm to clear unobstructed end)"
                )
        # Always verify the pure axial corridor seg_start -> [0, 0, 0] regardless of declared multi-segment paths
        hit = _sweep_segment_hits(
            bk,
            obs_tuple,
            bodies,
            obs_tree,
            obs_tuple,
            seg_start,
            np.zeros(3, dtype=np.float64),
            tol,
            step_mm,
            include_end=False,
        )
        if hit is not None:
            hit_obs, dep, _at, frac = hit
            return (
                f"axial end is obstructed by {collide._label(d, hit_obs)} at {round(frac * 100)} % "
                f"({dep:.2f} mm overlap)"
            )
        return None

    # Closed loop (360 deg): MUST thread axially from an unobstructed end
    if n_blk >= ENCLOSURE_RAYS:
        err = _axial_check()
        return _fail(err) if err is not None else None

    # Near-closed hairline-slit ring (345..359 deg, e.g. narrow slit over a spine plate):
    # Valid if EITHER it threads cleanly from an unobstructed axial end OR it enters straight
    # along the slit opening direction without a multi-segment dogleg or obstacle hit.
    axial_err = _axial_check()
    if axial_err is None:
        return None

    if gap_dir is not None:
        expected_slit_dir = gap_dir if role == "moving_encloses_placed" else -gap_dir
        slit_align = float(arr_dir @ expected_slit_dir)
        # Must arrive directly along the slit direction (single straight move into seated pose)
        non_zero_segs = sum(
            1 for i in range(len(pts_prod) - 1) if float(np.linalg.norm(pts_prod[i + 1] - pts_prod[i])) > 1e-3
        )
        if slit_align >= AXIAL_COS_MIN and non_zero_segs == 1:
            # Verify straight slit drop starts clear of the mate and hits zero obstacles
            if path_already_clear:
                hit = None
            else:
                hit = _sweep_segment_hits(
                    bk,
                    obs_tuple,
                    bodies,
                    obs_tree,
                    obs_tuple,
                    seg_start,
                    np.zeros(3, dtype=np.float64),
                    tol,
                    step_mm,
                    include_end=False,
                )
            if hit is None:
                # Verify start is clear of the mate along the slit direction
                _ensure_exact_env(bk)
                _ensure_exact_env(bo)
                dep0, _ = collide.overlap(bk, bo, tol, shift=seg_start, early_exit=True)
                if dep0 <= 0.0:
                    return None
        return _fail(
            f"near-closed ring ({enc_deg:g} deg, hairline slit along "
            f"[{expected_slit_dir[0]:.2f}, {expected_slit_dir[1]:.2f}, {expected_slit_dir[2]:.2f}]) "
            f"cannot thread axially ({axial_err}) and does not enter cleanly straight through the slit"
        )

    return _fail(axial_err)


def analyse(
    d: AssemblyDraft,
    meshes: dict,
    contacts_key: str = "",
    *,
    reuse_collisions: bool = True,
    workers: int | None = None,
) -> FeasibilityReport:
    """Run ASM-13 assembly feasibility checks across all ops on the real placed meshes.

    When ``reuse_collisions=True`` and ``d.collisions`` matches the current draft's
    ``collisions_key``, already-verified ASM-10 swept results are reused for non-``allow_overlap``
    pairs while ALL ``allow_overlap`` / target-mate pairs, degenerate paths, staging-cavity
    reachability, and topological enclosure / axial threading checks are freshly evaluated.
    """
    tol = float(d.tolerances.get("interference_mm", collide.INTERFERENCE_MM))
    step = float(d.tolerances.get("path_step_mm", collide.PATH_STEP_MM))
    clear = float(d.tolerances.get("path_clearance_mm", 0.0))
    min_path_mm = float(d.tolerances.get("min_path_mm", MIN_PATH_LEN_MM))
    path_tol = tol + clear

    eff_ck = contacts_key or (d.contacts.key if d.contacts is not None else "")
    out = FeasibilityReport(key=feasibility_key(d, eff_ck), tol_mm=tol, step_mm=step)
    bodies, out.unchecked = collide._bodies(d, meshes)
    if not bodies:
        return out

    n_workers = collide.resolve_workers(workers, d.tolerances)

    # Reuse matching ASM-10 path clashes for non-allow_overlap obstacles when available
    asm10_path_hits: dict[tuple[int, str], object] = {}
    can_reuse_asm10 = False
    if reuse_collisions and d.collisions is not None:
        if d.collisions.key == collide.collisions_key(d, eff_ck):
            can_reuse_asm10 = True
            for cl in d.collisions.clashes:
                if cl.kind == "path":
                    asm10_path_hits.setdefault((cl.op, cl.a), cl)

    for i, k in enumerate(sorted(bodies)):
        b = bodies[k]
        b.sample(None, seed=i + 1)
        if n_workers > 1:
            _ensure_exact_env(b)

    under: dict[str, list[str]] = {}
    for k in sorted(bodies):
        if not k.startswith("fx:"):
            for lid in k.split("/"):
                under.setdefault(lid, []).append(k)

    obs_cache = collide._OpObstacleCache(bodies)
    owners = op_owners(d)
    installed: dict[str, list[str]] = {}
    active: dict[str, list[str]] = {}
    orient: dict[str, str] = {}
    findings: list[FeasibilityFinding] = []

    for op in d.ordered_ops():
        ctx = owners[op.seq]
        try:
            name = normal_orientation(op.orientation) or orient.get(ctx, "upright")
        except ValueError:
            name = orient.get(ctx, "upright")
        orient[ctx] = name
        R = orientation_matrix(name)

        if op.fixtures:
            active[ctx] = list(op.fixtures)
        fx = [fixture_key(f) for f in active.get(ctx, []) if fixture_key(f) in bodies]
        raw_after = getattr(op, "fixtures_after_insert", None) or ()
        after_pns = [str(f)[3:] if str(f).startswith("fx:") else str(f) for f in raw_after]
        after_keys = {fixture_key(f) for f in after_pns if fixture_key(f) in bodies}
        fx_sweep = [f for f in fx if f not in after_keys]

        formed_set = set(getattr(op, "formed_in_place", None) or ())
        have = installed.setdefault(ctx, [])
        placed_now: list[str] = []
        groups: dict[str, list[str]] = {}
        for c in op.consumes:
            groups.setdefault(op.move_with.get(c.line, c.line), []).append(c.line)

        def _line_is_fip(lid: str) -> bool:
            if lid in formed_set:
                return True
            ln_obj = d.mbom.line(lid)
            it_obj = d.mbom.items.get(ln_obj.child) if ln_obj else None
            return bool(it_obj and "formed_in_place" in (getattr(it_obj, "tags", None) or ()))

        for lead, lines in groups.items():
            keys = [k for ln in lines for k in under.get(ln, []) if k not in have and k not in placed_now]
            if not keys:
                continue
            given = op.paths.get(lead)
            blo = np.min([bodies[k].lo for k in keys], axis=0)
            bhi = np.max([bodies[k].hi for k in keys], axis=0)
            path = given or collide.default_path(blo, bhi, R)
            pts_prod = _path_product_points(path, R)
            total_len = _path_length(pts_prod)
            is_fip = all(_line_is_fip(ln) for ln in dict.fromkeys([lead, *lines]))
            rigid_keys = [
                k for ln in lines if not _line_is_fip(ln)
                for k in under.get(ln, []) if k not in have and k not in placed_now
            ]
            fip_key_set = set(keys) - set(rigid_keys)

            obs_tuple = tuple(fx_sweep + have + placed_now)
            if obs_tuple:
                obs_tree = obs_cache.get(obs_tuple)
                # Build seated allow_overlap engagement margins (never skip transit!)
                allow_map: dict[tuple[str, str], tuple[float, float]] = {}
                if d.allow_overlap:
                    for k in rigid_keys:
                        for o in obs_tuple:
                            if collide._allowed(d, k, o):
                                _ensure_exact_env(bodies[k])
                                _ensure_exact_env(bodies[o])
                                d_seat, _ = collide.overlap(bodies[k], bodies[o], tol, early_exit=False)
                                if d_seat > tol:
                                    # Fixture locator pins engage skin holes over pin height (<= 12 mm)
                                    if o.startswith("fx:") and float(np.min(bodies[o].hi - bodies[o].lo)) <= 12.0:
                                        engage = min(12.0, float(np.max(bodies[o].hi - bodies[o].lo)))
                                    else:
                                        capped_seat = min(d_seat, 2.0 * tol + MICRO_SEAT_MM)
                                        engage = max(2.0, min(12.0, 2.0 * capped_seat + 1.0))
                                elif o.startswith("fx:"):
                                    # Faceted thin-shell-on-curved-cradle seating zone (allow_overlap fixture only, <=1.5 mm from seat)
                                    d_seat = max(d_seat, 0.35)
                                    engage = 1.5
                                else:
                                    engage = 0.0
                                allow_map[(k, o)] = (d_seat, engage)

                # (a1) Degenerate / zero-length path check
                if not is_fip and total_len < min_path_mm:
                    findings.append(FeasibilityFinding(
                        kind="degenerate_path",
                        op=op.seq,
                        a=lead,
                        b="",
                        detail=(
                            f"Op {op.seq}: {collide._label(d, lead)} has a degenerate {total_len:.1f} mm "
                            f"insertion path (< {min_path_mm:g} mm); provide a physical insertion path or "
                            f"declare formed_in_place"
                        ),
                    ))

                # (a2) Strict current-state swept path check (including target mates / allow_overlap)
                path_clear = False
                if not is_fip and total_len >= 1e-6 and rigid_keys:
                    hit: FeasibilityFinding | None = None
                    if can_reuse_asm10:
                        # 1) Reuse non-allow_overlap findings from matching ASM-10, never skip full strict sweep
                        cl10 = asm10_path_hits.get((op.seq, lead))
                        if cl10 is not None:
                            pct = round((cl10.fraction or 0.0) * 100.0)
                            hit = FeasibilityFinding(
                                kind="path_through_solid",
                                op=op.seq,
                                a=lead,
                                b=cl10.b,
                                depth_mm=round(float(cl10.depth_mm), 2),
                                fraction=cl10.fraction,
                                at=cl10.at,
                                detail=(
                                    f"Op {op.seq}: {collide._label(d, lead)} insertion path passes through "
                                    f"{collide._label(d, cl10.b)} at {pct} % of move ({cl10.depth_mm:g} mm overlap)"
                                ),
                            )
                    if hit is None:
                        hit = _check_strict_swept_path(
                            op.seq, lead, rigid_keys, obs_tuple, bodies, obs_tree,
                            path, R, path_tol, step, allow_map, d,
                        )
                    if hit is not None:
                        findings.append(hit)
                    else:
                        path_clear = True

                    # (a3) Staging-cavity reachability check
                    asm_lo = np.min([bodies[o].lo for o in obs_tuple], axis=0)
                    asm_hi = np.max([bodies[o].hi for o in obs_tuple], axis=0)
                    arr_dir, _ = _final_arrival_dir(pts_prod)
                    off_start = pts_prod[0]
                    for k in rigid_keys:
                        blocker = _staging_is_trapped(
                            bodies[k], off_start, arr_dir, obs_tuple, bodies, obs_tree, asm_lo, asm_hi, path_tol
                        )
                        if blocker is not None:
                            findings.append(FeasibilityFinding(
                                kind="trapped_staging",
                                op=op.seq,
                                a=lead,
                                b=blocker,
                                detail=(
                                    f"Op {op.seq}: {collide._label(d, lead)} staging point is trapped inside "
                                    f"a closed cavity (blocked by {collide._label(d, blocker)}); cannot reach "
                                    f"staging position from outside the assembly"
                                ),
                            ))
                            break

                # (b) Topological enclosure / axial threading check
                reported_pairs: set[tuple[str, str]] = set()
                enc_jobs: list[tuple[str, str, bool]] = []
                for k in sorted(keys):
                    k_fip = k in fip_key_set
                    bk = bodies[k]
                    cand_idx = sorted(int(ci) for ci in obs_tree.query_box(bk.lo, bk.hi, tol=0.1))
                    for ci in cand_idx:
                        o = obs_tuple[ci]
                        if (k, o) not in reported_pairs:
                            reported_pairs.add((k, o))
                            enc_jobs.append((k, o, k_fip))

                def _check_one_enc(job: tuple[str, str, bool]) -> FeasibilityFinding | None:
                    k_j, o_j, k_fip_j = job
                    bk_j = bodies[k_j]
                    bo_j = bodies[o_j]
                    enc = _detect_enclosure(bk_j, bo_j)
                    role = "moving_encloses_placed"
                    if enc is None:
                        enc = _detect_enclosure(bo_j, bk_j)
                        role = "placed_encloses_moving"
                    if enc is None:
                        return None
                    u, n_blk, gap_dir, sample_pt, po_p, pi_p = enc
                    mov_p = po_p if role == "moving_encloses_placed" else pi_p
                    mat_p = pi_p if role == "moving_encloses_placed" else po_p
                    return _check_axial_threading(
                        op.seq, lead, k_j, o_j, role, u, n_blk, gap_dir, sample_pt,
                        pts_prod, bodies, obs_tuple, obs_tree, path_tol, step, k_fip_j, d,
                        path_already_clear=path_clear,
                        moving_piece=mov_p,
                        mate_piece=mat_p,
                    )

                if n_workers > 1 and len(enc_jobs) >= 4:
                    with ThreadPoolExecutor(max_workers=min(n_workers, len(enc_jobs))) as pool:
                        enc_results = list(pool.map(_check_one_enc, enc_jobs))
                else:
                    enc_results = [_check_one_enc(job) for job in enc_jobs]
                for f_thr in enc_results:
                    if f_thr is not None:
                        findings.append(f_thr)

            placed_now += keys

        if after_pns:
            cur_fx = list(active.get(ctx, []))
            for f in after_pns:
                if f not in cur_fx:
                    cur_fx.append(f)
            active[ctx] = cur_fx

        have += placed_now
        for c in op.consumes:
            for sub_ctx, sub_keys in list(installed.items()):
                if sub_ctx != ctx and any(c.line in k.split("/") for k in sub_keys):
                    have += [k for k in sub_keys if k not in have]

    findings.sort(
        key=lambda f: (f.kind, f.op, f.a, f.b, -1.0 if f.fraction is None else float(f.fraction), f.detail)
    )
    out.findings = findings
    return out
