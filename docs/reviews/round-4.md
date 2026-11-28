# Drawing review - round 4

Drawing commit: f42b63b (drawing generator branch). Linter: checker branch at 94b57ff.
Gate per sheet: 0 critical, 0 major, at most 2 minor, on the linter AND on a full-size visual review.

## Verdict

| Sheet | Linter C/M/m | Visual C/M/m | Result |
|---|---|---|---|
| OT-1001 pump hub | 0/0/2 | 0/2/6 | FAIL |
| OT-1004 spindle shaft | 0/1/2 | 0/2/5 | FAIL |
| OT-1006 heatsink block | 0/0/2 | 0/5/6 | FAIL |
| OT-1002 gearbox housing | 0/6/4 | 0/2/4 | FAIL |
| OT-1005 sheet enclosure | 0/3/1 | 0/2/4 | FAIL |
| robot elbow bracket | 0/9/3 | not run (linter fail) | FAIL |
| quad motor mount | 0/11/2 | not run (linter fail) | FAIL |
| welded bracket | 0/14/2 | not run (linter fail) | FAIL |
| synthetic plate / shaft / bracket | 0/0/1, 0/0/0, 0/0/0 | - | not for launch |

0 of 8 hero sheets pass. Pump hub and heatsink are linter-clean for the first time; the spindle is down to one real linter major.

## Disputes from the drawing agent (spindle)

1. TOL-01 critical on the keyway depth t1 shown as "21 0/-0.2" in SECTION C-C: **accepted**. The linter now accepts a keyseat depth given across the shaft (d - t1, tolerance flipped) and a hub keyway depth given across the bore (d + t2, same tolerance).
2. CMP-04 on "0.003": already fixed on the checker branch (frame compartments are not coordinates).
3. CON-08 on the DIN note: already fixed (DIN 76 with DIN 509 in one note is right).

Also fixed: TOL-06 now accepts the ISO 1302 general symbol "√ Ra 1.6 (√)" by the title block. CON-03 no longer fires on SECTION C-C: a cross-section whose outline is broken by the keyseat is an end view.

Heatsink scale: 1:2 on A3 at 40% use is allowed. A2 at 1:1 is the better sheet if the generator supports it. At worst it is a LAY-08 minor; it does not block.

## Per-sheet markups (visual)

Coordinates are sheet mm from the top-left of the sheet.

### OT-1001 pump hub (A3 1:1)
- MAJOR: SECTION A-A carries centrelines for flange holes that do not lie in the cutting plane (y 90.3 / 107.7 / 155.2 / 172.5, x 55.5-74.5), drawn across the hatched flange. Either use an aligned section (rotate one Ø11 hole and one M10 hole into the plane) or delete these lines.
- MAJOR: there is still no DETAIL B on the seal groove (bottom radii, edge break).
- minor: stray centre mark at x 81.7, y 113-121, in the keyway band.
- minor: M8 is not drawn as a thread (ISO 6410: thin line at the minor diameter, 3/4 circle in the end view).
- minor: Ø120, Ø70 and Ø60 are given by leaders on the longitudinal section; use diameter dimensions between extension lines.
- minor: "30° FROM HORIZ CL" is written in words; dimension the angle instead.
- minor: the 6X Ø11 leader crosses the 28.3 dimension and the M10 centre mark (LAY-04, 7 crossings).
- minor: CON-04, centrelines run more than 6 mm past the outline.
- Accepted: the runout arrow is now on the flange face, and the Ra 0.8 symbol is on the groove callout.

### OT-1004 spindle shaft (C 1:1)
- MAJOR (linter LAY-05 at 137,172): the upper D-D cutting-plane arrowhead touches nothing, and its letter D floats about 8 mm away. Put the arrow on the cutting-plane line, with the letter at the arrow.
- MAJOR: the keyseat is still drawn hidden in the main view, and the 288 extension line runs to the hidden keyseat centreline (CMP-03). Draw the keyseat visible, rotated to face the viewer (or as a local partial view). Dimension its length and position from a visible edge.
- minor: the Ø12 bore is shown only by hidden lines along the shaft. Add a partial or broken-out section at one end.
- minor: the M thread at the left end has no thin line at the minor diameter (ISO 6410).
- minor: the SECTION C-C centre mark stops inside the bore. Carry it across the section with a 2-5 mm overrun.
- minor: the long journal leaders cross several features, including the flat (LAY-04, 12 crossings).
- minor: CON-04, two centre marks stop short at (394,199) and (403,199).
- Good: frames and datums A/B hang under each Ø30 j5 callout; √Ra 0.4 is on the journals; SECTION C-C has 21 0/-0.2; SECTION D-D has 41 A/F; the flats are located by 80.

### OT-1006 heatsink block (A3 1:2)
- MAJOR: the 4X Ø3.4 lug holes are no longer located horizontally from a datum. The round-3 ordinates 6/98 are gone; the position now has to be derived from R6 + 104.
- MAJOR: the top-view "40" (left body face to the centreline) duplicates 80/2 and the bottom-view ordinate 40 (CMP-02).
- MAJOR: the datum C triangle sits on the extension line of ordinate 40 at the left face, so it is ambiguous whether C is the face or the plane at 40. Attach C to the face outline or to its own extension line, away from the dimension.
- MAJOR: the flatness ⏥0.05 and √Ra 0.8 leaders end exactly at the edges of the 0.5-deep pocket in the front view, so it is unclear whether the bottom face or the pocket floor is controlled. End them on the controlled face, clear of the pocket.
- MAJOR: the "0.5 X 45°" leader is a double-arrowed line across all the fin tips; it does not state which edges or how many. Use "nX 0.5 X 45°" on one fin tip with a single leader, or a note.
- minor: note 4 names a tool; state the requirement instead.
- minor: in the top view, the hidden pocket and the partial M3 thread arcs are hooked or partial.
- minor: 1:2 where A2 at 1:1 would fit (LAY-08, does not block).
- minor: CON-09, aligned text.
- minor: LAY-04, one leader crossing.
- Accepted: 54 ±0.1 + 13 + (67) per the ruling; FIN 2 ±0.1; no EQ SP; datums A/B/C present.

### OT-1002 gearbox housing (C 1:2)
- Linter majors: 138.076 and 139.319 are derived ordinates; "57 WIDE STEP" and "150 WIDE STEP" are not features; balloons 76-82, 83-86 and 87-90 overlap by the notes.
- MAJOR: the bore pair is located by 115 ±0.025 with only datum A (the flange face) on the sheet. There is no secondary or tertiary datum and no position frame for the bores relative to each other or to the dowels. Add datum B (one dowel or a bore), datum C, and position frames.
- MAJOR: the right-hand view's 34.62 is a derived two-decimal height; dimension the design value.
- minor: the hidden lines in the right-hand view are cluttered (the pocket and the bosses overlap).
- minor: SECTION A-A shows flange-hole lines that are not in the plane.
- minor: CON-04, centrelines run long (10).
- minor: CON-09, aligned ordinates.

### OT-1005 sheet enclosure (C 1:1)
- Linter majors: 45.711; Ø45.26 PCD is 32 x √2 (dimension the 32 square instead); '(106)' is crossed by a leader.
- MAJOR: the 12 side slots and the rectangular cutout in the side view are not dimensioned. The cutout is also drawn hidden, although it is a through cut seen from that side.
- MAJOR: the ±0.08 holes have no datum reference frame; no datum feature symbols are on the sheet.
- minor: the FINISH text in the title block is below 3.5 mm.
- minor: "45° FROM HORIZ CL" is written in words.
- minor: the hole and vent centre marks on the bottom of the front view are drawn as a picket of ticks.
- minor: no flat-pattern view, although a K-factor is given (or remove the K-factor note).

### Robot elbow bracket, quad motor mount, welded bracket
These fail the linter on the same systemic items as round 3: 3-decimal ordinates, WIDE STEP, balloon overlaps, F00x ids in notes, GD&T written as text, and quad CON-06 (needs a section). The visual review runs once they are linter-clean.

## Linter changes this round (checker branch)
- acf1b97: keyway depth across the shaft or the bore; ISO 1302 general symbol; cross-section end view.
- 94b57ff: a cross-section is judged by its visible outline, and a thin centre mark counts as its crosshair.
- 66 linter tests pass on the test machine.

## Appendix - linter output (re-lint of f42b63b at 94b57ff)

### gearbox_housing FAIL {'critical': 0, 'major': 6, 'minor': 4}
- CMP-04 major: '138.076': 138.076 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (155,80)
- CMP-04 major: '139.319': 139.319 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (160,377)
- CMP-06 major: '57 WIDE STEP': 'WIDE STEP' is not a feature; a step is two located dimensions, and this callout usually hides a misread feature (lug, slot, gusset, clamp slit) @ (307,258)
- CMP-06 major: '150 WIDE STEP': 'WIDE STEP' is not a feature; a step is two located dimensions, and this callout usually hides a misread feature (lug, slot, gusset, clamp slit) @ (123,381)
- LAY-06 major: balloons 76-82 and 83-86 overlap @ (407,340)
- LAY-06 major: balloons 83-86 and 87-90 overlap @ (409,346)
- CON-04 minor: 10 x centreline end(s) run more than 6 mm past the outline (e.g. (216,146), (130,217), (163,217)) @ (216,146)
- CON-04 minor: 1 x centre mark(s) stop less than 1.5 mm past the outline (e.g. (231,146)) @ (231,146)
- CON-09 minor: 14 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (85,85), (100,83), (124,84)) @ (85,85)
- LAY-04 minor: 3 x leader crossing(s) of dimension or extension lines (e.g. (120,169), (124,310), (80,237)) @ (120,169)
### heatsink_block PASS {'critical': 0, 'major': 0, 'minor': 2}
- CON-09 minor: 4 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (83,249), (99,250), (115,250)) @ (83,249)
- LAY-04 minor: 1 x leader crossing(s) of dimension or extension lines (e.g. (138,63)) @ (138,63)
### make_bracket PASS {'critical': 0, 'major': 0, 'minor': 0}
### make_plate PASS {'critical': 0, 'major': 0, 'minor': 1}
- CON-09 minor: 7 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (83,70), (99,69), (114,69)) @ (83,70)
### make_shaft PASS {'critical': 0, 'major': 0, 'minor': 0}
### pump_hub PASS {'critical': 0, 'major': 0, 'minor': 2}
- CON-04 minor: 4 x centreline end(s) run more than 6 mm past the outline (e.g. (74,108), (74,155), (74,131)) @ (74,108)
- LAY-04 minor: 7 x leader crossing(s) of dimension or extension lines (e.g. (64,61), (98,79), (225,108)) @ (64,61)
### quad_motor_mount FAIL {'critical': 0, 'major': 11, 'minor': 2}
- CMP-03 major: arrow terminates on a hidden line; show the feature in a section or a view where it is visible @ (117,215)
- CMP-03 major: extension line taken from a hidden line; dimension the feature where it is visible (section or other view) @ (106,209)
- CMP-03 major: extension line taken from a hidden line; dimension the feature where it is visible (section or other view) @ (141,190)
- CMP-03 major: extension line taken from a hidden line; dimension the feature where it is visible (section or other view) @ (119,209)
- CMP-04 major: '44.081': 44.081 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (121,95)
- CMP-04 major: '31.866 WIDE STEP': 31.866 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (63,143)
- CMP-04 major: 'Ø6 ↧ 2.541': 2.541 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (96,232)
- CMP-06 major: '31.866 WIDE STEP': 'WIDE STEP' is not a feature; a step is two located dimensions, and this callout usually hides a misread feature (lug, slot, gusset, clamp slit) @ (63,143)
- CMP-06 major: '8 WIDE STEP': 'WIDE STEP' is not a feature; a step is two located dimensions, and this callout usually hides a misread feature (lug, slot, gusset, clamp slit) @ (235,150)
- CON-06 major: no section view: the part requirements name a bore, which only a section can dimension properly; internal features must be shown in section, not by hidden lines
- TOL-08 major: '4. MOTOR SEAT PERPENDICULAR TO TUBE AXIS WITHIN 0.1.': perpendicular is written as text; draw a feature control frame attached to the controlled feature, referencing datum feature symbols @ (282,205)
- CON-04 minor: 3 x centreline end(s) run more than 6 mm past the outline (e.g. (143,218), (154,199), (123,121)) @ (143,218)
- LAY-04 minor: 4 x leader crossing(s) of dimension or extension lines (e.g. (150,121), (145,118), (143,117)) @ (150,121)
### robot_elbow_bracket FAIL {'critical': 0, 'major': 9, 'minor': 3}
- CMP-04 major: '18.015': 18.015 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (77,192)
- CMP-04 major: '23.806': 23.806 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (77,183)
- CMP-04 major: '48.194': 48.194 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (77,162)
- CMP-04 major: '82.564': 82.564 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (175,122)
- CMP-04 major: '144.436': 144.436 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (237,120)
- CMP-04 major: '2X 20.218 X 10.64 POCKET': 20.218 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (288,100)
- CMP-04 major: '3X 40.687 X 26.434 POCKET': 40.687 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (180,99)
- LAY-06 major: balloons 50-51 and 52-53 overlap @ (57,394)
- LAY-06 major: balloons 52-53 and 54-68 overlap @ (57,400)
- CON-04 minor: 10 x centreline end(s) run more than 6 mm past the outline (e.g. (175,278), (362,278), (237,278)) @ (175,278)
- CON-09 minor: 9 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (93,126), (129,125), (175,121)) @ (93,126)
- LAY-04 minor: 1 x leader crossing(s) of dimension or extension lines (e.g. (119,209)) @ (119,209)
### sheet_enclosure FAIL {'critical': 0, 'major': 3, 'minor': 1}
- CMP-04 major: '45.711': 45.711 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (157,46)
- CMP-04 major: 'EQ SP ON Ø45.26 PCD': 45.26 = 32 x √2 - a diagonal derived from a square pattern or a 45° edge; dimension the design value (32) @ (259,213)
- LAY-03 major: text '(106)' is crossed by a dimension/leader line @ (99,168)
- CON-09 minor: 7 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (110,50), (126,50), (142,49)) @ (110,50)
### spindle_shaft FAIL {'critical': 0, 'major': 1, 'minor': 2}
- LAY-05 major: arrowhead touches nothing - it must end on an outline or an extension line @ (137,172)
- CON-04 minor: 2 x centre mark(s) stop less than 1.5 mm past the outline (e.g. (394,199), (403,199)) @ (394,199)
- LAY-04 minor: 12 x leader crossing(s) of dimension or extension lines (e.g. (342,185), (81,166), (86,150)) @ (342,185)
### welded_bracket FAIL {'critical': 0, 'major': 14, 'minor': 2}
- CMP-04 major: '33.889': 33.889 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (80,340)
- CMP-04 major: '40.163': 40.163 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (112,217)
- CMP-04 major: '86.127': 86.127 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (135,95)
- CMP-04 major: '75.643': 75.643 has 3 decimals - a derived coordinate, not a design value; dimension the intent (bolt circle, angle, basic size) @ (268,282)
- CMP-06 major: '80 WIDE STEP': 'WIDE STEP' is not a feature; a step is two located dimensions, and this callout usually hides a misread feature (lug, slot, gusset, clamp slit) @ (298,194)
- CMP-06 major: '80 WIDE STEP': 'WIDE STEP' is not a feature; a step is two located dimensions, and this callout usually hides a misread feature (lug, slot, gusset, clamp slit) @ (251,146)
- CMP-06 major: '2X 48 WIDE STEP': 'WIDE STEP' is not a feature; a step is two located dimensions, and this callout usually hides a misread feature (lug, slot, gusset, clamp slit) @ (101,365)
- CON-08 major: '8. F004 SLOT TRUE POSITION (COMPOUND AXIS) (0.25)': an internal feature id is printed on the sheet; name the feature or attach the requirement to it @ (416,340)
- CON-08 major: '9. F005 SLOT TRUE POSITION (COMPOUND AXIS) (0.25)': an internal feature id is printed on the sheet; name the feature or attach the requirement to it @ (416,346)
- LAY-06 major: balloons 40 and 41 overlap @ (476,340)
- TOL-08 major: '8. F004 SLOT TRUE POSITION (COMPOUND AXIS) (0.25)': position is written as text; draw a feature control frame attached to the controlled feature, referencing datum feature symbols @ (416,340)
- TOL-08 major: '9. F005 SLOT TRUE POSITION (COMPOUND AXIS) (0.25)': position is written as text; draw a feature control frame attached to the controlled feature, referencing datum feature symbols @ (416,346)
- TOL-08 major: '10. UPRIGHT PERPENDICULARITY TO BASE (PERPENDICULARITY 0.3) (0.3/-0)': perpendicular is written as text; draw a feature control frame attached to the controlled feature, referencing datum feature symbols @ (435,352)
- TOL-08 major: '10. UPRIGHT PERPENDICULARITY TO BASE (PERPENDICULARITY 0.3) (0.3/-0)': '(0.3/-0)' gives a geometric tolerance a plus/minus suffix; a geometric tolerance is a zone in its frame, with no limits after it @ (435,352)
- CON-04 minor: 2 x centreline end(s) run more than 6 mm past the outline (e.g. (178,264), (323,264)) @ (178,264)
- CON-09 minor: 4 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (283,216), (301,215), (323,215)) @ (283,216)
