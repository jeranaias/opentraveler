# Drawing review, round 24

Robot comes from CI Drawings run 46242477927. That run built drawing/sheet-lane 11be6c5, and the
coordinator announced it as drawing/integ1 0be72bc. The robot SVG in that run is byte-identical to the one
from run 46242086744 (040e406), and its drawing.json is the same. So the full-size review of 040e406 below
covers this head. The CI linter scores the robot 0/0/1 (LAY-04). Checked against ASME Y14.5-2018 / Y14.100
at full size.

## Verdicts (critical/major/minor)

| Sheet | Linter (CI) | Visual | Verdict |
|---|---|---|---|
| robot_elbow_bracket (OT-1001) | 0/0/1 | 0/1/1 | FAIL |
| heatsink_block (OT-1006), published | 0/0/1 (CI), 0/0/2 (checker 2ead747) | unchanged | PASS |

## robot_elbow_bracket - FAIL

Fixed since round 23:
1. **Profile symbol (round-23 major 1).** Both pocket frames draw ⌓ as strokes. At full size it reads
   as the profile-of-a-surface arc, not a filled box. TOL-16 is clear.
2. **Datum D (round-23 major 2).** D has its own leader to the Ø47 seat. Two corners of the triangle
   sit on the Ø47 circle (within 0.11 mm), so the base lies on the feature, and the apex points away
   from it. The M4 frame still matches plan row C007: ⌖ Ø0.2 | A | D | B, RFS, with Ø60 and 45° boxed.

Still open (major):
3. **The pockets' true profile is not defined from the D/B datums (round-23 major 3).**
   - The basics still start at the "0" on the boss tip.
   - The 2X pockets are reference-only.
   - The Y positions and the outline are not basic.

   This is waiting on MAP's plan rows, as the coordinator noted. The linter cannot see it because the
   frames and the basics are each well formed on their own.

Minor: LAY-04 (leader crossings).

Nothing new at this head.

## Readability: LAY-12

Checker 2ead747 adds LAY-12 (major). It flags a sheet when the box around the principal views (the
geometry only, without dimensions, notes or balloons) covers less than 10% of the usable frame. The usable
frame is the frame less the title block's band.

LAY-07 counts dimensions, notes and balloons as used space. A speck of a part with its dimensions fanned
out around it therefore passes LAY-07, so LAY-07 stays unchanged. LAY-11 only judges the pictorial
against the free space.

The SHEET lane's choose floor (views at least 18% of the frame) sits above this lint floor, so a sheet
picked by the chooser clears LAY-12 with margin.

Calibration (share of the usable frame, measured on earlier CI artifacts):
- No other sheet fell below 10%. The published heatsink measured 28%.
- An earlier quad render measured 7%, and LAY-12 flagged it.
- Run 46242477927 measures (relinted with the checker at 2ead747):
  - Quad (C size at 2:1) measures 6.9%, so LAY-12 fires: 0/4/2 against 0/3/2 in CI. The quad is legible but
    sparse: a 57.5 mm part at 2:1 on a C sheet. A smaller sheet fixes it.
  - Robot measures 13.2%. It passes LAY-12, but it is below the SHEET lane's 18% choose floor. So the
    chooser measures views differently from LAY-12, and the two lanes should agree on one definition.
  - Heatsink measures 28.3%.

The commit also makes TOL-09 flag a datum triangle drawn inverted: the apex touches the outline and the
base does not. It fires on no current sheet.
