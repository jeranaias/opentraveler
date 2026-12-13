"""Regression tests for testbench/carbon_mock/server.py (REM-OT-1599..1606)."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.carbon_mock import server as srv_mod  # noqa: E402
from testbench.carbon_mock.app import CarbonMock  # noqa: E402


def test_per_run_key_masked_and_only_ops_empty_distinguished(capsys):
    """REM-OT-1605 & 1606: key is random & masked; only_ops=[] is distinct from None."""
    srv1 = srv_mod.MockServer(CarbonMock(), 0)
    srv2 = srv_mod.MockServer(CarbonMock(), 0)
    try:
        assert srv1.key != srv2.key and srv1.key.startswith("crbn_mock_")
        assert srv_mod._mask_key("crbn_mock_abcdef123456") == "crbn...3456"
        srv1.faults(rates={"500_before": 1.0}, only_ops=[])
        assert srv1.mock.faults.only_ops == set()
        assert srv1.mock.faults.pick("items/getParts") is None
        srv1.faults(rates={"500_before": 1.0}, only_ops=None)
        assert srv1.mock.faults.only_ops is None
    finally:
        srv1.stop()
        srv2.stop()


def test_stop_idempotent_before_start_and_serve_cleans_up_on_start_failure(monkeypatch):
    """REM-OT-1599, 1600, 1601, 1602: idempotent stop, bound socket, chained start error, serve cleanup."""
    srv = srv_mod.MockServer(CarbonMock(), 0)
    assert srv.port > 0
    srv.stop()  # must not raise on unstarted server

    stopped = []

    def boom_start(self):
        raise RuntimeError("boom") from OSError("address in use")

    monkeypatch.setattr(srv_mod.MockServer, "start", boom_start)
    monkeypatch.setattr(srv_mod.MockServer, "stop", lambda self: stopped.append(True))
    with pytest.raises(RuntimeError, match="boom"):
        with srv_mod.serve():
            pass
    assert stopped == [True]


def test_main_rejects_bad_config_and_wait_ready_rejects_503(monkeypatch):
    """REM-OT-1603 & 1604: wait_ready fails on 503; main rejects invalid --config before starting."""
    with pytest.raises(SystemExit):
        srv_mod.main(["--config", "{not json"])

    class _Resp:
        status_code = 503

        def raise_for_status(self):
            raise httpx.HTTPStatusError("unavailable", request=None, response=self)

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def get(self, *_a, **_kw):
            return _Resp()

    monkeypatch.setattr(httpx, "Client", _Client)
    with pytest.raises(httpx.HTTPStatusError):
        srv_mod.wait_ready("http://127.0.0.1:1", timeout_s=0.05)
