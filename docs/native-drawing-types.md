# Native drawing types: wire harnesses, nest layouts, general arrangements and view scaling

OpenTraveler's part pipeline (`mfgr.drawing.draft_drawing`) and exploded assembly pipeline
(`mfgr.assembly.drawing.assembly_sheet`) cover made parts and step-by-step sub-assemblies.
Four additional native capabilities extend the drawing engine onto the same `Sheet`, border,
title-block and SVG/PDF/DXF exporters:

1. **Wire harness drawings (ASME Y14.44)** — `mfgr.harness`
2. **Manufacturing nest layouts (own document type)** — `mfgr.drawing.nest`
3. **Multi-view dimensioned General Arrangements** — `mfgr.assembly.ga` (re-exported from `mfgr.assembly.drawing`)
4. **View-scale rule (>= 40% sheet width), automatic sheet/scale choice and broken views** — `mfgr.drawing.scale`

All examples in the repository (`EX-HRN-504`, `EX-NEST-101`, `EX-PLAT-700`, `EX-TIE-701`) are
synthetic and deterministic, with golden JSON snapshots under `tests/golden/`.

---

## 1. View-scale rule, auto sheet/scale selection and broken views (`mfgr.drawing.scale`)

Every scaled engineering view uses ISO 5455 preferred scales (`20:1` .. `1:200`) on ISO A-series
sheets (`A4`, `A3`, `A2`, `A1`, `A0`) via `choose_sheet_and_scale(...)`:

- **40% view-width rule (`MIN_VIEW_WIDTH_SHARE = 0.40`):** the widest principal (non-pictorial)
  view must span at least 40% of the printed sheet width while all views, annotation bands and
  the title block remain inside the frame.
- **Automatic sheet sizing:** small parts move down to `A4` instead of floating in the middle of
  an `A3` sheet; large assemblies or sheets step up to `A2` or `A1` rather than shrinking to an
  illegible scale.
- **Broken views for long slender parts (ASME Y14.3 / ISO 128-34):** when a part's aspect ratio
  exceeds `DEFAULT_BREAK_ASPECT` (8:1) and unbroken scaling would leave the cross-section below
  12 mm on the sheet, `choose_sheet_and_scale(..., allow_break=True)` plans a conventional break:
  - `detect_break_spans(view, ...)` finds uniform-cross-section spans clear of end holes, steps
    and features.
  - `apply_broken_view(view, spec, scale)` clips and shifts geometry across the break gap while
    keeping true unbroken coordinates for overall dimensions.
  - `draw_break_symbols(sheet, bv)` draws zigzag break lines for prismatic bars/extrusions or
    conventional S-curve cylindrical breaks for shafts and rods.
  - `broken_part_sheet(spec, shop)` renders a complete broken-view sheet (`EX-TIE-701`,
    1500 x 32 x 24 mm tie bar drawn at `1:1` on `A3` spanning 52% of sheet width with true
    underlined `1500` overall length).
- **Drawing linter (`LAY-13`) and watermark exclusion:**
  - `largest_view_width_share(sm)` and `rule_lay13_view_width(ctx)` in `mfgr.drawing_lint.rules`
    enforce the 40% view-width rule whenever `Config(view_width_share_min=0.40)` is enabled.
  - Watermark elements (`<text class="watermark">`) emitted by `write_svg(..., watermark="DRAFT")`
    are ignored by `mfgr.drawing_lint.svgsheet` so draft-watermarked sheets pass `LAY-02`/`LAY-03`
    cleanly without a separate unwatermarked pass.

---

## 2. Wire harness drawings per ASME Y14.44 (`mfgr.harness`)

### Data model (`mfgr.harness.model`)

`HarnessSpec` models electrical connectivity and physical formboard geometry declaratively
(JSON load/save via `load_harness` / `save_harness`):

| Type | Captures |
|---|---|
| `Domain` | Electrical isolation domain, nominal voltage, return topology, minimum separation (`mm`) and mutually segregated domains |
| `Connector` / `Pin` | RefDes (`J1`, `P2`), part number, MPN, family, gender (`plug`/`receptacle`), polarisation `key_code`, cavity count, backshell, contacts, seals/plugs, formboard tip `(x, y)` |
| `Splice` | Inline/butt/ring/ultrasonic/solder-sleeve splice RefDes (`SP1`), part number, bundle, formboard `(x, y)` |
| `Wire` | Wire ID (`W01`), `from_ref:from_pin`, `to_ref:to_pin`, gauge (AWG or mm2), IEC 60757 colour, specification (`M22759/32`, `M27500`, etc.), length (`mm`), shielding/twisted group, bundle, signal |
| `Bundle` / `BundleBranch` / `ClampPoint` | Physical harness trunks and breakout legs (`points_xy`, branch lengths, diameter, sleeving protection), P-clamp/tie/grommet points (`station_mm`, hardware PN) and optional 3D routing polylines |
| `ExclusionZone` | Keep-out rectangles (`rect_xy`) that no bundle may cross |

`harness_bom(spec)` rolls up connectors, backshells, contacts, seals/plugs, splices, bulk wire by
`(part_number, gauge, colour)` in metres with waste allowance, sleeving and clamps into sequential
find numbers. `estimate_mass_kg(spec)` estimates total harness mass for assembly roll-ups.

### Three-sheet drawing package (`mfgr.harness.drawing`)

```python
from mfgr.harness import write_harness_drawings
from mfgr.harness.example import example_harness
from mfgr.routing.shop import demo_shop

res, paths = write_harness_drawings(example_harness(), "out/harness", shop=demo_shop())
```

- **Sheet 1 — Wiring Diagram & Pin-Out Tables (`NTS`):** ASME Y14.44 / IEEE 315 connector shells
  with mating chevrons, key codes, cavity plugs, inline splice symbols, dashed shield loops with
  drain ties, collision-checked orthogonal Manhattan wire routing, per-connector pin-out tables,
  and an electrical isolation domain table.
- **Sheet 2 — Formboard Assembly View (ISO 5455 scale, >= 40% sheet width):** True-scale 2D
  harness tree with double-wall sleeving outlines, branch length dimensions, clamp/tie/grommet
  symbols and station callouts, BOM find-number balloons, keep-out zones and ASME Y14.44 notes.
- **Sheet 3 — Wire List & Harness BOM (`NTS`):** Full From-To run schedule (`WIRE`, `FROM`, `TO`,
  `GAUGE`, `COLOUR`, `SPECIFICATION`, `LENGTH`, `SHIELD`, `BUNDLE`, `DOMAIN`, `SIGNAL`), rolled-up
  Harness BOM, and harness summary with automated check status.

### Automated checks (`HAR-01..HAR-06`, `mfgr.harness.checks`)

| Rule | Severity | Checks |
|---|---|---|
| `HAR-01` | major | Zero wire-label or text collisions on rendered harness sheets |
| `HAR-02` | critical | Every wire endpoint resolves to a declared connector pin or splice; no double-terminated pins; every splice joins >= 2 wires; every component rolls up into the BOM |
| `HAR-03` | critical | Non-mating connectors of the same family carry distinct polarisation `key_code`s |
| `HAR-04` | critical | Segregated domain bundles maintain `>= min_separation_mm` and zero branches intersect any `ExclusionZone` |
| `HAR-05` | major | Every wire has positive length, valid gauge, colour and wire specification |
| `HAR-06` | minor | Positive estimated mass; optional agreement against a parent assembly mass budget |

---

## 3. Manufacturing nest layouts (`mfgr.drawing.nest`)

Manufacturing nest layouts are modelled as their own document type (`NestDocument`,
`doc_type="nest_layout"`), kept strictly separate from single-part `Drawing` records.

### Input & multi-layer DXF round-trip

`NestInput` accepts either programmatic `NestPart` polygons or a master DXF (`load_nest_dxf` /
`write_nest_dxf`) using standard layers:

- `SHEET` — nominal stock outline (`L x W`)
- `CUT` — closed cut contours (automatically separated into outer part profiles and interior holes)
- `DRILL` — pilot/drill hole circles or points (attached to their containing part)
- `SCRIBE` — etch/bend reference lines
- `USED` — used-length boundary separating nested area from salvageable remnant
- `LABELS` — nest codes (`P01`, `P02`, ...) mapped to released part numbers and revisions via `part_map`

```python
from mfgr.drawing.nest import write_nest_layout
from mfgr.drawing.nest_example import example_nest
from mfgr.routing.shop import demo_shop

res, paths = write_nest_layout(example_nest(), "out/nest", shop=demo_shop())
```

The rendered sheet auto-selects an ISO sheet and ISO 5455 scale meeting the >= 40% sheet-width
rule and includes: stock outline and margin, used-length divider and offcut/remnant callout,
overall stock `L x W` and `USED` dimensions, part outlines with collision-checked interior tags
and cut-order badges (`P01 [#1]`), rapid-traverse cut-order path, a **Nest Utilisation & Cut Data**
table (gross %, used-zone %, remnant, min gap, total cut length), and a **Nested Parts Index & Cut
Order** table mapping each code to its released part number and revision.

### Automated checks (`NST-01..NST-05`)

| Rule | Severity | Checks |
|---|---|---|
| `NST-01` | critical | All cut contours lie inside the stock margin (`[margin, L - margin] x [margin, W - margin]`) |
| `NST-02` | critical | Minimum part-to-part clearance is at least `kerf_mm` (router bit / beam diameter) |
| `NST-03` | major | Every nested part code maps to a released part number and revision |
| `NST-04` | major | Zero part ID label bounding boxes overlap contours or each other |
| `NST-05` | major | Cut order is sequential `1..N` and cuts drills, scribes and interior cutouts before their parent outer profile |

---

## 4. Multi-view dimensioned General Arrangement (`mfgr.assembly.ga`)

`general_arrangement_sheet` (and `write_general_arrangement`, re-exported from
`mfgr.assembly.drawing`) renders an exact-scale third-angle General Arrangement from an
`AssemblyDraft` and its part meshes:

```python
from mfgr.assembly.ga import example_ga_platform, write_general_arrangement

draft, meshes, shop = example_ga_platform()
res, paths = write_general_arrangement(draft, meshes, "out/ga", shop=shop)
```

- **Third-angle 3-view + isometric:** orthographic z-buffer hidden-edge projection of Side/Front
  elevation, Top/Plan view directly above Front (exact X alignment, passes `CON-02`), End view
  horizontally aligned with Front (exact Z alignment), plus a shaded Isometric pictorial in the
  upper-right quadrant.
- **Scale & sheet selection:** chooses an ISO sheet (`A3`/`A2`/`A1`) and ISO 5455 scale obeying
  the >= 40% sheet-width rule.
- **Dimensions, datums and CG:** overall envelope dimensions (`L`, `W`, `H`), datum lines
  (`STA 0`, `CL`, `GROUND LINE`, or custom `DatumLine`s), quartered CG symbol from
  `draft.rollup["mass"]["cg_mm"]`, optional `ReferencePoint` and `GaCallout` annotations, and a
  **Principal Data** table directly above the title block.
- **Related assembly pipeline helpers:**
  - `mfgr.assembly.drawing.assembly_sheets(...)`: automatically paginates assembly Parts Lists
    onto continuation sheets when the row count exceeds the A2 vertical column capacity.
  - `mfgr.assembly.mesh.read_step_solids(...)` / `meshes_from_step_compound(...)`: tessellates
    multi-body STEP compounds directly into `Mesh` objects matched against a component manifest.
