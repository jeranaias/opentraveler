"""Wave 2 regression tests for kit.py (OT-W2-INF-DRAWING-KIT-PY-P2)."""

from __future__ import annotations

import numpy as np
from build123d import Box

from mfgr.drawing.kit import (
    KitGeometry,
    KitPiece,
    _draw_kit_schedule_table,
    _piece_plan_corners,
    _project_inb_profile_pts,
    _sample_profile_curve,
)
from mfgr.drawing.sheet import Sheet
from mfgr.drawing.views import View


def _dummy_view(w: float = 40.0, h: float = 20.0) -> View:
    v = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]))
    v.bbox = (0.0, 0.0, w, h)
    v.visible = [[(0.0, 0.0), (w, 0.0), (w, h), (0.0, h), (0.0, 0.0)]]
    return v


def test_rem_ot_0805_sample_profile_curve_handles_empty_polylines_and_returns_unit_normal():
    v_empty = _dummy_view()
    v_empty.visible = []
    pt, tan, nrm = _sample_profile_curve(v_empty, (10.0, 10.0, 50.0, 30.0), 1.0, (30.0, 10.0), (50.0, 30.0), "right", 0.5)
    assert len(pt) == 2
    assert abs(np.hypot(*tan) - 1.0) < 1e-6
    assert abs(np.hypot(*nrm) - 1.0) < 1e-6


def test_rem_ot_0809_0803_piece_plan_corners_and_unit_scaled_dedup():
    v = _dummy_view(100.0, 30.0)
    piece = KitPiece(
        index=1,
        code="-01",
        label="INBOARD",
        solid_raw=Box(10.0, 10.0, 2.0).wrapped,
        bbox_min=(0.0, 0.0, 0.0),
        bbox_max=(100.0, 30.0, 8.0),
        volume_mm3=1000.0,
        mass_g=2.5,
        sta_inb=0.0,
        sta_out=100.0,
        span_mm=100.0,
        chord_inb=30.0,
        chord_out=25.0,
        height_inb=8.0,
        height_out=6.0,
        v_plan=v,
        v_end=_dummy_view(8.0, 30.0),
        v_elev=_dummy_view(100.0, 8.0),
    )
    corners = _piece_plan_corners(piece, (10.0, 20.0, 110.0, 50.0), 1.0)
    assert set(corners.keys()) == {"l_bot", "l_top", "r_bot", "r_top"}
    pts_in = _project_inb_profile_pts(piece, piece.v_end, (120.0, 20.0, 128.0, 50.0), 1.0, spread_axis=0, unit="in")
    assert set(pts_in.keys()) == {"top_l", "top_r", "apex", "out_top_l", "out_top_r", "out_apex"}


def test_rem_ot_0804_0807_0817_schedule_table_honors_max_height_and_wide_qty_counts():
    v = _dummy_view()
    pieces = [
        KitPiece(
            index=i,
            code=f"-{i:02d}",
            label=f"PIECE {i}",
            solid_raw=Box(10.0, 10.0, 2.0).wrapped,
            bbox_min=(0.0, 0.0, 0.0),
            bbox_max=(50.0, 20.0, 5.0),
            volume_mm3=500.0,
            mass_g=1.2,
            sta_inb=float(i * 10),
            sta_out=float(i * 10 + 50),
            span_mm=50.0,
            chord_inb=20.0,
            chord_out=20.0,
            height_inb=5.0,
            height_out=5.0,
            v_plan=v,
            v_end=v,
            v_elev=v,
        )
        for i in range(1, 15)
    ]
    kit = KitGeometry(
        pieces=pieces,
        spread_axis=1,
        spread_axis_name="Y",
        handed_side="RH (+Y)",
        end_view_side="right",
        A=np.array([0.0, 1.0, 0.0]),
        V=np.array([-1.0, 0.0, 0.0]),
        overall_span_mm=190.0,
        total_vol_mm3=7000.0,
        total_mass_g=16.8,
        gaps=[],
        is_z_stacked_plate=False,
    )
    sh = Sheet(594.0, 420.0, "A2")
    rect = _draw_kit_schedule_table(sh, kit, 380.0, 390.0, 196.0, max_height=50.0)
    assert (rect[3] - rect[1]) <= 50.0 + 1e-6
    texts = [t.s for t in sh.texts()]
    assert any("QTY" in s for s in texts)
