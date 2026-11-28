"""Re-lint the sheets of a review_drawings.py run without regenerating them
(after a linter change). Run on the test machine:

    uv run python scripts/relint_drawings.py out/review/round-3
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "examples" / "hero"


def main(out: Path) -> int:
    from mfgr.drawing_lint import lint, verdict

    for d in sorted(p for p in out.iterdir() if p.is_dir()):
        svg = next(iter(sorted(d.glob("*_?.svg"))), None)
        if svg is None:
            continue
        mp = HERO / f"{d.name}.meta.json"
        meta = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else None
        found = lint(str(svg), plan=str(d / "plan.json"), meta=meta, drawing=str(d / "drawing.json"),
                     geometry=str(d / "geometry.json"))
        ok, counts = verdict(found)
        (d / "lint.json").write_text(json.dumps({"pass": ok, "counts": counts,
                                                 "findings": [v.to_dict() for v in found]}, indent=1,
                                                ensure_ascii=False), encoding="utf-8")
        print(f"{d.name:22s} {'PASS' if ok else 'FAIL'} {counts}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
