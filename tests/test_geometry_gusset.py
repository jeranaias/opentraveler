"""The welded clevis bracket hero part (one fused solid: base, two lugs, two gussets):
its two gussets are gusset plates with a thickness and legs, never a step located at
the slanted face; the pin bore runs through both lugs; the beads are the joint list."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("build123d")

from build123d import export_step  # noqa: E402

from mfgr.geometry import analyze  # noqa: E402
from mfgr.inspection import draft_plan  # noqa: E402
from mfgr.model import FeatureKind as K, PartInput  # noqa: E402
from mfgr.routing import draft_routing  # noqa: E402
from mfgr.routing.shop import demo_shop  # noqa: E402

HERO = Path(__file__).resolve().parents[1] / "examples" / "hero"


@pytest.fixture(scope="module")
def welded(tmp_path_factory):
    sys.path.insert(0, str(HERO))
    try:
        import welded_bracket
    finally:
        sys.path.remove(str(HERO))
    tmp = tmp_path_factory.mktemp("welded")
    step = tmp / "welded_bracket.step"
    export_step(welded_bracket.build(), str(step))
    return step, analyze(str(step), str(tmp / "out"))


def test_gussets_are_plates_not_steps(welded):
    _, geo = welded
    gus = [f for f in geo.features if f.kind == K.gusset]
    assert len(gus) == 2
    for g in gus:
        assert g.params["thickness"] == pytest.approx(8.0, abs=1e-3)
        assert g.params["leg_y"] == pytest.approx(30.0, abs=0.5)  # along the base, out from the lug
        assert g.params["leg_z"] == pytest.approx(55.0, abs=0.5)  # up the lug
        # dimension geometry the drawing places: heel to each leg end, plate face to face
        for ax in "yz":
            assert abs(g.params[f"leg_{ax}_end"] - g.params[f"heel_{ax}"]) == pytest.approx(g.params[f"leg_{ax}"],
                                                                                          abs=1e-3)
        assert g.params["face_hi"] - g.params["face_lo"] == pytest.approx(8.0, abs=1e-3)
        # the heel is where the lug's outside face (|y| 25) meets the base top (z 10)
        assert (abs(g.params["heel_y"]), g.params["heel_z"]) == (pytest.approx(25.0, abs=0.5),
                                                                 pytest.approx(10.0, abs=0.5))
        assert abs(g.axis.x) == pytest.approx(1.0)
    assert sorted(round(g.params["heel_y"]) for g in gus) == [-25, 25]  # one on each lug, outside
    # the 20 pin bore: one hole in each lug, coaxial along Y, 90 above the base underside
    pins = [f for f in geo.features if f.kind == K.through_hole and f.params["diameter"] == pytest.approx(20.0)]
    assert len(pins) == 2 and all(abs(f.axis.y) == pytest.approx(1.0) for f in pins)
    assert all(f.params["depth"] == pytest.approx(10.0) and f.location.z == pytest.approx(90.0) for f in pins)
    # the two 11 x 20 fixing slots through the 10 mm base (not the part's thinnest direction)
    slots = [f for f in geo.features if f.kind == K.slot]
    assert len(slots) == 2 and all(abs(f.axis.z) == pytest.approx(1.0) for f in slots)
    assert all(f.params["width"] == pytest.approx(11.0, abs=1e-3) for f in slots)
    # a slanted gusset face is never a step
    assert not any(f.kind == K.step for f in geo.features)


def test_fused_weldment_route_flags_only_what_it_does_not_know(welded):
    step, geo = welded
    part = PartInput(part_number="OT-1008", material="S355", quantity=10, step_path=str(step))
    r = draft_routing(part, geo, demo_shop())
    # the route is built from the recognised plates, gussets and beads: no fail-safe on
    # every line, one weld procedure confirmation for the draft; with no weld symbols on
    # the print the weld op itself still asks for the sizes
    assert not any("possible weldment" in x for o in r.operations for x in o.confidence.reasons)
    assert any("weld procedure (WPS)" in c for c in r.confirmations)
    weld = next(o for o in r.operations if o.work_center_id.startswith("WELD"))
    assert not weld.confidence.ready and any("weld sizes not on the print" in x for x in weld.confidence.reasons)
    assert [o.work_center_id for o in r.operations][:2] == ["LASER-01", weld.work_center_id]
    plan = draft_plan(part, geo, r)
    rows = [c for c in plan.characteristics if "gusset" in c.description]
    assert rows and not any("true position" in c.description for c in rows)
    # plate sizes under the general tolerance block: ready rows (the route stays flagged)
    assert all(c.source == "general" or not c.confidence.ready for c in rows)


def test_weld_beads_are_the_joint_list(welded):
    """The modelled fillet beads are weld joints (legs, throat, length, the two plate
    faces joined); the plate faces they stand on are no machined steps."""
    step, geo = welded
    welds = [f for f in geo.features if f.kind == K.weld]
    assert len(welds) == 12  # each lug to the base on both faces; each gusset face to the base and to its lug
    lug = [w for w in welds if w.params["length"] == pytest.approx(60.0, abs=0.1)]
    assert len(lug) == 4 and all(w.params["throat"] == pytest.approx(6 / 2 ** 0.5, abs=1e-3) for w in lug)
    assert sorted(abs(w.params["toe_face_y"]) for w in lug) == [15.0, 15.0, 25.0, 25.0]  # inside and outside
    assert all(w.params["toe_face_z"] == pytest.approx(10.0) for w in lug)
    gus = [w for w in welds if w not in lug]
    assert sorted(round(w.params["length"]) for w in gus) == [22] * 4 + [38] * 4
    assert all(w.params["throat"] == pytest.approx(5 / 2 ** 0.5, abs=1e-3) for w in gus)
    assert not any(f.kind == K.step for f in geo.features)
    # the 11 wide slots are 20 long over their round ends (9 between centres)
    slots = [f for f in geo.features if f.kind == K.slot]
    assert all(f.params["length"] == pytest.approx(20.0, abs=1e-3) for f in slots)
    part = PartInput(part_number="OT-1008", material="S355", quantity=10, step_path=str(step))
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    # one plan row per joint: the two beads either side of a plate (lug both faces, gusset
    # both faces) are one both-sides weld; every one of the 12 beads is on exactly one row
    rows = [c for c in plan.characteristics if c.kind == "weld"]
    assert len(rows) == 6 and not any(c.confidence.ready for c in rows)
    beads = [f for c in rows for f in c.feature_ids]
    assert sorted(beads) == sorted(w.id for w in welds) and all(len(c.feature_ids) == 2 for c in rows)
    assert all(c.gauge == "fillet weld gauge" and not c.datum_refs for c in rows)


def test_fused_weldment_with_print_weld_sizes_is_ready_but_outside_ops(welded):
    """The hero's meta gives the weld sizes: every op is ready except the outside
    processes (supplier, price, lead time) and anything with its own reason."""
    import json

    from mfgr.pipeline import part_from_meta

    step, geo = welded
    meta = json.loads((HERO / "welded_bracket.meta.json").read_text(encoding="utf-8"))
    r = draft_routing(part_from_meta(meta, str(step)), geo, demo_shop())
    flagged = [o for o in r.operations if not o.confidence.ready]
    assert flagged and all(o.work_center_id.startswith("OSP-") for o in flagged), [
        (o.description, o.confidence.reasons) for o in flagged]
    assert not any("one machined body" in q for q in r.questions)
