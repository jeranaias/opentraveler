"""Carbon webhook intake: signature check and exactly-once handling by ``eventId``.

Carbon signs each delivery with a ``Carbon-Signature: t=<unix>,v1=<hex>`` header,
where ``v1`` is the hex HMAC-SHA256 of ``f"{t}.{raw_body}"`` keyed by the whole
per-webhook secret string (``whsec_...``). Delivery is at least once, so the
same ``eventId`` can arrive many times; this module records each one durably in
SQLite and runs its handler only once.

The payload is ``{type: INSERT|UPDATE|DELETE, table, companyId, eventId, record, old}``.
We act on ``item`` and ``modelUpload`` events; other tables are acknowledged
and ignored.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ValidationError

SIGNATURE_HEADER = "Carbon-Signature"
DEFAULT_TOLERANCE_S = 300
HANDLED_TABLES = ("item", "modelUpload")


class WebhookError(Exception):
    """Base for intake errors (map to HTTP 4xx)."""


class WebhookSignatureError(WebhookError):
    """Missing, malformed, stale or wrong signature (answer 401)."""


class WebhookPayloadError(WebhookError):
    """The body is not a Carbon webhook event (answer 400)."""


def sign(secret: str, body: bytes | str, t: int | None = None) -> str:
    """The ``Carbon-Signature`` header value for ``body`` at time ``t``."""
    if isinstance(body, str):
        body = body.encode()
    t = int(time.time()) if t is None else int(t)
    mac = hmac.new(secret.encode(), str(t).encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def verify_signature(secrets: str | Iterable[str], header: str | None, body: bytes | str, *,
                     now: float | None = None, tolerance_s: float = DEFAULT_TOLERANCE_S) -> int:
    """Check a delivery's signature; returns its timestamp or raises :class:`WebhookSignatureError`.

    ``secrets`` may hold several values (during a secret rotation). Every ``v1``
    in the header is tried against every secret, in constant time.
    """
    if isinstance(body, str):
        body = body.encode()
    if not header:
        raise WebhookSignatureError(f"missing {SIGNATURE_HEADER} header")
    t_raw: str | None = None
    sigs: list[str] = []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            t_raw = value
        elif key == "v1" and value:
            sigs.append(value.strip().lower())
    if t_raw is None or not sigs:
        raise WebhookSignatureError("signature header needs t= and v1=")
    try:
        t = int(t_raw)
    except ValueError as e:
        raise WebhookSignatureError("signature timestamp is not an integer") from e
    now = time.time() if now is None else now
    if abs(now - t) > tolerance_s:
        raise WebhookSignatureError(f"signature timestamp is {int(now - t)} s off (limit {tolerance_s} s)")
    keys = [secrets] if isinstance(secrets, str) else list(secrets)
    if not keys:
        raise WebhookSignatureError("no webhook secret configured")
    signed = str(t).encode() + b"." + body
    ok = False
    for key in keys:
        expected = hmac.new(key.encode(), signed, hashlib.sha256).hexdigest()
        for s in sigs:
            ok |= hmac.compare_digest(expected, s)
    if not ok:
        raise WebhookSignatureError("signature does not match")
    return t


class WebhookEvent(BaseModel):
    type: Literal["INSERT", "UPDATE", "DELETE"]
    table: str
    companyId: str
    eventId: str
    record: dict[str, Any] | None = None
    old: dict[str, Any] | None = None


class InboxResult(BaseModel):
    status: Literal["processed", "duplicate", "in_progress", "ignored"]
    event: WebhookEvent
    http_status: int  # what to answer Carbon: 200 except in_progress (409: retry later)


Handler = Callable[[WebhookEvent], None]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS webhook_events (
    company_id  TEXT NOT NULL,
    event_id    TEXT NOT NULL,
    tbl         TEXT NOT NULL,
    type        TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN ('processing','done','ignored')),
    body        TEXT NOT NULL,
    received_at REAL NOT NULL,
    finished_at REAL,
    deliveries  INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (company_id, event_id)
);
"""


class WebhookInbox:
    """Verifies deliveries and runs each event's handler once.

    A handler that raises leaves the event unrecorded, so Carbon's retry runs
    it again; a handler that succeeds marks it done, so later copies are
    answered as duplicates without running anything.
    """

    def __init__(self, db_path: str, secrets: str | Iterable[str], *,
                 handlers: Mapping[str, Handler] | None = None,
                 tables: Iterable[str] = HANDLED_TABLES,
                 tolerance_s: float = DEFAULT_TOLERANCE_S, stale_after_s: float = 120.0,
                 expected_company_ids: Iterable[str] | None = None):
        self.db_path = db_path
        self.secrets = [secrets] if isinstance(secrets, str) else list(secrets)
        self.handlers = dict(handlers or {})
        self.tables = set(tables)
        self.tolerance_s = tolerance_s
        self.stale_after_s = stale_after_s
        # Tenant allowlist: None keeps today's behaviour (every signed company is
        # served); a configured set scopes intake to the companies we actually run.
        self.expected_company_ids = None if expected_company_ids is None else {
            str(c) for c in expected_company_ids
        }
        with self._conn() as c:
            c.executescript(_SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=FULL")
            yield c
        finally:
            c.close()

    def parse(self, headers: Mapping[str, str], body: bytes, *, now: float | None = None) -> WebhookEvent:
        header = None
        for k, v in headers.items():
            if k.lower() == SIGNATURE_HEADER.lower():
                header = v
        verify_signature(self.secrets, header, body, now=now, tolerance_s=self.tolerance_s)
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                # Carbon may send scalar ids as JSON numbers; normalise them before
                # validation so a valid delivery is never answered with a 400 that
                # Carbon would retry forever.
                for name in ("companyId", "eventId"):
                    if data.get(name) is not None:
                        data[name] = str(data[name])
            event = WebhookEvent.model_validate(data)
        except (ValueError, ValidationError) as e:
            raise WebhookPayloadError(f"not a Carbon webhook event: {e}") from e
        if self.expected_company_ids is not None and event.companyId not in self.expected_company_ids:
            raise WebhookPayloadError(
                f"event is for company {event.companyId!r}, which this inbox does not serve")
        return event

    def handle(self, headers: Mapping[str, str], body: bytes, *, now: float | None = None) -> InboxResult:
        """Verify, de-duplicate and dispatch one delivery."""
        event = self.parse(headers, body, now=now)
        wall = time.time()
        handled = event.table in self.tables
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT state, received_at FROM webhook_events WHERE company_id=? AND event_id=?",
                            (event.companyId, event.eventId)).fetchone()
            if row is not None:
                state, received = row
                c.execute("UPDATE webhook_events SET deliveries=deliveries+1 WHERE company_id=? AND event_id=?",
                          (event.companyId, event.eventId))
                if state in ("done", "ignored"):
                    c.execute("COMMIT")
                    return InboxResult(status="duplicate", event=event, http_status=200)
                if wall - received < self.stale_after_s:
                    c.execute("COMMIT")
                    return InboxResult(status="in_progress", event=event, http_status=409)
                c.execute("UPDATE webhook_events SET received_at=? WHERE company_id=? AND event_id=?",
                          (wall, event.companyId, event.eventId))  # a crashed run: take it over
            else:
                c.execute("INSERT INTO webhook_events (company_id, event_id, tbl, type, state, body, received_at)"
                          " VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (event.companyId, event.eventId, event.table, event.type,
                           "processing" if handled else "ignored", body.decode("utf-8", "replace"), wall))
            c.execute("COMMIT")
        if not handled:
            return InboxResult(status="ignored", event=event, http_status=200)
        handler = self.handlers.get(event.table)
        try:
            if handler is not None:
                handler(event)
        except BaseException:
            with self._conn() as c:
                c.execute("DELETE FROM webhook_events WHERE company_id=? AND event_id=? AND state='processing'",
                          (event.companyId, event.eventId))
            raise
        with self._conn() as c:
            c.execute("UPDATE webhook_events SET state='done', finished_at=? WHERE company_id=? AND event_id=?",
                      (time.time(), event.companyId, event.eventId))
        return InboxResult(status="processed", event=event, http_status=200)

    def seen(self, company_id: str, event_id: str) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT state, deliveries, tbl, type FROM webhook_events WHERE company_id=? AND"
                            " event_id=?", (company_id, str(event_id))).fetchone()
        if row is None:
            return None
        return {"state": row[0], "deliveries": row[1], "table": row[2], "type": row[3]}


def make_router(inbox: WebhookInbox, path: str = "/webhooks/carbon"):
    """A FastAPI router exposing ``inbox`` at ``path`` (401 bad signature, 400 bad body)."""

    router = APIRouter()

    @router.post(path)
    async def receive(request: Request) -> Response:
        body = await request.body()
        try:
            result = inbox.handle(dict(request.headers), body)
        except WebhookSignatureError as e:
            return Response(str(e), status_code=401, media_type="text/plain")
        except WebhookPayloadError as e:
            return Response(str(e), status_code=400, media_type="text/plain")
        return Response(json.dumps({"status": result.status, "eventId": result.event.eventId}),
                        status_code=result.http_status, media_type="application/json")

    return router
