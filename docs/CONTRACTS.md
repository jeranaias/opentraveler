# Module contracts

All modules exchange only the types in `src/mfgr/model.py`. Units: mm, minutes.
Each module owns its own directory; do not edit another module's files. If you
need a model change, add an OPTIONAL field only and note it in your PR summary.

| Module | Entry point | Owner dir |
|---|---|---|
| geometry | `mfgr.geometry.analyze(step_path: str, out_dir: str) -> PartGeometry` (also writes `<out_dir>/model.glb`) | `src/mfgr/geometry/` |
| routing | `mfgr.routing.draft_routing(part: PartInput, geo: PartGeometry, shop: ShopConfig, history: list[dict] \| None = None) -> Routing` | `src/mfgr/routing/` |
| shop | `mfgr.routing.shop.demo_shop() -> ShopConfig` (fake job shop used by tests + Carbon seed) | `src/mfgr/routing/` |
| inspection | `mfgr.inspection.draft_plan(part: PartInput, geo: PartGeometry, routing: Routing) -> InspectionPlan` | `src/mfgr/inspection/` |
| drawing | `mfgr.drawing.draft_drawing(part: PartInput, step_path: str, geo: PartGeometry, plan: InspectionPlan, out_dir: str) -> Drawing` | `src/mfgr/drawing/` |
| carbon | `mfgr.carbon.base.CarbonBackend` (see file); `release(draft: Draft, backend) -> ReleaseResult` | `src/mfgr/carbon/` |
| pipeline/api/mcp | `mfgr.pipeline.run(part: PartInput, out_dir) -> Draft`; FastAPI app `mfgr.api.app:app`; MCP `mfgr.mcp.server` | `src/mfgr/pipeline.py`, `src/mfgr/api/`, `src/mfgr/mcp/` |
| web | React + Vite review UI, talks to the API only | `web/` |
| testbench | synthetic parts with ground truth, E2E harness, results gallery | `testbench/` |

## Rules for everyone
- Public Apache-2.0 repo. Only permissive dependencies (MIT, Apache-2.0, BSD, ISC, MPL-2.0). OCCT via OCP/build123d is LGPL and must stay a dynamically loaded dependency. No GPL/AGPL/NC/unlicensed code, and never copy code from Carbon (AGPL) — interface facts (table/column/route names) only.
- No customer names or customer data in the repo. No AI/assistant attribution anywhere (commits, comments, docs).
- Numbers (times, dimensions, tolerances) come from code, never from an LLM.
- Every line the system marks `ready=True` must be provably right; anything uncertain is flagged with a human-readable reason.
- Tests: `uv run pytest -q [file]` locally; CI runs the full suite on GitHub-hosted runners. See CONTRIBUTING.md.
