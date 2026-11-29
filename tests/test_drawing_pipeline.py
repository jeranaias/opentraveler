"""Drawings driven by the real geometry -> routing -> inspection chain, on the
test parts and the hero example parts. Outputs land in out/drawing/pipeline/ and
out/drawing/hero/ for review."""

from __future__ import annotations

import re

import importlib
import json
import sys
from pathlib import Path

import pytest

from test_drawing_parts import OUT, check_outputs, make_bracket, make_plate, make_shaft

from mfgr.model import PartInput

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "examples" / "hero"
HERO_PARTS = ["robot_elbow_bracket", "gearbox_housing", "quad_motor_mount", "spindle_shaft", "sheet_enclosure",
              "heatsink_block", "pump_hub", "welded_bracket"]
GOLDEN = ROOT / "tests" / "golden" / "drawing"


def published_sheets() -> set[str]:
    """The sheets docs/status/drawings.json lists as passed: the site shows them as checked."""
    status = ROOT / "docs" / "status" / "drawings.json"
    if not status.exists():
        return set()
    return {p["sheet"] for p in json.loads(status.read_text(encoding="utf-8")).get("passed", [])}


def assert_golden(name: str, plan, dwg) -> None:
    """A published sheet still says what was checked: the same plan rows, and each printed
    dimension with the same characteristic, balloon, view and text (no coordinates, so a layout
    move passes). tests/golden/drawing/<name>.json is the drawing matrix's golden.json
    (scripts/review_drawings.py); after a reviewed change, refresh it with
    scripts/scoreboard.py golden <matrix artifacts>."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from review_drawings import golden
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    want = json.loads((GOLDEN / f"{name}.json").read_text(encoding="utf-8"))
    got = golden(plan, dwg)
    key = lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False)  # noqa: E731
    gone = sorted({key(x) for x in want["dimensions"]} - {key(x) for x in got["dimensions"]})
    new = sorted({key(x) for x in got["dimensions"]} - {key(x) for x in want["dimensions"]})
    rows = [f"{c['id']}: {c['description']}" for c in want["characteristics"] if c not in got["characteristics"]]
    rows += [f"now {c['id']}: {c['description']}" for c in got["characteristics"] if c not in want["characteristics"]]
    msg = (f"{name} is published as checked (docs/status/drawings.json) but its sheet now says something else.\n"
           f"rows changed: {rows[:10]}\ndimensions gone: {gone[:10]}\ndimensions new: {new[:10]}\n"
           "If the change is intended and the checker has re-reviewed the sheet, refresh "
           f"tests/golden/drawing/{name}.json from the drawing matrix (scripts/scoreboard.py golden).")
    assert got == want, msg


def run_chain(part: PartInput, step: str, out: str, meta: dict | None = None):
    from mfgr.drawing import draft_drawing
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    geo = analyze(step, out)
    routing = draft_routing(part, geo, demo_shop())
    meta = meta or {}
    # a part read from its meta carries the print's requirements and notes (its DRF)
    plan = draft_plan(part, geo, routing) if part.requirements else         draft_plan(part, geo, routing, engineer_tolerances=meta.get("tolerances"))
    dwg = draft_drawing(part, step, geo, plan, out, notes=meta.get("notes"))
    summary = {
        "part": part.part_number, "ready": dwg.confidence.ready, "checks": dwg.checks,
        "reasons": dwg.confidence.reasons, "scale": dwg.confidence.estimates.get("scale"),
        "characteristics": len(plan.characteristics), "dimensions": len(dwg.dimensions),
        "features": [f"{f.id} {f.kind.value} {f.params}" for f in geo.features],
        "plan": [f"{c.id} {c.feature_id} {c.description} {c.nominal} {c.unit}" for c in plan.characteristics],
        # what each balloon sits on, for a reviewer to check against the plan row
        "bindings": [{"characteristic": d.characteristic_id, "balloon": d.balloon, "view": d.view, "text": d.text}
                     for d in dwg.dimensions if d.characteristic_id],
        "datums": [{"letter": d.letter, "kind": d.kind, "feature": d.feature_id, "source": d.source, "note": d.note}
                   for d in plan.datums],
    }
    Path(out, "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    # the full plan (row sources, datum refs) for the drawing linter's --plan
    Path(out, "plan.json").write_text(plan.model_dump_json(indent=1), encoding="utf-8")
    return geo, plan, dwg


def assert_complete(dwg, plan):
    check_outputs(dwg)
    assert dwg.checks["views_present"], dwg.confidence.reasons
    assert dwg.checks["outputs_valid"], dwg.confidence.reasons
    shown = {d.characteristic_id: d.balloon for d in dwg.dimensions if d.characteristic_id}
    for c in plan.characteristics:
        assert shown.get(c.id), c.id  # every characteristic is on the sheet with its balloon
    nums = sorted(set(shown.values()))
    assert nums == list(range(1, len(nums) + 1))
    if not dwg.confidence.ready:
        assert dwg.confidence.reasons  # never not-ready without saying why


@pytest.mark.parametrize("maker", [make_plate, make_shaft, make_bracket], ids=["plate", "shaft", "bracket"])
def test_chain_on_test_parts(tmp_path, maker):
    part, step, _, _ = maker(str(tmp_path))
    out = OUT / "pipeline" / part.part_number
    out.mkdir(parents=True, exist_ok=True)
    geo, plan, dwg = run_chain(part, step, str(out))
    assert_complete(dwg, plan)


@pytest.mark.timeout(450)  # the enclosure's drawing step alone takes ~225 s on CI (drawing run 46264848571)
@pytest.mark.parametrize("name", HERO_PARTS)
def test_hero_parts(tmp_path, name):
    if not (HERO / f"{name}.py").exists():
        pytest.skip("hero parts not present")
    sys.path.insert(0, str(HERO))
    try:
        mod = importlib.import_module(name)
        shape = mod.build()
    finally:
        sys.path.remove(str(HERO))
    from build123d import export_step

    meta = json.loads((HERO / f"{name}.meta.json").read_text(encoding="utf-8"))
    out = OUT / "hero" / name
    out.mkdir(parents=True, exist_ok=True)
    step = str(out / f"{name}.step")
    export_step(shape, step)
    from mfgr.pipeline import part_from_meta

    part = part_from_meta(meta, step)
    geo, plan, dwg = run_chain(part, step, str(out), meta)
    assert_complete(dwg, plan)
    est = dwg.confidence.estimates
    if "choose:relint" in est:  # MFGR_DRAWING_V2=choose: the chooser's score is the written sheet's
        assert est["choose:relint"] == est["choose:score"], est
        assert est["choose:score"] <= est["choose:v1"], est
    # every stated tolerance is on the sheet, with its limits or fit
    for t in meta.get("tolerances", []):
        c = next((c for c in plan.characteristics if c.description.lower().startswith(t["feature"].lower())
                  or (abs(c.nominal - t["nominal"]) < 0.01 and abs(c.plus - abs(t["plus"])) < 1e-9
                      and abs(c.minus - abs(t["minus"])) < 1e-9)), None)
        tm = re.search(r"\bM\d+(?:\.\d+)?x\d+(?:\.\d+)?(?:-\w+)?", t["feature"])
        if c is None and tm:  # a tapped hole: the thread characteristic of its tap-drill hole
            c = next((c for c in plan.characteristics if f"thread {tm.group(0)}" in c.description), None)
        assert c is not None, t
        assert any(d.characteristic_id == c.id for d in dwg.dimensions), (t, c.id)
    if name in published_sheets():
        assert_golden(name, plan, dwg)
