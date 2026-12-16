"""Wave 2 regression tests for src/mfgr/assembly/checks.py (OT-W2-ASSEMBLY-CHECKS-PY)."""

from __future__ import annotations

from mfgr.assembly import checks, example
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Clash,
    Collisions,
    Consume,
)
from mfgr.model import AssemblyGatePolicy


def _draft_basic() -> AssemblyDraft:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "ECL": AsmItem(part_number="ECL", kind="buy", description="Eclipse bracket"),
            "BLT": AsmItem(part_number="BLT", kind="buy", description="M5 hex bolt"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="ECL", find=1, qty=1.0),
            BomLine(id="L002", parent="TOP", child="BLT", find=2, qty=2.0),
        ],
    )
    return AssemblyDraft(
        id="chk1",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(seq=10, title="Fit", consumes=[Consume(line="L001", qty=1.0), Consume(line="L002", qty=2.0)])
        ],
    )


def test_check_mass_cg_guards_zero_mass_and_short_cg_rem_ot_0192_0193() -> None:
    d = _draft_basic()
    d.declared_mass_kg = 0.0
    d.rollup = {"mass": {"kg": 2.0, "cg_mm": [10.0, 20.0]}}  # short 2-component CG
    d.declared_cg_mm = (10.0, 20.0, 0.0)
    res = checks.check_mass_cg(d)
    assert res.ok is False
    assert any("must be > 0" in f for f in res.findings)
    assert any("CG vector malformed" in f for f in res.findings)


def test_trivial_fastener_requires_whole_word_and_asm10_honours_allowed_rem_ot_0195_0194() -> None:
    d = _draft_basic()
    assert checks._is_trivial_fastener(d.mbom.items["ECL"]) is False
    assert checks._is_trivial_fastener(d.mbom.items["BLT"]) is True

    d.collisions = Collisions(
        key="c1",
        tol_mm=0.2,
        step_mm=5.0,
        clashes=[
            Clash(kind="path", op=10, a="L001", b="L002", depth_mm=0.4, allowed="Approved flexible tab"),
        ],
        paths={"10": {"L001": [[0.0, 0.0, 50.0], [0.0, 0.0, 0.0]], "L002": [[0.0, 0.0, 50.0], [0.0, 0.0, 0.0]]}},
    )
    d.operations[0].paths = {
        "L001": [[0.0, 0.0, 50.0], [0.0, 0.0, 0.0]],
        "L002": [[0.0, 0.0, 50.0], [0.0, 0.0, 0.0]],
    }
    res = checks.check_paths(d)
    assert res.ok is True
    assert res.findings == []
    assert len(res.allowed) == 1


def test_release_summary_applies_live_shop_policy_rem_ot_0196() -> None:
    d = _draft_basic()
    shop = example.shop()
    d.checks = checks.run_checks(d, shop)
    shop_warn = shop.model_copy(deep=True)
    shop_warn.assembly_gates = [
        AssemblyGatePolicy(
            process_pack="default",
            gates={"ASM-09": "warn", "ASM-10": "warn", "ASM-13": "warn"},
        )
    ]
    summary = checks.release_summary(d, shop_warn)
    asm09 = next(g for g in summary["gates"] if g["id"] == "ASM-09")
    assert asm09["mode"] == "warn"
