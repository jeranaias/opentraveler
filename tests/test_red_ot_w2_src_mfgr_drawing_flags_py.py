"""Regression tests for OT-W2-DRAWING-FLAGS-PY.

Covers:
  - REM-OT-0762: Single shared SHEET_DEFAULT_ON / KNOWN_FLAGS registry synchronized with choose.py
  - REM-OT-0763: Strict precedence (-name > name / all > v1 > default) + unknown-token diagnostics
"""

from __future__ import annotations

import logging

import pytest

import mfgr.drawing.choose as choose
import mfgr.drawing.flags as flags


def test_flags_and_choose_share_default_and_parser():
    assert flags.SHEET_DEFAULT_ON == choose.DEFAULT_V2
    assert flags.DEFAULT_ON <= flags.KNOWN_FLAGS
    assert flags.SHEET_DEFAULT_ON <= flags.KNOWN_FLAGS
    assert "viewscale" in flags.KNOWN_FLAGS


def test_strict_precedence_all_negation_and_v1(monkeypatch):
    monkeypatch.setenv("MFGR_DRAWING_V2", "all,-bind,-ordtext")
    assert choose.v2("choose") is True
    assert choose.v2("bind") is False
    assert flags.v2("weldsec") is True
    assert flags.v2("ordtext") is False

    monkeypatch.setenv("MFGR_DRAWING_V2", "-ordtext,all")
    assert flags.v2("ordtext") is False

    monkeypatch.setenv("MFGR_DRAWING_V2", "v1,bind")
    assert choose.v2("bind") is True
    assert choose.v2("choose") is False
    assert flags.v2("ordtext") is False


def test_unknown_tokens_warn_and_strict_mode_raises(monkeypatch, caplog):
    monkeypatch.setenv("MFGR_DRAWING_V2", "ordtext,bogus_flag")
    with caplog.at_level(logging.WARNING):
        assert flags.parse_v2_flag("ordtext", defaults=flags.DEFAULT_ON) is True
    assert any("bogus_flag" in rec.message for rec in caplog.records)

    with pytest.raises(ValueError, match="bogus_flag"):
        flags.parse_v2_flag("ordtext", defaults=flags.DEFAULT_ON, strict=True)
