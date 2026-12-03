# Assembly build sequence, schema 3

The `sequence` file of an assembly import (`POST /api/assemblies`). Schema 3 adds how each part
moves in (ASM-10), how the builder locates it (ASM-11) and each op's method statement (ASM-12);
the interference check (ASM-09) runs on every import with meshes. A plain list of steps (or a
`{"steps": [...]}` without `schema`) still imports: the new checks are then notes, not failures.
The synthetic example cart (`python -m mfgr.assembly.example OUT`) writes a complete schema-3 file.

## Frames and units

- Millimetres and degrees throughout.
- **Product frame**: the frame the part placements (BOM / STEP / meshes) are in.
- **World frame** (the default for every direction below): the product frame turned by the op's `orientation`
  (the work as it sits on the bench at that step). +Z is up; gravity is -Z. With no `orientation`, world = product.
- Any vector may say `"frame": "product"` to use the product frame instead.
- Refs (`parts`, `by`, `held`, ...) are part numbers as in the BOM (or a BOM find name/description fragment that
  matches one line, as in v2). Fixture refs are fixture part numbers.

## Top level

```json
{
  "schema": "opentraveler.sequence/3",
  "tolerances": {
    "interference_mm": 0.2,      // ASM-09: deeper overlap than this between two solids is an interference
    "path_step_mm": 5,           // ASM-10: sweep increment along an insertion path
    "path_clearance_mm": 0.0     // ASM-10: extra clearance a moving part must keep (0 = touching is OK)
  },
  "allow_overlap": [             // optional, rare: known, intended overlaps (each becomes a reviewer decision)
    {"a": "EX-INS-101", "b": "EX-PNL-102", "reason": "the insert is modelled at its uncompressed size; it is pressed in"}
  ],
  "steps": [ ... ]
}
```

## Step (one op)

Every v2 field stays: `title` (required), `kind`, `text`, `partner`, `parts`, `qty`, `fixtures`, `held`, `mounts`,
`orientation`, `freehand`, `cure_min`, `inspection`, `callouts`, `setup_min`, `fit_min_per_part`, `fixed_min`.

New:

```json
{
  "title": "Stringers S1-S4 into the rib notches",
  "kind": "bond",
  "parts": ["S1", "S2", "S3", "S4"],
  "fixtures": ["JIG-BOARD", "JIG-SADDLES"],

  "place": {                                   // per part added in this step (keys = refs in "parts")
    "S1": {
      "approach": {"dir": [0, 0, -1], "distance_mm": 150},   // straight move INTO place: staged 150 mm above, lowered
      "locate": {
        "method": "notch",                      // required: see the list below
        "features": "3 notches in ribs R2-R4",  // what the builder looks for (plain words)
        "by": ["R2", "R3", "R4"],              // parts / fixtures that carry the feature (highlighted in the player)
        "at_mm": [[120, 0, 40], [320, 0, 40]], // optional: feature points (product frame), drawn as markers
        "text": "push down until it seats on the notch floor"  // the final action / the cue it is right
      },
      "contact": ["R2", "R3", "R4"]           // optional: parts it is meant to touch or bond to (face contact is fine anyway)
    },
    "S3": {
      "path": [[0, -400, 60], [0, -400, 0], [0, 0, 0]],      // or waypoints: offsets from the final position, mm;
                                                               // first = staging, last [0,0,0] (added if missing)
      "locate": {"method": "jig_stop", "features": "tip stop on saddle 2", "by": ["JIG-SADDLES"],
                 "text": "slide in from the tip until it touches the stop"}
    }
  },

  "method": {                                  // the method statement for this op (work instructions, player, PDF)
    "tools": ["bead gun 50 ml", "10 mm spreader", "4 spring clamps"],
    "fixture": "board + saddles 1-3, pins in",
    "locate": "stringers into rib notches, tips to the tip stop",   // summary; per-part detail comes from place.*.locate
    "hold": "spring clamp each stringer at every rib until cured",
    "bond": {"adhesive": "epoxy structural paste", "bead": "3 mm bead on each notch face",
             "open_time_min": 20, "mix": "2:1 by mass", "note": "wipe squeeze-out before it gels"},
    "cure": {"min": 240, "temp_c": 23, "note": "do not unclamp before 4 h"},
    "inspect": "each stringer fully seated: no gap at any notch (0.3 mm feeler must not enter)",
    "safety": "nitrile gloves",
    "notes": "free text"
  },

  "camera": {"from": [0, -1, 0.6], "up": [0, 0, 1]}        // optional: view direction FROM the work (builder's side),
                                                            // world frame; or {"side": "front|back|left|right|top"}
}
```

### Placement rules

- A part added in a step should have `place.<ref>.approach` (straight) **or** `place.<ref>.path` (waypoints).
  Missing: the importer uses straight down (`dir [0,0,-1]`, 1.5x the part's height) and the check says so.
- `approach.dir` is the direction the part MOVES (towards its final position). `distance_mm` is the staging distance.
- v2 `approach: {ref: [x,y,z]}` is still read: the vector is the staging offset (mm, or a fraction of the product
  size when every |value| <= 2) and the part moves straight from there to its place.
- Parts moved together (a pre-built sub-assembly lowered as one) share one path: give it on the first and
  `"with": "<ref>"` on the others.
- A part number with several BOM lines in the same step (two of the same nut, placed separately) may take a
  **list** of place specs, one per line in BOM order: `"NUT-1": [{"path": ...}, {"path": ...}]`.
  A single object applies to every line of the ref.
- A sub-assembly consumed in a step moves in as one body set along its own `place` path.

### Locating methods (`place.<ref>.locate.method`)

`slot`, `notch`, `pin`, `hole` (matched holes / fasteners), `scribe` (scribed or printed line), `mark`,
`jig_stop`, `template`, `datum_measure` (measured from a datum: give `datum` and `distance_mm` or `text`),
`mate` (fits against already-installed parts' faces; weakest, use only when the geometry leaves one position).

A part with no `locate` is flagged (ASM-11). `features` and `text` are what the work instructions print:
"Located by: 3 notches in ribs R2-R4; push down until it seats on the notch floor".

## Fixtures (`fixtures.json` items, v2 fields unchanged)

Optional new field, so a jig's locating features can be highlighted:

```json
{"part_number": "JIG-SADDLES", "kind": "fixture", "mesh": "jig_saddles.stl", "placement": [16 numbers],
 "locators": [{"name": "tip stop", "kind": "jig_stop", "at_mm": [1800, 0, 30], "for": ["S3"]}]}
```

A fixture is **active** (checked for interference and paths) in the ops that list it in `fixtures`.

## What the checks do

| code | name | rule |
|---|---|---|
| ASM-09 | interference | after every op, no two installed parts (and no part with an active fixture) overlap deeper than `interference_mm` (real meshes, signed penetration depth). Reported as "S3 and R4 overlap by 2.4 mm at op 40". Face contact (bonded faces) is fine. `allow_overlap` pairs become decisions. Parts with no mesh are listed as not checked. |
| ASM-10 | insertion path | each added part is swept from staging to place in `path_step_mm` steps against what is installed and the active fixtures. Blocked: a question "S3 can't be lowered in: it hits R4 at 60 % of the move; insert it before R4 or slide it in from the tip". The part's own `contact` parts are checked for penetration only at the final position. |
| ASM-11 | locating method | every added part names a `locate.method`. |
| ASM-12 | method statement | a `bond` op needs `method.bond` (adhesive) and `method.cure` or `cure_min`; every op with added parts needs `method.hold` or a `held`/`mounts` entry, or a locate method that holds by itself (`pin`, `hole` with fasteners). Missing items are warnings. |

## How the checks measure

Real meshes, numpy and scipy only (`mfgr.assembly.collide`). Each body's surface is sampled about
1.5 mm apart (coarser on very large bodies); a sample of one body inside another (generalized
winding number) at depth d from its surface means they overlap by at least d. An overlap thinner
than the sample spacing between two faces can be missed. A merged mesh (a set of two wheels) is
judged piece by piece.

## Meshes

The checks need a closed (watertight) mesh per part and per fixture, in the product frame (or with a placement).
Thin skins are fine if closed. Open meshes are checked as surfaces and noted as such.
