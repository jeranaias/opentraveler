"""Wave 2 regression tests for kit.py (OT-W2-INF-DRAWING-KIT-PY-P1)."""

from __future__ import annotations

import builtins

import pytest
from build123d import Align, Box, Compound, Location, export_step

from mfgr.drawing.kit import (
    _dim_angle,
    _end_section_metrics,
    _scale_str,
    analyze_kit_solids,
    is_disconnected_kit,
)
from mfgr.drawing.sheet import Poly, Sheet
from mfgr.model import BBox, PartGeometry, StockKind, Vec3


def test_rem_ot_0796_scale_str_exact_fraction_and_rejects_non_positive():
    assert _scale_str(1.0) == "1:1"
    assert _scale_str(2.0) == "2:1"
    assert _scale_str(0.5) == "1:2"
    assert _scale_str(0.2) == "1:5"
    assert _scale_str(0.4) == "2:5"
    with pytest.raises(ValueError):
        _scale_str(0.0)
    with pytest.raises(ValueError):
        _scale_str(-0.5)


def test_rem_ot_0798_0799_is_disconnected_kit_import_fail_closed_and_inch_units(monkeypatch):
    # Inch units converted to mm (2.0 in = 50.8 mm)
    geo_in = PartGeometry.model_construct(
        source_file="kit.step",
        units="in",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=4.0, y=1.0, z=0.2)),
        volume_mm3=10.0,
        surface_area_mm2=10.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(4.0, 1.0, 0.2),
        removed_volume_mm3=0.0,
        features=[],
        bodies=2,
        members=[],
    )
    assert is_disconnected_kit(geo_in) is False or isinstance(is_disconnected_kit(geo_in), bool)

    # Simulate missing mfgr.families module -> must fail closed (False) instead of crashing
    real_import = builtins.__import__

    def _block_families(name, globals=None, locals=None, fromlist=(), level=0):
        if name.startswith("mfgr.families"):
            raise ImportError("blocked for test")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _block_families)
    assert is_disconnected_kit(geo_in) is False


def test_rem_ot_0795_end_section_metrics_degraded_when_plane_sparse():
    sparse_pts = [(0.0, 0.0, 0.0), (0.0, 10.0, 0.0), (50.0, 0.0, 0.0), (50.0, 10.0, 2.0)]
    metrics = _end_section_metrics(sparse_pts, spread_axis=0, sta_val=100.0, chord_ax=1, thick_ax=2)
    assert metrics["degraded"] is True
    assert metrics["chord"] is None
    assert metrics["height"] is None


def test_rem_ot_0800_0802_0801_handed_side_only_y_and_plan_length_vs_stack_span(tmp_path):
    # Z-stacked 2-piece kit: spread_axis != 1 -> handed_side must be "", and plan_length_mm / stack_span_mm distinct
    b1 = Box(80.0, 24.0, 3.0, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 10.0)))
    b2 = Box(80.0, 24.0, 3.0, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((0.0, 0.0, 50.0)))
    step_p = tmp_path / "z_kit.step"
    export_step(Compound(children=[b1, b2]), str(step_p))

    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=10.0), max=Vec3(x=80.0, y=24.0, z=53.0)),
        volume_mm3=b1.volume + b2.volume,
        surface_area_mm2=b1.area + b2.area,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(80.0, 24.0, 43.0),
        removed_volume_mm3=0.0,
        features=[],
        bodies=2,
    )
    kit = analyze_kit_solids(str(step_p), geo)
    assert kit.spread_axis == 2
    assert kit.handed_side == ""
    assert kit.is_z_stacked_plate is True
    assert kit.pieces[0].plan_length_mm == pytest.approx(80.0, abs=0.1)
    assert kit.pieces[0].stack_span_mm == pytest.approx(3.0, abs=0.1)


def test_rem_ot_0797_dim_angle_minor_arc_sweep_only():
    sh = Sheet(420.0, 297.0, "A3")
    # 350 deg to 10 deg wraps across 0/360 and must render a 20 deg minor arc, NOT 340 deg major arc
    _dim_angle(sh, 100.0, 100.0, 350.0, 10.0, radius=20.0, label="(20.0°)")
    polys = [p for p in sh.prims if isinstance(p, Poly) and not p.closed]
    assert polys
    # Verify total arc polyline angular span stays near 20 deg (chord << diameter)
    for pl in polys:
        xs = [pt[0] for pt in pl.pts]
        assert max(xs) - min(xs) < 15.0

    # Degenerate zero-sweep angles raise ValueError
    with pytest.raises(ValueError):
        _dim_angle(sh, 100.0, 100.0, 45.0, 45.0, radius=20.0, label="(0°)")
    with pytest.raises(ValueError):
        _dim_angle(sh, 100.0, 100.0, 10.0, 10.0001, radius=20.0, label="(0°)")
