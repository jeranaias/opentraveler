"""Regression tests for scripts/relint_drawings.py (OT-W3-SCRIPTS-RELINT-DRAWINGS-PY)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "scripts" / "relint_drawings.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scripts_relint_drawings", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scripts_relint_drawings"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_cli_validates_argv_and_nonexistent_dir(tmp_path):
    proc_missing = subprocess.run([sys.executable, str(MOD_PATH)], capture_output=True, text=True)
    assert proc_missing.returncode == 2
    assert "usage:" in proc_missing.stderr

    rl = _load_mod()
    assert rl.main(tmp_path / "does_not_exist") == 2


def test_relint_multisheet_meta_precedence_error_isolation_and_exit_code(tmp_path, monkeypatch):
    rl = _load_mod()

    # Dir with two sheets and run-local meta.json
    d1 = tmp_path / "part_multi"
    d1.mkdir()
    (d1 / "P1_A.svg").write_text("<svg/>", encoding="utf-8")
    (d1 / "P1_B.svg").write_text("<svg/>", encoding="utf-8")
    (d1 / "meta.json").write_text(json.dumps({"part_number": "P1", "source_marker": "from_run"}), encoding="utf-8")

    # Dir that raises during lint
    d2 = tmp_path / "part_err"
    d2.mkdir()
    (d2 / "P2_A.svg").write_text("<svg/>", encoding="utf-8")

    # Empty dir (no *_?.svg)
    d3 = tmp_path / "part_empty"
    d3.mkdir()

    seen_metas: list[tuple[str, dict | None]] = []

    def _fake_lint(svg_path, plan=None, meta=None, drawing=None, geometry=None):
        seen_metas.append((Path(svg_path).name, meta))
        if "P2_A" in svg_path:
            raise RuntimeError("corrupt svg")
        return []

    def _fake_verdict(found):
        return (False, {"critical": 0, "major": 1, "minor": 0}) if seen_metas[-1][0] == "P1_B.svg" else (
            True, {"critical": 0, "major": 0, "minor": 0}
        )

    import mfgr.drawing_lint as dl

    monkeypatch.setattr(dl, "lint", _fake_lint)
    monkeypatch.setattr(dl, "verdict", _fake_verdict)

    rc = rl.main(tmp_path)
    assert rc == 1  # both a FAIL sheet and an ERROR occurred

    # Both sheets in part_multi linted and got run meta
    p1_metas = [(name, m) for name, m in seen_metas if name.startswith("P1_")]
    assert [name for name, _ in p1_metas] == ["P1_A.svg", "P1_B.svg"]
    assert all(m and m.get("source_marker") == "from_run" for _, m in p1_metas)
    agg = json.loads((d1 / "lint.json").read_text(encoding="utf-8"))
    assert agg["pass"] is False
    assert set(agg["sheets"]) == {"P1_A.svg", "P1_B.svg"}
    assert agg["sheets"]["P1_A.svg"]["meta_source"] == "run"

    err_lint = json.loads((d2 / "lint.json").read_text(encoding="utf-8"))
    assert err_lint["pass"] is False and "RuntimeError: corrupt svg" in err_lint["error"]

    status = json.loads((tmp_path / "drawings_status.json").read_text(encoding="utf-8"))
    assert status["failed"] == 1 and status["errors"] == 1
    assert status["sheets"]["part_empty"]["status"] == "skipped"


def test_relint_rejects_symlink_dir(tmp_path, monkeypatch):
    rl = _load_mod()
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "sym_dir"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted in environment")
    import mfgr.drawing_lint as dl

    monkeypatch.setattr(dl, "lint", lambda *a, **k: [])
    monkeypatch.setattr(dl, "verdict", lambda f: (True, {"critical": 0, "major": 0, "minor": 0}))
    assert rl.main(tmp_path) == 1
