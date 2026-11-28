---
title: Architecture
description: Modules, data model and the checks that decide whether a line is ready.
---

## Modules

```text
STEP -> geometry -> routing -> inspection -> drawing -> review -> release -> Carbon -> read-back diff
```

| Module | Entry point | Output |
|---|---|---|
| geometry | `mfgr.geometry.analyze(step_path, out_dir)` | `PartGeometry`, `model.glb` |
| routing | `mfgr.routing.draft_routing(part, geo, shop, history)` | `Routing` |
| inspection | `mfgr.inspection.draft_plan(part, geo, routing)` | `InspectionPlan` |
| drawing | `mfgr.drawing.draft_drawing(part, step, geo, plan, out_dir)` | `Drawing` (SVG, PDF, DXF) |
| carbon | `mfgr.carbon.release(draft, backend)` | `ReleaseResult` |
| api / mcp | FastAPI app, MCP server | |
| web | React review UI | |

Modules exchange only the types in the canonical model, `src/mfgr/model.py`. Units are mm and minutes.

## Ready or flagged

Each operation, characteristic and drawing has a `Confidence` with `score`, `ready` and `reasons`. A line is `ready` only when:

1. every deterministic check passed (the part fits the work center envelope, an access direction exists, every dimensioned feature has a characteristic, every characteristic has an operation), and
2. the calibrated score is above the threshold measured on the testbench.

Otherwise `ready` is false and `reasons` says why, in words a reviewer can act on.

## Numbers

Times come from physics-based estimates (material removal rate, machinability, setup counts) combined with models fitted to reviewed history, with conformal prediction intervals. Dimensions and tolerances come from the B-rep and PMI, or from shop defaults that are marked as defaults. No number is written by a language model.
