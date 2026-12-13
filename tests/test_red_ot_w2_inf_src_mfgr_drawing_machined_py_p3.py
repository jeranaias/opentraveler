"""Wave 2 regression tests for machined.py (OT-W2-INF-DRAWING-MACHINED-PY-P3)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from build123d import Align, Axis, Cylinder, Pos, export_step

from mfgr.drawing.machined import (
    DEFAULT_PIN_SPAN_MM,
    MachinedTubeSpec,
    _resolve_tube_bore_r,
    draft_machined_tube_drawing,
)
from mfgr.drawing.views import View, ViewCircle
from mfgr.model import BBox, InspectionPlan, PartGeometry, PartInput, StockKind, Vec3


def test_rem_ot_0869_0870_0871_default_pin_span_and_resolve_tube_bore_r_none_when_unknown():
    assert DEFAULT_PIN_SPAN_MM == 118.94
    v_right = View("right", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]))
    v_right.bbox = (-15.0, -15.0, 15.0, 15.0)
    v_right.circles = [ViewCircle(0.0, 0.0, 15.0, True)]  # only 1 outer circle, no inner bore circle!
    spec_no_id = MachinedTubeSpec(tube_od_mm=30.0, tube_id_mm=None)
    assert _resolve_tube_bore_r(v_right, spec_no_id) is None

    spec_neg_wall = MachinedTubeSpec(tube_od_mm=30.0, tube_id_mm=34.0)
    assert _resolve_tube_bore_r(v_right, spec_neg_wall) is None

    spec_ok = MachinedTubeSpec(tube_od_mm=30.0, tube_id_mm=26.0)
    assert _resolve_tube_bore_r(v_right, spec_ok) == 13.0


def test_rem_ot_0868_0873_0872_0866_bad_tube_spec_flags_failure_and_dynamic_drawn_views(tmp_path: Path):
    step_p = tmp_path / "tube.step"
    C = Align.CENTER
    tube = Cylinder(15.0, 100.0, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    bore = Pos(-1.0, 0.0, 0.0) * Cylinder(12.0, 102.0, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    export_step(tube - bore, str(step_p))

    part = PartInput(part_number="TB-BAD", revision="A", description="Bad Tube Spec", material="6061", step_path=str(step_p))
    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=-15.0, z=-15.0), max=Vec3(x=100.0, y=15.0, z=15.0)),
        volume_mm3=(tube - bore).volume,
        surface_area_mm2=(tube - bore).area,
        face_count=4,
        is_rotational=True,
        is_sheet_metal=False,
        stock=StockKind.tube,
        stock_size_mm=(100.0, 30.0, 30.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    plan = InspectionPlan(part_number="TB-BAD", revision="A", characteristics=[])

    # Inverted bore id >= od must NOT raise raw AssertionError; sets geometry_matches_features=False!
    bad_spec = MachinedTubeSpec(
        tube_od_mm=20.0,
        tube_id_mm=25.0,
        add_plan_view=True,
    )
    dwg_bad = draft_machined_tube_drawing(part, str(step_p), geo, plan, str(tmp_path / "out_bad_tb"), bad_spec)
    assert dwg_bad.checks["geometry_matches_features"] is False
    assert dwg_bad.confidence.ready is False
    assert "top_plan" in dwg_bad.views
    assert "iso" in dwg_bad.views

    # Valid tube without add_plan_view omits "top_plan" dynamically from dwg.views
    good_spec = MachinedTubeSpec(
        tube_od_mm=30.0,
        tube_id_mm=24.0,
        add_plan_view=False,
    )
    dwg_good = draft_machined_tube_drawing(part, str(step_p), geo, plan, str(tmp_path / "out_good_tb"), good_spec)
    assert "top_plan" not in dwg_good.views
    assert "iso" in dwg_good.views
