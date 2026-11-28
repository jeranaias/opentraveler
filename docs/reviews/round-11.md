# Drawing review - round 11 (plan-driven GD&T)

Drawing commit: 6f4a876, rebased on the accuracy branch fix/routing-realism ebcce5a. Linter: 506a50b, identical to the copy on the drawing branch.
Gate per sheet: 0 critical, 0 major, at most 2 minor, on the linter AND on a full-size visual review against ASME Y14.5-2018 / Y14.100.
All sheets were rendered on the test machine from 6f4a876 with scripts/review_drawings.py. The linter output is in the appendix.

## Verdict

| Sheet | Linter C/M/m | Visual C/M/m | Group |
|---|---|---|---|
| OT-1007 pump hub | 0/0/1 | 0/4/2 | fail: plan + drawing |
| OT-1004 spindle shaft | 0/0/1 | 0/1/1 | fail: plan-owned only |
| OT-1006 heatsink block | 0/0/2 | 1/3/3 | fail: drawing (critical) + plan |
| OT-1001 robot elbow bracket | 0/0/2 | 0/5/3 | fail: plan/geometry + drawing |
| OT-1008 welded bracket | 0/0/2 | 2/5/1 | fail: drawing (criticals) + geometry |
| OT-1002 gearbox housing | 0/1/4 | not run | fail: drawing-owned (linter) |
| OT-1005 sheet enclosure | 0/1/2 | not run | fail: drawing-owned (linter) + plan/geometry (round 10) |
| OT-1003 quad motor mount | 0/7/2 | not run | fail: geometry-owned (bore) + drawing (LAY-07) |

**No hero sheet passes.** The pump hub and spindle passed in round 8 and both regress here. The cause is the new plan-driven frames, datums and basics, not the drawing work the earlier rounds fixed.

### Pass
None.

### Fail - drawing-owned
- **Heatsink:** the fin-pitch requirement is ballooned onto the wrong dimension (CRITICAL). The lug pattern basic 92 is missing. The slot pitch "6" is not boxed.
- **Welded:**
  - The weld throat is printed as a linear dimension (CRITICAL).
  - The plate thickness is ballooned onto the slot callout and is not dimensioned anywhere (CRITICAL).
  - The gusset X legs ride on the part's width dimension.
- **Pump hub:** datum B is attached to nothing and sits on the wrong face. The basic 44 originates at a non-datum face. The M10 Ø95 PCD and the 30° are not boxed.
- **Robot:** the M4 PCD 60 and the 45° are not boxed, and the 45° is in words. Notes 3 and 4 give conflicting edge-break values. Datum C's triangle is placed ambiguously.
- **Gearbox:** LAY-05 loose arrowhead; 4 linter minors.
- **Enclosure:** CMP-03, an extension line taken from a hidden line.
- **Quad:** LAY-07, 38% sheet use.

### Fail - plan/geometry-owned
- **S1, draft DRF printed as final:** every new position frame cites a DRF the plan marks `source: draft`, confidence 0.2, `ready: false`. On two sheets the draft letters collide with the engineer's datums:
  - Spindle: the engineer's A-B are the journals (C031), but the draft A is the "largest turned diameter" (F013) and B is an end face. The sheet carries the engineer A/B on the journals, so the keyseat frame "⌖ 0.8 A B" references two coaxial journal axes. That gives no planar datum for the basic 288.
  - Pump hub: the requirements say datum A is the Ø25 H7 bore, and the sheet does too. The plan's A is F014 (Ø70).
- **S2, position plus toleranced location:** the plan carries an engineer ± row and a draft "BASIC" position row for the same location, so the sheet shows both:
  - pump: Ø95 ±0.1 PCD (C024) against C009 PCD 95 BASIC;
  - robot: 150 ±0.02 and Ø44 ±0.1 PCD;
  - heatsink: 54 ±0.1 (C025) against C009 54 BASIC;
  - welded: 90 ±0.2 (C023) against C007.
  - Under Y14.5 a feature located by a position tolerance is located by basic dimensions. The plan has to resolve each pair: make the location basic and carry the engineer intent in the position zone, or drop the draft position row.
- **Robot:**
  - Datum C is "part edge (envelope X min), assumed" with no feature (feature_id null). The X ordinates start from the tangent of a round boss, which is not a datum feature.
  - The triangular pockets are described as "40.69 X 26.43" and "20.22 X 10.64" rectangles. A triangular profile needs its own definition: corner radii and the side positions or angles.
- **Welded:**
  - There are no weld symbols, although note 4 and C025 (a6/a5) call for welds; the geometry gives no joint locations.
  - The gussets are defined only by notes ("LEG Z 66", with an axis letter on the print), not dimensioned in a view.
  - F006/F007 read the upright and a weld snipe as "steps".
- **Enclosure (round 10):** C025 and C031 hold derived values. The slots and the cutout are not detected. Its DRF is pending.
- **Quad:** the Ø16 H8 tube bore is not a detected feature (CON-06, CMP-03), and the motor-seat perpendicularity has no datum to reference (TOL-08).
- **Gearbox (round 10):** 138.076 and 139.319 are still waiting on plan rows. They did not lint this round, so they need re-checking once the plan lands.

## OT-1007 pump hub - FAIL (0/4/2)
Majors:
1. **Datum B attachment (drawing):** the datum B triangle sits in free space above the top-right corner of the hub (sheet ~x 113, y 155). It touches neither the end face outline nor an extension line, so it is ambiguous whether B is the right end face or the hub's top surface. The plan's B (F024) is the end face at z 54, which is the flange mounting face; the runout leader already uses that face. Attach B to the flange face or its extension line.
2. **Basic 44 from a non-datum (drawing):** the boxed 44 that locates the M8 under ⌖ Ø0.5 A B starts at the spigot face. Neither A nor B is the spigot face. A basic dimension must relate the feature to the DRF, so measure it from B.
3. **Toleranced location under position (plan, S2):** "EQ SP ON Ø95 ±0.1 PCD" carries ⌖ Ø0.5 A B, and the M10 is located by "ON Ø95 PCD" and 30°, neither boxed. Each location is now controlled twice.
4. **Datum A identity (plan, S1):** the plan's A is F014 (Ø70); the sheet and the requirements use the Ø25 H7 bore. The keyway "⌖ 0.5 A B" also references B, an end face, for a through keyway; that controls nothing (plan).

Minors:
- Ø120, Ø70 and Ø60 h7 are given by leaders on the section.
- The runout, FACE GROOVE and Ø120 leaders bunch at the flange and cross each other and the 44 extension (LAY-04).

## OT-1004 spindle shaft - FAIL (0/1/1)
Major (plan, S1): the keyseat "⌖ 0.8 A B" with basic 288. On the sheet, A and B are the two journal axes (the engineer's A-B). In the plan they are the largest turned diameter and an end face. As printed, the DRF is two coaxial axes with no planar datum, so the basic 288 has no origin. The plan has to choose: either reference A-B plus a datum end face under a third letter (and attach that symbol), or drop the draft position row and keep the toleranced keyseat location.

Minor: the leader bundle at the left journal (Ra 0.4, Ø27.2, Ø30 j5) crosses the 80 dimension and itself (LAY-04).

Everything else round 8 accepted is unchanged and still good: the keyseat is visible, the 2.5 X 45° leader comes from above, and the thread, sections and letters are as passed.

## OT-1006 heatsink block - FAIL (1/3/3)
CRITICAL (drawing): balloon 5 is C024, "Fin pitch 6 ±0.05" (engineer). It is printed as "6 ±0.05" from the lug-hole centre to the left body face in the top view. The inspector would gauge the lug offset against the fin-pitch requirement, and the fin pitch is no longer toleranced anywhere: the slot callout reads "ON 6 PITCH".

Majors:
1. **Lug pattern (drawing):** C006 gives 2X 92 X and 2X 56 Y as BASIC. The sheet shows 68/12 in Y but no basic 92 in X.
2. **Slot pitch (drawing):** C017 makes the 6 pitch basic, but "ON 6 PITCH" is not boxed.
3. **54 ±0.1 against ⌖ Ø0.5 A B C on the M3s (plan, S2):** C025 (engineer) and C009 (draft basic).

Minors:
- note 4 names a tool;
- the hidden M3 arcs in the top view are hooked;
- LAY-04.

Accepted: datum C now sits on the extension line of the -X face; datum B is on the -Y face; the pocket and slot positions use basic ordinates.

## OT-1001 robot elbow bracket - FAIL (0/5/3)
Majors:
1. Datum C is an assumed envelope tangent of the Ø boss with no feature, and every X ordinate starts there (plan, S1). On the sheet its triangle hangs off the top-left corner of SECTION A-A, so it is also unclear which surface C is (drawing).
2. 150 ±0.02 between the bores, and EQ SP ON Ø44 ±0.1 PCD, both sit under position frames (plan, S2).
3. The 4X M4 frame cites "PCD 60 BASIC, 4X 90 deg BASIC" (C007), but the sheet shows an unboxed "Ø60 PCD" and "45° FROM HORIZ CL" in words (drawing).
4. The triangular pockets are given as W x H rectangles (geometry).
5. Note 3 says "BREAK SHARP EDGES 0.1-0.3" and note 4 says "BREAK ALL SHARP EDGES 0.2 MAX". These conflict; drop the standard note when the requirements carry their own (drawing).

Minors:
- note 5 names a tool;
- the M4 and pocket leaders cross the ordinates (LAY-04);
- the side view is all hidden lines with no information.

## OT-1008 welded bracket - FAIL (2/5/1)
CRITICAL:
1. C025, "Fillet weld throat a6 upright, a5 gussets", is printed as the linear dimension "6 +1/0" (balloon 8) in the top view. A weld size belongs in a weld symbol (drawing).
2. C004/C005, "Body size 10" (plate thickness), are ballooned onto the slot callout (balloons 12-13). No 10 mm thickness is dimensioned anywhere, so the base and upright thickness are undefined on the print (drawing).

Majors:
1. Gusset legs: C018/C021 "gusset leg X 80" ride on the part's Y width "80" (balloons 4-5); the gusset is not dimensioned in any view (drawing).
2. The gussets are defined only by notes using an axis letter ("2X GUSSET LEG Z 66"). Dimension them in SECTION A-A instead (geometry, then drawing).
3. No weld symbols on a weldment. The joints and sizes are unknown to the geometry (geometry/plan).
4. 90 ±0.2 (C023) locates the Ø20 H8 bore, which also carries ⌖ Ø0.5 A B C (plan, S2).
5. Datum A is "no planar face recognised: part bottom assumed" and C is "part edge, assumed" (plan, S1). On the sheet B hangs off the top-left corner of the upright in SECTION A-A, so B could be read as the top or the back face (drawing).

Minor: LAY-04.

Accepted: the ⟂ 0.3 A frame is on the upright, there are no feature ids on the sheet, and the slots and holes use basic ordinates.

## Not visually reviewed this round
Gearbox, enclosure and quad fail the linter (see the appendix). Their round-10 plan/geometry items stand.

## Linter gaps seen this round
The linter passed five sheets that fail visually. These checks are missing:
- a basic location and a toleranced location on the same positioned feature (S2);
- a datum feature symbol touching no outline or extension line;
- a basic dimension whose origin is not a datum feature;
- a ballooned characteristic whose text does not match the dimension it is attached to (heatsink balloon 5, welded balloons 4-5, 8 and 12-13). This needs drawing.json against plan.json, and is the most valuable check to add.

## Appendix - linter output (6f4a876, linter 506a50b)

### gearbox_housing FAIL {'critical': 0, 'major': 1, 'minor': 4}
- LAY-05 major: arrowhead touches nothing - it must end on an outline or an extension line @ (253,168)
- CON-04 minor: 1 x centreline end(s) run more than 6 mm past the outline (e.g. (220,135)) @ (220,135)
- CON-04 minor: 1 x centre mark(s) stop less than 1.5 mm past the outline (e.g. (235,135)) @ (234,135)
- CON-09 minor: 14 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (92,74), (101,72), (132,73)) @ (92,74)
- LAY-04 minor: 2 x leader crossing(s) of dimension or extension lines (e.g. (153,234), (150,206)) @ (153,234)
### heatsink_block PASS {'critical': 0, 'major': 0, 'minor': 2}
- CON-09 minor: 4 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (85,258), (91,259), (105,259)) @ (85,258)
- LAY-04 minor: 2 x leader crossing(s) of dimension or extension lines (e.g. (124,43), (118,213)) @ (124,43)
### make_bracket PASS {'critical': 0, 'major': 0, 'minor': 0}
### make_plate PASS {'critical': 0, 'major': 0, 'minor': 2}
- CON-09 minor: 7 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (79,70), (89,69), (104,69)) @ (79,70)
- LAY-04 minor: 1 x leader crossing(s) of dimension or extension lines (e.g. (132,96)) @ (132,96)
### make_shaft PASS {'critical': 0, 'major': 0, 'minor': 0}
### pump_hub PASS {'critical': 0, 'major': 0, 'minor': 1}
- LAY-04 minor: 4 x leader crossing(s) of dimension or extension lines (e.g. (219,179), (68,124), (66,124)) @ (219,179)
### quad_motor_mount FAIL {'critical': 0, 'major': 7, 'minor': 2}
- CMP-03 major: arrow terminates on a hidden line; show the feature in a section or a view where it is visible @ (105,207)
- CMP-03 major: extension line taken from a hidden line; dimension the feature where it is visible (section or other view) @ (92,201)
- CMP-03 major: extension line taken from a hidden line; dimension the feature where it is visible (section or other view) @ (105,201)
- CMP-03 major: extension line taken from a hidden line; dimension the feature where it is visible (section or other view) @ (181,191)
- CON-06 major: no section view: the part requirements name a bore, which only a section can dimension properly; internal features must be shown in section, not by hidden lines
- LAY-07 major: sheet use 38% is below 40%: use a larger scale, a smaller sheet, or add the missing views
- TOL-08 major: '4. MOTOR SEAT PERPENDICULAR TO TUBE AXIS WITHIN 0.1.': perpendicular is written as text; draw a feature control frame attached to the controlled feature, referencing dat @ (282,203)
- CON-04 minor: 3 x centreline end(s) run more than 6 mm past the outline (e.g. (70,191), (101,191), (70,113)) @ (70,191)
- LAY-04 minor: 5 x leader crossing(s) of dimension or extension lines (e.g. (131,98), (129,118), (178,207)) @ (131,98)
### robot_elbow_bracket PASS {'critical': 0, 'major': 0, 'minor': 2}
- CON-09 minor: 9 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (84,125), (120,124), (167,121)) @ (84,125)
- LAY-04 minor: 2 x leader crossing(s) of dimension or extension lines (e.g. (110,208), (236,218)) @ (110,208)
### sheet_enclosure FAIL {'critical': 0, 'major': 1, 'minor': 2}
- CMP-03 major: extension line taken from a hidden line; dimension the feature where it is visible (section or other view) @ (120,210)
- CON-09 minor: 21 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (85,39), (91,39), (97,38)) @ (85,39)
- LAY-04 minor: 1 x leader crossing(s) of dimension or extension lines (e.g. (153,57)) @ (153,57)
### spindle_shaft PASS {'critical': 0, 'major': 0, 'minor': 1}
- LAY-04 minor: 14 x leader crossing(s) of dimension or extension lines (e.g. (102,158), (104,150), (148,158)) @ (102,158)
### welded_bracket PASS {'critical': 0, 'major': 0, 'minor': 2}
- CON-09 minor: 5 x dimension value(s) set aligned (rotated) on an ASME sheet; ASME practice is unidirectional (e.g. (82,106), (117,105), (168,102)) @ (82,106)
- LAY-04 minor: 3 x leader crossing(s) of dimension or extension lines (e.g. (119,135), (124,117), (221,117)) @ (119,135)

## Linter coverage added after round 11 (bfe111e)

Five new rules make the linter catch what the round-11 visual pass caught:

| Rule | Severity | Catches |
|---|---|---|
| INS-07 | critical | ballooned characteristic not stated by its annotation (drawing.json vs plan.json): wrong value, weld size as a linear dimension, body thickness on a slot/recess callout, pitch ballooned off its pattern, mixed X/Y requirements in one balloon |
| TOL-09 | major | datum feature symbol touching no outline, extension line or leader |
| TOL-10 | major | plan BASIC location with no boxed basic dimension (or pair of boxed ordinates) |
| TOL-11 | major | one location both BASIC (under position) and toleranced |
| TOL-12 | major | feature control frames citing datums the plan marks draft |

Round-11 renders re-linted with them (C/M/m):

| Sheet | Before | After |
|---|---|---|
| gearbox_housing | 0/1/4 | 2/5/4 (C004/C005 on RECESS callout, floating datum C, BASIC 38/86 unboxed, draft DRF) |
| heatsink_block | 0/0/2 | 1/5/2 (C024 pitch, BASIC 92/54/6 unboxed, 54 BASIC and ±, draft DRF) |
| pump_hub | 0/0/1 | 0/3/1 (PCD 95 unboxed, 95 BASIC and ±, draft DRF) |
| robot_elbow_bracket | 0/0/2 | 0/5/2 (BASIC 60/44/61.87 unboxed, 44 BASIC and ±, draft DRF) |
| spindle_shaft | 0/0/1 | 0/1/1 (draft DRF) - matches the visual verdict |
| welded_bracket | 0/0/2 | 5/1/2 (C004/C005, C025, C018/C021, draft DRF) |
| make_shaft | PASS | PASS |

False positives found and fixed before commit: '(after welding)' read as a weld size; a keyway depth dimensioned to the far side (21 on Ø25 for t1 = 4). Gearbox floating datum C confirmed at full size.
