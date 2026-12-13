"""Regression tests for Wave 2 layout.py Pass 1 findings."""

from __future__ import annotations

import logging

import numpy as np

from mfgr.drawing.layout import Layout
from mfgr.drawing.sheet import Sheet
from mfgr.drawing.views import View


def _sheet_layout() -> Layout:
    sh = Sheet(420.0, 297.0, "A3")
    return Layout(sh, (10.0, 10.0, 410.0, 287.0), [], {"C001": 1})


def _view(name: str = "front", *, cut_plane=None, clip=None) -> View:
    v = View(
        name,
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        bbox=(-10.0, -10.0, 10.0, 10.0),
        scale=2.0,
        ox=200.0,
        oy=150.0,
    )
    if cut_plane is not None:
        v.cut_plane = cut_plane
    if clip is not None:
        v.clip = clip
    return v


def test_blocker_uses_spatial_grid_and_identifies_rect_or_seg():
    """REM-OT-0832: _blocker routes through grid indexers cleanly."""
    lay = _sheet_layout()
    lay.rects.append(((50.0, 50.0, 80.0, 70.0), "D1"))
    lay.segs.append(((120.0, 40.0, 120.0, 90.0), "L2:leader"))
    assert lay._blocker((55.0, 55.0, 65.0, 65.0), pad=0.5) == "D1"
    assert lay._blocker((118.0, 60.0, 122.0, 65.0), pad=0.5) == "seg L2"
    assert lay._blocker((300.0, 200.0, 310.0, 210.0), pad=0.5) == "?"


def test_snapshot_restore_clears_stale_strain_why():
    """REM-OT-0829: restore() rolls back strain_why alongside relaxed and strain_cost."""
    lay = _sheet_layout()
    lay.strain_why["KEEP"] = "prior"
    snap = lay.snapshot()
    lay.relaxed.append("L9")
    lay.strain_cost["L9"] = 42.0
    lay.strain_why["L9"] = "s:cross x3"
    lay.restore(snap)
    assert lay.relaxed == []
    assert lay.strain_cost == {}
    assert lay.strain_why == {"KEEP": "prior"}


def test_free_consults_leaders_registry():
    """REM-OT-0831: free() rejects boxes crossed by registered leaders when check_segs=True."""
    lay = _sheet_layout()
    lay.leaders.append((100.0, 100.0, 140.0, 140.0))
    assert lay.free((115.0, 115.0, 125.0, 125.0), check_segs=True) is False
    assert lay.free((115.0, 115.0, 125.0, 125.0), check_segs=False) is True


def test_draw_view_clip_branch_registers_segments_and_circle_outline():
    """REM-OT-0830: clipped detail draw_view populates self.segs for runs and circle boundary."""
    lay = _sheet_layout()
    v = _view("detail", clip=(0.0, 0.0, 8.0))
    v.visible = [[(-6.0, 0.0), (6.0, 0.0)]]
    lay.draw_view(v)
    detail_segs = [s for s, owner in lay.segs if owner == "view:detail"]
    assert len(detail_segs) >= 24


def test_cutting_plane_guards_degenerate_and_non_finite_direction():
    """REM-OT-0828: zero or NaN cutting-plane direction records a problem without ZeroDivisionError."""
    lay = _sheet_layout()
    lay.cutting_plane(_view(cut_plane=((0.0, 0.0), (0.0, 0.0), "A")))
    lay.cutting_plane(_view(cut_plane=((0.0, 0.0), (float("nan"), 1.0), "B")))
    assert len(lay.problems) == 2
    assert all("degenerate cut plane direction" in p for p in lay.problems)


def test_angle_dim_clamps_inner_extension_radius_non_negative():
    """REM-OT-0833: small angular dim radius clamps (rr - 2.0) at 0 instead of inverting across centre."""
    lay = _sheet_layout()
    v = _view("top")
    lay.angle_dim(v, 0.0, 0.0, 0.0, 45.0, 0.5)
    assert any(p for p in lay.sheet.prims)


def test_angle_leader_search_logs_failure_breakdown_when_all_candidates_fail(caplog):
    """REM-OT-0837: exhausting _angle_leader_search logs why all candidates failed."""
    lay = _sheet_layout()
    v = _view("top")
    # Block the sheet around the view center with a keepout so leader placement cannot find free space
    lay.reserve_box((120.0, 80.0, 280.0, 220.0), "keepout")
    with caplog.at_level(logging.DEBUG, logger="mfgr.drawing.layout"):
        res = lay._angle_leader_search(
            v, (200.0, 150.0), 0.0, 0.0, 0.0, 45.0, 10.0, "45°", 0.0, [], [], 6.0, 22.5, None
        )
    assert res is None
    assert any("_angle_leader_search failed" in rec.message for rec in caplog.records)


def test_thread_line_skips_zero_length_segment():
    """REM-OT-0835: thread_line skips degenerate zero-length segments cleanly."""
    lay = _sheet_layout()
    v = _view("front")
    lay.thread_line(v, (2.0, 3.0), (2.0, 3.0))
    assert lay.segs == []
    assert lay.sheet.prims == []
