# Assembly rigor by default

An assembly cannot be released in OpenTraveler unless a person can really build it on the floor, step by step: nothing floating under gravity, nothing passing through a solid, every part with a clear insertion path, a known way to locate it, and a complete method statement.

**Positioning:** OpenTraveler is the rulebook and the record. Rigour lives in the tool — in the geometry checks, release gates, audit log, and printed shop-floor packets — not in whoever drafted the plan. The exact same gates apply whether the routing was written by a manufacturing engineer, proposed by the built-in deterministic proposer, or drafted by an optional AI agent.

---

## Release gates (ASM-08..ASM-13)

Every assembly import with meshes runs the physical and shop-floor rigor gates alongside the BOM accounting checks (`ASM-01..07`). By default, **ASM-08 through ASM-13 are blocking for approval and release**:

| Gate | Name | What it checks |
|---|---|---|
| **ASM-08** | Support under gravity | Every added part touches already-installed structure or an active fixture that holds it against gravity in the op's orientation, and the work rests on a fixture or build surface after every op. |
| **ASM-09** | Solid interference | No two installed solids (or solid and active fixture) overlap deeper than `interference_mm` (default `0.2 mm`) on the real meshes. Face contact is fine; volume overlap is blocked unless explicitly listed in `allow_overlap`. |
| **ASM-10** | Insertion path | Every added part is swept along its insertion path (or straight down when none is given) in `path_step_mm` increments against installed parts and active fixtures. Blocked paths stop at the collision point. |
| **ASM-11** | Locating method | Every added part names how the builder knows where it seats (`slot`, `notch`, `pin`, `hole`, `scribe`, `mark`, `jig_stop`, `template`, `datum_measure`, or `mate`). |
| **ASM-12** | Method statement | Ops adding parts state how parts are held until fixed (unless self-held by pins/holes/mounts), and `bond` ops state adhesive and cure time/temperature. |
| **ASM-13** | Physical feasibility & threading | Sweeps every moving part against all currently placed solids (including `allow_overlap` target mates outside their seating engagement zone), rejects degenerate/trapped-cavity spawns, and verifies unobstructed axial threading for enclosing rings, collars, and shells ([docs/ASSEMBLY_FEASIBILITY.md](ASSEMBLY_FEASIBILITY.md)). |

### Shop overrides per process pack

A shop may configure any gate in `ASM-08..ASM-13` to `"warn"` instead of `"block"` for a given process pack in `ShopConfig.assembly_gates`:

```json
{
  "assembly_gates": [
    {
      "process_pack": "flat_cut_composite",
      "gates": { "ASM-12": "warn" },
      "hand_envelope_mm": [70, 50, 80],
      "tool_diameter_mm": 22,
      "tool_reach_mm": 120
    }
  ]
}
```

Unlisted gates remain `"block"`. BOM accounting checks (`ASM-01..03`) cannot be downgraded or waived.

### Named, audited waivers

When a blocking rigor gate (`ASM-08..ASM-13`) must be waived for a specific op or assembly:

- An approver records the waiver (`POST /assemblies/{id}/waivers`) with a **named person** (generic names such as `system`, `auto`, `bot`, or `agent` are refused) and a **written reason**.
- Every waiver (and revocation) is written to the immutable assembly audit log and included in the signed approval hash.
- Active waivers print prominently on both the **work-instruction booklet** (HTML/PDF) and the **serial traveler** (HTML/PDF) on the cover summary and on the specific step they apply to.
- The **release summary** (`release_summary` on the assembly view and release record) lists gates passed, gates warned, active waivers, and who waived each gate.

---

## Deterministic proposer (no AI)

When an assembly with meshes is imported without a build sequence (or when an engineer runs `POST /assemblies/{id}/propose`), the built-in deterministic proposer (`mfgr.assembly.propose`) builds a complete candidate plan from geometry alone:

1. **Contact graph (`GET /assemblies/{id}/contacts`):** mesh proximity identifies what *touches* what, while opposing interior face normals under the op's gravity vector separate *touches* from *rests on*.
2. **Sequence search:** builds up from the base fixture/surface — mounts and hard points first, internal parts before closing panels/ribs, heavy bought items late, finish last — trying orientation flips (both initial inverted builds and mid-build flips) whenever remaining parts would be unsupported under gravity.
3. **Insertion direction search:** per part, sweeps candidate straight directions (straight down, mating-face normals, coaxial hole/bore axes, main axes, diagonals) and keeps the shortest clear path; falls back to 2-waypoint and 3-waypoint path search when overhangs block straight insertion.
4. **Geometric locator detection:** pairs coaxial holes and pins/bores, 3-sided open notches, closed slots/tabs, multi-face fixture stops, and mating corners. Single unconstrained flat faces return no locator rather than fabricating one.
5. **Hand and tool access check:** sweeps a configurable cylinder (tool shaft) and box (hand clearance) envelope along clear rays to every fastener and bond joint.

**Human confirmation:** everything the proposer guesses (sequence, orientation flips, insertion paths, locators, and method statements) is stored as a `Suggestion` with `status: "suggested"` and badged in the UI and step player. Approval stays blocked until a person confirms or rejects every suggestion (or edits the op directly).

---

## Design-for-assembly (DFA) report

Every assembly exposes a deterministic DFA report (`GET /assemblies/{id}/dfa`, printable HTML/PDF under `/outputs/dfa.html` and `/outputs/dfa.pdf`, and the **DFA** tab in the review UI) grouping findings into five categories:

- **Overlaps** (`ASM-09`)
- **Blocked paths** (`ASM-10`)
- **No tool / hand access** (`ACCESS`)
- **No locator** (`ASM-11`)
- **Needs hold / fixture** (`ASM-08` / `ASM-12` / unfixtured bond ops)

Each finding suggests concrete design or routing fixes — including a **scribe/engrave line on the cut file** (no added cost for routed parts), a **notch**, a **pin hole**, a **tab and slot**, a **placement template (flat-cut jig)**, a **clearance/access cutout**, or a **re-sequence**.

Findings export individually (`GET /assemblies/{id}/dfa/change-requests/{finding_id}`) or as a bundle (`GET /assemblies/{id}/dfa/change-requests` and `/outputs/dfa-change-requests.json`) in `opentraveler.change_request/1` JSON format ready to import into issue trackers such as Datum.

---

## Shop-floor visuals, work instructions, and travelers

- **Collision-on 3D step player:** animates every part along its real insertion path, stops blocked parts red at the point of collision, highlights locating features and mating parts, places the camera on the builder's side, and displays the active orientation and any step waivers.
- **Work instructions (HTML & PDF):** one page per op with a rendered still from the builder's view in the op's orientation, method statement (tools, fixture, locate, hold, bond, cure, inspect, safety), active waivers, and the per-op kit list with stores pick locations.
- **Serial travelers (HTML & PDF):** one traveler per serial tied to the signed approval hash, with sequential op sign-offs, measured inspection limits, NCR tracking, active waivers, and **actual time (`actual_min`)** recorded alongside planned minutes.

---

## Synthetic verification suite

Four self-contained synthetic assemblies (`mfgr.assembly.examples_rigor`, `SYN-*` part numbers) exercise every gate, the deterministic proposer, the DFA report, and golden outputs (`tests/test_assembly_rigor.py`, `tests/golden/assembly/dfa_report.json`, `tests/golden/assembly/work_instructions_rigor.json`):

1. **Slotted-rib box (`SYN-BOX-100`):** stringer lowered into open notches before the closing rib vs blocked when the closing rib goes in early.
2. **Sheet-metal enclosure (`SYN-ENC-200`):** captive clinch nutplates and internal screws fastened with open-top access vs blocked when the lid closes first.
3. **Harness through grommets (`SYN-HRN-300`):** cylindrical cable bundle threading coaxially through two bulkhead grommets vs blocked straight-down drop.
4. **Inverted build with flip (`SYN-INV-400`):** frame built upside-down on a padded board and turned upright onto the shop floor vs unsupported upright assembly.
