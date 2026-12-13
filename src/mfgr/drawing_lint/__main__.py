"""python -m mfgr.drawing_lint SHEET.svg [--plan P] [--meta M] [--drawing D] [--geometry G] [--json]

Exit status: 0 when the sheet passes the linter's share of the gate, 1 when it
does not, 2 on bad input.
"""

from __future__ import annotations

import argparse
import json
import sys

from . import lint, verdict


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mfgr.drawing_lint", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("svg", nargs="?", help="drawing SVG (defaults to the drawing record's svg_path)")
    ap.add_argument("--plan", help="InspectionPlan JSON or the pipeline summary.json")
    ap.add_argument("--meta", help="part requirements JSON (examples/hero/*.meta.json)")
    ap.add_argument("--drawing", help="Drawing record JSON")
    ap.add_argument("--geometry", help="PartGeometry JSON")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    a = ap.parse_args(argv)
    try:
        found = lint(a.svg, plan=a.plan, meta=a.meta, drawing=a.drawing, geometry=a.geometry)
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    missing = [name for name, val in (("--plan", a.plan), ("--meta", a.meta),
                                      ("--geometry", a.geometry)) if not val]
    ok, counts = verdict(found)
    # A gate that never ran must not be reported as passed: absent required
    # evidence forces a non-passing verdict regardless of sheet findings.
    if missing:
        ok = False
    if a.json:
        payload = {"pass": ok, "counts": counts, "findings": [v.to_dict() for v in found]}
        if missing:
            payload["skipped"] = missing
            payload["evidence_missing"] = missing
        print(json.dumps(payload, indent=1, ensure_ascii=False))
    else:
        for v in found:
            print(v)
        if missing:
            print(f"SKIPPED checks: required evidence not provided: {', '.join(missing)}")
        print(f"{'PASS' if ok else 'FAIL'}  critical={counts['critical']} major={counts['major']} "
              f"minor={counts['minor']}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
