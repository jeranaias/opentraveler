"""Synthetic tests for facility affinity routing, envelope_exceeded checks, batch cure
scaling, receiving WC selection & deduplication, kit heuristic, serialized 100% sampling,
and flanged-mast print orientation / support omission."""

from __future__ import annotations

from pathlib import Path

import pytest

from mfgr import pipeline
from mfgr.families.plans import _kit_size, draft_family_plan, draft_receiving
from mfgr.families.routing import draft_family_routing
from mfgr.geometry import analyze
from mfgr.model import (
    BBox,
    Material,
    Member,
    PartGeometry,
    PartInput,
    PrintShop,
    Printer,
    StockKind,
    Vec3,
    WorkCenter,
)
from mfgr.routing.shop import demo_shop


def _two_facility_shop():
    base = demo_shop()
    wcs = [
        # Facility A
        WorkCenter(id="FA-RECV", name="Fac A Receiving", kind="receiving", process_id="P-RCV",
                   process_name="Receiving", max_envelope_mm=(2000.0, 2000.0, 2000.0),
                   labor_rate_per_hr=45.0, machine_rate_per_hr=1.0, default_setup_min=0.0, facility="FAC-A"),
        WorkCenter(id="FA-LAY", name="Fac A Lay-up", kind="layup", process_id="P-LAY",
                   process_name="Lay-up", max_envelope_mm=(3000.0, 1500.0, 1000.0),
                   labor_rate_per_hr=65.0, machine_rate_per_hr=10.0, default_setup_min=20.0, facility="FAC-A"),
        WorkCenter(id="FA-OVEN", name="Fac A Cure Oven", kind="cure", process_id="P-CURE",
                   process_name="Cure", max_envelope_mm=(3000.0, 1500.0, 1200.0),
                   labor_rate_per_hr=65.0, machine_rate_per_hr=15.0, default_setup_min=15.0,
                   facility="FAC-A", cure_batch_capacity=10),
        WorkCenter(id="FA-TRIM", name="Fac A Trim", kind="trim", process_id="P-TRIM",
                   process_name="Trim", max_envelope_mm=(3000.0, 1500.0, 1000.0),
                   labor_rate_per_hr=65.0, machine_rate_per_hr=10.0, default_setup_min=10.0, facility="FAC-A"),
        WorkCenter(id="FA-FDM", name="Fac A 250 mm FDM", kind="print_fdm", process_id="P-PRT",
                   process_name="FDM print", max_envelope_mm=(250.0, 250.0, 250.0),
                   labor_rate_per_hr=45.0, machine_rate_per_hr=8.0, default_setup_min=10.0, facility="FAC-A"),
        WorkCenter(id="FA-PROOF", name="Fac A Proof Test", kind="proof_test", process_id="P-PT",
                   process_name="Proof test", max_envelope_mm=(1000.0, 1000.0, 1000.0),
                   labor_rate_per_hr=60.0, machine_rate_per_hr=12.0, default_setup_min=15.0, facility="FAC-A"),
        WorkCenter(id="FA-BENCH", name="Fac A Bench", kind="bench", process_id="P-BNC",
                   process_name="Bench", max_envelope_mm=(2000.0, 1000.0, 1000.0),
                   labor_rate_per_hr=45.0, machine_rate_per_hr=2.0, default_setup_min=5.0, facility="FAC-A"),
        WorkCenter(id="FA-INSP", name="Fac A Inspect", kind="inspect", process_id="P-INSP",
                   process_name="Inspect", max_envelope_mm=(2000.0, 1500.0, 1500.0),
                   labor_rate_per_hr=55.0, machine_rate_per_hr=10.0, default_setup_min=5.0, facility="FAC-A"),
        WorkCenter(id="FA-PACK", name="Fac A Pack", kind="pack", process_id="P-PACK",
                   process_name="Pack", max_envelope_mm=(3000.0, 1500.0, 1500.0),
                   labor_rate_per_hr=40.0, machine_rate_per_hr=5.0, default_setup_min=5.0, facility="FAC-A"),
        # Facility B (cheaper rates to prove facility affinity beats cross-facility cost chasing)
        WorkCenter(id="FB-RECV", name="Fac B Receiving", kind="receiving", process_id="P-RCV",
                   process_name="Receiving", max_envelope_mm=(2000.0, 2000.0, 2000.0),
                   labor_rate_per_hr=30.0, machine_rate_per_hr=0.5, default_setup_min=0.0, facility="FAC-B"),
        WorkCenter(id="FB-LAY", name="Fac B Lay-up", kind="layup", process_id="P-LAY",
                   process_name="Lay-up", max_envelope_mm=(3000.0, 1500.0, 1000.0),
                   labor_rate_per_hr=30.0, machine_rate_per_hr=1.0, default_setup_min=20.0, facility="FAC-B"),
        WorkCenter(id="FB-OVEN", name="Fac B Cure Oven", kind="cure", process_id="P-CURE",
                   process_name="Cure", max_envelope_mm=(3000.0, 1500.0, 1200.0),
                   labor_rate_per_hr=30.0, machine_rate_per_hr=1.0, default_setup_min=15.0,
                   facility="FAC-B", cure_batch_capacity=10),
        WorkCenter(id="FB-TRIM", name="Fac B Trim", kind="trim", process_id="P-TRIM",
                   process_name="Trim", max_envelope_mm=(3000.0, 1500.0, 1000.0),
                   labor_rate_per_hr=30.0, machine_rate_per_hr=1.0, default_setup_min=10.0, facility="FAC-B"),
        WorkCenter(id="FB-INSP", name="Fac B Inspect", kind="inspect", process_id="P-INSP",
                   process_name="Inspect", max_envelope_mm=(2000.0, 1500.0, 1500.0),
                   labor_rate_per_hr=30.0, machine_rate_per_hr=1.0, default_setup_min=5.0, facility="FAC-B"),
        WorkCenter(id="FB-PACK", name="Fac B Pack", kind="pack", process_id="P-PACK",
                   process_name="Pack", max_envelope_mm=(3000.0, 1500.0, 1500.0),
                   labor_rate_per_hr=25.0, machine_rate_per_hr=1.0, default_setup_min=5.0, facility="FAC-B"),
    ]
    mats = list(base.materials) + [
        Material(code="COMP-LAYUP", name="Glass/epoxy prepreg", density_g_cm3=1.85, machinability=0.9),
        Material(code="PETG-FDM", name="PETG printed", density_g_cm3=1.27, machinability=1.3),
    ]
    printers = PrintShop(printers=[Printer(id="FA-FDM", name="250 mm FDM", process="FDM",
                                           plate_mm=(250.0, 250.0), max_height_mm=250.0)])
    return base.model_copy(update={"work_centers": wcs, "materials": mats, "printing": printers})


def _simple_geo(x: float, y: float, z: float) -> PartGeometry:
    return PartGeometry(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=x, y=y, z=z)),
        volume_mm3=x * y * z,
        surface_area_mm2=2.0 * (x * y + y * z + x * z),
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(x, y, z),
        removed_volume_mm3=0.0,
        features=[],
        obb_size_mm=tuple(sorted((x, y, z), reverse=True)),
    )


def _flanged_mast_step(path: Path) -> Path:
    """A 44 mm diameter x 6 mm flat base flange at Z=0 with a 16 mm diameter x 100 mm mast rising +Z."""
    from build123d import Cylinder, Location, export_step

    flange = Cylinder(22.0, 6.0).moved(Location((0.0, 0.0, 3.0)))
    shaft = Cylinder(8.0, 100.0).moved(Location((0.0, 0.0, 56.0)))
    export_step(flange + shaft, str(path))
    return path


def test_facility_affinity_and_batch_cure_scaling():
    shop = _two_facility_shop()
    part = PartInput(part_number="SHL-1", revision="A", description="Moulded cowl",
                     material="COMP-LAYUP", quantity=20, step_path="cowl.step",
                     process_family="moulded_shell", facility="FAC-A")
    geo = _simple_geo(300.0, 200.0, 50.0)
    r = draft_family_routing(part, geo, shop, "moulded_shell")
    # Every operation stays strictly inside FAC-A (never ping-ponging to cheaper FAC-B)
    assert r.operations
    assert all(op.work_center_id.startswith("FA-") for op in r.operations), [o.work_center_id for o in r.operations]

    # Lot of 20 parts on batch_capacity=10 oven (240 min cure): 2 batches = 480 min total (24 min/part), NOT 4800 min
    cure_op = next(o for o in r.operations if o.work_center_id == "FA-OVEN")
    assert cure_op.confidence.estimates["batches"] == pytest.approx(2.0)
    assert cure_op.confidence.estimates["lot_cure_min"] == pytest.approx(480.0)
    assert cure_op.machine_min_per_part * 20 == pytest.approx(480.0)
    assert cure_op.run_min_per_part == pytest.approx(0.0)


def test_oversized_print_triggers_envelope_exceeded_question():
    shop = _two_facility_shop()
    part = PartInput(part_number="STRIP-400", revision="A", description="400 mm printed strip",
                     material="PETG-FDM", quantity=4, step_path="strip.step",
                     process_family="printed", facility="FAC-A")
    geo = _simple_geo(400.0, 30.0, 15.0)
    r = draft_family_routing(part, geo, shop, "printed")
    assert any("envelope_exceeded" in q for q in r.questions), r.questions
    print_op = next(o for o in r.operations if o.work_center_id == "FA-FDM")
    assert print_op.confidence.ready is False
    assert any("envelope_exceeded" in reason for reason in print_op.confidence.reasons)


def test_receiving_wc_dedup_kit_heuristic_and_serialized_sampling():
    shop = _two_facility_shop()
    # Monolithic 3-body bought prop: 2 identical blades + 1 distinct central hub -> NOT kit_size=3
    prop_geo = PartGeometry(
        source_file="prop.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=36, y=600, z=60)),
        volume_mm3=115000.0,
        surface_area_mm2=50000.0,
        face_count=500,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_rect,
        stock_size_mm=(600.0, 60.0, 36.0),
        removed_volume_mm3=0.0,
        features=[],
        bodies=3,
        members=[
            Member(index=0, kind="tube", bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=36, y=260, z=60)),
                   volume_mm3=37700.0, thickness_mm=36.0),
            Member(index=1, kind="tube", bbox=BBox(min=Vec3(x=0, y=340, z=0), max=Vec3(x=36, y=600, z=60)),
                   volume_mm3=37700.0, thickness_mm=36.0),
            Member(index=2, kind="other", bbox=BBox(min=Vec3(x=5, y=278, z=8), max=Vec3(x=31, y=322, z=52)),
                   volume_mm3=39600.0, thickness_mm=26.0),
        ],
    )
    prop_part = PartInput(
        part_number="PROP-1", revision="A", description="Two-blade pusher unit",
        make_buy="buy", supplier="Supplier A", mpn="P-24X18", mass_kg=0.24,
        facility="FAC-A", serialized=True, step_path="prop.step",
        receiving_checks=[
            "Certificate of conformance (CoC) verified",
            "Visual: no shipping damage",
            "Quantity matches purchase order",
            "Balance check within 0.5 g-cm",
        ],
    )
    assert _kit_size(prop_geo, prop_part) == 1
    r, plan, _ = draft_receiving(prop_part, prop_geo, shop)
    # Routed to kind == 'receiving' WC in FAC-A (not inspect and not FAC-B)
    assert r.operations[0].work_center_id == "FA-RECV"
    assert "kit of 3" not in r.operations[0].description.lower()
    assert not any(c.description.startswith("Pieces per kit") for c in plan.characteristics)

    # Deduplicated PO / damage / CoC checks while preserving unique balance check
    descs = [c.description.lower() for c in plan.characteristics]
    assert sum(1 for d in descs if "conformance" in d or "coc" in d) == 1
    assert sum(1 for d in descs if "damage" in d) == 1
    assert sum(1 for d in descs if "quantity" in d and "purchase order" in d) == 1
    assert any("balance check" in d for d in descs)

    # Serialized item forces 100% ("all") sampling on every check
    assert all(c.sampling.kind == "all" for c in plan.characteristics)

    # Explicit kit_qty overrides and emits kit of N
    explicit_kit = prop_part.model_copy(update={"kit_qty": 3})
    assert _kit_size(prop_geo, explicit_kit) == 3

    # Serialized make part also forces 100% sampling on inspection plan
    make_part = PartInput(part_number="SER-M1", revision="A", description="Serialized flight part",
                          material="PETG-FDM", quantity=10, serialized=True, facility="FAC-A",
                          process_family="printed", step_path="p.step")
    g_make = _simple_geo(60.0, 40.0, 10.0)
    r_m = draft_family_routing(make_part, g_make, shop, "printed")
    p_m = draft_family_plan(make_part, g_make, r_m, "printed", shop)
    assert all(c.sampling.kind == "all" for c in p_m.characteristics)


def test_flanged_mast_places_flat_flange_on_z0_and_omits_support_removal(tmp_path):
    step = _flanged_mast_step(tmp_path / "flanged_mast.step")
    shop = _two_facility_shop()
    geo = analyze(str(step), str(tmp_path / "geo"), isolate=False)
    assert geo.largest_flat_axis == "+z"
    assert geo.needs_supports is False

    part = PartInput(part_number="MAST-1", revision="A", description="Flanged antenna mast",
                     material="PETG-FDM", quantity=5, step_path=str(step),
                     process_family="printed", facility="FAC-A")
    draft = pipeline.run(part, tmp_path / "out", shop=shop)
    assert draft.routing.print_spec is not None
    assert draft.routing.print_spec.orientation == "+z"
    assert draft.routing.print_spec.supports == "none"
    # Zero support-removal operation when overhangs are absent
    assert not any("remove support" in o.description.lower() or "support removal" in o.description.lower()
                   for o in draft.routing.operations)
    assert [o.description.split()[0].lower() for o in draft.routing.operations] == ["print", "final", "pack"]
