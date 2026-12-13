"""Regression tests for OT-W2-INSPECTION-PLAN-PY-P2 (REM-OT-1377..1390)."""

from __future__ import annotations

from mfgr.inspection.plan import (
    _apply_requirements,
    _candidates,
    _Draft,
    _one_location_one_row,
    _pm_locations,
    _pmi_drafts,
    _unit_drafts,
    _weld_hits,
    draft_plan,
)
from mfgr.model import (
    BBox,
    Feature,
    FeatureKind,
    Measure,
    PartGeometry,
    PartInput,
    PmiAnnotation,
    Requirement,
    StockKind,
    Vec3,
)
from mfgr.routing import draft_routing
from mfgr.routing.shop import demo_shop


def _geo(features: list[Feature]) -> PartGeometry:
    return PartGeometry(
        source_file="p2.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=80.0, z=20.0)),
        volume_mm3=100000.0,
        surface_area_mm2=20000.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(105.0, 85.0, 25.0),
        removed_volume_mm3=5000.0,
        features=features,
    )


def test_one_location_one_row_preindexed_and_skips_empty_req_fids():
    """REM-OT-1378/1377: empty feature_ids req is skipped cleanly and indexed drop still works."""
    h1 = Feature(id="F001", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                 location=Vec3(x=10.0, y=10.0, z=20.0), params={"diameter": 6.0})
    h2 = Feature(id="F002", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                 location=Vec3(x=60.0, y=10.0, z=20.0), params={"diameter": 6.0})
    geo = _geo([h1, h2])
    req_empty = _Draft(None, "position", "Unbound center distance 50.00", 50.0,
                       requirement="Empty dist", match_kind="distance", feature_ids=[])
    tp = _Draft(h1, "position", "F001 true position dia 0.5 | A | B", 0.0,
                datum_refs=["A", "B"], feature_ids=["F001"])
    kept = _one_location_one_row([req_empty, tp], geo)
    assert tp in kept

    req_bound = _Draft(h1, "position", "F001-F002 centre distance 50.00", 50.0,
                       requirement="Bore distance", match_kind="distance", feature_ids=["F001", "F002"])
    out = _one_location_one_row([req_bound, tp], geo)
    assert tp not in out
    assert any(d.match_kind == "location" for d in out)


def test_pm_locations_coaxial_fallback_uses_per_set_axis():
    """REM-OT-1381: mixed-axis features in _pm_locations coaxial fallback use each set's own axis."""
    hz = Feature(id="F001", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                 location=Vec3(x=25.0, y=60.0, z=20.0), params={"diameter": 8.0})
    hx1 = Feature(id="F002", kind=FeatureKind.through_hole, axis=Vec3(x=1.0, y=0.0, z=0.0),
                  location=Vec3(x=100.0, y=35.0, z=10.0), params={"diameter": 8.0})
    hx2 = Feature(id="F003", kind=FeatureKind.through_hole, axis=Vec3(x=1.0, y=0.0, z=0.0),
                  location=Vec3(x=0.0, y=35.0, z=10.0), params={"diameter": 8.0})
    rows = _pm_locations([hz, hx1, hx2], _geo([hz, hx1, hx2]), "holes", None)
    hz_dirs = {r.measure["direction"] for r in rows if r.feature_ids == ["F001"]}
    hx_dirs = {r.measure["direction"] for r in rows if r.feature_ids == ["F002", "F003"]}
    assert hz_dirs == {"x", "y"}
    assert hx_dirs == {"y", "z"}


def test_centre_distance_direction_always_valid_string():
    """REM-OT-1379: off-axis and z-offset parallel bore centre distances emit valid literal strings."""
    b1 = Feature(id="F001", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                 location=Vec3(x=10.0, y=10.0, z=20.0), params={"diameter": 10.0})
    b2 = Feature(id="F002", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                 location=Vec3(x=50.0, y=10.0, z=0.0), params={"diameter": 10.0})
    b3 = Feature(id="F003", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                 location=Vec3(x=40.0, y=50.0, z=20.0), params={"diameter": 10.0})
    cands = [d for d in _candidates(_geo([b1, b2, b3]), []) if d.optional == "distance"]
    assert cands
    for c in cands:
        assert isinstance(c.measure["direction"], str)
        Measure(quantity="location", what="distance", **{"direction": c.measure["direction"]})
    f12 = next(c for c in cands if set(c.feature_ids) == {"F001", "F002"})
    assert f12.measure["direction"] == "x"


def test_weld_hits_does_not_compare_leg_to_throat_and_flags_ambiguous_fallback():
    """REM-OT-1380: leg requirement never matches throat-only bead or crashes missing '(leg ' text."""
    bead_no_leg = Feature(id="F001", kind=FeatureKind.weld, axis=Vec3(x=1.0, y=0.0, z=0.0),
                          location=Vec3(x=20.0, y=10.0, z=0.0), params={"throat": 6.0, "length": 30.0})
    draft_row = _Draft(bead_no_leg, "weld", "F001 fillet weld a6 x 30 long", 6.0)
    req_leg = Requirement(feature="Fillet weld z6", nominal=6.0, plus=1.0, minus=0.0)
    assert _weld_hits(req_leg, [draft_row], set()) == []
    extra = _apply_requirements([req_leg], [draft_row], [], _geo([bead_no_leg]))
    assert len(extra) == 1 and "leg z6" in extra[0].description


def test_unit_drafts_preserves_around_and_pmi_unilateral_plus_gdt_types():
    """REM-OT-1382/1389/1390: around preserved; unilateral PMI tol kept; GDT kinds mapped cleanly."""
    # Unilateral PMI + GDT symbols
    h = Feature(id="F001", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                location=Vec3(x=30.0, y=40.0, z=20.0), params={"diameter": 10.0})
    pmis = [
        PmiAnnotation(kind="dimension", type="Size_Diameter", value=10.0, plus=0.05, minus=None, feature_ids=["F001"]),
        PmiAnnotation(kind="geometric_tolerance", type="Flatness", value=0.05, feature_ids=["F001"]),
        PmiAnnotation(kind="geometric_tolerance", type="Perpendicularity", value=0.05, datums=["A"], feature_ids=["F001"]),
    ]
    geo = _geo([h]).model_copy(update={"pmi": pmis})
    p_drafts = _pmi_drafts(geo)
    assert p_drafts[0].tol is not None and (p_drafts[0].tol.plus, p_drafts[0].tol.minus) == (0.05, 0.0)
    assert not p_drafts[0].reasons
    assert p_drafts[1].char_type == "flatness" and p_drafts[1].default_kind == "zone"
    assert p_drafts[2].char_type == "perpendicularity" and p_drafts[2].datum_refs == ["A"]

    part = PartInput(part_number="PMI-2", material="6061-T6")
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    flat = next(c for c in plan.characteristics if c.kind == "flatness")
    perp = next(c for c in plan.characteristics if c.kind == "perpendicularity")
    assert flat.gauge == "CMM" and flat.measure.quantity == "form" and flat.confidence.ready
    assert perp.gauge == "CMM" and perp.datum_refs == ["A"] and perp.confidence.ready

    # _unit_drafts with explicit around context on a flat step
    flat_step = Feature(id="F010", kind=FeatureKind.step, axis=Vec3(x=0.0, y=1.0, z=0.0),
                        location=Vec3(x=20.0, y=0.0, z=0.0), params={"flat": 1.0, "across_flats": 12.0, "length": 15.0})
    rgeo = _geo([flat_step]).model_copy(update={"is_rotational": True})
    ud = _unit_drafts([flat_step], rgeo, set(), None, around="F090")  # type: ignore[arg-type]
    assert any("around F090" in d.description for d in ud)
