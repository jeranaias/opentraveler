"""choose.py: hard constraints first, then the lowest lint score among the top candidates."""

from __future__ import annotations

from types import SimpleNamespace

from mfgr.drawing.choose import DEFAULT_V2, choose, half_scale, v2
from mfgr.drawing_lint import Severity, Violation

SCALES = [10.0, 5.0, 2.0, 1.0, 0.5, 0.2, 0.1]


def _at(iso, problems=()):
    return SimpleNamespace(iso_scale=iso, problems=list(problems), fits=[])


def test_half_scale_is_a_standard_scale():
    assert half_scale(1.0, SCALES) == 0.5
    assert half_scale(5.0, SCALES) == 2.0
    assert half_scale(0.5, SCALES) == 0.2


def test_flag_parsing(monkeypatch):
    monkeypatch.setenv("MFGR_DRAWING_V2", "order")
    assert v2("order") and v2("choose") == ("choose" in DEFAULT_V2)
    # another lane's part in the list leaves the sheet-lane defaults alone (flags.v2 semantics)
    monkeypatch.setenv("MFGR_DRAWING_V2", "weldsec")
    assert v2("datums") == ("datums" in DEFAULT_V2) and v2("order") == ("order" in DEFAULT_V2)
    monkeypatch.setenv("MFGR_DRAWING_V2", "-choose")
    assert not v2("choose")
    monkeypatch.setenv("MFGR_DRAWING_V2", "v1")
    assert not v2("choose") and not v2("datums")
    monkeypatch.setenv("MFGR_DRAWING_V2", "v1,all")
    assert v2("order")
    monkeypatch.delenv("MFGR_DRAWING_V2")
    assert v2("choose") == ("choose" in DEFAULT_V2) and v2("order") == ("order" in DEFAULT_V2)


def test_lowest_score_wins_ties_to_larger_scale():
    major = [Violation("LAY-06", Severity.major, "x")]
    minor = [Violation("LAY-04", Severity.minor, "x")]
    renders = []

    def render(size, s, iso_max, iso_top):
        renders.append((size, s, iso_max, iso_top))
        return _at(s * iso_max if s >= 1 else s)

    def lint(at, size):
        return {2.0: major, 1.0: minor, 0.5: minor}.get(at.scale, [])

    def render_tagged(size, s, im, top):
        at = render(size, s, im, top)
        at.scale = s
        return at

    best, log = choose(["A3"], SCALES, lambda size, s: s <= 2.0, render_tagged, lambda at, size: [], lint)
    # 2:1 (two pictorial variants) and 1:1 (two) fill the top four; 1:1 beats 2:1 on score
    assert len([e for e in log if not e["hard"]]) == 4
    assert best.scale == 1.0 and best.score == 1
    assert all(r[1] >= 1.0 for r in renders)


def test_pictorial_below_half_scale_is_not_a_candidate():
    def render(size, s, iso_max, iso_top):
        return _at(s / 5 if s == 1.0 else s / 2)

    best, log = choose(["A3"], SCALES, lambda size, s: s <= 1.0, render, lambda at, size: [], lambda at, size: [],
                       top_n=1)
    assert best.scale == 0.5
    assert any("below half" in h for e in log for h in e["hard"])


def test_no_feasible_layout_returns_none():
    best, log = choose(["A3"], SCALES, lambda size, s: s <= 1.0, lambda *a: _at(0.5),
                       lambda at, size: ["views do not fit"], lambda at, size: [])
    assert best is None and log


def test_views_under_the_share_floor_are_not_candidates():
    # LAY-12's own measure: a candidate whose views span under the floor is rejected, and
    # smaller scales on that sheet are not rendered at all
    renders = []

    def render(size, s, iso_max, iso_top):
        renders.append((size, s))
        at = _at(s / 2)
        at.view_share = {"A3": 0.3, "C": 0.05}[size] * s
        return at

    best, log = choose(["C", "A3"], SCALES, lambda size, s: s <= 2.0, render, lambda at, size: [],
                       lambda at, size: [], top_n=2)
    assert best.size == "A3" and best.scale == 2.0
    assert {r for r in renders if r[0] == "C"} == {("C", 2.0)}  # no smaller scale on C once it is too small
    assert any(h.startswith("views span") for e in log for h in e["hard"])


def test_when_no_sheet_is_legible_the_linter_ranks_the_small_ones():
    major = [Violation("LAY-12", Severity.major, "x")]

    def render(size, s, iso_max, iso_top):
        at = _at(s * iso_max if s >= 1 else s)
        at.view_share, at.iso_max = 0.05, iso_max
        return at

    def lint(at, size):
        return major + (major if at.iso_max < 1.0 else [])  # the full-size pictorial scores better

    best, _ = choose(["C"], SCALES, lambda size, s: s <= 2.0, render, lambda at, size: [], lint)
    assert best is not None and best.scale == 2.0 and best.iso_max == 1.0 and best.score == 100
