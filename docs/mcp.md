# MCP server

`mfgr.mcp.server` exposes the review API to an MCP client (Claude Desktop, Claude
Code or any other). It talks to the REST API over HTTP, so start the API first
(see [QUICKSTART](QUICKSTART.md)) and point the server at it with `MFGR_API_URL`
(default `http://localhost:8000`).

## Tools

| Tool | What it does |
|---|---|
| `draft_part(step_path, part_number?, revision?, description?, material?, quantity?, finish?)` | Uploads a local STEP file, waits for the draft, returns its summary and flags |
| `get_draft(draft_id, full?)` | Status, operations with times, characteristics, drawing state, flags |
| `list_flags(draft_id)` | What needs the engineer: open questions and every line not marked ready, with reasons |
| `whoami()` | The identity the API sees for this session, its roles and the auth mode |
| `answer_question(draft_id, field, value)` | Passes on an answer (material, quantity, finish, description, revision) and re-drafts; the engineer's edits are kept |
| `approve_draft(draft_id, accept?, reason?)` | Approves as the session's identity; `accept` items are `{ref, reason, confirm}` |
| `release_draft(draft_id)` | Queues the release of an approved draft into Carbon; returns a job id |
| `release_status(job_id)` | Release job state and the Carbon result |

No tool takes a person's name. The MCP server acts as the same identity the
API uses for the review UI, and the API checks the same roles: approval and
release need the approver role, so an assistant working for a reviewer cannot
approve. `approve_draft`'s description tells the model that the signed-in human
must have reviewed the draft and asked for approval, and that reasons are the
engineer's words. The API refuses approval while a line is flagged (unless
accepted with a reason; critical and print lines need their own confirmation),
a re-draft merge is open or a question is open, and refuses to release anything
that is not approved. Edits to lines are made by the engineer in the review UI.

### Identity

- **HTTP transport behind the sign-in proxy**: put the MCP endpoint behind the
  same proxy as the API. The server passes the proxy's identity headers
  (`MFGR_AUTH_HEADER`, `MFGR_AUTH_ROLES_HEADER`) on to the API, adding
  `X-Proxy-Secret` from `MFGR_AUTH_PROXY_SECRET` when set.
- **stdio, local mode**: set `MFGR_MCP_USER` (or `--user`); it is sent as
  `X-User`, which the API honours only in local mode.
- **stdio against a proxied API**: point `MFGR_API_URL` at the proxy and set
  `MFGR_MCP_BEARER` to a token the proxy accepts for you.

## Claude Code

```sh
claude mcp add opentraveler --env MFGR_API_URL=http://localhost:8000 --env MFGR_MCP_USER=j.smith \
  -- uv run --directory /path/to/opentraveler python -m mfgr.mcp.server
```

Or over HTTP, with the server running (`uv run python -m mfgr.mcp.server --transport http --port 8765`):

```sh
claude mcp add --transport http opentraveler http://127.0.0.1:8765/mcp
```

## Claude Desktop

Add to `claude_desktop_config.json` (Settings, Developer, Edit Config):

```json
{
  "mcpServers": {
    "opentraveler": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/opentraveler", "python", "-m", "mfgr.mcp.server"],
      "env": { "MFGR_API_URL": "http://localhost:8000", "MFGR_MCP_USER": "j.smith" }
    }
  }
}
```

Restart Claude Desktop; the tools appear under the plug icon.

## Options

```
python -m mfgr.mcp.server [--transport stdio|http] [--api-url URL] [--host 127.0.0.1] [--port 8765]
```

`MFGR_API_URL`, `MFGR_MCP_HOST` and `MFGR_MCP_PORT` set the same values from the
environment. The HTTP transport serves streamable HTTP at `/mcp`; keep it on
localhost, or behind the same sign-in proxy as the API.
