"""Wave 2 regression tests for src/mfgr/assembly/drawing.py Part 1 (OT-W2-ASSEMBLY-DRAWING-PY-P1)."""

from __future__ import annotations

import logging
from unittest.mock import patch

import mfgr.drawing.titleblock as tb
from mfgr.assembly import drawing, mesh as M, scene as scene_mod
from mfgr.assembly.model import AsmItem, AssemblyDraft, Bom, BomLine
from mfgr.assembly.scene import Instance
from mfgr.drawing.sheet import Sheet, text_width


def _sub_draft() -> tuple[AssemblyDraft, dict[str, M.Mesh], list[Instance]]:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Top"),
            "SUB": AsmItem(part_number="SUB", kind="assembly", description="Sub"),
            "P1": AsmItem(part_number="P1", kind="part", description="Plate", mesh="P1.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="SUB", find=1),
            BomLine(id="L002", parent="SUB", child="P1", find=1),
        ],
    )
    mat = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    insts = [
        Instance(id="L001", line=bom.lines[1], item="P1", path=["TOP", "SUB"], matrix=mat),  # len(parts)=1 != len(path)=2
    ]
    d = AssemblyDraft(id="d1", root="TOP", revision="A", ebom=bom, mbom=bom)
    return d, {"P1": M.box(20, 10, 5)}, insts


def test_bodies_skips_mismatched_path_segments_without_index_error_rem_ot_0278(caplog) -> None:
    d, meshes, insts = _sub_draft()
    with patch.object(scene_mod, "instances", return_value=insts):
        with caplog.at_level(logging.WARNING):
            bodies, own = drawing._bodies(d, "SUB", meshes, exploded=False)
    assert bodies == []
    assert own == {}
    assert any("does not match id segments" in r.message for r in caplog.records)


def test_parts_list_column_keeps_min_font_and_wraps_cleanly_rem_ot_0279_0277() -> None:
    sh = Sheet(width=420.0, height=297.0, size_name="A3")
    rows = [
        {
            "find": 1,
            "part_number": "PN-LONG-001",
            "description": "SUPER EXTRA LONG PRECISION MACHINED AEROSPACE BRACKET WITH ANODIZED SURFACE FINISH",
            "qty": 2,
            "unit": "ea",
            "line": "L001",
        }
    ]
    drawing._draw_parts_list_column(sh, 100.0, 50.0, rows, row_h=4.0)
    pl_texts = [t for t in sh.texts() if t.owner == "partslist"]
    assert pl_texts
    assert all(t.size >= drawing.MIN_ASM_FONT_MM - 1e-6 for t in pl_texts)
    assert all("..." not in t.s and "\u2026" not in t.s for t in pl_texts)
    desc_maxw = 92.0 - 2.4
    for t in pl_texts:
        if t.s not in ("1", "PN-LONG-001", "2", "ea", "FIND", "PART NUMBER", "DESCRIPTION", "QTY", "UNIT", "PARTS LIST"):
            assert text_width(t.s, t.size) <= desc_maxw + 1.0


def test_assembly_sheet_caps_notes_precomputes_vx1_and_clamps_cols_rem_ot_0276_0273_0275() -> None:
    items = {"ASM": AsmItem(part_number="ASM", kind="assembly", description="Large")}
    lines = []
    for i in range(1, 95):
        pn = f"P-{i:03d}"
        items[pn] = AsmItem(part_number=pn, kind="part", description=f"Part {i}")
        lines.append(BomLine(id=f"L{i:03d}", parent="ASM", child=pn, find=i))
    bom = Bom(root="ASM", items=items, lines=lines)
    d = AssemblyDraft(id="d_big", root="ASM", revision="A", ebom=bom, mbom=bom)
    huge_notes = [(i, f"Long engineering requirement clause {i}") for i in range(1, 80)]

    so = drawing.assembly_sheet(d, "ASM", {}, notes_override=huge_notes, date="2026-01-01")
    fx0, fy0, fx1, fy1 = tb.frame_rect(so.sheet)
    for t in so.sheet.texts():
        if t.owner == "partslist":
            bb = t.bbox()
            assert bb[0] >= fx0 - 1e-6 and bb[2] <= fx1 + 1e-6
            assert bb[1] >= fy0 - 1e-6 and bb[3] <= fy1 + 1e-6


def test_missing_rows_handles_absent_item_and_balloon_small_box_rem_ot_0284_0286() -> None:
    bom = Bom(
        root="ASM",
        items={
            "ASM": AsmItem(part_number="ASM", kind="assembly", description="Top"),
            "P1": AsmItem(part_number="P1", kind="part", description="Part 1", mesh="P1.glb"),
        },
        lines=[BomLine(id="L001", parent="ASM", child="P1", find=1)],
    )
    d = AssemblyDraft(id="d_miss", root="ASM", revision="A", ebom=bom, mbom=bom)
    rows_with_missing_item = [
        {"find": 1, "part_number": "P1", "description": "Part 1", "qty": 1, "unit": "ea", "line": "L001"},
        {"find": 2, "part_number": "UNKNOWN_PN", "description": "Unknown", "qty": 1, "unit": "ea", "line": "L999"},
    ]
    with patch.object(drawing, "_build_rows", return_value=rows_with_missing_item):
        so = drawing.assembly_sheet(d, "ASM", {"P1": M.box(20, 20, 20)}, strict_balloons=True, date="2026-01-01")
    assert any("find 2" in t.s for t in so.sheet.texts() if t.kind == "note")

    box = (100.0, 100.0, 118.0, 118.0)  # intentionally very small box with r=4.0
    ext = (105.0, 105.0, 113.0, 113.0)
    placed = drawing.place_balloons([(1, 109.0, 109.0, "L001")], ext, box, r=4.0, min_sep=10.0)
    assert len(placed) == 1
    _, (bx, by) = placed[0]
    assert box[0] <= bx <= box[2] and box[1] <= by <= box[3]
