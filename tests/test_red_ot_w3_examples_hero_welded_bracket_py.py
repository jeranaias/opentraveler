"""Regression tests for examples/hero/welded_bracket.py (OT-W3-EXAMPLES-HERO-WELDED-BRACKET-PY)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "examples" / "hero" / "welded_bracket.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("hero_welded_bracket", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hero_welded_bracket"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_import_without_hero_path_and_docstring_tolerance_invariants():
    hero_dir = str(MOD_PATH.parent)
    saved = list(sys.path)
    try:
        sys.path = [p for p in sys.path if p != hero_dir]
        wb = _load_mod()
    finally:
        sys.path = saved

    assert wb.SLOT_W == 11.0
    assert wb.SLOT_CC == 9.0
    assert wb.SLOT_LEN == 20.0
    assert wb.FIXING_HOLE_DIA == 11.0
    assert "11 x 20 slots" in (wb.__doc__ or "")
    assert "Ø11" in (wb.__doc__ or "")

    assert wb.PIN_DIA_NOM == 20.0
    assert wb.PIN_TOL_H8 == (0.0, 0.033)
    assert wb.METADATA["tolerances"]["pin_bore_dia_mm"]["fit"] == "H8"
    assert wb.METADATA["tolerances"]["pin_bore_dia_mm"]["range_mm"] == [20.0, 20.033]

    # Gusset-to-lug weld bead top stays strictly below gusset slant at bead toe
    assert wb.G_WELD_TOP < wb._gusset_slant_z(wb.W_GUS)

    part = wb.build()
    assert part.is_valid
    assert len(part.solids()) == 1
    assert part.volume > 250_000.0
