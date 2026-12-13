"""Wave 2 regression tests for src/mfgr/assembly/draft.py Part 1 (OT-W2-ASSEMBLY-DRAFT-PY-P1)."""

from __future__ import annotations

from mfgr.assembly import draft, example, scene
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Consume,
)
from mfgr.model import WorkCenterKind


def test_asm_kinds_override_and_partner_token_boundary_rem_ot_0262_0263() -> None:
    shop = example.shop()
    shop.work_center_kinds.append(
        WorkCenterKind(id="bench", name="Custom bench", time_model="per_count", base_min=2.0, rate=6.0, setup_min=1.0)
    )
    kinds = draft.asm_kinds(shop)
    assert kinds["bench"].rate == 6.0

    wc_aeroshell = shop.work_centers[0].model_copy(
        update={"id": "wc_aeroshell", "name": "Aeroshell Cell", "facility": None}
    )
    assert draft._wc_partner_affinity(wc_aeroshell, "Aero", {"Aeroshell"}) != 0


def test_apply_times_preserves_labour_share_and_precomputes_line_boxes_rem_ot_0260_0261() -> None:
    bom = Bom(
        root="TOP",
        items={"TOP": AsmItem(part_number="TOP", kind="assembly"), "P1": AsmItem(part_number="P1", kind="part")},
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1)],
    )
    op = AsmOp(seq=10, title="Cure", kind="cure", labour_share=0.25)
    draft.apply_times(op, bom, draft.ASSEMBLY_KINDS, keep=True, explicit={"labour_share"})
    assert op.labour_share == 0.25

    d = AssemblyDraft(id="d1", root="TOP", ebom=bom, mbom=bom, operations=[AsmOp(seq=10, title="Fit", consumes=[Consume(line="L001", qty=1)])])
    draft.fill_approach(d, {})
    assert "L001" in d.operations[0].approach


def test_unassigned_consumable_empty_approach_and_seed_guards_rem_ot_0271_0258_0267_0268() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", kind="part"),
            "GLUE": AsmItem(part_number="GLUE", kind="consumable", unit="g"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1),
            BomLine(id="L002", parent="TOP", child="GLUE", find=2, qty=5.0, unit="g"),
        ],
    )
    steps = [
        {"title": "Empty vec", "parts": ["P1"], "approach": {"P1": []}},
        {"title": "Explicit mm", "parts": ["P1"], "approach": {"P1": [1.0, 0.0, 0.0]}, "approach_units": "mm"},
    ]
    ops, _seeds, _notes = draft.ops_from_sequence(bom, steps[:1], None, {})
    assert ops[0].approach == {}
    ops_mm, _, _ = draft.ops_from_sequence(bom, steps[1:2], None, {})
    assert ops_mm[0].approach["L001"] == [1.0, 0.0, 0.0]

    d = AssemblyDraft(
        id="q1",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Fit", consumes=[Consume(line="L001", qty=1)], work_center_id="WC-CUSTOM")],
    )
    qs = draft.questions(d, None, seeds=[{"code": "unclassified", "asm": "GONE", "lines": ["L999"]}])
    assert any(q.code == "unassigned_consumable" for q in qs)
    assert any(q.code == "unclassified" for q in qs)

    # assign_work_centres with shop=None preserves existing work_center_id
    draft.assign_work_centres(d, None)
    assert d.operations[0].work_center_id == "WC-CUSTOM"
    assert scene.instances(bom) is not None
