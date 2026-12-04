# Assembly feasibility & topological threading (ASM-13)

`ASM-13` (`mfgr.assembly.feasibility`) is the 13th assembly release gate. It blocks approval by default whenever a step's motion is physically unbuildable on the real meshes — catching topological traps, sealed-cavity spawns, degenerate teleports, and target-mate pass-throughs that local interference (`ASM-09`) and basic insertion paths (`ASM-10`) do not reject on their own.

---

## Why ASM-13 exists alongside ASM-09 and ASM-10

| Gate | Scope | What it intentionally leaves to ASM-13 |
|---|---|---|
| **ASM-09** (`mfgr.assembly.collide`) | Seated static interference after every op | Only checks final seated positions; does not judge how parts arrive. |
| **ASM-10** (`mfgr.assembly.collide`) | Swept insertion path against installed solids and active fixtures | Skips declared `allow_overlap` pairs along the entire sweep, skips zero-length moves, and does not check whether a staging point is reachable from outside or whether an enclosing ring was threaded from an unobstructed end. |
| **ASM-13** (`mfgr.assembly.feasibility`) | Full physical buildability against current-state solids | Sweeps every moving part against **all** currently placed solids and active fixtures (including target mates and `allow_overlap` pairs outside their final seating engagement zone), rejects degenerate/trapped spawns, and enforces axial topological threading for enclosing rings, collars, and shells. |

---

## Finding kinds

`mfgr.assembly.feasibility.analyse` returns a `FeasibilityReport` (cached on disk by `feasibility_key` and evaluated in a worker task) containing zero or more `FeasibilityFinding` records:

1. **`path_through_solid` (strict current-state swept path):**
   Sweeps every station along the canonical StepPlayer path (`collide._stations`) — including thin-wall bisection checks — against **all** currently placed parts and active fixtures (`fixtures` minus `fixtures_after_insert`). Pairs declared in `allow_overlap` are **never** ignored in transit: they receive a bounded tolerance margin only inside their final seating engagement zone near `[0, 0, 0]` (e.g., boss press-fit seating, locator pin engagement <= 12 mm, or faceted curved cradle contact <= 1.5 mm). Approaching a target mate from the wrong side so the moving part sweeps straight through it fails `ASM-13` even when `ASM-10` skips the pair.
2. **`threading_blocked` (topological enclosure & axial threading):**
   Detects when a moving body encloses an already-placed body (`moving_encloses_placed`, e.g., a closed collar ring around a shaft rod) or an already-placed body encloses the moving body (`placed_encloses_moving`, e.g., an internal component inside a tube or housing).
   - **Cross-section enclosure detection:** slices the axial overlap span across cardinal axes plus the inner body's major PCA axis and casts `360` radial rays (`1°` resolution) from interior points strictly inside the inner solid and outside the outer solid.
   - **Closed loops (`360/360` rays blocked):** the moving body must arrive axially (`|dot(arrival_dir, axis)| >= 0.85`, allowing a final `<= 5 mm` micro-seating step after a long straight approach) starting completely beyond an unobstructed end of the enclosed span, with an unobstructed axial sweep to `[0, 0, 0]`. Spawning a closed ring mid-shaft between two end caps fails `threading_blocked` even though the short local slide hits nothing.
   - **Near-closed hairline-slit rings (`>= 345/360` rays blocked with slit clearance `<= 2.5 mm` above the inner transverse thickness):** valid only if the part threads axially from an unobstructed end **or** enters cleanly along a single straight move directly aligned with the slit opening. Multi-segment doglegs on a capped spine fail `threading_blocked`.
   - **Open-profile parts & split halves:** wide open-bottom U-rings and split half-rings fall well below the enclosure threshold and pass when their swept path is collision-free.
   - **Open-hatch internal doglegs (`placed_encloses_moving`):** a small internal component starting completely outside a hollow enclosing shell's AABB and entering through an open access hatch along a verified collision-free multi-segment path (`>= 3` waypoints) passes `ASM-13`.
3. **`trapped_staging` (staging-cavity reachability):**
   Checks whether a part's starting staging offset lies inside the assembly AABB with no collision-free straight escape path to outside the assembly along the reverse arrival direction, 6 cardinal axes, or 8 octant diagonals. Parts spawned inside a sealed 6-wall box fail `trapped_staging`.
4. **`degenerate_path` (zero-move teleports):**
   Flags rigid-body parts whose total insertion path length is shorter than `min_path_mm` (default `5.0 mm`, configurable via `tolerances.min_path_mm`) unless explicitly marked `formed_in_place`.

---

## Formed-in-place wraps and wet lay-ups (`formed_in_place`)

Flexible wrap sleeves, folded sheet wraps, and wet-laid composite plies are shaped around or inside already-placed tooling/structure rather than translated as rigid bodies. Declare them in `opentraveler.sequence/3` either on the step, on the per-part `place` entry, or as `"formed_in_place"` in `AsmItem.tags`:

```json
{
  "title": "Wrap outer sleeve over internal core",
  "kind": "bond",
  "parts": ["WRAP"],
  "formed_in_place": ["WRAP"],
  "place": {
    "WRAP": {
      "path": [[0, 0, 0], [0, 0, 0]],
      "formed_in_place": true,
      "locate": { "method": "mark", "features": "alignment witness line" }
    }
  },
  "method": { "hold": "vacuum bag until cured" }
}
```

Rules for `formed_in_place`:
- Exempts the part from `degenerate_path` and rigid-body transit sweeps.
- Allows wrapping around an internal core (`moving_encloses_placed`) or laying flexible plies inside an enclosing shell (`placed_encloses_moving`).
- **Still blocks protruding through-solid traps:** if an already-placed rigid rod or beam protrudes more than `5.0 mm` past **both** ends of a `formed_in_place` body along the enclosed axis, `ASM-13` still flags `threading_blocked` (install the wrap before sliding the through-rod in).

---

## Shop policy, questions, and audited waivers

- **Blocking by default:** `ASM-13` is part of `ASSEMBLY_GATES` (`ASM-08`–`ASM-13`) and blocks approval and release unless resolved or waived.
- **Actionable questions:** each finding raises a `feasibility_blocked` question (`op:<seq>:<line_id>`) on the **To decide** tab. Engineers can re-sequence the part to an earlier op, update its waypoints with **Edit Path Waypoints** (`PUT /assemblies/{id}/ops/{seq}/path`), or record a named, reasoned waiver (`POST /assemblies/{id}/waivers`, `>= 20` characters, generic names refused).
- **Per-pack policy:** a shop may override `"ASM-13": "warn"` for a specific process pack in `ShopConfig.assembly_gates`; unlisted gates remain `"block"`.

---

## Synthetic verification suite (`tests/test_assembly_feasibility.py`)

`tests/test_assembly_feasibility.py` verifies `ASM-13` exclusively on self-contained synthetic geometry:

| Synthetic test case | Expected verdict |
|---|---|
| Closed collar ring sliding axially onto an unobstructed rod end | **PASS** |
| Closed collar ring dropped straight down through the rod | **FAIL** (`path_through_solid`, `threading_blocked`) |
| Closed collar ring on a double-capped rod (axial through cap OR mid-rod spawn) | **FAIL** (`threading_blocked`) |
| Closed collar ring on a single-capped rod (capped end vs open end) | **FAIL** from cap / **PASS** from open end |
| Open-bottom U-ring drop and lateral split half-rings over a double-capped rod | **PASS** |
| Near-closed `355°` hairline-slit collar using a mid-spine dogleg on a capped spine | **FAIL** (`threading_blocked`) |
| Bracket sweeping through its own `allow_overlap` target mate plate from below vs lowering from above | **FAIL** (`path_through_solid`) / **PASS** |
| Internal block staged inside a sealed 6-wall enclosure | **FAIL** (`trapped_staging`) |
| `formed_in_place` wrap sleeve around an internal core vs over a protruding through-rod | **PASS** / **FAIL** (`threading_blocked`) |
| `formed_in_place` via `AsmItem.tags` and internal liner inside an outer tube | **PASS** |
| Small sensor entering a hollow enclosure through an open top hatch via a collision-free dogleg | **PASS** |
| `allow_overlap` curved cradle fixture seating engagement vs pushing through from below | **PASS** / **FAIL** (`path_through_solid`) |

See [Assembly rigor](ASSEMBLY_RIGOR.md) for the full `ASM-01..13` gate table and [Assembly sequence schema](assembly-sequence.md) for the sequence file format.
