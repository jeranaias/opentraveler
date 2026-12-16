"""Regression tests for Wave 2 geometry/_features.py Pass 1 findings."""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from mfgr.geometry import _features as fx
from mfgr.geometry._occ import AxisLine, FaceRec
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


def _ctx(recs=None, edges=None, *, bb_min=(0.0, 0.0, 0.0), bb_max=(100.0, 60.0, 10.0)) -> fx.Ctx:
    ctx = fx.Ctx(
        shape=object(),
        recs=list(recs or []),
        edges=dict(edges or {}),
        bb_min=np.asarray(bb_min, dtype=float),
        bb_max=np.asarray(bb_max, dtype=float),
    )
    return ctx


def test_tag_tap_drill_helper_supports_metric_and_custom_tables():
    """REM-OT-1209: _tag_tap_drill maps coarse metric drills and optional custom drill tables."""
    p_m6: dict[str, float] = {}
    fx._tag_tap_drill(p_m6, 5.0)
    assert p_m6["tap_drill_for_M"] == 6.0

    p_clear: dict[str, float] = {}
    fx._tag_tap_drill(p_clear, 11.0)
    assert "tap_drill_for_M" not in p_clear

    p_custom: dict[str, float] = {}
    fx._tag_tap_drill(p_custom, 4.5, table={4.5: 5})
    assert p_custom["tap_drill_for_M"] == 5.0


def test_ctx_add_claim_false_leaves_faces_free_for_plates():
    """REM-OT-1213: Ctx.add(..., claim=False) records plates without claiming faces in ctx.used."""
    ctx = _ctx()
    ctx.add(fx.RawFeature(FeatureKind.plate, [1, 2], {"thickness": 6.0}), claim=False)
    assert len(ctx.feats) == 1 and ctx.used == set()
    ctx.add(fx.RawFeature(FeatureKind.pocket, [3, 4], {"depth": 4.0}))
    assert ctx.used == {3, 4}


def test_find_depressions_calls_walls_once_per_candidate_floor():
    """REM-OT-1211: find_depressions caches _walls results from candidate discovery."""
    p0 = _plane(0, (10.0, 10.0, 0.0), (0.0, 0.0, 1.0), area=200.0)
    ctx = _ctx([p0])
    calls = 0

    orig = fx._walls

    def _counting_walls(c, f, blends=None):
        nonlocal calls
        calls += 1
        return orig(c, f, blends)

    with patch.object(fx, "_walls", side_effect=_counting_walls):
        fx.find_depressions(ctx)
    assert calls == 1


def test_fit_polygonal_circle_enforces_post_dedup_minimum_buckets():
    """REM-OT-1214: Duplicate 2D vertices < POLY_CIRCLE_MIN_EDGES unique points still return None."""
    pts = [(math.cos(2 * math.pi * k / 4), math.sin(2 * math.pi * k / 4)) for k in range(4)] * 3
    assert len(pts) == 12
    assert fx._fit_polygonal_circle(pts) is None


def test_normal_params_returns_float_components_and_handles_zero():
    """REM-OT-1216: _normal_params outputs finite STEP-frame float components."""
    f = _plane(0, (0.0, 0.0, 0.0), (0.0, 3.0, 4.0))
    out = fx._normal_params(f)
    assert math.isclose(out["ny"], 0.6, abs_tol=1e-4) and math.isclose(out["nz"], 0.8, abs_tol=1e-4)
    assert all(isinstance(v, float) for v in out.values())
    f_zero = SimpleNamespace(normal=np.zeros(3))
    assert fx._normal_params(f_zero) == {}


def test_rim_thickness_handles_narrow_rim_and_centroid_fallback():
    """REM-OT-1219: _rim_thickness measures narrow rims (0.5..2 mm) and falls back to centroid ray."""
    # Vertices span 1.4 mm from centroid -> previously rejected by d < 2.0
    f = _plane(
        0,
        (0.0, 0.0, 10.0),
        (0.0, 0.0, 1.0),
        vertices=[np.array([-1.4, 0.0, 10.0]), np.array([1.4, 0.0, 10.0])],
    )
    f.centroid = np.array([0.0, 0.0, 10.0])
    ctx = _ctx([f])
    calls = []

    def _fake_ray(shape, origin, direction):
        calls.append(origin.copy())
        return None if len(calls) == 1 else 2.5

    with patch.object(fx, "ray_backing_plane", side_effect=_fake_ray):
        res = fx._rim_thickness(ctx, f, height=20.0)
    assert res == 2.5 and len(calls) == 2


def test_find_turned_documents_pmi_contract_and_emits_geometry_params():
    """REM-OT-1220: find_turned emits diameter/length while preserving numeric RawFeature schema."""
    ax = AxisLine(d=(1.0, 0.0, 0.0), p0=(0.0, 0.0, 0.0))
    cyl = FaceRec(
        idx=0,
        face=object(),
        stype="cylinder",
        area=314.0,
        point=np.array([10.0, 5.0, 0.0]),
        normal=np.array([0.0, 1.0, 0.0]),
        centroid=np.array([10.0, 5.0, 0.0]),
        axis=ax,
        radius=5.0,
        semi_angle=0.0,
        concave=False,
        u_span=2 * math.pi,
        t_range=(0.0, 20.0),
        r_range=(5.0, 5.0),
        outer_edges=[],
        edges=[],
        vertices=[],
    )
    ctx = _ctx([cyl])
    fx.find_turned(ctx, ax)
    assert len(ctx.feats) == 1
    assert ctx.feats[0].params == {"diameter": 10.0, "length": 20.0}


def test_sheet_analysis_sweep_pairs_large_same_normal_buckets():
    """REM-OT-1218: sheet_analysis pairs opposing planes in O(k log k) across multi-pair buckets."""
    recs = []
    idx = 0
    for k in range(30):
        x = k * 5.0
        recs.append(_plane(idx, (x, 0.0, 0.0), (0.0, 0.0, -1.0), area=20.0))
        recs.append(_plane(idx + 1, (x, 0.0, 2.0), (0.0, 0.0, 1.0), area=20.0))
        recs[idx].face = x
        recs[idx + 1].face = x
        idx += 2
    ctx = _ctx(recs, bb_min=(0.0, -2.0, 0.0), bb_max=(150.0, 2.0, 2.0))
    with patch.object(fx, "classify_point", side_effect=lambda face_x, q: "in" if abs(q[0] - face_x) < 1.0 else "out"):
        info = fx.sheet_analysis(ctx)
    assert info is not None and math.isclose(info.thickness, 2.0, abs_tol=1e-4)
    assert len(info.pairs) == 30
