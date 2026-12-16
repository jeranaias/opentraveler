"""Regression tests for src/mfgr/assembly/checks.py (REM-OT-0189, REM-OT-0190, REM-OT-0191)."""

from __future__ import annotations

from mfgr.assembly import checks, example
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Consume,
    GateWaiver,
)


def _draft_with_missing_consume() -> AssemblyDraft:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "P1": AsmItem(part_number="P1", kind="part", description="Part 1"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1)],
    )
    return AssemblyDraft(
        id="asm_chk",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Empty op", kind="bench", consumes=[])],
    )


def test_bom_gates_not_waivable_rem_ot_0189() -> None:
    for gate in ("ASM-01", "ASM-02", "ASM-03"):
        assert gate in checks.NON_WAIVABLE_GATES
        assert gate not in checks.WAIVABLE_GATES

    d = _draft_with_missing_consume()
    d.waivers = [
        GateWaiver(
            id="W001",
            gate="ASM-01",
            reason="Attempt to waive mandatory BOM accounting gate",
            by="j.engineer",
            role="Lead ME",
            at="2026-01-01T00:00:00Z",
        )
    ]
    res = checks.run_checks(d, example.shop())
    d.checks = res
    asm01 = next(c for c in res if c.id == "ASM-01")
    assert asm01.ok is False
    assert asm01.waived is False
    assert asm01.waivers == []
    assert any(c.id == "ASM-01" for c in checks.blocking(d))


GEOMETRIC_GATES = {"ASM-09", "ASM-10", "ASM-13"}


def test_bom_only_assembly_releases_with_a_warning_on_the_geometric_gates() -> None:
    """No item has a mesh: interference, paths and feasibility have nothing to check, so they
    warn (shown, not blocking) instead of refusing the release."""
    d = _draft_with_missing_consume()
    d.operations = [AsmOp(seq=10, title="Fit", kind="bench", consumes=[Consume(line="L001", qty=1)])]
    for c in (checks.check_interference(d), checks.check_paths(d), checks.check_feasibility(d)):
        assert c.ok is False and c.severity == "minor", c
        assert any("BOM-only" in f for f in c.findings), c.findings

    d.checks = checks.run_checks(d, example.shop())
    assert not GEOMETRIC_GATES & {c.id for c in checks.blocking(d)}
    gates = {g["id"]: g["status"] for g in checks.release_summary(d, example.shop())["gates"]}
    assert all(gates[g] == "warn" for g in GEOMETRIC_GATES), gates


def test_absent_collisions_and_feasibility_fail_closed_when_meshes_exist_rem_ot_0191() -> None:
    """An assembly that has meshes but was never run still blocks: a missing run is not a pass."""
    d = _draft_with_missing_consume()
    d.mbom.items["P1"].mesh = "p1.glb"
    d.operations = [AsmOp(seq=10, title="Fit", kind="bench", consumes=[Consume(line="L001", qty=1)])]
    for c in (checks.check_interference(d), checks.check_paths(d), checks.check_feasibility(d)):
        assert c.ok is False and c.severity == "major", c

    d.checks = checks.run_checks(d, example.shop())
    assert GEOMETRIC_GATES <= {c.id for c in checks.blocking(d)}


def test_waivers_reject_unqualified_or_empty_reason_rem_ot_0190() -> None:
    d = _draft_with_missing_consume()
    d.operations = [AsmOp(seq=10, title="Fit", kind="bench", consumes=[Consume(line="L001", qty=1)])]
    anon_w = GateWaiver.model_construct(
        id="W001",
        gate="ASM-11",
        ref="op:10:L001",
        op=10,
        op_seq=10,
        part_ref="L001",
        reason="Temporary manual fixture offset",
        by="anonymous",
        at="2026-01-01T00:00:00Z",
    )
    blank_reason_w = GateWaiver(
        id="W002",
        gate="ASM-11",
        ref="op:10:L001",
        op=10,
        op_seq=10,
        part_ref="L001",
        reason="   ",
        by="j.engineer",
        at="2026-01-01T00:00:00Z",
    )
    placeholder_w = GateWaiver(
        id="W003",
        gate="ASM-11",
        ref="op:10:L001",
        op=10,
        op_seq=10,
        part_ref="L001",
        reason="ok",
        by="j.engineer",
        at="2026-01-01T00:00:00Z",
    )
    d.waivers = [anon_w, blank_reason_w, placeholder_w]
    res = checks.run_checks(d, example.shop())
    d.checks = res
    asm11 = next(c for c in res if c.id == "ASM-11")
    assert asm11.ok is False
    assert asm11.waived is False
    assert asm11.waivers == []
    assert not checks.waiver_covers_question(d, "path_blocked", "op:10:L001", example.shop())
    assert checks.waivers_for_op(d, 10) == []
