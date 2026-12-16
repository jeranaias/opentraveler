"""Regression tests for OT-W1-DRAWING-CYLINDRICAL-HATCH-PY (REM-OT-0688, 0689, 0701, 0702, 0703)."""

from __future__ import annotations

import math

import pytest

from mfgr.drawing.cylindrical_hatch import (
    CylindricalHatchSpec,
    _extract_segment_section_local,
    _merge_deg_intervals,
    analyze_cylindrical_segment,
    draft_cylindrical_hatch_from_part,
    is_cylindrical_segment,
    write_cylindrical_hatch_drawing,
)
from mfgr.model import BBox, Characteristic, Confidence, InspectionPlan, PartGeometry, PartInput, SamplingRule, StockKind, Vec3


def _make_arc_panel(path, *, r_out=120.0, wall=2.0, length=350.0, arc_deg=80.0):
    from build123d import (
        Align,
        Axis,
        BuildLine,
        BuildPart,
        BuildSketch,
        Cylinder,
        Line,
        Location,
        Plane,
        RadiusArc,
        export_step,
        extrude,
        make_face,
    )

    r_in = r_out - wall
    half = math.radians(arc_deg / 2.0)
    outer = Cylinder(r_out, length, align=(Align.CENTER, Align.CENTER, Align.MIN)).rotate(Axis.Y, 90)
    inner = Cylinder(r_in, length + 2.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).rotate(Axis.Y, 90).move(
        Location((-1.0, 0.0, 0.0))
    )
    ring = outer - inner
    r_big = r_out + 20.0
    p1 = (r_big * math.sin(-half), r_big * math.cos(-half))
    p2 = (r_big * math.sin(half), r_big * math.cos(half))
    with BuildPart() as bp:
        with BuildSketch(Plane.YZ.offset(-2.0)):
            with BuildLine():
                Line((0.0, 0.0), p1)
                RadiusArc(p1, p2, r_big, short_sagitta=True)
                Line(p2, (0.0, 0.0))
            make_face()
        extrude(amount=length + 4.0)
    panel = ring & bp.part
    export_step(panel, str(path))
    return path


def test_world_angle_interval_merge_prevents_overcounting():
    assert _merge_deg_intervals([(10.0, 70.0), (50.0, 120.0)]) == pytest.approx(110.0)
    assert _merge_deg_intervals([(300.0, 380.0), (10.0, 90.0)]) == pytest.approx(150.0)


def test_extract_section_accepts_path_and_rejects_bad_type(tmp_path):
    step_p = _make_arc_panel(tmp_path / "arc.step", arc_deg=70.0)
    seg = analyze_cylindrical_segment(str(step_p))
    assert 0.0 < seg.included_angle_deg < 330.0
    assert is_cylindrical_segment(step_p) is True

    sec = _extract_segment_section_local(step_p, seg, seg.length_mm * 0.5)
    assert not sec.is_closed_ring and len(sec.polylines) >= 2

    with pytest.raises(TypeError, match="Expected TopoDS_Shape"):
        _extract_segment_section_local(object(), seg, 10.0)


def test_write_hatch_sanitizes_paths_and_adapter_checks_real_characteristics(tmp_path):
    step_p = _make_arc_panel(tmp_path / "arc2.step", length=400.0, arc_deg=75.0)
    spec = CylindricalHatchSpec(
        step_path=step_p,
        part_number="../../escape/HTCH",
        revision="../R1",
        description="Synthetic hatch",
        material="E-GLASS",
        finish="TRIM",
    )
    out = tmp_path / "out_hatch"
    _, files = write_cylindrical_hatch_drawing(spec, out, png_dpi=None)
    for p in files.values():
        assert p.resolve().is_relative_to(out.resolve())
        assert ".." not in p.name

    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=-75.0, z=90.0), max=Vec3(x=400.0, y=75.0, z=120.0)),
        volume_mm3=100000.0,
        surface_area_mm2=80000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.sheet,
        stock_size_mm=(400.0, 150.0, 30.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    part = PartInput(
        part_number="HTCH-02",
        revision="A",
        description="Avionics hatch",
        material="E-glass",
        step_path=str(step_p),
    )
    unrendered_char = Characteristic(
        id="C_UNRENDERED",
        description="Phantom slot width",
        nominal=987.654,
        plus=0.1,
        minus=0.1,
        gauge="caliper",
        sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=1.0, ready=True),
    )
    plan = InspectionPlan(part_number="HTCH-02", revision="A", characteristics=[unrendered_char])
    dwg = draft_cylindrical_hatch_from_part(part, str(step_p), geo, plan, str(tmp_path / "adp_out"))
    assert dwg.checks["all_characteristics_dimensioned"] is False
    assert dwg.confidence.ready is False
    assert dwg.confidence.score < 1.0
    assert any("C_UNRENDERED" in r for r in dwg.confidence.reasons)
