"""Regression tests for OT-W1-SHOPCONF-STORE-PY (REM-OT-1554, REM-OT-1555).

Covers:
* schema_version persistence in ShopFile.write/load
* tolerant field-level migration for legacy/renamed fields
* quarantine (`shop.json.bad-<ts>`) + typed ``ShopConfigError`` on unrecoverable configs
* unconfigured ``load_shop()`` backwards compatibility + ``load_shop(normalized=True)`` parity
"""

from __future__ import annotations

import json

import pytest

from mfgr.routing.shop import demo_shop
from mfgr.shopconf.store import SHOP_SCHEMA_VERSION, ShopConfigError, ShopFile, load_shop, seed_shop, version
from mfgr.shopconf.validate import problems


def test_shop_file_writes_schema_version_and_round_trips(tmp_path):
    p = tmp_path / "shop.json"
    f = ShopFile(p)
    s = f.load()
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw["schema_version"] == SHOP_SCHEMA_VERSION
    assert version(s) == version(seed_shop())


def test_shop_file_migrates_renamed_legacy_fields(tmp_path):
    p = tmp_path / "shop.json"
    legacy = {
        "schema_version": 0,
        "shop_name": "Legacy Renamed Shop",
        "workCenters": [
            {
                "work_center_id": "VMC-1",
                "name": "Legacy Mill",
                "kind": "mill_3ax",
                "processId": "PRC-MILL",
                "envelope_mm": [500.0, 400.0, 300.0],
                "labor_rate": 45.0,
                "machine_rate": 65.0,
                "setup_min": 20.0,
            }
        ],
        "materials": [
            {
                "material_code": "AL6061",
                "name": "6061-T6",
                "density": 2.70,
                "machinability": 1.0,
                "aliases": "6061;AL 6061",
            }
        ],
        "rules": None,
    }
    p.write_text(json.dumps(legacy), encoding="utf-8")
    loaded = ShopFile(p).load()
    assert loaded.name == "Legacy Renamed Shop"
    assert loaded.work_centers[0].id == "VMC-1"
    assert loaded.work_centers[0].process_name == "PRC-MILL"
    assert loaded.materials[0].code == "AL6061"
    assert loaded.materials[0].aliases == ["6061", "AL 6061"]
    assert loaded.processes and loaded.drafting is not None


def test_shop_file_quarantines_corrupt_and_invalid_files_with_typed_error(tmp_path):
    p_bad_json = tmp_path / "shop.json"
    p_bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ShopConfigError) as exc1:
        ShopFile(p_bad_json).load()
    assert not p_bad_json.exists()
    bad_files = list(tmp_path.glob("shop.json.bad-*"))
    assert len(bad_files) == 1
    assert bad_files[0].read_text(encoding="utf-8") == "{not valid json"
    assert exc1.value.quarantine_path == bad_files[0]

    # Unrecoverable schema violation is also quarantined and raises ShopConfigError
    p_bad_schema = tmp_path / "shop_schema.json"
    p_bad_schema.write_text(json.dumps({"name": "Broken", "work_centers": "not-a-list"}), encoding="utf-8")
    with pytest.raises(ShopConfigError) as exc2:
        ShopFile(p_bad_schema).load()
    assert not p_bad_schema.exists()
    assert exc2.value.quarantine_path is not None and exc2.value.quarantine_path.is_file()

    # Unsupported future schema_version is rejected and quarantined
    p_future = tmp_path / "shop_future.json"
    payload = demo_shop().model_dump(mode="json")
    payload["schema_version"] = SHOP_SCHEMA_VERSION + 10
    p_future.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ShopConfigError) as exc3:
        ShopFile(p_future).load()
    assert not p_future.exists()
    assert exc3.value.quarantine_path is not None and "schema_version" in str(exc3.value)


def test_unconfigured_load_shop_backwards_compat_and_normalized_parity(monkeypatch):
    monkeypatch.delenv("MFGR_SHOP_CONFIG", raising=False)
    monkeypatch.delenv("MFGR_DATA_DIR", raising=False)
    plain = load_shop()
    assert plain.model_dump(mode="json") == demo_shop().model_dump(mode="json")

    norm = load_shop(normalized=True)
    expected = seed_shop(sample=False)
    assert norm.model_dump(mode="json") == expected.model_dump(mode="json")
    assert norm.processes and norm.drafting is not None
    assert problems(norm) == []
