"""Regression tests for drawing.py W1 straggler fixes (REM-OT-0280, REM-OT-0281)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from mfgr.assembly import drawing, mesh as mesh_mod
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume


def test_assembly_sheet_strict_balloons_skips_unindexed_scene_bodies_rem_ot_0280():
    bom = Bom(
        root="ASM-1",
        items={
            "ASM-1": AsmItem(part_number="ASM-1", description="Assembly", kind="assembly"),
            "PART-1": AsmItem(part_number="PART-1", description="Plate", kind="part", unit="ea"),
        },
        lines=[
            BomLine(id="L1", parent="ASM-1", child="PART-1", qty=1.0, find=1, unit="ea"),
        ],
    )
    d = AssemblyDraft(
        id="asm_draw0001",
        root="ASM-1",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Fit", kind="bench", consumes=[Consume(line="L1", qty=1.0)])],
    )
    m_part = mesh_mod.box(40.0, 20.0, 10.0, (0.0, 0.0, 0.0))
    m_extra = mesh_mod.box(10.0, 10.0, 10.0, (60.0, 0.0, 0.0))
    meshes = {"PART-1": m_part}

    # Inject a stray scene body whose key ("EXTRA-UNINDEXED") is absent from `finds`
    orig_bodies = drawing._bodies

    def _bodies_with_extra(*args, **kwargs):
        bodies, own = orig_bodies(*args, **kwargs)
        from mfgr.assembly import render as render_mod

        extra = render_mod.Body(m_extra, bodies[0].style, key="EXTRA-UNINDEXED")
        return [*bodies, extra], own

    with patch.object(drawing, "_bodies", side_effect=_bodies_with_extra):
        out = drawing.assembly_sheet(d, "ASM-1", meshes, strict_balloons=True)

    assert out.sheet is not None


def test_safe_and_contained_path_prevent_directory_traversal_rem_ot_0281(tmp_path):
    assert drawing._safe("..") not in ("", ".", "..") and ".." not in drawing._safe("..")
    assert drawing._safe(".") == "item"
    assert drawing._safe("...") not in ("", ".", "..") and ".." not in drawing._safe("...")
    assert ".." not in drawing._safe("../..")
    escaped = drawing._safe("../../evil")
    assert "/" not in escaped and "\\" not in escaped and ".." not in escaped and escaped.endswith("evil")

    out_dir = tmp_path / "exports"
    out_dir.mkdir()
    with pytest.raises(ValueError, match="escapes output directory"):
        drawing._contained_path(out_dir, "../escape")

    bom = Bom(
        root="ASM-1",
        items={
            "ASM-1": AsmItem(part_number="ASM-1", description="Assembly", kind="assembly"),
            "..": AsmItem(part_number="..", description="Adhesive", kind="consumable", unit="ml"),
        },
        lines=[
            BomLine(id="L1", parent="ASM-1", child="..", qty=1.0, find=1, unit="ml"),
        ],
    )
    d = AssemblyDraft(
        id="asm_draw0002",
        root="ASM-1",
        revision="..",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Bond", kind="bond", consumes=[Consume(line="L1", qty=1.0)])],
    )
    files = drawing.write_drawings(d, {}, out_dir)
    for key in ("pdf", "svg", "dxf"):
        for fp in files.get(key, []):
            assert Path(fp).resolve().is_relative_to(out_dir.resolve())

    specs = drawing.write_consumable_spec_sheets(d, out_dir / "specs")
    assert specs
    for entry in specs:
        for k in ("svg", "pdf", "dxf"):
            assert Path(entry[k]).resolve().is_relative_to((out_dir / "specs").resolve())
