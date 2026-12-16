"""Targeted regression tests for OT-05 geometry/inspection escapes and OT-06 drawing gates."""

from __future__ import annotations

import math

import build123d as bd
import numpy as np

from mfgr import pipeline
from mfgr.drawing.annotate import Ann, Builder, Orientation, Val
from mfgr.drawing.gdt import apply_gdt
from mfgr.drawing.invariants import check_ir
from mfgr.drawing.views import View
from mfgr.geometry import analyze
from mfgr.inspection import draft_plan
from mfgr.inspection.patterns import find_patterns
from mfgr.inspection.plan import _circle, _drf_origin, _pattern_fit
from mfgr.model import (
    BBox,
    BasicLocation,
    Characteristic,
    Confidence,
    Datum,
    Feature,
    FeatureKind,
    InspectionPlan,
    Measure,
    PartGeometry,
    PartInput,
    Requirement,
    SamplingRule,
    StockKind,
    Vec3,
)
from mfgr.routing import draft_routing
from mfgr.routing.shop import demo_shop


def _export(solid: bd.Part | bd.Compound, path) -> str:
    bd.export_step(solid, str(path))
    return str(path)


def _part_input(pn: str, step_path: str, reqs: list[Requirement] | None = None) -> PartInput:
    return PartInput(
        part_number=pn,
        revision="A",
        description=pn,
        material="AL6061-T6",
        quantity=10,
        step_path=step_path,
        requirements=reqs or [],
    )


def _build_l_bracket(L: float = 120.0, W: float = 45.0, H: float = 55.0, T: float = 6.0) -> bd.Part:
    with bd.BuildPart() as bp:
        bd.Box(L, W, T, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MIN))
        with bd.Locations(bd.Pos(0.0, 0.0, T)):
            bd.Box(T, W, H - T, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MIN))
        with bd.Locations(bd.Pos(40.0, 15.0, T), bd.Pos(100.0, 15.0, T)):
            bd.Hole(4.5, depth=T * 2)
    return bp.part


def _build_unfused_weldment() -> bd.Compound:
    base = bd.Box(120.0, 80.0, 10.0, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MIN))
    upright = bd.Pos(0.0, 0.0, 10.0) * bd.Box(10.0, 80.0, 80.0, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MIN))
    # Standalone triangular prism gusset (5 faces: slanted hypotenuse, 2 sides, 2 heels)
    with bd.BuildSketch(bd.Plane.XZ) as sk:
        with bd.BuildLine():
            bd.Polyline([(10.0, 10.0), (50.0, 10.0), (10.0, 50.0), (10.0, 10.0)])
        bd.make_face()
    gusset = bd.Pos(0.0, 44.0, 0.0) * bd.extrude(sk.sketch, amount=-8.0)
    return bd.Compound(children=[base, upright, gusset])


def _build_cross_bored_housing() -> bd.Part:
    # Block 100 x 80 x 50 with pocket (x=20..80, y=6..74, z=6..50 -> X=20 wall area 2992)
    # facing +X; the opposite X=80..100 wall has a Ø42 bore centered at (y=40, z=28) so
    # X=100 outer area drops to ~2614 < 2992 and X=20's midpoint ray shoots straight out
    # through the bore without blocking.
    with bd.BuildPart() as bp:
        bd.Box(100.0, 80.0, 50.0, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MIN))
        with bd.Locations(bd.Pos(50.0, 40.0, 50.0)):
            bd.Box(60.0, 68.0, 44.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MAX), mode=bd.Mode.SUBTRACT)
        with bd.Locations(bd.Location((100.0, 40.0, 28.0), (0.0, -90.0, 0.0))):
            bd.Hole(21.0, depth=25.0)
    return bp.part


def _build_shaft_with_keyway(d: float = 35.0, length: float = 100.0, kw_w: float = 10.0, kw_d: float = 5.0) -> bd.Part:
    with bd.BuildPart() as bp:
        bd.Cylinder(d / 2.0, length, rotation=(0.0, 90.0, 0.0))
        with bd.Locations(bd.Pos(0.0, 0.0, d / 2.0)):
            bd.Box(50.0, kw_w, kw_d * 2.0, mode=bd.Mode.SUBTRACT)
    return bp.part


# ---------- OT-05 Escape regressions ----------


def test_ot05_l_bracket_suppresses_step_and_keeps_outer_body_flats(tmp_path):
    """OT-05 #1 & #3: 90-deg open L-bracket inner corner must not emit a step or wall thickness as Body size."""
    step = _export(_build_l_bracket(), tmp_path / "lbk.step")
    geo = analyze(step, str(tmp_path / "out"))

    steps = [f for f in geo.features if f.kind == FeatureKind.step]
    assert steps == [], f"Unexpected step features on L-bracket: {steps}"

    prof = next(f for f in geo.features if f.kind == FeatureKind.outer_profile)
    assert math.isclose(prof.params["flat_maxx"], 120.0, abs_tol=0.05)
    assert math.isclose(prof.params["flat_maxz"], 55.0, abs_tol=0.05)


def test_ot05_real_machined_step_still_detected(tmp_path):
    """OT-05 #3 guard: genuine partial block step notch must still be detected as FeatureKind.step."""
    with bd.BuildPart() as bp:
        bd.Box(100.0, 60.0, 40.0, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MIN))
        with bd.Locations(bd.Pos(0.0, 0.0, 40.0)):
            bd.Box(25.0, 60.0, 12.0, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MAX), mode=bd.Mode.SUBTRACT)
    step = _export(bp.part, tmp_path / "step_block.step")
    geo = analyze(step, str(tmp_path / "out"))
    steps = [f for f in geo.features if f.kind == FeatureKind.step]
    assert len(steps) == 1
    assert math.isclose(steps[0].params["depth"], 12.0, abs_tol=0.1)


def test_ot05_weldment_no_pocket_from_gusset_heel_no_body_size_no_gusset_datum(tmp_path):
    """OT-05 #1, #2 & #6: unfused gusset heels must not become pockets, Body size, or DRF datums."""
    step = _export(_build_unfused_weldment(), tmp_path / "wld.step")
    geo = analyze(step, str(tmp_path / "out"))
    assert geo.bodies == 3

    pockets = [f for f in geo.features if f.kind == FeatureKind.pocket]
    assert pockets == [], f"Unexpected weld-gap/gusset pockets: {pockets}"

    gussets = [f for f in geo.features if f.kind == FeatureKind.gusset]
    assert len(gussets) == 1

    part = _part_input("OT05-WLD", step)
    routing = draft_routing(part, geo, demo_shop())
    plan = draft_plan(part, geo, routing)

    body_chars = [c for c in plan.characteristics if c.description.startswith("Body size ")]
    assert body_chars == [], f"Multi-body weldment must not emit Body size: {body_chars}"

    gusset_ids = {f.id for f in gussets}
    for d in plan.datums:
        assert d.feature_id not in gusset_ids, f"Datum {d.letter} must not sit on gusset {d.feature_id}"


def test_ot05_cross_bored_housing_marks_cavity_wall_as_inner(tmp_path):
    """OT-05 #1: pocket end wall pierced by a cross bore is End wall thickness, not Body size."""
    step = _export(_build_cross_bored_housing(), tmp_path / "hsg.step")
    geo = analyze(step, str(tmp_path / "out"))
    part = _part_input("OT05-HSG", step)
    routing = draft_routing(part, geo, demo_shop())
    plan = draft_plan(part, geo, routing)

    bad_body = [c for c in plan.characteristics if "Body size X 20.00" in c.description]
    assert bad_body == [], f"Cavity end wall escaped as Body size: {bad_body}"
    wall = [c for c in plan.characteristics if "End wall thickness X 20.00" in c.description]
    assert len(wall) == 1


def test_ot05_shaft_keyway_depth_without_vs_with_t1(tmp_path):
    """OT-05 #4: generic shaft keyseat without (t1) prints depth 5 directly; with (t1) prints 30."""
    step = _export(_build_shaft_with_keyway(), tmp_path / "shf.step")

    p_direct = _part_input("OT05-SHF-DIRECT", step)
    res_direct = pipeline.run(p_direct, str(tmp_path / "run_direct"))
    kw_id = next(f.id for f in res_direct.geometry.features if f.kind == FeatureKind.slot)
    kw_cids_direct = {c.id for c in res_direct.inspection.characteristics
                      if c.feature_id == kw_id or kw_id in (c.feature_ids or [])}
    kw_texts_direct = [d.text for d in res_direct.drawing.dimensions if d.characteristic_id in kw_cids_direct]
    assert any(t.startswith("5") for t in kw_texts_direct), kw_texts_direct
    assert not any(t.startswith("30") for t in kw_texts_direct), kw_texts_direct

    p_t1 = _part_input(
        "OT05-SHF-T1",
        step,
        reqs=[Requirement(feature="Keyway depth (t1)", nominal=5.0, plus=0.2, minus=0.0)],
    )
    res_t1 = pipeline.run(p_t1, str(tmp_path / "run_t1"))
    kw_cids_t1 = {c.id for c in res_t1.inspection.characteristics
                  if c.feature_id == kw_id or kw_id in (c.feature_ids or [])}
    kw_texts_t1 = [d.text for d in res_t1.drawing.dimensions if d.characteristic_id in kw_cids_t1]
    assert any(t.startswith("30") for t in kw_texts_t1), kw_texts_t1


def test_ot05_pcd_and_rectangular_grid_pattern_consistency():
    """OT-05 #5: 82.3 x 35.2 grid stays grid; non-square grids never turn into PCD; 8-hole ring stays circular."""
    rect_pts = [(0.0, 0.0), (82.3, 0.0), (0.0, 35.2), (82.3, 35.2)]
    grid, circ = _pattern_fit(rect_pts)
    assert grid is not None and circ is None
    assert _circle(rect_pts, allow_grid=True) is None

    # 4 holes on non-axis-aligned equal square remain circular with un-double-rounded diagonal
    sq_pts = [(26.87, 0.0), (0.0, 26.87), (-26.87, 0.0), (0.0, -26.87)]
    c = _circle(sq_pts, allow_grid=True)
    assert c is not None and math.isclose(c[1], 26.87, abs_tol=1e-4)

    # 8-hole equal bolt circle (PCD 90.2) must classify as circular, not grid
    ax = Vec3(x=0.0, y=0.0, z=1.0)
    ring_feats = [
        Feature(
            id=f"F{i + 1:03d}",
            kind=FeatureKind.through_hole,
            face_ids=[i + 1],
            params={"diameter": 5.5, "depth": 12.0},
            axis=ax,
            location=Vec3(
                x=82.5 + 45.1 * math.cos(i * math.pi / 4.0),
                y=82.5 + 45.1 * math.sin(i * math.pi / 4.0),
                z=6.0,
            ),
        )
        for i in range(8)
    ]
    pats = find_patterns(ring_feats)
    assert len(pats) == 1 and pats[0].kind == "circular"
    assert math.isclose(pats[0].diameter, 90.2, abs_tol=0.01)


def test_ot05_rect_grid_and_sheet_metal_flange_separation():
    """3x2 rectangular grid binds as single rect_grid; sheet-metal holes on parallel flanges stay separate."""
    ax = Vec3(x=0.0, y=0.0, z=1.0)
    grid_feats = [
        Feature(
            id=f"F{i + 1:03d}",
            kind=FeatureKind.counterbore,
            face_ids=[i + 1],
            params={"diameter": 9.0, "cbore_diameter": 15.0, "cbore_depth": 8.6},
            axis=ax,
            location=Vec3(x=22.5 + 70.0 * c, y=22.5 + 70.0 * r, z=12.0),
        )
        for i, (c, r) in enumerate((c, r) for r in range(2) for c in range(3))
    ]
    pats = find_patterns(grid_feats)
    assert len(pats) == 1 and pats[0].kind == "rect_grid" and pats[0].count == 6

    # A non-square 2x2 (60 x 40): its four corners all sit on one circle, which must not
    # hide the rectangle; a 2x2 square still goes to the square / PCD callout instead.
    def _four(w: float, h: float) -> list[Feature]:
        return [Feature(id=f"F{i + 1:03d}", kind=FeatureKind.through_hole, face_ids=[i + 1],
                        params={"diameter": 6.6, "depth": 10.0}, axis=ax,
                        location=Vec3(x=10.0 + w * c, y=10.0 + h * r, z=10.0))
                for i, (c, r) in enumerate((c, r) for r in range(2) for c in range(2))]

    rect = find_patterns(_four(60.0, 40.0))
    assert len(rect) == 1 and rect[0].kind == "rect_grid" and rect[0].count == 4, rect
    assert {rect[0].pitch, rect[0].pitch_y} == {60.0, 40.0}
    square = find_patterns(_four(50.0, 50.0))
    assert not any(p.kind == "rect_grid" for p in square), square

    # Parallel sheet-metal flanges at z=+1 and z=-75 must not merge into one 4X pitch-X-5 group
    sheet_feats = [
        Feature(id="F001", kind=FeatureKind.through_hole, face_ids=[1], params={"diameter": 5.5, "depth": 1.5},
                axis=ax, location=Vec3(x=30.0, y=20.0, z=1.0)),
        Feature(id="F002", kind=FeatureKind.through_hole, face_ids=[2], params={"diameter": 5.5, "depth": 1.5},
                axis=ax, location=Vec3(x=30.0, y=45.0, z=1.0)),
        Feature(id="F003", kind=FeatureKind.through_hole, face_ids=[3], params={"diameter": 5.5, "depth": 1.5},
                axis=ax, location=Vec3(x=25.0, y=20.0, z=-75.0)),
        Feature(id="F004", kind=FeatureKind.through_hole, face_ids=[4], params={"diameter": 5.5, "depth": 1.5},
                axis=ax, location=Vec3(x=25.0, y=45.0, z=-75.0)),
    ]
    from mfgr.inspection.plan import _feature_units

    units, _ = _feature_units(
        PartGeometry(
            source_file="s.step",
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=-76.0), max=Vec3(x=60.0, y=75.0, z=2.0)),
            volume_mm3=1000.0,
            surface_area_mm2=2000.0,
            face_count=12,
            is_rotational=False,
            is_sheet_metal=True,
            sheet_thickness_mm=1.5,
            stock=StockKind.sheet,
            stock_size_mm=(120.0, 75.0, 1.5),
            removed_volume_mm3=0.0,
            features=sheet_feats,
        )
    )
    assert len(units) == 2 and all(len(u) == 2 for u in units)


# ---------- OT-06 Drawing & GDT gate regressions ----------


def test_ot06_invariants_i2_ignores_reference_val():
    """OT-06: reference Val(ref=True) inside a callout must not trip invariant I2."""
    c = Characteristic(
        id="C001",
        feature_id="F001",
        description="Face groove ID",
        nominal=66.0,
        plus=0.1,
        minus=0.1,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="first_last"),
        operation_seq=20,
        confidence=Confidence(score=0.9, ready=True),
    )
    v_id = Val(66.0, prefix="Ø", feature_ids=("F001",), chars=[c])
    v_ref = Val(73.2, prefix="Ø", feature_ids=("F001",), ref=True)
    ann = Ann("L1", "callout", "front", [["FACE GROOVE ID ", v_id, " OD (", v_ref, ")"]])
    plan = InspectionPlan(part_number="T", revision="A", datums=[], characteristics=[c],
                          confidence=Confidence(score=0.9, ready=True))
    dim = type("Dim", (), {"characteristic_id": "C001", "view": "front", "text": "Ø66"})()
    assert check_ir([ann], plan, [dim], placed={"L1"}) == []


def test_ot06_gdt_allows_depth_size_alongside_position_and_uses_drf_origin():
    """OT-06: depth/size rows on a slotted feature are not 'located twice', and basic checks subtract drf_origin."""
    geo = PartGeometry(
        source_file="g.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=-72.0), max=Vec3(x=100.0, y=60.0, z=72.0)),
        volume_mm3=100000.0,
        surface_area_mm2=20000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_rect,
        stock_size_mm=(105.0, 65.0, 146.0),
        removed_volume_mm3=1000.0,
        features=[
            Feature(id="F001", kind=FeatureKind.slot, face_ids=[1], axis=Vec3(x=0.0, y=1.0, z=0.0),
                    location=Vec3(x=50.0, y=30.0, z=34.0), params={"width": 6.0, "depth": 4.0})
        ],
    )
    datums = [
        Datum(letter="A", kind="plane", source="engineer", origin=Vec3(x=0.0, y=0.0, z=72.0),
              direction=Vec3(x=0.0, y=0.0, z=1.0)),
        Datum(letter="B", kind="plane", source="engineer", origin=Vec3(x=0.0, y=0.0, z=0.0),
              direction=Vec3(x=1.0, y=0.0, z=0.0)),
    ]
    drf_org = _drf_origin(datums, (0.0, 0.0, -72.0))
    assert drf_org == (0.0, 0.0, 72.0)

    c_depth = Characteristic(
        id="C004",
        feature_id="F001",
        feature_ids=["F001"],
        description="Keyway depth (t1)",
        nominal=21.0,
        plus=0.0,
        minus=0.2,
        kind="depth",
        measure=Measure(quantity="size", what="depth", feature_ids=["F001"]),
        gauge="micrometer",
        sampling=SamplingRule(kind="first_last"),
        operation_seq=20,
        confidence=Confidence(score=0.9, ready=True),
    )
    c_pos = Characteristic(
        id="C006",
        feature_id="F001",
        feature_ids=["F001"],
        description="F001 slot true position 0.2 | A | B",
        nominal=0.0,
        plus=0.2,
        minus=0.0,
        kind="position",
        datum_refs=["A", "B"],
        # BasicLocation relative to drf_origin (0, 0, 72) -> model z = 72 + (-38) = 34 (distance 38 from datum A)
        basic=[BasicLocation(feature_id="F001", x=50.0, y=30.0, z=-38.0)],
        gauge="cmm",
        sampling=SamplingRule(kind="first_last"),
        operation_seq=20,
        confidence=Confidence(score=0.9, ready=True),
    )
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, -72.0, 100.0, 72.0))
    v_front.lines_v = [(0.0, -72.0, 100.0, -72.0), (0.0, 72.0, 100.0, 72.0),
                       (0.0, -72.0, 0.0, 72.0), (100.0, -72.0, 100.0, 72.0)]
    b = Builder(geo, {"front": v_front}, Orientation(np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]), "prismatic"))
    b.anns.append(Ann("L1", "callout", "front", [[Val(6.0, feature_ids=("F001",))]], target=(50.0, 34.0)))
    b.anns.append(Ann("O1", "ordinate", "front", [[Val(21.0, feature_ids=("F001",), chars=[c_depth])]],
                      axis="y", p1=(50.0, 34.0), datum=72.0))
    b.anns.append(Ann("O2", "ordinate", "front", [[Val(38.0, feature_ids=("F001",))]],
                      axis="y", p1=(50.0, 34.0), datum=72.0))

    placed, _, reasons = apply_gdt(b, geo, [c_depth, c_pos], [], [c_depth, c_pos], datums)
    assert c_pos in placed
    assert not any("also locates with +/- limits" in r or "does not match the model" in r for r in reasons), reasons


def test_ot06_split_clamp_bore_accepted_in_view_geometry():
    """OT-06: split clamp bore whose circle arc is broken by a clamp gap does not fail view matching."""
    geo = PartGeometry(
        source_file="q.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=50.0, y=50.0, z=20.0)),
        volume_mm3=40000.0,
        surface_area_mm2=8000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(55.0, 55.0, 22.0),
        removed_volume_mm3=5000.0,
        features=[
            Feature(id="F001", kind=FeatureKind.through_hole, face_ids=[1],
                    axis=Vec3(x=0.0, y=0.0, z=1.0), location=Vec3(x=25.0, y=25.0, z=10.0),
                    params={"diameter": 16.0, "depth": 20.0, "split": 1.0, "split_gap_deg": 10.76})
        ],
    )
    v_front = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
                   bbox=(0.0, 0.0, 50.0, 20.0))
    v_front.lines_v = [(0.0, 0.0, 50.0, 0.0), (50.0, 0.0, 50.0, 20.0), (50.0, 20.0, 0.0, 20.0), (0.0, 20.0, 0.0, 0.0)]
    v_top = View("top", np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]),
                 bbox=(0.0, 0.0, 50.0, 50.0))
    v_top.lines_v = [(0.0, 0.0, 50.0, 0.0), (50.0, 0.0, 50.0, 50.0), (50.0, 50.0, 0.0, 50.0), (0.0, 50.0, 0.0, 0.0)]
    v_right = View("right", np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]),
                   bbox=(0.0, 0.0, 50.0, 20.0))
    v_right.lines_v = [(0.0, 0.0, 50.0, 0.0), (50.0, 0.0, 50.0, 20.0), (50.0, 20.0, 0.0, 20.0), (0.0, 20.0, 0.0, 0.0)]
    b = Builder(
        geo,
        {"front": v_front, "top": v_top, "right": v_right},
        Orientation(np.array([0.0, 0.0, 1.0]), np.array([1.0, 0.0, 0.0]), "prismatic"),
    )
    b.build()
    assert not any("not found in the top view geometry" in r for r in b.reasons), b.reasons


def test_ot06_geometry_matches_features_ignores_tap_drill_and_hidden_notes(tmp_path):
    """OT-06: tap-drill ambiguity and hidden-line notes stay in reasons without tripping geometry_matches_features."""
    with bd.BuildPart() as bp:
        bd.Box(80.0, 60.0, 20.0, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MIN))
        with bd.Locations(bd.Pos(40.0, 30.0, 20.0)):
            bd.Hole(2.5, depth=20.0)  # Ø5.0 mm = M6 tap drill size
    step = _export(bp.part, tmp_path / "tap.step")
    res = pipeline.run(_part_input("OT06-TAP", step), str(tmp_path / "run_tap"))
    assert res.drawing.checks["geometry_matches_features"] is True
    assert any("tap drill size" in r for r in res.drawing.confidence.reasons)


def test_ot05_square_housing_skips_pocket_floor_end_wall_escape(tmp_path):
    """OT-05: pocket floor facing +pocket_axis must not become End wall thickness Z when W == H."""
    with bd.BuildPart() as bp:
        bd.Box(120.0, 70.0, 70.0, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.MIN))
        with bd.Locations(bd.Pos(60.0, 35.0, 70.0)):
            with bd.BuildSketch() as sk:
                bd.RectangleRounded(96.0, 46.0, 5.0)
            bd.extrude(sk.sketch, amount=-25.0, mode=bd.Mode.SUBTRACT)
    step = _export(bp.part, tmp_path / "hsg_sq.step")
    res = pipeline.run(_part_input("OT05-HSG-SQ", step), str(tmp_path / "run_hsg_sq"))
    bad_wall = [c for c in res.inspection.characteristics if "End wall thickness Z" in c.description]
    assert bad_wall == [], bad_wall


def test_ot05_s_bend_web_not_misread_as_free_flange(tmp_path):
    """OT-05: middle web of an opposing S/Z bend is not a free flange with a non-existent outer edge."""
    t, ri, rm, W = 1.5, 2.25, 3.0, 50.0
    # 3-flange Z/S-bend (turns +1 then -1): middle 25 mm web connects opposite bends; neither end of it is free.
    # Start flange 40 mm along +X (centerline z=0), bend +90 toward +Z (center (40, +3)), web 25 mm along +Z
    # (z=3..28, center x=43), bend -90 toward +X (center (46, 28)), free flange 35 mm along +X (x=46..81, z=31).
    p0 = bd.Box(40.0, W, t, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.CENTER))
    b1_face = bd.Face(bd.Wire.make_polygon([(40.0, 0.0, -t / 2), (40.0, 0.0, t / 2),
                                            (40.0, W, t / 2), (40.0, W, -t / 2)], close=True))
    b1 = bd.revolve(b1_face, bd.Axis((40.0, 0.0, rm), (0.0, 1.0, 0.0)), -90.0)
    web = bd.Pos(rm, 0.0, 0.0) * bd.Pos(40.0, 0.0, rm) * bd.Box(
        t, W, 25.0, align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN))
    b2_face = bd.Face(bd.Wire.make_polygon([(43.0 - t / 2, 0.0, 28.0), (43.0 + t / 2, 0.0, 28.0),
                                            (43.0 + t / 2, W, 28.0), (43.0 - t / 2, W, 28.0)], close=True))
    b2 = bd.revolve(b2_face, bd.Axis((46.0, 0.0, 28.0), (0.0, 1.0, 0.0)), 90.0)
    p2 = bd.Pos(46.0, 0.0, 31.0) * bd.Box(35.0, W, t, align=(bd.Align.MIN, bd.Align.MIN, bd.Align.CENTER))
    shape = p0 + b1 + web + b2 + p2
    step = _export(shape, tmp_path / "sbend.step")
    res = pipeline.run(_part_input("OT05-SBEND", step), str(tmp_path / "run_sbend"))
    assert res.drawing.checks["all_characteristics_dimensioned"] is True, res.drawing.confidence.reasons
    bends = [f for f in res.geometry.features if f.kind == FeatureKind.bend]
    assert len(bends) == 2
    assert all("flange" in b.params for b in bends), bends


def test_ot05_shaft_chain_closure_drops_free_end_keeps_interior_lengths(tmp_path):
    """OT-05: closing a shaft length chain prefers a free end segment so interior steps stay dimensioned."""
    with bd.BuildPart() as bp:
        bd.Cylinder(20.0, 35.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
        with bd.Locations(bd.Pos(0.0, 0.0, 35.0)):
            bd.Cylinder(10.0, 25.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
        with bd.Locations(bd.Pos(0.0, 0.0, 60.0)):
            bd.Cylinder(17.5, 60.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
        with bd.Locations(bd.Pos(0.0, 0.0, 120.0)):
            bd.Cylinder(12.5, 30.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    step = _export(bp.part, tmp_path / "shf_chain.step")
    geo = analyze(step, str(tmp_path / "geo_chain"))
    plan = draft_plan(_part_input("OT05-SHF-CHAIN", step), geo, draft_routing(_part_input("OT05-SHF-CHAIN", step), geo, demo_shop()))
    descs = [c.description for c in plan.characteristics]
    assert any("length 60" in d for d in descs), descs
    assert any("length 25" in d for d in descs), descs


def test_ot06_linear_side_packs_shorter_chain_inside_enclosing_reference():
    """OT-06: shorter chain dims sit inside an enclosing rank=0 reference span without extension crossings."""
    from mfgr.drawing.layout import Layout, no_overlaps
    from mfgr.drawing.sheet import Sheet, Text, rect_inflate, seg_hits_rect, segments

    sheet = Sheet(420.0, 297.0, "A3")
    frame = (10.0, 10.0, 410.0, 287.0)
    tb = (300.0, 10.0, 410.0, 60.0)
    v = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
             bbox=(0.0, 0.0, 60.0, 40.0))
    v.scale = 2.0
    v.offset = (100.0, 100.0)
    lay = Layout(sheet, frame, [tb], {"C005": 1, "C006": 2})
    def _ch(cid: str, nom: float) -> Characteristic:
        return Characteristic(id=cid, description=cid, nominal=nom, plus=0.1, minus=0.1, unit="mm",
                              gauge="caliper", sampling=SamplingRule(kind="first_last"), operation_seq=10,
                              confidence=Confidence(score=0.9, ready=True))

    anns = [
        Ann("D6", "linear", "front", [[Val(29.7)]], orient="h", side="top",
            p1=(0.0, 40.0), p2=(29.7, 40.0), rank=0, ref=True),
        Ann("E13", "linear", "front", [[Val(14.4, chars=[_ch("C005", 14.4)])]], orient="h", side="top",
            p1=(15.3, 40.0), p2=(29.7, 40.0), rank=1),
        Ann("E14", "linear", "front", [[Val(15.3, chars=[_ch("C006", 15.3)])]], orient="h", side="top",
            p1=(0.0, 40.0), p2=(15.3, 40.0), rank=1),
    ]
    lay.linear_side(v, "top", anns)
    assert no_overlaps(sheet, tb) == []
    # Extension lines of E13/E14 at x=130.6 must end below D6's text box
    d6_texts = [t for t in sheet.texts() if t.s == "(29.7)"]
    assert len(d6_texts) == 1
    inner = rect_inflate(d6_texts[0].bbox(), -0.15)
    hits = [
        (getattr(p, "owner", ""), s)
        for p in sheet.prims
        if not isinstance(p, Text) and getattr(p, "owner", "") != "D6"
        for s in segments(p)
        if seg_hits_rect(*s, inner)
    ]
    assert hits == [], hits
