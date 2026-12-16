"""Wave 2 regression tests for titleblock.py (OT-W2-INF-DRAWING-TITLEBLOCK-PY-P2)."""

from __future__ import annotations

from mfgr.drawing.sheet import Poly, Rect, Sheet
from mfgr.drawing.titleblock import (
    _draw_asme_title_block_detail,
    draw_asme_title_block,
    draw_continuation_title_block,
)


def _filled_polys(sh: Sheet) -> list[Poly]:
    return [p for p in sh.prims if isinstance(p, Poly) and getattr(p, "fill_rgb", None)]


def test_rem_ot_0982_asme_size_cell_honors_explicit_size():
    sh = Sheet(420.0, 297.0, "A3")
    _draw_asme_title_block_detail(
        sh,
        part_number="PN-SIZE",
        revision="B",
        description="BRACKET",
        material="AL 6061",
        finish="NONE",
        scale="1:1",
        sheet_no="1/2",
        date="2026-01-01",
        size="A1",
        owner="ACME",
    )
    texts = [t.s for t in sh.texts()]
    assert "A1" in texts

    sh2 = Sheet(594.0, 420.0, "A2")
    draw_asme_title_block(
        sh2,
        part_number="PN-SIZE-2",
        revision="A",
        description="ASSY",
        material="7075-T6",
        finish="CLEAR",
        scale="1:2",
        sheet_no="1/1",
        date="2026-01-01",
        size="A4",
    )
    assert "A4" in [t.s for t in sh2.texts()]


def test_rem_ot_0992_framed_asme_and_continuation_clamp_within_frame():
    sh = Sheet(297.0, 210.0, "A4")
    narrow_frame: Rect = (14.0, 14.0, 140.0, 196.0)
    r_tb = draw_asme_title_block(
        sh,
        frame=narrow_frame,
        part_number="PN-FRAME",
        revision="C",
        description="NARROW FRAMED BLOCK",
        material="STEEL",
        finish="OXIDE",
        scale="1:1",
        sheet_no="1/3",
        date="2026-01-01",
        size="A4",
        width=196.0,
    )
    assert r_tb[0] >= narrow_frame[0] - 1e-6
    assert r_tb[2] <= narrow_frame[2] + 1e-6

    sh_cont = Sheet(297.0, 210.0, "A4")
    r_cont = draw_continuation_title_block(
        sh_cont,
        frame=narrow_frame,
        part_number="PN-FRAME",
        revision="C",
        description="CONT SHEET",
        owner="ACME",
        project="PRJ",
        scale="1:1",
        sheet_no="2/3",
        date="2026-01-01",
        size="A4",
        width=196.0,
    )
    assert r_cont[0] >= narrow_frame[0] - 1e-6
    assert r_cont[2] <= narrow_frame[2] + 1e-6


def test_rem_ot_0989_0988_0991_0990_unsigned_and_whitespace_signatures_and_continuation_status():
    sh = Sheet(420.0, 297.0, "A3")
    _draw_asme_title_block_detail(
        sh,
        part_number="PN-SIG",
        revision="A",
        description="DETAIL",
        material="TI-6AL-4V",
        finish="PASSIVATE",
        scale="1:1",
        sheet_no="1/1",
        date="2026-01-01",
        size="A3",
        checked_by="   ",
        approved_by="\t",
        status="RELEASED",
    )
    texts = [t.s for t in sh.texts()]
    assert "RELEASED" not in texts
    assert any("CHECK PRINT" in s for s in texts)
    assert texts.count("PENDING") >= 2

    sh_cont = Sheet(420.0, 297.0, "A3")
    draw_continuation_title_block(
        sh_cont,
        frame=(14.0, 14.0, 406.0, 283.0),
        part_number="PN-CONT",
        revision="B",
        description="CONT",
        owner="ACME",
        project="PRJ",
        scale="1:2",
        sheet_no="2/2",
        date="2026-01-01",
        size="A3",
        checked_by="  ",
        approved_by=" ",
        release_status="RELEASED",
        status="IN REVIEW",
    )
    cont_texts = [t.s for t in sh_cont.texts()]
    cont_joined = " ".join(cont_texts)
    assert "RELEASED" not in cont_joined
    assert "IN REVIEW" in cont_joined or "CHECK PRINT" in cont_joined
    # Status fill polygon must not be green when unsigned
    fills = [p.fill_rgb for p in _filled_polys(sh_cont) if p.fill_rgb]
    assert fills
    assert all(not (rgb[1] > rgb[0] + 0.1 and rgb[1] > rgb[2] + 0.1) for rgb in fills)


def test_rem_ot_0995_empty_tolerance_lines_and_whitespace_description():
    sh = Sheet(420.0, 297.0, "A3")
    rect = draw_asme_title_block(
        sh,
        part_number="PN-EMPTY-DESC",
        revision="A",
        description="   ",
        material="6061",
        finish="NONE",
        scale="1:1",
        sheet_no="1/1",
        date="2026-01-01",
        size="A3",
        tolerance_lines=(),
    )
    assert rect[2] > rect[0]
    assert "PN-EMPTY-DESC" in [t.s for t in sh.texts()]
