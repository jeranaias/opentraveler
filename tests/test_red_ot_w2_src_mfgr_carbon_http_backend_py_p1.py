"""Regression tests for src/mfgr/carbon/http_backend.py Part 1."""

from __future__ import annotations

import re
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import http_backend as hb  # noqa: E402
from mfgr.carbon.http_backend import CarbonConfigError, CarbonRetriesExhausted  # noqa: E402
from mfgr.carbon.mapping import CarbonMapping  # noqa: E402
from mfgr.model import SamplingRule  # noqa: E402


def _transport(fn):
    return httpx.MockTransport(fn)


def test_init_closes_primary_client_if_upload_client_creation_fails(monkeypatch):
    """REM-OT-0545: partial HttpBackend.__init__ failure closes primary _http client."""
    created: list[object] = []
    closed: list[object] = []
    orig_client = hb.httpx.Client

    def fake_client(*args, **kwargs):
        if len(created) == 0:
            c = orig_client(*args, **kwargs)
            orig_close = c.close
            c.close = lambda: (closed.append(c), orig_close())[-1]  # type: ignore[method-assign]
            created.append(c)
            return c
        raise RuntimeError("upload client failed")

    monkeypatch.setattr(hb.httpx, "Client", fake_client)
    with pytest.raises(RuntimeError, match="upload client failed"):
        hb.HttpBackend("https://carbon.example.test", api_key="k", mapping=CarbonMapping())
    assert len(closed) == 1


def test_feature_client_id_stays_within_pattern_and_get_tool_operation_model():
    """REM-OT-0541 & REM-OT-0540: feature_client_id respects 8..64 bounds and items/getTool uses ItemIdArgs."""
    cid = hb.HttpBackend.feature_client_id("plan_" + ("x" * 100), "char_" + ("y" * 100))
    assert re.match(hb.CLIENT_ID_PATTERN, cid)
    assert hb.OPERATIONS["items/getTool"] == (hb.ItemIdArgs, "read")


def test_token_bucket_and_call_honor_max_wait_deadline():
    """REM-OT-0542: bucket wait respects call_deadline_s instead of sleeping unboundedly."""
    now = [100.0]

    def clock():
        return now[0]

    bucket = hb.TokenBucket(rate=1, per=100.0, capacity=1, clock=clock, sleep=lambda s: now.__setitem__(0, now[0] + s))
    assert bucket.acquire(max_wait_s=1.0) == 0.0
    bucket.pause(20.0)
    with pytest.raises(TimeoutError):
        bucket.acquire(max_wait_s=1.0)

    be = hb.HttpBackend(
        "https://carbon.example.test",
        api_key="k",
        mapping=CarbonMapping(),
        bucket=bucket,
        call_deadline_s=0.5,
        transport=_transport(lambda r: httpx.Response(200, json={})),
    )
    try:
        with pytest.raises(CarbonRetriesExhausted, match="deadline"):
            be.call("items/getParts", hb.GetPartsArgs(search="X", limit=1, offset=0))
    finally:
        be.close()


def test_to_minutes_and_sampling_reject_invalid_inputs():
    """REM-OT-0537 & REM-OT-0538: invalid rates/missing units and non-positive sampling params fail fast."""
    with pytest.raises(CarbonConfigError, match="rate unit"):
        hb.to_minutes(0, "Pieces/Hour", "Minutes/Piece")
    with pytest.raises(CarbonConfigError, match="invalid Carbon time value"):
        hb.to_minutes(-5, "Pieces/Minute", "Minutes/Piece")
    with pytest.raises(CarbonConfigError, match="missing"):
        hb.to_minutes(5.0, None, None)
    assert hb.to_minutes(30, "Pieces/Hour", "Minutes/Piece") == pytest.approx(2.0)

    with pytest.raises(CarbonConfigError):
        hb.sampling_to_carbon(SamplingRule.model_construct(kind="first_last", n=0))
    with pytest.raises(CarbonConfigError):
        hb.sampling_to_carbon(SamplingRule.model_construct(kind="every_n", n=0))
    assert hb.sampling_to_carbon(SamplingRule(kind="first_last", n=4))["samplingSampleSize"] == 4
    assert hb.sampling_to_carbon(SamplingRule(kind="every_n", n=8))["samplingPercentage"] == pytest.approx(12.5)


def test_item_tracking_type_and_thread_local_release_context():
    """REM-OT-0536 & REM-OT-0539: item_tracking_type validated at init; release context isolated per thread."""
    with pytest.raises(CarbonConfigError, match="invalid item_tracking_type"):
        hb.HttpBackend("https://carbon.example.test", api_key="k", mapping=CarbonMapping(), item_tracking_type="Bogus")  # type: ignore[arg-type]

    be = hb.HttpBackend(
        "https://carbon.example.test",
        api_key="k",
        mapping=CarbonMapping(),
        transport=_transport(lambda r: httpx.Response(200, json={})),
    )
    try:
        seen: dict[str, tuple[str | None, str | None]] = {}
        barrier = threading.Barrier(2)

        def worker(name: str, draft_id: str, ip_id: str):
            with be.release_context(draft_id=draft_id, inspection_plan_id=ip_id):
                barrier.wait(timeout=2.0)
                time.sleep(0.01)
                seen[name] = (be._draft_id, be._inspection_plan_id)

        t1 = threading.Thread(target=worker, args=("t1", "d_1", "ip_1"))
        t2 = threading.Thread(target=worker, args=("t2", "d_2", "ip_2"))
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        assert seen == {"t1": ("d_1", "ip_1"), "t2": ("d_2", "ip_2")}
        assert be._draft_id is None
    finally:
        be.close()
