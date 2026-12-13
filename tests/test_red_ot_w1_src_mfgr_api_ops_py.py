"""REM-OT-0097: Admin/settings routes lack role gates — any authenticated reviewer
can probe Carbon, read mapping, instance details, and the approver roster.

The four settings routes (GET /settings/connection, POST /settings/connection/test,
POST /settings/connection/mapping, GET /settings/people) are mounted on the ops
router which only requires ``current_identity`` (any authenticated user).  They
should require the APPROVER role so that a plain reviewer cannot:

* discover the Carbon backend, instance URL, and whether secrets are set;
* trigger a live round-trip probe against Carbon;
* read the full work-center / material / tool mapping;
* enumerate the approver roster and every name seen in the audit trail.

These tests assert the expected safe behaviour (403 for reviewers) and therefore
FAIL on the current buggy code and PASS once the fix is applied.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from mfgr.api import auth
from mfgr.api.auth import APPROVER, REVIEWER, Identity
from mfgr.api.ops import ops_router


# ------------------------------------------------------------------ helpers

def _reviewer_identity() -> Identity:
    return Identity(user="reviewer-alice", roles=frozenset({REVIEWER}), mode="proxy")


def _approver_identity() -> Identity:
    return Identity(user="approver-bob", roles=frozenset({REVIEWER, APPROVER}), mode="proxy")


def _build_app(identity: Identity) -> FastAPI:
    """Minimal FastAPI app with the ops router and a fixed identity."""
    app = FastAPI()

    # Override the identity dependency so every request sees *identity*.
    app.dependency_overrides[auth.current_identity] = lambda: identity

    # A lightweight service stand-in: ops_router only calls svc methods inside
    # route bodies, so we provide just enough surface for the routes to reach
    # the role-check (or lack thereof) without crashing before that point.
    class _FakeCarbon:
        backend = "mock"
        api_key = ""
        db_url = ""
        api_url = ""
        def instance(self): return "mock"
        def web_url(self): return "http://localhost"
        def target(self): return {"backend": "mock"}

    class _FakeStore:
        def list_jobs(self): return []
        def audit_rows(self, actions): return []
        def actors(self): return []
        def get_draft(self, draft_id): raise KeyError(draft_id)
        def draft_meta(self, draft_id): raise KeyError(draft_id)
        def audit_trail(self, draft_id): return []

    class _FakeStages:
        def shop(self):
            from mfgr.model import ShopConfig
            return ShopConfig(name="test", work_centers=[], materials=[])

    class _FakeService:
        carbon = _FakeCarbon()
        store = _FakeStore()
        stages = _FakeStages()
        shop_file = None
        def backend_factory(self, cfg): raise RuntimeError("no backend")

    svc = _FakeService()
    app.include_router(ops_router(svc))
    return app


# ------------------------------------------------------------------ tests

class TestSettingsRoutesRequireApprover:
    """The four settings routes must reject a reviewer with 403."""

    @pytest.fixture()
    def reviewer_client(self):
        app = _build_app(_reviewer_identity())
        return TestClient(app, raise_server_exceptions=False)

    @pytest.fixture()
    def approver_client(self):
        app = _build_app(_approver_identity())
        return TestClient(app, raise_server_exceptions=False)

    # --- GET /settings/connection ---

    def test_reviewer_cannot_read_connection_status(self, reviewer_client):
        """A reviewer must NOT be able to read the Carbon connection status."""
        resp = reviewer_client.get("/settings/connection")
        assert resp.status_code == 403, (
            f"Expected 403 for reviewer on GET /settings/connection, "
            f"got {resp.status_code} — settings routes lack an APPROVER gate"
        )

    def test_approver_can_read_connection_status(self, approver_client):
        """An approver should still be able to read the connection status (200)."""
        resp = approver_client.get("/settings/connection")
        assert resp.status_code == 200, (
            f"Approver should get 200 on GET /settings/connection, got {resp.status_code}"
        )

    # --- POST /settings/connection/test ---

    def test_reviewer_cannot_probe_carbon(self, reviewer_client):
        """A reviewer must NOT be able to trigger a live Carbon connection test."""
        resp = reviewer_client.post("/settings/connection/test")
        assert resp.status_code == 403, (
            f"Expected 403 for reviewer on POST /settings/connection/test, "
            f"got {resp.status_code} — settings routes lack an APPROVER gate"
        )

    def test_approver_can_probe_carbon(self, approver_client):
        """An approver should be able to run the connection test (200)."""
        resp = approver_client.post("/settings/connection/test")
        assert resp.status_code == 200, (
            f"Approver should get 200 on POST /settings/connection/test, got {resp.status_code}"
        )

    # --- POST /settings/connection/mapping ---

    def test_reviewer_cannot_read_mapping(self, reviewer_client):
        """A reviewer must NOT be able to read the full shop-to-Carbon mapping."""
        resp = reviewer_client.post("/settings/connection/mapping")
        assert resp.status_code == 403, (
            f"Expected 403 for reviewer on POST /settings/connection/mapping, "
            f"got {resp.status_code} — settings routes lack an APPROVER gate"
        )

    def test_approver_can_read_mapping(self, approver_client):
        """An approver should be able to check the mapping (200)."""
        resp = approver_client.post("/settings/connection/mapping")
        assert resp.status_code == 200, (
            f"Approver should get 200 on POST /settings/connection/mapping, got {resp.status_code}"
        )

    # --- GET /settings/people ---

    def test_reviewer_cannot_read_approver_roster(self, reviewer_client):
        """A reviewer must NOT be able to enumerate the approver roster and audit actors."""
        resp = reviewer_client.get("/settings/people")
        assert resp.status_code == 403, (
            f"Expected 403 for reviewer on GET /settings/people, "
            f"got {resp.status_code} — settings routes lack an APPROVER gate"
        )

    def test_approver_can_read_people(self, approver_client):
        """An approver should be able to see the people/roles view (200)."""
        resp = approver_client.get("/settings/people")
        assert resp.status_code == 200, (
            f"Approver should get 200 on GET /settings/people, got {resp.status_code}"
        )

    # --- Unauthenticated user is still rejected ---

    def test_unauthenticated_user_cannot_read_settings(self):
        """A user with no roles at all must be rejected on settings routes."""
        anon = Identity(user=None, roles=frozenset(), mode="proxy")
        app = _build_app(anon)
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.get("/settings/connection")
        assert resp.status_code in (401, 403), (
            f"Unauthenticated user should get 401 or 403, got {resp.status_code}"
        )
