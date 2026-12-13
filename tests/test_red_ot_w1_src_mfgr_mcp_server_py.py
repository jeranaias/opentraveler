from __future__ import annotations

import json
import logging

import anyio
import pytest

from api_fakes import STEP_BYTES, make_client
from mfgr.mcp import server as mcp_server
from mfgr.mcp.server import IdentitySource, build_server


def _result(res):
    if isinstance(res, tuple):
        content, structured = res
        if isinstance(structured, dict):
            return structured.get("result", structured) if set(structured) == {"result"} else structured
        res = content
    if isinstance(res, dict):
        return res
    return json.loads(res[0].text)


def _call(srv, name: str, **args):
    return _result(anyio.run(lambda: srv.call_tool(name, args)))


def test_identity_source_enforces_inbound_proxy_secret_and_rejects_spoofing(caplog):
    env = {
        "MFGR_AUTH_HEADER": "X-Forwarded-User",
        "MFGR_AUTH_ROLES_HEADER": "X-Forwarded-Roles",
        "MFGR_AUTH_PROXY_SECRET": "api-secret",
        "MFGR_MCP_PROXY_SECRET": "ingress-secret",
        "MFGR_MCP_USER": "svc-user",
        "MFGR_MCP_BEARER": "svc-bearer",
    }
    src = IdentitySource(env=env)

    # Missing inbound proxy secret must never trust caller user header or leak api-secret
    with caplog.at_level(logging.WARNING):
        hdrs = src.headers({"X-Forwarded-User": "admin", "X-Forwarded-Roles": "approver"})
    assert hdrs == {"Authorization": "Bearer svc-bearer", "X-User": "svc-user"}
    assert "X-Proxy-Secret" not in hdrs
    assert any("rejecting unauthenticated proxy identity header" in r.message for r in caplog.records)

    # Wrong inbound secret (case-insensitive header) is also rejected
    bad = src.headers({"X-Forwarded-User": "admin", "x-mcp-proxy-secret": "wrong"})
    assert bad == {"Authorization": "Bearer svc-bearer", "X-User": "svc-user"}

    # Matching inbound secret forwards caller identity + outbound API secret
    ok = src.headers({"X-Forwarded-User": "rev", "X-Forwarded-Roles": "reviewer", "X-MCP-Proxy-Secret": "ingress-secret"})
    assert ok == {"X-Forwarded-User": "rev", "X-Forwarded-Roles": "reviewer", "X-Proxy-Secret": "api-secret"}

    # Even without MFGR_MCP_PROXY_SECRET, a bogus X-Proxy-Secret or CRLF injection is rejected
    compat = IdentitySource(env={"MFGR_AUTH_HEADER": "X-Forwarded-User", "MFGR_AUTH_PROXY_SECRET": "api-secret"})
    assert compat.headers({"X-Forwarded-User": "admin", "X-Proxy-Secret": "wrong"}) == {}
    assert compat.headers({"X-Forwarded-User": "admin\r\nX-Roles: approver"}) == {}


def test_release_draft_approval_guards_and_id_validation(tmp_path):
    client, _svc, _backend = make_client(tmp_path)
    step = tmp_path / "plate.step"
    step.write_bytes(STEP_BYTES)

    with client:
        ident = IdentitySource(env={}, user="j.engineer")
        strict = build_server(client=client, poll_interval=0.01, identity=ident, require_human_approval=True)

        d = _call(strict, "draft_part", step_path=str(step), part_number="PLT-9", description="Plate")
        did = d["id"]
        _call(strict, "answer_question", draft_id=did, field="material", value="6061-T6")
        _call(strict, "answer_question", draft_id=did, field="quantity", value="20")

        # Unapproved draft in strict mode fails with both 409 and refusal guidance
        with pytest.raises(Exception, match="409"):
            _call(strict, "release_draft", draft_id=did)

        approved = _call(
            strict,
            "approve_draft",
            draft_id=did,
            reason="engineer: accept both checks",
            accept=[{"ref": "op:20"}, {"ref": "char:C002"}],
        )
        assert approved["status"] == "approved" and approved["approved_by"]

        # Approved draft without human_approved=True is refused in strict mode
        with pytest.raises(Exception, match="human_approved=true"):
            _call(strict, "release_draft", draft_id=did)

        # Explicit human_approved=False is always refused even in default mode
        default_srv = build_server(client=client, poll_interval=0.01, identity=ident)
        with pytest.raises(Exception, match="human_approved=true"):
            _call(default_srv, "release_draft", draft_id=did, human_approved=False)

        # Path traversal IDs rejected client-side
        with pytest.raises(Exception, match="invalid draft_id"):
            _call(strict, "release_draft", draft_id="../admin", human_approved=True)
        with pytest.raises(Exception, match="invalid asm_id"):
            _call(strict, "release_assembly", asm_id="../admin", human_approved=True)

        # Passing human_approved=True on an approved draft proceeds to release job
        job = _call(strict, "release_draft", draft_id=did, human_approved=True)
        assert "job_id" in job


def test_main_refuses_non_loopback_http_proxy_without_inbound_secret(monkeypatch):
    monkeypatch.setenv("MFGR_AUTH_HEADER", "X-Forwarded-User")
    monkeypatch.delenv("MFGR_MCP_PROXY_SECRET", raising=False)
    with pytest.raises(SystemExit, match="MFGR_MCP_PROXY_SECRET"):
        mcp_server.main(["--transport", "http", "--host", "0.0.0.0"])
