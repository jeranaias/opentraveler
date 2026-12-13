"""Regression tests for testbench/synth/cli.py (REM-OT-2560, 2562, 2563, 2564)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.synth import cli  # noqa: E402


def test_cli_validates_bounds_and_writes_provenance_summary(tmp_path, capsys):
    """REM-OT-2564, 2562, 2563, 2560: rejects bad --n/--workers, prints config, atomic provenance summary."""
    with pytest.raises(SystemExit):
        cli.main(["--n", "0", "--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        cli.main(["--n", "100001", "--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        cli.main(["--workers", "0", "--out", str(tmp_path)])

    out = tmp_path / "synth"
    rc = cli.main(["--n", "2", "--start", "3", "--seed", "7", "--workers", "1", "--validate", "--out", str(out)])
    stdout = capsys.readouterr().out
    assert rc == 0
    assert "synth config: n=2 start=3 seed=7 workers=1" in stdout
    summary = json.loads((out / "synth_summary.json").read_text(encoding="utf-8"))
    assert summary["n"] == 2 and summary["n_requested"] == 2 and summary["start"] == 3
    assert summary["completed"] is True and summary["generated_at"] and summary["tool_revision"]
    assert all(p.get("step_file", "").endswith(".step") for p in summary["parts"])
    assert not list(out.glob("*.tmp*"))
