"""Tests for unattended cure billing, facility-aware WC selection, draft.py integrity,
and mass/CG roll-up including unit='ea' consumables and unpositioned consumable CG handling."""

from __future__ import annotations

import json
import math

import pytest

from mfgr.assembly import bom_io, draft as D, rollup
from mfgr.assembly.model import (
    AsmItem,
    Bom,
    BomLine,
    Locate,
)
from mfgr.model import ShopConfig, WorkCenter, WorkCenterKind


def _multi_facility_shop() -> ShopConfig:
    return ShopConfig(
        name="Synthetic Multi-Facility Shop",
        currency="USD",
        overhead_rate_per_hr=0.0,
        materials=[],
        work_center_kinds=[
            WorkCenterKind(id="bond", name="Bonding", time_model="fixed", base_min=15.0, labour_share=1.0),
            WorkCenterKind(id="cure", name="Cure", time_model="fixed", base_min=60.0, labour_share=0.0),
            WorkCenterKind(id="bench", name="Bench", time_model="fixed", base_min=10.0, labour_share=1.0),
            WorkCenterKind(id="kit_out", name="Kit-out", time_model="fixed", base_min=15.0, labour_share=1.0),
            WorkCenterKind(id="inspect", name="Inspection", time_model="fixed", base_min=0.0, labour_share=1.0),
        ],
        work_centers=[
            WorkCenter(
                id="ALPHA-BOND", name="Shop-Alpha Bond Bay", process_id="p_bond",
                process_name="Shop-Alpha Bonding", kind="bond",
                max_envelope_mm=(1500, 1000, 500), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
            WorkCenter(
                id="BETA-BOND", name="Shop-Beta Bond Bay", process_id="p_bond",
                process_name="Shop-Beta Bonding", kind="bond",
                max_envelope_mm=(2500, 1500, 800), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
            WorkCenter(
                id="ALPHA-BENCH", name="Shop-Alpha Bench", process_id="p_bench",
                process_name="Shop-Alpha Bench", kind="bench",
                max_envelope_mm=(1500, 1000, 500), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
            WorkCenter(
                id="BETA-BENCH", name="Shop-Beta Bench", process_id="p_bench",
                process_name="Shop-Beta Bench", kind="bench",
                max_envelope_mm=(2500, 1500, 800), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
            WorkCenter(
                id="ALPHA-KIT", name="Shop-Alpha Kit-Out", process_id="p_kit",
                process_name="Shop-Alpha Kit-Out", kind="kit_out",
                max_envelope_mm=(1500, 1000, 500), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
            WorkCenter(
                id="BETA-KIT", name="Shop-Beta Kit-Out", process_id="p_kit",
                process_name="Shop-Beta Kit-Out", kind="kit_out",
                max_envelope_mm=(2500, 1500, 800), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
            WorkCenter(
                id="ALPHA-QC-SM", name="Shop-Alpha Small QC", process_id="p_qc",
                process_name="Shop-Alpha Inspect", kind="inspect",
                max_envelope_mm=(400, 400, 400), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
            WorkCenter(
                id="ALPHA-QC-LG", name="Shop-Alpha Large QC", process_id="p_qc",
                process_name="Shop-Alpha Large Inspect", kind="inspect",
                max_envelope_mm=(2600, 2000, 1000), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
            WorkCenter(
                id="BETA-QC-LG", name="Shop-Beta Large QC", process_id="p_qc",
                process_name="Shop-Beta Large Inspect", kind="inspect",
                max_envelope_mm=(2600, 2000, 1000), labor_rate_per_hr=100.0,
                machine_rate_per_hr=0.0, default_setup_min=0.0,
            ),
        ],
    )


def _cure_bom() -> Bom:
    return Bom(
        root="TOP-ASM",
        items={
            "TOP-ASM": AsmItem(part_number="TOP-ASM", description="Top assembly", kind="assembly"),
            "PART-1": AsmItem(part_number="PART-1", description="Panel A", kind="part", mass_kg=1.0),
            "PART-2": AsmItem(part_number="PART-2", description="Panel B", kind="part", mass_kg=1.0),
            "PART-3": AsmItem(part_number="PART-3", description="Insert C", kind="part", mass_kg=0.5),
            "ADH-2K": AsmItem(part_number="ADH-2K", description="Epoxy adhesive", kind="consumable",
                              unit="g", consumable_basis="weight", cure_min=480.0),
            "FX-JIG": AsmItem(part_number="FX-JIG", description="Bond jig", kind="fixture",
                              fixture_for=["TOP-ASM"]),
        },
        lines=[
            BomLine(id="L001", parent="TOP-ASM", child="PART-1", qty=1, find=1),
            BomLine(id="L002", parent="TOP-ASM", child="PART-2", qty=1, find=2),
            BomLine(id="L003", parent="TOP-ASM", child="PART-3", qty=1, find=3),
            BomLine(id="L004", parent="TOP-ASM", child="ADH-2K", qty=90, find=4),
        ],
    )


def test_unattended_cure_billed_zero_labour_across_all_op_kinds():
    """Three ops (bond, bench, kit_out) each with 480 min cure + 30 min attended work
    must bill 1.5 h (90 min) attended labour, NOT 25.5 h (1,530 min), while preserving
    all 24.0 h of cure time in cure_hours and the schedule critical path."""
    shop = _multi_facility_shop()
    bom = _cure_bom()
    steps = bom_io.load_sequence(json.dumps({
        "schema": "opentraveler.sequence/3",
        "steps": [
            {
                "seq": 10, "title": "Bond panel A", "kind": "bond", "partner": "Shop-Alpha",
                "fixtures": ["FX-JIG"], "parts": ["PART-1", "ADH-2K"],
                "setup_min": 0.0, "fixed_min": 30.0, "cure_min": 480.0,
            },
            {
                "seq": 20, "title": "Bench bond panel B", "kind": "bench", "partner": "Shop-Alpha",
                "fixtures": ["FX-JIG"], "parts": ["PART-2"],
                "setup_min": 0.0, "fixed_min": 30.0, "cure_min": 480.0,
            },
            {
                "seq": 30, "title": "Kit-out pot insert C", "kind": "kit_out", "partner": "Shop-Alpha",
                "fixtures": ["FX-JIG"], "parts": ["PART-3"],
                "setup_min": 0.0, "fixed_min": 30.0, "cure_min": 480.0,
            },
            {
                "seq": 40, "title": "Final check", "kind": "inspect", "partner": "Shop-Alpha",
                "setup_min": 0.0, "fixed_min": 0.0,
            },
        ],
    }))
    d, seeds = D.draft_assembly("asm_cure", bom, shop, {}, steps=steps)
    D.refresh(d, shop, {}, seeds)

    for seq in (10, 20, 30):
        op = d.op(seq)
        assert op is not None
        assert op.fixed_min == pytest.approx(30.0)
        assert op.unattended_cure_min == pytest.approx(480.0)
        assert op.labour_min(d.mbom) == pytest.approx(30.0)
        assert op.run_min(d.mbom) == pytest.approx(510.0)

    r = rollup.rollup(d, shop, {})
    assert r["labour_hours"] == pytest.approx(1.5, abs=1e-3)
    assert r["cure_hours"] == pytest.approx(24.0, abs=1e-3)
    assert r["cost"]["labour"] == pytest.approx(150.0, abs=0.1)
    assert r["lead"]["build_hours"] == pytest.approx(25.5, abs=1e-2)


def test_parallel_batch_cure_scales_attended_time_not_cure_cycle():
    """For a sub-assembly with qty=2 built in parallel, attended fit time scales 2x
    while the unattended cure cycle counts 1x per batch in schedule critical path."""
    shop = _multi_facility_shop()
    bom = Bom(
        root="TOP-ASM",
        items={
            "TOP-ASM": AsmItem(part_number="TOP-ASM", description="Top", kind="assembly"),
            "SUB-PAIR": AsmItem(part_number="SUB-PAIR", description="Paired sub-assembly", kind="assembly"),
            "SUB-PART": AsmItem(part_number="SUB-PART", description="Sub panel", kind="part", mass_kg=0.5),
            "FX-JIG": AsmItem(part_number="FX-JIG", description="Pair jig", kind="fixture",
                              fixture_for=["SUB-PAIR"]),
        },
        lines=[
            BomLine(id="L001", parent="TOP-ASM", child="SUB-PAIR", qty=2, find=1),
            BomLine(id="L002", parent="SUB-PAIR", child="SUB-PART", qty=1, find=1),
        ],
    )
    steps = bom_io.load_sequence(json.dumps({
        "schema": "opentraveler.sequence/3",
        "steps": [
            {
                "seq": 10, "title": "Bond pair panel", "kind": "bond", "partner": "Shop-Alpha",
                "fixtures": ["FX-JIG"], "parts": ["SUB-PART"],
                "setup_min": 0.0, "fixed_min": 30.0, "cure_min": 240.0,
            },
            {
                "seq": 20, "title": "Mate paired sub-assemblies", "kind": "bench", "partner": "Shop-Alpha",
                "parts": ["SUB-PAIR"], "setup_min": 0.0, "fixed_min": 20.0,
            },
            {
                "seq": 30, "title": "Final check", "kind": "inspect", "partner": "Shop-Alpha",
                "setup_min": 0.0, "fixed_min": 0.0,
            },
        ],
    }))
    d, seeds = D.draft_assembly("asm_batch", bom, shop, {}, steps=steps)
    D.refresh(d, shop, {}, seeds)
    r = rollup.rollup(d, shop, {})

    # Op 10: 2 * 30 min = 60 min attended + 240 min batch cure (NOT 480 min); Op 20: 20 min attended
    assert r["labour_hours"] == pytest.approx((60.0 + 20.0) / 60.0, abs=1e-3)
    assert r["cure_hours"] == pytest.approx(240.0 / 60.0, abs=1e-3)
    assert r["lead"]["build_hours"] == pytest.approx((60.0 + 240.0 + 20.0) / 60.0, abs=1e-2)


def test_resolve_work_center_honors_facility_affinity_and_envelope():
    """resolve_work_center keeps Shop-Beta ops inside Shop-Beta WCs and rejects WCs
    whose max_envelope_mm is smaller than the assembly bounding box."""
    shop = _multi_facility_shop()

    wc_beta_bond, _ = D.resolve_work_center("bond", shop, partner="Shop-Beta", other_partners={"Shop-Alpha"})
    assert wc_beta_bond == "BETA-BOND"

    wc_beta_kit, _ = D.resolve_work_center("kit_out", shop, partner="Shop-Beta", other_partners={"Shop-Alpha"})
    assert wc_beta_kit == "BETA-KIT"

    # Large 2200 mm span assembly at Shop-Alpha must pick ALPHA-QC-LG, not ALPHA-QC-SM (400 mm max)
    wc_alpha_qc, _ = D.resolve_work_center(
        "inspect", shop, partner="Shop-Alpha",
        envelope_mm=(2200.0, 600.0, 300.0), other_partners={"Shop-Beta"},
    )
    assert wc_alpha_qc == "ALPHA-QC-LG"

    # Large assembly at Shop-Beta stays in BETA-QC-LG (never misrouted to ALPHA-QC-LG)
    wc_beta_qc, _ = D.resolve_work_center(
        "inspect", shop, partner="Shop-Beta",
        envelope_mm=(2200.0, 600.0, 300.0), other_partners={"Shop-Alpha"},
    )
    assert wc_beta_qc == "BETA-QC-LG"

    # Partner's inspect WC must NOT steal a bench op from a neutral bench WC, while a
    # partner's "bond / assembly bench" (kind='bench') DOES win bond ops over neutral ASM-BOND.
    mixed_shop = ShopConfig(
        name="Mixed Facility Shop", currency="USD", overhead_rate_per_hr=0.0, materials=[],
        work_centers=[
            WorkCenter(id="FAB-BOND", name="Airframe cell bond / assembly bench", process_id="p1",
                       process_name="Airframe cell bench", kind="bench",
                       max_envelope_mm=(3000, 2600, 1000), labor_rate_per_hr=90.0,
                       machine_rate_per_hr=0.0, default_setup_min=0.0),
            WorkCenter(id="KIT-QC", name="Kit cell inspection scales and CG rig", process_id="p2",
                       process_name="Kit cell inspect", kind="inspect",
                       max_envelope_mm=(3000, 2600, 1000), labor_rate_per_hr=90.0,
                       machine_rate_per_hr=0.0, default_setup_min=0.0),
            WorkCenter(id="ASM-BENCH", name="Assembly bench", process_id="p3",
                       process_name="Assembly bench", kind="bench",
                       max_envelope_mm=(3000, 2600, 1500), labor_rate_per_hr=90.0,
                       machine_rate_per_hr=0.0, default_setup_min=0.0),
            WorkCenter(id="ASM-BOND", name="Bonding bench", process_id="p4",
                       process_name="Bonding bench", kind="bond",
                       max_envelope_mm=(3000, 2600, 1500), labor_rate_per_hr=90.0,
                       machine_rate_per_hr=0.0, default_setup_min=0.0),
        ],
    )
    wc_fab_bond, _ = D.resolve_work_center("bond", mixed_shop, partner="Airframe cell", other_partners={"Kit cell"})
    assert wc_fab_bond == "FAB-BOND"
    wc_kit_bench, _ = D.resolve_work_center("bench", mixed_shop, partner="Kit cell", other_partners={"Airframe cell"})
    assert wc_kit_bench == "ASM-BENCH"
    wc_kit_qc, _ = D.resolve_work_center("inspect", mixed_shop, partner="Kit cell", other_partners={"Airframe cell"})
    assert wc_kit_qc == "KIT-QC"


def test_draft_integrity_no_consumable_dump_strict_fixtures_and_per_subasm_orientation():
    """Unassigned consumables emit an explicit question instead of silently dumping into
    the final op; unknown fixtures emit an explicit diagnostic instead of fx:<typo>;
    and orientation state is tracked independently per sub-assembly."""
    shop = _multi_facility_shop()
    bom = Bom(
        root="TOP-ASM",
        items={
            "TOP-ASM": AsmItem(part_number="TOP-ASM", description="Top", kind="assembly"),
            "SUB-A": AsmItem(part_number="SUB-A", description="Sub A", kind="assembly"),
            "SUB-B": AsmItem(part_number="SUB-B", description="Sub B", kind="assembly"),
            "PART-A": AsmItem(part_number="PART-A", description="Part A", kind="part", mass_kg=0.4),
            "PART-B": AsmItem(part_number="PART-B", description="Part B", kind="part", mass_kg=0.4),
            "UNASSIGNED-GREASE": AsmItem(
                part_number="UNASSIGNED-GREASE", description="Unreferenced grease",
                kind="consumable", unit="g", consumable_basis="weight",
            ),
            "FX-REAL": AsmItem(part_number="FX-REAL", description="Real jig", kind="fixture",
                               fixture_for=["SUB-A"]),
        },
        lines=[
            BomLine(id="L001", parent="TOP-ASM", child="SUB-A", qty=1, find=1),
            BomLine(id="L002", parent="TOP-ASM", child="SUB-B", qty=1, find=2),
            BomLine(id="L003", parent="SUB-A", child="PART-A", qty=1, find=1),
            BomLine(id="L004", parent="SUB-B", child="PART-B", qty=1, find=1),
            BomLine(id="L005", parent="TOP-ASM", child="UNASSIGNED-GREASE", qty=15, find=3),
        ],
    )
    steps = bom_io.load_sequence(json.dumps({
        "schema": "opentraveler.sequence/3",
        "steps": [
            {
                "seq": 10, "title": "Build Sub A inverted", "kind": "bench",
                "orientation": "inverted", "fixtures": ["FX-REAL", "FX-TYPO-999"],
                "parts": ["PART-A"],
                "place": {"PART-A": {"locate": {"method": "jig_stop", "by": ["FX-GHOST-1"]}}},
            },
            {
                "seq": 20, "title": "Build Sub B on parallel bench", "kind": "bench",
                "parts": ["PART-B"],
            },
            {
                "seq": 30, "title": "Mate Sub A and Sub B", "kind": "bench",
                "parts": ["SUB-A", "SUB-B"],
            },
        ],
    }))
    d, seeds = D.draft_assembly("asm_int", bom, shop, {}, steps=steps)
    D.refresh(d, shop, {}, seeds)

    # 1. Unassigned consumable is NOT dumped into Op 30; explicit question emitted
    op30 = d.op(30)
    assert op30 is not None
    assert all(c.line != "L005" for c in op30.consumes)
    unassigned_qs = [q for q in d.questions if q.code == "unassigned_consumable"]
    assert len(unassigned_qs) == 1
    assert "UNASSIGNED-GREASE" in unassigned_qs[0].text

    # 2. Unknown fixtures NOT fabricated into fx:<typo>; explicit unknown_fixture question emitted
    op10 = d.op(10)
    assert op10 is not None
    assert "FX-REAL" in op10.fixtures
    assert op10.locate["L003"] == Locate(method="jig_stop", by=[])
    unknown_qs = [q for q in d.questions if q.code == "unknown_fixture"]
    assert len(unknown_qs) >= 2
    assert any("FX-TYPO-999" in q.text for q in unknown_qs)
    assert any("FX-GHOST-1" in q.text for q in unknown_qs)

    # 3. Orientation tracked per sub-assembly: SUB-A inverted does NOT leak into SUB-B
    op20 = d.op(20)
    assert op20 is not None
    assert op10.orientation == "inverted"
    assert op20.orientation in (None, "upright")
    assert op20.approach["L004"][2] > 0  # upright +Z approach, NOT inverted -Z!


def test_rollup_includes_unit_ea_consumables_and_excludes_unpositioned_cg_bias():
    """unit='ea' consumables with mass_kg are included in total mass and CG moment;
    consumables without cg_mm contribute to total mass and unpositioned_mass_kg but are
    excluded from the CG denominator (emitting cg_notes instead of pulling CG to (0,0,0))."""
    shop = _multi_facility_shop()
    # Exercise JSON BOM import with cg_mm directly as well
    bom_data = {
        "root": "TOP-MASS",
        "items": [
            {"part_number": "TOP-MASS", "description": "Mass root", "kind": "assembly"},
            {"part_number": "FRAME-1", "description": "Main frame", "kind": "part",
             "mass_kg": 2.0, "cg_mm": [200.0, 0.0, 10.0]},
            {"part_number": "KIT-SEAL", "description": "Pre-cut seal cartridge", "kind": "consumable",
             "unit": "ea", "consumable_basis": "each", "mass_kg": 0.45, "cg_mm": [100.0, 0.0, 10.0]},
            {"part_number": "ADH-BULK", "description": "Bulk epoxy", "kind": "consumable",
             "unit": "g", "consumable_basis": "weight"},
        ],
        "lines": [
            {"parent": "TOP-MASS", "child": "FRAME-1", "qty": 1, "find": 1},
            {"parent": "TOP-MASS", "child": "KIT-SEAL", "qty": 1, "find": 2},
            {"parent": "TOP-MASS", "child": "ADH-BULK", "qty": 250, "unit": "g", "find": 3},
        ],
    }
    bom = bom_io.load_bom(json.dumps(bom_data).encode(), "bom.json")
    assert bom.items["KIT-SEAL"].cg_mm == (100.0, 0.0, 10.0)

    d, seeds = D.draft_assembly("asm_mass", bom, shop, {})
    D.refresh(d, shop, {}, seeds)
    r = rollup.rollup(d, shop, {})
    m = r["mass"]

    # Total mass = 2.0 (frame) + 0.45 (unit='ea' consumable) + 0.25 (250 g adhesive) = 2.70 kg
    assert m["kg"] == pytest.approx(2.70, abs=1e-4)
    assert m["unpositioned_mass_kg"] == pytest.approx(0.25, abs=1e-4)
    assert "ADH-BULK" in m["unpositioned_items"]
    assert m["cg_notes"] and any("0.25" in n for n in m["cg_notes"])

    # CG uses ONLY positioned mass (2.0 + 0.45 = 2.45 kg), NOT pulled toward (0,0,0) by ADH-BULK
    expected_x = (2.0 * 200.0 + 0.45 * 100.0) / 2.45
    assert m["cg_mm"] is not None
    assert math.isclose(m["cg_mm"][0], expected_x, abs_tol=0.05)
    assert math.isclose(m["cg_mm"][2], 10.0, abs_tol=0.05)

    # Also verify CSV BOM parser accepts cg_mm string format
    csv_text = (
        "level,part_number,description,kind,qty,unit,mass_kg,cg_mm\n"
        "0,ROOT-CSV,Root,assembly,1,ea,,\n"
        "1,SEAL-CSV,Seal ea,consumable,2,ea,0.3,\"120, -10, 5\"\n"
    )
    cbom = bom_io.load_bom(csv_text.encode(), "bom.csv")
    assert cbom.items["SEAL-CSV"].cg_mm == (120.0, -10.0, 5.0)
