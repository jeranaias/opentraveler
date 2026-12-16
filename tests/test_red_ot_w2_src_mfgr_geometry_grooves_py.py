"""Regression tests for OT-W2-GEOMETRY-GROOVES-PY (src/mfgr/geometry/_grooves.py)."""

from __future__ import annotations

import math

import numpy as np
import pytest
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from mfgr.geometry import _grooves
from mfgr.geometry._features import Ctx
from mfgr.geometry._occ import AxisLine, EdgeRec, FaceRec
from mfgr.model import FeatureKind


def _dummy_shape():
    return BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()


def _z_axis(x: float = 0.0, y: float = 0.0) -> AxisLine:
    return AxisLine.make(np.array([0.0, 0.0, 1.0]), np.array([x, y, 0.0]))


def test_face_groove_emits_mean_circumference_and_numeric_params():
    """REM-OT-1241: face groove omits 'length' and emits float 'mean_circumference'."""
    ax = _z_axis(0.0, 0.0)
    pts = [np.array([10.0, 0.0, 0.0]), np.array([0.0, 10.0, 0.0])]
    floor = FaceRec(
        idx=0, face=object(), stype="plane", area=100.0,
        centroid=np.array([12.0, 0.0, 0.0]), normal=np.array([0.0, 0.0, 1.0]),
        point=np.array([12.0, 0.0, 0.0]), edges=[1, 2], outer_edges=[1, 2], vertices=pts,
    )
    inner = FaceRec(
        idx=1, face=object(), stype="cylinder", area=50.0,
        centroid=np.array([10.0, 0.0, 2.0]), normal=np.array([1.0, 0.0, 0.0]),
        point=np.array([10.0, 0.0, 2.0]), edges=[1], outer_edges=[1],
        axis=ax, radius=10.0, concave=False, t_range=(0.0, 4.0),
    )
    outer = FaceRec(
        idx=2, face=object(), stype="cylinder", area=60.0,
        centroid=np.array([15.0, 0.0, 2.0]), normal=np.array([-1.0, 0.0, 0.0]),
        point=np.array([15.0, 0.0, 2.0]), edges=[2], outer_edges=[2],
        axis=ax, radius=15.0, concave=True, t_range=(0.0, 4.0),
    )
    edges = {
        1: EdgeRec(idx=1, length=62.8, kind="circle", mid=None, circle_axis=ax, circle_radius=10.0, faces=[0, 1]),
        2: EdgeRec(idx=2, length=94.2, kind="circle", mid=None, circle_axis=ax, circle_radius=15.0, faces=[0, 2]),
    }
    ctx = Ctx(
        shape=_dummy_shape(), recs=[floor, inner, outer], edges=edges,
        bb_min=np.array([-20.0, -20.0, -5.0]), bb_max=np.array([20.0, 20.0, 10.0]),
    )
    _grooves.find_face_grooves(ctx)
    assert len(ctx.feats) == 1
    params = ctx.feats[0].params
    assert "length" not in params
    assert params["mean_circumference"] == pytest.approx(round(math.pi * (10.0 + 15.0), 6))
    assert all(isinstance(v, float) for v in params.values())


def test_keyed_bores_skips_degenerate_radius_and_uses_local_span():
    """REM-OT-1238 & REM-OT-1239: r<=LIN_TOL skips cleanly; short boss keyed bore is through_hole."""
    ax = _z_axis(0.0, 0.0)
    # 1. Degenerate radius cylinder run must not raise ZeroDivisionError
    tiny_bore = FaceRec(
        idx=0, face=object(), stype="cylinder", area=0.1,
        centroid=np.array([0.0, 0.0, 5.0]), normal=np.array([-1.0, 0.0, 0.0]),
        point=np.array([0.0, 0.0, 5.0]), axis=ax, radius=1e-6, concave=True, t_range=(0.0, 10.0),
    )
    ctx_tiny = Ctx(
        shape=_dummy_shape(), recs=[tiny_bore], edges={},
        bb_min=np.array([-10.0, -10.0, 0.0]), bb_max=np.array([10.0, 10.0, 40.0]),
    )
    _grooves.find_keyed_bores(ctx_tiny)
    assert ctx_tiny.feats == []

    # 2. Local boss keyed bore: L=12 while global part height is 40 mm
    r = 10.0
    L = 12.0
    area = 0.8 * (2.0 * math.pi * r * L)
    bore = FaceRec(
        idx=0, face=object(), stype="cylinder", area=area,
        centroid=np.array([-10.0, 0.0, 6.0]), normal=np.array([1.0, 0.0, 0.0]),
        point=np.array([-10.0, 0.0, 6.0]), edges=[1, 2, 5],
        axis=ax, radius=r, concave=True, t_range=(0.0, L),
        vertices=[np.array([0.0, 10.0, 0.0]), np.array([0.0, 10.0, L])],
    )
    wall_a = FaceRec(
        idx=1, face=object(), stype="plane", area=24.0,
        centroid=np.array([11.0, 2.0, 6.0]), normal=np.array([0.0, -1.0, 0.0]),
        point=np.array([11.0, 2.0, 6.0]), edges=[1, 3],
        vertices=[np.array([12.0, 2.0, 0.0]), np.array([12.0, 2.0, L])],
    )
    wall_b = FaceRec(
        idx=2, face=object(), stype="plane", area=24.0,
        centroid=np.array([11.0, -2.0, 6.0]), normal=np.array([0.0, 1.0, 0.0]),
        point=np.array([11.0, -2.0, 6.0]), edges=[1, 4],
        vertices=[np.array([12.0, -2.0, 0.0]), np.array([12.0, -2.0, L])],
    )
    floor_kw = FaceRec(
        idx=3, face=object(), stype="plane", area=48.0,
        centroid=np.array([13.0, 0.0, 6.0]), normal=np.array([-1.0, 0.0, 0.0]),
        point=np.array([13.0, 0.0, 6.0]), edges=[3, 4],
        vertices=[np.array([13.0, -2.0, 0.0]), np.array([13.0, 2.0, L])],
    )
    cap_lo_face = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(0.0, 0.0, -1.0)), 10.0, 20.0, -5.0, 5.0).Face()
    cap_hi_face = BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(0.0, 0.0, L), gp_Dir(0.0, 0.0, 1.0)), 10.0, 20.0, -5.0, 5.0).Face()
    cap_lo = FaceRec(
        idx=4, face=cap_lo_face, stype="plane", area=200.0,
        centroid=np.array([15.0, 0.0, 0.0]), normal=np.array([0.0, 0.0, -1.0]),
        point=np.array([15.0, 0.0, 0.0]), edges=[2],
        vertices=[np.array([10.0, 0.0, 0.0]), np.array([20.0, 0.0, 0.0])],
    )
    cap_hi = FaceRec(
        idx=5, face=cap_hi_face, stype="plane", area=200.0,
        centroid=np.array([15.0, 0.0, L]), normal=np.array([0.0, 0.0, 1.0]),
        point=np.array([15.0, 0.0, L]), edges=[5],
        vertices=[np.array([10.0, 0.0, L]), np.array([20.0, 0.0, L])],
    )
    tall_rim = FaceRec(
        idx=6, face=object(), stype="plane", area=400.0,
        centroid=np.array([30.0, 0.0, 20.0]), normal=np.array([1.0, 0.0, 0.0]),
        point=np.array([30.0, 0.0, 20.0]), edges=[],
        vertices=[np.array([30.0, 0.0, 0.0]), np.array([30.0, 0.0, 40.0])],
    )
    edges = {
        1: EdgeRec(idx=1, length=10.0, kind="line", mid=None, faces=[0, 1, 2]),
        2: EdgeRec(idx=2, length=10.0, kind="circle", mid=None, faces=[0, 4]),
        3: EdgeRec(idx=3, length=12.0, kind="line", mid=None, faces=[1, 3]),
        4: EdgeRec(idx=4, length=12.0, kind="line", mid=None, faces=[2, 3]),
        5: EdgeRec(idx=5, length=10.0, kind="circle", mid=None, faces=[0, 5]),
    }
    ctx = Ctx(
        shape=_dummy_shape(),
        recs=[bore, wall_a, wall_b, floor_kw, cap_lo, cap_hi, tall_rim],
        edges=edges,
        bb_min=np.array([-20.0, -20.0, 0.0]), bb_max=np.array([30.0, 20.0, 40.0]),
    )
    _grooves.find_keyed_bores(ctx)
    assert [f.kind for f in ctx.feats] == [FeatureKind.through_hole, FeatureKind.slot]
    assert ctx.feats[0].params["through"] == 1.0


def test_axis_none_guards_in_keyseats_and_full_radius_slots():
    """REM-OT-1237 & REM-OT-1242: None axes never raise AttributeError; full_radius omits 'radius'."""
    ax = _z_axis()
    fl = FaceRec(
        idx=0, face=object(), stype="plane", area=50.0,
        centroid=np.array([8.0, 0.0, 10.0]), normal=np.array([1.0, 0.0, 0.0]),
        point=np.array([8.0, 0.0, 10.0]), edges=[1, 2, 3],
        vertices=[np.array([8.0, -2.0, 2.0]), np.array([8.0, 2.0, 18.0])],
    )
    wa = FaceRec(
        idx=1, face=object(), stype="plane", area=32.0,
        centroid=np.array([9.0, 2.0, 10.0]), normal=np.array([0.0, -1.0, 0.0]),
        point=np.array([9.0, 2.0, 10.0]), edges=[1],
        vertices=[np.array([10.0, 2.0, 2.0]), np.array([10.0, 2.0, 18.0])],
    )
    wb = FaceRec(
        idx=2, face=object(), stype="plane", area=32.0,
        centroid=np.array([9.0, -2.0, 10.0]), normal=np.array([0.0, 1.0, 0.0]),
        point=np.array([9.0, -2.0, 10.0]), edges=[2],
        vertices=[np.array([10.0, -2.0, 2.0]), np.array([10.0, -2.0, 18.0])],
    )
    # Neighbour cylinder with axis=None (e.g. non-analytic/unknown interior face)
    bad_cyl = FaceRec(
        idx=3, face=object(), stype="cylinder", area=10.0,
        centroid=np.array([8.0, 0.0, 2.0]), normal=None, point=np.array([8.0, 0.0, 2.0]),
        edges=[3], axis=None, radius=2.0, concave=True,
    )
    ctx_ks = Ctx(
        shape=_dummy_shape(), recs=[fl, wa, wb, bad_cyl],
        edges={
            1: EdgeRec(idx=1, length=16.0, kind="line", mid=None, faces=[0, 1]),
            2: EdgeRec(idx=2, length=16.0, kind="line", mid=None, faces=[0, 2]),
            3: EdgeRec(idx=3, length=6.0, kind="other", mid=None, faces=[0, 3]),
        },
        bb_min=np.array([-10.0, -10.0, 0.0]), bb_max=np.array([10.0, 10.0, 20.0]),
    )
    _grooves.find_shaft_keyseats(ctx_ks, ax)
    assert len(ctx_ks.feats) == 1

    # Full-radius slot: None axis skipped cleanly, valid half-cylinder omits 'radius' key
    c_none = FaceRec(
        idx=0, face=object(), stype="cylinder", area=10.0,
        centroid=np.array([0.0, 0.0, 0.0]), normal=None, point=np.array([0.0, 0.0, 0.0]),
        axis=None, radius=3.0, concave=True, u_span=math.pi,
    )
    c_valid = FaceRec(
        idx=1, face=object(), stype="cylinder", area=30.0,
        centroid=np.array([0.0, 0.0, 5.0]), normal=np.array([0.0, 0.0, 1.0]),
        point=np.array([0.0, 0.0, 5.0]), edges=[1, 2],
        axis=ax, radius=3.0, concave=True, u_span=math.pi, t_range=(0.0, 20.0),
    )
    sa = FaceRec(
        idx=2, face=object(), stype="plane", area=20.0,
        centroid=np.array([3.0, 0.0, 5.0]), normal=np.array([-1.0, 0.0, 0.0]),
        point=np.array([3.0, 0.0, 5.0]), edges=[1],
        vertices=[np.array([3.0, 4.0, 0.0]), np.array([3.0, 4.0, 20.0])],
    )
    sb = FaceRec(
        idx=3, face=object(), stype="plane", area=20.0,
        centroid=np.array([-3.0, 0.0, 5.0]), normal=np.array([1.0, 0.0, 0.0]),
        point=np.array([-3.0, 0.0, 5.0]), edges=[2],
        vertices=[np.array([-3.0, 4.0, 0.0]), np.array([-3.0, 4.0, 20.0])],
    )
    ctx_fr = Ctx(
        shape=_dummy_shape(), recs=[c_none, c_valid, sa, sb],
        edges={
            1: EdgeRec(idx=1, length=20.0, kind="line", mid=None, faces=[1, 2]),
            2: EdgeRec(idx=2, length=20.0, kind="line", mid=None, faces=[1, 3]),
        },
        bb_min=np.array([-10.0, -10.0, 0.0]), bb_max=np.array([10.0, 10.0, 20.0]),
    )
    _grooves.find_full_radius_slots(ctx_fr)
    assert len(ctx_fr.feats) == 1
    assert "radius" not in ctx_fr.feats[0].params
    assert ctx_fr.feats[0].params["width"] == pytest.approx(6.0)


def test_shaft_flats_hoisted_cylinders_and_shoulder_used_tracking():
    """REM-OT-1240 & REM-OT-1243: hoisted cylinder index finds min covering OD and claims shoulders."""
    ax = _z_axis()
    fa = FaceRec(
        idx=0, face=object(), stype="plane", area=20.0,
        centroid=np.array([7.0, 0.0, 10.0]), normal=np.array([1.0, 0.0, 0.0]),
        point=np.array([7.0, 0.0, 10.0]), edges=[1],
        vertices=[np.array([7.0, -2.0, 5.0]), np.array([7.0, 2.0, 15.0])],
    )
    fb = FaceRec(
        idx=1, face=object(), stype="plane", area=20.0,
        centroid=np.array([-7.0, 0.0, 10.0]), normal=np.array([-1.0, 0.0, 0.0]),
        point=np.array([-7.0, 0.0, 10.0]), edges=[2],
        vertices=[np.array([-7.0, -2.0, 5.0]), np.array([-7.0, 2.0, 15.0])],
    )
    shoulder = FaceRec(
        idx=2, face=object(), stype="plane", area=10.0,
        centroid=np.array([8.0, 0.0, 15.0]), normal=np.array([0.0, 0.0, -1.0]),
        point=np.array([8.0, 0.0, 15.0]), edges=[1, 2],
    )
    shaft_outer = FaceRec(
        idx=3, face=object(), stype="cylinder", area=300.0,
        centroid=np.array([10.0, 0.0, 10.0]), normal=np.array([1.0, 0.0, 0.0]),
        point=np.array([10.0, 0.0, 10.0]), axis=ax, radius=10.0, concave=False, t_range=(0.0, 20.0),
    )
    shaft_big = FaceRec(
        idx=4, face=object(), stype="cylinder", area=400.0,
        centroid=np.array([14.0, 0.0, 10.0]), normal=np.array([1.0, 0.0, 0.0]),
        point=np.array([14.0, 0.0, 10.0]), axis=ax, radius=14.0, concave=False, t_range=(0.0, 20.0),
    )
    ctx = Ctx(
        shape=_dummy_shape(), recs=[fa, fb, shoulder, shaft_outer, shaft_big],
        edges={
            1: EdgeRec(idx=1, length=10.0, kind="line", mid=None, faces=[0, 2]),
            2: EdgeRec(idx=2, length=10.0, kind="line", mid=None, faces=[1, 2]),
        },
        bb_min=np.array([-15.0, -15.0, 0.0]), bb_max=np.array([15.0, 15.0, 20.0]),
    )
    _grooves.find_shaft_flats(ctx, ax)
    assert len(ctx.feats) == 1
    assert ctx.feats[0].params["shaft_diameter"] == pytest.approx(20.0)
    assert ctx.feats[0].face_ids == [0, 1, 2]
    assert {0, 1, 2}.issubset(ctx.used)
