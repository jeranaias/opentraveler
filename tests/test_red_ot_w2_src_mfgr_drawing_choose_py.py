"""Regression tests for OT-W2-DRAWING-CHOOSE-PY.

Covers:
  - REM-OT-0640: half_scale returns None when no standard scale <= s/2; hard_failures enforces min standard scale
  - REM-OT-0637: Cand.log() safely formats arbitrary finding objects lacking .severity.value/.rule/.message
  - REM-OT-0634: hard_failures / choose tolerate missing or None attempt.problems
  - REM-OT-0635: Symmetric 1e-9 epsilon tolerances on share, fill floor, and fill ceiling
  - REM-OT-0636: Structured constraint evaluation without fragile English substring matching
  - REM-OT-0638: Deque iteration without mutating iterated list and compare=False on Cand.attempt
"""

from __future__ import annotations

from types import SimpleNamespace

import mfgr.drawing.choose as choose


def test_half_scale_returns_none_without_fabricating_nonstandard_scale():
    scales = [1.0, 0.5, 0.2, 0.1]
    assert choose.half_scale(0.1, scales) is None
    assert choose.half_scale(1.0, []) is None

    attempt = SimpleNamespace(iso_scale=0.05, problems=None, view_share=0.5, view_width_share=0.6, fill=0.6)
    hard = choose.hard_failures(attempt, [], 0.1, scales)
    assert any("below minimum standard scale" in h for h in hard)


def test_cand_log_handles_arbitrary_findings_and_none_problems():
    cand = choose.Cand(
        size="A3",
        scale=1.0,
        iso_max=0.5,
        iso_top=False,
        attempt=SimpleNamespace(iso_scale=0.5, problems=None),
        found=[SimpleNamespace(severity="warn", message="x"), "raw-finding"],
        score=100,
    )
    entry = cand.log()
    assert entry["problems"] == []
    assert entry["lint"] == ["warn ? x", "? ? raw-finding"]


def test_epsilon_tolerances_and_structured_soft_classification():
    at_boundary = SimpleNamespace(
        problems=None,
        iso_scale=0.5,
        view_share=choose.VIEW_SHARE_FLOOR - 1e-11,
        view_width_share=choose.VIEW_WIDTH_SHARE_FLOOR - 1e-11,
        fill=choose.FILL_FLOOR - 1e-11,
    )
    assert choose.hard_failures(at_boundary, [], 1.0, [1.0, 0.5]) == []

    at_ceil = SimpleNamespace(problems=[], iso_scale=0.5, fill=choose.FILL_CEIL + 1e-11)
    assert choose.hard_failures(at_ceil, [], 1.0, [1.0, 0.5]) == []


def test_choose_handles_notes_rerun_and_uncomparable_attempts():
    class _WeirdAttempt:
        def __init__(self, iso_max, iso_top):
            self.iso_scale = iso_max
            self.iso_top = iso_top
            self.problems = ["notes clipped near isometric"] if not iso_top else []
            self.view_share = 0.08
            self.view_width_share = 0.5
            self.fill = 0.5

        def __eq__(self, other):
            raise AssertionError("Cand.attempt must not participate in equality comparisons")

    seen = []

    def _render(size, s, iso_max, iso_top):
        seen.append((size, s, iso_max, iso_top))
        return _WeirdAttempt(iso_max, iso_top)

    best, log = choose.choose(
        sizes=["A3"],
        scales=[1.0, 0.5],
        prefits=lambda size, s: True,
        render=_render,
        fits=lambda at, size: [],
        lint=lambda at, size: [],
    )
    assert best is not None
    assert (seen[0][2], seen[0][3]) == (0.5, False)
    assert ("A3", 1.0, 0.5, True) in seen
    assert ("A3", 1.0, 1.0, False) in seen
    assert len(log) >= 3
