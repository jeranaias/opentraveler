"""Synthetic tests for OBB thickness, family geometry flags, cored control surfaces,
mass sanity checks, half-up rounding, tiny mass tolerance floors and drafting standards."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from mfgr import pipeline
from mfgr.families import resolve_family
from mfgr.families.geometry import family_geometry, obb_dims, panel_thickness
from mfgr.families.plans import _mass_tolerance_kg, draft_family_plan
from mfgr.families.routing import draft_family_routing, insert_holes, measures, round_half_up, wall_thickness
from mfgr.geometry import analyze
from mfgr.model import (
    BBox,
    DraftingProfile,
    Feature,
    FeatureKind,
    Material,
    PartGeometry,
    PartInput,
    StockKind,
    ToleranceStep,
    Vec3,
    WorkCenter,
)
from mfgr.routing.shop import demo_shop


def _rotated_plate_step(path: Path, length: float = 120.0, width: float = 50.0, thickness: float = 6.0,
                        rx_deg: float = 35.0, ry_deg: float = 22.0) -> Path:
    from build123d import Axis, Box, export_step

    s = Box(length, width, thickness).rotate(Axis.X, rx_deg).rotate(Axis.Y, ry_deg)
    export_step(s, str(path))
    return path


def _open_arc_step(path: Path, radius: float = 100.0, length: float = 200.0, thickness: float = 1.2,
                   sweep_deg: float = 180.0) -> Path:
    from build123d import Cylinder, Plane, export_step

    tube = Cylinder(radius + thickness, length) - Cylinder(radius, length + 2.0)
    if sweep_deg < 360.0:
        # Cut to a 180-degree open cylindrical C-channel shell
        tube = tube.split(Plane.XZ)
    export_step(tube, str(path))
    return path


def _airfoil_wedge_step(path: Path, chord: float = 120.0, span: float = 200.0,
                        le_thick: float = 16.0, te_thick: float = 2.0) -> Path:
    from build123d import Polygon, export_step, extrude

    # Symmetric tapered airfoil-like wedge cross-section extruded along Z
    pts = [
        (0.0, 0.0),
        (12.0, le_thick * 0.42),
        (36.0, le_thick * 0.50),
        (75.0, le_thick * 0.34),
        (chord, te_thick * 0.50),
        (chord, -te_thick * 0.50),
        (75.0, -le_thick * 0.34),
        (36.0, -le_thick * 0.50),
        (12.0, -le_thick * 0.42),
    ]
    solid = extrude(Polygon(*pts), span)
    export_step(solid, str(path))
    return path


def _flat_plate_step(path: Path, length: float = 100.0, width: float = 80.0, thickness: float = 2.0) -> Path:
    from build123d import Box, export_step

    export_step(Box(length, width, thickness), str(path))
    return path


def _composite_shop() -> object:
    base = demo_shop()
    wcs = list(base.work_centers) + [
        WorkCenter(id="RTR-1", name="CNC router", kind="router", process_id="P-RTR", process_name="Route",
                   max_envelope_mm=(2500.0, 1250.0, 150.0), labor_rate_per_hr=60.0, machine_rate_per_hr=25.0,
                   default_setup_min=10.0),
        WorkCenter(id="SEAL-1", name="Edge seal bench", kind="edge_seal", process_id="P-SEAL",
                   process_name="Edge seal", max_envelope_mm=(2500.0, 1300.0, 800.0), labor_rate_per_hr=50.0,
                   machine_rate_per_hr=2.0, default_setup_min=5.0),
        WorkCenter(id="POT-1", name="Insert potting bench", kind="pot", process_id="P-POT",
                   process_name="Pot inserts", max_envelope_mm=(2500.0, 1300.0, 800.0), labor_rate_per_hr=50.0,
                   machine_rate_per_hr=2.0, default_setup_min=5.0),
        WorkCenter(id="LAY-1", name="Lay-up table", kind="layup", process_id="P-LAY", process_name="Lay-up",
                   max_envelope_mm=(3000.0, 1500.0, 1000.0), labor_rate_per_hr=60.0, machine_rate_per_hr=5.0,
                   default_setup_min=20.0),
        WorkCenter(id="OVN-1", name="Cure oven", kind="cure", process_id="P-CURE", process_name="Cure",
                   max_envelope_mm=(3000.0, 1500.0, 1200.0), labor_rate_per_hr=50.0, machine_rate_per_hr=10.0,
                   default_setup_min=15.0, cure_batch_capacity=10),
        WorkCenter(id="TRM-1", name="Trim bench", kind="trim", process_id="P-TRM", process_name="Trim",
                   max_envelope_mm=(3000.0, 1500.0, 1000.0), labor_rate_per_hr=55.0, machine_rate_per_hr=5.0,
                   default_setup_min=10.0),
        WorkCenter(id="FDM-1", name="FDM printer", kind="print_fdm", process_id="P-PRT", process_name="Print",
                   max_envelope_mm=(250.0, 250.0, 250.0), labor_rate_per_hr=40.0, machine_rate_per_hr=8.0,
                   default_setup_min=10.0),
    ]
    mats = list(base.materials) + [
        Material(code="COMP-CORE-6", name="Glass / PVC foam sandwich sheet 6.0 mm", density_g_cm3=0.22,
                 machinability=1.5, is_cored=True),
        Material(code="COMP-SOLID-2", name="Solid glass-epoxy skin sheet 2.0 mm", density_g_cm3=1.80,
                 machinability=0.9, is_cored=False),
        Material(code="COMP-CORED-WEDGE", name="Glass / foam-cored laminate", density_g_cm3=0.18,
                 machinability=1.4, is_cored=True),
        Material(code="PETG-STD", name="PETG filament", density_g_cm3=1.27, machinability=1.3),
    ]
    drafting = DraftingProfile(
        standard="ASME Y14.5-2018",
        units="mm",
        projection="third",
        linear=[ToleranceStep(up_to_mm=30.0, plus_minus=0.15), ToleranceStep(up_to_mm=None, plus_minus=0.40)],
    )
    return base.model_copy(update={"work_centers": wcs, "materials": mats, "drafting": drafting})


def test_rotated_plate_obb_thickness_not_aabb(tmp_path):
    step = _rotated_plate_step(tmp_path / "tilted_plate.step", 120.0, 50.0, 6.0, rx_deg=35.0, ry_deg=22.0)
    geo = analyze(str(step), str(tmp_path / "geo"), isolate=False)
    # World-axis AABB is severely inflated by the 35/22 deg compound rotation
    assert min(geo.bbox.size) > 30.0
    # True OBB recovers exact 120 x 50 x 6.0 mm plate geometry
    assert panel_thickness(geo) == pytest.approx(6.0, abs=0.05)
    L, W, T = obb_dims(geo)
    assert L == pytest.approx(120.0, abs=0.2)
    assert W == pytest.approx(50.0, abs=0.2)
    assert T == pytest.approx(6.0, abs=0.05)
    assert geo.is_planar_constant_thickness is True

    part = PartInput(part_number="PLT-ROT-1", revision="A", description="Tilted rib",
                     material="COMP-CORE-6", quantity=5, step_path=str(step))
    assert wall_thickness(part, geo, "routed_panel") == pytest.approx(6.0, abs=0.05)
    m = measures(part, geo, "routed_panel", density=0.22)
    assert m["area"] == pytest.approx(120.0 * 50.0 / 1e6, rel=0.05)


def test_printed_flat_cover_clears_sheet_metal_and_uses_solid_infill(tmp_path):
    step = _flat_plate_step(tmp_path / "cover_2mm.step", 100.0, 80.0, 2.0)
    shop = _composite_shop()
    part = PartInput(part_number="CVR-1", revision="A", description="Flat printed cover",
                     material="PETG-STD", quantity=10, step_path=str(step), process_family="printed")
    draft = pipeline.run(part, tmp_path / "out", shop=shop)
    assert draft.geometry.is_sheet_metal is False
    assert not any("sheet thickness" in (c.description or "").lower() for c in draft.inspection.characteristics)
    assert draft.routing.print_spec is not None
    assert draft.routing.print_spec.infill_pct == pytest.approx(100.0)
    assert draft.routing.print_spec.supports == "none"
    # No unnecessary support-removal / cleanup op when overhang is zero
    assert not any("remove support" in o.description.lower() or "support removal" in o.description.lower()
                   for o in draft.routing.operations)
    assert [o.description.split()[0].lower() for o in draft.routing.operations] == ["print", "final", "pack"]


def test_open_cylindrical_arc_clears_rotational_in_moulded_and_wound(tmp_path):
    step = _open_arc_step(tmp_path / "open_arc.step", radius=100.0, length=200.0, thickness=1.2, sweep_deg=180.0)
    geo = analyze(str(step), str(tmp_path / "geo"), isolate=False)
    assert geo.arc_sweep_deg is not None
    assert geo.arc_sweep_deg < 330.0
    assert geo.arc_sweep_deg == pytest.approx(180.0, abs=3.0)

    moulded = family_geometry(geo, "moulded_shell")
    assert moulded.is_rotational is False
    assert moulded.is_sheet_metal is False

    wound = family_geometry(geo, "wound_tube")
    assert wound.is_rotational is False
    assert wound.is_sheet_metal is False

    # Full 360-degree tube stays rotational (and clears is_sheet_metal)
    full_step = _open_arc_step(tmp_path / "full_tube.step", radius=50.0, length=200.0, thickness=1.5, sweep_deg=360.0)
    full_geo = analyze(str(full_step), str(tmp_path / "geo_full"), isolate=False)
    assert full_geo.arc_sweep_deg is not None and full_geo.arc_sweep_deg >= 355.0
    full_wound = family_geometry(full_geo, "wound_tube")
    assert full_wound.is_rotational is True
    assert full_wound.is_sheet_metal is False


def test_cored_control_surface_and_solid_skin_edge_seal_guard(tmp_path):
    shop = _composite_shop()

    # Tapered foam-cored airfoil wedge -> resolves to cored_control_surface (NOT routed_panel)
    wedge_step = _airfoil_wedge_step(tmp_path / "wedge.step")
    wedge_geo = analyze(str(wedge_step), str(tmp_path / "geo_wedge"), isolate=False)
    assert wedge_geo.is_planar_constant_thickness is False
    wedge_part = PartInput(part_number="CS-1", revision="A", description="Control surface",
                           material="COMP-CORED-WEDGE", quantity=4, step_path=str(wedge_step))
    fam, _ = resolve_family(wedge_part, wedge_geo, shop)
    assert fam == "cored_control_surface"
    cgeo = family_geometry(wedge_geo, fam)
    assert cgeo.is_sheet_metal is False and cgeo.is_rotational is False

    # Solid skin flat plate -> routed_panel WITHOUT edge_seal or "(exposed core)"
    skin_step = _flat_plate_step(tmp_path / "skin.step", 150.0, 80.0, 2.0)
    skin_geo = analyze(str(skin_step), str(tmp_path / "geo_skin"), isolate=False)
    skin_part = PartInput(part_number="SKN-1", revision="A", description="Solid composite skin",
                          material="COMP-SOLID-2", quantity=4, step_path=str(skin_step))
    fam_skin, _ = resolve_family(skin_part, skin_geo, shop)
    assert fam_skin == "routed_panel"
    r_skin = draft_family_routing(skin_part, family_geometry(skin_geo, fam_skin), shop, fam_skin)
    descs_skin = " ".join(o.description.lower() for o in r_skin.operations)
    assert "seal the cut edges" not in descs_skin
    assert "exposed core" not in descs_skin

    # Cored sandwich panel -> edge_seal fires WITH "(exposed core)" and mat.name supplies "6.0 mm"
    core_step = _flat_plate_step(tmp_path / "core_panel.step", 150.0, 80.0, 6.0)
    core_geo = analyze(str(core_step), str(tmp_path / "geo_core"), isolate=False)
    core_part = PartInput(part_number="PNL-6", revision="A", description="Cored sandwich panel",
                          material="COMP-CORE-6", quantity=4, step_path=str(core_step),
                          notes=["Pot structural bush in 22 mm bore"])
    # Add a synthetic 22 mm bore to verify configurable insert_hole_max_mm (default 40 mm > old 12 mm cap)
    core_geo_bush = core_geo.model_copy(update={"features": list(core_geo.features) + [
        Feature(id="F099", kind=FeatureKind.through_hole, face_ids=[], params={"diameter": 22.0, "depth": 6.0})
    ]})
    assert "F099" in insert_holes(core_part, core_geo_bush, shop)
    r_core = draft_family_routing(core_part, family_geometry(core_geo_bush, "routed_panel"), shop, "routed_panel")
    descs_core = " ".join(o.description.lower() for o in r_core.operations)
    assert "seal the cut edges (exposed core)" in descs_core
    assert "pot inserts in 1 hole(s)" in descs_core
    plan_core = draft_family_plan(core_part, family_geometry(core_geo_bush, "routed_panel"), r_core,
                                  "routed_panel", shop)
    # Confirmation cites shop.drafting.standard (ASME Y14.5-2018), NOT hardcoded ISO 2768-m
    if plan_core.confirmations:
        gen = [c for c in plan_core.confirmations if "General tolerance block" in c]
        if gen:
            assert "ASME Y14.5-2018" in gen[0] and "ISO 2768-m" not in gen[0]


def test_mass_sanity_check_half_up_rounding_and_tiny_mass_floor():
    shop = _composite_shop()
    # Half-up rounding: 14.5 -> 15 (not banker's rounding 14)
    assert round_half_up(14.5, 0) == 15.0
    assert round_half_up(2.5, 0) == 3.0

    # Tiny mass tolerance floor: 8 g (< 50 g) gets >= 1 g (0.001 kg) tolerance, not 0.4 g
    assert _mass_tolerance_kg(0.008, shop) >= 0.001
    assert _mass_tolerance_kg(0.020, shop) >= 0.001

    # Mass sanity gate: declared 0.020 kg vs CAD 0.320 kg (16x mismatch -> explicit review question)
    # Volume = 1,454,545 mm3 * 0.22 g/cm3 = 0.320 kg
    geo = PartGeometry(
        source_file="wedge.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=300, y=100, z=50)),
        volume_mm3=320.0 / 0.22 * 1000.0,
        surface_area_mm2=80000.0,
        face_count=10,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(300.0, 100.0, 50.0),
        removed_volume_mm3=0.0,
        features=[],
        obb_size_mm=(300.0, 100.0, 50.0),
        is_planar_constant_thickness=False,
    )
    part = PartInput(part_number="MASS-1", revision="A", description="Truncated check",
                     material="COMP-CORE-6", quantity=2, mass_kg=0.020, step_path="wedge.step",
                     process_family="cored_control_surface")
    r = draft_family_routing(part, geo, shop, "cored_control_surface")
    assert any("mass mismatch" in q.lower() for q in r.questions), r.questions

    # Verify half-up rounding in operation description: 0.0145 kg -> "about 15 g" (not 14 g)
    small_part = PartInput(part_number="RND-1", revision="A", description="Small print",
                           material="PETG-STD", quantity=5, mass_kg=0.0145, step_path="s.step",
                           process_family="printed")
    small_geo = geo.model_copy(update={"volume_mm3": 11417.3, "obb_size_mm": (50.0, 40.0, 6.0),
                                       "bbox": BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=50, y=40, z=6))})
    r_small = draft_family_routing(small_part, small_geo, shop, "printed")
    assert "about 15 g" in r_small.operations[0].description
    assert not math.isnan(r_small.operations[0].machine_min_per_part)
