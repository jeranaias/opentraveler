"""Regression tests for OT-W1-DRAWING-LINT-INIT-PY (REM-OT-1012, REM-OT-1014)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mfgr.drawing.export import write_svg
from mfgr.drawing.sheet import BORDER, VISIBLE, Line, Poly, Sheet, Text
from mfgr.drawing_lint import MAX_SVG_BYTES, Severity, convert_length, lint, lint_sheet, lint_text, load_plan


def _minimal_svg_file(path):
    sh = Sheet(width=420.0, height=297.0, size_name="A3")
    sh.add(Poly([(10, 10), (410, 10), (410, 287), (10, 287)], layer=BORDER, style="border", closed=True))
    sh.add(Line(50, 50, 150, 50, layer=VISIBLE, style="visible"))
    sh.add(Text(100, 100, "25.4", 3.5))
    write_svg(sh, str(path))
    return path


def test_load_plan_carries_critical_imperial_units_and_rejects_malformed(tmp_path):
    summary = {
        "plan": [
            "C001 F001 Critical bore diameter 1.50 in [CRITICAL]",
            "C002 None Chamfer angle 45 deg",
        ]
    }
    plan_file = tmp_path / "summary.json"
    plan_file.write_text(json.dumps(summary), encoding="utf-8")

    rows = load_plan(str(plan_file))
    assert rows is not None and len(rows) == 2
    assert rows[0]["critical"] is True
    assert rows[0]["class"] == "critical"
    assert rows[0]["unit"] == "in"
    assert rows[0]["nominal_in"] == pytest.approx(1.5)
    assert rows[0]["nominal_mm"] == pytest.approx(38.1)
    assert convert_length(1.0, "inches", "mm") == pytest.approx(25.4)

    rows_mm = load_plan(str(plan_file), target_unit="mm")
    assert rows_mm[0]["unit"] == "mm"
    assert rows_mm[0]["nominal"] == pytest.approx(38.1)

    bad_file = tmp_path / "bad_summary.json"
    bad_file.write_text(json.dumps({"plan": ["UNPARSEABLE_GARBAGE_ROW"]}), encoding="utf-8")
    with pytest.raises(ValueError, match="unparseable"):
        load_plan(str(bad_file))

    sh_model = lint_text(Path(_minimal_svg_file(tmp_path / "ok.svg")).read_text(encoding="utf-8"))
    assert isinstance(sh_model, list)

    from mfgr.drawing_lint import read_svg

    sm = read_svg(str(tmp_path / "ok.svg"))
    bad_viols = lint_sheet(sm, plan=str(bad_file))
    plan_errs = [v for v in bad_viols if v.rule == "PLAN" and v.severity == Severity.major]
    assert len(plan_errs) == 1


def test_lint_enforces_root_confinement_regular_file_and_byte_cap(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    outside = _minimal_svg_file(tmp_path / "outside.svg")
    inside = _minimal_svg_file(work / "inside.svg")

    d_rec = work / "drawing.json"
    d_rec.write_text(json.dumps({"svg_path": "../outside.svg"}), encoding="utf-8")

    with pytest.raises(ValueError, match="escapes allowed root"):
        lint(drawing=str(d_rec))

    with pytest.raises(ValueError, match="escapes allowed root"):
        lint(str(outside), root=str(work))

    # Directory is not a regular file
    with pytest.raises(ValueError, match="regular file"):
        lint(str(work))

    # Byte cap enforcement
    assert MAX_SVG_BYTES >= 1024
    with pytest.raises(ValueError, match="exceeds limit"):
        lint(str(inside), root=str(work), max_bytes=32)

    # Valid path inside root passes confinement
    assert isinstance(lint(str(inside), root=str(work)), list)
