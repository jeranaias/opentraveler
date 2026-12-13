"""Reproducer tests for REM-OT-1482 and REM-OT-1483 in src/mfgr/routing/draft.py.

REM-OT-1482 (L190): Unguarded division by e.model when computing P10-P90 interval
width.  When e.model is exactly 0.0 the expression ``(e.p90 - e.p10) / e.model``
raises ZeroDivisionError instead of flagging the operation.

REM-OT-1483 (L206): Unbounded setup/run multipliers derived from the ratio
``best / e.physics`` can be zero, negative, or arbitrarily large when the
calibrated model or physics-calibrated estimate collapses, silently zeroing or
negating released operation times.
"""

import math

import pytest

from mfgr.model import Confidence
from mfgr.routing.calibration import Estimate
from mfgr.routing.draft import assess


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _base_estimates() -> dict[str, Estimate]:
    """A well-formed estimate dict with two healthy targets (setup and run)."""
    return {
        "setup": Estimate(
            physics=10.0,
            n_wc_rows=20,
            physics_cal=10.0,
            wc_ratio=1.0,
            model=10.0,
            p10=8.0,
            p90=12.0,
            nearest=10.0,
            nearest_dist=0.5,
        ),
        "run": Estimate(
            physics=5.0,
            n_wc_rows=20,
            physics_cal=5.0,
            wc_ratio=1.0,
            model=5.0,
            p10=4.0,
            p90=6.0,
            nearest=5.0,
            nearest_dist=0.5,
        ),
    }


# ---------------------------------------------------------------------------
# REM-OT-1482: Unguarded division by e.model in P10-P90 interval width
# ---------------------------------------------------------------------------

class TestRemOt1482ZeroModelDivision:
    """When e.model is exactly 0.0 the interval-width calculation must not
    crash with ZeroDivisionError; it should flag the operation instead."""

    def test_zero_model_run_does_not_crash(self):
        """e.model == 0.0 on the run target must not raise ZeroDivisionError."""
        est = _base_estimates()
        est["run"] = Estimate(
            physics=5.0,
            n_wc_rows=20,
            physics_cal=5.0,
            wc_ratio=1.0,
            model=0.0,       # <-- collapsed model
            p10=0.0,
            p90=0.0,
            nearest=5.0,
            nearest_dist=0.5,
        )
        # Should return a Confidence, not raise
        conf, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert isinstance(conf, Confidence)

    def test_zero_model_run_is_flagged_not_ready(self):
        """A collapsed model (0.0) must produce a reason and mark the op not ready."""
        est = _base_estimates()
        est["run"] = Estimate(
            physics=5.0,
            n_wc_rows=20,
            physics_cal=5.0,
            wc_ratio=1.0,
            model=0.0,
            p10=0.0,
            p90=0.0,
            nearest=5.0,
            nearest_dist=0.5,
        )
        conf, _, _ = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert not conf.ready, "Op with collapsed model should not be ready"
        assert len(conf.reasons) > 0, "Op with collapsed model should carry a reason"

    def test_zero_model_setup_does_not_crash(self):
        """e.model == 0.0 on the setup target must not raise ZeroDivisionError."""
        est = _base_estimates()
        est["setup"] = Estimate(
            physics=10.0,
            n_wc_rows=20,
            physics_cal=10.0,
            wc_ratio=1.0,
            model=0.0,       # <-- collapsed model
            p10=0.0,
            p90=0.0,
            nearest=10.0,
            nearest_dist=0.5,
        )
        conf, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert isinstance(conf, Confidence)

    def test_zero_model_setup_is_flagged_not_ready(self):
        """A collapsed model on setup must produce a reason and mark the op not ready."""
        est = _base_estimates()
        est["setup"] = Estimate(
            physics=10.0,
            n_wc_rows=20,
            physics_cal=10.0,
            wc_ratio=1.0,
            model=0.0,
            p10=0.0,
            p90=0.0,
            nearest=10.0,
            nearest_dist=0.5,
        )
        conf, _, _ = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert not conf.ready, "Op with collapsed setup model should not be ready"
        assert len(conf.reasons) > 0, "Op with collapsed setup model should carry a reason"

    def test_healthy_estimates_still_pass(self):
        """Sanity: well-formed estimates should remain ready (no regression)."""
        est = _base_estimates()
        conf, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert conf.ready, "Healthy estimates should produce a ready op"
        assert s_mult > 0
        assert r_mult > 0


# ---------------------------------------------------------------------------
# REM-OT-1483: Unbounded setup/run multipliers can zero or negate times
# ---------------------------------------------------------------------------

class TestRemOt1483UnboundedMultipliers:
    """The multipliers s_mult and r_mult returned by assess() must stay within
    a sane band so that released operation times are never zeroed or negated."""

    def test_multipliers_are_positive(self):
        """s_mult and r_mult must be strictly positive."""
        est = _base_estimates()
        _, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert s_mult > 0, f"s_mult must be positive, got {s_mult}"
        assert r_mult > 0, f"r_mult must be positive, got {r_mult}"

    def test_multipliers_within_upper_bound(self):
        """s_mult and r_mult must not exceed a reasonable upper bound (4.0)."""
        est = _base_estimates()
        _, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert s_mult <= 4.0, f"s_mult {s_mult} exceeds upper bound 4.0"
        assert r_mult <= 4.0, f"r_mult {r_mult} exceeds upper bound 4.0"

    def test_multipliers_within_lower_bound(self):
        """s_mult and r_mult must not drop below a reasonable floor (0.25)."""
        est = _base_estimates()
        _, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert s_mult >= 0.25, f"s_mult {s_mult} below floor 0.25"
        assert r_mult >= 0.25, f"r_mult {r_mult} below floor 0.25"

    def test_extreme_model_over_physics_clamped(self):
        """When the model predicts 100x the physics time, the multiplier must
        be clamped rather than producing an absurd operation time."""
        est = _base_estimates()
        est["run"] = Estimate(
            physics=5.0,
            n_wc_rows=20,
            physics_cal=5.0,
            wc_ratio=1.0,
            model=500.0,     # 100x physics
            p10=400.0,
            p90=600.0,
            nearest=5.0,
            nearest_dist=0.5,
        )
        _, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert r_mult <= 4.0, (
            f"r_mult {r_mult} is unreasonably large; "
            "multiplier should be clamped to a sane band"
        )

    def test_tiny_model_over_physics_clamped(self):
        """When the model predicts near-zero time, the multiplier must not
        collapse the operation time to zero."""
        est = _base_estimates()
        est["run"] = Estimate(
            physics=5.0,
            n_wc_rows=20,
            physics_cal=5.0,
            wc_ratio=1.0,
            model=0.01,      # 0.002x physics
            p10=0.005,
            p90=0.02,
            nearest=5.0,
            nearest_dist=0.5,
        )
        _, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert r_mult >= 0.25, (
            f"r_mult {r_mult} is unreasonably small; "
            "multiplier should be clamped to a sane floor"
        )

    def test_extreme_setup_model_clamped(self):
        """Same clamping expectation for the setup multiplier."""
        est = _base_estimates()
        est["setup"] = Estimate(
            physics=10.0,
            n_wc_rows=20,
            physics_cal=10.0,
            wc_ratio=1.0,
            model=1000.0,    # 100x physics
            p10=800.0,
            p90=1200.0,
            nearest=10.0,
            nearest_dist=0.5,
        )
        _, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert s_mult <= 4.0, (
            f"s_mult {s_mult} is unreasonably large; "
            "multiplier should be clamped to a sane band"
        )

    def test_zero_physics_cal_with_model_gives_safe_multiplier(self):
        """When physics_cal is 0 but model is valid, the multiplier should
        still be positive and bounded."""
        est = _base_estimates()
        est["run"] = Estimate(
            physics=5.0,
            n_wc_rows=20,
            physics_cal=0.0,
            wc_ratio=0.0,
            model=5.0,
            p10=4.0,
            p90=6.0,
            nearest=5.0,
            nearest_dist=0.5,
        )
        _, s_mult, r_mult = assess("mill", est, [], lot=25, lot_labor=200.0)
        assert r_mult > 0, f"r_mult must be positive, got {r_mult}"
        assert r_mult <= 4.0, f"r_mult {r_mult} exceeds upper bound"
