"""Regression tests for Wave 2 annotate.py Pass 2 findings."""

from __future__ import annotations

import numpy as np

from mfgr.drawing.annotate import HOLE_KINDS, Builder, Orientation, Val, bind
from mfgr.drawing.views import View, ViewCircle
from mfgr.model import BBox, Characteristic, Confidence, Feature, FeatureKind, PartGeometry, SamplingRule, StockKind, Vec3


def _rot_geo(features: list[Feature]) -> PartGeometry:
    return PartGeometry(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0.0, y=-25.0, z=-25.0), max=Vec3(x=40.0, y=25.0, z=25.0)),
        volume_mm3=40000.0,
        surface_area_mm2=9000.0,
        face_count=8,
        is_rotational=True,
        is_sheet_metal=False,
        stock=StockKind.bar_round,
        stock_size_mm=(40.0, 50.0, 50.0),
        removed_volume_mm3=100.0,
        features=features,
    )


def test_feature_grouping_handles_many_holes_efficiently():
    """REM-OT-0616: Dict-based feature grouping emits one callout per distinct size."""
    feats = [
        Feature(
            id=f"F{i + 1:03d}",
            kind=FeatureKind.through_hole,
            face_ids=[i + 1],
            params={"diameter": 4.0 + (i % 5)},
            axis=Vec3(x=0.0, y=0.0, z=1.0),
            location=Vec3(x=10.0 + (i // 5) * 8.0, y=5.0 + (i % 5) * 6.0, z=0.0),
        )
        for i in range(60)
    ]
    geo = PartGeometry(
        source_file="plate.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=150.0, y=50.0, z=10.0)),
        volume_mm3=50000.0,
        surface_area_mm2=15000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(150.0, 50.0, 10.0),
        removed_volume_mm3=500.0,
        features=feats,
    )
    v_top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, -1.0]),
                 bbox=(0.0, 0.0, 150.0, 50.0))
    for ft in feats:
        v_top.circles.append(ViewCircle(ft.location.x, ft.location.y, ft.params["diameter"] / 2, True))
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, 0.0, 150.0, 10.0))
    b = Builder(geo, {"top": v_top, "front": v_front},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic"))
    b.holes_and_pockets()
    callouts = [a for a in b.anns if a.kind == "callout"]
    assert len(callouts) == 5


def test_groove_geom_returns_none_when_diameters_missing():
    """REM-OT-0619: _groove_geom returns None when inner_diameter and outer_diameter are absent/zero."""
    ft = Feature(
        id="F001",
        kind=FeatureKind.slot,
        face_ids=[1],
        params={"groove": 1.0, "depth": 3.0},
        axis=Vec3(x=1.0, y=0.0, z=0.0),
        location=Vec3(x=0.0, y=0.0, z=0.0),
    )
    geo = _rot_geo([ft])
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, -25.0, 40.0, 25.0))
    v_front.lines_v = [(0.0, -25.0, 0.0, 25.0), (3.0, -10.0, 3.0, 10.0)]
    b = Builder(geo, {"front": v_front},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "rotational"))
    assert b._groove_geom(ft) is None


def test_groove_geom_finds_groove_with_preindexed_segments():
    """REM-OT-0624: _groove_geom resolves face and floor x with pre-indexed vertical segments."""
    ft = Feature(
        id="F001",
        kind=FeatureKind.slot,
        face_ids=[1],
        params={"groove": 1.0, "inner_diameter": 20.0, "outer_diameter": 30.0, "depth": 3.0, "width": 5.0},
        axis=Vec3(x=1.0, y=0.0, z=0.0),
        location=Vec3(x=0.0, y=0.0, z=0.0),
    )
    geo = _rot_geo([ft])
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, -25.0, 40.0, 25.0))
    noise = [(0.05 * i, -5.0, 0.05 * i, 5.0) for i in range(100)]
    v_front.lines_v = noise + [
        (0.0, 0.0, 0.0, 25.0),
        (0.0, 0.0, 0.0, 10.0),
        (0.0, 0.0, 0.0, 15.0),
        (3.0, 0.0, 3.0, 10.0),
        (3.0, 0.0, 3.0, 15.0),
    ]
    b = Builder(geo, {"front": v_front},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "rotational"))
    res = b._groove_geom(ft)
    assert res == (0.0, 3.0, 10.0, 15.0)


def test_across_in_section_guards_zero_and_oversize_shaft_diameter():
    """REM-OT-0620: _across_in_section returns early when shaft_d <= 0 or size >= shaft_d."""
    ft = Feature(
        id="F001",
        kind=FeatureKind.slot,
        face_ids=[1],
        params={"width": 8.0},
        axis=Vec3(x=0.0, y=1.0, z=0.0),
        location=Vec3(x=20.0, y=0.0, z=0.0),
    )
    geo = _rot_geo([ft])
    v_sec = View("sec", np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]),
                 bbox=(-25.0, -25.0, 25.0, 25.0))
    b = Builder(geo, {"front": v_sec},
                Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "rotational"))
    b._across_in_section(ft, v_sec, size=10.0, shaft_d=0.0, width=8.0, keyseat=False)
    b._across_in_section(ft, v_sec, size=25.0, shaft_d=20.0, width=8.0, keyseat=False)
    assert b.anns == []


def test_hole_kinds_derived_from_enum():
    """REM-OT-0623: HOLE_KINDS covers every hole-like FeatureKind enum member."""
    expected = tuple(k for k in FeatureKind if "hole" in k.value or k.value in ("counterbore", "countersink", "tapped_hole"))
    assert tuple(HOLE_KINDS) == expected


def test_thread_re_binds_thread_characteristic_to_diameter_callout():
    """REM-OT-0622: bind() binds capitalized and lowercase Thread descriptions via THREAD_RE."""
    ft = Feature(
        id="F001",
        kind=FeatureKind.threaded_hole,
        face_ids=[1],
        params={"diameter": 5.0},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=Vec3(x=10.0, y=10.0, z=0.0),
    )
    from mfgr.drawing.annotate import Ann

    ann = Ann("L1", "callout", "top", [[Val(5.0, prefix="Ø", feature_ids=("F001",))]])
    c = Characteristic(
        id="C001",
        description="F001: Thread M6x1-6H bearing cap",
        nominal=6.0,
        plus=0.0,
        minus=0.0,
        unit="mm",
        gauge="thread_plug",
        feature_id="F001",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
    )
    unbound, _ = bind([ann], [c], [ft])
    assert unbound == []
    assert ann.values()[0].chars == [c]
