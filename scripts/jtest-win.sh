#!/usr/bin/env bash
# Fallback test runner: native Windows Python on the test machine (use when WSL is down).
# usage: scripts/jtest-win.sh <run-name> [pytest args...]
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY (scripts/testhost.sh). The tree lands in
# %USERPROFILE%\mfgr-runs-win\<run-name> on the test machine.
set -uo pipefail
name="${1:?run name}"; shift || true
root="$(git rev-parse --show-toplevel)"; cd "$root"
. "$root/scripts/testhost.sh"
ot_need
mkdir -p out; raw="out/$name.raw"
d="%USERPROFILE%\\mfgr-runs-win\\$name"
for i in 1 2 3 4 5 6 7 8; do
  git ls-files -co --exclude-standard -z | tar --null -T - -czf - \
    | timeout 900 "${OT_SSH[@]}" \
      "mkdir $d 2>nul & cd /d $d && tar -xzf - && uv sync -q --python 3.12 && uv run pytest -q -p no:cacheprovider $*" >"$raw" 2>&1
  rc=$?
  tr -cd '\11\12\15\40-\176' <"$raw" | grep -av "post-quantum\|store now\|server may need" >"out/$name.txt"
  if [ -s "out/$name.txt" ] && ! grep -q "kex_exchange\|Connection closed by\|Connection reset\|MaxStartups" "out/$name.txt"; then break; fi
  sleep $((10 + RANDOM % 20))
done
tail -150 "out/$name.txt"; exit $rc
