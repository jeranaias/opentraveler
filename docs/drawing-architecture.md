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
| 5 | Sheet-metal template (flat pattern) | **[TBC H40]**: community if not started |
| 6 | Weldment template | **[TBC H40]**: community if not started |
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

**[TBC: final 16-item list from the coordinator replaces or confirms the rows below.]**

| # | Item | Entry files | Acceptance criteria | Diff. |
|---|---|---|---|---|
| 1 | **Unidirectional ordinate text.** Ordinate values read from the bottom of the sheet, per ASME Y14.5 unidirectional style. | `drawing/layout.py` (ordinate text), `drawing_lint/rules.py` CON-09 | CON-09 count 0 on every hero sheet; new fixture in `tests/fixtures/drawing_lint/` | GFI |
| 2 | **Lint-rule fixtures for open visual findings.** Turn one finding from a review round (`docs/reviews/`) into a linter rule. | `drawing_lint/rules.py`, `tests/test_drawing_lint.py` | The rule fires on a fixture with the defect and not on the published sheets; it is documented in `drawing-checklist.md` with its id and severity | GFI |
| 3 | **Balloon audit table in the review packet**: balloon, row, Measure, printed text, view | `scripts/review_drawings.py` | `audit.md` written per part; every balloon appears exactly once; unit test on a small part | GFI |
| 4 | **Golden IR for one more sheet**, once it passes the gate | `tests/golden/drawing/`, `drawing/ir.py` | Golden JSON committed; the test fails when one dimension is removed | GFI |
| 5 | **`Measure` coverage.** Every characteristic on the testbench families carries a Measure. | `inspection/plan.py`, `model.py` | Testbench run reports Measure on 100% of rows; `tests/test_inspection_plan.py` asserts it per family | M |
| 6 | **IR invariants I1-I6** as "not ready" reasons | `drawing/invariants.py` | Each invariant has a passing and a failing unit test; a failed invariant shows in `Drawing.confidence.reasons` | M |
| 7 | **One datum source.** Remove `gdt._datums` and `_ordinate_datums`; datums come from `plan.datums` only. | `drawing/gdt.py` | TOL-15 count 0; no datum letter on any sheet that is absent from `plan.datums` (invariant test) | M |
| 8 | **`visibility.py`**: one module answering "visible circle at this axis", "hidden rings" and "entry face" | `drawing/visibility.py` (new), callers in `annotate.py`, `gdt.py`, `section.py` | Duplicated logic (`hole_visible`, `find_circle`, `_hide_back_blind`) is removed; CMP-03 no worse | M |
| 9 | **P5 sheet and scale chooser** with fit as a hard constraint, then fill 0.45-0.70, preferred scales only | `drawing/choose.py`, `drawing/draft.py` | No sheet switches size for a layout-fixable problem; LAY-07 (fill) and LAY-08 (scale) 0 on all eight sheets | M |
| 10 | **Turned template: removed sections for keyseats and flats, details for grooves** | `drawing/section.py`, P2 | Spindle shaft: every keyseat and flat has a removed section, every groove a detail; INS-09 0 | M |
| 11 | **Prismatic template: pockets profile-to-model with reference sizes** | P3 scheme, `drawing/annotate.py` | Gearbox housing pockets carry a profile frame and reference sizes; no INS-09 on pocket walls | M |
| 12 | **Inch display mode for sheets** (dual or inch-primary), using `exports/units.py` | `drawing/fmt.py`, `drawing/titleblock.py` | An inch sheet of every hero part lints with the same C/M/m as its mm sheet; units note in the title block | M |
| 13 | **`bind_by_measure`** replaces value matching | `drawing/dimmap.py`, `drawing/annotate.py` (Val fields only) | Exactly one inspected Val per Measure key; unmatched Vals become reference; INS-01/06/07/09/10 no worse on any sheet, 0 on spindle and robot | H |
| 14 | **P6 global layout**: candidates over the full obstacle set, joint solve, top-K scored by the linter | `drawing/layout.py`, `drawing/choose.py` | All eight sheets score no worse than v1; at least one failing sheet passes; runtime per sheet under 60 s on a CI runner | H |
| 15 | **Sheet-metal flat pattern**: unfold, bend table, hardware table | `geometry/` (unfold), `drawing/` (template) | Sheet enclosure flat pattern length matches the K-factor unfold within 0.1 mm on test parts; bend table lists every bend; sheet enclosure lints with 0 critical and 0 major | H |
| 16 | **Weldment template**: item balloons, cut list, one weld symbol and one plan row per joint, per-member hatch | `drawing/weld.py`, `inspection/plan.py`, template | Welded bracket: INS-10 0 on weld symbols, LAY-07 0, cut list matches `PartGeometry.members` | H |

When v2 covers all four families, a further item, **retire v1**, deletes the replaced code
listed under [Keep, adapt, replace](#keep-adapt-replace).

## Rules

- The linter is the referee. Do not weaken a rule to make a sheet pass. If a rule is
  wrong, fix it in its own PR with a fixture that shows why.
- No silent fallbacks. When the generator cannot do something properly, the drawing is
  "not ready" with a reason. It never prints a guess.
- Clean-room work only. Never copy drawing code or symbol libraries from GPL, AGPL, LGPL,
  non-commercial or unlicensed sources. Standards (ASME Y14.5, ISO 128, ISO 129, AWS A2.4)
  are read and implemented, not copied.
