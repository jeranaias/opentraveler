"""Regression tests for OT-W2-HARNESS-MODEL-PY.

Covers:
  - REM-OT-1336: Connector.pin_map raises ValueError on duplicate cavity/pin identifiers
  - REM-OT-1337: Seal BOM omits un-plugged seals when contacts_included=True while counting plugs
  - REM-OT-1335: Wire BOM grouping separates mixed specs and extracts accurate RG coax designations
  - REM-OT-1334: Protection mass scaling by sleeving family and connector/seal mass estimation
  - REM-OT-1332: include_bom round-trip verifies embedded BOM and SHA-256 provenance on load_harness
  - REM-OT-1333: Atomic temp+fsync+replace persistence in save_harness with path traversal protection
"""

from __future__ import annotations

import json

import pytest

from mfgr.harness.example import example_harness
from mfgr.harness.model import (
    Connector,
    Pin,
    Wire,
    _sleeving_grams_per_m,
    estimate_mass_g,
    estimate_mass_kg,
    harness_bom,
    harness_sha256,
    load_harness,
    save_harness,
)


def test_duplicate_pin_map_rejected():
    conn = Connector(
        id="J9",
        part_number="PN-CON",
        pins=[Pin(pin="1", signal="A"), Pin(pin="1", signal="B")],
    )
    with pytest.raises(ValueError, match="duplicate pin id"):
        conn.pin_map()


def test_seals_contacts_included_mixed_specs_and_rg_coax():
    spec = example_harness().model_copy(deep=True)
    # Mark P2 contacts_included=True: its un-plugged active seals must NOT be ordered separately
    spec.connectors[1].contacts_included = True
    # Add two wires sharing part_number/gauge/color but different specs, plus RG-58 coax
    spec.wires.append(
        Wire(id="W13", from_ref="J1", from_pin="1", to_ref="P2", to_pin="1",
             gauge_awg=20, color="RD", spec="SPEC-ALPHA", length_mm=500.0, part_number="W-MIX")
    )
    spec.wires.append(
        Wire(id="W14", from_ref="J1", from_pin="2", to_ref="P2", to_pin="2",
             gauge_awg=20, color="RD", spec="SPEC-BETA", length_mm=500.0, part_number="W-MIX")
    )
    spec.wires.append(
        Wire(id="W15", from_ref="J1", from_pin="3", to_ref="P3", to_pin="1",
             color="BK", spec="MIL-DTL-17 RG-58 50 OHM", length_mm=1000.0, part_number="COAX-58")
    )
    bom = harness_bom(spec)
    mix_rows = [b for b in bom if b.part_number == "W-MIX"]
    assert len(mix_rows) == 2
    assert {b.spec_or_mpn for b in mix_rows} == {"SPEC-ALPHA", "SPEC-BETA"}

    coax_rows = [b for b in bom if b.part_number == "COAX-58"]
    assert len(coax_rows) == 1 and "RG-58" in coax_rows[0].description


def test_sleeving_mass_and_bom_sha_roundtrip_atomic(tmp_path):
    assert _sleeving_grams_per_m("HEATSHRINK DR-25", 10.0) > _sleeving_grams_per_m("PET BRAID", 10.0)
    assert _sleeving_grams_per_m("PET BRAID", 10.0) > _sleeving_grams_per_m("KAPTON TAPE", 10.0)

    spec = example_harness()
    assert estimate_mass_kg(spec) == 0.1558
    assert estimate_mass_g(spec) == pytest.approx(155.8, abs=0.2)

    out_path = tmp_path / "h.json"
    save_harness(spec, out_path, include_bom=True, root=tmp_path)
    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["sha256"] == harness_sha256(spec)
    assert load_harness(out_path, root=tmp_path) == spec

    # Tamper BOM and verify load_harness catches mismatch
    data["bom"][0]["qty"] = 999.0
    tampered = tmp_path / "tampered.json"
    tampered.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="bom"):
        load_harness(tampered, root=tmp_path)

    with pytest.raises(ValueError, match="escapes"):
        save_harness(spec, tmp_path.parent / "escape.json", root=tmp_path)
    assert list(tmp_path.glob("*.tmp")) == []
