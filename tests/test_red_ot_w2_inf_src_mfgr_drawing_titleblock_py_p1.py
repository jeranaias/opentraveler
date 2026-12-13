"""Wave 2 regression tests for titleblock.py (OT-W2-INF-DRAWING-TITLEBLOCK-PY-P1)."""

from __future__ import annotations

from mfgr.drawing.sheet import Rect, Sheet, Text
from mfgr.drawing.titleblock import (
    TITLE_EXTRA,
    _draw_asme_title_block_detail,
    _draw_revision_block_rows,
    _extra_field_maxw,
    _resolve_release_status,
    _rev_columns,
    _status_fill_rgb,
    _wrap_rev_cell,
    draw_revision_block,
    draw_title_block,
    tb_height,
    title_rect,
)


def _cell_rect(sheet: Sheet, rect: Rect) -> bool:
    return rect[2] > rect[0] and rect[3] > rect[1]


def test_rem_ot_0985_title_extra_default_immutable_and_explicit():
    assert isinstance(TITLE_EXTRA.get(), tuple)
    assert tb_height() == tb_height(extra=())
    sh = Sheet(420.0, 297.0, "A3")
    base_rect = title_rect(sh)
    tall_rect = title_rect(sh, extra=[("PROJECT", "ALPHA"), ("MASS", "1.2 kg")])
    assert tall_rect[3] > base_rect[3]
    # Calling with explicit extra must not leak into subsequent default calls
    assert title_rect(sh) == base_rect
    sh2 = Sheet(420.0, 297.0, "A3")
    draw_title_block(
        sh2,
        part_number="PN-1",
        revision="A",
        description="TEST PART",
        material="6061-T6",
        finish="NONE",
        scale="1:1",
        sheet_no="1/1",
        date="2026-01-01",
        size="A3",
        extra=[("MASS", "0.50 kg")],
    )
    texts = [t.s for t in sh2.texts()]
    assert any("0.50 kg" in s for s in texts)


def test_rem_ot_0986_extra_field_maxw_consistent_for_narrow_cell():
    cw = 18.0
    maxw = _extra_field_maxw(cw)
    assert 4.0 <= maxw <= cw - 3.8 + 1e-9
    sh = Sheet(420.0, 297.0, "A3")
    draw_title_block(
        sh,
        part_number="PN-2",
        revision="A",
        description="PART",
        material="ALUMINUM",
        finish="ANODIZE",
        scale="1:1",
        sheet_no="1/1",
        date="2026-01-01",
        size="A3",
        extra=[("VARIANT", "EXTRA-LONG-CUSTOM-VARIANT-LABEL-FOR-WRAP-CHECK")],
    )
    assert any("EXTRA-LONG" in t.s or "VARIANT" in t.s for t in sh.texts())


def test_rem_ot_0983_0984_0987_revision_block_clamped_positive_cols_and_wrapped():
    # Narrow columns must stay positive without negative DESC width
    cols = _rev_columns(90.0)
    assert len(cols) >= 4
    assert all(w > 0.0 for _, w, _ in cols)
    assert abs(sum(w for _, w, _ in cols) - 90.0) < 1e-6

    # Long revision description wraps and keeps font size >= floor
    fs_used, lines = _wrap_rev_cell(
        "REVISED BORE DIAMETER AND UPDATED CHAMFER CALLOUT ACROSS ENTIRE FLANGE",
        3.2,
        24.0,
    )
    assert fs_used >= 2.5
    assert len(lines) >= 2

    # Frame clamping on narrow frame keeps revision block inside frame X bounds
    sh = Sheet(297.0, 210.0, "A4")
    frame: Rect = (14.0, 14.0, 140.0, 196.0)
    rev_rect = draw_revision_block(
        sh,
        frame=frame,
        rows=[
            ("REV-01", "Z12", "LONG DESCRIPTION THAT MUST WRAP CLEANLY WITHOUT OVERFLOWING CELL", "2026-01-02", "J.DOE"),
        ],
        width=196.0,
    )
    assert _cell_rect(sh, rev_rect)
    assert rev_rect[0] >= frame[0] - 1e-6
    assert rev_rect[2] <= frame[2] + 1e-6
    assert min(t.size for t in sh.texts()) >= 2.5

    sh_rows = Sheet(297.0, 210.0, "A4")
    r_rows = _draw_revision_block_rows(
        sh_rows,
        rows=[("A", "ALL", "INITIAL RELEASE", "2026-01-01", "QA")],
        width=196.0,
    )
    assert _cell_rect(sh_rows, r_rows)


def test_rem_ot_0980_0981_release_status_gating_and_fill_color():
    # Unsigned or pre-release marker must never return RELEASED
    assert _resolve_release_status("", "", "RELEASED") != "RELEASED"
    assert _resolve_release_status("A.CHK", "", "RELEASED") != "RELEASED"
    assert _resolve_release_status("A.CHK", "B.APP", "PRELIMINARY CHECK PRINT") != "RELEASED"
    assert _resolve_release_status("A.CHK", "B.APP", "RELEASED (HOLD)") != "RELEASED"
    assert _resolve_release_status("A.CHK", "B.APP", "RELEASED") == "RELEASED"

    unsigned_rgb = _status_fill_rgb("", "", "RELEASED")
    draft_rgb = _status_fill_rgb("A.CHK", "B.APP", "CHECK PRINT")
    released_rgb = _status_fill_rgb("A.CHK", "B.APP", "RELEASED")
    # Green dominant ONLY on verified signed RELEASED
    assert released_rgb[1] > released_rgb[0]
    assert unsigned_rgb != released_rgb
    assert draft_rgb != released_rgb


def test_rem_ot_0993_empty_drawn_by_uses_auto_not_owner():
    sh = Sheet(594.0, 420.0, "A2")
    _draw_asme_title_block_detail(
        sh,
        part_number="PN-993",
        revision="A",
        description="SHELL",
        material="CARBON",
        finish="NONE",
        scale="1:2",
        sheet_no="1/1",
        date="2026-01-01",
        size="A2",
        owner="ACME COMPOSITE WORKS",
        drawn_by="",
        checked_by="E.SMITH",
        approved_by="M.JONES",
        status="CHECK PRINT",
    )
    txt_values = [t.s for t in sh.texts() if isinstance(t, Text)]
    assert "AUTO" in txt_values
    # Owner string belongs to OWNER cell, never duplicated as DRAWN signature
    assert txt_values.count("ACME COMPOSITE WORKS") == 1
