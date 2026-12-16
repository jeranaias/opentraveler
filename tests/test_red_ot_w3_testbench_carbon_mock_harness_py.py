"""Regression tests for testbench/carbon_mock/harness.py (REM-OT-2462..2467)."""

from __future__ import annotations

import gc
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon.http_backend import CarbonConfigError  # noqa: E402
from testbench.carbon_mock.app import MockConfig  # noqa: E402
from testbench.carbon_mock.harness import default_rate, fast_backend, http_count  # noqa: E402
from testbench.carbon_mock.server import serve  # noqa: E402


def test_fast_backend_guards_reserved_kwargs_and_auth_and_deadline():
    """REM-OT-2462, 2463, 2464, 2465, 2466, 2467."""
    cfg = MockConfig(window_s=0.5, key_limit=15)
    assert default_rate(cfg) < cfg.key_limit
    with serve(cfg, seed_shop=False) as srv:
        for bad_kw in ("bucket", "rng", "api_key", "base_url"):
            with pytest.raises(ValueError, match=bad_kw):
                fast_backend(srv, **{bad_kw: object()})
        with pytest.raises(CarbonConfigError):
            fast_backend(srv, key="")
        with pytest.raises(CarbonConfigError):
            fast_backend(srv, key=None)
        with pytest.raises(CarbonConfigError):
            fast_backend(srv, auth=False)

        be = fast_backend(srv)
        assert be.call_deadline_s <= 60.0
        assert http_count(srv) == srv.mock.requests_snapshot()
        # Finalizer closes cleanly even if caller skips `with`
        http_client = be._http
        del be
        gc.collect()
        assert http_client.is_closed
