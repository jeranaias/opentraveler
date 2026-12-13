"""Regression tests for OT-W1-DRAWING-FMT-PY (REM-OT-0766)."""

from __future__ import annotations

import builtins
import importlib
import logging
import sys
import types

import pytest

import mfgr.drawing.fmt as fmt_mod


def test_fmt_falls_back_with_warning_when_tolerances_missing(monkeypatch, caplog):
    real_import = builtins.__import__

    def _fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "mfgr.inspection" and "tolerances" in (fromlist or ()):
            exc = ModuleNotFoundError("No module named 'mfgr.inspection.tolerances'")
            exc.name = "mfgr.inspection.tolerances"
            raise exc
        return real_import(name, globals, locals, fromlist, level)

    with caplog.at_level(logging.WARNING):
        monkeypatch.setattr(builtins, "__import__", _fake_import)
        try:
            reloaded = importlib.reload(fmt_mod)
            assert reloaded.BEND_DEG == 1.0
            assert len(reloaded.LINEAR_STEPS) == 7
        finally:
            monkeypatch.undo()
            importlib.reload(fmt_mod)
    assert any("ISO 2768-m defaults" in rec.message for rec in caplog.records)


def test_fmt_propagates_transitive_import_error_and_invalid_constants(monkeypatch, caplog):
    real_import = builtins.__import__

    def _transitive_missing(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "mfgr.inspection" and "tolerances" in (fromlist or ()):
            exc = ModuleNotFoundError("No module named 'some_other_dep'")
            exc.name = "some_other_dep"
            raise exc
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _transitive_missing)
    try:
        with pytest.raises(ModuleNotFoundError, match="some_other_dep"):
            importlib.reload(fmt_mod)
    finally:
        monkeypatch.undo()
        importlib.reload(fmt_mod)

    bad_mod = types.ModuleType("mfgr.inspection.tolerances")
    bad_mod.LINEAR_STEPS = ((6.0, 0.1),)
    bad_mod.EDGE_STEPS = ((3.0, 0.2),)
    bad_mod.SHEET_BEND_DEG = -1.0  # invalid non-positive constant
    bad_mod.ANGLE_STEPS = ((10.0, 1.0),)

    monkeypatch.setitem(sys.modules, "mfgr.inspection.tolerances", bad_mod)
    monkeypatch.setattr(importlib.import_module("mfgr.inspection"), "tolerances", bad_mod, raising=False)
    try:
        with caplog.at_level(logging.WARNING):
            with pytest.raises(ValueError, match="SHEET_BEND_DEG"):
                importlib.reload(fmt_mod)
    finally:
        monkeypatch.undo()
        importlib.reload(fmt_mod)
