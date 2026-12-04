"""Process families and bought items: make/buy, shop-declared families and work-center
kinds, DXF-controlled outlines, the faceted fast path, title-block extras and the DRAFT
stamp. Models are synthetic (tests/family_parts.py), with made-up round sizes."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import family_parts as fp
from api_fakes import fake_stages, make_client, upload
from mfgr.families import BUILTIN_KINDS, catalogue, is_machined, kinds, resolve_family
from mfgr.families.routing import step_time
from mfgr.model import (FamilyCheck, FamilyStep, PartInput, ProcessFamily, ShopConfig, TitleBlockOptions, WorkCenter,
                        WorkCenterKind)
from mfgr.routing.shop import demo_shop

U = {"X-User": "j.engineer"}
WELD_WORDS = ("weld", "fit-up", "fit up", "gusset", "bead", "saw cut", "bar rect", "plate member")


def part(**kw) -> PartInput:
    base = dict(part_number="P-1", revision="A", description="Part", quantity=10, step_path="x.step")
    return PartInput(**{**base, **kw})


def shop_with(**kw) -> ShopConfig:
    return demo_shop().model_copy(update=kw)


# ------------------------------------------------------------------ family resolution

def test_resolve_family_order():
    s = demo_shop()
    assert resolve_family(part(make_buy="buy", process_family="printed"), None, s)[0] == "buy"
    assert resolve_family(part(process_family="wound_tube"), None, s)[0] == "wound_tube"
    assert resolve_family(part(shell_thickness_mm=2.0), None, s)[0] == "moulded_shell"
    assert resolve_family(part(material="Glass/foam sandwich sheet"), None, s)[0] == "routed_panel"
    assert resolve_family(part(material="PETG"), None, s)[0] == "printed"
    assert resolve_family(part(material="6061-T6"), None, s)[0] == "machined"
    fam, why = resolve_family(part(process_family="no_such_family"), None, s)
    assert fam == "machined" and "no_such_family" in why
    assert is_machined("machined") and not is_machined("routed_panel")


def test_shop_declares_its_own_family_and_kind():
    k = WorkCenterKind(id="vac_form", name="Vacuum forming", time_model="per_area", base_min=5, rate=20, setup_min=10)
    fam = ProcessFamily(id="vac_formed", name="Vacuum-formed sheet", material_keywords=["hips"],
                        steps=[FamilyStep(kind="vac_form", description="Vacuum form from the sheet", makes="all"),
                               FamilyStep(kind="inspect", description="Final inspection")],
                        checks=[FamilyCheck(description="Wall thickness", what="thickness", points=4)])
    s = shop_with(work_center_kinds=[k], process_families=[fam])
    assert "vac_form" in kinds(s) and set(BUILTIN_KINDS) <= set(kinds(s))
    assert "vac_formed" in catalogue(s)
    assert resolve_family(part(material="HIPS sheet 2 mm"), None, s)[0] == "vac_formed"
    from mfgr.shopconf.validate import problems

    bad = s.model_copy(update={"work_centers": s.work_centers + [
        WorkCenter(id="X1", name="X", kind="no_such_kind", process_id="P-X", process_name="X", max_envelope_mm=(1, 1, 1),
                   labor_rate_per_hr=1, machine_rate_per_hr=1, default_setup_min=0)]})
    msgs = json.dumps(problems(bad), default=str)
    assert "no_such_kind" in msgs


def test_time_models():
    k = kinds(None)
    m = {"area": 0.5, "mass": 0.2, "volume": 160.0, "length": 2.0, "count": 4}
    wc = demo_shop().work_centers[0]
    assert step_time(k["cure"], wc, m)[2] == pytest.approx(240.0)  # fixed
    assert step_time(k["cure"], wc, m)[1] == pytest.approx(0.0)  # an oven runs unattended
    assert step_time(k["layup"], wc, m)[2] == pytest.approx(10 + 60 * 0.5)  # per area
    assert step_time(k["print_fdm"], wc, m)[2] == pytest.approx(10 + 1500 * 0.2)  # per mass


# ------------------------------------------------------------------ checker rules

def test_edge_note_rule_accepts_the_family_edge_condition():
    from mfgr.drawing.draft import FAMILY_EDGE_NOTE
    from mfgr.drawing_lint.rules import rule_tbn03_notes

    class T:
        def __init__(self, s):
            self.s, self.region = s, "notes"

    class Sheet:
        texts = [T("1. DIMENSIONS ARE IN MILLIMETERS.")]

    class Ctx:
        meta: dict = {}
        sheet = Sheet()

    assert any("edge-break" in v.message for v in rule_tbn03_notes(Ctx()))
    for note in FAMILY_EDGE_NOTE.values():
        Sheet.texts = [T("1. DIMENSIONS ARE IN MILLIMETERS."), T("2. " + note)]
        assert not any("edge-break" in v.message for v in rule_tbn03_notes(Ctx())), note


def test_missing_work_center_question_links_to_the_shop_with_the_kind():
    from mfgr.shopconf.links import fix_for

    fx = fix_for("No work center for lay-up: add a work center of kind 'layup' on the Shop page.", demo_shop())
    assert fx["section"] == "work_centers" and fx["action"] == "add" and fx["prefill"] == {"kind": "layup"}


# ------------------------------------------------------------------ approval hash, export, title block

def test_approval_hash_ignores_new_fields_at_their_defaults(tmp_path):
    from mfgr.model import approval_hash

    from api_fakes import analyze, draft_drawing, draft_plan, draft_routing, shop
    from mfgr.model import Draft

    p = part()
    geo = analyze("x.step", str(tmp_path))
    r = draft_routing(p, geo, shop())
    pl = draft_plan(p, geo, r)
    d = Draft(id="d", part=p, geometry=geo, routing=r, inspection=pl,
              drawing=draft_drawing(p, "x.step", geo, pl, str(tmp_path)))
    h = approval_hash(d)
    legacy = json.loads(d.model_dump_json())
    for k in ("make_buy", "process_family", "dxf_controlled", "receiving_checks", "project"):
        legacy["part"].pop(k, None)
    legacy["routing"].pop("family", None)
    assert approval_hash(Draft.model_validate(legacy)) == h
    assert approval_hash(d.model_copy(update={"part": p.model_copy(update={"make_buy": "buy"})})) != h


def test_pdf_metadata_and_watermark(tmp_path):
    from mfgr.drawing.export import watermark_svg, write_pdf, write_svg
    from mfgr.drawing.sheet import Sheet

    sh = Sheet(420, 297, "A3")
    pdf = tmp_path / "a.pdf"
    write_pdf(sh, str(pdf), "T", metadata={"creator": "Shop CAD", "producer": "Shop CAD", "author": "Shop"},
              watermark="DRAFT")
    raw = pdf.read_bytes()
    assert b"Shop CAD" in raw
    svg = tmp_path / "a.svg"
    write_svg(sh, str(svg), watermark="DRAFT")
    assert "DRAFT" in svg.read_text(encoding="utf-8")
    assert "DRAFT" in watermark_svg("<svg></svg>", 420, 297, "DRAFT")


def test_title_block_extras_take_their_own_row():
    from mfgr.drawing.titleblock import EXTRA_ROW_H, TB_H, TITLE_EXTRA, tb_height

    assert tb_height() == TB_H
    tok = TITLE_EXTRA.set([("OWNER / IP", "Example Co"), ("MASS", "0.250 kg")])
    try:
        assert tb_height() == TB_H + EXTRA_ROW_H
    finally:
        TITLE_EXTRA.reset(tok)


def test_faceted_timeout_scales_with_face_count(tmp_path):
    from mfgr.geometry import MAX_TIMEOUT_S, TIMEOUT_FREE_FACES, face_estimate, scaled_timeout

    small = tmp_path / "s.step"
    small.write_text("#1=ADVANCED_FACE('',(),#2,.T.);\n" * 10)
    big = tmp_path / "b.step"
    big.write_text("#1=ADVANCED_FACE('',(),#2,.T.);\n" * (TIMEOUT_FREE_FACES + 50000))
    assert face_estimate(str(small)) == 10
    assert scaled_timeout(str(small), 120) == 120
    assert 120 < scaled_timeout(str(big), 120) <= MAX_TIMEOUT_S


# ------------------------------------------------------------------ API: fields, project filter, failed drafts

def test_submission_fields_round_trip_and_project_filter(tmp_path):
    client, svc, _ = make_client(tmp_path)
    with client:
        a = upload(client, tmp_path, project="Demo project", customer="Example", variant="B",
                   supplier="Acme", mpn="X-1", mass_kg="0.25", receiving_checks='["Colour per order"]',
                   dxf_controlled="true", dxf_file="P1.dxf")
        upload(client, tmp_path, project="Other")
        d = client.get(f"/drafts/{a}").json()
        p = d["part"]
        assert (p["project"], p["customer"], p["variant"], p["supplier"], p["mpn"]) == \
            ("Demo project", "Example", "B", "Acme", "X-1")
        assert p["mass_kg"] == 0.25 and p["receiving_checks"] == ["Colour per order"] and p["dxf_controlled"] is True
        body = client.get("/drafts", params={"project": "Demo project"}).json()
        assert [r["id"] for r in body["drafts"]] == [a]
        assert body["projects"] == ["Demo project", "Other"]
        r = client.post("/parts", data={"part_number": "Q", "revision": "A", "description": "d",
                                        "process_family": "no_such_family"},
                        files={"file": ("q.step", b"ISO-10303-21;", "application/step")})
        assert r.status_code == 422


def test_failed_draft_lists_its_part_number_and_description(tmp_path):
    def boom(*a, **k):
        raise RuntimeError("no solid body in the model")

    client, svc, _ = make_client(tmp_path, stages=fake_stages(analyze=boom))
    with client:
        upload(client, tmp_path, name="odd.step", part_number="RIB-7", description="Rib, sandwich")
        pend = client.get("/drafts").json()["pending"]
        assert pend and pend[0]["state"] == "failed"
        assert (pend[0]["part_number"], pend[0]["description"], pend[0]["filename"]) == \
            ("RIB-7", "Rib, sandwich", "odd.step")


# ------------------------------------------------------------------ end to end, real geometry

def _real_client(tmp_path):
    from mfgr import pipeline

    st = pipeline.Stages(shop=demo_shop, history=lambda: None)
    return make_client(tmp_path, stages=st)


def _post(client, step, **form):
    data = {"revision": "A", "quantity": "10", **form}
    r = client.post("/parts", data=data, files={"file": (step.name, step.read_bytes(), "application/step")})
    assert r.status_code == 202, r.text
    d = client.get(f"/drafts/{r.json()['draft_id']}")
    assert d.status_code == 200, d.text
    return d.json()


def _text(d) -> str:
    return " ".join([o["description"] for o in d["routing"]["operations"]] + d["routing"]["questions"]
                    + [c.get("label") or c["description"] for c in d["inspection"]["characteristics"]]).lower()


def test_e2e_routed_sandwich_panel(tmp_path):
    from mfgr.api.service import lint_drawing

    step = fp.sandwich_rib(tmp_path / "rib.step")
    client, svc, _ = _real_client(tmp_path)
    with client:
        d = _post(client, step, part_number="RIB-1", description="Rib", material="Glass/foam sandwich sheet",
                  dxf_controlled="true", dxf_file="RIB-1.dxf", project="Demo")
        assert d["routing"]["family"] == "routed_panel"
        kinds_used = [o["description"].split()[0].lower() for o in d["routing"]["operations"]]
        assert kinds_used[0] == "route" and any(o.startswith("seal") for o in kinds_used)
        assert not any(w in _text(d) for w in WELD_WORDS)
        assert not any("not a round design value" in r for c in d["inspection"]["characteristics"]
                       for r in c["confidence"]["reasons"])
        assert "pot " not in _text(d)  # lightening holes are not insert holes
        labels = [c.get("label") or "" for c in d["inspection"]["characteristics"]]
        assert any(lbl.startswith("Panel thickness") for lbl in labels)
        # every plan row is made by an operation and ballooned on the sheet
        assert all(c["operation_seq"] is not None for c in d["inspection"]["characteristics"])
        found = lint_drawing(svc.store.get_draft(d["id"]))
        assert found["critical"] == 0 and found["major"] == 0, found
        svg = client.get(f"/files/{d['id']}/drawing.svg").text
        assert "DRAFT" in svg and "OUTLINE PER DXF" in svg


def test_e2e_bought_kit(tmp_path):
    from mfgr.api.service import lint_drawing

    step = fp.kit(tmp_path / "strips.step", n=4)
    client, svc, _ = _real_client(tmp_path)
    with client:
        d = _post(client, step, part_number="STRIP-1", description="Strip set", make_buy="buy", supplier="Acme",
                  mpn="ST-6", mass_kg="0.12")
        assert d["routing"]["family"] == "buy" and d["inspection"]["kind"] == "receiving"
        assert d["drawing"]["required"] is True
        assert d["drawing"]["svg_path"] and d["drawing"]["pdf_path"] and d["drawing"]["dxf_path"]
        assert d["drawing"]["views"]
        svg = client.get(f"/files/{d['id']}/drawing.svg").text
        assert "SOURCE CONTROL" in svg and "ACME" in svg and "ST-6" in svg
        found = lint_drawing(svc.store.get_draft(d["id"]))
        assert found["critical"] == 0 and found["major"] == 0, found
        ops = d["routing"]["operations"]
        assert len(ops) == 1 and "kit of 4" in ops[0]["description"].lower()
        text = _text(d)
        assert "acme" in text and "st-6" in text and "pieces per kit: 4" in text and "mass 0.120 kg" in text
        assert not any(w in text for w in WELD_WORDS)
        assert not d["routing"]["questions"]
        assert not any("material" in q.lower() or "finish" in q.lower() for q in d["routing"]["questions"])


def test_e2e_moulded_shell_from_a_surface_model(tmp_path):
    step = fp.dome_shell(tmp_path / "dome.step")
    lay = WorkCenter(id="LAY-1", name="Lay-up bench", kind="layup", process_id="P-LAY", process_name="Lay-up", max_envelope_mm=(1, 1, 1),
                     labor_rate_per_hr=60, machine_rate_per_hr=0, default_setup_min=20)
    oven = WorkCenter(id="OVN-1", name="Oven", kind="cure", process_id="P-CURE", process_name="Cure", max_envelope_mm=(1, 1, 1),
                      labor_rate_per_hr=0, machine_rate_per_hr=10, default_setup_min=0)
    from mfgr import pipeline

    shop = demo_shop()
    shop = shop.model_copy(update={"work_centers": shop.work_centers + [lay, oven],
                                   "title_block": TitleBlockOptions(owner="Example Co", show_mass=True)})
    client, svc, _ = make_client(tmp_path, stages=pipeline.Stages(shop=lambda: shop, history=lambda: None))
    with client:
        d = _post(client, step, part_number="DOME-1", description="Dome", material="Glass/epoxy wet lay-up",
                  shell_thickness_mm="1.5", mass_kg="0.05")
        assert d["routing"]["family"] == "moulded_shell"
        descs = [o["description"].lower() for o in d["routing"]["operations"]]
        assert descs[0].startswith("lay up") and any("cure" in x for x in descs) and any("trim" in x for x in descs)
        assert [o["work_center_id"] for o in d["routing"]["operations"][:2]] == ["LAY-1", "OVN-1"]
        assert not d["routing"]["questions"]
        text = _text(d)
        assert "wall thickness" in text and "tap test" in text and not any(w in text for w in WELD_WORDS)
        svg = client.get(f"/files/{d['id']}/drawing.svg").text
        assert "Example Co" in svg and "DRAFT" in svg


def test_unlike_bodies_are_one_bought_unit_not_a_kit(tmp_path):
    from mfgr import pipeline

    step = fp.unit_with_arm(tmp_path / "unit.step")
    p = part(part_number="U-1", step_path=str(step), make_buy="buy")
    d = pipeline.run(p, tmp_path / "d", shop=demo_shop())
    assert d.geometry.bodies == 2
    assert "kit" not in d.routing.operations[0].description.lower()
    assert not any(c.description.startswith("Pieces per kit") for c in d.inspection.characteristics)
    assert any("one bought unit" in n.lower() for n in d.routing.notes)


def test_mass_note_in_kg_is_not_a_derived_coordinate():
    from mfgr.drawing_lint.rules import Ctx, rule_cmp04_decimals
    from mfgr.drawing_lint.svgsheet import SheetModel, Txt

    def ctx(text):
        sm = SheetModel.__new__(SheetModel)
        sm.texts = [Txt(s=text, x=20, y=20, size=3.5, rot=0, box=(20, 20, 120, 24), region="notes")]
        sm.segs = []
        return Ctx(sheet=sm)

    assert rule_cmp04_decimals(ctx("6. MASS 1.250 KG (0.0625)")) == []
    assert rule_cmp04_decimals(ctx("6. LENGTH 12.345"))


def test_faceted_model_is_no_longer_denied_a_sheet(tmp_path):
    from api_fakes import analyze
    from mfgr.pipeline import faceted_drawing

    geo = analyze("x.step", str(tmp_path))
    assert faceted_drawing(part(), geo) is None
    geo = geo.model_copy(update={"warnings": ["faceted model (8000 planar facets, a mesh-derived solid): ..."]})
    assert faceted_drawing(part(), geo) is None


def test_like_strips_laid_across_each_other_are_still_a_kit(tmp_path):
    from mfgr import pipeline

    step = fp.crossing_set(tmp_path / "set.step", n=3)
    d = pipeline.run(part(part_number="S-1", step_path=str(step), make_buy="buy"), tmp_path / "d", shop=demo_shop())
    assert "kit of 3" in d.routing.operations[0].description


def test_printed_part_overall_sizes_are_the_model_files(tmp_path):
    from mfgr import pipeline

    step = fp.plate(tmp_path / "p.step", length=120.37)
    d = pipeline.run(part(step_path=str(step), material="PETG"), tmp_path / "d", shop=demo_shop())
    assert d.routing.family == "printed"
    assert not any("round design value" in r for c in d.inspection.characteristics for r in c.confidence.reasons)


def test_long_routed_panel_drops_its_end_view_and_reads_at_half_scale(tmp_path):
    """A 1 m panel: the end view (a strip the panel's width long, its thickness high) adds
    nothing the front edge view does not show and would push the sheet to 1:5. Without it
    the panel reads at 1:2 or larger with the checker's sheet-use rules met."""
    from mfgr import pipeline
    from mfgr.api.service import lint_drawing
    from mfgr.drawing_lint import lint

    step = fp.sandwich_rib(tmp_path / "long.step", length=1000.0, width=120.0, holes=8, hole_dia=60.0)
    d = pipeline.run(part(step_path=str(step), material="Glass/foam sandwich sheet", dxf_controlled=True),
                     tmp_path / "d", shop=demo_shop())
    assert d.routing.family == "routed_panel"
    assert "right" not in d.drawing.views and {"front", "top", "iso"} <= set(d.drawing.views)
    found = lint_drawing(d)
    assert found["critical"] == 0 and found["major"] == 0, found
    rules = {v.rule for v in lint(Path(d.drawing.svg_path), plan=d.inspection, drawing=d.drawing, geometry=d.geometry)}
    assert not rules & {"LAY-07", "LAY-12"}
    svg = Path(d.drawing.svg_path).read_text(encoding="utf-8")
    assert re.search(r">\s*1:[12]\s*<", svg), "the panel is drawn at 1:1 or 1:2"
    # the thickness is still dimensioned, on the front (edge) view
    assert any((c.label or "").startswith("Panel thickness") for c in d.inspection.characteristics)


def test_heavy_faceted_upload_gets_projected_sheet_and_server_keeps_serving(tmp_path):
    """A mesh-derived solid through the API: analysed in the sandboxed subprocess, flagged
    as faceted, and projected cleanly via mesh silhouette/crease HLR (never denied a sheet)."""
    from mfgr.api.service import lint_drawing

    step = fp.faceted_strip(tmp_path / "mesh.step", n_u=48, n_v=24)  # 2256 facets
    client, svc, _ = _real_client(tmp_path)
    with client:
        d = _post(client, step, part_number="MESH-1", description="Mesh strip", material="PETG")
        assert any(w.startswith("faceted model") for w in d["geometry"]["warnings"])
        dr = d["drawing"]
        assert dr["required"] and dr["svg_path"] and dr["pdf_path"] and dr["dxf_path"]
        assert set(["front", "top", "iso"]) <= set(dr["views"])
        # API response sanitizes host paths to basenames; stored draft keeps local workspace paths
        assert "/" not in dr["svg_path"] and "\\" not in dr["svg_path"]
        stored = svc.store.get_draft(d["id"])
        assert Path(stored.drawing.svg_path).is_file() and Path(stored.drawing.pdf_path).is_file()
        assert Path(stored.drawing.dxf_path).is_file()
        assert dr["checks"]["views_present"] and dr["checks"]["outputs_valid"] and dr["checks"]["fits_sheet"]
        assert dr["checks"]["all_characteristics_dimensioned"]
        found = lint_drawing(stored)
        assert found["critical"] == 0, found
        assert client.get("/drafts").status_code == 200  # still serving
