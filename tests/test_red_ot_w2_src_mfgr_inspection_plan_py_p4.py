"""Regression tests for OT-W2-INSPECTION-PLAN-PY-P4 (REM-OT-1391..1398)."""

from __future__ import annotations

from test_routing_parts import bracket

from mfgr.inspection.plan import _flag_datum_rows, _link_routing, coverage_gaps, draft_plan
from mfgr.model import (
    Characteristic,
    Confidence,
    Datum,
    Feature,
    FeatureKind,
    Operation,
    Requirement,
    Routing,
    SamplingRule,
    Vec3,
)
from mfgr.routing import draft_routing
from mfgr.routing.shop import demo_shop


def test_unrecognised_reason_never_suppressed_by_existing_reasons():
    """REM-OT-1396: unrecognised-opening flag is preserved alongside other reasons."""
    part, geo = bracket()
    odd_slot = Feature(id="F090", kind=FeatureKind.slot, axis=Vec3(x=0.0, y=0.0, z=1.0),
                       location=Vec3(x=20.0, y=20.0, z=20.0),
                       params={"width": 6.0, "length": 12.0, "depth": 5.0, "unrecognised": 1.0})
    geo = geo.model_copy(update={"features": list(geo.features) + [odd_slot]})
    # Empty routing guarantees routing-missing reasons already exist on every row
    plan = draft_plan(part, geo, Routing(part_number=part.part_number, revision="A", operations=[]))
    slot_rows = [c for c in plan.characteristics if c.feature_id == "F090"]
    assert slot_rows
    assert any("shape the geometry does not recognise" in r for c in slot_rows for r in c.confidence.reasons)


def test_flag_datum_rows_never_falls_back_when_named_size_mismatches():
    """REM-OT-1391: datum naming 25.0 never stamps unrelated 40.0 diameter row."""
    c40 = Characteristic(
        id="C001", feature_id="F010", description="F010 hole dia 40.00", nominal=40.0,
        plus=0.1, minus=0.1, gauge="bore gauge", sampling=SamplingRule(kind="first_last"),
        kind="hole_diameter", confidence=Confidence(score=0.95, ready=True),
    )
    dat = Datum(letter="B", kind="axis", feature_id="F010", source="engineer", note="print: 25 H7 bore")
    unmatched: list[str] = []
    _flag_datum_rows([c40], [dat], unmatched=unmatched)
    assert c40.datum is None
    assert len(unmatched) == 1 and "25" in unmatched[0]

    c_unnamed = c40.model_copy(update={"datum": None})
    dat_no_val = Datum(letter="C", kind="axis", feature_id="F010", source="engineer", note="print: main bore")
    _flag_datum_rows([c_unnamed], [dat_no_val])
    assert c_unnamed.datum == "C"


def test_link_routing_ignores_stale_operation_seq_and_coverage_handles_rounded_limits():
    """REM-OT-1395/1398/1393: stale op seq skipped safely; band matches rounded limits and 4dp coverage_gaps."""
    c_stale = Characteristic(
        id="C001", feature_id="F002", feature_ids=["F002"], description="F002 hole dia 6.60",
        nominal=6.6, plus=0.05, minus=0.05, gauge="pin gauge", sampling=SamplingRule(kind="first_last"),
        operation_seq=999, confidence=Confidence(score=0.95, ready=True),
    )
    routing = Routing(
        part_number="LR-1", revision="A",
        operations=[Operation(
            seq=10, work_center_id="CMM-01", process_id="INSP", description="Check F002",
            setup_min=5.0, run_min_per_part=1.0, machine_min_per_part=1.0, feature_ids=["F002"],
            confidence=Confidence(score=0.95, ready=True),
        )],
    )
    _link_routing(routing, [c_stale])
    assert routing.operations[0].inspection_characteristic_ids == ["C001"]

    part, geo = bracket()
    part = part.model_copy(update={
        "requirements": [Requirement(feature="Pocket width", nominal=20.0, plus=0.01234, minus=0.01234)],
    })
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    pw = next(c for c in plan.characteristics if c.requirement == "Pocket width")
    assert (pw.plus, pw.minus) == (0.0123, 0.0123)
    assert pw.confidence.estimates["band"] == round(pw.plus + pw.minus, 4)
    assert coverage_gaps(geo, plan, part) == []
