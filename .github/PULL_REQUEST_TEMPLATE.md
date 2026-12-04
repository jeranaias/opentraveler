## Summary

<!-- Describe what this PR changes and why it is needed. -->

- Closes #

## Verification

Run the local checks that match CI before requesting review:

- [ ] `uv run pytest -q -m "not soak"` passes (add or update unit tests for new behaviour)
- [ ] `uv run ruff check src tests scripts examples web/scripts` passes with 0 errors
- [ ] If `web/` changed: `cd web && npm run typecheck && npm test && npm run build && npm run build:mock` passes
- [ ] If drawing generation or linting changed: verified against `docs/drawings/scoreboard.json` (no regressions on published sheets) and inspected rendered PNGs
- [ ] If `docs/` or `site/` changed: relative links and media paths verified

## Clean-room & Hygiene Checklist

- [ ] No customer, employer, or proprietary part files, names, or data in code, fixtures, or screenshots
- [ ] Any new dependency uses a permissive license (MIT, BSD, Apache-2.0, ISC, MPL-2.0) and is recorded in `THIRD_PARTY_NOTICES.md`
- [ ] Commits are signed off (`git commit -s`) under the Developer Certificate of Origin
