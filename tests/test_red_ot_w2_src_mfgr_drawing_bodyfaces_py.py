"""Regression tests for OT-W2-DRAWING-BODYFACES-PY.

Covers:
  - REM-OT-0630: Non-numeric, bool, and non-finite Feature.params guarded cleanly in _p/body_datums
  - REM-OT-0631: Both FeatureKind.step and FeatureKind.plate handled as protruding bosses
  - REM-OT-0632: Bbox min/max hoisted outside loops with exact datum preservation
  - REM-OT-0627: Unit-aware standoff slack/epsilon scaling (mm vs in)
  - REM-OT-0626: Inverted lo > hi clamped cleanly when opposite protrusions exceed span
  - REM-OT-0628: Weakref-safe datum memoization and precomputed datums kwarg on on_lug
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mfgr.drawing.bodyfaces import body_datums, on_lug
from mfgr.model import BBox, Feature, FeatureKind, PartGeometry, StockKind, Vec3


def _geo(box_max=(100.0, 80.0, 20.0), feats=()):
    mx, my, mz = box_max
    return PartGeometry(
        source_file="synthetic.step",
        units="mm",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=mx, y=my, z=mz)),
        volume_mm3=mx * my * mz,
        surface_area_mm2=2.0 * (mx * my + my * mz + mx * mz),
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(mx, my, mz),
        removed_volume_mm3=0.0,
        features=list(feats),
    )


def test_untyped_bool_string_nan_params_ignored_safely():
    bad_boss = SimpleNamespace(
        id="F01",
        kind=FeatureKind.step,
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=5.0, y=40.0, z=0.0),
        params={"boss": True, "protrusion_x": "not-a-number", "width": float("nan"), "length": float("inf")},
    )
    geo = _geo()
    geo_mock = SimpleNamespace(bbox=geo.bbox, features=[bad_boss])
    lo, hi = body_datums(geo_mock)
    assert lo == [0.0, 0.0, 0.0]
    assert hi == [100.0, 80.0, 20.0]


def test_plate_boss_treated_like_step_and_never_inverts_lo_hi():
    plate_lug = Feature(
        id="F02",
        kind=FeatureKind.plate,
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=4.0, y=40.0, z=0.0),
        params={"boss": 1.0, "protrusion_x": 12.0},
    )
    geo = _geo(feats=[plate_lug])
    lo, hi = body_datums(geo)
    assert lo[0] == pytest.approx(12.0)

    # Opposing giant protrusions exceeding 30 mm span clamp safely instead of inverting lo > hi
    huge_lo = Feature(
        id="F03",
        kind=FeatureKind.step,
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=5.0, y=40.0, z=0.0),
        params={"boss": 1.0, "protrusion_x": 20.0},
    )
    huge_hi = Feature(
        id="F04",
        kind=FeatureKind.step,
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=25.0, y=40.0, z=0.0),
        params={"boss": 1.0, "protrusion_x": 20.0},
    )
    lo2, hi2 = body_datums(_geo(box_max=(30.0, 80.0, 20.0), feats=[huge_lo, huge_hi]))
    assert all(lo2[i] <= hi2[i] for i in range(3))


def test_unit_scaling_and_on_lug_precomputed_datums():
    hole = Feature(
        id="H01",
        kind=FeatureKind.through_hole,
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=5.0, y=40.0, z=10.0),
        params={"diameter": 6.0},
    )
    lug = Feature(
        id="L01",
        kind=FeatureKind.step,
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=5.0, y=40.0, z=10.0),
        params={"boss": 1.0, "protrusion_x": 12.0},
    )
    geo_mm = _geo(box_max=(100.0, 80.0, 20.0), feats=[lug, hole])
    lo_in, hi_in = body_datums(geo_mm, unit="in")
    assert lo_in[0] == pytest.approx(12.0)
    assert on_lug(hole, geo_mm, 0, datums=(lo_in, hi_in), unit="in") is True
    # Calling again checks memoized cache hit safely on unhashable PartGeometry
    assert body_datums(geo_mm, unit="in") == (lo_in, hi_in)
    with pytest.raises(ValueError, match="unsupported bodyfaces unit"):
        body_datums(geo_mm, unit="cm")
