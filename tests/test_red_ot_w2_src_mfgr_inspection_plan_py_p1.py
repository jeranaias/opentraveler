"""Regression tests for OT-W2-INSPECTION-PLAN-PY-P1 (REM-OT-1371..1374)."""

from __future__ import annotations

from mfgr.inspection.plan import (
    _body_planes,
    _engineer_datums,
    _frame_complete,
    _merge_datums,
    _p,
    _rings_on_hub,
    _size_drafts,
)
from mfgr.model import BBox, Datum, Feature, FeatureKind, PartGeometry, PartInput, StockKind, Vec3


def _geo(features: list[Feature], rotational: bool = False) -> PartGeometry:
    return PartGeometry(
        source_file="p1.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=80.0, z=20.0)),
        volume_mm3=100000.0,
        surface_area_mm2=20000.0,
        face_count=12,
        is_rotational=rotational,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(105.0, 85.0, 25.0),
        removed_volume_mm3=5000.0,
        features=features,
    )


def test_param_helper_preserves_zero_and_negative_while_size_audits_nonpositive():
    """REM-OT-1371: _p keeps 0.0 and negatives; non-positive geometric sizes record audit reasons."""
    f_offset = Feature(id="F001", kind=FeatureKind.step, params={"zero_off": 0.0, "neg_off": -12.5})
    assert _p(f_offset, "zero_off") == 0.0
    assert _p(f_offset, "neg_off") == -12.5

    f_bad_hole = Feature(id="F002", kind=FeatureKind.through_hole, params={"diameter": 0.0})
    drafts = _size_drafts(f_bad_hole, _geo([f_bad_hole]))
    assert drafts[0].nominal is None
    assert any("non-positive model value" in r for r in drafts[0].reasons)


def test_threaded_hole_depth_respects_through_flag():
    """REM-OT-1370: blind threaded hole gets thread depth; through-flagged thread skips depth."""
    th_blind = Feature(id="F001", kind=FeatureKind.threaded_hole, params={"diameter": 6.0, "depth": 12.0})
    th_thru = Feature(id="F002", kind=FeatureKind.threaded_hole, params={"diameter": 6.0, "depth": 20.0, "through": 1.0})
    geo = _geo([th_blind, th_thru])
    assert [d.char_type for d in _size_drafts(th_blind, geo)] == ["thread", "depth"]
    assert [d.char_type for d in _size_drafts(th_thru, geo)] == ["thread"]


def test_step_width_axis_validated_across_types_and_bounds():
    """REM-OT-1366: invalid width_axis values fall back cleanly; integral floats (2.0) keep working."""
    geo = _geo([])
    for bad in (-1, 3, True, "Z", 1.5, float("nan")):
        f = Feature.model_construct(
            id="F001", kind=FeatureKind.step, axis=Vec3(x=1.0, y=0.0, z=0.0),
            params={"height": 5.0, "width": 15.0, "width_axis": bad},
        )
        ds = _size_drafts(f, geo)
        assert ds[1].description == "step width"
    f_ok = Feature(
        id="F002", kind=FeatureKind.step, axis=Vec3(x=1.0, y=0.0, z=0.0),
        params={"height": 5.0, "width": 15.0, "width_axis": 2.0},
    )
    assert _size_drafts(f_ok, geo)[1].description == "step height Z"


def test_rings_on_hub_skips_concentric_hole_via_continue():
    """REM-OT-1369: a concentric hole inside fs does not abort valid outer bolt-circle rings."""
    hub = Feature(id="F001", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                  location=Vec3(x=50.0, y=40.0, z=20.0), params={"diameter": 20.0})
    center_dup = Feature(id="F002", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                         location=Vec3(x=50.0, y=40.0, z=20.0), params={"diameter": 4.0})
    ring1 = [
        Feature(id="F003", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                location=Vec3(x=60.0, y=40.0, z=20.0), params={"diameter": 4.0}),
        Feature(id="F004", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                location=Vec3(x=40.0, y=40.0, z=20.0), params={"diameter": 4.0}),
    ]
    ring2 = [
        Feature(id="F005", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                location=Vec3(x=50.0, y=55.0, z=20.0), params={"diameter": 4.0}),
        Feature(id="F006", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                location=Vec3(x=50.0, y=25.0, z=20.0), params={"diameter": 4.0}),
    ]
    geo = _geo([hub, center_dup, *ring1, *ring2])
    hit = _rings_on_hub([center_dup, *ring1, *ring2], geo, 2)
    assert hit is not None and hit[0].id == "F001" and len(hit[1]) == 2


def test_body_planes_handles_none_area():
    """REM-OT-1368: null flat_*_area on outer_profile does not crash sort key."""
    prof = Feature.model_construct(
        id="F001", kind=FeatureKind.outer_profile,
        params={"flat_minx": 0.0, "flat_minx_area": None, "flat_miny": 0.0, "flat_miny_area": 500.0},
    )
    planes = _body_planes(_geo([prof]), (0.0, 0.0, 1.0))
    assert len(planes) == 2


def test_engineer_datums_converts_vecs_and_skips_missing_axis():
    """REM-OT-1367: engineer datums convert origin/direction with _v3 and flag missing axis."""
    bore = Feature(id="F001", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=2.0),
                   location=Vec3(x=10.123456, y=20.0, z=0.0), params={"diameter": 25.0})
    no_ax = Feature(id="F002", kind=FeatureKind.through_hole, axis=None,
                    location=Vec3(x=50.0, y=20.0, z=0.0), params={"diameter": 12.0})
    part = PartInput(part_number="ED-1", notes=["Datum A = 25 H7 bore", "Datum B = 12 hole"])
    reasons: list[str] = []
    datums, letters = _engineer_datums(_geo([bore, no_ax]), part, reasons)
    assert [d.letter for d in datums] == ["A"]
    assert datums[0].origin == Vec3(x=10.1235, y=20.0, z=0.0)
    assert datums[0].direction == Vec3(x=0.0, y=0.0, z=1.0)
    assert letters == {"A", "B"}
    assert any("F002" in r for r in reasons)


def test_frame_complete_common_pairs_and_clocking_plane_plus_letter_exhaustion():
    """REM-OT-1376/1374: common pair counts as 1 axis constraint; letter exhaustion does not raise StopIteration."""
    a = Datum(letter="A", kind="axis", feature_id="F001", source="engineer", note="print: journals",
              origin=Vec3(x=0.0, y=0.0, z=0.0), direction=Vec3(x=1.0, y=0.0, z=0.0))
    b = Datum(letter="B", kind="axis", feature_id="F002", source="engineer", note="print: journals",
              origin=Vec3(x=100.0, y=0.0, z=0.0), direction=Vec3(x=1.0, y=0.0, z=0.0))
    c_end = Datum(letter="C", kind="plane", feature_id="F003", source="engineer", note="print: end face",
                  origin=Vec3(x=0.0, y=0.0, z=0.0), direction=Vec3(x=1.0, y=0.0, z=0.0))
    d_key = Datum(letter="D", kind="plane", feature_id="F004", source="engineer", clocking=True,
                  origin=Vec3(x=50.0, y=0.0, z=0.0), direction=Vec3(x=0.0, y=1.0, z=0.0))
    assert not _frame_complete([a, b, c_end])
    assert _frame_complete([a, b, c_end, d_key])

    reasons: list[str] = []
    draft_d = Datum(letter="?", kind="plane", feature_id="F099", origin=Vec3(x=0.0, y=0.0, z=0.0),
                    direction=Vec3(x=0.0, y=0.0, z=1.0), note="side face")
    merged = _merge_datums([c_end], set("ABCDEFGHJKLMNPRSTUVWXYZ"), [draft_d], reasons)
    assert [d.letter for d in merged] == ["C"]
    assert any("exhausted" in r for r in reasons)
