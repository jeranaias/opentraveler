#!/usr/bin/env bash
# From the laptop: wait for a detached mfgr-carbon-<name> unit on the test machine to finish,
# polling with one short ssh every <interval> s, then print its log tail.
#   bash testbench/carbon/wait.sh <name> [interval-s] [max-polls]
set -u
name="${1:-up}"; every="${2:-120}"; max="${3:-45}"
here="$(cd "$(dirname "$0")" && pwd)"
. "$here/../../scripts/testhost.sh"
ot_need OT_TEST_WSL_DISTRO
for _ in $(seq 1 "$max"); do
  sleep "$every"
  o=$(bash "$here/jssh.sh" 90 "$OT_WSL bash -lc 'systemctl is-active mfgr-carbon-$name; tail -n 3 ~/mfgr-runs/carbon-up/$name.log'")
  printf -- '--- %s\n%s\n' "$(date +%H:%M)" "$o"
  first=$(printf '%s\n' "$o" | head -1)
  case "$first" in active|activating|reloading) ;; *) break ;; esac
done
bash "$here/jssh.sh" 90 "$OT_WSL bash -lc 'tail -n ${TAIL_N:-40} ~/mfgr-runs/carbon-up/$name.log'"
