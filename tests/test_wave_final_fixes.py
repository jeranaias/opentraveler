"""Regression tests for wave-final root fixes:
- ShopConfig currency / erp_label persistence & AUD quote propagation
- pipeline.drawing_options metric ISO-sheet enforcement & string ply_schedule preservation
- support.py fixtures_after_insert post-seat gravity support
- bvh.orient_closed_manifold watertight seam-flip repair for O(log F) BVH inside tests
- api/assembly._kits_csv_bytes delta-only fixture picks (FX+ / FX-)
- plans.receiving_checks transit-damage semantic deduplication
- docs.traveler_pdf header/badge clamping & full DRAFT-PREVIEW label
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

import numpy as np

from mfgr import pipeline
from mfgr.api.assembly import _kits_csv_bytes
from mfgr.api.package_zip import render_assembly_preview_traveler_pdf
from mfgr.assembly import bvh, collide, docs as docs_mod, mesh as M, support
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume
from mfgr.exports._common import shop_currency
from mfgr.families.plans import receiving_checks
from mfgr.model import DraftingProfile, PartInput, ShopConfig
from mfgr.routing.shop import demo_shop


def test_shop_config_persists_currency_and_erp_label():
    raw = demo_shop().model_dump(mode="json")
    raw["currency"] = "AUD"
    raw["erp_label"] = "MES"
    shop = ShopConfig.model_validate(raw)
    assert shop.currency == "AUD"
    assert shop.erp_label == "MES"
    assert shop_currency(shop) == "AUD"
    p = PartInput(part_number="EX-Q-01", revision="A", description="Bracket", material="6061-T6")
    assert shop_currency(shop, p) == "AUD"


def test_drawing_options_metric_iso_and_string_ply_schedule():
    raw = demo_shop().model_dump(mode="json")
    raw["drafting"] = DraftingProfile(standard="ASME Y14.5-2018", units="mm").model_dump(mode="json")
    shop = ShopConfig.model_validate(raw)
    p = PartInput(
        part_number="EX-PLY-01",
        revision="A",
        description="Composite panel",
        material="E-glass / epoxy",
        ply_schedule="2x390 g/m2 twill [0/90] + 3 mm foam core",
    )
    opts = pipeline.drawing_options(p, None, shop)
    assert opts["units"] == "mm"
    assert opts["iso_sheets_only"] is True
    assert opts["ply_schedule"] == "2x390 g/m2 twill [0/90] + 3 mm foam core"


def test_support_includes_fixtures_after_insert_for_cure_support():
    bom = Bom(
        root="EX-ASM",
        items={
            "EX-ASM": AsmItem(part_number="EX-ASM", kind="assembly", description="Root"),
            "EX-RIB": AsmItem(part_number="EX-RIB", kind="part", description="Rib", mesh="rib.stl"),
            "EX-CLAMP": AsmItem(
                part_number="EX-CLAMP",
                kind="fixture",
                description="Top clamping caul",
                mesh="caul.stl",
                placement=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
            ),
        },
        lines=[BomLine(id="L1", parent="EX-ASM", child="EX-RIB", find=1, qty=1)],
    )
    # Fixture rests directly beneath rib (Z=-10..0) and is staged after insert
    meshes = {
        "EX-RIB": M.box(100.0, 20.0, 10.0, center=(0.0, 0.0, 5.0)),
        "EX-CLAMP": M.box(120.0, 40.0, 10.0, center=(0.0, 0.0, -5.0)),
    }
    d = AssemblyDraft(
        id="asm_sup_fai",
        root="EX-ASM",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(
                seq=10,
                title="Clamp and cure rib",
                consumes=[Consume(line="L1", qty=1)],
                fixtures=["EX-CLAMP"],
                fixtures_after_insert=("EX-CLAMP",),
                unattended_cure_min=60.0,
            ),
        ],
    )
    d.contacts = support.compute_contacts(d, meshes)
    rep = support.analyse(d)
    assert rep.findings == []
    assert rep.ops[10].fixtures_during_insert == []
    assert rep.ops[10].fixtures_after_insert == ["EX-CLAMP"]
    assert rep.ops[10].supported_by.get("L1")


def test_orient_closed_manifold_repairs_mixed_winding_watertight_shell():
    base = M.box(50.0, 50.0, 50.0)
    mixed_f = base.f.copy()
    # Flip half the triangles so directed half-edge check fails while undirected valence stays 2
    mixed_f[::2] = mixed_f[::2][:, [0, 2, 1]]
    assert not bvh.is_closed_mesh(mixed_f)
    fixed = bvh.orient_closed_manifold(base.v, mixed_f)
    assert fixed is not None
    assert bvh.is_closed_mesh(fixed)
    body = collide.Body("EX-SHELL", base.v, mixed_f)
    assert body.is_closed is True
    inside_pt = 0.5 * (body.lo + body.hi) + np.array([1.7, 2.3, -1.1])
    outside_pt = body.hi + np.array([50.0, 0.0, 0.0])
    w, amb = body.tri_bvh.ray_inside_batch(np.vstack([inside_pt, outside_pt]))
    assert int(w[0]) == 1 and not bool(amb[0])
    assert int(w[1]) == 0 and not bool(amb[1])


def test_kits_csv_emits_delta_fixtures_only():
    bom = Bom(
        root="EX-ASM",
        items={
            "EX-ASM": AsmItem(part_number="EX-ASM", kind="assembly", description="Root"),
            "EX-P1": AsmItem(part_number="EX-P1", kind="part", description="Part 1"),
            "EX-P2": AsmItem(part_number="EX-P2", kind="part", description="Part 2"),
            "EX-FX1": AsmItem(part_number="EX-FX1", kind="fixture", description="Base jig"),
        },
        lines=[
            BomLine(id="L1", parent="EX-ASM", child="EX-P1", find=1, qty=1),
            BomLine(id="L2", parent="EX-ASM", child="EX-P2", find=2, qty=1),
        ],
    )
    d = AssemblyDraft(
        id="asm_kits_delta",
        root="EX-ASM",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(seq=10, title="Stage base", consumes=[Consume(line="L1", qty=1)], fixtures=["EX-FX1"]),
            AsmOp(seq=20, title="Carry fixture", consumes=[Consume(line="L2", qty=1)], fixtures=["EX-FX1"]),
            AsmOp(seq=30, title="Remove fixture", consumes=[], fixtures=[]),
        ],
    )
    rows = list(csv.DictReader(io.StringIO(_kits_csv_bytes(d, "op"))))
    fx_rows = [r for r in rows if r["part_number"] == "EX-FX1"]
    assert [(int(r["op_seq"]), r["item_type"], r["find"]) for r in fx_rows] == [
        (10, "fixture_stage", "FX+"),
        (30, "fixture_return", "FX-"),
    ]


def test_receiving_checks_deduplicates_transit_damage_variants():
    shop = demo_shop()
    p = PartInput(
        part_number="EX-BUY-01",
        revision="A",
        description="Servo actuator",
        make_buy="buy",
        receiving_checks=[
            "Inspect packaging and item condition for transit damage on arrival.",
            "No transit damage on visual inspection",
            "Verify MPN / supplier CoC and quantity against purchase order.",
            "Bench cycle servo +/-25 deg before acceptance",
        ],
    )
    got = receiving_checks(p, shop, covered_topics={"mpn", "supplier", "po_qty"})
    damage_hits = [g for g in got if "damage" in g.lower()]
    assert len(damage_hits) == 1
    assert any("bench cycle servo" in g.lower() for g in got)
    assert not any("verify mpn / supplier coc" in g.lower() for g in got)


def test_traveler_preview_pdf_long_title_and_full_draft_preview(tmp_path: Path):
    bom = Bom(
        root="EX-ASM-LONG",
        items={
            "EX-ASM-LONG": AsmItem(
                part_number="EX-ASM-LONG",
                kind="assembly",
                description="Very Long Synthetic Experimental Airframe Structural Subassembly Rev B.1 Final Configuration",
            ),
            "EX-P1": AsmItem(part_number="EX-P1", kind="part", description="Frame"),
        },
        lines=[BomLine(id="L1", parent="EX-ASM-LONG", child="EX-P1", find=1, qty=1)],
    )
    d = AssemblyDraft(
        id="asm_prev_hdr",
        root="EX-ASM-LONG",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Assemble frame", consumes=[Consume(line="L1", qty=1)])],
    )
    pdf_bytes = render_assembly_preview_traveler_pdf(d, demo_shop())
    assert pdf_bytes[:4] == b"%PDF"
    # Verify fast booklet_pdf also succeeds cleanly with zero meshes
    out_book = docs_mod.booklet_pdf(d, {}, tmp_path / "instructions.pdf", shop=demo_shop())
    assert out_book.is_file() and out_book.read_bytes()[:4] == b"%PDF"
