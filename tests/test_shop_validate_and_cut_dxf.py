"""Synthetic tests for shop validation rules, tube stock support, approval-hash
backward compatibility, path hygiene, and 1:1 cut_dxf vs drawing-sheet DXF separation."""

from __future__ import annotations

import json
import re

from api_fakes import analyze as fake_analyze, draft_drawing, draft_plan, draft_routing, shop as fake_shop
from mfgr import pipeline
from mfgr.families.routing import draft_family_routing
from mfgr.geometry import analyze
from mfgr.model import (
    BBox,
    Draft,
    Material,
    PartGeometry,
    PartInput,
    StockKind,
    Vec3,
    WorkCenter,
    approval_hash,
)
from mfgr.routing.rules import plan_operations
from mfgr.routing.shop import demo_shop
from mfgr.shopconf.store import seed_shop
from mfgr.shopconf.validate import problems


def test_shop_validate_accepts_new_kinds_and_foam_core_density_and_warns_disabled_rules():
    s = seed_shop()
    extra_wcs = [
        WorkCenter(id="RCV-01", name="Receiving bay", kind="receiving", process_id="PRC-RCV",
                   process_name="Receiving", max_envelope_mm=(2000.0, 1500.0, 1500.0),
                   labor_rate_per_hr=40.0, machine_rate_per_hr=1.0, default_setup_min=0.0),
        WorkCenter(id="PT-01", name="Proof load rig", kind="proof_test", process_id="PRC-PT",
                   process_name="Proof test", max_envelope_mm=(1000.0, 1000.0, 1000.0),
                   labor_rate_per_hr=50.0, machine_rate_per_hr=5.0, default_setup_min=10.0),
        WorkCenter(id="NDT-01", name="Ultrasonic NDT", kind="ndt", process_id="PRC-NDT",
                   process_name="NDT", max_envelope_mm=(2000.0, 1500.0, 1000.0),
                   labor_rate_per_hr=60.0, machine_rate_per_hr=8.0, default_setup_min=10.0),
        WorkCenter(id="PNT-01", name="Paint booth", kind="paint", process_id="PRC-PNT",
                   process_name="Paint", max_envelope_mm=(3000.0, 2000.0, 1500.0),
                   labor_rate_per_hr=50.0, machine_rate_per_hr=10.0, default_setup_min=15.0),
    ]
    foam = Material(code="PVC-FOAM-80", name="PVC structural foam core 80 kg/m3",
                    density_g_cm3=0.08, machinability=2.0, is_cored=True)
    # Remove processes list so new process_ids don't need separate Process rows, or add them
    ok_shop = s.model_copy(update={
        "work_centers": list(s.work_centers) + extra_wcs,
        "materials": list(s.materials) + [foam],
        "processes": [],
    })
    assert problems(ok_shop) == []

    # Invalid densities (<= 0 or > 25) still fail validation even for foam core
    bad_zero = foam.model_copy(update={"density_g_cm3": 0.0})
    bad_high = foam.model_copy(update={"code": "HEAVY", "name": "Too heavy", "density_g_cm3": 30.0})
    probs_bad = problems(ok_shop.model_copy(update={"materials": list(s.materials) + [bad_zero, bad_high]}))
    assert any(p["row"] == "PVC-FOAM-80" and p["field"] == "density_g_cm3" for p in probs_bad)
    assert any(p["row"] == "HEAVY" and p["field"] == "density_g_cm3" for p in probs_bad)

    # Shop with mill_3ax WC but rules=['final_inspect', 'pack'] -> explicit machining-rules warning
    disabled_shop = ok_shop.model_copy(update={"rules": ["final_inspect", "pack"]})
    probs_rules = problems(disabled_shop)
    assert any(p["section"] == "general" and p["field"] == "rules"
               and "machining rules" in p["message"].lower() for p in probs_rules), probs_rules

    # Routing a machined part against that shop also emits a clear diagnostic naming the disabled rule
    geo = PartGeometry(
        source_file="block.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=80, y=40, z=10)),
        volume_mm3=30000.0, surface_area_mm2=8800.0, face_count=6,
        is_rotational=False, is_sheet_metal=False, stock=StockKind.plate,
        stock_size_mm=(86.0, 46.0, 12.0), removed_volume_mm3=17472.0, features=[],
    )
    part = PartInput(part_number="BLK-1", revision="A", description="Machined block",
                     material="AL6061-T6", quantity=5, step_path="block.step")
    plan = plan_operations(part, geo, disabled_shop, disabled_shop.materials[0], None)
    assert any("mill_setup_per_axis" in q for q in plan.questions), plan.questions


def test_tube_stock_support_in_machining_rules():
    shop = demo_shop()
    mat = next(m for m in shop.materials if m.code == "AL6061-T6")
    # Hollow tube: volume is only 15% of solid bar envelope -> must NOT trigger false 90% bar-removal doubt
    geo = PartGeometry(
        source_file="strut_tube.step",
        bbox=BBox(min=Vec3(x=0, y=-15, z=-15), max=Vec3(x=300, y=15, z=15)),
        volume_mm3=30000.0, surface_area_mm2=50000.0, face_count=4,
        is_rotational=True, is_sheet_metal=False, stock=StockKind.tube,
        stock_size_mm=(305.0, 30.0, 30.0), removed_volume_mm3=185000.0, features=[],
    )
    part = PartInput(part_number="TUBE-1", revision="A", description="Structural tube strut",
                     material="AL6061-T6", quantity=4, step_path="strut_tube.step")
    plan = plan_operations(part, geo, shop, mat, None)
    assert any("saw cut tube stock" in o.description.lower() for o in plan.ops)
    assert not any("machining would remove" in q.lower() for q in plan.questions)


def test_approval_hash_backward_compatible_with_new_optional_fields(tmp_path):
    p = PartInput(part_number="HASH-1", revision="A", description="Legacy part", quantity=10, step_path="p.step")
    geo = fake_analyze("p.step", str(tmp_path))
    r = draft_routing(p, geo, fake_shop())
    pl = draft_plan(p, geo, r)
    dr = draft_drawing(p, "p.step", geo, pl, str(tmp_path))
    d = Draft(id="d-hash", part=p, geometry=geo, routing=r, inspection=pl, drawing=dr)
    h_now = approval_hash(d)

    # Simulate legacy saved JSON predating newer optional fields
    legacy = json.loads(d.model_dump_json())
    for k in ("facility", "unit_cost", "currency", "ply_schedule", "cure_cycle", "kit_qty",
              "cut_dxf_path", "serialized", "critical", "flight_critical"):
        legacy["part"].pop(k, None)
    for k in ("obb_size_mm", "prismatic_polygonal", "arc_sweep_deg",
              "is_planar_constant_thickness", "largest_flat_axis", "needs_supports"):
        legacy["geometry"].pop(k, None)
    assert approval_hash(Draft.model_validate(legacy)) == h_now

    # Non-default new field changes the signed hash
    d_changed = d.model_copy(update={"part": p.model_copy(update={"facility": "FAC-A"})})
    assert approval_hash(d_changed) != h_now


def test_source_path_basename_hygiene_and_disk_json(tmp_path):
    from build123d import Box, export_step

    step = tmp_path / "clean_plate.step"
    export_step(Box(80.0, 40.0, 6.0), str(step))
    geo = analyze(str(step), str(tmp_path / "geo"), isolate=False)
    assert geo.source_file == "clean_plate.step"
    assert "/" not in geo.source_file and "\\" not in geo.source_file and ":" not in geo.source_file

    part = PartInput(part_number="HYG-1", revision="A", description="Clean plate",
                     material="PETG", quantity=5, step_path=str(step),
                     cut_dxf_path=str(tmp_path / "profile_1to1.dxf"))
    out = tmp_path / "out"
    pipeline.run(part, out, shop=demo_shop())

    host_path_re = re.compile(r'(?:[A-Za-z]:\\|/c/|/Users/|/home/)')
    for fn in ("draft.json", "geometry.json", "drawing.json"):
        raw = (out / fn).read_text(encoding="utf-8")
        assert not host_path_re.search(raw), f"Host path leaked in {fn}: {raw[:400]}"


def test_cut_dxf_path_vs_drawing_sheet_dxf_collision():
    shop = demo_shop()
    geo = PartGeometry(
        source_file="bracket.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=120, y=60, z=6)),
        volume_mm3=43200.0, surface_area_mm2=16560.0, face_count=6,
        is_rotational=False, is_sheet_metal=False, stock=StockKind.sheet,
        stock_size_mm=(120.0, 60.0, 6.0), removed_volume_mm3=0.0, features=[],
        obb_size_mm=(120.0, 60.0, 6.0), is_planar_constant_thickness=True,
    )

    # With verified 1:1 cut_dxf_path attached -> Op 10 cites bracket_1to1.dxf
    p_with = PartInput(
        part_number="BRK-10", revision="A", description="Composite bracket",
        material="Glass/foam sandwich sheet", quantity=4, step_path="bracket.step",
        dxf_controlled=True, dxf_file="BRK-10_A.dxf", cut_dxf_path="/some/dir/bracket_1to1.dxf",
    )
    r_with = draft_family_routing(p_with, geo, shop, "routed_panel")
    op10_with = r_with.operations[0].description
    assert "bracket_1to1.dxf" in op10_with
    assert "BRK-10_A.dxf" not in op10_with

    # Without cut_dxf_path -> MUST NOT cite drawing-sheet BRK-10_A.dxf in Op 10
    p_without = PartInput(
        part_number="BRK-10", revision="A", description="Composite bracket",
        material="Glass/foam sandwich sheet", quantity=4, step_path="bracket.step",
        dxf_controlled=True, dxf_file="BRK-10_A.dxf",
    )
    r_without = draft_family_routing(p_without, geo, shop, "routed_panel")
    op10_without = r_without.operations[0].description
    assert "BRK-10_A.dxf" not in op10_without
    assert "Generate 1:1 CNC cut profile from approved STEP model (no cut DXF attached)" in op10_without

    # When shop enables 'require_cut_dxf', missing cut_dxf_path raises an advisory question
    shop_req = shop.model_copy(update={"rules": list(shop.rules) + ["require_cut_dxf"]})
    r_req = draft_family_routing(p_without, geo, shop_req, "routed_panel")
    assert any("cut_dxf_path" in q for q in r_req.questions)
