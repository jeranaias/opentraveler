"""Tests for REM-OT-1350: unguarded BY_TYPE lookup in gauges.select().

gauges.select() indexes BY_TYPE[char_type] directly, so any characteristic
type not present in the mapping raises an unhandled KeyError that aborts
the entire inspection plan.  The expected fix replaces the raw lookup with
BY_TYPE.get(char_type) and falls back to (CMM,) with an explanatory reason
string so the plan can continue.
"""

import pytest

from mfgr.inspection.gauges import select


class TestSelectUnknownCharType:
    """select() must gracefully handle char_type values absent from BY_TYPE."""

    def test_unknown_type_does_not_raise_key_error(self):
        """A char_type not in BY_TYPE must not propagate a KeyError."""
        try:
            select("surface_finish", 10.0, 0.5)
        except KeyError:
            pytest.fail(
                "select() raised KeyError for unmapped char_type "
                "'surface_finish' — expected graceful fallback"
            )

    def test_unknown_type_returns_cmm_with_reason(self):
        """Fallback should return CMM as the gauge and a non-None reason."""
        gauge_name, reason = select("surface_finish", 10.0, 0.5)
        assert gauge_name == "CMM", (
            f"Expected fallback gauge 'CMM', got '{gauge_name}'"
        )
        assert reason is not None, (
            "Expected a non-None reason explaining the unmapped type fallback"
        )

    def test_fallback_reason_mentions_unmapped_type(self):
        """The reason string should reference the unmapped characteristic type."""
        _, reason = select("flatness", 5.0, 0.1)
        assert reason is not None
        assert "flatness" in reason, (
            f"Reason should mention the unmapped type 'flatness', got: {reason!r}"
        )

    def test_empty_string_type_does_not_raise(self):
        """An empty-string char_type must not crash the lookup."""
        try:
            gauge_name, reason = select("", 1.0, 0.1)
        except KeyError:
            pytest.fail(
                "select() raised KeyError for empty char_type — "
                "expected graceful fallback"
            )
        assert gauge_name == "CMM"
        assert reason is not None

    def test_known_type_still_returns_none_reason(self):
        """Regression guard: a well-known type with adequate band returns (gauge, None)."""
        gauge_name, reason = select("hole_diameter", 12.0, 1.0)
        assert reason is None, (
            f"Known type 'hole_diameter' with wide band should not produce a "
            f"reason, got: {reason!r}"
        )
        assert gauge_name is not None

    def test_unknown_type_with_tight_band_still_returns_cmm(self):
        """Even with a very tight tolerance band the fallback must not raise."""
        gauge_name, reason = select("concentricity", 20.0, 0.001)
        assert gauge_name == "CMM"
        assert reason is not None
