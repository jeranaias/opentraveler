#!/usr/bin/env bash
# Fallback test runner: native Windows Python on the test machine (use when WSL is down).
# usage: scripts/jtest-win.sh <run-name> [pytest args...]
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY (scripts/testhost.sh). The tree lands in
# %USERPROFILE%\mfgr-runs-win\<run-name>.<run-id>.<attempt> on the test machine.
set -euo pipefail

name="${1:?run name}"
shift || true

if ! [[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || [[ "$name" == *".."* ]]; then
  echo "error: invalid run name '$name' (allowed: ^[A-Za-z0-9][A-Za-z0-9._-]*$, no '..')" >&2
  exit 2
fi

root="$(git rev-parse --show-toplevel)"
cd "$root"
. "$root/scripts/testhost.sh"
ot_need

mkdir -p out
run_id="$$-$(date +%Y%m%d%H%M%S)"
raw="out/${name}.${run_id}.raw"
txt="out/${name}.${run_id}.txt"
lock_file="out/${name}.lock"

archive="$(mktemp "out/${name}.${run_id}.XXXXXX.tar.gz")"
raw_tmp=""
txt_tmp=""
lock_dir=""

cleanup() {
  rm -f "$archive"
  if [ -n "$raw_tmp" ]; then rm -f "$raw_tmp"; fi
  if [ -n "$txt_tmp" ]; then rm -f "$txt_tmp"; fi
  if [ -n "$lock_dir" ]; then rmdir "$lock_dir" 2>/dev/null || true; fi
}
trap cleanup EXIT

if command -v flock >/dev/null 2>&1; then
  exec 9>"$lock_file"
  flock 9
else
  lock_dir="out/${name}.lock.d"
  while ! mkdir "$lock_dir" 2>/dev/null; do
    sleep 1
  done
fi

# Exclude out/ explicitly in addition to .gitignore so untracked logs never re-enter the archive.
if ! git ls-files -co --exclude-standard -z -- . ':(exclude)out' ':(exclude)out/**' \
  | tar --null -T - -czf "$archive"; then
  echo "error: failed to create source archive" >&2
  exit 2
fi

args_b64="$(python3 -c 'import base64, json, sys; print(base64.b64encode(json.dumps(sys.argv[1:]).encode("utf-8")).decode("ascii"))' "$@")"
runner_b64="$(python3 -c 'import base64; code = "import base64,json,subprocess,sys\nargs=json.loads(base64.b64decode(sys.argv[2]).decode(\"utf-8\"))\nr=subprocess.run([sys.executable,\"-m\",\"pytest\",\"-q\",\"-p\",\"no:cacheprovider\",*args])\nprint(f\"JTEST_PYTEST_RC={r.returncode}\",flush=True)\nsys.exit(r.returncode)\n"; print(base64.b64encode(code.encode("utf-8")).decode("ascii"))')"
remote_base="%USERPROFILE%\\mfgr-runs-win\\${name}.${run_id}"

final_rc=1
for attempt in 1 2 3 4 5 6 7 8; do
  d="${remote_base}.${attempt}"
  raw_tmp="$(mktemp "out/${name}.${run_id}.XXXXXX.raw")"
  txt_tmp="$(mktemp "out/${name}.${run_id}.XXXXXX.txt")"

  ssh_rc=0
  remote_cmd="(if not exist \"$d\" mkdir \"$d\") && cd /d \"$d\" && tar -xzf - && set \"PYTHONUTF8=1\" && (uv sync --frozen -q --python 3.12 || (echo JTEST_SYNC_RC=1 && exit /b 91)) && uv run --no-sync python -c \"import base64,sys;exec(base64.b64decode(sys.argv[1]))\" $runner_b64 $args_b64"
  timeout -k 10 900 "${OT_SSH[@]}" "$remote_cmd" <"$archive" >"$raw_tmp" 2>&1 || ssh_rc=$?

  tr -cd '\11\12\15\40-\176' <"$raw_tmp" \
    | grep -avE '^(\*\* )?(WARNING: connection is not using a post-quantum|This session may be vulnerable.*store now|The server may need to be upgraded|See https://openssh\.com)' \
    >"$txt_tmp" || true

  mv -f "$raw_tmp" "$raw"
  mv -f "$txt_tmp" "$txt"
  raw_tmp=""
  txt_tmp=""

  pytest_rc="$(sed -n 's/^JTEST_PYTEST_RC=\([0-9][0-9]*\).*/\1/p' "$txt" | tail -n 1 || true)"
  sync_rc="$(sed -n 's/^JTEST_SYNC_RC=\([0-9][0-9]*\).*/\1/p' "$txt" | tail -n 1 || true)"

  if [ -n "$pytest_rc" ]; then
    final_rc="$pytest_rc"
    break
  fi
  if [ -n "$sync_rc" ]; then
    final_rc=91
    break
  fi
  if [ "$ssh_rc" -eq 124 ]; then
    final_rc=124
  elif [ -s "$txt" ] && ! grep -qE "kex_exchange|Connection closed by|Connection reset|MaxStartups|banner exchange" "$txt"; then
    final_rc="$ssh_rc"
    break
  else
    final_rc="${ssh_rc:-255}"
  fi
  sleep $((10 + RANDOM % 20))
done

tail -150 "$txt"
rm -f "$raw"
exit "$final_rc"
