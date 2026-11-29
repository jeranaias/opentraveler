# Drawing review, round 19 (integ-1)

Drawing head ab078b1 (heatsink). Rendered on the test machine, then relinted with checker head 6b5cffb,
which adds TOL-15 and LAY-11 (below). Full-size visual review against ASME Y14.5-2018 / Y14.100.

I first passed this sheet at 0/0/2. The coordinator's second look found two things that both I and the
linter had missed, so the sheet is reopened.

## Verdicts (critical/major/minor)

| Sheet | Linter (6b5cffb) | Visual | Verdict |
|---|---|---|---|
| heatsink_block (OT-1006) | 0/1/3 | 0/1/3 | FAIL |

The relint leaves the published sheets unchanged: pump_hub is 0/0/1 and spindle_shaft is 0/0/1.

## heatsink_block - FAIL

Fixed since round 17: C027 "13X slot first of field position Y 4.00 from datum B" is now ballooned (9) on the
"4" ordinate, which is the first slot's centre. The slot callout's balloon range (13-17) no longer
includes it.

Major:
1. **The datums the plan cites are not identified on the sheet (TOL-15).** Eight ballooned rows are
   measured "from datum B" or "from datum C":
   - B: balloons 6, 9, 24, 28
   - C: balloons 4, 12, 27, 29

   No datum feature symbol appears anywhere on the sheet. An ordinate "0" is not a datum, so the
   inspector is sent to a reference the print never defines. Two ways to fix it:
   - Identify the datum features: B on the -Y body face and C on the -X body face, per the plan's
     datum reference frame.
   - Have the plan state the origin as a feature the print shows.

   The DRF is still draft, so frames on it stay barred (TOL-12). A lone datum feature symbol is not a
   frame.

Minors (three, against a limit of two):
1. LAY-11: the isometric is at 1:5 on a 1:2 sheet, alone in the empty upper right. The free space would
   take it at 1:2, while the principal views crowd the left half.
2. CON-09: the ordinate values are set rotated, aligned with their extension lines.
3. LAY-04: three leaders cross dimension or extension lines.

Clearing the major and LAY-11 brings the sheet to 0/0/2.

The plan-owned note from round 17 still stands. C009's wording "X 6.00 from datum C" drops the sign.

## Linter changes

- **TOL-15 (major).** Every datum letter cited by a ballooned plan row needs a datum feature symbol on
  the sheet. The letter can come from "from datum X", from frame cells in the row, or from the row's
  datum_refs.
- **LAY-11 (minor).** A pictorial drawn below half the sheet scale is flagged when the free space around
  it would take it at the sheet scale.
