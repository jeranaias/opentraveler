"""Wave 2 regression tests for src/mfgr/assembly/bvh.py Part 2 (OT-W2-ASSEMBLY-BVH-PY-P2)."""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.assembly.bvh import point_triangle_dist2


def test_degenerate_triangle_fallback_handles_edge_bc_rem_ot_0186() -> None:
    # Collinear degenerate triangle A=(0,0,0), B=(4,0,0), C=(10,0,0) -> triggers Region 7 den <= 1e-30
    a = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]], dtype=np.float64)
    b = np.array([[4.0, 0.0, 0.0], [4.0, 0.0, 0.0]], dtype=np.float64)
    c = np.array([[10.0, 0.0, 0.0], [4.0, 0.0, 0.0]], dtype=np.float64)  # 2nd has B == C
    # Query closest to interior of edge BC (x=7, y=2, z=0) -> dist = 2.0 (dist2 = 4.0), closer than B or C!
    p = np.array([[7.0, 2.0, 0.0], [2.0, 3.0, 0.0]], dtype=np.float64)
    d2 = point_triangle_dist2(p, a, b, c)
    assert d2[0] == pytest.approx(4.0, abs=1e-12)
    assert d2[1] == pytest.approx(9.0, abs=1e-12)
