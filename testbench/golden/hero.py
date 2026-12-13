"""Regression report for the hero example parts (examples/hero): what a machinist
would look at first.

    python -m testbench.golden.hero [--out runs/hero] [--only robot_elbow_bracket,...] [--features]

Per part: the operation list, mill setups, machine minutes, characteristic count
(and how many are ready), open questions, and the features each mill setup took.
Writes ``<out>/hero_results.json``. Builds the STEP from the example's build123d
script when ``<out>/<name>/<name>.step`` is missing.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERO = ROOT / "examples" / "hero"


def hero_names() -> list[str]:
    return sorted(p.name[: -len(".meta.json")] for p in HERO.glob("*.meta.json"))


def build_step(name: str, out: Path) -> Path:
    step = out / f"{name}.step"
    if step.exists():
        return step
    if str(HERO) not in sys.path:
        sys.path.insert(0, str(HERO))
    from _common import save, valid  # type: ignore[import-not-found]

    shape = importlib.import_module(name).build()
    if not valid(shape):
        raise RuntimeError(f"{name}: generated shape is not valid")
    return save(shape, name, out)


def _unit_scale(val: float, unit: str) -> tuple[float, str]:
    u = (unit or "mm").strip().lower()
    if u == "in":
        return float(val) * 25.4, "mm"
    if u in ("rad", "radian", "radians"):
        import math
        return math.degrees(float(val)), "deg"
    if u in ("deg", "degree", "degrees"):
        return float(val), "deg"
    return float(val), u


def _requirement_carried(req, chars) -> bool:
    r_plus, r_unit = _unit_scale(req.plus, getattr(req, "unit", "mm"))
    r_minus, _ = _unit_scale(req.minus, getattr(req, "unit", "mm"))
    tol = 1e-3 if r_unit == "deg" else 1e-6
    for c in chars:
        if getattr(c, "requirement", None) != req.feature:
            continue
        c_plus, c_unit = _unit_scale(c.plus, getattr(c, "unit", "mm"))
        c_minus, _ = _unit_scale(c.minus, getattr(c, "unit", "mm"))
        if c_unit == r_unit and abs(c_plus - r_plus) <= tol and abs(c_minus - r_minus) <= tol:
            return True
    return False


def _validate_default_meta(meta: dict, shop) -> dict:
    codes = {m.code for m in shop.materials}
    if meta.get("material") not in codes:
        raise ValueError(f"default demo meta material {meta.get('material')!r} not stocked in demo shop")
    return meta


def run_part(name: str, out: Path, features: bool = False, step_path: str | None = None) -> dict:
    from mfgr.pipeline import PipelineError, Stages, load_shop, part_from_meta, run

    from testbench.e2e import _placeholder_drawing
    from testbench.metrics import routing_rows
    from testbench.stages import NOT_MERGED, probe

    shop = load_shop()
    if step_path:  # any STEP: demo-shop defaults aligned with meta schema
        meta = _validate_default_meta(
            {"part_number": name.upper(), "revision": "A", "description": name, "material": "AL6061-T6",
             "quantity": 20, "finish": "none"},
            shop,
        )
    else:
        meta = json.loads((HERO / f"{name}.meta.json").read_text(encoding="utf-8"))
    d = out / name
    d.mkdir(parents=True, exist_ok=True)
    step = Path(step_path) if step_path else build_step(name, d)
    part = part_from_meta(meta, str(step))

    st = Stages()
    if probe("drawing")[1]:
        st = st.with_(draft_drawing=lambda p, *_a: _placeholder_drawing(p, f"drawing {NOT_MERGED}"))
    t0 = time.time()
    try:
        dr = run(part, str(d / "draft"), stages=st, draft_id=f"hero-{name}", shop=shop)
    except PipelineError as e:
        return {"name": name, "part_number": part.part_number, "error": f"{e.stage}: {e.cause}"[:400]}
    rows = routing_rows(dr.routing.model_dump(mode="json"), shop.model_dump(mode="json"))
    mills = [r for r in rows if r["kind"] in ("mill_3ax", "mill_5ax", "lathe")]
    chars = dr.inspection.characteristics
    geo = dr.geometry
    res = {
        "name": name, "part_number": part.part_number, "seconds": round(time.time() - t0, 1),
        "stock": f"{geo.stock.value} {' x '.join(f'{x:g}' for x in geo.stock_size_mm)}",
        "ops": [f"{r['seq']} {r['kind']} {r['description']}" for r in rows],
        "machining_setups": len(mills),
        "machine_min": round(sum(r["machine_min"] for r in mills), 2),
        "setup_min": round(sum(r["setup_min"] for r in rows), 1),
        "characteristics": len(chars),
        "ready_characteristics": sum(c.confidence.ready for c in chars),
        "pmi_tolerances": sum(1 for f in geo.features if f.tolerance is not None and f.tolerance.source == "pmi"),
        "questions": list(dr.routing.questions),
        "features": len(geo.features),
        "has_pmi": geo.has_pmi,
        "routing_reasons": sorted({x for r in rows for x in r["reasons"]}),
        "ready_ops": sum(1 for r in rows if r["ready"]),
        "critical_characteristics": sum(c.critical for c in chars),
        "requirements": len(part.requirements),
        "requirements_carried": sum(1 for r in part.requirements if _requirement_carried(r, chars)),
        "requirements_unlocated": [c.requirement for c in chars
                                   if c.requirement and c.feature_id is None and not c.feature_ids],
        "datums": [f"{d.letter} {d.kind} {d.feature_id or '-'} ({d.note})" for d in dr.inspection.datums],
        "alternatives": [f"{'*' if a.chosen else ' '} {a.label}: {a.setups} setups, {a.machine_min_per_part} min, "
                         f"{a.cost_per_part}/part @ {a.lot_quantity}" for a in dr.routing.alternatives],
        "bodies": geo.bodies,
    }
    if features:
        res["feature_list"] = [
            f"{f.id} {f.kind.value} axis={None if f.axis is None else (f.axis.x, f.axis.y, f.axis.z)} "
            f"params={ {k: round(v, 3) for k, v in f.params.items()} }" for f in geo.features]
        res["char_list"] = [f"{c.id} {c.description} {c.nominal:g} +{c.plus:g}/-{c.minus:g} {c.gauge}"
                            for c in chars]
        res["op_features"] = {o.seq: o.feature_ids for o in dr.routing.operations if o.feature_ids}
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m testbench.golden.hero")
    ap.add_argument("--out", default=str(ROOT / "out" / "hero-bench"))
    ap.add_argument("--only", default="")
    ap.add_argument("--features", action="store_true", help="include feature / characteristic lists")
    ap.add_argument("--no-hero", action="store_true", help="only the --step files")
    ap.add_argument("--step", action="append", default=[], help="extra STEP file (name=path), drafted with demo defaults")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    names = [n for n in a.only.split(",") if n] or ([] if a.no_hero else hero_names())
    step_jobs: list[tuple[str, str]] = []
    for x in a.step:
        if "=" not in x:
            ap.error(f"invalid --step entry {x!r}: expected name=path")
        name_part, path_part = x.split("=", 1)
        if not name_part.strip() or not path_part.strip():
            ap.error(f"invalid --step entry {x!r}: expected non-empty name=path")
        step_jobs.append((name_part.strip(), path_part.strip()))
    jobs = [(n, None) for n in names] + step_jobs
    results = []
    for n, path in jobs:
        try:
            r = run_part(n, out, a.features, path)
        except Exception as e:  # noqa: BLE001 - one part failing must not hide the rest
            r = {"name": n, "error": f"{type(e).__name__}: {e}"[:400]}
        results.append(r)
        print(f"== {n} {r.get('part_number', '')}")
        if r.get("error"):
            print("  error:", r["error"])
            continue
        print(f"  stock {r['stock']}; setups {r['machining_setups']}; machine {r['machine_min']} min; "
              f"chars {r['characteristics']} ({r['ready_characteristics']} ready); features {r['features']}; "
              f"pmi {r['has_pmi']}")
        print(f"  critical {r['critical_characteristics']}; requirements {r['requirements_carried']}/"
              f"{r['requirements']} carried; unlocated {r['requirements_unlocated']}; bodies {r['bodies']}; "
              f"ready ops {r['ready_ops']}")
        print("  DRF:", "; ".join(r["datums"]))
        for x in r["alternatives"]:
            print("  alt", x)
        for o in r["ops"]:
            print("   ", o)
        for q in r["questions"]:
            print("  Q:", q)
        if a.features:
            for x in r["feature_list"]:
                print("   F", x)
            for s, ids in r["op_features"].items():
                print("   op", s, ids)
            for x in r["char_list"]:
                print("   C", x)
    (out / "hero_results.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
