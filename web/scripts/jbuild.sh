#!/usr/bin/env bash
# Build and type-check the web UI on the test machine (never on the laptop).
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY, OT_TEST_WSL_DISTRO (scripts/testhost.sh).
# usage: web/scripts/jbuild.sh [serve]
#   Streams web/ (tracked + untracked, minus .gitignore) to the test machine's WSL
#   ~/mfgr-web, installs deps with a user-level nvm Node 22, runs the
#   type-check, the API build and the mock build. With "serve", starts
#   `vite preview` of the mock build on :5180 in the background.
set -euo pipefail
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/testhost.sh"
ot_need OT_TEST_WSL_DISTRO
cd "$(dirname "$0")/.."
mode="${1:-build}"
remote=$(cat <<'EOF'
set -e
export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] || curl -fsSL https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.1/install.sh | bash >/dev/null 2>&1
. "$NVM_DIR/nvm.sh"
nvm ls 22 >/dev/null 2>&1 || nvm install 22 >/dev/null 2>&1
nvm use 22 >/dev/null
echo "node $(node -v) npm $(npm -v)"
mkdir -p ~/mfgr-web && cd ~/mfgr-web && tar -xzf -
npm install --no-audit --no-fund --loglevel=error
npm run -s typecheck && echo TYPECHECK_OK
npm run -s build > /tmp/mfgr-web-build.log 2>&1 && echo BUILD_API_OK || { tail -30 /tmp/mfgr-web-build.log; exit 1; }
npm run -s build:mock 2>&1 | tail -8
echo BUILD_MOCK_OK
if [ "$MODE" = serve ]; then
  old=$(ss -ltnp 'sport = :5180' | grep -o 'pid=[0-9]*' | cut -d= -f2 | head -1)
  [ -n "$old" ] && kill "$old" 2>/dev/null || true
  nohup setsid npx vite preview --host 0.0.0.0 --port 5180 --strictPort > /tmp/mfgr-web-preview.log 2>&1 < /dev/null &
  echo $! > /tmp/mfgr-web-preview.pid
  sleep 3
  echo "PREVIEW_PID $(cat /tmp/mfgr-web-preview.pid)"
  curl -s -o /dev/null -w "PREVIEW_HTTP %{http_code}\n" http://127.0.0.1:5180/ || true
fi
EOF
)
# the remote script travels base64-encoded: stdin carries the tarball, and
# cmd.exe on the far side mangles multi-line commands
b64=$(printf %s "$remote" | base64 -w0)
tgz=$(mktemp)
trap 'rm -f "$tgz"' EXIT
git ls-files -co --exclude-standard -z . | tar --null -T - -czf "$tgz"
# the test machine drops connections under load: retry the connection with backoff
for i in 1 2 3 4 5 6; do
  out=$("${OT_SSH[@]}" \
    "$OT_WSL env MODE=$mode B64=$b64 bash -lc 'eval \"\$(echo \$B64 | base64 -d)\"'" \
    < "$tgz" 2>&1 | grep -v -i "post-quantum\|store now\|server may need") || true
  printf '%s\n' "$out"
  case "$out" in *"node v"*) break ;; esac
  echo "connection attempt $i failed; retrying" >&2
  sleep $((i * 45))
done
