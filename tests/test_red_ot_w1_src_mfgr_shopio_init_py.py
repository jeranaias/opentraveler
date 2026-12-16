"""Regression tests for OT-W1-SHOPIO-INIT-PY (REM-OT-1568, REM-OT-1569, REM-OT-1570).

Verifies:
* ``mfgr.shopio`` exports the ``ShopFile`` persistence seam and ``validate.problems`` gate
* ``load_shop_csv``, ``write_shop_json``, and ``save_shop_config`` reject non-empty ``problems(shop)``
* ``mfgr.shopio.write_history`` performs lock-serialized, fsynced JSONL writes safely under concurrency
"""

from __future__ import annotations

import json
import threading

import pytest

import mfgr.shopio as shopio
from mfgr.model import ShopConfig
from mfgr.shopconf.store import seed_shop

WC_OK = (
    "id,name,kind,process_id,process_name,env_x_in,env_y_in,env_z_in,"
    "labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw\n"
    "VF2,Haas VF-2,mill_3ax,MILL,CNC milling,30,16,20,42,65,45,22.4\n"
)
MAT_OK = "code,name,density_g_cm3,machinability\nAL6061,6061-T6,2.70,1.0\n"


def test_public_api_exports_store_seam_and_conformance_gate():
    expected = {
        "ShopConfigError", "ShopFile", "load_shop", "normalize",
        "problems", "save_shop_config", "shop_file", "version", "write_history",
    }
    assert expected <= set(shopio.__all__)
    for name in expected:
        assert hasattr(shopio, name)


def test_load_shop_csv_and_write_shop_json_enforce_problems_gate(tmp_path):
    # Empty shop name passes low-level shop_csv parser but fails validate.problems
    with pytest.raises(shopio.ShopCsvError, match="shop needs a name"):
        shopio.load_shop_csv(WC_OK, MAT_OK, name="   ")

    # Machining WC with only non-machining rules fails _rules_consistency
    with pytest.raises(shopio.ShopCsvError, match="machining rules"):
        shopio.load_shop_csv(WC_OK, MAT_OK, name="Bad Rules Shop", rules=["final_inspect"])

    # write_shop_json refuses to write an invalid ShopConfig to disk
    bad_shop = ShopConfig(name="   ", work_centers=[], materials=[])
    out = tmp_path / "shop.json"
    with pytest.raises(shopio.ShopCsvError):
        shopio.write_shop_json(bad_shop, out)
    assert not out.exists()


def test_save_shop_config_normalizes_and_round_trips_canonically(tmp_path, monkeypatch):
    shop = shopio.load_shop_csv(WC_OK, MAT_OK, name="Canonical Shop")
    cfg_path = tmp_path / "shop.json"
    monkeypatch.setenv("MFGR_SHOP_CONFIG", str(cfg_path))

    saved = shopio.save_shop_config(shop)
    assert cfg_path.is_file()
    assert saved.processes and saved.drafting is not None
    loaded = shopio.load_shop()
    assert shopio.version(loaded) == shopio.version(saved)

    # Bad shop fails gate before writing
    bad = seed_shop().model_copy(update={"name": ""})
    with pytest.raises(shopio.ShopCsvError):
        shopio.save_shop_config(bad, tmp_path / "never.json")
    assert not (tmp_path / "never.json").exists()


def test_write_history_concurrent_threads_and_atomic_overwrite(tmp_path):
    path = tmp_path / "history.jsonl"
    # Pre-seed without trailing newline to ensure append keeps JSONL valid
    path.write_text('{"seed": true}', encoding="utf-8")

    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def worker(wid: int) -> None:
        try:
            barrier.wait()
            rows = [{"worker": wid, "seq": i, "source": "actual"} for i in range(10)]
            shopio.write_history(rows, path, append=True)
        except BaseException as exc:  # noqa: BLE001 - collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 81
    parsed = [json.loads(line) for line in lines]
    assert parsed[0] == {"seed": True}
    assert len([r for r in parsed[1:] if r.get("source") == "actual"]) == 80

    # Atomic overwrite with append=False
    shopio.write_history([{"only": 1}], path, append=False)
    assert [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] == [{"only": 1}]
