"""Regression tests for OT-W2-HARNESS-INIT-PY.

Covers:
  - REM-OT-1293: Individual HAR conformance check functions reachable from mfgr.harness
  - REM-OT-1292: Extended-check flag default aligned between harness.harness_sheets and check_harness
  - REM-OT-1296: Consistent mass unit helpers (estimate_mass_g and estimate_mass_kg) exported
  - REM-OT-1294: Path traversal validation (resolve_harness_path) exported at package surface
  - REM-OT-1295: Atomic persistence (save_harness) published in __all__
  - REM-OT-1298: Lazy PEP 562 loading of drawing/multisheet/example helpers
"""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import mfgr.harness as harness_pkg


def test_harness_lazy_import_and_dir_surface():
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(Path("src").resolve()), env.get("PYTHONPATH", "")])
    code = (
        "import json, sys, mfgr.harness as h; "
        "lazy = ['mfgr.harness.drawing', 'mfgr.harness.multisheet', 'mfgr.harness.example', 'mfgr.harness.checks']; "
        "print(json.dumps({'loaded': [m for m in lazy if m in sys.modules], 'has_ex': 'example_harness' in dir(h)}))"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True)
    data = json.loads(res.stdout)
    assert data["loaded"] == []
    assert data["has_ex"] is True


def test_package_exports_checks_mass_units_path_and_atomic_save():
    for sym in (
        "check_harness",
        "check_connector_pin_capacity",
        "check_bulkhead_feedthroughs",
        "check_formboard_bom_balloons",
        "estimate_mass_g",
        "estimate_mass_kg",
        "resolve_harness_path",
        "harness_sha256",
        "save_harness",
        "load_harness",
        "example_harness",
        "measure_wrapped_row",
        "harness_sheets",
    ):
        assert sym in harness_pkg.__all__
        assert hasattr(harness_pkg, sym)

    sig = inspect.signature(harness_pkg.harness_sheets)
    assert sig.parameters["include_all_checks"].default is True

    spec = harness_pkg.example_harness()
    assert harness_pkg.estimate_mass_g(spec) == pytest.approx(1000.0 * harness_pkg.estimate_mass_kg(spec), abs=0.2)
    with pytest.raises(ValueError, match="traversal"):
        harness_pkg.resolve_harness_path("../escape.json", must_exist=False)
