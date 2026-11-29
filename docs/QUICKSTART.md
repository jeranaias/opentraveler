# Quickstart

STEP in, drafted routing with times, inspection plan and drawing out. An engineer
reviews, edits and approves; Release writes the approved draft into Carbon ERP.
Nothing is released without a named approval.

Status: the steps below work on `main` today. Drawing sheets are generated for every
draft; two sample sheets pass the drawing checker so far, the rest are in progress
(ETA 29 Nov to the week of 30 Nov). The Decisions page, shop settings and the Carbon
floor pack land in v0.1 on Sun 29 Nov 2026. Dates and the live tracker:
[milestones](https://github.com/jeranaias/opentraveler/milestones).

## Run it (Docker, one command)

```sh
docker compose up --build
```

Open http://localhost:8000. The review UI is served at `/` when it is built into
the image, the API at `/` and `/api`, and the OpenAPI docs at `/docs`. Data
(SQLite database, uploads, generated files) lives in the `opentraveler-data` volume.

By default releases go to the in-process mock Carbon. To write into a real
Carbon, set the backend in the environment or in a `.env` file next to
`docker-compose.yml`:

| Variable | Meaning |
|---|---|
| `CARBON_BACKEND` | `mock` (default), `http` (official Carbon API) or `db` (direct Postgres, self-hosted test instance only) |
| `CARBON_API_URL` | Carbon API base URL (`http`) |
| `CARBON_API_KEY` | Carbon API key, `crbn_...` (`http`) |
| `CARBON_DB_URL` | Postgres DSN (`db`) |
| `MFGR_SHOP_CONFIG` | Path to a ShopConfig JSON (work centers, rates, materials); default is the demo shop |
| `MFGR_DATA_DIR` | Where the database and files go (`/data` in the container) |
| `MFGR_MAX_UPLOAD_MB` | Upload limit, default 200 |
| `MFGR_CARBON_MAPPING` | Path to the Carbon mapping JSON: which existing work centers, processes, location and materials a release uses ([carbon.md](carbon.md)) |
| `MFGR_HISTORY_FILE` | Path to the shop history JSONL that calibrates times ([calibration-from-review.md](calibration-from-review.md)); `MFGR_HISTORY_EDITS=1` also uses engineer edits |
| `MFGR_GEOMETRY_TIMEOUT_S`, `MFGR_GEOMETRY_MEM_MB`, `MFGR_GEOMETRY_MAX_BYTES` | Limits on reading one STEP file: 120 s, 8192 MB, 200 MB by default |

The compose file passes only the four `CARBON_*` variables, `MFGR_SHOP_CONFIG`
and `MFGR_MAX_UPLOAD_MB` into the container (the image sets `MFGR_DATA_DIR`). To
use the others, or the identity variables below, add them under
`services.api.environment` in `docker-compose.yml`. Paths are inside the
container, so put the files in the `mfgr-data` volume (`/data/...`).

```sh
CARBON_BACKEND=http CARBON_API_URL=<your Carbon URL> CARBON_API_KEY=<your crbn_ key> docker compose up
```

`docker compose --profile mcp up` also starts the MCP server on
http://localhost:8765/mcp (see [mcp.md](mcp.md)).

## Run it (local, for development)

To run the review UI with built-in sample data, without connecting to the
API or Carbon ERP, use mock mode:

```sh
cd web
npm install
npm run dev:mock
```

Mock mode (`VITE_MOCK=1`) uses the built-in sample data in the review UI.
It is intended for front-end development and review. It does not connect to
the backend API or release data to Carbon ERP.

On Windows, the `VITE_MOCK=1` syntax shown in the package script uses
POSIX-style environment variable assignment. If you need to set the
variable manually in PowerShell, use:

```powershell
$env:VITE_MOCK="1"
npm run dev
```

In Command Prompt (CMD), use:

```cmd
set VITE_MOCK=1 && npm run dev
```

To run the API locally:

```sh
uv sync
uv run uvicorn mfgr.api.app:app --reload --port 8000
# UI: (cd web && npm install && npm run build)  -> served from web/dist
```

## The flow over HTTP

```sh
# 1. upload a STEP file; drafting runs in the background
curl -F file=@bracket.step -F part_number=BRK-100 -F revision=A localhost:8000/parts
#  -> {"draft_id": "3f2a...", "state": "pending"}
# with the print's requirements: a meta.json (the examples/hero/*.meta.json schema)
# and/or rows and notes. Characteristics that match a requirement take its limits
# instead of a default tolerance to confirm.
curl -F file=@bracket.step -F meta=@bracket.meta.json localhost:8000/parts
curl -F file=@bracket.step -F part_number=BRK-100 -F finish='Clear anodize'   -F 'requirements=[{"feature":"Bearing seat dia","nominal":47,"plus":0.025,"minus":0,"critical":true,"note":"H7"}]'   -F 'notes=Datum A = bearing seat bore' localhost:8000/parts

# 2. poll until drafted (202 while drafting), then see what needs the engineer
curl localhost:8000/drafts/3f2a...
curl localhost:8000/drafts/3f2a.../flags

# 3. answer questions (re-drafts routing, inspection and drawing)
curl -X POST localhost:8000/drafts/3f2a.../answers -H 'X-User: j.smith' \
  -H 'content-type: application/json' -d '{"answers": {"material": "6061-T6", "quantity": 25}}'

# 4. edit or confirm lines; an edited line becomes ready ("engineer confirmed")
curl -X PATCH localhost:8000/drafts/3f2a.../routing/operations/20 -H 'X-User: j.smith' \
  -H 'content-type: application/json' -d '{"setup_min": 60}'
curl -X PATCH localhost:8000/drafts/3f2a.../inspection/C002 -H 'X-User: j.smith' \
  -H 'content-type: application/json' -d '{"reason": "checked against print rev B"}'   # confirm unchanged

# 5. approve (refused while a line is flagged, unless accepted with a reason;
#    critical lines and the drawing need their own confirmation)
curl -X POST localhost:8000/drafts/3f2a.../approve -H 'X-User: j.smith' -H 'content-type: application/json' \
  -d '{"reason": "first article will verify", "accept": ["op:30",
       {"ref": "char:C007", "confirm": true, "reason": "bore checked with the customer"}]}'

# 6. release (approved drafts only, approver role) and follow the job
curl -X POST localhost:8000/drafts/3f2a.../release -H 'X-User: j.smith' -H 'content-type: application/json' -d '{}'
curl localhost:8000/jobs/job_...
```

The upload takes no print tolerances, datums or notes yet. Without them every
characteristic starts at the general tolerance and is flagged for the engineer
to set from the print (step 4). The review UI's upload form also has no finish
field; answer it as a question or send `finish` over the API.

## API

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | Also shows which Carbon backend and auth mode are configured. Needs no identity |
| GET | `/me` | The acting identity: `user`, `roles`, `mode` (`local` or `proxy`) and, in local mode, a label saying there is no sign-in |
| POST | `/parts` | multipart: `file` (.step/.stp), `part_number`, `revision`, `description`, `material`, `quantity`, `finish`, `user`; optional print requirements: `meta` (a meta.json file), `requirements` (JSON rows: feature, nominal, plus, minus, critical, note), `notes` (JSON list or one per line; datums as `Datum A = ...`). Form fields win over the meta file. Returns `draft_id`; 202 |
| GET | `/parts/{id}` | Drafting state: pending, running, done, failed (+ error) |
| GET | `/drafts` | `{"drafts": [...], "pending": [...]}` |
| GET | `/drafts/{id}` | The Draft plus `flags`, `lineage` (revision, parent, superseded_by), `approval` and open re-draft `merges`. 202 `{state}` while drafting |
| GET | `/drafts/{id}/flags` | Open questions and lines not ready, with reasons and refs (`question:<n>`, `op:<seq>`, `char:<id>`, `drawing`). `confirm_each` marks lines that need their own confirmation; `merge` lists re-draft conflicts (then `acceptable` is false) |
| GET | `/drafts/{id}/audit` | The append-only audit trail |
| PATCH | `/drafts/{id}/routing/operations/{seq}` | Editable: work_center_id, process_id, description, setup_min, run_min_per_part, machine_min_per_part, feature_ids, inspection_characteristic_ids. Optional `reason`; required when nothing changes (confirm unchanged). Sending a merged field keeps that value and resolves the merge |
| PATCH | `/drafts/{id}/inspection/{char_id}` | Editable: feature_id, description, nominal, plus, minus, unit, gauge, sampling, operation_seq, critical. Same `reason` and merge rules. The drawing is regenerated |
| POST | `/drafts/{id}/answers` | `{"answers": {"material"\|"quantity"\|"finish"\|"description"\|"revision": value}}` |
| POST | `/drafts/{id}/approve` | Approver role. `{"accept": [ref \| {"ref", "reason", "confirm"}], "reason"}`; 409 with the open flags, 422 with `missing_reason` / `needs_confirmation` |
| POST | `/drafts/{id}/release` | Approver role; approved drafts only; 202 with `job_id` |
| GET | `/jobs/{id}` | queued, running, done, failed, with the Carbon ReleaseResult |
| GET | `/files/{draft_id}/{name}` | `glb`, `svg`, `pdf`, `dxf` (or the file name), and the stage JSON files |

Every route is also served under `/api`.

## Review rules

- Every change records who, how they were identified (mode and roles), when,
  the field, the old and the new value, and the reason, in an append-only audit
  table (the database rejects UPDATE and DELETE on it).
- Confirming a line unchanged needs a reason. Accepting a flagged line as drafted
  at approval needs a reason; ordinary lines may share one. Critical
  characteristics, print-required lines and the drawing each need
  `"confirm": true` and their own reason.
- Approval is signed with the approver, a timestamp and a SHA-256 of the approved
  content. A change after approval revokes it; release checks the hash.
- The approver owns the approved content. `ready` means every automated check
  passed, not that the line is right.
- A released draft is frozen. Editing it creates a new revision (`<id>-r2`, ...)
  and the old one points to it in `lineage.superseded_by`.
- Answering a question re-drafts routing, inspection and drawing from the
  stored geometry. Values the engineer edited are kept. If the re-draft changed
  an edited value, the line is flagged with a merge (`before`, `engineer`,
  `redrafted`) until the engineer keeps one value; merges cannot be accepted at
  approval. Lines that were only confirmed take the re-draft, and lose the
  confirmation if any of their values changed.

## Identity and roles

Two modes, set by environment (details in `src/mfgr/api/auth.py`):

- **Local mode** (default, `MFGR_AUTH_HEADER` unset): one person on their own
  machine, no sign-in. The acting name is the `X-User` header or the `user`
  field, and that person holds every role. `/me` and the review UI say so, and
  every audit row records `mode: local`.
- **Proxy mode** (`MFGR_AUTH_HEADER=X-Forwarded-User`, or whatever your proxy
  sets): a reverse proxy signs people in and sets that header. The API ignores
  `X-User` and body `user` fields, and answers 401 without the header. The
  proxy must strip the header from client requests; set
  `MFGR_AUTH_PROXY_SECRET` and have the proxy send it as `X-Proxy-Secret` so a
  client that reaches the API directly cannot claim an identity.

Roles: `reviewer` edits, confirms, answers and uploads; `approver` also
approves and releases. In proxy mode they come from a group header
(`MFGR_AUTH_ROLES_HEADER`, group names `MFGR_ROLE_REVIEWER_GROUP` /
`MFGR_ROLE_APPROVER_GROUP`), or a static map
`MFGR_AUTH_ROLES="ann=approver,bo=reviewer"` (or a JSON file path). Without
either, signed-in users are reviewers only.

`MFGR_INDEPENDENT_APPROVAL=1` (off by default) refuses approval, with a 409, by
anyone who edited, confirmed or answered in the revision being approved; see
[on-prem-itar.md](on-prem-itar.md).
