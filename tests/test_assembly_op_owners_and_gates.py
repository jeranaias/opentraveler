"""Tests for op_owners() 0-part look-ahead, ASM-09 allow_overlap reporting,
ASM-10 no_path detection, and ASM-06/ASM-08/ASM-12 cure-support enforcement."""

from __future__ import annotations

import json

from mfgr.assembly import bom_io, checks, draft as D, example, mesh as M, rollup, support
from mfgr.assembly.model import (
    AsmItem,
    Bom,
    BomLine,
    Clash,
    Collisions,
    Consume,
    Locate,
    MethodStatement,
)


def _tr(x: float = 0.0, y: float = 0.0, z: float = 0.0) -> list[float]:
    return [1.0, 0.0, 0.0, x, 0.0, 1.0, 0.0, y, 0.0, 0.0, 1.0, z, 0.0, 0.0, 0.0, 1.0]


def _two_subasm_setup():
    bom = Bom(
        root="TOP-ASM",
        items={
            "TOP-ASM": AsmItem(part_number="TOP-ASM", description="Top assembly", kind="assembly"),
            "SUB-A": AsmItem(part_number="SUB-A", description="Sub-assembly A", kind="assembly"),
            "SUB-B": AsmItem(part_number="SUB-B", description="Sub-assembly B", kind="assembly"),
            "PA-1": AsmItem(part_number="PA-1", description="Sub A base", kind="part", mass_kg=0.5, mesh="PA-1.glb"),
            "PB-1": AsmItem(part_number="PB-1", description="Sub B base", kind="part", mass_kg=0.5, mesh="PB-1.glb"),
            "FX-A": AsmItem(part_number="FX-A", description="Jig A", kind="fixture", fixture_for=["SUB-A"],
                            box_mm=(200, 100, 20), placement=_tr(0, 0, -20)),
            "FX-B": AsmItem(part_number="FX-B", description="Jig B", kind="fixture", fixture_for=["SUB-B"],
                            box_mm=(200, 100, 20), placement=_tr(300, 0, -20)),
            "FX-TOP": AsmItem(part_number="FX-TOP", description="Top jig", kind="fixture", fixture_for=["TOP-ASM"],
                              box_mm=(600, 200, 20), placement=_tr(150, 0, -20)),
        },
        lines=[
            BomLine(id="L001", parent="TOP-ASM", child="SUB-A", qty=1, find=1, placement=_tr()),
            BomLine(id="L002", parent="TOP-ASM", child="SUB-B", qty=1, find=2, placement=_tr(300, 0, 0)),
            BomLine(id="L003", parent="SUB-A", child="PA-1", qty=1, find=1, placement=_tr()),
            BomLine(id="L004", parent="SUB-B", child="PB-1", qty=1, find=1, placement=_tr()),
        ],
    )
    meshes = {
        "PA-1": M.box(100, 60, 20, center=(0, 0, 10)),
        "PB-1": M.box(100, 60, 20, center=(0, 0, 10)),
    }
    return bom, meshes


def test_op_owners_look_ahead_for_zero_part_setup_ops_and_explicit_override():
    """0-part prep/jig-load ops at the start of SUB-B and TOP-ASM look forward to the
    upcoming sub-assembly; post-op teardown/cure stays with the preceding sub-assembly;
    explicit op.assembly override wins unconditionally; ASM-03 and ASM-08 stay clean."""
    bom, meshes = _two_subasm_setup()
    shop = example.shop()
    steps = bom_io.load_sequence(json.dumps({
        "schema": "opentraveler.sequence/3",
        "steps": [
            {"seq": 10, "title": "Stage and clean Jig A", "kind": "bench", "fixtures": ["FX-A"]},
            {"seq": 20, "title": "Seat PA-1 on Jig A", "kind": "bench", "fixtures": ["FX-A"], "parts": ["PA-1"]},
            {"seq": 30, "title": "Demould and clean Sub A", "kind": "bench", "fixtures": ["FX-A"]},
            {"seq": 40, "title": "Stage and level Jig B", "kind": "bench", "fixtures": ["FX-B"]},
            {"seq": 50, "title": "Seat PB-1 on Jig B", "kind": "bench", "fixtures": ["FX-B"], "parts": ["PB-1"]},
            {"seq": 60, "title": "Cure Sub B adhesive", "kind": "cure", "fixtures": ["FX-B"], "cure_min": 60},
            {"seq": 65, "title": "Explicit Sub B check", "kind": "inspect", "assembly": "SUB-B"},
            {"seq": 70, "title": "Prepare top mating cradle", "kind": "bench", "fixtures": ["FX-TOP"]},
            {"seq": 80, "title": "Mate Sub A and Sub B", "kind": "bench", "fixtures": ["FX-TOP"],
             "parts": ["SUB-A", "SUB-B"]},
            {"seq": 90, "title": "Final clean and weigh", "kind": "inspect", "assembly": "TOP-ASM"},
        ],
    }))
    d, seeds = D.draft_assembly("asm_own", bom, shop, {k: m.bounds for k, m in meshes.items()}, steps=steps)
    D.refresh(d, shop, {k: m.bounds for k, m in meshes.items()}, seeds)

    owners = support.op_owners(d)
    assert owners == rollup.op_owner(d)
    # ops_from_sequence assigns seq 10, 20, 30, 40, 50, 60, 70, 80, 90, 100
    assert owners[10] == "SUB-A"    # leading setup looks forward to SUB-A
    assert owners[20] == "SUB-A"
    assert owners[30] == "SUB-A"    # teardown/clean stays with SUB-A
    assert owners[40] == "SUB-B"    # setup looks forward to SUB-B (NOT SUB-A!)
    assert owners[50] == "SUB-B"
    assert owners[60] == "SUB-B"    # post-op cure stays with SUB-B
    assert owners[70] == "SUB-B"    # explicit op.assembly="SUB-B" override wins
    assert owners[80] == "TOP-ASM"  # setup looks forward to TOP-ASM (NOT SUB-B!)
    assert owners[90] == "TOP-ASM"  # mate Sub A + Sub B
    assert owners[100] == "TOP-ASM" # explicit op.assembly="TOP-ASM"

    # Verify ASM-03 and ASM-08 pass with 0 false failures
    assert checks.check_subassembly_order(d).ok is True
    d.contacts = support.compute_contacts(d, meshes)
    assert support.check_support(d).ok is True


def test_asm09_excludes_justified_allow_overlap_from_failures():
    """ASM-09 with 2 justified allow_overlap pairs and 0 unallowed clashes must PASS
    and surface the justified overlaps transparently in CheckResult.allowed."""
    bom, _ = _two_subasm_setup()
    shop = example.shop()
    d, _ = D.draft_assembly("asm_ov", bom, shop, {})
    d.allow_overlap = [
        {"a": "PA-1", "b": "PB-1", "reason": "Press-fit bushing nominal interference 0.15 mm"},
        {"a": "L003", "b": "L004", "reason": "Compressive foam gasket crush zone"},
    ]
    d.collisions = Collisions(
        key="k1", tol_mm=0.2, step_mm=5.0,
        clashes=[
            Clash(kind="interference", op=10, a="L003", b="L004", depth_mm=0.4,
                  allowed="Press-fit bushing nominal interference 0.15 mm"),
            Clash(kind="interference", op=20, a="L003", b="L004", depth_mm=0.3,
                  allowed="Compressive foam gasket crush zone"),
        ],
    )
    res = checks.check_interference(d)
    assert res.ok is True
    assert res.findings == []
    assert len(res.allowed) == 2

    # Release summary exposes allowed_count without blocking
    d.checks = [res]
    summary = checks.release_summary(d, shop)
    asm09 = next(g for g in summary["gates"] if g["id"] == "ASM-09")
    assert asm09["status"] == "passed"
    assert asm09["allowed_count"] == 2
    assert len(asm09["allowed"]) == 2


def test_asm06_asm12_and_support_forbid_hand_held_long_cure_on_any_op_kind():
    """A 240 min cure on a 'bench' or 'kit_out' op must trigger cure checks AND forbid
    op.held hand-holding across ASM-06, ASM-12, ASM-04, and gravity support (ASM-08)."""
    bom = Bom(
        root="TOP-CURE",
        items={
            "TOP-CURE": AsmItem(part_number="TOP-CURE", description="Top", kind="assembly"),
            "BASE": AsmItem(part_number="BASE", description="Base", kind="part", mass_kg=0.5, mesh="BASE.glb"),
            "FLOAT": AsmItem(part_number="FLOAT", description="Bonded tab", kind="part", mass_kg=0.2, mesh="FLOAT.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP-CURE", child="BASE", qty=1, find=1, placement=_tr()),
            BomLine(id="L002", parent="TOP-CURE", child="FLOAT", qty=1, find=2, placement=_tr(0, 0, 50)),
        ],
    )
    meshes = {
        "BASE": M.box(100, 100, 10, center=(0, 0, 5)),
        "FLOAT": M.box(40, 40, 10, center=(0, 0, 5)),
    }
    shop = example.shop()
    steps = bom_io.load_sequence(json.dumps({
        "schema": "opentraveler.sequence/3",
        "steps": [
            {"seq": 10, "title": "Place base", "kind": "bench", "parts": ["BASE"]},
            {
                "seq": 20, "title": "Bond tab on bench with overnight cure",
                "kind": "bench", "parts": ["FLOAT"],
                "fixed_min": 20.0, "cure_min": 240.0,
            },
        ],
    }))
    d, _ = D.draft_assembly("asm_held_cure", bom, shop, {k: m.bounds for k, m in meshes.items()}, steps=steps)
    op20 = d.op(20)
    assert op20 is not None
    op20.held = ["L002"]
    op20.locate["L002"] = Locate(method="mate", features="tab edge")
    op20.method = MethodStatement(hold="hand-held")

    # ASM-06 catches manual hold (op.held) on a 240 min bench cure op
    c06 = checks.check_inspection(d)
    assert c06.ok is False
    assert any("op.held" in f and "240" in f for f in c06.findings)

    # ASM-12 catches op.held on a 240 min bench cure op
    c12 = checks.check_method(d)
    assert c12.ok is False
    assert any("op.held" in f and "240" in f for f in c12.findings)

    # ASM-04 flags missing holding fixture on a 240 min bench cure op
    c04 = checks.check_fixtures(d)
    assert c04.ok is False
    assert any("bonds/cures with no fixture" in f.lower() for f in c04.findings)

    # Support analysis (ASM-08) refuses to let op.held bypass gravity support for 240 min cure
    d.contacts = support.compute_contacts(d, meshes)
    c08 = support.check_support(d)
    assert c08.ok is False
    assert any("20" in f and ("FLOAT" in f or "Bonded tab" in f) for f in c08.findings)

    # Also verify kit_out with cure_min=180 is caught by ASM-04 and ASM-12 even when op.held is empty
    op20.kind = "kit_out"
    op20.held = []
    op20.unattended_cure_min = 180.0
    op20.callouts = []
    op20.inspection = []
    c04_kit = checks.check_fixtures(d)
    assert c04_kit.ok is False
    assert any("bonds/cures with no fixture" in f.lower() for f in c04_kit.findings)
    c12_kit = checks.check_method(d)
    assert c12_kit.ok is False
    assert any("adhesive" in f.lower() for f in c12_kit.findings)


def test_asm10_reports_no_path_on_non_trivial_placed_parts():
    """ASM-10 must NOT silently ignore missing insertion paths on non-trivial placed parts."""
    bom, _ = _two_subasm_setup()
    shop = example.shop()
    d, _ = D.draft_assembly("asm_nopath", bom, shop, {})
    d.sequence_schema = "opentraveler.sequence/3"
    op10 = d.op(10)
    assert op10 is not None
    op10.consumes = [Consume(line="L003", qty=1)]
    op10.paths = {}  # no insertion path declared for non-trivial part PA-1!
    d.collisions = Collisions(key="k_np", tol_mm=0.2, step_mm=5.0, clashes=[], paths={})

    res = checks.check_paths(d)
    assert res.ok is False
    assert res.severity == "major"
    assert any("no insertion path" in f.lower() or "L003" in f or "PA-1" in f for f in res.findings)
    assert "op:10:L003" in res.refs
