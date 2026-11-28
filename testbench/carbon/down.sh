#!/usr/bin/env bash
# Stop the Carbon test instance (only the mfgr-carbon compose project, nothing else).
#
#   bash testbench/carbon/down.sh          # stop containers, keep data volumes
#   bash testbench/carbon/down.sh --wipe   # also delete its volumes (database, storage)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export CARBON_REPO="${CARBON_REPO:-$HOME/carbon}"
export MFGR_CARBON_STATE="${MFGR_CARBON_STATE:-$HOME/.mfgr-carbon}"
export ERP_URL="" SUPABASE_URL="" MFGR_CARBON_HOST="${MFGR_CARBON_HOST:-unused}"
export DOCKER_CONFIG="$MFGR_CARBON_STATE/docker"
DC=(docker compose -p mfgr-carbon -f "$HERE/compose.yml" --profile full --profile tools)
if [ "${1:-}" = "--wipe" ]; then
  "${DC[@]}" down --volumes --remove-orphans
  rm -f "$MFGR_CARBON_STATE/.env" "$MFGR_CARBON_STATE/db-ref"
  echo "mfgr-carbon stopped, volumes removed (secrets kept in $MFGR_CARBON_STATE/secrets)"
else
  "${DC[@]}" down --remove-orphans
  echo "mfgr-carbon stopped, data kept"
fi
