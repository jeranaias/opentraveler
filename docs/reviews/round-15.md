# Drawing review, round 15 (integ-1)

Drawing head 99c3722 on drawing/integ1, based on integ-1 b48daec. Rendered on the test machine with the head's own
linter, which is mine plus a stricter LAY-02 (0.25 mm clear gap around balloons). Full-size visual review
against ASME Y14.5-2018 / Y14.100.

The drawing agent's lint results (all four clean) came from render i1e, which does not include 99c3722.
99c3722 changes how angle dimensions are placed, and it regresses pump hub and robot.

## Verdicts (critical/major/minor)

| Sheet | Linter | Visual | Verdict |
|---|---|---|---|
| spindle_shaft (OT-1004) | 0/0/1 | 0/0/2 | PASS |
| heatsink_block (OT-1006) | 0/0/2 | 0/1/3 | FAIL |
| pump_hub (OT-1007) | 0/4/1 | regression confirmed | FAIL |
| robot_elbow_bracket (OT-1001) | 0/2/2 | not reviewed | FAIL (linter) |

## spindle_shaft - PASS

The geometry on integ-1 differs from round 14: the flats are 30 long at 75 with 36 across flats, and there is a new 0.5 X 45 chamfer.
Views, sections and callouts all agree with it. Frames are unchanged:
- total runout 0.003 to A-B;
- keyseat ⌖ 0.8 | A-B | C, with 288 boxed from datum C on the front end face.

Minors:
1. The front journal callout (balloons 18-19) has moved to the lower left. Its leader runs about 100 mm and
   crosses the 38 and 312 dimension lines, and datum A now hangs just above the SECTION D-D dimension. Put the
   callout above the journal, as in round 14.
2. Leader crossings (LAY-04, 16).

Balloons sit clear of all text at full size, so the textLength fix holds.

## heatsink_block - FAIL

Major:
1. **The top view draws the four M3 holes as visible arcs, but those holes don't exist on the top.**
   F005..F008 are blind from the base face (Ø2.5 drill, 6 deep). The slot floor is at z = 8, so they
   never break through, yet the top view shows them as solid "C" arcs in the fin gaps. Leave them out of
   the top view, or draw them hidden.

Minors:
1. Top view ordinates 1 and 87 have no balloon and locate an edge 1 mm in from the 0/88 body edges that no view
   identifies. Name the feature or drop them.
2. Note 4 "FIN ROOTS R2" repeats the R2 in the slot callout.
3. Aligned (rotated) dimension text (CON-09) and leader crossings (LAY-04).

## pump_hub - FAIL (regression from 99c3722)

The 30° angle dimension for the 2X M10 holes now has a larger radius, and its arc runs through the
"28.3 +0.2/0" keyway dimension and ends on nothing. The linter reports this as:
- LAY-03 x2 (text crossed by a line);
- LAY-05 (arrowhead touching nothing);
- LAY-07 (sheet use 76%).

At 9dbbc3f (round 14) the same sheet passed.

## robot_elbow_bracket - FAIL (linter)

The linter reports LAY-03 (the 45° text is crossed by a line) and LAY-07 (sheet use 38%). The drawing
agent's i1e render, without 99c3722, had it at 0/0/2. Re-gate it on a head that keeps the angle fix away
from these sheets.
