"""python -m testbench.report --parts <synth dir> [--run <e2e run dir>] [--golden <dir>] [--out <dir>]"""

import argparse
from pathlib import Path
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m testbench.report")
    ap.add_argument("--parts", required=True)
    ap.add_argument("--run")
    ap.add_argument("--golden")
    ap.add_argument("--out")
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args(argv)

    parts_p = Path(a.parts)
    if not parts_p.is_dir():
        ap.error(f"--parts must be an existing directory: {a.parts}")
    if a.run is not None and not Path(a.run).is_dir():
        ap.error(f"--run must be an existing directory: {a.run}")
    if a.golden is not None and not Path(a.golden).is_dir():
        ap.error(f"--golden must be an existing directory: {a.golden}")
    if a.workers < 1:
        ap.error(f"--workers must be >= 1, got {a.workers}")

    try:
        from testbench.report.build import build
    except ImportError as exc:
        print(
            f"error: cannot load report builder ({exc}); ensure optional dependencies numpy and build123d/OCCT are installed",
            file=sys.stderr,
        )
        return 2

    try:
        out_html = build(a.parts, a.run, golden=a.golden, out=a.out, workers=a.workers)
    except Exception as exc:  # noqa: BLE001 - report CLI failures cleanly via stderr and exit code
        print(f"error: report build failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(out_html)
    return 0


if __name__ == "__main__":
    sys.exit(main())
