# Drawing review, round 14

Drawing head 9dbbc3f, on fix/plan-datums 104f927. `review_drawings.py` now builds hero parts through
`pipeline.part_from_meta`, so print datums reach the plan. Linter includes TOL-13 and the new INS-08.
Full-size visual review against ASME Y14.5-2018 / Y14.100 and AWS A2.4.

## Verdicts (critical/major/minor)

| Sheet | Linter | Visual | Verdict |
|---|---|---|---|
| pump_hub (OT-1007) | 0/0/1 | 0/0/2 | **PASS** - launch gate |
| spindle_shaft (OT-1004) | 0/0/1 | 0/0/1 | **PASS** - launch gate |
| welded_bracket (OT-1008) | 0/0/1 (0/5/1 with INS-08) | 0/2/3 | FAIL |

## pump_hub - PASS

- Datum B is on the extension line of the flange face (spigot side).
- The boxed 40 runs from B to the M8 axis.
- The M8 frame is ⌖ Ø0.5 A B.
- Runout 0.02 to A is on the flange face.
- Datum A is on the Ø25 H7 leader.
- The detail is lettered C.
- Note 2 has machined-angle tolerances.

The 2X M10 and the keyway print as review notes that name their callouts ("LOCATION TOLERANCE AND DATUMS
ARE A DRAFT, ENGINEER TO CONFIRM").

Minors:
1. Leader crossings (LAY-04), including the Ø70 leader drawn across the section hatching.
2. The two draft review notes are visible on a published sheet. They are accurate, but the plan should confirm those two positions.

Correction to round 13: the plan's datum B at z = 0 was right. The model's spigot sits at negative z
(overall 58 = z -4 to 54). The fault was the drawing's 44 measured from the spigot end, now fixed.

## spindle_shaft - PASS

- The keyseat frame is ⌖ 0.8 | A-B | C, with 288 boxed from datum C.
- Datum C is on the extension line of the front end face.
- Total runout 0.003 to A-B is on both journals.
- Section D-D gives 21 0/-0.2 to the far side.
- Section E-E gives 41 across flats.

Minor: leader crossings (LAY-04).

## welded_bracket - FAIL

Weld symbols are drawn correctly per AWS A2.4:
- the both-sides fillets "5 ▷ 58" and "5 ▷ 72";
- the upright-to-base fillet "6 ◺ 80" on the arrow side;
- sizes are leg sizes, matching z5/z6.

The perpendicularity 0.3 to A on the upright face, with datum A on the base underside, matches the
engineer's "upright perpendicular to base".

Majors:
1. **Notes 6 and 7 repeat the ordinates in model-axis words.** "2X THROUGH HOLE PITCH Y 26" and "2X SLOT PITCH Y 44"
   repeat the 53/27 and 62/18 ordinates (double dimensioning), and "Y" is a model axis the shop can't
   see. Drop them, or balloon the existing ordinates as the pitch requirement.
2. **Notes 8-10 size the gussets only in text.** "2X GUSSET THICKNESS 8", "LEG X 80" and "LEG Z 66" are not
   dimensioned on any view. Dimension the thickness in the end view and the two legs in SECTION A-A.

Minors:
1. The 6 ◺ 80 weld leader reaches the inside fillet by passing through the hatched section and the
   outer heel. Bring the arrow to the joint from the open side.
2. The slot callout "↧10" in a 10 mm plate should read THRU.
3. Leader crossings (LAY-04).

## Linter

INS-08 (major), new: a size or location stated in a note, or any text naming a model axis or face
("PITCH Y 26", "X -50 FACE", "FROM THE X MIN FACE"). Texts with GD&T words are left to TOL-08. On the
round-14 renders it flags welded notes 6-10, and nothing on pump hub or spindle.
