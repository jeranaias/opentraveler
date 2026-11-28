#!/usr/bin/env bash
# Publish a testbench run to the project site.
#
# Run this on the build server after a testbench run. It:
#   1. copies the run's results gallery into site/public/results/ (index.json, thumbnails,
#      drawings, story.json),
#   2. writes docs/status/testbench.json (shields.io endpoint format, read by the README badge),
#   3. commits both to the `pages-results` branch and pushes that branch only.
# The Pages workflow reads pages-results at build time; trigger it with
#   gh workflow run pages.yml
#
# WARNING: never register a self-hosted GitHub Actions runner for this repository to automate
# this step. The repository is public: a pull request from a fork can run workflow code, and on
# a self-hosted runner that code would run on our machine. Results are published by a person
# running this script; CI uses GitHub-hosted runners only.
#
# usage: scripts/publish_results.sh <run-dir> [--no-push]
#   <run-dir> must contain gallery/index.json written by the testbench, with the shape of
#   site/src/data/results.placeholder.json (run, headline, parts[]).
set -euo pipefail

run_dir="${1:?usage: publish_results.sh <run-dir> [--no-push]}"
push=1
[ "${2:-}" = "--no-push" ] && push=0

gallery="$run_dir/gallery"
index="$gallery/index.json"
[ -f "$index" ] || { echo "no $index; did the testbench finish?" >&2; exit 1; }

root="$(git rev-parse --show-toplevel)"
cd "$root"
commit="$(git rev-parse --short HEAD)"

work="$(mktemp -d)"
trap 'git worktree remove --force "$work" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT

git fetch -q origin pages-results 2>/dev/null || true
if git show-ref -q --verify refs/remotes/origin/pages-results; then
  git worktree add -q -B pages-results "$work" origin/pages-results
else
  git worktree add -q --detach "$work"
  (cd "$work" && git checkout -q --orphan pages-results && git rm -rq . >/dev/null 2>&1 || true)
fi

mkdir -p "$work/site/public/results" "$work/docs/status"
rm -rf "$work/site/public/results/"*
cp -R "$gallery/." "$work/site/public/results/"

# Badge: shields.io endpoint JSON. Green only when nothing escaped and everything released.
python3 - "$index" "$work/docs/status/testbench.json" "$commit" <<'PY'
import json, sys
src, dst, commit = sys.argv[1], sys.argv[2], sys.argv[3]
h = json.load(open(src)).get("headline", {})
released, total = h.get("released"), h.get("total")
escaped = h.get("escaped_errors")
if released is None or total is None or escaped is None:
    badge = {"schemaVersion": 1, "label": "testbench", "message": "not run yet", "color": "lightgrey"}
else:
    color = "brightgreen" if escaped == 0 and released == total else ("yellow" if escaped == 0 else "red")
    badge = {"schemaVersion": 1, "label": "testbench",
             "message": f"{released}/{total} released, {escaped} escaped", "color": color}
json.dump(badge, open(dst, "w"), indent=2)
open(dst, "a").write("\n")
print("badge:", badge["message"])
PY

cd "$work"
git add -A site/public/results docs/status/testbench.json
if git diff --cached --quiet; then
  echo "nothing changed"
  exit 0
fi
git commit -q -m "Testbench results for $commit"
if [ "$push" = 1 ]; then
  git push -q origin pages-results
  echo "pushed pages-results; run: gh workflow run pages.yml"
else
  echo "committed to pages-results (not pushed)"
fi
