"""Regression tests for OT-W2-DRAWING-LINT-INIT-PY.

Covers:
  - REM-OT-1015: load_json validates argument types and surfaces OSError/ValueError cleanly
  - REM-OT-1016: load_plan rejects None/non-dict entries inside list plans
  - REM-OT-1013: multi-dot nominal strings rejected before float() coercion
  - REM-OT-1017: plan_datums validated cleanly via load_plan_datums and passed into Ctx constructor
  - REM-OT-1019: failing rules log traceback and record Violation under rule.__name__
  - REM-OT-1018: verdict/SCORE_WEIGHTS/sort use enum-driven lookup rather than hardcoded string keys
"""

from __future__ import annotations

import logging

import pytest

import mfgr.drawing_lint as dl
from mfgr.drawing_lint.rules import Severity, Violation
from mfgr.drawing_lint.svgsheet import SheetModel


def test_load_json_rejects_bad_types_missing_and_invalid_json(tmp_path):
    with pytest.raises(TypeError):
        dl.load_json(12345)
    with pytest.raises(OSError):
        dl.load_json(tmp_path / "does_not_exist.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        dl.load_json(bad_json)

    list_json = tmp_path / "list.json"
    list_json.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError, match="expected JSON object"):
        dl.load_json(list_json)


def test_load_plan_rejects_none_non_dict_and_multidot_nominal():
    with pytest.raises(ValueError, match="malformed characteristic entry"):
        dl.load_plan([None])
    with pytest.raises((TypeError, ValueError)):
        dl.load_plan([123])
    with pytest.raises(ValueError, match="malformed plan dict"):
        dl.load_plan({"plan": [{"id": "C1"}]})

    with pytest.raises(ValueError, match="unparseable plan row"):
        dl.load_plan({"plan": ["C1 F001 Width 1.2.3 mm"]})


def test_plan_datums_validated_and_passed_to_ctx(monkeypatch):
    assert dl.load_plan_datums([{"id": "C1", "nominal": 10.0, "unit": "mm"}]) is None
    with pytest.raises(ValueError, match="datums"):
        dl.load_plan_datums({"characteristics": [], "datums": "A"})

    captured = {}

    class _FakeCtx:
        def __init__(self, sheet, plan, plan_datums, meta, drawing, geometry, config):
            captured["plan_datums"] = plan_datums

    monkeypatch.setattr(dl, "Ctx", _FakeCtx)
    monkeypatch.setattr(dl, "ALL_RULES", [])
    sheet = SheetModel(420.0, 297.0, [], [], [], [], [])
    plan_obj = {
        "characteristics": [{"id": "C1", "nominal": 10.0, "unit": "mm"}],
        "datums": [{"letter": "A", "kind": "plane"}],
    }
    dl.lint_sheet(sheet, plan=plan_obj)
    assert captured["plan_datums"] == [{"letter": "A", "kind": "plane"}]


def test_broken_rule_logs_traceback_and_uses_rule_name(monkeypatch, caplog):
    def _explode(ctx):
        raise RuntimeError("boom inside rule")

    _explode.__name__ = "RULE_EXPLODE_99"
    monkeypatch.setattr(dl, "ALL_RULES", [_explode])
    sheet = SheetModel(420.0, 297.0, [], [], [], [], [])
    with caplog.at_level(logging.ERROR):
        out = dl.lint_sheet(sheet)
    assert len(out) == 1
    assert out[0].rule == "RULE_EXPLODE_99"
    assert out[0].severity == Severity.major
    assert "RuntimeError: boom inside rule" in out[0].message
    assert any("RULE_EXPLODE_99" in rec.message for rec in caplog.records)


def test_verdict_and_score_weights_follow_severity_enum():
    for sev in Severity:
        assert sev in dl.SCORE_WEIGHTS
    v = [Violation("X1", Severity.minor, "m1"), Violation("X2", Severity.minor, "m2")]
    ok, counts = dl.verdict(v)
    assert ok is True
    assert set(counts) == {s.value for s in Severity}
    assert dl.score(v) == 2 * dl.SCORE_WEIGHTS[Severity.minor]
