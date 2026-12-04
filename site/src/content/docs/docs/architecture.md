---
title: Architecture
description: Modules, data model, assembly rigor, and the checks that decide whether a line is ready.
---

## Modules

```text
STEP / DXF / BOM + meshes -> geometry & TriBVH -> routing & proposer -> inspection & ASM-01..13 -> drawings & travelers -> engineer review -> Carbon ERP / TDP ZIP
```

| Module | Entry point | Output |
|---|---|---|
| geometry | `mfgr.geometry.analyze(step_path, out_dir)` | `PartGeometry`, per-face `model.glb`, stock & setups |
| families | `mfgr.families` | Built-in `machined`, `routed_panel`, `printed`, `moulded_shell`, `wound_tube`, `cored_control_surface`, `buy`, `consumable` |
| routing | `mfgr.routing.draft_routing(part, geo, shop, history)` | `Routing` with conformal P10–P90 intervals |
| inspection | `mfgr.inspection.draft_plan(part, geo, routing)` | `InspectionPlan` bound by `Measure` |
| drawing | `mfgr.drawing.draft_drawing(...)` + native engines | Part SVG/PDF/DXF plus harnesses, nests, tooling, shells, GAs, broken views |
| assembly | `mfgr.assembly` (`bvh`, `collide`, `feasibility`, `propose`, `dfa`, `docs`) | `ASM-01..13` gates, shared-path StepPlayer scenes, DFA, booklets, kits, serial travelers |
| carbon | `mfgr.carbon.release(draft, backend)` | `ReleaseResult` with read-back diff verification |
| api / projects / mcp | FastAPI app, project overview & TDP ZIP, MCP server | REST API, append-only SQLite audit log, MCP tools |
| web | React + Three.js review UI | Multi-project switcher, part review, 3D StepPlayer, Compare, Releases, Shop |

Modules exchange typed models defined in `src/mfgr/model.py` and `src/mfgr/assembly/model.py`. Internal units are mm and minutes; exports support inward-rounded inch conversion (`?units=in`).

## Ready or flagged

Each operation, characteristic, drawing and assembly gate carries a deterministic check status and actionable reasons:

1. **Part drafts:** every deterministic check passes (envelope fit, access direction, feature coverage, ballooned drawing lint) and the calibrated score clears the threshold. Otherwise `ready` is `false` with a concrete reason for the reviewer.
2. **Assemblies:** blocking gates `ASM-01..13` verify BOM accounting, gravity support (`ASM-08`), exact triangle-BVH clearance (`ASM-09`), swept ease-out insertion paths shared with the 3D StepPlayer (`ASM-10`), locating datums (`ASM-11`), method statements (`ASM-12`), and strict current-state swept-path & topological axial-threading feasibility (`ASM-13`). See [Assembly rigor](/opentraveler/docs/assembly-rigor/) and [Assembly feasibility (ASM-13)](/opentraveler/docs/assembly-feasibility/).

## Numbers

Times come from physics-based estimates (material removal rate, machinability, setup counts) combined with models fitted to reviewed shop history, with conformal prediction intervals (`mapie`). Dimensions, tolerances, mass/CG roll-ups and TriBVH collisions are calculated directly from CAD geometry and BOMs.
