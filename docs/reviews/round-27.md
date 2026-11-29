# Drawing review, round 27

The gearbox went lint-clean on drawing/integ1 at ce45ba9 (Drawings run 46262141540, CI 0/0/1). I reviewed it at
full size against ASME Y14.5-2018 / Y14.100, then relinted all 8 sheets of that run on the test machine with
checker 24adb79, which adds the two rules below. Only the gearbox changes, and the published sheets stay clean.

## Verdict

| Sheet | Linter (24adb79) | Visual | Verdict |
|---|---|---|---|
| gearbox_housing (OT-1002) | 1/3/1 | 1/3/2 | FAIL |

All 35 balloons bind a row, and every row has a balloon.

## gearbox_housing - FAIL

Critical:
1. **The six M6 tapped holes around the output bore are called out as plain holes.**
   - The callout reads "6X Ø5 ↧11 (Ø5) ↧14 EQ SP ON Ø86 PCD", balloon 30.
   - Plan row C014 is "F018..F031 10X thread M6x1-6H ↧11", which covers these six (F026..F031) as well as the
     four around the input bore.
   - The four print as "4X M6X1-6H ↧11 (Ø5) ↧14". The six lost the thread designation, so a shop would drill
     Ø5 holes.
   - C014 (10X) is also ballooned only on the 4X callout.
   - Fix: "6X M6X1-6H ↧11 (Ø5) ↧14 ...", and balloon C014 on both callouts or split it into 4X and 6X rows.
   - New CMP-07 check: a hole that carries its own size as a parenthesised drill.

Majors:
1. **Four frames cite four datums.**
   - The frames are ⌖ Ø0.8 | A | B | C | D | on the 12X Ø9 and on the 2X Ø8 dowels, and ⌖ 0.5 | A | B | C | D |
     on the 224 X 134 pocket.
   - A (flange face), B (Ø52 axis) and C (Ø72 axis, clocking) already fix all six degrees of freedom.
   - Y14.5 allows primary, secondary and tertiary only, so D (the Ø28 cross-bore axis) is a constraint that
     cannot be applied.
   - Fix: | A | B | C |. Keep D for the M5 pattern around the cross bore, where | A | D | is right.
   - New rule TOL-17.
2. **The basic locations run from the part edges, not from the datums.**
   - These basics start at the "0" on the left and front edges:
     - Top view: 12.5, 79, 145, 211, 277.5 across and 12.5, 55, 145, 187.5 down.
     - Bottom view: 82.5, 197.5 and the boxed 100.
     - End view: the boxed 100.
   - The datums B and C are bore axes. They reach those edges only through the references (82.5) and
     (197.5) and the toleranced 100 (balloon 8). So the positions under | A | B | C | have no true position
     from their datums. This is the robot's round-23 defect.
   - The first ordinate-origin probe moved these zeros onto B. #44 narrowed the change to rows that tie a
     datum to the old face, and the gearbox dropped out.
   - Fix: zero the X and Y ordinates on B's axis, as the probe did.
3. **The flange thickness is not dimensioned.**
   - In Section A-A the flange is about 12 mm thick at 1:2. No view gives that thickness, and the 12X Ø9
     go through it.
   - The 57 (balloon 2) starts at the tangent line of the flange-to-wall fillet, not at the flange
     underside, so it cannot be measured as drawn.
   - Fix: dimension the flange thickness from A, and run the wall dimension from a surface.

Minors:
1. LAY-04.
2. C027 "step height 12" is the horizontal 12, and C028 "step width 57" is the vertical 57. The row names
   are swapped against what the dimensions measure (MAP wording).

Correct:
- Ø52 H7 and Ø72 H7 carry ⟂ 0.02 | A | with datum symbols B and C.
- 115 ±0.025 between the bores.
- The Ø28 H8 cross bore carries ⟂ 0.02 | A | and ⌖ Ø0.8 | A | B | C |, with datum D.
- 4X M5 on Ø38, | A | D |, 45° boxed.
- 4X M6 on Ø66 and the 6X pattern on Ø86 are boxed, with 45° boxed.
- Flatness 0.03 on A.
- Note 4 (machine bores in one setup).

## Linter changes (24adb79)

- **CMP-07:** also fires when a hole callout carries its own size as a parenthesised drill
  ("Ø5 ↧11 (Ø5) ↧14"). The parenthesised drill only ever follows a thread designation.
- **TOL-17 (major), new:** a feature control frame citing more than three datum references.
- Relint of run 46262141540: the gearbox goes 0/0/1 to 1/3/1, and no other sheet changes. The published
  heatsink stays 0/0/2. 95 tests pass and ruff is clean.
