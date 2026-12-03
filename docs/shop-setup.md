# Shop setup: your work centers, rates, materials and history

The demo shop (`mfgr.routing.shop.demo_shop`) is a fictional shop. Every time it drafts is a starting prior until you replace it with your own machines and correct it with your own job history. That takes two spreadsheets and one export from your ERP.

## 1. Work centers: `work_centers.csv`

One row per machine or bench. Header names are case-insensitive. Columns:

| Column | Required | Meaning |
|---|---|---|
| `id` | yes | Your code for the machine (`VF2`, `MAZAK-1`). Use the same code your ERP uses, so actuals join. |
| `name` | yes | Human name. |
| `kind` | yes | One of `saw, mill_3ax, mill_5ax, lathe, laser, brake, weld, deburr, finish, inspect, cmm, pack, outside`. |
| `process_id` | yes | The process (`MILL`, `TURN`). Every work center of one process must be the same kind. |
| `process_name` | no | Defaults to `process_id`. |
| `env_x_in`, `env_y_in`, `env_z_in` | yes, or the mm form | Work envelope in **inches** (converted at 25.4). |
| `env_x_mm`, `env_y_mm`, `env_z_mm` (or `env_x` ...) | yes, or the inch form | Work envelope in mm. |
| `labor_rate_per_hr` | yes | Burdened labor rate. |
| `machine_rate_per_hr` | yes | Machine rate (depreciation, maintenance, tooling, power, floor space). |
| `default_setup_min` | yes | The fixed part of a setup on this machine. |
| `spindle_kw` | yes for mills and lathes | Spindle power; roughing time is limited by it. |
| `tool_change_min`, `load_unload_min`, `fixture_min`, `tool_load_min`, `prove_out_min`, `rapid_mm_min` (or `rapid_in_min`), `mrr_factor`, `overhead_rate_per_hr` | no | Per-machine time-model data; stored on `WorkCenter.physics`. |

Example (inch shop):

```csv
id,name,kind,process_id,process_name,env_x_in,env_y_in,env_z_in,labor_rate_per_hr,machine_rate_per_hr,default_setup_min,spindle_kw,fixture_min,load_unload_min
SAW1,Horizontal bandsaw,saw,SAW,Saw,13,13,240,32,12,10,,,
VF2,3-axis VMC 30x16x20,mill_3ax,MILL,CNC milling,30,16,20,42,65,45,22.4,20,1.0
UMC,5-axis trunnion,mill_5ax,MILL5,5-axis milling,30,20,18,48,110,60,22.4,30,1.5
ST20,CNC lathe,lathe,TURN,CNC turning,10,10,21,42,60,40,22.4,15,0.8
DEB,Deburr bench,deburr,DEBURR,Deburr,48,30,24,30,2,3,,,
INSP,Inspection bench,inspect,INSP,Inspection,48,36,24,38,5,15,,,
CMM,Bridge CMM,cmm,CMM,CMM inspection,28,39,24,40,35,30,,,
OSP-ANOD,Outside: anodize,outside,OSP-ANOD,Anodize (outside),96,48,48,0,0,0,,,
```

## 2. Materials: `materials.csv`

| Column | Required | Meaning |
|---|---|---|
| `code` | yes | Your material code. |
| `name` | yes | What engineers type into "material" (`6061-T6`, `304`, `17-4 H900`). |
| `density_g_cm3` | yes | Density in g/cm³. 0.098 lb/in³ is **2.71** g/cm³; values outside 0.5-25 are rejected as probably lb/in³. |
| `machinability` | yes | Ratio to 6061-T6 = 1.0: 0.5 means half as fast, 0.2 is hard stainless or titanium. A value above 5 is rejected as a percent. |
| `mrr_cm3_per_min_baseline` | no | Practical roughing removal rate on a rigid machine (default 30). |

## 3. Build and use the shop config

```sh
python -m mfgr.shopio shop --work-centers work_centers.csv --materials materials.csv \
    --name "Our shop" --out shop.json
```

Every problem in both sheets is reported at once, with its line number:
- bad kinds;
- non-numbers;
- duplicate ids;
- a mill with no spindle power;
- densities in the wrong unit.

Fix the sheet and run the command again. Then point the app at the file:

```sh
MFGR_SHOP_CONFIG=/data/shop.json docker compose up
```

The routing time model reads each work center's physics columns: your values first, then the demo data for the same id, then the demo data for the same kind of machine. A VMC with your own id and no physics columns therefore still gets a spindle power limit and the demo tool-change and prove-out times; fill the columns to use your own.

## 4. Job history: `actuals.csv`

One row per executed operation, from your ERP's job or labor-ticket report:

| Column | Required | Meaning |
|---|---|---|
| `part_number`, `revision` | yes | Must match a draft in OpenTraveler. Upload the part's STEP file once; the geometry is stored with the draft. |
| `op_seq` | yes | The op number (10, 20, ...) as drafted. |
| `work_center_id` | recommended | If it differs from the drafted op's work center, the row is **refused**, never attached to the wrong op. |
| `actual_setup_min` (or `actual_setup_hr`) | yes | Actual setup. |
| `actual_run_min` (or `actual_run_hr`) | yes, or the total form | Actual duration **per part** (the longer of spindle and labor). |
| `actual_run_total_min` + `qty` | alternative | Lot run time; divided by `qty`. |
| `qty` | recommended | Lot size; it is a model feature, because setups amortise. |
| `date` | no | YYYY-MM-DD; rows are time-ordered. |

```sh
python -m mfgr.shopio history --actuals actuals.csv --data-dir /data --out /data/history.jsonl
MFGR_HISTORY_FILE=/data/history.jsonl docker compose up
```

The import prints how many rows joined per work center, and each skipped line with its reason:
- no draft for that part and revision;
- no such op;
- a work-center mismatch;
- missing times.

### What counts as enough history

These thresholds come from `mfgr.routing.calibration`:
- 8 rows at a work center before its ratio counts;
- 40 rows overall before the boosted model is fitted.

Below that, ops stay flagged with "only N history rows at this work center".

### Getting actuals out of your ERP

- **Carbon:** export the job operations of completed jobs with their recorded setup and production time, per operation. Name the columns as above, and use the item's readable id as `part_number`. Check the report on your own instance: column names differ between Carbon versions, and this project does not copy Carbon code.
- **Other ERPs:** use the labor-ticket or job-cost-by-operation report. Sum the setup tickets and divide the run tickets by the good quantity.

## 5. Printing (optional): `printing` in the shop config

Printed parts (`process_family: printed`, or a print material such as PETG, ASA or PA12-CF)
are drafted to a full print spec. It covers printer, process (FDM, SLS or MJF), material and
grade, nozzle, layer height, walls, top and bottom layers, infill, build orientation, supports
and post-processing. Each field comes from the part's own `print` block first, then from the
shop's default for the material, then from a built-in starting point (which the approver
confirms once). The build orientation, when not stated, is drafted lying flat. A question is
asked only when something structural is missing.

```json
"printing": {
  "printers": [{"id": "FDM-01", "process": "FDM", "plate_mm": [250, 250], "max_height_mm": 250, "nozzle_mm": 0.4}],
  "defaults": [{"material": "PETG", "density_g_cm3": 1.27,
                "spec": {"process": "FDM", "nozzle_mm": 0.4, "layer_mm": 0.2, "walls": 3, "top_layers": 4,
                         "bottom_layers": 4, "infill_pct": 25, "infill_pattern": "gyroid", "supports": "build plate only"}}],
  "plate_spacing_mm": 5, "proof_factor": 1.5, "sample_every": 25
}
```

Structural prints come from `structural: true`, a carbon-fibre filled nylon, or a declared load.
They need a stated load direction, which is checked against the build orientation: a load
across the layers (Z-tension) is raised. They also get a first-article proof-load test at
`proof_factor` × the design load, then 1 part in every `sample_every`. Without a design load
they get a coupon test instead.

Slicer times: put a "print time per part" file at `MFGR_PRINT_TIMES` (or
`$MFGR_DATA_DIR/print_times.csv` / `.json`). Columns are `part_number`, an optional
`revision`, `print_time` (`1h 32m`, `01:32:10` or minutes) and an optional `parts` (copies
covered by the time). The print step then uses that time instead of the per-mass estimate. See
`examples/printed/` for a worked example.

## 6. Keep it current

- Re-export the actuals monthly and re-run the import. It appends; de-duplicate by keeping one export per period.
- When a machine changes (new spindle, new fixture system), change its row. Its old history still calibrates the ratio until there are enough new rows.
- Review edits can also feed calibration, opt-in only. See [calibration-from-review.md](calibration-from-review.md).
