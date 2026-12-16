"""Regression tests for REM-OT-0827, REM-OT-0826, REM-OT-0843, REM-OT-0842 in src/mfgr/drawing/layout.py."""

from __future__ import annotations

import numpy as np

from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.gdt import Fcf
from mfgr.drawing.layout import BALLOON_R, Layout, no_overlaps
from mfgr.drawing.sheet import Circle, Poly, Sheet, Text
from mfgr.drawing.views import View
from mfgr.model import Characteristic, Confidence, SamplingRule


def _char(cid: str, desc: str = "x", nom: float = 10.0) -> Characteristic:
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


def test_text_clear_of_view_honours_keepout_boxes():
    """REM-OT-0827: _text_clear_of_view must reject rectangles overlapping owner='keepout'."""
    sh = Sheet(420.0, 297.0, "A3")
    tb = (280.0, 10.0, 410.0, 60.0)
    lay = Layout(sh, (10.0, 10.0, 410.0, 287.0), [tb], {})
    v = View(
        "front",
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        bbox=(0.0, 0.0, 50.0, 50.0),
        scale=1.0,
        ox=260.0,
        oy=15.0,
    )
    assert lay._text_clear_of_view(v, (300.0, 20.0, 320.0, 30.0)) is False
    assert lay._text_clear_of_view(v, (100.0, 100.0, 120.0, 110.0)) is True


def test_angle_dim_plain_angle_ann_keeps_numeric_text_and_skips_balloons():
    """REM-OT-0826: Ann.char_ids is a @property returning [] for plain angle Anns (not a method)."""
    sh = Sheet(420.0, 297.0, "A3")
    lay = Layout(sh, (10.0, 10.0, 410.0, 287.0), [], {})
    v = View(
        "top",
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        bbox=(-30.0, -30.0, 30.0, 30.0),
        scale=2.0,
        ox=200.0,
        oy=150.0,
    )
    plain_ann = Ann("A1", "linear", "top", [[Val(45.0, unit="deg", ref=True)]])
    assert isinstance(plain_ann.char_ids, list) and plain_ann.char_ids == []

    lay.angle_dim(v, 0.0, 0.0, 0.0, 45.0, 20.0, ann=plain_ann)
    texts = [p.s for p in sh.prims if isinstance(p, Text)]
    assert "45°" in texts
    assert "(45)" not in texts
    assert not any(isinstance(p, Circle) and p.tag and "balloon" in p.tag for p in sh.prims)
    assert "A1" not in lay.placed


def test_fix_crossed_balloons_purges_old_balloon_without_duplicating_or_wiping_fcf_callout():
    """REM-OT-0843: re-placing crossed balloons purges stale :b prims/rects and keeps FCF callout intact."""
    c1 = _char("C001", "Hole dia", 10.0)
    c2 = _char("C002", "True position", 0.0)
    fcf = Fcf(0.0, unit="gdt", sym="⌖", tol=0.2, datums="A │ B", chars=[c2])
    ann = Ann("L1", "callout", "front", [[Val(10.0, prefix="Ø", chars=[c1])], [fcf]], target=(120.0, 120.0))

    sh = Sheet(420.0, 297.0, "A3")
    lay = Layout(sh, (10.0, 10.0, 410.0, 287.0), [], {"C001": 1, "C002": 2})
    v = View(
        "front",
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        bbox=(0.0, 0.0, 50.0, 50.0),
        scale=1.0,
        ox=100.0,
        oy=100.0,
    )
    lay.callout(v, ann)
    b_rects_before = [q for q, o in lay.rects if o == "L1:b"]
    assert len(b_rects_before) == 1
    b0 = b_rects_before[0]
    bx = (b0[0] + b0[2]) / 2.0
    # Draw a later dimension extension line straight through the placed balloon
    lay.line(bx, b0[1] - 10.0, bx, b0[3] + 10.0, owner="D99")
    assert "L1" in lay.crossed_balloons()

    lay.fix_crossed_balloons()
    assert lay.crossed_balloons() == []
    b_rects_after = [q for q, o in lay.rects if o == "L1:b"]
    assert len(b_rects_after) == 1 and b_rects_after[0] != b0
    b_prims = [p for p in sh.prims if getattr(p, "owner", None) == "L1:b"]
    assert len(b_prims) == 2  # one stadium Poly + one balloon Text, zero stale duplicates
    # Callout text & FCF frame lines (owner == 'L1') remain intact
    assert any(getattr(p, "owner", None) == "L1" for p in sh.prims)
    assert len(lay.placed["L1"].balloons) == 2


def test_no_overlaps_detects_text_overlapping_stadium_range_balloon():
    """REM-OT-0842: stadium Poly range balloons must be checked by no_overlaps (LAY-02 parity)."""
    sh = Sheet(420.0, 297.0, "A3")
    lay = Layout(sh, (10.0, 10.0, 410.0, 287.0), [], {"C001": 1, "C002": 2, "C003": 3})
    c1, c2, c3 = _char("C001"), _char("C002"), _char("C003")
    ann = Ann("L1", "callout", "front", [[Val(10.0, chars=[c1, c2, c3])]])
    lay.draw_balloons(ann, ["C001", "C002", "C003"], (100.0, 100.0 - BALLOON_R, 120.0, 100.0 + BALLOON_R))
    assert any(isinstance(p, Poly) and p.tag and "balloon" in p.tag for p in sh.prims)

    # Place a dimension text overlapping the right wing of the stadium balloon (not the center)
    stadium = next(p for p in sh.prims if isinstance(p, Poly) and p.tag and "balloon" in p.tag)
    x_right = max(pt[0] for pt in stadium.pts)
    sh.add(Text(x_right - 0.5, 100.0, "25.0", 3.5, anchor="start", owner="D1"))

    issues = no_overlaps(sh)
    assert any("overlaps balloon 1-3" in msg for msg in issues), issues
