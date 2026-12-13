"""Regression tests for REM-OT-0605 in src/mfgr/drawing/annotate.py."""

from __future__ import annotations

import numpy as np

from mfgr.drawing.annotate import Builder, Orientation, Val
from mfgr.drawing.views import View
from mfgr.model import BBox, PartGeometry, StockKind, Vec3


def _turned_geo() -> PartGeometry:
    return PartGeometry(
        source_file="open_arc.step",
        bbox=BBox(min=Vec3(x=0.0, y=-15.0, z=-15.0), max=Vec3(x=60.0, y=15.0, z=15.0)),
        volume_mm3=5000.0,
        surface_area_mm2=2500.0,
        face_count=6,
        is_rotational=True,
        is_sheet_metal=False,
        stock=StockKind.bar_round,
        stock_size_mm=(62.0, 32.0, 32.0),
        removed_volume_mm3=500.0,
        features=[],
    )


def _dia_or_rad_vals(anns) -> list[Val]:
    return [
        v
        for a in anns
        if a.kind in ("linear", "callout")
        for v in a.values()
        if v.prefix in ("Ø", "R")
    ]


def test_open_arc_without_spanning_bottom_emits_radius_not_diameter():
    """REM-OT-0605: an unrelated/partial bottom line at ya - r must not fake has_bottom=True."""
    geo = _turned_geo()
    # Front view: section at r=15 spans x=[0, 40] at y=+15, plus a short partial bottom stub
    # at y=-15 on [0, 8] (does NOT span [0, 40]) and a disconnected stub on [45, 55].
    v_front = View(
        "front",
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        np.array([0.0, -1.0, 0.0]),
        bbox=(0.0, -15.0, 60.0, 15.0),
    )
    v_front.lines_v = [
        (0.0, 15.0, 40.0, 15.0),
        (0.0, -15.0, 8.0, -15.0),
        (45.0, -15.0, 55.0, -15.0),
        (0.0, -15.0, 0.0, 15.0),
        (40.0, 0.0, 40.0, 15.0),
    ]
    v_right = View(
        "right",
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        np.array([1.0, 0.0, 0.0]),
        bbox=(-15.0, -15.0, 15.0, 15.0),
    )
    b = Builder(
        geo,
        {"front": v_front, "right": v_right},
        Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "rotational"),
    )
    b.turned()
    vals = _dia_or_rad_vals(b.anns)
    assert any(v.prefix == "R" and abs(v.nominal - 15.0) < 1e-4 for v in vals), vals
    assert not any(v.prefix == "Ø" and abs(v.nominal - 30.0) < 1e-4 for v in vals), vals


def test_full_cylinder_spanning_bottom_emits_diameter():
    """Full cylindrical section with spanning bottom outline (even split across two segments) emits Ø."""
    geo = _turned_geo()
    v_front = View(
        "front",
        np.array([1.0, 0.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        np.array([0.0, -1.0, 0.0]),
        bbox=(0.0, -15.0, 60.0, 15.0),
    )
    v_front.lines_v = [
        (0.0, 15.0, 60.0, 15.0),
        (0.0, -15.0, 25.0, -15.0),
        (25.0, -15.0, 60.0, -15.0),
        (0.0, -15.0, 0.0, 15.0),
        (60.0, -15.0, 60.0, 15.0),
    ]
    v_right = View(
        "right",
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 0.0, 1.0]),
        np.array([1.0, 0.0, 0.0]),
        bbox=(-15.0, -15.0, 15.0, 15.0),
    )
    b = Builder(
        geo,
        {"front": v_front, "right": v_right},
        Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "rotational"),
    )
    b.turned()
    vals = _dia_or_rad_vals(b.anns)
    assert any(v.prefix == "Ø" and abs(v.nominal - 30.0) < 1e-4 for v in vals), vals
