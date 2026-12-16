"""Regression tests for src/mfgr/routing/calibration.py (Wave 2: REM-OT-1475..REM-OT-1481)."""

from __future__ import annotations

import math

import numpy as np

from mfgr.routing.calibration import MIN_ROWS_MODEL, MIN_ROWS_WC, Calibrator, _parse_date, as_calibrator
from mfgr.routing.shop import demo_shop
from mfgr.routing.synthetic import synthetic_history


def _row(
    wc: str,
    setup_phys: float,
    run_phys: float,
    setup_act: float,
    run_act: float,
    date: str = "",
    n_holes: float = 2.0,
) -> dict:
    return {
        "part_number": "P-1",
        "work_center_id": wc,
        "date": date,
        "features": {"physics_setup_min": setup_phys, "physics_run_min": run_phys, "n_holes": n_holes},
        "actual_setup_min": setup_act,
        "actual_run_min": run_act,
    }


def test_min_rows_wc_gates_physics_cal_and_nearest():
    """REM-OT-1476: Work centers with fewer than MIN_ROWS_WC rows do not return physics_cal or nearest."""
    rows = [_row("VMC-01", 20.0, 4.0, 40.0, 8.0) for _ in range(MIN_ROWS_WC - 1)]
    cal = Calibrator(rows)
    est = cal.estimate("VMC-01", {"physics_setup_min": 20.0, "physics_run_min": 4.0})["run"]
    assert est.n_wc_rows == MIN_ROWS_WC - 1
    assert est.physics_cal is None and est.wc_ratio is None and est.nearest is None and est.model is None
    assert any("calibration skipped" in n for n in est.notes)


def test_dates_parsed_chronologically_and_mixed_dates_fall_back():
    """REM-OT-1479: Parsed timestamps sort chronologically; unparseable dates fall back cleanly."""
    # Unpadded vs ISO dates: lexicographically "2026-03-10" < "2026-3-2", chronologically March 2 < March 10.
    t_early = _parse_date("2026-3-2")
    t_late = _parse_date("2026-03-10")
    assert t_early is not None and t_late is not None and t_early < t_late

    rows = []
    for i in range(MIN_ROWS_MODEL):
        day = 1 + (i % 28)
        month = 1 if i < 20 else 3
        date_str = f"2026-{month}-{day}" if i % 2 else f"2026-{month:02d}-{day:02d}"
        setup_p = 12.0 + 0.5 * i
        run_p = 3.0 + 0.25 * i
        rows.append(_row("VMC-01", setup_p, run_p, setup_p * 1.1, run_p * (1.05 + 0.01 * i), date=date_str, n_holes=float(1 + (i % 7))))
    cal_time = Calibrator(rows)
    assert cal_time.targets["run"].ordering_mode == "time"
    est = cal_time.estimate("VMC-01", {"physics_setup_min": 20.0, "physics_run_min": 4.0})["run"]
    assert "ordering=time" in est.notes

    bad_rows = [dict(r, date="not-a-date" if idx == 0 else r["date"]) for idx, r in enumerate(rows)]
    cal_rand = Calibrator(bad_rows)
    assert cal_rand.targets["run"].ordering_mode == "random"


def test_wc_id_normalized_and_missing_wc_emits_diagnostic_note():
    """REM-OT-1480: Case/whitespace WC ids resolve and unknown WCs emit an explicit diagnostic note."""
    rows = [_row("vmc-01 ", 20.0, 4.0, 30.0, 6.0) for _ in range(MIN_ROWS_WC)]
    cal = Calibrator(rows)
    hit = cal.estimate("VMC-01", {"physics_setup_min": 20.0, "physics_run_min": 4.0})["run"]
    assert hit.n_wc_rows == MIN_ROWS_WC and hit.physics_cal is not None

    miss = cal.estimate("MISSING-WC", {"physics_setup_min": 20.0, "physics_run_min": 4.0})["run"]
    assert miss.n_wc_rows == 0 and miss.physics_cal is None
    assert any("not in shop history" in n for n in miss.notes)


def test_nan_and_non_numeric_physics_guarded():
    """REM-OT-1475: NaN/inf/non-numeric physics never propagate NaN into Estimate fields."""
    rows = [_row("VMC-01", 20.0, 4.0, 30.0, 6.0) for _ in range(MIN_ROWS_WC)]
    cal = Calibrator(rows)
    for bad in (math.nan, math.inf, "bad", True, None):
        est = cal.estimate("VMC-01", {"physics_setup_min": bad, "physics_run_min": bad})["run"]
        assert est.physics_cal is None and est.model is None and est.nearest is None
        assert any("non-positive or non-finite" in n for n in est.notes)


def test_wc_feature_matrix_cached_and_mapie_predict_falls_back_safely():
    """REM-OT-1478 & REM-OT-1481: Fit caches wc_X/wc_sd and malformed MAPIE output falls back to split conformal."""
    rows = synthetic_history(demo_shop(), n_parts=40, seed=1)
    cal = Calibrator(rows)
    t_run = cal.targets["run"]
    assert "VMC-01" in t_run.wc_X and "VMC-01" in t_run.wc_sd

    class _BadMapie:
        def predict_interval(self, _X):
            return np.array([0.0]), np.array([1.0])  # wrong shape (< 2 bounds)

    orig_mapie = t_run.mapie
    t_run.mapie = _BadMapie()
    try:
        est = cal.estimate("VMC-01", {"physics_setup_min": 20.0, "physics_run_min": 5.0})["run"]
        assert est.model is not None and est.p10 is not None and est.p90 is not None
        assert est.p10 <= est.model <= est.p90
        assert any("split-conformal fallback" in n for n in est.notes)
    finally:
        t_run.mapie = orig_mapie


def test_as_calibrator_memoizes_identical_history_lists():
    """REM-OT-1477: Repeated as_calibrator calls with identical history reuse the fitted Calibrator."""
    rows = [_row("VMC-01", 20.0, 4.0, 30.0, 6.0) for _ in range(MIN_ROWS_WC)]
    c1 = as_calibrator(rows)
    c2 = as_calibrator(list(rows))
    assert c1 is not None and c1 is c2
