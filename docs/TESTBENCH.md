# Testbench

The testbench proves the whole chain end to end on synthetic parts whose right
answer is known exactly, and shows the result as a static gallery anyone can open.

```
testbench/synth    seeded part generator: STEP + ground-truth JSON per part
testbench/e2e.py   parts -> pipeline -> automated review -> release (Carbon mock) -> read back -> score
testbench/report   static gallery: one index.html + assets/ (thumbnails, drawings)
testbench/golden   NIST real-world data: fetch (test machine only, never committed) + scoring
```

Everything runs on **the test machine**, never on the laptop.

## The test machine

A shared Windows machine with WSL that the maintainers reach over ssh on a private
network. Nothing in the repo names it: the scripts read these from your shell and
stop with an error when one is unset (`scripts/testhost.sh`).

| Variable | Meaning |
|---|---|
| `OT_TEST_HOST` | ssh host name of the test machine |
| `OT_TEST_USER` | ssh user on it |
| `OT_TEST_KEY` | path to the ssh private key |
| `OT_TEST_WSL_DISTRO` | WSL distribution for the Linux runs |

Below, `<test-host>` is that host.

## Running it

All commands run from a checkout on the test machine. Two ways to get one:

- **WSL** (preferred when it is up): `scripts/jtest.sh bench-<name> tests/test_testbench_*.py`
  ships the tree to `~/mfgr-runs/bench-<name>` and runs the tests. For bigger runs:
  ```
  ssh -i "$OT_TEST_KEY" "$OT_TEST_USER@$OT_TEST_HOST"
  wsl -d $OT_TEST_WSL_DISTRO -- bash -lc 'cd ~/mfgr-runs/<run-name> && uptime && uv run python -m testbench.e2e ...'
  ```
- **Native Windows** (when WSL is down): the tree in `%USERPROFILE%\mfgr-runs-win\<run-name>`,
  then `uv run python -m testbench.e2e ...` from cmd.

Start long runs **detached** (for example `Start-Process cmd -ArgumentList '/c', 'runs.cmd'
-WindowStyle Hidden` with output redirected to a log). Do not wrap them in an ssh retry
loop: when sshd drops the connection the remote job keeps running, and a retry starts a
second copy writing into the same run directory.

Check the load first (`uptime`, or Task Manager) and run one heavy job at a time.
`--workers` defaults to 8 so the machine stays usable. Never touch other jobs on the machine.

### 10 parts (smoke, about 30 s)

```
uv run python -m testbench.e2e --generate 10 --seed 1 --out runs/smoke-10
```

### 100 parts (about 3 min with 8 workers)

```
uv run python -m testbench.e2e --generate 100 --seed 1 --out runs/r100 --kill-mid-release --dup-webhooks
```

### 1,000 parts (about 25 min with 8 workers)

```
uv run python -m testbench.synth --n 1000 --seed 1 --out runs/r1000/synth --validate
uv run python -m testbench.e2e --parts runs/r1000/synth --out runs/r1000 --kill-mid-release --dup-webhooks
```

Timings are from the first runs, before the drawing stage was merged; expect longer runs now.

### Where the gallery lands

`<out>/gallery/index.html` (plus `<out>/gallery/assets/`). Copy the whole `gallery`
folder to view it elsewhere: it is self-contained and needs no server. Per-part
JSON results are in `<out>/results/`, stage outputs (geometry/routing/inspection/
drawing JSON, GLB) in `<out>/parts/<part>/`, the run summary in `<out>/e2e_summary.json`.

`<out>/testbench_status.json` holds the headline figures (parts, passed, failed,
incomplete, escaped_errors, flagged, release counts, accuracy, timing). A reference
run's copy is committed as `docs/status/testbench.json` for the site once it is
published; none is committed today (see below).

### First 200-part run (27 Nov 2026, withdrawn)

These figures predate the routing-accuracy and drawing merges. They are kept as
history only, are not current, and the site does not show them. The rerun replaces
them.

330 s with 6 workers (9 s median per part). Release: 200 of 200 ok through the
Carbon mock, each killed mid-release and resumed, no duplicates, webhooks handled
once. Feature recall 0.976, precision 1.0, characteristic coverage 0.948, routing
sequence match 0.30, median absolute time error 40 %. 51 escaped errors, all on
weldments (geometry sees one bar, routing marks saw and mill ready). No part
passes yet: drawing is not merged and routing sequences disagree on 140 of 200.

To rebuild only the gallery (for example after a code change to the report):

```
uv run python -m testbench.report --parts <synth dir> --run <run dir> [--golden testbench/golden/data]
```

With only `--parts`, it shows each part, its ground truth and "stage not merged"
placeholders.

### Options

| flag | meaning |
|---|---|
| `--workers N` | parallel parts (default 8) |
| `--backend mock\|none` | release to the in-process Carbon mock (default) or skip release |
| `--kill-mid-release` | each release runs in a child process killed right after its k-th HTTP response (k from 1 to 25, seeded per part), then resumed from the queue |
| `--dup-webhooks` | the same signed Carbon webhook is delivered 4 times (3 at once): the handler must run once |
| `--history synthetic\|none` | shop history given to routing (the routing module's synthetic demo-shop history by default) |
| `--carbon-url URL` | adds an "open in Carbon" link per card (`URL/x/part/<item id>`) once a real instance exists |
| `--limit N` | first N parts only |
| `--deadline-s S` | kill the workers and fail if the parts are not done in S seconds (also `MFGR_TB_DEADLINE_S` for synth, e2e and the gallery) |

All process pools use the spawn start method (`testbench/pool.py`): forked workers
under pytest in WSL inherited the Carbon mock's threads and deadlocked.

## The generator

`python -m testbench.synth --n 1000 --seed 1 --out <dir> [--validate]`

Part `i` of seed `s` depends only on `(s, i)`, so any part can be regenerated and
the truth JSON is identical across runs. Families rotate (`i mod 7`):

| family | what varies |
|---|---|
| plate | size, thickness, hole grid or bolt circle, counterbores, central pocket, blind holes from the bottom |
| l_bracket | leg sizes, thickness, holes in base (+Z) and leg (X) |
| housing | pocketed block, corner blind holes, side ports from +X / -X |
| shaft | 2-4 diameters, end and shoulder chamfers, keyway |
| bushing | flange, body, bore, chamfers, optional flange bolt holes |
| sheet_bracket | 1-3 bends of 90 degrees (either direction), thickness, holes per flange |
| weldment | base + upright (L or T) + optional gusset, as separate bodies |

Materials are demo-shop codes, except `5052-H32` on some sheet parts, which the
shop does not stock, so the draft must ask. Some finishes (powder coat, zinc,
paint) have no work center in the demo shop, so the draft must ask about those too.

### Ground truth (`parts/<part>.json`)

- `features`: kind, params (diameter, depth, cb_diameter/cb_depth, length/width,
  corner_radius, size, inner_radius, angle...), `axis` (access direction: outward
  normal of the face the tool enters from), `location`, removed volume.
- `bbox`, `volume_mm3`, `bodies`, `stock` (kind and size), rotational and sheet flags.
- `operations_expected`: the sequence for the demo shop (saw or laser, a mill setup
  per distinct access axis, lathe, brake, weld, deburr, outside anodize when asked,
  inspect, pack).
- `characteristics_expected`: one per inspected dimension per feature instance, plus
  the three overall dimensions (chamfers are covered by a general note).
  `alternates` lists equally valid ways to dimension the same thing (a shoulder
  position from either end).
- `drawing_required_dims`: the distinct dimensions the drawing must show.
- `expected_questions`: what the draft must ask (`material`, `finish`).

The truth is computed from the generator's parameters (analytic volumes, exact
bounding boxes), not measured from the model. `--validate` re-reads every STEP
through OCCT and checks body count, bounding box (0.01 mm), volume (1e-5
relative) and every cylindrical surface (radius and axis line: holes, bores,
turned diameters, pocket corners, bends). The first 200-part run found and fixed
two generator bugs this way.

## Metrics (per part, `results/<part>.json`)

| metric | definition |
|---|---|
| feature recall / precision | truth features matched by a geometry feature of a compatible kind, with diameter within 0.05 mm, a parallel axis and an axis line within 0.5 mm. Precision counts only scored kinds (holes, counterbores, pockets, slots, turned diameters, chamfers, bends); planar faces and outer profiles are descriptive |
| operation sequence match | work-center kinds in order (mill_5ax counts as mill_3ax, cmm as inspect, wash/blast ignored). Deburr must appear the right number of times, but its position is not scored |
| time error | drafted per-part minutes (setup / lot + run) vs an independent coarse reference model in `metrics.reference_minutes`. A sanity check for the spread, not a truth |
| inspection coverage | expected characteristics with a drafted characteristic of the same unit within 0.01 mm / 0.5 degrees (or an alternate) |
| drawing checks | required dimensions found in the drawing's dimension texts, plus the drawing's own `checks` |
| **escaped errors** | a line marked `ready=True` that disagrees with the truth: an operation of a kind the part does not need, a characteristic whose nominal is not a dimension of the part, or a drawing marked ready while missing a required dimension. **Target 0** |
| release ok | `release_via_queue` succeeded against the Carbon mock over real HTTP |
| read-back diff empty | the queue's read-back diff is empty, and our own `read_back` has the same number of operations and characteristics as the draft |
| no duplicates | a second release of the same draft returns the same item and method ids, and the mock holds exactly 1 item, 1 make method and 0 stray drafts for the part |

Card status: **pass** (every check that ran passed), **fail** (something ran and
was wrong), **incomplete** (a stage is not merged yet). First-pass yield counts
parts that pass with zero reviewer flags. Flag rate is the share of drafted lines
(operations, characteristics, drawing) not marked ready.

## Real-world golden (NIST)

Data comes from US government works and is downloaded only on the test machine, into the
gitignored `testbench/golden/data/`:

```
uv run python -m testbench.golden.fetch --dest %USERPROFILE%\mfgr-runs-win\golden-data
uv run python -m testbench.golden.score --data %USERPROFILE%\mfgr-runs-win\golden-data
```

- NIST MTC box assembly TDP: CAD revisions A-D, PDF drawings, NC programs for 5
  operations, MTConnect logs with real cycle times, inspection results. The bundled
  commercial fastener models are skipped.
- NIST MBE PMI test cases (CTC/FTC/STC/HTC): AP242 STEP with semantic PMI, plus the
  definition PDFs.

`score` writes `golden_results.json` next to the data (about 2 minutes). Pass
`--golden <data dir>` to `e2e` or `report` to add the "Real-world golden" section
to the gallery.

What is scored:

- **MTC actuals.** Each `PartData/<part>-NNof20.txt` holds one instance's
  MTConnect log. Each ACTIVE to PROGRAM_COMPLETED block is one program run, and its
  cutting time is the last `Program_Runtime_Seconds` sample. That counter restarts at 0,
  and the first sample after ACTIVE can still be the previous program's value. The
  program names in these logs are often stale, so a block's operation is its
  position: setups = the most common block count (blocks under 0.5 min, such as
  spot-drill touch-ups, are dropped).
- **MTC plate.** The only part with a neutral model (`nist_mtc_crada_plate.STEP`, rev A). It
  is drafted with the demo shop and compared on mill setups, machine minutes and FAIR
  QIF characteristics covered.
- **PMI.** Every `*_ap242*.stp` in the PMI set. The testbench reads the semantic
  dimensions (DIMENSIONAL_CHARACTERISTIC_REPRESENTATION to SHAPE_DIMENSION_REPRESENTATION
  to the 'nominal value' measure, PLUS_MINUS_TOLERANCE to TOLERANCE_VALUE, inch converted to mm) and the
  geometric tolerances straight from the STEP text, independently of the geometry
  module, and compares the drafted inspection plan against them.

First results (27 Nov 2026):

| | ours | actual / PMI |
|---|---|---|
| plate mill setups | 3 (+Z, -Z, -Y) | 2 (front 18 min, back face 0.9 min) |
| plate machine minutes | 10.0 | 18.9 median (10.3 to 25.2 over 20) |
| plate FAIR QIF characteristics covered | 22 of 35 | missed: the 9.4 mm holes, 90 degree countersink angles, some distances |
| box cutting time | not drafted (no neutral CAD) | 117.9 min median over 20; usually 4 logged setups against 5 NC programs |
| cover cutting time | not drafted | 37.4 min median, 3 setups |
| PMI dimensions covered (17 files) | 208 of 263 | |
| PMI tolerances carried over | 1 of 154 | the geometry module reported no PMI on any AP242 file, so drafts use default tolerances |
| escaped (ready with a wrong tolerance) | 0 | nothing was marked ready |

Known gaps in the golden data: the box and cover ship only as SolidWorks / ACIS, so
their routing is not scored; HTC has native CAD and a PDF only; `nist_ftc_08`
(one of its two variants) fails geometry with "Bnd_Box is void".

## Tests

`tests/test_testbench_*.py`: the generator matches its truth for every family, the
truth is reproducible, the NIST parsers read inline STEP / QIF / MTConnect snippets, the metrics catch planted errors, thumbnails render, and a
7-part end-to-end run with kills mid-release and duplicate webhooks releases with
no duplicates.
