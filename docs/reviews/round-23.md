# Drawing review, round 23

Robot and spindle come from CI drawing-matrix run 46238118038 (drawing/sheet-lane 7970a65). The only
change after the announced head, 6964848, adds an empty DEFAULT_V2 set, so the output is the same. The
enclosure, pump hub and welded bracket come from run 46237859070 (drawing/integ1 f8628e9). I relinted
everything on the test machine with checker head 5bb1a43, which adds TOL-16, INS-11 and the CON-07 and
INS-10 changes below. Full-size visual review against ASME Y14.5-2018 / Y14.100 and AWS A2.4.

## Verdicts (critical/major/minor)

| Sheet | Linter (5bb1a43) | Visual | Verdict |
|---|---|---|---|
| robot_elbow_bracket (OT-1001) | 0/1/2 | 0/3/2 | FAIL |
| spindle_shaft (OT-1004) | 0/1/1 | 0/1/1 | FAIL |
| pump_hub (OT-1007), published | 0/1/1 | 0/1/1 | **FAIL - withdraw or fix** |
| heatsink_block (OT-1006), published | 0/0/2 | unchanged | PASS |

## robot_elbow_bracket - FAIL

Correct now:
- The M4 frame matches plan row C007 cell by cell: ⌖ Ø0.2 | A | D | B, RFS.
- Ø60 and 45° are boxed, and the 45° is taken from the D-B centreline.
- A, B and D are engineer datums in the plan.
- Datum A is on the bottom face in Section A-A.
- The section's pocket floors stop at the walls.
- All 30 balloons match their rows, and no plan row is left without a balloon.

Major:
1. **The profile symbol renders as a filled box (TOL-16).** Both pocket frames set '⌓' as text in the
   Helvetica/Arial stack, which has no such glyph, so the PDF shows ■ and the frame names no
   characteristic. Draw it as strokes, as position, flatness and runout already are.
2. **Datum D designates the wrong feature.** The D symbol hangs from the shoulder of the "Ø38 THRU" line
   of the combined callout, so it reads as the Ø38 through hole. The plan's D is the Ø47 H7 bearing seat.
   Attach D to the Ø47 seat itself: the counterbore's outline or extension in Section A-A, or a leader of
   its own to the Ø47 circle.
3. **The pockets' true profile is not defined from the datum frame of their | A | B | D | profile
   control.**
   - The basic ordinates 94.25, 113.5 and 132.75 start at the "0" on the left boss tip. That is not a
     datum, and it reaches D only through the toleranced 36.
   - The 2X pockets are located only by the reference dimensions (82.6) and (144.4).
   - The Y positions and the outline shapes are not basic, and the round-17 notes saying the outline is
     defined by the model are gone.

   Give basic dimensions from D and B. If the model carries the geometry, add a note that the undimensioned
   pocket geometry is basic per the model, and keep the basics tied to the datums.

Minors: CON-09 (rotated ordinate values) and LAY-04 (three leader crossings).

## spindle_shaft - FAIL

Fixed: each collar "8" (balloons 7 and 9) and each relief "2" (balloons 5 and 10) now has its own
dimension and balloon. I checked all four at full size, and each spans its own feature.

Major:
1. **Balloon 12 inspects C001, overall 312 ±0.4, on the reference dimension "(312)" (INS-11).** The chain
   20 + 4 + 38 + 2 + 8 + 160 + 8 + 2 + 22.5 + 47.5 closes on 312, so making it reference is right as
   drafting. But the plan holds ±0.4 while the chain stacks to ±1.8.
   - If the overall is the requirement, dimension 312 and make one chain link reference.
   - Otherwise the plan drops C001.

Minor: LAY-04.

## pump_hub - FAIL (published sheet)

Balloon 3 inspects C001, overall 58 ±0.25, on "(58)", which the chain 4 + 14 + 40 closes (INS-11). This is
the same defect as the spindle's. The published SVG carries it, and I passed it in round 17 without
seeing it.

## Linter changes

- **CON-07:** holes that are members of a grid or hex field no longer count as a bolt circle when they
  only coincide at one distance from an unrelated hole. The exemption needs both conditions: they bunch in
  one arc of 120° or less, and each has a same-size neighbour closer than R/4 in a field at least three
  times larger. On the enclosure, three 37X Ø4 field holes sat 65.95 from each Ø4.22 PEM hole. That gave
  two majors and two minors, and all four are gone. No other sheet changes.
- **TOL-16 (major):** flags a geometric characteristic symbol set as font text.
- **INS-11 (major):** flags a toleranced plan row ballooned on a reference dimension.
- **INS-10:** an AWS both-sides weld symbol carrying exactly two weld rows (arrow side and other side) is
  one symbol for two welds, not one dimension for two features. A one-sided symbol carrying several
  joints, or a both-sides symbol carrying more than two, still fails. On the welded bracket two
  criticals go and two remain; the remaining two are four-joint symbols.
