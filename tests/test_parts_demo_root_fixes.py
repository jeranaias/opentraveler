"""Regression tests for parts gallery root fixes:
- string ply_schedule never expands char-by-char into an overflowing table
- metadata-only buy/consumable items receive procedural 3D schematic GLB & WebP thumbnails
- TOL-08 exempts CAD-master & stock-code prose notes while still catching written GD&T values
- CMP-04 exempts L x W x H envelope triples from the sqrt(2) diagonal check
"""

from __future__ import annotations

from pathlib import Path

from mfgr.assets import build_assets
from mfgr.drawing.draft import _ply_schedule_rows, draft_drawing
from mfgr.drawing_lint import lint
from mfgr.drawing_lint.rules import Ctx, rule_tol08_gdt_notes
from mfgr.drawing_lint.svgsheet import SheetModel, Txt
from mfgr.model import (
    BBox,
    Confidence,
    Draft,
    Drawing,
    InspectionPlan,
    PartGeometry,
    PartInput,
    Routing,
)


def test_ply_schedule_string_never_iterates_char_by_char():
    raw = "MAT-101: [0/90] 1x200 g/m2 E-glass / 6.0 mm core / [0/90] E-glass"
    assert _ply_schedule_rows(raw, "24 h RT + 8 h at 60 C") == []
    # Structured list[dict] still produces normalized rows
    rows = _ply_schedule_rows(
        [{"ply": 1, "material": "200g Twill", "angle_deg": 0, "thickness_mm": 0.25}],
        "120 C / 2 HR",
    )
    assert len(rows) == 1
    assert rows[0][0] == "1"
    assert rows[0][1] == "200g Twill"


def test_string_ply_schedule_on_printed_and_composite_passes_lay10_and_lay01(tmp_path):
    from build123d import Box, export_step

    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    step = str(tmp_path / "syn_plate.step")
    export_step(Box(140, 80, 6), step)
    part = PartInput(
        part_number="SYN-PLY-201",
        revision="A",
        description="Synthetic routed composite plate",
        material="GFRP-PVC-6",
        quantity=10,
        step_path=step,
        ply_schedule="MAT-101: [0/90] 1x200 g/m2 E-glass / 6.0 mm core / [0/90] 1x200 g/m2 E-glass",
        cure_cycle="Vac <=50 mbar >=24 h at 20-25 C; post-cure 8 h at 60 C +/-3 C",
    )
    shop = demo_shop()
    geo = analyze(step, str(tmp_path / "geo"))
    plan = draft_plan(part, geo, draft_routing(part, geo, shop))
    dwg = draft_drawing(part, step, geo, plan, str(tmp_path / "dwg"), options={"family": "routed_panel", "units": "mm"})
    assert dwg.checks.get("fits_sheet") is True
    findings = lint(Path(dwg.svg_path), plan=plan, drawing=dwg, geometry=geo)
    bad = [f for f in findings if f.rule in ("LAY-10", "LAY-01", "TOL-08")]
    assert bad == [], f"Unexpected lint findings: {bad}"


def test_metadata_only_buy_and_consumable_get_schematic_3d_thumbnails(tmp_path):
    for mb, desc in (
        ("buy", "Synthetic telemetry receiver module"),
        ("consumable", "Synthetic structural two-part epoxy adhesive"),
    ):
        part = PartInput(part_number=f"SYN-{mb.upper()}-601", revision="A", description=desc, make_buy=mb)
        geo = PartGeometry(
            source_file="",
            bbox=BBox.model_validate({"min": {"x": 0, "y": 0, "z": 0}, "max": {"x": 0, "y": 0, "z": 0}}),
            volume_mm3=0.0,
            surface_area_mm2=0.0,
            face_count=0,
            is_rotational=False,
            is_sheet_metal=False,
            stock="plate",
            stock_size_mm=(0.0, 0.0, 0.0),
            removed_volume_mm3=0.0,
            features=[],
        )
        d = Draft(
            id=f"d-{mb}",
            part=part,
            geometry=geo,
            routing=Routing(part_number=part.part_number, revision="A", operations=[], confidence=Confidence(score=1.0, ready=True)),
            inspection=InspectionPlan(part_number=part.part_number, revision="A", characteristics=[], confidence=Confidence(score=1.0, ready=True)),
            drawing=Drawing(part_number=part.part_number, revision="A", sheet="A3", views=[], dimensions=[], svg_path="", pdf_path="", dxf_path="", confidence=Confidence(score=1.0, ready=True)),
        )
        out = tmp_path / mb
        assets = tmp_path / "cas"
        manifest = build_assets(d, out, assets)
        assert "glb" in manifest and "glb_lod" in manifest
        assert "thumb_light" in manifest and "thumb_dark" in manifest
        assert (out / "model.glb").is_file()
        assert (out / "thumb-light.webp").is_file()
        assert (out / "thumb-dark.webp").is_file()


def test_tol08_exempts_cad_master_and_stock_codes_but_flags_written_gdt_values():
    def _run(text: str):
        t = Txt(text, 20.0, 20.0, 3.5, 0.0, (20.0, 17.0, 120.0, 21.0), region="notes")
        sm = SheetModel(420.0, 297.0, [], [], [t], [], [])
        return rule_tol08_gdt_notes(Ctx(sm))

    assert _run("9. PROFILE PER 3D CAD MODEL.") == []
    assert _run("9. 1:1 CNC ROUTER PROFILE ATTACHED: SYN-101_A.DXF.") == []
    assert _run("12. VERIFY CARBON STOCK SECTION DIMENSIONS (CFRP-PULT-20X2.0) AND STRAIGHTNESS WITH CALIBRATED CALIPERS; LOG BATCH (SYN-PS-08 S.1).") == []
    # Genuine written GD&T tolerance must still be flagged
    assert len(_run("10. FLATNESS WITHIN 0.05 MM.")) == 1
    assert len(_run("11. PERPENDICULAR WITHIN 0.10 TO DATUM A.")) == 1
    assert len(_run("12. STRAIGHTNESS WITHIN 0.25 MM.")) == 1


def test_unbound_general_tol_characteristic_keeps_nominal_and_dense_print_notes_fit_a3(tmp_path):
    from build123d import Box, export_step

    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    step = str(tmp_path / "syn_print.step")
    export_step(Box(80, 50, 22), step)
    part = PartInput(
        part_number="SYN-PRT-301",
        revision="A",
        description="Synthetic printed mounting bracket",
        material="PETG-CF",
        quantity=10,
        step_path=step,
        ply_schedule="FDM-PETG-CF 0.2mm 4-wall 30%-gyroid",
    )
    shop = demo_shop()
    geo = analyze(step, str(tmp_path / "geo"))
    plan = draft_plan(part, geo, draft_routing(part, geo, shop))
    # Add an unbound characteristic whose +/-0.5 general tolerance yields tol_suffix == ""
    plan.characteristics.append(
        plan.characteristics[0].model_copy(
            update={
                "id": "C099",
                "feature_id": "F4",
                "feature_ids": ["F4"],
                "description": "F4 slot depth",
                "nominal": 60.5,
                "plus": 0.5,
                "minus": 0.5,
                "unit": "mm",
                "source": "general",
                "requirement": None,
            }
        )
    )
    dense_notes = [
        "PRINT SETTINGS (MAKE TO THESE):\n"
        "  NOZZLE: 0.4 MM HARDENED\n"
        "  LAYER HEIGHT: 0.20 MM\n"
        "  WALLS: 4 PERIMETERS\n"
        "  INFILL: 30% GYROID\n"
        "  TOP/BOTTOM: 5 LAYERS\n"
        "  SUPPORT: TREE SUPPORT OVERHANG > 50 DEG\n"
        "  DRY FILAMENT 65 C FOR 6 H PRIOR TO PRINT",
        "ORIENT PRIMARY MOUNTING FACE FLAT ON BUILD PLATE.",
        "INSTALL BRASS HEAT-SET INSERTS PER ASSEMBLY SPEC.",
    ]
    dwg = draft_drawing(
        part,
        step,
        geo,
        plan,
        str(tmp_path / "dwg"),
        notes=dense_notes,
        options={"family": "printed", "units": "mm"},
    )
    assert dwg.checks.get("fits_sheet") is True
    svg_txt = Path(dwg.svg_path).read_text(encoding="utf-8")
    assert "SLOT DEPTH 60.5" in svg_txt
    assert "PROCESS SPEC:" not in svg_txt
    findings = lint(Path(dwg.svg_path), plan=plan, drawing=dwg, geometry=geo)
    crits = [f for f in findings if f.severity.value == "critical"]
    assert crits == [], f"Unexpected critical findings: {crits}"

