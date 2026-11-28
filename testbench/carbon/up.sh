#!/usr/bin/env bash
# Bring up the Carbon ERP test instance on the test machine (run inside its WSL).
# MFGR_CARBON_HOST (or OT_TEST_HOST) is the host name browsers use to reach the machine.
#
#   bash testbench/carbon/up.sh            # DB tier: Supabase core + Carbon migrations + seed
#   bash testbench/carbon/up.sh full       # + ERP UI, Inngest, Redis, mail catcher
#
# Idempotent: re-running reuses the clone, the secrets and the volumes.
# State (secrets, .env with the test DSN) lives in $MFGR_CARBON_STATE, never in the repo.
set -euo pipefail

TIER="${1:-db}"
HERE="$(cd "$(dirname "$0")" && pwd)"
export CARBON_REPO="${CARBON_REPO:-$HOME/carbon}"
export MFGR_CARBON_STATE="${MFGR_CARBON_STATE:-$HOME/.mfgr-carbon}"
export MFGR_CARBON_HOST="${MFGR_CARBON_HOST:-${OT_TEST_HOST:-}}"
if [ -z "$MFGR_CARBON_HOST" ]; then
  echo "error: set MFGR_CARBON_HOST (or OT_TEST_HOST) to the host name browsers use to reach this machine" >&2
  exit 2
fi
export MFGR_CARBON_PG_PORT="${MFGR_CARBON_PG_PORT:-54329}"
export MFGR_CARBON_API_PORT="${MFGR_CARBON_API_PORT:-54321}"
export MFGR_CARBON_ERP_PORT="${MFGR_CARBON_ERP_PORT:-3010}"
export MFGR_CARBON_MAIL_PORT="${MFGR_CARBON_MAIL_PORT:-54324}"
export ERP_URL="http://${MFGR_CARBON_HOST}:${MFGR_CARBON_ERP_PORT}"
export SUPABASE_URL="http://${MFGR_CARBON_HOST}:${MFGR_CARBON_API_PORT}"
export ADMIN_EMAIL="${ADMIN_EMAIL:-admin@test.invalid}"
# Pinned Carbon version. 78c72afe1 (2026-11-24) is the commit before Carbon's page-level
# permissions change (11b0839da, #1958). From that change on, a signed-in user with no
# company role (the first admin, mid-onboarding) is refused by routes the onboarding
# screens call (e.g. /api/countries uses authorize(request) without allowPortalAccounts),
# and the refusal destroys the session, so onboarding cannot finish. Move the pin forward
# once upstream fixes that; changing it needs `down.sh --wipe` (the DB holds newer migrations).
CARBON_REF="${CARBON_REF:-78c72afe133b845521ba83bb53d4e9156b65cd53}"
export CARBON_IMAGE_ERP="${CARBON_IMAGE_ERP:-mfgr-carbon/erp:${CARBON_REF:0:9}}"
export CARBON_IMAGE_BOOTSTRAP="${CARBON_IMAGE_BOOTSTRAP:-mfgr-carbon/bootstrap:${CARBON_REF:0:9}}"
CARBON_GIT="${CARBON_GIT:-https://github.com/crbnos/carbon.git}"
DC=(docker compose -p mfgr-carbon -f "$HERE/compose.yml")
# Our own docker client config: anonymous public pulls, no Windows credential helper
# (docker-credential-desktop.exe is unreachable from a detached/systemd run).
export DOCKER_CONFIG="${DOCKER_CONFIG_MFGR:-$MFGR_CARBON_STATE/docker}"
mkdir -p "$DOCKER_CONFIG"; [ -s "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"

log() { printf '[mfgr-carbon %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { log "ERROR: $*"; exit 1; }

# ---- preflight: shared machine, so check headroom before anything heavy ----
need_gb=6
# Building the ERP image is what needs the room; with it already built, the DB-tier margin is enough.
if [ "$TIER" = full ] && ! docker image inspect "$CARBON_IMAGE_ERP" >/dev/null 2>&1; then need_gb=20; fi
free_gb=$(df -BG --output=avail / | tail -1 | tr -dc 0-9)
[ "$free_gb" -ge "$need_gb" ] || die "only ${free_gb} GB free in WSL, tier '$TIER' needs ${need_gb} GB"
# Docker Desktop's images live on the Windows C: drive; check it too when visible.
if [ -d /mnt/c ]; then
  win_gb=$(df -BG --output=avail /mnt/c | tail -1 | tr -dc 0-9)
  [ "$win_gb" -ge "$need_gb" ] || die "only ${win_gb} GB free on C: (Docker Desktop data), need ${need_gb} GB"
fi
load=$(cut -d' ' -f1 /proc/loadavg); cpus=$(nproc)
awk -v l="$load" -v c="$cpus" 'BEGIN{exit !(l < c*0.75)}' || die "load $load on $cpus cpus: wait for the running job"
docker info >/dev/null 2>&1 || die "Docker engine not reachable from WSL"

# ---- Carbon checkout (never modified) ----
if [ ! -d "$CARBON_REPO/.git" ]; then
  log "cloning Carbon into $CARBON_REPO"
  git clone --depth 1 "$CARBON_GIT" "$CARBON_REPO"
fi
G=(git -c core.fileMode=false -C "$CARBON_REPO")
[ -z "$("${G[@]}" status --porcelain)" ] || die "$CARBON_REPO has local changes; it must stay pristine"
if [ "$("${G[@]}" rev-parse HEAD)" != "$("${G[@]}" rev-parse -q --verify "$CARBON_REF^{commit}" 2>/dev/null || echo none)" ]; then
  log "checking out pinned Carbon $CARBON_REF"
  "${G[@]}" fetch -q --depth 1 origin "$CARBON_REF"
  "${G[@]}" checkout -q --detach FETCH_HEAD
fi
log "Carbon commit $("${G[@]}" rev-parse --short HEAD)"
# The database must have been migrated by this same Carbon version (or be empty).
DB_REF_FILE="$MFGR_CARBON_STATE/db-ref"
if [ -s "$DB_REF_FILE" ] && [ "$(cat "$DB_REF_FILE")" != "$CARBON_REF" ]; then
  die "database was migrated by Carbon $(cat "$DB_REF_FILE"), not $CARBON_REF: run down.sh --wipe first"
fi
SD="$CARBON_REPO/contrib/deploying/simple-docker-caddy"
# The bind-mounted scripts must be executable; that is a file mode, not a content change.
for f in "$SD/bin/secrets-entrypoint.sh" "$SD"/postgres/*.sh "$SD/envoy/docker-entrypoint.sh"; do
  [ -x "$f" ] || chmod +x "$f"
done

# ---- secrets (generated once, outside the repo) ----
S="$MFGR_CARBON_STATE/secrets"
mkdir -p "$S"; chmod 700 "$MFGR_CARBON_STATE" "$S"
put() { [ -s "$S/$1" ] || { umask 077; printf '%s' "$2" > "$S/$1"; }; }
put postgres_password "$(openssl rand -hex 24)"
printf 'postgres://authenticator:%s@postgres:5432/postgres' "$(cat "$S/postgres_password")" > "$S/postgrest_db_uri"
put session_secret "$(openssl rand -hex 32)"
put inngest_signing_key "$(openssl rand -hex 32)"
put inngest_event_key "$(openssl rand -hex 16)"
put smtp_password "unused-local-catcher"
put realtime_secret_key_base "$(openssl rand -hex 32)"
if [ ! -s "$S/jwt_secret" ]; then
  trio=$(bash "$SD/scripts/gen-supabase-keys.sh")
  put jwt_secret "$(printf '%s\n' "$trio" | sed -n 's/^SUPABASE_JWT_SECRET=//p')"
  put anon_key "$(printf '%s\n' "$trio" | sed -n 's/^SUPABASE_ANON_KEY=//p')"
  put service_role_key "$(printf '%s\n' "$trio" | sed -n 's/^SUPABASE_SERVICE_ROLE_KEY=//p')"
fi
for s in postgres_password postgrest_db_uri jwt_secret anon_key service_role_key session_secret \
         inngest_signing_key inngest_event_key smtp_password realtime_secret_key_base; do
  [ -s "$S/$s" ] || die "secret $s is empty"
done
chmod 644 "$S"/*  # read by non-root users inside the containers; the dir itself stays 700 on the host

# ---- images: Carbon's own Dockerfile, unmodified (heavy: ~8 GB RAM; one at a time) ----
build() {  # build <image> <docker build args...>
  local img="$1"; shift
  if docker image inspect "$img" >/dev/null 2>&1 && [ "${REBUILD:-0}" != 1 ]; then
    log "image $img present"
  else
    log "building $img (heavy)"
    docker build "$@" -t "$img" "$CARBON_REPO"
  fi
}
build "$CARBON_IMAGE_BOOTSTRAP" --target bootstrap
[ "$TIER" = full ] && build "$CARBON_IMAGE_ERP" --build-arg APP=erp

# ---- start, migrate + seed ----
profiles=(); [ "$TIER" = full ] && profiles=(--profile full)
log "starting services (tier $TIER)"
"${DC[@]}" "${profiles[@]}" up -d --wait postgres gotrue postgrest storage gateway
"${DC[@]}" "${profiles[@]}" up -d realtime
pgq() { "${DC[@]}" exec -T postgres psql -U supabase_admin -d postgres -tAc "$1"; }
log "waiting for Realtime to create its schema"
for _ in $(seq 1 90); do
  [ "$(pgq "SELECT to_regclass('realtime.messages') IS NOT NULL" 2>/dev/null)" = t ] && break
  sleep 2
done
[ "$(pgq "SELECT to_regclass('realtime.messages') IS NOT NULL")" = t ] \
  || die "realtime.messages never appeared; see: docker logs mfgr-carbon-realtime-1"
[ "$TIER" = full ] && "${DC[@]}" "${profiles[@]}" up -d inbucket redis inngest
log "applying Carbon migrations + seed (admin $ADMIN_EMAIL)"
printf '%s' "$CARBON_REF" > "$DB_REF_FILE"  # before: a half-applied run is still this version's
"${DC[@]}" "${profiles[@]}" --profile tools run --rm migrate
[ "$TIER" = full ] && "${DC[@]}" "${profiles[@]}" up -d --wait erp

# ---- test connection file (read by tests/test_carbon_db_*.py) ----
umask 077
cat > "$MFGR_CARBON_STATE/.env" <<EOF
CARBON_DSN=postgresql://postgres:$(cat "$S/postgres_password")@127.0.0.1:${MFGR_CARBON_PG_PORT}/postgres?sslmode=disable
CARBON_ERP_URL=${ERP_URL}
CARBON_SUPABASE_URL=${SUPABASE_URL}
EOF
log "wrote $MFGR_CARBON_STATE/.env"

companies=$(pgq 'SELECT count(*) FROM "company"' 2>/dev/null || echo "?")
log "companies: $companies"
if [ "$companies" = 0 ]; then
  if [ "$TIER" = full ]; then
    log "next: open $ERP_URL, sign in as $ADMIN_EMAIL (magic link in http://${MFGR_CARBON_HOST}:${MFGR_CARBON_MAIL_PORT}), finish onboarding to create the company"
  else
    log "no company yet: run 'up.sh full' and finish onboarding in the ERP, then rerun the tests"
  fi
fi
log "up: ERP $ERP_URL  API $SUPABASE_URL  Postgres 127.0.0.1:${MFGR_CARBON_PG_PORT}"
