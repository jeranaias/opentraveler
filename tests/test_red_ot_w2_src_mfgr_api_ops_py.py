"""Regression tests for OpenTraveler W2 findings in mfgr.api.ops."""

from __future__ import annotations

from api_fakes import make_client, upload
from mfgr.api.carbon import CarbonConfig
from mfgr.api.ops import MAX_TOOL_PAGES, _approval_before, _redact, _shop_state, carbon_tools, record_refusal


def test_record_refusal_survives_broken_actor_stamp_and_carbon_target(tmp_path):
    """REM-OT-0099: record_refusal handles failing actor.stamp() and carbon.target() without losing the refusal."""
    client, svc, _ = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, part_number="OPS-REF")

        class BadCarbon:
            def target(self):
                raise RuntimeError("target broken")

        svc.carbon = BadCarbon()
        record_refusal(svc, did, "j.engineer", "not approved yet")
        record_refusal(svc, "missing_draft_id", "j.engineer", "ignored")
        trail = svc.store.audit_trail(did)
        refusals = [a for a in trail if a["action"] == "release_refused"]
        assert len(refusals) == 1 and refusals[0]["reason"] == "not approved yet"


def test_approval_before_handles_unsorted_tz_formats_and_void():
    """REM-OT-0100: _approval_before sorts out-of-order trails, normalizes Z vs +00:00, and clears on approval_void."""
    trail = [
        {"at": "2026-01-01T10:05:00Z", "action": "sign", "new": "sha_1"},
        {"at": "2026-01-01T10:05:00+00:00", "action": "approve", "actor": "alice"},
        {"at": "2026-01-01T10:10:00Z", "action": "approval_void"},
    ]
    before_void = _approval_before(trail, "2026-01-01T10:06:00Z")
    assert before_void["approved_by"] == "alice"
    assert before_void["content_sha256"] == "sha_1"
    after_void = _approval_before(trail, "2026-01-01T10:15:00Z")
    assert after_void == {}


def test_releases_pagination_and_lazy_audit_trail(tmp_path, monkeypatch):
    """REM-OT-0101: /releases supports limit/cursor pagination and only hydrates audit_trail for page items."""
    client, svc, _ = make_client(tmp_path)
    with client:
        for i in range(4):
            did = upload(client, tmp_path, part_number=f"OPS-REL-{i}")
            record_refusal(svc, did, "j.engineer", f"refusal {i}")

        trail_calls = []
        orig_trail = svc.store.audit_trail

        def tracked_trail(draft_id):
            trail_calls.append(draft_id)
            return orig_trail(draft_id)

        monkeypatch.setattr(svc.store, "audit_trail", tracked_trail)
        r1 = client.get("/releases", params={"limit": 2}, headers={"X-User": "j.engineer"})
        assert r1.status_code == 200
        body1 = r1.json()
        assert len(body1["releases"]) == 2
        assert body1["total"] == 4 and body1["next_cursor"]
        assert len(trail_calls) <= 2

        r2 = client.get("/releases", params={"limit": 2, "cursor": body1["next_cursor"]},
                        headers={"X-User": "j.engineer"})
        assert r2.status_code == 200
        assert len(r2.json()["releases"]) == 2
        assert r2.json()["next_cursor"] is None
        assert client.get("/releases", params={"cursor": "not-valid"}, headers={"X-User": "j.engineer"}).status_code == 422


def test_shop_state_checks_audit_even_with_custom_shop_loader(tmp_path, monkeypatch):
    """REM-OT-0102: _shop_state checks SHOP_ID audit trail even when stages.shop is a custom callable."""
    from mfgr.routing.shop import demo_shop

    monkeypatch.delenv("MFGR_SHOP_CONFIG", raising=False)
    client, svc, _ = make_client(tmp_path)
    with client:
        shop_cfg = demo_shop()
        svc.stages = svc.stages.with_(shop=lambda: shop_cfg)
        assert _shop_state(svc)["configured"] is False
        svc.store.audit("shop", "alice", "shop_edit", "general", {}, {})
        assert _shop_state(svc)["configured"] is True


def test_redact_and_carbon_tools_pagination_cap():
    """REM-OT-0103 & REM-OT-0104: _redact strips encoded secrets/tokens and carbon_tools stops on stalled pages."""
    cfg = CarbonConfig(backend="http", api_url="https://user:pass%21@carbon.local/api",
                       api_key="crbn_secret_token_99", db_url="postgresql://admin:s3cr3t@db.local:5432/prod")
    msg = "Authorization: Bearer tok123 failed at https://user:pass%21@carbon.local/api?token=abc password=s3cr3t key=crbn_secret_token_99"
    red = _redact(msg, cfg)
    assert "s3cr3t" not in red and "pass!" not in red and "tok123" not in red and "crbn_secret_token_99" not in red

    calls = 0

    class StalledBackend:
        def call(self, _ep, _args):
            nonlocal calls
            calls += 1
            return [{"readableId": f"T-{i}", "readableIdWithRevision": f"T-{i}", "active": True} for i in range(100)]

    tools = carbon_tools(StalledBackend())
    assert tools is not None and len(tools) == 100
    assert calls == 2  # detected identical page on second call, did not spin forever
    assert MAX_TOOL_PAGES == 200
