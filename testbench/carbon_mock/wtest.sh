#!/usr/bin/env bash
# Fallback for scripts/jtest.sh when the test machine's WSL will not start: runs the
# suite natively on its Windows side with uv. Still never on the laptop.
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY (scripts/testhost.sh).
# usage (from the repo root): bash testbench/carbon_mock/wtest.sh <run-name> [pytest args...]
set -uo pipefail
name="${1:?run name}"; shift || true
args="$*"
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/testhost.sh"
ot_need
d="%USERPROFILE%\\mfgr-runs-win\\$name"
ssh_j() { ot_ssh "$@"; }
uploaded=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if git ls-files -co --exclude-standard -z | tar --null -T - -czf - \
     | ssh_j "(if not exist $d mkdir $d) & cd /d $d && tar -xzf - && echo UPLOADED" 2>/dev/null | grep -aq UPLOADED; then
    uploaded=1; break
  fi
  sleep 10
done
if [ "$uploaded" != 1 ]; then echo "UPLOAD-FAILED: tree not copied to the test machine" >&2; exit 2; fi
for _ in 1 2 3 4 5 6; do
  out=$(ssh_j "cd /d $d && set \"PYTHONUTF8=1\" && uv sync -q --python 3.12 2>&1 && uv run pytest -q -p no:cacheprovider $args 2>&1" \
        2>&1 | tr -d '\0' | grep -av -i "post-quantum\|store now\|server may need")
  if printf '%s' "$out" | grep -aq "^Connection closed by\|kex_exchange\|banner exchange" \
     && [ "$(printf '%s\n' "$out" | wc -l)" -le 2 ]; then
    sleep 10; continue
  fi
  break
done
printf '%s\n' "$out"
