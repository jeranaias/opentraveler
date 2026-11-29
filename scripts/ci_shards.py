"""Split the test suite into CI shards of about equal run time (.github/workflows/ci.yml).

    python3 scripts/ci_shards.py pick --shard K --of N [--durations .test_durations] < all-tests.txt > shard.txt
        Reads collected test ids (one per line) and writes shard K's. Longest test first, each to
        the shard with the least time so far, using the recorded seconds per test; a test with no
        record counts as the median. Deterministic: every shard job computes the same split.

    python3 scripts/ci_shards.py update junit-*.xml [--durations .test_durations]
        Rewrites the durations file from the shards' JUnit reports (the ci.yml test jobs upload
        them as test-durations-K artifacts). Run it when the shards drift apart.

Standard library only, so it runs before the project environment exists.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DURATIONS = ROOT / ".test_durations"


def load(path: Path) -> dict[str, float]:
    try:
        return {k: float(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        return {}


def pick(tests: list[str], shard: int, of: int, durations: dict[str, float]) -> list[str]:
    known = [durations[t] for t in tests if t in durations]
    default = statistics.median(known) if known else 1.0
    load_s = [0.0] * of
    owner: dict[str, int] = {}
    # longest first; ties broken by id so every job agrees
    for t in sorted(tests, key=lambda t: (-durations.get(t, default), t)):
        k = min(range(of), key=lambda i: (load_s[i], i))
        owner[t] = k
        load_s[k] += durations.get(t, default)
    print(f"shard {shard}/{of}: {sum(1 for t in tests if owner[t] == shard - 1)} tests, "
          f"~{load_s[shard - 1]:.0f}s of {sum(load_s):.0f}s ({len(known)}/{len(tests)} timed)", file=sys.stderr)
    return [t for t in tests if owner[t] == shard - 1]  # keep collection order inside the shard


def node_id(case: ET.Element) -> str | None:
    """pytest's JUnit classname is the module path with dots plus any class; rebuild the node id."""
    cls, name = case.get("classname") or "", case.get("name") or ""
    if not cls or not name:
        return None
    parts = cls.split(".")
    for i in range(len(parts), 0, -1):
        mod = Path(*parts[:i]).with_suffix(".py")
        if (ROOT / mod).is_file():
            return "::".join([mod.as_posix(), *parts[i:], name])
    return None


def update(reports: list[str], path: Path) -> int:
    out: dict[str, float] = {}
    for rep in reports:
        for case in ET.parse(rep).getroot().iter("testcase"):
            nid = node_id(case)
            if nid is not None:
                out[nid] = round(out.get(nid, 0.0) + float(case.get("time") or 0.0), 3)
    if not out:
        print("no test cases found in the reports", file=sys.stderr)
        return 1
    path.write_text(json.dumps(dict(sorted(out.items())), indent=1) + "\n", encoding="utf-8")
    print(f"wrote {path} ({len(out)} tests, {sum(out.values()):.0f}s)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("pick")
    a.add_argument("--shard", type=int, required=True)
    a.add_argument("--of", type=int, required=True)
    a.add_argument("--durations", default=str(DURATIONS))
    b = sub.add_parser("update")
    b.add_argument("reports", nargs="+")
    b.add_argument("--durations", default=str(DURATIONS))
    args = ap.parse_args()
    if args.cmd == "pick":
        if not 1 <= args.shard <= args.of:
            print("--shard must be 1..--of", file=sys.stderr)
            return 2
        tests = [ln.strip() for ln in sys.stdin if "::" in ln]
        sys.stdout.write("".join(t + "\n" for t in pick(tests, args.shard, args.of, load(Path(args.durations)))))
        return 0
    return update(args.reports, Path(args.durations))


if __name__ == "__main__":
    sys.exit(main())
