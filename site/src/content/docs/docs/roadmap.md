---
title: Roadmap
description: Build in public. What works today, what lands next, and the live issue tracker.
---

OpenTraveler is built in public. Open contributor work is tracked in the [README roadmap](https://github.com/jeranaias/opentraveler#status-and-roadmap) and module-by-module measurements live in [Measured status](/opentraveler/docs/status/).

## Works today

- **Multi-project workspaces:** global Project Switcher, per-project readiness dashboards, drawing and assembly gate meters, scoped search/sort across every screen, Revision Compare (`#/compare`), and Project TDP ZIP export with `MANIFEST_SHA256.json`.
- **Assemblies & physical rigor:** EBOM/MBOM reconciliation, attended-labour vs unattended-cure roll-ups, exact TriBVH collision detection (`ASM-09`), swept shared-path 3D StepPlayer (`ASM-10`), strict current-state swept-path & topological axial-threading feasibility (`ASM-13`), blocking `ASM-01..13` gates, deterministic build proposer, DFA reports, work instruction booklets, kit pick lists, and serial floor travelers with `actual_min` tracking ([Assembly rigor](/opentraveler/docs/assembly-rigor/), [ASM-13 feasibility](/opentraveler/docs/assembly-feasibility/)).
- **Parts, routing & checked drawings:** STEP/STL/OBJ/GLB/3MF/DXF upload; deterministic routing across machined, sheet-metal, weldment, routed panel, 3D-printed, composite and buy/consumable families; all 8 sample hero drawing sheets pass the drawing checker ([Drawings](/opentraveler/drawings/)); plus native wire harness, CNC nest, tooling, shell, and GA drawing engines ([Native drawing types](/opentraveler/docs/native-drawing-types/)).
- **Signed approval, Carbon ERP release & exports:** named SHA-256 content-hash approval, optional independent-approver enforcement, Carbon release with read-back verification (100/100 DB test backend, 31/31 OpenAPI-validated HTTP mock), and read-only idempotent exports for AS9102 Forms 1–3, traveler PDF, QIF 3, and quote CSV ([Exports](/opentraveler/docs/exports/)).

## Not proven yet

No real production shop has used OpenTraveler yet. Example parts, assemblies, and calibration histories are synthetic; the drawing checker is our own linter plus visual pass; and live HTTP release against a licensed Carbon instance requires Carbon's `API_KEYS` entitlement. See the [pilot playbook](/opentraveler/docs/pilot-playbook/) and [Measured status](/opentraveler/docs/status/).

## Open contributor work

- **Cut the 951 testbench escapes** across the 6 named categories published on the [results page](/opentraveler/results/) ([`accuracy`](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3Aaccuracy), [#95–#100](https://github.com/jeranaias/opentraveler/issues/95)).
- **Drawing generator community work:** family templates, far-side and auxiliary views, inch sheets, dimension-graph closure ([#73–#90](https://github.com/jeranaias/opentraveler/issues?q=is%3Aissue+label%3Adrawings)).
- **Full inch mode** across drafts, the review UI, and drawings (exports and shop CSV import already support inches) ([#9](https://github.com/jeranaias/opentraveler/issues/9), [#86](https://github.com/jeranaias/opentraveler/issues/86)).
- **Assembly starter process packs & floor-actual time learning** ([Assembly rigor](/opentraveler/docs/assembly-rigor/)).
- **Live HTTP release against a licensed Carbon instance** ([#10](https://github.com/jeranaias/opentraveler/issues/10), [Carbon setup](/opentraveler/docs/carbon/)).
- **Native Onshape drawings** (phased plan, roughly 18–19 engineer-weeks after v0.1; [Onshape plan](/opentraveler/docs/onshape-plan/), [Milestone](https://github.com/jeranaias/opentraveler/milestone/3)) and **user/role management** ([#13](https://github.com/jeranaias/opentraveler/issues/13), [#14](https://github.com/jeranaias/opentraveler/issues/14)).

## Try it now

- **In your browser:** launch the [live 3-project demo](/opentraveler/demo/) (`Bracket Kit`, `Mini UAV Airframe`, `Sheet-Metal Enclosure`) — runs 100% client-side.
- **Locally:** `docker compose up --build` or `uv sync --frozen --python 3.12` ([Quickstart](/opentraveler/docs/quickstart/)).
- **Contribute:** see [CONTRIBUTING.md](https://github.com/jeranaias/opentraveler/blob/main/CONTRIBUTING.md), [good first issues](https://github.com/jeranaias/opentraveler/labels/good%20first%20issue), and [Discussions](https://github.com/jeranaias/opentraveler/discussions).
