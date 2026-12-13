"""Regression tests for testbench/stages.py (REM-OT-2546..2549)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench import stages  # noqa: E402


def test_stages_contract_resolves_all_registered_targets():
    """REM-OT-2548: every (module, attr) pair in STAGES resolves in the real tree."""
    stages.clear_probe_cache()
    assert stages.verify_stages_contract() == []


def test_probe_unknown_stage_runtime_import_error_and_caching(monkeypatch):
    """REM-OT-2546, 2547, 2549: safe on unknown name & RuntimeError at import; caches repeated lookups."""
    stages.clear_probe_cache()
    fn, why = stages.probe("does_not_exist")
    assert fn is None and why == "unknown stage: does_not_exist"

    calls = [0]

    def boom_import(name):
        calls[0] += 1
        raise RuntimeError("shared library missing")

    monkeypatch.setattr(importlib, "import_module", boom_import)
    fn1, why1 = stages.probe("geometry")
    fn2, why2 = stages.probe("geometry")
    assert fn1 is None and "RuntimeError: shared library missing" in why1
    assert (fn1, why1) == (fn2, why2)
    assert calls[0] == 1  # cached on second call
    stages.clear_probe_cache()
