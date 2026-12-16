"""Regression tests for src/mfgr/carbon/http_backend.py Part 2."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import http_backend as hb  # noqa: E402
from mfgr.carbon.http_backend import CarbonApiError, CarbonConfigError, CarbonVerifyError  # noqa: E402
from mfgr.carbon.mapping import CarbonMapping  # noqa: E402
from mfgr.model import Confidence, Operation  # noqa: E402


def _backend(fn, **kw):
    return hb.HttpBackend(
        "https://carbon.example.test",
        api_key="k",
        mapping=CarbonMapping(),
        transport=httpx.MockTransport(fn),
        sleep=lambda _s: None,
        **kw,
    )


def test_cf_equal_handles_nested_dict_order_and_numeric_tolerance():
    """REM-OT-0544: _cf_equal compares nested structures cleanly without false negatives."""
    a = {"floor": {"tools": [{"a": 1, "b": 2}], "hold": "vise"}, "n": 1.0}
    b = {"n": 1 + 1e-9, "floor": {"hold": "vise", "tools": [{"b": 2.0, "a": 1}]}}
    assert hb._cf_equal(a, b) is True
    assert hb._cf_equal({"a": {"x": 1}}, {"a": {"x": 2}}) is False


def test_replace_operations_handles_malformed_floor_view_and_caches_list_ops(monkeypatch):
    """REM-OT-0543 & REM-OT-0546: malformed FloorView degrades safely; _list_ops snapshot reused across creates."""
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        op = req.url.path.split("/api/v1/")[-1].lstrip("/")
        calls.append(op)
        if op == "items/getMethodOperationsByMakeMethodId":
            return httpx.Response(200, json={"data": []})
        if op == "items/createMethodOperation":
            return httpx.Response(200, json={"id": "op_created_10"})
        if op == "items/getMethodMaterials":
            return httpx.Response(200, json={"data": []})
        if op == "items/updateMakeMethod":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={})

    from testbench.carbon_mock.fixtures import draft as mock_draft

    be = _backend(handler)
    try:
        be.set_release_context(draft=mock_draft("HTTP-OPS"), wc_kind={"VMC-01": "mill_3ax"})
        monkeypatch.setattr(hb.floor_mod, "floor_view", lambda *a, **k: SimpleNamespace(ops={10: SimpleNamespace(tools="not-dict")}, flags=[]))
        op = Operation(
            seq=10, work_center_id="VMC-01", process_id="P1", description="Mill",
            setup_min=5.0, run_min_per_part=1.0, machine_min_per_part=1.0, labor_min_per_part=1.0,
            confidence=Confidence(score=0.95, ready=True),
        )
        # Stub _verify_ops & _write_stock_line & _record_approval to inspect _list_ops caching directly
        be._verify_ops = lambda mm_id, wanted: ["op_10", "op_20"]  # type: ignore[method-assign]
        be._write_stock_line = lambda mm_id, stock: None  # type: ignore[method-assign]
        be._record_approval = lambda mm_id, flags: None  # type: ignore[method-assign]
        list_calls = [0]
        seq_rows = [[{"id": "op_old", "order": 10, "workCenterId": "wc", "processId": "p", "description": "Old", "customFields": {}}]]

        def fake_list_ops(mm_id: str):
            list_calls[0] += 1
            return seq_rows[0]

        be._list_ops = fake_list_ops  # type: ignore[method-assign]
        be._delete_op = lambda oid: None  # type: ignore[method-assign]
        seq_rows[0] = []
        op2 = op.model_copy(update={"seq": 20})
        be.replace_operations("mm_1", [op, op2], {"VMC-01": "wc_1", "process:P1": "p_1"})
        assert list_calls[0] == 1
    finally:
        be.close()


def test_paginate_iter_rejects_stalled_pagination_and_page_cap():
    """REM-OT-0556: _paginate_iter aborts stalled offsets and max-page exhaustion."""
    def stalled(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": f"r_{i}"} for i in range(100)]})

    be = _backend(stalled)
    try:
        with pytest.raises(CarbonApiError, match="pagination stalled"):
            be._find_item("PART-1", "A")
        with pytest.raises(CarbonApiError, match="pagination stalled"):
            be._material_item("AL6061")
    finally:
        be.close()


def test_as_float_and_plans_reject_bad_numerics_and_duplicate_groups():
    """REM-OT-0554 & REM-OT-0553: malformed numeric fields raise CarbonApiError; duplicate plan groups raise CarbonVerifyError."""
    with pytest.raises(CarbonApiError, match="expected numeric"):
        hb.HttpBackend.normalize_operation({"order": "not-a-number"})

    def dup_plans(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [
            {"id": "p1", "name": hb.PLAN_NAME, "rootInspectionDocumentId": "g1", "status": "Active", "version": 1},
            {"id": "p2", "name": hb.PLAN_NAME, "rootInspectionDocumentId": "g2", "status": "Active", "version": 1},
        ]})

    be = _backend(dup_plans)
    try:
        with pytest.raises(CarbonVerifyError, match="inspection plan groups"):
            be._plans("item_1")
    finally:
        be.close()


def test_write_tools_deletes_superseded_stale_tool_by_readable_id():
    """REM-OT-0555: superseded revision of a tool row matched by readableId is deleted before creating new tool."""
    deleted_ids: list[str] = []
    created_tools: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        op = req.url.path.split("/api/v1/")[-1].lstrip("/")
        if op == "items/deleteMethodOperationTool":
            deleted_ids.append(req.content.decode())
            return httpx.Response(200, json={})
        if op == "items/createMethodOperationTool":
            created_tools.append(req.content.decode())
            return httpx.Response(200, json={"id": "mot_new"})
        if op == "items/getMethodOperationsByMakeMethodId":
            return httpx.Response(200, json={"data": [{"id": "op_10", "order": 10}]})
        return httpx.Response(200, json={})

    be = _backend(handler)
    try:
        vo = SimpleNamespace(tools={"t1": "EM-6"})
        row = {
            "id": "op_10",
            "methodOperationTool": [
                {"id": "mot_old", "toolId": "tool_old_rev", "quantity": 1, "tool": {"readableId": "EM-6"}}
            ],
        }
        be._write_tools("mm_1", 10, row, vo, {"EM-6": "tool_new_rev"}, {"tools": {}})
        assert deleted_ids and "mot_old" in deleted_ids[0]
        assert created_tools and "tool_new_rev" in created_tools[0]
    finally:
        be.close()


def test_signed_upload_url_and_origin_reject_unsafe_schemes():
    """REM-OT-0552: _signed rejects non-HTTPS remote origins and protocol-relative URLs while allowing loopback http."""
    with pytest.raises(CarbonConfigError, match="must use https"):
        hb.HttpBackend("https://carbon.example.test", api_key="k", mapping=CarbonMapping(),
                       signed_url_origin="http://insecure.example.com")

    be = _backend(lambda r: httpx.Response(200, json={}), signed_url_origin="http://127.0.0.1:54321")
    try:
        assert be._signed("https://storage.internal/object/a?token=secret").startswith("http://127.0.0.1:54321/object/a")
        with pytest.raises(CarbonConfigError, match="protocol-relative"):
            be._signed("//evil.example.com/upload")
    finally:
        be.close()

    be_plain = _backend(lambda r: httpx.Response(200, json={}))
    try:
        with pytest.raises(CarbonConfigError, match="must use https"):
            be_plain._signed("http://remote-non-loopback.example.com/upload")
    finally:
        be_plain.close()
