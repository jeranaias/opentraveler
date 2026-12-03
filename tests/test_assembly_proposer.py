"""Section 2: Deterministic proposer (no AI) — contact graph with face normals, sequence search
with orientation flips, insertion direction search + 2-3 waypoint fallback, geometric locator
detection, configurable hand/tool access check, and human confirmation of all suggestions."""

from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from api_fakes import fake_stages, passing_checker
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly import bom_io, collide, example, mesh as M, propose, support
from mfgr.assembly.model import (AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume, mat4_translate)


def _bom(parts: dict[str, tuple[tuple[float, float, float], dict]],
         fixtures: dict[str, tuple] | None = None) -> Bom:
    items = {"SYN-ROOT": AsmItem(part_number="SYN-ROOT", kind="assembly", description="Synthetic test assembly")}
    lines = []
    for i, (pn, (xyz, extra)) in enumerate(parts.items(), start=1):
        items[pn] = AsmItem(part_number=pn, description=extra.get("description", pn), mesh=f"{pn}.glb",
                            **{k: v for k, v in extra.items() if k != "description"})
        lines.append(BomLine(id=f"L{i:03d}", parent="SYN-ROOT", child=pn, find=i, placement=mat4_translate(*xyz)))
    for pn, (xyz, size, extra) in (fixtures or {}).items():
        items[pn] = AsmItem(part_number=pn, kind="fixture", description=extra.get("description", pn),
                            placement=mat4_translate(*xyz), box_mm=size, fixture_for=["SYN-ROOT"],
                            **{k: v for k, v in extra.items() if k != "description"})
    return Bom(root="SYN-ROOT", items=items, lines=lines)


def _stl_bytes(m: M.Mesh) -> bytes:
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "m.stl"
        M.write_stl(m, p)
        return p.read_bytes()


def test_contact_graph_separates_touches_from_rests_on_by_face_normals():
    # Two cubes stacked in Z, plus a third cube touching only on the vertical +X side face
    cube = M.box(100, 100, 100, (0, 0, 50))
    bom = _bom(
        {"P-BOT": ((0, 0, 0), {"tags": ["structure"]}),
         "P-TOP": ((0, 0, 100), {"tags": ["structure"]}),
         "P-SIDE": ((100, 0, 0), {"tags": ["structure"]})},
        {"FX-FLOOR": ((0, 0, -20), (800, 800, 20), {"tags": ["surface"]})},
    )
    d = AssemblyDraft(id="asm_cg", root="SYN-ROOT", ebom=bom, mbom=bom)
    d.contacts = support.compute_contacts(d, {"P-BOT": cube, "P-TOP": cube, "P-SIDE": cube})
    g_up = propose.contact_graph(d, "upright")
    # L002 (P-TOP) touches AND rests on L001 (P-BOT); L001 touches L002 but does NOT rest on L002
    assert "L001" in g_up["touches"]["L002"] and "L001" in g_up["rests_on"]["L002"]
    assert "L002" in g_up["touches"]["L001"] and "L002" not in g_up["rests_on"]["L001"]
    # L003 (P-SIDE) touches L001 vertically, so it does NOT rest on L001 upright (only on FX-FLOOR)
    assert "L001" in g_up["touches"]["L003"]
    assert "L001" not in g_up["rests_on"]["L003"]
    assert "fx:FX-FLOOR" in g_up["rests_on"]["L003"]
    # Rotated to x_up (+X is up): L003 now rests on L001!
    g_x = propose.contact_graph(d, "x_up")
    assert "L001" in g_x["rests_on"]["L003"]
    # Inverted: L001 rests on L002!
    g_inv = propose.contact_graph(d, "inverted")
    assert "L002" in g_inv["rests_on"]["L001"] and "L001" not in g_inv["rests_on"]["L002"]


def test_proposer_sequences_slotted_rib_box_cleanly_with_notch_locators():
    from test_assembly_collide import MESHES as BOX_MESHES, bom_csv as box_bom_csv

    bom = bom_io.load_bom(box_bom_csv().encode(), "bom.csv")
    shop = example.shop()
    d = AssemblyDraft(id="asm_box", root=bom.root, ebom=bom, mbom=bom)
    d.contacts = support.compute_contacts(d, BOX_MESHES)
    ops, sugs, _acc, _g = propose.propose_assembly(d, BOX_MESHES, shop, d.contacts)
    d.operations = ops
    d.suggestions = sugs
    d.collisions = collide.analyse(d, BOX_MESHES)
    # Zero interference and zero path clashes!
    assert d.collisions.clashes == [], d.collisions.clashes
    assert support.check_support(d).ok
    # Stringer is placed before the closing rib (inside before closing)
    op_of = {c.line: o.seq for o in ops for c in o.consumes}
    str_line = next(ln.id for ln in bom.lines if ln.child == "STR-1")
    ribc_line = next(ln.id for ln in bom.lines if ln.child == "RIB-C")
    assert op_of[str_line] < op_of[ribc_line]
    # Geometric locator detection finds the open notches on the notched ribs for the stringer!
    str_op = next(o for o in ops if any(c.line == str_line for c in o.consumes))
    assert str_line in str_op.locate and str_op.locate[str_line].method == "notch"
    # Every guessed path and locator is marked as a suggestion
    assert any(s.kind == "path" and s.line == str_line and s.status == "suggested" for s in sugs)
    assert any(s.kind == "locate" and s.line == str_line and s.status == "suggested" for s in sugs)


def test_proposer_priorities_mounts_before_closure_heavy_late_finish_last():
    # Stacked simple parts: base, mount, internal pcb, heavy motor (buy, 4 kg), cover, finish decal
    plate = M.box(200, 200, 10, (0, 0, 5))
    small = M.box(40, 40, 20, (0, 0, 10))
    bom = _bom(
        {"P-BASE": ((0, 0, 0), {"description": "Chassis base", "tags": ["structure"], "mass_kg": 1.0}),
         "P-MNT": ((-50, 0, 10), {"description": "Motor mount bracket", "tags": ["mount"], "mass_kg": 0.3}),
         "P-PCB": ((50, 0, 10), {"description": "Control board", "kind": "buy", "mass_kg": 0.1}),
         "P-MTR": ((-50, 0, 30), {"description": "Drive motor", "kind": "buy", "tags": ["mechanical"], "mass_kg": 4.0}),
         "P-COV": ((50, 0, 30), {"description": "Top cover", "tags": ["closure"], "mass_kg": 0.2}),
         "P-LBL": ((50, 0, 50), {"description": "Identification label", "tags": ["finish"], "mass_kg": 0.01})},
        {"FX-BENCH": ((0, 0, -20), (400, 400, 20), {"tags": ["surface"]})},
    )
    meshes = {"P-BASE": plate, "P-MNT": small, "P-PCB": small, "P-MTR": small, "P-COV": small, "P-LBL": small}
    d = AssemblyDraft(id="asm_prio", root="SYN-ROOT", ebom=bom, mbom=bom)
    d.contacts = support.compute_contacts(d, meshes)
    ops, _sugs, _acc, _g = propose.propose_assembly(d, meshes, example.shop(), d.contacts)
    seq_by_pn = {bom.line(c.line).child: o.seq for o in ops for c in o.consumes}
    assert seq_by_pn["P-BASE"] <= seq_by_pn["P-MNT"]
    assert seq_by_pn["P-PCB"] < seq_by_pn["P-COV"]
    assert seq_by_pn["P-MNT"] < seq_by_pn["P-MTR"]
    assert seq_by_pn["P-LBL"] >= max(seq_by_pn["P-COV"], seq_by_pn["P-MTR"])


def test_insertion_direction_search_falls_back_to_2_waypoint_path():
    # A C-shaped overhang housing completely blocks straight insertion along +Z, -Z, -X, +Y, -Y,
    # while a back stop blocks +X after 35 mm; the part must slide +X to clear the overhang, then lift +Z!
    housing = M.merge([
        M.box(200, 120, 15, (0, 0, 7.5)),       # floor (z = 0..15)
        M.box(100, 120, 15, (-50, 0, 62.5)),    # overhang roof over x = -100..0 (z = 55..70)
        M.box(15, 120, 70, (-92.5, 0, 35)),     # back wall at x = -100..-85
        M.box(200, 15, 70, (0, -52.5, 35)),     # front side wall (y = -60..-45)
        M.box(200, 15, 70, (0, 52.5, 35)),      # back side wall (y = 45..60)
        M.box(15, 120, 70, (92.5, 0, 35)),      # far wall at x = 85..100 (blocks straight +X escape!)
    ])
    # Insert block tucked under the roof overhang at x = -60..-20, y = -20..20, z = 16..46
    insert = M.box(40, 40, 30, (-40, 0, 31))
    bom = _bom({"P-HSG": ((0, 0, 0), {"tags": ["structure"]}), "P-INS": ((0, 0, 0), {"tags": ["mechanical"]})})
    d = AssemblyDraft(id="asm_2wp", root="SYN-ROOT", ebom=bom, mbom=bom)
    bodies, _ = collide._bodies(d, {"P-HSG": housing, "P-INS": insert})
    for i, b in enumerate(bodies.values()):
        b.sample(2.0, seed=i + 1)
    res = propose.find_insertion_path(["L002"], bodies, ["L001"], support.orientation_matrix("upright"), d)
    assert res["clear"] is True, res
    assert res["kind"] in ("2_waypoint", "3_waypoint"), res
    assert len(res["path"]) >= 3 and res["path"][-1] == [0.0, 0.0, 0.0]
    # Verify collide.analyse accepts this proposed waypoint path with zero clashes
    d.operations = [
        AsmOp(seq=10, title="Housing", consumes=[Consume(line="L001", qty=1)]),
        AsmOp(seq=20, title="Insert", consumes=[Consume(line="L002", qty=1)], paths={"L002": res["path"]}),
    ]
    col = collide.analyse(d, {"P-HSG": housing, "P-INS": insert})
    assert col.clashes == [], col.clashes


def test_locator_detection_distinguishes_holes_pins_and_unconstrained_flat_parts():
    # Part 1: tube with bore along Y; Part 2: shaft through bore -> hole; Part 3: nut over shaft -> pin
    # Part 4: flat block sitting on flat plate -> None (no positive locator fabricated!)
    wheel = M.tube(50, 12.5, 40, "y", (0, 0, 60), n=24)
    axle = M.cylinder(12, 140, "y", (0, 0, 60), n=24)
    nut = M.tube(20, 13.0, 12, "y", (0, 60, 60), n=6)
    plate = M.box(200, 200, 10, (0, 0, 5))
    flat_block = M.box(40, 40, 20, (0, 0, 20))
    bom = _bom({
        "P-WHL": ((0, 0, 0), {}), "P-AXL": ((0, 0, 0), {}), "P-NUT": ((0, 0, 0), {}),
        "P-PLT": ((300, 0, 0), {}), "P-BLK": ((300, 0, 0), {}),
    })
    meshes = {"P-WHL": wheel, "P-AXL": axle, "P-NUT": nut, "P-PLT": plate, "P-BLK": flat_block}
    d = AssemblyDraft(id="asm_loc", root="SYN-ROOT", ebom=bom, mbom=bom)
    d.contacts = support.compute_contacts(d, meshes)
    bodies, _ = collide._bodies(d, meshes)
    for i, b in enumerate(bodies.values()):
        b.sample(2.0, seed=i + 1)

    loc_axle = propose.detect_locators("L002", ["L002"], bodies, ["L001"], d, d.contacts)
    assert loc_axle is not None and loc_axle["locate"].method == "hole"

    loc_nut = propose.detect_locators("L003", ["L003"], bodies, ["L001", "L002"], d, d.contacts)
    assert loc_nut is not None and loc_nut["locate"].method == "pin"

    # Flat block sitting on a flat plate with no stops/holes/notches -> None!
    loc_flat = propose.detect_locators("L005", ["L005"], bodies, ["L004"], d, d.contacts)
    assert loc_flat is None, loc_flat


def test_access_check_passes_with_open_enclosure_and_fails_when_lid_blocks_fastener():
    # Enclosure base (open top box), internal screw on the floor, and lid
    base = M.merge([
        M.box(160, 120, 6, (0, 0, 3)),
        M.box(160, 6, 80, (0, -57, 40)), M.box(160, 6, 80, (0, 57, 40)),
        M.box(6, 120, 80, (-77, 0, 40)), M.box(6, 120, 80, (77, 0, 40)),
    ])
    screw = M.cylinder(3, 14, "z", (0, 0, 13), n=12)
    lid = M.box(160, 120, 6, (0, 0, 83))
    bom = _bom({
        "P-BASE": ((0, 0, 0), {"description": "Enclosure base", "tags": ["structure"]}),
        "P-SCR": ((0, 0, 0), {"description": "Screw M4", "kind": "buy", "torque_nm": 2.0}),
        "P-LID": ((0, 0, 0), {"description": "Enclosure lid", "tags": ["closure"]}),
    })
    meshes = {"P-BASE": base, "P-SCR": screw, "P-LID": lid}

    # Good order: base -> screw (open top!) -> lid
    d_ok = AssemblyDraft(id="asm_acc_ok", root="SYN-ROOT", ebom=bom, mbom=bom, operations=[
        AsmOp(seq=10, title="Base", consumes=[Consume(line="L001", qty=1)]),
        AsmOp(seq=20, title="Fasten screw", consumes=[Consume(line="L002", qty=1)]),
        AsmOp(seq=30, title="Close lid", consumes=[Consume(line="L003", qty=1)]),
    ])
    acc_ok = propose.check_access(d_ok, meshes)
    assert len(acc_ok) == 1 and acc_ok[0].ok is True and acc_ok[0].kind == "fastener"

    # Bad order: base -> lid -> screw (lid blocks +Z, walls block ±X/±Y!)
    d_bad = AssemblyDraft(id="asm_acc_bad", root="SYN-ROOT", ebom=bom, mbom=bom, operations=[
        AsmOp(seq=10, title="Base", consumes=[Consume(line="L001", qty=1)]),
        AsmOp(seq=20, title="Close lid", consumes=[Consume(line="L003", qty=1)]),
        AsmOp(seq=30, title="Fasten screw", consumes=[Consume(line="L002", qty=1)]),
    ])
    acc_bad = propose.check_access(d_bad, meshes)
    assert len(acc_bad) == 1 and acc_bad[0].ok is False
    assert "L003" in acc_bad[0].blocked_by or "L001" in acc_bad[0].blocked_by


def test_proposer_suggestions_require_human_confirmation_before_approval(tmp_path):
    from test_assembly_collide import MESHES as BOX_MESHES
    from test_assembly_gates import _box_bom_csv

    shop = example.shop()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=fake_stages(shop=lambda: shop), carbon=CarbonConfig(backend="mock"),
                  backend_factory=lambda cfg: InMemoryBackend(), release_impl=basic_release,
                  drawing_checker=passing_checker)
    with TestClient(create_app(svc, web_dist=False)) as client:
        up = [("bom", ("bom.csv", _box_bom_csv().encode(), "text/csv"))]
        for pn, m in BOX_MESHES.items():
            up.append(("meshes", (f"{pn}.stl", _stl_bytes(m), "model/stl")))
        # Import WITHOUT sequence -> deterministic proposer runs automatically
        r = client.post("/assemblies", files=up, data={"user": "a.engineer", "declared_mass_kg": "1.5"})
        assert r.status_code == 201, r.text
        d = r.json()
        aid = d["id"]
        assert d["suggestions"] and all(s["status"] == "suggested" for s in d["suggestions"])

        # Answer sequence_guess question first
        for q in d["questions"]:
            if q["status"] != "answered":
                client.post(f"/assemblies/{aid}/questions/{q['id']}/answer",
                            json={"value": {"confirm": True}, "reason": "sequence looks right", "user": "a.engineer"})

        # Approval is STILL refused while proposer suggestions remain unconfirmed
        r = client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"})
        assert r.status_code == 409 and "suggestions" in r.text

        # Confirm one suggestion individually, then confirm the rest
        s0 = d["suggestions"][0]["id"]
        r = client.post(f"/assemblies/{aid}/suggestions/{s0}/confirm", json={"user": "m.chen", "reason": "verified"})
        assert r.status_code == 200
        assert next(s for s in r.json()["suggestions"] if s["id"] == s0)["status"] == "confirmed"

        # Reject one locator suggestion -> clears that locator on its op so ASM-11 fails!
        loc_sug = next(s for s in r.json()["suggestions"] if s["kind"] == "locate" and s["status"] == "suggested")
        r = client.post(f"/assemblies/{aid}/suggestions/{loc_sug['id']}/reject",
                        json={"user": "m.chen", "reason": "wrong locator feature"})
        assert r.status_code == 200
        asm11 = next(c for c in r.json()["checks"] if c["id"] == "ASM-11")
        assert not asm11["ok"]

        # Re-run proposer via endpoint, confirm all suggestions, check contacts endpoint
        r = client.post(f"/assemblies/{aid}/propose", json={"user": "m.chen"})
        assert r.status_code == 200
        assert any(s["status"] == "suggested" for s in r.json()["suggestions"])
        r = client.post(f"/assemblies/{aid}/suggestions/confirm-all", json={"user": "m.chen", "reason": "all checked"})
        assert r.status_code == 200
        assert all(s["status"] == "confirmed" for s in r.json()["suggestions"])

        cg = client.get(f"/assemblies/{aid}/contacts?orientation=upright").json()
        assert cg["touches"] and cg["rests_on"]
        hist = client.get(f"/assemblies/{aid}/history").json()
        actions = {h["action"] for h in hist}
        assert {"confirm_suggestion", "reject_suggestion", "propose_plan", "confirm_suggestions"} <= actions


def test_proposer_inserts_mid_build_flip_when_underside_part_would_be_unsupported():
    # Base slab (z = 100..120) stands on bench legs/blocks on floor (z = 0..100), top boss sits on top (z = 120..140),
    # and a bottom cover plate (z = 90..100) attaches ONLY to the underside of the slab (unsupported upright!).
    slab = M.box(200, 120, 20, (0, 0, 110))
    leg_l = M.box(20, 120, 100, (-90, 0, 50))
    leg_r = M.box(20, 120, 100, (90, 0, 50))
    top_boss = M.box(40, 40, 20, (0, 0, 130))
    under_cover = M.box(80, 60, 10, (0, 0, 95))  # touches slab underside (z=100) ONLY -> falls if upright!
    bom = _bom(
        {"P-LEGL": ((0, 0, 0), {"description": "Left stand leg", "tags": ["structure"]}),
         "P-LEGR": ((0, 0, 0), {"description": "Right stand leg", "tags": ["structure"]}),
         "P-SLAB": ((0, 0, 0), {"description": "Top slab", "tags": ["structure"]}),
         "P-BOSS": ((0, 0, 0), {"description": "Top mount boss", "tags": ["mechanical"]}),
         "P-UCOV": ((0, 0, 0), {"description": "Underside cover", "tags": ["closure"]})},
        {"FX-FLOOR": ((0, 0, -20), (400, 300, 20), {"tags": ["surface"]}),
         "FX-CRADLE": ((0, 0, 140), (400, 300, 20), {"tags": ["surface"]})},
    )
    meshes = {"P-LEGL": leg_l, "P-LEGR": leg_r, "P-SLAB": slab, "P-BOSS": top_boss, "P-UCOV": under_cover}
    d = AssemblyDraft(id="asm_midflip", root="SYN-ROOT", ebom=bom, mbom=bom)
    d.contacts = support.compute_contacts(d, meshes)
    ops, sugs, _acc, _g = propose.propose_assembly(d, meshes, example.shop(), d.contacts)
    d.operations = ops
    assert support.check_support(d).ok, support.check_support(d).findings
    assert any(o.kind == "flip" for o in ops), [o.title for o in ops]
    assert any(s.kind == "orientation" for s in sugs)

