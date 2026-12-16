"""Regression tests for examples/hero/make_all.py (OT-W3-EXAMPLES-HERO-MAKE-ALL-PY)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "examples" / "hero" / "make_all.py"


def _load_make_all():
    spec = importlib.util.spec_from_file_location("hero_make_all", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hero_make_all"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_sys_path_not_prepended_and_only_validation():
    before = list(sys.path)
    ma = _load_make_all()
    hero_dir = str(MOD_PATH.parent)
    if hero_dir not in before:
        assert sys.path[0] != hero_dir

    # Unknown or empty --only fails loudly with exit code 2
    assert ma.main(["--only", "not_a_real_part"]) == 2
    assert ma.main(["--only", " , "]) == 2


def test_render_rotate_validation():
    from build123d import Axis

    ma = _load_make_all()
    assert ma._validate_rotations([(Axis.X, 180), (Axis.Z, 90.0)]) == [(Axis.X, 180.0), (Axis.Z, 90.0)]
    for bad in (
        [(Axis.X, float("nan"))],
        [(Axis.X, True)],
        [(Axis.X,)],
        "invalid",
    ):
        with pytest.raises(ValueError):
            ma._validate_rotations(bad)


def test_make_all_builds_verifies_prunes_stale_and_writes_provenance(tmp_path):
    ma = _load_make_all()
    stale = tmp_path / "obsolete_part.step"
    stale.write_text("stale", encoding="utf-8")

    rc = ma.main(["--only", " pump_hub ", "--out", str(tmp_path)])
    assert rc == 0
    assert not stale.exists()

    step = tmp_path / "pump_hub.step"
    assert step.is_file() and step.stat().st_size > 0
    expected_sha = hashlib.sha256(step.read_bytes()).hexdigest()

    summary_file = tmp_path / "summary.json"
    assert summary_file.is_file()
    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    assert summary["units"] == "mm"
    assert summary["failed"] == []
    assert "generated_at_utc" in summary
    info = summary["parts"]["pump_hub"]
    assert info["sha256"] == expected_sha
    assert info["units"] == "mm"
    assert info["volume_mm3"] > 0
    assert info["solids"] >= 1
    assert all(d > 0 for d in info["bbox_mm"])
    assert info["seconds"] >= 0.0
