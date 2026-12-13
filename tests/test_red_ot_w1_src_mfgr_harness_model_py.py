"""Reproducer tests for REM-OT-1330 and REM-OT-1331 in src/mfgr/harness/model.py.

REM-OT-1330: AWG 30 is present in AWG_TO_CMA but missing from AWG_TO_MM2 and
             AWG_GRAMS_PER_M, causing area_mm2 and mass_g to silently fall back
             to a 0.5 mm² sentinel instead of raising or failing loudly.

REM-OT-1331: Numeric aerospace fields (length_mm, diameter_mm, qty, mass_g,
             wire_waste_pct, etc.) lack positivity / finiteness constraints,
             allowing zero, negative, NaN, and Infinity values through
             Pydantic validation and into load_harness().
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from mfgr.harness.model import (
    AWG_GRAMS_PER_M,
    AWG_TO_MM2,
    Bundle,
    BundleBranch,
    ClampPoint,
    Connector,
    HarnessAccessory,
    HarnessComponent,
    HarnessSpec,
    Pin,
    Splice,
    Wire,
    load_harness,
    save_harness,
)


# ---------------------------------------------------------------------------
# REM-OT-1330 — AWG 30 (and 29) must exist in AWG_TO_MM2 / AWG_GRAMS_PER_M
# ---------------------------------------------------------------------------


class TestAwg30LookupTables:
    """AWG 30 is catalogued in AWG_TO_CMA but absent from the other two tables."""

    def test_awg_30_present_in_awg_to_mm2(self):
        assert 30 in AWG_TO_MM2, (
            "AWG 30 is in AWG_TO_CMA but missing from AWG_TO_MM2"
        )

    def test_awg_30_present_in_awg_grams_per_m(self):
        assert 30 in AWG_GRAMS_PER_M, (
            "AWG 30 is in AWG_TO_CMA but missing from AWG_GRAMS_PER_M"
        )

    def test_awg_29_present_in_awg_to_mm2(self):
        assert 29 in AWG_TO_MM2, (
            "AWG 29 is missing from AWG_TO_MM2"
        )

    def test_awg_29_present_in_awg_grams_per_m(self):
        assert 29 in AWG_GRAMS_PER_M, (
            "AWG 29 is missing from AWG_GRAMS_PER_M"
        )

    def test_awg_30_area_mm2_is_not_sentinel(self):
        """A wire with gauge_awg=30 must not silently get the 0.5 mm² fallback."""
        w = Wire(
            id="W01",
            from_ref="J1",
            from_pin="1",
            to_ref="J2",
            to_pin="1",
            gauge_awg=30,
            length_mm=100.0,
        )
        # If the lookup table is complete, area_mm2 should return the real
        # value (~0.0509 mm² for 30 AWG), not the 0.5 sentinel.
        assert w.area_mm2 != 0.5, (
            "area_mm2 returned the 0.5 mm² sentinel for AWG 30 — "
            "lookup table is incomplete"
        )
        # Sanity: 30 AWG is roughly 0.05 mm²
        assert 0.03 < w.area_mm2 < 0.10

    def test_awg_30_mass_g_is_not_sentinel_based(self):
        """mass_g for AWG 30 must use the real g/m table, not the area fallback."""
        w = Wire(
            id="W01",
            from_ref="J1",
            from_pin="1",
            to_ref="J2",
            to_pin="1",
            gauge_awg=30,
            length_mm=1000.0,
        )
        # 30 AWG insulated wire is roughly 0.7–1.5 g/m.
        # The sentinel path (area_mm2=0.5 → 0.5*12.5 = 6.25 g/m) would give
        # ~6.25 g for 1 m, which is way too high.
        assert w.mass_g < 3.0, (
            f"mass_g={w.mass_g} for 1 m of AWG 30 suggests sentinel fallback"
        )

    def test_awg_29_area_mm2_is_not_sentinel(self):
        w = Wire(
            id="W01",
            from_ref="J1",
            from_pin="1",
            to_ref="J2",
            to_pin="1",
            gauge_awg=29,
            length_mm=100.0,
        )
        assert w.area_mm2 != 0.5, (
            "area_mm2 returned the 0.5 mm² sentinel for AWG 29"
        )

    def test_unknown_awg_raises_or_fails_loudly(self):
        """A gauge not in any table (e.g. 40 AWG) must not silently default."""
        w = Wire(
            id="W01",
            from_ref="J1",
            from_pin="1",
            to_ref="J2",
            to_pin="1",
            gauge_awg=40,
            length_mm=100.0,
        )
        with pytest.raises((ValueError, KeyError)):
            _ = w.area_mm2


# ---------------------------------------------------------------------------
# REM-OT-1331 — Numeric field constraints (positivity, finiteness)
# ---------------------------------------------------------------------------


class TestWireFieldConstraints:
    """Wire.length_mm must reject zero, negative, NaN, and Infinity."""

    def _wire_kwargs(self, **overrides):
        base = dict(
            id="W01",
            from_ref="J1",
            from_pin="1",
            to_ref="J2",
            to_pin="1",
            gauge_awg=22,
            length_mm=100.0,
        )
        base.update(overrides)
        return base

    def test_wire_length_zero_rejected(self):
        with pytest.raises(ValidationError):
            Wire(**self._wire_kwargs(length_mm=0.0))

    def test_wire_length_negative_rejected(self):
        with pytest.raises(ValidationError):
            Wire(**self._wire_kwargs(length_mm=-50.0))

    def test_wire_length_nan_rejected(self):
        with pytest.raises(ValidationError):
            Wire(**self._wire_kwargs(length_mm=float("nan")))

    def test_wire_length_infinity_rejected(self):
        with pytest.raises(ValidationError):
            Wire(**self._wire_kwargs(length_mm=float("inf")))

    def test_wire_length_negative_infinity_rejected(self):
        with pytest.raises(ValidationError):
            Wire(**self._wire_kwargs(length_mm=float("-inf")))


class TestBundleBranchFieldConstraints:
    """BundleBranch.diameter_mm must reject zero, negative, NaN, Infinity."""

    def _branch_kwargs(self, **overrides):
        base = dict(
            id="BR1",
            from_node="J1",
            to_node="J2",
            points_xy=[(0.0, 0.0), (100.0, 0.0)],
            diameter_mm=6.0,
        )
        base.update(overrides)
        return base

    def test_branch_diameter_zero_rejected(self):
        with pytest.raises(ValidationError):
            BundleBranch(**self._branch_kwargs(diameter_mm=0.0))

    def test_branch_diameter_negative_rejected(self):
        with pytest.raises(ValidationError):
            BundleBranch(**self._branch_kwargs(diameter_mm=-3.0))

    def test_branch_diameter_nan_rejected(self):
        with pytest.raises(ValidationError):
            BundleBranch(**self._branch_kwargs(diameter_mm=float("nan")))

    def test_branch_diameter_infinity_rejected(self):
        with pytest.raises(ValidationError):
            BundleBranch(**self._branch_kwargs(diameter_mm=float("inf")))


class TestClampPointFieldConstraints:
    """ClampPoint.mass_g must reject negative and non-finite values."""

    def _clamp_kwargs(self, **overrides):
        base = dict(
            id="CL1",
            at_xy=(50.0, 50.0),
            mass_g=2.0,
        )
        base.update(overrides)
        return base

    def test_clamp_mass_negative_rejected(self):
        with pytest.raises(ValidationError):
            ClampPoint(**self._clamp_kwargs(mass_g=-1.0))

    def test_clamp_mass_nan_rejected(self):
        with pytest.raises(ValidationError):
            ClampPoint(**self._clamp_kwargs(mass_g=float("nan")))

    def test_clamp_mass_infinity_rejected(self):
        with pytest.raises(ValidationError):
            ClampPoint(**self._clamp_kwargs(mass_g=float("inf")))


class TestSpliceFieldConstraints:
    """Splice.mass_g must reject negative and non-finite values."""

    def _splice_kwargs(self, **overrides):
        base = dict(
            id="SP1",
            part_number="SPLICE-001",
            mass_g=1.5,
        )
        base.update(overrides)
        return base

    def test_splice_mass_negative_rejected(self):
        with pytest.raises(ValidationError):
            Splice(**self._splice_kwargs(mass_g=-0.5))

    def test_splice_mass_nan_rejected(self):
        with pytest.raises(ValidationError):
            Splice(**self._splice_kwargs(mass_g=float("nan")))


class TestHarnessSpecFieldConstraints:
    """HarnessSpec.wire_waste_pct must reject negative and non-finite values."""

    def _spec_kwargs(self, **overrides):
        base = dict(
            part_number="HARNESS-001",
            wire_waste_pct=10.0,
        )
        base.update(overrides)
        return base

    def test_wire_waste_pct_negative_rejected(self):
        with pytest.raises(ValidationError):
            HarnessSpec(**self._spec_kwargs(wire_waste_pct=-5.0))

    def test_wire_waste_pct_nan_rejected(self):
        with pytest.raises(ValidationError):
            HarnessSpec(**self._spec_kwargs(wire_waste_pct=float("nan")))

    def test_wire_waste_pct_infinity_rejected(self):
        with pytest.raises(ValidationError):
            HarnessSpec(**self._spec_kwargs(wire_waste_pct=float("inf")))


class TestHarnessAccessoryFieldConstraints:
    """HarnessAccessory.qty and mass_g must reject negative / non-finite."""

    def _acc_kwargs(self, **overrides):
        base = dict(
            id="ACC1",
            part_number="FUSE-5A",
            description="5A blade fuse",
            qty=1.0,
            mass_g=0.0,
        )
        base.update(overrides)
        return base

    def test_accessory_qty_negative_rejected(self):
        with pytest.raises(ValidationError):
            HarnessAccessory(**self._acc_kwargs(qty=-2.0))

    def test_accessory_qty_nan_rejected(self):
        with pytest.raises(ValidationError):
            HarnessAccessory(**self._acc_kwargs(qty=float("nan")))

    def test_accessory_mass_negative_rejected(self):
        with pytest.raises(ValidationError):
            HarnessAccessory(**self._acc_kwargs(mass_g=-1.0))

    def test_accessory_mass_infinity_rejected(self):
        with pytest.raises(ValidationError):
            HarnessAccessory(**self._acc_kwargs(mass_g=float("inf")))


class TestHarnessComponentFieldConstraints:
    """HarnessComponent.mass_g must reject negative and non-finite values."""

    def _comp_kwargs(self, **overrides):
        base = dict(
            id="F1",
            part_number="LITTELFUSE-001",
            mass_g=5.0,
        )
        base.update(overrides)
        return base

    def test_component_mass_negative_rejected(self):
        with pytest.raises(ValidationError):
            HarnessComponent(**self._comp_kwargs(mass_g=-3.0))

    def test_component_mass_nan_rejected(self):
        with pytest.raises(ValidationError):
            HarnessComponent(**self._comp_kwargs(mass_g=float("nan")))


class TestConnectorFieldConstraints:
    """Connector.mass_g must reject negative and non-finite values."""

    def _conn_kwargs(self, **overrides):
        base = dict(
            id="J1",
            part_number="CONN-001",
            mass_g=10.0,
        )
        base.update(overrides)
        return base

    def test_connector_mass_negative_rejected(self):
        with pytest.raises(ValidationError):
            Connector(**self._conn_kwargs(mass_g=-5.0))

    def test_connector_mass_nan_rejected(self):
        with pytest.raises(ValidationError):
            Connector(**self._conn_kwargs(mass_g=float("nan")))

    def test_connector_mass_infinity_rejected(self):
        with pytest.raises(ValidationError):
            Connector(**self._conn_kwargs(mass_g=float("inf")))


class TestBundleFieldConstraints:
    """Bundle.diameter_mm and min_separation_mm must reject bad values."""

    def _bundle_kwargs(self, **overrides):
        base = dict(
            id="B1",
            diameter_mm=8.0,
            min_separation_mm=0.0,
        )
        base.update(overrides)
        return base

    def test_bundle_diameter_zero_rejected(self):
        with pytest.raises(ValidationError):
            Bundle(**self._bundle_kwargs(diameter_mm=0.0))

    def test_bundle_diameter_negative_rejected(self):
        with pytest.raises(ValidationError):
            Bundle(**self._bundle_kwargs(diameter_mm=-2.0))

    def test_bundle_diameter_nan_rejected(self):
        with pytest.raises(ValidationError):
            Bundle(**self._bundle_kwargs(diameter_mm=float("nan")))

    def test_bundle_min_separation_negative_rejected(self):
        with pytest.raises(ValidationError):
            Bundle(**self._bundle_kwargs(min_separation_mm=-1.0))


class TestLoadHarnessRejectsBadNumericFields:
    """load_harness() must reject JSON payloads with invalid numeric fields."""

    def test_load_harness_rejects_nan_length(self):
        """NaN in length_mm must be caught at validation, not silently accepted."""
        payload = {
            "part_number": "HARNESS-BAD",
            "wires": [
                {
                    "id": "W01",
                    "from_ref": "J1",
                    "to_ref": "J2",
                    "gauge_awg": 22,
                    "length_mm": float("nan"),
                }
            ],
        }
        with pytest.raises(ValidationError):
            HarnessSpec.model_validate(payload)

    def test_load_harness_rejects_negative_length(self):
        payload = {
            "part_number": "HARNESS-BAD",
            "wires": [
                {
                    "id": "W01",
                    "from_ref": "J1",
                    "to_ref": "J2",
                    "gauge_awg": 22,
                    "length_mm": -100.0,
                }
            ],
        }
        with pytest.raises(ValidationError):
            HarnessSpec.model_validate(payload)

    def test_load_harness_rejects_infinite_waste_pct(self):
        payload = {
            "part_number": "HARNESS-BAD",
            "wire_waste_pct": float("inf"),
        }
        with pytest.raises(ValidationError):
            HarnessSpec.model_validate(payload)

    def test_load_harness_rejects_negative_accessory_qty(self):
        payload = {
            "part_number": "HARNESS-BAD",
            "accessories": [
                {
                    "id": "ACC1",
                    "part_number": "FUSE-5A",
                    "description": "5A fuse",
                    "qty": -3.0,
                }
            ],
        }
        with pytest.raises(ValidationError):
            HarnessSpec.model_validate(payload)

    def test_load_harness_file_roundtrip_rejects_nan(self):
        """Write a JSON file with NaN length, then load_harness must raise."""
        import json

        payload = {
            "part_number": "HARNESS-FILE-BAD",
            "wires": [
                {
                    "id": "W01",
                    "from_ref": "J1",
                    "to_ref": "J2",
                    "gauge_awg": 22,
                    "length_mm": float("nan"),
                }
            ],
        }
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False
        ) as f:
            # json.dumps with allow_nan=True writes bare NaN
            f.write(json.dumps(payload))
            f.flush()
            path = Path(f.name)

        try:
            with pytest.raises((ValidationError, ValueError)):
                load_harness(path)
        finally:
            path.unlink(missing_ok=True)
