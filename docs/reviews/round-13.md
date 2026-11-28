# Drawing review, round 13

Drawing head 87920d8, on the accuracy head f772568 with print datums. Full-size visual review against
ASME Y14.5-2018 / Y14.100. Publish gate: pump hub and spindle.

## Harness gap found first

`scripts/review_drawings.py` built the PartInput without the meta notes. The plan reads the print datums
("Datum B = flange face, spigot side") from `part.notes`, so the first render fell back to the draft
datums, and the pump hub printed five position notes as text (5 TOL-08 findings). These verdicts come from a re-render with
`notes=meta.get("notes") or []` passed through, patched in the run directory only. The drawing agent owns the fix on
its branch.

## Verdicts (critical/major/minor)

| Sheet | Linter | Visual | Verdict |
|---|---|---|---|
| pump_hub (OT-1007) | 0/0/1 | 0/1/2 | FAIL |
| spindle_shaft (OT-1004) | 0/0/1 (0/1/1 with TOL-13) | 0/1/1 | FAIL |

## pump_hub

- **Major. The 44 BASIC does not start at datum B.** The datum B symbol stands on the extension line of the
  flange face on the spigot side, the face the print names. The M8 frame cites A and B, but the boxed 44 runs from the spigot
  end face, 4 mm to the left. Measured on the sheet, the M8 hole is 44 from the spigot end and 40 from the
  flange face. The plan resolved datum B to z = 0 (F015), which is the spigot end, not the flange face,
  so the symbol and the plan disagree. Fix the plan's resolution of "flange face, spigot side" to the
  z = 4 face, then dimension the hole 40 BASIC from B. This is plan-owned; the drawing just has to keep the basic's
  origin on the datum face it cites.
- Minor: the view identifier "DETAIL B" reuses the datum letter B. Use a letter that is not a datum letter.
- Minor (linter LAY-04): 4 leader crossings.

Checked and fine:
- Runout 0.02 to A on the flange face.
- Datum A on the Ø25 H7 leader.
- M8 position Ø0.5 A B.
- The 2X M10 and keyway are review notes that name their callouts.
- Note 2 now has machined-angle tolerances.

## spindle_shaft

- **Major. The keyseat frame `⌖ 0.8 | A | B | C` splits the common datum.** A and B are the two journals,
  and the runout frames use them as the common axis A-B. Citing B as a secondary datum after A asks for a
  second axis coaxial with the first, so the reference frame is undefined. Use `⌖ 0.8 | A-B | C`. The
  plan row C007 composes it as "| A | B | C", so this is plan-owned. The new linter rule TOL-13 catches it.
- Minor (linter LAY-04): 14 leader crossings.

Checked and fine:
- Datum C on the extension line of the end face that the 288 BASIC starts from.
- 288 is boxed.
- Total runout 0.003 to A-B on both journals, with A and B on the journal callouts.
- Keyseat depth 21 0/-0.2 from the far side in SECTION D-D.
- Flats 41 in SECTION E-E.
- Machined angles are in note 2.

## Linter

TOL-13 (major), new: a frame cites, as separate datums, two letters that the sheet uses elsewhere as a
common datum.
