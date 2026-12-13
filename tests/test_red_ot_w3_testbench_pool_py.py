"""Regression tests for testbench/pool.py (REM-OT-2515..2519)."""

from __future__ import annotations

import os
import sys
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench import pool  # noqa: E402


def _ok(x):
    return x


def _crash(x):
    os._exit(11)


def test_deadline_from_env_rejects_invalid(monkeypatch):
    """REM-OT-2518: non-numeric/non-positive/NaN MFGR_TB_DEADLINE_S raises ValueError."""
    for bad in ("abc", "0", "-5", "nan", "inf"):
        monkeypatch.setenv("MFGR_TB_DEADLINE_S", bad)
        with pytest.raises(ValueError, match="MFGR_TB_DEADLINE_S"):
            pool.deadline_from_env()
    monkeypatch.setenv("MFGR_TB_DEADLINE_S", "42.5")
    assert pool.deadline_from_env() == 42.5


def test_default_deadline_worker_crash_context_and_early_close():
    """REM-OT-2515, 2516, 2517, 2519: default deadline present, WorkerCrashError context, clean close."""
    assert pool.DEFAULT_DEADLINE_S == 3600.0
    with pytest.raises(ValueError, match="deadline_s"):
        list(pool.run_all(_ok, [(1,)], workers=1, deadline_s=0))

    with pytest.raises(pool.WorkerCrashError) as ei:
        list(pool.run_all(_crash, [({"part_id": "TB-CRASH-1"},)], workers=2, deadline_s=15))
    assert isinstance(ei.value, BrokenProcessPool)
    assert ei.value.job_index == 0 and ei.value.part_id == "TB-CRASH-1"

    gen = pool.run_all(_ok, [(i,) for i in range(10)], workers=2, deadline_s=15)
    first = next(gen)
    assert isinstance(first, int)
    gen.close()  # exercises deterministic shutdown/kill on abandonment
