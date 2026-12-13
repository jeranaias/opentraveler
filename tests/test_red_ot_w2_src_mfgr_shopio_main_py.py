"""Regression tests for OT-W2-SHOPIO-MAIN-PY.

Covers:
* REM-OT-1579: missing data_dir / mfgr.sqlite3 exits non-zero (3) without creating a store
* REM-OT-1581: shop subcommand exposes --rules and enforces validate.problems gate
* REM-OT-1578: --shop handles missing/corrupt JSON with exit code 2 (no traceback)
* REM-OT-1582: total actuals import failure prints skipped lines to stderr and exits 2
* REM-OT-1580: --out rejects live API store/config paths and locked output files
"""

from __future__ import annotations

import fcntl
import json

from test_exports import make_draft

from mfgr.api.store import Store
from mfgr.model import DraftStatus
from mfgr.shopio.__main__ import main

_WC_CSV = (
    "id,name,kind,process_id,process_name,env_x_in,env_y_in,env_z_in,"
    "labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw\n"
    "VMC-01,VMC,mill_3ax,MILL,Milling,30,16,20,42,65,30,15\n"
)
_MAT_CSV = "code,name,density_g_cm3,machinability\nAL6061-T6,6061-T6,2.7,1.0\n"


def test_history_rejects_missing_data_dir_or_db_without_creating_store(tmp_path, capsys):
    missing_dir = tmp_path / "does_not_exist"
    out_file = tmp_path / "history.jsonl"
    rc = main(["history", "--data-dir", str(missing_dir), "--edits", "--out", str(out_file)])
    assert rc == 3
    assert not missing_dir.exists()
    assert not out_file.exists()
    assert "not found" in capsys.readouterr().err.lower()


def test_shop_subcommand_accepts_rules_and_gates_with_validate_problems(tmp_path, capsys):
    wc_p = tmp_path / "wc.csv"
    mat_p = tmp_path / "mat.csv"
    wc_p.write_text(_WC_CSV, encoding="utf-8")
    mat_p.write_text(_MAT_CSV, encoding="utf-8")

    # Machining WC + --rules final_inspect must fail validate.problems without writing output
    bad_out = tmp_path / "bad_shop.json"
    rc_bad = main([
        "shop", "--work-centers", str(wc_p), "--materials", str(mat_p),
        "--rules", "final_inspect,pack", "--out", str(bad_out),
    ])
    assert rc_bad == 2
    assert not bad_out.exists()
    assert "machining rules" in capsys.readouterr().err.lower()

    ok_out = tmp_path / "ok_shop.json"
    rc_ok = main([
        "shop", "--work-centers", str(wc_p), "--materials", str(mat_p),
        "--rules", "stock_prep,mill_setup_per_axis", "--out", str(ok_out),
    ])
    assert rc_ok == 0
    assert json.loads(ok_out.read_text(encoding="utf-8"))["rules"] == ["stock_prep", "mill_setup_per_axis"]


def _seed_store(data_dir):
    store = Store(data_dir / "mfgr.sqlite3")
    try:
        store.insert_draft(make_draft(DraftStatus.released))
    finally:
        store.close()


def test_history_handles_bad_shop_json_cleanly(tmp_path, capsys):
    data_dir = tmp_path / "data"
    _seed_store(data_dir)
    bad_shop = tmp_path / "corrupt_shop.json"
    bad_shop.write_text("{not json", encoding="utf-8")
    out_file = tmp_path / "history.jsonl"

    rc = main([
        "history", "--data-dir", str(data_dir), "--edits",
        "--shop", str(bad_shop), "--out", str(out_file),
    ])
    assert rc == 2
    assert not out_file.exists()
    assert "failed to load shop config" in capsys.readouterr().err.lower()

    rc_missing = main([
        "history", "--data-dir", str(data_dir), "--edits",
        "--shop", str(tmp_path / "missing_shop.json"), "--out", str(out_file),
    ])
    assert rc_missing == 2


def test_history_total_actuals_failure_exits_nonzero_and_logs_skips_to_stderr(tmp_path, capsys):
    data_dir = tmp_path / "data"
    _seed_store(data_dir)
    actuals = tmp_path / "actuals.csv"
    actuals.write_text(
        "part_number,revision,op_seq,work_center_id,actual_setup_min,actual_run_min,qty\n"
        "UNKNOWN-PART,A,10,VMC-01,20,5,10\n",
        encoding="utf-8",
    )
    out_file = tmp_path / "history.jsonl"

    rc = main([
        "history", "--data-dir", str(data_dir),
        "--actuals", str(actuals), "--out", str(out_file),
    ])
    captured = capsys.readouterr()
    assert rc == 2
    assert not out_file.exists()
    assert "skipped" in captured.err.lower()
    assert "0 valid rows" in captured.err.lower()


def test_history_rejects_aliased_db_out_and_locked_output(tmp_path, capsys):
    data_dir = tmp_path / "data"
    _seed_store(data_dir)

    rc_db = main([
        "history", "--data-dir", str(data_dir), "--edits",
        "--out", str(data_dir / "mfgr.sqlite3"),
    ])
    assert rc_db == 2
    assert "alias" in capsys.readouterr().err.lower()

    out_file = tmp_path / "history.jsonl"
    lock_file = tmp_path / f".{out_file.name}.lock"
    with lock_file.open("a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            rc_locked = main([
                "history", "--data-dir", str(data_dir), "--edits",
                "--out", str(out_file),
            ])
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    assert rc_locked == 4
    assert "locked" in capsys.readouterr().err.lower()
