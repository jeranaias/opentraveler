"""Regression tests for REM-OT-1130 and REM-OT-1131 in mfgr.exports.units."""

from __future__ import annotations

import pytest

from mfgr.exports import units as U
from mfgr.model import Characteristic, Confidence, SamplingRule


def _char(nominal: float, plus: float, minus: float) -> Characteristic:
    return Characteristic(
        id="C001",
        feature_id="F001",
        description="Tight slot",
        nominal=nominal,
        plus=plus,
        minus=minus,
        unit="mm",
        gauge="micrometer",
        sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=0.95, ready=True),
    )


def test_mm_zone_that_closes_raises_units_error() -> None:
    """REM-OT-1130: mm branch must guard upper < lower instead of printing inverted limits."""
    with pytest.raises(U.UnitsError):
        U.requirement(_char(1.0005, 0.0001, 0.0001), "mm")


@pytest.mark.parametrize(
    ("nominal", "plus", "minus"),
    [
        (10.0004, 0.0052, 0.0052),
        (10.0, 0.0056, 0.0056),
        (10.0006, 0.0004, 0.0004),
        (30.0, 0.021, 0.0),
    ],
)
def test_mm_plus_minus_matches_floored_ceiled_limits(nominal: float, plus: float, minus: float) -> None:
    """REM-OT-1131: plus/minus in text() must never exceed limits_text() bounds."""
    req = U.requirement(_char(nominal, plus, minus), "mm")
    assert req.lower <= req.nominal <= req.upper
    assert round(req.nominal + req.plus, req.decimals) == pytest.approx(req.upper, abs=1e-9)
    assert round(req.nominal - req.minus, req.decimals) == pytest.approx(req.lower, abs=1e-9)
    assert req.plus >= 0.0 and req.minus >= 0.0
    assert req.upper <= nominal + plus + 1e-9
    assert req.lower >= nominal - minus - 1e-9
