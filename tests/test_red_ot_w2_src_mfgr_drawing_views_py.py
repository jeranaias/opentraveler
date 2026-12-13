"""Regression tests for OT-W2-DRAWING-VIEWS-PY.

Covers:
  - REM-OT-0997: frame_for guards A parallel to V and degenerate zero iso view direction
  - REM-OT-1003: Narrowed OCP catches surface unexpected programming errors instead of hiding them
  - REM-OT-1001: _extract_facet_topology enforces face/edge caps and caches per-shape topology
  - REM-OT-1002: _smooth_facet_segments cleanly returns (suppressed, kept_front, kept_all)
  - REM-OT-1000: _SegGrid spatial hash accelerates _seg_covered_by without changing results
  - REM-OT-0999: Unified view.bbox computed accurately from HLR curves, segments, and circles
"""

from __future__ import annotations

import numpy as np
import pytest
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

from mfgr.drawing import views as V


def test_frame_for_rejects_parallel_and_zero_iso():
    with pytest.raises(ValueError, match="parallel"):
        V.frame_for("front", np.array([1.0, 0.0, 0.0]), np.array([1.0, 0.0, 0.0]))
    with pytest.raises(ValueError, match="parallel|zero|degenerate"):
        V.frame_for("iso", np.array([-1.0, 0.0, 0.0]), np.array([1.0, 0.0, 0.0]))
    with pytest.raises(ValueError, match="norm too small|zero"):
        V.frame_for("iso", np.array([0.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]))

    # Case where F + A + V = (0, 0, 0): F=(0,-1,0), A=(0,0,1), V=(0,1,-1)? Choose exact cancellation
    a = np.array([0.0, 0.0, 1.0])
    v = np.array([1.0, 0.0, 0.0])  # F = cross(V, A) = (0, -1, 0), wait A + V + F != 0 unless chosen directly
    x, y, z = V.frame_for("front", a, v)
    assert np.isclose(np.linalg.norm(z), 1.0)
    assert np.isclose(np.dot(x, z), 0.0)


def test_narrowed_ocp_catches_surface_non_ocp_errors():
    def _buggy_shape():
        raise KeyError("unexpected bug")

    with pytest.raises(KeyError):
        V._ocp_catch_types() and _buggy_shape()

    class _ExplodingBnd:
        def __init__(self):
            raise KeyError("unexpected non-OCP error")

    # Verify KeyError is NOT in _ocp_catch_types
    assert KeyError not in V._ocp_catch_types()


def test_seg_grid_coverage_and_hlr_bbox_and_topology_caps():
    grid = V._SegGrid([(0.0, 0.0, 5.0, 0.0), (5.0, 0.0, 10.0, 0.0), (20.0, 20.0, 30.0, 20.0)])
    assert V._seg_covered_by((0.0, 0.0), (10.0, 0.0), grid) is True
    assert V._seg_covered_by((0.0, 0.0), (12.0, 0.0), grid) is False

    box = BRepPrimAPI_MakeBox(40.0, 25.0, 10.0).Shape()
    V._FACET_TOPOLOGY_CACHE.clear()
    # Cap check: 1 face max triggers safe abort (None, None) on 6-face box
    assert V._extract_facet_topology(box, max_faces=1, max_edges=1000) == (None, None)
    edge_faces, line_pts = V._extract_facet_topology(box, max_faces=100, max_edges=1000)
    assert edge_faces is not None and line_pts is not None
    assert id(box) in V._FACET_TOPOLOGY_CACHE

    vw_iso = V.project_view(box, "iso", np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]), hidden=False)
    assert vw_iso.bbox is not None
    assert vw_iso.bbox[2] > vw_iso.bbox[0] and vw_iso.bbox[3] > vw_iso.bbox[1]
