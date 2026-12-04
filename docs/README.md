# OpenTraveler Documentation

All documentation for OpenTraveler lives here. Every guide reflects implemented behaviour on the current tree and uses synthetic example parts and assemblies.

## Core Guides

| Document | What it covers |
|---|---|
| [Quickstart](QUICKSTART.md) | Clean-venv (`uv`) and Docker install, synthetic hero parts and `EX-CART-100` cart generation, REST API walkthrough, and auth proxy setup |
| [Measured status](STATUS.md) | Verified baselines (Carbon DB/HTTP runs, 8/8 hero drawings, 1,000-part testbench, test counts) and explicit limitations |
| [Architecture](ARCHITECTURE.md) | Module map, pipeline data flow, sandboxed geometry, web review UI, and test suite layout |
| [Data contracts](CONTRACTS.md) | Canonical `src/mfgr/model.py` schemas, backward-compatibility rules, and signed approval hashes |
| [Pilot playbook](pilot-playbook.md) | How to evaluate OpenTraveler on five parts your shop has already built against real routings, prints, and actuals |
| [Release notes (draft v0.1.0)](RELEASE_NOTES.md) | Summary of capabilities, verified metrics, quickstart, and known limitations for the upcoming `v0.1.0` release |

## Manufacturing, Drawings & Assemblies

| Document | What it covers |
|---|---|
| [Assembly rigor](ASSEMBLY_RIGOR.md) | Blocking `ASM-01..13` release gates, exact TriBVH collision detection, shared StepPlayer insertion paths, deterministic proposer, DFA reports, and serial travelers |
| [Assembly feasibility (ASM-13)](ASSEMBLY_FEASIBILITY.md) | Strict current-state swept paths (including target mates), staging-cavity reachability, topological enclosure / axial threading, and `formed_in_place` rules |
| [Assembly sequence](assembly-sequence.md) | Multi-level EBOM/MBOM reconciliation, sub-assembly structure, and sequence modelling |
| [Native drawing types](native-drawing-types.md) | Wire harnesses (ASME Y14.44, `HAR-01..06`), CNC nest layouts (`NST-01..05`), tooling, composite/cylindrical shells, GAs, and broken views |
| [Drawing architecture](drawing-architecture.md) | Drawing IR, view layout, balloon-to-inspection binding, linter rules, and community work items |
| [Drawing checklist](drawing-checklist.md) | Full-size hostile checker criteria (`0` critical, `0` major, `<= 2` minor) required before a sheet is published |
| [Exports](exports.md) | Read-only `GET` and audited `POST` shop-floor exports (traveler PDF, AS9102 Forms 1-3, QIF 3, quote CSV, TDP ZIP, `?units=in`) |
| [Shop setup](shop-setup.md) | Configuring work centres, rates, tooling, and importing historical actuals via `python -m mfgr.shopio` |
| [Calibration from review](calibration-from-review.md) | Opt-in learning from engineer edits (`MFGR_HISTORY_EDITS=1`) and conformal P10-P90 intervals |
| [Revision & ECO](revision-eco.md) | Revision comparison (`GET /compare`, `#/compare`) and change-order handling |
| [Imperial units](units-imperial.md) | Current `?units=in` inward-rounded export support and roadmap for full inch mode |

## Integrations, Security & Benchmarking

| Document | What it covers |
|---|---|
| [Carbon ERP](carbon.md) | Configuring `http`, `db`, and `mock` Carbon backends, retry queues, and read-back verification |
| [Carbon test instance](carbon-test-instance.md) | Running the self-hosted Carbon Postgres testbench locally |
| [MCP server](mcp.md) | Running `mfgr.mcp.server` over stdio or HTTP for review-API tooling |
| [On-prem & ITAR](on-prem-itar.md) | Air-gapped operation, zero telemetry, reverse-proxy authentication, and independent approval (`MFGR_INDEPENDENT_APPROVAL=1`) |
| [Testbench](TESTBENCH.md) | Running the synthetic parametric testbench and measuring escaped errors by category |
| [Performance](performance.md) | Geometry sandboxing, TriBVH caching, and CI shard timing budgets |
| [Onshape plan](onshape-plan.md) | Phased design plan for native Onshape read/drawing integration |

## Media, Examples & Governance

| File | Purpose |
|---|---|
| [UI screenshots & media](images/README.md) | Inventory of `1440x900` light/dark WebP captures and the `1024x640` StepPlayer GIF |
| [Changelog](../CHANGELOG.md) | Release and milestone history |
| [Contributing](../CONTRIBUTING.md) | Dev setup, CI commands, drawing scoreboard rules, clean-room policy, and DCO sign-off |
| [Code of Conduct](../CODE_OF_CONDUCT.md) | Contributor Covenant v2.1 community standards |
| [Security](../SECURITY.md) | Private vulnerability reporting and threat model |
| [License](../LICENSE), [Notice](../NOTICE) & [Third-party notices](../THIRD_PARTY_NOTICES.md) | Apache-2.0 license terms and dependency notice register |
| [Companion: Datum](https://github.com/jeranaias/datum) | Upstream design-to-issue parameter, staleness, and verification gate tracker that pairs with OpenTraveler |
