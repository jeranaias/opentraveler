# Media for the README, Docs, and Site

Every screenshot and animation in this folder comes from a live run of OpenTraveler against deterministic synthetic example datasets (`bracket-kit` from `examples/hero/` + `mfgr.assembly.example`, and `mini-uav-demo` built from `build123d` primitives + `mfgr.assembly.examples_rigor`). No mock-ups, no real customer or programme data, and zero embedded EXIF/XMP/comment metadata chunks.

## UI Captures (`1440x900` Light & Dark WebP Pairs + `1024x640` GIF)

| Asset Pair / File | View Covered | Dimensions | Format | Size (Light / Dark) |
|---|---|---|---|---:|
| `part-decide-{light,dark}.webp` | Hero part review (`OT-1001`) + **To decide** cards + project switcher | `1440x900` | WebP | 151.3 KB / 107.2 KB |
| `parts-list-{light,dark}.webp` | All-projects overview & readiness dashboards (`#/`) | `1440x900` | WebP | 84.7 KB / 82.3 KB |
| `projects-switcher-{light,dark}.webp` | Global Project Switcher dropdown + active project strip (`#/?project=bracket-kit`) | `1440x900` | WebP | 84.6 KB / 80.5 KB |
| `part-routing-{light,dark}.webp` | Setup-coloured 3D part + lot timeline Gantt + operation table | `1440x900` | WebP | 136.2 KB / 96.7 KB |
| `part-drawing-{light,dark}.webp` | Generated ASME A3 2D drawing + linked inspection balloons | `1440x900` | WebP | 148.5 KB / 124.0 KB |
| `assembly-player-{light,dark}.webp` | `EX-CART-100` Step 9 in 3D StepPlayer + roll-ups + `ASM-01..13` release gates | `1440x900` | WebP | 98.9 KB / 98.6 KB |
| `assembly-collision-{light,dark}.webp` | `SYN-BOX-100` exact TriBVH `ASM-10` collision stop at 71% travel (`2.53 mm` overlap) | `1440x900` | WebP | 120.6 KB / 121.9 KB |
| `assembly-travelers-{light,dark}.webp` | `EX-CART-100` serial `SN 001` hash-bound floor traveler sign-offs | `1440x900` | WebP | 105.9 KB / 103.6 KB |
| `assembly-step-player.gif` | Animated 10-step `EX-CART-100` 3D StepPlayer walkthrough (`132` frames) | `1024x640` | GIF | 706.9 KB |

All static UI captures share the OpenTraveler + Datum family media standard: `1440x900` viewport (16:10), both Light and Dark theme renders paired via `<picture media="(prefers-color-scheme: dark)">`, WebP compression (`< 400 KB`), zero EXIF/text metadata, and unannotated real-UI framing with plain-language captions. Additional ERP release evidence (`carbon-ot1001-bill-of-process.jpg`) lives in [`../media/`](../media/README.md).
