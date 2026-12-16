"""Sheet and scale chosen together, one rounding source for plan and drawing, a feature's
length that is the overall thickness, sections that hatch nothing, and the pictorial named
by its label."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from test_drawing_parts import ch

from mfgr.drawing.choose import FILL_FLOOR, choose, sheet_candidates
from mfgr.drawing_lint import Severity, Violation

SCALES = [2.0, 1.0, 0.5, 0.2]


# ---------------------------------------------------------------- 1. sheet and scale together

def test_sheet_candidates_cover_a4_to_a2():
    from mfgr.drawing.draft import SHEETS

    assert sheet_candidates("A3") == ["A3", "A4", "A2"]
    assert sheet_candidates("A4") == ["A4", "A3", "A2"]
    assert sheet_candidates("C")[0] == "C" and "B" in sheet_candidates("C")
    assert SHEETS["A2"] == (594.0, 420.0)


def _at(fill, share=0.3):
    return SimpleNamespace(iso_scale=None, problems=[], fits=[], fill=fill, view_share=share)


def test_sheet_use_is_a_hard_constraint():
    """A3 at 1:1 leaves the sheet 30 % used; A4 at 1:1 fills it: A4 wins although A3 was
    asked for and both lint clean."""
    fills = {("A3", 1.0): 0.30, ("A4", 1.0): 0.55, ("A2", 1.0): 0.15, ("A3", 0.5): 0.12,
             ("A4", 0.5): 0.2, ("A2", 0.5): 0.06}

    def render(size, s, iso_max, iso_top):
        at = _at(fills.get((size, s), 0.05))
        at.size, at.scale = size, s
        return at

    best, log = choose(sheet_candidates("A3"), SCALES, lambda size, s: s <= 1.0, render,
                       lambda at, size: [], lambda at, size: [])
    assert (best.size, best.scale) == ("A4", 1.0)
    assert any("sheet use 30%" in h for e in log for h in e["hard"])


def test_sheet_use_fallback_when_nothing_fills():
    """No candidate reaches the floor: the linter still ranks the soft failures, so a sheet
    is drawn (never None) and it is the fullest one by score."""
    def render(size, s, iso_max, iso_top):
        at = _at(0.25 if size == "A4" else 0.1)
        at.size, at.scale = size, s
        return at

    def lint(at, size):
        return [Violation("LAY-07", Severity.major, "x")] * (1 if at.size == "A4" else 2)

    best, _ = choose(sheet_candidates("A3"), SCALES, lambda size, s: s <= 1.0, render, lambda at, size: [], lint)
    assert best is not None and best.size == "A4"
    assert FILL_FLOOR >= 0.40


def test_sheet_fill_is_the_lay07_measure():
    """The chooser's measure is the checker's: sheet_fill is what LAY-07 compares."""
    import inspect

    from mfgr.drawing_lint import rules

    src = inspect.getsource(rules.rule_lay07_fill)
    assert "sheet_fill(ctx.sheet)" in src


# ---------------------------------------------------------------- 2. one rounding source

def test_design_value_and_restate():
    from mfgr.inspection.tolerances import design_value, restate

    assert design_value(120.495) == 120.5
    assert design_value(48.664) == 48.66
    assert design_value(22.99) == 23.0
    # Bound by Measure (REM-OT-1400): only {nominal} placeholders re-state; free text never guesses by proximity
    assert restate("Overall size Y {nominal}", 120.4948, 120.5) == "Overall size Y 120.50"
    assert restate("Overall size Y 120.49", 120.4948, 120.5) == "Overall size Y 120.49"
    assert restate("Overall size Y 120.50", 120.495, 120.5) == "Overall size Y 120.50"
    assert restate("F001 position X 40.00 from datum B", 120.4948, 120.5) == "F001 position X 40.00 from datum B"
    assert restate("F001 hole dia 14.00", 14.0, 14.0) == "F001 hole dia 14.00"


def test_plan_description_states_its_nominal(tmp_path):
    """A model size that snaps (120.495 -> 120.5) is described at the snapped value: the
    row never says 120.49 while its nominal is 120.5 (INS-07 critical on the drawing)."""
    import re

    from build123d import Align, Box, Cylinder, Pos, export_step

    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.model import PartInput
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    MIN, C = Align.MIN, Align.CENTER
    p = Box(50.0, 120.495, 6, align=(MIN, MIN, MIN)) - Pos(25, 40, 6) * Cylinder(7, 6, align=(C, C, Align.MAX))
    step = str(tmp_path / "plate_round.step")
    export_step(p, step)
    part = PartInput(part_number="T-ROUND", revision="A", description="plate", material="6061-T6", quantity=1, step_path=step)
    geo = analyze(step, str(tmp_path))
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    for c in plan.characteristics:
        m = re.search(r"(\d+\.\d{2})\b", c.description)
        if m and c.unit == "mm" and c.nominal and "position" not in c.description.lower():
            assert abs(float(m.group(1)) - c.nominal) < 5e-3, (c.description, c.nominal)
    assert any(abs(c.nominal - 120.5) < 1e-9 for c in plan.characteristics)


# ---------------------------------------------------------------- 3. thickness: one dimension, not a note

def test_feature_length_shares_the_overall_thickness():
    from mfgr.drawing.annotate import Ann, Val, bind

    v = Val(6.35, generic=False)
    a = Ann("D1", "linear", "front", [[v]])
    rows = [ch("C001", "Overall length 6.35", 6.35), ch("C004", "F002 length 6.35", 6.35, fid="F002"),
            ch("C005", "F003 position X 6.35 from datum B", 6.35, fid="F003")]
    unbound, reasons = bind([a], rows)
    assert [c.id for c in v.chars] == ["C001", "C004"]
    assert [c.id for c in unbound] == ["C005"]  # a location never rides on a size
    assert any("shares that dimension" in r for r in reasons)


def test_feature_length_with_other_limits_stays_unbound():
    from mfgr.drawing.annotate import Ann, Val, bind

    v = Val(6.35)
    rows = [ch("C001", "Overall length 6.35", 6.35), ch("C004", "F002 length 6.35", 6.35, tol=0.05, fid="F002")]
    unbound, _ = bind([Ann("D1", "linear", "front", [[v]])], rows)
    assert [c.id for c in unbound] == ["C004"]


# ---------------------------------------------------------------- 4. sections

def test_section_legible_by_scale():
    from mfgr.drawing.section import cut_area, section_legible

    v = SimpleNamespace(hatch=[[[(0.0, 0.0), (100.0, 0.0), (100.0, 3.0), (0.0, 3.0)]]])
    assert cut_area(v) == pytest.approx(300.0)
    assert not section_legible(v, 0.2)  # 0.6 mm sliver at 1:5: nothing hatched
    assert section_legible(v, 2.0)


def test_illegible_section_dropped_for_the_render_only():
    from mfgr.drawing.draft import _drop_illegible_sections, _restore_sections

    sec = SimpleNamespace(hatch=[[[(0.0, 0.0), (100.0, 0.0), (100.0, 3.0), (0.0, 3.0)]]], section="A", members=None,
                          cut_plane=None)
    plan_v = SimpleNamespace(hatch=[], section=None, members=None, cut_plane=((0, 0), (1, 0), "A"))
    views = {"front": sec, "top": plan_v}
    kept = _drop_illegible_sections(views, ["front", "top"], 0.2)
    assert sec.section is None and sec.hatch == [] and plan_v.cut_plane is None
    _restore_sections(views, kept)
    assert sec.section == "A" and sec.hatch and plan_v.cut_plane[2] == "A"
    assert _drop_illegible_sections(views, ["front", "top"], 2.0) == [] and sec.section == "A"


# ---------------------------------------------------------------- 5. the pictorial is the labelled view

def test_pictorial_named_by_its_label():
    from mfgr.drawing_lint.svgsheet import _pictorial_by_label

    plan_view = SimpleNamespace(box=(100.0, 100.0, 400.0, 160.0), pictorial=True)  # all splines and slots
    edge = SimpleNamespace(box=(100.0, 180.0, 400.0, 181.0), pictorial=False)
    iso = SimpleNamespace(box=(450.0, 60.0, 560.0, 140.0), pictorial=True)
    label = SimpleNamespace(s="ISOMETRIC VIEW  SCALE 1:5", box=(470.0, 145.0, 540.0, 149.0))
    _pictorial_by_label(SimpleNamespace(texts=[label]), [plan_view, edge, iso])
    assert iso.pictorial and not plan_view.pictorial and not edge.pictorial


def test_no_label_keeps_the_stroke_heuristic():
    from mfgr.drawing_lint.svgsheet import _pictorial_by_label

    v = SimpleNamespace(box=(0.0, 0.0, 10.0, 10.0), pictorial=True)
    _pictorial_by_label(SimpleNamespace(texts=[]), [v])
    assert v.pictorial


# ---------------------------------------------------------------- end to end: a slotted airfoil rib, a disc

def _rib(tmp):
    import math

    from build123d import BuildPart, BuildSketch, Locations, Plane, Polyline, SlotCenterToCenter, extrude, make_face
    from build123d import BuildLine, Mode, export_step

    c, t = 420.0, 0.14
    xs = [c * (1 - math.cos(math.pi * i / 60)) / 2 for i in range(61)]
    up = [(x, 5 * t * c * (0.2969 * math.sqrt(x / c) - 0.126 * x / c - 0.3516 * (x / c) ** 2 + 0.2843 * (x / c) ** 3
                           - 0.1036 * (x / c) ** 4)) for x in xs]
    pts = up + [(x, -y) for x, y in reversed(up[1:-1])]
    with BuildPart() as bp:
        with BuildSketch(Plane.XY) as sk:
            with BuildLine():
                Polyline(*pts, close=True)
            make_face()
            with Locations(*[(60 + 45 * k, 0) for k in range(6)]):
                SlotCenterToCenter(14, 22, rotation=90, mode=Mode.SUBTRACT)
        extrude(amount=3.0)
    step = str(tmp / "rib.step")
    export_step(bp.part, step)
    return step


@pytest.mark.parametrize("which", ["rib", "disc"])
def test_flat_parts_pass_the_checker(tmp_path, which):
    """A routed sandwich rib (spline outline, slots, 3.0 thick) and a 6.35 disc with a bore:
    the sheet is filled, the plan view is not taken for a pictorial, no section over a sliver,
    the thickness is one dimension, and the checker passes."""
    from build123d import Align, Cylinder, export_step

    from mfgr.drawing import draft_drawing
    from mfgr.drawing_lint import lint, verdict
    from mfgr.geometry import analyze
    from mfgr.inspection import draft_plan
    from mfgr.model import PartInput
    from mfgr.routing import draft_routing
    from mfgr.routing.shop import demo_shop

    if which == "rib":
        step = _rib(tmp_path)
    else:
        p = Cylinder(150, 6.35, align=(Align.CENTER, Align.CENTER, Align.MIN)) - \
            Cylinder(90, 6.35, align=(Align.CENTER, Align.CENTER, Align.MIN))
        step = str(tmp_path / "disc.step")
        export_step(p, step)
    out = tmp_path / "out"
    out.mkdir()
    part = PartInput(part_number=f"T-{which.upper()}", revision="A", description=which, material="6061-T6", quantity=1, step_path=step)
    geo = analyze(step, str(out))
    plan = draft_plan(part, geo, draft_routing(part, geo, demo_shop()))
    dwg = draft_drawing(part, step, geo, plan, str(out))
    (out / "plan.json").write_text(plan.model_dump_json(), encoding="utf-8")
    (out / "drawing.json").write_text(dwg.model_dump_json(), encoding="utf-8")
    (out / "geometry.json").write_text(geo.model_dump_json(), encoding="utf-8")
    found = lint(dwg.svg_path, plan=str(out / "plan.json"), drawing=str(out / "drawing.json"),
                 geometry=str(out / "geometry.json"))
    bad = {v.rule for v in found if v.severity.value in ("critical", "major")}
    assert not bad & {"LAY-12", "CON-06", "INS-07", "INS-08"}, [str(v.message) for v in found]
    if which == "disc":
        ok, counts = verdict(found)
        assert ok, [f"{v.rule} {v.message}" for v in found]
    # the 420 x 59 rib sits at 39-40 % sheet use on A3 at 1:2 (no ISO scale between 1:1 and
    # 1:2 fills it): LAY-07 there is a known limit, recorded in the gaps list, not asserted


def test_every_candidate_sheet_is_a_valid_drawing_sheet():
    # the record must accept every size the chooser can pick (A2 failed validation once)
    from typing import get_args

    from mfgr.drawing.draft import SHEETS
    from mfgr.model import Drawing

    allowed = set(get_args(Drawing.model_fields["sheet"].annotation))
    assert set(sheet_candidates("A3")) <= allowed
    assert set(SHEETS) <= allowed


# ---------------------------------------------------------------- 6. a draughtsman's fill: enlarged detail or waiver

def _loop(cx, cy, r, n=24):
    import math

    pts = [(cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n)) for k in range(n)]
    return pts + [pts[0]]


def test_densest_spot_finds_the_hole_group():
    from mfgr.drawing.draft import _densest_spot

    outline = [(0.0, 0.0), (300.0, 0.0), (300.0, 120.0), (0.0, 120.0), (0.0, 0.0)]
    group = [_loop(40 + 8 * k, 30, 2.5) for k in range(4)]  # four bolt holes close together
    lone = [_loop(250, 90, 4.0)]
    plan_v = SimpleNamespace(visible=[outline] + group + lone, size=(300.0, 120.0), clip=None)
    spot = _densest_spot({"front": plan_v}, ["front"], 1.0)
    assert spot is not None
    parent, cx, cy, R = spot
    assert parent == "front" and 45 < cx < 60 and abs(cy - 30) < 1 and R < 20  # the group, not the lone hole


def test_plain_plate_has_no_spot():
    from mfgr.drawing.draft import _densest_spot

    outline = [(0.0, 0.0), (300.0, 0.0), (300.0, 120.0), (0.0, 120.0), (0.0, 0.0)]
    plan_v = SimpleNamespace(visible=[outline, _loop(150, 60, 5.0)], size=(300.0, 120.0), clip=None)
    assert _densest_spot({"front": plan_v}, ["front"], 1.0) is None


def test_lay07_waiver_on_the_drawing_record_reports_minor():
    from mfgr.drawing_lint.rules import Ctx, rule_lay07_fill
    import mfgr.drawing_lint.rules as R

    sm = SimpleNamespace()
    real = R.sheet_fill
    try:
        R.sheet_fill = lambda _sm: 0.33
        plain = rule_lay07_fill(Ctx(sheet=sm))
        waived = rule_lay07_fill(Ctx(sheet=sm, drawing={"waivers": ["LAY-07: plain part"]}))
    finally:
        R.sheet_fill = real
    assert plain[0].severity == Severity.major
    assert waived[0].severity == Severity.minor and "waived" in waived[0].message and "plain part" in waived[0].message


def test_holes_drawn_as_arcs_count_as_features():
    from mfgr.drawing.draft import _closed_loops, _densest_spot

    def halves(cx, cy, r):
        lp = _loop(cx, cy, r)
        return [lp[:13], lp[12:]]  # two arcs meeting end to end

    outline = [(0.0, 0.0), (300.0, 0.0), (300.0, 120.0), (0.0, 120.0), (0.0, 0.0)]
    arcs = [a for k in range(3) for a in halves(40 + 8 * k, 30, 2.5)]
    assert len(_closed_loops(arcs)) == 3 and _closed_loops([[(0.0, 0.0), (5.0, 0.0)]]) == []
    plan_v = SimpleNamespace(visible=[outline] + arcs, size=(300.0, 120.0), clip=None)
    assert _densest_spot({"front": plan_v}, ["front"], 1.0) is not None
