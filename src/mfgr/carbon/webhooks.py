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
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool

SIGNATURE_HEADER = "Carbon-Signature"
DEFAULT_TOLERANCE_S = 300
DEFAULT_RETENTION_S = 7 * 86400.0
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
DEFAULT_RATE_LIMIT = 120
DEFAULT_RATE_WINDOW_S = 60.0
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
    status: Literal["processed", "duplicate", "in_progress", "ignored", "no_handler"]
    event: WebhookEvent
    http_status: int  # what to answer Carbon: 200 except in_progress (409) / no_handler (500)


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
    lease_token TEXT,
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
                 expected_company_ids: Iterable[str] | None = None,
                 retention_s: float | None = DEFAULT_RETENTION_S,
                 prune_interval_s: float = 60.0,
                 require_handlers: bool | None = None):
        self.db_path = db_path
        self.secrets = [secrets] if isinstance(secrets, str) else list(secrets)
        self.handlers = dict(handlers or {})
        self._require_handlers = (handlers is not None) if require_handlers is None else bool(require_handlers)
        self.tables = set(tables)
        self.tolerance_s = tolerance_s
        self.stale_after_s = stale_after_s
        self.retention_s = retention_s
        self.prune_interval_s = prune_interval_s
        self._prune_lock = threading.Lock()
        self._last_prune = 0.0
        # Tenant allowlist: None keeps today's behaviour (every signed company is
        # served); a configured set scopes intake to the companies we actually run.
        self.expected_company_ids = None if expected_company_ids is None else {
            str(c) for c in expected_company_ids
        }
        with self._conn() as c:
            c.executescript(_SCHEMA)
            cols = {r[1] for r in c.execute("PRAGMA table_info(webhook_events)").fetchall()}
            if "lease_token" not in cols:
                c.execute("ALTER TABLE webhook_events ADD COLUMN lease_token TEXT")

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=FULL")
            yield c
        finally:
            c.close()

    def prune(self, *, now: float | None = None, retention_s: float | None = None) -> int:
        """Delete completed/ignored webhook rows older than ``retention_s``."""
        ttl = self.retention_s if retention_s is None else retention_s
        if ttl is None or ttl < 0:
            return 0
        cutoff = (time.time() if now is None else float(now)) - ttl
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            cur = c.execute(
                "DELETE FROM webhook_events WHERE state IN ('done','ignored')"
                " AND COALESCE(finished_at, received_at) < ?",
                (cutoff,),
            )
            c.execute("COMMIT")
            return int(cur.rowcount)

    def _maybe_prune(self, now: float) -> None:
        if self.retention_s is None or self.retention_s < 0:
            return
        with self._prune_lock:
            if now - self._last_prune < self.prune_interval_s:
                return
            self._last_prune = now
        self.prune(now=now)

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
        self._maybe_prune(wall)
        handled = event.table in self.tables
        body_digest = hashlib.sha256(body).hexdigest()
        lease_token = uuid.uuid4().hex if handled else None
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
                c.execute("UPDATE webhook_events SET received_at=?, lease_token=? WHERE company_id=? AND event_id=?",
                          (wall, lease_token, event.companyId, event.eventId))  # a crashed run: take it over
            else:
                c.execute("INSERT INTO webhook_events (company_id, event_id, tbl, type, state, body, received_at,"
                          " finished_at, lease_token) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (event.companyId, event.eventId, event.table, event.type,
                           "processing" if handled else "ignored", body_digest, wall,
                           None if handled else wall, lease_token))
            c.execute("COMMIT")
        if not handled:
            return InboxResult(status="ignored", event=event, http_status=200)
        handler = self.handlers.get(event.table)
        require_handler = self._require_handlers or bool(self.handlers)
        if (handler is None and require_handler) or (handler is not None and not callable(handler)):
            with self._conn() as c:
                c.execute("DELETE FROM webhook_events WHERE company_id=? AND event_id=? AND state='processing'"
                          " AND lease_token=?", (event.companyId, event.eventId, lease_token))
            return InboxResult(status="no_handler", event=event, http_status=500)
        try:
            if handler is not None:
                handler(event)
        except BaseException:
            with self._conn() as c:
                c.execute("DELETE FROM webhook_events WHERE company_id=? AND event_id=? AND state='processing'"
                          " AND lease_token=?", (event.companyId, event.eventId, lease_token))
            raise
        with self._conn() as c:
            cur = c.execute(
                "UPDATE webhook_events SET state='done', finished_at=?, lease_token=NULL"
                " WHERE company_id=? AND event_id=? AND state='processing' AND lease_token=?",
                (time.time(), event.companyId, event.eventId, lease_token),
            )
        if cur.rowcount != 1:
            return InboxResult(status="in_progress", event=event, http_status=409)
        return InboxResult(status="processed", event=event, http_status=200)

    def seen(self, company_id: str, event_id: str) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute("SELECT state, deliveries, tbl, type FROM webhook_events WHERE company_id=? AND"
                            " event_id=?", (company_id, str(event_id))).fetchone()
        if row is None:
            return None
        return {"state": row[0], "deliveries": row[1], "table": row[2], "type": row[3]}


def make_router(
    inbox: WebhookInbox,
    path: str = "/webhooks/carbon",
    *,
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    rate_limit: int = DEFAULT_RATE_LIMIT,
    rate_window_s: float = DEFAULT_RATE_WINDOW_S,
):
    """A FastAPI router exposing ``inbox`` at ``path`` (401 bad signature, 400 bad body, 413 oversized, 429 rate-limited)."""

    router = APIRouter()
    rate_lock = threading.Lock()
    hits: dict[str, deque[float]] = {}

    def _allow_request(client_key: str) -> bool:
        if rate_limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - rate_window_s
        with rate_lock:
            if len(hits) > 4096:
                stale_keys = [k for k, q in hits.items() if not q or q[-1] < cutoff]
                for k in stale_keys:
                    hits.pop(k, None)
            q = hits.setdefault(client_key, deque())
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= rate_limit:
                return False
            q.append(now)
            return True

    @router.post(path)
    async def receive(request: Request) -> Response:
        client_key = request.client.host if request.client else "unknown"
        if not _allow_request(client_key):
            return Response("rate limit exceeded", status_code=429, media_type="text/plain")
        raw_cl = request.headers.get("content-length")
        if raw_cl is not None:
            try:
                cl = int(raw_cl)
            except ValueError:
                return Response("invalid Content-Length", status_code=400, media_type="text/plain")
            if cl < 0:
                return Response("invalid Content-Length", status_code=400, media_type="text/plain")
            if cl > max_body_bytes:
                return Response("payload too large", status_code=413, media_type="text/plain")
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            if not chunk:
                continue
            total += len(chunk)
            if total > max_body_bytes:
                return Response("payload too large", status_code=413, media_type="text/plain")
            chunks.append(chunk)
        body = b"".join(chunks)
        headers = dict(request.headers)
        try:
            result = await run_in_threadpool(inbox.handle, headers, body)
        except WebhookSignatureError as e:
            return Response(str(e), status_code=401, media_type="text/plain")
        except WebhookPayloadError as e:
            return Response(str(e), status_code=400, media_type="text/plain")
        return Response(json.dumps({"status": result.status, "eventId": result.event.eventId}),
                        status_code=result.http_status, media_type="application/json")

    return router
