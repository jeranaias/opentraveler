"""Regression tests for ``src/mfgr/assembly/rollup.py`` (Wave 2)."""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.assembly import rollup as rollup_mod
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume
from mfgr.model import ShopConfig, WorkCenter


def _shop(shift_hours: float | None = None) -> ShopConfig:
    phys = {"hours_per_day": shift_hours} if shift_hours is not None else None
    return ShopConfig(
        name="Shift Shop",
        work_centers=[
            WorkCenter(
                id="WC-1",
                name="Bench 1",
                process_id="P-BENCH",
                process_name="Bench",
                kind="bench",
                max_envelope_mm=(1000.0, 1000.0, 1000.0),
                labor_rate_per_hr=60.0,
                machine_rate_per_hr=0.0,
                default_setup_min=0.0,
                physics=phys,
            )
        ],
        materials=[],
    )


def _draft() -> AssemblyDraft:
    bom = Bom(
        root="ASM",
        items={
            "ASM": AsmItem(part_number="ASM", kind="assembly"),
            "GLUE": AsmItem(
                part_number="GLUE",
                kind="consumable",
                unit="g",
                consumable_basis="weight",
                unit_cost=0.5,
            ),
            "PART": AsmItem(
                part_number="PART",
                kind="part",
                mass_kg=1.0,
                unit="ea",
                unit_cost=10.0,
                lead_days=3.0,
            ),
        },
        lines=[
            BomLine(id="L001", parent="ASM", child="PART", find=1, qty=1.0, unit="ea"),
            BomLine(id="L002", parent="ASM", child="GLUE", find=2, qty=2.0, unit="kg"),
        ],
    )
    ops = [
        AsmOp(
            seq=10,
            title="Assemble",
            kind="bench",
            work_center_id="WC-1",
            consumes=[Consume(line="L001", qty=1.0), Consume(line="L002", qty=2.0)],
            fixed_min=600.0,  # 10 hours
        ),
        AsmOp(
            seq=20,
            title="Unmapped QC",
            kind="inspect",
            work_center_id="MISSING-WC",
            fixed_min=30.0,
        ),
    ]
    return AssemblyDraft(id="ASM-R", root="ASM", ebom=bom, mbom=bom.model_copy(deep=True), operations=ops)


def test_rollup_uses_work_center_shift_length_and_falls_back_when_absent() -> None:
    d = _draft()
    r_10h = rollup_mod.rollup(d, _shop(shift_hours=10.0), {})
    assert r_10h["lead"]["hours_per_day"] == pytest.approx(10.0)
    # 10.5 build hours / 10h shift = 1.05 days + 3.0 material days = 4.05
    assert r_10h["lead"]["total_days"] == pytest.approx(4.05)

    r_none = rollup_mod.rollup(d, None, {})
    assert r_none["lead"]["hours_per_day"] == pytest.approx(8.0)


def test_rollup_flags_unpriced_work_centers() -> None:
    d = _draft()
    r = rollup_mod.rollup(d, _shop(), {})
    assert r["cost"]["unpriced_work_centers"] == ["MISSING-WC"]


def test_rollup_bidirectional_unit_conversion_and_unknown_unit_error() -> None:
    d = _draft()
    r = rollup_mod.rollup(d, _shop(), {})
    # GLUE is 0.5 per g, line uses 2.0 kg -> 2000 g * 0.5 = 1000.0
    assert r["cost"]["consumables"] == pytest.approx(1000.0)

    bad = _draft()
    bad.mbom.items["GLUE"].unit = "m"
    with pytest.raises(ValueError, match="cannot convert"):
        rollup_mod.rollup(bad, _shop(), {})


def test_rollup_critical_path_handles_cyclic_boms_without_stale_memo() -> None:
    bom = Bom(
        root="A",
        items={
            "A": AsmItem(part_number="A", kind="assembly"),
            "B": AsmItem(part_number="B", kind="assembly"),
            "C": AsmItem(part_number="C", kind="assembly"),
            "D": AsmItem(part_number="D", kind="assembly"),
            "P1": AsmItem(part_number="P1", kind="part", mass_kg=1.0),
        },
        lines=[
            BomLine(id="L1", parent="A", child="B", find=1, qty=1.0),
            BomLine(id="L2", parent="B", child="C", find=1, qty=1.0),
            BomLine(id="L3", parent="C", child="B", find=1, qty=1.0),  # cycle B <-> C
            BomLine(id="L4", parent="A", child="D", find=2, qty=1.0),
            BomLine(id="L5", parent="D", child="C", find=1, qty=1.0),
            BomLine(id="L6", parent="C", child="P1", find=2, qty=1.0),
        ],
    )
    ops = [
        AsmOp(seq=10, title="B work", assembly="B", work_center_id="WC-1", fixed_min=100.0),
        AsmOp(seq=20, title="C work", assembly="C", work_center_id="WC-1", fixed_min=50.0),
        AsmOp(seq=30, title="D work", assembly="D", work_center_id="WC-1", fixed_min=120.0),
        AsmOp(seq=40, title="A work", assembly="A", work_center_id="WC-1", fixed_min=10.0),
    ]
    d = AssemblyDraft(id="CYC", root="A", ebom=bom, mbom=bom, operations=ops)
    r = rollup_mod.rollup(d, _shop(), {})
    # units(B)=2, units(C)=2, units(D)=1, units(A)=1 -> own_min = {A:10, B:200, C:100, D:120}
    # A->B->C gives 10+200+100=310; A->D->C->B gives 10+120+100+200=430 (7.17 h).
    # Without per-seen memo key, visiting B->C first cached C=(100,[C]) and truncated A->D->C to 310 min!
    assert r["lead"]["build_hours"] == pytest.approx(430.0 / 60.0, abs=0.01)
    assert set(r["lead"]["critical_path"]) == {"A", "D", "C", "B"}


def test_rollup_tolerates_string_lead_days_and_zero_built_sub_assemblies() -> None:
    d = _draft()
    d.mbom.items["PART"] = AsmItem.model_construct(
        part_number="PART", kind="part", mass_kg=1.0, unit="ea", lead_days="5.5"
    )
    d.mbom.items["BAD"] = AsmItem.model_construct(
        part_number="BAD", kind="part", mass_kg=1.0, unit="ea", lead_days="tbd"
    )
    r = rollup_mod.rollup(d, _shop(), {})
    assert r["lead"]["material_days"] == pytest.approx(5.5)
    assert r["lead"]["warnings"]

    # When root is not an assembly, built_assemblies() is empty -> sub_assemblies clamped to 0
    d_empty = _draft()
    d_empty.mbom.items["ASM"].kind = "part"
    r_empty = rollup_mod.rollup(d_empty, _shop(), {})
    assert r_empty["counts"]["sub_assemblies"] == 0


def test_rollup_records_warning_when_ancestor_line_is_missing(monkeypatch) -> None:
    from mfgr.assembly import scene as scene_mod

    d = _draft()
    fake_inst = scene_mod.Instance(
        id="L999/L001",
        item="PART",
        line=d.mbom.line("L001"),
        matrix=np.eye(4).ravel().tolist(),
    )
    monkeypatch.setattr(scene_mod, "instances", lambda bom, include_kinds=("part", "buy"): [fake_inst] if "part" in include_kinds else [])
    r = rollup_mod.rollup(d, _shop(), {})
    assert "L999" in r["mass"]["missing_ancestors"]
    assert any("L999" in w for w in r["mass"]["warnings"])
