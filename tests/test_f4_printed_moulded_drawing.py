"""Regression tests for F4 (Printed / Moulded) drawing generator improvements:
- Partial-arc cylindrical shells are never misclassified as turned/rotational parts
- Mode 2 ASME Y14.41 CAD-master citation & general surface profile tolerance
- ASME Y14.37 Composite Ply Schedule table & 0-degree warp arrow
- ASME Y14.35 Revision Block on revised (> Rev A) single-part sheets
- FDM Build-Orientation triad, model-axis indicators, bed-envelope exceedance check
- Structural PA12-CF print settings with explicit load-axis & proof-test notes (zero placeholder)
- Explicit +/- note tolerances (never bare ASME reference parentheses), +/-10% mass tol, EST tags
- Harmonized no-supports Note 3, clean 'ALL EDGES & CORNERS R...' fillet wording, ISO-only sheets
"""

from __future__ import annotations

from pathlib import Path

from mfgr import pipeline
from mfgr.drawing_lint import lint as lint_svg
from mfgr.families import printing as P
from mfgr.model import BBox, PartGeometry, PartInput, PrintSpec, StockKind, TitleBlockOptions, Vec3
from mfgr.routing.shop import demo_shop


def _f4_shop():
    s = demo_shop()
    tbo = TitleBlockOptions(
        owner="Example Manufacturing",
        show_project=True,
        show_mass=True,
        show_variant=True,
        pdf_author="Example Manufacturing",
        pdf_creator="Example Manufacturing",
        pdf_producer="Example Manufacturing",
        draft_watermark=False,
        drawn_by="Example Manufacturing",
        iso_sheets_only=True,
        mass_is_estimate=True,
    )
    return s.model_copy(update={"title_block": tbo})


def _make_curved_shell_patch(path: Path) -> Path:
    """Curved ~40-degree cylindrical shell patch (120 x 50 x 7 mm), like a fuselage opening frame."""
    from build123d import Box, Cylinder, Location, export_step

    outer = Cylinder(150.0, 120.0).moved(Location((0, 0, 0), (0, 1, 0), 90))
    inner = Cylinder(148.6, 122.0).moved(Location((0, 0, 0), (0, 1, 0), 90))
    tube = outer - inner
    clip = Box(120.0, 50.0, 40.0).moved(Location((0, 0, -145.0)))
    patch = tube & clip
    export_step(patch, str(path))
    return path


def _make_rounded_block(path: Path) -> Path:
    """40 x 30 x 40 mm block with all 12 edges + 8 corners filleted R3 (20 fillet faces)."""
    from build123d import Box, export_step, fillet

    blk = Box(40.0, 30.0, 40.0)
    blk = fillet(blk.edges(), 3.0)
    export_step(blk, str(path))
    return path


def test_partial_arc_moulded_shell_not_rotational_with_ply_schedule_warp_and_rev_block(tmp_path):
    step = _make_curved_shell_patch(tmp_path / "EDGE_FRAME_B.step")
    part = PartInput(
        part_number="SMPL-SHL-105",
        revision="B",
        description="Curved opening edge frame",
        material="E-glass / epoxy 2x390 g/m2",
        finish="SEAL TRIMMED EDGES PER EX-PS-02",
        step_path=str(step),
        process_family="moulded_shell",
        mass_kg=0.0411,
        mass_tol_pct=10.0,
        mass_is_estimate=True,
        cad_controlled=True,
        cad_profile_tol_mm=1.0,
        shell_thickness_mm=0.95,
        shell_thickness_tol_mm=0.15,
        general_tol_note="UNLESS OTHERWISE SPECIFIED, MOULDED TOLERANCES: LINEAR & TRIM ±1.0 MM; ANGLES ±1.0°.",
        ply_schedule=[
            {
                "ply": "1-2",
                "material": "2 x 390 g/m2 E-glass twill",
                "angle": "[0/90]_2",
                "resin": "EP-100",
                "thickness": "0.80-1.10",
            }
        ],
        warp_direction="+X (FUSELAGE AXIS)",
        revisions=[
            {
                "rev": "B",
                "zone": "ALL",
                "description": "Enlarged opening for clearance",
                "date": "2026-12-03",
                "appr": "",
            }
        ],
        project="DEMO-AIRFRAME",
        variant="Moulded",
        notes=["RELEASE STATUS: PRE-RELEASE CHECK PRINT PENDING SIGN-OFF."],
    )
    draft = pipeline.run(part, tmp_path / "out", shop=_f4_shop())

    assert draft.geometry.is_rotational is False
    assert "top" in draft.drawing.views
    assert draft.drawing.sheet in ("A4", "A3", "A2")

    svg = Path(draft.drawing.svg_path).read_text(encoding="utf-8")
    assert "OVERALL DIA" not in svg
    assert "EDGE_FRAME_B.STEP" in svg.upper()
    assert "ASME Y14.41-2019" in svg
    assert "±1 MM" in svg
    assert "PLY SCHEDULE (ASME Y14.37)" in svg
    assert "0° WARP" in svg
    assert "REVISIONS" in svg
    assert "±0.15 MM" in svg
    assert "(0.15)" not in svg
    assert "±0.0041 KG" in svg
    assert "(0.0041)" not in svg
    assert "EST" in svg
    assert "ESTIMATE" in svg
    assert "Example Manufacturing" in svg

    viols = lint_svg(draft.drawing.svg_path, plan=draft.inspection, meta=part,
                     drawing=draft.drawing, geometry=draft.geometry)
    bad = [v for v in viols if v.severity.value in ("critical", "major")]
    assert not bad, [str(v) for v in bad]


def test_structural_fdm_print_triad_no_placeholder_and_all_edges_corners_fillet(tmp_path):
    step = _make_rounded_block(tmp_path / "BOLT_BLOCK_A.step")
    part = PartInput(
        part_number="SMPL-SHL-305",
        revision="A",
        description="Wing bolt block right",
        material="PA12-CF, FDM printed",
        finish="AS PRINTED; ANNEALED & DEBURRED PER EX-PS-05",
        step_path=str(step),
        process_family="printed",
        mass_kg=0.0519,
        mass_tol_pct=10.0,
        mass_is_estimate=True,
        general_tol_note="UNLESS OTHERWISE SPECIFIED, FDM PRINT TOLERANCES: LINEAR ±0.3 MM; ANGLES ±1.0°; WARP < 0.3 MM.",
        project="DEMO-AIRFRAME",
        variant="FDM Printed",
        print_spec=PrintSpec(
            process="FDM",
            material="PA12-CF",
            nozzle_mm=0.4,
            layer_mm=0.20,
            walls=6,
            top_layers=6,
            bottom_layers=6,
            infill_pct=60.0,
            infill_pattern="gyroid",
            orientation="+z",
            supports="none",
            structural=True,
            load_direction="x",
            bed_max_mm=(256.0, 256.0, 256.0),
            orientation_note="+Z UP (M8 BOLT LOAD IN X-Y LAYER PLANE)",
            load_axis_label="M8 WING RETENTION IN X-Y LAYER PLANE (ZERO Z-TENSION)",
            proof_note="1.5X DESIGN LOAD PROOF TEST ON FAI + 1 IN 25 PER EX-PS-05 (PENDING V35 SIGN-OFF)",
            post=["Dry PA12-CF 8 h @ 70 C", "Anneal 6 h @ 80 C"],
        ),
        notes=["RELEASE STATUS: PRE-RELEASE CHECK PRINT PENDING SIGN-OFF."],
    )
    draft = pipeline.run(part, tmp_path / "out", shop=_f4_shop())

    assert draft.drawing.sheet == "A3"
    svg = Path(draft.drawing.svg_path).read_text(encoding="utf-8")
    import re
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", svg)).replace("&amp;", "&")
    assert "LOAD DIRECTION TO BE STATED" not in plain
    assert "BREAK LOAD RECORDED" not in plain
    assert "REMOVE ALL SUPPORT MATERIAL" not in plain
    assert "WALLS: 6" in plain
    assert "INFILL: 60% GYROID" in plain
    assert "ANNEAL 6 H @ 80 C" in plain
    assert "M8 WING RETENTION IN X-Y LAYER PLANE" in plain
    assert "1.5X DESIGN LOAD PROOF TEST" in plain
    assert "BED X" in plain and "BED Y" in plain and "+Z UP (LAYERS)" in plain
    assert "ALL EDGES & CORNERS R3" in plain
    assert "20X FILLET R3" not in plain
    assert "±0.0052 KG" in plain
    assert "(0.0052)" not in plain
    assert "ESTIMATE" in plain

    viols = lint_svg(draft.drawing.svg_path, plan=draft.inspection, meta=part,
                     drawing=draft.drawing, geometry=draft.geometry)
    bad = [v for v in viols if v.severity.value in ("critical", "major")]
    assert not bad, [str(v) for v in bad]


def test_oversize_fdm_bed_envelope_flagged_in_routing_notes():
    big_geo = PartGeometry(
        source_file="le.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=704.3, y=649.0, z=85.1)),
        volume_mm3=86570.0,
        surface_area_mm2=167000.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_rect,
        stock_size_mm=(704.3, 649.0, 85.1),
        removed_volume_mm3=0.0,
        features=[],
    )
    part = PartInput(
        part_number="SMPL-PRT-301",
        material="PETG",
        process_family="printed",
        print_spec=PrintSpec(material="PETG", bed_max_mm=(256.0, 256.0, 256.0)),
    )
    res = P.resolve(part, big_geo, demo_shop())
    assert any("Oversize for 256x256x256 mm build volume" in n and "segmentation" in n for n in res.notes)
