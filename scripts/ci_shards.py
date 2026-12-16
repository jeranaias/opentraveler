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
import hashlib
import json
import math
import os
import re
import statistics
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DURATIONS = ROOT / ".test_durations"
MAX_REPORT_BYTES = 50 * 1024 * 1024
_ENTITY_DECL_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


def load(path: Path) -> dict[str, float]:
    raw_text = path.read_text(encoding="utf-8")
    data = json.loads(raw_text)
    if not isinstance(data, dict):
        raise ValueError(f"durations file {path} must contain a JSON object")
    out: dict[str, float] = {}
    for k, v in data.items():
        val = float(v)
        if not math.isfinite(val) or val < 0:
            raise ValueError(f"invalid duration for {k!r}: {v!r}")
        out[str(k)] = val
    return out


def pick(tests: list[str], shard: int, of: int, durations: dict[str, float]) -> list[str]:
    if not 1 <= shard <= of:
        raise ValueError(f"shard must be in 1..{of}, got {shard}")
    tests = list(dict.fromkeys(tests))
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


def node_id(case: ET.Element, _exists_cache: dict[Path, bool] | None = None) -> str | None:
    """pytest's JUnit classname is the module path with dots plus any class; rebuild the node id."""
    cls, name = case.get("classname") or "", case.get("name") or ""
    if not cls or not name:
        return None
    parts = [p for p in cls.split(".") if p]
    if not parts:
        return None
    cache = _exists_cache if _exists_cache is not None else {}
    for i in range(len(parts), 0, -1):
        try:
            mod = Path(*parts[:i]).with_suffix(".py")
        except ValueError:
            continue
        exists = cache.get(mod)
        if exists is None:
            exists = (ROOT / mod).is_file()
            cache[mod] = exists
        if exists:
            return "::".join([mod.as_posix(), *parts[i:], name])
    return None


def _parse_time(case: ET.Element) -> float:
    raw = case.get("time")
    if raw is None or raw == "":
        return 0.0
    try:
        v = float(raw)
    except (TypeError, ValueError):
        print(f"warning: invalid JUnit testcase time {raw!r}; treating as 0.0", file=sys.stderr)
        return 0.0
    if not math.isfinite(v) or v < 0:
        print(f"warning: non-finite/negative JUnit testcase time {raw!r}; treating as 0.0", file=sys.stderr)
        return 0.0
    return v


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_name = fh.name
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)


def update(reports: list[str], path: Path) -> int:
    out: dict[str, float] = {}
    exists_cache: dict[Path, bool] = {}
    seen_reports: set[Path] = set()
    for rep in dict.fromkeys(reports):
        rep_path = Path(rep)
        try:
            resolved = rep_path.resolve()
            if resolved in seen_reports:
                continue
            seen_reports.add(resolved)
            size = rep_path.stat().st_size
            if size > MAX_REPORT_BYTES:
                print(f"warning: skipping oversized JUnit report {rep} ({size} bytes)", file=sys.stderr)
                continue
            xml_text = rep_path.read_text(encoding="utf-8")
            if _ENTITY_DECL_RE.search(xml_text):
                print(f"warning: skipping JUnit report {rep} with DOCTYPE/ENTITY declaration", file=sys.stderr)
                continue
            root = ET.fromstring(xml_text)
        except (OSError, ET.ParseError, ValueError) as exc:
            print(f"warning: skipping invalid JUnit report {rep}: {exc}", file=sys.stderr)
            continue
        for case in root.iter("testcase"):
            nid = node_id(case, exists_cache)
            if nid is not None:
                dur = _parse_time(case)
                out[nid] = round(max(out.get(nid, 0.0), dur), 3)
    if not out:
        print("no test cases found in the reports", file=sys.stderr)
        return 1
    _atomic_write_text(path, json.dumps(dict(sorted(out.items())), indent=1) + "\n")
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
        dur_path = Path(args.durations)
        try:
            durations = load(dur_path)
            dur_sha = hashlib.sha256(dur_path.read_bytes()).hexdigest()[:12]
        except (OSError, ValueError) as exc:
            print(f"error: failed to load durations {dur_path}: {exc}", file=sys.stderr)
            return 2
        print(f"durations sha256={dur_sha} ({len(durations)} entries)", file=sys.stderr)
        tests: list[str] = []
        dropped = 0
        for raw in sys.stdin:
            ln = raw.strip()
            if not ln:
                continue
            if "::" in ln:
                tests.append(ln)
            else:
                dropped += 1
        if dropped:
            print(f"warning: dropped {dropped} stdin line(s) missing '::'", file=sys.stderr)
        if not tests:
            print("error: no test node ids read from stdin", file=sys.stderr)
            return 3
        sys.stdout.write("".join(t + "\n" for t in pick(tests, args.shard, args.of, durations)))
        return 0
    return update(args.reports, Path(args.durations))


if __name__ == "__main__":
    sys.exit(main())
