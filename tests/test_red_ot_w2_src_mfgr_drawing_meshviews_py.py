"""Regression tests for OT-W2-DRAWING-MESHVIEWS-PY.

Covers:
  - REM-OT-0875: _chain_2d_edges closure check matches quantized adjacency tolerance
  - REM-OT-0874: Vectorized lexsort edge deduplication preserves closest-z representative
  - REM-OT-0877: Vectorized 3x3 depth-buffer visibility pass renders mesh views cleanly
  - REM-OT-0878: project_profile_views shares decimate + prepare_mesh_edges for iso view
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from mfgr.assembly import mesh as M
from mfgr.drawing import meshviews as mv
from mfgr.geometry._sources import Circle2D, Profile2D


def _box_mesh():
    return M.box(40.0, 20.0, 10.0)


def test_chain_2d_edges_closes_quantized_loop():
    # Endpoints differ by 0.004 (< tol=0.05 -> same quantized key) and form a 4-edge square
    segs = [
        (0.0, 0.0, 10.0, 0.0),
        (10.0, 0.002, 10.0, 10.0),
        (10.0, 10.0, 0.0, 10.0),
        (0.0, 10.0, 0.004, 0.003),
    ]
    pls = mv._chain_2d_edges(segs, tol=0.05)
    assert len(pls) == 1
    assert len(pls[0]) >= 4


def test_prepare_and_project_mesh_views_dedup_and_visibility():
    mesh = _box_mesh()
    ed = mv.prepare_mesh_edges(mesh, crease_deg=20.0)
    assert len(ed.edge_u) >= 12
    orient = SimpleNamespace(A=np.array([0.0, 0.0, 1.0]), V=np.array([0.0, -1.0, 0.0]))
    views = mv.project_mesh_views(mesh, orient)
    assert set(views) == {"front", "top", "right", "iso"}
    for name in ("front", "top", "right", "iso"):
        assert views[name].visible
        assert views[name].bbox is not None


def test_project_profile_views_prepares_edges_once_for_iso():
    prof = Profile2D(
        source_kind="dxf",
        source_name="plate.dxf",
        thickness_mm=6.0,
        thickness_assumed=False,
        outer_loops=[[(0.0, 0.0), (50.0, 0.0), (50.0, 30.0), (0.0, 30.0)]],
        inner_loops=[],
        circles=[Circle2D(25.0, 15.0, 5.0)],
    )
    orient = SimpleNamespace(A=np.array([0.0, 0.0, 1.0]), V=np.array([0.0, -1.0, 0.0]))
    with patch("mfgr.drawing.meshviews.prepare_mesh_edges", wraps=mv.prepare_mesh_edges) as spy:
        views = mv.project_profile_views(prof, orient)
    assert spy.call_count == 1
    assert set(views) == {"front", "top", "right", "iso"}
    assert views["iso"].visible
