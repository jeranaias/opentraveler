---
title: Roadmap
description: Build in public. What works today, what lands next and when, and the live tracker.
---

OpenTraveler is built in public. The live tracker is the [milestones page](https://github.com/jeranaias/opentraveler/milestones) on GitHub; every item below has an issue there, and dates move in the open. Module by module state is under Status in the [README](https://github.com/jeranaias/opentraveler#status).

## Works today (on main)

- STEP in; draft routing with setup and run times and an inspection plan, for all 8 example parts.
- Review UI with named approval; nothing is released without it.
- Release to Carbon with read-back: DB test backend, 100/100 against a self-hosted Carbon; HTTP backend tested against a mock validated against Carbon's OpenAPI spec.
- Exports: AS9102 Forms 1-3, shop-floor traveler PDF, QIF 3 characteristics, quote CSV.
- Two sample drawing sheets pass the drawing checker: pump hub OT-1007 and spindle OT-1004 ([Drawings](/opentraveler/drawings/)). They are rendered from the drawing work under review, which lands on main with the remaining sheets.

## v0.1 first release: Sunday 29 Nov 2026

[Milestone](https://github.com/jeranaias/opentraveler/milestone/1)

- Decisions page with grouped bulk confirm and shop-level "always accept" rules ([#1](https://github.com/jeranaias/opentraveler/issues/1)).
- Shop settings that clear outside-processing supplier/lead-time, workholding and heat-treat decisions ([#2](https://github.com/jeranaias/opentraveler/issues/2)).
- Carbon floor pack ([#3](https://github.com/jeranaias/opentraveler/issues/3)): a setup sheet with a setup image in each operation's work instructions, tooling per operation, the inspection plan labelled with the drawing's balloon numbers and the engineer's wording, pass/fail checks as Checkbox, in-process checks as operation steps, and the traveler PDF and AS9102 Forms 1-3 attached.
- OT-1001 re-released into the self-hosted test Carbon with a named approver ([#4](https://github.com/jeranaias/opentraveler/issues/4)).

## Next: drawings and testbench

[Milestone](https://github.com/jeranaias/opentraveler/milestone/2)

- Drawings: robot bracket OT-1001, welded clevis OT-1008 and heatsink OT-1006. ETA 29-30 Nov ([#6](https://github.com/jeranaias/opentraveler/issues/6)).
- Drawings: gearbox OT-1002, quad motor mount OT-1003 and chassis OT-1005. ETA week of 30 Nov ([#7](https://github.com/jeranaias/opentraveler/issues/7)).
- Testbench rerun with published results on the [results page](/opentraveler/results/). ETA week of 30 Nov ([#8](https://github.com/jeranaias/opentraveler/issues/8)). The earlier figures were withdrawn.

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
- **Evaluating it for a shop: wait for Mon 30 Nov.** Three more drawing sheets, the Decisions page, shop settings and the Carbon floor pack land Sun 29 - Mon 30 Nov; the last three sheets follow the week of 30 Nov.

## Contribute

[CONTRIBUTING.md](https://github.com/jeranaias/opentraveler/blob/main/CONTRIBUTING.md) covers setup, tests and the clean-room rule. Small starter tasks are labelled [good first issue](https://github.com/jeranaias/opentraveler/labels/good%20first%20issue). Questions go to [Discussions](https://github.com/jeranaias/opentraveler/discussions).
