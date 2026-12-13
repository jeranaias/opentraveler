"""Regression tests for ``src/mfgr/exports/units.py`` (Wave 2)."""

from __future__ import annotations

import pytest

from mfgr.exports import units as U
from mfgr.model import Characteristic, Confidence, SamplingRule


def _char(nominal: float, plus: float, minus: float, *, desc: str = "Width", unit: str = "mm",
          gauge: str = "caliper") -> Characteristic:
    return Characteristic(
        id="C001",
        feature_id="F001",
        description=desc,
        nominal=nominal,
        plus=plus,
        minus=minus,
        unit=unit,  # type: ignore[arg-type]
        gauge=gauge,
        sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=0.95, ready=True),
    )


def test_fmt_uses_round_half_up_matching_length() -> None:
    req = U.Requirement("mm", 10.0, 10.05, 9.95, 0.05, 0.05, decimals=2)
    assert req.fmt(10.005) == "10.01"
    assert req.fmt(10.025) == "10.03"
    assert req.fmt(-0.0) == "0.00"


def test_is_attribute_tolerates_none_description_and_thread_depth() -> None:
    c_none = Characteristic.model_construct(
        id="C1", feature_id="F1", description=None, nominal=6.0, plus=0.0, minus=0.0,
        unit="mm", gauge="caliper", sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=0.9, ready=True),
    )
    assert U.is_attribute(c_none) is False

    c_depth = _char(12.0, 0.0, 0.0, desc="M6 thread depth", gauge="depth mic")
    assert U.is_attribute(c_depth) is False

    c_thread = _char(6.0, 0.0, 0.0, desc="M6x1 thread", gauge="thread gauge")
    assert U.is_attribute(c_thread) is True


def test_scale_invariant_inward_rounding_and_clamped_flag_and_non_finite_rejection() -> None:
    # Exact multiple of 25.4 mm at large magnitude must not suffer ULP inward creep
    r_big = U.requirement(_char(254000.0, 0.0, 0.0), "in")
    assert (r_big.lower, r_big.upper) == (10000.0, 10000.0)

    # Unilateral 30.000 +0.021/-0.000 in inches clamps nominal to 1.1812 and sets nominal_clamped=True
    r_uni = U.requirement(_char(30.0, 0.021, 0.0), "in")
    assert (r_uni.nominal, r_uni.lower, r_uni.upper) == (1.1812, 1.1812, 1.1819)
    assert r_uni.nominal_clamped is True

    # Negative tolerance or non-finite nominal raises UnitsError
    with pytest.raises(U.UnitsError):
        U.requirement(Characteristic.model_construct(
            id="C001", feature_id="F001", description="Width", nominal=10.0, plus=-0.01, minus=0.0,
            unit="mm", gauge="caliper", sampling=SamplingRule(kind="all"), confidence=Confidence(score=0.95, ready=True),
        ), "mm")
    with pytest.raises(U.UnitsError):
        U.requirement(Characteristic.model_construct(
            id="C001", feature_id="F001", description="Width", nominal=float("nan"), plus=0.1, minus=0.1,
            unit="mm", gauge="caliper", sampling=SamplingRule(kind="all"), confidence=Confidence(score=0.95, ready=True),
        ), "mm")


def test_length_inch_uses_round_half_up_and_handles_non_finite_and_invalid_units() -> None:
    assert U.length(6.35, "in") == "0.250"
    assert U.length(25.4 * 0.1255, "in") == "0.126"
    assert U.length(float("nan"), "in") == "nan"
    with pytest.raises(U.UnitsError):
        U.length(10.0, "cm")  # type: ignore[arg-type]
