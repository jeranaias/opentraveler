"""Tests for exact BVH nearest-triangle surface distance (TriBVH.nearest_distance),
eliminating the k=8 vertex-proxy overestimate on curved >600-face shells, verifying
<= 1e-6 mm accuracy against brute-force point-to-all-triangles, strict conservative
decimation error budgets, and fast deterministic query performance.
"""

from __future__ import annotations

import math
import time

import numpy as np
import pytest

from mfgr.assembly import bvh, collide
from mfgr.assembly import mesh as M
from mfgr.assembly.support import point_triangle_distance


def _cylindrical_shell(
    radius: float = 150.0,
    length: float = 400.0,
    thickness: float = 1.0,
    n_ang: int = 36,
    n_ax: int = 10,
) -> M.Mesh:
    """Closed, watertight cylindrical shell along X (outer radius R, inner radius R - t).
    Produces 4 * n_ang * n_ax + 4 * n_ang triangles (e.g. 36 x 10 -> 1,584 triangles)."""
    ang = np.linspace(0.0, 2.0 * math.pi, n_ang, endpoint=False)
    xs = np.linspace(-length / 2.0, length / 2.0, n_ax + 1)
    c, s = np.cos(ang), np.sin(ang)

    def make_rings(r: float) -> np.ndarray:
        rings = np.empty((n_ax + 1, n_ang, 3), dtype=np.float64)
        rings[:, :, 0] = xs[:, None]
        rings[:, :, 1] = r * c[None, :]
        rings[:, :, 2] = r * s[None, :]
        return rings.reshape(-1, 3)

    v_out = make_rings(radius)
    v_in = make_rings(radius - thickness)
    ng = len(v_out)
    v = np.vstack([v_out, v_in])

    o_idx = np.arange(ng, dtype=np.int64).reshape(n_ax + 1, n_ang)
    i_idx = o_idx + ng
    o_nxt = np.roll(o_idx, -1, axis=1)
    i_nxt = np.roll(i_idx, -1, axis=1)

    faces = [
        # Outer wall (+radial normal)
        np.column_stack([o_idx[:-1].ravel(), o_nxt[:-1].ravel(), o_nxt[1:].ravel()]),
        np.column_stack([o_idx[:-1].ravel(), o_nxt[1:].ravel(), o_idx[1:].ravel()]),
        # Inner wall (-radial normal)
        np.column_stack([i_idx[:-1].ravel(), i_nxt[1:].ravel(), i_nxt[:-1].ravel()]),
        np.column_stack([i_idx[:-1].ravel(), i_idx[1:].ravel(), i_nxt[1:].ravel()]),
        # -X annular end cap
        np.column_stack([o_idx[0], i_nxt[0], o_nxt[0]]),
        np.column_stack([o_idx[0], i_idx[0], i_nxt[0]]),
        # +X annular end cap
        np.column_stack([o_idx[-1], o_nxt[-1], i_nxt[-1]]),
        np.column_stack([o_idx[-1], i_nxt[-1], i_idx[-1]]),
    ]
    return M.Mesh(v, np.vstack(faces))


def _bruteforce_surface_distance(pts: np.ndarray, m: M.Mesh) -> np.ndarray:
    a0 = m.v[m.f[:, 0]]
    b0 = m.v[m.f[:, 1]]
    c0 = m.v[m.f[:, 2]]
    out = np.empty(len(pts), dtype=np.float64)
    for i, p in enumerate(pts):
        pp = np.repeat(p[None, :], len(m.f), axis=0)
        out[i] = float(point_triangle_distance(pp, a0, b0, c0).min())
    return out


def test_curved_shell_mating_bulkhead_exact_clearance_no_k8_artefact():
    """Smooth curved cylindrical shell (>1,200 tris, R=150 mm, L=400 mm, t=1.0 mm) with a
    mating bulkhead seated at exact 0.010 mm clearance from the inner wall:
    TriBVH.nearest_distance() and collide.surface_distance() return 0.010 +- 0.005 mm
    (eliminating the old k=8 0.68-0.71 mm overestimate)."""
    r_out = 150.0
    t_wall = 1.0
    r_in = r_out - t_wall  # 149.0 mm
    n_ang = 40
    shell = _cylindrical_shell(radius=r_out, length=400.0, thickness=t_wall, n_ang=n_ang, n_ax=10)
    assert len(shell.f) > 1200
    assert bvh.is_closed_mesh(shell.f)

    # Inscribed apothem of the 40-gon inner faceted cylinder at midpoint between vertices:
    # r_apothem = r_in * cos(pi / n_ang). Seat a circular bulkhead at exact 0.010 mm clearance
    # from the faceted inner wall faces at mid-chord and mid-axial stations (maximally far from
    # mesh vertices so the old k=8 vertex-proxy would badly overestimate!).
    apothem = r_in * math.cos(math.pi / n_ang)
    clearance_mm = 0.010
    r_bulkhead = apothem - clearance_mm
    bulkhead = M.cylinder(r=r_bulkhead, h=6.0, axis="x", center=(0.0, 0.0, 0.0), n=40)

    # Mid-facet probe points on the bulkhead rim aligned with mid-edges of the shell facets
    # at x = 20.0 mm (halfway between axial rings x = 0 and x = 40 mm!)
    ang_mid = (np.arange(n_ang) + 0.5) * (2.0 * math.pi / n_ang)
    probes = np.column_stack([
        np.full(n_ang, 20.0),
        r_bulkhead * np.cos(ang_mid),
        r_bulkhead * np.sin(ang_mid),
    ])

    tb = bvh.TriBVH.build(shell.v, shell.f)
    d_bvh = tb.nearest_distance(probes)
    assert float(d_bvh.min()) == pytest.approx(clearance_mm, abs=0.005)
    assert float(d_bvh.max()) == pytest.approx(clearance_mm, abs=0.005)

    # collide.surface_distance() uses TriBVH.nearest_distance() and matches identically
    body_shell = collide.Body("SHELL", shell.v, shell.f)
    body_shell.sample(None, seed=1)
    d_col = collide.surface_distance(probes, body_shell)
    assert np.allclose(d_col, d_bvh, atol=1e-12)

    # Full overlap check between shell and seated bulkhead reports zero phantom clash
    body_bh = collide.Body("BULKHEAD", bulkhead.v, bulkhead.f)
    body_bh.sample(None, seed=2)
    dep, pt = collide.overlap(body_shell, body_bh, tol=0.2)
    assert dep == 0.0 and pt is None


def test_bvh_nearest_distance_matches_bruteforce_500_random_points():
    """Compare TriBVH.nearest_distance() against brute-force point-to-all-triangles on 500
    diverse query points (random volume, near-surface, exact vertices, edge midpoints, and
    face centroids): max absolute error <= 1e-6 mm."""
    shell = _cylindrical_shell(radius=150.0, length=400.0, thickness=1.0, n_ang=36, n_ax=10)
    assert len(shell.f) > 1200
    tb = bvh.TriBVH.build(shell.v, shell.f)

    rng = np.random.default_rng(2026)
    p_vol = rng.uniform([-250.0, -200.0, -200.0], [250.0, 200.0, 200.0], size=(350, 3))
    v_idx = rng.choice(len(shell.v), size=50, replace=False)
    p_near = shell.v[v_idx] + rng.uniform(-0.5, 0.5, size=(50, 3))
    p_verts = shell.v[:40]
    f_sel = shell.f[:30]
    p_edges = 0.5 * (shell.v[f_sel[:, 0]] + shell.v[f_sel[:, 1]])
    p_faces = (shell.v[f_sel[:, 0]] + shell.v[f_sel[:, 1]] + shell.v[f_sel[:, 2]]) / 3.0
    pts = np.vstack([p_vol, p_near, p_verts, p_edges, p_faces])
    assert len(pts) == 500

    got = tb.nearest_distance(pts)
    ref = _bruteforce_surface_distance(pts, shell)

    max_err = float(np.max(np.abs(got - ref)))
    assert max_err <= 1e-6, f"max absolute error {max_err:.3e} mm > 1e-6 mm"
    # On-surface vertices, edges, and face centroids have zero distance
    assert float(np.max(got[400:])) <= 1e-12


def test_bvh_nearest_distance_edge_cases_and_degenerate_triangles():
    """Verify empty inputs, 1D single-point query, upper_bound cap, and NaN-free handling
    of degenerate zero-area triangles."""
    v = np.array([
        [0.0, 0.0, 0.0],
        [10.0, 0.0, 0.0],
        [5.0, 0.0, 0.0],   # collinear with (0, 1) -> zero-area triangle
        [0.0, 10.0, 0.0],
    ], dtype=np.float64)
    f = np.array([[0, 1, 2], [0, 1, 3]], dtype=np.int64)

    # Keep degenerate triangle explicitly to exercise NaN guard
    tb = bvh.TriBVH.build(v, f, drop_degenerate=False)
    q = np.array([[5.0, 0.0, 3.0], [5.0, 2.0, 4.0], [-3.0, -4.0, 0.0]], dtype=np.float64)
    d = tb.nearest_distance(q)
    assert np.all(np.isfinite(d))
    assert d[0] == pytest.approx(3.0, abs=1e-12)
    assert d[1] == pytest.approx(4.0, abs=1e-12)
    assert d[2] == pytest.approx(5.0, abs=1e-12)

    # Single 1D point query and empty query
    assert tb.nearest_distance(np.array([5.0, 0.0, 3.0]))[0] == pytest.approx(3.0, abs=1e-12)
    assert len(tb.nearest_distance(np.zeros((0, 3)))) == 0

    # Upper bound caps far points while preserving exact distances below the bound
    d_cap = tb.nearest_distance(q, upper_bound=3.5)
    assert d_cap[0] == pytest.approx(3.0, abs=1e-12)
    assert d_cap[1] == pytest.approx(3.5, abs=1e-12)
    assert d_cap[2] == pytest.approx(3.5, abs=1e-12)


def test_conservative_decimate_strict_0p02_mm_budget():
    """When max_error_mm=0.02 is enforced, conservative_decimate guarantees Hausdorff error
    <= 0.02 mm (returning exact mesh with 0.0 error whenever clustering cannot meet the budget)."""
    shell = _cylindrical_shell(radius=150.0, length=400.0, thickness=1.0, n_ang=48, n_ax=12)
    assert len(shell.f) > 2000
    env = M.conservative_decimate(shell, max_faces=600, max_error_mm=M.EXACT_DECIMATE_ERROR_MM)
    assert env.error_mm <= M.EXACT_DECIMATE_ERROR_MM + 1e-12


def test_bvh_nearest_distance_benchmark_2000_tris_5000_points():
    """Benchmark on a synthetic >2,000-triangle mesh x 5,000 query points: fast and
    bit-for-bit deterministic across repeated calls."""
    shell = _cylindrical_shell(radius=150.0, length=400.0, thickness=1.0, n_ang=40, n_ax=12)
    assert len(shell.f) >= 2000
    tb = bvh.TriBVH.build(shell.v, shell.f)

    rng = np.random.default_rng(77)
    pts = rng.uniform([-220.0, -180.0, -180.0], [220.0, 180.0, 180.0], size=(5000, 3))

    t0 = time.perf_counter()
    d1 = tb.nearest_distance(pts)
    dt = time.perf_counter() - t0
    d2 = tb.nearest_distance(pts)

    assert np.array_equal(d1, d2)
    assert np.all(np.isfinite(d1)) and float(d1.min()) >= 0.0
    assert dt < 2.0, f"5,000 queries on {len(shell.f)}-tri mesh took {dt:.2f}s (expected < 2.0s)"
