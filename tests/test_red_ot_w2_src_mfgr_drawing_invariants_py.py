"""Regression tests for Wave 2 invariants findings (REM-OT-0789..0794)."""

from __future__ import annotations

from types import SimpleNamespace

from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.invariants import check_ir
from mfgr.model import Characteristic, Confidence, DrawingDimension, InspectionPlan, Measure, SamplingRule


def _char(
    cid: str,
    desc: str,
    nom: float,
    *,
    what: str = "overall",
    plus: float = 0.1,
    minus: float = 0.1,
    unit: str = "mm",
    fids: list[str] | None = None,
) -> Characteristic:
    m = Measure.model_construct(
        quantity="size",
        what=what,
        feature_ids=list(fids or []),
        from_ref=None,
        from_face=None,
        direction=None,
        scope="individual",
        n=None,
        datums=[],
    )
    if unit not in ("mm", "deg", "kg", "ea"):
        return Characteristic.model_construct(
            id=cid,
            description=desc,
            nominal=nom,
            plus=plus,
            minus=minus,
            unit=unit,
            gauge="caliper",
            sampling=SamplingRule(kind="first_last"),
            confidence=Confidence(score=0.95, ready=True),
            measure=m,
            feature_ids=list(fids or []),
            feature_id=None,
            datum_refs=[],
            basic=[],
        )
    return Characteristic(
        id=cid,
        description=desc,
        nominal=nom,
        plus=plus,
        minus=minus,
        unit=unit,
        gauge="caliper",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
        measure=m,
    )


def test_i1_detects_duplicate_characteristic_ids():
    """REM-OT-0792: Duplicate characteristic IDs in plan.characteristics must be reported."""
    c1 = _char("C001", "Width A", 20.0)
    c2 = _char("C001", "Width B", 30.0)
    plan = InspectionPlan(part_number="INV-DUP", revision="A", characteristics=[c1, c2])
    dims = [DrawingDimension(characteristic_id="C001", view="front", text="30")]
    findings = check_ir([], plan, dims, placed=set())
    assert any(f.startswith("I1:") and "duplicate characteristic id C001" in f for f in findings), findings


def test_i1_counts_duplicate_places_with_same_view_and_text():
    """REM-OT-0794: Two printed DrawingDimension entries with same (view, text) must fail I1."""
    c1 = _char("C001", "Height", 25.0)
    plan = InspectionPlan(part_number="INV-PLC", revision="A", characteristics=[c1])
    dims = [
        DrawingDimension(characteristic_id="C001", view="front", text="25", balloon=1),
        DrawingDimension(characteristic_id="C001", view="front", text="25", balloon=1),
    ]
    findings = check_ir([], plan, dims, placed=set())
    assert any(f.startswith("I1:") and "is on 2 annotations" in f for f in findings), findings


def test_i6_enforces_unit_aware_decimals_for_inches():
    """REM-OT-0793: I6 allows 3 decimals for inch values and flags 4+ decimals."""
    c_ok = _char("C001", "Width in", 0.125, unit="in")
    c_bad = _char("C002", "Depth in", 0.1255, unit="in")
    plan = InspectionPlan(part_number="INV-IN", revision="A", characteristics=[c_ok, c_bad])
    a_ok = Ann("D1", "linear", "front", [[Val(0.125, unit="in", chars=[c_ok])]])
    a_bad = Ann("D2", "linear", "front", [[Val(0.1255, unit="in", chars=[c_bad])]])
    dims = [
        DrawingDimension(characteristic_id="C001", view="front", text="0.125", balloon=1),
        DrawingDimension(characteristic_id="C002", view="front", text="0.1255", balloon=2),
    ]
    findings = check_ir([a_ok, a_bad], plan, dims, placed={"D1", "D2"})
    i6 = [f for f in findings if f.startswith("I6:")]
    assert len(i6) == 1 and "D2" in i6[0] and "more than 3 decimals" in i6[0], findings


def test_i7_chain_handles_empty_values_and_empty_text_lines():
    """REM-OT-0789: Empty values() or empty text_lines() on chain annotations must not raise IndexError."""
    c1 = _char("C001", "Seg 1", 10.0)
    c2 = _char("C002", "Seg 2", 15.0)
    c_all = _char("C003", "Overall", 25.0)
    plan = InspectionPlan(part_number="INV-CH", revision="A", characteristics=[c1, c2, c_all])

    empty_link = Ann("D0", "linear", "front", [], side="top", omittable=True, extra_chars=[c1])

    class _BlankTextAnn(Ann):
        def text_lines(self) -> list[str]:
            return []

    l1 = _BlankTextAnn("D1", "linear", "front", [[Val(10.0, chars=[c1])]], side="top", omittable=True)
    l2 = Ann("D2", "linear", "front", [[Val(15.0, chars=[c2])]], side="top", omittable=True)
    top = Ann("D3", "linear", "front", [[Val(25.0, chars=[c_all])]], side="top", rank=2)
    dims = [
        DrawingDimension(characteristic_id="C001", view="front", text="10", balloon=1),
        DrawingDimension(characteristic_id="C002", view="front", text="15", balloon=2),
        DrawingDimension(characteristic_id="C003", view="front", text="25", balloon=3),
    ]
    findings = check_ir([empty_link, l1, l2, top], plan, dims, placed={"D0", "D1", "D2", "D3"})
    i7 = [f for f in findings if f.startswith("I7:")]
    assert i7 and "<unnamed>" in i7[0], findings


def test_i7_stock_closure_uses_identity_and_dedupes_per_inside_row():
    """REM-OT-0791: I7 stock closure uses identity checks and emits at most one finding per inside row."""
    t1 = _char("C001", "Sheet thickness A", 2.0, what="thickness")
    t2 = _char("C002", "Sheet thickness B", 2.0, what="thickness")
    o1 = _char("C003", "Overall A", 24.0, what="overall")
    o2 = _char("C004", "Overall B", 24.0, what="overall")
    inside = _char("C005", "Inside slot", 20.0, what="slot")
    plan = InspectionPlan(part_number="INV-ST", revision="A", characteristics=[t1, t2, o1, o2, inside])
    dims = [DrawingDimension(characteristic_id=c.id, view="front", text=str(c.nominal)) for c in plan.characteristics]
    findings = check_ir([], plan, dims, placed=set())
    i7_stock = [f for f in findings if f.startswith("I7:") and "C005" in f]
    assert len(i7_stock) == 1, findings


def test_i10_handles_none_params_and_non_numeric_flange():
    """REM-OT-0790: I10 bend flange check handles None params and non-numeric flange values."""
    c1 = _char("C001", "Width", 50.0)
    plan = InspectionPlan(part_number="INV-BD", revision="A", characteristics=[c1])
    dims = [DrawingDimension(characteristic_id="C001", view="front", text="50", balloon=1)]
    b_none = SimpleNamespace(id="B1", kind="bend", params=None)
    b_str = SimpleNamespace(id="B2", kind="bend", params={"flange": "varies"})
    b_numstr = SimpleNamespace(id="B3", kind="bend", params={"flange": "12.5"})
    geo = SimpleNamespace(features=[b_none, b_str, b_numstr])
    findings = check_ir([], plan, dims, placed=set(), geo=geo)
    i10 = [f for f in findings if f.startswith("I10:")]
    assert len(i10) == 2
    assert any("B2 (varies)" in f for f in i10), i10
    assert any("B3 (12.5)" in f for f in i10), i10
