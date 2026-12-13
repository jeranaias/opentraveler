"""Regression tests for testbench/review.py (REM-OT-2539..2542, 2544, 2545)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench import review  # noqa: E402
from testbench.carbon_mock.fixtures import draft as make_draft  # noqa: E402


def test_approve_requires_explicit_testbench_context_and_is_deterministic(monkeypatch):
    """REM-OT-2539, 2540, 2541, 2545: context-gated, deterministic timestamp, single-step hash."""
    d = make_draft(approved=False)
    monkeypatch.delenv("MFGR_TESTBENCH_CONTEXT", raising=False)
    with pytest.raises(PermissionError, match="explicit testbench harness context"):
        review.approve(d)

    with pytest.raises(ValueError, match="invalid testbench reviewer"):
        review.approve(d, testbench_context=True, reviewer="agent:auto")

    s1 = review.approve(d, testbench_context=True)
    s2 = review.approve(d, testbench_context=True)
    assert s1.approved_at == review.TESTBENCH_APPROVED_AT
    assert s1.approval_sha256 == s2.approval_sha256


def test_flags_and_line_count_handle_missing_sections_and_questions():
    """REM-OT-2542 & 2544: handles None drawing/routing and counts questions without blind +1."""
    partial = SimpleNamespace(
        routing=SimpleNamespace(operations=[], questions=["Choose finish"]),
        inspection=SimpleNamespace(characteristics=[SimpleNamespace(id="C1", confidence=SimpleNamespace(ready=True, reasons=[]))]),
        drawing=None,
    )
    fl = review.flags(partial)
    assert any(f["where"] == "drawing" and "missing drawing" in f["reasons"][0] for f in fl)
    assert any(f["where"] == "question" for f in fl)
    # 0 ops + 1 char + 0 drawing + 1 question = 2
    assert review.line_count(partial) == 2
