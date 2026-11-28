# Contributing

Thanks for looking. OpenTraveler is built in public: what is in progress, with dates,
is on the [milestones page](https://github.com/jeranaias/opentraveler/milestones).
Open an issue before starting a large change, so two people do not build the same thing.
Questions go to [Discussions](https://github.com/jeranaias/opentraveler/discussions).

## Where to start

- [`good first issue`](https://github.com/jeranaias/opentraveler/labels/good%20first%20issue):
  small, self-contained, with acceptance criteria in the issue.
- [`help wanted`](https://github.com/jeranaias/opentraveler/labels/help%20wanted): larger
  pieces where help is welcome.
- Area labels: `drawings`, `carbon`, `docs`, `onshape`, `enhancement`, `bug`.

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.12. Node 20+ is needed only for the
review UI (`web/`) or the project site (`site/`).

```sh
git clone https://github.com/jeranaias/opentraveler && cd opentraveler
uv sync --python 3.12
uv run python examples/hero/make_all.py        # 8 example STEP files in examples/hero/out/
uv run uvicorn mfgr.api.app:app --reload --port 8000
```

Review UI (`web/`): `npm install`, then `npm run dev` against the API, or `npm run dev:mock`
for built-in sample data with no API. Docker: `docker compose up --build` runs the API and
UI together on http://localhost:8000 with the mock Carbon backend. More in
[docs/QUICKSTART.md](docs/QUICKSTART.md).

## Running tests

```sh
uv run pytest -q                          # everything
uv run pytest -q tests/test_routing_rules.py   # one file
```

Some tests build STEP geometry and take a while; run the file you changed first. Tests that
need a live Carbon instance skip themselves when its environment variables are unset.
CI runs the full suite on every pull request, on GitHub-hosted runners only.

New features need tests. A routing, inspection or drawing change should add or update a
testbench case with a known answer.

## Ground rules

- Modules exchange only the types in `src/mfgr/model.py`. Read
  [docs/CONTRACTS.md](docs/CONTRACTS.md) first. Model changes add optional fields only.
- Numbers (times, dimensions, tolerances) come from code, never from a language model.
- A line may be marked `ready=True` only if it is provably right. Anything uncertain is
  flagged with a reason a person can act on.

## Clean-room rule

- Code and data you contribute must be your own or under a permissive licence (MIT, BSD,
  Apache-2.0, ISC, MPL-2.0). **No GPL, LGPL, AGPL, non-commercial, research-only or
  unlicensed code or data** may be copied into the repository. The one LGPL component,
  OCCT (through OCP / build123d), is a dependency used unmodified as a dynamically loaded
  library; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- Carbon is AGPL. OpenTraveler uses it only through its public interface (API routes, table
  and column names). Do not copy or paraphrase Carbon source code.
- The same applies to Onshape: public REST API only, no Onshape code.
- No customer names or customer data, including in test fixtures and screenshots.

## Reporting a part that drafts badly

Use the "Part drafts badly" issue form. Say what the draft got wrong and what the right
answer is (the operation, time, tolerance or dimension).

**Attach a STEP file only if you own it and it is not export-controlled (ITAR, EAR) or
otherwise restricted.** If you cannot share the model, describe the feature (for example
"blind M8 tapped hole, 20 deep, on a 6061 block") or attach a simplified model that shows the
same problem. Never attach customer models.

Security problems go through private reporting, not issues: see [SECURITY.md](SECURITY.md).

## Pull requests

- Keep each PR to one change and explain why it is needed.
- CI must pass.
- Sign off your commits (`git commit -s`). The sign-off says you wrote the change, or have
  the right to submit it, under the project's licence
  ([Developer Certificate of Origin](https://developercertificate.org/)).
- By contributing you agree your contribution is licensed under Apache-2.0.
