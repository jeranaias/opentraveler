"""Regression tests for OT-W1-DRAWING-BODYFACES-PY (REM-OT-0625)."""

from __future__ import annotations

from mfgr.drawing.bodyfaces import body_datums
from mfgr.model import BBox, Feature, FeatureKind, PartGeometry, StockKind, Vec3


def _geo_with_features(bbox_max: tuple[float, float, float], features: list[Feature]) -> PartGeometry:
    mx, my, mz = bbox_max
    return PartGeometry(
        source_file="synthetic.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=mx, y=my, z=mz)),
        volume_mm3=mx * my * mz,
        surface_area_mm2=2.0 * (mx * my + my * mz + mx * mz),
        face_count=10,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(mx, my, mz),
        removed_volume_mm3=0.0,
        features=features,
    )


def test_rectangular_lug_protrusion_uses_axis_extent_not_max_length_width():
    lug = Feature(
        id="F01",
        kind=FeatureKind.step,
        location=Vec3(x=7.5, y=40.0, z=3.0),
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        params={"boss": 1.0, "width": 15.0, "length": 40.0, "thickness": 6.0},
    )
    geo = _geo_with_features((100.0, 80.0, 6.0), [lug])
    lo, hi = body_datums(geo)
    assert lo[0] == 15.0
    assert lo[1] == 0.0 and hi[1] == 80.0
    assert lo[2] == 0.0 and hi[2] == 6.0


def test_centered_wide_lug_in_narrow_body_never_inverts_lo_hi():
    lug = Feature(
        id="F02",
        kind=FeatureKind.step,
        location=Vec3(x=5.0, y=25.0, z=3.0),
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        params={"boss": 1.0, "width": 10.0, "length": 40.0, "thickness": 6.0},
    )
    geo = _geo_with_features((100.0, 50.0, 6.0), [lug])
    lo, hi = body_datums(geo)
    assert lo[0] == 10.0
    assert lo[1] <= hi[1]
    assert lo[1] == 0.0 and hi[1] == 50.0


def test_inset_boss_rejected_and_explicit_axis_protrusion_honored():
    inset = Feature(
        id="F03",
        kind=FeatureKind.step,
        location=Vec3(x=24.0, y=40.0, z=3.0),
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        params={"boss": 1.0, "width": 30.0, "length": 30.0, "thickness": 6.0},
    )
    geo_inset = _geo_with_features((100.0, 80.0, 6.0), [inset])
    lo_in, hi_in = body_datums(geo_inset)
    assert lo_in == [0.0, 0.0, 0.0] and hi_in == [100.0, 80.0, 6.0]

    explicit = Feature(
        id="F04",
        kind=FeatureKind.step,
        location=Vec3(x=93.0, y=40.0, z=3.0),
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        params={"boss": 1.0, "protrusion_x": 14.0, "width": 14.0, "length": 40.0},
    )
    geo_exp = _geo_with_features((100.0, 80.0, 6.0), [explicit])
    lo_ex, hi_ex = body_datums(geo_exp)
    assert hi_ex[0] == 86.0
