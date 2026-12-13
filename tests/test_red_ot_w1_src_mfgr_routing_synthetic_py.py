"""REM-OT-1520: synthetic_history silently drops rows for work centers not in the
hardcoded bias dicts (TRUE_RUN_BIAS / TRUE_SETUP_BIAS).

When a shop uses work-center ids outside the built-in set, every history row for
those work centers is silently skipped because the ``if wc not in rb`` guard
treats a missing key as "skip" instead of defaulting to bias 1.0.
"""

import math

import pytest

from mfgr.model import (
    ShopConfig,
    WorkCenter,
    Material,
)
from mfgr.routing.synthetic import (
    TRUE_RUN_BIAS,
    TRUE_SETUP_BIAS,
    synthetic_history,
    prismatic_part,
    random_part,
)
import numpy as np


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_wc(wc_id: str, kind: str = "mill_3ax") -> WorkCenter:
    """Minimal work center with the fields synthetic_history needs."""
    return WorkCenter(
        id=wc_id,
        name=f"Test {wc_id}",
        process_id=f"proc-{wc_id}",
        process_name=f"Process {wc_id}",
        kind=kind,
        max_envelope_mm=(500.0, 500.0, 500.0),
        labor_rate_per_hr=60.0,
        machine_rate_per_hr=80.0,
        default_setup_min=10.0,
    )


def _make_material(code: str = "AL6061-T6") -> Material:
    return Material(
        code=code,
        name=f"Test {code}",
        density_g_cm3=2.70,
        machinability=1.0,
        mrr_cm3_per_min_baseline=30.0,
    )


def _shop_with_custom_wcs(wc_ids: list[str]) -> ShopConfig:
    """Build a ShopConfig whose work centers use the given ids (all milling)."""
    wcs = [_make_wc(wid) for wid in wc_ids]
    return ShopConfig(
        name="Custom WC Shop",
        work_centers=wcs,
        materials=[_make_material()],
    )


def _shop_with_builtin_wcs() -> ShopConfig:
    """Build a ShopConfig using the work-center ids that appear in the bias dicts."""
    builtin_ids = sorted(set(TRUE_RUN_BIAS.keys()) | set(TRUE_SETUP_BIAS.keys()))
    return _shop_with_custom_wcs(builtin_ids)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestSyntheticHistoryCustomWorkCenters:
    """synthetic_history must not silently drop rows for work centers that are
    not in the hardcoded TRUE_RUN_BIAS / TRUE_SETUP_BIAS dicts."""

    def test_custom_wc_ids_produce_nonzero_history(self):
        """A shop whose work centers are NOT in the bias dicts must still yield
        history rows (bias defaults to 1.0 for unknown work centers)."""
        custom_ids = ["CUSTOM-MILL-A", "CUSTOM-MILL-B", "CUSTOM-LATHE-1"]
        shop = _shop_with_custom_wcs(custom_ids)

        rng = np.random.default_rng(42)
        parts = [prismatic_part(rng, i) for i in range(5)]

        rows = synthetic_history(shop, parts=parts, seed=42)

        # The bug: zero rows because none of the custom WC ids are in rb/sb.
        assert len(rows) > 0, (
            "synthetic_history returned 0 rows for a shop with custom work-center "
            "ids. Unknown work centers should default to bias 1.0, not be skipped."
        )

    def test_mixed_known_and_unknown_wc_ids(self):
        """When some work centers are known and some are not, rows for the
        unknown ones must still appear (not silently dropped)."""
        known_ids = ["VMC-01", "SAW-01"]
        unknown_ids = ["NEW-MILL-9000", "NEW-LATHE-7"]
        shop = _shop_with_custom_wcs(known_ids + unknown_ids)

        rng = np.random.default_rng(99)
        parts = [prismatic_part(rng, i) for i in range(10)]

        rows = synthetic_history(shop, parts=parts, seed=99)

        assert len(rows) > 0, (
            "synthetic_history returned 0 rows even though some work-center ids "
            "are in the bias dicts."
        )

        # Verify that rows reference only work centers that exist in the shop.
        shop_wc_ids = {wc.id for wc in shop.work_centers}
        row_wc_ids = {r["work_center_id"] for r in rows}
        assert row_wc_ids <= shop_wc_ids, (
            f"History rows reference work centers not in the shop: "
            f"{row_wc_ids - shop_wc_ids}"
        )

    def test_unknown_wc_bias_defaults_to_one(self):
        """For a work center not in the bias dicts, the actual times should be
        close to physics * 1.0 * true_effect * noise (no extra bias multiplier).
        With zero noise, actual should equal physics * true_effect exactly."""
        custom_id = "UNBIASED-MILL"
        shop = _shop_with_custom_wcs([custom_id])

        rng = np.random.default_rng(7)
        parts = [prismatic_part(rng, 0)]

        # Zero noise so we can check the bias multiplier directly.
        rows = synthetic_history(
            shop, parts=parts, seed=7,
            noise_run=0.0, noise_setup=0.0,
        )

        # If the bug is present, rows is empty and this test fails here.
        assert len(rows) > 0, (
            "No history rows produced for an unbiasesd work center."
        )

        for row in rows:
            if row["work_center_id"] != custom_id:
                continue
            ps = row["features"]["physics_setup_min"]
            pr = row["features"]["physics_run_min"]
            if pr > 0:
                # With bias=1.0 and zero noise: actual_run = physics_run * true_effect
                # actual_setup = physics_setup * 1.0
                assert abs(row["actual_setup_min"] - ps) < 1e-6, (
                    f"Setup bias for unknown WC {custom_id} is not 1.0: "
                    f"expected {ps}, got {row['actual_setup_min']}"
                )

    def test_builtin_wc_ids_still_work(self):
        """Regression guard: shops using the built-in work-center ids must
        continue to produce rows with the correct bias multipliers."""
        shop = _shop_with_builtin_wcs()

        rng = np.random.default_rng(0)
        parts = [prismatic_part(rng, i) for i in range(5)]

        rows = synthetic_history(shop, parts=parts, seed=0)

        assert len(rows) > 0, "Built-in work centers should produce history rows."

        # Spot-check: VMC-01 has run bias 1.25, so actual_run > physics_run
        # (with zero noise and true_effect >= 1.0).
        vmc_rows = [r for r in rows if r["work_center_id"] == "VMC-01"]
        if vmc_rows:
            for r in vmc_rows:
                pr = r["features"]["physics_run_min"]
                if pr > 0:
                    # actual = physics * 1.25 * true_effect * exp(0) >= physics * 1.25
                    assert r["actual_run_min"] >= pr * 1.25 - 1e-6, (
                        f"VMC-01 run bias not applied: physics={pr}, "
                        f"actual={r['actual_run_min']}"
                    )

    def test_explicit_override_still_works(self):
        """Callers passing explicit run_bias/setup_bias dicts must still be
        honoured (the fix should not break the override path)."""
        custom_id = "OVERRIDE-MILL"
        shop = _shop_with_custom_wcs([custom_id])

        rng = np.random.default_rng(11)
        parts = [prismatic_part(rng, 0)]

        rows = synthetic_history(
            shop, parts=parts, seed=11,
            noise_run=0.0, noise_setup=0.0,
            run_bias={custom_id: 2.0},
            setup_bias={custom_id: 3.0},
        )

        assert len(rows) > 0, (
            "Explicit bias override should produce rows even for custom WC ids."
        )

        for row in rows:
            if row["work_center_id"] != custom_id:
                continue
            ps = row["features"]["physics_setup_min"]
            pr = row["features"]["physics_run_min"]
            if pr > 0:
                # actual_run = physics_run * 2.0 * true_effect
                # true_effect >= 1.0, so actual >= physics * 2.0
                assert r_actual_run_min(row) >= pr * 2.0 - 1e-6
            if ps > 0:
                # actual_setup = physics_setup * 3.0
                assert abs(row["actual_setup_min"] - ps * 3.0) < 1e-6


def r_actual_run_min(row: dict) -> float:
    """Convenience accessor."""
    return row["actual_run_min"]
