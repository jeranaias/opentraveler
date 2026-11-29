"""Inspection plan: characteristics, default tolerances, gauges, sampling, links, coverage."""

from __future__ import annotations

import re

import pytest
from test_routing_parts import bracket, compound_block, pmi, shaft, sheet_bracket, v

from mfgr.inspection import coverage_gaps, draft_plan
from mfgr.inspection import gauges, tolerances
from mfgr.model import BBox, Feature, FeatureKind, PmiAnnotation, Requirement, Routing
from mfgr.routing import draft_routing
from mfgr.routing.shop import demo_shop


@pytest.fixture
def confirmed_drf(monkeypatch):
    """The plan's DRF as confirmed by the print (source engineer): the true-position
    path. A draft DRF is never printed; see test_draft_drf_locates_by_plus_minus."""
    import mfgr.inspection.plan as P
    orig = P._select_drf

    def confirmed(geo, part):
        d = orig(geo, part)
        d.datums = [x.model_copy(update={"source": "engineer"}) for x in d.datums]
        return d
    monkeypatch.setattr(P, "_select_drf", confirmed)


def plan_for(make, **kw):
    part, geo = make(**kw)
    r = draft_routing(part, geo, demo_shop())
    return part, geo, r, draft_plan(part, geo, r)


def chars_of(plan, fid):
    return [c for c in plan.characteristics if c.feature_id == fid]


@pytest.mark.parametrize("make", [bracket, shaft, sheet_bracket, compound_block])
def test_coverage_every_toleranced_feature(make):
    part, geo, r, plan = plan_for(make)
    assert coverage_gaps(geo, plan) == []
    for f in geo.features:
        if f.tolerance is not None:
            assert chars_of(plan, f.id), f.id


def test_coverage_check_catches_a_gap():
    part, geo, r, plan = plan_for(bracket)
    dropped = plan.model_copy(update={"characteristics": [c for c in plan.characteristics if c.feature_id != "F005"]})
    gaps = coverage_gaps(geo, dropped)
    assert any("F005" in g for g in gaps)


def test_ids_sequential_and_stable():
    _, _, _, p1 = plan_for(bracket)
    _, _, _, p2 = plan_for(bracket)
    ids = [c.id for c in p1.characteristics]
    assert ids == [f"C{i:03d}" for i in range(1, len(ids) + 1)]
    assert [(c.id, c.description, c.nominal) for c in p1.characteristics] == \
           [(c.id, c.description, c.nominal) for c in p2.characteristics]


@pytest.mark.usefixtures("confirmed_drf")
def test_bracket_characteristics():
    part, geo, r, plan = plan_for(bracket)
    overall = [c for c in plan.characteristics if c.feature_id is None]
    assert [c.nominal for c in overall] == [100.0, 60.0, 20.0]
    assert [c.id for c in overall] == ["C001", "C002", "C003"]
    # DRF: A = the top face, B = the toleranced (functional) bore F003; no C: the block
    # has no recognised side face and an envelope edge is never offered as a datum
    # (F002 carries no requirement, so it is not a datum)
    assert [(d.letter, d.feature_id) for d in plan.datums] == [("A", "F001"), ("B", "F003")]
    assert not any("true position" in c.description for c in chars_of(plan, "F003"))  # B is the origin
    # hole: diameter + one true position to the DRF
    f2 = chars_of(plan, "F002")
    assert [c.nominal for c in f2] == [6.6, 0.0]
    assert "dia" in f2[0].description and "true position" in f2[1].description
    assert f2[1].datum_refs == ["A", "B"] and f2[1].zone == "diameter" and f2[1].minus == 0
    assert [(b.x, b.y) for b in f2[1].basic] == [(-80.0, 0.0)]  # basic dims from B's axis
    # side hole (axis X): true position to A | B | C, basic location from the origin
    f6 = chars_of(plan, "F006")
    assert f6[1].datum_refs == ["A", "B"] and f6[1].basic[0].z == -10.0
    # blind hole has a depth
    assert any("depth" in c.description and c.nominal == 10 for c in chars_of(plan, "F007"))
    # thread is an attribute check with a thread gauge
    th = chars_of(plan, "F004")[0]
    assert th.gauge == "thread gauge" and th.plus == 0 and th.minus == 0 and "M6" in th.description
    # pocket width/length/depth
    assert [c.nominal for c in chars_of(plan, "F005")[:3]] == [20.0, 40.0, 8.0]
    # chamfer
    assert chars_of(plan, "F008")[0].gauge == "chamfer gauge"


def test_general_tolerances_are_ready_under_one_draft_confirmation():
    """Flag policy: a dimension the general tolerance block covers is not a line flag;
    the approver confirms the block once for the draft."""
    part, geo, r, plan = plan_for(bracket)
    c = chars_of(plan, "F002")[0]
    assert c.plus == c.minus == tolerances.linear(6.6) == 0.15
    assert c.source == "general" and c.confidence.ready and not c.confidence.reasons
    gen = [x for x in plan.confirmations if x.startswith("General tolerance block applies to")]
    n = sum(1 for ch in plan.characteristics if ch.source == "general" and ch.gauge != "thread gauge")
    assert len(gen) == 1 and "applies to" in gen[0] and 0 < int(gen[0].split("applies to ")[1].split()[0]) <= n
    assert not any("general tolerance" in x for ch in plan.characteristics for x in ch.confidence.reasons)
    assert any("No PMI" in x for x in plan.notes) == (not geo.has_pmi)


def test_default_table_grows_with_size():
    vals = [tolerances.linear(x) for x in (2, 10, 50, 200, 800, 1500, 3000)]
    assert vals == sorted(vals) and vals[0] < vals[-1]
    assert tolerances.edge(1) < tolerances.edge(10)
    assert tolerances.angle(5) > tolerances.angle(500)


def test_pmi_tolerances_are_ready_with_right_gauge():
    part, geo, r, plan = plan_for(bracket)
    width = chars_of(plan, "F005")[0]  # +/-0.02 PMI
    assert (width.plus, width.minus) == (0.02, 0.02)
    assert width.gauge == "CMM" and width.critical and width.sampling.kind == "all"
    assert width.confidence.ready
    hole = chars_of(plan, "F003")[0]  # +/-0.05 PMI, 6.6 dia
    assert hole.gauge == "pin gauge" and hole.confidence.ready and hole.critical
    # non-critical, default -> first/last
    assert chars_of(plan, "F002")[0].sampling.kind == "first_last"

    part, geo, r, plan = plan_for(shaft)
    od = chars_of(plan, "F001")[0]  # +/-0.01 on a 38 OD
    assert od.gauge == "micrometer" and od.confidence.ready


def test_gauge_selection_rules():
    assert gauges.select("hole_diameter", 10, 0.4)[0] == "caliper"
    assert gauges.select("hole_diameter", 10, 0.05)[0] == "pin gauge"
    assert gauges.select("hole_diameter", 40, 0.05)[0] == "bore gauge"  # past pin-gauge range
    assert gauges.select("outside_diameter", 30, 0.03)[0] == "micrometer"
    assert gauges.select("height", 15, 0.1)[0] == "height gauge"
    assert gauges.select("position", 50, 0.04)[0] == "CMM"
    assert gauges.select("angle", 90, 2.0)[0] == "protractor"
    name, why = gauges.select("hole_diameter", 10, 0.01)
    assert why and "10:1" in why


def test_too_tight_for_any_gauge_is_flagged():
    part, geo = bracket()
    feats = [f.model_copy(update={"tolerance": pmi(0.004)}) if f.id == "F002" else f for f in geo.features]
    geo = geo.model_copy(update={"features": feats})
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    c = chars_of(plan, "F002")[0]
    assert not c.confidence.ready and any("10:1" in x for x in c.confidence.reasons)


def test_sheet_bend_angles():
    part, geo, r, plan = plan_for(sheet_bracket)
    b7, b8 = chars_of(plan, "F007")[0], chars_of(plan, "F008")[0]
    assert b7.unit == "deg" and b7.nominal == 90.0 and b7.plus == tolerances.SHEET_BEND_DEG
    assert b7.source == "general" and b7.confidence.ready  # the general block covers it
    assert (b8.plus, b8.minus) == (0.5, 0.5) and b8.gauge == "protractor" and b8.confidence.ready
    brake = next(o for o in r.operations if o.work_center_id == "BRAKE-01")
    assert b8.operation_seq == brake.seq
    # through slot in sheet: no separate depth characteristic
    assert not any("depth" in c.description for c in chars_of(plan, "F006"))
    assert any(c.description.startswith("Sheet thickness") for c in plan.characteristics)


def test_links_to_making_operation():
    part, geo, r, plan = plan_for(bracket)
    seq_of = {}
    for o in sorted(r.operations, key=lambda o: o.seq):
        for fid in o.feature_ids:
            seq_of.setdefault(fid, o.seq)
    for c in plan.characteristics:
        assert c.operation_seq is not None
        if c.feature_id:
            assert c.operation_seq == seq_of[c.feature_id]
    side = next(o for o in r.operations if "F006" in o.feature_ids)
    assert all(c.operation_seq == side.seq for c in chars_of(plan, "F006"))
    # routing ops now carry the characteristic ids; the CMM op re-checks the pocket width
    width = chars_of(plan, "F005")[0]
    cmm = next(o for o in r.operations if o.work_center_id == "CMM-01")
    assert width.id in cmm.inspection_characteristic_ids
    s1 = next(o for o in r.operations if o.seq == width.operation_seq)
    assert width.id in s1.inspection_characteristic_ids


def test_unlinked_feature_is_flagged():
    part, geo = bracket()
    plan = draft_plan(part, geo, Routing(part_number=part.part_number, revision="A", operations=[]))
    assert all(not c.confidence.ready for c in plan.characteristics)
    assert any("no operation in the routing makes F005" in x for x in chars_of(plan, "F005")[0].confidence.reasons)


def test_large_lot_uses_aql_placeholder():
    part, geo, r, plan = plan_for(bracket, quantity=1000)
    c = chars_of(plan, "F002")[0]
    assert c.sampling.kind == "aql" and c.sampling.aql == 1.0
    assert not any("AQL" in x for x in c.confidence.reasons)
    assert sum("AQL 1.0" in x for x in plan.confirmations) == 1
    assert chars_of(plan, "F005")[0].sampling.kind == "all"  # critical stays 100%


def test_missing_nominal_is_flagged():
    part, geo = bracket()
    feats = [f.model_copy(update={"params": {}}) if f.id == "F002" else f for f in geo.features]
    geo = geo.model_copy(update={"features": feats})
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    c = chars_of(plan, "F002")[0]
    assert not c.confidence.ready and any("nominal" in x for x in c.confidence.reasons)


def test_compound_axis_hole_gets_true_position():
    part, geo, r, plan = plan_for(compound_block)
    cs = chars_of(plan, "F009")
    assert any("true position" in c.description and c.gauge == "CMM" for c in cs)


@pytest.mark.usefixtures("confirmed_drf")
def test_rotational_center_hole_has_no_radial_position():
    part, geo, r, plan = plan_for(shaft)
    assert [d.letter for d in plan.datums] == ["A", "B"] and plan.datums[0].kind == "axis"
    assert not any("position" in c.description for c in chars_of(plan, "F004"))
    cross = [c for c in chars_of(plan, "F005") if "true position" in c.description]
    assert len(cross) == 1 and cross[0].datum_refs == ["A", "B"]


def _with(geo, *feats):
    return geo.model_copy(update={"features": list(geo.features) + list(feats)})


def _flats(geo):
    """The bracket's body flats (-X and -Y sides): real datum features for B and C."""
    prof = Feature(id="F099", kind=FeatureKind.outer_profile, axis=v(0, 0, 1),
                   params={"length": 100, "width": 60, "height": 20, "flat_minx": 0.0, "flat_minx_area": 1200.0,
                           "flat_miny": 0.0, "flat_miny_area": 2000.0})
    return _with(geo, prof)


def _plan(part, geo):
    return draft_plan(part, geo, draft_routing(part, geo, demo_shop()))


@pytest.mark.usefixtures("confirmed_drf")
def test_hole_pattern_is_one_size_characteristic():
    part, geo = bracket()
    holes = [Feature(id=f"F1{i}", kind=FeatureKind.through_hole, axis=v(0, 0, 1),
                     params={"diameter": 4.5, "depth": 20}, location=v(x, y, 20))
             for i, (x, y) in enumerate([(20, 15), (80, 15), (20, 45), (80, 45)])]
    plan = _plan(part, _with(geo, *holes))
    size = [c for c in plan.characteristics if "4X hole dia 4.50" in c.description]
    assert len(size) == 1 and size[0].feature_ids == ["F10", "F11", "F12", "F13"]
    assert size[0].count == 4
    pos = [c for c in plan.characteristics if "4X through hole true position" in c.description]
    # one true position for the pattern, located once at its centre with its pitches (not 8 coordinate checks)
    assert len(pos) == 1 and len(pos[0].basic) == 1 and pos[0].count == 4
    assert pos[0].pattern == {"count_x": 2.0, "pitch_x": 60.0, "count_y": 2.0, "pitch_y": 30.0}
    assert coverage_gaps(_with(geo, *holes), plan) == []


@pytest.mark.usefixtures("confirmed_drf")
def test_bolt_circle_gets_a_pcd():
    part, geo = bracket()
    import math as m
    holes = [Feature(id=f"F2{i}", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 5.0},
                     location=v(50 + 15 * m.cos(m.radians(a)), 30 + 15 * m.sin(m.radians(a)), 20))
             for i, a in enumerate((0, 90, 180, 270))]
    plan = _plan(part, _with(geo, *holes))
    # the PCD is BASIC (on the true position) unless the print tolerances it
    assert not any("PCD" in c.description and "BASIC" not in c.description for c in plan.characteristics)
    part = part.model_copy(update={"requirements": [Requirement(feature="Bolt circle PCD", nominal=30.0, plus=0.1,
                                                                minus=0.1)]})
    plan = _plan(part, _with(geo, *holes))
    pcd = [c for c in plan.characteristics if "PCD 30.00" in c.description]
    assert len(pcd) == 1 and pcd[0].nominal == 30.0 and pcd[0].plus == 0.1 and pcd[0].source == "engineer"
    # the true position carries the design intent: PCD, count and angle as basics
    # S2: the print's PCD is the location; no drafted frame (with a BASIC PCD) beside it,
    # the circle centre is a plus/minus location from the part faces
    assert not any("true position" in c.description and c.kind == "position" and c.datum_refs
                   and set(c.feature_ids) & {h.id for h in holes} for c in plan.characteristics)
    centre = [c for c in plan.characteristics if "bolt circle centre" in c.description]
    assert sorted(c.nominal for c in centre) == [30.0, 50.0]
    assert not any("PCD" in c.description and c is not pcd[0] for c in plan.characteristics)


def test_untoleranced_edge_breaks_go_to_the_general_note():
    part, geo = bracket()
    breaks = [Feature(id=f"F3{i}", kind=FeatureKind.fillet, params={"radius": 1.0, "length": 20})
              for i in range(5)]
    plan = _plan(part, _with(geo, *breaks))
    notes = [c for c in plan.characteristics if "per general note" in c.description]
    fil = [c for c in notes if "fillets" in c.description]
    assert len(fil) == 1 and fil[0].feature_ids == [f"F3{i}" for i in range(5)] and fil[0].source == "general"
    assert not any(c.description.endswith(" radius") for c in plan.characteristics)
    # a toleranced fillet keeps its own characteristic
    tol = Feature(id="F399", kind=FeatureKind.fillet, params={"radius": 3.0}, tolerance=pmi(0.1))
    plan = _plan(part, _with(geo, *breaks, tol))
    assert any(c.feature_id == "F399" and c.plus == 0.1 for c in plan.characteristics)


def test_countersink_diameter_and_angle():
    part, geo = bracket()
    hole = Feature(id="F40", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 4.5, "depth": 20},
                   location=v(40, 40, 20))
    csk = Feature(id="F41", kind=FeatureKind.chamfer, axis=v(0, 0, 1),
                  params={"diameter": 9.4, "angle": 45.0, "width": 2.45}, location=v(40, 40, 19))
    plan = _plan(part, _with(geo, hole, csk))
    cs = chars_of(plan, "F41")
    assert [c.nominal for c in cs] == [9.4, 90.0] and cs[1].unit == "deg"


def test_pmi_dimensions_become_characteristics():
    part, geo = bracket()
    ann = [PmiAnnotation(kind="dimension", type="Size_Diameter", value=6.6, plus=0.05, minus=0.05,
                         feature_ids=["F003"]),
           PmiAnnotation(kind="dimension", type="Location_LinearDistance", value=37.5, plus=0.1, minus=0.1),
           PmiAnnotation(kind="geometric_tolerance", type="Position", value=0.2, zone="diameter",
                         datums=["A", "B"], feature_ids=["F003"])]
    plan = _plan(part, geo.model_copy(update={"pmi": ann}))
    pm = [c for c in plan.characteristics if c.source == "pmi" and c.description.startswith("PMI")]
    assert [c.id for c in pm] == ["C001", "C002", "C003"]
    assert pm[1].nominal == 37.5 and (pm[1].plus, pm[1].minus) == (0.1, 0.1)
    assert "dia 0.2 | A | B" in pm[2].description and pm[2].gauge == "CMM"
    # the derived F003 diameter is not ballooned twice
    assert not any(c.description.startswith("F003") and "hole dia" in c.description for c in plan.characteristics)


def test_bushing_overall_length_is_along_the_axis():
    part, geo = shaft()
    # a short wide bushing: 60 dia x 20 long on Z
    feats = [Feature(id="F001", kind=FeatureKind.turned_diameter, axis=v(0, 0, 1), params={"diameter": 60.0,
                                                                                          "length": 20.0})]
    geo = geo.model_copy(update={"bbox": BBox(min=v(-30, -30, 0), max=v(30, 30, 20)), "features": feats})
    plan = _plan(part, geo)
    over = {c.description.split()[1]: c.nominal for c in plan.characteristics if c.description.startswith("Overall")}
    assert over == {"length": 20.0}
    # the bushing's OD is F001 itself: one row per surface, the feature's (no second
    # "Overall dia 60" on the same cylinder)
    dia = [c for c in plan.characteristics if c.kind == "outside_diameter" and abs(c.nominal - 60.0) < 1e-6]
    assert len(dia) == 1 and dia[0].feature_id == "F001"


def test_print_requirements_drive_the_plan():
    part, geo = bracket()
    reqs = [Requirement(feature="Bore dia", nominal=6.6, plus=0.015, minus=0.0, critical=True, note="H7"),
            Requirement(feature="Bore-to-bore centre distance", nominal=80.0, plus=0.02, minus=0.02, critical=True),
            Requirement(feature="Pocket depth", nominal=8.0, plus=0.05, minus=0.0),
            Requirement(feature="Pocket floor thickness", nominal=12.0, plus=0.1, minus=0.1),
            Requirement(feature="Mystery slot", nominal=77.7, plus=0.1, minus=0.1)]
    part = part.model_copy(update={"requirements": reqs})
    plan = _plan(part, geo)
    by = {c.requirement: c for c in plan.characteristics if c.requirement}
    assert set(by) == {r.feature for r in reqs}
    bore = by["Bore dia"]
    assert (bore.plus, bore.minus, bore.critical, bore.source) == (0.015, 0.0, True, "engineer")
    assert "hole dia" in bore.description and "H7" in bore.description and bore.sampling.kind == "all"
    dist = by["Bore-to-bore centre distance"]
    assert dist.nominal == 80.0 and set(dist.feature_ids) == {"F002", "F003"} and dist.critical
    assert by["Pocket depth"].feature_id == "F005" and "depth" in by["Pocket depth"].description
    assert by["Pocket floor thickness"].nominal == 12.0
    lost = by["Mystery slot"]
    assert not lost.confidence.ready and any("matches no dimension of the model" in x
                                             for x in lost.confidence.reasons)
    assert coverage_gaps(geo, plan, part) == []
    # a plan that lost a requirement's limits is a gap
    worse = plan.model_copy(update={"characteristics": [
        c.model_copy(update={"plus": 0.15, "minus": 0.15}) if c.requirement == "Bore dia" else c
        for c in plan.characteristics]})
    assert any("Bore dia" in g for g in coverage_gaps(geo, worse, part))


def test_no_derived_nominal_has_more_than_two_decimals():
    part, geo = bracket()
    odd = [Feature(id="F50", kind=FeatureKind.pocket, axis=v(0, 0, 1),
                   params={"length": 32.5, "width": 5.6699, "depth": 4.0}, location=v(30.123, 20.0, 20)),
           Feature(id="F51", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 4.0, "depth": 20},
                   location=v(138.076, 39.319, 20))]
    part = part.model_copy(update={"requirements": [Requirement(feature="Bore dia", nominal=6.6125, plus=0.01,
                                                                minus=0.0)]})
    feats = [f.model_copy(update={"params": {**f.params, "diameter": 6.6125}}) if f.id == "F003" else f
             for f in geo.features] + odd
    geo = geo.model_copy(update={"features": feats, "bbox": BBox(min=v(0, 0, 0), max=v(140.004, 60, 20))})
    plan = _plan(part, geo)
    for c in plan.characteristics:
        exact = c.source in ("pmi", "engineer", "drawing") and c.requirement is not None
        if not exact:
            assert abs(c.nominal - round(c.nominal, 2)) < 1e-9, (c.id, c.description, c.nominal)
        for b in c.basic:
            assert all(abs(x - round(x, 2)) < 1e-9 for x in (b.x, b.y, b.z)), (c.id, b)
        assert not re.search(r"\d\.\d{3}", c.description), c.description  # what the drawing prints
    for c in _plan(*shaft()).characteristics:
        assert not re.search(r"\d\.\d{3}", c.description), c.description
    w = next(c for c in plan.characteristics if c.feature_id == "F50" and "width" in c.description)
    assert w.nominal == 5.67 and not w.confidence.ready and any("round design value" in x
                                                                for x in w.confidence.reasons)
    fit = next(c for c in plan.characteristics if c.requirement == "Bore dia")
    assert fit.nominal == 6.6125  # a toleranced fit value from the print stays exact


@pytest.mark.usefixtures("confirmed_drf")
def test_lug_holes_are_located_from_the_body_face():
    """Lug holes are positioned (true position + basics) from the body's flat side, not a
    lug tip and not from one of the lug holes made into a datum."""
    part, geo = bracket()
    prof = Feature(id="F60", kind=FeatureKind.outer_profile, axis=v(0, 0, 1),
                   params={"length": 104, "width": 60, "height": 20, "flat_minx": 12.0, "flat_minx_area": 1200.0,
                           "flat_miny": 0.0, "flat_miny_area": 1600.0, "flat_maxx": 92.0, "flat_maxx_area": 1200.0})
    lugs = [Feature(id=f"F6{i + 1}", kind=FeatureKind.through_hole, axis=v(0, 0, 1),
                    params={"diameter": 3.4, "depth": 6}, location=v(x, y, 6))
            for i, (x, y) in enumerate([(4, 10), (4, 50), (100, 10), (100, 50)])]
    feats = [f for f in geo.features if f.id not in ("F002", "F003")] + [prof] + lugs
    plan = _plan(part, geo.model_copy(update={"features": feats}))
    b, c = plan.datums[1], plan.datums[2]
    assert b.kind == c.kind == "plane" and "body face" in b.note and "body face" in c.note
    tp = next(c for c in plan.characteristics if "4X through hole true position" in c.description)
    assert tp.pattern == {"count_x": 2.0, "pitch_x": 96.0, "count_y": 2.0, "pitch_y": 40.0}
    # the pattern centre from the -X body face at x = 12 (not the lug tip at 0): 52 - 12
    assert [(b.x, b.y) for b in tp.basic] == [(40.0, 30.0)]
    # the body between its flat sides (x 12..92) is a size of its own beside the envelope
    assert any(c.description.startswith("Body size X 80.00") and c.nominal == 80.0 for c in plan.characteristics)


@pytest.mark.usefixtures("confirmed_drf")
def test_a_square_on_a_round_pcd_stays_a_bolt_circle():
    """4 holes on PCD 38 at 45 deg sit on a 26.87 square: the PCD is the design value."""
    part, geo = bracket()
    import math as m
    r = 19.0 / m.sqrt(2)
    holes = [Feature(id=f"F8{i}", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 4.2},
                     location=v(60 + sx * r, 30 + sy * r, 20)) for i, (sx, sy) in enumerate([(1, 1), (-1, 1), (-1, -1),
                                                                                          (1, -1)])]
    plan = _plan(part, _with(geo, *holes))
    tp = next(c for c in plan.characteristics if "4X through hole true position" in c.description)
    assert tp.pattern == {"pcd": 38.0, "start_angle_deg": 45.0, "pitch_angle_deg": 90.0}


@pytest.mark.usefixtures("confirmed_drf")
def test_same_size_holes_round_two_bores_are_two_bolt_circles():
    part, geo = bracket()
    import math as m
    bores = [Feature(id="F90", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 30.0},
                     location=v(40, 30, 20)),
             Feature(id="F91", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 40.0},
                     location=v(120, 30, 20))]
    caps = [Feature(id=f"F9{i + 2}", kind=FeatureKind.blind_hole, axis=v(0, 0, 1), params={"diameter": 5.0, "depth": 8},
                    location=v(cx + rr * m.cos(m.radians(a)), 30 + rr * m.sin(m.radians(a)), 20))
            for i, (cx, rr, a) in enumerate([(40, 21, 45), (40, 21, 135), (40, 21, 225), (40, 21, 315),
                                             (120, 26, 0), (120, 26, 60), (120, 26, 120), (120, 26, 180),
                                             (120, 26, 240), (120, 26, 300)])]
    feats = [f for f in geo.features if f.id not in ("F002", "F003")] + bores + caps
    plan = _plan(part, _flats(geo.model_copy(update={"features": feats})))
    tps = [c for c in plan.characteristics if "around F9" in c.description]
    assert sorted((c.count, c.pattern["pcd"], c.pattern["start_angle_deg"]) for c in tps) == [(4, 42.0, 45.0),
                                                                                             (6, 52.0, 0.0)]


@pytest.mark.usefixtures("confirmed_drf")
def test_four_holes_on_a_square_are_a_grid_not_a_bolt_circle():
    """4 holes on a 32 square are dimensioned 2X 32 x 2X 32, never PCD 45.25 (32 x sqrt 2)."""
    part, geo = bracket()
    sq = [Feature(id=f"F7{i}", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 4.5, "depth": 20},
                  location=v(x, y, 20)) for i, (x, y) in enumerate([(44.0, 14.0), (76.0, 14.0), (44.0, 46.0),
                                                                    (76.0, 45.98)])]
    feats = [f for f in geo.features if f.id not in ("F002", "F003")] + sq
    plan = _plan(part, _flats(geo.model_copy(update={"features": feats})))
    tp = next(c for c in plan.characteristics if "4X through hole true position" in c.description)
    assert "PCD" not in tp.description and "pcd" not in (tp.pattern or {})
    assert tp.pattern == {"count_x": 2.0, "pitch_x": 32.0, "count_y": 2.0, "pitch_y": 32.0}  # 31.99 snaps to 32
    assert not any("PCD" in c.description for c in plan.characteristics)
    assert len(tp.basic) == 1


def test_model_values_snap_to_design_values_or_flag():
    part, geo = bracket()
    near = Feature(id="F55", kind=FeatureKind.pocket, axis=v(0, 0, 1),
                   params={"length": 40.004, "width": 22.995, "depth": 4.0}, location=v(60.0, 30.0, 20))
    plan = _plan(part, _with(geo, near))
    w = next(c for c in plan.characteristics if c.feature_id == "F55" and "width" in c.description)
    ln = next(c for c in plan.characteristics if c.feature_id == "F55" and "length" in c.description)
    assert (w.nominal, ln.nominal) == (23.0, 40.0)
    assert not any("round design value" in x for c in (w, ln) for x in c.confidence.reasons)


def test_outside_edge_chamfer_round_a_hole_is_not_a_countersink():
    part, geo = bracket()
    edge = Feature(id="F56", kind=FeatureKind.chamfer, axis=v(0, 0, 1), location=v(110.0, 30.0, 20),
                   params={"width": 0.5, "radial": 0.5, "angle": 45.0, "diameter": 32.0, "concave": 0.0})
    csk = Feature(id="F57", kind=FeatureKind.chamfer, axis=v(0, 0, 1), location=v(110.0, 30.0, 20),
                  params={"width": 1.0, "radial": 1.0, "angle": 45.0, "diameter": 10.0, "concave": 1.0})
    hole = Feature(id="F58", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 8.0, "depth": 20},
                   location=v(110.0, 30.0, 20))
    plan = _plan(part, _with(geo, edge, csk, hole))
    assert any(c.feature_id == "F57" and "countersink" in c.description for c in plan.characteristics)
    assert not any(c.feature_id == "F56" and "countersink" in c.description for c in plan.characteristics)


def test_chamfer_nominal_from_geometry_width():
    """Geometry reports the chamfer leg as "width"; the plan must not fall back to 0."""
    part, geo = bracket()
    geo = geo.model_copy(update={"features": [
        f if f.kind != FeatureKind.chamfer else Feature(id=f.id, kind=f.kind, params={"width": 1.5, "angle": 45.0})
        for f in geo.features]})
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    ch = [c for c in plan.characteristics if "chamfer" in c.description]
    assert ch and all(c.nominal == 1.5 for c in ch)
    assert not any("enter the nominal" in x for c in ch for x in c.confidence.reasons)


def test_engineer_tolerances_join_the_part_requirements():
    """Callers passing meta "tolerances" entries get the same plan as a PartInput that
    carries them as requirements: one requirement source."""
    from mfgr.inspection.plan import requirements_from_meta

    part, geo = bracket()
    entries = [{"feature": "Hole dia", "nominal": 6.6, "plus": 0.012, "minus": 0.0, "critical": True, "note": "H7"},
               {"feature": "Face flatness", "nominal": 0.0, "plus": 0.01, "minus": 0.0, "note": "flatness 0.01"}]
    via_kw = draft_plan(part, geo, draft_routing(part, geo, demo_shop()), engineer_tolerances=entries)
    p2 = part.model_copy(update={"requirements": requirements_from_meta(entries)})
    via_part = draft_plan(p2, geo, draft_routing(p2, geo, demo_shop()))
    assert [(c.description, c.nominal, c.plus, c.minus) for c in via_kw.characteristics] == \
        [(c.description, c.nominal, c.plus, c.minus) for c in via_part.characteristics]
    hole = next(c for c in via_kw.characteristics if c.requirement == "Hole dia")
    assert (hole.plus, hole.minus) == (0.012, 0.0) and hole.critical and hole.sampling.kind == "all"
    assert any(c.requirement == "Face flatness" and c.plus == 0.01 for c in via_kw.characteristics)


def test_edge_breaks_split_by_size():
    """A 'typ' value covers only the edges that size: 1 mm and 2.5 mm chamfers are two rows."""
    part, geo = bracket()
    ch = [Feature(id=f"F5{i}", kind=FeatureKind.chamfer, params={"size": s, "length": 30})
          for i, s in enumerate((1.0, 1.0, 1.0, 2.5))]
    plan = _plan(part, _with(geo, *ch))
    rows = {c.nominal: c for c in plan.characteristics if "chamfer" in c.description and "general note" in c.description}
    assert rows[1.0].feature_ids == ["F50", "F51", "F52"] and rows[1.0].description.startswith("3X chamfers")
    assert rows[2.5].feature_ids == ["F53"] and rows[2.5].description.startswith("1X chamfer ")
    assert rows[0.5].feature_ids == ["F008"]
    assert not any("typ" in c.description for c in plan.characteristics)


def test_dowel_pair_primary_is_the_hole_nearest_the_corner():
    """Two equally functional dowel holes: B is the one nearest the DRF corner, C the
    other, clocking only; each letter names its own hole."""
    part, geo = bracket()
    feats = []
    for f in geo.features:
        if f.id == "F002":
            f = f.model_copy(update={"location": v(90, 10, 20), "tolerance": pmi(0.05)})
        elif f.id == "F003":
            f = f.model_copy(update={"location": v(10, 10, 20)})
        feats.append(f)
    plan = _plan(part, geo.model_copy(update={"features": feats}))
    d = {x.letter: x for x in plan.datums}
    assert d["B"].feature_id == "F003" and not d["B"].clocking
    assert d["C"].feature_id == "F002" and d["C"].clocking


@pytest.mark.usefixtures("confirmed_drf")
def test_pattern_holding_a_datum_locates_its_other_holes():
    part, geo = bracket()
    holes = [Feature(id=f"F6{i}", kind=FeatureKind.through_hole, axis=v(0, 0, 1),
                     params={"diameter": 5.4, "depth": 20}, location=v(x, y, 20), tolerance=pmi(0.02))
             for i, (x, y) in enumerate(((5, 5), (97, 5), (5, 55), (97, 55)))]
    plan = _plan(part, _with(geo, *holes))
    used = {x.feature_id for x in plan.datums}
    assert used & {h.id for h in holes}
    pos = [c for c in plan.characteristics if c.kind == "position" and set(c.feature_ids) & {h.id for h in holes}]
    located = {fid for c in pos for fid in c.feature_ids}
    assert located and located == {h.id for h in holes} - used


def test_hex_vent_field_is_one_pattern():
    import math

    from mfgr.inspection.plan import _hex
    pts = []
    for j in range(-4, 5):
        for i in range(-4, 5):
            x, y = (i + 0.5 * (j % 2)) * 5.5, j * 5.5 * math.sqrt(3) / 2
            if math.hypot(x, y) <= 16.5:
                pts.append((50 + x, y))
    (cx, cy), p, along, rad = _hex(pts)
    assert (round(cx, 6), round(cy, 6), round(p, 6), along) == (50.0, 0.0, 5.5, 0)
    assert _hex([(0, 0), (10, 0), (0, 10), (10, 10), (20, 0), (20, 10), (0, 20)]) is None


@pytest.mark.usefixtures("confirmed_drf")
def test_irregular_pocket_is_a_profile_not_envelope_sizes():
    part, geo = bracket()
    tri = Feature(id="F70", kind=FeatureKind.pocket, axis=v(0, 0, 1), location=v(30, 20, 20),
                  params={"length": 20.2177, "width": 10.6402, "depth": 5.0, "irregular": 1.0})
    plan = _plan(part, _with(geo, tri))
    cs = chars_of(plan, "F70")
    assert sorted(c.kind for c in cs) == ["depth", "profile"]
    prof = next(c for c in cs if c.kind == "profile")
    assert "outline profile" in prof.description and prof.datum_refs and not prof.basic


def test_draft_drf_locates_by_plus_minus():
    """S1: with no print datums the DRF is a draft: no frame cites it; holes are located
    by plus/minus dimensions from the part faces, under one draft-level confirmation."""
    part, geo, r, plan = plan_for(bracket)
    assert all(d.source == "draft" and d.feature_id for d in plan.datums)
    assert not any(c.datum_refs for c in plan.characteristics if c.kind == "position")
    f2 = [c for c in chars_of(plan, "F002") if c.kind == "position"]
    assert sorted(c.nominal for c in f2) == [10.0, 10.0]
    assert not any("plus/minus" in x for c in f2 for x in c.confidence.reasons)
    pm = [x for x in plan.confirmations if "drafted as plus/minus dimensions" in x]
    assert len(pm) == 1 and "suggested datums" in pm[0]


def test_print_location_wins_over_a_drafted_one():
    """S2: a centre distance the print tolerances is the only location of the second hole
    along that direction; no drafted frame or plus/minus row repeats it."""
    part, geo = bracket()
    part = part.model_copy(update={"requirements": [Requirement(feature="Hole centre distance", nominal=80.0,
                                                                plus=0.05, minus=0.05, source="engineer")]})
    plan = _plan(part, geo)
    cd = next(c for c in plan.characteristics if c.requirement == "Hole centre distance")
    assert set(cd.feature_ids) == {"F002", "F003"} and cd.plus == 0.05
    far = max(cd.feature_ids, key=lambda i: next(f.location.x for f in geo.features if f.id == i))
    assert not any(c.kind == "position" and far in c.feature_ids and " position X " in c.description
                   for c in plan.characteristics if not c.requirement)
