"""Regression tests for draft.py W1 straggler fixes (REM-OT-0256, 0257, 0264, 0265, 0266)."""

from __future__ import annotations

import math

from mfgr.assembly import draft
from mfgr.assembly.model import (
    AsmItem,
    AsmOp,
    AssemblyDraft,
    Bom,
    BomLine,
    Consume,
    InspectionPoint,
)


def _sample_bom() -> Bom:
    return Bom(
        root="ASM-1",
        items={
            "ASM-1": AsmItem(part_number="ASM-1", description="Assembly", kind="assembly"),
            "BOLT-M5": AsmItem(part_number="BOLT-M5", description="M5 Bolt", kind="buy", unit="ea"),
            "PLATE-1": AsmItem(part_number="PLATE-1", description="Plate", kind="part", unit="ea"),
        },
        lines=[
            BomLine(id="L1", parent="ASM-1", child="BOLT-M5", qty=2.0, find=1, unit="ea"),
            BomLine(id="L2", parent="ASM-1", child="BOLT-M5", qty=2.0, find=2, unit="ea"),
            BomLine(id="L3", parent="ASM-1", child="PLATE-1", qty=1.0, find=3, unit="ea"),
        ],
    )


def test_ops_from_sequence_missing_title_non_str_refs_and_case_insensitive_qty_rem_ot_0256_0257():
    bom = _sample_bom()
    steps = [
        {"kind": "place"},  # omits title and parts completely
        {"title": "Bolt step", "parts": ["bolt-m5", 999], "qty": {"  BOLT-M5 ": 2.0}},
        {"title": "Plate step", "parts": ["plate-1"], "approach": {"PLATE-1": [0.0, 0.0, 25.0]}},
    ]
    ops, seeds, notes = draft.ops_from_sequence(bom, steps, None, {})
    assert any(o.title == "Step 1" for o in ops)
    bolt_op = next(o for o in ops if o.title == "Bolt step")
    assert sum(c.qty for c in bolt_op.consumes) == 2.0
    plate_op = next(o for o in ops if o.title == "Plate step")
    assert plate_op.approach.get("L3") == [0.0, 0.0, 25.0]
    assert any(s.get("code") == "unknown_part" and s.get("ref") == "999" for s in seeds)


def test_ops_from_sequence_rejects_bad_time_fields_and_emits_diagnostics_rem_ot_0264():
    bom = _sample_bom()
    steps = [
        {
            "title": "Bad times step",
            "parts": ["PLATE-1"],
            "fit_min_per_part": "nan",
            "fixed_min": -4.0,
            "setup_min": "not_a_number",
            "unattended_cure_min": float("inf"),
            "cure_min": -10.0,
        },
    ]
    ops, _seeds, notes = draft.ops_from_sequence(bom, steps, None, {})
    op = ops[0]
    for attr in ("fit_min_per_part", "fixed_min", "setup_min", "unattended_cure_min"):
        val = getattr(op, attr)
        assert math.isfinite(val) and val >= 0.0
    assert any("fit_min_per_part" in n for n in notes)
    assert any("fixed_min" in n for n in notes)
    assert any("setup_min" in n for n in notes)
    assert any("unattended_cure_min" in n for n in notes)
    assert any("cure_min" in n for n in notes)


def test_complete_inspection_ids_remain_stable_when_torque_point_added_rem_ot_0266():
    bom = _sample_bom()
    op = AsmOp(
        seq=10,
        title="Fasten plate",
        kind="bench",
        consumes=[Consume(line="L1", qty=2.0)],
        inspection=[InspectionPoint(id="", characteristic="Gap check", kind="dimension", method="feeler")],
    )
    d = AssemblyDraft(id="asm_test0001", root="ASM-1", ebom=bom, mbom=bom, operations=[op])
    draft.complete_inspection(d, None)
    first_id = d.operations[0].inspection[0].id
    assert first_id.startswith("IP010-")

    # Enable fastener torque point on the BOM item and re-run complete_inspection
    d.mbom.items["BOLT-M5"].torque_nm = 12.0
    draft.complete_inspection(d, None)
    ids_after = {ip.characteristic: ip.id for ip in d.operations[0].inspection}
    assert ids_after["Gap check"] == first_id
    assert len(set(ids_after.values())) == len(ids_after)


def test_path_and_locate_validate_types_and_waypoints_rem_ot_0265():
    bom = _sample_bom()
    pts, why = draft._path("not-a-dict", None)
    assert pts == [] and why

    pts2, why2 = draft._path({"path": "not-a-list"}, None)
    assert pts2 == [] and why2

    pts3, why3 = draft._path({"path": [123, [0.0, float("nan"), 0.0]]}, None)
    assert pts3 == [] and why3

    loc_notes: list[str] = []
    loc = draft._locate("not-a-dict", {}, 1, "PLATE-1", loc_notes)
    assert loc.method == "mark" and any("must be an object" in m for m in loc_notes)

    at_notes: list[str] = []
    loc2 = draft._locate({"method": "pin", "at_mm": "not-coords", "by": []}, {}, 1, "PLATE-1", at_notes)
    assert loc2.at_mm == [] and any("at_mm" in m for m in at_notes)

    # End-to-end inside ops_from_sequence must record note without raising AttributeError/TypeError
    ops, _seeds, notes = draft.ops_from_sequence(
        bom,
        [{"title": "Place", "parts": ["PLATE-1"], "place": {"PLATE-1": "bad_spec"}}],
        None,
        {},
    )
    assert len(ops) >= 1
    assert any("PLATE-1" in n or "specification" in n for n in notes)
