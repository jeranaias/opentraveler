# Drawing review, round 20 (integ-1)

Drawing head ace98a9 (heatsink). Rendered on the test machine and linted with checker head 6b5cffb
(TOL-15, LAY-11). Full-size visual review against ASME Y14.5-2018 / Y14.100.

## Verdicts (critical/major/minor)

| Sheet | Linter (6b5cffb) | Visual | Verdict |
|---|---|---|---|
| heatsink_block (OT-1006) | 0/0/2 | 0/1/3 | FAIL |

## heatsink_block - FAIL

Fixed since round 19:
- **Datum B** sits on the -Y body face in the top view. The triangle is on the face line at the Y ordinate
  origin, and a leader runs to the B box.
- **Datum C** sits on the extension line of the -X body face in the front view, clear of the 80 dimension
  line, so it designates the surface, not a centre plane.
- **The isometric** is now at the sheet scale, 1:2, and fills the upper right.
- **TOL-15 and LAY-11** are clear.

Major:
1. **Balloon 4 (C009, "4X through hole first of field position X 6.00 from datum C") measures from the
   lug tip, not from datum C.** The top view's X ordinates start at the lug tip, which is 12 outside the
   -X body face. The "6" is tip to hole.
   - With datum C now identified on the body face, the sheet shows one reference while the balloon's
     characteristic names another.
   - The nominal is 6 either way only because the hole is centred in a 12 lug. A short or long lug moves
     one measurement and not the other.
   - The bottom view already ordinates X from datum C (0 at the body face, then 13 and 40), so only this
     top-view chain disagrees.

   Fix it one of two ways:
   - On the sheet: give the hole X from datum C, for example a linear 6 from the C face to the hole
     centre, and keep the lug-tip chain as reference.
   - In the plan: have C009 name the lug tip.

Minors (three, against a limit of two):
1. Bottom view: the Y ordinate "0" line ends in space, 4 inside the outline. Datum B, the -Y body face
   at -40, is not visible from below, where the base edge at -44 is the outline. The origin must be
   on a feature the view shows; otherwise reference datum B from the top view.
2. CON-09: the ordinate values are set rotated, aligned with their extension lines.
3. LAY-04: three leaders cross dimension or extension lines.

Clearing the major and minor 1 brings the sheet to 0/0/2.
