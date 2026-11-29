# Drawing review, round 17 (integ-1)

Drawing heads 3b14994 (pump hub and heatsink) and f5e2dc3 (robot). f5e2dc3 changes only the pictorial
size; the pump hub and heatsink SVGs are byte-identical across the two heads. Rendered on the test machine with my
linter, which now includes the INS-07 change below. Full-size visual review against ASME Y14.5-2018 / Y14.100.

## Verdicts (critical/major/minor)

| Sheet | Linter (mine) | Visual | Verdict |
|---|---|---|---|
| pump_hub (OT-1007) | 0/0/1 | 0/0/2 | **PASS** |
| heatsink_block (OT-1006) | 1/0/2 | 1/0/2 | FAIL |
| robot_elbow_bracket (OT-1001) | 0/0/2 | 0/0/4 | FAIL (minor count) |
| spindle_shaft (OT-1004) | 0/0/1 | unchanged from round 16 | PASS |

## pump_hub - PASS

The coordinator's plan 9f85e7a makes datum C the keyway centre plane:
- The datum C symbol hangs from the keyway's ⌖ 0.3 | A | B frame.
- The M8 and the 2X M10 are ⌖ Ø0.5 | A | B | C.
- The 30° that clocks the M10 pair is boxed and the Ø95 PCD is boxed.
- The detail is relettered D, clear of the datum letters.
- The implied basic 90° between the horizontal centreline and datum C is acceptable.

Minors:
1. The 2X M10 leader starts on the lower arrowhead of the 28.3 keyway dimension and crosses its
   extension line (LAY-04).
2. The keyway frame cites B. A through keyway's centre plane is not constrained by the end face, so
   | A | alone is the cleaner reference.

## heatsink_block - FAIL

Fixed since round 15:
- The blind M3s are gone from the top view.
- The edge-step ordinates and "FIN ROOTS R2" are dropped.
- The Y ordinates start at datum B, on the body face.

Critical:
1. **C027 "13X slot first of field position Y 4.00 from datum B" is ballooned on the slot callout**
   ("13X 80 X 4 SLOT ..."). INS-07 missed it before because the slot width happens to be 4. The real
   location is the unballooned "4" ordinate next to it, so the inspector would gauge the slot width. Balloon the
   ordinate. INS-07 now flags a "position ... from" row ballooned on a size callout.

Plan-owned note: C009 reads "X 6.00 from datum C", but the holes sit 6 outside datum C (x = -46 against the
face at -40). The X ordinates on the sheet start at the lug tip, so the sheet is right and the plan
wording drops the sign.

Minors: CON-09 rotated text, LAY-04 leader crossings.

## robot_elbow_bracket - FAIL (four minors)

Notes 10 and 11 now name the pockets ("2X (20.2) X (10.6) POCKET: ..."), and the sheet is filled. No
critical or major findings. The sheet still has four minors, and the gate allows two:
1. The 45° for the 4X M4 sits inside the Ø47 counterbore annulus, with its arc across the bore outlines.
2. The right end view is overlapping hidden lines and adds nothing the section doesn't show.
3. CON-09 rotated text.
4. LAY-04 leader crossings.

Clearing items 1 and 2 passes it.
