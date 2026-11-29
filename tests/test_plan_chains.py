"""Plan rules that keep a print from controlling one value twice: a closed chain of
lengths leaves its least functional link as reference (the overall stays inspected), a
print's complete datum frame takes no draft datums, a feature with a true position has
no +/- location row, and a profile to the model reads its basics from the print's datums."""

from pathlib import Path

import pytest

from test_plan_measure import _plan


def _len_rows(plan):
    return {c.feature_id: c for c in plan.characteristics
            if c.feature_id and c.measure and c.measure.what == "length" and " length " in f" {c.description} "}


@pytest.mark.parametrize("name,dropped,kept", [
    ("pump_hub", 40.0, {4.0, 14.0}),  # the hub length; the spigot (a fit) and flange (datum B) stay
    ("spindle_shaft", 160.0, {20.0, 47.5, 38.0, 22.5}),  # the body; journals (A-B) and the drive end stay
])
def test_closed_chain_leaves_one_link(name, dropped, kept, tmp_path: Path):
    plan = _plan(name, tmp_path)
    overall = next(c for c in plan.characteristics if c.description.startswith("Overall length"))
    lens = {round(c.nominal, 3) for c in _len_rows(plan).values()}
    assert dropped not in lens
    assert kept <= lens
    assert overall.plus > 0  # the overall is the requirement
    assert not any("close on the overall" in r for r in overall.confidence.reasons)


def test_gearbox_print_frame_is_final(tmp_path: Path):
    plan = _plan("gearbox_housing", tmp_path)
    assert [d.letter for d in plan.datums] == ["A", "B", "C", "D"]
    assert all(d.source == "engineer" for d in plan.datums)
    pos = [c for c in plan.characteristics if c.kind == "position" and c.datum_refs and not c.nominal]
    # 4X M6 on PCD 66 round B, 6X M6 on PCD 86 round C, 4X M5 on PCD 38 round the cross bore D
    for pcd, pilot in ((66.0, "B"), (86.0, "C"), (38.0, "D")):
        hit = [c for c in pos if c.pattern and c.pattern.get("pcd") == pcd]
        assert hit, f"no true position for the bolt circle on PCD {pcd:g}"
        assert hit[0].datum_refs[1] == pilot and hit[0].pattern.get("start_angle_deg") is not None


@pytest.mark.parametrize("name", ["gearbox_housing", "robot_elbow_bracket", "pump_hub", "quad_motor_mount"])
def test_positioned_feature_has_no_plus_minus_location(name, tmp_path: Path):
    plan = _plan(name, tmp_path)
    positioned = {f for c in plan.characteristics if c.kind == "position" and c.datum_refs and not c.nominal
                  for f in (c.feature_ids or [c.feature_id])}
    twice = [c.id for c in plan.characteristics if c.measure and c.measure.quantity == "location"
             and (c.plus or c.minus) and set(c.feature_ids or [c.feature_id]) & positioned]
    assert not twice


def test_robot_pocket_profiles_read_from_datum_d(tmp_path: Path):
    plan = _plan("robot_elbow_bracket", tmp_path)
    prof = [c for c in plan.characteristics if c.kind == "profile" and "outline profile" in c.description]
    assert prof and all(c.measure.from_ref == "D" for c in prof)
    assert all(c.datum_refs[:2] == ["A", "D"] for c in prof)  # as the pilot pattern C007 reads it
    assert any(n.startswith("PROFILE PER MODEL") and "datums A and D" in n for n in plan.notes)


@pytest.mark.parametrize("name,dia", [("pump_hub", 120.0), ("spindle_shaft", 45.0)])
def test_one_row_per_surface(name, dia, tmp_path: Path):
    """The overall diameter is the largest turned diameter's own row, never a second one."""
    plan = _plan(name, tmp_path)
    rows = [c for c in plan.characteristics if c.measure and c.measure.what == "diameter"
            and abs(c.nominal - dia) < 0.005]
    assert len(rows) == 1 and rows[0].feature_id, [c.description for c in rows]


def test_groove_od_is_derived(tmp_path: Path):
    """The face groove is its ID, width and depth; the OD (ID + 2 x width) gets no row."""
    plan = _plan("pump_hub", tmp_path)
    assert not any("groove outer dia" in c.description for c in plan.characteristics)
    assert any("groove inner dia" in c.description for c in plan.characteristics)


def test_runout_row_per_journal(tmp_path: Path):
    """One runout frame on each journal, one row per frame, each on its journal."""
    plan = _plan("spindle_shaft", tmp_path)
    run = [c for c in plan.characteristics if "runout" in c.description.lower() and "journal" in c.description.lower()]
    assert len(run) == 2
    ab = sorted(d.feature_id for d in plan.datums if d.letter in ("A", "B"))
    assert sorted(f for c in run for f in c.feature_ids) == ab
    assert all(not any("pick the feature" in r for r in c.confidence.reasons) for c in run)


@pytest.mark.parametrize("name,tip", [("robot_elbow_bracket", True), ("welded_bracket", False),
                                      ("gearbox_housing", False)])
def test_round_end_is_a_boss_tip(name, tip, tmp_path: Path):
    """The robot arm's -X and -Y ends are the R36 boss's tangent lines, with no face to
    measure from: the bore locates from the boss tip. Parts whose min ends are faces keep
    the face wording."""
    plan = _plan(name, tmp_path)
    locs = [c.description for c in plan.characteristics if c.measure and c.measure.quantity == "location"
            and c.measure.from_face and c.measure.from_ref is None]
    tips = [d for d in locs if "boss tip" in d]
    if tip:
        assert any("F006 counterbore position X 36.00 from the boss tip at X min" in d for d in tips), locs
        assert any("position Y 36.00 from the boss tip at Y min" in d for d in tips), locs
        assert not any("end face" in d or "front face" in d for d in locs), locs
    else:
        assert not tips, tips


def test_enclosure_lips_and_inside_width(tmp_path: Path):
    """Each return lip has a flange length row (the flat pattern is cut to it), and the
    inside width (the print requirement) is the width row: the overall 120 = 117 + 2 x 1.5
    gets no row and prints as reference."""
    plan = _plan("sheet_enclosure", tmp_path)
    lips = [c for c in plan.characteristics if c.measure and c.measure.what == "flange"]
    assert len(lips) == 2 and all(c.nominal == pytest.approx(16.0) and c.feature_ids for c in lips), \
        [(c.description, c.nominal) for c in lips]
    assert not any(c.description.startswith("Overall size Y") for c in plan.characteristics)
    assert any(c.nominal == 117.0 and "Inside width" in c.description for c in plan.characteristics)


def test_welded_lugs_sized_gapped_and_placed(tmp_path: Path):
    """The clevis lugs: each plate's thickness, the pin gap between them and where the
    first stands from datum B, every row on the lug plates' features."""
    plan = _plan("welded_bracket", tmp_path)
    thick = [c for c in plan.characteristics if " plate thickness " in f" {c.description} "]
    assert len(thick) == 2 and all(c.nominal == pytest.approx(10.0) for c in thick), [c.description for c in thick]
    lugs = {c.feature_id for c in thick}
    gap = [c for c in plan.characteristics if c.measure and c.measure.what == "gap"]
    assert len(gap) == 1 and gap[0].nominal == pytest.approx(30.0) and set(gap[0].feature_ids) == lugs
    pos = [c for c in plan.characteristics if "plate position" in c.description]
    assert len(pos) == 1 and pos[0].measure.from_ref == "B" and pos[0].nominal == pytest.approx(35.0), \
        [c.description for c in pos]


def test_i7_through_stock_and_i10():
    from types import SimpleNamespace as N

    from mfgr.drawing.invariants import check_ir
    from mfgr.model import Characteristic, Measure

    def row(cid, nom, what, fids=()):
        return Characteristic.model_validate({
            "id": cid, "description": f"{what} {nom}", "nominal": nom, "plus": 0.2, "minus": 0.2, "gauge": "caliper",
            "sampling": {"kind": "all"}, "confidence": {"score": 0.9, "ready": True, "reasons": []},
            "feature_ids": list(fids), "measure": Measure(quantity="size", what=what, feature_ids=list(fids))})

    plan = N(characteristics=[row("C1", 120.0, "overall"), row("C2", 1.5, "thickness"), row("C3", 117.0, "width")],
             datums=[])
    found = check_ir([], plan, [])
    assert any(f.startswith("I7: C3 (117) + 2 x C2 (1.5) closes on C1 (120)") for f in found), found
    geo = N(features=[N(id="F1", kind="plate", params={}), N(id="F2", kind="bend", params={"flange": 16.0}),
                      N(id="F3", kind="gusset", params={})])
    plan2 = N(characteristics=[row("C1", 8.0, "thickness", ["F3"])], datums=[])
    i10 = [f for f in check_ir([], plan2, [], geo=geo) if f.startswith("I10")]
    assert len(i10) == 2 and "F1" in i10[0] and "F2" in i10[1], i10


def test_gearbox_m6_split_per_bolt_circle(tmp_path: Path):
    """The 10X M6 cap screw holes are two bolt circles (4X round B, 6X round C): the
    thread and depth rows split the same way as the true positions, and the one print
    requirement '10X M6' claims both circles."""
    plan = _plan("gearbox_housing", tmp_path)
    m6 = [c for c in plan.characteristics if c.kind == "thread" and abs(c.nominal - 6.0) < 1e-6]
    assert sorted(c.count for c in m6) == [4, 6], [c.description for c in m6]
    assert all(c.requirement and "M6x1-6H" in c.description for c in m6)
    pos = {frozenset(c.feature_ids) for c in plan.characteristics if c.kind == "position" and c.datum_refs
           and c.pattern and c.pattern.get("pcd") in (66.0, 86.0)}
    assert {frozenset(c.feature_ids) for c in m6} == pos
    depth = [c for c in plan.characteristics if c.kind == "depth" and frozenset(c.feature_ids) in pos]
    assert sorted(c.count for c in depth) == [4, 6]
    # round 27: three datums at most in a frame (D stays on the M5 pattern round the cross bore)
    frames = [c for c in plan.characteristics if c.datum_refs]
    assert all(len(c.datum_refs) <= 3 for c in frames), [(c.id, c.datum_refs) for c in frames]
    assert any(c.datum_refs == ["A", "D"] for c in frames)


def test_gearbox_flange_and_height_chain(tmp_path: Path):
    """The 12 split flange has a thickness row from datum A; the end wall step reads its
    depth across X. Round 29: the height is a closed chain, flange 12 + wall 60 + cap
    bosses 8 = overall 80, so the wall (flange underside to body bottom, both cast, the
    longest free link) has no row and prints as the reference (60). The overall, datum A
    to the bearing face, stays inspected."""
    plan = _plan("gearbox_housing", tmp_path)
    rows = plan.characteristics
    fl = [c for c in rows if "flange thickness" in c.description]
    assert len(fl) == 1 and fl[0].nominal == pytest.approx(12.0) and fl[0].measure.from_ref == "A"
    d = [c.description for c in rows]
    assert any(x.endswith("step depth X") for x in d), d
    assert not any(x.endswith("step height Z") for x in d), d  # the (60)
    z = next(c for c in rows if c.description.startswith("Overall size Z"))
    assert z.nominal == pytest.approx(80.0) and z.plus > 0
    assert not any("close on the overall" in r for r in z.confidence.reasons)
    boss = [c for c in rows if c.description == "F033 step height"]
    assert len(boss) == 1 and boss[0].nominal == pytest.approx(8.0)


def test_gearbox_body_width_once_and_end_wall(tmp_path: Path):
    """Round 29: the body below the flange is 150 wide between its body faces, one row
    (Body size Y); the bottom view's recess outline is the same two faces, so its step
    width has no row (it prints as "(240) X (150) RECESS"). The 8 in section A-A is the
    cavity's end wall, and its row says so (ruling: it stays, named for what it is)."""
    plan = _plan("gearbox_housing", tmp_path)
    rows = plan.characteristics
    assert [c.nominal for c in rows if c.description.startswith("Body size")] == [pytest.approx(150.0)]
    assert not any(c.description.endswith("step width") for c in rows)
    assert len([c for c in rows if abs(c.nominal - 150.0) < 1e-6]) == 1
    wall = [c for c in rows if c.description.startswith("End wall thickness")]
    assert len(wall) == 1 and wall[0].nominal == pytest.approx(8.0), [c.description for c in rows]
    assert wall[0].measure.what == "thickness" and wall[0].measure.direction == "x"


def test_gearbox_outline_located_from_b(tmp_path: Path):
    """With the ordinates zeroed on datum B, the flange outline's X position was only the
    reference (82.5). A row ties outline and B along X (general tolerance, note 2: 30-120
    is +/-0.25): B's bore from the left end face, the value the sheet prints as a
    toleranced linear when the zero moves onto B. Y already has its row from the front
    face (100), so no second one."""
    plan = _plan("gearbox_housing", tmp_path)
    b = next(d for d in plan.datums if d.letter == "B")
    rows = [c for c in plan.characteristics if "flange outline to datum B" in c.description]
    assert len(rows) == 1, [c.description for c in rows]
    r = rows[0]
    assert r.nominal == pytest.approx(82.5) and r.plus == r.minus == pytest.approx(0.25)
    m = r.measure
    assert (m.quantity, m.from_face, m.direction) == ("location", "-x", "x")
    assert list(r.feature_ids) == [b.feature_id] and r.feature_id == b.feature_id


def test_heatsink_one_pitch_row(tmp_path: Path):
    """Round 28: the print's 'Fin pitch 6 +/-0.05' is the slot pattern's own pitch row (the
    slots between the fins are cut on it), not a second row on the same printed value."""
    plan = _plan("heatsink_block", tmp_path)
    six = [c for c in plan.characteristics if c.measure and c.measure.quantity == "pitch"
           and abs(c.nominal - 6.0) < 1e-6]
    assert len(six) == 1, [c.description for c in six]
    assert six[0].plus == six[0].minus == pytest.approx(0.05) and six[0].requirement == "Fin pitch"
    assert len(six[0].feature_ids) == 13


def test_quad_motor_rings_and_overhang(tmp_path: Path):
    """Round 28: the 4X 3.2 motor holes are two circles (2X on PCD 16, 2X on PCD 19): one
    size row per circle, so each callout balloons its own size. The motor plate's
    overhang beyond the clamp block (overall 57.5 less body 28) gets no width row of its
    own: it ended on the root fillet's tangent line (26.5), which cannot be measured."""
    plan = _plan("quad_motor_mount", tmp_path)
    dia = [c for c in plan.characteristics if c.kind == "hole_diameter" and abs(c.nominal - 3.2) < 1e-6]
    assert sorted(c.count for c in dia) == [2, 2], [c.description for c in dia]
    pcds = [set(c.feature_ids) for c in plan.characteristics if "centre distance" in c.description]
    assert sorted(map(sorted, pcds)) == sorted(sorted(c.feature_ids) for c in dia)
    assert not any("step width" in c.description for c in plan.characteristics)
    assert not any(abs(c.nominal - 26.5) < 1e-6 for c in plan.characteristics)
