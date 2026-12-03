# Architecture

A map of the code for someone opening the repository for the first time. It covers what
each stage does, which module owns it, the types the stages pass to each other and where
to start reading. The binding interface is [CONTRACTS.md](CONTRACTS.md). This page explains
it, and does not replace it.

## The pipeline in one picture

```
 STEP file + part meta (number, rev, material, print tolerances, notes)
     |
     v
 geometry.analyze ........ PartGeometry   features, stock, bounding box, model.glb for the viewer
     |
     v
 routing.draft_routing ... Routing        operations, work centers, setup/run times, questions
     |
     v
 inspection.draft_plan ... InspectionPlan characteristics (balloons), datums, gauges, sampling
     |
     v
 drawing.draft_drawing ... Drawing        ballooned SVG / PDF / DXF sheet, self-checks
     |
     v
 Draft  (stored by the API, reviewed in web/, edited, answered)
     |
     v
 approve  -> approval_sha256 = sha256(draft content)      model.approval_hash
     |
     v
 release  -> Carbon ERP: item, make method + operations, inspection plan, documents
             (HTTP API backend in production; direct-DB backend for a self-hosted test instance)
             then read back and diffed against the draft
```

Every stage is plain Python that takes and returns the pydantic types in
`src/mfgr/model.py`. Nothing in the pipeline calls a language model. Times, dimensions and
tolerances come from code and from the shop file. Any line the code cannot prove is
flagged (`Confidence.ready = False` with a reason a person can act on).

## Where to start reading

Read these in order. A couple of hours covers the whole flow.

1. `src/mfgr/model.py`: every type that crosses a module boundary. Read it all (about 500
   lines). The comments on the fields are the specification.
2. `src/mfgr/pipeline.py`: `run`, `redraft` and `redraw`. It shows how the four stages
   chain and which JSON file each one writes (`geometry.json`, `routing.json`,
   `inspection.json`, `drawing.json`, `draft.json`).
3. `examples/hero/`: eight example parts, each a build123d script with a `.meta.json`.
   `uv run python examples/hero/make_all.py` writes their STEP files. They are the shared
   test parts: pump hub, spindle shaft, heatsink block, robot elbow bracket, gearbox
   housing, quad motor mount, sheet enclosure and welded bracket.
4. The stage you care about, starting from its entry point in the table below.
5. `src/mfgr/api/service.py`: what the review workflow does with a `Draft`, covering edits,
   answers, the drawing gate, approval and release.

## Stages

| Stage | Entry point | Package | Start reading at |
|---|---|---|---|
| Geometry | `mfgr.geometry.analyze(step_path, out_dir) -> PartGeometry` | `src/mfgr/geometry/` | `__init__.py`, then `_analyze.py`, then `_features.py` |
| Routing | `mfgr.routing.draft_routing(part, geo, shop, history=None) -> Routing` | `src/mfgr/routing/` | `draft.py`, then `rules.py`, then `physics.py` |
| Inspection | `mfgr.inspection.draft_plan(part, geo, routing) -> InspectionPlan` | `src/mfgr/inspection/` | `plan.py` |
| Drawing | `mfgr.drawing.draft_drawing(part, step_path, geo, plan, out_dir) -> Drawing` | `src/mfgr/drawing/` | `draft.py`; see [drawing-architecture.md](drawing-architecture.md) |
| Drawing checker | `python -m mfgr.drawing_lint SHEET.svg ...` | `src/mfgr/drawing_lint/` | `__init__.py`, then `rules.py`; rules in [drawing-checklist.md](drawing-checklist.md) |
| Release | `CarbonBackend` and `mfgr.carbon.release.release(draft, backend)` | `src/mfgr/carbon/` | `base.py`, then `release.py`, then `queue.py` |
| Exports | `mfgr.exports.export_all(...)` | `src/mfgr/exports/` | `__init__.py` |
| API | FastAPI app `mfgr.api.app:app` | `src/mfgr/api/` | `app.py` (routes), then `service.py` |
| MCP | `python -m mfgr.mcp.server` | `src/mfgr/mcp/` | `server.py` |
| Review UI | React + Vite, talks to the API only | `web/` | `src/App.tsx`, `src/api.ts`, `src/screens/DraftReview.tsx` |

### Geometry: STEP to features

`geometry/__init__.py: analyze` runs the analysis in a **sandboxed subprocess**
(`python -m mfgr.geometry._worker`) with a wall-clock timeout and a memory cap
(`MFGR_GEOMETRY_TIMEOUT_S`, `MFGR_GEOMETRY_MEM_MB`, `MFGR_GEOMETRY_MAX_BYTES`). A bad STEP
file therefore cannot take the API down.

Behind the API the whole drafting run (geometry, routing, inspection, drawing, the checker
gate and the view assets) goes to the **job runner**: a supervised pool of worker processes
fed from a persistent queue, with a per-job timeout and memory cap, crash isolation and a
file pre-check that sends sewn meshes down the faceted path. See [performance.md](performance.md).

- `_step.py` loads the STEP file through OCCT's XCAF/XDE and extracts semantic PMI
  (GD&T) where the file has any.
- `_occ.py` is the only place that touches OCP directly. It builds per-face records
  (planes, cylinders, cones, normals, axes).
- `_features.py` and `_grooves.py` hold the rule-based recognizers: holes (through,
  blind, counterbored, tapped by tap-drill size), bores, pockets, slots, steps, grooves,
  keyways, flats, sheet-metal bends, weld joints and gussets. Each feature becomes a
  `Feature` with a `FeatureKind`, parameters and face ids.
- `_glb.py` writes `model.glb` with one mesh node per B-rep face, so the UI can highlight
  the faces of a feature.

Output: `PartGeometry`, which holds the features, stock kind and size, bounding box, members
(for weldments) and PMI.

### Routing: operations and times

`routing/draft.py: draft_routing` works in four steps:

1. **Rules** (`rules.py`): choose the operations from the geometry and the shop: saw or
   shear the stock, turn, mill per setup, drill and tap, bend, weld, finish, deburr and
   inspect. It picks a work center from the shop's capabilities, groups features into
   setups and prices the alternative setup plans (`RoutingAlternative`, for example
   3-axis op1/op2 against one 5-axis clamping).
2. **Physics** (`physics.py`): standard-data and physics times per operation, from
   cutting data, Kienzle specific cutting force, power-limited material removal rate,
   tool paths, handling and setup.
3. **Calibration** (`calibration.py`): adjusts the physics times against the shop's own
   history of actual times (`MFGR_HISTORY_FILE`, imported with `python -m mfgr.shopio`).
   It uses conformal prediction intervals, so the confidence means something.
4. **Confidence**: an operation is `ready` only when its time is inside the proven band
   and every check passed. Otherwise it carries reasons. Anything the code cannot decide
   becomes a `question` (missing information) or a `confirmation` (a draft-level decision
   the approver makes once).

`routing/shop.py: demo_shop()` is the fictional job shop used by the tests and the demo.
A real shop's configuration is a `ShopConfig` JSON, handled by `src/mfgr/shopconf/`
(storage, validation, CSV import and export, and the links from a flag to the shop row
that fixes it). `src/mfgr/shopio/` imports a shop's spreadsheets and job history.

### Inspection plan: what gets measured

`inspection/plan.py: draft_plan` turns features and print requirements into
`Characteristic` rows. Each row is one balloon on the drawing, one line on the plan and
one characteristic in Carbon, and the same `C0nn` id is used in all three places.

- **Tolerances** come from the part's print requirements first (`source="drawing"`), then
  from PMI (`"pmi"`), then from the shop's general tolerance block (`"general"`,
  `tolerances.py`). The plan never invents a tight tolerance.
- **Datums**: `InspectionPlan.datums` is the datum reference frame (A, B, C) with
  plane or axis, feature and origin. It comes from the print notes when they name datums,
  and otherwise the drafter chooses it (`source="draft"`, which the approver confirms).
- **Geometric tolerances**: position, flatness, perpendicularity, runout and so on, with
  `datum_refs`, a cylindrical `zone` and `basic` locations from the datum reference frame
  origin. Bolt circles carry `pattern` basics (PCD, start angle, pitch).
- **Patterns** (`patterns.py`): identical features on a bolt circle or at a straight pitch
  become one row with `count` (one "4X" balloon).
- **Gauges and sampling** (`gauges.py`): a gauge class by characteristic type and
  tolerance band, and a `SamplingRule`.
- `label` is the reviewer-facing text. `description` keeps the drafting detail.

Each characteristic carries a `Measure`: the quantity, the feature ids, the reference
(`from_ref`), the direction and the scope. The sheet binds each row to the printed value
its Measure names (`drawing/dimmap.py: bind_by_measure`), never to a matching number. See
[drawing-architecture.md](drawing-architecture.md).

### Drawing: plan to sheet

`drawing/draft.py: draft_drawing` produces a third-angle, ballooned sheet as SVG, PDF and
DXF. It works in five steps:

1. Exact hidden-line views come from OCCT's HLR (`views.py`), with sections (`section.py`).
2. Annotations are chosen (`annotate.py`, `engineer.py`, `gdt.py`, `surface.py`, `weld.py`)
   and bound to the plan rows (`dimmap.py`); `invariants.py` turns any gap into a not-ready reason.
3. Annotations are placed (`layout.py`).
4. The sheet size and scale are chosen by linting the top candidates (`choose.py`), with
   the title block from `titleblock.py`.
5. The result is written (`sheet.py` holds the primitives and `export.py` writes the files).

The drawing is the least finished stage. A sheet is shown to users only after it passes
the checker gate. [drawing-architecture.md](drawing-architecture.md) covers the v2
redesign and the open work items.

### The checker gate

`src/mfgr/drawing_lint` reads the **printed SVG**: lines, dash patterns, text, arrows and
balloons. It does not read the generator's internal state. It can also read the plan,
the geometry and the part meta. Each rule in `rules.py` has an id (CMP, TOL, CON, LAY, TBN
or INS plus a number) and a severity. [drawing-checklist.md](drawing-checklist.md)
explains each rule.

**The gate:** a sheet passes with 0 critical, 0 major and at most 2 minor findings.
`Service.drawing_gate` applies it in the API. A draft whose sheet fails the gate can still
be approved, but only in one of two ways:

- release **without the drawing**, so Carbon gets the STEP only and the release record
  says so;
- attach the shop's **own PDF** (`POST /api/drafts/{id}/drawing/attachment`).

### Review, approval and the hash

The API (`src/mfgr/api/`) stores drafts in SQLite (`store.py`) along with an audit trail
of every edit, answer, approval and release.

- `service.py` holds the workflow: create from an upload, edit an operation or
  characteristic, answer questions (a re-draft that reuses the geometry), confirm the
  draft-level confirmations, approve and release.
- `decisions.py` holds the cross-part Decisions queue and the shop's **review rules**
  ("always accept this kind" for a cause, with a reason).
- `shop.py` is the Shop page's API, reading and writing the shop file section by section.
- `ops.py` covers the release register, the Carbon connection test and the people who may
  approve.
- `auth.py` decides identity and roles from a trusted proxy header or a static
  configuration (`MFGR_AUTH_*`, `MFGR_ROLE_*`). `MFGR_INDEPENDENT_APPROVAL=1` stops a
  person from approving their own edits.

**Approval is bound to content.** `model.approval_hash(draft)` is the sha256 of the whole
draft except status, approval fields and edit log. Approving stores it in
`approval_sha256`. `model.approval_problems` is called on every release path and
refuses the release when:

- there is no named person;
- there is no approval time;
- the hash no longer matches, because the content changed after it was signed.

### Release to Carbon

`mfgr.carbon.base.CarbonBackend` is the interface: `ensure_shop`, `upsert_part`,
`draft_make_method`, `replace_operations`, `replace_inspection_plan`, `activate` and
`read_back`. Every backend must be **idempotent**: releasing twice creates nothing new.
Writes go into a draft make-method version, and activation is the last step.

| Backend | File | Use |
|---|---|---|
| `HttpBackend` | `carbon/http_backend.py` | Production. The Carbon API v1 with a `crbn_...` key. Handles retries, rate limits, resume after interruption, ambiguous-write detection and read-back verification. |
| `DbBackend` | `carbon/db_backend.py` | Test path only. Writes the same records into a self-hosted Carbon's Postgres (pg8000). |
| in-memory | `api/carbon.py` | `CARBON_BACKEND=mock` (the default), so the demo runs end to end with no Carbon. |

The rest of the release code:

- `carbon/release.py` is the synchronous path: preflight, write, then read back and
  `diff` against the draft at Carbon's precision. `ReleaseResult.readback_diff` is empty
  only when Carbon matches the draft exactly.
- `carbon/queue.py` is the durable SQLite release queue that the API uses. It provides
  leases, one release per draft at a time, and recovery from a crashed worker.
- `carbon/floor.py` works out what the floor sees: setups, balloon flags and the
  characteristic text.
- `carbon/setup_image.py` renders a setup picture per machining operation.
- `carbon/mapping.py` maps shop work centers, processes, stock and outside processing
  onto the records a Carbon admin owns (`MFGR_CARBON_MAPPING`).
- `carbon/webhooks.py` takes in signed webhooks exactly once.

Backend choice is through `CARBON_BACKEND`, `CARBON_API_URL`, `CARBON_API_KEY`,
`CARBON_DB_URL` and `CARBON_APP_URL`. See [carbon.md](carbon.md) and
[carbon-test-instance.md](carbon-test-instance.md). Carbon is AGPL, and OpenTraveler uses
only its public interface (routes, table and column names).

### API and MCP

All routes are under `/api`. The main ones:

| Route | Does |
|---|---|
| `POST /api/parts` | Upload a STEP file and meta, and start drafting (202, poll `GET /api/parts/{id}`) |
| `GET /api/drafts`, `GET /api/drafts/{id}` | List drafts (paged with a cursor, filtered and searched in SQL), or get one draft |
| `GET /api/drafts/summary`, `GET /api/queue` | Header counts; the job runner's state (poll it for progress) |
| `GET /api/blobs/{sha256}.{ext}` | Thumbnails, preview mesh, model and sheet by content hash (immutable) |
| `GET /api/drafts/{id}/flags`, `/audit` | Open flags; the audit trail |
| `PATCH /api/drafts/{id}/routing/operations/{seq}`, `/inspection/{char_id}` | Reviewer edits |
| `POST /api/drafts/{id}/answers` | Answer questions (re-drafts) |
| `POST /api/drafts/{id}/confirmations/{i}`, `POST /api/decisions/confirm` | Confirm one decision, or many |
| `POST /api/drafts/{id}/questions/{i}/answer` | Answer a geometry or route question with a reason (audited, printed on the traveler) |
| `POST /api/drafts/{id}/withdraw` | Take an unreleased draft out of review, with a reason (audited; never a released draft) |
| `POST /api/drafts/{id}/approve` | Hash-bound approval |
| `POST /api/drafts/{id}/release` | Queue a Carbon release (202, poll `GET /api/jobs/{id}`); an item that declares `release_after` waits for those part numbers to be released |
| `GET /api/drafts/{id}/exports/{kind}` | Traveler PDF, AS9102 FAI, QIF 3 or quote ([exports.md](exports.md)) |
| `GET/PUT /api/shop[/{section}]` | The shop file |
| `GET /api/releases[.csv]` | The release register |

The MCP server (`mfgr/mcp/server.py`, [mcp.md](mcp.md)) exposes `draft_part`,
`get_draft`, `list_flags`, `answer_question`, `approve_draft`, `release_draft` and
`release_status` to an agent client. It **wraps the REST API** with the caller's identity
(`MFGR_API_URL`, `MFGR_MCP_USER`, `MFGR_MCP_BEARER`), and never touches the database. An
agent is therefore subject to the same roles, gate and hash checks as a person.

### Review UI

`web/` is React 18 + Vite + TypeScript with three.js.

- `src/api.ts` is the typed client. `src/mock/` is a full in-browser fake of the API with
  the hero parts, which `npm run dev:mock` and the public demo use.
- `src/screens/` holds the pages: parts list, draft review (routing, inspection, drawing,
  questions, decide), decisions queue, releases, shop and settings.
- `src/components/Viewer.tsx` is the 3D viewer. It highlights faces from `model.glb`.
- `web/scripts/hero_mock.py` regenerates the mock data from the real pipeline, so the
  demo shows what the code produces now.

## Data on disk

A draft's working directory holds:

- one JSON file per stage: `geometry.json`, `routing.json`, `inspection.json`,
  `drawing.json` and `draft.json`;
- `model.glb`, its decimated preview `model.lod.glb` and the thumbnails `thumb-*.webp`;
- the sheet as `.svg`, `.pdf` and `.dxf`.

Content-addressed copies of the model, preview, thumbnails and sheet live under
`MFGR_DATA_DIR/assets/` (served at `/api/blobs/`).

The API keeps its SQLite database and the shop file under `MFGR_DATA_DIR`. Because each
stage's output is plain JSON, a regression shows up in a file diff.

## Tests

`tests/` is flat. The file name prefix tells you the area:

| Prefix | Covers |
|---|---|
| `test_geometry_*`, `test_hero_quad.py` | Feature recognition on built parts (prismatic, milled, turned and sheet, gussets) |
| `test_routing_*` | Rules, times, calibration, and whole routings for known parts |
| `test_inspection_plan.py` | The plan: tolerances, datums, patterns, GD&T rows |
| `test_drawing_*` | Generator (`pipeline`, `parts`, `bind`, `plan_limits`) and checker (`lint`, fixtures in `tests/fixtures/drawing_lint/`) |
| `test_weldment_failsafe.py` | Weldments must never be marked ready on a guess |
| `test_api_*` | The REST workflow: flow, approval, gate, decisions, review rules, shop, exports, ops |
| `test_carbon_*` | Both backends: mapping, release, resume, rate limit, webhooks, read-back precision. Live-instance tests skip unless their environment is set. |
| `test_exports.py`, `test_shop*.py`, `test_model.py`, `test_mcp_server.py` | Exports, shop file and import, model invariants, MCP |
| `test_testbench_*` | The testbench harness itself |
| `test_flag_policy.py`, `test_no_silent_except.py` | Policy tests: flags carry reasons, and no `except` swallows an error silently |
| `test_web_*` | The UI's sample data and shop seed match the backend |

`api_fakes.py` has shared fakes. The web UI has typecheck, mock-build and node tests
(`web/tests/`).

`testbench/` sits above the unit tests:

- **Synthetic parts with known answers**: `testbench/synth` generates the families,
  `e2e.py` runs the whole chain on each part, and `metrics.py` scores the results.
- **A NIST golden set** in `testbench/golden`.
- **An HTML results gallery** in `testbench/report`.

[TESTBENCH.md](TESTBENCH.md) explains how to run it at 10, 100 and 1,000 parts.

## Repository layout

```
src/mfgr/        the Python package (stages, API, MCP, Carbon, exports, shop file)
web/             review UI (React + Vite)
site/            project website (Astro + Starlight)
examples/hero/   eight example parts as build123d scripts + meta
testbench/       synthetic parts, golden set, end-to-end harness, report
scripts/         review_drawings.py (regenerate + lint + render every sheet), scoreboard.py (drawing matrix, publish), helpers
tests/           pytest suite
docs/            this page, contracts, checklist, guides, status, reviews
```

## Rules that shape the code

- Modules exchange only `model.py` types. A model change adds **optional** fields only, so
  stored drafts still load and old hashes still verify.
- Numbers come from code. Language models are never used for times, dimensions or
  tolerances.
- `ready=True` only when provably right. Every other case carries a reason a person can
  act on.
- Permissive dependencies only. OCCT (LGPL-2.1 with exception) is used unmodified as a
  dynamically loaded library through OCP and build123d. See
  [CONTRIBUTING.md](../CONTRIBUTING.md) and
  [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
