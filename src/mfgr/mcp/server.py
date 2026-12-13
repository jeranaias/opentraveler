"""MCP server for OpenTraveler. It wraps the REST API; it never touches the database.

    python -m mfgr.mcp.server                       # stdio (Claude Desktop / Claude Code)
    python -m mfgr.mcp.server --transport http      # streamable HTTP on :8765/mcp

The API base URL comes from ``--api-url`` or ``MFGR_API_URL`` (default
http://localhost:8000).

Identity. The tools never take a person's name. Every call carries the same
identity the API uses for the review UI (see :mod:`mfgr.api.auth`):

- HTTP transport behind the sign-in proxy: the identity headers the proxy set on
  the MCP request (``MFGR_AUTH_HEADER``, ``MFGR_AUTH_ROLES_HEADER``) are passed on
  to the API, with ``MFGR_AUTH_PROXY_SECRET`` when the API requires it.
- Otherwise the identity configured for this server process: ``MFGR_MCP_BEARER``
  (sent as ``Authorization: Bearer``, for an API reached through the proxy) and/or
  ``MFGR_MCP_USER`` (sent as ``X-User``; the API only honours it in local mode).

The API checks roles: approval and release need the approver role, so an
assistant acting for a reviewer cannot approve. ``whoami`` shows who the API sees.
"""

import argparse
import hmac
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError

log = logging.getLogger(__name__)

DEFAULT_API = "http://localhost:8000"

INSTRUCTIONS = (
    "OpenTraveler drafts a routing (operations with times), an inspection plan and a drawing from a "
    "STEP file, for an engineer to review. Flagged lines need the engineer. Never approve or release "
    "on your own initiative: approval must come from the signed-in human (see whoami) who has "
    "reviewed the draft and asked for it in this conversation, and every accepted flagged line "
    "needs that person's reason."
)


def _check(resp: httpx.Response) -> Any:
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text)
        except ValueError:
            detail = resp.text
        raise ToolError(f"HTTP {resp.status_code}: {detail}")
    return resp.json()


def _summary(d: dict) -> dict:
    """The parts of a draft an assistant needs, without the full geometry."""
    if "routing" not in d:  # still drafting, or failed
        return d
    return {
        "id": d["id"],
        "status": d["status"],
        "part": d["part"],
        "approved_by": d.get("approved_by"),
        "approved_at": d.get("approved_at"),
        "approval_void": d.get("approval_void"),
        "drawing_gate": d.get("drawing_gate"),
        "release_without_drawing": d.get("release_without_drawing", False),
        "questions": d["routing"]["questions"],
        "operations": [{"seq": o["seq"], "work_center_id": o["work_center_id"],
                        "description": o["description"], "setup_min": o["setup_min"],
                        "run_min_per_part": o["run_min_per_part"],
                        "machine_min_per_part": o["machine_min_per_part"],
                        "ready": o["confidence"]["ready"], "reasons": o["confidence"]["reasons"]}
                       for o in d["routing"]["operations"]],
        "characteristics": [{"id": c["id"], "description": c["description"], "nominal": c["nominal"],
                             "plus": c["plus"], "minus": c["minus"], "gauge": c["gauge"],
                             "critical": c.get("critical", False),
                             "ready": c["confidence"]["ready"], "reasons": c["confidence"]["reasons"]}
                            for c in d["inspection"]["characteristics"]],
        "drawing": {"ready": d["drawing"]["confidence"]["ready"],
                    "reasons": d["drawing"]["confidence"]["reasons"],
                    "files": {k: f"/files/{d['id']}/{k}" for k in ("svg", "pdf", "dxf", "glb")}},
        "flags": d.get("flags", []),
        "merges": d.get("merges", []),
        "lineage": d.get("lineage"),
    }


def _get_header(incoming: Any, name: str) -> str | None:
    if incoming is None or not name:
        return None
    val = incoming.get(name) if hasattr(incoming, "get") else None
    if val is None and isinstance(incoming, dict):
        lower = name.lower()
        for k, v in incoming.items():
            if isinstance(k, str) and k.lower() == lower:
                val = v
                break
    return None if val is None else str(val)


def _clean_header_value(val: str | None) -> str | None:
    if val is None:
        return None
    if "\r" in val or "\n" in val:
        return None
    stripped = val.strip()
    return stripped or None


def _validate_id(value: str, label: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned or "?" in cleaned or "#" in cleaned:
        raise ToolError(f"invalid {label}")
    return cleaned


class IdentitySource:
    """Headers that carry the acting person's identity to the API."""

    def __init__(
        self,
        env: dict | None = None,
        user: str | None = None,
        bearer: str | None = None,
        inbound_secret: str | None = None,
        require_inbound_secret: bool | None = None,
    ):
        e = os.environ if env is None else env
        self.header = (e.get("MFGR_AUTH_HEADER") or "").strip() or None
        self.roles_header = (e.get("MFGR_AUTH_ROLES_HEADER") or "").strip() or None
        self.secret = (e.get("MFGR_AUTH_PROXY_SECRET") or "").strip() or None
        self.inbound_secret = (
            inbound_secret if inbound_secret is not None else e.get("MFGR_MCP_PROXY_SECRET") or ""
        ).strip() or None
        self.require_inbound_secret = (
            bool(self.inbound_secret) if require_inbound_secret is None else bool(require_inbound_secret)
        )
        self.user = (user if user is not None else e.get("MFGR_MCP_USER") or "").strip() or None
        self.bearer = (bearer if bearer is not None else e.get("MFGR_MCP_BEARER") or "").strip() or None

    def headers(self, incoming: Any = None) -> dict[str, str]:
        """``incoming``: the HTTP headers of the MCP request, when there is one."""
        out: dict[str, str] = {}
        raw_user = _get_header(incoming, self.header) if (incoming is not None and self.header) else None
        clean_user = _clean_header_value(raw_user)
        if incoming is not None and self.header and clean_user is not None:
            supplied_secret = _clean_header_value(
                _get_header(incoming, "X-MCP-Proxy-Secret") or _get_header(incoming, "X-Proxy-Secret")
            )
            if self.require_inbound_secret or self.inbound_secret is not None:
                expected = self.inbound_secret
                if not expected or not supplied_secret or not hmac.compare_digest(supplied_secret, expected):
                    log.warning("rejecting unauthenticated proxy identity header %s on MCP request", self.header)
                    clean_user = None
            elif supplied_secret is not None:
                if not self.secret or not hmac.compare_digest(supplied_secret, self.secret):
                    log.warning("rejecting proxy identity header %s with invalid proxy secret", self.header)
                    clean_user = None
            if clean_user is not None:
                out[self.header] = clean_user
                if self.roles_header:
                    raw_roles = _get_header(incoming, self.roles_header)
                    if raw_roles is not None:
                        if "\r" in raw_roles or "\n" in raw_roles:
                            log.warning("rejecting proxy roles header %s containing newline characters", self.roles_header)
                            out.clear()
                            clean_user = None
                        else:
                            out[self.roles_header] = raw_roles
                if clean_user is not None:
                    if self.secret:
                        out["X-Proxy-Secret"] = self.secret
                    return out
        if self.bearer:
            out["Authorization"] = f"Bearer {self.bearer}"
        if self.user:
            out["X-User"] = self.user
        return out


def _incoming_headers(ctx: Context | None):
    """HTTP headers of the current MCP request (streamable HTTP), or None on stdio."""
    if ctx is None:
        return None
    try:
        req = getattr(ctx.request_context, "request", None)
    except (ValueError, LookupError, AttributeError):
        return None
    return getattr(req, "headers", None)


def build_server(
    client: httpx.Client | None = None,
    api_url: str | None = None,
    poll_interval: float = 1.0,
    identity: IdentitySource | None = None,
    require_human_approval: bool | None = None,
) -> FastMCP:
    api = client or httpx.Client(base_url=api_url or os.environ.get("MFGR_API_URL", DEFAULT_API),
                                 timeout=60.0)
    ident = identity or IdentitySource()
    require_approval = (
        (os.environ.get("MFGR_MCP_REQUIRE_HUMAN_APPROVAL", "").strip().lower() in ("1", "true", "yes"))
        if require_human_approval is None
        else bool(require_human_approval)
    )
    mcp = FastMCP("OpenTraveler", instructions=INSTRUCTIONS)

    def h(ctx: Context | None) -> dict[str, str]:
        return ident.headers(_incoming_headers(ctx))

    @mcp.tool()
    def whoami(ctx: Context = None) -> dict:
        """Who the API sees as acting for this conversation, their roles (reviewer, approver)
        and the auth mode. Approval and release need the approver role."""
        return _check(api.get("/me", headers=h(ctx)))

    @mcp.tool()
    def draft_part(step_path: str, part_number: str | None = None, revision: str = "A",
                   description: str = "", material: str | None = None, quantity: int | None = None,
                   finish: str | None = None, wait_seconds: float = 300, ctx: Context = None) -> dict:
        """Upload a local STEP file and draft its routing, inspection plan and drawing.
        Waits up to wait_seconds for the draft, then returns its summary and flags."""
        p = Path(step_path).expanduser()
        if not p.is_file():
            raise ToolError(f"no such file: {p}")
        data = {"part_number": part_number or p.stem, "revision": revision, "description": description}
        for k, v in (("material", material), ("quantity", quantity), ("finish", finish)):
            if v is not None:
                data[k] = str(v)
        hdr = h(ctx)
        with p.open("rb") as fh:
            sub = _check(api.post("/parts", data=data, headers=hdr,
                                  files={"file": (p.name, fh, "application/step")}))
        draft_id = sub["draft_id"]
        deadline = time.monotonic() + max(0.0, wait_seconds)
        while True:
            state = _check(api.get(f"/parts/{draft_id}", headers=hdr))
            if state["state"] == "done":
                return _summary(_check(api.get(f"/drafts/{draft_id}", headers=hdr)))
            if state["state"] == "failed":
                raise ToolError(f"drafting failed: {state.get('error')}")
            if time.monotonic() >= deadline:
                return {"id": draft_id, "state": state["state"],
                        "note": "still drafting; call get_draft later"}
            time.sleep(poll_interval)

    @mcp.tool()
    def get_draft(draft_id: str, full: bool = False, ctx: Context = None) -> dict:
        """A draft: status, operations with times, inspection characteristics, drawing state,
        flags and any re-draft merges. full=True returns the complete record including geometry."""
        d = _check(api.get(f"/drafts/{draft_id}", headers=h(ctx)))
        return d if full else _summary(d)

    @mcp.tool()
    def list_flags(draft_id: str, ctx: Context = None) -> dict:
        """What needs the engineer before approval: open questions, re-draft merges and every
        line not marked ready, with the reasons. Questions must be answered and merges resolved
        in the review UI. confirm_each=true marks critical or print lines that the approver
        can only accept with their own confirmation and reason."""
        return _check(api.get(f"/drafts/{draft_id}/flags", headers=h(ctx)))

    @mcp.tool()
    def answer_question(draft_id: str, field: str, value: str, ctx: Context = None) -> dict:
        """Pass on the signed-in engineer's answer to a draft question, then re-draft. field is
        one of material, quantity, finish, description, revision. The engineer's line edits are
        kept; where the re-draft changes an edited value the line is flagged with a merge.
        For an assembly (draft_id "asm_..."): field is the question id from list_open_questions
        and value is a JSON object; the answer is only PROPOSED (with your reason in
        value["reason"] if given). A person accepts or changes it in the review UI."""
        if draft_id.startswith("asm_"):
            return _asm_propose(draft_id, field, value, ctx)
        val: Any = value
        if field == "quantity":
            try:
                val = int(value)
            except ValueError:
                raise ToolError("quantity must be an integer") from None
        return _summary(_check(api.post(f"/drafts/{draft_id}/answers", headers=h(ctx),
                                        json={"answers": {field: val}})))

    @mcp.tool()
    def approve_draft(draft_id: str, accept: list[dict] | None = None, reason: str | None = None,
                      release_without_drawing: bool = False, ctx: Context = None) -> dict:
        """Approve a draft as the signed-in engineer (see whoami), signed with a timestamp.
        A HUMAN MUST CONFIRM: only call this when that engineer has reviewed the draft and
        explicitly told you, in this conversation, to approve it. Never approve on your own,
        and never invent reasons: use the engineer's words.
        accept lists flagged lines the engineer accepts as drafted, each
        {"ref": "op:<seq>" | "char:<id>" | "drawing", "reason": "...", "confirm": true|false}.
        Ordinary lines may share `reason`. Lines with confirm_each=true in list_flags (critical
        or print lines, the drawing) need confirm=true and their own reason. The API refuses
        approval while any other line is flagged, a merge is open or a question is open, and
        needs the approver role.
        The API also refuses while the drawing's own checks fail. When the checks pass but the
        sheet has not passed the checker gate, set release_without_drawing=true ONLY if the
        engineer explicitly chose to release without the drawing: the release then carries the
        STEP only and no drawing."""
        items = []
        for a in accept or []:
            if isinstance(a, str):
                items.append({"ref": a})
            elif isinstance(a, dict) and a.get("ref"):
                items.append({"ref": a["ref"], "reason": a.get("reason"), "confirm": bool(a.get("confirm"))})
            else:
                raise ToolError("accept items are {ref, reason, confirm}")
        return _summary(_check(api.post(f"/drafts/{draft_id}/approve", headers=h(ctx),
                                        json={"accept": items, "reason": reason,
                                              "without_drawing": bool(release_without_drawing)})))

    @mcp.tool()
    def release_draft(draft_id: str, human_approved: bool | None = None, ctx: Context = None) -> dict:
        """Release an APPROVED draft into Carbon ERP as the signed-in engineer. Only approved
        drafts are accepted and the approver role is needed; the engineer must have asked for
        the release (pass ``human_approved=true`` when prompted; ``false`` always refuses).
        Returns a job id for release_status."""
        draft_id = _validate_id(draft_id, "draft_id")
        if human_approved is False:
            raise ToolError("refused: release needs the engineer's explicit go-ahead (human_approved=true)")
        if require_approval and human_approved is not True:
            d = _check(api.get(f"/drafts/{draft_id}", headers=h(ctx)))
            if d.get("status") != "approved" or not d.get("approved_by"):
                raise ToolError(
                    f"409 refused: {draft_id} is {d.get('status')}; a person must approve it in the review UI"
                )
            raise ToolError("refused: release needs the engineer's explicit go-ahead (human_approved=true)")
        if human_approved is True:
            d = _check(api.get(f"/drafts/{draft_id}", headers=h(ctx)))
            if d.get("status") != "approved" or not d.get("approved_by"):
                raise ToolError(
                    f"409 refused: {draft_id} is {d.get('status')}; a person must approve it in the review UI"
                )
        return _check(api.post(f"/drafts/{draft_id}/release", headers=h(ctx), json={}))

    @mcp.tool()
    def release_status(job_id: str, ctx: Context = None) -> dict:
        """State of a release job (queued, running, done, failed) and the Carbon result."""
        return _check(api.get(f"/jobs/{job_id}", headers=h(ctx)))

    # ---------- assemblies ----------

    def _asm_summary(d: dict) -> dict:
        open_q = [q for q in d.get("questions", []) if q.get("status") != "answered"]
        return {"id": d["id"], "root": d["root"], "revision": d.get("revision"), "status": d["status"],
                "sequence_source": d.get("sequence_source"),
                "operations": [{"seq": o["seq"], "title": o["title"], "kind": o["kind"],
                                "work_center_id": o["work_center_id"], "partner": o.get("partner"),
                                "consumes": len(o["consumes"]), "fixtures": o.get("fixtures") or []}
                               for o in d.get("operations", [])],
                "open_questions": [{"id": q["id"], "text": q["text"], "status": q["status"]} for q in open_q],
                "failed_checks": [{"id": c["id"], "severity": c["severity"], "name": c["name"],
                                   "findings": c.get("findings", [])[:5]}
                                  for c in d.get("checks", []) if not c.get("ok")],
                "rollup": d.get("rollup")}

    def _asm_propose(asm_id: str, qid: str, value: str, ctx) -> dict:
        import json as _json

        try:
            val = _json.loads(value) if value.strip().startswith("{") else {"value": value}
        except ValueError:
            raise ToolError("value is a JSON object for assembly questions") from None
        reason = val.pop("reason", None) if isinstance(val, dict) else None
        return _asm_summary(_check(api.post(f"/assemblies/{asm_id}/questions/{qid}/propose", headers=h(ctx),
                                            json={"value": val, "reason": reason})))

    def _files(paths: list[str] | None, field: str) -> list:
        out = []
        for raw in paths or []:
            p = Path(raw).expanduser()
            if not p.is_file():
                raise ToolError(f"no such file: {p}")
            out.append((field, (p.name, p.read_bytes(), "application/octet-stream")))
        return out

    @mcp.tool()
    def draft_assembly(bom_path: str, sequence_path: str | None = None, step_path: str | None = None,
                       mesh_paths: list[str] | None = None, project: str | None = None,
                       declared_mass_kg: float | None = None, ctx: Context = None) -> dict:
        """Import an indented BOM (csv, xlsx or json; columns level/part number/qty/unit...) and
        draft the assembly: MBOM, assembly routing (bench, bond, cure, kit-out, test), kits,
        checks and questions. Optional: a build-sequence json (seeds the routing), an assembly
        STEP (placements) and item meshes (stl/glb named by part number)."""
        files = _files([bom_path], "bom") + _files([sequence_path] if sequence_path else [], "sequence") +             _files([step_path] if step_path else [], "step") + _files(mesh_paths, "meshes")
        data = {}
        if project:
            data["project"] = project
        if declared_mass_kg is not None:
            data["declared_mass_kg"] = str(declared_mass_kg)
        return _asm_summary(_check(api.post("/assemblies", headers=h(ctx), files=files, data=data)))

    @mcp.tool()
    def get_assembly(asm_id: str, full: bool = False, ctx: Context = None) -> dict:
        """An assembly: ops, open questions, failed checks and roll-ups (hours, cost, lead time,
        mass/CG). full=True returns the whole record (EBOM, MBOM, diff, kits)."""
        d = _check(api.get(f"/assemblies/{asm_id}", headers=h(ctx)))
        return d if full else _asm_summary(d)

    @mcp.tool()
    def propose_sequence(asm_id: str, sequence_path: str, reason: str, ctx: Context = None) -> dict:
        """Re-draft the assembly routing from a build-sequence json (steps of
        {title, kind, consumes:[{ref, qty}], fixtures, approach, cure_min, inspection}). This
        replaces the draft routing, which a person then reviews; it voids any approval."""
        p = Path(sequence_path).expanduser()
        if not p.is_file():
            raise ToolError(f"no such file: {p}")
        return _asm_summary(_check(api.post(f"/assemblies/{asm_id}/sequence", headers=h(ctx),
                                            files={"sequence": (p.name, p.read_bytes(), "application/json")},
                                            data={"reason": reason})))

    @mcp.tool()
    def list_open_questions(asm_id: str, ctx: Context = None) -> list:
        """Open assembly questions (id, text, hint, answer kind, options, any proposal). Propose an
        answer with answer_question(draft_id=asm_id, field=<question id>, value=<json>)."""
        return _check(api.get(f"/assemblies/{asm_id}/questions", headers=h(ctx)))

    @mcp.tool()
    def release_assembly(asm_id: str, human_approved: bool = False, ctx: Context = None) -> dict:
        """Release an APPROVED assembly to Carbon (MBOM as make methods with sub-components,
        ops, fixtures and consumables as items). REFUSED unless a person approved the assembly in
        the review UI AND the signed-in engineer asked you, in this conversation, to release it
        (human_approved=true). Returns a job id for release_status."""
        asm_id = _validate_id(asm_id, "asm_id")
        d = _check(api.get(f"/assemblies/{asm_id}", headers=h(ctx)))
        if d.get("status") != "approved" or not d.get("approved_by"):
            raise ToolError(f"refused: {asm_id} is {d.get('status')}; a person must approve it in the review UI")
        if not human_approved:
            raise ToolError("refused: release needs the engineer's explicit go-ahead (human_approved=true)")
        return _check(api.post(f"/assemblies/{asm_id}/release", headers=h(ctx), json={}))

    return mcp


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="OpenTraveler MCP server: the review API as MCP tools")
    ap.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    ap.add_argument("--api-url", default=os.environ.get("MFGR_API_URL", DEFAULT_API))
    ap.add_argument("--host", default=os.environ.get("MFGR_MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MFGR_MCP_PORT", "8765")))
    ap.add_argument("--user", default=None, help="identity for stdio in local mode (MFGR_MCP_USER)")
    args = ap.parse_args(argv)
    ident = IdentitySource(user=args.user)
    if args.transport != "stdio" and ident.header and not ident.inbound_secret:
        if args.host not in ("127.0.0.1", "::1", "localhost"):
            raise SystemExit(
                "refusing non-loopback HTTP MCP server with MFGR_AUTH_HEADER without MFGR_MCP_PROXY_SECRET"
            )
        log.warning("HTTP MCP transport enabled with MFGR_AUTH_HEADER but MFGR_MCP_PROXY_SECRET is unset")
    server = build_server(api_url=args.api_url, identity=ident)
    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.settings.host = args.host
        server.settings.port = args.port
        server.run(transport="streamable-http")


if __name__ == "__main__":
    main()
