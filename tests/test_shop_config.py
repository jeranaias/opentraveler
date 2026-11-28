"""The shop file: seed, persistence, validation, CSV round trip, and the routing and
Carbon release reading the edited shop."""

from __future__ import annotations

from test_routing_parts import bracket, shaft, sheet_bracket

from mfgr.carbon.mapping import CarbonMapping, OutsideProcess, overhead_rate, with_shop
from mfgr.model import Finish, Material, StockForm, WorkCenter
from mfgr.routing import draft_routing
from mfgr.routing.shop import CUTTING_DATA, cutting_data, demo_shop, resolve_material
from mfgr.shopconf import csvio, links
from mfgr.shopconf.store import ShopFile, diff_section, load_shop, normalize, seed_shop, version
from mfgr.shopconf.validate import parse_section, problems, with_section


def dump(r):
    return r.model_dump(mode="json")


def test_seed_is_the_demo_shop_made_explicit():
    seed, demo = seed_shop(), demo_shop()
    assert [w.id for w in seed.work_centers] == [w.id for w in demo.work_centers]
    assert [m.code for m in seed.materials] == [m.code for m in demo.materials]
    vmc = next(w for w in seed.work_centers if w.id == "VMC-01")
    assert vmc.physics["spindle_kw"] == 15.0 and vmc.physics["overhead_rate_per_hr"] == 25.0 and vmc.axes == 3
    al = next(m for m in seed.materials if m.code == "AL6061-T6")
    assert "6061-T651" in al.aliases and al.cutting_class == "AL6061-T6"
    assert {p.id for p in seed.processes} == {w.process_id for w in seed.work_centers}
    assert {f.work_center_id for f in seed.finishes} >= {"OSP-ANOD", "OSP-HT"}
    assert seed.drafting is not None and seed.drafting.linear[-1].up_to_mm is None
    assert problems(seed) == []


def test_seed_drafts_the_same_routing_as_the_demo_shop():
    seed, demo = seed_shop(sample=False), demo_shop()
    for part, geo in (bracket(), bracket(finish="Anodize Type II clear"), shaft(), sheet_bracket(),
                      bracket(material="Unobtainium")):
        assert dump(draft_routing(part, geo, seed)) == dump(draft_routing(part, geo, demo))


def test_sample_seed_is_a_configured_shop_labelled_sample_data():
    s = seed_shop()
    assert "sample data" in s.name and problems(s) == []
    outside = {w.id for w in s.work_centers if w.kind == "outside"}
    for f in s.finishes:
        if f.work_center_id in outside:
            assert f.supplier.startswith("Sample ") and f.lead_days > 0 and f.unit_cost > 0, f.id
    assert any(f.work_center_id == "OSP-HT" and "quench and temper" in f.keywords for f in s.finishes)
    assert {(r.setup, r.fixture) for r in s.workholding} == {("flip", "soft jaws"),
                                                             ("five_axis", "dovetail fixture plate")}
    # same operations as the bare seed; the anodize op is now ready with the sample terms
    part, geo = bracket(finish="Anodize Type II clear")
    bare, r = draft_routing(part, geo, seed_shop(sample=False)), draft_routing(part, geo, s)
    assert [(o.work_center_id, o.description) for o in r.operations] ==         [(o.work_center_id, o.description) for o in bare.operations]
    anod = next(o for o in r.operations if o.work_center_id == "OSP-ANOD")
    assert anod.confidence.ready and anod.confidence.estimates["lead_days"] == 5.0


def test_shop_file_seeds_once_and_reads_edits(tmp_path):
    f = ShopFile(tmp_path / "shop.json")
    s = f.load()
    assert (tmp_path / "shop.json").is_file() and version(s) == version(seed_shop())
    s2 = s.model_copy(update={"name": "Edited shop"})
    f.write(s2)
    assert f.load().name == "Edited shop" and version(f.load()) != version(s)
    # another ShopFile on the same path (another process) sees the edit
    assert ShopFile(tmp_path / "shop.json").load().name == "Edited shop"


def test_one_loader_resolution(tmp_path, monkeypatch):
    monkeypatch.delenv("MFGR_SHOP_CONFIG", raising=False)
    monkeypatch.delenv("MFGR_DATA_DIR", raising=False)
    assert dump(load_shop()) == dump(demo_shop())  # nothing configured: demo shop, nothing written
    monkeypatch.setenv("MFGR_DATA_DIR", str(tmp_path / "data"))
    assert load_shop().drafting is not None and (tmp_path / "data" / "shop.json").is_file()
    other = tmp_path / "mine.json"
    other.write_text(demo_shop().model_copy(update={"name": "CSV shop"}).model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("MFGR_SHOP_CONFIG", str(other))
    s = load_shop()
    assert s.name == "CSV shop" and s.processes  # an older file is normalised on load
    from mfgr import pipeline

    assert pipeline.load_shop().name == "CSV shop"


def _probs(shop, section=None):
    return [(p["section"], p["row"], p["field"]) for p in problems(shop) if section is None or p["section"] == section]


def test_validation_names_section_row_and_field():
    s = seed_shop()
    wcs = list(s.work_centers)
    vmc = wcs[1].model_copy(update={"labor_rate_per_hr": -5.0, "process_id": "PRC-NOPE",
                                    "physics": {**wcs[1].physics, "spindle_kw": 0, "bogus": 1}})
    dup = wcs[2].model_copy(update={"id": wcs[0].id})
    incl = wcs[3].model_copy(update={"rates_include_overhead": True})  # but overhead 25 is still set
    bad = s.model_copy(update={"work_centers": [wcs[0], vmc, dup, incl, *wcs[4:]]})
    got = _probs(bad, "work_centers")
    assert ("work_centers", "VMC-01", "labor_rate_per_hr") in got
    assert ("work_centers", "VMC-01", "process_id") in got
    assert ("work_centers", "VMC-01", "physics.spindle_kw") in got
    assert ("work_centers", "VMC-01", "physics.bogus") in got
    assert ("work_centers", wcs[0].id, "id") in got
    assert ("work_centers", wcs[3].id, "physics.overhead_rate_per_hr") in got

    mats = list(s.materials)
    lb = mats[0].model_copy(update={"density_g_cm3": 0.098})  # lb/in3 typed as g/cm3
    clash = Material(code="AL6082-T6", name="Aluminum 6082-T6", density_g_cm3=2.7, machinability=0.9,
                     aliases=["6061"], cutting_class="NOPE")
    got = _probs(s.model_copy(update={"materials": [lb, clash, *mats[1:]]}), "materials")
    assert ("materials", "AL6061-T6", "density_g_cm3") in got
    assert ("materials", "AL6082-T6", "aliases") in got and ("materials", "AL6082-T6", "cutting_class") in got

    fin = Finish(id="x", name="Paint", keywords=["anodize"], work_center_id="NOWHERE", lead_days=-1)
    got = _probs(s.model_copy(update={"finishes": [*s.finishes, fin]}), "finishes")
    assert ("finishes", "x", "work_center_id") in got and ("finishes", "x", "lead_days") in got
    assert ("finishes", "x", "keywords") in got  # 'anodize' already routes to the anodize finish

    d = s.drafting.model_copy(update={"linear": [s.drafting.linear[1], s.drafting.linear[0]]})
    assert any(p[0] == "drafting" for p in _probs(s.model_copy(update={"drafting": d})))


def test_parse_section_reports_type_errors_per_row():
    rows = [r.model_dump(mode="json") for r in seed_shop().materials]
    rows[2]["density_g_cm3"] = "heavy"
    typed, probs = parse_section("materials", rows)
    assert len(probs) == 1 and probs[0]["row"] == rows[2]["code"] and probs[0]["field"] == "density_g_cm3"


def test_csv_round_trip_changes_nothing():
    s = seed_shop()
    s = s.model_copy(update={"materials": [s.materials[0].model_copy(update={
        "forms": [StockForm(form="plate", sizes_mm=[6.35, 12.7, 25.4])], "carbon_item": "AL6061-PLATE"}),
        *s.materials[1:]]})
    for sheet in csvio.SHEETS:
        text = csvio.export_csv(s, sheet)
        rows, probs = csvio.import_csv(s, sheet, text, "replace")
        assert probs == []
        back = with_section(s, sheet, rows)
        assert diff_section(s, back, sheet) == {"added": [], "removed": [], "changed": {}}
    # an import of a sheet without the extra columns keeps the extras of existing rows
    plain = "code,name,density_g_cm3,machinability\nAL6061-T6,Aluminum 6061-T6,2.7,1.0\nNEW-1,New,3.0,0.8\n"
    rows, probs = csvio.import_csv(s, "materials", plain, "merge")
    assert probs == [] and [m.code for m in rows][-1] == "NEW-1" and len(rows) == len(s.materials) + 1
    assert rows[0].carbon_item == "AL6061-PLATE" and rows[0].aliases == s.materials[0].aliases


def test_added_material_aliases_and_cutting_class_are_used():
    s = seed_shop()
    m = Material(code="AL6082-T6", name="Aluminum 6082-T6", density_g_cm3=2.70, machinability=0.95,
                 aliases=["6082", "EN AW-6082"], cutting_class="AL6061-T6")
    s = s.model_copy(update={"materials": [*s.materials, m]})
    assert problems(s) == []
    assert resolve_material("EN AW-6082", s).code == "AL6082-T6"
    assert cutting_data(m) == CUTTING_DATA["AL6061-T6"]
    part, geo = bracket(material="6082")
    r = draft_routing(part, geo, s)
    assert not any("not in the shop material list" in q for q in r.questions)
    assert any("not in the shop material list" in q for q in draft_routing(part, geo, seed_shop()).questions)


def test_shop_finish_routes_an_unknown_finish():
    s = seed_shop()
    part, geo = bracket(finish="powder coat RAL 9005")
    base = draft_routing(part, geo, s)
    if not any("is not a process this shop routes" in q for q in base.questions):
        return  # this routing already routes powder coat itself
    osp = WorkCenter(id="OSP-PCOAT", name="Outside: powder coat", process_id="PRC-OSP-PCOAT",
                     process_name="Powder coat (outside)", kind="outside", max_envelope_mm=(3000, 1500, 2000),
                     labor_rate_per_hr=0, machine_rate_per_hr=0, default_setup_min=0)
    fin = Finish(id="powder_coat", name="Powder coat", keywords=["powder coat"], work_center_id="OSP-PCOAT",
                 supplier="Coater", lead_days=5, unit_cost=4.0)
    s2 = normalize(s.model_copy(update={"work_centers": [*s.work_centers, osp], "finishes": [*s.finishes, fin]}))
    assert problems(s2) == []
    r = draft_routing(part, geo, s2)
    assert not any("is not a process this shop routes" in q for q in r.questions)
    assert [o for o in r.operations if o.work_center_id == "OSP-PCOAT"]


def test_carbon_mapping_takes_the_shop_ids_and_terms():
    assert with_shop(CarbonMapping(), seed_shop()).outside["OSP-ANOD"] == OutsideProcess(lead_days=5.0, unit_cost=6.5)
    s = seed_shop(sample=False)
    assert with_shop(CarbonMapping(), s) == CarbonMapping()
    m0 = CarbonMapping(materials={"SS304": "SS304-BAR"}, outside={"OSP-ANOD": OutsideProcess(unit_cost=9.0)})
    mats = [s.materials[0].model_copy(update={"carbon_item": "AL6061-PLATE"}), *s.materials[1:]]
    fins = [f.model_copy(update={"lead_days": 7.0, "carbon_supplier_process_id": "sp_1"})
            if f.work_center_id == "OSP-ANOD" else f for f in s.finishes]
    wcs = [s.work_centers[0].model_copy(update={"carbon_id": "wc_saw"}), *s.work_centers[1:]]
    m = with_shop(m0, s.model_copy(update={"materials": mats, "finishes": fins, "work_centers": wcs}))
    assert m.materials == {"SS304": "SS304-BAR", "AL6061-T6": "AL6061-PLATE"}
    assert m.work_centers["SAW-01"] == "wc_saw"
    assert m.outside["OSP-ANOD"] == OutsideProcess(supplier_process_id="sp_1", lead_days=7.0, unit_cost=9.0)
    vmc = s.work_centers[1]
    assert overhead_rate(vmc) == 25.0
    assert overhead_rate(vmc.model_copy(update={"rates_include_overhead": True})) == 0.0
    assert overhead_rate(demo_shop().work_centers[1]) == 0.0  # no overhead set: Carbon gets 0, as before


def test_flags_link_to_the_shop_row():
    s = seed_shop()
    fx = links.fix_for("Material 'AL7075-T6' is not in the shop material list; choose one of A, B.", s)
    assert fx["section"] == "materials" and fx["action"] == "add"
    assert fx["label"] == "Add AL7075-T6 to the shop's materials"
    assert fx["prefill"]["density_g_cm3"] == 2.81 and fx["href"].startswith("#/shop/materials?add=")
    fx = links.fix_for("Material 'Unobtainium 42' is not in the shop material list; choose one of A.", s)
    assert fx["prefill"]["code"] == "UNOBTAINIUM-42" and fx["prefill"]["aliases"] == ["Unobtainium 42"]
    fx = links.fix_for("Finish 'powder coat RAL 9005' is not a process this shop routes; add the operation", s)
    assert fx["section"] == "finishes" and fx["prefill"]["keywords"] == ["powder coat ral 9005"]
    fx = links.fix_for("outside processing: supplier, price and lead time must be confirmed by purchasing", s,
                       "OSP-ANOD")
    assert fx["section"] == "finishes" and fx["row"] == "anodize" and fx["action"] == "edit"
    fx = links.fix_for("stock line: material SS304 is not mapped to a Carbon Material item (stock ...)", s)
    assert (fx["section"], fx["row"], fx["field"]) == ("materials", "SS304", "carbon_item")
    fx = links.fix_for("no history for this work center (run)", s, "VMC-01")
    assert (fx["section"], fx["row"], fx["action"]) == ("time_history", "VMC-01", "import")
    assert links.fix_for("Lot quantity not given: enter the typical order quantity.", s) is None


def test_findings_for_stock_and_carbon():
    s = seed_shop()
    part, geo = bracket()
    from mfgr.model import Draft, Drawing, InspectionPlan

    r = draft_routing(part, geo, s)
    d = Draft(id="d1", part=part, geometry=geo, routing=r,
              inspection=InspectionPlan(part_number="BRK-100", revision="A", characteristics=[]),
              drawing=Drawing(part_number="BRK-100", revision="A", views=[], dimensions=[], svg_path="",
                              pdf_path="", dxf_path="", confidence=r.operations[0].confidence))
    assert links.findings(d, s, carbon=False) == []
    mats = [s.materials[0].model_copy(update={"forms": [StockForm(form="bar_round", sizes_mm=[25])]}),
            *s.materials[1:]]
    f = links.findings(d, s.model_copy(update={"materials": mats}), carbon=False)
    assert len(f) == 1 and f[0]["fix"]["row"] == "AL6061-T6" and "plate" in f[0]["message"]
    mats = [s.materials[0].model_copy(update={"forms": [StockForm(form="plate", sizes_mm=[6, 12])]}),
            *s.materials[1:]]
    f = links.findings(d, s.model_copy(update={"materials": mats}), carbon=False)
    assert len(f) == 1 and "23 mm" in f[0]["message"]
    f = links.findings(d, s, carbon=True)
    assert [x["fix"]["field"] for x in f] == ["carbon_item"]
