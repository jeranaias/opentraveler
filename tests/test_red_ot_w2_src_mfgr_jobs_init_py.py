"""Regression tests for OpenTraveler W2 findings in mfgr.jobs.__init__."""

from __future__ import annotations

import sys
import pytest

import mfgr.jobs as jobs_pkg


def test_jobs_init_exposes_all_and_documents_auth_seam():
    """REM-OT-1405 & REM-OT-1407: __all__, lazy exports, and authenticated submission docstring contract."""
    assert hasattr(jobs_pkg, "__all__")
    expected = {"PoolConfig", "PoolStats", "Task", "TaskFailed", "WorkQueue", "WorkerPool", "job_timeout", "precheck"}
    assert expected <= set(jobs_pkg.__all__)
    assert "mfgr.api.runner" in (jobs_pkg.__doc__ or "")
    assert "precheck" in (jobs_pkg.__doc__ or "")

    assert jobs_pkg.PoolConfig is not None
    assert jobs_pkg.precheck is not None
    assert jobs_pkg.WorkQueue is not None

    with pytest.raises(AttributeError, match="no attribute"):
        _ = jobs_pkg.nonexistent_export_xyz

    assert "mfgr.jobs.pool" in sys.modules
