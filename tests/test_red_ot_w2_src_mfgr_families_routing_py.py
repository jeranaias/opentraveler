"""Regression tests for src/mfgr/families/routing.py (Wave 2: REM-OT-1169..REM-OT-1174)."""

from __future__ import annotations

import math

from mfgr.families.routing import (
    _target_facility,
    draft_family_routing,
    mass_mismatch_warning,
    measures,
    verified_cut_dxf_name,
)
from mfgr.model import (
    BBox,
    FamilyStep,
    Feature,
    FeatureKind,
    Material,
    PartGeometry,
    PartInput,
    PrintSpec,
    ProcessFamily,
    StockKind,
    Vec3,
    WorkCenter,
    WorkCenterKind,
)
from mfgr.routing.shop import demo_shop


def _geo(surface_area: float = 0.0, holes: list[Feature] | None = None) -> PartGeometry:
    return PartGeometry(
        source_file="panel.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=4)),
        volume_mm3=20_000.0,
        surface_area_mm2=surface_area,
        face_count=8,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.sheet,
        stock_size_mm=(100.0, 50.0, 4.0),
        removed_volume_mm3=0.0,
        features=holes or [],
        obb_size_mm=(100.0, 50.0, 4.0),
        is_planar_constant_thickness=True,
    )


def test_panel_cut_length_is_non_negative_and_includes_hole_walls():
    """REM-OT-1172: Routed panel cut length includes hole perimeters even when surface_area is minimal."""
    hole = Feature(id="F001", kind=FeatureKind.through_hole, params={"diameter": 20.0, "count": 2})
    # Deliberately smaller surface_area than 2*plan to confirm non-negative floor + hole walls
    g = _geo(surface_area=100.0, holes=[hole])
    part = PartInput(part_number="PNL-1", step_path="panel.step", material="G10", quantity=5)
    m = measures(part, g, "routed_panel", density=1.8)
    expected_min_mm = 2.0 * (100.0 + 50.0) + 2.0 * math.pi * 20.0
    assert m["length"] >= expected_min_mm / 1000.0 - 1e-9


def test_target_facility_prefers_exact_match_over_substring():
    """REM-OT-1173: Exact facility equality wins over substring collisions like 'Plant 1' vs 'Plant 10'."""
    base = demo_shop()
    wc_10 = base.work_centers[0].model_copy(update={"id": "WC-10", "facility": "Plant 10"})
    wc_1 = base.work_centers[1].model_copy(update={"id": "WC-1", "facility": "Plant 1"})
    shop = base.model_copy(update={"work_centers": [wc_10, wc_1]})
    p = PartInput(part_number="FAC-1", step_path="x.step", supplier="Plant 1")
    assert _target_facility(p, shop) == "Plant 1"

    p_ambig = PartInput(part_number="FAC-2", step_path="x.step", supplier="A")
    assert _target_facility(p_ambig, shop) == ""


def test_mass_mismatch_warning_reports_actual_tolerance_percent():
    """REM-OT-1171: Non-printed mass mismatch message reports actual limit (85% vs 15%)."""
    g = _geo(surface_area=11_200.0)
    p = PartInput(part_number="MASS-CHK", step_path="x.step", material="UnknownComp", mass_kg=0.001)
    msg_default = mass_mismatch_warning(p, g, "routed_panel", density=0.6, has_shop_mat=False)
    assert msg_default is not None and "> 85%" in msg_default and "> 15%" not in msg_default

    msg_shop = mass_mismatch_warning(p, g, "routed_panel", density=0.6, has_shop_mat=True)
    assert msg_shop is not None and "> 15%" in msg_shop


def test_verified_cut_dxf_name_rejects_non_dxf_or_svg_suffixes():
    """REM-OT-1174: cut_dxf_path ignores non-DXF/SVG filenames instead of citing them."""
    p_bad = PartInput(part_number="DXF-1", step_path="part.step", cut_dxf_path="/tmp/part.step")
    assert verified_cut_dxf_name(p_bad) is None
    p_ok = PartInput(part_number="DXF-2", step_path="part.step", cut_dxf_path="/tmp/cut_1to1.DXF")
    assert verified_cut_dxf_name(p_ok) == "cut_1to1.DXF"


def test_slicer_time_applies_batch_amortization_and_load_unload():
    """REM-OT-1169: Slicer print time passes through step_time for batch_mode and load_unload semantics."""
    base = demo_shop()
    kind_sls = WorkCenterKind(
        id="print_sls",
        name="SLS printing",
        time_model="per_mass",
        base_min=10.0,
        rate=100.0,
        setup_min=15.0,
        labour_share=0.2,
        batch_mode=True,
        cure_batch_capacity=4,
        load_unload_min_per_part=1.5,
    )
    wc_sls = WorkCenter(
        id="SLS-1",
        name="SLS Printer",
        kind="print_sls",
        process_id="P-SLS",
        process_name="SLS",
        max_envelope_mm=(300.0, 300.0, 300.0),
        labor_rate_per_hr=40.0,
        machine_rate_per_hr=20.0,
        default_setup_min=15.0,
    )
    fam_sls = ProcessFamily(
        id="printed_sls",
        name="Printed SLS",
        steps=[FamilyStep(kind="print_sls", description="Print ({process})", makes="all")],
    )
    shop = base.model_copy(
        update={
            "work_centers": [*base.work_centers, wc_sls],
            "work_center_kinds": [kind_sls],
            "process_families": [fam_sls],
            "materials": [*base.materials, Material(code="PA12", name="PA12", density_g_cm3=1.0, machinability=1.0)],
        }
    )
    part = PartInput(
        part_number="SLS-1",
        step_path="p.step",
        material="PA12",
        quantity=6,
        process_family="printed_sls",
        print_spec=PrintSpec(process="SLS", slicer_min=120.0),
    )
    r = draft_family_routing(part, _geo(), shop, "printed_sls")
    op = r.operations[0]
    # 6 parts, batch cap 4 -> 2 batches * 120 / 6 = 40.0 + 1.5 load/unload = 41.5 machine min/part
    assert op.machine_min_per_part == 41.5
    assert op.run_min_per_part == 40.0 * 0.2 + 1.5
    assert op.confidence.estimates["batches"] == 2.0


def test_unknown_step_kind_flags_not_ready_and_asks_question():
    """REM-OT-1170: Unknown family step kind without a WorkCenterKind raises a question and sets ready=False."""
    base = demo_shop()
    wc_custom = WorkCenter(
        id="ETCH-1",
        name="Laser Etcher",
        kind="laser_etch",
        process_id="P-ETCH",
        process_name="Etch",
        max_envelope_mm=(500.0, 500.0, 500.0),
        labor_rate_per_hr=40.0,
        machine_rate_per_hr=20.0,
        default_setup_min=5.0,
    )
    fam = ProcessFamily(
        id="custom_fam",
        name="Custom Etch",
        steps=[FamilyStep(kind="laser_etch", description="Laser etch part")],
    )
    shop = base.model_copy(update={"work_centers": [*base.work_centers, wc_custom], "process_families": [fam]})
    part = PartInput(part_number="UNK-1", step_path="p.step", material="AL6061-T6", quantity=5, process_family="custom_fam")
    r = draft_family_routing(part, _geo(), shop, "custom_fam")
    assert any("no time model for laser_etch" in q for q in r.questions)
    assert not r.operations[0].confidence.ready
    assert any("no time model for laser_etch" in reason for reason in r.operations[0].confidence.reasons)
