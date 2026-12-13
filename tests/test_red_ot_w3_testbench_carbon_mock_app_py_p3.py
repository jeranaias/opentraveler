"""Regression tests for testbench/carbon_mock/app.py Part 3 (REM-OT-2446..2452)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.carbon_mock.app import CarbonMock, MockConfig  # noqa: E402


def test_faults_route_validation_and_api_auth_all_methods_and_op_normalization():
    """REM-OT-2447, 2446, 2451: non-dict/string only_ops fail 400; GET /api/v1/* requires auth; trailing slash matches fault."""
    mock = CarbonMock()

    async def _run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mock.asgi, client=("127.0.0.1", 50000)),
            base_url="http://mock.local",
        ) as c:
            assert (await c.get("/api/v1/openapi.json")).status_code == 200
            assert (await c.get("/api/v1/items/getParts")).status_code == 401

            assert (await c.post("/_mock/faults", json=[])).status_code == 400
            assert (await c.post("/_mock/faults", json={"only_ops": "items/getParts"})).status_code == 400
            assert (await c.post("/_mock/faults", json={"rates": {"429": "bad"}})).status_code == 400

            assert (await c.post("/_mock/faults", json={
                "forced": ["503_before"], "only_ops": ["items/getParts"],
            })).status_code == 200
            r = await c.post("/api/v1/items/getParts/", json={"args": {}},
                             headers={"Authorization": "Bearer crbn_test_key_a"})
            assert r.status_code == 503

    asyncio.run(_run())


def test_fault_layer_drains_body_rejects_bad_headers_and_logs_timeout_after_error():
    """REM-OT-2449, 2452, 2450: body drained on 401/faults, bad/duplicate auth headers -> 401, incomplete/send error logged."""
    mock = CarbonMock(MockConfig(timeout_sleep_s=0.01))

    async def _run():
        drained = [False]
        msgs = [
            {"type": "http.request", "body": b'{"args":', "more_body": True},
            {"type": "http.request", "body": b"{}}", "more_body": False},
        ]

        async def receive():
            if len(msgs) == 1:
                drained[0] = True
            return msgs.pop(0) if msgs else {"type": "http.disconnect"}

        sent = []

        async def send(m):
            sent.append(m)

        scope_dup = {
            "type": "http", "method": "POST", "path": "/api/v1/items/getParts",
            "headers": [(b"authorization", b"Bearer crbn_test_key_a"), (b"authorization", b"Bearer crbn_wrong")],
            "client": ("127.0.0.1", 50000),
        }
        await mock.asgi(scope_dup, receive, send)
        assert sent[0]["status"] == 401 and drained[0] is True

        sent_bad_hdr = []

        async def send_bad(m):
            sent_bad_hdr.append(m)

        scope_bad_utf8 = {
            "type": "http", "method": "POST", "path": "/api/v1/items/getParts",
            "headers": [(b"authorization", b"\xff\xfe")],
            "client": ("127.0.0.1", 50000),
        }
        await mock.asgi(
            scope_bad_utf8,
            lambda: asyncio.sleep(0, result={"type": "http.request", "body": b"", "more_body": False}),
            send_bad,
        )
        assert sent_bad_hdr[0]["status"] == 401

        mock.faults.set(forced=["timeout_after"])

        async def fail_send(_m):
            raise OSError("client disconnected")

        await mock.asgi(
            {
                "type": "http", "method": "POST", "path": "/api/v1/items/getParts", "query_string": b"",
                "headers": [(b"authorization", b"Bearer crbn_test_key_a")],
                "client": ("127.0.0.1", 50000),
            },
            lambda: asyncio.sleep(0, result={"type": "http.request", "body": b'{"args":{}}', "more_body": False}),
            fail_send,
        )
        assert any("timeout_after replay error" in e for e in mock.fault_errors)

    asyncio.run(_run())
