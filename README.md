# OpenTraveler

OpenTraveler drafts routings, inspection plans, ballooned 2D drawings, and collision-checked assembly build packages straight from CAD and BOMs.
Engineers settle flagged decisions, clear physical release gates, sign with a SHA-256 content hash, and release to [Carbon ERP](https://carbon.ms) with read-back verification or export a standalone Technical Data Package.

[![CI](https://github.com/jeranaias/opentraveler/actions/workflows/ci.yml/badge.svg)](https://github.com/jeranaias/opentraveler/actions/workflows/ci.yml)
[![Drawings](https://github.com/jeranaias/opentraveler/actions/workflows/drawings.yml/badge.svg)](https://github.com/jeranaias/opentraveler/actions/workflows/drawings.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
[![Live Demo & Docs](https://img.shields.io/badge/docs%20%26%20demo-GitHub%20Pages-b33612)](https://jeranaias.github.io/opentraveler/)
[![Testbench](https://img.shields.io/endpoint?url=https%3A%2F%2Fjeranaias.github.io%2Fopentraveler%2Fstatus%2Ftestbench.json)](https://jeranaias.github.io/opentraveler/results/)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/part-decide-dark.webp">
  <img alt="OpenTraveler part review: OT-1001 robot elbow bracket coloured by machining setup beside its To decide cards, live export toolbar, and project switcher" src="docs/images/part-decide-light.webp" width="900">
</picture>

<sub>Live server running on the synthetic multi-project demo (`bracket-kit` / `OT-1001`): 3D model coloured by setup, structured **To decide** cards, project switcher in the top bar, and one-click shop-floor exports.</sub>

**Try it in your browser:** [live demo](https://jeranaias.github.io/opentraveler/demo/) (runs in-page on 3 synthetic projects; nothing is sent anywhere) · **Evaluating for a shop?** See the [pilot playbook](docs/pilot-playbook.md) · **Docs:** [docs/README.md](docs/README.md) · **Measured status:** [docs/STATUS.md](docs/STATUS.md) · **Companion tool:** [Datum](https://github.com/jeranaias/datum).

## Who it's for

Manufacturing engineers, machine shops, and hardware teams turning released CAD and BOMs into shop-floor packages without re-typing routings, inspection sheets, and assembly instructions by hand. Every number comes from deterministic Python geometry and shop rules, every uncertain decision or physical collision blocks release until a named engineer settles or waives it, and every approval binds a SHA-256 content hash before anything reaches the shop floor or ERP.

## Feature tour

### Multi-project dashboards & switcher

Organize parts, drawings, assemblies, releases, and shop resource usage across multiple programmes from a global **Project Switcher** in the navigation bar. Switch, search, and sort projects by name, part count, update time, or readiness, and monitor per-project progress rings, drawing-gate meters, and `ASM-01..13` status rails in real time.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/parts-list-dark.webp">
  <img alt="OpenTraveler Parts list and All-projects readiness dashboards showing synthetic projects bracket-kit and mini-uav-demo with readiness rings, drawing and assembly check progress bars, and 3D part cards" src="docs/images/parts-list-light.webp" width="900">
</picture>

<sub>All-projects overview (`#/`): per-project readiness rings, drawing acceptance bars, `ASM-01..13` gate dots, and live 3D part thumbnails with make/buy/family filters across `bracket-kit` and `mini-uav-demo`.</sub>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/projects-switcher-dark.webp">
  <img alt="Global Project Switcher dropdown open on bracket-kit showing inline project filter, Name/Parts/Updated/Ready sort controls, per-project drawing and assembly check counts, and active project telemetry strip" src="docs/images/projects-switcher-light.webp" width="900">
</picture>

<sub>Scoped project view (`#/?project=bracket-kit`): open switcher with live search and sort, active project telemetry strip, one-click **Download TDP ZIP**, and URL-persisted scoping across Parts, Assemblies, Decisions (`#/decisions`), Compare (`#/compare`), Releases, and Shop.</sub>

### Deterministic routing & setup planning

Upload `.step`/`.stp`, `.stl`, `.obj`, `.glb`, `.3mf`, `.dxf`, or `.svg` parts with optional print requirements (`meta.json` or inline rows) and 1:1 cut profiles. OpenTraveler routes machined, turned, sheet-metal, and welded parts alongside built-in process families (`routed_panel`, `printed` FDM/SLS/MJF, `moulded_shell`, `wound_tube`, `cored_control_surface`) plus `buy` receiving plans and `consumable` specs.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/part-routing-dark.webp">
  <img alt="OT-1001 Routing tab showing the 3D bracket coloured by machining setup beside the lot timeline Gantt bar and operation table with SAW-01, VMC-01 Setup 1 and Setup 2, setup/run/machine minutes, and ready/flagged statuses" src="docs/images/part-routing-light.webp" width="900">
</picture>

<sub>**Routing** tab for `OT-1001`: lot timeline Gantt bar (`14 h 50 min` for lot 25), setup-coloured 3D part matching Setup 1 (`+Z`) and Setup 2 (`-Z`), per-operation setup/run/machine times, and flagged decision indicators.</sub>

### Generated 2D drawings & ballooned inspection

Every part drafts a third-angle orthographic, section, and isometric SVG/PDF/DXF drawing bound to the inspection plan by `Measure` (never guessed by matching numbers) and checked by the SVG linter (`mfgr.drawing_lint`). Clicking any balloon or inspection row highlights the matching callout, gauge, and tolerance.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/part-drawing-dark.webp">
  <img alt="Drawing tab for OT-1001 showing the generated A3 multi-view and section A-A engineering drawing with 30 linked balloons, balloon 1 highlighted, and All drawing checks passed footer" src="docs/images/part-drawing-light.webp" width="900">
</picture>

<sub>Generated `OT-1001` drawing in the review UI: 30 balloons synced with the inspection list, `All drawing checks passed`, and direct PDF / DXF / SVG links. Native generators also cover **wire harnesses** (ASME Y14.44, `HAR-01..06`), **CNC nest layouts** (`NST-01..05`), **tooling fixtures**, **multi-view General Arrangements**, **composite/cylindrical shells**, and **broken views** ([docs/native-drawing-types.md](docs/native-drawing-types.md)).</sub>

### Assemblies: 3D step player & shared insertion paths

Assemblies combine EBOM/MBOM reconciliation, roll-ups (attended touch labour separated from unattended cure, cost, critical-path lead time, mass, and CG), a collision-checked 3D **StepPlayer** sharing canonical insertion paths with the backend solver, a geometry-only deterministic build proposer, and a Design-for-Assembly (DFA) report with `opentraveler.change_request/1` JSON export ([docs/ASSEMBLY_RIGOR.md](docs/ASSEMBLY_RIGOR.md)).

<img alt="Animated walkthrough of the EX-CART-100 synthetic assembly stepping through all ten build operations in the 3D StepPlayer with shared insertion paths and passing ASM-01 through ASM-13 checks" src="docs/images/assembly-step-player.gif" width="900">

<sub>3D StepPlayer walking through all 10 build operations of the synthetic `EX-CART-100` cart (frame rails on jig -> bonded deck -> oven cure -> axles & wheels -> control box -> final mount & weigh check).</sub>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/assembly-player-dark.webp">
  <img alt="EX-CART-100 assembly review showing Step 9 in the 3D StepPlayer with axles, chassis, wheels, and control box assembled beside attended labour, unattended cure, cost, lead time, mass roll-ups, and passing ASM-01 through ASM-13 release gates" src="docs/images/assembly-player-light.webp" width="900">
</picture>

<sub>`EX-CART-100` Step 9 of 10: colour-coded parts landing on the shop floor beside attended labour (`5.3 h`) vs unattended cure (`2.0 h`), cost (`USD 571.34`), critical-path lead time (`15.6 d`), mass (`15.75 kg`), and all 13 `ASM-01..13` release gates passing.</sub>

### Exact TriBVH collision detection & physical release gates

By default, physical gates **`ASM-08`–`ASM-13`** block approval until every part is supported under gravity (`ASM-08`), clears installed solids via exact triangle BVH surface distance (`ASM-09`), has a swept collision-free insertion path sampled along the exact StepPlayer ease-out curve (`ASM-10`), declares how the builder locates it (`ASM-11`), carries a complete method statement (`ASM-12`), and passes strict current-state swept-path and topological axial-threading feasibility (`ASM-13`, [docs/ASSEMBLY_FEASIBILITY.md](docs/ASSEMBLY_FEASIBILITY.md)). Blocked insertions stop red at the exact collision fraction so engineers can re-sequence, edit path waypoints, or record a named, audited gate waiver.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/assembly-collision-dark.webp">
  <img alt="SYN-BOX-100 slotted-rib box showing an exact TriBVH ASM-10 collision: longitudinal stringer stopped red at 71 percent travel against the closing rib with 2.53 mm overlap, Edit Path Waypoints, and Waive gate controls" src="docs/images/assembly-collision-light.webp" width="900">
</picture>

<sub>Synthetic collision case (`SYN-BOX-100` in `mini-uav-demo`): `ASM-10` catches the longitudinal stringer hitting the closing rib at 71% of travel (`2.53 mm` overlap) and blocks release until re-sequenced, re-routed with custom waypoints, or waived by name.</sub>

### Shop-floor travelers, work instructions & exports

Every part draft and approved assembly produces shop-floor documentation directly from the UI and REST API—read-only and idempotent on `GET` (with `?units=in` inward-rounded inch conversion) or persisted to the append-only audit log on `POST`. Approved assemblies support serial-tracked floor travelers with sequential operation sign-offs, measured inspection capture, NCR tagging, and planned-vs-actual minute tracking.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/assembly-travelers-dark.webp">
  <img alt="EX-CART-100 Travelers tab showing serial SN 001 with approval hash, 2 of 10 operations signed off by m.chen with measured inspection values and actual versus planned minutes, tablet view, print PDF, and DRAFT Preview Traveler export" src="docs/images/assembly-travelers-light.webp" width="900">
</picture>

<sub>**Travelers** tab for `EX-CART-100` (`SN 001`): bound to approval hash `0dfc48681993`, showing completed operation sign-offs with measured values and actual vs planned minutes alongside tablet view, printable PDF, and `DRAFT Preview Traveler (PDF)`.</sub>

| Output | Endpoint | Format | Notes |
|---|---|---|---|
| Part exports | `GET /drafts/{id}/exports/{kind}` | PDF, `.xlsx`, `.qif`, CSV, ZIP | `traveler`, `fai` (AS9102 1–3), `qif`, `quote`, `print`, `inspection`, `erp`, `packet`; read-only `GET`, `?units=in` ([docs/exports.md](docs/exports.md)) |
| Assembly docs | `GET /assemblies/{id}/outputs/{name}` | PDF, HTML, SVG, DXF, CSV | Drawings, work-instruction booklet, DFA report, serial travelers, plus `/kits.pdf`, `/kits.csv`, `/ebom.csv`, `/mbom.csv`, `/traveler/preview.pdf` |
| Project overview | `GET /projects`, `/projects/{project}/dashboard` | JSON | Cached read-only per-project readiness, drawings, assembly gate counts, and shop usage |
| Project TDP | `GET /projects/{project}/package.zip` | ZIP + SHA-256 manifest | Bundles BOM, quote, drawings, travelers, cut profiles, assembly docs, and `MANIFEST_SHA256.json` |
| Revision compare | `GET /compare` (`#/compare`) | JSON & UI | Deterministic diff of added/removed/changed parts, mass/cost deltas, drawing status, and assembly gates |

## Synthetic example catalog

Eight synthetic parts in `examples/hero/` exercise milled, turned, sheet-metal, casting, and welded pipelines (`examples/hero/make_all.py`). Additional synthetic generators live in `examples/printed/parts.py` (3D-printed bracket and cover), `mfgr.assembly.example` (`EX-CART-100` 3-level cart), and `mfgr.assembly.examples_rigor` (`SYN-BOX-100`, `SYN-ENC-200`, `SYN-HRN-300`, `SYN-INV-400`).

<table><tr><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/robot_elbow_bracket_dark.png"><img alt="OT-1001 Robot elbow bracket" src="examples/hero/img/robot_elbow_bracket.png" width="200"></picture><br><sub><b>OT-1001</b> Robot elbow bracket</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/gearbox_housing_dark.png"><img alt="OT-1002 Gearbox housing" src="examples/hero/img/gearbox_housing.png" width="200"></picture><br><sub><b>OT-1002</b> Gearbox housing</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/quad_motor_mount_dark.png"><img alt="OT-1003 Quad motor mount" src="examples/hero/img/quad_motor_mount.png" width="200"></picture><br><sub><b>OT-1003</b> Quad motor mount</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/spindle_shaft_dark.png"><img alt="OT-1004 Spindle shaft" src="examples/hero/img/spindle_shaft.png" width="200"></picture><br><sub><b>OT-1004</b> Spindle shaft</sub></td></tr><tr><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/sheet_enclosure_dark.png"><img alt="OT-1005 Sheet-metal chassis" src="examples/hero/img/sheet_enclosure.png" width="200"></picture><br><sub><b>OT-1005</b> Sheet-metal chassis</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/heatsink_block_dark.png"><img alt="OT-1006 Finned heatsink" src="examples/hero/img/heatsink_block.png" width="200"></picture><br><sub><b>OT-1006</b> Finned heatsink</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/pump_hub_dark.png"><img alt="OT-1007 Pump coupling hub" src="examples/hero/img/pump_hub.png" width="200"></picture><br><sub><b>OT-1007</b> Pump coupling hub</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/welded_bracket_dark.png"><img alt="OT-1008 Welded clevis" src="examples/hero/img/welded_bracket.png" width="200"></picture><br><sub><b>OT-1008</b> Welded clevis</sub></td></tr></table>

## Quickstart

### Local clean venv (Python 3.12 + [uv](https://docs.astral.sh/uv/))

```sh
git clone https://github.com/jeranaias/opentraveler && cd opentraveler
uv sync --frozen --python 3.12
uv run python examples/hero/make_all.py             # 8 synthetic STEP files in examples/hero/out/
uv run python -m mfgr.assembly.example out/cart     # synthetic EX-CART-100 BOM, sequence, meshes, shop.json
uv run uvicorn mfgr.api.app:app --host 127.0.0.1 --port 8000
```

Build the review UI once so FastAPI serves it at `http://127.0.0.1:8000` (API OpenAPI docs live at `/docs`):

```sh
cd web && npm ci && npm run build && cd ..
```

### Docker (single command)

```sh
git clone https://github.com/jeranaias/opentraveler && cd opentraveler
CARBON_BACKEND=mock docker compose up --build       # API + review UI on http://127.0.0.1:8000, mock Carbon
```

Compose defaults to the `http` backend, so a plain `docker compose up` expects a Carbon host;
`CARBON_BACKEND=mock` (above) is the local try-out. To release into a live Carbon instance or
start the MCP server (the key passes through from your shell or a mode-0600 `.env`):

```sh
CARBON_API_URL=https://your-carbon-host CARBON_API_KEY=crbn_... docker compose up
docker compose --profile mcp up                     # adds MCP HTTP server on http://127.0.0.1:8765/mcp
```

<details>
<summary>Verified 60-second clean-venv smoke output (<code>examples/hero/make_all.py</code>, <code>mfgr.assembly.example</code> &amp; <code>/api/health</code>)</summary>

```text
$ uv run python examples/hero/make_all.py --only robot_elbow_bracket
OK   robot_elbow_bracket: {'step': 'out/robot_elbow_bracket.step', 'volume_mm3': 204040.8, 'faces': 120, 'solids': 1, 'bbox_mm': [218.0, 72.0, 28.0], 'seconds': 3.2}
SUMMARY built=1 failed=0 []

$ uv run python -m mfgr.assembly.example out/cart
{'bom': PosixPath('out/cart/bom.csv'), 'sequence': PosixPath('out/cart/sequence.json'), 'meshes': PosixPath('out/cart/meshes'), 'shop': PosixPath('out/cart/shop.json')}

$ curl -s http://127.0.0.1:8000/api/health
{"ok":true,"carbon":{"backend":"mock","api_url":null,"app_url":null,"api_key_set":false,"db_url_set":false},"auth":"local","auth_mode":"local","erp_label":"ERP","currency":"USD","independent_approval":false}
```

</details>

Full walkthrough, curl commands for parts, projects, and assemblies, auth proxy setup, and every endpoint: [docs/QUICKSTART.md](docs/QUICKSTART.md).

## Architecture & guardrails

Full module map and data contracts: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/CONTRACTS.md](docs/CONTRACTS.md).

```mermaid
flowchart LR
  A[STEP / DXF / BOM + meshes] --> B[Geometry & Contact<br/>features, stock, setups, TriBVH]
  B --> C[Routing & Proposer<br/>ops, physics times, sequence]
  B --> D[Inspection & Gates<br/>balloons, gauges, ASM-01..13]
  C --> D
  D --> E[Drawings & Docs<br/>SVG/PDF/DXF, booklet, kits, FAI]
  C & D & E --> F{Engineer review}
  F -- edit / answer / waive --> F
  F -- sign SHA-256 --> G[Release / TDP ZIP]
  G --> H[(Carbon ERP)]
  H -- read back --> I[Diff empty?]
```

- **Deterministic calculations.** Times, dimensions, tolerances, mass/CG roll-ups, and TriBVH collision sweeps are calculated directly in Python from CAD geometry and shop rules.
- **Calibrated uncertainty.** With shop actuals (`MFGR_HISTORY_FILE`), run and setup times carry P10–P90 conformal prediction intervals (`mapie`); wide intervals or missing history flag the operation instead of pretending precision.
- **No silent releases.** Every edit, answer, confirmation, and gate waiver writes to an append-only SQLite audit log. Approval binds a named approver to a SHA-256 content hash, and `MFGR_INDEPENDENT_APPROVAL=1` enforces separation of duties ([docs/on-prem-itar.md](docs/on-prem-itar.md)).
- **Read-back verification.** Release to Carbon writes item, make method, operations, inspection plan, and attachments, then reads everything back; any diff fails the release.
- **Air-gapped by default.** Zero telemetry, external calls, or update checks ([docs/on-prem-itar.md](docs/on-prem-itar.md)).

## Status and roadmap

**Be clear before adopting:** OpenTraveler has **not** run in a real production shop yet. Example parts and calibration histories are synthetic; the drawing checker is our own; Carbon release is verified by direct DB writes to a self-hosted test instance (100/100) and an OpenAPI-validated HTTP mock (31/31), not a licensed production Carbon API key; and the 1,000-part testbench (29 Nov 2026) passed 112/1,000 with 951 escaped errors across six known categories. Full measured tables and open defects live in [docs/STATUS.md](docs/STATUS.md).

| Area | Current state | Open contributor work |
|---|---|---|
| Parts pipeline | Machined, sheet metal, weldments, composites, 3D-printed, buy/consumable | Cut the 951 testbench escapes ([`accuracy`](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3Aaccuracy), [#95–#100](https://github.com/jeranaias/opentraveler/issues/95)) |
| Projects & UI | Multi-project switcher, per-project readiness dashboards, sort/filter, scoped search, revision compare | Multi-user role UI ([#14](https://github.com/jeranaias/opentraveler/issues/14)) |
| Drawings | SVG/PDF/DXF + linter gate + harnesses, nests, tooling, shells, GAs, broken views | Family templates, far-side/aux views, inch sheets ([`drawings`](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3Adrawings), [#73–#90](https://github.com/jeranaias/opentraveler/issues/73), [plan](docs/drawing-architecture.md#community-work-items)) |
| Assemblies | `ASM-01..13` gates (incl. `ASM-13` topological threading & strict swept feasibility), exact TriBVH collision, shared-path 3D StepPlayer, proposer, DFA, booklets, kits, serial travelers | Starter process packs, floor-actual time learning ([docs/ASSEMBLY_RIGOR.md](docs/ASSEMBLY_RIGOR.md), [docs/ASSEMBLY_FEASIBILITY.md](docs/ASSEMBLY_FEASIBILITY.md)) |
| Units & shop setup | Inch exports (`?units=in`) and CSV shop/history import ([docs/shop-setup.md](docs/shop-setup.md)) | Full inch mode in UI & drawings ([#9](https://github.com/jeranaias/opentraveler/issues/9), [#86](https://github.com/jeranaias/opentraveler/issues/86)) |
| ERP & CAD integrations | Carbon `http`/`db`/`mock` backends + MCP server ([docs/mcp.md](docs/mcp.md)) | Live HTTP release on licensed Carbon ([#10](https://github.com/jeranaias/opentraveler/issues/10)); Onshape native drawings ([#11](https://github.com/jeranaias/opentraveler/issues/11), [plan](docs/onshape-plan.md)) |

## Carbon ERP

Three backends: `http` (official Carbon API v1 via durable retry queue for 429/5xx/drops; requires Carbon's `API_KEYS` entitlement), `db` (direct Postgres for self-hosted test instances only), and `mock` (default). Releases are idempotent.

<img alt="OT-1001 bill of process in Carbon ERP after DB test-backend release with empty read-back diff" src="docs/media/carbon-ot1001-bill-of-process.jpg" width="720">

<sub>OT-1001 in a self-hosted Carbon test instance (released 2026-11-29 via the DB test backend with drawing PDF/DXF attached and 0 read-back differences). Not affiliated with Carbon Manufacturing Systems; uses only Carbon's public interface.</sub>

## How it pairs with Datum

[Datum](https://github.com/jeranaias/datum) ([site & read-only demo](https://jeranaias.github.io/datum/)) tracks a hardware design's key parameters, analysis runs, staleness cascades, and 4-pillar release readiness in plain files committed beside your engineering code. **Datum is design to issue; OpenTraveler is issue to shop floor.**

- Datum freezes hashed design configurations (`datum issue`) and ingests OpenTraveler `ASM-01..13` assembly release gates (`ot_gates`, opened strictly read-only `mode=ro`) and shop-floor review findings (`ot_findings`) directly into its `Build & manufacturing` verification pillar.
- Both web apps and GitHub Pages sites share one engineering visual language (matched light/dark tokens and drafting-sheet documentation) so the pair reads as one tool family.

## Documentation

| Guide | Contents |
|---|---|
| [docs/README.md](docs/README.md) | Complete documentation index across all 24 guides |
| [docs/QUICKSTART.md](docs/QUICKSTART.md) | Clean-venv (`uv`) and Docker install, synthetic examples, REST API, auth proxy |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Module map, pipeline data flow, sandboxed geometry, web UI, test layout |
| [docs/STATUS.md](docs/STATUS.md) | Measured baselines (Carbon, 8/8 hero drawings, 1,000-part testbench) & honest gaps |
| [docs/ASSEMBLY_RIGOR.md](docs/ASSEMBLY_RIGOR.md) | `ASM-01..13` gates, exact TriBVH collision, StepPlayer, proposer, DFA, travelers |
| [docs/ASSEMBLY_FEASIBILITY.md](docs/ASSEMBLY_FEASIBILITY.md) | `ASM-13` strict swept paths, staging-cavity reachability & topological threading |
| [docs/native-drawing-types.md](docs/native-drawing-types.md) | Wire harnesses, CNC nests, tooling, composite/cylindrical shells, GAs, broken views |
| [docs/pilot-playbook.md](docs/pilot-playbook.md) | Evaluating OpenTraveler on five parts your shop has already built |
| [docs/images/README.md](docs/images/README.md) | Inventory of `1440x900` light/dark WebP captures and StepPlayer walkthrough GIF |
| [CHANGELOG.md](CHANGELOG.md) & [docs/RELEASE_NOTES.md](docs/RELEASE_NOTES.md) | Revision history and `v0.1.0` draft release notes |

## Licensing & contributing

- **License:** Apache-2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)). Dependencies are MIT/BSD/Apache-2.0 except OCCT (via OCP / build123d), dynamically loaded unmodified under LGPL-2.1 ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
- **Contributing:** Read [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and [SECURITY.md](SECURITY.md), or browse [good first issues](https://github.com/jeranaias/opentraveler/labels/good%20first%20issue) and [Discussions](https://github.com/jeranaias/opentraveler/discussions).
