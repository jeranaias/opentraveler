"""Wave 2 regression tests for machined.py (OT-W2-INF-DRAWING-MACHINED-PY-P2)."""

from __future__ import annotations

from pathlib import Path

from build123d import Align, Box, Cylinder, Location, export_step

from mfgr.drawing.machined import (
    FaiCharacteristic,
    MachinedPlateSpec,
    _draw_notes,
    _finalize_machined_drawing,
    _record_dimensions,
    _safe_machined_export,
    _safe_machined_slug,
    draft_machined_plate_drawing,
)
from mfgr.drawing.sheet import Sheet
from mfgr.model import BBox, InspectionPlan, PartGeometry, PartInput, StockKind, Vec3


def test_rem_ot_0858_0859_0860_notes_wrap_budget_and_record_dimensions_weldment():
    sh = Sheet(420.0, 297.0, "A3")
    long_note = "ALL MACHINED SURFACES SHALL MEET RA 1.6 MICROMETERS UNLESS OTHERWISE SPECIFIED ON THIS ENGINEERING DRAWING SHEET."
    rect = _draw_notes(sh, x0=20.0, y_top=120.0, max_w=60.0, notes=[(long_note, [1])], cid_by_no={1: "C001"})
    assert rect[2] - 20.0 <= 60.0 + 12.0  # wrapped lines stay within note budget (+ balloon room)
    for t in sh.texts():
        assert t.bbox()[2] <= 20.0 + 60.0 + 2.0

    fai = [
        FaiCharacteristic("C001", 1, "Length", 100.0, 0.1, 0.1),
        FaiCharacteristic("C002", 2, "Missing", 50.0, 0.1, 0.1),
    ]
    dims = _record_dimensions(fai, {1: "front"}, note_balloons=set())
    assert dims[0].view == "front"
    assert dims[1].view == "unmapped"


def test_rem_ot_0864_0865_safe_machined_export_and_finalize_drawing_real_checks(tmp_path: Path):
    assert ".." not in _safe_machined_slug("../../evil/PN*01", "PART")

    sh = Sheet(420.0, 297.0, "A3")
    out_dir = tmp_path / "safe_mach"
    svg_p, pdf_p, dxf_p = _safe_machined_export(sh, out_dir, "../../evil", "../A", "Test", {})
    for p in (svg_p, pdf_p, dxf_p):
        assert Path(p).resolve().is_relative_to(out_dir.resolve())
        assert Path(p).is_file()

    part = PartInput(part_number="M-OK", revision="A", description="Plate", material="6061")
    geo = PartGeometry(
        source_file="p.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=50.0, z=10.0)),
        volume_mm3=50000.0,
        surface_area_mm2=13000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 50.0, 10.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    plan = InspectionPlan(part_number="M-OK", revision="A", characteristics=[])
    dwg = _finalize_machined_drawing(
        sheet=sh,
        part=part,
        geo=geo,
        plan=plan,
        size_name="A3",
        drawn_views=["front", "iso"],
        dims=[],
        svg_p=svg_p,
        pdf_p=pdf_p,
        dxf_p=dxf_p,
        estimates={"scale": 1.0},
        geom_ok=False,
        extra_reasons=["synthetic geometry error"],
    )
    assert dwg.checks["geometry_matches_features"] is False
    assert dwg.confidence.ready is False
    assert dwg.confidence.score < 1.0


def test_rem_ot_0862_0863_0867_plate_drawing_iso_clamp_and_tube_missing_section(tmp_path: Path, monkeypatch):
    from mfgr.drawing import machined as mod

    step_p = tmp_path / "plate_sec.step"
    solid = Box(120.0, 60.0, 10.0, align=(Align.MIN, Align.MIN, Align.MIN))
    solid = solid - Cylinder(4.0, 12.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).locate(Location((30.0, 30.0, -1.0)))
    export_step(solid, str(step_p))

    part = PartInput(part_number="PLT-W2", revision="A", description="Plate W2", material="6061-T6", step_path=str(step_p))
    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=120.0, y=60.0, z=10.0)),
        volume_mm3=solid.volume,
        surface_area_mm2=solid.area,
        face_count=8,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(120.0, 60.0, 10.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    plan = InspectionPlan(part_number="PLT-W2", revision="A", characteristics=[])
    spec = MachinedPlateSpec(
        sheet_size="A3",
        scale=1.0,
        iso_scale=2.0,
        notes=[("BREAK SHARP EDGES.", [])],
    )
    dwg = draft_machined_plate_drawing(part, str(step_p), geo, plan, str(tmp_path / "out_plt"), spec)
    assert dwg.confidence.estimates["iso_scale"] < 2.0
    assert Path(dwg.svg_path).is_file()

    # Force tube section_view -> None -> SECTION NOT DERIVED + ready=False
    monkeypatch.setattr(mod, "section_view", lambda *a, **kw: None)
    tb_p = tmp_path / "tube_miss.step"
    export_step(Cylinder(15.0, 100.0, align=(Align.CENTER, Align.CENTER, Align.MIN)), str(tb_p))
    geo_t = PartGeometry(
        source_file=str(tb_p),
        bbox=BBox(min=Vec3(x=-15.0, y=-15.0, z=0.0), max=Vec3(x=15.0, y=15.0, z=100.0)),
        volume_mm3=70000.0,
        surface_area_mm2=10000.0,
        face_count=3,
        is_rotational=True,
        is_sheet_metal=False,
        stock=StockKind.tube,
        stock_size_mm=(30.0, 30.0, 100.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    dwg_sec = mod.draft_machined_tube_drawing(
        part,
        str(tb_p),
        geo_t,
        plan,
        str(tmp_path / "out_nosec"),
        mod.MachinedTubeSpec(tube_od_mm=30.0, tube_id_mm=24.0),
    )
    assert "SECTION NOT DERIVED" in Path(dwg_sec.svg_path).read_text(encoding="utf-8")
    assert dwg_sec.checks["geometry_matches_features"] is False
    assert dwg_sec.confidence.ready is False
