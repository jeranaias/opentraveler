# Drawing checker's checklist

This is the bar a generated drawing must clear before a person signs it. It is
written for a senior mechanical checker with a red pen, and it is the source of
the rule ids used by the automated linter (`src/mfgr/drawing_lint`) and by the
review records in `docs/reviews/`.

Standards are cited by clause name only. Where this list says "per ASME Y14.5",
read it as "in the manner that standard sets out". The wording here is our own.

- ASME Y14.5-2018, *Dimensioning and Tolerancing*: chapters on general
  dimensioning, tolerancing, datum reference frames, form, orientation,
  location, profile and runout.
- ASME Y14.100, *Engineering Drawing Practices*: drawing content, title block,
  notes and revisions.
- ISO 128 (series), *Technical product documentation, general principles of
  representation*: line types, views, sections and cuts.
- ISO 129-1, *Indication of dimensions and tolerances*: dimension and
  extension lines, terminators, arrangement of dimensions, special indications.
- Supporting: ISO 5455 *Scales*, ISO 3098 *Lettering*, ISO 286 *Limits and
  fits*, ISO 7200 *Title blocks*, ISO 6410 *Screw threads*, ISO 2768 *General
  tolerances*.

## How a sheet is judged

| Severity | Meaning | Examples |
|---|---|---|
| **critical** | The part made to this sheet can be wrong, or a functional requirement is lost. | A bearing fit drawn with the general tolerance. A keyed bore with no keyway. A missing thread class. |
| **major** | A competent checker returns the sheet. The intent can be recovered, but only by guessing or by asking. | A dimension to a hidden line. Two balloons on one dimension. Overlapping text. No section through a bored part. |
| **minor** | Workmanship. The part is right, but the sheet is not up to house standard. | A centreline overrun of 9 mm. A leader drawn horizontal. A 1:2.5 scale. |

A sheet **passes** only with zero critical findings, zero major findings and at
most two minor findings. The linter's findings count. So do the checker's
visual findings: the linter cannot see everything.

Each rule below is marked **[L]** when the linter checks it, **[L~]** when the
linter checks part of it, or **[V]** when only the visual review can check it.

### Running the linter

```
python -m mfgr.drawing_lint SHEET.svg --meta examples/hero/<part>.meta.json \
    --plan plan.json --drawing drawing.json --geometry geometry.json [--json]
```

All inputs other than the SVG are optional. The exit status is 0 when the
linter's share of the gate passes. `scripts/review_drawings.py` regenerates
every hero and test sheet, lints each one, and renders full-sheet and quadrant
PNGs for the visual review. The linter reads only what the printed sheet shows:
line weights and dash patterns (ISO 128 line types), text, arrowheads and
balloons. It does not trust the generator's own self-checks.

---

## 1. Completeness (CMP)

| Id | Rule | Sev | |
|---|---|---|---|
| CMP-01 | Every feature is fully defined: its size, its location from datums, and its form where form matters (depth, bottom shape, thread length, groove section). Nothing is left to be scaled off the sheet. | critical | [V] |
| CMP-02 | Nothing is double-dimensioned. A chain with an overall size leaves one link out, or shows the overall as reference `(...)`. A size shown in two views is shown once. | major | [V] |
| CMP-03 | No dimension, extension line or leader terminates on a hidden line. A feature that is only hidden in every view gets a section or a view that shows it. | major | [L] |
| CMP-04 | Dimensions express design intent and run from the functional datums. A value with more than two decimals, where the design value is a round number, is a derived coordinate (for example, a hole on a bolt circle given as an X/Y ordinate). Give the bolt circle and the angle instead. | major | [L] |
| CMP-05 | Every feature named in the part requirements (fits, keyways, grooves, threads, runouts, finishes) appears on the sheet as that feature, with its own callout. | critical | [L~] |
| CMP-06 | Features are recognised for what they are. An O-ring groove is not a through hole. A step is not a chamfer. A keyed bore is not a plain bore. A thread is not its tap drill. A misread feature is a critical finding, because the shop will make what is drawn. | critical | [V] |
| CMP-07 | Every callout describes the finished feature, not the operation. "TAP DRILL FOR M10" is an operation; the sheet must say `M10x1.5-6H ↧ 20`. | critical | [L] |

## 2. Tolerancing (TOL)

| Id | Rule | Sev | |
|---|---|---|---|
| TOL-01 | Every tolerance in the part requirements is on the sheet at the feature it belongs to: fit classes (H7, j5, h6, JS9), limit or plus/minus values, and geometric tolerances (runout, position, flatness). A critical requirement missing is critical. A non-critical requirement missing is major. | critical / major | [L] |
| TOL-02 | Fits are given as the ISO 286 class *and* its limits, so that the shop does not have to look them up: `Ø25 H7 (+0.021/0)` or `Ø25 H7` with the limits stacked. | major | [V] |
| TOL-03 | There is a general tolerance block or note that covers every untoleranced dimension, including angles, radii and chamfers. | major | [L] |
| TOL-04 | Where geometric tolerances are used, a datum reference frame is set up: every datum letter used in a feature control frame or a note has a datum feature symbol on the sheet, attached to a real feature. The datums are functional (the bore that locates on the shaft, the journals that carry the bearings). | major | [L~] |
| TOL-05 | Plus and minus values are written consistently: both limits have the same number of decimals; a zero limit is written as `0` with no sign; a bilateral equal tolerance uses `±`. Units are not mixed. | minor | [V] |
| TOL-06 | Surface texture requirements from the part requirements (for example, Ra 0.8 on a seal face, Ra 0.4 on ground journals) are on the sheet as symbols at the surface or as a note that names the surface. | major | [L~] |
| TOL-07 | Threads carry the full designation with the tolerance class (M10x1.5-6H, M30x1.5-6g) and the thread depth for blind threads. | critical | [L~] |
| TOL-08 | Geometric tolerances are feature control frames attached to the controlled feature, and datums are datum feature symbols on the datum features. A runout, flatness, position or perpendicularity requirement written as a note, a datum defined in a note ("DATUM A = BORE"), or a plus/minus suffix after a geometric tolerance ("0.02 (0.02/-0)") is a finding per occurrence. | major | [L] |

## 3. Conventions (CON)

| Id | Rule | Sev | |
|---|---|---|---|
| CON-01 | Third-angle projection, with the projection symbol in the title block. | major | [V] |
| CON-02 | Projected views line up with the view they are projected from: the top view sits directly above the front view and shares its width, and the side view sits beside the front view and shares its height. A view that is moved out of line is labelled with its direction and is located by a view arrow. | major | [L] |
| CON-03 | Every hole or boss shown as a circle has a centre mark. Every axis of a turned feature has a centreline. | major | [L] |
| CON-04 | Centrelines run 2 to 5 mm beyond the outline of the feature they mark. They do not stop short, they do not run across into another view, and they do not end in empty space well clear of the part. | minor | [L] |
| CON-05 | Hidden lines appear only where they add information, and they never carry dimensions (see CMP-03). | minor | [V] |
| CON-06 | A bored, turned or recessed part with internal features (bores, counterbores, grooves, internal steps, keyways) has a section view. The section has a cutting-plane line with arrows and letters, the label `SECTION A-A` under the view, 45° thin hatching evenly spaced, and no hidden lines inside the section. | major | [L~] |
| CON-07 | Holes on a common circle are dimensioned as a pattern: the number of holes, the hole size, `EQ SP` or the angle, and the circle diameter (`6X Ø11 THRU EQ SP ON Ø95 PCD`, or the circle as a basic diameter). The circle is drawn as a centreline circle. Individual X/Y coordinates for holes on a circle are not acceptable. | major | [L] |
| CON-08 | Standard callouts are used, in standard order. Hole: `nX Ø size THRU` or `↧ depth`. Counterbore: `⌴ Ø size ↧ depth` under the hole. Countersink: `⌵ Ø size X angle`. Thread: designation, class, depth. Keyway: width with its tolerance class, and depth given as the distance from the opposite side of the bore or shaft (t1/t2 form). O-ring groove: groove diameters, width and depth, with a detail of the groove section and its surface finish. Chamfer: `C1` or `1 X 45°`, and the chamfer is a chamfer, not a step. | major | [V] |
| CON-09 | One dimensioning system per sheet. Under ASME practice dimension text is unidirectional (reads from the bottom of the sheet). Under ISO, aligned text reads from the bottom or the right. Do not mix the two. | minor | [L] |
| CON-10 | Symbols for diameter, radius, square, depth, counterbore and countersink are used instead of words. | minor | [V] |

## 4. Layout and legibility (LAY)

| Id | Rule | Sev | |
|---|---|---|---|
| LAY-01 | Text height on the printed sheet is at least 3.5 mm for dimensions, notes, balloons and view labels. Text height here means the font size as set. The capital height must also be at least 2.5 mm. Title block field labels may be smaller, but not below 1.8 mm. | major | [L] |
| LAY-02 | No text overlaps other text, a balloon, or view geometry. | major | [L] |
| LAY-03 | No line runs through text. Dimension lines break for their value. | major | [L] |
| LAY-04 | Leaders do not cross each other (major). Leaders and dimension lines cross extension lines only where it cannot be avoided (minor). | major / minor | [L] |
| LAY-05 | Every arrowhead ends on something: an outline, an extension line, or (for a leader to a surface) a dot inside it. An arrow that touches nothing is major. Leaders are inclined (not horizontal or vertical) and start from the beginning or end of the text (minor). | major / minor | [L~] |
| LAY-06 | Balloons do not touch each other, the geometry, text, or any dimension, extension or centre line, and sit close to the dimension or feature they identify. | major | [L] |
| LAY-07 | Sheet use: the views, with their dimensions and notes, fill 40 to 75% of the drawing area (the frame less the title block). Below 40% the scale is too small or the sheet too big. Above 75% the sheet is crowded. | major | [L] |
| LAY-08 | The scale is from the standard series (1:1, 1:2, 1:5, 1:10, 1:20, 1:50, 1:100, 2:1, 5:1, 10:1, 20:1) and is the largest that gives a clear sheet. Every view at a scale other than the sheet scale states its own scale. | minor | [L] |
| LAY-09 | Spacing: the first row of dimensions sits about 10 mm from the outline. Later rows sit 6 to 8 mm apart. Smaller dimensions sit inside larger ones, so that extension lines do not cross dimension lines. | minor | [V] |
| LAY-10 | Everything is inside the frame and clear of the title block. | major | [L] |
| LAY-13 | View-scale rule (when enforced via `Config.view_width_share_min=0.40` or `mfgr.drawing.scale`): the widest principal view spans at least 40% of sheet width; use a larger standard scale, a smaller ISO sheet, or a conventional broken view for long slender parts. | major | [L] |

For native wire-harness (`HAR-01..06`), manufacturing nest layout (`NST-01..05`), and multi-view
general arrangement checks, see [native-drawing-types.md](native-drawing-types.md).

## 5. Title block and notes (TBN)

| Id | Rule | Sev | |
|---|---|---|---|
| TBN-01 | The title block holds the title, part number, revision, material, finish, scale, sheet size, sheet number, date, drawn/checked/approved fields, units and the projection symbol. Material is never "NOT SPECIFIED" on a sheet for release. | major | [L] |
| TBN-02 | The part number and revision match the part record. | critical | [L] |
| TBN-03 | The notes give: the units and the standard the sheet is read to; the general tolerances; edge-break and burr requirements; finish, heat treatment and hardness where the part requirements carry them. | major | [L~] |
| TBN-04 | Notes are numbered 1, 2, 3 ... without gaps. A note is not repeated in the title block in different words. | minor | [L] |

## 6. Inspection linkage (INS)

| Id | Rule | Sev | |
|---|---|---|---|
| INS-01 | One balloon per characteristic. A characteristic id appears in exactly one balloon. | major | [L] |
| INS-02 | Every characteristic in the inspection plan is ballooned on the sheet. A critical characteristic that is not ballooned is a critical finding. | major / critical | [L] |
| INS-03 | Every balloon refers to a characteristic in the plan. | major | [L] |
| INS-04 | Balloon numbers run 1..N without gaps or repeats. A range balloon (`7-9`) covers consecutive numbers and lists one characteristic per number. | major | [L] |
| INS-05 | Balloon numbers match the plan and the drawing record: the number on the sheet for a characteristic is the number the plan and the export carry. | major | [L] |
| INS-06 | One dimension carries one balloon. Two or more single balloons stacked against one dimension mean either the plan double-counts one dimension or the drawing hides two features behind one value. Use one range balloon, or split the dimension. | major | [L] |
| INS-07 | A balloon sits next to the dimension or feature it identifies, so that an inspector cannot tie it to the wrong value. | major | [V] |

---

## 7. Golden references: how professional definitions dimension the same features

We studied the NIST MBE PMI test cases (Combined Test Cases CTC 01 to 05 and
Fully-Toleranced Test Cases FTC 06 to 11). These are US government work,
published by NIST's Smart Connected Manufacturing Systems group. They are
model-based (annotations on 3D views rather than orthographic sheets), but
they apply the same Y14.5 grammar we need. The files are kept on the test machine
under `~/golden/nist/` and are never committed. The conventions they use:

1. **Notes block first, numbered, headed "NOTES (UNLESS OTHERWISE
   SPECIFIED)".** It states the governing standards, the units on a line of
   their own, and a blanket profile tolerance for untoleranced surfaces,
   referenced to datums A|B|C. That blanket profile does the job of a general
   tolerance block on a GD&T sheet.
2. **Hole callouts are counted and stacked.** The pattern is `nX Ø size ±tol`,
   followed by the counterbore line `⌴ Ø size ±tol ↧ depth ±tol`, followed by
   the position frame on the next line. All the holes in a pattern share one
   callout. "INDIVIDUALLY" is added when a tolerance applies to each feature
   separately.
3. **Fit classes are written as the class**, for example `Ø3.5 G6`. Limit
   dimensions are stacked with the upper limit over the lower (`35.2` over
   `34.8`) or written as `Ø34.8 - 35.2`.
4. **Unilateral tolerances use a bare zero**, for example `Ø35 0/-0.2` and
   `Ø35 +0.2/0`. Unequal bilateral tolerances are stacked (`+0.05` over
   `-0.10`), with both values to the same number of decimals.
5. **Threads carry the class**, for example `2X M3x0.5-6g`.
6. **Every datum in a frame has a datum feature symbol** on a real feature
   (a planar face, a bore, a slot). Datum targets are used on cast surfaces.
7. **Turned parts are controlled by runout to the common axis.** The flanged
   turned part (CTC 05) uses circular and total runout to `A-B`, where A and
   B are journals or diameters. It does not use position for coaxial
   diameters. Our spindle and pump hub need the same treatment.
8. **Patterns on a circle are located from the axis, never by X/Y
   ordinates.** The flange hole patterns on CTC 02 carry one counted callout
   (`2X Ø100 ±0.15`, `2X Ø52 ±0.15`) and a position frame. Their locations are
   basic values from the model, and the case notes set up polar directions
   about the bore axis for the tolerance zones. On a 2D sheet the equivalent
   is a counted callout on a basic bolt-circle diameter with equal spacing.
   This is the convention CON-07 enforces.
9. **Basic dimensions sit in boxes**, and toleranced values are written in
   full. No value on any of these definitions carries more decimals than its
   tolerance needs. This supports CMP-04.
10. **Feature control frames sit with the size callout of their feature**, by
    leader to the feature. Frames are never placed loose in the notes. Each
    surface-texture or form requirement is attached to the surface it
    controls.

For orthographic sheets, which the NIST cases do not show, we follow ISO 128
and ISO 129-1. Sections are hatched at 45° and labelled `SECTION A-A`.
Dimensions sit outside the views where they can. Chains run from a datum
face.
