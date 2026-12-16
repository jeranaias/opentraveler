"""Regression tests for OpenTraveler W2 findings in mfgr.mcp.server."""

from __future__ import annotations

import json
import anyio
import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from api_fakes import STEP_BYTES
from mfgr.mcp import server as mcp_srv
from mfgr.mcp.server import IdentitySource, _check, _summary, build_server


def _call(mcp, name: str, **args):
    res = anyio.run(lambda: mcp.call_tool(name, args))
    if isinstance(res, tuple):
        content, structured = res
        if isinstance(structured, dict):
            return structured.get("result", structured) if set(structured) == {"result"} else structured
        res = content
    if isinstance(res, dict):
        return res
    out = [json.loads(b.text) for b in res]
    return out[0] if len(out) == 1 and isinstance(out[0], dict) else out


def test_check_and_summary_resilience():
    """REM-OT-1448: _check tolerates non-dict JSON errors and invalid 200 bodies; _summary handles sparse payloads."""
    r_list_err = httpx.Response(400, json=["bad", "request"])
    with pytest.raises(ToolError, match="HTTP 400"):
        _check(r_list_err)

    r_bad_ok = httpx.Response(200, content=b"not-json")
    with pytest.raises(ToolError, match="invalid JSON"):
        _check(r_bad_ok)

    sparse = _summary({"id": "d1", "routing": {}, "geometry": {"huge": [1, 2, 3]}})
    assert sparse["id"] == "d1" and sparse["operations"] == []
    no_routing = _summary({"id": "d1", "status": "queued", "geometry": {"huge": [1, 2]}})
    assert "geometry" not in no_routing


def test_upload_confinement_symlinks_extensions_and_id_validation(tmp_path):
    """REM-OT-1449 & REM-OT-1450: rejects symlinks, wrong extensions, root escapes, and traversal IDs across all tools."""
    root = tmp_path / "uploads"
    root.mkdir()
    outside = tmp_path / "outside.step"
    outside.write_bytes(STEP_BYTES)
    symlink = root / "link.step"
    try:
        symlink.symlink_to(outside)
    except OSError:
        symlink = None
    bad_ext = root / "secret.env"
    bad_ext.write_text("SECRET=1", encoding="utf-8")
    good_step = root / "ok.step"
    good_step.write_bytes(STEP_BYTES)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/parts":
            return httpx.Response(202, json={"draft_id": "d_1"})
        if req.url.path == "/parts/d_1":
            return httpx.Response(200, json={"state": "done"})
        return httpx.Response(200, json={"id": "d_1", "status": "drafted", "part": {}})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test")
    mcp = build_server(client=client, identity=IdentitySource(env={}, user="j.engineer"),
                       poll_interval=0.0, upload_root=root)

    # Disallowed paths & extensions
    with pytest.raises(Exception, match="outside allowed upload root"):
        _call(mcp, "draft_part", step_path=str(outside))
    with pytest.raises(Exception, match="unsupported file type"):
        _call(mcp, "draft_part", step_path=str(bad_ext))
    if symlink is not None:
        with pytest.raises(Exception, match="symbolic link"):
            _call(mcp, "draft_part", step_path=str(symlink))

    # poll_interval clamped safely and valid draft_part completes
    out = _call(mcp, "draft_part", step_path=str(good_step), wait_seconds=1.0)
    assert out["id"] == "d_1"

    # ID validation on all draft/assembly/job endpoints
    for tool_name, kw in (
        ("get_draft", {"draft_id": "../admin"}),
        ("list_flags", {"draft_id": "d%2f1"}),
        ("answer_question", {"draft_id": "d?x=1", "field": "material", "value": "6061"}),
        ("approve_draft", {"draft_id": "d#frag"}),
        ("release_status", {"job_id": "j/../k"}),
        ("get_assembly", {"asm_id": "asm 1"}),
        ("propose_sequence", {"asm_id": "../bad", "sequence_path": str(good_step), "reason": "r"}),
        ("list_open_questions", {"asm_id": "asm;drop"}),
    ):
        with pytest.raises(Exception, match="invalid"):
            _call(mcp, tool_name, **kw)


def test_release_checks_approval_void_and_main_closes_client(monkeypatch):
    """REM-OT-1451, REM-OT-1452, REM-OT-1453: void/invalid assembly approval refused; main closes owned client."""
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/assemblies/asm_void":
            return httpx.Response(200, json={"id": "asm_void", "status": "approved",
                                              "approved_by": "alice", "approval_valid": False})
        if req.url.path == "/drafts/d_void":
            return httpx.Response(200, json={"id": "d_void", "status": "approved",
                                              "approved_by": "alice", "approval_void": {"reason": "changed"}})
        return httpx.Response(404, json={"detail": "nope"})

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test")
    mcp = build_server(client=client, identity=IdentitySource(env={}, user="alice"))
    with pytest.raises(Exception, match="refused"):
        _call(mcp, "release_assembly", asm_id="asm_void", human_approved=True)
    with pytest.raises(Exception, match="refused"):
        _call(mcp, "release_draft", draft_id="d_void", human_approved=True)

    closed = []

    class _FakeServer:
        _mfgr_owned_client = type("Owned", (), {"close": lambda self: closed.append(True)})()

        def run(self, **_kw):
            raise RuntimeError("stop run")

    monkeypatch.setattr(mcp_srv, "build_server", lambda **_kw: _FakeServer())
    with pytest.raises(RuntimeError, match="stop run"):
        mcp_srv.main(["--transport", "stdio"])
    assert closed == [True]
