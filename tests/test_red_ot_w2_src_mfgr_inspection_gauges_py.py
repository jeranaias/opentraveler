"""Regression tests for OT-W2-INSPECTION-GAUGES-PY.

Covers:
  - REM-OT-1352: Distinct CMM / CMM (angle) names and explicit Gauge.unit + gauge_unit()/select_with_unit()
  - REM-OT-1355: Position tolerances routed exclusively to CMM (never caliper)
  - REM-OT-1353: Non-finite (NaN / Inf) nominal or band caught cleanly with reason
  - REM-OT-1356: Early thread/weld validation before building options; no dead inf fallback
  - REM-OT-1354: Non-positive band guarded cleanly without nonsensical negative/zero ratio messages
"""

from __future__ import annotations

import pytest

from mfgr.inspection import gauges


def test_cmm_names_unique_and_units_explicit():
    assert gauges.CMM.name == "CMM"
    assert gauges.CMM.unit == "mm"
    assert gauges.CMM_ANGLE.name == "CMM (angle)"
    assert gauges.CMM_ANGLE.unit == "deg"
    assert gauges.CMM.name != gauges.CMM_ANGLE.name

    assert len(gauges.GAUGES_BY_NAME) == 14
    assert gauges.gauge_unit("CMM") == "mm"
    assert gauges.gauge_unit("CMM (angle)") == "deg"
    assert gauges.gauge_unit("protractor") == "deg"

    name, unit, reason = gauges.select_with_unit("angle", 45.0, 0.15)
    assert name == "CMM (angle)"
    assert unit == "deg"
    assert reason is None

    tight_name, tight_unit, tight_reason = gauges.select_with_unit("angle", 45.0, 0.05)
    assert tight_name == "CMM (angle)"
    assert tight_unit == "deg"
    assert tight_reason is not None and "5.0:1" in tight_reason


def test_position_tolerance_never_routes_to_caliper():
    assert gauges.BY_TYPE["position"] == (gauges.CMM,)
    name, reason = gauges.select("position", 50.0, 0.5)
    assert name == "CMM"
    assert reason is None

    tight_name, tight_reason = gauges.select("position", 50.0, 0.01)
    assert tight_name == "CMM"
    assert tight_reason is not None and "10:1" in tight_reason


@pytest.mark.parametrize(
    ("nominal", "band"),
    [
        (float("nan"), 0.2),
        (float("inf"), 0.2),
        (float("-inf"), 0.2),
        (20.0, float("nan")),
        (20.0, float("inf")),
    ],
)
def test_non_finite_nominal_or_band_rejected(nominal, band):
    for char_type in ("hole_diameter", "thread", "weld", "unknown_kind"):
        name, reason = gauges.select(char_type, nominal, band)
        assert name == gauges.CMM.name
        assert reason is not None and "non-finite" in reason


def test_thread_and_weld_early_validation():
    assert gauges.select("thread", 10.0, 0.0) == (gauges.THREAD.name, None)
    assert gauges.select("weld", 10.0, 0.0) == (gauges.WELD.name, None)

    name_t, reason_t = gauges.select("thread", 10.0, -0.1)
    assert name_t == gauges.THREAD.name
    assert reason_t is not None and "< 0" in reason_t

    name_w, reason_w = gauges.select("weld", 10.0, -0.1)
    assert name_w == gauges.WELD.name
    assert reason_w is not None and "< 0" in reason_w


@pytest.mark.parametrize("bad_band", [0.0, -0.05])
def test_non_positive_band_returns_invalid_band_reason(bad_band):
    name, reason = gauges.select("hole_diameter", 12.0, bad_band)
    assert name == gauges.CMM.name
    assert reason is not None
    assert "<= 0" in reason
    assert "0.0:1" not in reason and "-2.5:1" not in reason
