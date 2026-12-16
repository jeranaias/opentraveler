"""Regression tests for testbench/carbon_mock/app.py Part 1 (REM-OT-2430..2437)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.carbon_mock.app import ApiRefusal, CarbonMock, MockConfig, SPEC, validate  # noqa: E402


def test_anyof_doc_schema_and_huge_int_no_overflow_and_refusal_codes():
    """REM-OT-2432, 2430, 2436."""
    step_schema = SPEC["items/createMethodOperationStep"]
    assert validate(step_schema, {
        "operationId": "mop_1", "name": "Inspect", "type": "Task", "description": "Check burr",
    }) == []
    assert validate(step_schema, {
        "operationId": "mop_1", "name": "Inspect", "type": "Task", "description": {"type": "doc", "content": []},
    }) == []
    assert validate(step_schema, {
        "operationId": "mop_1", "name": "Inspect", "type": "Task", "description": 12345,
    })

    huge = 10 ** 400
    assert validate({"type": "integer"}, huge)
    assert validate({"type": "number"}, huge)

    assert ApiRefusal(429, "slow down").body()["code"] == "TOO_MANY_REQUESTS"
    assert ApiRefusal(502, "bad gw").body()["code"] == "BAD_GATEWAY"


def test_faults_validation_bounded_stores_and_paged_envelopes():
    """REM-OT-2431, 2434, 2435, 2433, 2437."""
    mock = CarbonMock(MockConfig(max_outbox=3, max_upload_tokens=2, max_blobs=2))
    with pytest.raises(ValueError, match="unknown forced fault"):
        mock.faults.set(forced=["not_a_fault"])
    with pytest.raises(ValueError, match="invalid rate"):
        mock.faults.set(rates={"429": float("nan")})

    async def _run():
        transport = httpx.ASGITransport(app=mock.asgi, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://mock.local",
            headers={"Authorization": "Bearer crbn_test_key_a"},
        ) as c:
            r_neg = await c.post("/api/v1/items/getParts", json={"args": {"offset": -1, "limit": 5}})
            assert r_neg.status_code == 400
            r_neg_m = await c.post("/api/v1/items/getMaterials", json={"args": {"offset": -2}})
            assert r_neg_m.status_code == 400

            for i in range(4):
                r = await c.post("/api/v1/items/createPart", json={"args": {
                    "id": f"TP-F{i}", "revision": "A", "name": f"Part {i}", "mpn": f"MPN-{i}",
                    "postingGroupId": "PG-1", "unitCost": 12.5, "modelUploadId": f"up-{i}",
                    "replenishmentSystem": "Make", "defaultMethodType": "Make to Order",
                    "itemTrackingType": "Inventory", "unitOfMeasureCode": "EA",
                }})
                assert r.status_code == 200
            assert len(mock.state.webhook_outbox) == 3 and mock.state.webhook_dropped == 1

            r_bad = await c.post("/api/v1/items/createPart", json={"args": {
                "id": "TP-EXTRA", "revision": "A", "name": "Bad",
                "replenishmentSystem": "Make", "defaultMethodType": "Make to Order",
                "itemTrackingType": "Inventory", "unitOfMeasureCode": "EA", "bogusField": 1,
            }})
            assert r_bad.status_code == 422

            part_rec = mock.state.company("co_test").parts["TP-F0"]
            assert part_rec["mpn"] == "MPN-0" and part_rec["postingGroupId"] == "PG-1" and part_rec["unitCost"] == 12.5

            mock.state.seed_material("co_test", "MAT-100")
            r_mat = await c.post("/api/v1/items/getMaterials", json={"args": {"search": "MAT-100"}})
            assert r_mat.status_code == 200
            body = r_mat.json()
            assert body["count"] == 1 and len(body["results"]) == 1

    asyncio.run(_run())
