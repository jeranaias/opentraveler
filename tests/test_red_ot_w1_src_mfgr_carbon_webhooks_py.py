"""Regression coverage for Carbon webhook intake (``src/mfgr/carbon/webhooks.py``).

Two intake defects are pinned down here:

* a delivery whose ``companyId`` arrives as a JSON number is rejected by the
  payload model before it can be normalised (only ``eventId`` is coerced), so
  Carbon retries a payload we will answer 400 to forever;
* a correctly signed delivery from a company we do not serve is dispatched to
  handlers, because the inbox has no tenant allowlist.

Every test below asserts the safe behaviour, so the module fails them today and
must pass once intake normalises scalar ids and scopes delivery to known
companies.
"""

from __future__ import annotations

import inspect
import json
from typing import Any

import pytest

from mfgr.carbon import webhooks
from mfgr.carbon.webhooks import (
    WebhookEvent,
    WebhookInbox,
    WebhookPayloadError,
    WebhookSignatureError,
)

SECRET = "whsec_unit_test_secret"
KNOWN_COMPANY = "acme-plant-01"
FOREIGN_COMPANY = "some-other-tenant"

# The allowlist may land under any of these names; the first one present wins.
ALLOWLIST_KWARG_CANDIDATES = (
    "expected_company_ids",
    "expected_companies",
    "allowed_company_ids",
    "allowed_companies",
    "company_ids",
    "tenants",
)


def _signed_headers(body: bytes, *, secret: str = SECRET) -> dict[str, str]:
    """A fresh ``Carbon-Signature`` header for the exact bytes we are about to post."""
    return {webhooks.SIGNATURE_HEADER: webhooks.sign(secret, body)}


def _event_body(company_id: Any, event_id: str, *, table: str = "item") -> bytes:
    """A Carbon ``item`` event; ``company_id`` is passed through untouched."""
    payload = {
        "type": "INSERT",
        "table": table,
        "companyId": company_id,
        "eventId": event_id,
        "record": {"id": "rec-1", "name": "Elbow bracket"},
        "old": None,
    }
    return json.dumps(payload).encode()


def _allowlist_kwarg() -> str:
    """The constructor parameter that carries the tenant allowlist, if any."""
    params = inspect.signature(WebhookInbox.__init__).parameters
    for name in ALLOWLIST_KWARG_CANDIDATES:
        if name in params:
            return name
    raise AssertionError(
        "WebhookInbox exposes no company allowlist parameter; expected one of: "
        + ", ".join(ALLOWLIST_KWARG_CANDIDATES)
    )


def _inbox(tmp_path: Any, *, handlers: dict[str, Any] | None = None,
           company_ids: set[str] | None = None) -> WebhookInbox:
    kwargs: dict[str, Any] = {"handlers": handlers or {}}
    if company_ids is not None:
        kwargs[_allowlist_kwarg()] = company_ids
    return WebhookInbox(str(tmp_path / "webhook-inbox.sqlite"), SECRET, **kwargs)


# --- numeric companyId must be normalised, not rejected ---------------------


def test_numeric_company_id_is_normalised_instead_of_rejected(tmp_path):
    """Carbon sometimes sends companyId as a number; parse() must not 400 on it."""
    inbox = _inbox(tmp_path)
    body = _event_body(4242, "evt_numeric_company_id")

    event = inbox.parse(_signed_headers(body), body)

    assert event.companyId == "4242"


def test_numeric_company_id_delivery_is_processed_once(tmp_path):
    """A numeric companyId is handled, and its redelivery is a duplicate, not a 400."""
    seen: list[WebhookEvent] = []
    inbox = _inbox(tmp_path, handlers={"item": seen.append})
    body = _event_body(4242, "evt_numeric_handle")

    result = inbox.handle(_signed_headers(body), body)

    assert result.http_status == 200
    assert result.status == "processed"
    assert [e.companyId for e in seen] == ["4242"]

    again = inbox.handle(_signed_headers(body), body)
    assert (again.status, again.http_status) == ("duplicate", 200)
    assert len(seen) == 1


# --- signed events must be scoped to the companies we serve -----------------


def test_signed_event_from_unlisted_company_is_rejected(tmp_path):
    """A valid signature from a foreign tenant is a 400 and never reaches handlers."""
    calls: list[WebhookEvent] = []
    inbox = _inbox(tmp_path, handlers={"item": calls.append}, company_ids={KNOWN_COMPANY})
    body = _event_body(FOREIGN_COMPANY, "evt_foreign_tenant")

    with pytest.raises(WebhookPayloadError):
        inbox.handle(_signed_headers(body), body)

    assert calls == []


def test_rejected_tenant_leaves_no_inbox_row(tmp_path):
    """The allowlist is checked before dedup, so a foreign event is not recorded."""
    inbox = _inbox(tmp_path, company_ids={KNOWN_COMPANY})
    body = _event_body(FOREIGN_COMPANY, "evt_unrecorded_tenant")

    with pytest.raises(WebhookPayloadError):
        inbox.handle(_signed_headers(body), body)

    assert inbox.seen(FOREIGN_COMPANY, "evt_unrecorded_tenant") is None


def test_listed_company_is_still_processed(tmp_path):
    """Scoping to known companies must not disturb the happy path."""
    calls: list[WebhookEvent] = []
    inbox = _inbox(tmp_path, handlers={"item": calls.append}, company_ids={KNOWN_COMPANY})
    body = _event_body(KNOWN_COMPANY, "evt_listed_tenant")

    result = inbox.handle(_signed_headers(body), body)

    assert (result.status, result.http_status) == ("processed", 200)
    assert [e.companyId for e in calls] == [KNOWN_COMPANY]


def test_numeric_company_id_matches_string_allowlist_entry(tmp_path):
    """Normalisation happens before the allowlist check, so 4242 matches "4242"."""
    calls: list[WebhookEvent] = []
    inbox = _inbox(tmp_path, handlers={"item": calls.append}, company_ids={"4242"})
    body = _event_body(4242, "evt_numeric_allowlisted")

    result = inbox.handle(_signed_headers(body), body)

    assert result.status == "processed"
    assert calls[0].companyId == "4242"


# --- behaviour that must not regress ---------------------------------------


def test_without_an_allowlist_every_signed_company_is_accepted(tmp_path):
    """The allowlist is opt-in: an unconfigured inbox keeps today's behaviour."""
    calls: list[WebhookEvent] = []
    inbox = _inbox(tmp_path, handlers={"item": calls.append})
    body = _event_body(FOREIGN_COMPANY, "evt_no_allowlist")

    result = inbox.handle(_signed_headers(body), body)

    assert result.status == "processed"
    assert len(calls) == 1


def test_bad_signature_is_still_rejected(tmp_path):
    """Tenant scoping never loosens signature verification."""
    inbox = _inbox(tmp_path)
    body = _event_body(KNOWN_COMPANY, "evt_bad_signature")

    with pytest.raises(WebhookSignatureError):
        inbox.handle(_signed_headers(body, secret="whsec_wrong_secret"), body)


def test_router_answers_200_for_numeric_company_and_400_for_foreign_tenant(tmp_path):
    """End to end: no permanent 400 retry loop, and foreign tenants get a 400."""
    fastapi = pytest.importorskip("fastapi")
    testclient = pytest.importorskip("fastapi.testclient")

    calls: list[WebhookEvent] = []
    inbox = _inbox(tmp_path, handlers={"item": calls.append},
                   company_ids={KNOWN_COMPANY, "4242"})
    app = fastapi.FastAPI()
    app.include_router(webhooks.make_router(inbox, path="/webhooks/carbon"))
    client = testclient.TestClient(app)

    numeric = _event_body(4242, "evt_router_numeric")
    ok = client.post("/webhooks/carbon", content=numeric, headers=_signed_headers(numeric))
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "processed"

    foreign = _event_body(FOREIGN_COMPANY, "evt_router_foreign")
    denied = client.post("/webhooks/carbon", content=foreign,
                         headers=_signed_headers(foreign))
    assert denied.status_code == 400, denied.text
    assert [e.companyId for e in calls] == ["4242"]
