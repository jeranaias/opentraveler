# How review edits and job actuals feed calibration

## What the draft times are made of

Every routing op time starts as a **physics / standard-data** estimate (`mfgr.routing.physics`):
- cutting formulas;
- setup elements (default + fixture per clamping + tool loads + prove-out);
- handling.

With shop history, `mfgr.routing.calibration` adds up to three independent estimates per op, for setup and for run separately:

| Estimate | What it is | Needs |
|---|---|---|
| physics (shop-calibrated) | physics × this work center's median actual/physics ratio | 8 rows at the work center |
| history model | gradient boosting on log(actual/physics) over the op's features, with a split-conformal P10-P90 interval | 40 rows overall |
| nearest past part | ratio of the most similar past ops at the same work center | any rows at the work center |

An op is `ready` only when all of these hold (thresholds `AGREE_RUN`, `AGREE_SETUP`, `MAX_INTERVAL` and `MAX_NEAREST_DIST` in `mfgr/routing/draft.py`; they are not yet shop-configurable):
- the work center has enough rows;
- the estimates agree;
- the P10-P90 interval is narrow enough;
- a similar past part exists. Otherwise it carries the reason: "no history for this work center", "only 3 history rows", "estimates disagree by 42% (model vs nearest)". The review UI shows all estimates side by side.

## Source 1: job actuals (the evidence)

What actually happened on the floor is the only thing that should move a time standard. Actuals come in through `python -m mfgr.shopio history --actuals ...` (format in [shop-setup.md](shop-setup.md)):
1. Each actual is joined to its stored draft by part number, revision and op seq.
2. The op's feature vector is recomputed from the stored geometry (`mfgr.routing.draft.operation_features`), so no STEP file is re-read.
3. A row whose work center differs from the drafted op is refused.

Rows are written as JSONL with `source: "actual"`, and `MFGR_HISTORY_FILE` makes every new draft use them.

## Source 2: review edits (opt-in, and why)

Every edit an engineer makes in review is kept twice:
- in the draft (`Draft.edits`);
- in the append-only audit table: who, when, field, old value, new value.

Edits to `setup_min`, `run_min_per_part` and `machine_min_per_part` can be turned into history rows:

```sh
python -m mfgr.shopio history --data-dir /data --edits --out /data/history.jsonl
MFGR_HISTORY_FILE=/data/history.jsonl MFGR_HISTORY_EDITS=1 docker compose up
```

These rows are marked `source: "engineer_edit"`, and they are **ignored unless `MFGR_HISTORY_EDITS=1`**. The reason: an edited time is a better estimate, but it is still an estimate. If edits trained the model by default, the model would learn your planner's habits, including the padding, and then report high confidence because it agrees with the planner. Use edits to bootstrap a work center that has no actuals yet. Turn them off once actuals arrive.

Rules applied to edit rows:
- the last edit of an op wins;
- an op needs both times (edited or as drafted) to make a row;
- the run target is the op's duration per part, max(labor run, machine run): the same quantity the actuals use.

## Edits to inspection lines

Edits to characteristics (tolerance, gauge, sampling) are kept in the audit trail and in `Draft.edits`, but they do not train anything. A characteristic is either what the print says or it is wrong; there is nothing statistical to learn. Repeated edits of the same kind are still a signal for the people who maintain the rules, for example "engineers always change the default gauge for bores under 6 mm to a pin gauge". Export them with `GET /drafts/{id}/audit`.

## Check that it is working

- On each op, the expanded row lists the history rows used per estimate (`history_rows_setup`, `history_rows_run`).
- Leave-one-out check before you trust it for quoting:
  1. hold one part's actuals out of the history file;
  2. draft that part;
  3. compare.

  The pilot playbook's scoring sheet does exactly this.
- Watch the "estimates disagree" flags. They are the model saying it doesn't know, which is the right answer for a new kind of part.

## What is not built yet

- A UI page for the CSV import and a per-work-center calibration status (MAPE, rows, last import): panel gap G034.
- A direct pull of actuals from Carbon (today it is a CSV export).
