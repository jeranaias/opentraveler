# Drawing review, round 21 (integ-1)

Drawing head b8291b6 (heatsink). Rendered on the test machine and linted with checker head 6b5cffb.
Full-size visual review against ASME Y14.5-2018 / Y14.100.

## Verdicts (critical/major/minor)

| Sheet | Linter (6b5cffb) | Visual | Verdict |
|---|---|---|---|
| heatsink_block (OT-1006) | 0/0/2 | 0/0/2 | **PASS** |

## heatsink_block - PASS

Fixed since round 20:
- **C009 (balloon 11)** is now a linear 6 from the extension line of datum C, the -X body face, to the
  lug-hole centreline. It is chained with C026's 40 (balloon 12), also from C. Per the coordinator's
  ruling, the plan's "6 outside datum C" is unchanged.
- **The lug-tip chain is reference only.** The (6) and (52) are in parentheses with no balloon.
- **Bottom-view Y "0":** the zero now leaves the visible -X outline edge at the level of datum B. B is a
  plane, identified in the top view and seen edge-on here, so the origin is defined. The 20, 40 and (60)
  read from it consistently.

I checked every balloon against its plan row (1-35), and each sits on the dimension or callout that
states its value. Each location row ballooned "from datum B" or "from datum C" sits on a chain that
starts at that datum.

Minors:
1. CON-09: the ordinate values are set rotated, aligned with their extension lines.
2. LAY-04: three leaders cross dimension or extension lines.
