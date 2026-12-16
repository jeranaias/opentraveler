"""Regression tests for testbench/carbon_mock/app.py Part 2 (REM-OT-2439..2445, 2453)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.carbon_mock.app import CarbonMock, MockConfig  # noqa: E402
from testbench.carbon_mock.fixtures import seed_shop  # noqa: E402


def _async_client(mock: CarbonMock, *, host: str = "127.0.0.1", extra_headers: dict | None = None) -> httpx.AsyncClient:
    headers = {"Authorization": "Bearer crbn_test_key_a", **(extra_headers or {})}
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mock.asgi, client=(host, 50000)),
        base_url="http://mock.local",
        headers=headers,
    )


def test_quantity_validation_upload_filename_and_create_op_preserves_osp_and_wi():
    """REM-OT-2440, 2441, 2442, 2443: bad qty -> 422, path traversal filename -> 422, createMethodOperation preserves fields."""
    mock = CarbonMock()
    seed_shop(mock.state, "co_test")
    mock.state.seed_material("co_test", "MAT-AL")

    async def _run():
        async with _async_client(mock) as c:
            iid = (await c.post("/api/v1/items/createPart", json={"args": {
                "id": "TP-OP1", "revision": "A", "name": "Bracket",
                "replenishmentSystem": "Make", "defaultMethodType": "Make to Order",
                "itemTrackingType": "Inventory", "unitOfMeasureCode": "EA",
            }})).json()["id"]
            mm_id = (await c.post("/api/v1/items/getMakeMethods", json={"args": {"itemId": iid}})).json()[0]["id"]
            mat_id = (await c.post("/api/v1/items/getMaterials", json={"args": {"search": "MAT-AL"}})).json()["results"][0]["id"]
            co = mock.state.company("co_test")
            proc_id = next(iter(co.processes))
            wc_id = next(iter(co.work_centers))

            r_nan = mock.state.dispatch("co_test", "items/createMethodMaterial", {"args": {
                "makeMethodId": mm_id, "order": 1, "itemType": "Material", "methodType": "Pull from Inventory",
                "sourcingType": "Specified", "quantity": float("nan"), "unitOfMeasureCode": "EA", "itemId": mat_id,
            }})
            assert r_nan[0] == 400
            try:
                mock.state._check_material(co, {
                    "makeMethodId": mm_id, "order": 1, "itemType": "Material", "methodType": "Pull from Inventory",
                    "sourcingType": "Specified", "quantity": "bad-qty", "unitOfMeasureCode": "EA", "itemId": mat_id,
                })
                raise AssertionError("expected ApiRefusal(422)")
            except Exception as exc:  # noqa: BLE001
                assert getattr(exc, "status", None) == 422

            for bad_name in ("../escape.pdf", ".hidden", "sub/dir.pdf", "x\\y.pdf"):
                r_up = await c.post("/api/v1/items/createItemDocumentUploadUrl", json={"args": {"itemId": iid, "name": bad_name}})
                assert r_up.status_code == 422

            op_id = (await c.post("/api/v1/items/createMethodOperation", json={"args": {
                "makeMethodId": mm_id, "order": 10, "operationOrder": "After Previous",
                "operationType": "Outside Processing", "processId": proc_id, "workCenterId": wc_id,
                "description": "Anodize", "operationUnitCost": 7.5,
            }})).json()["id"]
            await c.post("/api/v1/items/setMethodOperationWorkInstruction", json={"args": {"id": op_id, "text": "Clean well"}})
            await c.post("/api/v1/items/createMethodOperation", json={"args": {
                "id": op_id, "makeMethodId": mm_id, "order": 10, "operationOrder": "After Previous",
                "operationType": "Outside Processing", "processId": proc_id, "workCenterId": wc_id,
                "description": "Anodize updated",
            }})
            got = (await c.post("/api/v1/items/getMethodOperationsByMakeMethodId", json={"args": {"makeMethodId": mm_id}})).json()[0]
            assert got["operationUnitCost"] == 7.5 and got["workInstruction"]

    asyncio.run(_run())


def test_atomic_save_inspection_and_activation_contract_and_mock_debug_gate():
    """REM-OT-2439, 2444, 2445, 2453: delete+update overlap is atomic, /_mock gated by loopback+token+debug."""
    mock = CarbonMock(MockConfig(mock_token="secret-mock-tok", max_outbox=5))

    async def _run():
        async with _async_client(mock, extra_headers={"X-Mock-Token": "secret-mock-tok"}) as c:
            iid = (await c.post("/api/v1/items/createPart", json={"args": {
                "id": "TP-Q", "revision": "A", "name": "Q",
                "replenishmentSystem": "Make", "defaultMethodType": "Make to Order",
                "itemTrackingType": "Inventory", "unitOfMeasureCode": "EA",
            }})).json()["id"]
            did = (await c.post("/api/v1/quality/upsertInspectionDocument", json={"args": {"partId": iid, "name": "Plan A"}})).json()["id"]
            await c.post("/api/v1/quality/saveInspectionDocument", json={"args": {
                "inspectionDocumentId": did,
                "features": {"create": [{"pageNumber": 1, "label": "C1", "tempId": "t1"}]},
            }})
            fid = (await c.post("/api/v1/quality/getInspectionFeatures", json={"args": {"inspectionDocumentId": did}})).json()[0]["id"]

            r_ov = await c.post("/api/v1/quality/saveInspectionDocument", json={"args": {
                "inspectionDocumentId": did,
                "features": {"delete": [fid], "update": [{"id": fid, "label": "X"}]},
            }})
            assert r_ov.status_code == 422
            assert len((await c.post("/api/v1/quality/getInspectionFeatures", json={"args": {"inspectionDocumentId": did}})).json()) == 1

            r_miss = await c.post("/api/v1/quality/saveInspectionDocument", json={"args": {
                "inspectionDocumentId": did, "features": {"delete": ["ift_missing"]},
            }})
            assert r_miss.status_code == 404

            await c.post("/api/v1/quality/createInspectionDocumentVersion", json={"args": {"copyFromId": did}})
            plans = (await c.post("/api/v1/quality/getInspectionDocumentsForItem", json={"args": {"itemId": iid}})).json()
            assert plans[1]["name"] == "Plan A"

            assert (await c.get("/_mock/webhooks?offset=0&limit=1")).status_code == 200

        async with _async_client(mock) as c_no_tok:
            assert (await c_no_tok.get("/_mock/state")).status_code == 401
        async with _async_client(mock, host="203.0.113.10", extra_headers={"X-Mock-Token": "secret-mock-tok"}) as c_remote:
            assert (await c_remote.get("/_mock/stats")).status_code == 403

    asyncio.run(_run())
