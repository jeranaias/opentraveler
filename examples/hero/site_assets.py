"""Site assets for the hero parts, from the real pipeline code.

Run from the repository root after ``make_all.py`` has written examples/hero/out/*.step:

    uv run python examples/hero/site_assets.py

For each part it writes, under examples/hero/out/<name>/:
  model.glb      mfgr.geometry.analyze() output (one node per B-rep face)
  geometry.json  face count, feature counts by kind, stock, bounding box
  outline.json   hidden-line projection along the part's thinnest axis: visible and
                 hidden edges as 2D polylines in mm, plus the view's true overall size
  pipeline.json  the routing and inspection stages (mfgr.pipeline, the configured shop,
                 demo shop by default, no shop history): operations with their times,
                 setups, characteristics, questions
and examples/hero/out/site.json with test counts per module (pytest --collect-only).
Nothing here is drawn by hand: every line and number comes from the STEP file or the
test suite.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
sys.path.insert(0, str(ROOT / "src"))

# Test files -> pipeline stage. A stage with no test files shows 0.
STAGES = {
    "geometry": ("mfgr.geometry", ["test_geometry_", "test_obb_", "test_prismatic_", "test_process_", "test_facility_", "test_shop_"]),
    "routing": ("mfgr.routing", ["test_routing_", "test_quote_", "test_traveler_"]),
    "inspection": ("mfgr.inspection", ["test_inspection_"]),
    "drawing": (
        "mfgr.drawing",
        [
            "test_drawing_", "test_all_items_", "test_composite_", "test_cylindrical_",
            "test_f4_", "test_harness_", "test_kit_", "test_machined_", "test_nest_",
            "test_source_", "test_tooling_", "test_view_", "test_general_", "test_installation_",
        ],
    ),
    "assembly": ("mfgr.assembly", ["test_assembly_", "test_bvh_", "test_swept_", "test_player_"]),
    "review": ("mfgr.api + web", ["test_api_", "test_mcp_", "test_model", "test_parts_", "test_wave_", "test_projects_"]),
    "carbon": ("mfgr.carbon", ["test_carbon_"]),
}


def _poly(edge, tol=0.15) -> list[float]:
    """Edge -> flat [x0, y0, x1, y1, ...] in mm, sampled finely enough for curves."""
    from build123d import GeomType

    if edge.geom_type == GeomType.LINE:
        ts = [0.0, 1.0]
    else:
        n = max(8, min(96, int(edge.length / 1.5)))
        ts = [i / n for i in range(n + 1)]
    pts = []
    for t in ts:
        p = edge.position_at(t)
        pts += [round(p.X, 2), round(p.Y, 2)]
    return pts


def _label(f) -> str:
    """Short drafting label from a feature's own params, e.g. 'through hole d30.0'."""
    p = f.params
    kind = f.kind.value.replace("_", " ")
    if "diameter" in p:
        return f"{kind} Ø{p['diameter']:.1f}" + (f" x {p['depth']:.1f} deep" if p.get("depth") else "")
    if f.kind.value in ("fillet",) and "radius" in p:
        return f"{kind} R{p['radius']:.1f}"
    if f.kind.value == "chamfer" and "width" in p:
        return f"{kind} {p['width']:.1f}"
    if "length" in p and "width" in p:
        return f"{kind} {p['length']:.1f} x {p['width']:.1f}" + (f" x {p['depth']:.1f}" if p.get("depth") else "")
    return kind


def outline(step: Path) -> dict:
    from build123d import Vector, import_step

    shape = import_step(str(step))
    bb = shape.bounding_box()
    size = [bb.size.X, bb.size.Y, bb.size.Z]
    axis = min(range(3), key=lambda i: size[i])  # look along the thinnest axis
    look = [Vector(1, 0, 0), Vector(0, -1, 0), Vector(0, 0, 1)][axis]
    up = (0, 0, 1) if axis != 2 else (0, 1, 0)
    c = bb.center()
    origin = c + look * (max(size) * 4)
    visible, hidden = shape.project_to_viewport(tuple(origin), viewport_up=up, look_at=tuple(c))
    vis = [_poly(e) for e in visible]
    hid = [_poly(e) for e in hidden]
    xs = [v for p in vis for v in p[0::2]]
    ys = [v for p in vis for v in p[1::2]]
    return {
        "view": ["along X", "along Y", "along Z"][axis],
        "bbox": [min(xs), min(ys), max(xs), max(ys)],
        "width_mm": round(max(xs) - min(xs), 1),
        "height_mm": round(max(ys) - min(ys), 1),
        "visible": vis,
        "hidden": hid,
    }


def _r(x: float) -> float:
    return round(float(x), 2)


def pipeline_summary(name: str, step: Path, geo) -> dict:
    """Routing + inspection for one hero part, as ``mfgr.pipeline`` drafts them."""
    from mfgr import pipeline

    meta = json.loads((HERE / f"{name}.meta.json").read_text(encoding="utf-8"))
    part = pipeline.part_from_meta(meta, str(step))
    shop = pipeline.load_shop()
    history = pipeline.load_history()
    routing = pipeline._draft_routing(part, geo, shop, history)
    plan = pipeline._draft_plan(part, geo, routing)
    ops = routing.operations
    chosen = next((a for a in routing.alternatives if a.chosen), None)
    chars = plan.characteristics
    return {
        "part_number": part.part_number,
        "revision": part.revision,
        "quantity": part.quantity,
        "shop": shop.name if hasattr(shop, "name") else None,
        "history_rows": len(history) if history else 0,
        "operations": [{
            "seq": o.seq, "work_center": o.work_center_id, "process": o.process_id,
            "description": o.description, "setup_min": _r(o.setup_min),
            "run_min": _r(o.run_min_per_part), "machine_min": _r(o.machine_min_per_part),
            "feature_ids": o.feature_ids, "characteristic_ids": o.inspection_characteristic_ids,
            "ready": o.confidence.ready, "reason": (o.confidence.reasons or [None])[0],
            "estimates": {k: _r(v) for k, v in o.confidence.estimates.items()},
        } for o in ops],
        "setups": chosen.setups if chosen else None,
        "setup_plan": chosen.label if chosen else None,
        "alternatives": [{"label": a.label, "setups": a.setups, "machine_min": _r(a.machine_min_per_part),
                          "cost_per_part": _r(a.cost_per_part), "lot": a.lot_quantity, "chosen": a.chosen}
                         for a in routing.alternatives],
        "setup_min_total": _r(sum(o.setup_min for o in ops)),
        "run_min_total": _r(sum(o.run_min_per_part for o in ops)),
        "machine_min_total": _r(sum(o.machine_min_per_part for o in ops)),
        "ops_flagged": sum(not o.confidence.ready for o in ops),
        "characteristics": len(chars),
        "characteristics_critical": sum(c.critical for c in chars),
        "characteristics_flagged": sum(not c.confidence.ready for c in chars),
        "characteristics_from_print": sum(c.source in ("drawing", "pmi") for c in chars),
        "inspection": [{
            "id": c.id, "description": c.description, "nominal": c.nominal, "plus": c.plus,
            "minus": c.minus, "unit": c.unit, "gauge": c.gauge, "critical": c.critical,
            "sampling": c.sampling.kind + (f" {c.sampling.n}" if c.sampling.n else ""),
            "source": c.source, "ready": c.confidence.ready, "count": c.count,
            "requirement": c.requirement, "feature_ids": c.feature_ids or ([c.feature_id] if c.feature_id else []),
        } for c in chars],
        "datums": len(plan.datums),
        "questions": routing.questions,
    }


def test_counts() -> dict:
    r = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider"],
                       cwd=ROOT, capture_output=True, text=True, timeout=900)
    per_file = Counter()
    for line in r.stdout.splitlines():
        m = re.match(r"tests/(test_[\w]+)\.py::", line)
        if m:
            per_file[m.group(1)] += 1
    stages = {}
    for key, (module, prefixes) in STAGES.items():
        n = sum(c for f, c in per_file.items() if any(f.startswith(p) for p in prefixes))
        stages[key] = {"module": module, "tests": n}
    return {"total": sum(per_file.values()), "stages": stages, "files": dict(sorted(per_file.items()))}


def main() -> int:
    from mfgr.geometry import analyze

    only = set(sys.argv[1:])
    steps = sorted(OUT.glob("*.step"))
    if not steps:
        print("no STEP files; run make_all.py first", file=sys.stderr)
        return 1
    for step in steps:
        name = step.stem
        if only and name not in only:
            continue
        d = OUT / name
        d.mkdir(exist_ok=True)
        g = analyze(str(step), str(d))
        kinds = Counter(f.kind for f in g.features)
        (d / "geometry.json").write_text(encoding="utf-8", data=json.dumps({
            "face_count": g.face_count,
            "feature_count": len(g.features),
            "features_by_kind": dict(sorted(kinds.items())),
            "stock": g.stock,
            "stock_size_mm": g.stock_size_mm,
            "volume_mm3": round(g.volume_mm3, 1),
            "bbox": g.bbox.model_dump(),
            "features": [{"id": f.id, "kind": f.kind.value, "label": _label(f), "face_ids": f.face_ids}
                         for f in g.features],
        }, indent=2, default=str))
        o = outline(step)
        (d / "outline.json").write_text(json.dumps(o, separators=(",", ":")))
        print(f"{name}: {g.face_count} faces, {len(g.features)} features, "
              f"outline {len(o['visible'])}+{len(o['hidden'])} edges {o['width_mm']}x{o['height_mm']} {o['view']}")
        ps = pipeline_summary(name, step, g)
        (d / "pipeline.json").write_text(json.dumps(ps, indent=1, default=str), encoding="utf-8")
        print(f"  {len(ps['operations'])} ops ({ps['ops_flagged']} flagged), {ps['setups']} setups, "
              f"{ps['characteristics']} characteristics, setup {ps['setup_min_total']} min, "
              f"machine {ps['machine_min_total']} min/part, {len(ps['questions'])} questions")
    tc = test_counts()
    (OUT / "site.json").write_text(json.dumps({
        "source_commit": os.environ.get("MAIN_COMMIT"),  # commit of the pipeline code that was run
        "date": datetime.date.today().isoformat(),
        "tests": tc,
    }, indent=2))
    print(f"tests: {tc['total']} collected; " + ", ".join(f"{k} {v['tests']}" for k, v in tc["stages"].items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
