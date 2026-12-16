#!/usr/bin/env bash
# Serve the mock build from Windows-native node on the test machine, so it is
# reachable at http://<test-host>:5180 (a WSL listener is only on Windows
# localhost under WSL2 NAT). Run after `jbuild.sh` has built ~/mfgr-web/dist.
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY, OT_TEST_WSL_DISTRO (scripts/testhost.sh).
# Files go to %USERPROFILE%\mfgr-web on the Windows side.
# usage: web/scripts/jwinserve.sh
set -euo pipefail
. "$(cd "$(dirname "$0")/../.." && pwd)/scripts/testhost.sh"
ot_need OT_TEST_WSL_DISTRO
ssh_j() { ot_ssh "$@" 2>&1 | grep -v -i "post-quantum\|store now\|server may need"; }

# 1. WSL: stop the WSL preview (by its PID), copy dist + server to C:
wsl_script=$(cat <<'EOF'
old=$(ss -ltnp 'sport = :5180' | grep -o 'pid=[0-9]*' | cut -d= -f2 | head -1)
[ -n "$old" ] && kill "$old" 2>/dev/null && echo "stopped wsl preview $old" || true
win=$(wslpath "$(cmd.exe /c 'echo %USERPROFILE%' 2>/dev/null | tr -d '\r')")/mfgr-web
case "$win" in /mnt/?/*/mfgr-web) ;; *) echo "could not resolve the Windows profile: $win" >&2; exit 1 ;; esac
mkdir -p "$win/dist"
# copied over in place (no delete on a computed path); old hashed assets are harmless
cp -r ~/mfgr-web/dist/. "$win/dist/"
cp ~/mfgr-web/scripts/serve-dist.mjs "$win/serve-dist.mjs"
echo COPIED
EOF
)
b64=$(printf %s "$wsl_script" | base64 -w0)
ssh_j "$OT_WSL env B64=$b64 bash -lc 'eval \"\$(echo \$B64 | base64 -d)\"'"

# 2. Windows: stop whatever listens on 5180 (by PID), start node detached
ps_script=$(cat <<'EOF'
$ErrorActionPreference = 'SilentlyContinue'
Get-NetTCPConnection -LocalPort 5180 -State Listen | ForEach-Object {
  $p = Get-Process -Id $_.OwningProcess
  if ($p.ProcessName -eq 'node') { Stop-Process -Id $p.Id -Force; "stopped pid $($p.Id)" } else { "port 5180 held by $($p.ProcessName) pid $($p.Id); left alone" }
}
Start-Sleep -Milliseconds 500
$node = (Get-Command node).Source
$web = Join-Path $env:USERPROFILE 'mfgr-web'
$cmd = "`"$node`" `"$web\serve-dist.mjs`" `"$web\dist`" 5180 0.0.0.0 --public"
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $web }
"WIN_PID $($r.ProcessId)"
Start-Sleep -Seconds 2
try { "WIN_HTTP " + (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:5180/).StatusCode } catch { "WIN_HTTP failed" }
EOF
)
enc=$(printf %s "$ps_script" | iconv -f UTF-8 -t UTF-16LE | base64 -w0)
ssh_j "powershell -NoProfile -EncodedCommand $enc"
