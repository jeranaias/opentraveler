"""Regression tests for src/mfgr/carbon/http_backend.py (REM-OT-0535, REM-OT-0549, REM-OT-0550)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon.http_backend import (  # noqa: E402
    MFGR_KEY,
    CarbonApiError,
    CarbonRetriesExhausted,
    CarbonVerifyError,
    HttpBackend,
)


def _backend(*, transport: httpx.BaseTransport | None = None, max_attempts: int = 2,
             draft_id_custom_field: str | None = None) -> HttpBackend:
    return HttpBackend(
        "https://carbon.example.test",
        api_key="crbn_test_key",
        max_attempts=max_attempts,
        backoff_base_s=0.0,
        backoff_cap_s=0.0,
        draft_id_custom_field=draft_id_custom_field,
        transport=transport or httpx.MockTransport(lambda req: httpx.Response(200, json={})),
        sleep=lambda _s: None,
    )


def test_upload_scrubs_presigned_token_from_errors_and_httpx_logs(caplog):
    """REM-OT-0535: presigned upload URL tokens never leak in exceptions or httpx INFO logs."""
    secret_url = "https://storage.example.test/upload/doc.pdf?token=TOP_SECRET_TOKEN_123&X-Amz-Signature=SIG999"

    def transport_err(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout(f"timeout for {req.url}", request=req)

    be = _backend(transport=httpx.MockTransport(transport_err), max_attempts=2)
    with pytest.raises(CarbonRetriesExhausted) as exc_info:
        be._upload("doc.pdf", secret_url, b"%PDF")
    msg = str(exc_info.value)
    assert "TOP_SECRET_TOKEN_123" not in msg
    assert "SIG999" not in msg

    def status_err(req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text=f"denied for {req.url}")

    be_403 = _backend(transport=httpx.MockTransport(status_err), max_attempts=1)
    with pytest.raises(CarbonApiError) as exc_403:
        be_403._upload("doc.pdf", secret_url, b"%PDF")
    assert "TOP_SECRET_TOKEN_123" not in str(exc_403.value)
    assert "SIG999" not in str(exc_403.value)

    def ok_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok")

    be_ok = _backend(transport=httpx.MockTransport(ok_handler))
    assert logging.getLogger("httpx").level >= logging.WARNING
    with caplog.at_level(logging.INFO, logger="httpx"):
        be_ok._upload("doc.pdf", secret_url, b"%PDF")
    assert "TOP_SECRET_TOKEN_123" not in caplog.text
    assert "SIG999" not in caplog.text


def test_tool_item_id_does_not_cache_negative_or_ambiguous_lookups(caplog):
    """REM-OT-0550: negative/ambiguous tool lookups are not cached; ambiguity warns and returns None."""
    phase = {"step": "missing"}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/items/getTools"):
            if phase["step"] == "missing":
                return httpx.Response(200, json=[])
            if phase["step"] == "ambiguous":
                return httpx.Response(200, json=[
                    {"id": "t-1", "readableId": "DR-6.8", "readableIdWithRevision": "DR-6.8.1"},
                    {"id": "t-2", "readableId": "DR-6.8", "readableIdWithRevision": "DR-6.8.2"},
                ])
            return httpx.Response(200, json=[{"itemId": "tool-item-68", "readableId": "DR-6.8"}])
        if req.url.path.endswith("/items/getTool"):
            return httpx.Response(200, json={"id": "tool-item-68", "active": True})
        return httpx.Response(200, json={})

    be = _backend(transport=httpx.MockTransport(handler))
    assert be._tool_item_id("DR-6.8") is None
    assert "DR-6.8" not in be._tool_cache

    phase["step"] = "ambiguous"
    with caplog.at_level(logging.WARNING, logger="mfgr.carbon.http_backend"):
        assert be._tool_item_id("DR-6.8") is None
    assert "DR-6.8" not in be._tool_cache
    assert any("more than one Tool item" in w for w in be.warnings)
    assert "more than one Tool item" in caplog.text

    phase["step"] = "present"
    assert be._tool_item_id("DR-6.8") == "tool-item-68"
    assert be._tool_cache["DR-6.8"] == "tool-item-68"

    # Missing "id" in hit dict must not KeyError
    be2 = _backend(transport=httpx.MockTransport(
        lambda _req: httpx.Response(200, json=[{"readableId": "NO-ID"}])
    ))
    assert be2._tool_item_id("NO-ID") is None


def test_verify_ops_only_deletes_owned_unexpected_ops():
    """REM-OT-0549: untagged unexpected ops are never deleted; owned unexpected ops and wanted duplicates are."""
    deleted: list[str] = []
    be = _backend(draft_id_custom_field="mfgrDraftId")
    be._delete_op = lambda op_id: deleted.append(op_id)
    be._update_op = lambda *_a, **_kw: None

    wanted = {
        10: {
            "makeMethodId": "mm-1",
            "order": 10,
            "operationOrder": "After Previous",
            "operationType": "Process",
            "processId": "p-1",
            "workCenterId": "wc-1",
            "description": "Mill",
            "setupTime": 10.0,
            "laborTime": 1.0,
            "machineTime": 1.0,
            "customFields": {MFGR_KEY: {"workCenterId": "VMC-01", "processId": "PRC-MILL"}},
        }
    }
    row_wanted = {
        "id": "op-10",
        "order": 10,
        "operationOrder": "After Previous",
        "operationType": "Process",
        "processId": "p-1",
        "workCenterId": "wc-1",
        "description": "Mill",
        "setupTime": 10.0,
        "setupUnit": "Total Minutes",
        "laborTime": 1.0,
        "laborUnit": "Minutes/Piece",
        "machineTime": 1.0,
        "machineUnit": "Minutes/Piece",
        "customFields": {MFGR_KEY: {"workCenterId": "VMC-01", "processId": "PRC-MILL"}},
    }
    foreign_op = {"id": "op-99-foreign", "order": 99, "customFields": {}}
    be._list_ops = lambda _mm: [row_wanted, foreign_op]

    with pytest.raises(CarbonVerifyError, match="unexpected op 99"):
        be._verify_ops("mm-1", wanted)
    assert deleted == []

    # Now test owned unexpected ops (either _ours non-empty or draft_id_custom_field) + wanted duplicate
    owned_extra = {"id": "op-98-ours", "order": 98, "customFields": {MFGR_KEY: {"workCenterId": "VMC-01"}}}
    tagged_extra = {"id": "op-97-draft", "order": 97, "customFields": {"mfgrDraftId": "d-1"}}
    dup_wanted = {**row_wanted, "id": "op-10-dup"}
    rows_state = [row_wanted, dup_wanted, owned_extra, tagged_extra]

    def list_state(_mm):
        return [r for r in rows_state if r["id"] not in deleted]

    be._list_ops = list_state
    ids = be._verify_ops("mm-1", wanted)
    assert ids == ["op-10"]
    assert set(deleted) == {"op-98-ours", "op-97-draft", "op-10-dup"}
