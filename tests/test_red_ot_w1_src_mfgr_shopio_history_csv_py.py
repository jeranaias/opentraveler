"""Non-finite actuals must never reach the calibration history.

``rows_from_actuals`` gates every executed operation on plausibility before the row
is written to the JSONL file ``MFGR_HISTORY_FILE`` points at. ``float()`` happily
parses ``NaN``, ``inf`` and ``-inf``, and every comparison against those values is
False, so a non-finite setup or run time slips straight through the
``setup < 0 or run <= 0`` check and is stored as a real history row.

The operation feature vector is supplied through the ``features`` seam of
``rows_from_actuals`` so these tests exercise the plausibility gate itself and not
STEP geometry analysis.
"""

from __future__ import annotations

import math

import pytest

from mfgr.model import Material, ShopConfig, WorkCenter
from mfgr.shopio.history_csv import rows_from_actuals, write_history

WC = "VMC-01"
PN, REV = "TEST-001", "A"
HEADER = "part_number,revision,op_seq,work_center_id,actual_setup_min,actual_run_min,qty"


def _csv(*rows: str) -> str:
    """A one-operation actuals sheet with the given data rows."""
    return "\n".join((HEADER, *rows)) + "\n"


def _shop() -> ShopConfig:
    return ShopConfig(
        name="Red test shop",
        work_centers=[
            WorkCenter(
                id=WC,
                name="VMC-01",
                process_id="MILL",
                process_name="Mill",
                kind="mill_3ax",
                max_envelope_mm=(600.0, 500.0, 500.0),
                labor_rate_per_hr=60.0,
                machine_rate_per_hr=90.0,
                default_setup_min=10.0,
            )
        ],
        materials=[Material(code="AL6061", name="6061-T6", density_g_cm3=2.70, machinability=1.0)],
    )


def _features(draft, shop) -> dict[int, dict]:
    """One drafted operation at seq 10 on VMC-01, so a row reaches the gate."""
    return {10: {"work_center_id": WC, "volume_cm3": 12.0}}


@pytest.fixture
def shop() -> ShopConfig:
    return _shop()


@pytest.fixture
def drafts() -> dict:
    # the feature seam above never reads the draft, so a placeholder is enough
    return {(PN, REV): object()}


class TestNonFiniteActualsAreRejected:
    """A NaN or infinite actual is not a measurement and must not be imported."""

    def test_nan_setup_min_is_rejected(self, shop, drafts):
        result = rows_from_actuals(_csv(f"{PN},{REV},10,{WC},NaN,5.0,10"), drafts, shop, features=_features)
        assert len(result.rows) == 0, "NaN actual_setup_min was accepted into calibration history"
        assert result.skipped, "a NaN setup time was dropped without a reason"

    def test_nan_run_min_is_rejected(self, shop, drafts):
        result = rows_from_actuals(_csv(f"{PN},{REV},10,{WC},10.0,NaN,10"), drafts, shop, features=_features)
        assert len(result.rows) == 0, "NaN actual_run_min was accepted into calibration history"
        assert result.skipped, "a NaN run time was dropped without a reason"

    def test_inf_setup_min_is_rejected(self, shop, drafts):
        result = rows_from_actuals(_csv(f"{PN},{REV},10,{WC},inf,5.0,10"), drafts, shop, features=_features)
        assert len(result.rows) == 0, "infinite actual_setup_min was accepted into calibration history"

    def test_inf_run_min_is_rejected(self, shop, drafts):
        result = rows_from_actuals(_csv(f"{PN},{REV},10,{WC},10.0,inf,10"), drafts, shop, features=_features)
        assert len(result.rows) == 0, "infinite actual_run_min was accepted into calibration history"

    def test_nan_and_inf_together_are_rejected(self, shop, drafts):
        result = rows_from_actuals(_csv(f"{PN},{REV},10,{WC},NaN,NaN,10"), drafts, shop, features=_features)
        assert len(result.rows) == 0, (
            "NaN in both setup and run passed the gate (NaN comparisons are all False)"
        )

    def test_nan_run_total_with_nan_qty_is_rejected(self, shop, drafts):
        """The lot-total path divides by qty; a NaN qty makes the run time NaN."""
        csv_text = (
            "part_number,revision,op_seq,work_center_id,actual_setup_min,actual_run_total_min,qty\n"
            f"{PN},{REV},10,{WC},10.0,50.0,NaN\n"
        )
        result = rows_from_actuals(csv_text, drafts, shop, features=_features)
        assert len(result.rows) == 0, "a NaN qty produced a NaN run time that was imported"

    def test_nan_qty_is_not_carried_into_the_feature_vector(self, shop, drafts):
        """qty feeds the operation's feature vector; a NaN qty must not be stored there."""
        result = rows_from_actuals(_csv(f"{PN},{REV},10,{WC},10.0,5.0,NaN"), drafts, shop, features=_features)
        for row in result.rows:
            qty = row["features"].get("quantity")
            assert qty is None or math.isfinite(qty), f"non-finite quantity {qty!r} in the feature vector"

    def test_mixed_sheet_imports_only_finite_rows(self, shop, drafts):
        csv_text = _csv(
            f"{PN},{REV},10,{WC},10.0,5.0,10",
            f"{PN},{REV},10,{WC},NaN,5.0,10",
            f"{PN},{REV},10,{WC},10.0,inf,10",
        )
        result = rows_from_actuals(csv_text, drafts, shop, features=_features)
        for row in result.rows:
            assert math.isfinite(row["actual_setup_min"]), f"non-finite setup {row['actual_setup_min']!r} imported"
            assert math.isfinite(row["actual_run_min"]), f"non-finite run {row['actual_run_min']!r} imported"
        assert len(result.rows) == 1, f"expected only the finite row, got {len(result.rows)}"

    def test_non_finite_actuals_never_reach_the_history_file(self, shop, drafts, tmp_path):
        """The JSONL the calibrator reads must stay strict JSON: no NaN / Infinity."""
        result = rows_from_actuals(_csv(f"{PN},{REV},10,{WC},NaN,5.0,10"), drafts, shop, features=_features)
        path = write_history(result.rows, tmp_path / "history.jsonl", append=False)
        text = path.read_text(encoding="utf-8")
        assert "NaN" not in text and "Infinity" not in text, f"non-finite value written to {path}: {text!r}"

    def test_finite_actuals_still_import(self, shop, drafts):
        """Backwards compatibility: a plausible row is unchanged by the gate."""
        result = rows_from_actuals(_csv(f"{PN},{REV},10,{WC},10.0,5.0,10"), drafts, shop, features=_features)
        assert len(result.rows) == 1
        row = result.rows[0]
        assert row["work_center_id"] == WC
        assert row["actual_setup_min"] == 10.0
        assert row["actual_run_min"] == 5.0
        assert row["features"]["quantity"] == 10.0
        assert result.skipped == []
