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


def _fails_loudly_and_leaves_file(p, raw: str, *needles: str) -> ShopConfigError:
    """Load must raise, name what is wrong, and leave the file byte-for-byte where it was:
    no quarantine rename, no reseed (an older build rolled back to must still find it)."""
    p.write_text(raw, encoding="utf-8")
    f = ShopFile(p)
    for _ in range(2):  # a second load fails the same way; nothing was reseeded in between
        with pytest.raises(ShopConfigError) as exc:
            f.load()
        assert p.read_text(encoding="utf-8") == raw
    assert not list(p.parent.glob(p.name + ".bad-*"))
    msg = str(exc.value)
    assert "drafting is refused" in msg and str(p) in msg
    for n in needles:
        assert n in msg, (n, msg)
    assert exc.value.quarantine_path is None
    return exc.value


def test_invalid_shop_file_fails_loudly_and_is_never_moved_or_reseeded(tmp_path):
    _fails_loudly_and_leaves_file(tmp_path / "a.json", "{not valid json", "corrupt JSON")
    _fails_loudly_and_leaves_file(tmp_path / "b.json", "[1, 2]", "JSON object")

    # a field that fails validation is named in the error
    bad = demo_shop().model_dump(mode="json")
    bad["work_centers"][0]["labor_rate_per_hr"] = "forty"
    _fails_loudly_and_leaves_file(tmp_path / "c.json", json.dumps(bad), "work_centers.0.labor_rate_per_hr")
    _fails_loudly_and_leaves_file(tmp_path / "d.json", json.dumps({"name": "Broken", "work_centers": "not-a-list"}),
                                  "work_centers")

    # a file from a newer build is refused, not rewritten
    future = demo_shop().model_dump(mode="json")
    future["schema_version"] = SHOP_SCHEMA_VERSION + 10
    _fails_loudly_and_leaves_file(tmp_path / "e.json", json.dumps(future), "schema_version")


def test_fixing_the_file_clears_the_error(tmp_path):
    p = tmp_path / "shop.json"
    bad = demo_shop().model_dump(mode="json")
    bad["work_centers"][0]["labor_rate_per_hr"] = "forty"
    p.write_text(json.dumps(bad), encoding="utf-8")
    f = ShopFile(p)
    with pytest.raises(ShopConfigError):
        f.load()
    bad["work_centers"][0]["labor_rate_per_hr"] = 40.0
    p.write_text(json.dumps(bad), encoding="utf-8")
    assert f.load().work_centers[0].labor_rate_per_hr == 40.0


def test_service_refuses_to_draft_on_an_invalid_shop_file(tmp_path):
    from api_fakes import fake_stages, make_client

    from mfgr import pipeline

    data = tmp_path / "data"
    data.mkdir()
    bad = demo_shop().model_dump(mode="json")
    bad["work_centers"][0]["labor_rate_per_hr"] = "forty"
    raw = json.dumps(bad)
    (data / "shop.json").write_text(raw, encoding="utf-8")
    _client, svc, _ = make_client(tmp_path, stages=fake_stages(shop=pipeline.load_shop))
    with pytest.raises(ShopConfigError, match="work_centers.0.labor_rate_per_hr"):
        svc.stages.shop()
    assert (data / "shop.json").read_text(encoding="utf-8") == raw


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
