"""Interference (ASM-09), insertion paths (ASM-10), locating (ASM-11) and method statements
(ASM-12) on a synthetic box: two ribs with an open notch, a closing rib with a closed window and
a stringer that runs through all three. The stringer can be lowered into the notches only while
the closing rib is out; with the closing rib in, it has to slide in from the tip."""

from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient

from api_fakes import fake_stages, passing_checker
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly import bom_io, checks, collide, docs
from mfgr.assembly import draft as draft_mod
from mfgr.assembly import example
from mfgr.assembly import mesh as M

ROOT = "BOX-1"


def rib(closed: bool) -> M.Mesh:
    """6 mm rib, 200 wide: a 20 x 20 notch at the top centre (open), or a window under a top bar."""
    h = 120 if closed else 100
    parts = [M.box(6, 90, h, (0, -55, h / 2)), M.box(6, 90, h, (0, 55, h / 2)), M.box(6, 20, 80, (0, 0, 40))]
    if closed:
        parts.append(M.box(6, 20, 20, (0, 0, 110)))
    return M.merge(parts)


MESHES = {"RIB-N": rib(False), "RIB-C": rib(True), "STR-1": M.box(600, 20, 20, (0, 0, 90))}


def bom_csv(stringer_z: float = 0.0) -> str:
    rows = [
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        f"0,{ROOT},Box section,1,ea,assembly,,,,,",
        "1,RIB-N,Notched rib,1,ea,part,RIB-N.stl,,-200,0,0",
        "1,RIB-N,Notched rib,1,ea,part,RIB-N.stl,,0,0,0",
        "1,RIB-C,Closing rib,1,ea,part,RIB-C.stl,,200,0,0",
        f"1,STR-1,Stringer,1,ea,part,STR-1.stl,,0,0,{stringer_z}",
        "1,JIG-B,Build board,1,ea,fixture,,600 240 20,0,0,-20",
    ]
    return "\n".join(rows) + "\n"


LOC_RIB = {"method": "jig_stop", "features": "slot in the build board", "by": ["JIG-B"]}
LOC_STR = {"method": "notch", "features": "the notches in both ribs", "by": ["RIB-N"],
           "text": "push down until it seats on the notch floor"}
DOWN = {"dir": [0, 0, -1], "distance_mm": 120}
METHOD = {"hold": "spring clamps at every rib", "tools": ["spring clamps"]}


def seq(steps: list[dict]) -> dict:
    return {"schema": "opentraveler.sequence/3", "tolerances": {"interference_mm": 0.2, "path_step_mm": 5},
            "steps": steps}


def ribs_step(parts=("RIB-N", "RIB-C")) -> dict:
    return {"title": "Ribs into the board slots", "kind": "place", "parts": list(parts), "fixtures": ["JIG-B"],
            "place": {p: {"approach": DOWN, "locate": LOC_RIB} for p in parts}, "method": METHOD}


def stringer_step(place: dict | None = None) -> dict:
    return {"title": "Stringer into the ribs", "kind": "place", "parts": ["STR-1"],
            "place": {"STR-1": place or {"approach": DOWN, "locate": LOC_STR}}, "method": METHOD}


def drafted(sequence: dict, stringer_z: float = 0.0):
    bom = bom_io.load_bom(bom_csv(stringer_z).encode(), "bom.csv")
    steps = bom_io.load_sequence(json.dumps(sequence))
    shop = example.shop()
    d, seeds = draft_mod.draft_assembly("asm_test", bom, shop, {}, steps=steps)
    meta = bom_io.sequence_meta(json.dumps(sequence))
    d.tolerances, d.sequence_schema = meta["tolerances"], meta.get("schema")
    d.collisions = collide.analyse(d, MESHES)
    draft_mod.refresh(d, shop, {}, seeds)
    return d


def check(d, cid):
    return next(c for c in d.checks if c.id == cid)


def test_stringer_lowered_into_open_notches_before_the_closing_rib_is_clear():
    d = drafted(seq([ribs_step(["RIB-N"]), stringer_step(),
                     {**ribs_step(["RIB-C"]), "title": "Closing rib",
                      "place": {"RIB-C": {"path": [[700, 0, 0], [0, 0, 0]], "locate": LOC_RIB}}}]))
    # the closing rib cannot be lowered over the stringer, but it slides on from the tip end
    assert [c for c in d.collisions.clashes] == [], d.collisions.clashes
    assert check(d, "ASM-09").ok and check(d, "ASM-10").ok and check(d, "ASM-11").ok


def test_stringer_lowered_after_the_closing_rib_hits_it():
    d = drafted(seq([ribs_step(), stringer_step()]))
    hits = [c for c in d.collisions.clashes if c.kind == "path"]
    assert len(hits) == 1
    h = hits[0]
    assert d.mbom.line(h.b.split("/")[-1]).child == "RIB-C"
    # staged 120 mm up; the closing rib's top bar stops it after about 80 mm of the move
    assert 0.55 <= h.fraction <= 0.8, h.fraction
    r = check(d, "ASM-10")
    assert not r.ok and r.severity == "major"
    q = next(q for q in d.questions if q.code == "path_blocked")
    assert "Stringer can't be lowered in at op 20: it hits Closing rib at" in q.text
    assert "insert it before Closing rib (op 10)" in q.text


def test_closing_rib_lowered_over_the_stringer_is_blocked():
    d = drafted(seq([ribs_step(["RIB-N"]), stringer_step(), {**ribs_step(["RIB-C"]), "title": "Closing rib"}]))
    hits = [c for c in d.collisions.clashes if c.kind == "path"]
    assert len(hits) == 1 and d.mbom.line(hits[0].a).child == "RIB-C"
    assert d.mbom.line(hits[0].b).child == "STR-1"


def test_stringer_slid_in_from_the_tip_through_all_three_ribs_is_clear():
    d = drafted(seq([ribs_step(), stringer_step({"path": [[-700, 0, 0], [0, 0, 0]], "locate": LOC_STR})]))
    assert d.collisions.clashes == []
    assert check(d, "ASM-10").ok


def test_a_stringer_modelled_3_mm_low_interferes_with_the_notch_floors():
    d = drafted(seq([ribs_step(), stringer_step({"path": [[-700, 0, 0], [0, 0, 0]], "locate": LOC_STR})]),
                stringer_z=-3.0)
    inter = [c for c in d.collisions.clashes if c.kind == "interference"]
    assert inter and all(abs(c.depth_mm - 3.0) < 0.6 for c in inter), inter
    r = check(d, "ASM-09")
    assert not r.ok and r.severity == "critical"
    assert any("Stringer" in f and "overlap by" in f for f in r.findings)


def test_seated_faces_touching_are_not_interference():
    d = drafted(seq([ribs_step(), stringer_step({"path": [[-700, 0, 0], [0, 0, 0]], "locate": LOC_STR})]))
    assert not [c for c in d.collisions.clashes if c.kind == "interference"]


def test_a_part_with_no_locating_method_is_flagged_and_the_method_reaches_the_instructions():
    s = stringer_step({"path": [[-700, 0, 0], [0, 0, 0]]})
    d = drafted(seq([ribs_step(), s]))
    r = check(d, "ASM-11")
    assert not r.ok and any("Stringer" in f and "no locating method" in f for f in r.findings)
    d = drafted(seq([ribs_step(), stringer_step({"path": [[-700, 0, 0], [0, 0, 0]], "locate": LOC_STR})]))
    assert check(d, "ASM-11").ok
    row = next(r for r in docs.op_rows(d, 20) if r["part_number"] == "STR-1")
    assert row["located"] == "the notches in both ribs; push down until it seats on the notch floor"
    html = docs.booklet_html(d, MESHES)
    assert "Located by" in html and "spring clamps at every rib" in html and "<h3>Method</h3>" in html


def test_method_statement_gaps_on_a_bond_op():
    bond = {**stringer_step({"path": [[-700, 0, 0], [0, 0, 0]], "locate": LOC_STR}), "kind": "bond",
            "fixtures": ["JIG-B"], "method": {"hold": "clamps"}}
    d = drafted(seq([ribs_step(), bond]))
    r = check(d, "ASM-12")
    assert not r.ok and r.severity == "major" and r.mode == "block"
    assert any("name the adhesive" in f for f in r.findings) and any("give the cure" in f for f in r.findings)
    bond["method"] = {"hold": "clamps", "bond": {"adhesive": "epoxy paste", "bead": "3 mm", "open_time_min": 20},
                      "cure": {"min": 240, "temp_c": 23}}
    assert check(drafted(seq([ribs_step(), bond])), "ASM-12").ok


def test_legacy_sequences_block_by_default_and_warn_when_shop_configures_process_pack():
    from mfgr.model import AssemblyGatePolicy

    old = {"steps": [{"title": "Ribs", "kind": "place", "parts": ["RIB-N", "RIB-C"], "fixtures": ["JIG-B"]},
                     {"title": "Stringer", "kind": "place", "parts": ["STR-1"]}]}
    d = drafted(old)
    assert not checks.is_v3(d)
    # ASM-10, ASM-11, ASM-12 are blocking by default even on sequences without schema 3
    assert any(c.kind == "path" and c.default_path for c in d.collisions.clashes)
    for cid in ("ASM-10", "ASM-11", "ASM-12"):
        r = check(d, cid)
        assert not r.ok and r.severity == "major" and r.mode == "block", r
    # a shop config may downgrade specific gates to "warn" for a process pack
    shop = example.shop()
    shop.assembly_gates = [AssemblyGatePolicy(process_pack="legacy_pack",
                                              gates={"ASM-10": "warn", "ASM-11": "warn", "ASM-12": "warn"})]
    d.process_pack = "legacy_pack"
    d.checks = checks.run_checks(d, shop)
    for cid in ("ASM-10", "ASM-11", "ASM-12"):
        r = check(d, cid)
        assert not r.ok and r.mode == "warn" and r.severity == "minor", r
    assert not [c for c in checks.blocking(d) if c.id in ("ASM-10", "ASM-11", "ASM-12")]


def test_allow_overlap_needs_a_reason():
    with pytest.raises(bom_io.BomError):
        bom_io.sequence_meta(json.dumps({"steps": [], "allow_overlap": [{"a": "X", "b": "Y"}]}))


# ---------------------------------------------------------------- through the API


@pytest.fixture
def client(tmp_path):
    shop = example.shop()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=fake_stages(shop=lambda: shop), carbon=CarbonConfig(backend="mock"),
                  backend_factory=lambda cfg: InMemoryBackend(), release_impl=basic_release,
                  drawing_checker=passing_checker)
    with TestClient(create_app(svc, web_dist=False)) as c:
        yield c


def _stl(m: M.Mesh) -> bytes:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "m.stl"
        M.write_stl(m, p)
        return p.read_bytes()


def test_api_question_answered_with_a_path_from_the_tip(client):
    up = [("bom", ("bom.csv", bom_csv().encode(), "text/csv")),
          ("sequence", ("sequence.json", json.dumps(seq([ribs_step(), stringer_step()])).encode(), "application/json"))]
    for pn, m in MESHES.items():
        up.append(("meshes", (f"{pn}.stl", io.BytesIO(_stl(m)).read(), "model/stl")))
    r = client.post("/assemblies", files=up, data={"user": "j.engineer"})
    assert r.status_code == 201, r.text
    d = r.json()
    q = next(q for q in d["questions"] if q["code"] == "path_blocked")
    sc = client.get(f"/assemblies/{d['id']}/scene").json()
    step = sc["steps"]["20"]
    assert step["clashes"] and step["clashes"][0]["kind"] == "path"
    assert next(iter(step["locate"].values()))["text"].startswith("Located by: the notches in both ribs")
    assert ["Hold / clamp", "spring clamps at every rib"] in step["method"]
    r = client.post(f"/assemblies/{d['id']}/questions/{q['id']}/answer",
                    json={"value": {"path": [[-700, 0, 0]]}, "reason": "slide it in from the tip", "user": "j.engineer"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert not [x for x in d["questions"] if x["code"] == "path_blocked" and x["status"] != "answered"]
    assert next(c for c in d["checks"] if c["id"] == "ASM-10")["ok"]


@pytest.mark.parametrize("which", ["cart", "table"])
def test_shipped_examples_pass_every_check_with_no_findings(client, tmp_path, which):
    """The public examples are a showcase: real paths, locating, holds, method statements, nothing
    passing through anything. (The failing box above lives only in these tests.)"""
    w, kg = (example.write, example.CART_MASS_KG) if which == "cart" else (example.write_table, example.TABLE_MASS_KG)
    f = w(tmp_path / which)
    up = [("bom", ("bom.csv", f["bom"].read_bytes(), "text/csv")),
          ("sequence", ("s.json", f["sequence"].read_bytes(), "application/json"))]
    up += [("meshes", (p.name, p.read_bytes(), "model/gltf-binary")) for p in sorted(f["meshes"].glob("*.glb"))]
    r = client.post("/assemblies", files=up, data={"user": "j.engineer", "declared_mass_kg": str(kg)})
    assert r.status_code == 201, r.text
    d = r.json()
    assert [c["id"] for c in d["checks"] if not c["ok"]] == []
    # ASM-05 always states the roll-up it measured; the physics checks have nothing to say at all
    assert [(c["id"], c["findings"]) for c in d["checks"] if c["findings"] and c["id"] >= "ASM-08"] == []
    assert [q["text"] for q in d["questions"] if q["status"] != "answered"] == []
    sc = client.get(f"/assemblies/{d['id']}/scene").json()
    assert all(not s["clashes"] for s in sc["steps"].values())
    placed = [o for o in d["operations"] if o["consumes"]]
    assert placed and all(o["locate"] and o["method"] for o in placed)
