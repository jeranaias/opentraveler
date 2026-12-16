# Pilot playbook: five of your own parts

This guide is for a shop that thinks software can't do routings, inspection plans or drawings. The pilot doesn't ask you to believe it can. It asks you to measure it on five parts you have already made, against what your planner and your floor actually did. You decide the pass rule before you start.

- **Time:** about 10 minutes to install, about an hour to set up your shop, and about 30 minutes per part to review.
- **People:** one manufacturing engineer or planner, one quality person for the plans, and optionally an estimator.

## 0. Choose the parts (before you install anything)

Pick five parts you have run at least twice, with routings, prints and job actuals on file:

| Slot | What to pick | Why |
|---|---|---|
| 1 | A simple prismatic part, 1-2 setups | baseline: if this is wrong, stop |
| 2 | A part with tight bores or a hole pattern | tests inspection and tolerances |
| 3 | A turned part | tests the lathe path |
| 4 | Your "everyone hates quoting it" part | tests setups and multi-axis |
| 5 | Sheet metal or a weldment, if you do them | tests the known weak area (see the panel gap list G030) |

Have these for each part:
- the STEP file;
- the released print (PDF);
- your routing as run;
- job actuals: setup and run time per op, from the ERP or labor tickets;
- the FAI or inspection report, if one exists.

## 1. Write the pass rule now

Write it down and sign it before the first draft, so nobody moves the goalposts in either direction. Here is a suggested starting rule; change the numbers to your own:

| Measure | How | Pass |
|---|---|---|
| Op sequence | Same work centers and order as your routing, after answering questions | 4 of 5 parts, with no more than 1 op added or removed |
| Setup time | Drafted against your actual median | within ±30% on 4 of 5 parts **after calibration** (step 5) |
| Run time | Drafted against your actual median, per part | within ±25% on 4 of 5 parts after calibration |
| Inspection plan | Every print characteristic present, with the right limits | 100% of key characteristics; ≥ 95% of all |
| Flags | Wrong lines that were marked `ready` | **zero**; any wrong-but-ready line fails the pilot |
| Review time | Planner minutes per part against doing it by hand | at least 40% less |

The flags rule is the important one. A tool that flags too much costs time; a tool that marks a wrong line `ready` costs parts.

## 2. Install (10 minutes)

```sh
git clone <this repo> && cd opentraveler
CARBON_BACKEND=mock docker compose up --build   # http://localhost:8000, mock Carbon, nothing leaves the machine
```

No Carbon is needed for the pilot; releases go to an in-process mock. For a defense shop, read [on-prem-itar.md](on-prem-itar.md) first; the pilot runs fully offline once the image is built.

## 3. Teach it your shop (about an hour)

Follow [shop-setup.md](shop-setup.md):
- `work_centers.csv`: your machines, envelopes in inches or mm, labor and machine rates, typical setup, spindle kW;
- `materials.csv`: what you cut;
- `actuals.csv`: the job history for the five parts, plus any other parts you can export (more rows mean better calibration).

```sh
python -m mfgr.shopio shop --work-centers work_centers.csv --materials materials.csv --out shop.json
MFGR_SHOP_CONFIG=/data/shop.json docker compose up
```

## 4. Draft the parts uncalibrated (round A)

Upload each STEP file, answer the questions (material, lot size, finish), and **do not edit anything yet**. Record the following in the scoring sheet below:
- each op as drafted, against your routing;
- every line marked `ready` that you would have changed. These are the dangerous ones.

## 5. Calibrate on your history (round B)

Import the actuals for the five parts (and any others), then re-draft:

```sh
python -m mfgr.shopio history --actuals actuals.csv --data-dir <MFGR_DATA_DIR> --out history.jsonl
MFGR_HISTORY_FILE=/data/history.jsonl docker compose up
```

Each op shows its estimates side by side:
- physics;
- physics × your work center's ratio;
- the history model;
- the nearest past part.

It also shows how many history rows it used. Score round B against the same actuals. To keep the test honest, calibrate on everything **except** the part being scored (leave one out). See [calibration-from-review.md](calibration-from-review.md).

## 6. Review like you mean it

Have your engineer review the parts as if they were going to the floor:
- edit times;
- fix characteristics;
- answer flags;
- approve.

Time the review with a stopwatch. Then export:
- the traveler (`/drafts/<id>/exports/traveler?units=in`);
- the AS9102 forms (`/drafts/<id>/exports/fai?units=in`).

Have your quality person compare Form 3 against your existing FAI.

## 7. Decide

Use the rule you signed in step 1:
- **Pass:** go to a real Carbon on a test company. See [carbon-test-instance.md](carbon-test-instance.md).
- **Fail on a blocker** (for example, an inspection limit that disagrees with the print): stop, and file the part with the line that failed. That is the most useful thing a pilot can produce.

## Scoring sheet (one row per op and per key characteristic)

```
part, rev, line (op seq / char id), drafted value, your value, actual (if op),
ready? (y/n), you changed it? (y/n), wrong-but-ready? (y/n), review minutes, note
```

Keep the sheet. It is also your calibration evidence later: the edits and actuals you collect are exactly what the history import consumes.

## What not to expect yet (known gaps, round 1)

The panel review ([reviews/panel-round-1.md](reviews/panel-round-1.md)) lists them. In short:
- drawings don't pass a checker yet (G002);
- print tolerances must be confirmed by hand when the STEP has no PMI (G001);
- the setup plan can over-count clampings (G004);
- the drawings are mm-only; the exports already work in inches (G009);
- there are no weldments or flat patterns yet (G030).

Plan the pilot so that these show up as flags, not as surprises.
