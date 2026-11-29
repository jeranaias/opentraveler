"""Ordinate values read from the bottom of the sheet (ASME unidirectional text,
checklist CON-09). On by default; MFGR_DRAWING_V2="-ordtext" (or "v1") turns it off."""

from __future__ import annotations

import numpy as np
import pytest

from test_drawing_parts import ch

from mfgr.drawing.annotate import Ann, Val
from mfgr.drawing.layout import Layout
from mfgr.drawing.sheet import Sheet, Text, rects_overlap, seg_hits_rect
from mfgr.drawing.views import View

# a crowded column like the robot bracket's pocket ordinates: values about 8.6 mm apart
XS = [0.0, 36.0, 82.6, 94.25, 113.5, 132.75, 144.4, 186.0, 218.0]


def _view(scale: float) -> View:
    v = View("top", np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0]))
    v.bbox = (0.0, 0.0, 220.0, 60.0)
    v.scale, v.ox, v.oy = scale, 40.0, 100.0
    return v


def _anns() -> list[Ann]:
    out = []
    for k, x in enumerate(XS):
        val = Val(x)
        if k in (3, 4):
            val.chars = [ch(f"C{k:03d}", f"Pocket position X {x}", x)]
        out.append(Ann(f"O{k}", "ordinate", "top", [[val]], side="top", p1=(x, 60.0), axis="x", ref=k in (2, 6)))
    return out


def _lay(monkeypatch, flag: str, scale: float = 0.5) -> tuple[Layout, list[Ann]]:
    monkeypatch.setenv("MFGR_DRAWING_V2", flag)
    anns = _anns()
    no = {c: i + 1 for i, c in enumerate(sorted({c for a in anns for c in a.char_ids}))}
    lay = Layout(Sheet(420.0, 297.0), (10.0, 10.0, 410.0, 287.0), [], no)
    lay.ordinate_side(_view(scale), "top", anns)
    return lay, anns


def _texts(lay: Layout) -> list[Text]:
    return [p for p in lay.sheet.prims if isinstance(p, Text) and p.kind == "dim"]


@pytest.mark.parametrize("flag", ["-ordtext", "v1", "bind,-ordtext"])
def test_turned_off_sets_x_ordinates_rotated(monkeypatch, flag):
    lay, _ = _lay(monkeypatch, flag)
    assert all(t.rot == 90 for t in _texts(lay))


@pytest.mark.parametrize("flag", ["", "ordtext", "bind,ordtext", "all"])  # on by default
def test_ordtext_sets_every_value_horizontal(monkeypatch, flag):
    lay, anns = _lay(monkeypatch, flag)
    ts = _texts(lay)
    assert len(ts) == len(XS)
    assert all(t.rot == 0 for t in ts)


@pytest.mark.parametrize("scale", [1.0, 0.5])  # 0.5 crowds the values onto two tiers
def test_ordtext_values_and_balloons_stay_clear(monkeypatch, scale):
    lay, anns = _lay(monkeypatch, "ordtext", scale)
    assert not lay.problems
    boxes = [(r, o) for r, o in lay.rects]
    for i, (a, oa) in enumerate(boxes):
        for b, ob in boxes[i + 1:]:
            assert not rects_overlap(a, b), f"{oa} overlaps {ob}"
    # no extension line runs through another ordinate's value or balloon
    for s, own in lay.segs:
        for r, o in boxes:
            if o.split(":")[0] == own:
                continue
            assert not seg_hits_rect(*s, r), f"line of {own} crosses {o}"


def test_ordtext_keeps_each_value_on_its_own_line_end(monkeypatch):
    lay, anns = _lay(monkeypatch, "ordtext")
    for t in _texts(lay):
        ends = [s for s, o in lay.segs if o == t.owner and abs(s[0] - s[2]) < 1e-9]
        top = max(ends, key=lambda s: max(s[1], s[3]))
        assert abs(top[0] - t.x) < 1e-6  # centred on the end of its extension line
        assert t.bbox()[1] > max(top[1], top[3])  # and beyond it


def test_ordtext_value_steps_off_a_shared_linear_extension_line(monkeypatch):
    # a linear 72 from x=24 to x=96 drawn beyond the ordinates: its extension lines run
    # through the ordinate band, so neither the 24 nor the (96) may sit across them
    monkeypatch.setenv("MFGR_DRAWING_V2", "ordtext")
    anns = [Ann(f"O{k}", "ordinate", "top", [[Val(x)]], side="top", p1=(x, 60.0), axis="x", ref=x == 96.0)
            for k, x in enumerate([0.0, 10.0, 24.0, 45.7, 60.0, 96.0, 110.0])]
    lin = Ann("E1", "linear", "top", [[Val(72.0)]], side="top", p1=(24.0, 60.0), p2=(96.0, 60.0))
    lay = Layout(Sheet(420.0, 297.0), (10.0, 10.0, 410.0, 287.0), [], {})
    v = _view(1.0)
    lay.ordinate_side(v, "top", anns, [lin])
    walls = [v.s(24.0, 0)[0], v.s(96.0, 0)[0]]
    for t in _texts(lay):
        x0, _, x1, _ = t.bbox()
        assert not any(x0 - 0.5 < w < x1 + 0.5 for w in walls), t.s


def test_ordtext_neighbours_stay_a_word_space_apart(monkeypatch):
    # the gearbox's '0' and boxed '12.5' at 1:2: frames 1.2 mm apart left the two texts
    # closer than a word space, and they read as one label '0 12.5'
    monkeypatch.setenv("MFGR_DRAWING_V2", "")
    anns = [Ann("O0", "ordinate", "top", [[Val(0.0)]], side="top", p1=(0.0, 60.0), axis="x"),
            Ann("O1", "ordinate", "top", [[Val(12.5)]], side="top", p1=(12.5, 60.0), axis="x", basic=True)]
    lay = Layout(Sheet(420.0, 297.0), (10.0, 10.0, 410.0, 287.0), [], {})
    lay.ordinate_side(_view(0.5), "top", anns)
    a, b = sorted(_texts(lay), key=lambda t: t.x)
    assert abs(a.y - b.y) < 1e-6  # one tier
    assert b.bbox()[0] - a.bbox()[2] > 0.6 * 3.5
