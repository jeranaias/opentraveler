from __future__ import annotations

import numpy as np
import pytest
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.Geom import Geom_BezierCurve
from OCP.gp import gp_Pnt

try:  # OCP < 7.8
    from OCP.TColgp import TColgp_Array1OfPnt
except ImportError:  # OCP 7.8+
    from OCP.collections import Array1_gp_Pnt as TColgp_Array1OfPnt

from mfgr.geometry import _occ


def test_vector_and_ray_helpers_reject_zero_or_missing_vectors():
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    zero = np.zeros(3)
    x_dir = np.array([1.0, 0.0, 0.0])

    assert _occ.parallel(zero, x_dir) is False
    assert _occ.parallel(None, x_dir) is False
    assert _occ.perpendicular(zero, x_dir) is False
    assert _occ.perpendicular(None, x_dir) is False

    with pytest.raises(ValueError):
        _occ.angle_between(zero, x_dir)
    with pytest.raises(ValueError):
        _occ.angle_between(None, x_dir)

    assert _occ.ray_blocked(box, np.array([5.0, 5.0, 5.0]), zero) is False
    assert _occ.ray_blocked(box, np.array([5.0, 5.0, 5.0]), None) is False
    assert _occ.ray_backing_plane(box, np.array([5.0, 5.0, 5.0]), zero) is None
    assert _occ.ray_backing_plane(box, np.array([5.0, 5.0, 5.0]), None) is None


def test_build_records_keeps_undefined_normal_as_none(monkeypatch):
    box = BRepPrimAPI_MakeBox(20.0, 10.0, 5.0).Shape()
    real_normal = _occ._normal
    calls = 0

    def _flaky_normal(ad, face, u, v):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return real_normal(ad, face, u, v)

    monkeypatch.setattr(_occ, "_normal", _flaky_normal)
    recs, _ = _occ.build_records(box)
    assert len(recs) == 6

    undef = recs[0]
    assert undef.normal is None
    assert undef.normal_undefined is True
    assert undef.plane_d is None
    assert undef.concave is None

    for other in recs[1:]:
        assert other.normal is not None
        assert other.normal_undefined is False
        assert np.linalg.norm(other.normal) == pytest.approx(1.0, abs=1e-6)


def test_arc_length_midpoint_and_samples_on_skewed_bezier():
    poles = TColgp_Array1OfPnt(1, 4)
    poles.SetValue(1, gp_Pnt(0.0, 0.0, 0.0))
    poles.SetValue(2, gp_Pnt(1.0, 0.0, 0.0))
    poles.SetValue(3, gp_Pnt(2.0, 0.0, 0.0))
    poles.SetValue(4, gp_Pnt(100.0, 0.0, 0.0))
    bezier = Geom_BezierCurve(poles)
    edge = BRepBuilderAPI_MakeEdge(bezier).Edge()

    rec = _occ._edge_rec(1, edge)
    assert rec.length == pytest.approx(100.0, abs=1e-3)
    assert rec.mid is not None
    assert rec.mid[0] == pytest.approx(50.0, abs=1e-2)

    samples = _occ.edge_samples(edge, n=9)
    assert len(samples) == 9
    diffs = [float(np.linalg.norm(samples[i + 1] - samples[i])) for i in range(8)]
    for d in diffs:
        assert d == pytest.approx(12.5, abs=1e-2)

    single = _occ.edge_samples(edge, n=1)
    assert len(single) == 1
    assert single[0][0] == pytest.approx(50.0, abs=1e-2)
