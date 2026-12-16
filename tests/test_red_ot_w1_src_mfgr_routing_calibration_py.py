"""Regression tests for src/mfgr/routing/calibration.py (REM-OT-1474)."""

from __future__ import annotations

import logging

from mfgr.routing.calibration import Calibrator


def test_calibrator_skips_malformed_external_history_rows_with_warning(caplog):
    """REM-OT-1474: non-numeric times in external history rows are logged and skipped cleanly."""
    valid_rows = [
        {
            "part_number": f"P-{i}",
            "work_center_id": "VMC-01",
            "features": {"physics_setup_min": 30.0, "physics_run_min": 5.0},
            "actual_setup_min": 33.0,
            "actual_run_min": 5.5,
        }
        for i in range(4)
    ]
    bad_rows = [
        {
            "part_number": "BAD-STR",
            "work_center_id": "VMC-01",
            "features": {"physics_setup_min": "N/A", "physics_run_min": 5.0},
            "actual_setup_min": 30.0,
            "actual_run_min": 5.0,
        },
        {
            "part_number": "BAD-ACT",
            "work_center_id": "VMC-01",
            "features": {"physics_setup_min": 30.0, "physics_run_min": 5.0},
            "actual_setup_min": 30.0,
            "actual_run_min": "corrupt",
        },
        "not-a-dict-row",
    ]
    with caplog.at_level(logging.WARNING, logger="mfgr.routing.calibration"):
        cal = Calibrator([*valid_rows, *bad_rows])

    est = cal.estimate("VMC-01", {"physics_setup_min": 30.0, "physics_run_min": 5.0})
    # BAD-ACT still has valid setup times (4 + 1 = 5), and BAD-STR still has valid run times (4 + 1 = 5).
    assert est["setup"].n_wc_rows == 5
    assert est["run"].n_wc_rows == 5
    assert "BAD-STR" in caplog.text
    assert "BAD-ACT" in caplog.text
