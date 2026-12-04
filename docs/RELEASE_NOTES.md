# OpenTraveler v0.1.0 Release Notes (Draft)

> **Status:** Draft ready for GitHub Releases once the stacked release PRs are merged to `main`.

OpenTraveler drafts part routings, inspection plans, ballooned ASME 2D drawings, and collision-checked 3D assembly build packages directly from CAD and BOMs—with named SHA-256 engineer sign-off, Carbon ERP read-back verification, and standalone Technical Data Package (TDP) ZIP exports.

## Highlights

- **Multi-project workspaces & switcher:** organize parts, drawings, assemblies, releases, and shop resource usage across multiple programmes from the top-bar Project Switcher with inline search, sorting, per-project readiness rings, drawing-gate bars, `ASM-01..13` rails, revision Compare (`#/compare`), and one-click Project TDP ZIP export with `MANIFEST_SHA256.json`.
- **Assemblies with exact TriBVH collision, physical gates & topological threading (`ASM-08..13`):** blocking gates `ASM-08` through `ASM-13` verify gravity support, exact triangle-BVH clearance, swept insertion paths along the exact StepPlayer ease-out curve, locating datums, method statements, and strict current-state swept-path & topological axial-threading feasibility ([docs/ASSEMBLY_FEASIBILITY.md](ASSEMBLY_FEASIBILITY.md)). Blocked insertions stop red at the exact collision fraction so engineers can re-sequence, edit path waypoints, or record a named audited waiver.
- **Shared-path 3D StepPlayer, DFA & serial floor travelers:** step through multi-level assemblies in 3D, separate attended touch labour from unattended cure hours, export `opentraveler.change_request/1` DFA JSON, and sign off hash-bound serial travelers with measured inspection values and actual-vs-planned minutes.
- **Native drawing engines & checked hero sheets:** all 8 synthetic hero part drawings (`OT-1001`..`OT-1008`) pass the drawing checker (`0` critical, `0` major, `<= 2` minor); native generators now also cover wire harnesses (ASME Y14.44, `HAR-01..06`), CNC nest layouts (`NST-01..05`), tooling fixtures, composite/cylindrical shells, General Arrangements, and broken views.
- **Interactive 3-project browser demo:** explore `Bracket Kit`, `Mini UAV Airframe`, and `Sheet-Metal Enclosure` entirely client-side at [https://jeranaias.github.io/opentraveler/demo/](https://jeranaias.github.io/opentraveler/demo/).

## Measured Verification Baselines

- **Python test suite:** `1,096` passed, `16` environment-gated skips (live Carbon DB/OpenAPI), `0` failed (`pytest -m "not soak"`).
- **Web UI checks:** `0` TypeScript errors (`tsc --noEmit`), `50 / 50` web unit/SSR tests passing, production & mock builds clean.
- **Lint:** `ruff check src tests scripts examples web/scripts` -> `0` errors.
- **Carbon ERP release verification:** `100 / 100` releases via DB test backend (empty read-back diff) and `31 / 31` releases via OpenAPI-validated HTTP mock with fault injection.

## 60-Second Quickstart

```sh
git clone https://github.com/jeranaias/opentraveler && cd opentraveler
uv sync --frozen --python 3.12
uv run python examples/hero/make_all.py
uv run python -m mfgr.assembly.example out/cart
uv run uvicorn mfgr.api.app:app --host 127.0.0.1 --port 8000
```

Or launch API + UI in one command with Docker: `docker compose up --build`. See [docs/QUICKSTART.md](QUICKSTART.md).

## Companion Tool: Datum

OpenTraveler pairs with **[Datum](https://github.com/jeranaias/datum)** ([site & demo](https://jeranaias.github.io/datum/)): **Datum is design to issue; OpenTraveler is issue to shop floor.** Datum tracks parameters, analysis runs, staleness cascades, and 4-pillar release readiness in plain files, and ingests OpenTraveler `ASM-01..13` assembly gates (`ot_gates`, strictly read-only `mode=ro`) and shop-floor review findings (`ot_findings`) directly into its `Build & manufacturing` verification pillar.

## Known Limitations (Read Before Shop Adoption)

- Not yet run in a real production shop; example parts, assemblies, and calibration histories are synthetic.
- On the 2026-11-29 1,000-part testbench baseline, `112 / 1,000` passed with `951` escaped errors across six named categories ([docs/STATUS.md](STATUS.md), [results](https://jeranaias.github.io/opentraveler/results/)).
- Live HTTP Carbon release requires a licensed Carbon instance with the `API_KEYS` entitlement ([#10](https://github.com/jeranaias/opentraveler/issues/10)).
- Full inch mode across drafts, UI, and drawings remains open work (exports and shop CSV import already support `?units=in`).

## Full Changelog

See [CHANGELOG.md](../CHANGELOG.md) for the complete revision history.
