"""Regenerate every review sheet, lint it, and render it for the visual check.

Run on the test machine from a tree that has both the drawing generator (mfgr.drawing)
and the linter (mfgr.drawing_lint):

    uv run --with pypdfium2 --with pillow python scripts/review_drawings.py --out out/review/round-2

For each hero part (examples/hero) and each test part (tests/test_drawing_parts)
it writes <out>/<name>/: the STEP, the sheet (SVG/PDF/DXF), geometry.json,
plan.json, drawing.json, lint.json, sheet.png (full sheet) and q1..q4.png
(quadrants at full resolution, for reading small text). <out>/summary.json and
<out>/summary.md collect the linter verdicts.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "examples" / "hero"
HERO_PARTS = ["robot_elbow_bracket", "gearbox_housing", "quad_motor_mount", "spindle_shaft", "sheet_enclosure",
              "heatsink_block", "pump_hub", "welded_bracket"]
TEST_PARTS = ["make_plate", "make_shaft", "make_bracket"]


def chain(part, step: str, out: Path, meta: dict | None = None):
    """The same chain the pipeline runs, with the part requirements (tolerances,
    notes) passed in wherever the generator accepts them."""
    import inspect

    from mfgr.drawing import draft_drawing
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    meta = meta or {}
    geo = analyze(step, str(out))
    routing = draft_routing(part, geo, demo_shop())
    kw = {}
    # a part built from its meta carries the requirements itself; passing the tolerances
    # again would add each row twice
    if not getattr(part, "requirements", None) and "engineer_tolerances" in inspect.signature(draft_plan).parameters:
        kw["engineer_tolerances"] = meta.get("tolerances")
    plan = draft_plan(part, geo, routing, **kw)
    kw = {"notes": meta.get("notes")} if "notes" in inspect.signature(draft_drawing).parameters else {}
    dwg = draft_drawing(part, step, geo, plan, str(out), **kw)
    for name, obj in (("geometry", geo), ("plan", plan), ("drawing", dwg)):
        (out / f"{name}.json").write_text(obj.model_dump_json(indent=1), encoding="utf-8")
    return geo, plan, dwg


def render(pdf: str, out: Path, dpi: int) -> None:
    import pypdfium2 as pdfium  # Apache-2.0 / BSD-3

    page = pdfium.PdfDocument(pdf)[0]
    page.render(scale=dpi / 2 / 72).to_pil().save(str(out / "sheet.png"))
    w, h = page.get_width() / 2, page.get_height() / 2
    # crop is (left, bottom, right, top) points trimmed from each edge
    for k, crop in enumerate(((0, h, w, 0), (w, h, 0, 0), (0, 0, w, h), (w, 0, 0, h)), 1):
        page.render(scale=dpi / 72, crop=crop).to_pil().save(str(out / f"q{k}.png"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--dpi", type=int, default=220)
    a = ap.parse_args()
    out_root = Path(a.out)
    out_root.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT / "tests"))
    sys.path.insert(0, str(HERO))
    from mfgr.drawing_lint import lint, verdict
    from mfgr.pipeline import part_from_meta

    names = HERO_PARTS + TEST_PARTS
    if a.only:
        names = [n for n in names if n in a.only.split(",")]
    summary = {}
    for name in names:
        out = out_root / name
        out.mkdir(parents=True, exist_ok=True)
        try:
            meta = None
            if name in HERO_PARTS:
                from build123d import export_step

                shape = importlib.import_module(name).build()
                meta = json.loads((HERO / f"{name}.meta.json").read_text(encoding="utf-8"))
                step = str(out / f"{name}.step")
                export_step(shape, step)
                # the print's requirements and notes (its datum reference frame) reach the
                # plan exactly as the pipeline reads a part meta
                part = part_from_meta(meta, step)
            else:
                import test_drawing_parts as tdp

                part, step, _, _ = getattr(tdp, name)(str(out))
                meta = {"part_number": part.part_number, "revision": part.revision}
            geo, plan, dwg = chain(part, step, out, meta)
            found = lint(dwg.svg_path, plan=plan, meta=meta, drawing=dwg, geometry=geo)
            ok, counts = verdict(found)
            (out / "lint.json").write_text(json.dumps({"pass": ok, "counts": counts,
                                                       "findings": [v.to_dict() for v in found]}, indent=1,
                                                      ensure_ascii=False), encoding="utf-8")
            render(dwg.pdf_path, out, a.dpi)
            summary[name] = {"part": part.part_number, "pass": ok, "counts": counts, "svg": dwg.svg_path,
                             "generator_ready": dwg.confidence.ready, "generator_reasons": dwg.confidence.reasons[:15]}
            print(f"{name:22s} {'PASS' if ok else 'FAIL'} {counts}", flush=True)
        except Exception as e:  # report and carry on with the other parts
            summary[name] = {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-2000:]}
            print(f"{name:22s} ERROR {type(e).__name__}: {e}", flush=True)
    (out_root / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    lines = ["| part | linter | critical | major | minor |", "|---|---|---|---|---|"]
    for name, s in summary.items():
        if "error" in s:
            lines.append(f"| {name} | ERROR | | | |")
        else:
            c = s["counts"]
            lines.append(f"| {name} ({s['part']}) | {'PASS' if s['pass'] else 'FAIL'} | {c['critical']} | "
                         f"{c['major']} | {c['minor']} |")
    (out_root / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
