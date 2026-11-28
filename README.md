# OpenTraveler

OpenTraveler reads a STEP file and drafts a routing with setup and run times, an inspection plan and a 2D drawing. An engineer reviews and approves the draft, and Release writes it into [Carbon ERP](https://carbon.ms) and reads it back.

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![CI](https://github.com/jeranaias/opentraveler/actions/workflows/ci.yml/badge.svg)](https://github.com/jeranaias/opentraveler/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
[![Testbench](https://img.shields.io/endpoint?url=https%3A%2F%2Fjeranaias.github.io%2Fopentraveler%2Fstatus%2Ftestbench.json)](https://jeranaias.github.io/opentraveler/results/)

## Build in public: status and dates

Live tracker: [milestones](https://github.com/jeranaias/opentraveler/milestones) and [issues](https://github.com/jeranaias/opentraveler/issues). Dates below are targets and move in the open there. Module by module state is under [Status](#status).

| | What | When |
|---|---|---|
| **Works today** | STEP in; draft routing with setup and run times and an inspection plan for all 8 example parts; review UI with named approval; release to Carbon with read-back (DB test backend, 100/100 against a self-hosted Carbon); exports: AS9102 Forms 1-3, traveler PDF, QIF 3, quote CSV | on `main` now |
| **Works today** | Two sample drawing sheets pass the drawing checker: pump hub OT-1007 and spindle OT-1004, rendered from the drawing work under review, which lands on `main` with the remaining sheets ([round 12](docs/reviews/round-12.md), [sheets](https://jeranaias.github.io/opentraveler/drawings/)) | now |
| **v0.1 first release** | Decisions page with grouped bulk confirm and shop-level "always accept" rules ([#1](https://github.com/jeranaias/opentraveler/issues/1)); shop settings that clear outside-processing supplier/lead-time, workholding and heat-treat decisions ([#2](https://github.com/jeranaias/opentraveler/issues/2)); Carbon floor pack: setup sheet with a setup image in each operation's work instructions, tooling per operation, inspection plan labelled with the drawing's balloon numbers and engineer wording, pass/fail checks as Checkbox, in-process checks as operation steps, traveler PDF and AS9102 Forms 1-3 attached ([#3](https://github.com/jeranaias/opentraveler/issues/3)); OT-1001 re-released into the self-hosted test Carbon with a named approver ([#4](https://github.com/jeranaias/opentraveler/issues/4)) | **Sun 29 Nov 2026** |
| In progress | Drawings: robot bracket OT-1001, welded clevis OT-1008, heatsink OT-1006 ([#6](https://github.com/jeranaias/opentraveler/issues/6)) | 29-30 Nov |
| In progress | Drawings: gearbox OT-1002, quad motor mount OT-1003, chassis OT-1005 ([#7](https://github.com/jeranaias/opentraveler/issues/7)) | week of 30 Nov |
| In progress | Testbench rerun with published results ([#8](https://github.com/jeranaias/opentraveler/issues/8)); earlier figures withdrawn | week of 30 Nov |
| Planned | Full inch mode in drafts, review UI and drawings ([#9](https://github.com/jeranaias/opentraveler/issues/9)); exports already display inches | December 2026 |
| Planned | Native Onshape drawings ([#11](https://github.com/jeranaias/opentraveler/issues/11)): [phased plan](docs/onshape-plan.md), roughly 18-19 engineer-weeks; P0 (auth + read part) starts December 2026 | after v0.1 |
| Planned | Onshape connection card in Settings ([#13](https://github.com/jeranaias/opentraveler/issues/13)); user and role management beyond the approver list ([#14](https://github.com/jeranaias/opentraveler/issues/14)) | after v0.1 |
| Waiting | Live HTTP release against a licensed Carbon instance ([#10](https://github.com/jeranaias/opentraveler/issues/10)) | when an instance with API keys is available |

### Try it now, or wait?

- **Tinkerers and contributors: try it now.** `docker compose up --build` (see [Quickstart](#quickstart)), then upload one of the example STEP files or your own. The review UI, routing, inspection plan, release to the mock Carbon and the exports work today.
- **Evaluating it for a shop: wait for Mon 30 Nov.** Three more drawing sheets, the Decisions page, shop settings and the Carbon floor pack land Sun 29 - Mon 30 Nov. That is the complete first-release experience; the last three sheets follow the week of 30 Nov.
- Want to help? [CONTRIBUTING.md](CONTRIBUTING.md) and the [good first issues](https://github.com/jeranaias/opentraveler/labels/good%20first%20issue).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/robot_elbow_bracket_dark.png">
  <img alt="OT-1001, a robot arm elbow link bracket in 6061-T6, one of the eight example parts" src="examples/hero/img/robot_elbow_bracket.png" width="720">
</picture>

<img alt="Review UI: open OT-1001, step through its machining setups, select a flagged line, approve and release to a mock Carbon backend" src="docs/media/demo.gif" width="720">

<sub>The review UI in mock mode, recorded from the mock build (`web/`) before the routing accuracy fixes; its operation and check counts are from that earlier draft, not the current one below. Open a part, step through its setups, select a flagged line, approve, release.</sub>

## Measured so far

| What | Result | Source |
|---|---|---|
| Releases through the DB test backend (self-hosted Carbon, direct database) | **100 / 100** passed, empty read-back diff; median 83 ms, p95 107 ms per release | [`docs/status/carbon_db.json`](docs/status/carbon_db.json) |
| Releases through the HTTP backend against a mock validated request-by-request against Carbon's live OpenAPI spec | **31 / 31** passed | [`docs/status/carbon_http.json`](docs/status/carbon_http.json) |
| Carbon, API and MCP tests in the DB run (9 test files) | **76 / 76** passed | [`docs/status/carbon_db.json`](docs/status/carbon_db.json) |
| Example part OT-1001 released end to end (DB test backend, 2026-11-27) | item, make method and inspection plan written to self-hosted Carbon, read-back diff empty. That release used the earlier draft (11 operations, 95 characteristics) and recorded 2 open flags: no supplier process mapped for the outside-processing op, and the stock material not mapped to a Carbon material item. Re-release of the current draft with a named approver lands in v0.1, Sun 29 Nov ([#4](https://github.com/jeranaias/opentraveler/issues/4)) | [`docs/status/carbon_db.json`](docs/status/carbon_db.json); screenshot below |
| Example parts drafted by the pipeline at a16fcec | 8 of 8 drafted: 651 B-rep faces, 314 features, routing and inspection plan for each (table below) | `examples/hero/site_assets.py` |
| Tests collected on main at a16fcec | 393 | `pytest --collect-only` |

In the DB run, the release mix is 25 parts, each released new, re-released unchanged, re-released with a routing change and re-released unchanged again. Each release also writes a stock line, outside-processing terms and the approval record. Release writes, then reads everything back and compares it with the approved draft; any difference fails the release.

<img alt="OT-1001 bill of process in Carbon's own interface after release through the DB test backend, on a self-hosted Carbon instance" src="docs/media/carbon-ot1001-bill-of-process.jpg" width="720">

<sub>OT-1001 in Carbon's own interface: a real self-hosted Carbon instance, released through the DB test backend, 2026-11-27. The routing is that run's draft; routing times are still being calibrated.</sub>

### Example part drafts

Routing and inspection plan for each example part, drafted by `mfgr.pipeline` at a16fcec (2026-11-28) with the demo shop's rates and no shop history. Times are physics and standard-data estimates, so every operation is flagged "no shop history supplied" until a shop's own job actuals calibrate it. Questions are the inputs the draft asks for, such as a material the demo shop does not stock.

| Part | Ops | Setups | Characteristics | Setup min (lot) | Run min / part | Machine min / part | Questions |
|---|---|---|---|---|---|---|---|
| OT-1001 | 8 | 2 | 31 (4 critical) | 210 | 14.0 | 27.2 | 0 |
| OT-1002 | 8 | 3 | 65 (7 critical) | 278 | 20.9 | 135.8 | 3 |
| OT-1003 | 10 | 4 | 35 (6 critical) | 316 | 11.4 | 16.6 | 0 |
| OT-1004 | 7 | 2 | 34 (6 critical) | 164 | 9.9 | 16.8 | 3 |
| OT-1005 | 6 | none (laser, brake) | 54 (6 critical) | 113 | 20.2 | 21.7 | 3 |
| OT-1006 | 8 | 2 | 33 (4 critical) | 192 | 15.3 | 195.6 | 1 |
| OT-1007 | 9 | 4 | 24 (7 critical) | 282 | 13.6 | 27.6 | 2 |
| OT-1008 | 10 | 5 | 33 (3 critical) | 340 | 15.0 | 40.1 | 3 |

<sub>No live HTTP run exists yet: live API keys need Carbon's API_KEYS entitlement, which the community edition lacks. HTTP numbers above come from a mock that validates each request against Carbon's live OpenAPI spec.</sub>

## The review UI

Screenshots of the review UI in mock mode (mock Carbon backend), taken before the routing accuracy fixes: the operation and check counts shown are from the earlier draft. Light versions are in [`docs/media/`](docs/media/).

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/ui-parts-light.png">
  <img alt="Parts list: each draft as a card with its model, status, flagged lines, cycle time, operation and check counts" src="docs/media/ui-parts-dark.png" width="900">
</picture>

<sub>Parts list. Every draft waits for review before release.</sub>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/ui-review-light.png">
  <img alt="Draft review for OT-1001: 3D model coloured by setup with the approach direction, lot timeline and routing with estimate ranges and flagged lines" src="docs/media/ui-review-dark.png" width="900">
</picture>

<sub>Draft review: the model, coloured by setup, next to the lot timeline and the routing. A flagged line opens with its reason and its estimates.</sub>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/ui-release-light.png">
  <img alt="Release dialog: six steps from part to read-back, ending with the Carbon ids for the part, make method, operations and inspection plan" src="docs/media/ui-release-dark.png" width="520">
</picture>

<sub>Release: six steps, then the ids the mock Carbon backend returned and the read-back result.</sub>

## Quickstart

```sh
git clone https://github.com/jeranaias/opentraveler && cd opentraveler
docker compose up --build              # API + review UI on http://localhost:8000, mock Carbon
uv run python examples/hero/make_all.py   # 8 example STEP files in examples/hero/out/
```

The second command needs [uv](https://docs.astral.sh/uv/) (it installs the Python dependencies on first run); the first needs only Docker.

Open http://localhost:8000, upload a STEP file from `examples/hero/out/`, answer the draft's questions, review the flagged lines, approve and release. Releases go to an in-process mock Carbon unless you set a backend. The first `--build` takes a few minutes; later starts take seconds.

To release into a real Carbon:

```sh
CARBON_BACKEND=http CARBON_API_URL=https://your-carbon-host CARBON_API_KEY=your-api-key docker compose up
```

More in [docs/QUICKSTART.md](docs/QUICKSTART.md): the HTTP flow step by step, every endpoint, local development without Docker, and the MCP server (`docker compose --profile mcp up`).

## Built for real shops

| | What it is |
|---|---|
| [Pilot playbook](docs/pilot-playbook.md) | Five parts you have already made, measured against your routings, prints and job actuals. You set the pass rule before you start. |
| [Shop setup](docs/shop-setup.md) | Work centers, rates and materials as CSV, and job history exported from your ERP. Replaces the fictional demo shop. |
| [AS9102 Forms 1-3](docs/exports.md#as9102) (.xlsx) | Form 3 has one row per characteristic, numbered by balloon. Serial, PO and signatures are left blank for you. |
| [Shop-floor traveler](docs/exports.md#traveler) (PDF) | Operations, lot hours, sign-off columns, checks by operation and a barcode. Watermarked NOT APPROVED until approval. |
| [QIF 3 characteristics](docs/exports.md#qif-3) | Seeds a CMM program's characteristic list. No product geometry or datum frame yet. |
| [Quote sheet](docs/exports.md#quote) (CSV) | Setup and run cost per operation, cost per part at 1, 5, 25 and 100. Material and outside processing are left blank. |
| [On-prem, air-gapped, ITAR / CUI](docs/on-prem-itar.md) | No telemetry, model calls or update checks. The only outbound connection is the Carbon backend you configure. Not legal advice. |
| [Revisions and ECOs](docs/revision-eco.md) | Approval is signed with a content hash. Editing a released draft creates a new revision. Lists what an ECO process still needs. |

**Units:** exports display inches today (`?units=in`; limits converted and rounded inward). Drafts, the review UI and drawings are in millimetres; full inch mode is [planned](docs/units-imperial.md) for December 2026 ([#9](https://github.com/jeranaias/opentraveler/issues/9)).

## Pipeline

```mermaid
flowchart LR
  A[STEP file] --> B[Geometry<br/>features, stock, setups]
  B --> C[Routing<br/>operations, setup + run times]
  B --> D[Inspection plan<br/>characteristics, gauges]
  C --> D
  D --> E[Drawing<br/>views, dimensions, balloons]
  C & D & E --> F{Engineer review}
  F -- edit / answer / flag --> F
  F -- approve --> G[Release]
  G --> H[(Carbon ERP)]
  H -- read back --> I[Diff empty?]
```

## How it stays right

No error passes silently: a line marked `ready` has passed every check, and everything else carries a reason the engineer can act on.

- **Numbers come from code.** Times, dimensions and tolerances are calculated from geometry, shop data and fitted models. A language model never writes a number.
- **Every line has a reason or a pass.** A characteristic whose tolerance comes from shop defaults rather than the print is marked `source: default` and is not ready until the engineer confirms it.
- **Calibrated confidence.** With shop history, run and setup times carry a P10-P90 prediction interval. If the interval is wider than 60% of the estimate (`MAX_INTERVAL` in `mfgr/routing/draft.py`, not yet configurable per shop), or the estimates disagree, the operation is flagged. Without history every time is flagged.
- **Cross-checks.** Every hole on the drawing has a characteristic, every characteristic has an operation, every operation fits its work center. A missing link blocks `ready`.
- **Missing inputs become questions.** No material or lot size means the draft asks instead of guessing.
- **Nothing is released without a named approval**, and approval is refused while a line is flagged unless the engineer accepts it by name.
- **Release is read back.** Item, make method, operations and inspection plan are read back from Carbon and compared with the draft. A non-empty diff fails the release.
- **Testbench.** Parts with known answers run end to end, and escaped errors (a wrong value marked `ready`) are counted. Earlier results were withdrawn after the accuracy fixes; the rerun will be published on the [results page](https://jeranaias.github.io/opentraveler/results/) the week of 30 Nov ([#8](https://github.com/jeranaias/opentraveler/issues/8)).

<details>
<summary>What a reviewer sees for a flagged line (format example, not output from a run)</summary>

```
OP 20  VMC setup 2 (bottom)          setup 35 min   run 6.4 min   FLAGGED
       reason: 2 holes have no access direction from setup 1 or 2; check fixturing
C014   Bore dia 47.000 +0.025/-0.000  bore gauge     every part   FLAGGED
       reason: tolerance from default (no PMI in STEP)
```
</details>

## Status

| Area | State |
|---|---|
| Canonical data model and module contracts | Works |
| Example parts (8 STEP models with metadata) | Works |
| Geometry: features, stock, setups, per-face GLB | Works on the example parts; testbench scoring in progress |
| Routing with setup and run times | Drafts all 8 example parts (table above). Times are physics estimates until shop history calibrates them |
| Inspection plan | Drafts all 8 example parts, with print requirements, datums and feature control frames |
| 2D drawing (SVG, PDF, DXF) | 2 of 8 sample sheets pass the drawing checker (pump hub OT-1007, spindle OT-1004; rendered from the drawing work under review, which is not yet on `main`). The other 6: ETA 29-30 Nov and week of 30 Nov. Sheets are published only after they pass |
| Release to Carbon with read-back diff | DB test backend: 100/100 against self-hosted Carbon. HTTP backend: tested against a mock validated against Carbon's OpenAPI spec; live HTTP run when an instance with API keys is available. Carbon floor pack lands in v0.1 (29 Nov) |
| API and MCP server | Works (part of the 76/76 above) |
| Review web UI | Works, served by `docker compose up` on :8000; screenshots above are from the mock build. Decisions page and shop settings land in v0.1 (29 Nov) |
| Docker compose | Works (`docker compose up --build`) |
| Exports: AS9102 Forms 1-3, traveler PDF, QIF 3, quote CSV | Work on any draft; unapproved drafts are marked. QIF has characteristics only |
| Inch units | In exports today; full inch mode December 2026 |
| Testbench with published results | Rerun after the accuracy fixes, week of 30 Nov; earlier results withdrawn |
| Sheet metal | Bends and flat pattern detected; routes laser cut and brake forming |
| Weldments | Weld beads, gussets and weld callouts detected; such parts are flagged "possible weldment, route needs engineer" instead of routed as one machined body. Multi-member models get a fit-up, tack and weld op with sizes estimated from member contacts, flagged until taken from the weld symbols |
| Learning from job actuals and reviewer edits | Job actuals become history rows (`python -m mfgr.shopio history`). Review edits to times feed calibration only when `MFGR_HISTORY_EDITS=1` ([docs/calibration-from-review.md](docs/calibration-from-review.md)) |

### Next: drawings inside Onshape

Planned, after v0.1: roughly 18-19 engineer-weeks in six phases ([docs/onshape-plan.md](docs/onshape-plan.md)); P0 (auth + read part) starts December 2026. OpenTraveler plans the drawing as it does today (views, dimensions, tolerances, datums, GD&T, notes), then builds it as a native Onshape Drawing from the shop's own drawing template:

- Views: base, projected, section, detail, isometric.
- Associative dimensions tied to model edges, with every tolerance type: limits, basic, deviation, fits.
- Datum symbols and targets, feature control frames, surface finish, hole callouts, centerlines and centermarks, notes, BOM and revision tables. Title block filled from part properties.
- Every placed item is checked against the plan, nothing is left dangling, and a PDF is exported.
- The engineer reviews it against the company drafting standard, adds what the API cannot place (hole tables) and releases in Onshape as usual.

It uses Onshape's public REST API; no Onshape code is used.

### After v0.1

- An Onshape connection card in Settings ([#13](https://github.com/jeranaias/opentraveler/issues/13)).
- User and role management beyond the approver list: single sign-on groups mapped to who may approve and release ([#14](https://github.com/jeranaias/opentraveler/issues/14)).

## Carbon ERP

- Three backends: `http` (the official Carbon API v1; needs an API key, which needs Carbon's API_KEYS entitlement, not included in the community edition), `db` (direct Postgres, for a self-hosted test instance only) and `mock` (default; used by the tests and the demo).
- The HTTP backend sends releases through a durable queue and retries throttled (429) and failed (5xx, dropped) calls with backoff. The 31/31 HTTP run above injected those faults.
- Release is idempotent: releasing the same draft twice creates no duplicates.

Works with Carbon ERP; not affiliated with Carbon Manufacturing Systems. No Carbon code is used; Carbon is AGPL and this project only uses its public interface (table, column and route names).

## Licensing

- Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
- Dependencies are permissive (MIT, BSD, Apache-2.0). The one exception is OCCT (via OCP / build123d), which is LGPL-2.1 and is used unmodified as a dynamically loaded library. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md); questions go to [Discussions](https://github.com/jeranaias/opentraveler/discussions). The live tracker is the [milestones page](https://github.com/jeranaias/opentraveler/milestones).
