"""Adversarial reproducer for REM-OT-0633 (L53).

`sheet_candidates` must never mix an ANSI sheet with ISO A-series sheets when the
caller supplies no unit hint, and must never silently drop the alternatives for a
requested sheet it does not recognise. When `units` is empty the series is resolved
from the requested sheet itself; an unknown requested sheet still gets its series'
alternatives appended (or raises).

These assertions describe the safe behaviour and therefore FAIL against the current
implementation, which:
  * returns ["C", "A4", "A3", "A2"] for a unit-less "C" (ANSI 'C' glued to ISO), and
  * returns a bare ["B"] / ["A1"] for unit-less "B" and for an unknown sheet, dropping
    every alternative.
"""

from __future__ import annotations

import pytest

from mfgr.drawing.choose import ANSI_ORDER, ISO_ORDER, sheet_candidates


def _is_iso(name: str) -> bool:
    return name.startswith("A") and name[1:].isdigit()


def _is_ansi(name: str) -> bool:
    return name in ANSI_ORDER


class TestUnitlessSeriesResolution:
    """With no unit hint, the requested sheet alone decides the series."""

    def test_unitless_ansi_c_stays_on_ansi_series(self):
        # 'C' is an ANSI sheet: the alternatives must be ANSI, never ISO A-series.
        out = sheet_candidates("C")
        assert out[0] == "C", "the requested sheet leads the candidate list"
        assert not any(_is_iso(s) for s in out), (
            "unit-less 'C' must not mix ANSI 'C' with ISO A-series sheets"
        )
        assert set(out) == set(ANSI_ORDER), (
            "unit-less 'C' should offer the full ANSI series as alternatives"
        )

    def test_unitless_ansi_b_offers_ansi_alternative(self):
        # 'B' is ANSI; the current code returns a bare ["B"], dropping 'C'.
        out = sheet_candidates("B")
        assert out[0] == "B"
        assert not any(_is_iso(s) for s in out), "unit-less 'B' must stay on the ANSI series"
        assert set(out) == set(ANSI_ORDER), (
            "unit-less 'B' should offer the full ANSI series, not just itself"
        )

    def test_unitless_iso_sheet_offers_iso_alternatives(self):
        # A recognised ISO sheet keeps its ISO alternatives (unchanged safe behaviour).
        out = sheet_candidates("A3")
        assert out[0] == "A3"
        assert not any(_is_ansi(s) for s in out), "unit-less ISO sheet must not pull in ANSI"
        assert set(out) == set(ISO_ORDER)


class TestUnknownRequestedSheet:
    """A requested sheet outside every known order still gets its series' alternatives."""

    def test_unknown_sheet_defaults_to_iso_and_keeps_alternatives(self):
        # 'A1' is a real ISO size but absent from ISO_ORDER/ANSI_ORDER; the current code
        # returns a bare ["A1"], silently dropping every alternative.
        out = sheet_candidates("A1")
        assert out[0] == "A1", "the requested sheet must lead even when unrecognised"
        assert not any(_is_ansi(s) for s in out), "an unrecognised sheet defaults to the ISO series"
        assert len(out) > 1, (
            "an unrecognised requested sheet must still receive its series' alternatives, "
            "not be returned alone"
        )
        # The ISO alternatives follow the requested sheet.
        assert set(out[1:]) == set(ISO_ORDER), (
            "unrecognised sheet should be followed by the ISO series alternatives"
        )

    def test_unknown_sheet_is_never_silently_truncated_to_itself(self):
        # Guard the general contract: any unknown sheet yields more than one candidate.
        for requested in ("A1", "D", "A0"):
            out = sheet_candidates(requested)
            assert out[0] == requested
            assert len(out) > 1, f"unit-less {requested!r} must not collapse to a single candidate"


class TestExplicitUnitsStillAuthoritative:
    """An explicit unit hint keeps overriding the requested-sheet inference."""

    def test_explicit_inches_forces_ansi_even_for_iso_request(self):
        out = sheet_candidates("A3", units="in")
        assert not any(_is_iso(s) for s in out), "units='in' must stay on the ANSI series"
        assert set(out) == set(ANSI_ORDER)

    def test_explicit_mm_forces_iso_even_for_ansi_request(self):
        out = sheet_candidates("C", units="mm")
        assert not any(_is_ansi(s) for s in out), "units='mm' must stay on the ISO series"
        assert set(out) == set(ISO_ORDER)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
