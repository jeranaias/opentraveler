---
title: Roadmap
description: Build in public. What works today, what lands next and when, and the live tracker.
---

OpenTraveler is built in public. The live tracker is the [milestones page](https://github.com/jeranaias/opentraveler/milestones) on GitHub; every item below has an issue there, and dates move in the open. Module by module state is in [STATUS.md](https://github.com/jeranaias/opentraveler/blob/main/docs/STATUS.md).

## Works today (on main)

- STEP in; draft routing with setup and run times and an inspection plan, for all 8 example parts.
- Review UI: a per-part To decide list, the Decisions page with grouped bulk confirm and shop-level "always accept" rules, Shop settings, and named approval; nothing is released without it.
- Release to Carbon with read-back: routing, inspection plan with the drawing's balloon numbers, setup sheets, tools, in-process check steps, traveler PDF and AS9102 Forms 1-3. Proven by direct database writes to a self-hosted Carbon (100/100); the HTTP path is tested against a mock validated against Carbon's OpenAPI spec.
- Exports: AS9102 Forms 1-3, shop-floor traveler PDF, QIF 3 characteristics, quote CSV.
- OT-1001 re-released into the self-hosted test Carbon on 29 Nov with a named approver, the full floor pack and its checker-passed drawing (PDF and DXF) attached, read-back diff empty ([#4](https://github.com/jeranaias/opentraveler/issues/4)).
- All eight sample drawing sheets pass the drawing checker: gearbox OT-1002 and quad motor mount OT-1003 (round 30), heatsink OT-1006, welded clevis OT-1008 and chassis OT-1005 (round 29), robot bracket OT-1001 (round 26), spindle OT-1004 and pump hub OT-1007 (round 25, after being withdrawn in rounds 22 and 23). The heatsink, withdrawn in round 28, passes again in round 29 ([Drawings](/opentraveler/drawings/)).

## Not proven yet

No real shop has used it. The example parts are our own models, the time calibration in the tests uses synthetic history, and the drawing checker is our own linter plus a separate review pass. The [pilot playbook](https://github.com/jeranaias/opentraveler/blob/main/docs/pilot-playbook.md) is how that changes. More in [STATUS.md](https://github.com/jeranaias/opentraveler/blob/main/docs/STATUS.md).

## Next

- Drawing generator community work: templates per part family, far-side and auxiliary views, inch mode on the sheet, dimension-graph closure ([#73-#90](https://github.com/jeranaias/opentraveler/issues?q=is%3Aissue+label%3Adrawings)). Each issue names its entry files and acceptance.
- Testbench rerun published 29 Nov on the [results page](/opentraveler/results/): 1000 generated parts, 112 passed, 951 escaped errors in six named categories, first-pass yield 0%. Cutting the escapes is open work ([#8](https://github.com/jeranaias/opentraveler/issues/8)).

## Later

- Full inch mode in drafts, the review UI and drawings; exports already display inches. December 2026 ([#9](https://github.com/jeranaias/opentraveler/issues/9), [plan](https://github.com/jeranaias/opentraveler/blob/main/docs/units-imperial.md)).
- Live HTTP release against a licensed Carbon instance, when an instance with API keys (Carbon's API_KEYS entitlement) is available. No date ([#10](https://github.com/jeranaias/opentraveler/issues/10), [Carbon setup](/opentraveler/docs/carbon/)).
- An Onshape connection card in Settings, after v0.1 ([#13](https://github.com/jeranaias/opentraveler/issues/13)).
- User and role management beyond the approver list: single sign-on groups mapped to who may approve and release. After v0.1 ([#14](https://github.com/jeranaias/opentraveler/issues/14)).

## Drawings inside Onshape

Status: planned, after v0.1. Roughly 18-19 engineer-weeks in six phases; P0 (auth + read part) starts December 2026. Full plan: [Onshape plan](/opentraveler/docs/onshape-plan/). [Milestone](https://github.com/jeranaias/opentraveler/milestone/3).

- OpenTraveler plans the drawing as it does today (views, dimensions, tolerances, datums, GD&T, notes), then builds it as a native Onshape Drawing from the shop's own drawing template.
- Views: base, projected, section, detail, isometric.
- Associative dimensions tied to model edges, with every tolerance type: limits, basic, deviation, fits.
- Datum symbols and targets, feature control frames, surface finish, hole callouts, centerlines and centermarks, notes, BOM and revision tables.
- Title block filled from part properties.
- Every placed item is checked against the plan, nothing is left dangling, and a PDF is exported.
- The engineer reviews it against the company drafting standard, adds what the API cannot place (hole tables) and releases in Onshape as usual.

It uses Onshape's public REST API. No Onshape code is used.

## Try it now, or wait?

- **Tinkerers and contributors: try it now.** `docker compose up --build` ([Quickstart](/opentraveler/docs/quickstart/)), then upload an example STEP file or your own. The review UI, routing, inspection plan, release to the mock Carbon and the exports work today.
- **Try it in your browser:** the [live demo](/opentraveler/demo/) runs on sample data entirely in the page.
- **Evaluating it for a shop:** run the [pilot playbook](https://github.com/jeranaias/opentraveler/blob/main/docs/pilot-playbook.md) on five parts you have already made.

## Contribute

[CONTRIBUTING.md](https://github.com/jeranaias/opentraveler/blob/main/CONTRIBUTING.md) covers setup, tests and the clean-room rule. Small starter tasks are labelled [good first issue](https://github.com/jeranaias/opentraveler/labels/good%20first%20issue). Questions go to [Discussions](https://github.com/jeranaias/opentraveler/discussions).
