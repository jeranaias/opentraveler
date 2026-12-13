"""Regression tests for src/mfgr/carbon/http_backend.py Part 3."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import http_backend as hb  # noqa: E402
from mfgr.carbon.http_backend import CarbonRetriesExhausted  # noqa: E402
from mfgr.carbon.mapping import CarbonMapping  # noqa: E402


def test_upload_acquires_bucket_and_honors_429_retry_after():
    """REM-OT-0551: storage PUTs acquire from token bucket and honor HTTP 429 Retry-After without burning transport retries."""
    acquire_calls: list[float | None] = []
    pauses: list[float] = []
    attempts = [0]

    class SpyBucket(hb.TokenBucket):
        def acquire(self, max_wait_s: float | None = None) -> float:
            acquire_calls.append(max_wait_s)
            return 0.0

        def pause(self, seconds: float) -> None:
            pauses.append(seconds)

    def upload_handler(req: httpx.Request) -> httpx.Response:
        attempts[0] += 1
        if attempts[0] == 1:
            return httpx.Response(429, headers={"Retry-After": "3"}, text="slow down")
        return httpx.Response(200, text="ok")

    be = hb.HttpBackend(
        "https://carbon.example.test",
        api_key="k",
        mapping=CarbonMapping(),
        bucket=SpyBucket(rate=10, per=1.0, capacity=10),
        max_attempts=1,
        max_rate_limited=2,
        transport=httpx.MockTransport(upload_handler),
        sleep=lambda _s: None,
    )
    try:
        be._upload("part.pdf", "https://storage.example.test/object/part.pdf?token=abc", b"%PDF-1")
        assert len(acquire_calls) == 2
        assert pauses == [3.0]
        assert be.rate_limited == 1
        assert be.uploads == 1

        # Exhausting max_rate_limited raises CarbonRetriesExhausted(429)
        def always_429(req: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"Retry-After": "1"}, text="busy")

        be._upload_http = httpx.Client(transport=httpx.MockTransport(always_429))
        be.rate_limited = 0
        with pytest.raises(CarbonRetriesExhausted) as ei:
            be._upload("part.pdf", "https://storage.example.test/object/part.pdf?token=abc", b"%PDF-1")
        assert ei.value.status == 429
    finally:
        be.close()
