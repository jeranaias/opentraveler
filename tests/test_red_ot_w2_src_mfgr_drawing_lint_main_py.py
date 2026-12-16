"""Regression tests for OT-W2-DRAWING-LINT-MAIN-PY.

Covers:
  - REM-OT-1027: Declared __all__ surface covers every symbol __main__.py imports
  - REM-OT-1021: Invalid SVG/JSON/plan/xml errors return exit code 2 cleanly on stderr
  - REM-OT-1023: --json output carries schema, svg_sha256, drawing_id, generated_at provenance
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

import mfgr.drawing_lint as dl
from mfgr.drawing_lint.__main__ import SCHEMA_VERSION, main as cli_main


def _minimal_clean_svg(path: Path) -> Path:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="420mm" height="297mm" viewBox="0 0 420 297">'
        '<rect x="10" y="10" width="400" height="277" stroke="#000" fill="none" stroke-width="0.5"/>'
        '<line x1="80" y1="80" x2="180" y2="80" stroke="#000" stroke-width="0.5"/>'
        '</svg>'
    )
    path.write_text(svg, encoding="utf-8")
    return path


def test_package_all_exports_main_dependencies():
    for sym in ("lint", "verdict", "load_json", "MAX_SVG_BYTES"):
        assert sym in dl.__all__


def test_cli_exit_code_2_on_bad_inputs(tmp_path, capsys):
    missing_svg = tmp_path / "missing.svg"
    assert cli_main([str(missing_svg)]) == 2
    assert "error:" in capsys.readouterr().err

    svg = _minimal_clean_svg(tmp_path / "sheet.svg")
    bad_json = tmp_path / "corrupt.json"
    bad_json.write_text("{corrupt", encoding="utf-8")
    assert cli_main([str(svg), "--drawing", str(bad_json)]) == 2
    assert "error:" in capsys.readouterr().err

    bad_svg = tmp_path / "bad.svg"
    bad_svg.write_text("<svg><unclosed>", encoding="utf-8")
    assert cli_main([str(bad_svg)]) == 2
    assert "error:" in capsys.readouterr().err


def test_cli_json_provenance_and_require_evidence_flag(tmp_path, capsys):
    svg = _minimal_clean_svg(tmp_path / "PART-901_A.svg")
    expected_sha = hashlib.sha256(svg.read_bytes()).hexdigest()

    rc_json = cli_main([str(svg), "--json"])
    assert rc_json in (0, 1)
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == SCHEMA_VERSION == "opentraveler.drawing_lint/1"
    assert payload["svg_sha256"] == expected_sha
    assert payload["drawing_id"] == "PART-901_A"
    parsed_ts = datetime.fromisoformat(payload["generated_at"])
    assert parsed_ts.tzinfo is not None

    drawing_json = tmp_path / "drawing.json"
    drawing_json.write_text(json.dumps({"part_number": "EX-PART-42", "svg_path": str(svg.name)}), encoding="utf-8")
    cli_main(["--drawing", str(drawing_json), "--json", "--require-evidence"])
    ev_payload = json.loads(capsys.readouterr().out)
    assert ev_payload["drawing_id"] == "EX-PART-42"
    assert ev_payload["pass"] is False
    assert set(ev_payload["evidence_missing"]) == {"--plan", "--meta", "--geometry"}
