# Quickstart

OpenTraveler drafts part routings, inspection plans, ballooned 2D drawings, and collision-checked assembly build packages from CAD and BOMs. Engineers organize work across multiple projects, review flagged lines, clear release gates, sign with a SHA-256 content hash, and either release into Carbon ERP with read-back verification or export a standalone Technical Data Package.

## Run locally in a clean Python 3.12 venv (uv)

Requires Python `3.12` and [uv](https://docs.astral.sh/uv/) (plus Node `22+` if you also want to build the React review UI):

```sh
git clone https://github.com/jeranaias/opentraveler && cd opentraveler
uv sync --frozen --python 3.12

# Optional: generate the synthetic example STEP files and 3-level assembly
uv run python examples/hero/make_all.py             # -> examples/hero/out/*.step
uv run python -m mfgr.assembly.example out/cart     # -> out/cart/{bom.csv,sequence.json,meshes/,shop.json}

# Start the API (and built review UI when web/dist exists)
uv run uvicorn mfgr.api.app:app --host 127.0.0.1 --port 8000
```

To build and serve the review UI from FastAPI (`web/dist`), run once:

```sh
cd web
npm ci
npm run build
cd ..
```

Open `http://127.0.0.1:8000` for the review UI and `http://127.0.0.1:8000/docs` for the OpenAPI documentation. Data (SQLite store, uploads, generated artifacts) defaults to `./out/data` (override with `MFGR_DATA_DIR`).

To work on the frontend alone against built-in sample data (no backend required):

```sh
cd web
npm ci
npm run dev:mock
```

On Windows PowerShell, set `VITE_MOCK` explicitly if running Vite directly:

```powershell
$env:VITE_MOCK = "1"
npm run dev
```

## Run with Docker (single command)

```sh
CARBON_BACKEND=mock docker compose up --build
```

Compose defaults to the `http` backend; `CARBON_BACKEND=mock` keeps a try-out local. Open `http://127.0.0.1:8000`. The container builds `web/dist`, serves the UI at `/`, the API at `/` and `/api`, and stores persistent state in the `opentraveler-data` Docker volume (`/data`).

To release into a real Carbon instance or start the optional MCP server:

```sh
CARBON_API_URL=https://your-carbon-host CARBON_API_KEY=crbn_... docker compose up   # key from your shell or .env
docker compose --profile mcp up                     # starts MCP HTTP server on http://127.0.0.1:8765/mcp (see docs/mcp.md)
```

### Environment variables

All variables below are wired into the `opentraveler` service in `docker-compose.yml` except the per-STEP geometry limits (add those under `services.opentraveler.environment` if you need non-default caps):

| Variable | Meaning |
|---|---|
| `CARBON_BACKEND` | `mock` (default), `http` (official Carbon API v1), or `db` (direct Postgres, self-hosted test instance only) |
| `CARBON_API_URL` | Carbon API base URL (`http`) |
| `CARBON_API_KEY` | Carbon API key, `crbn_...` (`http`) |
| `CARBON_DB_URL` | Postgres DSN (`db`) |
| `MFGR_CARBON_MAPPING` | Path to Carbon mapping JSON (work centers, processes, location, materials; see [carbon.md](carbon.md)) |
| `MFGR_SHOP_CONFIG` | Path to a `ShopConfig` JSON (work centers, rates, materials, process families, assembly gates); default is the demo shop |
| `MFGR_DATA_DIR` | Directory for SQLite DB, uploads, and generated files (`/data` in Docker, `./out/data` locally) |
| `MFGR_WEB_DIST` | Optional path to built frontend assets (auto-detected from `web/dist`) |
| `MFGR_MAX_UPLOAD_MB` | Upload cap per request, default `200` |
| `MFGR_HISTORY_FILE` | Shop job-actuals JSONL used to calibrate times ([calibration-from-review.md](calibration-from-review.md)); `MFGR_HISTORY_EDITS=1` also learns from reviewer edits |
| `MFGR_AUTH_HEADER`, `MFGR_AUTH_PROXY_SECRET`, `MFGR_AUTH_ROLES_HEADER`, `MFGR_AUTH_ROLES`, `MFGR_ROLE_REVIEWER_GROUP`, `MFGR_ROLE_APPROVER_GROUP` | Reverse-proxy authentication and reviewer/approver role mapping (see [Identity and roles](#identity-and-roles)) |
| `MFGR_INDEPENDENT_APPROVAL` | Set `1` to enforce separation of duties (an approver cannot approve a revision they edited) |
| `MFGR_GEOMETRY_TIMEOUT_S`, `MFGR_GEOMETRY_MEM_MB`, `MFGR_GEOMETRY_MAX_BYTES` | Per-STEP sandbox limits: `120` s, `8192` MB, `200` MB by default |

## Part flow over HTTP

```sh
# 1. Upload a synthetic hero STEP + meta.json under a project (drafting runs in the supervised worker pool)
curl -F file=@examples/hero/out/robot_elbow_bracket.step \
     -F meta=@examples/hero/robot_elbow_bracket.meta.json \
     -F project=bracket-kit \
     http://127.0.0.1:8000/api/parts
# -> {"draft_id": "...", "state": "pending", "status_url": "/parts/..."}

# Or send inline print requirements, notes, process_family, make_buy, or a 1:1 cut_dxf:
curl -F file=@examples/hero/out/robot_elbow_bracket.step \
     -F part_number=OT-1001 -F revision=A -F project=bracket-kit -F finish="Clear anodize" \
     -F 'requirements=[{"feature":"Bearing seat dia","nominal":47,"plus":0.025,"minus":0,"critical":true,"note":"H7"}]' \
     -F 'notes=Datum A = bottom face' \
     http://127.0.0.1:8000/api/parts

# 2. Poll until state == "done", then inspect draft, project dashboard, & open flags
curl http://127.0.0.1:8000/api/parts/<draft_id>
curl http://127.0.0.1:8000/api/drafts/<draft_id>
curl http://127.0.0.1:8000/api/drafts/<draft_id>/flags
curl "http://127.0.0.1:8000/api/projects?sort=readiness"

# 3. Answer open questions (re-drafts routing, inspection, and drawing while preserving engineer edits)
curl -X POST http://127.0.0.1:8000/api/drafts/<draft_id>/answers \
  -H 'X-User: j.smith' -H 'content-type: application/json' \
  -d '{"answers": {"material": "6061-T6", "quantity": 25}}'

# 4. Edit or confirm lines
curl -X PATCH http://127.0.0.1:8000/api/drafts/<draft_id>/routing/operations/20 \
  -H 'X-User: j.smith' -H 'content-type: application/json' \
  -d '{"setup_min": 60}'
curl -X PATCH http://127.0.0.1:8000/api/drafts/<draft_id>/inspection/C002 \
  -H 'X-User: j.smith' -H 'content-type: application/json' \
  -d '{"reason": "checked against print rev A"}'

# 5. Export shop-floor artifacts at any time (GET is strictly read-only; add ?units=in for inches)
curl -o traveler.pdf "http://127.0.0.1:8000/api/drafts/<draft_id>/exports/traveler"
curl -o fai.xlsx     "http://127.0.0.1:8000/api/drafts/<draft_id>/exports/fai?units=in"
curl -o packet.zip   "http://127.0.0.1:8000/api/drafts/<draft_id>/exports/packet"

# 6. Approve (signed SHA-256 content hash) and release
curl -X POST http://127.0.0.1:8000/api/drafts/<draft_id>/approve \
  -H 'X-User: j.smith' -H 'content-type: application/json' \
  -d '{"reason": "first article will verify", "accept": ["op:30"]}'
curl -X POST http://127.0.0.1:8000/api/drafts/<draft_id>/release \
  -H 'X-User: j.smith' -H 'content-type: application/json' -d '{}'
curl http://127.0.0.1:8000/api/jobs/<job_id>
```

## Assembly flow over HTTP

Start the server with the example shop config (or add assembly work centers in **Shop**):

```sh
MFGR_SHOP_CONFIG=out/cart/shop.json uv run uvicorn mfgr.api.app:app --host 127.0.0.1 --port 8000
```

Upload an indented BOM, build sequence (optional—omit it and call `/propose` to synthesize a deterministic candidate sequence from meshes), and GLB/STL meshes:

```sh
# 1. Import synthetic EX-CART-100 assembly (202 Accepted async job by default; ?sync=true waits inline)
curl -X POST "http://127.0.0.1:8000/api/assemblies?sync=true" \
  -H 'X-User: j.smith' \
  -F bom=@out/cart/bom.csv \
  -F sequence=@out/cart/sequence.json \
  -F declared_mass_kg=15.75 \
  -F project=bracket-kit \
  -F meshes=@out/cart/meshes/EX-RAIL-201.glb \
  -F meshes=@out/cart/meshes/EX-XMB-202.glb \
  -F meshes=@out/cart/meshes/EX-DECK-203.glb

# 2. Inspect gates (ASM-01..13), DFA report, and generated shop-floor outputs
curl http://127.0.0.1:8000/api/assemblies/<asm_id>
curl http://127.0.0.1:8000/api/assemblies/<asm_id>/dfa
curl -o asm_drawing.pdf http://127.0.0.1:8000/api/assemblies/<asm_id>/outputs/drawing.pdf
curl -o booklet.pdf     http://127.0.0.1:8000/api/assemblies/<asm_id>/outputs/instructions.pdf
curl -o kits.pdf        http://127.0.0.1:8000/api/assemblies/<asm_id>/kits.pdf
curl -o tdp.zip         http://127.0.0.1:8000/api/projects/bracket-kit/package.zip
```

## Key API endpoints

Every route is served at both `/` and `/api`.

### Projects, parts, decisions, compare & packages

| Method | Path | Notes |
|---|---|---|
| `GET` | `/health` | Configured Carbon backend, `auth_mode` (`local`/`proxy`), `erp_label`, `independent_approval`. No identity required |
| `GET` | `/me` | Acting identity: `user`, `roles`, `mode` |
| `GET` | `/projects`, `/projects/{project}/dashboard` | Cached read-only multi-project overview (`?project=&sort=name\|parts\|updated\|readiness\|decisions&q=`) and per-project readiness dashboard |
| `POST` | `/parts` | Multipart upload: `file` (`.step`/`.stp`/`.stl`/`.obj`/`.glb`/`.3mf`/`.dxf`/`.svg`), optional `cut_dxf`, `meta` JSON, `part_number`, `revision`, `description`, `material`, `quantity`, `finish`, `process_family`, `make_buy`, `project`, `requirements`, `notes`. Returns `202` with `draft_id` |
| `GET` | `/parts/{id}` | Drafting state (`pending`, `running`, `done`, `failed`) |
| `GET` | `/drafts`, `/drafts/summary`, `/queue` | List drafts/pending items (filterable by `project`, `status`, `family`, `make_buy`, `q`, `sort`), open decision counts, and worker pool status |
| `GET` | `/drafts/{id}`, `/flags`, `/audit` | Full draft, open flags/merges, and append-only audit log |
| `PATCH` | `/drafts/{id}/routing/operations/{seq}` | Edit or confirm an operation (`reason` required when confirming unchanged) |
| `PATCH` | `/drafts/{id}/inspection/{char_id}` | Edit or confirm a characteristic (regenerates drawing) |
| `POST` | `/drafts/{id}/answers` | Answer open questions (`material`, `quantity`, `finish`, `description`, `revision`, print settings) |
| `POST` / `DELETE` | `/drafts/{id}/drawing/attachment` | Attach or clear the shop's own drawing PDF |
| `POST` | `/drafts/{id}/approve`, `/withdraw`, `/release` | Sign SHA-256 approval, withdraw an unreleased draft, or release (`202` with `job_id`) |
| `GET` | `/jobs/{id}` | Release job status (`queued`, `running`, `done`, `failed`) and read-back result |
| `GET` / `POST` | `/drafts/{id}/exports/{kind}` | `traveler`, `fai`, `qif`, `quote`, `print`, `inspection`, `erp`, `packet` (`?units=mm\|in`). `GET` is strictly read-only; `POST` persists and writes an audit row |
| `GET` | `/drafts/{id}/files/{kind}`, `/files/{id}/{name}` | Download source STEP, `cut_dxf`, GLB, SVG, PDF, DXF, or stage JSON |
| `POST` | `/decisions/confirm` | Bulk-confirm a cross-part decision group; shop review rules live under `/shop/review-rules` |
| `GET` | `/compare` | Compare two projects, revisions, or drafts (`base_project`/`target_project`, `base_rev`/`target_rev`, or `base`/`target`) |
| `GET` / `POST` | `/projects/{project}/package.zip` | Stream project Technical Data Package ZIP with `MANIFEST_SHA256.json` (`GET` is strictly read-only) |
| `GET` / `PUT` | `/shop`, `/shop/{section}`, `/shop/usage`, `/shop/validate` | Read, update, import/export CSV, inspect per-project shop usage, and validate `ShopConfig` |

### Assemblies

| Method | Path | Notes |
|---|---|---|
| `GET` / `POST` | `/assemblies`, `/assemblies/jobs/{job_id}` | List assemblies (filterable/sortable by `project`, `status`, `q`, `sort`) or import BOM + optional sequence/STEP/meshes (`202` async job; `?sync=true` inline) |
| `GET` | `/assemblies/{id}`, `/scene`, `/mesh/{pn}`, `/contacts`, `/history`, `/kits` | Assembly state, 3D scene/meshes with shared collision-checked paths, geometric contact graph, audit history, and per-op kits |
| `POST` | `/assemblies/{id}/propose` | Run deterministic geometry-only build proposer (creates `suggested` items requiring human confirmation) |
| `POST` | `/assemblies/{id}/suggestions/confirm-all`, `/{sid}/confirm`, `/{sid}/reject` | Confirm or reject proposed build decisions |
| `PATCH` | `/assemblies/{id}/operations/{seq}`, `/operations/{seq}/path` | Edit an assembly op or custom insertion-path waypoints |
| `GET` | `/assemblies/{id}/dfa`, `/dfa/change-requests` | Deterministic DFA report and `opentraveler.change_request/1` JSON export |
| `POST` / `DELETE` | `/assemblies/{id}/waivers` | Record or revoke a named, reasoned gate waiver (`ASM-08..13`; generic names refused) |
| `POST` | `/assemblies/{id}/approve`, `/release` | Sign SHA-256 approval (refused while blocking gates/suggestions/questions remain open) and release |
| `POST` | `/assemblies/{id}/serials`, `/serials/{serial}/ops/{seq}` | Start serial travelers and record sequential op sign-offs, measurements, NCRs, and `actual_min` |
| `GET` | `/assemblies/{id}/outputs/{name}`, `/kits.pdf`, `/kits.csv`, `/ebom.csv`, `/mbom.csv`, `/traveler/preview.pdf` | Assembly drawing (`drawing.pdf`, `drawing-N.svg`, `drawing-N.dxf`), work instruction booklet (`instructions.html`/`instructions.pdf`), DFA HTML/PDF, serial travelers, kits, and BOM CSVs |

## Review rules

- Every change records who, how they were identified (mode and roles), when, the field, old/new values, and the reason in an append-only SQLite audit table (`UPDATE` and `DELETE` are blocked by database triggers).
- Confirming a line unchanged requires a reason. Accepting flagged lines at approval requires a reason; critical characteristics, print-required lines, and drawing overrides each require explicit confirmation and their own reason.
- Approval is signed with the approver, timestamp, and a SHA-256 of the approved content. Any subsequent edit revokes approval; release re-verifies the hash.
- A released draft is frozen. Editing it creates a new revision (`<id>-r2`, ...) linked via `lineage.superseded_by`.
- Answering a question re-drafts routing, inspection, and drawing from stored geometry while preserving engineer edits and surfacing any conflicting change as an explicit merge to resolve before approval.

## Identity and roles

Two modes, configured by environment (`src/mfgr/api/auth.py`):

- **Local mode** (default when `MFGR_AUTH_HEADER` is unset): single-user local evaluation with no sign-in. The acting name comes from `X-User` or the UI's Name box; the UI shows a prominent `LOCAL AUTH — NOT FOR PRODUCTION RELEASE` banner and every audit row records `mode: local`.
- **Proxy mode** (`MFGR_AUTH_HEADER=X-Forwarded-User`, etc.): a reverse proxy authenticates users and injects the header. The API ignores `X-User` and body `user` fields, rejects requests without the header (`401`), and verifies `X-Proxy-Secret` when `MFGR_AUTH_PROXY_SECRET` is set.

Roles: `reviewer` uploads, edits, confirms, and answers; `approver` also approves, waives assembly rigor gates, and releases. In proxy mode roles come from `MFGR_AUTH_ROLES_HEADER` (`MFGR_ROLE_REVIEWER_GROUP` / `MFGR_ROLE_APPROVER_GROUP`) or `MFGR_AUTH_ROLES="ann=approver,bo=reviewer"` (or a JSON file path). Set `MFGR_INDEPENDENT_APPROVAL=1` to require a different person to approve than the one who edited the revision ([on-prem-itar.md](on-prem-itar.md)).
