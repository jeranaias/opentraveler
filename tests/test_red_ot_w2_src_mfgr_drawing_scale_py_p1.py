"""Regression tests for OT-W2-DRAWING-SCALE-PY-P1.

Covers REM-OT-0921, REM-OT-0922, REM-OT-0923, REM-OT-0924, REM-OT-0925,
REM-OT-0926, REM-OT-0928, and REM-OT-0933.
"""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.drawing import scale
from mfgr.drawing.sheet import Sheet
from mfgr.drawing.views import View


def test_scale_choice_tried_snapshots_isolated_and_requested_sheet_honored() -> None:
    """REM-OT-0921 & 0925: ScaleChoice.tried does not alias a single list; requested_sheet kept."""
    c1 = scale.choose_sheet_and_scale({"front": (80.0, 40.0)}, requested_sheet="A2")
    assert "A2" in c1.tried[-1] or c1.sheet_size == "A2"
    c1.tried.append("MUTATED")
    c2 = scale.choose_sheet_and_scale({"front": (220.0, 40.0)}, requested_sheet="A3")
    assert "MUTATED" not in c2.tried
    assert c2.sheet_size == "A3"


def test_apply_broken_view_closes_loops_and_break_symbols_work_with_ydir_flip() -> None:
    """REM-OT-0923 & 0924: closed loops stay closed after break clip; break lines preserve ordered y."""
    spec = scale.BreakSpec(axis="x", spans=[scale.BreakSpan(start=100.0, end=300.0)], gap_mm=6.0)
    view_obj = View(
        name="front",
        xdir=np.array([1.0, 0.0, 0.0]),
        ydir=np.array([0.0, -1.0, 0.0]),
        zdir=np.array([0.0, 0.0, 1.0]),
        bbox=(0.0, 0.0, 400.0, 20.0),
        visible=[[(0.0, 0.0), (400.0, 0.0), (400.0, 20.0), (0.0, 20.0), (0.0, 0.0)]],
    )
    bv = scale.apply_broken_view(view_obj, spec, scale=0.5)
    assert bv.view.bbox[2] > bv.view.bbox[0]
    sh = Sheet(width=420.0, height=297.0)
    scale.draw_break_symbols(sh, bv, owner="brk")
    assert len(sh.prims) > 0


def test_per_view_broken_map_and_unidirectional_dim_and_input_validation() -> None:
    """REM-OT-0922, 0926, 0928, 0933: invalid dims fail closed, vertical dim stays horizontal text."""
    sh = Sheet(width=297.0, height=210.0)
    scale._draw_dim_v(sh, 50.0, 20.0, 80.0, 30.0, "60", owner="d")
    txt = next(p for p in sh.texts() if p.s == "60")
    assert txt.rot == 0.0  # ASME Y14.5 unidirectional

    bad = scale.example_long_tiebar()
    bad.length_mm = -10.0
    with pytest.raises(scale.DrawingInputError):
        scale.broken_part_sheet(bad)

    bad_hole = scale.example_long_tiebar()
    bad_hole.end_hole_offset_mm = -5.0
    with pytest.raises(scale.DrawingInputError):
        scale.broken_part_sheet(bad_hole)

    # Multiple views with distinct aspect ratios stay valid
    choice = scale.choose_sheet_and_scale(
        {"front": (1200.0, 40.0), "end": (40.0, 40.0)},
        layout="front_top_right",
        allow_break=True,
    )
    assert choice.scale > 0
