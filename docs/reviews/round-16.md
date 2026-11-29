# Drawing review, round 16 (integ-1)

Drawing head f907ab1 on drawing/integ1, rebased on integ-1 a1721cd (new plan wording). Rendered on the test machine
with the head's own linter, then re-linted with my rules from this round. Full-size visual review against ASME Y14.5-2018 / Y14.100.

## Verdicts (critical/major/minor)

| Sheet | Linter at f907ab1 | Linter with this round's rules | Visual | Verdict |
|---|---|---|---|---|
| spindle_shaft (OT-1004) | 0/0/1 | 0/0/1 | 0/0/2 | **PASS** |
| pump_hub (OT-1007) | 0/0/1 | 0/1/1 | 0/1/1 | FAIL |
| robot_elbow_bracket (OT-1001) | 0/0/2 | 0/2/2 | 0/1/3 | FAIL |

## spindle_shaft - PASS

Unchanged from round 15. Minors:
1. The 18-19 journal callout sits at the lower left, with a long leader crossing the 38 and 312 dimensions.
2. Leader crossings (LAY-04).

## pump_hub - FAIL

Under the new plan wording, the 2X M10 and the keyway rows are confirmed, so they now print frames:
- 2X M10: ⌖ Ø0.5 | A | B with the Ø95 PCD boxed;
- keyway: ⌖ 0.3 | A | B.

The draft review notes are gone.

Major:
1. **The 30° that clocks the 2X M10 is a plain angle.** With the pattern under position on a basic
   PCD, its angular location must be basic too. As it stands, the general angle tolerance (±0.5°) and the position
   zone both control the same holes. Box the 30°. Note that |A|B leaves rotation free; if the clocking matters
   (relative to the keyway or the 6X Ø11), it needs a clocking datum. That is plan-owned. TOL-14 (new)
   catches this.

Minor: leader crossings (LAY-04).

## robot_elbow_bracket - FAIL

Major:
1. **Notes 10 and 11 read "2X X POCKET:" and "3X X POCKET:".** The callout's size dropped out (it should
   read "2X (20.2) X (10.6) POCKET"), so the notes don't name the feature they flag. INS-08 now catches
   "nX X".

Minors:
1. The 45° for the 4X M4 sits inside the Ø47 counterbore annulus. Its arc crosses the bore outlines and
   the text lands on the part. Move it outside the boss.
2. The right end view is mostly overlapping hidden lines and adds nothing the section doesn't show. Drop it or
   reduce it to the counterbore depths.
3. Rotated text and leader crossings (CON-09, LAY-04).

The pocket outlines are reference-only "(40.7) X (26.4)", with a draft "outline tolerance to the model"
note. That is accurate for a flagged draft, but the pockets aren't defined on the print until an engineer
confirms them.

## Linter changes

- TOL-14 (major), new: a bolt-circle pattern under position on a boxed PCD, clocked by an unboxed angle.
- INS-08 extended: a note whose callout lost its size ("2X X POCKET").
