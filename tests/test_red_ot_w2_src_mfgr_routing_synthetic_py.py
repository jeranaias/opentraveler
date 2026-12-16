"""Regression tests for src/mfgr/routing/synthetic.py (Wave 2: REM-OT-1521..REM-OT-1526)."""

from __future__ import annotations

import math

import numpy as np

from mfgr.model import FeatureKind, ShopConfig, WorkCenter
from mfgr.routing.shop import demo_shop
from mfgr.routing.synthetic import random_part, sheet_part, synthetic_history, true_effect


def test_true_effect_guards_nan_none_and_non_numeric_inputs():
    """REM-OT-1521 & REM-OT-1522: Non-Python float NaNs, None, and strings never propagate NaN or TypeError."""
    for bad_q in (math.nan, np.float32("nan"), "nan", "bad", None, True):
        val = true_effect({"quantity": bad_q, "machinability": None, "n_holes": "nan"})
        assert math.isfinite(val) and val > 0.0

    assert math.isfinite(true_effect({"quantity": 10, "machinability": 0.5, "n_holes": 4}))


def test_sheet_part_emits_bend_axes_and_consistent_envelope_and_removed_volume():
    """REM-OT-1523 & REM-OT-1526: Sheet bend features carry axis/location and bbox/removed volume match stock."""
    rng = np.random.default_rng(123)
    saw_bends = False
    for i in range(25):
        _part, geo = sheet_part(rng, i)
        assert geo.bbox.size == geo.stock_size_mm
        L, W, t = geo.stock_size_mm
        assert abs((geo.volume_mm3 + geo.removed_volume_mm3) - L * W * t) < 1e-6
        bends = [f for f in geo.features if f.kind == FeatureKind.bend]
        if bends:
            saw_bends = True
            assert all(b.axis is not None and b.location is not None for b in bends)
        if any(f.kind in (FeatureKind.through_hole, FeatureKind.slot) for f in geo.features):
            assert geo.removed_volume_mm3 > 0.0
    assert saw_bends


def test_synthetic_history_noise_independent_of_supplied_parts():
    """REM-OT-1524: Supplying parts generated with seed=S produces identical history to internal generation."""
    shop = demo_shop()
    direct = synthetic_history(shop, n_parts=10, seed=17)
    rng = np.random.default_rng(17)
    parts = [random_part(rng, i) for i in range(10)]
    supplied = synthetic_history(shop, n_parts=10, seed=17, parts=parts)
    assert direct == supplied


def test_synthetic_history_retains_setup_only_operations(monkeypatch):
    """REM-OT-1525: Operations with ps > 0 and pr == 0 are retained for setup calibration."""
    shop = ShopConfig(
        name="Setup-only shop",
        work_centers=[
            WorkCenter(
                id="VMC-01",
                name="Mill",
                process_id="P-MILL",
                process_name="Mill",
                kind="mill_3ax",
                max_envelope_mm=(1000, 1000, 1000),
                labor_rate_per_hr=40.0,
                machine_rate_per_hr=20.0,
                default_setup_min=15.0,
            )
        ],
        materials=demo_shop().materials[:1],
    )
    rng = np.random.default_rng(0)
    parts = [random_part(rng, 0)]

    import mfgr.routing.draft as draft_mod

    monkeypatch.setattr(
        draft_mod,
        "operation_features",
        lambda _p, _g, _s: {
            10: {"work_center_id": "VMC-01", "physics_setup_min": 25.0, "physics_run_min": 0.0, "quantity": 10.0}
        },
    )
    rows = synthetic_history(shop, parts=parts, seed=0, noise_setup=0.0)
    assert len(rows) == 1
    assert rows[0]["features"]["physics_setup_min"] == 25.0
    assert rows[0]["actual_setup_min"] > 0.0
    assert rows[0]["actual_run_min"] == 0.0
