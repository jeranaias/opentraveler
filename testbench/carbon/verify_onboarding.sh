#!/usr/bin/env bash
# Check, without a browser, that a signed-in user with no company can load every server
# route Carbon's onboarding uses (the failure mode: a refusal that destroys the session).
# Runs in WSL on the test machine against localhost only. Read-only: it creates no company.
#
#   bash testbench/carbon/verify_onboarding.sh
#
# Session: a one-time sign-in token for the test admin minted with GoTrue's admin API
# (service-role key from the local secrets), exchanged at Carbon's own /magic-link route.
set -uo pipefail
STATE="${MFGR_CARBON_STATE:-$HOME/.mfgr-carbon}"
API="http://localhost:${MFGR_CARBON_API_PORT:-54321}"
ERP="http://localhost:${MFGR_CARBON_ERP_PORT:-3010}"
EMAIL="${ADMIN_EMAIL:-admin@test.invalid}"
SVC="$(cat "$STATE/secrets/service_role_key")"
jar="$(mktemp)"; trap 'rm -f "$jar"' EXIT
fail=0

link=$(curl -s -X POST "$API/auth/v1/admin/generate_link" \
  -H "apikey: $SVC" -H "Authorization: Bearer $SVC" -H 'Content-Type: application/json' \
  -d "{\"type\":\"magiclink\",\"email\":\"$EMAIL\"}")
token=$(printf '%s' "$link" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("hashed_token") or d.get("properties",{}).get("hashed_token",""))')
[ -n "$token" ] || { echo "FAIL generate_link: $(printf '%s' "$link" | head -c 300)"; exit 1; }

# What the "Let's Build" button and /callback page do in a browser: GoTrue verifies the
# token and returns a session; Carbon's /callback action turns the refresh token into
# its own session cookie.
sess=$(curl -s -X POST "$API/auth/v1/verify" -H "apikey: $SVC" -H 'Content-Type: application/json' \
  -d "{\"type\":\"magiclink\",\"token_hash\":\"$token\"}")
read -r refresh uid < <(printf '%s' "$sess" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("refresh_token",""), (d.get("user") or {}).get("id",""))')
[ -n "$refresh" ] || { echo "FAIL verify: $(printf '%s' "$sess" | head -c 300)"; exit 1; }
code=$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' -c "$jar" -b "$jar" \
  -X POST "$ERP/callback" --data-urlencode "refreshToken=$refresh" --data-urlencode "userId=$uid" \
  --data-urlencode "redirectTo=/")
echo "callback -> $code"

check() {  # check <path> : must be 200, not a redirect to /login or /
  local out
  out=$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' -c "$jar" -b "$jar" "$ERP$1")
  case "$out" in
    200*) echo "ok   $1" ;;
    *) echo "FAIL $1 -> $out"; fail=1 ;;
  esac
}
for p in /onboarding/theme /onboarding/user /onboarding/company /onboarding/industry \
         /api/countries /onboarding/company; do
  check "$p"
done
n=$(curl -s -c "$jar" -b "$jar" "$ERP/api/countries" | python3 -c 'import json,sys
try: print(len(json.load(sys.stdin).get("data") or []))
except Exception: print(0)')
echo "countries returned: $n"; [ "$n" -gt 0 ] || fail=1
[ $fail = 0 ] && echo "ONBOARDING ROUTES OK" || echo "ONBOARDING ROUTES FAILED"
exit $fail
