"""Routing rules: which operations, in what order, on which work centers."""

from __future__ import annotations

from test_routing_parts import bracket, compound_block, oversize_block, shaft, sheet_bracket, v

from mfgr.model import Feature, FeatureKind

from mfgr.routing import draft_routing
from mfgr.routing.rules import fits, parse_finish
from mfgr.routing.shop import demo_shop, labor_rate, machine_rate_per_hr, resolve_material


def wcs(routing):
    return [o.work_center_id for o in routing.operations]


def kinds(routing, shop):
    by_id = {w.id: w.kind for w in shop.work_centers}
    return [by_id[o.work_center_id] for o in routing.operations]


def test_demo_shop_contents():
    shop = demo_shop()
    k = {w.kind for w in shop.work_centers}
    assert {"saw", "mill_3ax", "mill_5ax", "lathe", "laser", "brake", "weld", "deburr", "finish", "inspect",
            "cmm", "pack", "outside"} <= k
    assert sum(1 for w in shop.work_centers if w.kind == "mill_3ax") == 2
    ids = [w.id for w in shop.work_centers]
    assert len(ids) == len(set(ids))
    codes = {m.code for m in shop.materials}
    assert {"AL6061-T6", "AL7075-T6", "AL5052-H32", "SS304", "SS316", "CS1018", "AS4140", "AS4140-QT", "A36",
            "S355", "C360", "TI6AL4V", "POM", "PEEK", "UHMW"} <= codes
    for m in shop.materials:
        assert 0.9 < m.density_g_cm3 < 9.0 and 0.1 < m.machinability <= 1.5
    # sourced rates: BLS median x burden, machine cost-of-ownership formula
    assert 35 < labor_rate("machinist") < 42
    vmc = next(w for w in shop.work_centers if w.id == "VMC-01")
    assert vmc.labor_rate_per_hr == labor_rate("machinist")
    assert 10 < vmc.machine_rate_per_hr < 35
    assert machine_rate_per_hr(450_000) > machine_rate_per_hr(150_000)
    for w in shop.work_centers:
        if w.kind != "outside":
            assert w.labor_rate_per_hr > 0 and w.default_setup_min > 0


def test_material_resolution():
    shop = demo_shop()
    assert resolve_material("6061-T6", shop).code == "AL6061-T6"
    assert resolve_material("Delrin", shop).code == "POM"
    assert resolve_material("aisi 4140", shop).code == "AS4140"
    assert resolve_material("Unobtainium", shop) is None
    assert resolve_material(None, shop) is None


def fixed_plan_shop():
    """The demo shop without lot-cost pricing: the consolidated plan is kept, so the
    structure tests do not depend on rates."""
    shop = demo_shop()
    return shop.model_copy(update={"rules": [x for x in shop.rules if x != "price_setup_plans"]})


def test_bracket_routing_sequence():
    shop = fixed_plan_shop()
    part, geo = bracket()
    r = draft_routing(part, geo, shop)
    assert [o.seq for o in r.operations] == [10 * (i + 1) for i in range(len(r.operations))]
    ks = kinds(r, shop)
    assert ks[0] == "saw"
    mills = [o for o in r.operations if o.work_center_id.startswith(("VMC", "5AX"))]
    # the fewest setups: op 1 on the 5-axis takes +Z and the +X side hole in one clamping,
    # op 2 flips to -Z and faces the back to thickness
    assert len(mills) == 2
    assert mills[0].work_center_id == "5AX-01" and "+Z side and +X" in mills[0].description
    assert set(mills[0].feature_ids) >= {"F001", "F002", "F003", "F004", "F005", "F006"}
    assert any("workholding assumed" in x for x in mills[0].confidence.reasons)
    assert mills[1].work_center_id == "VMC-01" and "flip" in mills[1].description
    assert "F007" in mills[1].feature_ids and "face to thickness" in mills[1].description
    # chamfer without axis lands in op 1, not dropped
    assert "F008" in mills[0].feature_ids
    # in-process inspection right after the setup with the +/-0.02 pocket
    i1 = r.operations.index(mills[0])
    assert ks[i1 + 1] == "inspect" and "F005" in r.operations[i1 + 1].feature_ids
    # deburr after machining, then wash; CMM for the +/-0.02 pocket; final inspection; pack last
    assert ks.index("deburr") > max(r.operations.index(m) for m in mills)
    assert ks.index("finish") > ks.index("deburr")
    assert "cmm" in ks and ks.index("cmm") > ks.index("finish")
    assert ks[-2] == "inspect" and ks[-1] == "pack"
    assert r.operations[ks.index("cmm")].feature_ids == ["F005"]
    # every feature is made by some operation
    made = {fid for o in r.operations for fid in o.feature_ids}
    assert {f.id for f in geo.features} <= made


def test_three_axis_shop_uses_one_setup_per_side():
    shop = demo_shop()
    shop = shop.model_copy(update={"work_centers": [w for w in shop.work_centers if w.kind != "mill_5ax"]})
    part, geo = bracket()
    r = draft_routing(part, geo, shop)
    mills = [o for o in r.operations if o.work_center_id.startswith("VMC")]
    assert len(mills) == 3  # +Z, +X side, -Z flip
    assert "F006" in mills[1].feature_ids and "+X side" in mills[1].description
    assert "flip" in mills[2].description and "F007" in mills[2].feature_ids
    assert all(o.work_center_id == "VMC-01" for o in mills)  # the cheapest VMC that fits


def test_consolidation_can_be_switched_off():
    shop = demo_shop()
    shop = shop.model_copy(update={"rules": [x for x in shop.rules if x != "five_axis_consolidate"]})
    part, geo = bracket()
    r = draft_routing(part, geo, shop)
    assert not any(o.work_center_id == "5AX-01" for o in r.operations)
    assert len([o for o in r.operations if o.work_center_id.startswith("VMC")]) == 3


def test_edge_breaks_never_open_a_setup():
    shop = fixed_plan_shop()
    part, geo = bracket()
    extra = [Feature(id="F009", kind=FeatureKind.chamfer, axis=v(0, -1, 0),
                     params={"size": 0.5, "length": 20, "nx": 0.0, "ny": -1.0, "nz": 0.0}),
             Feature(id="F010", kind=FeatureKind.fillet, axis=v(1, 0, 0),
                     params={"radius": 1.0, "length": 20, "nx": 0.0, "ny": 0.0, "nz": 1.0})]
    r = draft_routing(part, geo.model_copy(update={"features": list(geo.features) + extra}), shop)
    mills = [o for o in r.operations if o.work_center_id.startswith(("VMC", "5AX"))]
    assert len(mills) == 2
    assert "F009" in mills[0].feature_ids  # vertical edge: cut with the profile in op 1
    assert "F010" in mills[0].feature_ids  # faces +Z: op 1 reaches it


def test_setup_plans_priced_by_lot_cost():
    shop = demo_shop()
    for qty in (1, 25, 2000):
        part, geo = bracket(quantity=qty)
        r = draft_routing(part, geo, shop)
        assert len(r.alternatives) == 2 and r.alternatives[0].chosen and not r.alternatives[1].chosen
        a, b = r.alternatives
        assert a.cost_per_part <= b.cost_per_part and a.lot_quantity == qty
        five = any(o.work_center_id == "5AX-01" for o in r.operations)
        assert five == a.label.startswith("5-axis")
        assert {a.setups, b.setups} == {2, 3}
    # one-off: setups dominate, the 5-axis saves a setup; big lot: run rate dominates
    one = draft_routing(*bracket(quantity=1), shop).alternatives
    big = draft_routing(*bracket(quantity=2000), shop).alternatives
    assert one[0].cost_per_part > big[0].cost_per_part


def test_workholding_in_descriptions():
    r = draft_routing(*bracket(), fixed_plan_shop())
    mills = [o for o in r.operations if o.work_center_id.startswith(("VMC", "5AX"))]
    assert "fixture plate" in mills[0].description and "vise" in mills[1].description


def test_only_existing_fitting_work_centers():
    shop = demo_shop()
    by_id = {w.id: w for w in shop.work_centers}
    for make in (bracket, shaft, sheet_bracket, compound_block):
        part, geo = make()
        r = draft_routing(part, geo, shop)
        for o in r.operations:
            wc = by_id[o.work_center_id]
            assert o.process_id == wc.process_id
            dims = geo.stock_size_mm if wc.kind in ("saw", "laser", "brake") else geo.bbox.size
            assert fits(wc, dims), (o.work_center_id, dims)


def test_no_cmm_without_tight_tolerance():
    shop = demo_shop()
    part, geo = bracket()
    loose = [f.model_copy(update={"tolerance": None}) for f in geo.features]
    r = draft_routing(part, geo.model_copy(update={"features": loose}), shop)
    ks = kinds(r, shop)
    assert "cmm" not in ks
    assert ks.count("inspect") == 1  # final only, no in-process


def test_turned_part_uses_lathe():
    shop = demo_shop()
    part, geo = shaft()
    r = draft_routing(part, geo, shop)
    ks = kinds(r, shop)
    assert ks[0] == "saw" and ks[1] == "lathe"
    lathe = r.operations[1]
    assert {"F001", "F002", "F003", "F004"} <= set(lathe.feature_ids)  # OD, face, center hole
    # the cross hole needs a mill setup
    mill = [o for o in r.operations if o.work_center_id.startswith("VMC")]
    assert len(mill) == 1 and mill[0].feature_ids == ["F005"]
    assert "cmm" in ks  # +/-0.01 OD


def test_sheet_part_laser_and_brake():
    shop = demo_shop()
    part, geo = sheet_bracket()
    r = draft_routing(part, geo, shop)
    ks = kinds(r, shop)
    assert ks[0] == "laser" and "saw" not in ks and "mill_3ax" not in ks
    assert ks[1] == "brake"
    assert r.operations[1].feature_ids == ["F007", "F008"]
    assert set(r.operations[0].feature_ids) == {"F001", "F002", "F003", "F004", "F005", "F006"}
    assert "deburr" in ks


def test_unrecognised_wall_opening_flags_the_laser_line_and_its_plan_rows():
    from mfgr.inspection import draft_plan

    shop = demo_shop()
    part, geo = sheet_bracket()
    odd = Feature(id="F020", kind=FeatureKind.pocket, axis=v(1, 0, 0), location=v(33, 30, 16),
                  params={"length": 6.8, "width": 6.8, "depth": 2.0, "through": 1.0, "unrecognised": 1.0})
    geo = geo.model_copy(update={"features": [*geo.features, odd]})
    r = draft_routing(part, geo, shop)
    laser = r.operations[0]
    assert "F020" in laser.feature_ids and not laser.confidence.ready
    assert any("F020" in x and "does not recognise" in x for x in laser.confidence.reasons)
    plan = draft_plan(part, geo, r)
    rows = [c for c in plan.characteristics if c.feature_id == "F020"]
    assert rows and all(not c.confidence.ready for c in rows)
    assert any("through opening" in c.description for c in rows)


def test_compound_axis_goes_to_five_axis():
    shop = fixed_plan_shop()
    part, geo = compound_block()
    r = draft_routing(part, geo, shop)
    five = [o for o in r.operations if o.work_center_id == "5AX-01"]
    assert len(five) == 1 and {"F009", "F006", "F002"} <= set(five[0].feature_ids)
    assert five[0].description.startswith("5-axis op 1")


def test_oversize_part_is_flagged():
    shop = demo_shop()
    part, geo = oversize_block()
    r = draft_routing(part, geo, shop)
    assert any("does not fit" in q for q in r.questions)
    assert not any(o.confidence.ready for o in r.operations)
    assert all(any("routing incomplete" in x for x in o.confidence.reasons) for o in r.operations)


def test_finish_parsing_and_outside_processing():
    assert parse_finish("Anodize Type II black")["anodize"]
    f = parse_finish("heat treat to 28-32 HRC, black oxide")
    assert f["heat_treat"] and f["black_oxide"] and f["unknown"] == []
    shop = demo_shop()
    part, geo = bracket(finish="Anodize Type II clear")
    r = draft_routing(part, geo, shop)
    osp = [o for o in r.operations if o.work_center_id == "OSP-ANOD"]
    assert len(osp) == 1 and not osp[0].confidence.ready
    assert any("purchasing" in x for x in osp[0].confidence.reasons)
    # anodize on steel is a question
    part, geo = shaft()
    part = part.model_copy(update={"finish": "anodize"})
    r = draft_routing(part, geo, shop)
    assert any("does not suit" in q for q in r.questions)
    # an unknown finish is a question (approval waits on it), not a flag on every line
    part, geo = bracket(finish="electroless nickel")
    r = draft_routing(part, geo, shop)
    assert any("electroless nickel" in q for q in r.questions)
    assert not any("electroless" in x for o in r.operations for x in o.confidence.reasons)


def test_missing_material_and_quantity_are_questions():
    shop = demo_shop()
    part, geo = bracket(material=None)
    r = draft_routing(part, geo, shop)
    assert any(q.startswith("Material not given") for q in r.questions)
    # one question gates approval; no copy of it on every line
    assert not any("material" in x for o in r.operations for x in o.confidence.reasons)

    part, geo = bracket(material="Unobtainium")
    r = draft_routing(part, geo, shop)
    assert any("Unobtainium" in q for q in r.questions)

    part, geo = bracket(quantity=None)
    r = draft_routing(part, geo, shop)
    assert any("quantity" in q.lower() for q in r.questions)
    assert all(any("quantity" in x for x in o.confidence.reasons) for o in r.operations)
    assert not any(o.confidence.ready for o in r.operations)


def test_missing_finish_is_asked_but_not_blocking():
    shop = demo_shop()
    part, geo = bracket(finish=None)
    r = draft_routing(part, geo, shop)
    assert any(q.startswith("Finish not specified") for q in r.questions)


def test_feature_without_axis_blocks_its_setup():
    shop = demo_shop()
    part, geo = bracket()
    feats = [f.model_copy(update={"axis": None}) if f.id == "F004" else f for f in geo.features]
    r = draft_routing(part, geo.model_copy(update={"features": feats}), shop)
    s1 = next(o for o in r.operations if "op 1" in o.description)
    assert "F004" in s1.feature_ids
    assert any("F004" in x and "no access axis" in x for x in s1.confidence.reasons)


def test_no_history_is_one_draft_confirmation():
    """Physics-only times are confirmed once for the draft, not flagged on every line;
    outside processes still carry their purchasing flag."""
    shop = demo_shop()
    part, geo = bracket()
    r = draft_routing(part, geo, shop, history=None)
    assert r.operations
    timed = [o for o in r.operations if not o.work_center_id.startswith("OSP")]
    assert len(r.confirmations) == 1 and r.confirmations[0].startswith(f"No shop history: {len(timed)} operation")
    for o in r.operations:
        assert not any("history" in x for x in o.confidence.reasons)
        if o.work_center_id.startswith("OSP"):
            assert not o.confidence.ready and any("purchasing" in x for x in o.confidence.reasons)
