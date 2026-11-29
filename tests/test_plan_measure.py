"""Every plan row carries a structured Measure (what it measures, on which features,
from which datum or face, along which direction) that agrees with its description, on
all eight hero parts. The drawing places dimensions from it, never from the text."""

import importlib
import json
import re
import sys
from pathlib import Path

import pytest

from mfgr.model import Characteristic, InspectionPlan, Measure

ROOT = Path(__file__).resolve().parents[1]
HERO = ROOT / "examples" / "hero"
NAMES = sorted(p.name[:-10] for p in HERO.glob("*.meta.json"))

_FROM_DATUM = re.compile(r"\b(?:from|below|above|outside) datum ([A-Z])\b")
_FACE = {"left end face": "-x", "front face": "-y", "bottom face": "-z",
         "boss tip at X min": "-x", "boss tip at Y min": "-y", "boss tip at Z min": "-z"}


def _plan(name: str, tmp: Path) -> InspectionPlan:
    from build123d import export_step

    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.pipeline import part_from_meta
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    sys.path.insert(0, str(HERO))
    tmp.mkdir(parents=True, exist_ok=True)
    step = tmp / f"{name}.step"
    export_step(importlib.import_module(name).build(), str(step))
    part = part_from_meta(json.loads((HERO / f"{name}.meta.json").read_text(encoding="utf-8")), str(step))
    geo = analyze(str(step), str(tmp))
    return draft_plan(part, geo, draft_routing(part, geo, demo_shop()))


def _check(c: Characteristic) -> list[str]:
    m, d, bad = c.measure, c.description, []
    if m is None:
        return ["no measure"]
    if m.feature_ids != c.feature_ids:
        bad.append(f"feature ids {m.feature_ids} != {c.feature_ids}")
    if m.datums != c.datum_refs:
        bad.append(f"datums {m.datums} != {c.datum_refs}")
    expect = {"thread": "thread", "weld": "weld", "angle": "angle"}.get(c.kind or "")
    if expect and m.quantity != expect:
        bad.append(f"kind {c.kind} but quantity {m.quantity}")
    if "true position" in d and c.datum_refs and m.quantity != "position":
        bad.append(f"a true position row is {m.quantity}")
    cb = "counterbore" in d.split("[")[0]
    if c.kind in ("hole_diameter", "outside_diameter") and (m.quantity, m.what) != (
            "size", "cbore_diameter" if cb else "diameter") and not (m.what or "").endswith("_diameter"):
        bad.append(f"a diameter row is {m.quantity}/{m.what}")
    if c.kind == "depth" and (m.what, m.direction) != ("cbore_depth" if cb else "depth", "axial"):
        bad.append(f"a depth row is {m.what}/{m.direction}")
    if "PCD" in d and not c.datum_refs and c.kind == "position" and (m.quantity, m.what) != ("pitch", "pcd"):
        bad.append(f"a PCD row is {m.quantity}/{m.what}")
    hit = _FROM_DATUM.search(d)
    if c.kind == "position" and not c.datum_refs and hit:
        if (m.quantity, m.from_ref) != ("location", hit.group(1)):
            bad.append(f"located from datum {hit.group(1)} but measure says {m.quantity} from {m.from_ref}")
        if m.direction not in ("x", "y", "z"):
            bad.append(f"location without an axis: {m.direction}")
    face = next((v for k, v in _FACE.items() if f"from the {k}" in d), None)
    ax = re.search(r"\bposition ([XYZ]) ", d)
    if face and ax and "end face" in d:
        face = "-" + ax.group(1).lower()  # a turned part's end face lies across its own axis
    if face and c.kind == "position" and not c.datum_refs:
        if (m.quantity, m.from_face, m.from_ref) != ("location", face, None):
            bad.append(f"located from the {face} face but measure {m.quantity} {m.from_face} {m.from_ref}")
    if m.quantity == "location" and not (m.from_ref or m.from_face):
        bad.append("a location from nowhere")
    if "centre distance" in d and (m.quantity, m.what, m.from_ref) != ("location", "distance", c.feature_ids[0]):
        bad.append(f"a centre distance is {m.quantity}/{m.what} from {m.from_ref}")
    if c.count and c.count > 1 and (m.scope, m.n) != ("pattern", c.count):
        bad.append(f"{c.count}X but scope {m.scope} n {m.n}")
    if m.scope == "pattern" and len(m.feature_ids) != m.n and c.count:
        bad.append(f"pattern of {m.n} lists {len(m.feature_ids)} features")
    return bad


@pytest.mark.parametrize("name", NAMES)
def test_every_row_has_a_measure_that_agrees_with_it(tmp_path, name):
    plan = _plan(name, tmp_path)
    assert plan.characteristics
    bad = {c.id: (c.description, why) for c in plan.characteristics if (why := _check(c))}
    assert not bad, bad
    letters = {x.letter for x in plan.datums}
    for c in plan.characteristics:
        m = c.measure
        if m.from_ref and re.fullmatch(r"[A-Z]", m.from_ref):
            assert m.from_ref in letters, (c.id, m.from_ref)


def test_all_eight_heroes_are_covered():
    assert len(NAMES) == 8


def test_measure_is_optional_and_old_plans_load():
    """A plan written before Measure existed loads; a new one round-trips through JSON."""
    old = {"id": "C001", "description": "hole dia 10.00", "nominal": 10.0, "plus": 0.1, "minus": 0.1,
           "gauge": "pin gauge", "sampling": {"kind": "all"},
           "confidence": {"score": 0.95, "ready": True, "reasons": []}}
    c = Characteristic.model_validate(old)
    assert c.measure is None
    c2 = c.model_copy(update={"measure": Measure(quantity="location", feature_ids=["F001"], from_ref="C",
                                                 direction="x")})
    back = Characteristic.model_validate_json(c2.model_dump_json())
    assert back.measure == c2.measure and back.measure.scope == "individual"
    v = Measure(quantity="location", what="distance", feature_ids=["F1", "F2"], from_ref="F1",
                direction=(0.6, 0.8, 0.0))
    assert Measure.model_validate_json(v.model_dump_json()).direction == (0.6, 0.8, 0.0)
