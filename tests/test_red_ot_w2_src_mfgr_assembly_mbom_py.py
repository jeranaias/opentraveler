"""Regression tests for ``src/mfgr/assembly/mbom.py`` (Wave 2)."""

from __future__ import annotations

import pytest

from mfgr.assembly import mbom
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume


def _make_draft() -> AssemblyDraft:
    root = AsmItem(part_number="ROOT", revision="B", kind="assembly", family="assembly")
    sub = AsmItem(part_number="SUB-1", revision="B", kind="assembly", family="assembly")
    p1 = AsmItem(part_number="PN-1", kind="part", description="Plate", mass_kg=1.5)
    p2 = AsmItem(part_number="PN-2", kind="part", description="Bracket", mass_kg=0.5)
    bom = Bom(
        root="ROOT",
        items={"ROOT": root, "SUB-1": sub, "PN-1": p1, "PN-2": p2},
        lines=[
            BomLine(id="L001", parent="ROOT", child="SUB-1", find=1, qty=1.0),
            BomLine(id="L002", parent="ROOT", child="PN-1", find=2, qty=1.0),
            BomLine(id="L003", parent="SUB-1", child="PN-2", find=1, qty=2.0),
        ],
    )
    ops = [
        AsmOp(
            seq=10,
            title="Sub build",
            kind="bench",
            consumes=[Consume(line="L003", qty=2.0)],
        ),
        AsmOp(
            seq=20,
            title="Final assemble",
            kind="bench",
            consumes=[Consume(line="L001", qty=1.0), Consume(line="L002", qty=1.0)],
            approach={"L001": [0.0, 0.0, 50.0]},
            works_on=["L002"],
        ),
        AsmOp(
            seq=30,
            title="Touchup",
            kind="bench",
            works_on=["L001"],
            approach={"L002": [0.0, 0.0, 10.0]},
        ),
    ]
    return AssemblyDraft(
        id="ASM-MBOM",
        root="ROOT",
        ebom=bom,
        mbom=bom.model_copy(deep=True),
        operations=ops,
    )


def test_drop_consumption_reports_ops_with_only_approach_or_works_on() -> None:
    d = _make_draft()
    hit_l1 = mbom._drop_consumption(d, "L001")
    assert hit_l1 == [20, 30]
    assert "L001" not in d.operations[2].works_on

    hit_l2 = mbom._drop_consumption(d, "L002")
    assert hit_l2 == [20, 30]
    assert "L002" not in d.operations[2].approach


def test_regroup_rejects_empty_none_mixed_or_missing_parent() -> None:
    d = _make_draft()
    with pytest.raises(mbom.MbomError, match="at least one line"):
        mbom.regroup(d, [], "SUB-NEW", "New", "eng", "t", "reason")

    # Mixed parents -> MbomError
    with pytest.raises(mbom.MbomError, match="share one parent"):
        mbom.regroup(d, ["L002", "L003"], "SUB-NEW", "New", "eng", "t", "reason")

    # Missing parent item -> MbomError (not KeyError)
    d.mbom.lines.append(BomLine(id="L099", parent="GHOST", child="PN-1", find=1, qty=1.0))
    with pytest.raises(mbom.MbomError, match="not an assembly"):
        mbom.regroup(d, ["L099"], "SUB-NEW", "New", "eng", "t", "reason")

    # None parent via model_construct -> MbomError (not TypeError in sorted)
    bad = BomLine.model_construct(id="L100", parent=None, child="PN-1", find=1, qty=1.0, unit="ea")
    d.mbom.lines.append(bad)
    with pytest.raises(mbom.MbomError, match="valid parent"):
        mbom.regroup(d, ["L100"], "SUB-NEW", "New", "eng", "t", "reason")


def test_set_phantom_records_ops_and_restores_on_unphantom() -> None:
    d = _make_draft()
    ch_on = mbom.set_phantom(d, "L001", True, "eng", "t1", "flatten sub-assembly")
    assert ch_on.after["ops_updated"] == [20, 30]
    assert all(c.line != "L001" for c in d.operations[1].consumes)
    assert "L001" not in d.operations[1].approach
    assert "L001" not in d.operations[2].works_on

    ch_off = mbom.set_phantom(d, "L001", False, "eng", "t2", "build sub-assembly separately")
    assert ch_off.after["ops_restored"] == [20, 30]
    assert any(c.line == "L001" and c.qty == 1.0 for c in d.operations[1].consumes)
    assert d.operations[1].approach["L001"] == [0.0, 0.0, 50.0]
    assert "L001" in d.operations[2].works_on


def test_remove_line_blocks_parent_with_children_even_if_shared_and_validates_bom() -> None:
    d = _make_draft()
    # Add a second parent line pointing to SUB-1 so len(parents_of("SUB-1")) == 2
    sub2 = AsmItem(part_number="SUB-2", kind="assembly", family="assembly")
    d.mbom.items["SUB-2"] = sub2
    d.mbom.lines.append(BomLine(id="L004", parent="ROOT", child="SUB-2", find=3, qty=1.0))
    d.mbom.lines.append(BomLine(id="L005", parent="SUB-2", child="SUB-1", find=1, qty=1.0))

    with pytest.raises(mbom.MbomError, match="has children"):
        mbom.remove_line(d, "L001", "eng", "t", "trying to remove shared sub-assembly")


def test_move_line_rollback_restores_parent_and_find() -> None:
    d = _make_draft()
    # Add SUB-2 under ROOT and under SUB-1 so moving L001 (ROOT->SUB-1) under SUB-2 creates a cycle reachable from ROOT.
    d.mbom.items["SUB-2"] = AsmItem(part_number="SUB-2", kind="assembly", family="assembly")
    d.mbom.lines.append(BomLine(id="L004", parent="ROOT", child="SUB-2", find=3, qty=1.0))
    d.mbom.lines.append(BomLine(id="L005", parent="SUB-1", child="SUB-2", find=2, qty=1.0))

    ln = d.mbom.line("L001")
    assert ln is not None
    orig_parent, orig_find = ln.parent, ln.find

    with pytest.raises(mbom.MbomError, match="loops"):
        mbom.move_line(d, "L001", "SUB-2", "eng", "t", "bad cyclic move")

    assert ln.parent == orig_parent
    assert ln.find == orig_find
    assert d.changes == []


def test_diff_reports_item_edits_removed_items_and_all_added_item_kinds() -> None:
    d = _make_draft()
    mbom.edit_item(d, "PN-1", {"mass_kg": 2.25, "supplier": "Acme"}, "eng", "t1", "updated vendor weight")
    mbom.add_line(
        d, "ROOT",
        AsmItem(part_number="PN-NEW", kind="part", description="New gusset"),
        qty=2.0, unit="ea", by="eng", at="t2", reason="added stiffener",
    )
    mbom.remove_line(d, "L003", "eng", "t3", "no longer needed")
    d.mbom.items.pop("PN-2")

    rows = mbom.diff(d)
    edited = next(r for r in rows if r.get("change") == "item" and r.get("part_number") == "PN-1")
    assert edited["fields"]["mass_kg"] == {"ebom": 1.5, "mbom": 2.25}
    assert edited["fields"]["supplier"] == {"ebom": None, "mbom": "Acme"}
    assert edited["reason"] == "updated vendor weight"

    added = next(r for r in rows if r.get("change") == "item" and r.get("part_number") == "PN-NEW")
    assert added["kind"] == "part"
    assert added["reason"] == "added stiffener"

    removed = next(r for r in rows if r.get("change") == "item_removed" and r.get("part_number") == "PN-2")
    assert removed["kind"] == "part"
