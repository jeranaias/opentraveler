"""Regression tests for testbench/report/__main__.py (REM-OT-2521..2524)."""

from __future__ import annotations

import builtins
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.report import __main__ as report_cli  # noqa: E402


def test_cli_validates_paths_and_workers(tmp_path):
    """REM-OT-2524 & 2521: missing --parts and invalid --workers rejected at parse time."""
    with pytest.raises(SystemExit):
        report_cli.main(["--parts", str(tmp_path / "nonexistent")])
    parts = tmp_path / "parts"
    parts.mkdir()
    with pytest.raises(SystemExit):
        report_cli.main(["--parts", str(parts), "--workers", "0"])
    with pytest.raises(SystemExit):
        report_cli.main(["--parts", str(parts), "--run", str(tmp_path / "missing_run")])


def test_cli_handles_missing_optional_deps_and_build_failures(tmp_path, monkeypatch, capsys):
    """REM-OT-2523 & 2522: ImportError / build RuntimeError emit stderr & non-zero exit code 2."""
    parts = tmp_path / "parts"
    parts.mkdir()

    orig_import = builtins.__import__

    def fake_import(name, *a, **kw):
        if name == "testbench.report.build":
            raise ImportError("No module named 'numpy'")
        return orig_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    rc = report_cli.main(["--parts", str(parts)])
    assert rc == 2 and "numpy" in capsys.readouterr().err
    monkeypatch.setattr(builtins, "__import__", orig_import)

    monkeypatch.setattr("testbench.report.build.build", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("render boom")))
    rc2 = report_cli.main(["--parts", str(parts)])
    assert rc2 == 2 and "render boom" in capsys.readouterr().err
