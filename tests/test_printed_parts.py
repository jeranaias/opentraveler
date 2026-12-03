"""Printed parts: the print spec and its sources, structural checks (layer direction, proof
test, lot sampling), slicer times, the drawing note, the traveler's print record and the
print files (STL, 3MF, plate nesting). Synthetic parts only (examples/printed)."""

from __future__ import annotations

import json
import os
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from mfgr.families import printing as P
from mfgr.families import slicer_times as T
from mfgr.model import BBox, PartGeometry, PartInput, PrintDefault, PrintSpec, StockKind, Vec3

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples" / "printed"
GOLDEN = ROOT / "tests" / "golden" / "printed"
sys.path.insert(0, str(EX))
import parts as ex  # noqa: E402

sys.path.remove(str(EX))


def geo(x=80.0, y=40.0, z=6.0) -> PartGeometry:
    return PartGeometry(source_file="x.step", bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=x, y=y, z=z)),
                        volume_mm3=x * y * z, surface_area_mm2=2 * (x * y + y * z + x * z), stock=StockKind.plate,
                        stock_size_mm=(x, y, z), features=[], face_count=6, is_rotational=False,
                        is_sheet_metal=False, removed_volume_mm3=0.0)


def part(**kw) -> PartInput:
    base = dict(part_number="EX-1", step_path="x.step", quantity=10, process_family="printed")
    return PartInput(**{**base, **kw})


def shop(**kw):
    s = ex.print_shop()
    return s.model_copy(update={"printing": s.printing.model_copy(update=kw)}) if kw else s


# ------------------------------------------------------------------ spec sources

def test_sources_part_then_shop_default_then_drafted():
    r = P.resolve(part(material="ASA", print_spec=PrintSpec(walls=6)), geo(), shop())
    sp = r.spec
    assert sp.walls == 6 and sp.sources["walls"] == "part"
    assert sp.infill_pct == 20 and sp.sources["infill_pct"] == "shop default (ASA)"
    assert sp.orientation == "+z" and sp.sources["orientation"].startswith("drafted")
    assert sp.printer == "FDM-01" and sp.sources["printer"] == "shop printer"
    assert not r.structural and not r.questions and not r.confirmations


def test_builtin_default_asks_for_a_confirmation_not_a_question():
    r = P.resolve(part(material="PETG"), geo(), None)
    assert r.spec.walls == 3 and r.spec.sources["walls"] == "built-in default (PETG)"
    assert not r.questions
    assert any("built-in starting point for PETG" in c for c in r.confirmations)
    assert r.density_g_cm3 == pytest.approx(1.27)


def test_longest_material_word_wins():
    assert P.match_default("PA12-CF black", P.BUILTIN_DEFAULTS).material == "PA12-CF"
    assert P.match_default("PA12 powder", P.BUILTIN_DEFAULTS).material == "PA12"
    assert P.match_default("aluminium", P.BUILTIN_DEFAULTS) is None
    assert P.match_default("pa12cf", P.BUILTIN_DEFAULTS).material == "PA12-CF"  # written without the hyphen
    assert P.match_default("polylactic", P.BUILTIN_DEFAULTS) is None


def test_powder_bed_drops_fdm_only_settings():
    s = shop(defaults=[PrintDefault(material="PA12", spec=PrintSpec(process="SLS", layer_mm=0.1, walls=3,
                                                                     infill_pct=20))])
    r = P.resolve(part(material="PA12"), geo(), s)
    assert r.spec.process == "SLS" and r.spec.walls is None and r.spec.infill_pct is None
    assert r.spec.supports.startswith("none")
    assert "infill" not in P.settings_text(r.spec)


def test_smallest_size_up_when_no_orientation():
    assert P.flat_orientation(geo(20, 100, 60)) == "+x"
    assert P.flat_orientation(geo(80, 40, 6)) == "+z"


# ------------------------------------------------------------------ structural

@pytest.mark.parametrize("kw,why", [
    (dict(material="PA12-CF"), "carbon-fibre"),
    (dict(material="CF-nylon"), "carbon-fibre"),
    (dict(material="PETG", print_spec=PrintSpec(load_n=100)), "load is declared"),
    (dict(material="PETG", print_spec=PrintSpec(structural=True)), "stated"),
])
def test_structural_is_stated_or_inferred(kw, why):
    r = P.resolve(part(**kw), geo(), shop())
    assert r.structural and why in r.why_structural


def test_structural_part_asks_for_what_is_missing():
    r = P.resolve(part(material="PA12-CF"), geo(), shop())
    q = " ".join(r.questions)
    assert "build orientation" in q and "main load direction" in q and "design load" in q
    # the walls and infill came from the default: confirmed once, not asked
    assert any("walls" in c and "infill" in c for c in r.confirmations)


def test_z_tension_is_raised_and_along_layers_is_not():
    up = P.resolve(part(material="PA12-CF", print_spec=PrintSpec(orientation="+z", load_direction="z", load_n=200)),
                   geo(), shop())
    assert any(q.startswith("Z-tension") for q in up.questions)
    flat = P.resolve(part(material="PA12-CF", print_spec=PrintSpec(orientation="+z", load_direction="x", load_n=200)),
                     geo(), shop())
    assert not flat.questions and any("along the layers" in n for n in flat.notes)
    # a vector 30 deg out of the layer plane: a note, not a question
    tilt = P.resolve(part(material="PA12-CF", print_spec=PrintSpec(orientation="+z", load_direction=(0.866, 0, 0.5),
                                                                   load_n=200)), geo(), shop())
    assert not tilt.questions and any("30 deg out of the layer plane" in n for n in tilt.notes)
    bad = P.resolve(part(material="PA12-CF", print_spec=PrintSpec(orientation="+z", load_direction="sideways",
                                                                  load_n=200)), geo(), shop())
    assert any("not a model axis" in q for q in bad.questions)


def test_proof_load_and_sampling_from_the_shop():
    r = P.resolve(part(material="PA12-CF", print_spec=PrintSpec(orientation="+y", load_direction="x", load_n=300)),
                  geo(), shop(proof_factor=2.0, sample_every=10))
    assert P.proof_load(r) == 600
    t = P.proof_text(r)
    assert "600 N along X" in t and "1 part in every 10" in t
    coupon = P.resolve(part(material="PA12-CF"), geo(), shop())
    assert "coupon" in P.proof_text(coupon)


# ------------------------------------------------------------------ slicer times

def test_slicer_time_formats(tmp_path):
    assert T.parse_duration("1h 32m") == pytest.approx(92)
    assert T.parse_duration("01:32:30") == pytest.approx(92.5)
    assert T.parse_duration("32:30") == pytest.approx(32.5)
    assert T.parse_duration("45") == 45
    assert T.parse_duration("1d 2h") == pytest.approx(1560)
    with pytest.raises(T.SlicerTimesError):
        T.parse_duration("soon")
    c = tmp_path / "t.csv"
    c.write_text("part_number,revision,print_time,parts\nA-1,A,2h,4\nB-2,,30,1\nC-3,B,,\n", encoding="utf-8")
    with pytest.raises(T.SlicerTimesError):
        T.load(c)
    c.write_text("part_number,revision,print_time,parts\nA-1,A,2h,4\nB-2,,30,1\n", encoding="utf-8")
    t = T.load(c)
    assert T.lookup(t, part(part_number="A-1", revision="A")) == pytest.approx(30)
    assert T.lookup(t, part(part_number="A-1", revision="B")) is None
    assert T.lookup(t, part(part_number="B-2", revision="C")) == 30
    j = tmp_path / "t.json"
    j.write_text(json.dumps([{"part": "A-1", "seconds": 600}]), encoding="utf-8")
    assert T.lookup(T.load(j), part(part_number="A-1")) == pytest.approx(10)
    j.write_text(json.dumps({"A-1": "1h"}), encoding="utf-8")
    assert T.lookup(T.load(j), part(part_number="A-1")) == 60


def test_configured_times_file_and_a_bad_one_is_logged(tmp_path, monkeypatch, caplog):
    from mfgr import pipeline

    f = tmp_path / "print_times.csv"
    f.write_text("part_number,minutes\nA-1,12\n", encoding="utf-8")
    monkeypatch.delenv("MFGR_PRINT_TIMES", raising=False)
    monkeypatch.setenv("MFGR_DATA_DIR", str(tmp_path))
    assert pipeline.load_print_times() == {("A-1", ""): 12}
    f.write_text("part_number,minutes\nA-1,-3\n", encoding="utf-8")
    assert pipeline.load_print_times() is None
    assert "not read" in caplog.text


# ------------------------------------------------------------------ routing and plan

def _route(p: PartInput, g: PartGeometry, s, times=None):
    from mfgr.families.plans import draft_family_plan
    from mfgr.families.routing import draft_family_routing

    r = draft_family_routing(p, g, s, "printed", "", times)
    return r, draft_family_plan(p, g, r, "printed", s)


def test_structural_routing_adds_post_steps_and_the_proof_test():
    p = part(material="PA12-CF", quantity=40, print_spec=PrintSpec(
        orientation="+y", load_direction="x", load_n=300, post=["anneal 80 C 4 h", "heat-set inserts M4 x2"]))
    r, plan = _route(p, geo(), shop(sample_every=20))
    descs = [o.description for o in r.operations]
    assert descs[0].startswith("Print (FDM, FDM-01) in PA12-CF") and "+Y up" in descs[0]
    assert "anneal 80 C 4 h" in descs and "Fit inserts in 2 hole(s)" in descs
    proof = next(o for o in r.operations if o.description.startswith("First-article proof-load test"))
    # the proof test runs on 2 of the 40 parts (the first, then 1 in 20): its time per part says so
    assert proof.confidence.estimates["tests_per_lot"] == 2
    assert proof.machine_min_per_part == pytest.approx(20 * 2 / 40)
    assert r.print_spec is not None and r.print_spec.structural
    row = next(c for c in plan.characteristics if c.description.startswith("Proof load 450 N along X"))
    assert row.sampling.kind == "every_n" and row.sampling.n == 20 and row.critical
    assert row.operation_seq == proof.seq
    assert any(n.startswith("Lot sampling") for n in plan.notes)


def test_non_structural_routing_has_no_test_and_records_mass():
    r, plan = _route(part(material="ASA"), geo(), shop())
    assert not any(o.description.startswith("First-article") for o in r.operations)
    assert not any("anneal" in o.description.lower() for o in r.operations)
    assert any(c.description.startswith("Mass: record") for c in plan.characteristics)
    assert any(c.description.startswith("Layers fused") for c in plan.characteristics)


def test_slicer_time_replaces_the_per_mass_estimate():
    p = part(material="ASA")
    est, _ = _route(p, geo(), shop())
    sl, _ = _route(p, geo(), shop(), times={("EX-1", ""): 42.0})
    assert "measure_mass" in est.operations[0].confidence.estimates
    assert sl.operations[0].machine_min_per_part == 42.0
    assert sl.operations[0].confidence.estimates == {"slicer_min": 42.0}
    assert sl.print_spec.sources["slicer_min"] == "slicer times file"
    assert "print_fdm" in est.confirmations[0] and "print_fdm" not in " ".join(sl.confirmations)


def test_machined_and_composite_parts_get_no_print_spec():
    from mfgr.families.routing import draft_family_routing

    r = draft_family_routing(part(material="Glass/foam sandwich sheet", process_family="routed_panel"),
                             geo(300, 80, 6), shop(), "routed_panel")
    assert r.print_spec is None


def test_drawing_note_is_one_block_with_every_setting():
    r = P.resolve(part(material="PA12-CF", print_spec=PrintSpec(orientation="+y", load_direction="x", load_n=300,
                                                                post=["anneal"])), geo(), shop())
    note = P.drawing_note(r.spec, True, "Proof load 450 N along X")
    lines = note.split("\n")
    assert lines[0] == "PRINT SETTINGS (MAKE TO THESE):"
    for want in ("PRINTER: FDM-01", "LAYER HEIGHT: 0.15 MM", "BUILD ORIENTATION: +Y UP", "POST-PROCESSING: ANNEAL",
                 "STRUCTURAL: MAIN LOAD ALONG X", "PROOF LOAD 450 N ALONG X"):
        assert want in lines, want


# ------------------------------------------------------------------ API submission field

def test_submission_print_spec_field():
    from fastapi import HTTPException

    from mfgr.api.app import item_fields

    got = item_fields({}, print_spec='{"orientation": "+x", "load_n": 50, "sources": {"x": "y"}}')
    assert got["print_spec"].orientation == "+x" and got["print_spec"].sources == {}
    assert item_fields({"print": {"walls": 4}})["print_spec"].walls == 4
    with pytest.raises(HTTPException):
        item_fields({}, print_spec='{"orientation": "up"}')
    with pytest.raises(HTTPException):
        item_fields({}, print_spec="not json")


def test_approval_hash_leaves_out_an_absent_print_spec():
    from mfgr.model import _LATER_DEFAULTS

    assert _LATER_DEFAULTS["part"]["print_spec"] is None and _LATER_DEFAULTS["routing"]["print_spec"] is None


# ------------------------------------------------------------------ print files

def _cube(w, d, h):
    v = [(x, y, z) for x in (0, w) for y in (0, d) for z in (0, h)]
    t = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4),
         (1, 5, 7), (1, 7, 3)]
    return v, t


def test_orientation_puts_the_named_axis_up():
    from mfgr.exports.printfiles import bounds, orient

    m = orient(_cube(80, 40, 6), "+y")
    lo, hi = bounds(m)
    assert hi[2] - lo[2] == pytest.approx(40) and lo[2] == pytest.approx(0)
    assert hi[0] - lo[0] == pytest.approx(80) and hi[1] - lo[1] == pytest.approx(6)
    assert (lo[0] + hi[0]) == pytest.approx(0)
    m = orient(_cube(80, 40, 6), "-x")
    lo, hi = bounds(m)
    assert hi[2] - lo[2] == pytest.approx(80)


def test_nest_groups_rows_plates_turns_and_refuses_oversize():
    from mfgr.exports.printfiles import Item, nest

    its = [Item("A", 100, 50, 10, 5, "g1", "P", (250, 120)), Item("B", 30, 200, 5, 1, "g1", "P", (250, 120)),
           Item("C", 60, 60, 5, 1, "g2", "P", (250, 250)), Item("D", 300, 300, 5, 1, "g2", "P", (250, 250))]
    plates, big = nest(its, 5.0)
    assert big and big[0].startswith("D:")
    g1 = [p for p in plates if p.group == "g1"]
    # A: two per row (100 + 5 + 100 <= 250), two rows (50 + 5 + 50 <= 120) per plate; B turned to 200 x 30
    assert sum(len(p.placements) for p in g1) == 6
    b = next(pl for p in g1 for pl in p.placements if pl.part == "B")
    assert b.turned
    for p in plates:  # nothing overlaps or leaves the plate
        for pl in p.placements:
            assert 0 < pl.x < p.size[0] and 0 < pl.y < p.size[1]
    assert {p.group for p in plates} == {"g1", "g2"}


def test_3mf_is_valid_core_xml_with_per_object_settings(tmp_path):
    from mfgr.exports.printfiles import OT_NS, orient, write_3mf

    sp = PrintSpec(process="FDM", material="PETG", layer_mm=0.2, walls=3, orientation="+z", post=["anneal"],
                   structural=True)
    m = orient(_cube(10, 10, 10), "+z")
    f = write_3mf(tmp_path / "p.3mf", [("A", m, sp)], [(0, 20.0, 20.0, False), (0, 40.0, 20.0, True)], "t")
    with zipfile.ZipFile(f) as z:
        assert set(z.namelist()) == {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"}
        root = ET.fromstring(z.read("3D/3dmodel.model"))
        ET.fromstring(z.read("[Content_Types].xml"))
        assert "3dmodel.model" in z.read("_rels/.rels").decode()
    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    assert root.get("unit") == "millimeter"
    obj = root.find("m:resources/m:object", ns)
    meta = {e.get("name"): e.text for e in obj.findall("m:metadatagroup/m:metadata", ns)}
    assert meta["ot:layer_mm"] == "0.2" and meta["ot:walls"] == "3" and meta["ot:structural"] == "true"
    assert len(obj.findall("m:mesh/m:triangles/m:triangle", ns)) == 12
    items = root.findall("m:build/m:item", ns)
    assert [i.get("transform").split()[-3:] for i in items] == [["20.000", "20.000", "0"], ["40.000", "20.000", "0"]]
    with zipfile.ZipFile(f) as z:
        assert f'xmlns:ot="{OT_NS}"' in z.read("3D/3dmodel.model").decode()  # custom metadata names are namespaced
    # the same input gives the same bytes (a released file can be compared)
    g = write_3mf(tmp_path / "q.3mf", [("A", m, sp)], [(0, 20.0, 20.0, False), (0, 40.0, 20.0, True)], "t")
    assert f.read_bytes() == g.read_bytes()


# ------------------------------------------------------------------ the example, end to end

@pytest.fixture(scope="module")
def drafted(tmp_path_factory):
    from mfgr import pipeline

    tmp = tmp_path_factory.mktemp("printed")
    steps = ex.main(tmp / "models")
    s = ex.print_shop()
    old = os.environ.get("MFGR_PRINT_TIMES")
    os.environ["MFGR_PRINT_TIMES"] = str(EX / "print_times.csv")
    try:
        out = {}
        for name in ("bracket", "cover"):
            p = pipeline.part_from_meta(ex.meta(name), steps[name])
            out[name] = pipeline.run(p, tmp / name, shop=s)
    finally:
        if old is None:
            os.environ.pop("MFGR_PRINT_TIMES", None)
        else:
            os.environ["MFGR_PRINT_TIMES"] = old
    return out, s, tmp


def _golden_of(d, shop) -> dict:
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from review_drawings import golden
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    from mfgr.exports.traveler import PRINT_SIGNOFF, print_record_rows, sampling_text, traveler_rows

    return {"drawing": golden(d.inspection, d.drawing),
            "traveler": {"operations": [r[:6] for r in traveler_rows(d, shop)],
                         "print_record": print_record_rows(d), "signoff": list(PRINT_SIGNOFF),
                         "checks": [[c.operation_seq, c.description, sampling_text(c.sampling.kind, c.sampling.n)]
                                    for c in d.inspection.characteristics]},
            "questions": d.routing.questions, "confirmations": d.routing.confirmations}


@pytest.mark.parametrize("name", ["bracket", "cover"])
def test_example_matches_its_golden_drawing_and_traveler(drafted, name):
    """tests/golden/printed/<name>.json: the plan rows and printed dimensions (no
    coordinates), the traveler's operations, print record and checks. Refresh after an
    intended change with MFGR_UPDATE_GOLDEN=1."""
    ds, s, _ = drafted
    got = json.loads(json.dumps(_golden_of(ds[name], s)))
    path = GOLDEN / f"{name}.json"
    if os.environ.get("MFGR_UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    assert got == json.loads(path.read_text(encoding="utf-8"))


def test_example_sheets_pass_the_gate_and_carry_the_print_block(drafted):
    from mfgr.api.service import lint_drawing

    ds, _, _ = drafted
    for name, d in ds.items():
        found = lint_drawing(d)
        assert found["ok"], (name, found)
        svg = Path(d.drawing.svg_path).read_text(encoding="utf-8")
        assert "PRINT SETTINGS (MAKE TO THESE):" in svg and "BUILD ORIENTATION" in svg
    assert "PROOF LOAD 450 N ALONG X" in Path(ds["bracket"].drawing.svg_path).read_text(encoding="utf-8")


def test_example_bracket_routing_and_cover_defaults(drafted):
    ds, _, _ = drafted
    b, c = ds["bracket"], ds["cover"]
    assert b.routing.print_spec.structural and not b.routing.questions
    assert b.routing.operations[0].machine_min_per_part == pytest.approx(72.0)  # 4h 48m over 4 parts
    assert not c.routing.print_spec.structural and not c.routing.questions
    assert c.routing.print_spec.sources["walls"] == "shop default (ASA)"


def test_example_traveler_pdf_has_the_print_record(drafted, tmp_path):
    import base64
    import re
    import zlib

    from mfgr.exports.traveler import write_traveler

    ds, s, _ = drafted
    p = write_traveler(ds["bracket"], tmp_path / "t.pdf", s, invariant=True)
    raw = p.read_bytes()
    text = ""
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.S):
        data = m.group(1).strip()
        if data.endswith(b"~>"):  # reportlab writes ASCII85 over Flate
            data = base64.a85decode(b"".join(data[:-2].split()))
        try:
            text += zlib.decompress(data).decode("latin-1")
        except zlib.error:
            text += data.decode("latin-1")
    text = text.replace(r"\(", "(").replace(r"\)", ")")  # PDF string escapes
    for want in ("Print record", "Printer ID", "Spool / lot", "Plate position", "Actual print time", "Mass (g)",
                 "first + 1 in 20"):
        assert want in text, want


def test_example_print_files(drafted, tmp_path):
    from mfgr.exports import export_all
    from mfgr.exports.printfiles import write_print_files

    ds, s, _ = drafted
    res = write_print_files([ds["bracket"], ds["cover"]], tmp_path / "pf", s)
    assert [p.name for p in res["stl"]] == ["EX-PRT-101_revA.stl", "EX-PRT-102_revA.stl"]
    summary = json.loads(res["plates"][0].read_text(encoding="utf-8"))
    # PA12-CF and ASA never share a plate; every copy of each lot is placed
    assert len({p["group"] for p in summary["plates"]}) == 2
    assert sum(p["parts"] for p in summary["plates"]) == 40 + 12
    assert not summary["too_big"]
    stl = res["stl"][0].read_bytes()
    n = int.from_bytes(stl[80:84], "little")
    assert n > 12 and len(stl) == 84 + 50 * n
    zp = export_all(ds["cover"], tmp_path / "ex", s, kinds=("print",))["print"][0]
    with zipfile.ZipFile(zp) as z:
        assert {"EX-PRT-102_revA.stl", "plate_01.3mf", "plates.json"} <= set(z.namelist())
