"""Regression tests for OT-W2-INSPECTION-PLAN-PY-P3 (REM-OT-1384..1397)."""

from __future__ import annotations

import time

from test_routing_parts import bracket

from mfgr.inspection.plan import (
    _close_prismatic_chains,
    _DRF,
    _Draft,
    _note_orientations,
    _one_row_per_surface,
    _sheet_chain,
    _weld_joints,
    draft_plan,
    requirements_from_meta,
)
from mfgr.model import BBox, Datum, Feature, FeatureKind, PartGeometry, PartInput, Requirement, StockKind, Vec3
from mfgr.routing import draft_routing
from mfgr.routing.shop import demo_shop


def test_requirements_from_meta_rejects_missing_nominal_and_dedupes_by_nominal_unit():
    """REM-OT-1388: missing/bad nominal skipped with reason; same feature with distinct nominal stays."""
    reasons: list[str] = []
    reqs = requirements_from_meta(
        [
            {"feature": "Missing nominal", "plus": 0.1, "minus": 0.1},
            {"feature": "Valid zero GDT", "nominal": 0.0, "plus": 0.02, "minus": 0.0},
        ],
        reasons=reasons,
    )
    assert [r.feature for r in reqs] == ["Valid zero GDT"]
    assert any("missing nominal" in r for r in reasons)

    part, geo = bracket()
    part = part.model_copy(update={
        "requirements": [Requirement(feature="Bore dia", nominal=6.6, plus=0.05, minus=0.05)],
    })
    extra = [{"feature": "Bore dia", "nominal": 8.0, "plus": 0.02, "minus": 0.02}]
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()), engineer_tolerances=extra)
    bore_rows = [c for c in plan.characteristics if c.requirement == "Bore dia"]
    assert sorted(c.nominal for c in bore_rows) == [6.6, 8.0]


def test_note_orientations_exhaustion_never_overflows_past_z():
    """REM-OT-1387: exhausted datum alphabet flags orientation note without emitting '[' datum."""
    hole = Feature(id="F001", kind=FeatureKind.through_hole, axis=Vec3(x=0.0, y=0.0, z=1.0),
                   location=Vec3(x=20.0, y=20.0, z=20.0), params={"diameter": 10.0})
    used = list("ABCDEFGHJKLMNPRSTUVWXYZ")
    drf = _DRF(datums=[Datum(letter=c, kind="plane", source="engineer") for c in used],
               origin=(0.0, 0.0, 0.0), letters=list(used), feature_of={}, reasons=[])
    d_req = _Draft(hole, "hole_diameter", "F001 hole dia 10", 10.0, requirement="Tube bore")
    part = PartInput(part_number="NO-1", notes=["Seat perpendicular to tube bore within 0.05"])
    rows = _note_orientations(part, [d_req], drf)
    assert len(rows) == 1 and not rows[0].datum_refs
    assert any("exhausted" in r for r in rows[0].reasons)
    assert all(d.letter != "[" for d in drf.datums)


def test_weld_joints_guards_invalid_params_and_combinatorial_chain_fast():
    """REM-OT-1384/1385: malformed toe_face skipped safely; diamond chains memoize cleanly."""
    w1 = Feature.model_construct(id="F001", kind=FeatureKind.weld, location=Vec3(x=10.0, y=0.0, z=0.0),
                                 params={"toe_face_x": "bad", "length": 20.0})
    w2 = Feature.model_construct(id="F002", kind=FeatureKind.weld, location=Vec3(x=20.0, y=0.0, z=0.0),
                                 params={"toe_face_x": 15.0, "length": 20.0})
    d1 = _Draft(w1, "weld", "F001 fillet weld a4 x 20 long", 4.0, feature_ids=["F001"])
    d2 = _Draft(w2, "weld", "F002 fillet weld a4 x 20 long", 4.0, feature_ids=["F002"])
    assert len(_weld_joints([d1, d2])) == 2

    # Diamond chain with 14 stages leading to a dead end (no match to 100) must finish quickly
    geo = PartGeometry(
        source_file="chain.step", bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=20.0, z=20.0)),
        volume_mm3=1000.0, surface_area_mm2=100.0, face_count=6, is_rotational=False, is_sheet_metal=False,
        stock=StockKind.bar_rect, stock_size_mm=(100.0, 20.0, 20.0), removed_volume_mm3=0.0, features=[],
    )
    drf = _DRF(datums=[], origin=(0.0, 0.0, 0.0), letters=[], feature_of={}, reasons=[])
    drafts = [_Draft(None, "outside_size", "Overall size Z 100.00", 100.0,
                     measure={"quantity": "size", "what": "overall", "direction": "z"})]
    for stage in range(12):
        for branch in range(2):
            fid = f"F{stage * 2 + branch + 10}"
            f = Feature(id=fid, kind=FeatureKind.step, axis=Vec3(x=1.0, y=0.0, z=0.0),
                        location=Vec3(x=10.0, y=10.0, z=float(stage * 5)),
                        params={"height": 5.0, "wall_lo": float(stage * 5), "wall_hi": float((stage + 1) * 5)})
            drafts.append(_Draft(f, "height", f"step height Z {fid}", 5.0,
                                 measure={"quantity": "size", "what": "width", "direction": "z"}))
    t0 = time.perf_counter()
    _close_prismatic_chains(drafts, geo, drf, PartInput(part_number="CH-1"))
    assert time.perf_counter() - t0 < 0.5


def test_identity_removal_critical_false_override_deg_gauge_and_pm_ready_false():
    """REM-OT-1386/1392/1397/1394: id() removal, explicit critical=False, deg gauge, PM_LOCATION ready=False."""
    d_dup1 = _Draft(None, "outside_size", "Overall size X 100.00", 100.0)
    d_dup2 = _Draft(None, "outside_size", "Overall size X 100.00", 100.0)
    geo_s = PartGeometry(
        source_file="s.step", bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=20.0, z=2.0)),
        volume_mm3=4000.0, surface_area_mm2=4000.0, face_count=6, is_rotational=False, is_sheet_metal=True,
        sheet_thickness_mm=2.0, stock=StockKind.sheet, stock_size_mm=(100.0, 20.0, 2.0), removed_volume_mm3=0.0,
        features=[],
    )
    assert len(_sheet_chain([d_dup1, d_dup2], geo_s)) == 2

    td = Feature(id="F001", kind=FeatureKind.turned_diameter, params={"diameter": 40.0})
    ov = _Draft(None, "outside_diameter", "Overall dia 40.00", 40.0)
    td_row = _Draft(td, "outside_diameter", "F001 dia 40.00", 40.0, feature_ids=["F001"])
    res = _one_row_per_surface([ov, td_row])
    assert len(res) == 1 and res[0] is td_row

    part, geo = bracket()
    # Explicit critical=False clears tight-band critical calculation; angle requirement in deg gets protractor
    part = part.model_copy(update={
        "requirements": [
            Requirement(feature="Pocket depth", nominal=8.0, plus=0.01, minus=0.01, critical=False),
            Requirement(feature="Edge angle", nominal=45.0, plus=1.0, minus=1.0, unit="deg"),
        ],
    })
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    pdep = next(c for c in plan.characteristics if c.requirement == "Pocket depth")
    assert pdep.critical is False
    ang = next(c for c in plan.characteristics if c.requirement == "Edge angle")
    assert ang.unit == "deg" and ang.gauge == "protractor"

    # Undatumed PM_LOCATION rows stay not-ready even after PM_LOCATION string is stripped from reasons
    pm_rows = [c for c in plan.characteristics if c.feature_id == "F002" and c.kind == "position"]
    assert pm_rows
    for row in pm_rows:
        assert not row.confidence.ready and row.confidence.score == 0.2
        assert row.confidence.estimates.get("needs_confirmation") == 1.0
