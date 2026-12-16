"""Regression tests for examples/hero/spindle_shaft.py (OT-W3-EXAMPLES-HERO-SPINDLE-SHAFT-PY)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "examples" / "hero" / "spindle_shaft.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("hero_spindle_shaft", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hero_spindle_shaft"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_spindle_shaft_build_metadata_and_render_rotation_keyway_up():
    ss = _load_mod()
    part = ss.build()
    assert part.is_valid
    assert len(part.solids()) == 1
    assert part.volume > 250_000.0
    assert ss.FLAT_AF == 36.0
    assert ss.METADATA["units"] == "mm"
    assert ss.METADATA["dims"]["flat_af_mm"] == 36.0

    # Apply sequential RENDER_ROTATE in degrees and verify keyway floor faces +Z
    rotated = part
    for axis, deg in ss.RENDER_ROTATE:
        rotated = rotated.rotate(axis, deg)
    # After Z+180 then Y+90, drive end (z=264.5..312) lies along +X (x=264.5..312)
    bb = rotated.bounding_box()
    assert bb.min.X >= -0.1 and bb.max.X > 300.0
    # Keyway floor at original X=8.5 maps to Z=+8.5 with +Z upward normal
    kw_faces = [
        f for f in rotated.faces()
        if f.center().X > 270.0 and abs(f.center().Z - (ss.DRIVE_END_R - ss.KEYWAY_DEPTH)) < 0.05
        and f.normal_at().Z > 0.99
    ]
    assert len(kw_faces) >= 1


def test_spindle_shaft_cli_emits_unit_metadata(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(MOD_PATH), "out_ss"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "spindle_shaft.step" in proc.stdout
    meta = json.loads((tmp_path / "out_ss" / "spindle_shaft.meta.json").read_text(encoding="utf-8"))
    assert meta["units"] == "mm"
    assert meta["dims"]["flat_af_mm"] == 36.0
