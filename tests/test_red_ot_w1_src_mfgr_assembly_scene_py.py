"""Regression tests for src/mfgr/assembly/scene.py (REM-OT-0426, REM-OT-0427)."""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.assembly import rollup, scene
from mfgr.assembly.bom_io import BomError
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Consume,
    mat4_translate,
)


def test_bom_cycle_raises_bom_error_instead_of_truncating_rem_ot_0426() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "SUB": AsmItem(part_number="SUB", kind="assembly", description="Cyclic sub"),
            "P1": AsmItem(part_number="P1", kind="part", description="Part"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="SUB", find=1, qty=1),
            BomLine(id="L002", parent="SUB", child="P1", find=2, qty=1),
            BomLine(id="L003", parent="SUB", child="TOP", find=3, qty=1),
        ],
    )
    with pytest.raises(BomError, match="cycle"):
        scene.instances(bom)


def test_consumables_and_leaf_assemblies_in_scene_and_boxes_without_rollup_double_count_rem_ot_0427() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "BASE": AsmItem(part_number="BASE", kind="part", description="Base", mass_kg=2.0),
            "SEAL": AsmItem(
                part_number="SEAL",
                kind="consumable",
                description="Molded seal",
                unit="ea",
                mass_kg=0.5,
                cg_mm=(300.0, 0.0, 5.0),
                mesh="SEAL.glb",
            ),
            "MOD": AsmItem(part_number="MOD", kind="assembly", description="Purchased module", mesh="MOD.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="BASE", find=1, qty=1),
            BomLine(
                id="L002",
                parent="TOP",
                child="SEAL",
                find=2,
                qty=1,
                placement=mat4_translate(300.0, 0.0, 0.0),
            ),
            BomLine(
                id="L003",
                parent="TOP",
                child="MOD",
                find=3,
                qty=1,
                placement=mat4_translate(0.0, 200.0, 0.0),
            ),
        ],
    )
    d = AssemblyDraft(
        id="asm_scn",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(
                seq=10,
                title="Assemble",
                consumes=[
                    Consume(line="L001", qty=1),
                    Consume(line="L002", qty=1),
                    Consume(line="L003", qty=1),
                ],
                approach={"L002": [0.0, 0.0, 45.0]},
            )
        ],
    )
    bounds = {
        "BASE": (np.array([0.0, 0.0, 0.0]), np.array([100.0, 100.0, 10.0])),
        "SEAL": (np.array([-10.0, -10.0, 0.0]), np.array([10.0, 10.0, 10.0])),
        "MOD": (np.array([-20.0, -20.0, 0.0]), np.array([20.0, 20.0, 20.0])),
    }

    lboxes = scene.line_boxes(bom, bounds)
    assert "L002" in lboxes and "L003" in lboxes
    pbox = scene.product_box(bom, bounds)
    assert pbox is not None and pbox[1][0] == pytest.approx(310.0) and pbox[1][1] == pytest.approx(220.0)

    sc = scene.scene(d, bounds)
    by_line = {inst["line"]: inst for inst in sc["instances"]}
    assert set(by_line) == {"L001", "L002", "L003"}
    assert by_line["L002"]["step"] == 10
    assert by_line["L002"]["approach"] == [0.0, 0.0, 45.0]
    assert by_line["L003"]["step"] == 10

    # Rollup continues to count SEAL once (2.0 + 0.5 = 2.5 kg)
    ru = rollup.rollup(d, None, bounds)
    assert ru["mass"]["kg"] == pytest.approx(2.5)
