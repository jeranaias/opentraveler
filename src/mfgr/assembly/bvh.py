"""Pure-NumPy Bounding Volume Hierarchies (AABB trees) for fast assembly collision checks.

Two flat-array BVH structures (picklable for multiprocessing, zero external dependencies):

* :class:`AABBTree` — broad-phase AABB tree over a set of bodies/obstacles (supports fast
  single-box and swept-box queries returning indices in deterministic original order).
* :class:`TriBVH` — triangle-level AABB tree over a single mesh (exact or padded conservative
  envelope), supporting:
  - vectorised Dual-BVH AABB overlap tests (``overlaps_bvh`` and ``overlaps_bvh_swept``) with
    early exit on the first overlapping leaf-triangle pair;
  - vectorised packet ray-casting along coordinate axes (``ray_inside_batch``) for exact
    point-in-closed-mesh queries in O(log F) per point instead of O(F) brute-force winding;
  - vectorised two-phase branch-and-bound exact point-to-surface distance (``nearest_distance``)
    using Ericson's Voronoi-region point-to-triangle formulation in O(log F) per point.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
import warnings

import numpy as np


_EDGE_PAIR_DTYPE = np.dtype([("u", np.int64), ("v", np.int64)])


# ---------------------------------------------------------------- watertightness check


def is_closed_mesh(f: np.ndarray) -> bool:
    """True iff ``f`` is a non-empty oriented 2-cycle: every directed half-edge ``(u, v)`` has
    an equal count of opposite half-edges ``(v, u)``. For any such closed mesh, the signed
    ray-crossing count equals the exact generalized winding number at every non-grazing point."""
    if len(f) < 4:
        return False
    e0 = f[:, [0, 1]]
    e1 = f[:, [1, 2]]
    e2 = f[:, [2, 0]]
    edges = np.vstack([e0, e1, e2])
    # Drop degenerate edges (u == v)
    valid = edges[:, 0] != edges[:, 1]
    edges = edges[valid]
    if len(edges) == 0:
        return False
    edges64 = np.ascontiguousarray(edges, dtype=np.int64)
    fwd = np.sort(edges64.view(_EDGE_PAIR_DTYPE).ravel())
    rev_edges = np.ascontiguousarray(edges64[:, ::-1], dtype=np.int64)
    rev = np.sort(rev_edges.view(_EDGE_PAIR_DTYPE).ravel())
    return bool(np.array_equal(fwd, rev))


def orient_closed_manifold(v: np.ndarray, f: np.ndarray) -> np.ndarray | None:
    """If ``(v, f)`` is an unoriented watertight closed 2-manifold (every undirected edge has
    exact valence 2 and every connected component is orientable), return a copy of ``f`` with
    consistent outward-pointing winding (positive signed volume per component). Returns ``None``
    for open, non-manifold, or non-orientable meshes."""
    nf = len(f)
    if nf < 4:
        return None
    f_arr = np.asarray(f, dtype=np.int64)
    # Reject degenerate triangles with repeated vertex indices
    if np.any((f_arr[:, 0] == f_arr[:, 1]) | (f_arr[:, 1] == f_arr[:, 2]) | (f_arr[:, 2] == f_arr[:, 0])):
        return None
    u = np.concatenate([f_arr[:, 0], f_arr[:, 1], f_arr[:, 2]])
    w = np.concatenate([f_arr[:, 1], f_arr[:, 2], f_arr[:, 0]])
    lo = np.minimum(u, w).astype(np.int64)
    hi = np.maximum(u, w).astype(np.int64)
    pairs = np.ascontiguousarray(np.column_stack([lo, hi]), dtype=np.int64).view(_EDGE_PAIR_DTYPE).ravel()
    order = np.argsort(pairs, kind="mergesort")
    sk = pairs[order]
    if len(sk) % 2 != 0:
        return None
    if not np.array_equal(sk[0::2], sk[1::2]):
        return None
    if len(sk) > 2 and np.any(sk[1:-1:2] == sk[2::2]):
        return None

    ia = order[0::2]
    ib = order[1::2]
    ta = (ia % nf).tolist()
    tb = (ib % nf).tolist()
    same_dir = (u[ia] == u[ib]).tolist()

    adj: list[list[tuple[int, int]]] = [[] for _ in range(nf)]
    for a, b, sd in zip(ta, tb, same_dir):
        xor = 1 if sd else 0
        adj[a].append((b, xor))
        adj[b].append((a, xor))

    flip = [-1] * nf
    comps: list[list[int]] = []
    for start in range(nf):
        if flip[start] != -1:
            continue
        flip[start] = 0
        stack = [start]
        comp = [start]
        while stack:
            cur = stack.pop()
            fc = flip[cur]
            for nbr, xor in adj[cur]:
                want = fc ^ xor
                fn = flip[nbr]
                if fn == -1:
                    flip[nbr] = want
                    stack.append(nbr)
                    comp.append(nbr)
                elif fn != want:
                    return None
        comps.append(comp)

    f_out = f.copy()
    flip_arr = np.asarray(flip, dtype=bool)
    if flip_arr.any():
        tmp = f_out[flip_arr, 1].copy()
        f_out[flip_arr, 1] = f_out[flip_arr, 2]
        f_out[flip_arr, 2] = tmp

    # Ensure each closed component has positive outward signed volume
    for comp in comps:
        idx = np.asarray(comp, dtype=np.int64)
        fc = f_out[idx]
        p0, p1, p2 = v[fc[:, 0]], v[fc[:, 1]], v[fc[:, 2]]
        # Translate relative to local anchor to preserve precision far from origin
        anchor = p0[0]
        q0 = p0 - anchor
        q1 = p1 - anchor
        q2 = p2 - anchor
        vol6 = float(np.sum(np.einsum("ij,ij->i", q0, np.cross(q1, q2))))
        pts_c = np.vstack([q0, q1, q2])
        span = float(np.max(pts_c.max(axis=0) - pts_c.min(axis=0)))
        if abs(vol6) <= max(1e-12, 1e-12 * (span ** 3)):
            return None
        if vol6 < 0.0:
            tmp = f_out[idx, 1].copy()
            f_out[idx, 1] = f_out[idx, 2]
            f_out[idx, 2] = tmp

    return f_out if is_closed_mesh(f_out) else None


# ---------------------------------------------------------------- flat binary BVH builder


def _build_flat_bvh(
    item_lo: np.ndarray,
    item_hi: np.ndarray,
    leaf_size: int = 16,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Top-down median-split binary AABB tree stored in flat contiguous NumPy arrays.

    Returns ``(lo, hi, left, right, start, count, order)``.
    Internal nodes have ``left[i] >= 0`` and ``right[i] >= 0``.
    Leaf nodes have ``left[i] == -1``, ``right[i] == -1``, and cover ``order[start[i]:start[i]+count[i]]``.
    """
    n = len(item_lo)
    if n == 0:
        empty3 = np.zeros((0, 3), dtype=np.float64)
        emptyi = np.zeros(0, dtype=np.int32)
        return empty3, empty3, emptyi, emptyi, emptyi, emptyi, emptyi

    centroids = 0.5 * (item_lo + item_hi)
    order = np.arange(n, dtype=np.int32)
    # Upper bound on node count: 2 * ceil(n / max(1, leaf_size // 2)) + 4, safe upper bound 2*n + 1
    max_nodes = max(1, 2 * ((n + leaf_size - 1) // max(1, leaf_size)) * 2 + 4)
    if max_nodes > 2 * n + 1:
        max_nodes = 2 * n + 1

    lo = np.empty((max_nodes, 3), dtype=np.float64)
    hi = np.empty((max_nodes, 3), dtype=np.float64)
    left = np.full(max_nodes, -1, dtype=np.int32)
    right = np.full(max_nodes, -1, dtype=np.int32)
    start = np.zeros(max_nodes, dtype=np.int32)
    count = np.zeros(max_nodes, dtype=np.int32)

    # Iterative stack of (node_idx, s, e)
    stack: list[tuple[int, int, int]] = [(0, 0, n)]
    next_node = 1

    while stack:
        nid, s, e = stack.pop()
        sub = order[s:e]
        blo = item_lo[sub]
        bhi = item_hi[sub]
        nlo = blo.min(axis=0)
        nhi = bhi.max(axis=0)
        lo[nid] = nlo
        hi[nid] = nhi
        cnt = e - s
        if cnt <= leaf_size:
            start[nid] = s
            count[nid] = cnt
            continue

        # Split along the axis of widest centroid extent (fallback to box extent)
        csub = centroids[sub]
        cext = csub.max(axis=0) - csub.min(axis=0)
        axis = int(np.argmax(cext))
        if cext[axis] <= 1e-12:
            axis = int(np.argmax(nhi - nlo))
        if (nhi[axis] - nlo[axis]) <= 1e-12:
            start[nid] = s
            count[nid] = cnt
            continue

        mid = cnt // 2
        part = np.argpartition(csub[:, axis], mid)
        order[s:e] = sub[part]

        if next_node + 2 > len(lo):
            # Grow buffers if tree exceeds initial estimate
            new_cap = len(lo) * 2
            lo = np.resize(lo, (new_cap, 3))
            hi = np.resize(hi, (new_cap, 3))
            left = np.concatenate([left, np.full(new_cap - len(left), -1, dtype=np.int32)])
            right = np.concatenate([right, np.full(new_cap - len(right), -1, dtype=np.int32)])
            start = np.concatenate([start, np.zeros(new_cap - len(start), dtype=np.int32)])
            count = np.concatenate([count, np.zeros(new_cap - len(count), dtype=np.int32)])

        l_id = next_node
        r_id = next_node + 1
        next_node += 2
        left[nid] = l_id
        right[nid] = r_id
        stack.append((r_id, s + mid, e))
        stack.append((l_id, s, s + mid))

    return (
        lo[:next_node].copy(),
        hi[:next_node].copy(),
        left[:next_node].copy(),
        right[:next_node].copy(),
        start[:next_node].copy(),
        count[:next_node].copy(),
        order,
    )


# ---------------------------------------------------------------- Body-level AABBTree


@dataclass
class AABBTree:
    """Broad-phase AABB tree over a list of static bodies (e.g. an op's installed obstacles)."""

    lo: np.ndarray  # (M, 3) node mins
    hi: np.ndarray  # (M, 3) node maxs
    left: np.ndarray  # (M,) int32
    right: np.ndarray  # (M,) int32
    start: np.ndarray  # (M,) int32
    count: np.ndarray  # (M,) int32
    order: np.ndarray  # (K,) int32 -> original body indices
    item_lo: np.ndarray  # (K, 3) original body mins
    item_hi: np.ndarray  # (K, 3) original body maxs

    @classmethod
    def build(cls, boxes_lo: np.ndarray, boxes_hi: np.ndarray, leaf_size: int = 8) -> "AABBTree":
        blo = np.asarray(boxes_lo, dtype=np.float64).reshape(-1, 3)
        bhi = np.asarray(boxes_hi, dtype=np.float64).reshape(-1, 3)
        lo, hi, left, right, start, count, order = _build_flat_bvh(blo, bhi, leaf_size=leaf_size)
        return cls(lo, hi, left, right, start, count, order, blo, bhi)

    def query_box(self, q_lo: np.ndarray, q_hi: np.ndarray, tol: float = 0.0) -> np.ndarray:
        """Indices (sorted in original input order) of all items whose AABB overlaps
        ``[q_lo, q_hi]`` shrunk by ``tol`` (matching ``a.lo <= b.hi - tol`` and ``b.lo <= a.hi - tol``)."""
        if len(self.lo) == 0:
            return np.zeros(0, dtype=np.int32)
        ql0, ql1, ql2 = float(q_lo[0]) + tol, float(q_lo[1]) + tol, float(q_lo[2]) + tol
        qh0, qh1, qh2 = float(q_hi[0]) - tol, float(q_hi[1]) - tol, float(q_hi[2]) - tol
        # Fast direct vectorised scan when few items (beats traversal overhead for K <= 24)
        if len(self.item_lo) <= 24:
            ov = (
                (self.item_hi[:, 0] >= ql0) & (self.item_lo[:, 0] <= qh0)
                & (self.item_hi[:, 1] >= ql1) & (self.item_lo[:, 1] <= qh1)
                & (self.item_hi[:, 2] >= ql2) & (self.item_lo[:, 2] <= qh2)
            )
            return np.nonzero(ov)[0].astype(np.int32)

        nodes = np.array([0], dtype=np.int32)
        hits: list[np.ndarray] = []
        lo, hi, left, right = self.lo, self.hi, self.left, self.right
        while len(nodes) > 0:
            ov = (
                (hi[nodes, 0] >= ql0) & (lo[nodes, 0] <= qh0)
                & (hi[nodes, 1] >= ql1) & (lo[nodes, 1] <= qh1)
                & (hi[nodes, 2] >= ql2) & (lo[nodes, 2] <= qh2)
            )
            nodes = nodes[ov]
            if len(nodes) == 0:
                break
            is_leaf = left[nodes] < 0
            if is_leaf.any():
                for ln in nodes[is_leaf]:
                    s, c = int(self.start[ln]), int(self.count[ln])
                    cand = self.order[s:s + c]
                    cov = (
                        (self.item_hi[cand, 0] >= ql0) & (self.item_lo[cand, 0] <= qh0)
                        & (self.item_hi[cand, 1] >= ql1) & (self.item_lo[cand, 1] <= qh1)
                        & (self.item_hi[cand, 2] >= ql2) & (self.item_lo[cand, 2] <= qh2)
                    )
                    if cov.any():
                        hits.append(cand[cov])
            internal = nodes[~is_leaf]
            if len(internal) == 0:
                break
            nodes = np.concatenate([left[internal], right[internal]])
        if not hits:
            return np.zeros(0, dtype=np.int32)
        out = np.concatenate(hits)
        out.sort()
        return out


# ---------------------------------------------------------------- Triangle-level TriBVH


@dataclass
class TriBVH:
    """Flat-array triangle BVH for a mesh (exact when ``pad == 0``, conservative envelope when
    ``pad > 0``). Triangles are reordered into leaf-contiguous arrays for cache-friendly SIMD."""

    lo: np.ndarray  # (M, 3) node mins (includes pad)
    hi: np.ndarray  # (M, 3) node maxs (includes pad)
    left: np.ndarray  # (M,) int32
    right: np.ndarray  # (M,) int32
    start: np.ndarray  # (M,) int32
    count: np.ndarray  # (M,) int32
    # Leaf-ordered triangles (F_valid, 3)
    a: np.ndarray
    b: np.ndarray
    c: np.ndarray
    tri_lo: np.ndarray  # (F_valid, 3) per-triangle AABB mins (includes pad)
    tri_hi: np.ndarray  # (F_valid, 3) per-triangle AABB maxs (includes pad)
    pad: float = 0.0

    @classmethod
    def build(
        cls,
        v: np.ndarray,
        f: np.ndarray,
        *,
        leaf_size: int = 16,
        pad: float = 0.0,
        drop_degenerate: bool = True,
    ) -> "TriBVH":
        if leaf_size < 1:
            raise ValueError(f"leaf_size must be >= 1, got {leaf_size}")
        if len(f) == 0 or len(v) == 0:
            z3 = np.zeros((0, 3), dtype=np.float64)
            zi = np.zeros(0, dtype=np.int32)
            return cls(z3, z3, zi, zi, zi, zi, z3, z3, z3, z3, z3, pad=pad)

        a0 = np.asarray(v[f[:, 0]], dtype=np.float64)
        b0 = np.asarray(v[f[:, 1]], dtype=np.float64)
        c0 = np.asarray(v[f[:, 2]], dtype=np.float64)

        if drop_degenerate and pad == 0.0:
            # Zero-area triangles contribute identically 0 to generalized winding number
            area2 = np.linalg.norm(np.cross(b0 - a0, c0 - a0), axis=1)
            keep = area2 > 1e-18
            if not keep.all():
                a0, b0, c0 = a0[keep], b0[keep], c0[keep]
            if len(a0) == 0:
                z3 = np.zeros((0, 3), dtype=np.float64)
                zi = np.zeros(0, dtype=np.int32)
                return cls(z3, z3, zi, zi, zi, zi, z3, z3, z3, z3, z3, pad=pad)

        tlo = np.minimum(np.minimum(a0, b0), c0)
        thi = np.maximum(np.maximum(a0, b0), c0)
        if pad > 0.0:
            tlo = tlo - pad
            thi = thi + pad

        lo, hi, left, right, start, count, order = _build_flat_bvh(tlo, thi, leaf_size=leaf_size)
        return cls(
            lo=lo,
            hi=hi,
            left=left,
            right=right,
            start=start,
            count=count,
            a=np.ascontiguousarray(a0[order]),
            b=np.ascontiguousarray(b0[order]),
            c=np.ascontiguousarray(c0[order]),
            tri_lo=np.ascontiguousarray(tlo[order]),
            tri_hi=np.ascontiguousarray(thi[order]),
            pad=pad,
        )

    def overlaps_bvh(
        self,
        other: "TriBVH",
        shift: np.ndarray,
        tol: float = 0.0,
        *,
        exact_tri: bool | Literal["require", "best_effort"] = False,
    ) -> bool:
        """Vectorised Dual-BVH overlap test between ``self + shift`` and ``other`` with
        early exit on the first overlapping leaf-triangle pair.

        When ``exact_tri=True`` or ``"require"`` (valid only when ``self.pad == 0`` and
        ``other.pad == 0``), overlapping leaf-triangle AABB pairs are further tested with an
        exact conservative Möller triangle-triangle intersection check, eliminating curved-shell
        AABB false alarms. If exact preconditions fail, ``"require"`` raises ``ValueError``
        and ``True`` warns and downgrades to AABB-only (use ``"best_effort"`` to downgrade quietly).
        """
        return self.overlaps_bvh_swept(other, shift, shift, tol=tol, exact_tri=exact_tri)

    def overlaps_bvh_swept(
        self,
        other: "TriBVH",
        shift_lo: np.ndarray,
        shift_hi: np.ndarray,
        tol: float = 0.0,
        *,
        exact_tri: bool | Literal["require", "best_effort"] = False,
    ) -> bool:
        """Conservative vectorised Dual-BVH AABB overlap test between ``self`` translated over
        every shift in ``[shift_lo, shift_hi]`` and ``other``, with early exit on the first
        overlapping leaf-triangle pair.

        Returns ``False`` only when it is mathematically certain that NO triangle of
        ``self + s`` (for any ``shift_lo <= s <= shift_hi``) overlaps any triangle of
        ``other`` (shrunk by ``tol``).
        """
        lx, ly, lz = float(shift_lo[0]), float(shift_lo[1]), float(shift_lo[2])
        hx, hy, hz = float(shift_hi[0]), float(shift_hi[1]), float(shift_hi[2])
        if lx > hx or ly > hy or lz > hz:
            raise ValueError(
                f"shift_lo ({lx}, {ly}, {lz}) must be <= shift_hi ({hx}, {hy}, {hz}) on all axes"
            )
        if len(self.lo) == 0 or len(other.lo) == 0:
            return False
        want_exact = bool(exact_tri)
        preconditions_ok = (
            self.pad == 0.0
            and other.pad == 0.0
            and lx == hx
            and ly == hy
            and lz == hz
        )
        if want_exact and not preconditions_ok:
            reasons: list[str] = []
            if self.pad != 0.0 or other.pad != 0.0:
                reasons.append(f"non-zero BVH pad ({self.pad}, {other.pad})")
            if not (lx == hx and ly == hy and lz == hz):
                reasons.append("swept interval shift_lo != shift_hi")
            msg = f"exact_tri requires unpadded zero-span query ({'; '.join(reasons)})"
            if exact_tri == "require":
                raise ValueError(msg)
            if exact_tri is True:
                warnings.warn(f"overlaps_bvh_swept downgrading to AABB-only: {msg}", UserWarning, stacklevel=2)
        use_exact = bool(want_exact and preconditions_ok)
        shift_vec = np.array([lx, ly, lz], dtype=np.float64) if use_exact else None
        a_lo, a_hi, a_l, a_r = self.lo, self.hi, self.left, self.right
        b_lo, b_hi, b_l, b_r = other.lo, other.hi, other.left, other.right

        # Quick root check
        if (
            a_hi[0, 0] + hx < b_lo[0, 0] + tol or b_hi[0, 0] < a_lo[0, 0] + lx + tol
            or a_hi[0, 1] + hy < b_lo[0, 1] + tol or b_hi[0, 1] < a_lo[0, 1] + ly + tol
            or a_hi[0, 2] + hz < b_lo[0, 2] + tol or b_hi[0, 2] < a_lo[0, 2] + lz + tol
        ):
            return False

        na = np.array([0], dtype=np.int32)
        nb = np.array([0], dtype=np.int32)

        while len(na) > 0:
            ov = (
                (a_hi[na, 0] + hx >= b_lo[nb, 0] + tol) & (b_hi[nb, 0] >= a_lo[na, 0] + lx + tol)
                & (a_hi[na, 1] + hy >= b_lo[nb, 1] + tol) & (b_hi[nb, 1] >= a_lo[na, 1] + ly + tol)
                & (a_hi[na, 2] + hz >= b_lo[nb, 2] + tol) & (b_hi[nb, 2] >= a_lo[na, 2] + lz + tol)
            )
            na = na[ov]
            nb = nb[ov]
            if len(na) == 0:
                return False

            la = a_l[na] < 0
            lb = b_l[nb] < 0
            both_leaf = la & lb
            if both_leaf.any():
                # Chunked leaf-triangle AABB overlap (and optional exact tri-tri) with early exit
                chunk_a = 128
                for ia, ib in zip(na[both_leaf], nb[both_leaf]):
                    sa, ca = int(self.start[ia]), int(self.count[ia])
                    sb, cb = int(other.start[ib]), int(other.count[ib])
                    for oa in range(0, ca, chunk_a):
                        ae = min(oa + chunk_a, ca)
                        tla = self.tri_lo[sa + oa:sa + ae]
                        tha = self.tri_hi[sa + oa:sa + ae]
                        chunk_b = max(1, 16384 // max(1, ae - oa))
                        for ob in range(0, cb, chunk_b):
                            be = min(ob + chunk_b, cb)
                            tlb = other.tri_lo[sb + ob:sb + be]
                            thb = other.tri_hi[sb + ob:sb + be]
                            tov = (
                                (tha[:, None, 0] + hx >= tlb[None, :, 0] + tol)
                                & (thb[None, :, 0] >= tla[:, None, 0] + lx + tol)
                                & (tha[:, None, 1] + hy >= tlb[None, :, 1] + tol)
                                & (thb[None, :, 1] >= tla[:, None, 1] + ly + tol)
                                & (tha[:, None, 2] + hz >= tlb[None, :, 2] + tol)
                                & (thb[None, :, 2] >= tla[:, None, 2] + lz + tol)
                            )
                            if tov.any():
                                if not use_exact:
                                    return True
                                ii, jj = np.nonzero(tov)
                                ti = sa + oa + ii
                                tj = sb + ob + jj
                                assert shift_vec is not None
                                if _triangles_intersect_any(
                                    self.a[ti] + shift_vec,
                                    self.b[ti] + shift_vec,
                                    self.c[ti] + shift_vec,
                                    other.a[tj],
                                    other.b[tj],
                                    other.c[tj],
                                ):
                                    return True
                keep = ~both_leaf
                na, nb = na[keep], nb[keep]
                la, lb = la[keep], lb[keep]
                if len(na) == 0:
                    return False

            # Decide which side to split: split whichever is internal (if both internal, split larger span)
            split_a = (~la) & (lb | (
                ((a_hi[na, 0] - a_lo[na, 0]) + (a_hi[na, 1] - a_lo[na, 1]) + (a_hi[na, 2] - a_lo[na, 2]))
                >= ((b_hi[nb, 0] - b_lo[nb, 0]) + (b_hi[nb, 1] - b_lo[nb, 1]) + (b_hi[nb, 2] - b_lo[nb, 2]))
            ))
            split_b = ~split_a

            next_a: list[np.ndarray] = []
            next_b: list[np.ndarray] = []
            if split_a.any():
                aa, bb = na[split_a], nb[split_a]
                next_a.append(a_l[aa])
                next_b.append(bb)
                next_a.append(a_r[aa])
                next_b.append(bb)
            if split_b.any():
                aa, bb = na[split_b], nb[split_b]
                next_a.append(aa)
                next_b.append(b_l[bb])
                next_a.append(aa)
                next_b.append(b_r[bb])
            na = np.concatenate(next_a)
            nb = np.concatenate(next_b)

        return False

    def _ray_axis(self, p: np.ndarray, axis: int) -> tuple[np.ndarray, np.ndarray]:
        """Signed ray-crossing count along ``+axis`` (0=+X, 1=+Y, 2=+Z) for every point in ``p``.

        Returns ``(winding_int, ambiguous)``. Any ray that passes within ``1e-7`` (barycentric) of
        a triangle edge/vertex, has near-zero determinant, or lands within ``1e-7`` mm of ``p`` is
        flagged ``ambiguous=True`` so callers can retry along another axis or fall back to exact
        solid-angle winding.
        """
        n = len(p)
        if n == 0 or len(self.lo) == 0:
            return np.zeros(n, dtype=np.int32), np.zeros(n, dtype=bool)

        # Coordinate permutation: ray travels along +ax0, projected triangle lives in (ax1, ax2)
        if axis == 0:
            ax0, ax1, ax2 = 0, 1, 2
        elif axis == 1:
            ax0, ax1, ax2 = 1, 2, 0
        else:
            ax0, ax1, ax2 = 2, 0, 1

        p0 = p[:, ax0]
        p1 = p[:, ax1]
        p2 = p[:, ax2]

        lo, hi, left, right = self.lo, self.hi, self.left, self.right
        ray_idx = np.arange(n, dtype=np.int32)
        node_idx = np.zeros(n, dtype=np.int32)

        leaf_rays_list: list[np.ndarray] = []
        leaf_nodes_list: list[np.ndarray] = []

        eps_box = 1e-9
        while len(ray_idx) > 0:
            r0 = p0[ray_idx]
            r1 = p1[ray_idx]
            r2 = p2[ray_idx]
            hit = (
                (hi[node_idx, ax0] >= r0 - eps_box)
                & (lo[node_idx, ax1] <= r1 + eps_box) & (r1 - eps_box <= hi[node_idx, ax1])
                & (lo[node_idx, ax2] <= r2 + eps_box) & (r2 - eps_box <= hi[node_idx, ax2])
            )
            ray_idx = ray_idx[hit]
            node_idx = node_idx[hit]
            if len(ray_idx) == 0:
                break
            is_leaf = left[node_idx] < 0
            if is_leaf.any():
                leaf_rays_list.append(ray_idx[is_leaf])
                leaf_nodes_list.append(node_idx[is_leaf])
            internal = ~is_leaf
            if not internal.any():
                break
            ir = ray_idx[internal]
            in_ = node_idx[internal]
            ray_idx = np.concatenate([ir, ir])
            node_idx = np.concatenate([left[in_], right[in_]])

        if not leaf_rays_list:
            return np.zeros(n, dtype=np.int32), np.zeros(n, dtype=bool)

        leaf_rays = np.concatenate(leaf_rays_list)
        leaf_nodes = np.concatenate(leaf_nodes_list)

        # Expand (leaf_ray, leaf_node) -> (cand_ray, cand_tri) in chunks to bound peak memory
        counts = self.count[leaf_nodes]
        starts = self.start[leaf_nodes]
        winding_int = np.zeros(n, dtype=np.int32)
        ambiguous = np.zeros(n, dtype=bool)

        # Process leaf pairs in chunks of ~500k candidate triangles
        total_pairs = int(counts.sum())
        if total_pairs == 0:
            return winding_int, ambiguous

        chunk_target = 400_000
        cum = np.cumsum(counts, dtype=np.int64)
        pos = 0
        m_leaves = len(leaf_rays)

        while pos < m_leaves:
            base = 0 if pos == 0 else int(cum[pos - 1])
            end = int(np.searchsorted(cum, base + chunk_target, side="right"))
            if end <= pos:
                end = pos + 1

            lr = leaf_rays[pos:end]
            lc = counts[pos:end]
            ls = starts[pos:end]
            pos = end

            cand_ray = np.repeat(lr, lc)
            # Vectorised intra-leaf offsets [0..c0-1, 0..c1-1, ...]
            total_c = len(cand_ray)
            offsets = np.arange(total_c, dtype=np.int64)
            grp_starts = np.repeat(np.cumsum(lc, dtype=np.int64) - lc, lc)
            cand_tri = np.repeat(ls, lc) + (offsets - grp_starts).astype(np.int32)

            # Fast per-triangle AABB filter before Möller-Trumbore
            r0 = p0[cand_ray]
            r1 = p1[cand_ray]
            r2 = p2[cand_ray]
            t_hit = (
                (self.tri_hi[cand_tri, ax0] >= r0 - eps_box)
                & (self.tri_lo[cand_tri, ax1] <= r1 + eps_box) & (r1 - eps_box <= self.tri_hi[cand_tri, ax1])
                & (self.tri_lo[cand_tri, ax2] <= r2 + eps_box) & (r2 - eps_box <= self.tri_hi[cand_tri, ax2])
            )
            if not t_hit.any():
                continue

            cr = cand_ray[t_hit]
            ct = cand_tri[t_hit]
            r0 = r0[t_hit]
            r1 = r1[t_hit]
            r2 = r2[t_hit]

            a0 = self.a[ct, ax0]
            a1 = self.a[ct, ax1]
            a2 = self.a[ct, ax2]
            e1_0 = self.b[ct, ax0] - a0
            e1_1 = self.b[ct, ax1] - a1
            e1_2 = self.b[ct, ax2] - a2
            e2_0 = self.c[ct, ax0] - a0
            e2_1 = self.c[ct, ax1] - a1
            e2_2 = self.c[ct, ax2] - a2

            # 2D cross product in (ax1, ax2) plane equals (e1 x e2)[ax0] = n . ray_dir
            det = e1_1 * e2_2 - e1_2 * e2_1
            d1 = r1 - a1
            d2 = r2 - a2
            eps_det = 1e-12
            eps_bary = 1e-7
            eps_t = 1e-7

            parallel = np.abs(det) <= eps_det
            if parallel.any():
                # Ray is coplanar with triangle (whose 2D bbox contains (r1, r2)): mark ambiguous
                ambiguous[cr[parallel]] = True

            ok_det = ~parallel
            if not ok_det.any():
                continue
            cr = cr[ok_det]
            det = det[ok_det]
            d1, d2 = d1[ok_det], d2[ok_det]
            e1_0, e1_1, e1_2 = e1_0[ok_det], e1_1[ok_det], e1_2[ok_det]
            e2_0, e2_1, e2_2 = e2_0[ok_det], e2_1[ok_det], e2_2[ok_det]
            a0 = a0[ok_det]
            r0 = r0[ok_det]

            inv_det = 1.0 / det
            u = (d1 * e2_2 - d2 * e2_1) * inv_det
            v = (e1_1 * d2 - e1_2 * d1) * inv_det
            w = 1.0 - u - v

            near_tri = (u >= -eps_bary) & (v >= -eps_bary) & (w >= -eps_bary)
            if not near_tri.any():
                continue

            cr = cr[near_tri]
            det = det[near_tri]
            u, v, w = u[near_tri], v[near_tri], w[near_tri]
            x_hit = a0[near_tri] + u * e1_0[near_tri] + v * e2_0[near_tri]
            t_dist = x_hit - r0[near_tri]

            in_front = t_dist >= -eps_t
            if not in_front.any():
                continue

            cr = cr[in_front]
            det = det[in_front]
            u, v, w = u[in_front], v[in_front], w[in_front]
            t_dist = t_dist[in_front]

            grazing = (u <= eps_bary) | (v <= eps_bary) | (w <= eps_bary) | (t_dist <= eps_t)
            if grazing.any():
                ambiguous[cr[grazing]] = True

            clean = ~grazing
            if clean.any():
                signs = np.where(det[clean] > 0.0, 1, -1).astype(np.int32)
                np.add.at(winding_int, cr[clean], signs)

        return winding_int, ambiguous

    def ray_inside_batch(self, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Exact signed ray-crossing count for every point in ``p`` against a closed mesh.

        Shoots along the thinnest axis of the mesh's AABB first (minimizing BVH leaves crossed on
        skins, ribs, and spars); any point whose ray grazed an edge/vertex is automatically retried
        along the other two axes. Returns ``(winding_int, still_ambiguous)``.
        """
        if len(p) == 0 or len(self.lo) == 0:
            return np.zeros(len(p), dtype=np.int32), np.zeros(len(p), dtype=bool)
        ext = self.hi[0] - self.lo[0]
        axes = [int(a) for a in np.argsort(ext)]
        meaningful = [a for a in axes if float(ext[a]) > 1e-12]
        if not meaningful:
            return np.zeros(len(p), dtype=np.int32), np.ones(len(p), dtype=bool)
        w, amb = self._ray_axis(p, meaningful[0])
        for axis in meaningful[1:]:
            if not amb.any():
                break
            idx = np.nonzero(amb)[0]
            wr, ambr = self._ray_axis(p[idx], axis)
            resolved = ~ambr
            if resolved.any():
                w[idx[resolved]] = wr[resolved]
                amb[idx[resolved]] = False
        return w, amb

    def _eval_nearest_leaves(
        self,
        pts: np.ndarray,
        lp: np.ndarray,
        ln: np.ndarray,
        best_d2: np.ndarray,
    ) -> None:
        """Update ``best_d2`` in-place against all triangles in leaf pairs ``(lp[k], ln[k])``."""
        counts = self.count[ln]
        starts = self.start[ln]
        total_pairs = int(counts.sum())
        if total_pairs == 0:
            return

        chunk_target = 400_000
        cum = np.cumsum(counts, dtype=np.int64)
        pos = 0
        m_leaves = len(lp)

        while pos < m_leaves:
            base = 0 if pos == 0 else int(cum[pos - 1])
            end = int(np.searchsorted(cum, base + chunk_target, side="right"))
            if end <= pos:
                end = pos + 1

            clp = lp[pos:end]
            clc = counts[pos:end]
            cls_ = starts[pos:end]
            pos = end

            cand_pt = np.repeat(clp, clc)
            total_c = len(cand_pt)
            offsets = np.arange(total_c, dtype=np.int64)
            grp_starts = np.repeat(np.cumsum(clc, dtype=np.int64) - clc, clc)
            cand_tri = np.repeat(cls_, clc) + (offsets - grp_starts).astype(np.int32)

            p_cand = pts[cand_pt]
            td2 = _point_aabb_dist2(p_cand, self.tri_lo[cand_tri], self.tri_hi[cand_tri])
            cb = best_d2[cand_pt]
            t_ok = (cb > 0.0) & (td2 < cb)
            if not t_ok.any():
                continue
            cp = cand_pt[t_ok]
            ct = cand_tri[t_ok]
            d2 = point_triangle_dist2(p_cand[t_ok], self.a[ct], self.b[ct], self.c[ct])
            np.minimum.at(best_d2, cp, d2)

    def _nearest_distance_chunk(
        self,
        pts: np.ndarray,
        upper_bound: float | None,
    ) -> np.ndarray:
        """Exact branch-and-bound nearest-triangle Euclidean distance for one chunk of points.

        Phase 1 performs a vectorised greedy descent (at most tree_height iterations) so every
        point lands in its nearest leaf and establishes a tight squared-distance upper bound.
        Phase 2 performs a vectorised breadth-first branch-and-bound pass (at most tree_height
        iterations) visiting every remaining leaf whose AABB squared distance is strictly less
        than ``best_d2`` (skipping the Phase-1 leaf).
        """
        n = len(pts)
        init_d2 = np.inf if upper_bound is None else float(upper_bound) * float(upper_bound)
        best_d2 = np.full(n, init_d2, dtype=np.float64)
        lo, hi, left, right = self.lo, self.hi, self.left, self.right

        # Phase 1: greedy descent to a single close leaf per point
        g_pt = np.arange(n, dtype=np.int32)
        g_node = np.zeros(n, dtype=np.int32)
        first_leaf = np.full(n, -1, dtype=np.int32)
        p1_pts_list: list[np.ndarray] = []
        p1_nodes_list: list[np.ndarray] = []

        if upper_bound is not None:
            r0 = _point_aabb_dist2(pts, np.broadcast_to(lo[0], (n, 3)), np.broadcast_to(hi[0], (n, 3)))
            ok0 = r0 < best_d2
            if not ok0.any():
                return np.sqrt(best_d2)
            g_pt = g_pt[ok0]
            g_node = g_node[ok0]

        while len(g_pt) > 0:
            is_leaf = left[g_node] < 0
            if is_leaf.any():
                lp = g_pt[is_leaf]
                ln = g_node[is_leaf]
                first_leaf[lp] = ln
                p1_pts_list.append(lp)
                p1_nodes_list.append(ln)
            internal = ~is_leaf
            if not internal.any():
                break
            g_pt = g_pt[internal]
            in_ = g_node[internal]
            l_ch = left[in_]
            r_ch = right[in_]
            p_sub = pts[g_pt]
            d2_l = _point_aabb_dist2(p_sub, lo[l_ch], hi[l_ch])
            d2_r = _point_aabb_dist2(p_sub, lo[r_ch], hi[r_ch])
            g_node = np.where(d2_l <= d2_r, l_ch, r_ch)

        if p1_pts_list:
            self._eval_nearest_leaves(
                pts,
                np.concatenate(p1_pts_list),
                np.concatenate(p1_nodes_list),
                best_d2,
            )

        # Single-leaf tree: Phase 1 already evaluated every triangle in the mesh
        if left[0] < 0:
            return np.sqrt(best_d2)

        # Phase 2: breadth-first branch-and-bound with tight best_d2 pruning
        pt_idx = np.arange(n, dtype=np.int32)
        root_d2 = _point_aabb_dist2(pts, np.broadcast_to(lo[0], (n, 3)), np.broadcast_to(hi[0], (n, 3)))
        keep0 = (best_d2 > 0.0) & (root_d2 < best_d2)
        if not keep0.any():
            return np.sqrt(best_d2)
        pt_idx = pt_idx[keep0]
        node_idx = np.zeros(len(pt_idx), dtype=np.int32)

        while len(pt_idx) > 0:
            is_leaf = left[node_idx] < 0
            if is_leaf.any():
                lp = pt_idx[is_leaf]
                ln = node_idx[is_leaf]
                # Skip the leaf already evaluated in Phase 1
                fresh = ln != first_leaf[lp]
                if fresh.any():
                    self._eval_nearest_leaves(pts, lp[fresh], ln[fresh], best_d2)

            internal = ~is_leaf
            if not internal.any():
                break
            ip = pt_idx[internal]
            in_ = node_idx[internal]
            cb = best_d2[ip]
            alive = cb > 0.0
            if not alive.any():
                break
            if not alive.all():
                ip = ip[alive]
                in_ = in_[alive]
                cb = cb[alive]

            p_sub = pts[ip]
            l_ch = left[in_]
            r_ch = right[in_]
            d2_l = _point_aabb_dist2(p_sub, lo[l_ch], hi[l_ch])
            d2_r = _point_aabb_dist2(p_sub, lo[r_ch], hi[r_ch])
            ok_l = d2_l < cb
            ok_r = d2_r < cb

            next_p: list[np.ndarray] = []
            next_n: list[np.ndarray] = []
            if ok_l.any():
                next_p.append(ip[ok_l])
                next_n.append(l_ch[ok_l])
            if ok_r.any():
                next_p.append(ip[ok_r])
                next_n.append(r_ch[ok_r])
            if not next_p:
                break
            pt_idx = np.concatenate(next_p)
            node_idx = np.concatenate(next_n)

        return np.sqrt(best_d2)

    def nearest_distance(
        self,
        points: np.ndarray,
        *,
        upper_bound: float | None = None,
    ) -> np.ndarray:
        """Exact minimum Euclidean distance from each 3D point in ``points`` to the triangulated
        surface stored in this BVH.

        Uses vectorised branch-and-bound AABB squared-distance pruning down to Ericson's exact
        Voronoi-region point-to-triangle distance. If ``upper_bound`` is provided, points whose
        true surface distance is ``>= upper_bound`` are capped at ``upper_bound``.
        """
        pts = np.asarray(points, dtype=np.float64)
        if pts.size == 0:
            return np.zeros(0, dtype=np.float64)
        if pts.ndim == 1:
            pts = pts.reshape(1, 3)
        n = len(pts)
        if len(self.lo) == 0 or len(self.a) == 0:
            return np.full(n, np.inf, dtype=np.float64)

        chunk_pts = 4096
        if n > chunk_pts:
            out = np.empty(n, dtype=np.float64)
            for s in range(0, n, chunk_pts):
                out[s:s + chunk_pts] = self._nearest_distance_chunk(pts[s:s + chunk_pts], upper_bound)
            return out
        return self._nearest_distance_chunk(pts, upper_bound)


# ---------------------------------------------------------------- exact distance & tri-tri primitives


def _tri_plane_interval(
    p0: np.ndarray,
    p1: np.ndarray,
    p2: np.ndarray,
    s0: np.ndarray,
    s1: np.ndarray,
    s2: np.ndarray,
    eps: float = 1e-7,
) -> tuple[np.ndarray, np.ndarray]:
    """Projected 1D interval ``[lo, hi]`` of triangle ``(p0, p1, p2)`` intersected with the plane
    ``s = 0``, given vertex signed distances ``(s0, s1, s2)``."""
    n = len(p0)
    lo = np.full(n, np.inf, dtype=np.float64)
    hi = np.full(n, -np.inf, dtype=np.float64)

    for pi, si in ((p0, s0), (p1, s1), (p2, s2)):
        on = np.abs(si) <= eps
        if on.any():
            lo[on] = np.minimum(lo[on], pi[on])
            hi[on] = np.maximum(hi[on], pi[on])

    for pi, pj, si, sj in ((p0, p1, s0, s1), (p1, p2, s1, s2), (p2, p0, s2, s0)):
        cross = (si > eps) & (sj < -eps) | (si < -eps) & (sj > eps)
        if cross.any():
            denom = si[cross] - sj[cross]
            t = pi[cross] + (pj[cross] - pi[cross]) * (si[cross] / denom)
            lo[cross] = np.minimum(lo[cross], t)
            hi[cross] = np.maximum(hi[cross], t)
    return lo, hi


def _triangles_intersect_any(
    a0: np.ndarray,
    b0: np.ndarray,
    c0: np.ndarray,
    a1: np.ndarray,
    b1: np.ndarray,
    c1: np.ndarray,
) -> bool:
    """Conservative exact Möller triangle-triangle intersection test for paired triangles
    ``(a0, b0, c0)`` vs ``(a1, b1, c1)``. Returns ``False`` only when every pair is provably
    strictly disjoint (coplanar and degenerate pairs conservatively return ``True``)."""
    if len(a0) == 0:
        return False
    eps = 1e-7

    # Step 1: separate T0 against T1's plane
    n1 = np.cross(b1 - a1, c1 - a1)
    ln1 = np.sqrt(n1[:, 0] * n1[:, 0] + n1[:, 1] * n1[:, 1] + n1[:, 2] * n1[:, 2])
    if (ln1 <= 1e-12).any():
        return True
    n1 = n1 / ln1[:, None]
    d1 = -(n1[:, 0] * a1[:, 0] + n1[:, 1] * a1[:, 1] + n1[:, 2] * a1[:, 2])
    sa0 = n1[:, 0] * a0[:, 0] + n1[:, 1] * a0[:, 1] + n1[:, 2] * a0[:, 2] + d1
    sb0 = n1[:, 0] * b0[:, 0] + n1[:, 1] * b0[:, 1] + n1[:, 2] * b0[:, 2] + d1
    sc0 = n1[:, 0] * c0[:, 0] + n1[:, 1] * c0[:, 1] + n1[:, 2] * c0[:, 2] + d1
    sep0 = ((sa0 > eps) & (sb0 > eps) & (sc0 > eps)) | ((sa0 < -eps) & (sb0 < -eps) & (sc0 < -eps))
    keep = ~sep0
    if not keep.any():
        return False
    if not keep.all():
        a0, b0, c0 = a0[keep], b0[keep], c0[keep]
        a1, b1, c1 = a1[keep], b1[keep], c1[keep]
        n1 = n1[keep]
        sa0, sb0, sc0 = sa0[keep], sb0[keep], sc0[keep]

    # Step 2: separate T1 against T0's plane
    n0 = np.cross(b0 - a0, c0 - a0)
    ln0 = np.sqrt(n0[:, 0] * n0[:, 0] + n0[:, 1] * n0[:, 1] + n0[:, 2] * n0[:, 2])
    if (ln0 <= 1e-12).any():
        return True
    n0 = n0 / ln0[:, None]
    d0 = -(n0[:, 0] * a0[:, 0] + n0[:, 1] * a0[:, 1] + n0[:, 2] * a0[:, 2])
    sa1 = n0[:, 0] * a1[:, 0] + n0[:, 1] * a1[:, 1] + n0[:, 2] * a1[:, 2] + d0
    sb1 = n0[:, 0] * b1[:, 0] + n0[:, 1] * b1[:, 1] + n0[:, 2] * b1[:, 2] + d0
    sc1 = n0[:, 0] * c1[:, 0] + n0[:, 1] * c1[:, 1] + n0[:, 2] * c1[:, 2] + d0
    sep1 = ((sa1 > eps) & (sb1 > eps) & (sc1 > eps)) | ((sa1 < -eps) & (sb1 < -eps) & (sc1 < -eps))
    keep = ~sep1
    if not keep.any():
        return False
    if not keep.all():
        a0, b0, c0 = a0[keep], b0[keep], c0[keep]
        a1, b1, c1 = a1[keep], b1[keep], c1[keep]
        n0, n1 = n0[keep], n1[keep]
        sa0, sb0, sc0 = sa0[keep], sb0[keep], sc0[keep]
        sa1, sb1, sc1 = sa1[keep], sb1[keep], sc1[keep]

    # Step 3: 1D interval overlap along intersection line D = n0 x n1
    ddir = np.cross(n0, n1)
    ld = np.sqrt(ddir[:, 0] * ddir[:, 0] + ddir[:, 1] * ddir[:, 1] + ddir[:, 2] * ddir[:, 2])
    if (ld <= 1e-6).any():
        # Coplanar or nearly coplanar triangles whose planes are within eps: conservatively keep
        return True
    dhat = ddir / ld[:, None]

    pa0 = a0[:, 0] * dhat[:, 0] + a0[:, 1] * dhat[:, 1] + a0[:, 2] * dhat[:, 2]
    pb0 = b0[:, 0] * dhat[:, 0] + b0[:, 1] * dhat[:, 1] + b0[:, 2] * dhat[:, 2]
    pc0 = c0[:, 0] * dhat[:, 0] + c0[:, 1] * dhat[:, 1] + c0[:, 2] * dhat[:, 2]
    lo0, hi0 = _tri_plane_interval(pa0, pb0, pc0, sa0, sb0, sc0, eps=eps)

    pa1 = a1[:, 0] * dhat[:, 0] + a1[:, 1] * dhat[:, 1] + a1[:, 2] * dhat[:, 2]
    pb1 = b1[:, 0] * dhat[:, 0] + b1[:, 1] * dhat[:, 1] + b1[:, 2] * dhat[:, 2]
    pc1 = c1[:, 0] * dhat[:, 0] + c1[:, 1] * dhat[:, 1] + c1[:, 2] * dhat[:, 2]
    lo1, hi1 = _tri_plane_interval(pa1, pb1, pc1, sa1, sb1, sc1, eps=eps)

    eps_t = 1e-6
    return bool(((hi0 >= lo1 - eps_t) & (hi1 >= lo0 - eps_t)).any())


def _point_aabb_dist2(p: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """Squared Euclidean distance from each point ``p[i]`` to box ``[lo[i], hi[i]]``."""
    dx = np.maximum(0.0, np.maximum(lo[:, 0] - p[:, 0], p[:, 0] - hi[:, 0]))
    dy = np.maximum(0.0, np.maximum(lo[:, 1] - p[:, 1], p[:, 1] - hi[:, 1]))
    dz = np.maximum(0.0, np.maximum(lo[:, 2] - p[:, 2], p[:, 2] - hi[:, 2]))
    return dx * dx + dy * dy + dz * dz


def point_triangle_dist2(
    p: np.ndarray,
    a: np.ndarray,
    b: np.ndarray,
    c: np.ndarray,
) -> np.ndarray:
    """Exact squared Euclidean distance from each point ``p[i]`` to triangle ``(a[i], b[i], c[i])``
    using Ericson's 7-region Voronoi formulation (NaN-safe for degenerate triangles)."""
    n = len(p)
    if n == 0:
        return np.zeros(0, dtype=np.float64)

    ab0 = b[:, 0] - a[:, 0]
    ab1 = b[:, 1] - a[:, 1]
    ab2 = b[:, 2] - a[:, 2]
    ac0 = c[:, 0] - a[:, 0]
    ac1 = c[:, 1] - a[:, 1]
    ac2 = c[:, 2] - a[:, 2]
    ap0 = p[:, 0] - a[:, 0]
    ap1 = p[:, 1] - a[:, 1]
    ap2 = p[:, 2] - a[:, 2]

    d1 = ab0 * ap0 + ab1 * ap1 + ab2 * ap2
    d2 = ac0 * ap0 + ac1 * ap1 + ac2 * ap2

    bp0 = p[:, 0] - b[:, 0]
    bp1 = p[:, 1] - b[:, 1]
    bp2 = p[:, 2] - b[:, 2]
    d3 = ab0 * bp0 + ab1 * bp1 + ab2 * bp2
    d4 = ac0 * bp0 + ac1 * bp1 + ac2 * bp2

    cp0 = p[:, 0] - c[:, 0]
    cp1 = p[:, 1] - c[:, 1]
    cp2 = p[:, 2] - c[:, 2]
    d5 = ab0 * cp0 + ab1 * cp1 + ab2 * cp2
    d6 = ac0 * cp0 + ac1 * cp1 + ac2 * cp2

    va = d3 * d6 - d5 * d4
    vb = d5 * d2 - d1 * d6
    vc = d1 * d4 - d3 * d2

    out = np.empty(n, dtype=np.float64)
    done = np.zeros(n, dtype=bool)

    # Region 1: vertex A
    m = (d1 <= 0.0) & (d2 <= 0.0)
    if m.any():
        out[m] = ap0[m] * ap0[m] + ap1[m] * ap1[m] + ap2[m] * ap2[m]
        done[m] = True

    # Region 2: vertex B
    m = (~done) & (d3 >= 0.0) & (d4 <= d3)
    if m.any():
        out[m] = bp0[m] * bp0[m] + bp1[m] * bp1[m] + bp2[m] * bp2[m]
        done[m] = True

    # Region 3: edge AB
    m = (~done) & (vc <= 0.0) & (d1 >= 0.0) & (d3 <= 0.0)
    if m.any():
        denom = d1[m] - d3[m]
        v = np.where(denom > 0.0, d1[m] / np.where(denom > 0.0, denom, 1.0), 0.0)
        dx = ap0[m] - v * ab0[m]
        dy = ap1[m] - v * ab1[m]
        dz = ap2[m] - v * ab2[m]
        out[m] = dx * dx + dy * dy + dz * dz
        done[m] = True

    # Region 4: vertex C
    m = (~done) & (d6 >= 0.0) & (d5 <= d6)
    if m.any():
        out[m] = cp0[m] * cp0[m] + cp1[m] * cp1[m] + cp2[m] * cp2[m]
        done[m] = True

    # Region 5: edge AC
    m = (~done) & (vb <= 0.0) & (d2 >= 0.0) & (d6 <= 0.0)
    if m.any():
        denom = d2[m] - d6[m]
        w = np.where(denom > 0.0, d2[m] / np.where(denom > 0.0, denom, 1.0), 0.0)
        dx = ap0[m] - w * ac0[m]
        dy = ap1[m] - w * ac1[m]
        dz = ap2[m] - w * ac2[m]
        out[m] = dx * dx + dy * dy + dz * dz
        done[m] = True

    # Region 6: edge BC
    d4_d3 = d4 - d3
    d5_d6 = d5 - d6
    m = (~done) & (va <= 0.0) & (d4_d3 >= 0.0) & (d5_d6 >= 0.0)
    if m.any():
        denom = d4_d3[m] + d5_d6[m]
        w = np.where(denom > 0.0, d4_d3[m] / np.where(denom > 0.0, denom, 1.0), 0.0)
        dx = bp0[m] - w * (c[m, 0] - b[m, 0])
        dy = bp1[m] - w * (c[m, 1] - b[m, 1])
        dz = bp2[m] - w * (c[m, 2] - b[m, 2])
        out[m] = dx * dx + dy * dy + dz * dz
        done[m] = True

    # Region 7: triangle face interior
    m = ~done
    if m.any():
        den = va[m] + vb[m] + vc[m]
        ok = den > 1e-30
        if ok.all():
            inv = 1.0 / den
            v = vb[m] * inv
            w = vc[m] * inv
            dx = ap0[m] - v * ab0[m] - w * ac0[m]
            dy = ap1[m] - v * ab1[m] - w * ac1[m]
            dz = ap2[m] - v * ab2[m] - w * ac2[m]
            out[m] = dx * dx + dy * dy + dz * dz
        else:
            idx_m = np.nonzero(m)[0]
            if ok.any():
                im = idx_m[ok]
                inv = 1.0 / den[ok]
                v = vb[im] * inv
                w = vc[im] * inv
                dx = ap0[im] - v * ab0[im] - w * ac0[im]
                dy = ap1[im] - v * ab1[im] - w * ac1[im]
                dz = ap2[im] - v * ab2[im] - w * ac2[im]
                out[im] = dx * dx + dy * dy + dz * dz
            bad = idx_m[~ok]
            da = ap0[bad] * ap0[bad] + ap1[bad] * ap1[bad] + ap2[bad] * ap2[bad]
            db = bp0[bad] * bp0[bad] + bp1[bad] * bp1[bad] + bp2[bad] * bp2[bad]
            dc = cp0[bad] * cp0[bad] + cp1[bad] * cp1[bad] + cp2[bad] * cp2[bad]
            best_deg = np.minimum(np.minimum(da, db), dc)
            for (u0, u1, u2), (e0, e1, e2) in (
                ((ap0[bad], ap1[bad], ap2[bad]), (ab0[bad], ab1[bad], ab2[bad])),
                ((ap0[bad], ap1[bad], ap2[bad]), (ac0[bad], ac1[bad], ac2[bad])),
                ((bp0[bad], bp1[bad], bp2[bad]), (c[bad, 0] - b[bad, 0], c[bad, 1] - b[bad, 1], c[bad, 2] - b[bad, 2])),
            ):
                elen2 = e0 * e0 + e1 * e1 + e2 * e2
                t = np.clip((u0 * e0 + u1 * e1 + u2 * e2) / np.where(elen2 > 0.0, elen2, 1.0), 0.0, 1.0)
                t = np.where(elen2 > 0.0, t, 0.0)
                dx = u0 - t * e0
                dy = u1 - t * e1
                dz = u2 - t * e2
                best_deg = np.minimum(best_deg, dx * dx + dy * dy + dz * dz)
            out[bad] = best_deg

    return np.maximum(out, 0.0)
