"""Regression tests for OT-W2-INSPECTION-TOLERANCES-PY.

Covers:
  - REM-OT-1404: Step table invariants asserted on import and _lookup raises on non-finite / malformed tables
  - REM-OT-1403: Explicit DEFAULT_ANGLE_LEG_MM, sheet press-brake contract, and finite leg_mm check
  - REM-OT-1402: Explicit unit parameter in snap() and design_value() (mm vs in)
  - REM-OT-1401: restate() replaces all {nominal} placeholders using NOMINAL_DP formatting
"""

from __future__ import annotations

import math

import pytest

from mfgr.inspection import tolerances as tol


def test_step_table_invariants_and_lookup_guards():
    for table in (tol.LINEAR_STEPS, tol.EDGE_STEPS, tol.ANGLE_STEPS):
        assert math.isinf(table[-1][0]) and table[-1][0] > 0

    with pytest.raises(ValueError, match="empty"):
        tol._validate_step_table("EMPTY", ())
    with pytest.raises(ValueError, match="ascending"):
        tol._validate_step_table("BAD_ORDER", ((10.0, 0.1), (5.0, 0.2), (float("inf"), 0.5)))
    with pytest.raises(ValueError, match="inf"):
        tol._validate_step_table("NO_INF", ((10.0, 0.1), (20.0, 0.2)))
    with pytest.raises(ValueError, match="inf terminator"):
        tol._lookup(((10.0, 0.1),), 25.0)
    with pytest.raises(ValueError, match="non-finite"):
        tol.linear(float("nan"))


def test_angle_default_leg_and_finite_guard():
    assert tol.DEFAULT_ANGLE_LEG_MM == 50.0
    assert tol.angle(None) == tol.angle(tol.DEFAULT_ANGLE_LEG_MM)
    assert tol.angle(5.0, sheet=True) == tol.SHEET_BEND_DEG
    with pytest.raises(ValueError, match="non-finite"):
        tol.angle(float("nan"))
    with pytest.raises(ValueError, match="non-finite"):
        tol.angle(float("inf"), sheet=True)


def test_snap_and_design_value_support_inches_cleanly():
    assert tol.snap(22.992, unit="mm") == 23.0
    assert tol.snap(1.0004, unit="in") == 1.0
    assert tol.snap(0.2505, unit="in") == 0.25
    assert tol.design_value(1.0004, unit="inches") == 1.0
    assert tol.design_value(0.3752, unit="in") == 0.375
    assert tol.design_value(0.12345, unit="in") == 0.1235
    with pytest.raises(ValueError, match="unsupported design-value unit"):
        tol.snap(1.0, unit="cm")


def test_restate_replaces_all_placeholders_with_nominal_dp():
    text = "2X Ø{nominal} thru, counterbore {nominal} deep"
    out = tol.restate(text, 10.004, 10.0)
    assert out == "2X Ø10.00 thru, counterbore 10.00 deep"
    raw = "2X Ø10.004 thru, 10.004 spacing"
    assert tol.restate(raw, 10.004, 10.0) == raw
