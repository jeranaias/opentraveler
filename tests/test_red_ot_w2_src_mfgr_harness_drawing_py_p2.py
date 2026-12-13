"""Regression tests for OT-W2-HARNESS-DRAWING-PY-P2.

Covers REM-OT-1316, REM-OT-1317, and REM-OT-1321.
"""

from __future__ import annotations

from mfgr.harness import drawing as hdrw
from mfgr.harness.example import example_harness
from mfgr.harness.model import HarnessSpec


def test_harness_sheets_single_check_pass_and_sheet3_summary_reflects_s3_har01(monkeypatch) -> None:
    """REM-OT-1317 & 1321: check_harness executes once and covers Sheet 3 before summary renders."""
    calls: list[int] = []
    orig_check = hdrw.check_harness

    def _counting_check(spec: HarnessSpec, sheets=None, **kw):
        calls.append(len(sheets or ()))
        return orig_check(spec, sheets, **kw)

    monkeypatch.setattr(hdrw, "check_harness", _counting_check)
    spec = example_harness().model_copy(deep=True)
    # Inject a long signal with "..." so Sheet 3 Wire List fails HAR-01
    spec.wires[0].signal = "TRUNC...SIG"

    res = hdrw.harness_sheets(spec)
    assert len(calls) == 1
    assert calls[0] >= 3

    s3 = res.sheets[-1]
    s3_txt = " ".join(t.s for t in s3.texts() if (t.owner or "") == "summary")
    assert "HAR-01 FAIL" in s3_txt
    assert "ALL PASS" not in s3_txt


def test_write_harness_drawings_forwards_mass_budget_and_include_all_checks(tmp_path) -> None:
    """REM-OT-1316: parent_mass_budget_kg and include_all_checks forward cleanly to harness_sheets."""
    spec = example_harness()
    res, paths = hdrw.write_harness_drawings(
        spec,
        tmp_path / "out_budget",
        parent_mass_budget_kg=99.0,  # forces HAR-06 mass mismatch failure
        include_all_checks=True,
    )
    check_ids = {c.id for c in res.checks}
    assert {"HAR-06", "HAR-07", "HAR-08", "HAR-09"}.issubset(check_ids)
    c06 = next(c for c in res.checks if c.id == "HAR-06")
    assert c06.ok is False
    assert paths["pdf"].exists()
