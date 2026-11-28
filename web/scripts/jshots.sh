#!/usr/bin/env bash
# Headless screenshots of the mock preview on the test machine (run jbuild.sh serve first).
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY, OT_TEST_WSL_DISTRO (scripts/testhost.sh).
# usage: web/scripts/jshots.sh <local-out-dir>
# Installs Playwright + Chromium in the test machine's WSL ~/mfgr-web-shots (outside the
# repo), runs scripts/shots.mjs against http://127.0.0.1:5180 and copies the
# PNGs back as a tarball.
set -euo pipefail
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/testhost.sh"
ot_need OT_TEST_WSL_DISTRO
out="${1:?local output dir}"
mkdir -p "$out"
remote=$(cat <<'EOF'
set -e
. ~/.nvm/nvm.sh >/dev/null; nvm use 22 >/dev/null
mkdir -p ~/mfgr-web-shots/out && cd ~/mfgr-web-shots
[ -f package.json ] || npm init -y >/dev/null
npm ls playwright >/dev/null 2>&1 || npm i -s playwright@1.49.1 --no-audit --no-fund >&2
npx playwright install chromium >&2 2>&1
echo "$SHOTS" | base64 -d | gunzip > shots.mjs
rm -f out/*.png
timeout 150 node shots.mjs http://127.0.0.1:5180 out >&2 || echo "shots.mjs failed" >&2
tar -czf - -C out .
EOF
)
b64=$(printf %s "$remote" | base64 -w0)
shots=$(gzip -9c < "$(dirname "$0")/shots.mjs" | base64 -w0)
tgz=$(mktemp)
trap 'rm -f "$tgz"' EXIT
# the test machine drops connections under load: retry with backoff
for i in 1 2 3 4 5 6; do
  "${OT_SSH[@]}" \
    "$OT_WSL env B64=$b64 SHOTS=$shots bash -lc 'eval \"\$(echo \$B64 | base64 -d)\"'" \
    > "$tgz" 2> >(grep -v -i "post-quantum\|store now\|server may need" >&2) || true
  [ -s "$tgz" ] && break
  echo "connection attempt $i failed; retrying" >&2
  sleep $((i * 45))
done
tar -xzf "$tgz" -C "$out"
ls "$out"
