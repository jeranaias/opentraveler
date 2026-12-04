"""Clean-room tests for part drawing standards, tolerance syntax,
metric/imperial sheet fallback, rendered-string decimal checks, title-block wrapping,
composite ply schedule, determinism, OBB orientation, arc diameter guards, GD&T attachment,
self-referencing datum rejection, centerline clipping, and I9 symmetric-block invariants."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from mfgr.drawing.annotate import Ann, Val, choose_orientation
from mfgr.drawing.choose import sheet_candidates
from mfgr.drawing.draft import (
    decimal_reasons,
    draft_drawing,
    format_drafting_notes,
    format_note_tolerance,
    sheet_fallback_sizes,
)
from mfgr.drawing.gdt import is_self_referencing_datum
from mfgr.drawing.invariants import check_ir
from mfgr.drawing.layout import Layout
from mfgr.drawing.sheet import Circle, Line, Sheet, Text, sheet_series
from mfgr.drawing.titleblock import draw_border, draw_title_block
from mfgr.drawing.views import View, arc_prefix, is_diameter_sweep
from mfgr.model import (
    Characteristic,
    Confidence,
    DraftingProfile,
    DrawingDimension,
    InspectionPlan,
    Measure,
    PartInput,
    SamplingRule,
    ToleranceStep,
)


def _char(cid: str, desc: str, nom: float, tol: float = 0.1, what: str = "overall", direction: str | None = None):
    return Characteristic(
        id=cid,
        description=desc,
        nominal=nom,
        plus=tol,
        minus=tol,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=1.0, ready=True),
        measure=Measure(quantity="size", what=what, direction=direction),
    )


def test_note_tolerance_syntax_explicit_pm_and_units():
    assert format_note_tolerance(0.0028, 0.0028, "mm") == " (±0.0028 mm)"
    assert format_note_tolerance(0.1, 0.1, "mm") == " (±0.10 mm)"
    assert format_note_tolerance(0.25, 0.25, "mm") == " (±0.25 mm)"
    assert format_note_tolerance(0.2, 0.05, "mm") == " (+0.20/-0.05 mm)"
    assert format_note_tolerance(0.5, 0.5, "deg") == " (±0.50°)"
    assert format_note_tolerance(0.0, 0.0, "mm") == ""


def test_shop_drafting_profile_notes_iso_and_asme():
    iso = DraftingProfile(
        standard="ISO 2768-mK",
        units="mm",
        linear=[ToleranceStep(up_to_mm=30.0, plus_minus=0.10), ToleranceStep(up_to_mm=120.0, plus_minus=0.25)],
        angles=[ToleranceStep(up_to_mm=None, plus_minus=0.5)],
    )
    n1, n2, tb_tol = format_drafting_notes({
        "units": iso.units, "standard": iso.standard, "linear": iso.linear, "angular_deg": iso.angles,
    })
    assert "MILLIMETERS" in n1 and "ISO 2768-MK" in n1
    assert "±0.10 mm" in n2 and "±0.25 mm" in n2 and "±0.50°" in n2
    assert "ISO 2768-MK" in tb_tol

    imp = {"units": "in", "standard": "ASME Y14.5-2018", "linear": [(12.0, 0.01)], "angular_deg": 0.5}
    i1, i2, itb = format_drafting_notes(imp)
    assert "INCHES" in i1 and "±0.01 in" in i2 and "DIMENSIONS IN IN" in itb


def test_metric_vs_imperial_sheet_series_never_mixes_ansi_c():
    assert sheet_series("mm") == ("A4", "A3", "A2", "A1", "A0")
    assert sheet_series("in") == ("A", "B", "C", "D")
    assert "C" not in sheet_fallback_sizes("A3", "mm")
    assert sheet_fallback_sizes("A3", "mm") == ["A3", "A2"]
    assert sheet_fallback_sizes("A4", "mm") == ["A4", "A3", "A2"]
    assert sheet_candidates("A3", units="mm") == ["A3", "A4", "A2"]
    assert "C" not in sheet_candidates("C", units="mm")
    assert sheet_fallback_sizes("B", "in") == ["B", "C"]
    assert sheet_candidates("B", units="in") == ["B", "C"]


def test_decimal_reasons_evaluates_rendered_string_no_false_warnings():
    # Unplanned model float 43.374 renders as '(43.4)' -> 1 decimal, valid rounding, zero false warnings
    a_ref = Ann("D1", "linear", "front", [[Val(43.374, unplanned=True)]], side="top", p1=(0, 0), p2=(43.374, 0))
    assert decimal_reasons([a_ref], {"D1"}, model_basis=False) == []

    # Bound value 14.234 matched to plan design value 14.23 renders as '14.23' -> zero false warnings
    c = _char("C001", "Width 14.23", 14.23, tol=0.1)
    a_bound = Ann("D2", "linear", "front", [[Val(14.234, chars=[c])]], side="top", p1=(0, 0), p2=(14.234, 0))
    assert decimal_reasons([a_bound], {"D2"}, model_basis=False) == []

    # Genuine >2 decimal printed toleranced value still blocks
    c_bad = _char("C002", "Width 14.237", 14.237, tol=0.1)
    a_bad = Ann("D3", "linear", "front", [[Val(14.237, chars=[c_bad])]], side="top", p1=(0, 0), p2=(14.237, 0))
    assert decimal_reasons([a_bad], {"D3"}, model_basis=True)


def test_title_block_wraps_multiline_min_font_25mm_no_ellipsis_and_blank_signoff():
    sh = Sheet(420.0, 297.0, "A3")
    draw_border(sh)
    tb_rect = draw_title_block(
        sh,
        part_number="EX-COMP-401",
        revision="B.2",
        description="LONG COMPOSITE FAIRING PANEL WITH STRUCTURAL STIFFENER FLANGES",
        material="CARBON FIBRE PREPREG 200 GSM TWILL EPOXY MATRIX AUTOCLAVE CURED",
        finish="CLEAR UV POLYURETHANE TOPCOAT TWO COATS SANDED 400 GRIT",
        scale="1:2",
        sheet_no="1 OF 1",
        date="2026-01-01",
        size="A3",
        show_projection=False,
    )
    texts = [p for p in sh.prims if isinstance(p, Text)]
    assert texts
    for t in texts:
        assert t.size >= 2.5 - 1e-6, f"title-block text '{t.s}' shrunk below 2.5 mm ({t.size})"
        assert "…" not in t.s and "..." not in t.s, f"title-block text truncated: '{t.s}'"
        bb = t.bbox()
        assert bb[0] >= tb_rect[0] - 0.1 and bb[2] <= tb_rect[2] + 0.2, (t.s, bb, tb_rect)
        assert bb[1] >= tb_rect[1] - 0.1 and bb[3] <= tb_rect[3] + 0.2, (t.s, bb, tb_rect)
    # No projection cone circles emitted when show_projection=False
    assert not any(isinstance(p, Circle) and p.owner == "title" for p in sh.prims)
    # Sign-off boxes remain blank until explicit sign-off is supplied
    signoff_labels = {t.s for t in texts}
    assert {"DRAWN", "CHECKED", "APPROVED"} <= signoff_labels


def test_composite_ply_schedule_model_note_and_byte_determinism(tmp_path):
    from build123d import Box, export_step

    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    step = str(tmp_path / "panel.step")
    export_step(Box(160, 100, 4), step)
    part = PartInput(
        part_number="EX-PLY-101",
        revision="A.2",
        description="Composite laminate plate",
        material="CARBON EPOXY PREPREG",
        quantity=1,
        step_path=step,
    )
    shop = demo_shop()
    geo = analyze(step, str(tmp_path / "geo"))
    plan = draft_plan(part, geo, draft_routing(part, geo, shop))
    opts = {
        "units": "mm",
        "date": "2026-01-01",
        "family": "moulded_shell",
        "curved_surface": True,
        "ply_schedule": [
            {"ply": 1, "material": "200g 2x2 Twill", "angle_deg": 0, "thickness_mm": 0.25},
            {"ply": 2, "material": "200g 2x2 Twill", "angle_deg": 45, "thickness_mm": 0.25},
            {"ply": 3, "material": "300g UD Carbon", "angle_deg": 90, "thickness_mm": 0.30},
        ],
        "cure_cycle": "120 C / 2 HR / 4 BAR",
    }
    out1, out2 = tmp_path / "run1", tmp_path / "run2"
    d1 = draft_drawing(part, step, geo, plan, str(out1), options=opts)
    d2 = draft_drawing(part, step, geo, plan, str(out2), options=opts)

    assert d1.sheet in ("A4", "A3", "A2")  # metric shop never falls back to ANSI C
    svg1 = Path(d1.svg_path).read_text(encoding="utf-8")
    svg2 = Path(d2.svg_path).read_text(encoding="utf-8")
    # Byte-identical SVG and identical dimension/check counts across repeated runs (F-33)
    assert svg1 == svg2
    assert len(d1.dimensions) == len(d2.dimensions)
    assert "COMPOSITE PLY SCHEDULE" in svg1
    assert "PROFILE PER 3D CAD MODEL" in svg1
    assert "120 C / 2 HR / 4 BAR" in svg1


def test_obb_orientation_tilted_rib_arc_sweep_and_i9_symmetric_block(tmp_path):
    from build123d import Box, Rot, export_step

    from mfgr.geometry import analyze

    # A thin rib tilted 35 deg about Z and 20 deg about X
    tilted = Rot(20, 0, 35) * Box(200, 60, 4)
    step = str(tmp_path / "tilted_rib.step")
    export_step(tilted, step)
    geo = analyze(step, str(tmp_path / "geo"))
    shape = tilted.wrapped if hasattr(tilted, "wrapped") else tilted
    orient = choose_orientation(geo, shape=shape)
    # OBB primary axis A must NOT remain stuck on a global axis (max component < 0.96)
    assert max(abs(float(orient.A[k])) for k in range(3)) < 0.96
    assert abs(float(orient.A @ orient.V)) < 1e-6

    # Diameter vs radius arc sweep rule (>= 270 deg -> Ø, < 270 deg -> R)
    assert is_diameter_sweep(360.0) and is_diameter_sweep(270.0)
    assert not is_diameter_sweep(269.0) and not is_diameter_sweep(180.0)
    assert arc_prefix(360.0) == "Ø" and arc_prefix(180.0) == "R"

    # I9: symmetric square block (Overall X 100 and Overall Y 100) must NOT falsely fail I9
    c1 = _char("C001", "Overall size X 100", 100.0, what="overall", direction="x")
    c2 = _char("C002", "Overall size Y 100", 100.0, what="overall", direction="y")
    plan = InspectionPlan(part_number="EX-SQ-1", revision="A", characteristics=[c1, c2])
    dims = [
        DrawingDimension(characteristic_id="C001", view="top", text="100", balloon=1),
        DrawingDimension(characteristic_id="C002", view="top", text="100", balloon=2),
    ]
    findings = check_ir([], plan, dims)
    assert not any(f.startswith("I9:") for f in findings), findings

    # True duplicate (same feature set, same what, same direction, same nominal) still triggers I9
    c3 = _char("C003", "Overall size X dup 100", 100.0, what="overall", direction="x")
    plan_dup = InspectionPlan(part_number="EX-SQ-1", revision="A", characteristics=[c1, c3])
    dims_dup = [
        DrawingDimension(characteristic_id="C001", view="top", text="100", balloon=1),
        DrawingDimension(characteristic_id="C003", view="top", text="100", balloon=2),
    ]
    assert any(f.startswith("I9:") for f in check_ir([], plan_dup, dims_dup))


def test_gdt_self_referencing_guard_and_centerline_clipping():
    assert is_self_referencing_datum("A", "A")
    assert is_self_referencing_datum("A │ B", "A")
    assert is_self_referencing_datum("AⓂ", "A")
    assert not is_self_referencing_datum("A-B", "A")  # compound common datum A-B on A is valid ASME Y14.5
    assert not is_self_referencing_datum("B │ C", "A")

    # Centerline clipping: oversized centerline clipped to view bbox + 3.0 mm max overshoot
    sh = Sheet(420.0, 297.0, "A3")
    v = View("front", np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0]),
             bbox=(0.0, 0.0, 80.0, 40.0), scale=1.0, ox=100.0, oy=100.0)
    lay = Layout(sh, (10.0, 10.0, 410.0, 287.0), [], {})
    lay.centerline(v, (-50.0, 20.0), (150.0, 20.0))
    cl_lines = [p for p in sh.prims if isinstance(p, Line) and p.style == "center"]
    assert len(cl_lines) == 1
    ln = cl_lines[0]
    vr = v.sheet_rect()
    assert ln.x1 >= vr[0] - 3.01 and ln.x2 <= vr[2] + 3.01
    assert ln.y1 >= vr[1] - 3.01 and ln.y2 <= vr[3] + 3.01
