"""Regression tests for OT-W1-SHOPIO-MAIN-PY (REM-OT-1575, REM-OT-1576).

Verifies:
* ``_drafts(data_dir)`` opens SQLite read-only without creating missing DB files
* SQLite connections are closed reliably (works while live Store writer is open, and on 0444 DB)
* latest draft per ``(part_number, revision)`` wins regardless of ``Store.list_drafts()`` DESC order
* CLI ``shop`` and ``history`` subcommands work end-to-end
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path

from test_exports import make_draft

from mfgr.api.store import Store
from mfgr.model import DraftStatus
from mfgr.shopio.__main__ import _drafts, main


def test_drafts_does_not_create_missing_db_and_reads_readonly_db(tmp_path):
    # Missing DB -> returns {} and does NOT create mfgr.sqlite3
    assert _drafts(tmp_path) == {}
    db_path = tmp_path / "mfgr.sqlite3"
    assert not db_path.exists()

    # Seed one draft, close Store, make DB file read-only (0444), and verify _drafts succeeds
    store = Store(db_path)
    try:
        d = make_draft(DraftStatus.released)
        store.insert_draft(d)
    finally:
        store.close()

    os.chmod(db_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        got = _drafts(tmp_path)
        assert list(got) == [(d.part.part_number, d.part.revision)]
        assert got[(d.part.part_number, d.part.revision)].id == d.id
    finally:
        os.chmod(db_path, stat.S_IWUSR | stat.S_IRUSR)


def test_drafts_selects_latest_draft_even_with_same_timestamp_and_revisions(tmp_path):
    db_path = tmp_path / "mfgr.sqlite3"
    store = Store(db_path)
    try:
        d_old = make_draft(DraftStatus.released).model_copy(update={"id": "d-old"})
        d_mid = make_draft(DraftStatus.released).model_copy(
            update={"id": "d-mid", "edits": [{"field": "routing.operations[20].setup_min", "old": 60, "new": 55}]},
        )
        store.insert_draft(d_old)
        store.insert_draft(d_mid)
        # Force identical timestamps so tie-breaking must still keep the later insertion / revision
        store._db.execute("UPDATE drafts SET created_at='2026-01-01T00:00:00.000+00:00', "
                          "updated_at='2026-01-01T00:00:00.000+00:00'")
        d_rev2 = store.new_revision(d_mid, "j.engineer")
        d_rev2 = d_rev2.model_copy(update={
            "edits": [{"field": "routing.operations[20].setup_min", "old": 55, "new": 42}],
        })
        store.save_draft(d_rev2)

        # Keep Store open (WAL mode) while _drafts reads concurrently and closes its own handle
        got = _drafts(tmp_path)
        chosen = got[(d_old.part.part_number, d_old.part.revision)]
        assert chosen.id == d_rev2.id
        assert chosen.edits == d_rev2.edits
    finally:
        store.close()


def test_drafts_rejects_mismatched_row_part_identity(tmp_path):
    db_path = tmp_path / "mfgr.sqlite3"
    store = Store(db_path)
    try:
        d = make_draft(DraftStatus.released)
        store.insert_draft(d)
        store._db.execute("UPDATE drafts SET part_number='WRONG-PN' WHERE id=?", (d.id,))
    finally:
        store.close()

    try:
        _drafts(tmp_path)
    except ValueError as exc:
        assert "WRONG-PN" in str(exc)
    else:
        raise AssertionError("expected ValueError when row part_number disagrees with Draft JSON")


def test_drafts_closes_sqlite_connection_in_finally(tmp_path, monkeypatch):
    db_path = tmp_path / "mfgr.sqlite3"
    store = Store(db_path)
    try:
        store.insert_draft(make_draft(DraftStatus.released))
    finally:
        store.close()

    closed = []
    real_connect = sqlite3.connect

    class _TrackedConn:
        def __init__(self, inner):
            object.__setattr__(self, "_inner", inner)

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def __setattr__(self, name, value):
            setattr(self._inner, name, value)

        def close(self):
            closed.append(True)
            return self._inner.close()

    monkeypatch.setattr("mfgr.shopio.__main__.sqlite3.connect", lambda *a, **kw: _TrackedConn(real_connect(*a, **kw)))
    got = _drafts(tmp_path)
    assert len(got) == 1
    assert closed == [True]


def test_cli_shop_and_history_end_to_end(tmp_path):
    wc_csv = tmp_path / "wc.csv"
    mat_csv = tmp_path / "mat.csv"
    wc_csv.write_text(
        "id,name,kind,process_id,process_name,env_x_in,env_y_in,env_z_in,"
        "labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw\n"
        "VMC-01,VMC,mill_3ax,MILL,Milling,30,16,20,42,65,30,15\n",
        encoding="utf-8",
    )
    mat_csv.write_text("code,name,density_g_cm3,machinability\nAL6061-T6,6061-T6,2.7,1.0\n", encoding="utf-8")
    shop_json = tmp_path / "shop.json"

    assert main(["shop", "--work-centers", str(wc_csv), "--materials", str(mat_csv),
                 "--name", "CLI Shop", "--out", str(shop_json)]) == 0
    assert json.loads(shop_json.read_text(encoding="utf-8"))["schema_version"] == 1

    # Invalid shop name triggers validate.problems gate -> exit 2
    assert main(["shop", "--work-centers", str(wc_csv), "--materials", str(mat_csv),
                 "--name", "   ", "--out", str(tmp_path / "bad.json")]) == 2

    data_dir = tmp_path / "data"
    store = Store(data_dir / "mfgr.sqlite3")
    try:
        d1 = make_draft(DraftStatus.released).model_copy(update={
            "id": "d-1",
            "edits": [{"field": "routing.operations[20].setup_min", "old": 60, "new": 50}],
        })
        store.insert_draft(d1)
        d2 = store.new_revision(d1, "j.engineer").model_copy(update={
            "edits": [{"field": "routing.operations[20].setup_min", "old": 50, "new": 38}],
        })
        store.save_draft(d2)
    finally:
        store.close()

    hist_out = tmp_path / "history.jsonl"
    assert main(["history", "--data-dir", str(data_dir), "--edits", "--out", str(hist_out)]) == 0
    lines = [json.loads(line) for line in hist_out.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 1
    assert lines[0]["actual_setup_min"] == 38
    assert lines[0]["source"] == "engineer_edit"
    assert Path(hist_out).is_file()
