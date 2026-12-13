"""Wave 2 regression tests for kit.py (OT-W2-INF-DRAWING-KIT-PY-P3)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from build123d import Align, Box, Compound, Location, export_step

from mfgr.drawing.kit import (
    _axis_vector_label,
    _build_kit_notes,
    _choose_arr_scale,
    _resolve_bed_dims_mm,
    analyze_kit_solids,
    draft_kit_drawing,
)
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    InspectionPlan,
    PartGeometry,
    PartInput,
    PrintSpec,
    SamplingRule,
    StockKind,
    Vec3,
)


def _ch(cid: str, desc: str, nom: float) -> Characteristic:
    return Characteristic(
        id=cid,
        description=desc,
        nominal=nom,
        plus=0.2,
        minus=0.2,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="first_last"),
        confidence=Confidence(score=0.9, ready=True),
    )


def test_rem_ot_0812_0815_arr_scale_none_when_oversize_and_axis_vector_labels(tmp_path: Path):
    b1 = Box(500.0, 200.0, 10.0, align=(Align.MIN, Align.MIN, Align.MIN))
    b2 = Box(500.0, 200.0, 10.0, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 50.0)))
    step_p = tmp_path / "huge_kit.step"
    export_step(Compound(children=[b1, b2]), str(step_p))
    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=500.0, y=200.0, z=60.0)),
        volume_mm3=b1.volume + b2.volume,
        surface_area_mm2=b1.area + b2.area,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(500.0, 200.0, 60.0),
        removed_volume_mm3=0.0,
        features=[],
        bodies=2,
    )
    kit = analyze_kit_solids(str(step_p), geo)
    assert _choose_arr_scale(kit, w_box=10.0, h_box=10.0) is None
    assert _axis_vector_label(np.array([1.0, 0.0, 0.0]), role="h") == "+X"
    assert _axis_vector_label(np.array([-1.0, 0.0, 0.0]), role="v") == "FWD (-X)"
    assert _axis_vector_label(np.array([0.0, 0.0, 1.0]), role="v") == "+Z"


def test_rem_ot_0813_0816_bed_dims_no_fabricated_256mm_when_unconfigured(tmp_path: Path):
    part_none = PartInput(part_number="KT-NONE", revision="A", description="Kit", process_family="printed")
    assert _resolve_bed_dims_mm(part_none, {}) is None

    part_cfg = PartInput(
        part_number="KT-BED",
        revision="A",
        description="Kit",
        process_family="printed",
        print_spec=PrintSpec(process="FDM", material="PETG", bed_max_mm=(300.0, 300.0, 350.0)),
    )
    assert _resolve_bed_dims_mm(part_cfg, {}) == (300.0, 300.0, 350.0)
    assert _resolve_bed_dims_mm(part_none, {"bed_max_mm": 220.0}) == (220.0, 220.0, 220.0)

    b1 = Box(60.0, 20.0, 4.0, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 10.0)))
    b2 = Box(60.0, 20.0, 4.0, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 30.0)))
    step_p = tmp_path / "notes_kit.step"
    export_step(Compound(children=[b1, b2]), str(step_p))
    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=10.0), max=Vec3(x=60.0, y=20.0, z=34.0)),
        volume_mm3=b1.volume + b2.volume,
        surface_area_mm2=b1.area + b2.area,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(60.0, 20.0, 24.0),
        removed_volume_mm3=0.0,
        features=[],
        bodies=2,
    )
    kit = analyze_kit_solids(str(step_p), geo)
    notes_un = _build_kit_notes(part_none, kit, "notes_kit.step", "printed", [], bed_mm=None)
    assert not any("256" in ln for ln in notes_un)
    notes_cfg = _build_kit_notes(part_cfg, kit, "notes_kit.step", "printed", [], bed_mm=(300.0, 300.0, 350.0))
    assert any("350" in ln for ln in notes_cfg)


def test_rem_ot_0811_0814_0822_0824_path_sanitization_release_gate_and_notes(tmp_path: Path):
    b1 = Box(70.0, 24.0, 3.5, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 10.0)))
    b2 = Box(70.0, 24.0, 3.5, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 45.0)))
    step_p = tmp_path / "kit_draft.step"
    export_step(Compound(children=[b1, b2]), str(step_p))
    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=10.0), max=Vec3(x=70.0, y=24.0, z=48.5)),
        volume_mm3=b1.volume + b2.volume,
        surface_area_mm2=b1.area + b2.area,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(70.0, 24.0, 38.5),
        removed_volume_mm3=0.0,
        features=[],
        bodies=2,
    )
    part = PartInput(
        part_number="../../evil/KT*1",
        revision="../B",
        description="Trav kit",
        material="PETG",
        finish="NONE",
        step_path=str(step_p),
        process_family="routed_panel",
    )
    plan = InspectionPlan(
        part_number=part.part_number,
        revision="A",
        characteristics=[
            _ch("C001", "Item -01 span 70.00", 70.0),
            _ch("C002", "Item -01 forward width 24.00", 24.0),
            _ch("C003", "Item -01 thickness 3.50", 3.5),
        ],
    )
    out_dir = tmp_path / "safe_kit_out"
    dwg = draft_kit_drawing(
        part,
        str(step_p),
        geo,
        plan,
        str(out_dir),
        options={"status": "RELEASED", "checked_by": "", "approved_by": ""},
    )
    for p in (dwg.svg_path, dwg.pdf_path, dwg.dxf_path):
        assert Path(p).resolve().is_relative_to(out_dir.resolve())
        assert ".." not in Path(p).name
    svg_txt = Path(dwg.svg_path).read_text(encoding="utf-8")
    assert "RELEASED" not in svg_txt
    assert "CHECK PRINT" in svg_txt
