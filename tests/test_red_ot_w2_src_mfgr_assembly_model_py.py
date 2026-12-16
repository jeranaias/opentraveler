"""Wave 2 regression tests for src/mfgr/assembly/model.py (OT-W2-ASSEMBLY-MODEL-PY)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mfgr.assembly.bom_io import BomError
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Consume,
    Suggestion,
    approval_hash,
    mat4_apply,
    mat4_identity,
    mat4_mul,
)


def _base_bom() -> Bom:
    return Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", kind="part"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1.0)],
    )


def test_placement_and_box_mm_validation_rem_ot_0378() -> None:
    with pytest.raises(ValidationError):
        AsmItem(part_number="P1", placement=[1.0, 2.0, 3.0])
    with pytest.raises(ValidationError):
        BomLine(id="L001", parent="TOP", child="P1", find=1, placement=[1.0] * 15 + [float("nan")])
    with pytest.raises(ValidationError):
        AsmItem(part_number="F1", kind="fixture", box_mm=(10.0, 0.0, 5.0))
    with pytest.raises(ValidationError):
        AsmItem(part_number="F1", kind="fixture", cg_mm=(0.0, float("inf"), 0.0))

    with pytest.raises(ValueError, match="16"):
        mat4_apply([1.0, 2.0], (0.0, 0.0, 0.0))
    with pytest.raises(ValueError, match="16"):
        mat4_mul(mat4_identity(), [1.0, 0.0])


def test_owner_climbs_phantom_parent_deterministically_rem_ot_0381() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "SUB": AsmItem(part_number="SUB", kind="assembly"),
            "PH": AsmItem(part_number="PH", kind="assembly"),
            "BRKT": AsmItem(part_number="BRKT", kind="part"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="SUB", find=1, qty=1.0, phantom=False),
            # Non-phantom parent first, phantom parent second — owner must follow phantom parent!
            BomLine(id="L002", parent="SUB", child="PH", find=2, qty=1.0, phantom=False),
            BomLine(id="L003", parent="TOP", child="PH", find=3, qty=1.0, phantom=True),
            BomLine(id="L004", parent="PH", child="BRKT", find=1, qty=1.0),
        ],
    )
    assert bom.owner(bom.line("L004")) == "TOP"


def test_units_memoizes_deep_diamond_and_raises_on_cycle_rem_ot_0379() -> None:
    items = {"N0": AsmItem(part_number="N0", kind="assembly")}
    lines: list[BomLine] = []
    lid = 1
    for level in range(1, 22):
        pn = f"N{level}"
        items[pn] = AsmItem(part_number=pn, kind="assembly" if level < 21 else "part")
        lines.append(BomLine(id=f"L{lid:03d}", parent=f"N{level - 1}", child=pn, find=1, qty=1.0))
        lid += 1
        if level >= 2:
            lines.append(BomLine(id=f"L{lid:03d}", parent=f"N{level - 1}", child=pn, find=2, qty=1.0))
            lid += 1
    diamond_bom = Bom(root="N0", items=items, lines=lines)
    # 2^20 paths in naive unmemoized recursion; memoized finishes instantly
    assert diamond_bom.units("N21") == float(2**20)

    cyc_bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "A": AsmItem(part_number="A", kind="assembly"),
            "B": AsmItem(part_number="B", kind="assembly"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="A", find=1, qty=1.0),
            BomLine(id="L002", parent="A", child="B", find=1, qty=1.0),
            BomLine(id="L003", parent="B", child="A", find=1, qty=1.0),
        ],
    )
    with pytest.raises(BomError, match="cycle"):
        cyc_bom.units("A")


def test_next_line_id_never_recycles_deleted_ids_rem_ot_0383() -> None:
    bom = _base_bom()
    l2 = bom.next_line_id()
    assert l2 == "L002"
    bom.lines.append(BomLine(id=l2, parent="TOP", child="P1", find=2, qty=1.0))
    bom.lines.pop()  # deleted L002
    reloaded = Bom.model_validate_json(bom.model_dump_json())
    assert reloaded.next_line_id() == "L003"


def test_asm_op_paths_and_draft_tolerances_enforced_rem_ot_0382() -> None:
    with pytest.raises(ValidationError):
        AsmOp(seq=10, title="Insert", paths={"L001": [[0.0, 0.0, 50.0]]})
    with pytest.raises(ValidationError):
        AsmOp(seq=10, title="Insert", paths={"L001": []})

    ok_op = AsmOp(seq=10, title="Insert", paths={"L001": [[0.0, 0.0, 50.0], [0.0, 0.0, 0.0]]})
    assert ok_op.paths["L001"][-1] == [0.0, 0.0, 0.0]

    bom = _base_bom()
    with pytest.raises(ValidationError):
        AssemblyDraft(id="d1", root="TOP", ebom=bom, mbom=bom, tolerances={"path_step_mm": -1.0})
    with pytest.raises(ValidationError):
        AssemblyDraft(id="d1", root="TOP", ebom=bom, mbom=bom, tolerances={"unknown_tol": 1.0})
    # Zero path_clearance_mm remains valid
    d_ok = AssemblyDraft(
        id="d1",
        root="TOP",
        ebom=bom,
        mbom=bom,
        tolerances={"interference_mm": 0.2, "path_step_mm": 5.0, "path_clearance_mm": 0.0},
    )
    assert d_ok.tolerances["path_clearance_mm"] == 0.0


def test_parts_count_uses_item_and_line_units_rem_ot_0380() -> None:
    bom_pair = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "BRKT": AsmItem(part_number="BRKT", kind="part", unit="pair"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="BRKT", find=1, qty=3.0, unit="pair")],
    )
    op = AsmOp(seq=10, title="Fit", consumes=[Consume(line="L001", qty=3.0)])
    assert op.parts_count(bom_pair) == pytest.approx(6.0)

    bom_bad = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "BAR": AsmItem(part_number="BAR", kind="part", unit="kg"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="BAR", find=1, qty=2.5, unit="kg")],
    )
    with pytest.raises(BomError):
        op.parts_count(bom_bad)


def test_approval_hash_ignores_suggestion_workflow_fields_rem_ot_0377() -> None:
    bom = _base_bom()
    d = AssemblyDraft(
        id="d1",
        root="TOP",
        ebom=bom,
        mbom=bom,
        suggestions=[
            Suggestion(
                id="sug:1",
                kind="orientation",
                op=10,
                summary="Upright",
                value={"orientation": "upright"},
                status="suggested",
            )
        ],
    )
    h1 = approval_hash(d)
    d.suggestions[0].status = "confirmed"
    d.suggestions[0].confirmed_by = "Jane Doe"
    d.suggestions[0].confirmed_at = "2026-01-01T00:00:00Z"
    assert approval_hash(d) == h1
