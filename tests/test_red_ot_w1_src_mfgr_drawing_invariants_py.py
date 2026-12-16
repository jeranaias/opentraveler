"""Regression tests for REM-OT-0788 and REM-OT-0787 in src/mfgr/drawing/invariants.py."""

from __future__ import annotations

import numpy as np

from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.gdt import Fcf
from mfgr.drawing.invariants import check_ir
from mfgr.model import (
    Characteristic,
    Confidence,
    Datum,
    InspectionPlan,
    Measure,
    SamplingRule,
    Vec3,
)


def _char(
    cid: str,
    desc: str,
    nom: float,
    *,
    what: str = "overall",
    direction=None,
) -> Characteristic:
    m = Measure.model_construct(
        quantity="size",
        what=what,
        feature_ids=[],
        from_ref=None,
        from_face=None,
        direction=direction,
        scope="individual",
        n=None,
        datums=[],
    )
    return Characteristic(
        id=cid,
        description=desc,
        nominal=nom,
        plus=0.1,
        minus=0.1,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
        measure=m,
    )


def test_i5_scans_only_delimited_datum_letters_not_prose():
    """REM-OT-0788: Fcf.datums carrying prose words ('DATUM A', 'REF A|B') must not flag D/T/U/M/R/E/F."""
    c1 = _char("C001", "Flatness", 0.0)
    plan = InspectionPlan(
        part_number="INV-1",
        revision="A",
        datums=[
            Datum(letter="A", kind="plane", source="engineer"),
            Datum(letter="B", kind="plane", source="engineer"),
            Datum(letter="C", kind="plane", source="engineer"),
        ],
        characteristics=[c1],
    )
    a1 = Ann("G1", "callout", "front", [[Fcf(0.0, unit="gdt", sym="⟂", tol=0.05, datums="DATUM A", chars=[c1])]])
    a2 = Ann("G2", "callout", "front", [[Fcf(0.0, unit="gdt", sym="⌖", tol=0.1, datums="REF A │ B-C")]])
    a3 = Ann("G3", "callout", "front", [[Fcf(0.0, unit="gdt", sym="⌖", tol=0.1, datums="AⓂ │ B")]])
    dims = [type("Dim", (), {"characteristic_id": "C001", "view": "front", "text": "0.05"})()]

    findings = check_ir([a1, a2, a3], plan, dims, placed={"G1", "G2", "G3"})
    assert not any(f.startswith("I5:") for f in findings), findings

    # Genuine missing datum in prose still fails I5
    a_bad = Ann("G4", "callout", "front", [[Fcf(0.0, unit="gdt", sym="⟂", tol=0.05, datums="DATUM Z")]])
    findings_bad = check_ir([a1, a_bad], plan, dims, placed={"G1", "G4"})
    assert any(f.startswith("I5:") and "datum Z" in f for f in findings_bad), findings_bad


def test_i9_handles_unhashable_measure_direction_vectors():
    """REM-OT-0787: numpy array, Vec3, or unhashable direction on Measure must not crash I9."""
    c_np_x = _char("C001", "Overall X", 100.0, direction=np.array([1.0, 0.0, 0.0]))
    c_vec_y = _char("C002", "Overall Y", 100.0, direction=Vec3(x=0.0, y=1.0, z=0.0))
    c_dict = _char("C003", "Overall Z", 50.0, direction={"axis": "z"})
    plan = InspectionPlan(part_number="INV-2", revision="A", characteristics=[c_np_x, c_vec_y, c_dict])
    dims = [
        type("Dim", (), {"characteristic_id": "C001", "view": "front", "text": "100"})(),
        type("Dim", (), {"characteristic_id": "C002", "view": "front", "text": "100"})(),
        type("Dim", (), {"characteristic_id": "C003", "view": "front", "text": "50"})(),
    ]
    findings = check_ir([Ann("D1", "linear", "front", [[Val(100.0, chars=[c_np_x])]])], plan, dims, placed={"D1"})
    assert not any(f.startswith("I9:") for f in findings), findings

    # Duplicate direction represented as ndarray vs tuple still triggers I9
    c_dup = _char("C004", "Overall X dup", 100.0, direction=(1.0, 0.0, 0.0))
    plan_dup = InspectionPlan(part_number="INV-2", revision="A", characteristics=[c_np_x, c_dup])
    dims_dup = dims[:1] + [type("Dim", (), {"characteristic_id": "C004", "view": "front", "text": "100"})()]
    assert any(f.startswith("I9:") for f in check_ir([], plan_dup, dims_dup))
