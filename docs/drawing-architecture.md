# Drawing architecture (v2: the plan-projected sheet)

This page covers how the drawing generator is being rebuilt, what stays and what goes,
how a change is tested, and the open work items. A newcomer can pick up any of those items
from here. Start with [ARCHITECTURE.md](ARCHITECTURE.md) for the whole pipeline,
[drawing-checklist.md](drawing-checklist.md) for how a sheet is judged, and
[native-drawing-types.md](native-drawing-types.md) for wire harness drawings (ASME Y14.44),
manufacturing nest layouts, multi-view general arrangements, and the view-scale / broken-view rules.

> **State at handoff.**
> Published sheets (passed the checker gate, listed in [`docs/status/drawings.json`](status/drawings.json)):
> heatsink block (round 21), pump hub and spindle shaft (round 25).
> v2 parts on by default: all of them (see [The switch](#the-switch)).
> Scoreboard: [`docs/drawings/scoreboard.json`](drawings/scoreboard.json), rewritten from the
> drawing matrix run named in its `source` field.

## The idea

**The sheet is a projection of the inspection plan.** Every mark on a v2 sheet has exactly
one known origin:

| Origin | Printed as |
|---|---|
| An inspected plan row (`Characteristic`) | A toleranced dimension or callout with its balloon |
| A basic location under a feature control frame | A boxed basic dimension |
| A dimension that completes the definition but is not inspected | A reference dimension `(x)` |
| A datum from `InspectionPlan.datums` | A datum feature symbol |

Nothing is printed because the geometry happened to have an edge there. Layout is a search,
and each candidate is scored by the checker's own linter (`mfgr.drawing_lint`).

## Why v1 is being replaced

The v1 generator (`src/mfgr/drawing/`, entry `draft.py: draft_drawing`) produces correct
views. It has passed the gate on some parts only after many rounds of review. The review
rounds traced the failures to five root causes:

1. **Binding by value.** Geometry emits dimensions first, and the plan is attached
   afterwards by matching numbers (`annotate.bind`, tolerance 0.005, first match wins).
   The same number elsewhere on the part gets borrowed. Fallbacks (`engineer.py` edge
   search and the notes fallback in `draft.py`) add more guesses. These show up as linter
   findings INS-01/06/07/09/10.
2. **Three sources of datum letters.** `gdt._plan_datums`, `gdt._datums`, which re-parses
   the notes, and `gdt._ordinate_datums`, which invents letters. They can disagree
   (TOL-* findings).
3. **Greedy, sequential layout** scored by a private stand-in for the linter. It never
   imports `drawing_lint`, so it optimises for something other than the gate.
4. **Annotations built on views that change afterwards.** A section replaces the front
   view after annotation. Extension-line gaps are fixed before the scale is known.
5. **The loop is slow and outside CI.** Sheets were generated in pytest but never linted
   or published per pull request.

## Data

v2 adds two structures. Both are optional on the existing types, so v1 keeps working.

- **`Measure`** (`src/mfgr/model.py`) is the optional `measure` field on `Characteristic`.
  `inspection/plan.py` fills it for every row; older plans without it still load. Its fields:
  - `quantity`: one of size, location, pitch, angle, thread, form, orientation, position,
    runout, surface, weld or count;
  - `what`: the dimension within the quantity (diameter, width, depth, pcd, offset, ...), or
    the name of a geometric control;
  - `feature_ids`: every feature covered, all n of a pattern;
  - `from_ref` / `from_face`: the datum letter or feature id the value runs from, or, when
    there is none, the envelope face (`-x` ... `+z`);
  - `direction`: a model axis, `axial`, `radial` or a vector;
  - `scope` and `n`: `individual`, or `pattern` with its size;
  - `datums`: the frame as cited (common datums as `A-B`).

  `drawing/dimmap.py: bind_by_measure` attaches each row to the printed value its Measure
  names. It is the default binder (`bind`). The old value match (`annotate.bind`) runs only
  for rows with no Measure, and a printed value no row measures is drawn as a reference
  `(x)` unless a frame has made it basic.
- **The golden IR** is `golden()` in `scripts/review_drawings.py`, written as
  `golden.json` by every matrix job. It holds the part number, revision, sheet size, views,
  the plan rows (id and description) and each printed dimension's characteristic, balloon,
  view and text. It has no coordinates, so a layout move passes and a changed dimension
  scheme fails. `tests/golden/drawing/<part>.json` holds one per hero part;
  `tests/test_drawing_pipeline.py` asserts it for the published sheets.

## The compiler passes

Each pass checks an invariant. A failed invariant becomes a "not ready" reason on the
drawing, never a silent fallback. The checks that exist are in
`src/mfgr/drawing/invariants.py` (`check_ir`, run when `bind` is on):

| Id | The sheet must hold |
|---|---|
| I1 | Each characteristic on exactly one annotation |
| I2 | No printed requirement without a plan row (an uninspected value is reference or basic) |
| I3 | One printed value for several features only with an nX count (locations excepted) |
| I4 | Basics are boxed: a basic value carries no tolerance |
| I5 | Frames cite datums the plan has, and none inside a frame is a draft |
| I6 | At most 2 decimals on any printed value |
| I7 | No inspected row on a dimension that closes a chain (that link is reference) |
| I8 | A feature with a true position row has no +/- location rows |
| I9 | One row per (surface, quantity) |

Pending from the plan side: I10, and I7 applied to chains that run through stock size.

The table below is the target design. The passes are not separate modules yet; today they
run inside `draft.py` through the Ann bridge.

| Pass | Does | Invariant (examples) |
|---|---|---|
| **P0 normalise** | Fill or validate the `Measure` on every row. Datums come only from `plan.datums`. | Every row has a Measure; every datum letter on the sheet exists in the plan |
| **P1 family** | Choose the template: turned, prismatic, sheet metal or weldment | One family per part |
| **P2 views + visibility** | Choose the views, sections and details. `visibility.py` answers "is this feature visible, and from which face" in one place. | Every Measure has a host view where its feature is visible |
| **P3 dimension scheme** | One `AnnNode` per Measure. Patterns become `nX`, and locations come from `from_ref`. Position rows get basic, boxed dimensions. Datum symbols come from `plan.datums`. A per-axis dimension graph closes the definition with reference dimensions. | Exactly one inspected node per Measure key; every axis closed; no double dimensioning |
| **P4 balloons** | Number balloons deterministically | Balloon set == inspected row set |
| **P5 sheet and scale** | Sheet size and preferred scale. Fit is a hard constraint, and fill should be 0.45-0.70. | Everything fits; no non-preferred scale |
| **P6 layout** | Generate candidates against the full obstacle set, solve them together, then render the top-K and score each with `drawing_lint.lint_sheet` (weights 1000 critical / 100 major / 1 minor) | Lowest score wins; no overlap |
| **P7 render** | Draw the geometry at the final scale | Extension gaps and centre marks are at the final scale |
| **P8 emit** | Write SVG, PDF, DXF and `drawing.json` (the IR) | The emitted IR matches the sheet |

**The bridge.** Until P6 lands, P3 emits the existing v1 `Ann`/`Val` objects with
`Val.chars` set. The old layout can then render v2 dimension schemes. Nothing is switched
over all at once.

### The switch

`MFGR_DRAWING_V2` is a comma list. A listed part is on; `-name` turns one part off; `v1`
turns every default off; `all` turns every part on. Both `drawing/flags.py: v2` and
`drawing/choose.py: v2` read it the same way. A part becomes a default only when no hero
sheet scores worse with it on. Every part is a default today:

| Part | Set in | Does |
|---|---|---|
| `bind` | `choose.DEFAULT_V2` | `bind_by_measure` and the IR invariants |
| `choose` | `choose.DEFAULT_V2` | Sheet and scale chosen by linting the top candidates (P5) |
| `datums` | `choose.DEFAULT_V2` | Datum symbols only from `plan.datums` |
| `order` | `choose.DEFAULT_V2` | Placement order: rows reserve balloon slots, angles after rows, balloons last |
| `lift` | `choose.DEFAULT_V2` | A labelled section end view that meets the title block lifts on its own |
| `origin` | `choose.DEFAULT_V2` | An X ordinate set's zero sits on the datum feature its basic rows cite, when a plan row locates that datum from the old face |
| `ordtext` | `flags.DEFAULT_ON` | Unidirectional ordinate text, two tiers when crowded |
| `weldcount` | `flags.DEFAULT_ON` | A weld symbol shared by several joints carries `nX` in its tail |
| `weldsec` | `flags.DEFAULT_ON` | Weldment section through the largest bore, each member hatched its own way |
| `angleleader` | `flags.DEFAULT_ON` | An angle value with no room beside its arc stands past the view on a leader |

## Keep, adapt, replace

| Keep (solid) | Replace |
|---|---|
| `views.py`: exact HLR projection and view frames | `annotate.bind`: value matching. It becomes `drawing/dimmap.py: bind_by_measure`. |
| `section.py`: cut, hatch and removed sections | `engineer.py`: edge-search fallback dimensions |
| `sheet.py`, `export.py`: primitives and SVG/PDF/DXF | The notes fallback in `draft.py` |
| `titleblock.py`, `fmt.py` | `gdt._datums`, `gdt._ordinate_datums`. There is one datum source, `plan.datums`. |
| `weld.py`: AWS A2.4 symbols | `draft._render` attempt loop, `_check_overlaps`, `sheet_fill` (replaced by P5 and P6) |
| `gdt.py` frame and datum box rendering, plan-DRF placement | `layout.linear_side` and `ordinate_side` packing, `fix_crossed_balloons` (replaced by P6) |
| `inspection/patterns.py` | |
| `drawing_lint`, owned by the checker. The generator imports it and never forks it. | |

Things to adapt rather than rewrite are `annotate.py` (only its `Val` fields change),
`layout.py` (placement order: rows reserve balloon slots, angles after rows, balloons last)
and `gdt.py` (reading datums from one source).

## Family templates

| Family | Template |
|---|---|
| **Turned** | Longitudinal view with the axis horizontal, plus a section if there are internal features. Keyseats and flats get removed sections, and grooves get detail views. Diameters go between extension lines. Lengths are baseline dimensions from the datum end face. Journals carry A-B runout. Flange patterns are `nX` on a basic PCD with basic clocking. |
| **Prismatic** | Ordinates from visible datum features. Patterns are `nX` on a basic grid or PCD under a position frame. Pockets are profile-to-model with reference sizes. Ordinate text reads in one direction. |
| **Sheet metal** | A flat pattern view plus a bend table and a hardware table. The unfold is new geometry code and the largest unknown. |
| **Casting** | As-cast dimensions with an ISO 8062 tolerance note, kept apart from the machined dimensions that locate from them. |
| **Weldment** | Item balloons and a cut list. One AWS A2.4 symbol and one plan row per joint. Hatch per member. |

## The fast loop: how a drawing change is tested

The `Drawings` workflow (`.github/workflows/drawings.yml`) runs on GitHub-hosted runners
with read-only permissions. It runs on pull requests that touch the drawing, linter,
inspection or geometry code, the hero examples or the scoreboard files, and on pushes to
the integration branch and `main`.

1. **Matrix.** One `sheet <part>` job per hero part, fail-fast off. Each runs
   `scripts/review_drawings.py --part <part>`: draft, lint, balloon audit and a pypdfium2
   render to a full-sheet PNG and four quadrant PNGs. It uploads the `drawing-<part>`
   artifact: svg, pdf, png, `lint.json`, `plan.json`, `drawing.json`, `audit.md`,
   `golden.json`, `timing.json` and `pixdiff.json` (a pixel diff against the last
   successful run, information only).
2. **Aggregate.** `scripts/scoreboard.py aggregate` writes the per-sheet table (counts,
   weighted score, top rules, timings), the golden IR diff and each balloon audit to the
   run summary.
3. **Score.** 1000 per critical, 100 per major, 1 per minor. A worse score than
   [`docs/drawings/scoreboard.json`](drawings/scoreboard.json) is a warning in the summary.
4. **Hard fail** when a sheet listed as passed in
   [`docs/status/drawings.json`](status/drawings.json) no longer lints 0/0/at most 2, or
   does not draw.
5. **Golden IR.** See [Data](#data). The pipeline test fails if a published sheet's golden
   changes.

After a change that improves a sheet, refresh the files from the PR's own run:

```sh
gh run download <run-id> -D art
python scripts/scoreboard.py write art     # docs/drawings/scoreboard.json; fill in "source"
python scripts/scoreboard.py golden art    # tests/golden/drawing/<part>.json
```

### The gate and publishing a sheet

A sheet passes with **0 critical, 0 major and at most 2 minor** linter findings **and** a
full-size read by the checker that finds nothing the linter missed. Only then is it
published. The checker records the round in `docs/reviews/round-N.md`, and then:

```sh
python scripts/scoreboard.py publish <part> <run-id> --round N
```

This downloads the run's `drawing-<part>` artifact, copies its SVG and PNG to
`docs/samples/checked/` and its golden IR to `tests/golden/drawing/`, and lists the part
as passed in `docs/status/drawings.json` with the round, source and run. It refuses a sheet
that does not pass the linter. The result is committed in a PR. The site shows published
sheets; every other sheet is shown as in progress.

On your own machine:

```sh
uv run --with pypdfium2 --with pillow python scripts/review_drawings.py --out out/review/mine
# one part: ... --part pump_hub
python -m mfgr.drawing_lint out/review/mine/pump_hub/pump_hub.svg \
    --meta examples/hero/pump_hub.meta.json --plan out/review/mine/pump_hub/plan.json --json
```

The two rules every drawing PR follows:

- **No PR makes the scoreboard worse.**
- **Published sheets never change silently.** If a published sheet's IR changes, the PR
  updates the golden IR and says why in its description.

Every major or critical finding from a visual review must become either a linter rule
(`drawing_lint/rules.py`, with a fixture in `tests/fixtures/drawing_lint/`) or an IR
invariant, so it cannot come back. A generator change to `drawing_lint` needs the checker's
sign-off, so the generator never loosens its own gate.

Rules added or changed in the 48-hour build (all in `drawing_lint/rules.py`):

| Rule | Severity | Catches |
|---|---|---|
| INS-09 | major | A printed value that is not reference, not basic, not an ordinate origin, and carries no balloon |
| INS-10 | critical | A range balloon on a plain dimension (no `nX`) binding rows of different features; a both-sides weld symbol carrying its two welds is exempt |
| INS-11 | major | A balloon on a reference dimension, including one inside a callout |
| INS-12 | major | A feature control frame with no plan row of its own |
| TOL-16 | major | A geometric characteristic symbol set as font text instead of strokes |
| TOL-09 | major | A datum feature symbol drawn inverted, or touching no feature |
| LAY-12 | major | The principal views span less than 10% of the drawing area |
| CON-04 | minor | Centre line overrun; a line that is another feature's axis no longer counts as a hole's centre mark |
| TOL-01 | critical / major | Weld-size limits may be given in a note that names weld size, as AWS A2.4 has it |

## Libraries

The libraries in use are pypdfium2 (Apache-2.0/BSD), Pillow (HPND) and numpy (BSD), with
OR-Tools CP-SAT (Apache-2.0) as an option for the P6 solve. **Avoid shapely**, because its
GEOS dependency is LGPL, and resvg. New dependencies must be permissive: see
[CONTRIBUTING.md](../CONTRIBUTING.md).

## What landed in the 48-hour build

| Phase | Content | State |
|---|---|---|
| 0 | CI matrix, scoreboard, review packet, golden lock for the published sheets | Landed: `Drawings` workflow, `scoreboard.py`, balloon audit, golden IR |
| 1 | `Measure` on every characteristic, filled by `plan.py` | Landed |
| 2 | Bind by Measure and invariants through the Ann bridge | Landed: `bind_by_measure` default, I1-I9 |
| 3 | `visibility.py`, P2, templates | Not started (items 5, 8, 9) |
| 4 | P5 chooser with the linter in the loop; P6 global layout; P7 | P5 landed (`choose`); P6 and P7 open (item 13) |
| 5 | Sheet-metal template (flat pattern) | Community (item 11) |
| 6 | Weldment template | Community (item 12) |
| 7 | Retire v1 | Community |

Per-sheet linter state (critical/major/minor) when this page was written. The scoreboard
file is the current record.

| Part | Family | Linter | Published |
|---|---|---|---|
| pump hub | turned | 0/0/1 | yes (round 25) |
| heatsink block | prismatic | 0/0/1 | yes (round 21) |
| spindle shaft | turned | 0/0/1 | yes (round 25) |
| robot elbow bracket | prismatic | 0/0/1 | no |
| gearbox housing | prismatic | 0/0/1 | no |
| quad motor mount | prismatic | 0/1/2 (LAY-12) | no |
| sheet enclosure | sheet metal | 0/0/1 | no |
| welded bracket | weldment | 0/0/0 | no |

A sheet that lints inside the gate still needs the checker's full-size read before it is
published.

## Community work items

Each item below is self-contained. **Difficulty:**

- **GFI**: good first issue. About a day, local to one file, with a clear test.
- **M**: medium. A few days, touches two or three modules.
- **H**: hard. Design work, a new algorithm or new geometry code.

Before starting, comment on the matching GitHub issue so two people do not build the same
thing. Every item has the same base acceptance on top of its own criteria:

- CI is green;
- the scoreboard is no worse;
- no published sheet changes without a golden update explained in the PR.

Items marked with a rule id that does not exist yet (SHM-*, WLD-*) include writing that rule:
add it to `drawing_lint/rules.py` and `drawing-checklist.md`, with a fixture.

| # | Item | Entry files | Accepted when | Diff. |
|---|---|---|---|---|
| 1 | **Diameters on long views between extension lines, not leaders.** On a turned part's longitudinal view a diameter is dimensioned across the outline. | `drawing/annotate.py` (`Builder.turned`), `drawing/layout.py` (`_draw_linear`) | The pump hub sheet loses that minor finding; no other sheet gains one | GFI |
| 2 | **LAY-04 leader crossings: try mirrored leader angles first.** The callout search tries the mirror image of a crossing leader before moving the text. | `drawing/layout.py` (`Layout.callout`) | LAY-04 count goes down on at least four sheets and up on none | GFI |
| 3 | **Section and view letters never reuse a datum letter, from one helper.** Today the rule (no datum letters, no I, O, Q per Y14.3) is inline. | `drawing/draft.py` (section letters, about lines 697-705) | One helper used for every section and view letter; unit test with datums A, B, C, D and two sections | GFI |
| 4 | **Linter INS-07/09/10 read the `Measure` from `plan.json`**, instead of a regex over the description | `drawing_lint/rules.py` | Same findings as today on every fixture in `tests/fixtures/drawing_lint/` and on the eight hero sheets | M |
| 5 | **Shared visibility module**: one place that answers "visible circle at this axis", "hidden rings" and "entry face" | new `drawing/visibility.py`; callers `annotate.hole_visible`, `views.find_circle`, `draft._hide_back_blind` | The duplicated logic is removed; CMP-03 = 0 on all sheets; unit tests for front and back blind holes and coaxial counterbores | M |
| 6 | **Dimension-graph closure.** A chain that forms a cycle gets exactly one reference link, so no feature is over- or under-dimensioned. | `drawing/dimmap.py` | CMP-01 and CMP-02 invariant tests: a closed chain, an open chain and a cycle | M |
| 7 | **Serialisable view projections**, so layout tests run without OCCT | `drawing/views.py` (`View`), new `tests/fixtures/views/` | Layout tests run in under 10 s with no build123d import; the fixtures are regenerated by a script | M |
| 8 | **Turned template.** Longitudinal view, section for internal features, removed sections for keyseats and flats, details for grooves, lengths from the datum end face. | new `drawing/templates/turned.py` | Spindle shaft and pump hub pass the gate on v2; golden IR stable across two runs | M |
| 9 | **Prismatic template.** View choice, a section through the most bores, the ordinate origin on a visible datum face, pockets profile-to-model with reference sizes. | new `drawing/templates/prismatic.py`, `drawing/section.py` (`plan_section`) | Robot elbow bracket, heatsink block and quad motor mount lint-clean | H |
| 10 | **Casting template.** As-cast dimensions with an ISO 8062 tolerance note, kept apart from machined dimensions. | new `drawing/templates/casting.py`, `inspection/plan.py` | Gearbox housing lints 0/0/at most 2 | H |
| 11 | **Sheet metal.** Flat pattern view, bend table, OUTSIDE dimensions, PEM hardware table. The unfold is new geometry code. | new `drawing/templates/sheet.py`, geometry `flat_pattern` | Sheet enclosure passes the gate; new rules SHM-01 to SHM-03 with fixtures; the flat length matches a K-factor unfold within 0.1 mm on testbench sheet parts | H |
| 12 | **Weldment.** Item balloons and a cut list, hatch per member, one AWS A2.4 symbol and one plan row per joint, MACHINE AFTER WELDING where it applies. | new `drawing/templates/weldment.py`, `drawing/weld.py`, `model.Member` | Welded bracket passes the gate; new rules WLD-01 to WLD-04 with fixtures; the cut list matches `PartGeometry.members` | H |
| 13 | **Global joint placement.** Simulated annealing or large-neighbourhood search over every dimension's candidates, with the linter as the cost and the top-K checked with `lint_text`. OR-Tools CP-SAT is allowed; shapely is not. | new `drawing/place.py` | Scoreboard no worse than v1 on all eight sheets and better on at least three; deterministic (same seed, same sheet) | H |
| 14 | **Inch mode on the sheet** (exports already support inches through `exports/units.py`) | `drawing/fmt.py`, `PartGeometry.units` | Inch golden for one part; that sheet lints with the same counts as its mm sheet | M |
| 15 | **Close the visual-only linter gaps**: a feature control frame with no leader, an arrow ending inside material, weldment members hatched as one | `drawing_lint/rules.py` | One fixture per rule that fails without the rule and passes on the published sheets; `drawing-checklist.md` rows move from [V] to [L] | M |
| 16 | **Every past visual finding as a lint fixture.** Review rounds 2-22 in `docs/reviews/` list findings made by eye. | `tests/fixtures/drawing_lint/`, `tests/test_drawing_lint.py` | One fixture per finding; each fixture fails before its rule exists, or is listed as still visual-only | GFI |
| - | **Retire v1**, once v2 covers every family | the code listed under [Keep, adapt, replace](#keep-adapt-replace) | v1 code deleted; all eight sheets no worse; golden IR unchanged | M |

### Community work list

Each item above is drafted as a GitHub issue with the `drawings` label, with the same
entry files and acceptance. Look for the matching issue before starting and comment there.
These further items came out of the last review rounds:

| # | Item | Entry files | Accepted when | Diff. |
|---|---|---|---|---|
| 17 | **Far-side or auxiliary view.** The views built are front, top and right. A feature seen only as hidden lines (the enclosure cutout, today called out with FAR SIDE) or on an inclined face (today a note saying an auxiliary view is wanted) gets a built rear, left or auxiliary view. | `drawing/draft.py` (view set), `drawing/views.py` (`frame_for`, `project_view`), `drawing/annotate.py` (`_far_side`), `drawing/choose.py` | The enclosure cutout is dimensioned in a view where it is visible; no hero sheet worse | H |
| 18 | **Gearbox ordinates from the datum reference frame.** The hole ordinates are basic but run from the left face, not from datums B and C. `origin` moves an ordinate set's zero onto a cited datum only when a plan row locates that datum from the old face, which the gearbox plan does not have. | `drawing/gdt.py` (`_from_datum`, the `origin` move) | Basic ordinates originate at the datums the frame cites; gearbox no worse | M |
| 19 | **Quad view share (LAY-12).** The principal views span 5% of the drawing area. | `drawing/choose.py` | Quad LAY-12 gone; no other sheet worse | M |
| 20 | **Invariants I10 and I7 through stock size**, from the plan side | `drawing/invariants.py`, `inspection/plan.py` | One passing and one failing test each | M |

Items 11 (flat pattern and bend table) and 12 (cut list and item balloons) cover the other
two open review findings. An item that lands before the freeze is removed from this list.

## Rules

- The linter is the referee. Do not weaken a rule to make a sheet pass. If a rule is
  wrong, fix it in its own PR with a fixture that shows why.
- No silent fallbacks. When the generator cannot do something properly, the drawing is
  "not ready" with a reason. It never prints a guess.
- Clean-room work only. Never copy drawing code or symbol libraries from GPL, AGPL, LGPL,
  non-commercial or unlicensed sources. Standards (ASME Y14.5, ISO 128, ISO 129, AWS A2.4)
  are read and implemented, not copied.
