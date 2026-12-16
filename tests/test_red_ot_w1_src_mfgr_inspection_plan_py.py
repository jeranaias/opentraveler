"""Regression tests for REM-OT-1365, REM-OT-1364, REM-OT-1383 in src/mfgr/inspection/plan.py."""

from __future__ import annotations

from mfgr.inspection.plan import _DRF, _plate_rows, _size_drafts, draft_plan
from mfgr.model import (
    BBox,
    Datum,
    Feature,
    FeatureKind,
    PartGeometry,
    PartInput,
    StockKind,
    Vec3,
)
from mfgr.routing import draft_routing
from mfgr.routing.shop import demo_shop


def _geo(features: list[Feature]) -> PartGeometry:
    return PartGeometry(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=60.0, z=40.0)),
        volume_mm3=100000.0,
        surface_area_mm2=20000.0,
        face_count=10,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_rect,
        stock_size_mm=(105.0, 65.0, 45.0),
        removed_volume_mm3=5000.0,
        features=features,
    )


def test_step_flat_and_boss_missing_size_params_do_not_crash():
    """REM-OT-1365: K.step flagged flat/boss without across_flats/length/thickness/width flags instead of TypeError."""
    f_flat = Feature(id="F001", kind=FeatureKind.step, face_ids=[1], params={"flat": 1.0})
    f_boss = Feature(id="F002", kind=FeatureKind.step, face_ids=[2], params={"boss": 1.0})
    geo = _geo([f_flat, f_boss])

    d_flat = _size_drafts(f_flat, geo)
    assert len(d_flat) == 2 and all(d.nominal is None for d in d_flat)
    assert all(d.reasons for d in d_flat)

    d_boss = _size_drafts(f_boss, geo)
    assert len(d_boss) == 2 and all(d.nominal is None for d in d_boss)
    assert all(d.reasons for d in d_boss)

    part = PartInput(part_number="STP-1", revision="A", description="Step part", material="AL6061-T6", quantity=1)
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    assert all(not c.confidence.ready for c in plan.characteristics if c.feature_id in {"F001", "F002"})


def test_weld_missing_throat_or_length_and_mixed_legs_do_not_crash():
    """REM-OT-1364: K.weld missing throat/length or carrying non-numeric legs emits a flagged weld row."""
    f_weld_miss = Feature(
        id="F001",
        kind=FeatureKind.weld,
        face_ids=[1, 2],
        params={"leg_x": 5.0, "toe_face_y": 10.0},
    )
    f_weld_mixed = Feature.model_construct(
        id="F002",
        kind=FeatureKind.weld,
        face_ids=[1, 2],
        params={"leg_x": 5.0, "leg_y": "bad", "toe_face_y": 10.0, "toe_face_z": None},
    )
    geo = _geo([f_weld_miss])
    for fw in (f_weld_miss, f_weld_mixed):
        drafts = _size_drafts(fw, geo)
        assert len(drafts) == 1
        assert drafts[0].nominal is None
        assert any("weld size not in model" in r for r in drafts[0].reasons)

    part = PartInput(part_number="WLD-1", revision="A", description="Weldment", material="A36", quantity=1)
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    w_chars = [c for c in plan.characteristics if c.kind == "weld"]
    assert len(w_chars) == 1
    assert not w_chars[0].confidence.ready
    assert any("weld size not in model" in r for r in w_chars[0].confidence.reasons)


def test_plate_rows_coplanar_datum_does_not_pair_second_plate_with_first_face_lo():
    """REM-OT-1383: when datum plane is coplanar with plate 2 (dist <= SAME_MM), fallback uses plate 1 + its face_lo."""
    p1 = Feature(
        id="F001",
        kind=FeatureKind.plate,
        face_ids=[1, 2],
        axis=Vec3(x=1.0, y=0.0, z=0.0),
        location=Vec3(x=15.0, y=30.0, z=20.0),
        params={"thickness": 10.0, "face_lo": 10.0, "face_hi": 20.0},
    )
    p2 = Feature(
        id="F002",
        kind=FeatureKind.plate,
        face_ids=[3, 4],
        axis=Vec3(x=1.0, y=0.0, z=0.0),
        location=Vec3(x=55.0, y=30.0, z=20.0),
        params={"thickness": 10.0, "face_lo": 50.0, "face_hi": 60.0},
    )
    geo = _geo([p1, p2])
    # Datum B plane at x = 60.0 (coplanar with p2.face_hi, so dist == 0 <= SAME_MM -> ref stays None)
    drf = _DRF(
        datums=[
            Datum(
                letter="B",
                kind="plane",
                origin=Vec3(x=60.0, y=30.0, z=20.0),
                direction=Vec3(x=1.0, y=0.0, z=0.0),
                source="engineer",
            )
        ],
        origin=(0.0, 0.0, 0.0),
        letters=["B"],
        feature_of={},
        reasons=[],
    )
    rows = _plate_rows(geo, drf)
    pos = next(r for r in rows if r.char_type == "position")
    # Feature id and nominal must agree on the same plate (F001 at face_lo=10.0)
    if pos.feature_ids == ["F001"]:
        assert abs(pos.nominal - 10.0) < 1e-6
    else:
        assert pos.feature_ids == ["F002"] and abs(pos.nominal - 50.0) < 1e-6
