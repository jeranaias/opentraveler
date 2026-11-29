# Drawing review, round 26

The enclosure and the welded bracket went lint-clean on drawing/integ1 after the #31 merge (f39d774, Drawings
run 46255792429): CI scores 0/0/1 and 0/0/0. This round reviews both at full size against ASME Y14.5-2018 /
Y14.100 and AWS A2.4. All 54 enclosure balloons and all 30 welded balloons match their plan rows and printed
values, and neither sheet has a plan row without a balloon. The defects are geometry that no dimension
defines, plus one double dimension. The linter cannot see either kind.

## Verdicts (critical/major/minor)

| Sheet | Linter (CI) | Visual | Verdict |
|---|---|---|---|
| sheet_enclosure (OT-1005) | 0/0/1 | 0/2/2 | FAIL |
| welded_bracket (OT-1008) | 0/0/0 | 0/1/3 | FAIL |

## sheet_enclosure - FAIL

Majors:
1. **The two return lips have no width.**
   - The front view draws a lip on each wall top, about 15 mm wide. The top view shows their edges as the
     long lines inboard of each wall.
   - No dimension in any view gives that width, and no plan row covers it. The flat pattern cannot be cut
     from this print.
   - Fix: add a lip width (or a flange length) row and dimension it in the front view.
2. **The width is dimensioned twice.**
   - The front view gives 117 ±0.3 inside the walls (balloon 1, C054) and 120 overall (balloon 2, C002,
     ±0.25), with the sheet at 1.5 ±0.1 (balloon 3).
   - 117 = 120 - 2 × 1.5. A part at 120.25 outside on 1.4 stock measures 117.45 inside, which fails
     balloon 1 while every other value is in tolerance. The stack is ±0.45 against ±0.3.
   - Fix: keep one of the two widths as the requirement (the inside width if the contents set it) and print
     the other as reference "(120)", or drop C054.

Minors:
1. **LAY-04.**
2. **"16 X 13.5 POCKET THRU R1" is a cutout, not a pocket**, and the side view dimensions it to hidden lines
   (it is on the far wall). Call it "16 X 13.5 CUTOUT, R1 CORNERS", and dimension it in a view that shows
   that wall, or add "FAR SIDE". The ordinate 34 and pitch 12 for the slots likewise serve both walls
   (balloons 41-44). The "24X" covers it, but "BOTH WALLS" would remove the doubt.

## welded_bracket - FAIL

Major:
1. **The clevis lugs are not located or sized across the base.**
   - Section A-A shows two lugs about 10 thick with about a 30 gap between them. That gap is the clevis
     opening the pin joint depends on.
   - No dimension gives the lug thickness, the gap, or the lugs' position from datum B. No plan row covers
     them either: C004 is the lug width 60, and C005 (10, balloon 28) is the base plate thickness.
   - Fix (MAP and SHEET): rows for lug thickness and the inside gap (or each lug's position from B), and
     dimension them in Section A-A.

Minors:
1. **The weld sizes carry "+1/0"** (all six symbols). AWS A2.4 has no tolerance in the weld symbol; a fillet
   size is a minimum by default. Move any oversize limit to a note, or rely on note 4 (ISO 5817 C).
2. **The lug's full-round top has no radius callout.** Add "R" (full round) or R30.
3. **Each gusset's slanted edge is drawn twice in Section A-A**, with a hatched sliver between the two lines.
   If that is the gusset edge beyond the cut, it should not be hatched. If it is a feature, it needs a callout.

Correct:
- The pin bore is ⌀20 H8 with ∥ 0.2 | A |, at 90 ±0.2 from A and 75 from the left edge, with note 5's
  line-bore after welding.
- Datums A (base bottom) and B (back edge).
- The base holes and slots are located from B (100, 80 pitch, (20) reference).
- The lug-to-base, gusset-to-base and gusset-to-lug fillets are each a both-sides symbol carrying exactly
  two weld rows.
- The section hatches each member its own way, and the beads are filled.

## Other sheets

- Gearbox: integ1 0/0/3. The two CON-04 minors go once #39 lands; the full review follows when it is
  lint-clean.
- Quad: still LAY-12 (major) on integ1.
- Robot: waits on the ordinate-origin PR. The probe run 46253551922 checks visually at 0/0/1.

## robot_elbow_bracket - PASS (drawing/integ1 ce45ba9, Drawings run 46262141540)

The ordinate-origin change (#44, merged as 01dcff0) is in this push run. The push run on the merge commit
itself was cancelled by later pushes, and ce45ba9 is a descendant. The drawing.json is identical to PR #44's
run 46257011964, which I reviewed at full size. The SVG differs only in that Section A-A and the end view
sit 5.5 mm lower.

- The X ordinate zero is on D's axis. The pocket basics are 58.25, 77.5 and 96.75, matching note 6
  ("BASIC DIMENSIONS FROM DATUMS A AND D"), and the references are (46.6), (108.4) and (150).
- 36 ±0.25 (balloon 4, C029) ties the boss tip to D, and 218 (balloon 3) is a linear overall.
- Both pocket frames read ⌓ 0.5 | A | D | B |. The M4 frame reads ⌖ Ø0.2 | A | D | B | with Ø60 and 45°
  boxed (C007). The D symbol sits on the Ø47 seat.
- The 3X and 2X pocket leaders each end on their own pocket type. Section A-A carries datum A on the
  bottom face.
- All 30 balloons match their rows.

Minors: LAY-04. C029 says "from the left end face", but that end is the R36 boss tangent, so the row should
say boss tip (routed to MAP).

Verdict: **PASS** 0/0/2.
