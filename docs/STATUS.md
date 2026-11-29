# Status

What works, what has been measured and how, and what has not been proven yet. Dates are targets; they move in the open on the [milestones page](https://github.com/jeranaias/opentraveler/milestones).

## Not proven yet

Read this first if you are evaluating OpenTraveler for a shop.

- **No real shop has used it.** The eight example parts are our own models, and the calibration history in the tests is synthetic (physics estimate x bias x noise). No machinist or real job actuals have checked the times yet. The [pilot playbook](pilot-playbook.md) is how that happens: five parts a shop has already made, measured against its own routings, prints and actuals.
- **The drawing checker is ours.** A sheet "passes" when our own linter and a separate review pass both find 0 critical, 0 major and at most 2 minor problems ([checklist](drawing-checklist.md), [reviews](reviews/)). No outside drafter has reviewed the sheets.
- **Carbon release has been proven only by direct database writes.** The 100/100 run writes straight into a self-hosted Carbon's Postgres. The HTTP path a shop would use has run only against a mock that validates each request against Carbon's OpenAPI spec. A live HTTP run needs an API key, which the community edition does not include ([#10](https://github.com/jeranaias/opentraveler/issues/10)).

## Measured so far

| What | Result | Source |
|---|---|---|
| Releases through the DB test backend (self-hosted Carbon, direct database writes) | **100 / 100** passed, empty read-back diff; median 83 ms, p95 107 ms per release | [`status/carbon_db.json`](status/carbon_db.json) |
| Releases through the HTTP backend against a mock validated request by request against Carbon's OpenAPI spec, with injected 429/5xx faults | **31 / 31** passed | [`status/carbon_http.json`](status/carbon_http.json) |
| Carbon, API and MCP tests in the DB run (9 test files) | **76 / 76** passed | [`status/carbon_db.json`](status/carbon_db.json) |
| Example parts drafted by the pipeline | 8 of 8, routing and inspection plan for each | `examples/hero/site_assets.py` |
| Drawing sheets passing the drawing checker | 8 of 8: gearbox OT-1002 and quad motor mount OT-1003 (round 30); heatsink OT-1006, welded clevis OT-1008 and chassis OT-1005 (round 29); robot bracket OT-1001 (round 26); spindle OT-1004 and pump hub OT-1007 (round 25), both withdrawn earlier (rounds 22 and 23) after errors the checker had missed, then fixed in the generator and rechecked. The heatsink (passed in round 21) was withdrawn in round 28, when two inspection rows with different limits were ballooned on one printed pitch, and passes again in round 29 with one pitch row | [`reviews/round-30.md`](reviews/round-30.md), [`round-29.md`](reviews/round-29.md), [`round-28.md`](reviews/round-28.md), [`round-26.md`](reviews/round-26.md), [`round-25.md`](reviews/round-25.md), [sheets](https://jeranaias.github.io/opentraveler/drawings/) |
| Testbench, 1000 generated parts with known answers (29 Nov 2026) | **112 / 1000** passed; **951** escaped errors (a ready line that disagrees with the known answer); first-pass yield **0.0%** strict and expected; 1000/1000 releases clean, incl. 997 killed mid-release and resumed. Escapes: 383 plate/wall thickness drafted as a body size, 308 pockets read between welded plates, 153 L-bracket step heights, 103 shaft keyway depth missing, 3 bolt-circle rounding, 1 datum on a gusset | [`status/testbench.json`](status/testbench.json), [results page](https://jeranaias.github.io/opentraveler/results/) |

In the DB run, the release mix is 25 parts, each released new, re-released unchanged, re-released with a routing change and re-released unchanged again. Release writes, reads everything back and compares it with the approved draft; any difference fails the release.

<img alt="OT-1001 bill of process in Carbon's own interface after release through the DB test backend, on a self-hosted Carbon instance" src="media/carbon-ot1001-bill-of-process.jpg" width="720">

<sub>OT-1001 in Carbon's own interface, self-hosted, re-released through the DB test backend on 2026-11-29 from the current draft, approved by a named engineer, read-back diff empty. Released with its drawing attached (PDF and DXF of the sheet that passed the drawing checker in round 26), now make-method version 4.</sub>

## By area

| Area | State |
|---|---|
| Geometry: features, stock, setups, per-face GLB | Works on the example parts |
| Routing with setup and run times | Drafts all 8 example parts. Times are physics and standard-data estimates until a shop's job actuals calibrate them |
| Inspection plan | Drafts all 8 example parts, with print requirements, datums and feature control frames |
| 2D drawing (SVG, PDF, DXF) | 8 of 8 sample sheets pass the checker. CI drafts, lints and renders every sheet on each pull request and fails if a published sheet stops passing |
| Review web UI | Works: per-part "To decide" list, Decisions page with grouped bulk confirm and shop-level rules, Shop settings, named approval |
| Release to Carbon with read-back diff | Routing, inspection plan, setup sheets, tools, in-process check steps, balloon-matched characteristics, traveler and AS9102 attachments. Proven by DB writes to a self-hosted instance; HTTP path against a mock only |
| API and MCP server | Works |
| Exports: AS9102 Forms 1-3, traveler PDF, QIF 3, quote CSV | Work on any draft; unapproved drafts are marked. QIF has characteristics only |
| Inch units | In exports today; full inch mode planned for December 2026 ([#9](https://github.com/jeranaias/opentraveler/issues/9)) |
| Sheet metal | Bends and flat pattern detected; routes laser cut and brake forming |
| Weldments | Weld beads, gussets and weld callouts detected; weldments are routed as fit-up, tack and weld and flagged until the weld symbols confirm them |
| Learning from job actuals and reviewer edits | Job actuals become history rows (`python -m mfgr.shopio history`). Review edits feed calibration only when `MFGR_HISTORY_EDITS=1` ([calibration-from-review.md](calibration-from-review.md)) |

## Planned

| What | When |
|---|---|
| Drawing generator community work: templates per part family, far-side and auxiliary views, inch mode on the sheet, dimension-graph closure ([#73-#90](https://github.com/jeranaias/opentraveler/issues?q=is%3Aissue+label%3Adrawings)) | open to contributors |
| Cut the 951 testbench escapes, one issue per category ([#95-#100](https://github.com/jeranaias/opentraveler/issues?q=is%3Aopen+label%3Aaccuracy)) | open to contributors |
| Full inch mode ([#9](https://github.com/jeranaias/opentraveler/issues/9)) | December 2026 |
| Native Onshape drawings ([#11](https://github.com/jeranaias/opentraveler/issues/11), [plan](onshape-plan.md)): roughly 18-19 engineer-weeks; P0 (auth + read part) starts December 2026 | after v0.1 |
| Onshape connection card in Settings ([#13](https://github.com/jeranaias/opentraveler/issues/13)); user and role management ([#14](https://github.com/jeranaias/opentraveler/issues/14)) | after v0.1 |
| Live HTTP release against a licensed Carbon ([#10](https://github.com/jeranaias/opentraveler/issues/10)) | when an instance with API keys is available |
