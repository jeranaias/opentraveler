# Performance and isolation

The API stays fast and up however many parts are loaded, and no single part can crash or
stall it. This page says how, what can be tuned, and how to measure it.

## Where the work runs

```
POST /parts ──> work_queue (SQLite) ──> supervisor thread ──> worker processes (N)
                     ▲                        │                  geometry, routing,
                     └── results thread <─────┘                  inspection, drawing,
                         (stores the draft, its audit row,       checker gate, assets
                          the submission and the queue row
                          in one transaction)
```

- **Workers** (`src/mfgr/jobs/pool.py`) are separate processes (`spawn` on every
  platform). The API process never loads the geometry kernel for drafting.
- **A crash** (native fault, memory cap, kill) fails only that job, with the stage it was
  in: `worker crashed while sectioning (exit code ...): retry, or submit the native CAD
  model if it happens again`. The worker is replaced; the other jobs carry on.
- **A hang** past the job's wall-clock limit kills that worker and its children:
  `timed out after N s while projecting views: ...`.
- **Limits.** Windows: each worker is in its own job object (memory cap for the worker and
  its children, lower priority class, killed when the API process goes away). POSIX:
  `RLIMIT_AS`, `nice`, and the parent-death signal on Linux.
- **Pre-check** (`src/mfgr/jobs/precheck.py`). One pass over the STEP text, no kernel,
  counts faces, planar surfaces, edges per loop, solids, surface shells and tessellated
  items. A sewn triangle mesh goes the faceted way (no feature recognition, no projected
  sheet), a surface-only model without a laminate thickness fails at once with the way out,
  and the time budget grows with the face count.
- **Resumable queue** (`src/mfgr/jobs/queue.py`). Jobs left running by a restart go back
  to the queue (at most 3 attempts, then they fail with the reason). A result is stored in
  the same transaction that marks its row done, so nothing is lost or stored twice.
- **Interactive work** in an open request (the redraw after an inspection edit, the
  re-draft after an answer or a shop change, the checker gate before approval) also runs
  in a worker, ahead of the bulk queue and on a worker of its own when every bulk worker is
  busy. The request waits for it; a crash fails the request, not the server.

Fake stages (the tests) and `MFGR_WORKERS=0` run inline, as before.

## Reading is cheap

- **The draft index** (`src/mfgr/api/index.py`): one precomputed row per draft (part
  fields, the status as it stands, decision and flag counts, asset names, search text),
  refreshed on every draft write. `GET /drafts` and `GET /drafts/summary` are SQL over it;
  nothing is parsed, linted or hashed on the request.
- **Pages**: `GET /drafts?limit=60` returns `next_cursor` (keyset; stable under inserts);
  `sort` = updated, part, flags, created; filters `status`, `project`, `make_buy`,
  `family`, and `q` (every word must match). Without `limit` the whole list comes back,
  as before.
- **The checker gate's verdict** is kept in the store, keyed by what it depends on (the
  sheet's bytes, the plan, drawing record and geometry; not the confidences). A plain
  `GET /drafts/{id}` never lints: a verdict not yet in shows `{"ok": null, "pending": true}`
  and is filled in by a worker.
- **Reads never wait for writes**: each request thread reads through its own SQLite
  connection (WAL), so a long transaction does not stall a list.
- **Progress**: poll `GET /queue` (workers, what each is doing and for how long, crashes,
  timeouts, the queue by state) and refetch lists when its `version` changes.

## Assets

Workers make, once per content: `thumb-light.webp` / `thumb-dark.webp` (a software render
from the mesh), `model.lod.glb` (vertex-clustered to about 12,000 triangles, shown first by
the viewer), and content-addressed copies of the model and the sheet files. They are served
at `/blobs/<sha256>.<ext>` with `Cache-Control: immutable`; a redraw or a new revision gets
new names. `/files/{id}/{name}` carries an ETag and revalidates.

## Settings

| Variable | Default | |
|---|---|---|
| `MFGR_WORKERS` | 2 | bulk worker processes; 0 = inline (no pool) |
| `MFGR_INTERACTIVE_WORKERS` | 1 | extra workers only interactive work may start |
| `MFGR_JOB_TIMEOUT_S` | 900 | per-job wall-clock limit (plus 0.03 s per face over 2,000, at most 1,800 s) |
| `MFGR_WORKER_MEM_MB` | 6144 | memory cap per worker and its children (0 = none) |
| `MFGR_WORKER_MAX_JOBS` | 40 | jobs before a worker is replaced |
| `MFGR_WORKER_PRIORITY` | below_normal | idle, below_normal or normal |
| `MFGR_WORKER_IDLE_S` | 300 | an idle worker stops after this long (restarts on demand) |
| `MFGR_TEST_HOOKS` | off | `1` honours `/* MFGR_TEST_HOOK=crash:<stage> */` (or `hang:`, `oom:`) in a STEP header; for tests and benchmarks only |

## Measuring

```
python scripts/perf_load.py --n 1000 --out out/perf/load
python scripts/perf_bench.py --src src --data out/perf/data --fresh \
    --manifest out/perf/load/manifest.json --workers 4 --report out/perf/report.json
cd web && npm run perf      # first paint, grid scroll fps, part page, UI under load
```

`perf_load.py` makes synthetic parts (testbench.synth families, a few sewn-mesh tori of
10,000-20,000 facets, and a crash and a hang fixture for the test hook). `perf_bench.py`
starts a server, uploads the load, waits for every part (restarting the server if it dies,
and counting it), then reports the time to draft all, failures with reasons, worker
crashes and timeouts survived, latency percentiles of the list, summary, detail and status
endpoints, and memory.

To measure the API at a given size without drafting that many parts, `perf_seed.py`
replicates the drafts of a finished run (new ids, part numbers and file paths) into a new
data directory; then run `perf_bench.py --no-upload` on it.

## Results (4 workers, synthetic load, one workstation)

100 parts (93 synthetic family parts, 5 sewn-mesh tori of 10k-20k facets, crash and hang
fixtures), the same set on both trees:

| | before (in-process drafting) | after (worker pool) |
|---|---|---|
| upload 100 parts | 1,262 s (uploads queue behind drafting) | 3 s |
| upload to last draft | 1,708 s | 849 s |
| drafted | 95 (all 5 meshes fail: analysis timeout) | 98 (only the 2 fixtures fail, with the stage) |
| worker crash / hang survived | n/a | 1 / 1, no server restart |
| list while drafting, p95 | 388 s | 14 ms |
| detail, p95 | 19 ms | 14 ms |
| server and workers, peak memory | 0.6 GB | 1.7 GB (4 workers) |

1,000 drafts (seeded), API latency in ms (p50 / p95):

| | before | after |
|---|---|---|
| `GET /drafts` (all, unpaged) | 114,221 / 151,884 | 87 / 93 |
| `GET /drafts?limit=60` (first page / next page) | n/a | 8 / 10, 9 / 15 |
| search, filter + sort | n/a | 10 / 15, 11 / 14 |
| `GET /drafts/summary`, `GET /queue` | n/a | 3 / 6, 2 / 4 |
| `GET /drafts/{id}` | 175 / 266 | 13 / 16 |

The "after" figures at 1,000 drafts were taken right after start, while the workers were
still making the missing thumbnails and sheet checks for every seeded draft.
