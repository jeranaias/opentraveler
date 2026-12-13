"""Adversarial reproducer tests for src/mfgr/inspection/tolerances.py

REM-OT-1399: NaN or non-finite nominal silently yields the loosest tolerance
             instead of being flagged.
REM-OT-1400: Description text is re-bound by numeric proximity, violating the
             'bound by Measure, never guessed by matching numbers' invariant.

These tests assert the *expected safe* behaviour.  They FAIL on the current
buggy code and PASS once the fixes are applied.
"""

from __future__ import annotations

import math

import pytest

from mfgr.inspection import tolerances


# ---------------------------------------------------------------------------
# REM-OT-1399 – non-finite / negative nominals must be rejected
# ---------------------------------------------------------------------------


class TestNonFiniteNominalRejected:
    """linear(), edge(), and angle() must raise ValueError on non-finite input."""

    @pytest.mark.parametrize("func_name", ["linear", "edge"])
    @pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
    def test_non_finite_raises_value_error(self, func_name: str, bad_value: float) -> None:
        func = getattr(tolerances, func_name)
        with pytest.raises(ValueError, match="non-finite"):
            func(bad_value)

    def test_angle_non_finite_leg_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="non-finite"):
            tolerances.angle(float("nan"))

    def test_angle_non_finite_leg_raises_value_error_inf(self) -> None:
        with pytest.raises(ValueError, match="non-finite"):
            tolerances.angle(float("inf"))

    def test_linear_nan_does_not_silently_return_loosest(self) -> None:
        """Regression guard: NaN must not fall through to the loosest tolerance."""
        with pytest.raises(ValueError):
            tolerances.linear(float("nan"))

    def test_edge_nan_does_not_silently_return_loosest(self) -> None:
        with pytest.raises(ValueError):
            tolerances.edge(float("nan"))

    def test_negative_nominal_is_abs_or_rejected(self) -> None:
        """Negative nominals: either abs-normalized (documented) or rejected.

        The current code silently takes abs().  The fix should either document
        this or raise.  We accept either:
          - ValueError for negative input, OR
          - same result as the positive equivalent (abs normalization).
        """
        neg = -42.0
        pos = 42.0
        try:
            result_neg = tolerances.linear(neg)
        except ValueError:
            return  # acceptable: negative rejected
        # If no exception, result must match the positive equivalent
        assert result_neg == tolerances.linear(pos), (
            "Negative nominal must either raise ValueError or produce the "
            "same tolerance as its absolute value"
        )


# ---------------------------------------------------------------------------
# REM-OT-1400 – restate must not guess by numeric proximity
# ---------------------------------------------------------------------------


class TestRestateBindingInvariant:
    """restate() must bind to an explicit token or exact string, not by proximity."""

    def test_restate_does_not_match_unrelated_number(self) -> None:
        """A description containing a number *close* to old but not the
        intended nominal must NOT be rewritten.

        The description mentions '10.00' which is within 0.0051 of old=10.0,
        but the description's number is a *different* measurement (e.g. a
        depth, not the width).  The function should not rewrite it.
        """
        desc = "Width 10.00 mm, depth 10.003 mm"
        # old=10.0, new=12.0 — the function should NOT rewrite the first
        # '10.00' because it was not the intended nominal.
        result = tolerances.restate(desc, 10.0, 12.0)
        # After the fix, restate should require an explicit token like
        # '{nominal}' or an exact string match.  Without one, it should
        # return the description unchanged.
        assert result == desc, (
            "restate() must not rewrite text by numeric proximity alone; "
            "it should require an explicit binding token"
        )

    def test_restate_ambiguous_match_is_not_rewritten(self) -> None:
        """When multiple numbers in the description are within the proximity
        window, the function must not arbitrarily pick one."""
        desc = "Bore 50.00 across, flange 50.001 thick"
        result = tolerances.restate(desc, 50.0, 55.0)
        # Both 50.00 and 50.001 are within 0.0051 of 50.0.
        # The function should not guess which one to rewrite.
        assert result == desc, (
            "restate() must not rewrite when multiple candidates match by "
            "proximity; require explicit binding"
        )

    def test_restate_with_explicit_token_is_rewritten(self) -> None:
        """After the fix, restate should support an explicit placeholder
        (e.g. '{nominal}') that is unambiguously replaced."""
        desc = "Width {nominal} mm, depth 10.003 mm"
        result = tolerances.restate(desc, 10.0, 12.0)
        # The explicit token must be replaced with the new value.
        assert "{nominal}" not in result, (
            "Explicit {nominal} token should be replaced"
        )
        assert "12.00" in result, (
            "The new nominal value should appear in the rewritten description"
        )

    def test_restate_no_match_returns_unchanged(self) -> None:
        """When old is None, description is returned unchanged (existing behavior)."""
        desc = "Width 10.00 mm"
        assert tolerances.restate(desc, None, 12.0) == desc

    def test_restate_same_value_returns_unchanged(self) -> None:
        """When old == new, description is returned unchanged (existing behavior)."""
        desc = "Width 10.00 mm"
        assert tolerances.restate(desc, 10.0, 10.0) == desc
