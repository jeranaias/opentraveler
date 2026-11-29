# Drawing review, round 30

This round reviews the drawing/integ1 push run 46292742756 on 6cb2329, after #60, #69, #70 and #93
merged, against ASME Y14.5-2018 / Y14.100 at full size. CI's lint counts include INS-13.

## Verdicts (critical/major/minor)

| Sheet | Linter (CI) | Visual | Verdict |
|---|---|---|---|
| gearbox_housing (OT-1002) | 0/0/1 | 0/0/2 | PASS |
| quad_motor_mount (OT-1003) | 0/0/1 | 0/0/2 | PASS |

## gearbox_housing - PASS (confirmation)

The SVG is byte-identical to the one in #93's run 46291260604, which I pre-checked in round 29. Its
lint.json, drawing.json and plan.json are also identical. The round-29 #93 verdict stands at 0/0/2:
LAY-04, plus the 8's extension line through the sectioned flange, which was ruled to stay.

## quad_motor_mount - PASS

Round-28 majors:
1. **The 26.5 overhang is fixed.**
   - C026 no longer measures from the fillet tangent. The overhang now prints as the reference
     "(26.5)", and C026 is the step height 28 (balloon 3). That 28 runs from the flange underside to the
     body bottom face, both real surfaces.
   - The "(26.5)" extension lines sit at sheet x 118.696 and 171.695, the R3 fillet tangent and the
     flange end. The round-28 offset of 1.774 mm is gone.
   - (26.5) + 28 + R3 = 57.5 (balloon 16). The flange thickness, 32 - 28 = 4, is the one value left
     unstated.
2. **The motor-hole sizes are split.**
   - Balloons 20-21 bind C010 (2X Ø3.2) and C032 (Ø19 ±0.05 PCD) on the Ø19 callout.
   - Balloons 22-23 bind C009 (2X Ø3.2) and C031 (Ø16 ±0.05 PCD) on the Ø16 callout.
   - Every hole size is now inspected under its own callout.

Round-28 minor: the "(43.4)" construction-point reference is gone.

Readability (LAY-12):
- CI reports no LAY-12, and the views read clearly at 2:1 on A3.
- No text overlaps, and every balloon sits next to its value.
- The section, top view and front view each carry their own dimensions without crowding.

The rest is correct:
- All 35 rows are ballooned.
- The datums:
  - A is the Ø16 H8 (+0.027/0) THRU in Section A-A.
  - B is the motor seat, with ⏥ 0.05 and ∥ 0.1 | A |.
  - C and D are placed.
- 13.5 below B and 11 from D locate the bore. 22 is the body width.
- The slit is 1.5 +0.1/0.
- The 45° and 135° are ±0.5°, and Ø8 THRU is ballooned.
- The coaxial clamp holes are 7 from C and 14 apart, with 26 below B.
- (21) is 7 + 14.

Minors:
1. LAY-04 (5 crossings, one finding).
2. The left extension line of "(26.5)" rises from the fillet tangent up through the 4 mm flange plate
   to the dimension above the part. It is legible and the value is only a reference. Drawing the
   dimension below the flange would avoid crossing the part.

Readiness reasons:
- "F001 hole Ø16 not found in the right view" comes from the generator's check. The bore is drawn in
  Section A-A.
- I9, "C002/C003 overall 32", is the Y size (top view) against the Z height (front view). Neither is on
  the print.
