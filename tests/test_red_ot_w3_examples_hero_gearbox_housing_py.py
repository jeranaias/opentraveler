"""Regression tests for examples/hero/gearbox_housing.py (OT-W3-EXAMPLES-HERO-GEARBOX-HOUSING-PY)."""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "examples" / "hero" / "gearbox_housing.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("hero_gearbox_housing", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hero_gearbox_housing"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_gearbox_housing_single_solid_through_bores_and_overlapping_boss():
    from build123d import Box, Pos

    gh = _load_mod()
    part = gh.build()
    assert part.is_valid
    assert len(part.solids()) == 1
    assert part.volume > 0

    # Cross-bore boss source must explicitly overlap the +X wall (X=120) rather than sitting flush
    src = MOD_PATH.read_text(encoding="utf-8")
    assert "Location((124, 0, CROSS_Z)" in src and "Cylinder(24, 16)" in src

    # Verify both bearing bores are completely open from Z=-8 through Z=H=72
    for bx, r in ((gh.IN_X, 20.0), (gh.OUT_X, 30.0)):
        probe = Box(r, r, gh.H + 2 * gh.FLANGE_T).moved(Pos(bx, 0, gh.H / 2))
        overlap = part.intersect(probe)
        assert overlap is None or overlap.volume < 1e-3, f"bearing bore at X={bx} is obstructed"


def test_rib_ends_logs_warning_when_edge_count_unexpected(caplog):
    from build123d import Box

    gh = _load_mod()
    dummy = Box(10.0, 10.0, 10.0)
    with caplog.at_level(logging.WARNING):
        out = gh._rib_ends(dummy)
    assert out is None
    assert "expected 4 vertical edges" in caplog.text
