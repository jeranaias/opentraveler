"""Interference (ASM-09) and insertion paths (ASM-10) from the real meshes.

ASM-09: after every op, no two installed solids (and no solid with an active fixture) overlap
deeper than ``interference_mm``. Face contact (bonded faces, a part seated in a notch) is fine;
volume overlap is not.

ASM-10: every part an op adds moves in from its staging position along its path (straight down
when the sequence gives none), swept in ``path_step_mm`` increments against what is already in
and the active fixtures. The first place it would pass through a solid is reported.

How the depth is measured (numpy and scipy only, no new dependency): each body is a closed
triangle mesh with surface samples about ``spacing`` apart (its vertices plus area-weighted
points). A sample of body A that lies inside body B (generalized winding number) at a distance d
from B's surface means the solids overlap by at least d there; the depth of a pair is the largest
such d both ways. The resolution is the sample spacing: an overlap thinner than it between two
faces with no vertex or sample inside the other body can be missed. Open meshes are judged as
closed by the winding number (a sheet still reads its inside from its normals) and are noted.

Acceleration pipeline (identical verdicts to the exact reference method ``analyse_exact``):

1. **Conservative envelope decimation** (``mesh.conservative_decimate``): dense meshes get a
   simplified proxy with a certified two-sided Hausdorff error bound (reported on
   ``Collisions.decimation_error_mm``). Inflating proxy triangle AABBs by that error bound
   produces a strictly conservative broad-phase envelope (zero false negatives). Final
   penetration and clearance confirmation ALWAYS evaluates on the full-resolution mesh.
2. **Per-body thin-wall sampling**: surface sample spacing is computed per body from its minor
   OBB dimension / wall thickness and diagonal (clamped to ``[MIN_SPACING_MM, MAX_SPACING_MM]``),
   always including triangle vertices and unique edge midpoints on thin bodies
   (``min_dim <= THIN_BODY_MM``) so thin skins, ribs, and baffles cannot be missed in large
   assemblies.
3. **True two-stage coarse-to-fine swept collision engine**:
   - *Stage 1 (Broad-phase / Coarse)*: per-op cached body-level ``AABBTree`` culls static
     obstacles against the swept AABB, then partitions each path into ``COARSE_STEP_MM`` (40 mm)
     swept intervals tested via conservative swept AABB and dual-BVH (``TriBVH.overlaps_bvh_swept``)
     so thin walls cannot be jumped while clear intervals are rejected in O(log F).
   - *Stage 2 (Narrow-phase / Exact Fine)*: every candidate pair and interval flagged by Stage 1
     is refined to ``step_fine`` (default ``5.0 mm``) with continuous thin-wall sub-stepping when
     a thin-body segment bridges a wall, confirmed via exact ``TriBVH.nearest_distance()`` and
     exact ray-in-solid / convex half-space checks.
4. **Exact BVH nearest-triangle surface distance**: ``surface_distance()`` uses branch-and-bound
   ``TriBVH.nearest_distance()`` (Ericson Voronoi formulation) across all mesh sizes, eliminating
   the ``k=8`` vertex-proxy overestimate on ``> 600``-face curved shells.
5. **Post-insertion fixture staging**: optional ``op.fixtures_after_insert`` excludes clamps/cauls
   placed after seating from that op's insertion sweep while keeping them active in the seated
   static state and subsequent ops.
6. **Bounded multiprocessing**: distributes independent op/station checks across worker processes
   strictly capped to ``<= DEFAULT_MAX_WORKERS`` (6) workers (configurable via ``workers`` arg,
   ``tolerances["collide_workers"]``, ``OT_COLLIDE_WORKERS``, or ``MFGR_COLLIDE_WORKERS``).
"""

from __future__ import annotations

import atexit
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
import gc
import hashlib
import json
import logging
import math
import multiprocessing
import os
import threading

import numpy as np

from . import bvh as bvh_mod
from . import mesh as mesh_mod
from . import scene as scene_mod
from .model import AssemblyDraft, Clash, Collisions
from .support import _fixture_pn, fixture_key, normal_orientation, op_owners, orientation_matrix

log = logging.getLogger(__name__)

INTERFERENCE_MM = 0.2
PATH_STEP_MM = 5.0
#: minimum animated frames per move sampled on the StepPlayer quadratic ease-out curve
PLAYER_EASE_FRAMES = 25
#: Stage-1 coarse swept interval span (mm) for two-stage coarse-to-fine path checks
COARSE_STEP_MM = 40.0
#: per-body surface sample spacing bounds (mm)
MIN_SPACING_MM = 1.0
MAX_SPACING_MM = 8.0
#: backward-compatible alias for finest sample spacing (mm)
SPACING_MM = MIN_SPACING_MM
#: bodies with minor OBB thickness / shell wall thickness <= this always include edge midpoints
THIN_BODY_MM = 6.0
#: memory cap on area-weighted interior samples per body piece
MAX_BODY_SAMPLES = 12_000
#: cap on explicit edge midpoints per body piece (all thin meshes up to ~8k faces keep 100%)
MAX_EDGE_MIDPOINTS = 12_000
#: a default (straight-down) path lifts the part this many times its own height (at least MIN_LIFT_MM)
LIFT = 1.2
MIN_LIFT_MM = 50.0
#: legacy face-count constant kept for API compatibility (surface_distance is now exact for all sizes)
EXACT_FACES = 600
#: a point is inside when its winding number is above this (on the surface it is 0.5)
INSIDE = 0.75
#: upper cap on parallel collision workers (strictly <= 6 on shared machines)
DEFAULT_MAX_WORKERS = 6
#: target face count per piece for the conservative decimated envelope (meshes above this are decimated)
DECIMATE_TARGET_FACES = 2000
DECIMATE_MIN_FACES = DECIMATE_TARGET_FACES
#: minimum total triangle count or task count before spawning multiprocessing workers
MP_MIN_FACES = 10_000
MP_MIN_TASKS = 16


def resolve_workers(workers: int | None = None, tolerances: dict | None = None) -> int:
    """Resolve the collision worker cap: explicit arg -> draft tolerances ->
    ``OT_COLLIDE_WORKERS`` -> ``MFGR_COLLIDE_WORKERS`` -> ``min(DEFAULT_MAX_WORKERS, os.cpu_count() or 1)``.
    Always bounded to ``[1, DEFAULT_MAX_WORKERS]`` (``<= 6``)."""
    val: int | None = None
    if workers is not None:
        val = int(workers)
    elif tolerances:
        for k in ("collide_workers", "max_workers"):
            if k in tolerances and tolerances[k] is not None:
                try:
                    val = int(tolerances[k])
                    break
                except (TypeError, ValueError):
                    log.warning("ignoring invalid tolerances.%s=%r", k, tolerances[k])
    if val is None:
        for env_name in ("OT_COLLIDE_WORKERS", "MFGR_COLLIDE_WORKERS"):
            env = os.environ.get(env_name, "").strip()
            if env:
                try:
                    val = int(env)
                    break
                except ValueError:
                    log.warning("ignoring invalid %s=%r", env_name, env)
    if val is None:
        val = os.cpu_count() or 1
    return max(1, min(val, DEFAULT_MAX_WORKERS))


def resolve_decimate_error_mm(
    decimate_error_mm: float | None = None,
    tolerances: dict | None = None,
) -> float | None:
    """Optional upper cap (mm) on conservative-envelope decimation Hausdorff error."""
    if decimate_error_mm is not None:
        return float(decimate_error_mm)
    if tolerances and tolerances.get("decimate_error_mm") is not None:
        try:
            return float(tolerances["decimate_error_mm"])
        except (TypeError, ValueError):
            log.warning("ignoring invalid tolerances.decimate_error_mm=%r", tolerances["decimate_error_mm"])
    env = os.environ.get("MFGR_COLLIDE_DECIMATE_ERROR_MM", "").strip()
    if env:
        try:
            return float(env)
        except ValueError:
            log.warning("ignoring invalid MFGR_COLLIDE_DECIMATE_ERROR_MM=%r", env)
    return None


def body_obb_dims(
    v: np.ndarray,
    f: np.ndarray | None = None,
    *,
    is_closed: bool = False,
) -> tuple[float, float, float]:
    """Return ``(obb_min_dim, obb_diag, effective_thin_dim)`` in mm for a mesh piece.

    ``obb_min_dim`` is the minor PCA OBB extent tightened against the world AABB minimum extent
    so axis-aligned thin plates/ribs are exact. For closed thin-walled curved shells (whose OBB
    is inflated by curvature), ``effective_thin_dim`` also accounts for ``2 * volume / area``.
    """
    if len(v) == 0:
        return 0.0, 0.0, 0.0
    aabb_ext = v.max(axis=0) - v.min(axis=0)
    aabb_min = float(aabb_ext.min())
    aabb_diag = float(np.linalg.norm(aabb_ext))
    if len(v) < 4:
        return aabb_min, aabb_diag, aabb_min

    c = v - v.mean(axis=0)
    cov = (c.T @ c) / float(len(v))
    _, eigvecs = np.linalg.eigh(cov)
    proj = c @ eigvecs
    obb_ext = proj.max(axis=0) - proj.min(axis=0)
    obb_min = min(float(obb_ext.min()), aabb_min)
    obb_diag = min(float(np.linalg.norm(obb_ext)), aabb_diag)
    eff_min = obb_min

    if is_closed and f is not None and len(f) >= 4:
        a0, b0, c0 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
        cross_ab = np.cross(b0 - a0, c0 - a0)
        area = float(0.5 * np.linalg.norm(cross_ab, axis=1).sum())
        if area > 1e-9:
            vol = abs(float(np.einsum("ij,ij->i", a0, np.cross(b0, c0)).sum()) / 6.0)
            if vol > 1e-9:
                wall_t = 2.0 * vol / area
                if wall_t < eff_min:
                    eff_min = wall_t
    return obb_min, obb_diag, eff_min


def body_sample_spacing(
    v: np.ndarray,
    f: np.ndarray | None = None,
    *,
    is_closed: bool = False,
    min_spacing_mm: float = MIN_SPACING_MM,
    max_spacing_mm: float = MAX_SPACING_MM,
) -> tuple[float, bool, float]:
    """Compute per-body surface sample spacing ``(spacing_mm, is_thin, effective_thin_dim_mm)``
    as ``clamp(min(effective_thin_dim * 0.5, obb_diag / 40.0), min_spacing_mm, max_spacing_mm)``."""
    _obb_min, obb_diag, eff_min = body_obb_dims(v, f, is_closed=is_closed)
    raw = min(eff_min * 0.5, obb_diag / 40.0)
    spacing = float(np.clip(raw, min_spacing_mm, max_spacing_mm))
    return spacing, (eff_min <= THIN_BODY_MM), eff_min


def _unique_edge_midpoints(
    v: np.ndarray,
    f: np.ndarray,
    *,
    max_edges: int = MAX_EDGE_MIDPOINTS,
    min_edge_len: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Unique triangle edge midpoints and one incident face index per edge."""
    if len(f) == 0:
        return np.zeros((0, 3), dtype=np.float64), np.zeros(0, dtype=np.int32)
    nf = len(f)
    e0 = f[:, [0, 1]]
    e1 = f[:, [1, 2]]
    e2 = f[:, [2, 0]]
    edges = np.vstack([e0, e1, e2])
    fi = np.tile(np.arange(nf, dtype=np.int32), 3)
    u = np.minimum(edges[:, 0], edges[:, 1]).astype(np.int64)
    w = np.maximum(edges[:, 0], edges[:, 1]).astype(np.int64)
    valid = u != w
    if not valid.any():
        return np.zeros((0, 3), dtype=np.float64), np.zeros(0, dtype=np.int32)
    u, w, fi = u[valid], w[valid], fi[valid]
    nv = len(v)
    ekey = u * nv + w
    _, first_idx = np.unique(ekey, return_index=True)
    u = u[first_idx]
    w = w[first_idx]
    fi = fi[first_idx]

    if len(u) > max_edges:
        lens = np.linalg.norm(v[w] - v[u], axis=1)
        if min_edge_len > 0.0:
            long_m = lens > min_edge_len
            if long_m.any():
                u, w, fi, lens = u[long_m], w[long_m], fi[long_m], lens[long_m]
        if len(u) > max_edges:
            top = np.argpartition(-lens, max_edges)[:max_edges]
            top.sort()
            u, w, fi = u[top], w[top], fi[top]

    mids = 0.5 * (v[u] + v[w])
    return mids, fi


def _body_samples(
    v: np.ndarray,
    f: np.ndarray,
    spacing: float,
    seed: int,
    *,
    include_edge_midpoints: bool = False,
    max_samples: int = MAX_BODY_SAMPLES,
) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic per-body surface samples: always includes all triangle vertices, optionally
    includes unique triangle edge midpoints (for thin bodies ``min_dim <= THIN_BODY_MM``), plus
    area-weighted interior samples spaced by ``spacing`` (memory-capped by ``max_samples``)."""
    if len(f) == 0:
        return np.asarray(v, dtype=np.float64), np.full(len(v), -1, dtype=np.int32)
    vt = np.full(len(v), -1, dtype=np.int32)
    f_idx = np.arange(len(f), dtype=np.int32)
    for col in range(3):
        vt[f[:, col]] = f_idx

    parts_p: list[np.ndarray] = [np.asarray(v, dtype=np.float64)]
    parts_t: list[np.ndarray] = [vt]

    if include_edge_midpoints:
        mids, mfi = _unique_edge_midpoints(v, f, max_edges=MAX_EDGE_MIDPOINTS, min_edge_len=spacing)
        if len(mids) > 0:
            parts_p.append(mids)
            parts_t.append(mfi)

    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    total = float(area.sum())
    if total > 0.0:
        s = max(float(spacing), math.sqrt(total / float(max(1, max_samples))))
        n = np.floor(area / (s * s)).astype(np.int64)
        frac = area / (s * s) - n
        rng = np.random.default_rng(seed)
        n += (rng.random(len(n)) < frac).astype(np.int64)
        idx = np.repeat(np.arange(len(f), dtype=np.int32), n)
        if len(idx) > 0:
            r1, r2 = rng.random(len(idx)), rng.random(len(idx))
            flip = r1 + r2 > 1.0
            r1[flip], r2[flip] = 1.0 - r1[flip], 1.0 - r2[flip]
            pts = a[idx] + r1[:, None] * (b[idx] - a[idx]) + r2[:, None] * (c[idx] - a[idx])
            parts_p.append(pts)
            parts_t.append(idx)

    if len(parts_p) == 1:
        return parts_p[0], parts_t[0]
    return np.vstack(parts_p), np.concatenate(parts_t)


@dataclass
class Body:
    key: str
    v: np.ndarray
    f: np.ndarray
    lo: np.ndarray = field(init=False)
    hi: np.ndarray = field(init=False)
    pts: np.ndarray = field(init=False)
    tri: np.ndarray = field(init=False)
    is_closed: bool = field(default=False, init=False)
    is_thin: bool = field(default=False, init=False)
    min_dim_mm: float = field(default=0.0, init=False)
    sample_spacing_mm: float = field(default=0.0, init=False)
    decimation_error_mm: float = field(default=0.0, init=False)
    _connected: bool = field(default=False, init=False, repr=False)
    _tree: object = field(default=None, init=False, repr=False)
    _planes: tuple[np.ndarray, np.ndarray] | None = field(default=None, init=False, repr=False)
    _planes_checked: bool = field(default=False, init=False, repr=False)
    _tri_bvh: bvh_mod.TriBVH | None = field(default=None, init=False, repr=False)
    _env_bvh: bvh_mod.TriBVH | None = field(default=None, init=False, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False, compare=False)
    pieces: list = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        self.lo, self.hi = self.v.min(axis=0), self.v.max(axis=0)
        self.is_closed = bvh_mod.is_closed_mesh(self.f)
        if not self.is_closed:
            oriented = bvh_mod.orient_closed_manifold(self.v, self.f)
            if oriented is not None:
                self.f = oriented
                self.is_closed = True
        self.pieces = [self]

    def __getstate__(self) -> dict:
        # Omit large lazily-built acceleration structures and unpicklable locks when sending
        # bodies to worker processes; workers rebuild trees and envelope BVHs lazily on demand.
        state = self.__dict__.copy()
        state["_tree"] = None
        state["_tri_bvh"] = None
        state["_env_bvh"] = None
        state["_lock"] = None
        return state

    def __setstate__(self, state: dict) -> None:
        self.__dict__.update(state)
        self._lock = threading.RLock()

    def convex_planes(self) -> tuple[np.ndarray, np.ndarray] | None:
        if not self._planes_checked:
            with self._lock:
                if not self._planes_checked:
                    self._planes = _convex_planes(self.v, self.f)
                    self._planes_checked = True
        return self._planes

    def sample(self, spacing: float | None = None, seed: int = 1) -> None:
        comps = _components(self.f, len(self.v))
        if len(comps) <= 1:
            auto_sp, is_thin, eff_min = body_sample_spacing(self.v, self.f, is_closed=self.is_closed)
            sp = auto_sp if spacing is None else float(spacing)
            self.sample_spacing_mm = sp
            self.min_dim_mm = eff_min
            self.is_thin = is_thin
            self.pts, self.tri = _body_samples(
                self.v,
                self.f,
                sp,
                seed,
                include_edge_midpoints=is_thin,
            )
            self._connected = True
            self.pieces = [self]
            return

        self._connected = False
        self.pieces = []
        all_pts: list[np.ndarray] = []
        for i, fi in enumerate(comps):
            used = np.unique(self.f[fi])
            remap = np.full(len(self.v), -1, dtype=np.int64)
            remap[used] = np.arange(len(used), dtype=np.int64)
            p = Body(f"{self.key}#{i}", self.v[used], remap[self.f[fi]])
            auto_sp, is_thin, eff_min = body_sample_spacing(p.v, p.f, is_closed=p.is_closed)
            sp = auto_sp if spacing is None else float(spacing)
            p.sample_spacing_mm = sp
            p.min_dim_mm = eff_min
            p.is_thin = is_thin
            p.pts, p.tri = _body_samples(
                p.v,
                p.f,
                sp,
                seed * 100 + i,
                include_edge_midpoints=is_thin,
            )
            p._connected = True
            p.pieces = [p]
            self.pieces.append(p)
            all_pts.append(p.pts)
        self.pts = np.vstack(all_pts) if all_pts else np.zeros((0, 3), dtype=np.float64)
        self.tri = np.full(len(self.pts), -1, dtype=np.int32)
        self.min_dim_mm = min(p.min_dim_mm for p in self.pieces)
        self.is_thin = any(p.is_thin for p in self.pieces)
        self.sample_spacing_mm = min(p.sample_spacing_mm for p in self.pieces)

    def build_envelope(
        self,
        max_faces: int = DECIMATE_TARGET_FACES,
        max_error_mm: float | None = None,
    ) -> float:
        """Build the conservative decimated mesh and padded envelope BVH for every piece.
        Returns the maximum certified Hausdorff error bound (mm) across this body's pieces."""
        worst = 0.0
        for p in self.pieces:
            if len(p.f) > DECIMATE_MIN_FACES:
                env = mesh_mod.conservative_decimate(
                    mesh_mod.Mesh(p.v, p.f),
                    max_faces=max_faces,
                    max_error_mm=max_error_mm,
                )
                p.decimation_error_mm = env.error_mm
                p._env_bvh = bvh_mod.TriBVH.build(
                    env.mesh.v,
                    env.mesh.f,
                    leaf_size=16,
                    pad=env.error_mm,
                    drop_degenerate=False,
                )
            else:
                p.decimation_error_mm = 0.0
                p._env_bvh = bvh_mod.TriBVH.build(p.v, p.f, leaf_size=16, pad=0.0, drop_degenerate=False)
            if p.decimation_error_mm > worst:
                worst = p.decimation_error_mm
        self.decimation_error_mm = worst
        return worst

    @property
    def tree(self):
        if self._tree is None:
            with self._lock:
                if self._tree is None:
                    from scipy.spatial import cKDTree

                    self._tree = cKDTree(self.pts)
        return self._tree

    @property
    def tri_bvh(self) -> bvh_mod.TriBVH:
        if self._tri_bvh is None:
            with self._lock:
                if self._tri_bvh is None:
                    self._tri_bvh = bvh_mod.TriBVH.build(
                        self.v, self.f, leaf_size=16, pad=0.0, drop_degenerate=True
                    )
        return self._tri_bvh

    @property
    def env_bvh(self) -> bvh_mod.TriBVH:
        if self._env_bvh is None:
            with self._lock:
                if self._env_bvh is None:
                    self.build_envelope()
                    if self._env_bvh is None:
                        self._env_bvh = bvh_mod.TriBVH.build(
                            self.v, self.f, leaf_size=16, pad=self.decimation_error_mm, drop_degenerate=False
                        )
        assert self._env_bvh is not None
        return self._env_bvh


def _components(f: np.ndarray, nv: int) -> list[np.ndarray]:
    """Face index lists of the connected pieces of a mesh (shared vertices)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    if len(f) == 0:
        return []
    rows = np.concatenate([f[:, 0], f[:, 1], f[:, 2]])
    cols = np.concatenate([f[:, 1], f[:, 2], f[:, 0]])
    g = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(nv, nv))
    n, lab = connected_components(g, directed=False)
    if n <= 1:
        return [np.arange(len(f))]
    fl = lab[f[:, 0]]
    return [np.nonzero(fl == k)[0] for k in np.unique(fl)]


def _convex_planes(v: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """For a closed, outward-oriented convex polyhedron, return deduplicated outward unit face
    normals and plane offsets ``(N, D)`` such that ``x`` is inside iff ``x @ N.T < D``.
    Returns None for non-convex, open, inverted, or very large meshes."""
    if len(f) < 4 or len(f) > 512 or len(v) < 4:
        return None
    if not bvh_mod.is_closed_mesh(f):
        return None
    v0, v1, v2 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    if float(np.einsum("ij,ij->i", v0, np.cross(v1, v2)).sum()) <= 1e-6:
        return None
    fn = np.cross(v1 - v0, v2 - v0)
    ln = np.linalg.norm(fn, axis=1)
    if np.any(ln < 1e-9):
        return None
    fn = fn / ln[:, None]
    d = np.einsum("ij,ij->i", fn, v0)
    if float((v @ fn.T - d[None, :]).max()) > 5e-4:
        return None
    # Quantized spatial hash deduplication in O(N log N) before exact cosine/offset confirmation
    qkey = np.round(np.column_stack([fn * 1e4, d * 2e3])).astype(np.int64)
    _, cand_idx = np.unique(qkey, axis=0, return_index=True)
    cand_idx.sort()
    keep_n: list[np.ndarray] = []
    keep_d: list[float] = []
    for idx in cand_idx.tolist():
        n_i = fn[idx]
        d_i = float(d[idx])
        dup = False
        for kn, kd in zip(keep_n, keep_d):
            if float(n_i @ kn) > 0.9999 and abs(d_i - kd) < 5e-4:
                dup = True
                break
        if not dup:
            keep_n.append(n_i)
            keep_d.append(d_i)
    return np.asarray(keep_n, dtype=float), np.asarray(keep_d, dtype=float)


def winding(p: np.ndarray, v: np.ndarray, f: np.ndarray) -> np.ndarray:
    """Generalized winding number of each point (about 1 inside a closed mesh, 0 outside)."""
    if len(p) == 0 or len(f) == 0:
        return np.zeros(len(p))
    out = np.zeros(len(p))
    a0, b0, c0 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    chunk = max(1, int(4e6 // max(1, len(f))))
    for s in range(0, len(p), chunk):
        q = p[s:s + chunk, None, :]
        a, b, c = a0[None] - q, b0[None] - q, c0[None] - q
        la = np.sqrt(np.einsum("ijk,ijk->ij", a, a))
        lb = np.sqrt(np.einsum("ijk,ijk->ij", b, b))
        lc = np.sqrt(np.einsum("ijk,ijk->ij", c, c))
        det = (a[..., 0] * (b[..., 1] * c[..., 2] - b[..., 2] * c[..., 1])
               + a[..., 1] * (b[..., 2] * c[..., 0] - b[..., 0] * c[..., 2])
               + a[..., 2] * (b[..., 0] * c[..., 1] - b[..., 1] * c[..., 0]))
        den = (la * lb * lc + np.einsum("ijk,ijk->ij", a, b) * lc + np.einsum("ijk,ijk->ij", b, c) * la
               + np.einsum("ijk,ijk->ij", c, a) * lb)
        out[s:s + chunk] = np.arctan2(det, den).sum(axis=1) / (2 * math.pi)
    return out


def surface_distance(p: np.ndarray, b: Body) -> np.ndarray:
    """Exact minimum Euclidean distance from each point in ``p`` to body ``b``'s full-resolution
    triangulated surface, using branch-and-bound ``TriBVH.nearest_distance()``."""
    pts = np.asarray(p, dtype=np.float64)
    if pts.size == 0:
        return np.zeros(0, dtype=np.float64)
    if pts.ndim == 1:
        pts = pts.reshape(1, 3)
    if len(b.f) == 0:
        return np.full(len(pts), np.inf, dtype=np.float64)
    return b.tri_bvh.nearest_distance(pts)


def _inside_depth_exact(q: np.ndarray, b: Body, tol: float) -> tuple[float, np.ndarray | None]:
    """Reference exact inside-depth test (exact BVH surface distance + generalized winding)."""
    d = surface_distance(q, b)
    deep = d > tol
    if not deep.any():
        return 0.0, None
    q, d = q[deep], d[deep]
    order = np.argsort(-d)
    for s in range(0, len(order), 256):
        idx = order[s:s + 256]
        inside = winding(q[idx], b.v, b.f) > INSIDE
        if inside.any():
            i = idx[int(np.argmax(inside))]
            return float(d[i]), q[i]
    return 0.0, None


def _inside_depth(
    p: np.ndarray,
    b: Body,
    tol: float,
    *,
    exact_winding: bool = False,
) -> tuple[float, np.ndarray | None]:
    """The deepest of the points p inside body b (deeper than tol), and where."""
    m = np.all((p >= b.lo - 1e-9) & (p <= b.hi + 1e-9), axis=1)
    if not m.any():
        return 0.0, None
    q = p[m]
    if exact_winding or not b.is_closed:
        return _inside_depth_exact(q, b, tol)

    # Exact fast path for closed convex polyhedra: interior distance to boundary equals min(D - q @ N.T)
    planes = b.convex_planes()
    if planes is not None:
        pn, pd = planes
        depth = (pd[None, :] - q @ pn.T).min(axis=1)
        i = int(np.argmax(depth))
        if depth[i] > tol:
            return float(depth[i]), q[i]
        return 0.0, None

    # Closed watertight mesh: vectorised BVH ray-casting filters out outside points in O(log F)
    # before computing exact TriBVH.nearest_distance() on the full-resolution mesh.
    w, amb = b.tri_bvh.ray_inside_batch(q)
    cand = (w >= 1) | amb
    if not cand.any():
        return 0.0, None
    q = q[cand]
    amb = amb[cand]
    d = surface_distance(q, b)
    deep = d > tol
    if not deep.any():
        return 0.0, None
    q, d, amb = q[deep], d[deep], amb[deep]
    order = np.argsort(-d)
    for idx in order:
        if not amb[idx]:
            return float(d[idx]), q[idx]
        if float(winding(q[idx:idx + 1], b.v, b.f)[0]) > INSIDE:
            return float(d[idx]), q[idx]
    return 0.0, None


def overlap(
    a: Body,
    b: Body,
    tol: float,
    shift: np.ndarray | None = None,
    *,
    early_exit: bool = False,
    exact_winding: bool = False,
) -> tuple[float, np.ndarray | None]:
    """How deep body a (moved by ``shift``) and body b overlap: (depth mm, a point) or (0, None).
    Each body is judged by its pieces (a set of two wheels is two solids), with tight boxes.
    When ``early_exit=True``, stops on the first overlapping piece/direction pair."""
    s = np.zeros(3) if shift is None else shift
    if np.any(a.lo + s > b.hi - tol) or np.any(b.lo > a.hi + s - tol):
        return 0.0, None
    best: tuple[float, np.ndarray | None] = (0.0, None)
    for pa in a.pieces:
        for pb in b.pieces:
            r = _overlap1(pa, pb, tol, s, early_exit=early_exit, exact_winding=exact_winding)
            if r[0] > best[0]:
                best = r
                if early_exit:
                    return best
    return best


def _overlap1(
    a: Body,
    b: Body,
    tol: float,
    s: np.ndarray,
    *,
    early_exit: bool = False,
    exact_winding: bool = False,
) -> tuple[float, np.ndarray | None]:
    if np.any(a.lo + s > b.hi - tol) or np.any(b.lo > a.hi + s - tol):
        return 0.0, None

    # Conservative-envelope + exact-BVH triangle-triangle disjointness proof for connected closed solids:
    # If the surfaces of (a + s) and b are strictly disjoint, then either the solids are
    # completely disjoint or one is completely contained in the other (checked with 1 ray each).
    if (
        not exact_winding
        and a.is_closed
        and b.is_closed
        and a._connected
        and b._connected
        and (len(a.f) > 32 or len(b.f) > 32)
        and len(a.pts) > 0
        and len(b.pts) > 0
    ):
        disjoint = not a.env_bvh.overlaps_bvh(b.env_bvh, s, tol=0.0)
        if not disjoint:
            disjoint = not a.tri_bvh.overlaps_bvh(b.tri_bvh, s, tol=0.0, exact_tri=True)
        if disjoint:
            w_ab, amb_ab = b.tri_bvh.ray_inside_batch(a.pts[:1] + s)
            if w_ab[0] < 1 and not amb_ab[0]:
                w_ba, amb_ba = a.tri_bvh.ray_inside_batch(b.pts[:1] - s)
                if w_ba[0] < 1 and not amb_ba[0]:
                    return 0.0, None

    d1, p1 = _inside_depth(a.pts + s, b, tol, exact_winding=exact_winding)
    if early_exit and d1 > 0.0:
        return d1, p1
    d2, p2 = _inside_depth(b.pts - s, a, tol, exact_winding=exact_winding)  # b's samples inside a, in a's own frame
    if d1 >= d2:
        return d1, p1
    return d2, (p2 + s if p2 is not None else None)


def _pair_swept_may_overlap(
    a: Body,
    b: Body,
    off_lo: np.ndarray,
    off_hi: np.ndarray,
    tol: float,
) -> bool:
    """Conservative Stage-1 broad/mid-phase check for whether body ``a`` translated over every
    shift in ``[off_lo, off_hi]`` can overlap body ``b`` deeper than ``tol``.

    Returns ``False`` only when it is mathematically certain that NO translation in
    ``[off_lo, off_hi]`` produces an overlap (zero false negatives, even for thin walls).
    """
    if np.any(a.lo + off_lo > b.hi - tol) or np.any(b.lo > a.hi + off_hi - tol):
        return False
    mid = 0.5 * (off_lo + off_hi)
    for pa in a.pieces:
        for pb in b.pieces:
            if np.any(pa.lo + off_lo > pb.hi - tol) or np.any(pb.lo > pa.hi + off_hi - tol):
                continue
            if (
                pa.is_closed
                and pb.is_closed
                and pa._connected
                and pb._connected
                and (len(pa.f) > 32 or len(pb.f) > 32)
                and len(pa.pts) > 0
                and len(pb.pts) > 0
            ):
                disjoint = not pa.env_bvh.overlaps_bvh_swept(pb.env_bvh, off_lo, off_hi, tol=0.0)
                if not disjoint and (pa.decimation_error_mm > 0.0 or pb.decimation_error_mm > 0.0):
                    disjoint = not pa.tri_bvh.overlaps_bvh_swept(pb.tri_bvh, off_lo, off_hi, tol=0.0)
                if disjoint:
                    # Surfaces never touch across [off_lo, off_hi]; verify non-containment at midpoint
                    w_ab, amb_ab = pb.tri_bvh.ray_inside_batch(pa.pts[:1] + mid)
                    if w_ab[0] < 1 and not amb_ab[0]:
                        w_ba, amb_ba = pa.tri_bvh.ray_inside_batch(pb.pts[:1] - mid)
                        if w_ba[0] < 1 and not amb_ba[0]:
                            continue
            return True
    return False


# ---------------------------------------------------------------- per-op static obstacle cache


class _OpObstacleCache:
    """Caches body-level ``AABBTree`` broad-phase indices for static installed obstacle sets.

    Within an op (and across ops sharing the same static installed set), the obstacle AABB tree
    is built once and reused across every moving group and every path station.
    """

    def __init__(self, bodies: dict[str, Body]) -> None:
        self._bodies = bodies
        self._trees: dict[tuple[str, ...], bvh_mod.AABBTree] = {}
        self._lock = threading.RLock()

    def get(self, obs_keys: tuple[str, ...]) -> bvh_mod.AABBTree:
        with self._lock:
            tree = self._trees.get(obs_keys)
            if tree is None:
                if obs_keys:
                    lo = np.array([self._bodies[k].lo for k in obs_keys], dtype=np.float64)
                    hi = np.array([self._bodies[k].hi for k in obs_keys], dtype=np.float64)
                else:
                    lo = np.zeros((0, 3), dtype=np.float64)
                    hi = np.zeros((0, 3), dtype=np.float64)
                tree = bvh_mod.AABBTree.build(lo, hi, leaf_size=8)
                self._trees[obs_keys] = tree
            return tree


# ---------------------------------------------------------------- schedule & worker tasks


def _thin_wall_bisect_hit(
    bk: Body,
    bo: Body,
    tol: float,
    off0: np.ndarray,
    off1: np.ndarray,
    frac0: float,
    frac1: float,
    sub_step: float,
    max_depth: int = 5,
) -> tuple[float, np.ndarray | None, float]:
    """Adaptive BVH-pruned binary bisection on ``(off0, off1)`` for thin-wall tunneling when
    both endpoints missed yet the swept segment overlaps the obstacle BVH.

    Evaluates strictly in forward order ``t in (0, 1)`` and prunes any half-interval whose
    swept BVH does not overlap, returning the earliest hitting ``(depth, at, fraction)``.
    """
    stack: list[tuple[np.ndarray, np.ndarray, float, float, int]] = [(off0, off1, frac0, frac1, 0)]
    while stack:
        a_off, b_off, fa, fb, depth = stack.pop()
        seg_len = float(np.linalg.norm(b_off - a_off))
        seg_lo = np.minimum(a_off, b_off)
        seg_hi = np.maximum(a_off, b_off)
        if not _pair_swept_may_overlap(bk, bo, seg_lo, seg_hi, tol):
            continue
        mid_off = 0.5 * (a_off + b_off)
        mid_frac = 0.5 * (fa + fb)
        dep, at = overlap(bk, bo, tol, shift=mid_off, early_exit=True)
        if seg_len <= sub_step or depth >= max_depth:
            if dep > 0.0:
                return dep, at, mid_frac
            continue
        if dep > 0.0:
            # Check if an even earlier hit exists in the left half before returning midpoint
            l_dep, l_at, l_frac = _thin_wall_bisect_hit(
                bk, bo, tol, a_off, mid_off, fa, mid_frac, sub_step, max_depth=max_depth - depth - 1
            )
            if l_dep > 0.0:
                return l_dep, l_at, l_frac
            return dep, at, mid_frac
        # Push right half first so LIFO stack explores earlier left half first
        stack.append((mid_off, b_off, mid_frac, fb, depth + 1))
        stack.append((a_off, mid_off, fa, mid_frac, depth + 1))
    return 0.0, None, frac0


@dataclass(frozen=True)
class _PathTask:
    order_idx: int
    op_seq: int
    lead: str
    keys: tuple[str, ...]
    obstacles: tuple[str, ...]
    allowed_pairs: frozenset[tuple[str, str]]
    fracs: tuple[float, ...]
    offs: np.ndarray  # (S, 3) float64
    path_tol: float
    default_path: bool
    station_start: int = 0  # global station index when split into station chunks
    step_mm: float = PATH_STEP_MM
    coarse_step_mm: float = COARSE_STEP_MM
    prev_off: np.ndarray | None = None
    prev_frac: float | None = None


@dataclass(frozen=True)
class _InterTask:
    order_idx: int
    op_seq: int
    a: str
    b: str
    tol: float
    allowed: str | None


def _eval_path_task(
    task: _PathTask,
    bodies: dict[str, Body],
    obs_cache: _OpObstacleCache,
) -> tuple[int, int, Clash | None]:
    """Two-stage coarse-to-fine swept collision check (``40 mm -> 5 mm``):

    - **Stage 1 (Broad-phase / Coarse)**: cached ``AABBTree`` whole-path pruning followed by
      ``coarse_step_mm`` (40 mm) conservative swept intervals tested via swept body AABB and
      ``TriBVH.overlaps_bvh_swept`` so clear intervals are rejected in O(log F) while thin walls
      cannot be jumped.
    - **Stage 2 (Narrow-phase / Exact Fine)**: refines every flagged candidate pair & interval
      at ``step_mm`` (default 5 mm) using full-resolution ``TriBVH.nearest_distance()`` and
      continuous thin-wall sub-stepping if a thin-body segment bridges a wall between endpoints.
    """
    if not task.obstacles or len(task.offs) == 0:
        return task.order_idx, task.station_start, None

    tree = obs_cache.get(task.obstacles)
    offs = task.offs
    min_off = offs.min(axis=0)
    max_off = offs.max(axis=0)
    if task.prev_off is not None:
        min_off = np.minimum(min_off, task.prev_off)
        max_off = np.maximum(max_off, task.prev_off)
    tol = task.path_tol
    n_stations = len(offs)

    # Stage 1A: whole-path AABBTree broad-phase pruning per moving key
    key_obs: list[tuple[str, list[str], np.ndarray, np.ndarray]] = []
    for k in task.keys:
        bk = bodies[k]
        cand_idx = tree.query_box(bk.lo + min_off, bk.hi + max_off, tol=tol)
        if len(cand_idx) == 0:
            continue
        obs_list = [task.obstacles[int(i)] for i in cand_idx if (k, task.obstacles[int(i)]) not in task.allowed_pairs]
        if not obs_list:
            continue
        obs_lo_tol = np.array([bodies[o].lo for o in obs_list], dtype=np.float64) + tol
        obs_hi_tol = np.array([bodies[o].hi for o in obs_list], dtype=np.float64) - tol
        key_obs.append((k, obs_list, obs_lo_tol, obs_hi_tol))

    if not key_obs:
        return task.order_idx, task.station_start, None

    # Stage 1B: coarse swept intervals (default 40 mm) walked in exact forward order
    step_fine = max(float(task.step_mm), 1e-6)
    step_coarse = max(float(task.coarse_step_mm), step_fine)
    stride = max(1, int(round(step_coarse / step_fine)))

    for s0 in range(0, n_stations, stride):
        s1 = min(n_stations - 1, s0 + stride - 1)
        # Include preceding station (when present) so thin-wall segments into s0 have zero cracks
        lo_idx = max(0, s0 - 1)
        sub_offs = offs[lo_idx:s1 + 1]
        c_lo = sub_offs.min(axis=0)
        c_hi = sub_offs.max(axis=0)
        if s0 == 0 and task.prev_off is not None:
            c_lo = np.minimum(c_lo, task.prev_off)
            c_hi = np.maximum(c_hi, task.prev_off)

        flagged: list[tuple[str, list[str]]] = []
        for k, obs_list, obs_lo_tol, obs_hi_tol in key_obs:
            bk = bodies[k]
            k_clo = bk.lo + c_lo
            k_chi = bk.hi + c_hi
            ov = (
                np.all(k_clo[None, :] <= obs_hi_tol, axis=1)
                & np.all(obs_lo_tol <= k_chi[None, :], axis=1)
            )
            if not ov.any():
                continue
            cand_o: list[str] = []
            for ci in np.nonzero(ov)[0]:
                o = obs_list[int(ci)]
                if _pair_swept_may_overlap(bk, bodies[o], c_lo, c_hi, tol):
                    cand_o.append(o)
            if cand_o:
                flagged.append((k, cand_o))

        if not flagged:
            continue

        # Stage 2: exact fine refinement over [s0..s1] with early exit on first hit
        for si in range(s0, s1 + 1):
            off = offs[si]
            prev_off = offs[si - 1] if si > 0 else task.prev_off
            prev_frac = task.fracs[si - 1] if si > 0 else task.prev_frac
            for k, cand_o in flagged:
                bk = bodies[k]
                k_lo = bk.lo + off
                k_hi = bk.hi + off
                for o in cand_o:
                    bo = bodies[o]
                    # 1) Exact fine station check
                    if not (np.any(k_lo > bo.hi - tol) or np.any(bo.lo > k_hi - tol)):
                        dep, at = overlap(bk, bo, tol, shift=off, early_exit=True)
                        if dep > 0.0:
                            return task.order_idx, task.station_start + si, Clash(
                                kind="path",
                                op=task.op_seq,
                                a=task.lead,
                                b=o,
                                depth_mm=round(dep, 2),
                                at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                                fraction=round(task.fracs[si], 3),
                                default_path=task.default_path,
                            )

                    # 2) Continuous thin-wall tunneling guard when both endpoints missed yet BOTH
                    #    bodies are thinner than the step along the path and the swept segment
                    #    crosses the obstacle BVH (adaptive BVH bisection, forward-ordered).
                    if prev_off is not None and prev_frac is not None:
                        delta = off - prev_off
                        seg_len = float(np.linalg.norm(delta))
                        thresh = seg_len + 2.0 * tol
                        if (
                            bk.min_dim_mm > 0.0
                            and bo.min_dim_mm > 0.0
                            and bk.min_dim_mm < thresh
                            and bo.min_dim_mm < thresh
                        ):
                            sub_step = max(0.5, 0.5 * min(bk.min_dim_mm, bo.min_dim_mm))
                            dep, at, sub_frac = _thin_wall_bisect_hit(
                                bk, bo, tol, prev_off, off, prev_frac, task.fracs[si], sub_step
                            )
                            if dep > 0.0:
                                return task.order_idx, task.station_start + si, Clash(
                                    kind="path",
                                    op=task.op_seq,
                                    a=task.lead,
                                    b=o,
                                    depth_mm=round(dep, 2),
                                    at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                                    fraction=round(sub_frac, 3),
                                    default_path=task.default_path,
                                )

    return task.order_idx, task.station_start, None


def _eval_inter_batch(
    tasks: list[_InterTask],
    bodies: dict[str, Body],
) -> list[tuple[int, Clash]]:
    """Evaluate a batch of static interference (ASM-09) pairs."""
    out: list[tuple[int, Clash]] = []
    for t in tasks:
        dep, at = overlap(bodies[t.a], bodies[t.b], t.tol, early_exit=False)
        if dep > 0.0:
            out.append((
                t.order_idx,
                Clash(
                    kind="interference",
                    op=t.op_seq,
                    a=t.a,
                    b=t.b,
                    depth_mm=round(dep, 2),
                    at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                    allowed=t.allowed,
                ),
            ))
    return out


# ---------------------------------------------------------------- worker pool state

_WORKER_BODIES: dict[str, Body] | None = None
_WORKER_OBS_CACHE: _OpObstacleCache | None = None


def _cap_worker_blas_threads() -> None:
    """Ensure each worker process stays single-threaded in BLAS/OpenMP so total threads <= workers."""
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[var] = "1"
    try:
        from threadpoolctl import threadpool_limits

        threadpool_limits(limits=1)
    except ImportError:
        log.debug("threadpoolctl not installed; relying on BLAS env vars for worker thread cap")


def _clear_worker_globals() -> None:
    global _WORKER_BODIES, _WORKER_OBS_CACHE
    _WORKER_BODIES = None
    _WORKER_OBS_CACHE = None
    gc.collect()


atexit.register(_clear_worker_globals)


def _worker_init(bodies: dict[str, Body]) -> None:
    global _WORKER_BODIES, _WORKER_OBS_CACHE
    _clear_worker_globals()
    _cap_worker_blas_threads()
    _WORKER_BODIES = bodies
    _WORKER_OBS_CACHE = _OpObstacleCache(bodies)


def _worker_run_path(task: _PathTask) -> tuple[int, int, Clash | None]:
    assert _WORKER_BODIES is not None and _WORKER_OBS_CACHE is not None
    return _eval_path_task(task, _WORKER_BODIES, _WORKER_OBS_CACHE)


def _worker_run_inter_batch(tasks: list[_InterTask]) -> list[tuple[int, Clash]]:
    assert _WORKER_BODIES is not None
    return _eval_inter_batch(tasks, _WORKER_BODIES)


def _is_daemon_process() -> bool:
    try:
        return bool(multiprocessing.current_process().daemon)
    except RuntimeError:
        return False


# ---------------------------------------------------------------- keys, bodies, paths


def _canon_key_value(val: object) -> object:
    if val is None or isinstance(val, (bool, int, float, str)):
        if isinstance(val, float) and not math.isfinite(val):
            raise TypeError(f"non-finite float in cache key: {val!r}")
        return val
    if isinstance(val, np.integer):
        return int(val)
    if isinstance(val, np.floating):
        fval = float(val)
        if not math.isfinite(fval):
            raise TypeError(f"non-finite numpy float in cache key: {val!r}")
        return fval
    if isinstance(val, np.ndarray):
        return [_canon_key_value(x) for x in val.tolist()]
    if isinstance(val, (list, tuple)):
        return [_canon_key_value(x) for x in val]
    if isinstance(val, dict):
        return {str(k): _canon_key_value(v) for k, v in sorted(val.items(), key=lambda kv: str(kv[0]))}
    raise TypeError(f"unsupported type in collisions_key: {type(val).__name__}")


def collisions_key(d: AssemblyDraft, contacts_key: str) -> str:
    body = {
        "c": contacts_key,
        "t": _canon_key_value(d.tolerances),
        "w": _canon_key_value(d.allow_overlap),
        "o": [
            (
                o.seq,
                [c.line for c in o.consumes],
                list(o.fixtures),
                list(getattr(o, "fixtures_after_insert", ()) or ()),
                o.orientation,
                _canon_key_value(o.paths),
                _canon_key_value(o.move_with),
            )
            for o in d.ordered_ops()
        ],
        "v": 4,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def _bodies(d: AssemblyDraft, meshes: dict) -> tuple[dict[str, Body], list[str]]:
    bom = d.mbom
    out: dict[str, Body] = {}
    unchecked: list[str] = []
    oriented_cache: dict[str, mesh_mod.Mesh] = {}

    def _oriented(pn: str, m: mesh_mod.Mesh) -> mesh_mod.Mesh:
        got = oriented_cache.get(pn)
        if got is None:
            got = mesh_mod.orient_outward(m)
            oriented_cache[pn] = got
        return got

    for inst in scene_mod.instances(bom):
        m = meshes.get(inst.item)
        if m is None or len(m.v) == 0 or len(m.f) == 0:
            unchecked.append(inst.id)
            continue
        t = _oriented(inst.item, m).transformed(inst.matrix)
        out[inst.id] = Body(inst.id, np.asarray(t.v, float), np.asarray(t.f, int))
    for pn, it in bom.items.items():
        if it.kind != "fixture" or it.placement is None:
            continue
        m = meshes.get(pn) if it.mesh else None
        if m is None and it.box_mm:
            from .support import _box_mesh

            m = _box_mesh(it.box_mm)
        if m is None or len(m.v) == 0:
            continue
        t = _oriented(f"fx:{pn}", m).transformed(it.placement)
        out[fixture_key(pn)] = Body(fixture_key(pn), np.asarray(t.v, float), np.asarray(t.f, int))
    return out, unchecked


def _allowed(d: AssemblyDraft, a: str, b: str) -> str | None:
    """The allow_overlap reason for this pair (refs match a part number, line id or fixture)."""
    bom = d.mbom

    def names(key: str) -> set[str]:
        if key.startswith("fx:"):
            return {key[3:].lower()}
        out = set()
        for lid in key.split("/"):
            ln = bom.line(lid)
            out.add(lid.lower())
            if ln is not None:
                out.add(ln.child.lower())
        return out

    na, nb = names(a), names(b)
    for w in d.allow_overlap:
        x, y = w["a"].lower(), w["b"].lower()
        if (x in na and y in nb) or (x in nb and y in na):
            return w["reason"]
    return None


def default_path(body_lo: np.ndarray, body_hi: np.ndarray, R: np.ndarray) -> list[list[float]]:
    """Straight down: staged above its place by LIFT x its height (world frame)."""
    corners = np.array([[x, y, z] for x in (body_lo[0], body_hi[0]) for y in (body_lo[1], body_hi[1])
                        for z in (body_lo[2], body_hi[2])])
    h = float(np.ptp(corners @ R[2]))
    return [[0.0, 0.0, round(max(MIN_LIFT_MM, LIFT * h), 1)], [0.0, 0.0, 0.0]]


def along_path(path_world: list[list[float]], R: np.ndarray, frac: float) -> np.ndarray:
    """Product-frame offset at arc-length fraction ``frac`` in ``[0, 1]`` along ``path_world``.
    Exact Python counterpart of ``web/src/asm/StepPlayer.tsx:along()`` + ``toProduct()``."""
    pts = [R.T @ np.asarray(p, dtype=float) for p in path_world]
    if not pts:
        return np.zeros(3, dtype=float)
    if len(pts) == 1:
        return pts[0].copy()
    seg = [float(np.linalg.norm(pts[i + 1] - pts[i])) for i in range(len(pts) - 1)]
    total = sum(seg)
    if total <= 0.0:
        return pts[-1].copy()
    f = min(1.0, max(0.0, float(frac)))
    left = f * total
    for i, L in enumerate(seg):
        if left <= L or i == len(seg) - 1:
            t = min(1.0, left / L) if L > 0.0 else 1.0
            return pts[i] + t * (pts[i + 1] - pts[i])
        left -= L
    return pts[-1].copy()


def player_frame_stations(
    path_world: list[list[float]],
    R: np.ndarray,
    n_frames: int = PLAYER_EASE_FRAMES,
    *,
    include_end: bool = False,
) -> list[tuple[float, np.ndarray]]:
    """Exact ``StepPlayer.tsx`` quadratic ease-out frames ``e = 1 - (1 - k)^2`` along ``path_world``.
    Returns ``(e, offset_product)`` tuples in forward animation order."""
    n = max(2, int(n_frames))
    pts = [R.T @ np.asarray(p, dtype=float) for p in path_world]
    if len(pts) < 2:
        return []
    total = sum(float(np.linalg.norm(pts[i + 1] - pts[i])) for i in range(len(pts) - 1))
    if total <= 0.0:
        return []
    out: list[tuple[float, np.ndarray]] = []
    limit = n if include_end else (n - 1)
    for fi in range(limit):
        k = fi / (n - 1)
        e = 1.0 - (1.0 - k) ** 2
        out.append((e, along_path(path_world, R, e)))
    return out


def _stations(
    path_world: list[list[float]],
    R: np.ndarray,
    step: float,
    *,
    include_player_frames: bool = True,
    player_frames: int = PLAYER_EASE_FRAMES,
) -> list[tuple[float, np.ndarray]]:
    """(share of the move done, product-frame offset) every ``step`` mm from staging AND at every
    ``StepPlayer.tsx`` quadratic ease-out frame (not the seated end ``1.0``), sorted forward."""
    pts = [R.T @ np.asarray(p, float) for p in path_world]
    seg = [float(np.linalg.norm(pts[i + 1] - pts[i])) for i in range(len(pts) - 1)]
    total = sum(seg)
    if total <= 0:
        return []
    raw: list[tuple[float, np.ndarray]] = []
    done = 0.0
    for i, L in enumerate(seg):
        n = max(1, int(math.ceil(L / step)))
        for k in range(n):
            t = k / n
            raw.append(((done + t * L) / total, pts[i] + t * (pts[i + 1] - pts[i])))
        if L > 1e-9 and n == 1:
            raw.append(((done + 0.5 * L) / total, pts[i] + 0.5 * (pts[i + 1] - pts[i])))
        if i + 1 < len(seg):
            raw.append(((done + L) / total, pts[i + 1]))
        done += L
    if include_player_frames and player_frames >= 2:
        raw.extend(player_frame_stations(path_world, R, n_frames=player_frames, include_end=False))
    raw.sort(key=lambda item: item[0])
    out: list[tuple[float, np.ndarray]] = []
    for fr, off in raw:
        if not out or abs(fr - out[-1][0]) > 1e-4:
            out.append((fr, off))
    return out


def resolve_op_paths(
    d: AssemblyDraft,
    *,
    bodies: dict[str, Body] | None = None,
    bounds: scene_mod.Bounds | None = None,
) -> dict[str, dict[str, list[list[float]]]]:
    """Canonical shared insertion path map ``{str(seq): {line_id: waypoints_world}}`` used by BOTH
    the ASM-10 collision checker and the web ``StepPlayer`` scene API.

    Guarantees a single source of truth: explicit ``op.paths[lead]`` when provided, else the exact
    ``default_path(blo, bhi, R)`` from the part's world bounding box in the op's orientation.
    """
    under_bodies: dict[str, list[str]] = {}
    if bodies is not None:
        for k in bodies:
            if not k.startswith("fx:"):
                for lid in k.split("/"):
                    under_bodies.setdefault(lid, []).append(k)
    lboxes = scene_mod.line_boxes(d.mbom, bounds) if (bodies is None and bounds) else {}
    owners = op_owners(d)
    orient: dict[str, str] = {}
    out: dict[str, dict[str, list[list[float]]]] = {}
    for op in d.ordered_ops():
        ctx = owners[op.seq]
        try:
            name = normal_orientation(op.orientation) or orient.get(ctx, "upright")
        except ValueError:
            name = orient.get(ctx, "upright")
        orient[ctx] = name
        R = orientation_matrix(name)
        groups: dict[str, list[str]] = {}
        for c in op.consumes:
            groups.setdefault(op.move_with.get(c.line, c.line), []).append(c.line)
        op_paths: dict[str, list[list[float]]] = {}
        for lead, lines in groups.items():
            given = op.paths.get(lead)
            if given:
                path = given
            elif bodies is not None:
                keys = [k for ln in lines for k in under_bodies.get(ln, [])]
                if not keys:
                    continue
                blo = np.min([bodies[k].lo for k in keys], axis=0)
                bhi = np.max([bodies[k].hi for k in keys], axis=0)
                path = default_path(blo, bhi, R)
            else:
                boxes = [lboxes[ln] for ln in lines if ln in lboxes]
                if not boxes:
                    continue
                blo = np.min([b[0] for b in boxes], axis=0)
                bhi = np.max([b[1] for b in boxes], axis=0)
                path = default_path(blo, bhi, R)
            for ln in lines:
                op_paths[ln] = path
        if op_paths:
            out[str(op.seq)] = op_paths
    return out


def _plan_tasks(
    d: AssemblyDraft,
    bodies: dict[str, Body],
    tol: float,
    step: float,
    clear: float,
) -> tuple[list[_PathTask], list[_InterTask], dict[str, dict[str, list[list[float]]]]]:
    """Single lightweight pass over ``d.ordered_ops()`` producing all independent ASM-10 path
    tasks and ASM-09 static interference tasks in exact deterministic order."""
    under: dict[str, list[str]] = {}  # line id -> body keys under it
    for k in bodies:
        if not k.startswith("fx:"):
            for lid in k.split("/"):
                under.setdefault(lid, []).append(k)

    # Pre-cache allow_overlap lookups (rarely populated; O(1) when empty)
    allow_cache: dict[tuple[str, str], str | None] = {}

    def allowed_reason(a: str, b: str) -> str | None:
        if not d.allow_overlap:
            return None
        pair = (a, b) if a <= b else (b, a)
        if pair not in allow_cache:
            allow_cache[pair] = _allowed(d, a, b)
        return allow_cache[pair]

    owners = op_owners(d)
    installed: dict[str, list[str]] = {}
    active: dict[str, list[str]] = {}
    orient: dict[str, str] = {}
    seen_pairs: set[tuple[str, str]] = set()
    path_tasks: list[_PathTask] = []
    inter_tasks: list[_InterTask] = []
    used_all: dict[str, dict[str, list[list[float]]]] = {}
    order_seq = 0
    path_tol = tol + clear

    for op in d.ordered_ops():
        ctx = owners[op.seq]
        try:
            name = normal_orientation(op.orientation) or orient.get(ctx, "upright")
        except ValueError:
            name = orient.get(ctx, "upright")
        orient[ctx] = name
        R = orientation_matrix(name)
        if op.fixtures:
            norm_fx: list[str] = []
            for f in op.fixtures:
                if f is None or not str(f).strip():
                    log.warning("ignoring invalid fixture reference %r on op %s", f, op.seq)
                    continue
                norm_fx.append(_fixture_pn(f))
            active[ctx] = norm_fx
        fx = [fixture_key(f) for f in active.get(ctx, []) if fixture_key(f) in bodies]
        # Optional fixtures_after_insert (clamps/cauls placed after the part is seated):
        # excluded from this op's insertion sweep, then activated for static seating & subsequent ops.
        raw_after = getattr(op, "fixtures_after_insert", None) or ()
        after_pns: list[str] = []
        for f in raw_after:
            if f is None or not str(f).strip():
                log.warning("ignoring invalid fixtures_after_insert reference %r on op %s", f, op.seq)
                continue
            after_pns.append(_fixture_pn(f))
        after_keys = {fixture_key(f) for f in after_pns if fixture_key(f) in bodies}
        fx_sweep = [f for f in fx if f not in after_keys]

        have = installed.setdefault(ctx, [])
        used_paths: dict[str, list[list[float]]] = {}
        placed_now: list[str] = []
        groups: dict[str, list[str]] = {}  # leader line -> lines moving with it
        for c in op.consumes:
            groups.setdefault(op.move_with.get(c.line, c.line), []).append(c.line)

        for lead, lines in groups.items():
            keys = [k for ln in lines for k in under.get(ln, []) if k not in have and k not in placed_now]
            if not keys:
                continue
            given = op.paths.get(lead)
            blo = np.min([bodies[k].lo for k in keys], axis=0)
            bhi = np.max([bodies[k].hi for k in keys], axis=0)
            path = given or default_path(blo, bhi, R)
            for ln in lines:
                used_paths[ln] = path
            obstacles = tuple(fx_sweep + have + placed_now)
            stations = _stations(path, R, step)
            if obstacles and stations:
                allowed_pairs = frozenset(
                    (k, o) for k in keys for o in obstacles if allowed_reason(k, o)
                )
                fracs = tuple(fr for fr, _ in stations)
                offs = np.asarray([of for _, of in stations], dtype=np.float64)
                path_tasks.append(_PathTask(
                    order_idx=order_seq,
                    op_seq=op.seq,
                    lead=lead,
                    keys=tuple(keys),
                    obstacles=obstacles,
                    allowed_pairs=allowed_pairs,
                    fracs=fracs,
                    offs=offs,
                    path_tol=path_tol,
                    default_path=not given,
                    step_mm=step,
                    coarse_step_mm=max(COARSE_STEP_MM, step),
                ))
                order_seq += 1
            placed_now += keys

        # Activate post-insertion fixtures for the seated static state and subsequent ops
        if after_pns:
            cur_fx = list(active.get(ctx, []))
            for f in after_pns:
                if f not in cur_fx:
                    cur_fx.append(f)
            active[ctx] = cur_fx
        fx_seated = [fixture_key(f) for f in active.get(ctx, []) if fixture_key(f) in bodies]

        # Static interference pairs after the op (broad-phase AABB filter eliminates disjoint pairs immediately)
        new = placed_now
        for i, k in enumerate(new):
            bk = bodies[k]
            for o in fx_seated + have + new[i + 1:]:
                pair = tuple(sorted((k, o)))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                bo = bodies[o]
                if not (np.any(bk.lo > bo.hi - tol) or np.any(bo.lo > bk.hi - tol)):
                    inter_tasks.append(_InterTask(
                        order_idx=order_seq,
                        op_seq=op.seq,
                        a=k,
                        b=o,
                        tol=tol,
                        allowed=allowed_reason(k, o),
                    ))
                    order_seq += 1

        for f in fx_seated:
            bf = bodies[f]
            for k in have:
                pair = tuple(sorted((k, f)))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                bk = bodies[k]
                if not (np.any(bk.lo > bf.hi - tol) or np.any(bf.lo > bk.hi - tol)):
                    inter_tasks.append(_InterTask(
                        order_idx=order_seq,
                        op_seq=op.seq,
                        a=k,
                        b=f,
                        tol=tol,
                        allowed=allowed_reason(k, f),
                    ))
                    order_seq += 1

        have += new
        for c in op.consumes:
            for sub_ctx, sub_keys in list(installed.items()):
                if sub_ctx != ctx and any(c.line in k.split("/") for k in sub_keys):
                    have += [k for k in sub_keys if k not in have]
        if used_paths:
            used_all[str(op.seq)] = used_paths

    return path_tasks, inter_tasks, used_all


def _split_station_waves(task: _PathTask, n_workers: int) -> list[list[_PathTask]]:
    """Split a long single-op path task into ordered waves of station slices across ``n_workers``
    so earlier waves exit early before later waves are even submitted."""
    n = len(task.offs)
    chunk = max(4, min(16, (n + n_workers * 2 - 1) // (n_workers * 2)))
    slices: list[_PathTask] = []
    for s in range(0, n, chunk):
        e = min(n, s + chunk)
        slices.append(_PathTask(
            order_idx=task.order_idx,
            op_seq=task.op_seq,
            lead=task.lead,
            keys=task.keys,
            obstacles=task.obstacles,
            allowed_pairs=task.allowed_pairs,
            fracs=task.fracs[s:e],
            offs=task.offs[s:e],
            path_tol=task.path_tol,
            default_path=task.default_path,
            station_start=s,
            step_mm=task.step_mm,
            coarse_step_mm=task.coarse_step_mm,
            prev_off=(task.offs[s - 1] if s > 0 else task.prev_off),
            prev_frac=(task.fracs[s - 1] if s > 0 else task.prev_frac),
        ))
    return [slices[i:i + n_workers] for i in range(0, len(slices), n_workers)]


def analyse(
    d: AssemblyDraft,
    meshes: dict,
    contacts_key: str = "",
    *,
    workers: int | None = None,
    decimate_error_mm: float | None = None,
) -> Collisions:
    """Accelerated interference (ASM-09) and two-stage coarse-to-fine swept insertion-path
    (ASM-10) analysis.

    Uses exact branch-and-bound ``TriBVH.nearest_distance()``, per-body thin-wall sampling,
    conservative-envelope decimation for broad-phase culling (reporting the certified Hausdorff
    bound on ``Collisions.decimation_error_mm``; final confirmation always uses full-resolution
    meshes), two-stage ``40 mm -> 5 mm`` swept path checking, optional ``fixtures_after_insert``,
    and bounded multiprocessing capped to ``<= 6`` workers.
    """
    tol = float(d.tolerances.get("interference_mm", INTERFERENCE_MM))
    step = float(d.tolerances.get("path_step_mm", PATH_STEP_MM))
    clear = float(d.tolerances.get("path_clearance_mm", 0.0))
    out = Collisions(key=collisions_key(d, contacts_key), tol_mm=tol, step_mm=step, decimation_error_mm=0.0)
    bodies, out.unchecked = _bodies(d, meshes)
    if not bodies:
        return out

    max_err = resolve_decimate_error_mm(decimate_error_mm, d.tolerances)
    dec_errors: dict[str, float] = {}
    worst_err = 0.0
    for i, k in enumerate(sorted(bodies)):
        b = bodies[k]
        b.sample(None, seed=i + 1)
        err = b.build_envelope(max_faces=DECIMATE_TARGET_FACES, max_error_mm=max_err)
        # Materialize envelope BVHs outside the hot path before any threaded or swept query
        _ = b.env_bvh
        for p in b.pieces:
            _ = p.env_bvh
        if err > 0.0:
            dec_errors[k] = round(err, 4)
            if err > worst_err:
                worst_err = err
    out.decimation_error_mm = round(worst_err, 4)
    out.decimation_errors = dec_errors

    path_tasks, inter_tasks, used_paths = _plan_tasks(d, bodies, tol, step, clear)
    out.paths = used_paths

    n_workers = resolve_workers(workers, d.tolerances)
    total_faces = sum(len(b.f) for b in bodies.values())
    max_stations = max((len(t.offs) for t in path_tasks), default=0)
    want_parallel = (
        n_workers > 1
        and (total_faces >= MP_MIN_FACES or len(path_tasks) + len(inter_tasks) >= MP_MIN_TASKS)
        and (len(path_tasks) + len(inter_tasks) >= 2 or max_stations >= 16)
    )
    use_mp = want_parallel and not _is_daemon_process()
    use_threads = want_parallel and _is_daemon_process()

    ordered_clashes: list[tuple[int, Clash]] = []

    if not use_mp and not use_threads:
        obs_cache = _OpObstacleCache(bodies)
        for pt in path_tasks:
            oidx, _, clash = _eval_path_task(pt, bodies, obs_cache)
            if clash is not None:
                ordered_clashes.append((oidx, clash))
        if inter_tasks:
            ordered_clashes.extend(_eval_inter_batch(inter_tasks, bodies))
    elif use_threads:
        # Inside a daemon worker (e.g. API background worker), child processes are forbidden:
        # pre-warm read-only BVHs/planes once and fan out across threads (NumPy/SciPy release GIL).
        for b in bodies.values():
            if len(b.f) > 0:
                _ = b.tri_bvh
            _ = b.env_bvh
            b.convex_planes()
            for p in b.pieces:
                if len(p.f) > 0:
                    _ = p.tri_bvh
                _ = p.env_bvh
                p.convex_planes()
        n_pool = min(n_workers, max(len(path_tasks) + (1 if inter_tasks else 0), min(n_workers, max_stations // 4)))
        cap = 4 if os.environ.get("MFGR_IN_WORKER") == "1" else DEFAULT_MAX_WORKERS
        n_pool = max(1, min(n_pool, cap))
        obs_cache = _OpObstacleCache(bodies)
        for pt in path_tasks:
            obs_cache.get(pt.obstacles)

        def _t_run_path(pt: _PathTask) -> tuple[int, int, Clash | None]:
            return _eval_path_task(pt, bodies, obs_cache)

        def _t_run_inter(batch: list[_InterTask]) -> list[tuple[int, Clash]]:
            return _eval_inter_batch(batch, bodies)

        with ThreadPoolExecutor(max_workers=n_pool) as pool:
            sorted_paths = sorted(path_tasks, key=lambda t: len(t.offs) * len(t.keys), reverse=True)
            path_futs = [pool.submit(_t_run_path, pt) for pt in sorted_paths]
            inter_futs = []
            if inter_tasks:
                sorted_inter = sorted(
                    inter_tasks,
                    key=lambda t: len(bodies[t.a].f) + len(bodies[t.b].f),
                    reverse=True,
                )
                n_buckets = min(len(sorted_inter), n_pool * 4)
                buckets: list[list[_InterTask]] = [[] for _ in range(n_buckets)]
                for idx_i, it in enumerate(sorted_inter):
                    buckets[idx_i % n_buckets].append(it)
                for bucket in buckets:
                    inter_futs.append(pool.submit(_t_run_inter, bucket))
            for fut in path_futs:
                oidx, _, clash = fut.result()
                if clash is not None:
                    ordered_clashes.append((oidx, clash))
            for fut in inter_futs:
                ordered_clashes.extend(fut.result())
    else:
        n_pool = min(n_workers, max(len(path_tasks) + (1 if inter_tasks else 0), min(n_workers, max_stations // 4)))
        cap = 4 if os.environ.get("MFGR_IN_WORKER") == "1" else DEFAULT_MAX_WORKERS
        n_pool = max(1, min(n_pool, cap))
        timeout_env = os.environ.get("MFGR_COLLIDE_WORKER_TIMEOUT_S", "").strip()
        try:
            worker_timeout = float(timeout_env) if timeout_env else 120.0
        except ValueError:
            worker_timeout = 120.0
        ctx = multiprocessing.get_context("spawn")
        try:
            with ProcessPoolExecutor(
                max_workers=n_pool,
                mp_context=ctx,
                initializer=_worker_init,
                initargs=(bodies,),
            ) as pool:
                # When few ops have long paths, parallelize across stations in ordered waves (early exit!)
                if len(path_tasks) < n_pool * 2 and any(len(t.offs) >= 16 for t in path_tasks):
                    for pt in path_tasks:
                        if len(pt.offs) < 16:
                            oidx, _, clash = pool.submit(_worker_run_path, pt).result(timeout=worker_timeout)
                            if clash is not None:
                                ordered_clashes.append((oidx, clash))
                        else:
                            best_hit: tuple[int, Clash] | None = None
                            for wave in _split_station_waves(pt, n_pool):
                                futs = [pool.submit(_worker_run_path, sl) for sl in wave]
                                for fut in futs:
                                    _, st_idx, clash = fut.result(timeout=worker_timeout)
                                    if clash is not None and (best_hit is None or st_idx < best_hit[0]):
                                        best_hit = (st_idx, clash)
                                if best_hit is not None:
                                    break
                            if best_hit is not None:
                                ordered_clashes.append((pt.order_idx, best_hit[1]))
                else:
                    # Many ops: submit heaviest path tasks and round-robin balanced interference batches
                    sorted_paths = sorted(path_tasks, key=lambda t: len(t.offs) * len(t.keys), reverse=True)
                    path_futs = [pool.submit(_worker_run_path, pt) for pt in sorted_paths]
                    inter_futs = []
                    if inter_tasks:
                        sorted_inter = sorted(
                            inter_tasks,
                            key=lambda t: len(bodies[t.a].f) + len(bodies[t.b].f),
                            reverse=True,
                        )
                        n_buckets = min(len(sorted_inter), n_pool * 4)
                        buckets: list[list[_InterTask]] = [[] for _ in range(n_buckets)]
                        for idx_i, it in enumerate(sorted_inter):
                            buckets[idx_i % n_buckets].append(it)
                        for bucket in buckets:
                            inter_futs.append(pool.submit(_worker_run_inter_batch, bucket))
                    for fut in path_futs:
                        oidx, _, clash = fut.result(timeout=worker_timeout)
                        if clash is not None:
                            ordered_clashes.append((oidx, clash))
                    for fut in inter_futs:
                        ordered_clashes.extend(fut.result(timeout=worker_timeout))

                # Run any remaining interference tasks if the station-wave branch ran above
                if inter_tasks and len(path_tasks) < n_pool * 2 and any(len(t.offs) >= 16 for t in path_tasks):
                    batch_sz = max(1, (len(inter_tasks) + n_pool - 1) // n_pool)
                    inter_futs = [pool.submit(_worker_run_inter_batch, inter_tasks[s:s + batch_sz])
                                  for s in range(0, len(inter_tasks), batch_sz)]
                    for fut in inter_futs:
                        ordered_clashes.extend(fut.result(timeout=worker_timeout))
        except (BrokenProcessPool, FuturesTimeoutError) as exc:
            log.warning("collision process pool failed (%s); falling back to single-process execution", exc)
            ordered_clashes.clear()
            obs_cache = _OpObstacleCache(bodies)
            for pt in path_tasks:
                oidx, _, clash = _eval_path_task(pt, bodies, obs_cache)
                if clash is not None:
                    ordered_clashes.append((oidx, clash))
            if inter_tasks:
                ordered_clashes.extend(_eval_inter_batch(inter_tasks, bodies))

    ordered_clashes.sort(key=lambda item: item[0])
    out.clashes = [cl for _, cl in ordered_clashes]
    return out


def analyse_exact(d: AssemblyDraft, meshes: dict, contacts_key: str = "") -> Collisions:
    """Reference exact single-threaded interference (ASM-09) and insertion-path (ASM-10) analysis
    without decimation envelopes or BVH ray-casting. Kept for verdict-agreement validation."""
    tol = float(d.tolerances.get("interference_mm", INTERFERENCE_MM))
    step = float(d.tolerances.get("path_step_mm", PATH_STEP_MM))
    clear = float(d.tolerances.get("path_clearance_mm", 0.0))
    out = Collisions(key=collisions_key(d, contacts_key), tol_mm=tol, step_mm=step, decimation_error_mm=0.0)
    bodies, out.unchecked = _bodies(d, meshes)
    if not bodies:
        return out
    for i, k in enumerate(sorted(bodies)):
        bodies[k].sample(None, seed=i + 1)

    path_tasks, inter_tasks, used_paths = _plan_tasks(d, bodies, tol, step, clear)
    out.paths = used_paths
    ordered_clashes: list[tuple[int, Clash]] = []

    for pt in path_tasks:
        hit = None
        for si in range(len(pt.offs)):
            off = pt.offs[si]
            for k in pt.keys:
                for o in pt.obstacles:
                    if (k, o) in pt.allowed_pairs:
                        continue
                    dep, at = overlap(bodies[k], bodies[o], pt.path_tol, shift=off,
                                      early_exit=False, exact_winding=True)
                    if dep > 0.0:
                        hit = (pt.fracs[si], k, o, dep, at)
                        break
                if hit:
                    break
            if hit:
                break
        if hit:
            frac, _k, o, dep, at = hit
            ordered_clashes.append((
                pt.order_idx,
                Clash(kind="path", op=pt.op_seq, a=pt.lead, b=o, depth_mm=round(dep, 2),
                      at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                      fraction=round(frac, 3), default_path=pt.default_path),
            ))

    for it in inter_tasks:
        dep, at = overlap(bodies[it.a], bodies[it.b], it.tol, early_exit=False, exact_winding=True)
        if dep > 0.0:
            ordered_clashes.append((
                it.order_idx,
                Clash(kind="interference", op=it.op_seq, a=it.a, b=it.b, depth_mm=round(dep, 2),
                      at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                      allowed=it.allowed),
            ))

    ordered_clashes.sort(key=lambda item: item[0])
    out.clashes = [cl for _, cl in ordered_clashes]
    return out


# ---------------------------------------------------------------- the checks


def _label(d: AssemblyDraft, key: str) -> str:
    from .support import _label as lab

    if key.startswith("fx:"):
        return lab(d.mbom, key)
    return lab(d.mbom, key.split("/")[-1])


def path_question(d: AssemblyDraft, c: Clash) -> str:
    """'Stringer S3 can't be lowered in: it hits rib R4 at 60 % of the move; ...'"""
    op = d.op(c.op)
    path = (op.paths.get(c.a) if op else None)
    verb = "lowered in"
    if path and len(path) >= 2:
        v = np.asarray(path[-1]) - np.asarray(path[0])
        n = float(np.linalg.norm(v))
        if n > 0:
            v = v / n
            verb = ("lowered in" if v[2] < -0.7 else "lifted in" if v[2] > 0.7 else "slid in")
    what, hit = _label(d, c.a), _label(d, c.b)
    later = [o.seq for o in d.ordered_ops() if o.seq <= c.op and any(
        x.line in c.b.split("/") for x in o.consumes)]
    fix = (f"insert it before {hit} (op {later[0]})" if later and not c.b.startswith("fx:")
           else f"move {hit} out of the way first")
    pct = round((c.fraction or 0) * 100)
    head = (f"{what} can't be {verb} at op {c.op}: it hits {hit} at {pct} % of the move "
            f"({c.depth_mm:g} mm overlap)")
    if c.default_path:
        return head + f"; the sequence gives no approach, so it was lowered straight down: give its approach " \
                      f"(another direction or waypoints) or {fix}"
    return head + f"; {fix}, or bring it in another way (another direction or waypoints)"


def interference_text(d: AssemblyDraft, c: Clash) -> str:
    return (f"{_label(d, c.a)} and {_label(d, c.b)} overlap by {c.depth_mm:g} mm after op {c.op}"
            + (f" (allowed: {c.allowed})" if c.allowed else ""))


# ---------------------------------------------------------------- the step player


SIDES = {"front": [0, -1, 0.45], "back": [0, 1, 0.45], "left": [-1, 0, 0.45], "right": [1, 0, 0.45],
         "top": [0.05, -0.1, 1]}


def scene_steps(d: AssemblyDraft, bounds: scene_mod.Bounds | None = None) -> dict[str, dict]:
    """Per op, for the step player: the path each new part moves in on (world frame: the op's
    orientation, +Z up), how it is located, the method statement, the camera side and the clashes
    (red: the player shows a part stopping where it hits, never passing through).

    Always populates canonical insertion paths (using ``resolve_op_paths`` when ``d.collisions``
    has not been computed yet) so the player never diverges from the ASM-10 checked path."""
    from .support import contacts_key as compute_contacts_key

    out: dict[str, dict] = {}
    collisions_stale = False
    if d.collisions is not None:
        ck_now = compute_contacts_key(d)
        valid_keys = {collisions_key(d, ck_now)}
        if d.contacts is None:
            valid_keys.add(collisions_key(d, ""))
        elif d.contacts.key == ck_now:
            valid_keys.add(collisions_key(d, d.contacts.key))
        collisions_stale = d.collisions.key not in valid_keys
    active_col = None if collisions_stale else d.collisions
    used = active_col.paths if active_col else {}
    fallback = resolve_op_paths(d, bounds=bounds) if bounds is not None else {}
    for op in d.ordered_ops():
        s = str(op.seq)
        paths = dict(fallback.get(s) or {})
        paths.update(used.get(s) or {})
        paths.update(op.paths)
        sug_paths = sorted({x.line for x in d.suggestions if x.status == "suggested" and x.kind == "path"
                            and x.op == op.seq and x.line})
        sug_locs = sorted({x.line for x in d.suggestions if x.status == "suggested" and x.kind == "locate"
                           and x.op == op.seq and x.line})
        cam = None
        if op.camera:
            side = op.camera.get("side")
            cam = SIDES.get(str(side).lower()) if side else op.camera.get("from")
        clashes = []
        for c in (active_col.clashes if active_col else []):
            if c.op != op.seq:
                continue
            text = path_question(d, c) if c.kind == "path" else interference_text(d, c)
            clashes.append({"kind": c.kind, "a": c.a, "b": c.b, "depth_mm": c.depth_mm, "fraction": c.fraction,
                            "at": c.at, "allowed": c.allowed, "text": text})
        step_entry = {"paths": paths, "given": sorted(op.paths), "suggested_paths": sug_paths,
                      "suggested_locates": sug_locs,
                      "locate": {k: {"method": v.method, "text": v.sentence(), "by": v.by, "at_mm": v.at_mm}
                                 for k, v in op.locate.items()},
                      "method": [list(r) for r in (op.method.rows() if op.method else [])],
                      "camera": cam, "clashes": clashes}
        if collisions_stale:
            step_entry["collisions_stale"] = True
        out[s] = step_entry
    return out


def check_player_frames(
    d: AssemblyDraft,
    meshes: dict,
    *,
    n_frames: int = PLAYER_EASE_FRAMES,
    tol_mm: float | None = None,
    include_allowed: bool = False,
    unchecked_out: list[str] | None = None,
    strict_meshes: bool = False,
) -> list[dict]:
    """Sample every animated frame of ``StepPlayer.tsx`` across all ops (exact quadratic ease-out
    ``e = 1 - (1 - k)^2``, shared ``resolve_op_paths`` waypoints, ``fixtures_during_insert`` vs
    ``fixtures_after_insert`` visibility timing, sequential ``move_with`` groups) and verify exact
    ``TriBVH`` mesh clearance against every visible part, fixture, and build surface.

    Returns a list of overlap hit dicts exceeding ``tol_mm`` (default ``interference_mm = 0.2 mm``).
    Empty list means the web player renders zero interpenetrations across the full sequence.
    """
    tol = float(d.tolerances.get("interference_mm", INTERFERENCE_MM)) if tol_mm is None else float(tol_mm)
    clear = 0.0 if tol_mm is not None else float(d.tolerances.get("path_clearance_mm", 0.0))
    path_tol = max(0.0, tol - clear)
    bodies, _unchecked = _bodies(d, meshes)
    if _unchecked:
        if unchecked_out is not None:
            unchecked_out.extend(_unchecked)
        log.warning("check_player_frames skipped %d item(s) without valid meshes: %s",
                    len(_unchecked), ", ".join(_unchecked))
        if strict_meshes:
            raise ValueError(f"missing meshes for check_player_frames: {', '.join(_unchecked)}")
    if not bodies:
        return []
    for i, k in enumerate(sorted(bodies)):
        bodies[k].sample(None, seed=i + 1)
        bodies[k].build_envelope()
        _ = bodies[k].env_bvh

    under: dict[str, list[str]] = {}
    for k in bodies:
        if not k.startswith("fx:"):
            for lid in k.split("/"):
                under.setdefault(lid, []).append(k)

    canonical_paths = resolve_op_paths(d, bodies=bodies)
    owners = op_owners(d)
    installed: dict[str, list[str]] = {}
    active: dict[str, list[str]] = {}
    orient: dict[str, str] = {}
    hits: list[dict] = []

    for op in d.ordered_ops():
        ctx = owners[op.seq]
        try:
            name = normal_orientation(op.orientation) or orient.get(ctx, "upright")
        except ValueError:
            name = orient.get(ctx, "upright")
        orient[ctx] = name
        R = orientation_matrix(name)

        if op.fixtures:
            active[ctx] = [_fixture_pn(f) for f in op.fixtures if f is not None and str(f).strip()]
        act_before = [_fixture_pn(f) for f in active.get(ctx, []) if f is not None and str(f).strip()]
        raw_after = getattr(op, "fixtures_after_insert", None) or ()
        after_pns = [_fixture_pn(f) for f in raw_after if f is not None and str(f).strip()]
        after_set = set(after_pns)
        fx_during = [fixture_key(f) for f in act_before if f not in after_set and fixture_key(f) in bodies]

        have = installed.setdefault(ctx, [])
        placed_now: list[str] = []
        groups: dict[str, list[str]] = {}
        for c in op.consumes:
            groups.setdefault(op.move_with.get(c.line, c.line), []).append(c.line)

        op_paths = canonical_paths.get(str(op.seq), {})
        for move_idx, (lead, lines) in enumerate(groups.items()):
            keys = [k for ln in lines for k in under.get(ln, []) if k not in have and k not in placed_now]
            if not keys:
                continue
            path = op_paths.get(lead)
            if not path:
                blo = np.min([bodies[k].lo for k in keys], axis=0)
                bhi = np.max([bodies[k].hi for k in keys], axis=0)
                path = default_path(blo, bhi, R)
            obstacles = fx_during + have + placed_now
            frames = player_frame_stations(path, R, n_frames=n_frames, include_end=True)
            if not frames or not obstacles:
                placed_now += keys
                continue
            off_arr = np.asarray([of for _, of in frames], dtype=np.float64)
            min_off = off_arr.min(axis=0)
            max_off = off_arr.max(axis=0)
            for k_body in keys:
                bk = bodies[k_body]
                sw_lo = bk.lo + min_off
                sw_hi = bk.hi + max_off
                cand_obs = [
                    (obs_key, _allowed(d, k_body, obs_key))
                    for obs_key in obstacles
                    if not (np.any(sw_lo > bodies[obs_key].hi - path_tol) or np.any(bodies[obs_key].lo > sw_hi - path_tol))
                    and _pair_swept_may_overlap(bk, bodies[obs_key], min_off, max_off, path_tol)
                ]
                cand_obs = [(ok, al) for ok, al in cand_obs if include_allowed or not al]
                if not cand_obs:
                    continue
                for frame_idx, (e_frac, off) in enumerate(frames):
                    k_frac = frame_idx / max(1, len(frames) - 1)
                    k_lo = bk.lo + off
                    k_hi = bk.hi + off
                    for obs_key, allowed in cand_obs:
                        bo = bodies[obs_key]
                        if np.any(k_lo > bo.hi - path_tol) or np.any(bo.lo > k_hi - path_tol):
                            continue
                        dep, at = overlap(bk, bo, path_tol, shift=off, early_exit=False, exact_winding=True)
                        if dep > 0.0:
                            hits.append({
                                "op": op.seq,
                                "op_title": op.title,
                                "move_idx": move_idx,
                                "lead": lead,
                                "a": k_body,
                                "b": obs_key,
                                "frame_idx": frame_idx,
                                "k": round(k_frac, 4),
                                "e": round(e_frac, 4),
                                "depth_mm": round(float(dep), 3),
                                "tol_mm": round(float(path_tol), 4),
                                "at": [round(float(x), 1) for x in at] if at is not None else None,
                                "is_fixture": obs_key.startswith("fx:"),
                                "allowed": allowed,
                            })
            placed_now += keys

        # Activate post-insertion fixtures and verify seated clearance against all newly revealed fixtures
        if after_pns:
            cur_fx = list(active.get(ctx, []))
            for f in after_pns:
                if f not in cur_fx:
                    cur_fx.append(f)
            active[ctx] = cur_fx
            after_keys = [fixture_key(f) for f in dict.fromkeys(after_pns) if fixture_key(f) in bodies]
            seated_parts = have + placed_now
            for fx_k in after_keys:
                bf = bodies[fx_k]
                for pk in seated_parts:
                    allowed = _allowed(d, pk, fx_k)
                    if allowed and not include_allowed:
                        continue
                    bp = bodies[pk]
                    if np.any(bp.lo > bf.hi - tol) or np.any(bf.lo > bp.hi - tol):
                        continue
                    dep, at = overlap(bp, bf, tol, early_exit=False, exact_winding=True)
                    if dep > 0.0:
                        hits.append({
                            "op": op.seq,
                            "op_title": op.title,
                            "move_idx": len(groups),
                            "lead": fx_k,
                            "a": pk,
                            "b": fx_k,
                            "frame_idx": n_frames - 1,
                            "k": 1.0,
                            "e": 1.0,
                            "depth_mm": round(float(dep), 3),
                            "tol_mm": round(float(tol), 4),
                            "at": [round(float(x), 1) for x in at] if at is not None else None,
                            "is_fixture": True,
                            "allowed": allowed,
                        })

        have += placed_now
        for c in op.consumes:
            for sub_ctx, sub_keys in list(installed.items()):
                if sub_ctx != ctx and any(c.line in k.split("/") for k in sub_keys):
                    have += [k for k in sub_keys if k not in have]

    return hits
