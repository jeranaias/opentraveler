"""Regression tests for examples/hero/pump_hub.py (OT-W3-EXAMPLES-HERO-PUMP-HUB-PY)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "examples" / "hero" / "pump_hub.py"


def _load_pump_hub():
    spec = importlib.util.spec_from_file_location("hero_pump_hub", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hero_pump_hub"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_import_without_hero_on_sys_path_and_solid_valid():
    hero_dir = str(MOD_PATH.parent)
    saved = list(sys.path)
    try:
        sys.path = [p for p in sys.path if p != hero_dir]
        ph = _load_pump_hub()
    finally:
        sys.path = saved

    part = ph.build()
    assert part.is_valid
    assert len(part.solids()) == 1
    assert part.volume > 200_000.0

    # Set-screw breakthrough invariant
    assert ph.SET_SCREW_DEPTH > ph.HUB_OUTER_R - ph.BORE_R
    assert ph.METADATA["material"] == "316 stainless steel"
    assert ph.METADATA["tolerances"]["bore_dia_mm"]["fit"] == "H7"
    assert ph.METADATA["tolerances"]["spigot_dia_mm"]["fit"] == "h7"
    assert ph.METADATA["tolerances"]["keyway_width_mm"]["fit"] == "JS9"


def test_cli_confines_output_dir_and_emits_meta(tmp_path):
    ph = _load_pump_hub()
    with pytest.raises(SystemExit):
        ph._resolve_out_dir("../../etc/evil")
    with pytest.raises(SystemExit):
        ph._resolve_out_dir(str(tmp_path / "abs_out"))

    proc = subprocess.run(
        [sys.executable, str(MOD_PATH), "out_sub"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "pump_hub.step" in proc.stdout
    assert (tmp_path / "out_sub" / "pump_hub.step").is_file()
    meta_out = tmp_path / "out_sub" / "pump_hub.meta.json"
    assert meta_out.is_file()
    meta = json.loads(meta_out.read_text(encoding="utf-8"))
    assert meta["units"] == "mm"
    assert meta["tolerances"]["bore_dia_mm"]["fit"] == "H7"
