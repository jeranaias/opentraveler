# Drawing review, round 29

This round re-reviews four sheets after their round-26/27/28 fixes, each at full size against ASME
Y14.5-2018 / Y14.100 and AWS A2.4.
- Heatsink: from PR #68's Drawings run.
- Gearbox: from PR #54's Drawings run.
- Welded bracket and enclosure: from the drawing/integ1 push run on c8065d5.

CI's linter already carries INS-13 (landed with #66). The lint counts below are CI's.

## Verdicts (critical/major/minor)

| Sheet | Run | Linter (CI) | Visual | Verdict |
|---|---|---|---|---|
| heatsink_block (OT-1006) | 46281236147 (#68, 352a885) | 0/0/1 | 0/0/1 | PASS |
| gearbox_housing (OT-1002) | 46276852689 (#54, ec0eb8d) | 0/0/1 | 0/3/3 | FAIL |
| welded_bracket (OT-1008) | 46280400102 (integ1 c8065d5) | 0/0/0 | 0/0/1 | PASS |
| sheet_enclosure (OT-1005) | 46280400102 (integ1 c8065d5) | 0/0/1 | 0/0/2 | PASS |

## heatsink_block - PASS

- C035 is gone. C025, the fin pitch, is the only pitch row at 6 ±0.05, matching "ON 6 ±0.05 PITCH".
  Balloons 13-16 bind the slot width, length, depth and pitch.
- The fin thickness now prints as the reference "(2)", which is 6 - 4. The tap drill prints as "(Ø2.5)".
- Against the published sheet, the text changes only in those two references and the balloon
  renumbering. The geometry is unchanged: the line, polyline, polygon and circle counts are identical.
- All 34 rows are ballooned once. Each printed limit matches its row: slot 4 ±0.1, 80 ±0.25 and
  32 ±0.25 under note 2, and drill depth 6 ±0.1.
- Minor: LAY-04.
- The readiness reason I9 (C004/C005 on "one surface") is still the plan-level false positive from round
  28. They are the X and Y 80s, so it is not on the print.

## gearbox_housing - FAIL

Fixed since round 27:
- The six M6 holes read "6X M6X1-6H ↧11 (Ø5) ↧14" with their own rows (balloons 31-33). The four read
  "4X" (balloons 28-30).
- Every frame cites at most three datums. The 6X pattern's ⌖ Ø0.2 | A | C | B | is correct, because
  that pattern sits on the output bore (C).
- The flange thickness is 12 from A (balloon 1).
- The wall dimension now runs from the flange underside to the body bottom face (60, balloon 3).

Majors:
1. **The basic locations still run from the part edges, not from the datums** (round 27, major 2, not
   addressed in #54).
   - The 12X Ø9, 2X Ø8 and pocket positions under | A | B | C | take their basics from the "0" at the
     left and front edges.
   - In X, B reaches that edge only through the basic 82.5 (bottom view), so the casting outline's X
     location relative to the bores has no tolerance.
   - In Y, the edge-to-bore 100 is given twice: toleranced (balloon 9, C037) in the top view and basic
     in the bottom view.
   - The end view's boxed 100 likewise locates the Ø28 cross bore (D) from the flange edge.
   - Open PR #60 (ordinates zeroed on B) is the fix. Keep the 100 ±0.25, or a profile, to locate the
     outline from B.
2. **The height is a closed chain.** These four values are all toleranced and all ballooned:
   - 12 (balloon 1, flange)
   - 60 (balloon 3, flange underside to body bottom)
   - the recess depth ↧8 (balloon 35, body bottom to boss faces)
   - 80 overall (balloon 5)

   12 + 60 + 8 = 80. Parts at 12.15, 60.25 and 8.15 pass balloons 1, 3 and 35 but measure 80.55
   against 80 ±0.25. Fix (MAP): make one of the four a reference, for example "(80)".
3. **The body width 150 is dimensioned twice.**
   - Balloon 22 (C005, end view) and balloon 34 (C028, "(240) X 150 RECESS") measure the same two
     faces. The bottom view's "recess" outline is the body outline below the flange.
   - #64 made the 240 a reference but not the 150.
   - Fix: print "(240) X (150) RECESS ↧8" and drop C028, or drop C005.

Minors:
1. LAY-04.
2. "(140.7)" in the bottom view references a construction point between the bores. The generator flags
   it as well. Drop it.
3. The 8 (balloon 2, C004) is the wall thickness, but its row is named "Body size X 8.00 (between body
   faces)" (MAP wording). Its right extension line runs down through the sectioned flange to a 2 mm
   sliver of wall face above the cross-bore boss.

Readiness: "C008/C022: the plan's basic 110 from datum A does not match the model (38)" is plan-level.
The print boxes 38 from A, which is correct, and neither row's nominal carries the 110.

## welded_bracket - PASS

- **Round 26 major fixed:** Section A-A now gives each lug 10 thick (balloons 24 and 26) and the clevis
  gap as 30 (balloon 25). It locates the near lug's outside face 35 from B (balloon 32, C033 "from datum
  B"). I checked the orientation: the cutting-plane arrows put B on the section's right.
  - The chain 35 + 10 + 30 + 10 leaves the far side as the unstated remainder, so the chain is not
    closed.
  - Every value matches the drawn geometry at 1:1.
- The gusset legs are 2X 30 and 2X 55 (balloons 27-30). The gussets' slanted edges are now single lines.
- The "+1/0" has left the weld symbols. Note 6 carries the fillet-size limits instead, as ruled for
  TOL-01.
- The weld symbols:
  - Each fillet joint has one both-sides symbol: lug to base 6 ◣ 60, gusset to lug 5 ◣ 38, gusset to
    base 5 ◣ 22.
  - Each symbol carries two weld rows. Their lengths fit their joints.
- All 34 rows are ballooned. No plan row lacks a balloon.
- Minor: the lugs' full-round tops still have no "R" callout (round 26, minor 2).
- The readiness reason I9 (C002/C003 "overall 120") is plan-level. The two 120s are the Y size (top
  view) and the Z height (front view).

## sheet_enclosure - PASS

- **Round 26 major 1 fixed:** "2X 16" (balloons 35-36, C050/C054) gives each lip's flange length from
  the outside of the wall to the free edge in the top view. It measures 16 at 1:1.
- **Round 26 major 2 fixed:** 117 ±0.3 inside is the requirement, and "(120)" is the reference.
- **The #46 cutout wording is accepted.** "16 X 13.5 CUTOUT THRU R1 CORNERS FAR SIDE" correctly
  describes a through cutout in the far wall. Its 184 and 22 to the hidden outline then read correctly.
  Both values check against the geometry.
- The references (45.7), (141.75), (96) and (106) are real hole-centre locations:
  - (45.7) is the outer column of the hex field, 60 - 3 × 5.5 cos 30°.
  - (141.75) is its top row, 150 - 3 × 2.75.
  - (96) is 24 + 72 and (106) is 14 + 92.

  The generator's readiness reasons (the "Ø4.22 tap drill" query, the decimals of (45.7), and "views do
  not fit, need 363 have 363") are not on the print. Ø4.22 +0.08/0 is the PEM CLS-M3 mounting hole, and
  the views fit.
- All 55 rows are ballooned.
- Minors:
  1. LAY-04.
  2. "24X 20 X 3 SLOT" and the ordinates 34 and pitch 12 serve both walls, but nothing says "BOTH WALLS"
     (round 26, minor 2, second half).

## Linter

d254f1b on drawing/integ1 changed LAY-02 (a text box is now inflated 0.25 instead of shrunk 0.15 against
balloons). It came from the drawing lane. I accept it after the fact, because it is stricter and catches
viewer font spread. The next linter change of that kind comes to me before it lands.

## Quad

#69 (step dimensions) and #70 (C009 split, C026 dropped) are open. The quad re-review follows once both
are on integ1.

## Gearbox pre-check of #60 (PR run 46287709675, 618abb6)

- The X ordinates are now zeroed on B (the Ø52 axis): 70, 3.5, 62.5, 128.5 and 195 are boxed, and C is
  the reference "(115)".
- The Y ordinates are zeroed on the bore centre line (45 and 87.5 are boxed).
- The bottom view's boxed 100 and the end view's edge-based 100 are gone. The cross bore D sits on the
  centre line, 38 basic from A.
- (140.7) is gone.
- 100 ±0.25 (balloon 10) now locates the outline from the centre line in Y.

Round-29 major 1 is therefore fixed in Y. **In X, the outline is still located only by the reference
"(82.5)"** (top view and bottom view). A reference carries no tolerance, so the flange edges' X position
relative to B, and with it the Ø9 holes' edge distance, is uncontrolled. Fix: print 82.5 with a tolerance,
for example 82.5 ±0.4 like the Y 100, or put a profile | A | B | C | on the outline.

Majors 2 (the 12 + 60 + 8 = 80 chain) and 3 (150 twice) are unchanged on this head and are with MAP.

## Gearbox pre-check of #93 (PR run 46291260604, 3fdaf5f on integ1 cd862eb with #60): PASS 0/0/2

CI scores the sheet 0/0/1 (LAY-04). All 37 rows are ballooned, and no plan row lacks a balloon.

- **X outline located:** 82.5 ±0.25 (balloon 7, C037) runs from the left flange edge to B's axis. It
  matches the geometry. The bottom view's "(82.5)" repeats it as a reference, which is allowed.
- **Height chain open:** the wall is printed "(60)". 12 (balloon 1) + (60) + ↧8 (balloon 34) = 80
  (balloon 4) now leaves one value unstated.
- **150 once:** "(240) X (150) RECESS ↧8". Balloon 34 binds only the depth row C027, and balloon 22
  (C005) is the only 150.
- **C004** reads "End wall thickness X 8.00 (cavity end wall to body end face)", which is what the 8
  measures.
- **Positions now from the datums:**
  - The 12X Ø9, 2X Ø8 and pocket basics count from B in X (70, 3.5, 62.5, 128.5, 195) and from the
    centre line in Y (45, 87.5).
  - The cross bore D is 38 basic from A, on the centre line.
  - The 4X M5 sit on Ø38 | A | D |. The 4X M6 sit on Ø66 | A | B | C | and the 6X M6 on
    Ø86 | A | C | B |.
- The ordinates either side of a zero carry no sign. Their position on the sheet makes the side
  unambiguous, so this is not a finding.

Minors:
1. LAY-04 (four crossings, one finding).
2. The 8's right extension line runs through the sectioned flange. It was ruled to stay.

The readiness reasons C008/C022 ("the plan's basic 110 from A") are plan-level. The print boxes 38 from
A, which is correct.

Verdict: **PASS 0/0/2** on #93's run. The sheet passes again on the integ1 run once #93 merges, provided
that run is unchanged.
