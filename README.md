# OpenTraveler

OpenTraveler reads a STEP file and drafts a routing with setup and run times, an inspection plan and a 2D drawing. An engineer reviews and approves the draft, and Release writes it into [Carbon ERP](https://carbon.ms) and reads it back.

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![CI](https://github.com/jeranaias/opentraveler/actions/workflows/ci.yml/badge.svg)](https://github.com/jeranaias/opentraveler/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
[![Testbench](https://img.shields.io/endpoint?url=https%3A%2F%2Fjeranaias.github.io%2Fopentraveler%2Fstatus%2Ftestbench.json)](https://jeranaias.github.io/opentraveler/results/)

## Who it's for

Small and mid-size machine shops, and the manufacturing engineers in them, who turn customer CAD into routings, inspection plans and travelers by hand. OpenTraveler drafts that paperwork from the model; the engineer checks it, settles what the draft could not know, signs it and releases it to the ERP. Nothing reaches the shop floor without a named approval.

<img alt="Walkthrough: open OT-1003, step through its setups, settle its decisions, approve and release to a mock Carbon, then bulk-confirm a group on the Decisions page" src="docs/media/demo.gif" width="900">

<sub>Recorded from the sample-data build, the same one as the live demo.</sub>

**Try it in your browser:** [live demo](https://jeranaias.github.io/opentraveler/demo/) (sample data, runs entirely in the page, nothing is sent anywhere). Settle a part's decisions, approve it and release it to a mock Carbon.

## Where it stands

It works end to end on our eight example parts. It has not been used in a real shop yet: the parts are our own models, the time calibration in the tests uses synthetic history, and release to Carbon has been proven by direct database writes to a self-hosted instance, with the HTTP path tested against a mock. [docs/STATUS.md](docs/STATUS.md) has what is measured, how, and what is not proven; open work by area is in the [roadmap](#roadmap).

- **Try it now** if you want to tinker or contribute: the demo above, or `docker compose up --build` ([Quickstart](#quickstart)).
- **Evaluating it for a shop?** The [pilot playbook](docs/pilot-playbook.md) runs it on five parts you have already made, against your own routings, prints and job actuals.
- **Drawings:** all 8 sample sheets pass the drawing checker ([sheets](https://jeranaias.github.io/opentraveler/drawings/)). Next drawing work is open to contributors, from templates per part family to inch mode ([issues](https://github.com/jeranaias/opentraveler/issues?q=is%3Aissue+label%3Adrawings)).
- **Want to help?** Pick an area in the [roadmap](#roadmap), then read [CONTRIBUTING.md](CONTRIBUTING.md). Start with the [good first issues](https://github.com/jeranaias/opentraveler/labels/good%20first%20issue).

## The review UI

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/ui-parts-light.png">
  <img alt="Parts list: each draft as a card with its model, status, open decisions, cycle time, operation and check counts" src="docs/media/ui-parts-dark.png" width="900">
</picture>

<sub>Parts. Every draft waits for review before release.</sub>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/ui-review-light.png">
  <img alt="OT-1003 review: the 3D model coloured by setup next to the To decide list, one card per decision with its control" src="docs/media/ui-review-dark.png" width="900">
</picture>

<sub>A part opens on its **To decide** list: one card per decision, in shop language, with the control next to it. The model is coloured by setup.</sub>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/ui-decisions-light.png">
  <img alt="Decisions page: open decisions on all parts grouped by cause, one group expanded with its lines and a single reason field" src="docs/media/ui-decisions-dark.png" width="900">
</picture>

<sub>The **Decisions** page groups the same question across every part, so a shop-wide answer is given once: confirm a group, always accept a kind, or fix it at the source in Shop.</sub>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/ui-release-light.png">
  <img alt="Release dialog: six steps from part to read-back, all green, with the Carbon ids and Matches the approved draft, 0 differences" src="docs/media/ui-release-dark.png" width="640">
</picture>

<sub>Release writes the approved draft to Carbon in six steps, then reads it back and compares it; any difference fails the release.</sub>

<picture>
  <source media="(prefers-color-scheme: light)" srcset="docs/media/ui-shop-light.png">
  <img alt="Shop page: the sample shop's work centers with rates and limits" src="docs/media/ui-shop-dark.png" width="900">
</picture>

<sub>Shop: work centers, materials, finishes and suppliers, tools and review rules. The demo uses a sample shop.</sub>

## Example parts

Eight parts modelled for testing, from a machined bracket to a weldment and a bent sheet-metal chassis. Each runs through the whole pipeline; STEP files come from `examples/hero/make_all.py`.

<table><tr><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/robot_elbow_bracket_dark.png"><img alt="OT-1001 Robot elbow bracket" src="examples/hero/img/robot_elbow_bracket.png" width="200"></picture><br><sub><b>OT-1001</b> Robot elbow bracket</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/gearbox_housing_dark.png"><img alt="OT-1002 Gearbox housing" src="examples/hero/img/gearbox_housing.png" width="200"></picture><br><sub><b>OT-1002</b> Gearbox housing</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/quad_motor_mount_dark.png"><img alt="OT-1003 Quad motor mount" src="examples/hero/img/quad_motor_mount.png" width="200"></picture><br><sub><b>OT-1003</b> Quad motor mount</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/spindle_shaft_dark.png"><img alt="OT-1004 Spindle shaft" src="examples/hero/img/spindle_shaft.png" width="200"></picture><br><sub><b>OT-1004</b> Spindle shaft</sub></td></tr><tr><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/sheet_enclosure_dark.png"><img alt="OT-1005 Sheet-metal chassis" src="examples/hero/img/sheet_enclosure.png" width="200"></picture><br><sub><b>OT-1005</b> Sheet-metal chassis</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/heatsink_block_dark.png"><img alt="OT-1006 Finned heatsink" src="examples/hero/img/heatsink_block.png" width="200"></picture><br><sub><b>OT-1006</b> Finned heatsink</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/pump_hub_dark.png"><img alt="OT-1007 Pump coupling hub" src="examples/hero/img/pump_hub.png" width="200"></picture><br><sub><b>OT-1007</b> Pump coupling hub</sub></td><td align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="examples/hero/img/welded_bracket_dark.png"><img alt="OT-1008 Welded clevis" src="examples/hero/img/welded_bracket.png" width="200"></picture><br><sub><b>OT-1008</b> Welded clevis</sub></td></tr></table>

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

A line marked `ready` has passed every check we have; everything else carries a reason the engineer can act on. The checks still miss things: the testbench counts every wrong value marked ready (see Testbench below).

- **Numbers come from code.** Times, dimensions and tolerances are calculated from geometry, shop data and fitted models. A language model never writes a number.
- **Every line has a reason or a pass.** A characteristic whose tolerance comes from shop defaults rather than the print is marked `source: default` and is not ready until the engineer confirms it.
- **Calibrated confidence.** With shop history, run and setup times carry a P10-P90 prediction interval. If the interval is wider than 60% of the estimate (`MAX_INTERVAL` in `mfgr/routing/draft.py`, not yet configurable per shop), or the estimates disagree, the operation is flagged. Without history every time is flagged.
- **Cross-checks.** Every hole on the drawing has a characteristic, every characteristic has an operation, every operation fits its work center. A missing link blocks `ready`.
- **Missing inputs become questions.** No material or lot size means the draft asks instead of guessing.
- **Nothing is released without a named approval**, and approval is refused while a line is flagged unless the engineer accepts it by name.
- **Release is read back.** Item, make method, operations and inspection plan are read back from Carbon and compared with the draft. A non-empty diff fails the release.
- **Testbench.** Parts with known answers run end to end, and escaped errors (a wrong value marked `ready`) are counted. The 29 Nov 2026 run over 1000 generated parts: 112 passed, 951 escaped errors in six named categories (most are plate thickness drafted as a body size, and pockets read between welded plates), first-pass yield 0%. Breakdown on the [results page](https://jeranaias.github.io/opentraveler/results/); cutting them is open work ([#8](https://github.com/jeranaias/opentraveler/issues/8)).

<details>
<summary>What a reviewer sees for a flagged line (format example, not output from a run)</summary>

```
OP 20  VMC setup 2 (bottom)          setup 35 min   run 6.4 min   FLAGGED
       reason: 2 holes have no access direction from setup 1 or 2; check fixturing
C014   Bore dia 47.000 +0.025/-0.000  bore gauge     every part   FLAGGED
       reason: tolerance from default (no PMI in STEP)
```
</details>

## Roadmap

Module-by-module state and measured results: [docs/STATUS.md](docs/STATUS.md). Each item below links its issues; every issue names its entry files and what "done" means.

**Done in v0.1**

- STEP to routing, inspection plan and ballooned 2D drawing, with engineer review and named approval.
- Release to Carbon with full read-back; OT-1001 released to a self-hosted test Carbon with its checked drawing attached.
- All 8 sample drawing sheets pass the drawing checker; CI redraws, lints and renders every sheet on each pull request.
- Testbench of 1000 generated parts with known answers, published by category.

**Now: open to contributors**

| Area | What is wanted | Where |
|---|---|---|
| Assemblies | Rigorous assembly release gates (ASM-08..12), deterministic proposer, DFA report with change-request export, builder-view work instructions and traveler actuals; next: starter process packs, floor-actual learning and optional AI drafting tools | [assembly rigor](docs/ASSEMBLY_RIGOR.md) · [sequence schema](docs/assembly-sequence.md) |
| Accuracy | Cut the 951 testbench escapes, one issue per category: plate thickness read as body size (383), weld gaps read as pockets (308), step heights (153), keyway depth (103), PCD rounding, datum placement | [`accuracy`](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3Aaccuracy) · [#95-#100](https://github.com/jeranaias/opentraveler/issues/95) |
| Drawings | Templates per part family (turned, prismatic, casting, sheet metal, weldment), far-side and auxiliary views, inch mode on the sheet, dimension-graph closure, global placement, linter gaps | [`drawings`](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3Adrawings) · [#73-#90](https://github.com/jeranaias/opentraveler/issues/73) · [architecture](docs/drawing-architecture.md#community-work-items) |
| Shop data | Material aliases, testbench generator finishes, compose settings | [`good first issue`](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3A%22good+first+issue%22) |
| Carbon | A live HTTP release against a licensed Carbon instance | [#10](https://github.com/jeranaias/opentraveler/issues/10) |
| Units | Full inch mode in drafts, the review UI and drawings | [#9](https://github.com/jeranaias/opentraveler/issues/9), [#86](https://github.com/jeranaias/opentraveler/issues/86) |
| Pilot | Run it on five parts your shop has already made and report the numbers | [pilot playbook](docs/pilot-playbook.md) · [part drafts badly](https://github.com/jeranaias/opentraveler/issues/new?template=part_drafts_badly.yml) |

**Next**

- Native Onshape drawings, built from the shop's own template ([#11](https://github.com/jeranaias/opentraveler/issues/11), [plan](docs/onshape-plan.md)); Onshape auth and part read ([#12](https://github.com/jeranaias/opentraveler/issues/12)) and a connection card in Settings ([#13](https://github.com/jeranaias/opentraveler/issues/13)).
- User and role management beyond the approver list ([#14](https://github.com/jeranaias/opentraveler/issues/14)).

**Not proven yet:** no real shop has used it; times are calibrated on synthetic history; the drawing checker is our own; Carbon release is proven through direct database writes and an HTTP mock, not a live API. See [docs/STATUS.md](docs/STATUS.md).

## Carbon ERP

- Three backends: `http` (the official Carbon API v1; needs an API key, which needs Carbon's API_KEYS entitlement, not included in the community edition), `db` (direct Postgres, for a self-hosted test instance only) and `mock` (default; used by the tests and the demo).
- The HTTP backend sends releases through a durable queue and retries throttled (429) and failed (5xx, dropped) calls with backoff. The 31/31 HTTP run against the mock injected those faults ([docs/STATUS.md](docs/STATUS.md)).
- Release is idempotent: releasing the same draft twice creates no duplicates.

<img alt="OT-1001 bill of process in Carbon's own interface after release through the DB test backend, on a self-hosted Carbon instance" src="docs/media/carbon-ot1001-bill-of-process.jpg" width="720">

<sub>OT-1001 in Carbon's own interface, self-hosted, re-released through the DB test backend on 2026-11-29 from the current draft, approved by a named engineer, read-back diff empty. Released with its drawing attached (PDF and DXF of the sheet that passed the drawing checker in round 26), now make-method version 4.</sub>

Works with Carbon ERP; not affiliated with Carbon Manufacturing Systems. No Carbon code is used; Carbon is AGPL and this project only uses its public interface (table, column and route names).

## Licensing

- Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
- Dependencies are permissive (MIT, BSD, Apache-2.0). The one exception is OCCT (via OCP / build123d), which is LGPL-2.1 and is used unmodified as a dynamically loaded library. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md); questions go to [Discussions](https://github.com/jeranaias/opentraveler/discussions). Open work by area is in the [roadmap](#roadmap); comment on an issue before starting so it can be assigned.
