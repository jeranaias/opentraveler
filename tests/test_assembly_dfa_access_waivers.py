"""Tests for composite-safe DFA, closed-tube & symmetric access checking,
substantive & targeted waivers, auto-linked MBOM draft gating, waypoint path resolution,
and crease-aware smooth normal rendering."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mfgr.api.store import Store
from mfgr.assembly import (
    bom_io,
    checks,
    dfa,
    draft as D,
    example,
    mesh as M,
    propose,
    render,
    service as asm_svc,
)
from mfgr.assembly.model import (
    AsmItem,
    Bom,
    BomLine,
    Clash,
    Collisions,
    GateWaiver,
)
from mfgr.assembly.propose import AccessEnvelope


def _tr(x: float = 0.0, y: float = 0.0, z: float = 0.0) -> list[float]:
    return [1.0, 0.0, 0.0, x, 0.0, 1.0, 0.0, y, 0.0, 0.0, 1.0, z, 0.0, 0.0, 0.0, 1.0]


def test_dfa_never_suggests_notches_on_thin_composite_skins_and_flags_held_with_jig():
    """Thin 0.8 mm composite shells / moulded_shell / wound_tube / cored_control_surface
    must receive 0 notch or tab_and_slot suggestions; op.held must NOT be hidden when
    a fixture is also listed (flagging the contradiction cleanly)."""
    bom = Bom(
        root="COMP-ASM",
        items={
            "COMP-ASM": AsmItem(part_number="COMP-ASM", description="Composite wing", kind="assembly"),
            "SKIN-UP": AsmItem(
                part_number="SKIN-UP", description="Upper composite skin", kind="part",
                family="moulded_shell", mass_kg=0.35, mesh="SKIN-UP.glb", tags=["skin"],
            ),
            "TUBE-SPAR": AsmItem(
                part_number="TUBE-SPAR", description="Wound carbon spar tube", kind="part",
                family="wound_tube", mass_kg=0.40, mesh="TUBE-SPAR.glb",
            ),
            "AILERON": AsmItem(
                part_number="AILERON", description="Cored control flap", kind="part",
                family="cored_control_surface", mass_kg=0.15, mesh="AILERON.glb",
            ),
            "FX-CRADLE": AsmItem(
                part_number="FX-CRADLE", description="OML cradle jig", kind="fixture",
                fixture_for=["COMP-ASM"],
            ),
        },
        lines=[
            BomLine(id="L001", parent="COMP-ASM", child="SKIN-UP", qty=1, find=1, placement=_tr()),
            BomLine(id="L002", parent="COMP-ASM", child="TUBE-SPAR", qty=1, find=2, placement=_tr(0, 0, 10)),
            BomLine(id="L003", parent="COMP-ASM", child="AILERON", qty=1, find=3, placement=_tr(0, 120, 0)),
        ],
    )
    meshes = {
        # 0.8 mm thin skin panel
        "SKIN-UP": M.box(600.0, 200.0, 0.8, center=(0.0, 0.0, 0.4)),
        "TUBE-SPAR": M.tube(15.2, 14.0, 600.0, axis="x", center=(0.0, 0.0, 0.0)),
        "AILERON": M.box(300.0, 60.0, 12.0, center=(0.0, 0.0, 6.0)),
    }
    shop = example.shop()
    steps = bom_io.load_sequence(json.dumps({
        "schema": "opentraveler.sequence/3",
        "steps": [
            {
                "seq": 10, "title": "Bond spar and skin in cradle", "kind": "bond",
                "fixtures": ["FX-CRADLE"], "parts": ["SKIN-UP", "TUBE-SPAR", "AILERON"],
                "fixed_min": 30.0, "cure_min": 240.0,
            },
        ],
    }))
    d, _ = D.draft_assembly("asm_comp", bom, shop, {k: m.bounds for k, m in meshes.items()}, steps=steps)
    op10 = d.op(10)
    assert op10 is not None
    # Mark SKIN-UP held by hand EVEN THOUGH FX-CRADLE is listed (contradiction + 240 min cure!)
    op10.held = ["L001"]
    d.collisions = Collisions(
        key="k_comp", tol_mm=0.2, step_mm=5.0,
        clashes=[
            Clash(kind="interference", op=10, a="L001", b="L002", depth_mm=1.2),
            Clash(kind="path", op=10, a="L001", b="L002", depth_mm=1.5),
            Clash(kind="path", op=10, a="L003", b="L001", depth_mm=1.0),
        ],
    )
    rep = dfa.analyse_dfa(d, meshes, shop)

    # Zero notch or tab_and_slot suggestions across ALL findings touching thin/composite shells
    forbidden = {"notch", "tab_and_slot"}
    for f in rep.findings:
        fix_kinds = {fx.kind for fx in f.suggested_fixes}
        assert not (fix_kinds & forbidden), f"Unexpected {fix_kinds & forbidden} on {f.part_number} ({f.category})"

    # Hand-held contradiction with has_jig=True is NOT hidden and is elevated to major for 240 min cure
    held_findings = [f for f in rep.findings if f.category == "no_fixture_hold" and f.line == "L001"]
    assert len(held_findings) == 1
    assert held_findings[0].severity == "major"
    assert "fixture" in held_findings[0].detail.lower()


def test_access_blocks_closed_tube_walls_and_is_lr_mirror_symmetric():
    """check_access must catch closed tube walls even when the tube has no vertices near
    the fastener, and must produce strictly symmetric L/R verdicts on mirrored sub-assemblies."""
    # 1. Fastener completely enclosed inside a closed tube with closed ends (no interior vertices along X!)
    bom_tube = Bom(
        root="TUBE-ASM",
        items={
            "TUBE-ASM": AsmItem(part_number="TUBE-ASM", description="Closed tube", kind="assembly"),
            "OUTER-TUBE": AsmItem(part_number="OUTER-TUBE", description="Closed composite tube",
                                  kind="part", mesh="OUTER-TUBE.glb"),
            "CAP-L": AsmItem(part_number="CAP-L", description="Left end cap", kind="part", mesh="CAP.glb"),
            "CAP-R": AsmItem(part_number="CAP-R", description="Right end cap", kind="part", mesh="CAP.glb"),
            "BOLT-INT": AsmItem(part_number="BOLT-INT", description="Internal M5 screw",
                                kind="buy", torque_nm=4.0, mesh="BOLT.glb", tags=["fastener"]),
        },
        lines=[
            BomLine(id="L001", parent="TUBE-ASM", child="OUTER-TUBE", qty=1, find=1, placement=_tr()),
            BomLine(id="L002", parent="TUBE-ASM", child="CAP-L", qty=1, find=2, placement=_tr(-301, 0, 0)),
            BomLine(id="L003", parent="TUBE-ASM", child="CAP-R", qty=1, find=3, placement=_tr(301, 0, 0)),
            BomLine(id="L004", parent="TUBE-ASM", child="BOLT-INT", qty=1, find=4, placement=_tr(0, 0, 0)),
        ],
    )
    meshes_tube = {
        "OUTER-TUBE": M.tube(82.0, 80.0, 600.0, axis="x", center=(0.0, 0.0, 0.0)),
        "CAP-L": M.box(2.0, 170.0, 170.0, center=(0.0, 0.0, 0.0)),
        "CAP-R": M.box(2.0, 170.0, 170.0, center=(0.0, 0.0, 0.0)),
        "BOLT-INT": M.box(8.0, 8.0, 12.0, center=(0.0, 0.0, 0.0)),
    }
    shop = example.shop()
    steps_tube = bom_io.load_sequence(json.dumps({
        "schema": "opentraveler.sequence/3",
        "steps": [
            {"seq": 10, "title": "Close tube and caps", "kind": "bench",
             "parts": ["OUTER-TUBE", "CAP-L", "CAP-R"]},
            {"seq": 20, "title": "Install trapped bolt", "kind": "bench", "parts": ["BOLT-INT"]},
        ],
    }))
    d_tube, _ = D.draft_assembly("asm_tube", bom_tube, shop, {k: m.bounds for k, m in meshes_tube.items()},
                                 steps=steps_tube)
    acc_tube = propose.check_access(d_tube, meshes_tube, shop)
    assert len(acc_tube) == 1
    assert acc_tube[0].ok is False
    assert "L001" in acc_tube[0].blocked_by

    # 2. Strictly symmetric Left/Right mirrored brackets + screws
    def _mirror_bom(sign: float) -> tuple[Bom, dict[str, M.Mesh]]:
        bom_m = Bom(
            root="MIR-ASM",
            items={
                "MIR-ASM": AsmItem(part_number="MIR-ASM", description="Mirror root", kind="assembly"),
                "WALL": AsmItem(part_number="WALL", description="Side shroud", kind="part", mesh="WALL.glb"),
                "SCREW": AsmItem(part_number="SCREW", description="M4 screw", kind="buy",
                                 torque_nm=2.5, mesh="SCREW.glb", tags=["fastener"]),
            },
            lines=[
                BomLine(id="L001", parent="MIR-ASM", child="WALL", qty=1, find=1,
                        placement=_tr(sign * 200.0, 0.0, 40.0)),
                BomLine(id="L002", parent="MIR-ASM", child="SCREW", qty=1, find=2,
                        placement=_tr(sign * 200.0, 0.0, 10.0)),
            ],
        )
        meshes_m = {
            "WALL": M.box(120.0, 80.0, 4.0, center=(sign * 30.0, 0.0, 2.0)),
            "SCREW": M.box(6.0, 6.0, 10.0, center=(0.0, 0.0, 0.0)),
        }
        return bom_m, meshes_m

    env = AccessEnvelope(tool_diameter_mm=20.0, tool_reach_mm=100.0, hand_mm=(90.0, 50.0, 140.0))
    verdicts = []
    for sign in (-1.0, 1.0):
        bm, mm = _mirror_bom(sign)
        st = bom_io.load_sequence(json.dumps({
            "schema": "opentraveler.sequence/3",
            "steps": [
                {"seq": 10, "title": "Mount shroud", "kind": "bench", "parts": ["WALL"]},
                {"seq": 20, "title": "Torque screw", "kind": "bench", "parts": ["SCREW"]},
            ],
        }))
        dm, _ = D.draft_assembly(f"asm_m_{int(sign)}", bm, shop, {k: m.bounds for k, m in mm.items()}, steps=st)
        res = propose.check_access(dm, mm, shop, env=env)
        assert len(res) == 1
        verdicts.append(res[0])

    assert verdicts[0].ok == verdicts[1].ok
    if verdicts[0].direction and verdicts[1].direction:
        d_l, d_r = verdicts[0].direction, verdicts[1].direction
        assert d_l[2] == pytest.approx(d_r[2], abs=1e-3)
        assert abs(d_l[0]) == pytest.approx(abs(d_r[0]), abs=1e-3)
        assert abs(d_l[1]) == pytest.approx(abs(d_r[1]), abs=1e-3)


def test_substantive_targeted_waivers_auto_link_child_gate_and_set_op_path(tmp_path):
    """Test service.py:
    1. Auto-link item.draft_id by (part_number, rev) on assembly creation.
    2. Block approval when linked child make draft is not approved, and unblock once approved.
    3. waive_gate() rejects placeholder / <20-char reasons and accepts op_seq + part_ref + role;
       targeted (op_seq, part_ref) waiver does NOT waive a sibling line on the same op.
    4. set_op_path() updates waypoints to resolve path_blocked cleanly (and rejects destructive remove)."""
    store = Store(tmp_path / "shop.sqlite3")
    shop = example.shop()

    # Seed a linked child make part draft in the drafts table (initially in_review)
    child_data = json.dumps({"part": {"part_number": "PART-MAKE-1", "revision": "B"}})
    with store._lock:
        store._db.execute(
            "INSERT INTO drafts (id, root_id, revision, status, part_number, data, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("drf_part_a", "drf_part_a", 1, "in_review", "PART-MAKE-1", child_data,
             "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        store._db.commit()

    bom = Bom(
        root="SVC-ASM",
        items={
            "SVC-ASM": AsmItem(part_number="SVC-ASM", description="Service test asm", kind="assembly"),
            "PART-MAKE-1": AsmItem(
                part_number="PART-MAKE-1", revision="B", description="Machined bracket",
                kind="part", make_buy="make", mass_kg=0.14, mesh="P1.glb",
            ),
            "PART-BUY-2": AsmItem(
                part_number="PART-BUY-2", revision="A", description="Bought spacer",
                kind="buy", make_buy="buy", mass_kg=0.05, mesh="P2.glb",
            ),
            "FX-B": AsmItem(
                part_number="FX-B", description="Bench fixture", kind="fixture",
                fixture_for=["SVC-ASM"], box_mm=(200, 120, 20), placement=_tr(0, 0, -20),
            ),
        },
        lines=[
            BomLine(id="L001", parent="SVC-ASM", child="PART-MAKE-1", qty=1, find=1, placement=_tr()),
            BomLine(id="L002", parent="SVC-ASM", child="PART-BUY-2", qty=1, find=2, placement=_tr(0, 0, 10)),
        ],
    )
    mesh_bytes = {}
    for name, dims in (("P1.glb", (80, 40, 10)), ("P2.glb", (20, 20, 10))):
        p = tmp_path / name
        M.write_glb(M.box(dims[0], dims[1], dims[2], center=(0, 0, dims[2] / 2)), p)
        mesh_bytes[name] = p.read_bytes()

    seq_json = json.dumps({
        "schema": "opentraveler.sequence/3",
        "steps": [
            {
                "seq": 10, "title": "Seat bracket and spacer", "kind": "bench",
                "fixtures": ["FX-B"], "parts": ["PART-MAKE-1", "PART-BUY-2"],
                "place": {
                    "PART-MAKE-1": {"approach": {"dir": [0, 0, -1], "distance_mm": 80}},
                    "PART-BUY-2": {"approach": {"dir": [0, 0, -1], "distance_mm": 80}},
                },
                "method": {"hold": "fixture"},
            },
        ],
    })
    svc = asm_svc.AssemblyService(store, tmp_path / "asm_store", shop_fn=lambda: shop)
    created = svc.create(
        json.dumps(bom.model_dump(mode="json")).encode(), "bom.json", "k.patel",
        sequence=seq_json.encode(), meshes=mesh_bytes,
    )
    aid = created.id

    # 1. Auto-linked draft_id by (part_number, revision)
    assert created.mbom.items["PART-MAKE-1"].draft_id == "drf_part_a"

    # 2. Substantive waiver validation: reject placeholders and <20 chars
    for bad_reason in ("ok", "waived", "n/a", "short note", "ok ok ok ok ok ok ok ok"):
        with pytest.raises(asm_svc.AsmInvalid):
            svc.waive_gate(aid, "ASM-11", bad_reason, "k.patel", op_seq=10, part_ref="L001", role="Lead ME")

    # 3. Targeted waiver for (op_seq=10, part_ref="L001") does NOT waive sibling L002!
    d_w1 = svc.waive_gate(
        aid, "ASM-11",
        "Bracket edge registered against precision fixture datum stop per first-article review",
        "k.patel", op_seq=10, part_ref="L001", role="Lead ME",
    )
    w1 = d_w1.waivers[0]
    assert w1.op_seq == 10 and w1.part_ref == "L001" and w1.role == "Lead ME"
    assert checks.waiver_matches_ref(w1, "op:10:L001") is True
    assert checks.waiver_matches_ref(w1, "op:10:L002") is False
    asm11 = next(c for c in d_w1.checks if c.id == "ASM-11")
    assert asm11.waived is False  # L002 still unwaived

    # Waive L002 as well -> now ASM-11 is fully covered
    svc.waive_gate(
        aid, "ASM-11",
        "Spacer concentric with bracket bore verified by pin gauge prior to torquing",
        "k.patel", op_seq=10, part_ref="L002", role="QA Eng",
    )

    # 4. Approval still blocked because linked child make draft 'drf_part_a' is 'in_review'!
    with pytest.raises(asm_svc.AsmConflict, match="PART-MAKE-1"):
        svc.approve(aid, "k.patel", "Approve assembly after waiver review")

    # Approve child draft -> assembly approval now succeeds
    with store._lock:
        store._db.execute("UPDATE drafts SET status='approved' WHERE id='drf_part_a'")
        store._db.commit()
    approved = svc.approve(aid, "k.patel", "Approve assembly after child draft approval")
    assert approved.status == "approved"

    # 5. set_op_path updates waypoints cleanly and rejects destructive 'remove' on path_blocked
    d_path = svc.set_op_path(
        aid, 10, "L002", [[0.0, 0.0, 120.0], [0.0, 0.0, 20.0], [0.0, 0.0, 0.0]],
        "k.patel", reason="Route spacer clear of adjacent fixture clamp",
    )
    assert d_path.op(10).paths["L002"] == [[0.0, 0.0, 120.0], [0.0, 0.0, 20.0], [0.0, 0.0, 0.0]]

    # Inject a synthetic path_blocked question and ensure destructive "remove" is rejected
    d_path.collisions.clashes = [
        Clash(kind="path", op=10, a="L002", b="L001", depth_mm=2.0),
    ]
    d_path.questions = D.questions(d_path, shop)
    svc._save(d_path)
    pb_q = next(q for q in d_path.questions if q.code == "path_blocked")
    with pytest.raises(asm_svc.AsmInvalid):
        svc.answer(aid, pb_q.id, {"action": "remove"}, "k.patel", "Should not allow destructive remove")


def test_render_smooth_face_normals_smooths_curved_shells_and_keeps_sharp_edges():
    """Angle-weighted smooth_face_normals (35 deg crease) must smooth curved cylindrical
    facets while preserving exact 90 deg face normals on a sharp cube."""
    # 1. Sharp 90 deg cube -> smoothed normals identical to flat face normals
    cube = M.box(40.0, 40.0, 40.0)
    tri_c = cube.v[cube.f]
    fn_c = np.cross(tri_c[:, 1] - tri_c[:, 0], tri_c[:, 2] - tri_c[:, 0])
    fn_c = fn_c / np.linalg.norm(fn_c, axis=1, keepdims=True)
    sn_c = render.smooth_face_normals(cube, fn_c, crease_deg=35.0)
    assert np.allclose(sn_c, fn_c, atol=1e-6)

    # 2. Curved 24-segment cylinder (15 deg dihedral < 35 deg crease) -> smoothed normals
    #    differ measurably from raw flat facet normals and adjacent curved faces blend smoothly
    tube = M.tube(50.0, 48.0, 200.0, axis="x", n=24)
    tri_t = tube.v[tube.f]
    fn_t = np.cross(tri_t[:, 1] - tri_t[:, 0], tri_t[:, 2] - tri_t[:, 0])
    fn_t = fn_t / np.linalg.norm(fn_t, axis=1, keepdims=True)
    sn_t = render.smooth_face_normals(tube, fn_t, crease_deg=35.0)
    assert np.allclose(np.linalg.norm(sn_t, axis=1), 1.0, atol=1e-6)
    wall_dots = np.einsum("ij,ij->i", fn_t[:48], sn_t[:48])
    assert float(wall_dots.mean()) < 0.9999
    assert float(wall_dots.min()) > 0.95
    w = GateWaiver(id="W1", gate="ASM-11", reason="Legacy waiver text over twenty chars", by="r.silva", at="2026-01-01")
    assert w.op_seq is None and w.part_ref == "" and w.role == ""
