# Status

What works today, what has been measured and how, and what has not been proven yet. Open contributor work by area: [README roadmap](../README.md#status-and-roadmap).

## Not proven yet

Read this first if you are evaluating OpenTraveler for a shop.

- **No real shop has used it.** The eight hero parts, printed parts, and synthetic assemblies (`EX-CART-100`, `SYN-*`) are our own models, and the calibration history in the tests is synthetic (physics estimate × bias × noise). No machinist or real job actuals have checked the times yet. Use the [pilot playbook](pilot-playbook.md) to benchmark five parts your shop has already made.
- **The drawing checker is ours.** A sheet "passes" when our own SVG linter (`mfgr.drawing_lint`) and a visual review pass both find `0` critical, `0` major, and at most `2` minor findings ([checklist](drawing-checklist.md), [reviews](reviews/)). No outside drafter has reviewed the sheets.
- **Carbon release is proven only via direct DB writes and an OpenAPI-validated HTTP mock.** The 100/100 DB run writes directly to a self-hosted Carbon Postgres instance. The 31/31 HTTP run exercises the official API v1 client and retry queue against a mock validated against Carbon's OpenAPI spec; a live HTTP test needs Carbon's `API_KEYS` entitlement ([#10](https://github.com/jeranaias/opentraveler/issues/10)).

## Measured baselines

| What | Result | Source |
|---|---|---|
| Releases through DB test backend (self-hosted Carbon, direct Postgres writes) | **100 / 100** passed, empty read-back diff; median `82.9 ms`, p95 `106.6 ms` | [`status/carbon_db.json`](status/carbon_db.json) |
| Releases through HTTP backend against OpenAPI-validated Carbon mock with injected `429`/`5xx`/drop faults | **31 / 31** passed (`1,072` requests, `886` request bodies validated, `0` drift) | [`status/carbon_http.json`](status/carbon_http.json) |
| Carbon, API, and MCP test files in DB run (9 files) | **76 / 76** passed | [`status/carbon_db.json`](status/carbon_db.json) |
| Published hero drawing sheets on `main` (rounds 25–30) | **8 / 8** passed the checker (`OT-1001`..`OT-1008`, score `<= 1` each); see release-branch note below | [`status/drawings.json`](status/drawings.json), [`drawings/scoreboard.json`](drawings/scoreboard.json), [sheets](https://jeranaias.github.io/opentraveler/drawings/) |
| Testbench, 1,000 generated parts with known answers (29 Nov 2026) | **112 / 1,000** passed; **951** escaped errors (wrong value marked `ready`); first-pass yield **0.0%**; **1,000 / 1,000** clean releases (`997` killed mid-flight and resumed). Escapes: 383 plate thickness as body size, 308 weld gaps as pockets, 153 step heights, 103 shaft keyway depth missing, 3 PCD rounding, 1 gusset datum | [`status/testbench.json`](status/testbench.json), [results page](https://jeranaias.github.io/opentraveler/results/) |
| Python test suite (`pytest -m "not soak"` on release stack) | **1,081 / 1,097** passed, **16** skipped (optional DB/env tests), **0** failed | `tests/` |
| Frontend static checks (`npm run typecheck` + `npm test` on release stack) | `0` TypeScript errors; **50 / 50** unit tests passed | `web/tests/*.test.ts` |
| Python lint (`ruff check src tests scripts examples web/scripts`) | `0` errors | `pyproject.toml` |

> **Hero drawing gate note:** On the published `main` baseline (rounds 25–30), all 8 hero sheets passed the drawing checker. On this release stack, drafting all 8 synthetic hero parts through `mfgr.pipeline` with default rules passes `mfgr.drawing_lint` (`0` critical, `0` major, `<= 2` minor) on 6 of 8 parts (`OT-1001`, `OT-1002`, `OT-1003`, `OT-1005`, `OT-1006`, `OT-1008`), while live API uploads with full `meta.json` print tolerances flag acceptance-checking items on parts where drawing geometry-vs-feature checks remain strict; regressions against `docs/drawings/scoreboard.json` are gated by `.github/workflows/drawings.yml`.

In the Carbon DB run, 25 parts are each released new, re-released unchanged, re-released with a routing change, and re-released unchanged again; every release reads back and compares against the approved draft.

<img alt="OT-1001 bill of process in Carbon ERP after release through the DB test backend on a self-hosted Carbon instance" src="media/carbon-ot1001-bill-of-process.jpg" width="720">

<sub>OT-1001 in a self-hosted Carbon instance, released 2026-11-29 through the DB test backend with drawing PDF and DXF attached and 0 read-back differences.</sub>

## By area

| Area | State |
|---|---|
| Geometry (`mfgr.geometry`) | Sandboxed OCCT subprocess with timeout/memory caps; OBB thickness, features, stock, setups, faceted prismatic bores, multi-source loaders, per-face `model.glb` |
| Process families (`mfgr.families`) | Built-in `machined` (milled, turned, sheet metal, weldment), `routed_panel`, `printed` (FDM/SLS/MJF), `moulded_shell`, `wound_tube`, `cored_control_surface`, facility/envelope routing, batch cures, plus `buy` receiving plans and `consumable` specs |
| Routing & calibration (`mfgr.routing`) | Physics/standard-data setup and run times; conformal P10–P90 intervals (`mapie`) when shop history is imported (`python -m mfgr.shopio`); opt-in learning from reviewer edits (`MFGR_HISTORY_EDITS=1`, [calibration-from-review.md](calibration-from-review.md)) |
| Inspection plan (`mfgr.inspection`) | Print requirements, PMI, shop general tolerances, datums, GD&T, pattern grouping, gauges, and sampling bound to drawing balloons |
| 2D part drawings & linter (`mfgr.drawing`, `mfgr.drawing_lint`) | Third-angle SVG/PDF/DXF sheets with checker gate (`TOL-18`, `LAY-14`, `CON-02/03`, `CMP-04`, `TBN-05`); CI runs the 8-part matrix on drawing PRs and blocks published-sheet regressions |
| Native drawing types (`mfgr.harness`, `mfgr.drawing.*`, `mfgr.assembly.*`) | ASME Y14.44 3-sheet wire harnesses (`HAR-01..06`), manufacturing nest layouts (`NST-01..05`), tooling assemblies, cylindrical/composite shells, multi-body kits, source-control sheets, multi-view General Arrangements, broken views, and ISO 5455 >=40% view-scale selection ([native-drawing-types.md](native-drawing-types.md)) |
| Assemblies (`mfgr.assembly`) | EBOM/MBOM accounting (`ASM-01..07`) + blocking physical/shop-floor gates (`ASM-08..13`), exact TriBVH surface distance, ease-out swept collision & `ASM-13` strict swept-path / topological threading feasibility checks, shared canonical StepPlayer paths, deterministic geometry proposer, DFA report & `opentraveler.change_request/1` export, named audited waivers, attended-labour vs unattended-cure roll-ups, multi-sheet drawings, work instruction booklets, kit pick sheets, and serial travelers with `actual_min` ([ASSEMBLY_RIGOR.md](ASSEMBLY_RIGOR.md), [ASSEMBLY_FEASIBILITY.md](ASSEMBLY_FEASIBILITY.md)) |
| Multi-project & Review UI (`mfgr.api.projects`, `web/`) | Light/dark React + Three.js UI: global **Project Switcher** with inline filter/sort, per-project readiness dashboards & shop usage telemetry, Parts list, per-part **To decide** / Routing / Inspection / Drawing / History tabs, cross-part **Decisions**, **Assemblies** with collision-on 3D StepPlayer, **Compare**, **Releases**, **Shop**, and **Settings** |
| Exports & TDP (`mfgr.exports`, `mfgr.api.package_zip`) | Read-only idempotent `GET` (and audited `POST`) for AS9102 Forms 1–3 `.xlsx`, traveler PDF, QIF 3 XML (characteristics only), multi-currency quote CSV, 3MF/STL print plates, part shop packet ZIP, and project TDP `package.zip` with `MANIFEST_SHA256.json` ([exports.md](exports.md)) |
| Carbon ERP & MCP (`mfgr.carbon`, `mfgr.mcp`) | `http`, `db`, and `mock` backends with durable retry queue and read-back diff; stdio and HTTP MCP server wrapping the REST API ([carbon.md](carbon.md), [mcp.md](mcp.md)) |
| Units | Exports and shop CSV import support inches (`?units=in`, inward-rounded limits); full inch mode in drafts, UI, and drawings is open work ([units-imperial.md](units-imperial.md)) |

## Planned

| What | Tracking |
|---|---|
| Clear the 951 testbench escapes across the 6 documented categories | [`accuracy`](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3Aaccuracy) · [#95–#100](https://github.com/jeranaias/opentraveler/issues/95) |
| Drawing family templates, far-side/auxiliary views, inch sheets, dimension-graph closure | [`drawings`](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3Adrawings) · [#73–#90](https://github.com/jeranaias/opentraveler/issues/73) |
| Full inch mode across drafts, review UI, and drawings | [#9](https://github.com/jeranaias/opentraveler/issues/9), [#86](https://github.com/jeranaias/opentraveler/issues/86) |
| Assembly starter process packs and floor-actual time learning | [ASSEMBLY_RIGOR.md](ASSEMBLY_RIGOR.md) |
| Live HTTP release against a licensed Carbon instance | [#10](https://github.com/jeranaias/opentraveler/issues/10) |
| Native Onshape drawings, auth/part read, and Settings connection card | [#11](https://github.com/jeranaias/opentraveler/issues/11)–[#13](https://github.com/jeranaias/opentraveler/issues/13), [onshape-plan.md](onshape-plan.md) |
| User and role management beyond proxy/static approver lists | [#14](https://github.com/jeranaias/opentraveler/issues/14) |
