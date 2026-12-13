"""Wave 2 regression tests for kit.py (OT-W2-INF-DRAWING-KIT-PY-P4)."""

from __future__ import annotations

from pathlib import Path

from build123d import Align, Box, Compound, Location, export_step

from mfgr.drawing.kit import draft_kit_drawing
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    InspectionPlan,
    PartGeometry,
    PartInput,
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


def test_rem_ot_0825_0823_0821_0818_0819_0820_per_piece_fcfs_real_lint_and_confidence(tmp_path: Path):
    # Two Z-stacked shelves with per-piece flatness and profile characteristics
    b1 = Box(80.0, 26.0, 3.5, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 10.0)))
    b2 = Box(76.0, 22.0, 3.5, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 55.0)))
    step_p = tmp_path / "per_piece_kit.step"
    export_step(Compound(children=[b1, b2]), str(step_p))

    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=10.0), max=Vec3(x=80.0, y=26.0, z=58.5)),
        volume_mm3=b1.volume + b2.volume,
        surface_area_mm2=b1.area + b2.area,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(80.0, 26.0, 48.5),
        removed_volume_mm3=0.0,
        features=[],
        bodies=2,
    )
    part = PartInput(
        part_number="KT-PER-PC",
        revision="A",
        description="Per-piece FCF kit",
        material="CFRP",
        finish="NONE",
        step_path=str(step_p),
        process_family="routed_panel",
    )
    plan = InspectionPlan(
        part_number=part.part_number,
        revision="A",
        characteristics=[
            _ch("C001", "Item -01 (LOWER SHELF) span/length 80.00 mm", 80.0),
            _ch("C002", "Item -01 (LOWER SHELF) forward width 26.00 mm", 26.0),
            _ch("C003", "Item -01 (LOWER SHELF) thickness 3.50 mm", 3.5),
            _ch("C004", "Item -01 flatness 0.25", 0.25),
            _ch("C005", "Item -02 (UPPER SHELF) span/length 76.00 mm", 76.0),
            _ch("C006", "Item -02 (UPPER SHELF) forward width 22.00 mm", 22.0),
            _ch("C007", "Item -02 (UPPER SHELF) thickness 3.50 mm", 3.5),
            _ch("C008", "Item -02 flatness 0.25", 0.25),
        ],
    )
    dwg = draft_kit_drawing(part, str(step_p), geo, plan, str(tmp_path / "out_per_pc"))
    assert dwg.checks["outputs_valid"] is True
    assert dwg.checks["views_present"] is True
    assert dwg.checks["geometry_matches_features"] is True
    assert dwg.confidence.ready is True
    assert len(dwg.dimensions) >= 6
    assert any(d.characteristic_id == "C008" for d in dwg.dimensions)

    # Missing plan characteristic drops readiness & confidence cleanly (not hardcoded 1.0)
    plan_missing = InspectionPlan(
        part_number=part.part_number,
        revision="A",
        characteristics=[_ch("C999", "Unmatched mystery diameter 123.45 mm", 123.45)],
    )
    dwg_fail = draft_kit_drawing(part, str(step_p), geo, plan_missing, str(tmp_path / "out_missing"))
    assert dwg_fail.checks["all_characteristics_dimensioned"] is False
    assert dwg_fail.confidence.ready is False
    assert dwg_fail.confidence.score < 1.0
