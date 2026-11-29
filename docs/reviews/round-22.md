# Drawing review, round 22 (integ-1)

Drawing head 3d1a56f. I rendered the robot, plus the three sheets already published (heatsink, pump hub
and spindle) as a regression check. Rendered on the test machine and linted with checker head 68c66b0,
which adds INS-09 and INS-10 (below). Full-size visual review against ASME Y14.5-2018 / Y14.100.

## Verdicts (critical/major/minor)

| Sheet | Linter (68c66b0) | Visual | Verdict |
|---|---|---|---|
| robot_elbow_bracket (OT-1001) | 0/1/2 | 0/1/4 | FAIL |
| spindle_shaft (OT-1004), published | 2/1/1 | 2/1/1 | **FAIL - withdraw** |
| heatsink_block (OT-1006), published | 0/0/2 | unchanged from round 21 | PASS |
| pump_hub (OT-1007), published | 0/0/1 | unchanged | PASS |

The spindle SVG at 3d1a56f is byte-identical to the published docs/samples/checked copy, so the published
sheet carries the findings below. I passed it in rounds 14-16 and missed them.

## robot_elbow_bracket - FAIL

Fixed since round 17:
- The 45° now sits on the web, clear of the counterbore annulus.
- The right end view is drawn with visible lines and no longer overlaps hidden lines.
- Sheet use is about 57%.

The datum citations are clean. The plan's DRF is draft, A is the largest face and B is the Ø30 bore, and no
ballooned row cites a datum letter. Notes 10 and 11 say the datums are a draft. Balloons 1-31 each sit on
the dimension or callout that states their row's value.

Major:
1. **Four dimensions are printed with no characteristic or balloon (INS-09).** The pocket ordinates 94.25,
   113.5 and 132.75 and the 45° clocking of the M4 pattern are held to the general tolerance, but no plan row
   inspects them.
   - The pockets' outlines are "tolerance to the model" (notes 10 and 11), so their locations should be
     reference. That is how (82.6) and (144.4) are already given, so make these three (94.25), (113.5)
     and (132.75).
   - The 45° either becomes a characteristic with a balloon, or becomes basic under a position control
     on the M4 pattern, the way the pump hub boxes its 30°.

Minors (four, against a limit of two):
1. Section A-A: the pocket floor lines run past the pocket walls across the hatching. An edge behind the
   cutting plane is not visible through cut material.
2. The 45° arc's extension line on the hole side is a short stub out past the boss, about 9 mm from the
   hole. There is no radial centreline from the bore centre through the hole to carry it.
3. CON-09: the ordinate values are set rotated.
4. LAY-04: four leaders cross dimension or extension lines.

## spindle_shaft - FAIL (published sheet)

Critical:
1. **Balloon 8-9 puts C026 (F011 length 8) and C028 (F012 length 8) on the left Ø38 collar's single "8"
   (INS-10).** The right collar's "8" has no balloon, so an inspector following the balloons measures the
   left collar twice and never the right.
2. **Balloon 5-6 puts C022 (F009 width 2) and C024 (F010 width 2) on the left relief's single "2"
   (INS-10).** The right relief has no width dimension at all.

Major:
1. The right collar's "8" has no characteristic or balloon (INS-09). Bind C028 to it.

Fix: balloon each collar and relief on its own dimension, adding the right relief's 2, or give a "2X"
callout that covers both. Minor: LAY-04.

## Linter changes

- **INS-09 (major).** A dimension in the drawing record that is not reference (x), not boxed basic and not an
  ordinate origin, but has no characteristic or balloon, is flagged. An angle drawn on the sheet that no
  bound record states is flagged the same way.
- **INS-10 (critical).** A range balloon on a plain value with no "nX" count is flagged when it binds size
  or length rows of disjoint features. Rows that locate features from a shared ordinate are exempt.
