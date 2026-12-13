"""Reproducer tests for three defects in src/mfgr/harness/multisheet.py.

REM-OT-1341  format_length_with_tol fabricates '-0' when length_tol_minus_mm is None
             and silently falls back to the symmetric tolerance for the missing bound.
REM-OT-1339  measure_wrapped_row uses zip(cols, row) which silently drops cells when
             the row has fewer elements than the column definition.
REM-OT-1338  paginate_rows raises IndexError on an empty max_body_heights sequence
             instead of using a guarded fallback.
"""

import pytest

from mfgr.harness.multisheet import (
    format_length_with_tol,
    measure_wrapped_row,
    paginate_rows,
)
from mfgr.harness.model import HarnessSpec


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _minimal_spec(**overrides) -> HarnessSpec:
    """Return a HarnessSpec with sensible defaults, overridden by *overrides*."""
    defaults = dict(
        part_number="TEST-HARNESS",
        length_tol_mm=5.0,
    )
    defaults.update(overrides)
    return HarnessSpec(**defaults)


# ---------------------------------------------------------------------------
# REM-OT-1341 — format_length_with_tol asymmetric tolerance handling
# ---------------------------------------------------------------------------

class TestFormatLengthWithTol:
    """format_length_with_tol must not fabricate '-0' and must not mix
    symmetric fallback into an asymmetric bound."""

    def test_only_plus_bound_set_omits_minus_term(self):
        """When length_tol_plus_mm is set but length_tol_minus_mm is None,
        the output must not contain a fabricated '-0' minus term."""
        spec = _minimal_spec(length_tol_plus_mm=3.0, length_tol_minus_mm=None)
        result = format_length_with_tol(spec, 100.0)
        # The minus bound is unspecified — it must not appear as '-0'
        assert "-0" not in result, (
            f"Fabricated '-0' in output: {result!r}"
        )

    def test_only_minus_bound_set_omits_plus_term(self):
        """When length_tol_minus_mm is set but length_tol_plus_mm is None,
        the output must not fabricate a plus term from spec.length_tol_mm."""
        spec = _minimal_spec(length_tol_plus_mm=None, length_tol_minus_mm=2.0)
        result = format_length_with_tol(spec, 100.0)
        # The plus bound is unspecified — should not silently use length_tol_mm (5.0)
        # The result should not contain '+5' (the symmetric fallback value)
        assert "+5" not in result, (
            f"Symmetric fallback leaked into plus term: {result!r}"
        )

    def test_both_asymmetric_bounds_set(self):
        """When both asymmetric bounds are set, they appear correctly."""
        spec = _minimal_spec(length_tol_plus_mm=3.0, length_tol_minus_mm=2.0)
        result = format_length_with_tol(spec, 250.0)
        assert "+3" in result
        assert "-2" in result
        assert "250" in result

    def test_neither_asymmetric_bound_set_uses_symmetric(self):
        """When neither asymmetric bound is set, fall back to symmetric +/- format."""
        spec = _minimal_spec(length_tol_plus_mm=None, length_tol_minus_mm=None,
                             length_tol_mm=5.0)
        result = format_length_with_tol(spec, 100.0)
        assert "+/-5" in result or "+/-" in result, (
            f"Expected symmetric fallback, got: {result!r}"
        )


# ---------------------------------------------------------------------------
# REM-OT-1339 — measure_wrapped_row silently drops cells on length mismatch
# ---------------------------------------------------------------------------

class TestMeasureWrappedRowParity:
    """measure_wrapped_row must detect or handle a row shorter than cols
    instead of silently dropping trailing cells via zip."""

    # Three columns: (name, width, alignment)
    _COLS = [
        ("WIRE ID", 18.0, "middle"),
        ("FROM", 22.0, "middle"),
        ("TO", 22.0, "middle"),
    ]

    def test_short_row_raises_or_pads(self):
        """A row with fewer cells than columns must either raise ValueError
        or pad missing cells — it must NOT silently drop them."""
        short_row = ["W01", "J1:1"]  # only 2 cells for 3 columns
        # The function should either:
        #   (a) raise ValueError for the mismatch, or
        #   (b) pad the missing cell(s) so all 3 columns are represented.
        # Current buggy code silently drops the third column via zip().
        #
        # We test by checking that the function does NOT silently succeed
        # with only 2 columns' worth of data.
        try:
            wrapped, rh = measure_wrapped_row(self._COLS, short_row)
        except ValueError:
            # Acceptable: explicit parity check raised
            return

        # If no exception, verify that all 3 columns produced wrapped content.
        # With the bug, len(wrapped) == 2 (zip stops at shortest).
        assert len(wrapped) == len(self._COLS), (
            f"Expected {len(self._COLS)} wrapped cells but got {len(wrapped)}; "
            f"short row was silently truncated"
        )

    def test_long_row_raises_or_truncates_explicitly(self):
        """A row with more cells than columns must either raise ValueError
        or explicitly truncate — not silently ignore extras without warning."""
        long_row = ["W01", "J1:1", "J2:3", "EXTRA"]  # 4 cells for 3 columns
        try:
            wrapped, rh = measure_wrapped_row(self._COLS, long_row)
        except ValueError:
            return

        # If no exception, the function should still process exactly len(cols) cells
        assert len(wrapped) == len(self._COLS), (
            f"Expected {len(self._COLS)} wrapped cells but got {len(wrapped)}"
        )

    def test_matching_length_works(self):
        """A row with exactly the right number of cells works normally."""
        good_row = ["W01", "J1:1", "J2:3"]
        wrapped, rh = measure_wrapped_row(self._COLS, good_row)
        assert len(wrapped) == len(self._COLS)
        assert rh > 0


# ---------------------------------------------------------------------------
# REM-OT-1338 — paginate_rows raises IndexError on empty max_body_heights
# ---------------------------------------------------------------------------

class TestPaginateRowsEmptyHeights:
    """paginate_rows must handle an empty max_body_heights gracefully
    instead of raising IndexError."""

    _COLS = [
        ("ID", 15.0, "middle"),
        ("DESC", 40.0, "start"),
    ]

    def test_empty_max_body_heights_does_not_raise(self):
        """Passing an empty sequence for max_body_heights must not crash
        with IndexError; it should use a sensible default or raise a
        clear ValueError."""
        rows = [["W01", "Wire from J1 to J2"], ["W02", "Wire from J3 to J4"]]
        # Current buggy code: max_body_heights[0] raises IndexError
        try:
            result = paginate_rows(self._COLS, rows, [])
        except IndexError:
            pytest.fail(
                "paginate_rows raised IndexError on empty max_body_heights; "
                "expected a guarded fallback or a clear ValueError"
            )
        except ValueError:
            # Acceptable: explicit validation error
            return

        # If it succeeded, verify we got pages back
        assert isinstance(result, list)

    def test_empty_rows_with_empty_heights(self):
        """Empty rows with empty max_body_heights should return empty list."""
        result = paginate_rows(self._COLS, [], [])
        assert result == []

    def test_normal_pagination_still_works(self):
        """Sanity check: normal pagination with valid heights works."""
        rows = [["W01", "Wire A"], ["W02", "Wire B"]]
        result = paginate_rows(self._COLS, rows, [100.0])
        assert len(result) >= 1
        assert all(len(page) > 0 for page in result)
