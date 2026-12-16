"""Regression tests for Wave 2 draft.py Pass 2 findings."""

from __future__ import annotations

from unittest.mock import patch

import numpy as np

from mfgr.drawing import draft
from mfgr.drawing.annotate import Ann, Builder, Orientation, Val
from mfgr.drawing.layout import Layout
from mfgr.drawing.sheet import Line, Sheet, Text
from mfgr.drawing.titleblock import TITLE_EXTRA, frame_rect
from mfgr.drawing.views import View
from mfgr.model import BBox, Characteristic, Confidence, Drawing, InspectionPlan, PartGeometry, PartInput, SamplingRule, StockKind, Vec3


def _geo() -> PartGeometry:
    return PartGeometry(
        source_file="p2.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=100.0, y=60.0, z=10.0)),
        volume_mm3=60000.0,
        surface_area_mm2=15200.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 60.0, 10.0),
        removed_volume_mm3=0.0,
        features=[],
    )


def _views() -> dict[str, View]:
    vf = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
              bbox=(0.0, 0.0, 100.0, 10.0))
    vt = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, -1.0]),
              bbox=(0.0, 0.0, 100.0, 60.0))
    vr = View("right", np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]),
              bbox=(0.0, 0.0, 60.0, 10.0))
    vi = View("iso", np.array([0.7, 0.7, 0.0]), np.array([-0.4, 0.4, 0.8]), np.array([0.5, -0.5, 0.5]),
              bbox=(0.0, 0.0, 80.0, 50.0))
    return {"front": vf, "top": vt, "right": vr, "iso": vi}


def test_render_notes_fallback_clamps_to_frame_and_flags_problem(monkeypatch):
    """REM-OT-0727/0729/0730/0739/0731: Render clamps notes fallback inside frame and skips unused later."""
    geo = _geo()
    vs = _views()
    b = Builder(geo, vs, Orientation(np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), "prismatic"))
    b.angle_dims.append(("top", 50.0, 30.0, 0.0, 45.0, 15.0))
    b.add(Ann("O1", "ordinate", "top", [[Val(10.0)]], axis="x", datum=0.0, p1=(10.0, 20.0), side="top"))

    captured_later = []
    orig_angle = Layout.angle_dim

    def _spy_angle(self, *args, **kwargs):
        captured_later.append(kwargs.get("later"))
        return orig_angle(self, *args, **kwargs)

    # Mix invalid non-resin row[1] so overlay ply discrimination stays False (REM-OT-0729)
    mixed_ply = [{"resin": "epoxy", "thickness": 0.2}, {"material": "glass"}]
    notes = [(f"Note line {i} verifying compact fallback clamping on tight sheet", None) for i in range(12)]
    monkeypatch.setattr(Layout, "angle_dim", _spy_angle)
    monkeypatch.setattr(draft, "v2", lambda name: name == "order")
    # Force all box placements to fail so the notes fallback path executes
    monkeypatch.setattr(Layout, "free", lambda self, r, **kw: False)

    at = draft._render(
        PartInput(part_number="R-1", revision="A"),
        "A4",
        vs,
        b,
        notes,
        {},
        0.5,
        ["front", "top", "right"],
        render_opts={"ply_schedule": mixed_ply},
    )
    assert "no clear space for the notes" in at.problems
    assert captured_later == [[]]  # order_v2=True skipped building later
    assert any(isinstance(p, Text) and p.s.startswith("ISOMETRIC VIEW") for p in at.sheet.prims)
    # Notes keepout must stay clamped inside frame (0..297, 0..210)
    fr = frame_rect(at.sheet)
    keepouts = [q for q, o in at.layout.rects if o == "keepout"][-1]
    assert keepouts[0] >= fr[0] and keepouts[1] >= fr[1] and keepouts[2] <= fr[2] and keepouts[3] <= fr[3]


def test_number_balloons_handles_unmapped_kind_and_none_coords():
    """REM-OT-0734: number_balloons safely sorts annotations with unmapped kinds or None endpoints."""
    c1 = Characteristic(
        id="C001", description="Custom mark", nominal=1.0, plus=0.1, minus=0.1, unit="mm",
        gauge="caliper", sampling=SamplingRule(kind="first_last"), confidence=Confidence(score=0.95, ready=True),
    )
    plan = InspectionPlan(part_number="NB-1", revision="A", characteristics=[c1])
    a_custom = Ann("X1", "custom_kind", "front", [[Val(1.0, chars=[c1])]])
    a_custom.p1 = None
    out = draft.number_balloons([a_custom], plan, ["front"], views=_views(), clockwise=False)
    assert out == {"C001": 1}


def test_check_overlaps_detects_angle_text_crossing_preindexed_view_seg():
    """REM-OT-0738: _check_overlaps flags angle text overlapping a view line via precomputed view_segs."""
    sh = Sheet(420.0, 297.0, "A3")
    fr = frame_rect(sh)
    sh.add(Line(100.0, 100.0, 140.0, 100.0, layer="VISIBLE", owner="view:front"))
    sh.add(Text(120.0, 100.0, "45°", 3.5, layer="DIMS", anchor="middle", owner="ang:front", kind="dim"))
    issues = draft._check_overlaps(sh, fr, (280.0, 10.0, 410.0, 60.0))
    assert any("crossed by the front view" in s for s in issues)


def test_draft_drawing_sets_title_extra_contextvar_before_kit_dispatch(tmp_path):
    """REM-OT-0736: Kit early-return runs inside TITLE_EXTRA contextvar scope."""
    step_file = tmp_path / "kit.step"
    step_file.write_text("ISO-10303-21;", encoding="utf-8")
    geo = _geo().model_copy(update={"bodies": 2})
    plan = InspectionPlan(part_number="KIT-1", revision="A", characteristics=[])
    part = PartInput(part_number="KIT-1", revision="A")
    seen_title_extra = []

    def _fake_kit(*_a, **_kw):
        seen_title_extra.append(TITLE_EXTRA.get())
        return Drawing(
            part_number="KIT-1", revision="A", sheet="A2", views=["front"],
            dimensions=[], svg_path=str(tmp_path / "KIT-1_A.svg"),
            pdf_path=str(tmp_path / "KIT-1_A.pdf"), dxf_path=str(tmp_path / "KIT-1_A.dxf"),
            checks={}, confidence=Confidence(score=1.0, ready=True),
        )

    with patch("mfgr.drawing.kit.is_disconnected_kit", return_value=True), \
         patch("mfgr.drawing.kit.draft_kit_drawing", side_effect=_fake_kit):
        draft.draft_drawing(
            part, str(step_file), geo, plan, str(tmp_path),
            options={"title_extra": [("PROJECT", "ORBITER")]},
        )
    assert seen_title_extra == [[("PROJECT", "ORBITER")]]
    assert TITLE_EXTRA.get() == ()  # cleanly reset on exit
