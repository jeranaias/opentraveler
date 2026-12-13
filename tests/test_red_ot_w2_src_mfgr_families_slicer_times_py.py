"""Regression tests for src/mfgr/families/slicer_times.py (Wave 2: REM-OT-1176..REM-OT-1182)."""

from __future__ import annotations

import json

import pytest

from mfgr.families.slicer_times import SlicerTimesError, configured_path, load, load_configured


def test_conflicting_time_columns_raise_slicer_times_error(tmp_path):
    """REM-OT-1176: Coexisting print_time and seconds/minutes columns raise SlicerTimesError."""
    p = tmp_path / "conflict.csv"
    p.write_text("part_number,print_time,seconds\nA-1,10,300\n", encoding="utf-8")
    with pytest.raises(SlicerTimesError, match="conflicting"):
        load(p)


def test_seconds_column_validation_raises_slicer_times_error(tmp_path):
    """REM-OT-1177: Invalid or boolean seconds values raise SlicerTimesError, not bare ValueError."""
    p = tmp_path / "bad_sec.csv"
    p.write_text("part_number,seconds\nA-1,soon\n", encoding="utf-8")
    with pytest.raises(SlicerTimesError):
        load(p)

    pj = tmp_path / "bool_sec.json"
    pj.write_text(json.dumps([{"part_number": "A-1", "seconds": True}]), encoding="utf-8")
    with pytest.raises(SlicerTimesError):
        load(pj)


def test_json_io_and_parse_errors_raise_slicer_times_error(tmp_path):
    """REM-OT-1180: Corrupt JSON and missing files raise SlicerTimesError naming the path."""
    bad = tmp_path / "corrupt.json"
    bad.write_text("{broken", encoding="utf-8")
    with pytest.raises(SlicerTimesError, match="corrupt.json"):
        load(bad)

    missing = tmp_path / "missing.json"
    with pytest.raises(SlicerTimesError, match="missing.json"):
        load(missing)


def test_json_dict_branch_validates_positivity_parts_and_revisions(tmp_path):
    """REM-OT-1178: JSON dict shorthand rejects non-positive values and supports object entries with parts/revision."""
    bad = tmp_path / "neg.json"
    bad.write_text(json.dumps({"A-1": -5}), encoding="utf-8")
    with pytest.raises(SlicerTimesError):
        load(bad)

    ok = tmp_path / "obj.json"
    ok.write_text(json.dumps({"A-1": {"minutes": 60, "parts": 3, "revision": "B"}}), encoding="utf-8")
    loaded = load(ok)
    assert loaded == {("A-1", "B"): 20.0}


def test_duplicate_part_revision_rows_raise_slicer_times_error(tmp_path):
    """REM-OT-1179: Duplicate (part_number, revision) entries fail cleanly instead of silent overwrite."""
    p = tmp_path / "dup.csv"
    p.write_text("part_number,revision,minutes\nA-1,A,10\nA-1,A,20\n", encoding="utf-8")
    with pytest.raises(SlicerTimesError, match="duplicate"):
        load(p)


def test_configured_path_containment_and_error_redaction(tmp_path, monkeypatch):
    """REM-OT-1181: MFGR_PRINT_TIMES cannot escape MFGR_DATA_DIR and raw row dicts are not echoed."""
    data_dir = tmp_path / "data"
    outside = tmp_path / "outside.csv"
    data_dir.mkdir()
    outside.write_text("part_number,minutes\nA-1,10\n", encoding="utf-8")
    monkeypatch.setenv("MFGR_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MFGR_PRINT_TIMES", str(outside))
    with pytest.raises(SlicerTimesError, match="escapes"):
        configured_path()

    secret_csv = tmp_path / "secret.csv"
    secret_csv.write_text("part_number,minutes,secret_col\nA-1,,TOP_SECRET_ROW_VALUE\n", encoding="utf-8")
    with pytest.raises(SlicerTimesError) as ei:
        load(secret_csv)
    assert "TOP_SECRET_ROW_VALUE" not in str(ei.value)


def test_explicit_missing_mfgr_print_times_raises_instead_of_none(tmp_path, monkeypatch):
    """REM-OT-1182: Unset config returns None, but explicit missing MFGR_PRINT_TIMES raises SlicerTimesError."""
    monkeypatch.delenv("MFGR_PRINT_TIMES", raising=False)
    monkeypatch.delenv("MFGR_DATA_DIR", raising=False)
    assert load_configured() is None

    monkeypatch.setenv("MFGR_PRINT_TIMES", str(tmp_path / "nonexistent.csv"))
    with pytest.raises(SlicerTimesError, match="does not exist"):
        load_configured()
