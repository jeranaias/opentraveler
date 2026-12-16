"""Regression tests for OT-W2-SHOPIO-HISTORY-CSV-PY.

Covers:
* REM-OT-1585: failed feature computation caches failure reason, not {}, across later rows
* REM-OT-1586: blank work_center_id and missing feats['work_center_id'] skip cleanly; case-insensitive join
* REM-OT-1589: rows_from_edits rejects bool, non-finite, negative setup, and <=0 run edits
* REM-OT-1587: write_history performs locked, fsynced, rollback-safe appends and atomic overwrites
* REM-OT-1588: load_history streams lines, skips malformed JSON lines, and enforces source allowlist
"""

from __future__ import annotations

import json

import pytest
from test_exports import SHOP, make_draft

from mfgr.model import DraftStatus
from mfgr.shopio import history_csv

_PN, _REV = "P-1", "B"
_HEADER = "part_number,revision,op_seq,work_center_id,actual_setup_min,actual_run_min,qty\n"


def test_failed_features_reports_failure_on_all_subsequent_rows():
    drafts = {(_PN, _REV): make_draft(DraftStatus.released)}

    def exploding_features(_d, _shop):
        raise RuntimeError("geometry feature extractor crashed")

    csv_text = _HEADER + f"{_PN},{_REV},10,SAW-01,10,2,5\n{_PN},{_REV},20,VMC-01,30,5,5\n"
    imp = history_csv.rows_from_actuals(csv_text, drafts, SHOP, features=exploding_features)
    assert imp.rows == []
    assert len(imp.skipped) == 2
    assert all("features for P-1 rev B failed" in s for s in imp.skipped), imp.skipped
    assert not any("no drafted op" in s for s in imp.skipped)


def test_blank_and_case_insensitive_work_center_and_missing_feat_wc():
    drafts = {(_PN, _REV): make_draft(DraftStatus.released)}

    def feats(_d, _shop):
        return {
            10: {"work_center_id": "SAW-01", "physics_setup_min": 5.0},
            20: {"physics_setup_min": 10.0},  # intentionally missing work_center_id
        }

    csv_text = (
        _HEADER
        + f"{_PN},{_REV},10,,10,2,5\n"  # blank work_center_id -> must skip
        + f"{_PN},{_REV},10,saw-01,10,2,5\n"  # case-insensitive match -> accepted
        + f"{_PN},{_REV},20,VMC-01,10,2,5\n"  # missing feat work_center_id -> skip, no KeyError
    )
    imp = history_csv.rows_from_actuals(csv_text, drafts, SHOP, features=feats)
    assert len(imp.rows) == 1 and imp.rows[0]["work_center_id"] == "SAW-01"
    assert any("work_center_id is required" in s for s in imp.skipped)
    assert any("has no work_center_id" in s for s in imp.skipped)


def test_rows_from_edits_rejects_bool_non_finite_and_implausible_values():
    d = make_draft(DraftStatus.released)

    def feats(_d, _s):
        return {
            10: {"work_center_id": d.routing.operations[0].work_center_id},
            20: {"work_center_id": d.routing.operations[1].work_center_id},
        }
    bad_cases = [
        [{"field": "routing.operations[20].setup_min", "old": 60, "new": True}],
        [{"field": "routing.operations[20].setup_min", "old": 60, "new": -5.0}],
        [{"field": "routing.operations[20].run_min_per_part", "old": 8, "new": 0.0},
         {"field": "routing.operations[20].machine_min_per_part", "old": 8, "new": 0.0}],
        [{"field": "routing.operations[20].setup_min", "old": 60, "new": float("nan")}],
        [{"field": "routing.operations[20].setup_min", "old": 60, "new": 40.0},
         {"field": "routing.operations[20].setup_min", "old": 40, "new": False}],
    ]
    for edits in bad_cases:
        d_bad = d.model_copy(update={"edits": edits})
        assert history_csv.rows_from_edits(d_bad, SHOP, features=feats) == [], edits


def test_write_history_append_newline_rollback_and_atomic_overwrite(tmp_path, monkeypatch):
    p = tmp_path / "hist.jsonl"
    p.write_text('{"source": "actual", "work_center_id": "SAW-01"}', encoding="utf-8")
    history_csv.write_history([{"source": "actual", "work_center_id": "VMC-01"}], p, append=True)
    lines = p.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and [json.loads(x)["work_center_id"] for x in lines] == ["SAW-01", "VMC-01"]

    # Failed write rolls back partial append instead of corrupting the file
    size_before = p.stat().st_size
    monkeypatch.setattr(history_csv, "_write_all", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        history_csv.write_history([{"source": "actual", "work_center_id": "BAD"}], p, append=True)
    assert p.stat().st_size == size_before

    monkeypatch.undo()
    # Non-finite row rejected before touching file
    with pytest.raises(ValueError):
        history_csv.write_history([{"source": "actual", "actual_setup_min": float("nan")}], p, append=True)
    assert p.stat().st_size == size_before

    # Atomic overwrite with append=False replaces cleanly and cleans up temp files
    history_csv.write_history([{"source": "actual", "work_center_id": "LATHE-01"}], p, append=False)
    assert [json.loads(x)["work_center_id"] for x in p.read_text(encoding="utf-8").splitlines()] == ["LATHE-01"]
    assert not list(tmp_path.glob(f".{p.name}.*.tmp"))


def test_load_history_skips_corrupt_lines_and_rejects_missing_or_unknown_source(tmp_path):
    p = tmp_path / "hist.jsonl"
    p.write_text(
        "\n".join([
            json.dumps({"work_center_id": "SAW-01", "source": "actual"}),
            "{corrupt json line",
            json.dumps(["not", "a", "dict"]),
            json.dumps({"work_center_id": "VMC-01"}),  # missing source
            json.dumps({"work_center_id": "VMC-02", "source": "synthetic"}),  # unknown source
            json.dumps({"work_center_id": "LATHE-01", "source": "engineer_edit"}),
        ]) + "\n",
        encoding="utf-8",
    )
    only_actual = history_csv.load_history(p, include_edits=False)
    assert [r["work_center_id"] for r in only_actual] == ["SAW-01"]

    with_edits = history_csv.load_history(p, include_edits=True)
    assert [r["work_center_id"] for r in with_edits] == ["SAW-01", "LATHE-01"]
