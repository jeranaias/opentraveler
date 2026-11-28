"""Flag policy: lines are flagged only for an engineer decision; draft-level facts are
confirmed once. Materials resolve by alias; finishes and press-in hardware are routed."""

from __future__ import annotations

from api_fakes import draft_routing as fake_routing, fake_stages, make_client, upload
from test_routing_parts import bracket, sheet_bracket, shaft, v

from mfgr.model import Feature, FeatureKind, InspectionPlan, Requirement
from mfgr.routing import draft_routing
from mfgr.routing.rules import parse_finish
from mfgr.routing.shop import demo_shop, resolve_material, sheet_gauge_mm

HERO_MATERIALS = {
    "A356-T6 aluminium casting": "A356-T6",
    "6063-T5 aluminium": "AL6063-T5",
    "316 stainless steel": "SS316",
    "7075-T6 aluminium": "AL7075-T6",
    "6061-T6 aluminium": "AL6061-T6",
    "5052-H32 aluminium sheet 1.5 mm": "AL5052-H32",
    "42CrMo4 (AISI 4140), Q&T 28-32 HRC, journals induction hardened 52-56 HRC": "AS4140-QT",
    "S355JR / ASTM A572 Gr 50 plate": "S355",
}


def test_every_hero_material_resolves():
    shop = demo_shop()
    for text, code in HERO_MATERIALS.items():
        m = resolve_material(text, shop)
        assert m is not None and m.code == code, (text, m)


def test_material_aliases_en_din_uns():
    shop = demo_shop()
    cases = {"EN AW-5052 H32": "AL5052-H32", "1.4404": "SS316", "S31600": "SS316", "42CrMo4": "AS4140",
             "42CrMo4+QT": "AS4140-QT", "C45": "CS1045", "1.0503": "CS1045", "CW614N": "C360", "R56400": "TI6AL4V",
             "Ti-6Al-4V": "TI6AL4V", "17-4 PH H900": "SS17-4-H900", "17-4PH H1150": "SS17-4-H1150",
             "MIC-6": "MIC6", "2024-T3": "AL2024-T3", "303 stainless": "SS303", "Delrin": "POM", "PEEK": "PEEK",
             "UHMW-PE": "UHMW", "S355J2+N": "S355", "ASTM A36": "A36", "AISI 1018": "CS1018"}
    for text, code in cases.items():
        m = resolve_material(text, shop)
        assert m is not None and m.code == code, (text, m)
    # ambiguous or unknown stays unresolved: a flag, not a guess
    for text in ("17-4", "7075 replacing 6061", "Unobtainium", "brass", "stainless"):
        assert resolve_material(text, shop) is None, text


def test_sheet_gauges():
    assert sheet_gauge_mm("16 ga 304", "stainless") == (16, 1.588)
    assert sheet_gauge_mm("14 gauge 5052", "aluminum") == (14, 1.628)
    assert sheet_gauge_mm("#11 gage HRS", "steel") == (11, 3.038)
    assert sheet_gauge_mm("1.5 mm sheet", "steel") is None


def test_known_material_has_no_placeholder_flag():
    shop = demo_shop()
    part, geo = sheet_bracket(material="5052-H32 aluminium sheet 1.5 mm")
    r = draft_routing(part, geo, shop)
    assert not any("material" in q.lower() for q in r.questions)
    assert not any("material unknown" in x for o in r.operations for x in o.confidence.reasons)


def test_finish_parsing_routes_every_hero_finish():
    cases = {
        "Machined faces as machined; cast surfaces primed": ["paint"],
        "Passivate per ASTM A967": ["passivate"],
        "Clear chromate conversion (MIL-DTL-5541 Type II), then install PEM hardware": ["chem_film", "hardware"],
        "Journals ground Ra 0.4; elsewhere Ra 1.6": ["grind"],
        "Shot blast, zinc-rich primer": ["bead_blast", "paint"],
        "Black anodize, Type II": ["anodize"],
        "zinc plate per ASTM B633": ["zinc"],
        "powder coat RAL 9005": ["powder_coat"],
        "black oxide": ["black_oxide"],
    }
    for text, order in cases.items():
        f = parse_finish(text)
        assert f["order"] == order and f["unknown"] == [], (text, f)
    assert parse_finish("Journals ground Ra 0.4; elsewhere Ra 1.6")["roughness"] == ["elsewhere Ra 1.6"]
    assert parse_finish("install PEM nuts, then zinc plate")["hardware_first"] is True
    assert parse_finish("zinc plate, then install PEM nuts")["hardware_first"] is False


def test_finishes_are_outside_ops_with_a_purchasing_flag():
    shop = demo_shop()
    part, geo = bracket(material="316 stainless", finish="Passivate per ASTM A967")
    r = draft_routing(part, geo, shop)
    osp = [o for o in r.operations if o.work_center_id == "OSP-PASS"]
    assert len(osp) == 1 and not osp[0].confidence.ready
    assert osp[0].confidence.reasons == ["purchasing: choose the supplier for passivate and confirm price and "
                                         "lead time"]
    assert not any("Finish" in q for q in r.questions)
    # passivating aluminium is a real question
    part, geo = bracket(finish="Passivate")
    r = draft_routing(part, geo, shop)
    assert any("does not suit" in q for q in r.questions)


def test_induction_harden_then_grind_on_a_shaft():
    shop = demo_shop()
    part, geo = shaft(material="42CrMo4 Q&T, journals induction hardened 52-56 HRC")
    part = part.model_copy(update={"finish": "Journals ground Ra 0.4; elsewhere Ra 1.6"})
    r = draft_routing(part, geo, shop)
    ids = [o.work_center_id for o in r.operations]
    final = len(ids) - 1 - ids[::-1].index("INSP-01")
    assert ids.index("OSP-IH") < ids.index("OSP-GRIND") < final
    assert ids.index("LATHE-01") < ids.index("OSP-IH")
    assert not r.questions or not any("Finish" in q for q in r.questions)


def _pem_sheet(finish):
    part, geo = sheet_bracket(material="5052-H32")
    holes = [Feature(id=f"F1{i}", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 4.22},
                     location=v(40 + 10 * i, 20, 0)) for i in range(6)]
    holes += [Feature(id=f"F2{i}", kind=FeatureKind.through_hole, axis=v(0, 0, 1), params={"diameter": 5.4},
                      location=v(40 + 10 * i, 120, 0)) for i in range(2)]
    geo = geo.model_copy(update={"features": [*geo.features, *holes]})
    part = part.model_copy(update={"finish": finish, "requirements": [
        Requirement(feature="PEM CLS-M3 hole dia", nominal=4.22, plus=0.08, minus=0.0),
        Requirement(feature="PEM SO-M3 hole dia", nominal=5.4, plus=0.08, minus=0.0)]})
    return part, geo


def test_pem_hardware_is_a_press_op_after_the_finish():
    shop = demo_shop()
    part, geo = _pem_sheet("Clear chromate conversion (MIL-DTL-5541 Type II), then install PEM hardware")
    r = draft_routing(part, geo, shop)
    ids = [o.work_center_id for o in r.operations]
    assert ids.index("OSP-CHEM") < ids.index("PRESS-01") < ids.index("INSP-01")
    press = r.operations[ids.index("PRESS-01")]
    assert "8 insert(s)" in press.description and "CLS-M3 x6" in press.description and "SO-M3 x2" in press.description
    assert press.run_min_per_part > 8 * 0.1 and press.confidence.ready
    assert not any("PEM" in q for q in r.questions)
    # the text can put the hardware first
    part, geo = _pem_sheet("install PEM hardware, then zinc plate")
    ids = [o.work_center_id for o in draft_routing(part, geo, shop).operations]
    assert ids.index("PRESS-01") < ids.index("OSP-ZINC")


def test_pem_without_sized_holes_asks_for_the_inserts():
    shop = demo_shop()
    part, geo = sheet_bracket(material="5052-H32")
    part = part.model_copy(update={"finish": "install PEM hardware"})
    press = next(o for o in draft_routing(part, geo, shop).operations if o.work_center_id == "PRESS-01")
    assert not press.confidence.ready and any("how many of each" in x for x in press.confidence.reasons)


def _plan_with_confirmations(part, geo, routing):
    return InspectionPlan(part_number=part.part_number, revision=part.revision, characteristics=[],
                          confirmations=["General tolerance block applies to 3 line(s): confirm"])


def _routing_with_confirmation(part, geo, shop, history=None):
    r = fake_routing(part, geo, shop, history)
    return r.model_copy(update={"confirmations": ["No shop history: 2 operation time(s) are physics"]})


def test_flags_api_lists_draft_confirmations_and_approval_needs_each(tmp_path):
    client, svc, _ = make_client(tmp_path, stages=fake_stages(draft_plan=_plan_with_confirmations,
                                                              draft_routing=_routing_with_confirmation))
    with client:
        did = upload(client, tmp_path, material="6061-T6", quantity="10")
        fl = client.get(f"/drafts/{did}/flags").json()["flags"]
        conf = [f for f in fl if f["kind"] == "confirmation"]
        assert [f["ref"] for f in conf] == ["confirm:0", "confirm:1"]
        assert conf[0]["label"].startswith("No shop history") and conf[1]["label"].startswith("General tolerance")
        assert all(f["acceptable"] and f["confirm_each"] for f in conf)
        others = [f["ref"] for f in fl if f["kind"] != "confirmation"]
        body = {"user": "j.engineer", "reason": "checked", "accept": others + ["confirm:0", "confirm:1"]}
        r = client.post(f"/drafts/{did}/approve", json=body)
        assert r.status_code == 422 and set(r.json()["detail"]["needs_confirmation"]) >= {"confirm:0", "confirm:1"}
        body["accept"] = [{"ref": x, "confirm": True, "reason": "checked against the title block"}
                          for x in others + ["confirm:0", "confirm:1"]]
        r = client.post(f"/drafts/{did}/approve", json=body)
        assert r.status_code == 200, r.text


def test_manual_ops_have_no_machine_time():
    shop = demo_shop()
    part, geo = bracket()
    r = draft_routing(part, geo, shop)
    by = {o.work_center_id: o for o in r.operations}
    for wid in ("DEBURR-01", "INSP-01", "PACK-01"):
        assert by[wid].machine_min_per_part == 0 and by[wid].run_min_per_part > 0, wid
    saw = by["SAW-01"]
    assert saw.machine_min_per_part > saw.run_min_per_part > 0


def test_small_estimate_gaps_are_not_flags():
    """A 15-second spread on a 1.3 min/part saw cut is not an engineer decision; the
    same spread is one when it is a real share of the lot's labor."""
    from mfgr.routing.calibration import Estimate
    from mfgr.routing.draft import assess

    def est():
        return {"run": Estimate(physics=1.3, n_wc_rows=50, physics_cal=1.3, wc_ratio=1.0, model=1.3, p10=1.2,
                                p90=1.4, nearest=1.6, nearest_dist=0.4),
                "setup": Estimate(physics=10.0, n_wc_rows=50, physics_cal=10.0, wc_ratio=1.0, model=10.0, p10=9.5,
                                  p90=10.5, nearest=10.0, nearest_dist=0.4)}
    conf, _, _ = assess("stock_saw", est(), [], lot=25, lot_labor=1000.0)
    assert conf.ready and not conf.reasons and conf.estimates["nearest_run"] == 1.6
    conf, _, _ = assess("stock_saw", est(), [], lot=25, lot_labor=100.0)
    assert not conf.ready and any("disagree" in x for x in conf.reasons)


def test_qt_material_gets_a_blank_heat_treat():
    shop = demo_shop()
    part, geo = shaft(material="42CrMo4 Q&T 28-32 HRC")
    r = draft_routing(part, geo, shop)
    ids = [o.work_center_id for o in r.operations]
    ht = r.operations[ids.index("OSP-HT")]
    assert ids.index("OSP-HT") < ids.index("LATHE-01") and "28-32HRC" in ht.description
    assert any("pre-hardened" in x for x in ht.confidence.reasons)


def test_wrench_flats_and_lugs_have_full_cut_dimensions():
    """Wrench flats (across flats on a shaft) and lugs left at their thickness carry
    their cut size in the params: no "cut time understated" flag on the mill op."""
    part, geo = shaft()
    flats = Feature(id="F007", kind=FeatureKind.step, axis=v(0, 0, 1), location=v(130, 0, 0),
                    params={"flat": 1.0, "across_flats": 21.0, "length": 20.0, "count": 2.0,
                            "shaft_diameter": 25.0})
    geo = geo.model_copy(update={"features": [*geo.features, flats]})
    r = draft_routing(part, geo, demo_shop())
    mill = [o for o in r.operations if "F007" in o.feature_ids]
    assert mill and not any("understated" in x for o in mill for x in o.confidence.reasons)
    assert mill[0].machine_min_per_part > 0

    part, geo = bracket()
    lug = Feature(id="F099", kind=FeatureKind.step, axis=v(0, 0, 1), location=v(5, 5, 6),
                  params={"boss": 1.0, "thickness": 6.0, "width": 10.0, "length": 10.0})
    geo = geo.model_copy(update={"features": [*geo.features, lug]})
    r = draft_routing(part, geo, demo_shop())
    ops = [o for o in r.operations if "F099" in o.feature_ids]
    assert ops and not any("understated" in x for o in ops for x in o.confidence.reasons)
