#!/usr/bin/env bash
# Run a command on the test machine from the laptop, retrying the transient sshd
# refusals ("Connection closed", banner exchange) seen under load.
# usage: testbench/carbon/jssh.sh <timeout-seconds> <windows command line>
#   WSL: testbench/carbon/jssh.sh 120 "wsl -d $OT_TEST_WSL_DISTRO -- bash -lc 'uptime'"
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY (scripts/testhost.sh).
set -u
t="$1"; shift
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/testhost.sh"
ot_need
for _ in 1 2 3 4 5 6; do
  out=$(timeout "$t" "${OT_SSH[@]}" "$@" 2>&1 | tr -d '\0' | grep -v -i "post-quantum\|store now\|server may need")
  if printf '%s' "$out" | grep -q "Connection closed by\|kex_exchange\|banner exchange\|Connection reset"; then
    continue
  fi
  printf '%s\n' "$out"
  exit 0
done
echo "SSH-FAILED" >&2
exit 1
