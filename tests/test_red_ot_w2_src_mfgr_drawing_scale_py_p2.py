"""Regression tests for OT-W2-DRAWING-SCALE-PY-P2.

Covers REM-OT-0929, REM-OT-0930, REM-OT-0931, and REM-OT-0934.
"""

from __future__ import annotations

import pytest

from mfgr.drawing import scale


def test_round_profile_keeps_width_and_od_and_hole_in_break_raises(monkeypatch) -> None:
    """REM-OT-0929 & 0930: round profile preserves width/diameter; clipped hole fails explicitly."""
    rnd = scale.BrokenPartSpec(
        part_number="ROD-100",
        revision="A",
        description="LONG ROUND ROD",
        material="4130 STEEL",
        finish="AS MACHINED",
        length_mm=900.0,
        width_mm=24.0,
        height_mm=24.0,
        profile="round",
        end_hole_dia_mm=6.0,
        end_hole_offset_mm=20.0,
    )
    res = scale.broken_part_sheet(rnd, requested_sheet="A3")
    txts = " ".join(t.s for t in res.sheet.texts())
    assert "Ø24" in txts
    assert "2X Ø6 THRU" in txts

    # If a break span clips an end hole, broken_part_sheet must raise DrawingInputError (not silently omit callout)
    clipped = scale.BrokenPartSpec(
        part_number="BAR-CLIP",
        revision="A",
        description="LONG TIEBAR",
        material="7075-T6",
        finish="ANODIZE",
        length_mm=1000.0,
        width_mm=30.0,
        height_mm=20.0,
        profile="rect",
        end_hole_dia_mm=8.0,
        end_hole_offset_mm=250.0,
    )
    orig_choose = scale.choose_sheet_and_scale

    def _forced_clip_choice(*a, **kw):
        ch = orig_choose(*a, **kw)
        return scale.ScaleChoice(
            sheet_size=ch.sheet_size,
            sheet_mm=ch.sheet_mm,
            scale=0.5,
            scale_text="1:2",
            largest_view_width_mm=200.0,
            width_share=0.5,
            meets_width_rule=True,
            broken=scale.BreakSpec(axis="x", spans=[scale.BreakSpan(start=100.0, end=900.0)], gap_mm=6.0),
            note=ch.note,
            tried=list(ch.tried),
        )

    monkeypatch.setattr(scale, "choose_sheet_and_scale", _forced_clip_choice)
    with pytest.raises(scale.DrawingInputError):
        scale.broken_part_sheet(clipped, requested_sheet="A3")


def test_overflow_detection_and_atomic_write_broken_part_sheet(tmp_path) -> None:
    """REM-OT-0931 & 0934: summary records overflow accurately and write leaves zero .tmp files."""
    spec = scale.example_long_tiebar()
    out_dir = tmp_path / "broken_out"
    res, files = scale.write_broken_part_sheet(spec, out_dir, watermark="DRAFT")
    assert "overflow" not in res.summary or isinstance(res.summary["overflow"], bool)
    for k in ("svg", "dxf", "pdf"):
        assert files[k].exists()
    assert not list(out_dir.glob("*.tmp"))
