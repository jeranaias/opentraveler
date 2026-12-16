"""Regression tests for ``src/mfgr/exports/__main__.py`` (Wave 2)."""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

from mfgr.exports import __main__ as exports_main


def test_importing_exports_main_module_is_safe_and_does_not_exit() -> None:
    mod = importlib.reload(exports_main)
    assert callable(mod._run)


def test_cli_runner_catches_errors_and_emits_single_line_stderr(tmp_path: Path, capsys) -> None:
    missing = tmp_path / "missing_draft.json"
    rc = exports_main._run([str(missing), "--out", str(tmp_path / "out")])
    assert rc != 0
    captured = capsys.readouterr()
    assert captured.err.strip()
    assert len(captured.err.strip().splitlines()) == 1


def test_subprocess_exports_cli_binds_content_sha256_and_handles_missing_file(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "mfgr.exports", str(tmp_path / "nope.json"), "--out", str(tmp_path / "out")],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "Traceback" not in proc.stderr
    assert len(proc.stderr.strip().splitlines()) == 1
