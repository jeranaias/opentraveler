# Drawing review, round 28

This round covers three things: the readiness exemption PR (#62), the generator's readiness reasons on
the three published sheets, and the quad's full-size review. I relinted all 8 sheets of integ1 push run
46271020270 (a376d50) and the published heatsink on the test machine, with checker 1ee8d01. That commit
adds INS-13 (below).

## #62 readiness exemption: SIGNED OFF

- All three conditions from my ruling hold in `decimal_reasons`:
  1. `_is_reference` requires no bound row, not basic and no tolerance (tolerances live on bound rows).
  2. `_rounds_to_print` allows half a unit in the last printed digit.
  3. The exemption applies only on a sheet with a "PER (CAD) MODEL" note.
- The new tests cover each condition: exempt, no note, unplanned, wrong rounding, toleranced/ballooned,
  and basic.
- On the test machine the 8 new tests pass and ruff is clean. All PR checks are green.
- In run 46268669065 the robot turns ready (9 reasons to 0). No other sheet changes.
- One note: a value drawn as a remainder (a keyseat depth printed as d - t1) compares the model nominal,
  not the printed remainder, so it will never be exempted. That is the conservative direction and
  acceptable.

## Readiness reasons on the published sheets

Each reason was checked against the print at full size.

| Sheet | Reason | On the print? | Ruling |
|---|---|---|---|
| pump_hub | C010 positions F011 (keyway), which C009 "28.3 +0.2/0" also locates with ± limits | No. 28.3 is the hub keyway depth over the bore (d + t2), measured across the bore to the keyway floor. ⌖ 0.3 controls the width's centre plane, which is perpendicular to it, so no feature is controlled twice. | (b) the I8 invariant is wrong for depth-over-bore |
| pump_hub | I2: "Ø73.2" printed with no row | No. The callout prints "(Ø73.2)", a reference inside the callout. | (b) I2 should read parenthesised values inside a callout |
| spindle_shaft | C006 positions F002 (keyseat), which C004 also locates with ± limits | No. "21 0/-0.2" is d - t1 across the shaft to the keyseat floor, perpendicular to the ⌖ 0.8 centre plane. | (b) same I8 fix |
| heatsink_block | I9: C004 and C005 are two rows on one surface (body 80) | No. Balloon 1 is the 80 across X in the front view, and balloon 9 is the 80 across Y in the top view. These are two surface pairs. | (b) I9 should compare directions |
| heatsink_block | C035 and C025 measure the same value with different tolerances | **Yes.** Balloons 16 (C025, slot pitch 6 ±0.1) and 17 (C035, fin pitch 6 ±0.05) both sit on "ON 6 ±0.05 PITCH". The inspection record carries the pitch twice, once against limits the print does not give. A part with a pitch of 6.08 passes balloon 16 and fails balloon 17. | **(a) major: withdraw the heatsink** until MAP keeps one pitch row at ±0.05 |

The pump hub and spindle stay published. The heatsink is withdrawn. I passed this pitch in every round
since 17: a balloon range on one callout looked like one requirement, and I never compared each row's
limits with the printed ones. The new rule INS-13 does that now.

## quad_motor_mount - FAIL (integ1 a376d50, Drawings run 46271020270)

The sheet is A3 at 2:1 with a view share of 22.8%. CI scores it 0/0/1.

Fixed: the 7 from datum C is now a single dimension with balloons 9-10, matching the 26 (1-2) and the
14 (5-6).

Majors:
1. **The 26.5 step dimension (balloon 3, C026) does not attach to the edges it measures.**
   - In the front view the flange underside runs from the end of the R3 fillet (sheet x 118.70) to the
     flange end (171.70). The extension lines stand at 116.92 and 169.92, about 0.9 mm (part) left of
     both edges.
   - The left extension line rises from inside the fillet arc. The right one stands inside the flange
     end.
   - Even drawn correctly, C026 runs from the fillet's tangent line, which no one can probe.
   - Fix: MAP drops C026, because the overhang follows from 57.5 (balloon 17) and 28 (balloon 7). Or
     MAP measures the overhang from the body face (29.5), and SHEET draws its extension lines from the
     edges.
2. **The Ø19-pattern holes' size has no balloon.**
   - C009 "F002..F006 4X hole dia 3.20" is ballooned once (22), on the "2X Ø3.2 THRU ON Ø16 PCD"
     callout. Balloon 21 on the Ø19 callout binds only the PCD row (C032).
   - So the two Ø19 holes' Ø3.2 is printed but not inspected under any balloon. The generator's own
     readiness reason says the same: "spans 2 callouts".
   - Fix: split C009 into two 2X rows and balloon each on its callout.

Minors:
1. LAY-04.
2. The reference "(43.4)" in the top view ends at sheet x 43.4 from C, where there is no edge, centre or
   tangent. The generator flags it as a construction point. Drop it.

Not defects:
- The two 32s are Y (top view, the Ø32 flange disc) and Z (front view).
- The "(21)" is 7 + 14 to the second hole pair.
- The readiness reason "Ø16 not found in the right view" is the generator's check. Section A-A draws the
  bore with datum A.

Correct:
- Ø16 H8 (+0.027/0) carries datum A. 13.5 from B and 11 from D locate it.
- The motor seat carries ⏥ 0.05 as datum B and ∥ 0.1 | A |.
- The motor patterns are on Ø16 and Ø19 ±0.05 PCD at 45° and 135° ±0.5° about the Ø8.
- The clamp slit is 1.5 +0.1/0.
- The coaxial clamp holes (M3 one side, Ø3.4 c'bore the other) are dimensioned once with paired
  balloons.

## Linter change (1ee8d01)

- **INS-13 (major), new:** a ballooned row whose limits differ from the limits printed right after its
  value on its own dimension. It fires only when a tolerance is printed. A missing tolerance stays
  TOL-01's job.
- Relint of the integ1 run: only the heatsink changes (0/0/1 to 0/1/1). The published r21 SVG goes from
  0/0/2 to 0/1/2. 97 tests pass and ruff is clean.
