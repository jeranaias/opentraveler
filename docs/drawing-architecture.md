# Drawing architecture (v2: the plan-projected sheet)

This page covers how the drawing generator is being rebuilt, what stays and what goes,
how a change is tested, and the open work items. A newcomer can pick up any of those items
from here. Start with [ARCHITECTURE.md](ARCHITECTURE.md) for the whole pipeline and
[drawing-checklist.md](drawing-checklist.md) for how a sheet is judged.

> **State at handoff (filled in at the end of the 48-hour build).**
> Published sheets (pass the checker gate): **[TBC H40]**.
> v2 parts on by default: **[TBC H40]**.
> v2 parts behind the switch only: **[TBC H40]**.
> Scoreboard at handoff: [`docs/drawings/scoreboard.json`](drawings/scoreboard.json) **[TBC H40: link valid once CI lane lands]**.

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

- **`Measure`** is an optional field on `Characteristic` (`src/mfgr/model.py`), filled in
  by `inspection/plan.py`. It has five parts:
  - `quantity`: one of size, location, pitch, angle, thread, form, orientation, position,
    runout, surface, weld or count;
  - `feature_ids`: the features measured;
  - `from_ref`: a datum letter or feature id that the location is measured from;
  - `direction`: an axis vector, axial or radial;
  - `scope`: individual, or `pattern(n)`.

  The key `(feature_ids, quantity, from_ref, axis)` replaces value matching.
- **`DrawingIR`** (`src/mfgr/drawing/ir.py`) is written to `drawing.json`. It has two
  kinds of node:
  - `ViewNode`: kind, projection and scale.
  - `AnnNode`: kind, `char_ids`, role (inspected, basic, reference or datum), host view,
    anchors and placement candidates.

  The IR is what golden tests lock. It holds no coordinates, so layout can improve
  without breaking the goldens.

## The compiler passes

Each pass checks an invariant (`src/mfgr/drawing/invariants.py`). A failed invariant
becomes a "not ready" reason on the drawing, never a silent fallback.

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

**The switch.** `MFGR_DRAWING_V2` is a comma list of the v2 parts to turn on:
`bind,choose,datums,order,ordtext`. Empty means v1. A v2 part becomes the default only
when all eight hero sheets score no worse with it on.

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

`.github/workflows/drawings.yml` runs on GitHub-hosted runners with read-only permissions.
**[TBC H40: confirm workflow name and job names once the CI lane merges.]**

1. **Matrix.** The eight hero sheets run as separate jobs with fail-fast off. Each job
   runs the pipeline, lints the sheet, renders it with pypdfium2 to a full-sheet PNG plus
   quadrant PNGs, and uploads the artifacts: svg, pdf, png, `lint.json`, `drawing.json`
   and `plan.json`.
2. **Aggregate.** One job writes a critical/major/minor table into the run summary,
   compared against [`docs/drawings/scoreboard.json`](drawings/scoreboard.json).
3. **Hard fail** when a **published** sheet (one that has passed the gate and is shown to
   users) stops passing the linter.
4. **Golden IR.** `tests/golden/drawing/<part>.json` locks the IR of each published sheet.
   The IR has no coordinates, so a layout improvement does not break it, while a changed
   dimension scheme does.
5. **Review packet.** The packet includes a balloon audit table: balloon, plan row,
   Measure, printed text and view. It is what a human checker reads alongside the PNGs.

On your own machine:

```sh
uv run --with pypdfium2 --with pillow python scripts/review_drawings.py --out out/review/mine
# one part (when --part has landed): ... --part pump_hub
python -m mfgr.drawing_lint out/review/mine/pump_hub/pump_hub.svg \
    --meta examples/hero/pump_hub.meta.json --plan out/review/mine/pump_hub/plan.json --json
```

The two rules every drawing PR follows:

- **No PR makes the scoreboard worse.**
- **Published sheets never change silently.** If a published sheet's IR changes, the PR
  updates the golden IR and says why in its description.

Every major or critical finding from a visual review must become either a linter rule
(`drawing_lint/rules.py`, with a fixture in `tests/fixtures/drawing_lint/`) or an IR
invariant, so it cannot come back.

## Libraries

The libraries in use are pypdfium2 (Apache-2.0/BSD), Pillow (HPND) and numpy (BSD), with
OR-Tools CP-SAT (Apache-2.0) as an option for the P6 solve. **Avoid shapely**, because its
GEOS dependency is LGPL, and resvg. New dependencies must be permissive: see
[CONTRIBUTING.md](../CONTRIBUTING.md).

## What landed in the 48-hour build

| Phase | Content | State |
|---|---|---|
| 0 | CI matrix, scoreboard, review packet, golden lock for the published sheets | **[TBC H40]** |
| 1 | `Measure` on every characteristic, filled by `plan.py`; sheets byte-identical | **[TBC H40]** |
| 2 | IR, P0/P3/P4 and invariants through the Ann bridge; turned, then prismatic | **[TBC H40]** |
| 3 | `visibility.py`, P2, templates | **[TBC H40]** |
| 4 | P5, plus P6 global layout with the linter in the loop, plus P7 | **[TBC H40]** |
| 5 | Sheet-metal template (flat pattern) | Community (item 11) |
| 6 | Weldment template | Community (item 12) |
| 7 | Retire v1 | Community |

Per-sheet state at handoff (critical/major/minor from the linter):

| Part | Family | State |
|---|---|---|
| pump hub | turned | **[TBC H40]** |
| heatsink block | prismatic | **[TBC H40]** |
| spindle shaft | turned | **[TBC H40]** |
| robot elbow bracket | prismatic | **[TBC H40]** |
| gearbox housing | prismatic | **[TBC H40]** |
| quad motor mount | prismatic | **[TBC H40]** |
| sheet enclosure | sheet metal | **[TBC H40]** |
| welded bracket | weldment | **[TBC H40]** |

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

### Being built in the 48 hours

These items are being worked on now. Any that has not landed by the handoff joins the list above
as a community item, with the acceptance shown here.

| Item | Entry files | Accepted when | Diff. | State |
|---|---|---|---|---|
| CI drawing matrix, scoreboard and review packet with a balloon audit table | `.github/workflows/drawings.yml`, `scripts/review_drawings.py`, `scripts/scoreboard.py` | Every hero sheet linted per PR; a published sheet that regresses fails the run | M | **[TBC H40]** |
| Golden IR for the published sheets | `tests/golden/drawing/`, `drawing/ir.py` | Removing one dimension from a published part's plan fails the golden test | GFI | **[TBC H40]** |
| `Measure` on every characteristic | `model.py`, `inspection/plan.py` | Every row on the eight hero parts carries a Measure; v1 sheets byte-identical | M | **[TBC H40]** |
| IR invariants | `drawing/invariants.py` | One passing and one failing test per invariant; failures show as "not ready" reasons | M | **[TBC H40]** |
| `bind_by_measure` replaces value matching | `drawing/dimmap.py`, `drawing/annotate.py` | One inspected dimension per Measure key, never a value match; INS-09 and INS-10 0 on spindle and robot | H | **[TBC H40]** |
| Sheet and scale chooser (P5), linter in the loop | `drawing/choose.py`, `drawing/draft.py` | Fit is hard; LAY-07 and LAY-08 0; no sheet changes size for a layout-fixable finding | M | **[TBC H40]** |
| One datum source (`plan.datums`) | `drawing/gdt.py` | TOL-15 0; no datum letter on a sheet that is absent from the plan | M | **[TBC H40]** |
| Unidirectional ordinate text | `drawing/layout.py` | CON-09 0 on every hero sheet | GFI | **[TBC H40]** |
| Enclosure 32 SQ BASIC, gearbox 45°, quad section and perpendicularity, welded hatch | per-sheet fixes | That sheet's finding gone, no other sheet worse | M | **[TBC H40]** |

## Rules

- The linter is the referee. Do not weaken a rule to make a sheet pass. If a rule is
  wrong, fix it in its own PR with a fixture that shows why.
- No silent fallbacks. When the generator cannot do something properly, the drawing is
  "not ready" with a reason. It never prints a guess.
- Clean-room work only. Never copy drawing code or symbol libraries from GPL, AGPL, LGPL,
  non-commercial or unlicensed sources. Standards (ASME Y14.5, ISO 128, ISO 129, AWS A2.4)
  are read and implemented, not copied.
