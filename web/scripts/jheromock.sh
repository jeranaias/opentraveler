#!/usr/bin/env bash
# Regenerate the hero mock data (web/src/mock/hero/) on the test machine.
# Needs OT_TEST_HOST, OT_TEST_USER, OT_TEST_KEY, OT_TEST_WSL_DISTRO (scripts/testhost.sh).
# usage: [OT_MOCK_RUN=<name>] web/scripts/jheromock.sh [part,part,...]
# Streams the repo to the test machine's WSL ~/mfgr-runs/<run>, runs hero_mock.py there into
# /tmp/<run>-out. <run> is $OT_MOCK_RUN, else a fresh heromock-<time>-<pid>, so two callers never
# share a run or output directory.
# (real geometry, routing and inspection stages; HLR drawing; thumbnails) and
# copies the results back.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
cd "$root"
. "$root/scripts/testhost.sh"
ot_need OT_TEST_WSL_DISTRO
only="${1:-}"
run="${OT_MOCK_RUN:-heromock-$(date +%s)-$$}"
case "$run" in *[!A-Za-z0-9._-]*|"") echo "error: OT_MOCK_RUN must be letters, digits, . _ -" >&2; exit 2 ;; esac
dest="web/src/mock/hero"
mkdir -p "$dest"
remote=$(cat <<'EOF'
set -e
d=~/mfgr-runs/$RUN; mkdir -p $d; cd $d
tar -xzf -
export PATH=$HOME/.local/bin:$PATH OMP_NUM_THREADS=2
uv sync -q --python 3.12 >&2
out=/tmp/$RUN-out
rm -rf $out
uv run python web/scripts/hero_mock.py $out $ONLY >&2
tar -czf - -C $out --exclude=_step .
EOF
)
b64=$(printf %s "$remote" | base64 -w0)
tmp=$(mktemp -d)
git ls-files -co --exclude-standard -z | grep -zv '^web/src/mock/hero/' | tar --null -T - -czf "$tmp/in.tgz"
# the test machine drops connections under load: retry with backoff
for i in 1 2 3 4 5 6 7 8; do
  if "${OT_SSH[@]}"       "$OT_WSL env RUN=$run ONLY=$only B64=$b64 bash -lc 'eval \"\$(echo \$B64 | base64 -d)\"'"       < "$tmp/in.tgz" > "$tmp/out.tgz" 2> >(grep -av -i "post-quantum\|store now\|server may need" >&2)       && [ -s "$tmp/out.tgz" ]; then break; fi
  echo "attempt $i failed; retrying" >&2; sleep $((i * 40))
done
# a partial run (named parts) returns a summary of just those parts: keep the
# other parts' entries from the existing summary, in their order
[ -f "$dest/summary.json" ] && cp "$dest/summary.json" "$tmp/prev_summary.json"
tar -xzf "$tmp/out.tgz" -C "$dest"
if [ -n "$only" ] && [ -f "$tmp/prev_summary.json" ]; then
  py=$(command -v python3 || command -v python)
  "$py" - "$tmp/prev_summary.json" "$dest/summary.json" <<'PY'
import json
import sys
prev, cur = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:3])
merged = {k: cur.get(k, v) for k, v in prev.items()}
merged.update({k: v for k, v in cur.items() if k not in merged})
open(sys.argv[2], "w", encoding="utf-8").write(json.dumps(merged, indent=1))
PY
fi
rm -rf "$tmp"
ls -la "$dest"
