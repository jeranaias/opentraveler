# Changelog

All notable changes to OpenTraveler are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Multi-project workspaces & switcher (`mfgr.api.projects`, `web/`):** global Project Switcher with inline search and sort (`Name`, `Parts`, `Updated`, `Ready`), URL-persisted scoping across Parts, Assemblies, Decisions, Compare, Releases, and Shop, per-project readiness dashboards, drawing-gate meters, `ASM-01..13` rails, and one-click Project TDP ZIP (`GET /projects/{project}/package.zip`) with `MANIFEST_SHA256.json`.
- **Assemblies with physical release gates (`mfgr.assembly`):** blocking physical and shop-floor gates `ASM-08` through `ASM-13` (gravity support, exact triangle-BVH clearance, swept ease-out insertion collision, locating datums, method statements, and strict current-state swept-path & topological axial-threading feasibility), shared canonical insertion paths in the 3D `StepPlayer`, deterministic geometry-only build proposer, Design-for-Assembly (DFA) report with `opentraveler.change_request/1` JSON export, named audited gate waivers, attended-labour vs unattended-cure roll-ups, kitting sheets, work-instruction booklets, and serial-tracked floor travelers with `actual_min` capture.
- **Native drawing engines (`mfgr.harness`, `mfgr.drawing.*`, `mfgr.assembly.*`):** ASME Y14.44 3-sheet wire harnesses (`HAR-01..06`), CNC nest layouts (`NST-01..05`), tooling assemblies, cylindrical and composite shells, multi-body kits, source-control sheets, multi-view General Arrangements, broken views, and ISO 5455 >=40% view-scale selection.
- **Additional process families & exports:** `routed_panel`, `printed` (FDM/SLS/MJF), `moulded_shell`, `wound_tube`, `cored_control_surface`, facility/envelope routing, `buy` receiving plans, `consumable` specs, deterministic Revision Compare (`GET /compare`, `#/compare`), and read-only idempotent `GET /drafts/{id}/exports/{kind}` with `?units=in`.
- **Live synthetic browser demo & project site (`site/`):** 3 synthetic projects (`Bracket Kit`, `Mini UAV Airframe`, `Sheet-Metal Enclosure`), interactive 6-tab UI tour, and companion cross-links with [Datum](https://github.com/jeranaias/datum).
- **Community & release governance:** `CODE_OF_CONDUCT.md`, `.github/PULL_REQUEST_TEMPLATE.md`, `docs/README.md`, `docs/images/README.md`, and `docs/RELEASE_NOTES.md`.

### Changed
- Regenerated all README UI captures as `1440x900` light/dark WebP pairs (`docs/images/*-{light,dark}.webp`, `< 160 KB` each, stripped metadata) plus the 10-step `1024x640` StepPlayer walkthrough GIF (`docs/images/assembly-step-player.gif`), retiring ~8.9 MB of stale PNGs/GIFs.
- Expanded `.github/workflows/ci.yml` `web` job to run `npm test` and both production and mock builds alongside `npm run typecheck`.

## [0.1.0-alpha] - 2026-11-29

### Added
- Canonical data model (`src/mfgr/model.py`), sandboxed OCCT geometry analyzer (`mfgr.geometry`), physics-based routing with conformal P10-P90 uncertainty intervals (`mfgr.routing`), and linked inspection plans (`mfgr.inspection`).
- Third-angle ASME 2D drawing generator (`mfgr.drawing`) and SVG linter (`mfgr.drawing_lint`); all 8 synthetic hero parts (`OT-1001`..`OT-1008`) passed checker round 30 (`0` critical, `0` major, `<= 2` minor).
- Carbon ERP release backends (`http` with retry queue, `db` self-hosted test backend at 100/100 verified releases, `mock` default) with empty read-back diff enforcement, plus stdio/HTTP MCP server (`mfgr.mcp.server`).
- 1,000-part testbench baseline published (`docs/status/testbench.json`: 112/1,000 passed, 951 escaped errors across 6 named categories, 1,000/1,000 clean releases).
- Initial Astro drafting-sheet GitHub Pages site (`site/`), licensing notices (`LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`), `CONTRIBUTING.md`, and `SECURITY.md`.
