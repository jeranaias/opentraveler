"""Regression tests for src/mfgr/carbon/webhooks.py (Wave 2: REM-OT-0591..REM-OT-0595)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mfgr.carbon.webhooks import SIGNATURE_HEADER, WebhookInbox, make_router, sign

SECRET = "whsec_wave2_webhook_test"


def _event(event_id: str, table: str = "item", company: str = "co_1", extra: str = "x") -> bytes:
    return json.dumps(
        {
            "type": "INSERT",
            "table": table,
            "companyId": company,
            "eventId": event_id,
            "record": {"id": "rec_1", "blob": extra},
            "old": None,
        }
    ).encode("utf-8")


def _headers(body: bytes) -> dict[str, str]:
    return {SIGNATURE_HEADER: sign(SECRET, body), "Content-Type": "application/json"}


def test_webhook_stores_body_digest_and_prunes_old_rows(tmp_path):
    """REM-OT-0594: Raw bodies are not stored unbounded and old finished rows are pruned."""
    db = str(tmp_path / "wh.sqlite")
    seen: list[str] = []
    inbox = WebhookInbox(db, SECRET, handlers={"item": lambda e: seen.append(e.eventId)}, retention_s=10.0)
    big = "A" * 4096
    body = _event("evt-prune-1", extra=big)
    assert inbox.handle(_headers(body), body).status == "processed"

    with sqlite3.connect(db) as conn:
        stored_body = conn.execute("SELECT body FROM webhook_events WHERE event_id='evt-prune-1'").fetchone()[0]
        assert big not in stored_body and len(stored_body) == 64
        conn.execute("UPDATE webhook_events SET finished_at=? WHERE event_id='evt-prune-1'", (time.time() - 100.0,))
        conn.commit()

    deleted = inbox.prune()
    assert deleted == 1
    assert inbox.seen("co_1", "evt-prune-1") is None


def test_fencing_token_blocks_stale_handler_from_overwriting_winner(tmp_path):
    """REM-OT-0592: Stale handler whose lease was taken over cannot overwrite done or delete winner row."""
    db = str(tmp_path / "wh.sqlite")
    body = _event("evt-fence-1")
    step = 0

    def handler(_ev):
        nonlocal step
        step += 1
        if step == 1:
            # Force lease expiration so second invocation takes over with a fresh lease_token
            with sqlite3.connect(db) as conn:
                conn.execute("UPDATE webhook_events SET received_at=? WHERE event_id='evt-fence-1'", (time.time() - 999.0,))
                conn.commit()
            res2 = inbox.handle(_headers(body), body)
            assert res2.status == "processed"

    inbox = WebhookInbox(db, SECRET, handlers={"item": handler}, stale_after_s=1.0)
    res1 = inbox.handle(_headers(body), body)
    assert res1.status == "in_progress" and res1.http_status == 409


def test_missing_handler_is_not_marked_done_and_returns_500(tmp_path):
    """REM-OT-0593: Configured inbox missing a table handler returns 500 no_handler and stays unrecorded."""
    for idx, handlers in enumerate(({}, {"modelUpload": lambda _ev: None})):
        db = str(tmp_path / f"wh_{idx}.sqlite")
        inbox = WebhookInbox(db, SECRET, handlers=handlers)
        body = _event(f"evt-no-handler-{idx}", table="item")
        res = inbox.handle(_headers(body), body)
        assert res.status == "no_handler" and res.http_status == 500
        assert inbox.seen("co_1", f"evt-no-handler-{idx}") is None


def test_router_offloads_blocking_handler_and_enforces_size_and_rate_limits(tmp_path):
    """REM-OT-0591 & REM-OT-0595: Router runs inbox.handle off event loop and enforces 413 + 429."""
    db = str(tmp_path / "wh.sqlite")
    ran_on_loop = []

    def handler(ev):
        try:
            asyncio.get_running_loop()
            ran_on_loop.append(True)
        except RuntimeError:
            ran_on_loop.append(False)

    inbox = WebhookInbox(db, SECRET, handlers={"item": handler})
    app = FastAPI()
    app.include_router(make_router(inbox, max_body_bytes=512, rate_limit=3, rate_window_s=60.0))
    client = TestClient(app)

    ok_body = _event("evt-ok")
    r_ok = client.post("/webhooks/carbon", content=ok_body, headers=_headers(ok_body))
    assert r_ok.status_code == 200
    assert ran_on_loop == [False]  # ran in worker thread, not the asyncio event loop

    huge_body = _event("evt-huge", extra="X" * 1024)
    r_big = client.post("/webhooks/carbon", content=huge_body, headers=_headers(huge_body))
    assert r_big.status_code == 413

    # Third request succeeds, fourth trips rate limit (429) before signature verification
    r_3 = client.post("/webhooks/carbon", content=ok_body, headers=_headers(ok_body))
    assert r_3.status_code == 200
    r_4 = client.post("/webhooks/carbon", content=b"{}", headers={})
    assert r_4.status_code == 429
