# Drawing review, round 25

This round covers pump hub, spindle and robot. All three come from CI Drawings run 46248197362, the
drawings check on PR #31 (MAP: bind by measure, chain closure, robot pocket datums) at head bc37988. The PR
was not yet merged when I reviewed it. I'll re-check the integ1 run after the merge and expect the same
SVGs.

The CI linter scores all three 0/0/1. I relinted on the test machine with checker 7a2ae5a, which extends
INS-11 and adds INS-12 (below). Full-size visual review was against ASME Y14.5-2018 / Y14.100.

## Verdicts (critical/major/minor)

| Sheet | Linter (7a2ae5a) | Visual | Verdict |
|---|---|---|---|
| pump_hub (OT-1007) | 0/1/1 | 0/1/3 | FAIL |
| spindle_shaft (OT-1004) | 0/1/1 | 0/1/2 | FAIL |
| robot_elbow_bracket (OT-1001) | 0/0/1 | 0/1/1 | FAIL |
| heatsink_block (OT-1006), published | 0/0/2 | unchanged | PASS |

## pump_hub - FAIL

Fixed:
- **Round-23 INS-11.** Balloon 3 inspects C001 on a toleranced 58. The axial chain is now 4 + 14 + 58,
  and the hub length is left open, so nothing is dimensioned twice.
- The boxed 40 runs from datum B to the M8 axis. It is a basic location for the M8's position control,
  not a chain link (checked at scale: 143 px at 3.57 px/mm).
- Every other balloon matches its own row and printed value.

Major:
1. **Balloon 9 inspects C014, groove OD 73.2 ±0.25, on the reference "(Ø73.2)" inside the face groove
   callout.**
   - Round 2 made the OD a reference because ID, OD and width over-define the groove
     (73.2 = 66 + 2 × 3.6). The plan still inspects it as a requirement.
   - Fix: drop C014 from the plan, or make the row a reference.
   - I passed this in round 17. INS-11 only looked at whole-text "(x)" dimensions; it now also
     catches a row whose value appears only in parentheses inside a callout.

Minor:
1. **LAY-04.** A leader crossing.
2. **The keyway frame cites B (round 17).** A through keyway's centre plane is not constrained by the end
   face, so | A | alone is cleaner.
3. **Balloons 5-6 on one Ø120 are two plan rows for the same surface.** C002 "Overall dia" and C019
   "F015 dia" both measure it. Round 2 asked to keep one. The duplicate is a wasted measurement, not a
   wrong requirement. The spindle's Ø45 (balloons 12-13: C002 and C029) is the same pattern.

## spindle_shaft - FAIL

Fixed:
- **Round-23 INS-11.** Overall 312 ±0.4 is toleranced and ballooned (11). The chain is
  20 + 4 + 38 + 2 + 8 + [160] + 8 + 2 + 22.5 + 47.5. The Ø45 body length is left open, so the chain closes
  once.
- **Round-22 points.** Each collar 8 (balloons 7 and 8), each relief 2 (5 and 9) and the undercut 4 (4)
  have their own dimension and balloon, and I checked each span at full size.
- The 75 locates the flat (C010) and does not repeat the chain: 20 + 4 + 38 + 2 + 8 = 72.
- The 288 is a boxed basic from datum C to the keyseat, for the keyseat's position control.

Major:
1. **The rear journal's total runout frame "⌰ 0.003 A-B" has no balloon (INS-12, new).**
   - Balloon 19 binds only C019, the rear Ø30 j5 size.
   - C034, the only runout row, is ballooned once (18), on the front journal's frame.
   - The rear frame is a printed requirement that nobody records.
   - Fix: add a rear-journal runout row, or make C034 a 2X row ballooned on both frames.
   - I passed this in earlier rounds.

Minors:
1. **LAY-04.** A leader crossing.
2. **Duplicate Ø45 rows** (balloons 12-13), as on the pump.

## robot_elbow_bracket - FAIL

Changed:
- New note 6: "POCKET OUTLINES PER CAD MODEL; BASIC DIMENSIONS FROM DATUMS A AND D".
- The profile rows (C015, C017) now read "to the model".

Major (round-23 major 3, partly fixed):
1. **The printed basics contradict note 6.**
   - The X ordinates 94.25, 113.5 and 132.75 are boxed but start from the "0" on the left boss tip.
   - That zero is not a datum. It sits 36 ±0.25 (balloon 3) from D's axis, so the basics reach D only
     through a toleranced dimension. A reader cannot apply note 6 to the numbers on the sheet.
   - Fix: put the X ordinate zero on D's axis (the basics become 58.25, 77.5 and 96.75), or delete the
     printed basics and let the model carry them per note 6.
   - The pocket frames read | A | B | D |, while the note and the M4 frame (C007, | A | D | B |) treat D
     as the origin. If D locates the pockets, it should be secondary in the pocket frames too.

Minor: LAY-04.

Datum D, the stroked profile symbol and the M4 frame are unchanged from round 24 and still correct. No
plan row is left without a balloon.

## Linter changes (7a2ae5a)

- **INS-11:** also flags a toleranced row whose value appears only in parentheses inside a callout and
  is never printed as a requirement elsewhere in it. Example: "FACE GROOVE ID Ø66 OD (Ø73.2)".
  Tolerance suffixes such as "(0/-0.03)" and "(±0.018)" are not values and do not fire it.
- **INS-12 (major), new:** a feature control frame whose balloons bind only non-geometric rows. Every
  frame needs a row with a zero nominal and the zone as its tolerance.
- Relint of all 8 sheets in run 46248197362: only the two findings above are new. The published
  heatsink stays at 0/0/2. 91 tests pass and ruff is clean.

The enclosure is also lint-clean on this run (0/0/1). I'll review it in full once it is lint-clean on
integ1 CI.

## Re-review at PR #31 head cbe2fc7 (Drawings run 46250811691)

MAP's round-25 plan changes are in this head, and so is checker 7a2ae5a, so CI lints with INS-11 and INS-12.

| Sheet | Linter (CI) | Visual | Verdict |
|---|---|---|---|
| pump_hub (OT-1007) | 0/0/1 | 0/0/2 | PASS, pending the integ1 run |
| spindle_shaft (OT-1004) | 0/0/1 | 0/0/1 | PASS, pending the integ1 run |
| robot_elbow_bracket (OT-1001) | 0/0/1 | 0/1/1 | FAIL |

- **Pump:**
  - The groove OD row is gone. Balloon 7 binds only the groove ID, Ø66.
  - Ø120 is one row (balloon 5).
  - All 21 balloons match their own rows and printed values, and every row has a balloon.
  - The axial chain is still 4 + 14 + 58 with the hub length left open.
  - Minors: LAY-04, and the keyway frame citing B.
- **Spindle:**
  - Ø45 is one row (balloon 12).
  - The rear journal's ⌰ 0.003 A-B frame has its own row (C034, balloon 19).
  - The journal callouts moved above the shaft. I traced every leader at full size, and each one reaches
    its own feature.
  - All 34 balloons match their rows, and the chain still closes once.
  - Minor: LAY-04.
- **Robot:**
  - The pocket frames now read | A | D | B |, matching C007 and note 6.
  - The X ordinate zero is still on the boss tip, so the boxed 94.25, 113.5 and 132.75 still contradict
    "BASIC DIMENSIONS FROM DATUMS A AND D". That fix is routed to SHEET.

## Confirmed on drawing/integ1 after the #31 merge (f39d774, Drawings run 46255792429)

The pump hub and spindle SVGs and drawing.json are byte-identical to the cbe2fc7 renders reviewed above, and CI
scores both 0/0/1 (LAY-04).

| Sheet | Run | Verdict |
|---|---|---|
| pump_hub (OT-1007) | 46255792429 | **PASS** 0/0/2 |
| spindle_shaft (OT-1004) | 46255792429 | **PASS** 0/0/1 |

The robot waits on the ordinate-origin PR. The probe run 46253551922 checks visually at 0/0/1, and the final
verdict will come from the integ1 run once that PR lands. The wording of C029 ("left end face" should read
"boss tip") goes to MAP as a minor.
