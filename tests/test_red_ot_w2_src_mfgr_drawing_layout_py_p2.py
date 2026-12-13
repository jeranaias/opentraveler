"""Regression tests for Wave 2 layout.py Pass 2 findings."""

from __future__ import annotations

import numpy as np

from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.layout import BALLOON_R, Layout, _is_datum_box_line, _is_shoulder_datum_line, no_overlaps
from mfgr.drawing.sheet import Circle, Poly, Sheet, Text
from mfgr.drawing.views import View
from mfgr.model import Characteristic, Confidence, SamplingRule


def _char(cid: str, desc: str = "dim", nom: float = 10.0) -> Characteristic:
    return Characteristic(
        id=cid,
        description=desc,
        nominal=nom,
        plus=0.1,
        minus=0.1,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.95, ready=True),
    )


def _layout() -> tuple[Sheet, Layout, View]:
    sh = Sheet(420.0, 297.0, "A3")
    lay = Layout(sh, (10.0, 10.0, 410.0, 287.0), [], {"C001": 1, "C002": 2})
    v = View(
        "front",
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        bbox=(-30.0, -30.0, 30.0, 30.0),
        scale=1.0,
        ox=200.0,
        oy=150.0,
    )
    return sh, lay, v


def test_pcd_circle_registers_ring_segments_without_blocking_interior():
    """REM-OT-0836: pcd_circle adds perimeter segments for collision avoidance while leaving interior clear."""
    sh, lay, v = _layout()
    cx_s, cy_s = v.s(0.0, 0.0)
    lay.pcd_circle(v, 0.0, 0.0, 20.0)
    assert any(isinstance(p, Circle) for p in sh.prims)
    assert len(lay.segs) == 16
    assert lay.free((cx_s - 4.0, cy_s - 4.0, cx_s + 4.0, cy_s + 4.0)) is True  # centre bore space clear
    assert lay.free((cx_s + 18.0, cy_s - 2.0, cx_s + 22.0, cy_s + 2.0)) is False  # ring perimeter protected


def test_x_ordinates_unidirectional_handles_empty_linears():
    """REM-OT-0840: _x_ordinates_unidirectional succeeds cleanly when linears=()."""
    sh, lay, v = _layout()
    c1 = _char("C001", "X 0", 0.0)
    c2 = _char("C002", "X 15", 15.0)
    a1 = Ann("O1", "ordinate", "front", [[Val(0.0, chars=[c1])]], axis="x", datum=0.0, p1=(0.0, 0.0))
    a2 = Ann("O2", "ordinate", "front", [[Val(15.0, chars=[c2])]], axis="x", datum=0.0, p1=(15.0, 0.0))
    y_out = lay._x_ordinates_unidirectional(v, "top", [a1, a2], linears=())
    assert y_out > 0.0
    assert "O1" in lay.placed and "O2" in lay.placed


def test_balloons_for_filters_zero_prefer_directions_and_empty_ids():
    """REM-OT-0838: Zero prefer vectors (0, 0) never enter balloon direction fallback."""
    sh, lay, _ = _layout()
    a_empty = Ann("D0", "linear", "front", [[Val(10.0)]])
    lay.balloons_for(a_empty, (50.0, 50.0, 70.0, 55.0), prefer=[(0, 0)])
    assert "D0" not in lay.placed

    c1 = _char("C001")
    a = Ann("D1", "linear", "front", [[Val(10.0, chars=[c1])]])
    lay.balloons_for(a, (50.0, 50.0, 70.0, 55.0), prefer=[(0, 0)])
    assert "D1" in lay.placed
    _, cx, cy = lay.placed["D1"].balloons[0]
    assert cx > 70.0  # fell back to (1, 0), never parked at (0, 0) on top of text


def test_shared_sh_datum_predicates_guard_line_indices():
    """REM-OT-0849: Shared datum box predicates handle short line lists and agree consistently."""
    assert _is_datum_box_line(["│ A │"], 0) is False
    assert _is_datum_box_line(["Ø10", "│ A │"], 1) is False
    assert _is_datum_box_line(["Ø10", "", "│ A │"], 2) is True
    assert _is_shoulder_datum_line(["Ø10", "", "│ A │"], 2) is True
    assert _is_shoulder_datum_line(["│ ⌖ │ 0.1 │ A │", "", "│ B │"], 2) is False


def test_callout_relaxed_pass_bounds_evaluations_with_candidate_cap():
    """REM-OT-0847: Relaxed callout search remains bounded under heavy clutter."""
    sh, lay, v = _layout()
    # Add heavy clutter around view edges to force relaxed pass
    for i in range(18):
        lay.segs.append(((160.0, 120.0 + i * 3.0, 240.0, 120.0 + i * 3.0), f"D{i}"))
    v.visible = [[(-30.0, -30.0), (30.0, -30.0), (30.0, 30.0), (-30.0, 30.0), (-30.0, -30.0)]]
    lay.draw_view(v)
    a = Ann("L1", "callout", "front", [[Val(10.0)]], target=(0.0, 0.0), target_r=5.0)
    lay.callout(v, a)
    assert "L1" in lay.placed


def test_notes_places_balloons_through_collision_search():
    """REM-OT-0844: notes() routes balloons via balloons_for so obstacles nudge or flag overlap."""
    sh, lay, _ = _layout()
    c1 = _char("C001")
    ann = Ann("N1", "note", None, [["TEST NOTE", Val(10.0, chars=[c1])]])
    # Block the immediate right side of the note text so (1, 0) must move or flag
    lay.reserve_box((75.0, 240.0, 160.0, 270.0), "view:front")
    lay.notes(20.0, 260.0, [("TEST NOTE 10", ann)], size=3.0)
    assert "N1" in lay.placed
    _, cx, _ = lay.placed["N1"].balloons[0]
    assert not (75.0 <= cx <= 160.0)


def test_no_overlaps_filters_balloons_inside_title_block():
    """REM-OT-0845: no_overlaps skips balloons inside tb cleanly alongside tb texts."""
    sh = Sheet(420.0, 297.0, "A3")
    tb = (280.0, 10.0, 410.0, 60.0)
    sh.add(Text(300.0, 25.0, "TITLE CELL", 3.5, layer="TEXT", owner="tb"))
    sh.add(Circle(300.0, 25.0, BALLOON_R, layer="DIMS", tag={"balloon": "1"}))
    sh.add(Poly([(340.0, 21.0), (355.0, 21.0), (355.0, 29.0), (340.0, 29.0)], layer="DIMS", tag={"balloon": "2-3"}))
    assert no_overlaps(sh, tb=tb) == []
