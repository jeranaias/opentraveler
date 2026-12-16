"""python -m mfgr.drawing_lint SHEET.svg [--plan P] [--meta M] [--drawing D] [--geometry G] [--json]

Exit status: 0 when the sheet passes the linter's share of the gate, 1 when it
does not, 2 on bad input.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import sys
import xml.etree.ElementTree as ET

from . import MAX_SVG_BYTES, _resolve_lint_svg_path, lint, load_json, verdict

SCHEMA_VERSION = "opentraveler.drawing_lint/1"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mfgr.drawing_lint", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("svg", nargs="?", help="drawing SVG (defaults to the drawing record's svg_path)")
    ap.add_argument("--plan", help="InspectionPlan JSON or the pipeline summary.json")
    ap.add_argument("--meta", help="part requirements JSON (examples/hero/*.meta.json)")
    ap.add_argument("--drawing", help="Drawing record JSON")
    ap.add_argument("--geometry", help="PartGeometry JSON")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    ap.add_argument("--require-evidence", action="store_true",
                    help="fail when any of --plan, --meta, or --geometry is absent")
    a = ap.parse_args(argv)
    try:
        d = load_json(a.drawing)
        svg_path = _resolve_lint_svg_path(a.svg, drawing=a.drawing, drawing_dict=d, root=None, max_bytes=MAX_SVG_BYTES)
        svg_sha256 = hashlib.sha256(svg_path.read_bytes()).hexdigest()
        found = lint(str(svg_path), plan=a.plan, meta=a.meta, drawing=d, geometry=a.geometry)
        missing = [name for name, val in (("--plan", a.plan), ("--meta", a.meta),
                                          ("--geometry", a.geometry)) if not val]
        ok, counts = verdict(found)
        if a.require_evidence and missing:
            ok = False
        if a.json:
            drawing_id = (
                (d.get("part_number") or d.get("id")) if isinstance(d, dict) else None
            ) or svg_path.stem
            payload = {
                "schema": SCHEMA_VERSION,
                "svg_sha256": svg_sha256,
                "drawing_id": str(drawing_id),
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "pass": ok,
                "counts": counts,
                "findings": [v.to_dict() for v in found],
            }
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
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
