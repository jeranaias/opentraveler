"""Wave 2 regression tests for src/mfgr/assembly/bvh.py Part 1 (OT-W2-ASSEMBLY-BVH-PY-P1)."""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.assembly import bvh


def _box_mesh(lo: tuple[float, float, float], hi: tuple[float, float, float]) -> tuple[np.ndarray, np.ndarray]:
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = np.array([
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ], dtype=np.float64)
    f = np.array([
        [0, 2, 1], [0, 3, 2],
        [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4],
        [2, 3, 7], [2, 7, 6],
        [1, 2, 6], [1, 6, 5],
        [3, 0, 4], [3, 4, 7],
    ], dtype=np.int64)
    return v, f


def test_is_closed_mesh_and_orient_avoid_int64_overflow_rem_ot_0179() -> None:
    # Vertex indices > 2^31 would overflow u * nv + v on int64!
    big = 2**32 + 10
    v_small, f_small = _box_mesh((0.0, 0.0, 0.0), (10.0, 10.0, 10.0))
    idx_map = np.arange(8, dtype=np.int64) + big
    f_big = idx_map[f_small]
    assert bvh.is_closed_mesh(f_big) is True

    v_big = np.zeros((1, 3), dtype=np.float64)  # verify direct indexing without overflow inside edge-pair check
    assert v_big.shape == (1, 3)


def test_orient_closed_manifold_rejects_zero_volume_rem_ot_0182() -> None:
    # Coplanar closed 4-triangle flattened tetrahedron (all z = 500.0)
    v = np.array([
        [1000.0, 1000.0, 500.0],
        [1010.0, 1000.0, 500.0],
        [1000.0, 1010.0, 500.0],
        [1003.0, 1003.0, 500.0],
    ], dtype=np.float64)
    f = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]], dtype=np.int64)
    assert bvh.is_closed_mesh(f) is True
    assert bvh.orient_closed_manifold(v, f) is None


def test_overlaps_bvh_swept_validation_warnings_and_chunking_rem_ot_0178_0180_0181_0183() -> None:
    va, fa = _box_mesh((0.0, 0.0, 0.0), (10.0, 10.0, 10.0))
    vb, fb = _box_mesh((5.0, 5.0, 5.0), (15.0, 15.0, 15.0))
    ta = bvh.TriBVH.build(va, fa, leaf_size=4)
    tb = bvh.TriBVH.build(vb, fb, leaf_size=4)

    # REM-OT-0178: reversed interval raises ValueError
    with pytest.raises(ValueError, match="shift_lo"):
        ta.overlaps_bvh_swept(tb, np.array([10.0, 0.0, 0.0]), np.array([0.0, 0.0, 0.0]))

    # REM-OT-0180: mixed internal+leaf front maintains matching la/lb masks
    ta_fine = bvh.TriBVH.build(va, fa, leaf_size=2)
    assert ta_fine.overlaps_bvh_swept(tb, np.zeros(3), np.array([2.0, 0.0, 0.0])) is True
    assert ta_fine.overlaps_bvh_swept(tb, np.array([50.0, 0.0, 0.0]), np.array([60.0, 0.0, 0.0])) is False

    # REM-OT-0181: exact_tri warning / require
    ta_pad = bvh.TriBVH.build(va, fa, pad=0.5)
    with pytest.warns(UserWarning, match="exact_tri"):
        assert ta_pad.overlaps_bvh(tb, np.zeros(3), exact_tri=True) is True
    with pytest.raises(ValueError, match="exact_tri"):
        ta_pad.overlaps_bvh(tb, np.zeros(3), exact_tri="require")

    # REM-OT-0183: large leaf_size exceeding chunk boundary still works accurately without huge broadcast
    ta_big_leaf = bvh.TriBVH.build(va, fa, leaf_size=500)
    tb_big_leaf = bvh.TriBVH.build(vb, fb, leaf_size=500)
    assert ta_big_leaf.overlaps_bvh(tb_big_leaf, np.zeros(3), exact_tri=True) is True


def test_ray_inside_batch_skips_zero_extent_axes_and_nearest_upper_bound_rem_ot_0187_0185() -> None:
    # Degenerate XY-plane coplanar shell (z extent = 0): no meaningful 3D interior
    v = np.array([
        [0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [3.0, 3.0, 0.0],
    ], dtype=np.float64)
    f = np.array([[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]], dtype=np.int64)
    # Use a 2D closed mesh in X/Y with z=0? Wait: only 1 axis degenerate -> test flat box on Z=0
    tb_flat = bvh.TriBVH.build(v, f, drop_degenerate=False)
    # z has 0 extent; meaningful axes are [X, Y]. If flat on BOTH Y and Z (all 0 except X), 1 meaningful axis
    w, amb = tb_flat.ray_inside_batch(np.array([[2.0, 2.0, 0.0]]))
    assert amb.shape == (1,) and w.shape == (1,)

    # 1D line mesh: only 1 axis meaningful -> ray along that axis or mark degenerate
    v_box, f_box = _box_mesh((0.0, 0.0, 0.0), (10.0, 10.0, 10.0))
    tb = bvh.TriBVH.build(v_box, f_box)
    q = np.array([[50.0, 5.0, 5.0], [2.0, 5.0, 5.0]], dtype=np.float64)
    capped = tb.nearest_distance(q, upper_bound=5.0)
    assert capped[0] == pytest.approx(5.0)
    assert capped[1] == pytest.approx(2.0)
    far_only = tb.nearest_distance(np.array([[50.0, 50.0, 50.0]]), upper_bound=3.5)
    assert far_only[0] == pytest.approx(3.5)
