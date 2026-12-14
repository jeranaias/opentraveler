# Contributing

Thanks for looking. OpenTraveler is a community project. Open an issue before starting a
large change, so that two people do not build the same thing. Questions go to
[Discussions](https://github.com/jeranaias/opentraveler/discussions).

New here? Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) first. It maps the whole
pipeline, from STEP to Carbon, and says where to start reading.

## Where to start

- [`good first issue`](https://github.com/jeranaias/opentraveler/labels/good%20first%20issue):
  small, self-contained issues with acceptance criteria. The drawing work items marked
  **GFI** in [docs/drawing-architecture.md](docs/drawing-architecture.md#community-work-items)
  are good places to begin: diameters between extension lines, mirrored leader angles,
  one helper for section letters, and past review findings as linter fixtures.
- [`help wanted`](https://github.com/jeranaias/opentraveler/labels/help%20wanted): larger
  pieces of work. The drawing v2 items marked **M** and **H** are listed with their entry
  files and acceptance criteria in the same table.
- [`accuracy`](https://github.com/jeranaias/opentraveler/labels/accuracy): the testbench's
  escaped errors (a wrong value marked ready), one issue per category, with how to reproduce
  them. This is where the tool gets more trustworthy on new parts.
- Area labels: `accuracy`, `drawings`, `carbon`, `docs`, `onshape`, `enhancement`, `bug`.
- The [status and roadmap in the README](README.md#status-and-roadmap) maps each area to its issues.
- All participation is covered by our [Code of Conduct](CODE_OF_CONDUCT.md).

Comment on an issue before you start, so that it can be marked as taken.

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.12. Node 20 or later is needed only
for the review UI (`web/`) or the project site (`site/`).

```sh
git clone https://github.com/jeranaias/opentraveler && cd opentraveler
uv sync --frozen --python 3.12                 # exactly the locked versions, as CI uses
uv run python examples/hero/make_all.py        # 8 example STEP files in examples/hero/out/
uv run uvicorn mfgr.api.app:app --reload --port 8000
```

Review UI:

```sh
cd web
npm ci                  # the locked versions in package-lock.json
npm run dev:mock        # built-in sample data, no API needed
npm run dev             # against the API on :8000
```

Docker: `CARBON_BACKEND=mock docker compose up --build` runs the API and UI together on
http://localhost:8000, with the mock Carbon backend (compose defaults to `http`). More in
[docs/QUICKSTART.md](docs/QUICKSTART.md).

## Running tests

CI runs these jobs on every pull request, on GitHub-hosted runners. Run the same commands
locally before you push:

```sh
uv run pytest -q                                   # the whole suite
uv run pytest -q tests/test_routing_rules.py       # one file
uv run pytest -q tests/test_api_flow.py -k approve # one test
uv run ruff check src tests scripts examples web/scripts

cd web && npm run typecheck && npm run build:mock && npm test
```

The review UI also has a contrast audit: `cd web && npm run a11y` builds the sample-data app
and checks every screen in the light and dark themes against WCAG AA (axe-core for text,
plus the app's own checks for field borders, focus rings, the drawing sheet and the 3D
part against its background). It fails on any finding, so a colour change that makes
something hard to read is caught before review.

CI splits the suite into three shards by recorded run time (`scripts/ci_shards.py`,
`.test_durations`). Tests marked `soak` (the long Carbon fault-injection soak, about 17
minutes) are left out of the shards and run in their own job. That job runs on pushes to
`main` and on pull requests that touch `src/mfgr/carbon/`, `src/mfgr/api/` or
`tests/test_carbon_http*`. Run it locally with `uv run pytest -q -m soak`. Mark a new
long-running test `@pytest.mark.soak` rather than letting it slow every shard.

Some tests build STEP geometry and take a while. Run the file you changed first, then the
whole suite. Tests that need a live Carbon instance skip themselves when their environment
variables are not set. Test files are named by area (`test_geometry_*`, `test_routing_*`,
`test_drawing_*`, `test_api_*`, `test_carbon_*`). The table in
[ARCHITECTURE.md](docs/ARCHITECTURE.md#tests) lists them.

New behaviour needs tests. A routing, inspection or drawing change should add or update a
case with a known answer, either a unit test on a built part or a testbench case
([docs/TESTBENCH.md](docs/TESTBENCH.md)).

## Drawing changes

Drawings have stricter rules than the rest of the code, because a wrong sheet makes wrong
parts. Read [docs/drawing-architecture.md](docs/drawing-architecture.md) and
[docs/drawing-checklist.md](docs/drawing-checklist.md) first.

- **The gate.** A sheet passes only with 0 critical, 0 major and at most 2 minor findings.
  Those findings come from the linter (`python -m mfgr.drawing_lint`) and from a visual
  review. A sheet is shown to users only once it passes. The approver of a sheet that has
  not passed can only release without the drawing or attach the shop's own PDF.
- **The scoreboard rule.** No PR makes the scoreboard worse, and published sheets never
  change silently. CI regenerates and lints every hero sheet and compares the result with
  `docs/drawings/scoreboard.json`. It fails if a published sheet stops passing. If your
  change alters a published sheet's IR, update its golden file in `tests/golden/drawing/`
  and say why in the PR.
- **Check it yourself.**
  `uv run --with pypdfium2 --with pillow python scripts/review_drawings.py --out out/review/mine`
  regenerates, lints and renders every sheet. Look at the PNGs as well as the numbers.
- **The linter is the referee.** Do not relax a rule to make a sheet pass. If a rule is
  wrong, fix it in its own PR, with a fixture that shows why. If you find a defect the
  linter misses, add a rule for it.

### How to get a sheet published

1. Open your drawing PR. The `Drawings` workflow drafts, lints and renders every hero sheet
   and puts the per-sheet table in the run summary.
2. Get the sheet to 0 critical, 0 major and at most 2 minor findings without making any
   other sheet's score worse. Refresh `docs/drawings/scoreboard.json` and the golden IR
   from your PR's own run (`scripts/scoreboard.py write` and `golden`).
3. Look at the rendered PNGs at full size yourself. Fix anything the linter does not
   catch, and add a rule or fixture for it.
4. Ask for a checker review. The checker reads the sheet at full size against
   [docs/drawing-checklist.md](docs/drawing-checklist.md) and records the round in
   `docs/reviews/`.
5. On a pass, the checker runs `python scripts/scoreboard.py publish <part> <run-id> --round N`
   and commits the result in a PR. That lists the sheet in `docs/status/drawings.json`, and
   from then on CI fails any change that stops it passing.

## Ground rules

- Modules exchange only the types in `src/mfgr/model.py`. Read
  [docs/CONTRACTS.md](docs/CONTRACTS.md) first. Model changes add optional fields only, so
  that stored drafts still load and signed approval hashes still verify.
- Numbers (times, dimensions, tolerances) come from code, never from a language model.
- A line may be marked `ready=True` only if it is provably right. Anything uncertain is
  flagged with a reason a person can act on. No silent fallbacks: an `except` whose
  body is only `pass` fails `tests/test_no_silent_except.py`.

## Licensing and the clean-room rule

OpenTraveler is Apache-2.0.

- **New dependencies must be permissive**: MIT, BSD, Apache-2.0, ISC, MPL-2.0 or a similar
  licence. Add each one to [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) in the same PR.
  GPL, LGPL, AGPL, SSPL, non-commercial, research-only and unlicensed packages are not
  accepted. Check transitive dependencies too: for example, shapely pulls in GEOS, which is
  LGPL.
- **The one LGPL component is OCCT.** Open CASCADE Technology is LGPL-2.1 with the Open
  CASCADE exception. It reaches us through build123d and cadquery-ocp (OCP), and is used
  unmodified as a dynamically loaded library. Do not vendor, patch or statically link it.
- **Code and data you contribute** must be your own, or under a permissive licence that
  allows it to be included. Nothing may be copied from GPL, LGPL, AGPL, non-commercial,
  research-only or unlicensed sources.
- **Carbon is AGPL.** OpenTraveler uses Carbon only through its public interface (API
  routes, table and column names). Do not copy or paraphrase Carbon source code.
- **Onshape**: the public REST API only, and no Onshape code.
- **Standards** (ASME, ISO, AWS) are read and implemented. Do not copy their text or
  figures into the repository.
- **No customer names or customer data**, including in test fixtures, screenshots and
  issue attachments.

## Reporting a part that drafts badly

Use the "Part drafts badly" issue form. Say what the draft got wrong and what the right
answer is: the operation, time, tolerance or dimension.

**Attach a STEP file only if you own it and it is not export-controlled (ITAR, EAR) or
otherwise restricted.** If you cannot share the model, describe the feature (for example
"blind M8 tapped hole, 20 deep, on a 6061 block"), or attach a simplified model that shows
the same problem. Never attach customer models.

Security problems go through private reporting, not issues. See [SECURITY.md](SECURITY.md).

## Commits and pull requests

- Keep each PR to one change and say why it is needed. Link the issue it closes.
- Write commit subjects in the style of the history: an area prefix where it helps
  (`drawing:`, `drawing_lint:`, `Plan:`, `Web:`, `Carbon:`, `Reviews:`) and then what the
  change does, in plain words, for example
  `drawing: ordinate text reads from the bottom of the sheet`.
- CI must pass.
- Sign off your commits (`git commit -s`). The sign-off certifies that you wrote the
  change, or have the right to submit it, under the project's licence
  ([Developer Certificate of Origin](https://developercertificate.org/)).
- By contributing you agree your contribution is licensed under Apache-2.0.
