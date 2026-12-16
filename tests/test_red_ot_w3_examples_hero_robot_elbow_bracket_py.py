"""Regression tests for examples/hero/robot_elbow_bracket.py (OT-W3-EXAMPLES-HERO-ROBOT-ELBOW-BRACKET-PY)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "examples" / "hero" / "robot_elbow_bracket.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("hero_robot_elbow_bracket", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hero_robot_elbow_bracket"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_import_without_hero_path_and_docstring_constants_aligned():
    hero_dir = str(MOD_PATH.parent)
    saved = list(sys.path)
    try:
        sys.path = [p for p in sys.path if p != hero_dir]
        reb = _load_mod()
    finally:
        sys.path = saved

    assert reb.POCKET_R == 3.0
    doc_norm = " ".join((reb.__doc__ or "").split())
    assert "R3 corners" in doc_norm
    assert "R6" not in doc_norm
    assert reb.SEAT_DIA == 47.0
    assert reb.SHOULDER_DIA == 38.0
    assert reb.M4_TAP_DRILL_DIA == 3.3
    assert reb.M5_CLEAR_DIA == 5.5
    assert reb.M5_CBORE_DIA == 9.5
    assert reb.M5_CBORE_DEPTH == 5.5


def test_build_and_pocket_floor_edge_filter():
    from build123d import Box, Pos

    reb = _load_mod()
    part = reb.build()
    assert part.is_valid
    assert len(part.solids()) == 1
    assert part.volume > 150_000.0

    # A free-standing block whose bottom sits at floor_z has no vertical pocket wall -> 0 selected edges
    unrelated = Box(10.0, 10.0, 4.0).moved(Pos(0.0, 0.0, (reb.WEB_T - reb.POCKET_D) + 2.0))
    assert reb._pocket_floor_edges(unrelated) == []
