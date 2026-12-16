"""Regression tests for Wave 2 geometry/_features.py Pass 2 findings."""

from __future__ import annotations

import math
from unittest.mock import patch

import numpy as np

from mfgr.geometry import _features as fx
from mfgr.geometry._occ import AxisLine, EdgeRec, FaceRec
from mfgr.model import FeatureKind


def _plane(idx: int, pt, normal, *, area: float = 100.0, vertices=None, outer_edges=None, edges=None) -> FaceRec:
    n = np.asarray(normal, dtype=float)
    n /= np.linalg.norm(n)
    p = np.asarray(pt, dtype=float)
    return FaceRec(
        idx=idx,
        face=object(),
        stype="plane",
        area=area,
        point=p,
        normal=n,
        centroid=p.copy(),
        axis=None,
        radius=0.0,
        semi_angle=0.0,
        concave=False,
        u_span=0.0,
        t_range=(0.0, 0.0),
        r_range=(0.0, 0.0),
        outer_edges=list(outer_edges or []),
        edges=list(edges or []),
        vertices=list(vertices or [p]),
    )


def test_sheet_analysis_accepts_slight_anti_parallel_tilt_within_tolerance():
    """REM-OT-1225: Nearly anti-parallel faces within _SHEET_OPPOSE_COS_TOL still pair."""
    # Tilt by ~0.3 deg -> dot ≈ -0.999986 (< -1 + 1.5e-4, > -1 + 1e-6!)
    ang = math.radians(0.3)
    p0 = _plane(0, (10.0, 10.0, 0.0), (0.0, 0.0, -1.0), area=500.0)
    p1 = _plane(1, (10.0, 10.0, 1.5), (math.sin(ang), 0.0, math.cos(ang)), area=500.0)
    ctx = fx.Ctx(shape=object(), recs=[p0, p1], edges={}, bb_min=np.zeros(3), bb_max=np.array([20.0, 20.0, 1.5]))
    with patch.object(fx, "classify_point", return_value="in"):
        info = fx.sheet_analysis(ctx)
    assert info is not None and math.isclose(info.thickness, 1.5, abs_tol=1e-2)


def test_find_bends_skips_missing_axis_without_crashing():
    """REM-OT-1222: find_bends enforces the same None-axis guard as _free_flange."""
    inner = FaceRec(
        idx=0, face=object(), stype="cylinder", area=10.0, point=np.zeros(3), normal=np.array([0.0, 1.0, 0.0]),
        centroid=np.zeros(3), axis=None, radius=2.0, semi_angle=0.0, concave=True, u_span=math.pi / 2,
        t_range=(0.0, 10.0), r_range=(2.0, 2.0), outer_edges=[], edges=[], vertices=[],
    )
    outer = FaceRec(
        idx=1, face=object(), stype="cylinder", area=15.0, point=np.zeros(3), normal=np.array([0.0, 1.0, 0.0]),
        centroid=np.zeros(3), axis=AxisLine(d=(1.0, 0.0, 0.0), p0=(0.0, 0.0, 0.0)), radius=3.5,
        semi_angle=0.0, concave=False, u_span=math.pi / 2, t_range=(0.0, 10.0), r_range=(3.5, 3.5),
        outer_edges=[], edges=[], vertices=[],
    )
    ctx = fx.Ctx(shape=object(), recs=[inner, outer], edges={}, bb_min=np.zeros(3), bb_max=np.array([10.0, 10.0, 10.0]))
    info = fx.SheetInfo(thickness=1.5, paired_fraction=0.9, pairs=[], bends=[(0, 1)])
    fx.find_bends(ctx, info)
    assert ctx.feats == []


def test_sheet_openings_filters_degenerate_edges_and_accepts_partial_corner_radii():
    """REM-OT-1226/1228/1223: Degenerate edges excluded and 1..4 corner radii cutouts recognized."""
    top = _plane(0, (50.0, 50.0, 1.5), (0.0, 0.0, 1.0), outer_edges=[100], edges=[100, 1, 2, 3, 4, 5, 99])
    bot = _plane(1, (50.0, 50.0, 0.0), (0.0, 0.0, -1.0))
    wall = _plane(2, (10.0, 10.0, 0.75), (1.0, 0.0, 0.0))
    edges = {
        100: EdgeRec(idx=100, length=100.0, kind="line", mid=np.zeros(3), faces=[0], direction=np.array([1.0, 0.0, 0.0]), samples=[np.zeros(3)]),
        1: EdgeRec(idx=1, length=20.0, kind="line", mid=np.array([20.0, 10.0, 1.5]), faces=[0, 2], direction=np.array([1.0, 0.0, 0.0]),
                   samples=[np.array([10.0, 10.0, 1.5]), np.array([30.0, 10.0, 1.5])]),
        2: EdgeRec(idx=2, length=10.0, kind="line", mid=np.array([30.0, 15.0, 1.5]), faces=[0, 2], direction=np.array([0.0, 1.0, 0.0]),
                   samples=[np.array([30.0, 10.0, 1.5]), np.array([30.0, 20.0, 1.5])]),
        3: EdgeRec(idx=3, length=20.0, kind="line", mid=np.array([20.0, 20.0, 1.5]), faces=[0, 2], direction=np.array([1.0, 0.0, 0.0]),
                   samples=[np.array([30.0, 20.0, 1.5]), np.array([10.0, 20.0, 1.5])]),
        4: EdgeRec(idx=4, length=10.0, kind="line", mid=np.array([10.0, 15.0, 1.5]), faces=[0, 2], direction=np.array([0.0, 1.0, 0.0]),
                   samples=[np.array([10.0, 20.0, 1.5]), np.array([10.0, 10.0, 1.5])]),
        5: EdgeRec(idx=5, length=2.0, kind="circle", mid=np.array([11.0, 11.0, 1.5]), faces=[0, 2], circle_radius=1.5,
                   samples=[np.array([10.0, 11.5, 1.5]), np.array([11.5, 10.0, 1.5])]),
        99: EdgeRec(idx=99, length=999.0, kind="degenerate", mid=np.array([500.0, 500.0, 1.5]), faces=[0, 2],
                    samples=[np.array([500.0, 500.0, 1.5])]),
    }
    ctx = fx.Ctx(shape=object(), recs=[top, bot, wall], edges=edges,
                 bb_min=np.zeros(3), bb_max=np.array([100.0, 100.0, 1.5]))
    info = fx.SheetInfo(thickness=1.5, paired_fraction=0.9, pairs=[(0, 1)], bends=[])
    fx.find_sheet_openings(ctx, info)
    assert len(ctx.feats) == 1
    p = ctx.feats[0].params
    assert p.get("cutout") == 1.0
    assert p.get("radius") == 1.5
    assert math.isclose(p["length"], 20.0, abs_tol=0.01)
    assert math.isclose(p["perimeter"], 62.0, abs_tol=0.01)  # excluded 999.0 degenerate edge!


def test_find_sheet_profile_dedupes_coaxial_holes_and_excludes_unrelated_holes():
    """REM-OT-1224: hole_perimeter counts only sheet holes, deduplicating coaxial cbore+hole."""
    top = _plane(0, (50.0, 50.0, 1.5), (0.0, 0.0, 1.0), area=1000.0)
    bot = _plane(1, (50.0, 50.0, 0.0), (0.0, 0.0, -1.0), area=1000.0)
    cut = _plane(2, (0.0, 50.0, 0.75), (-1.0, 0.0, 0.0), area=150.0)
    hole_wall = _plane(3, (20.0, 20.0, 0.75), (1.0, 0.0, 0.0), area=30.0)
    unrelated = _plane(4, (200.0, 200.0, 20.0), (1.0, 0.0, 0.0), area=30.0)
    ctx = fx.Ctx(shape=object(), recs=[top, bot, cut, hole_wall, unrelated], edges={},
                 bb_min=np.zeros(3), bb_max=np.array([100.0, 100.0, 1.5]))
    ctx.nb[3] = {0, 1}
    ctx.nb[4] = set()
    ctx.used.update({3, 4})
    ctx.feats.extend([
        fx.RawFeature(FeatureKind.through_hole, [3], {"diameter": 10.0}, location=np.array([20.0, 20.0, 0.0])),
        fx.RawFeature(FeatureKind.counterbore, [3], {"diameter": 8.0}, location=np.array([20.0, 20.0, 0.0])),
        fx.RawFeature(FeatureKind.through_hole, [4], {"diameter": 12.0}, location=np.array([200.0, 200.0, 20.0])),
    ])
    info = fx.SheetInfo(thickness=1.5, paired_fraction=0.9, pairs=[(0, 1)], bends=[])
    fx.find_sheet_profile(ctx, info)
    prof = [f for f in ctx.feats if f.kind == FeatureKind.outer_profile][0]
    assert math.isclose(prof.params["hole_perimeter"], round(math.pi * 10.0, 3), abs_tol=1e-2)


def test_flat_pattern_uses_developed_surface_area_on_non_parallel_bends():
    """REM-OT-1227: flat_pattern estimates flat blank from developed surface area rather than folded bbox."""
    verts0 = [np.array([0.0, 0.0, 1.5]), np.array([100.0, 0.0, 1.5]),
              np.array([100.0, 50.0, 1.5]), np.array([0.0, 50.0, 1.5])]
    p0 = _plane(0, (50.0, 25.0, 1.5), (0.0, 0.0, 1.0), area=5000.0, vertices=verts0)
    p1 = _plane(1, (50.0, 25.0, 0.0), (0.0, 0.0, -1.0), area=5000.0, vertices=verts0)
    ctx = fx.Ctx(shape=object(), recs=[p0, p1], edges={}, bb_min=np.zeros(3), bb_max=np.array([60.0, 40.0, 20.0]))
    info = fx.SheetInfo(thickness=1.5, paired_fraction=0.9, pairs=[(0, 1)], bends=[])
    with patch.object(fx, "outer_wire_area", return_value=8000.0):
        L, W = fx.flat_pattern(ctx, info)
    assert math.isclose(L * W, 8000.0, rel_tol=1e-4)
    assert L > 60.0  # larger than folded 3D bounding box (60 x 40)!
