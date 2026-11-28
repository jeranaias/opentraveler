"""The quad motor mount hero part: its split 16 H8 clamp bore is a feature, carries the
bore requirement, and is the datum for the motor-seat orientation note. The clamp
screws are counterbored on one side of the slot and tap-drilled on the other. The
seat outline's edge chamfer is not a countersink."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("build123d")

from build123d import export_step  # noqa: E402

from mfgr.geometry import analyze  # noqa: E402
from mfgr.inspection import draft_plan  # noqa: E402
from mfgr.model import FeatureKind as K, PartInput, Requirement  # noqa: E402
from mfgr.routing import draft_routing  # noqa: E402
from mfgr.routing.shop import demo_shop  # noqa: E402

HERO = Path(__file__).resolve().parents[1] / "examples" / "hero"


@pytest.fixture(scope="module")
def quad(tmp_path_factory):
    sys.path.insert(0, str(HERO))
    try:
        import quad_motor_mount
    finally:
        sys.path.remove(str(HERO))
    tmp = tmp_path_factory.mktemp("quad")
    step = tmp / "quad.step"
    shape = quad_motor_mount.build()
    export_step(shape, str(step))
    meta = json.loads((HERO / "quad_motor_mount.meta.json").read_text(encoding="utf-8"))
    part = PartInput(part_number=meta["part_number"], material="AL7075-T6", quantity=meta["quantity"],
                     step_path=str(step), notes=meta["notes"],
                     requirements=[Requirement(**{k: t[k] for k in ("feature", "nominal", "plus", "minus", "unit",
                                                                    "critical")}, note=t.get("note"))
                                   for t in meta["tolerances"]])
    return part, analyze(str(step), str(tmp / "out")), shape


def test_one_block_in_the_stated_envelope(quad):
    *_, shape = quad
    assert len(shape.solids()) == 1
    bb = shape.bounding_box()
    assert (bb.size.X, bb.size.Y, bb.size.Z) == pytest.approx((57.5, 32.0, 32.0), abs=0.01)
    assert bb.max.Z == pytest.approx(0.0, abs=1e-6)  # the motor seat is the top face


def test_split_clamp_bore_is_a_feature(quad):
    _, geo, _ = quad
    (bore,) = [f for f in geo.features if f.params.get("split")]
    assert bore.kind == K.through_hole and bore.params["diameter"] == pytest.approx(16.0, abs=1e-3)
    assert abs(bore.axis.x) == pytest.approx(1.0)
    assert bore.params["depth"] == pytest.approx(28.0, abs=0.01)


def test_clamp_screws_and_motor_pattern(quad):
    _, geo, _ = quad
    cb = [f for f in geo.features if f.kind == K.counterbore]
    assert len(cb) == 2 and all(abs(f.axis.y) == pytest.approx(1.0) for f in cb)
    assert all(f.params["cbore_diameter"] == pytest.approx(6.0) and f.params["diameter"] == pytest.approx(3.4)
               for f in cb)
    taps = [f for f in geo.features if f.params.get("tap_drill_for_M") == 3.0]
    assert len(taps) == 2 and all(abs(f.axis.y) == pytest.approx(1.0) for f in taps)
    vert = [f for f in geo.features if f.kind == K.through_hole and f.axis is not None
            and abs(f.axis.z) == pytest.approx(1.0)]
    assert sorted(round(f.params["diameter"], 2) for f in vert) == [3.2, 3.2, 3.2, 3.2, 8.0]


def test_bore_carries_its_fit_and_is_the_orientation_datum(quad):
    part, geo, _ = quad
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    bore = next(f for f in geo.features if f.params.get("split"))
    fit = next(c for c in plan.characteristics if c.requirement == "Arm tube bore dia")
    assert fit.feature_id == bore.id and fit.nominal == 16.0 and fit.plus == 0.027 and fit.critical
    par = next(c for c in plan.characteristics if "parallelism" in c.description)
    d = next(x for x in plan.datums if x.feature_id == bore.id)
    assert par.datum_refs == [d.letter] == ["A"] and par.plus == 0.1 and d.kind == "axis"
    seat = next(x for x in plan.datums if x.letter == "B")  # the print's B: the motor seat, the top face
    assert seat.kind == "plane" and seat.direction.z == pytest.approx(1.0) and seat.origin.z == pytest.approx(0.0)
    assert not any("countersink" in c.description for c in plan.characteristics)  # seat outline chamfer
