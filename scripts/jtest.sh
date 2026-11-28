#!/usr/bin/env bash
# Run the test suite on the test machine (never on the laptop).
# usage: scripts/jtest.sh <run-name> [pytest args...]
# Streams the working tree (tracked + untracked, minus .gitignore) to the test
# machine's WSL ~/mfgr-runs/<run-name>/ and runs `uv run pytest` there.
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY, OT_TEST_WSL_DISTRO (scripts/testhost.sh).
set -euo pipefail
name="${1:?run name}"; shift || true
root="$(git rev-parse --show-toplevel)"
cd "$root"
. "$root/scripts/testhost.sh"
ot_need OT_TEST_WSL_DISTRO
args="$*"
git ls-files -co --exclude-standard -z | tar --null -T - -czf - \
  | ot_ssh \
    "$OT_WSL bash -lc 'set -e; d=~/mfgr-runs/$name; mkdir -p \$d; cd \$d; tar -xzf -; export PATH=\$HOME/.local/bin:\$PATH; uv sync -q --python 3.12; uv run pytest -q $args'" \
  2>&1 | grep -av -i "post-quantum\|store now\|server may need"
