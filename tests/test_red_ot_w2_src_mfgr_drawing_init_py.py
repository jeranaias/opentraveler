"""Regression tests for OT-W2-DRAWING-INIT-PY.

Covers:
  - REM-OT-0598: Lazy PEP 562 imports (zero heavy OCCT/numpy/submodule loads on import mfgr.drawing)
  - REM-OT-0602: Uniform str | Path | shape loader via load_shape_input / analyze_* wrappers
  - REM-OT-0601: ShellCutout mm-explicit helpers and aliases (cutout_length_mm, cutout_chord_width_mm)
  - REM-OT-0604: Unified DEFAULT_PNG_DPI = 200 across cylindrical raster export wrappers
  - REM-OT-0600: sanitize_drawing_title & sanitize_output_name guard traversal and control bytes
  - REM-OT-0599: Lint-gated recommend_sheet_and_scale and hard_failures exported in __all__
  - REM-OT-0603: Sibling native drawing generators (harness, GA, assembly/installation, tooling, weld) exported
"""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import mfgr.drawing as drawing_pkg


def test_lazy_import_does_not_load_heavy_submodules():
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(Path("src").resolve()), env.get("PYTHONPATH", "")])
    code = (
        "import json, sys, mfgr.drawing as d; "
        "heavy = ['OCP', 'mfgr.drawing.composite_shell', 'mfgr.drawing.cylindrical', "
        "'mfgr.drawing.cylindrical_hatch', 'mfgr.drawing.draft', 'mfgr.drawing.special', "
        "'mfgr.drawing.kit', 'mfgr.drawing.nest', 'mfgr.drawing.scale']; "
        "loaded = [m for m in heavy if m in sys.modules]; "
        "print(json.dumps({'loaded': loaded, 'has_dir': 'recommend_sheet_and_scale' in dir(d)}))"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True)
    data = json.loads(res.stdout)
    assert data["loaded"] == []
    assert data["has_dir"] is True


def test_scale_selection_and_sibling_generators_exported():
    expected = (
        "DEFAULT_PNG_DPI",
        "recommend_sheet_and_scale",
        "hard_failures",
        "harness_sheets",
        "write_harness_drawings",
        "general_arrangement_sheet",
        "write_general_arrangement",
        "assembly_sheet",
        "assembly_sheets",
        "write_installation_drawings",
        "load_tooling_step_solids",
        "audit_fixture_holds",
        "weld_symbols",
        "sanitize_drawing_title",
        "sanitize_output_name",
    )
    for sym in expected:
        assert sym in drawing_pkg.__all__
        assert hasattr(drawing_pkg, sym)


def test_png_dpi_defaults_aligned():
    assert drawing_pkg.DEFAULT_PNG_DPI == 200
    sig_shell = inspect.signature(drawing_pkg.write_cylindrical_shell_drawing)
    sig_hatch = inspect.signature(drawing_pkg.write_cylindrical_hatch_drawing)
    assert sig_shell.parameters["png_dpi"].default == 200
    assert sig_hatch.parameters["png_dpi"].default == 200


def test_cutout_mm_accessors_and_aliases():
    c = drawing_pkg.ShellCutout(kind="top", x0=10.0, x1=45.0, y0=-8.0, y1=8.0, z0=0.0, z1=10.0)
    assert drawing_pkg.cutout_length_mm(c) == pytest.approx(35.0)
    assert drawing_pkg.cutout_chord_width_mm(c) == pytest.approx(16.0)
    assert c.length_mm == pytest.approx(35.0)
    assert c.chord_width_mm == pytest.approx(16.0)


def test_load_shape_input_and_output_sanitizers(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="empty"):
        drawing_pkg.load_shape_input("   ")
    with pytest.raises(TypeError, match="expected STEP path"):
        drawing_pkg.load_shape_input(42)

    sentinel_shape = object()
    assert drawing_pkg.load_shape_input(sentinel_shape) is sentinel_shape

    loaded = []
    step_mod = __import__("mfgr.geometry._step", fromlist=["load_shape"])
    monkeypatch.setattr(step_mod, "load_shape", lambda p: loaded.append(p) or sentinel_shape)
    assert drawing_pkg.load_shape_input(Path("demo.step")) is sentinel_shape
    assert loaded == ["demo.step"]

    for bad in ("../escape", "sub/file", "sub\\file", "bad\x00name"):
        with pytest.raises(ValueError):
            drawing_pkg.sanitize_output_name(bad)

    bad_part = SimpleNamespace(part_number="../PWN")
    with pytest.raises(ValueError, match="unsafe path"):
        drawing_pkg.draft_drawing(bad_part, "a.step", None, None, str(tmp_path))
