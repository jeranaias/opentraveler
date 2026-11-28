#!/usr/bin/env bash
# One-shot status of the Carbon test instance (run in WSL on the test machine).
# Kept as a script so the ssh/cmd hop needs no pipes or redirects.
#   bash testbench/carbon/status.sh [log-name]
set -u
log="$HOME/mfgr-runs/carbon-up/${1:-up}.log"
echo "== load: $(cut -d' ' -f1-3 /proc/loadavg)  free on C: $(df -h --output=avail /mnt/c | tail -1)"
echo "== our ports (3010 54321 54324 54329)"
ss -ltnH 2>/dev/null | awk '{print $4}' | grep -E ':(3010|54321|54324|54329)$' || echo "none bound in WSL"
docker ps --format '{{.Names}} {{.Ports}}' | grep -E ':(3010|54321|54324|54329)->' || echo "no container publishes them"
echo "== mfgr-carbon containers"
docker ps -a --filter label=com.docker.compose.project=mfgr-carbon --format '{{.Names}}  {{.Status}}'
echo "== images"
docker image ls --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep mfgr-carbon || echo "no mfgr-carbon images"
if [ -f "$log" ]; then
  echo "== $log (tail)"; tail -n "${TAIL_N:-25}" "$log"
fi
