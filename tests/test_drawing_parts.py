"""Drawing module tests: parts built with build123d, hand-made geometry and plan
fixtures (no dependency on the geometry/inspection modules)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from mfgr.model import (BBox, Characteristic, Confidence, Feature, FeatureKind, InspectionPlan, PartGeometry,
                        PartInput, SamplingRule, StockKind, Vec3)

OUT = Path(__file__).resolve().parents[1] / "out" / "drawing"


def out_dir(name: str) -> str:
    d = OUT / name
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def V(x, y, z):
    return Vec3(x=x, y=y, z=z)


def geo_for(part, step: str, features, **kw) -> PartGeometry:
    bb = part.bounding_box()
    return PartGeometry(source_file=step, bbox=BBox(min=V(bb.min.X, bb.min.Y, bb.min.Z), max=V(bb.max.X, bb.max.Y, bb.max.Z)),
                        volume_mm3=part.volume, surface_area_mm2=part.area, face_count=len(part.faces()),
                        is_rotational=kw.get("rot", False), is_sheet_metal=kw.get("sheet", False),
                        sheet_thickness_mm=kw.get("t"), stock=kw.get("stock", StockKind.plate),
                        stock_size_mm=(bb.size.X, bb.size.Y, bb.size.Z), removed_volume_mm3=0.0, features=features)


def ch(cid, desc, nominal, tol=None, fid=None, unit="mm", gauge="caliper"):
    from mfgr.drawing.fmt import general_tol

    g = general_tol(nominal, unit)
    p = m = tol if tol is not None else (g if g is not None else 1.0)
    return Characteristic(id=cid, feature_id=fid, description=desc, nominal=nominal, plus=p, minus=m, unit=unit,
                          gauge=gauge, sampling=SamplingRule(kind="first_last"),
                          confidence=Confidence(score=0.9, ready=True))


def hole(fid, kind, x, y, z, d, axis=(0, 0, -1), **params):
    return Feature(id=fid, kind=kind, axis=V(*axis), location=V(x, y, z), params={"diameter": d, **params})


# ---------------- parts ----------------

def make_plate(tmp: str):
    from build123d import Align, Box, Cylinder, Pos, export_step

    MIN, C = Align.MIN, Align.CENTER
    p = Box(120, 80, 12, align=(MIN, MIN, MIN))
    feats = []
    n = 0
    for x, y in ((10, 10), (110, 10), (10, 70), (110, 70)):
        p -= Pos(x, y, 12) * Cylinder(3.3, 12, align=(C, C, Align.MAX))
        n += 1
        feats.append(hole(f"F00{n}", FeatureKind.through_hole, x, y, 12, 6.6, depth=12))
    for i, (x, y) in enumerate(((25, 40), (95, 40))):
        p -= Pos(x, y, 12) * Cylinder(3.3, 12, align=(C, C, Align.MAX))
        p -= Pos(x, y, 12) * Cylinder(5.5, 6.4, align=(C, C, Align.MAX))
        feats.append(hole(f"F02{i}", FeatureKind.counterbore, x, y, 12, 6.6, cbore_diameter=11, cbore_depth=6.4))
    p -= Pos(60, 65, 12) * Cylinder(2.5, 8, align=(C, C, Align.MAX))
    feats.append(hole("F030", FeatureKind.blind_hole, 60, 65, 12, 5.0, depth=8))
    p -= Pos(60, 40, 12) * Box(40, 20, 5, align=(C, C, Align.MAX))
    feats.append(Feature(id="F010", kind=FeatureKind.pocket, axis=V(0, 0, -1), location=V(60, 40, 12),
                         params={"length": 40, "width": 20, "depth": 5}))
    step = os.path.join(tmp, "plate.step")
    export_step(p, step)
    geo = geo_for(p, step, feats)
    chars = [
        ch("C001", "Overall length 120.00", 120),
        ch("C002", "Overall width 80.00", 80),
        ch("C003", "Thickness 12.00", 12),
        ch("C004", "Hole dia 6.60 (4X)", 6.6, tol=0.1, fid="F001", gauge="pin gauge"),
        ch("C005", "Pocket depth 5.00", 5, fid="F010", gauge="depth micrometer"),
        ch("C006", "Pocket length 40.00", 40, fid="F010"),
        ch("C007", "Pocket width 20.00", 20, fid="F010"),
        ch("C008", "Counterbore dia 11.00", 11, fid="F020"),
        ch("C009", "Counterbore depth 6.40", 6.4, fid="F020"),
        ch("C010", "Blind hole depth 8.00", 8, fid="F030"),
        ch("C011", "Hole position X 10.00", 10, fid="F001"),
        ch("C012", "Flatness 0.05", 0.05, tol=0.0, gauge="CMM"),
    ]
    part = PartInput(part_number="PLT-1001", revision="A", description="Mounting plate", material="6061-T6",
                     step_path=step)
    return part, step, geo, InspectionPlan(part_number="PLT-1001", revision="A", characteristics=chars)


def make_shaft(tmp: str):
    from build123d import Align, Cylinder, Pos, export_step

    C, MIN = Align.CENTER, Align.MIN
    s = Cylinder(10, 30, align=(C, C, MIN))
    s += Pos(0, 0, 30) * Cylinder(15, 40, align=(C, C, MIN))
    s += Pos(0, 0, 70) * Cylinder(8, 25, align=(C, C, MIN))
    s -= Pos(0, 0, 95) * Cylinder(3, 15, align=(C, C, Align.MAX))
    feats = [
        Feature(id="F001", kind=FeatureKind.turned_diameter, axis=V(0, 0, 1), location=V(0, 0, 15),
                params={"diameter": 20, "length": 30}),
        Feature(id="F002", kind=FeatureKind.turned_diameter, axis=V(0, 0, 1), location=V(0, 0, 50),
                params={"diameter": 30, "length": 40}),
        Feature(id="F003", kind=FeatureKind.turned_diameter, axis=V(0, 0, 1), location=V(0, 0, 82.5),
                params={"diameter": 16, "length": 25}),
        hole("F004", FeatureKind.blind_hole, 0, 0, 95, 6.0, depth=15),
    ]
    step = os.path.join(tmp, "shaft.step")
    export_step(s, step)
    geo = geo_for(s, step, feats, rot=True, stock=StockKind.bar_round)
    chars = [
        ch("C001", "Dia 20.00", 20, tol=0.02, fid="F001", gauge="micrometer"),
        ch("C002", "Dia 30.00", 30, fid="F002"),
        ch("C003", "Dia 16.00", 16, tol=0.01, fid="F003", gauge="micrometer"),
        ch("C004", "Overall length 95.00", 95),
        ch("C005", "Shoulder length 40.00", 40, fid="F002"),
        ch("C006", "Bore dia 6.00", 6, fid="F004"),
        ch("C007", "Bore depth 15.00", 15, fid="F004"),
    ]
    part = PartInput(part_number="SHF-2002", revision="B", description="Stepped shaft", material="4140 HT",
                     step_path=step)
    return part, step, geo, InspectionPlan(part_number="SHF-2002", revision="B", characteristics=chars)


def make_bracket(tmp: str):
    from build123d import Align, Box, Cylinder, GeomType, Pos, Rot, export_step, fillet

    MIN, C = Align.MIN, Align.CENTER
    b = Box(60, 40, 2, align=(MIN, MIN, MIN)) + Box(2, 40, 50, align=(MIN, MIN, MIN))

    def edge_at(part, x, z):
        return [e for e in part.edges() if e.geom_type == GeomType.LINE and abs(e.center().X - x) < 1e-6
                and abs(e.center().Z - z) < 1e-6]

    b = fillet(edge_at(b, 2, 2), 2)
    b = fillet(edge_at(b, 0, 0), 4)
    for y in (10, 30):
        b -= Pos(40, y, 2) * Cylinder(2.5, 2, align=(C, C, Align.MAX))
    b -= Pos(2, 20, 35) * Rot(0, 90, 0) * Cylinder(3, 2, align=(C, C, Align.MAX))
    feats = [
        Feature(id="F001", kind=FeatureKind.bend, axis=V(0, 1, 0), location=V(2.6, 20, 2.6),
                params={"angle": 90, "radius": 2}),
        hole("F002", FeatureKind.through_hole, 40, 10, 2, 5.0, depth=2),
        hole("F003", FeatureKind.through_hole, 40, 30, 2, 5.0, depth=2),
        hole("F004", FeatureKind.through_hole, 2, 20, 35, 6.0, axis=(-1, 0, 0), depth=2),
    ]
    step = os.path.join(tmp, "bracket.step")
    export_step(b, step)
    geo = geo_for(b, step, feats, sheet=True, t=2.0, stock=StockKind.sheet)
    chars = [
        ch("C001", "Flange length 60.00", 60),
        ch("C002", "Flange height 50.00", 50),
        ch("C003", "Width 40.00", 40),
        ch("C004", "Bend angle 90", 90, tol=1.0, fid="F001", unit="deg", gauge="protractor"),
        ch("C005", "Material thickness 2.00", 2.0),
        ch("C006", "Hole dia 5.00 (2X)", 5.0, fid="F002", gauge="pin gauge"),
        ch("C007", "Hole dia 6.00", 6.0, fid="F004", gauge="pin gauge"),
    ]
    part = PartInput(part_number="BRK-3003", revision="A", description="Angle bracket", material="5052-H32 2.0",
                     step_path=step)
    return part, step, geo, InspectionPlan(part_number="BRK-3003", revision="A", characteristics=chars)


# ---------------- helpers ----------------

def check_outputs(dwg):
    import ezdxf

    for p in (dwg.svg_path, dwg.pdf_path, dwg.dxf_path):
        assert os.path.getsize(p) > 1000, p
    doc = ezdxf.readfile(dwg.dxf_path)
    layers = {l.dxf.name for l in doc.layers}
    assert {"VISIBLE", "HIDDEN", "DIMS", "TEXT"} <= layers
    msp = doc.modelspace()
    assert len(msp.query("LINE")) + len(msp.query("LWPOLYLINE")) > 20
    data = Path(dwg.pdf_path).read_bytes()
    assert data.startswith(b"%PDF")
    assert len(re.findall(rb"/Type\s*/Page\b", data)) == 1
    svg = Path(dwg.svg_path).read_text(encoding="utf-8")
    assert svg.startswith("<svg") and svg.rstrip().endswith("</svg>")


def assert_ready(dwg, plan):
    assert dwg.checks["all_characteristics_dimensioned"], dwg.confidence.reasons
    assert dwg.checks["no_overlaps"], dwg.confidence.reasons
    assert dwg.checks["fits_sheet"], dwg.confidence.reasons
    assert dwg.checks["views_present"], dwg.confidence.reasons
    assert all(dwg.checks.values()), (dwg.checks, dwg.confidence.reasons)
    assert dwg.confidence.ready, dwg.confidence.reasons
    by_c = {d.characteristic_id: d for d in dwg.dimensions if d.characteristic_id}
    for c in plan.characteristics:
        assert c.id in by_c, c.id
    # every characteristic has a balloon; numbers run 1..N with no gaps, one per dimension
    nums = sorted({d.balloon for d in by_c.values()})
    assert nums == list(range(1, len(nums) + 1))
    assert_one_balloon_per_dimension(dwg)
    svg = Path(dwg.svg_path).read_text(encoding="utf-8")
    for c in plan.characteristics:
        assert re.search(r'data-characteristic-id="[^"]*\b' + c.id + r'\b', svg), c.id


def assert_one_balloon_per_dimension(dwg):
    """Every characteristic has its own number; the characteristics of one plain
    dimension are numbered consecutively, so they read as one range balloon."""
    by_text: dict[tuple[str, str], list[int]] = {}
    for d in dwg.dimensions:
        if d.characteristic_id and d.balloon:
            by_text.setdefault((d.view, d.text), []).append(d.balloon)
    seen = [d.balloon for d in dwg.dimensions if d.characteristic_id and d.balloon]
    assert len(seen) == len(set(seen)), "a balloon number is shared by two characteristics"
    for k, nums in by_text.items():
        if not any(ch in k[1] for ch in " X"):
            assert sorted(nums) == list(range(min(nums), max(nums) + 1)), (k, nums)


def texts(dwg):
    return [d.text for d in dwg.dimensions]


# ---------------- tests ----------------

def test_plate(tmp_path):
    from mfgr.drawing import draft_drawing

    part, step, geo, plan = make_plate(str(tmp_path))
    dwg = draft_drawing(part, step, geo, plan, out_dir("plate"))
    check_outputs(dwg)
    assert dwg.views == ["front", "top", "right", "iso"]
    assert_ready(dwg, plan)
    t = texts(dwg)
    assert "4X Ø6.6 ±0.1 THRU" in t
    # a size no plan row inspects prints as a reference: the counterbores' Ø6.6 (C004 is
    # the 4X through holes' row), the blind hole's Ø5 (only its depth C010 is a row)
    assert "2X (Ø6.6) THRU ⌴ Ø11 ↧6.4" in t
    assert "(Ø5) ↧8" in t
    assert "40 X 20 POCKET ↧5" in t
    for s in ("120", "80", "12"):
        assert s in t
    # ordinate positions from the datum corner (5 unique x, 4 unique y, plus the zeros):
    # X 10 is C011's row; the plan has no row for the others, so they are references
    assert "10" in t
    for s in ("25", "60", "95", "110", "10", "40", "65", "70"):
        assert f"({s})" in t, s
    assert t.count("0") == 2
    # no size is dimensioned twice
    by_c = [d.characteristic_id for d in dwg.dimensions if d.characteristic_id]
    assert len(by_c) == len(set(by_c)) == len(plan.characteristics)
    assert len(dwg.dimensions) == 22


def test_shaft(tmp_path):
    from mfgr.drawing import draft_drawing

    part, step, geo, plan = make_shaft(str(tmp_path))
    dwg = draft_drawing(part, step, geo, plan, out_dir("shaft"))
    check_outputs(dwg)
    assert_ready(dwg, plan)
    t = texts(dwg)
    assert "Ø20 ±0.02" in t and "Ø30" in t and "Ø16 ±0.01" in t
    assert "95" in t and "40" in t
    # the plan inspects the overall 95 and the shoulder 40 only: the 30 link prints as a
    # reference and the 25 link is left off (the chain plus overall would over-dimension)
    assert "(30)" in t and "30" not in t
    assert "25" not in t and "(25)" not in t
    assert "Ø6 ↧15" in t


def test_bracket(tmp_path):
    from mfgr.drawing import draft_drawing

    part, step, geo, plan = make_bracket(str(tmp_path))
    dwg = draft_drawing(part, step, geo, plan, out_dir("bracket"))
    check_outputs(dwg)
    assert_ready(dwg, plan)
    t = texts(dwg)
    assert "90° BEND R2" in t  # the general block covers formed angles ±1°
    assert "2X Ø5 THRU" in t and "Ø6 THRU" in t
    assert "60" in t and "50" in t and "40" in t
    # the sheet thickness the plan checks is a dimension on a view (INS-08: never a note);
    # a note only when no plan row asks for it
    thk = [c for c in plan.characteristics if "thickness" in c.description.lower() and c.feature_id is None]
    if thk:
        d = next(d for d in dwg.dimensions if d.characteristic_id == thk[0].id)
        assert d.view != "notes" and d.text.startswith("2"), d
    else:
        assert "MATERIAL THICKNESS 2" in t


def test_unmatched_characteristic_blocks_ready(tmp_path):
    from mfgr.drawing import draft_drawing

    part, step, geo, plan = make_plate(str(tmp_path))
    plan.characteristics.append(ch("C013", "Mystery length 33.30", 33.3))
    dwg = draft_drawing(part, step, geo, plan, str(tmp_path / "out"))
    assert not dwg.checks["all_characteristics_dimensioned"]
    assert not dwg.confidence.ready
    assert any("C013" in r for r in dwg.confidence.reasons)
    # it is still shown (as a ballooned note) so the reviewer sees it
    assert any(d.characteristic_id == "C013" and d.balloon for d in dwg.dimensions)


def test_feature_missing_from_geometry_blocks_ready(tmp_path):
    from mfgr.drawing import draft_drawing

    part, step, geo, plan = make_plate(str(tmp_path))
    geo.features[0].location = V(30, 30, 12)  # no hole there
    dwg = draft_drawing(part, step, geo, plan, str(tmp_path / "out"))
    assert not dwg.checks["geometry_matches_features"]
    assert not dwg.confidence.ready
    assert any("F001" in r and "not found" in r for r in dwg.confidence.reasons)


def test_views_are_third_angle(tmp_path):
    """Top view shows the blind hole as a visible circle; front view only as hidden lines."""
    from mfgr.drawing.annotate import choose_orientation
    from mfgr.drawing.draft import _load_shape, _views
    from mfgr.drawing.views import find_circle

    part, step, geo, plan = make_plate(str(tmp_path))
    views = _views(_load_shape(step), choose_orientation(geo))
    top = views["top"]
    cx, cy = top.project((60, 65, 12))
    c = find_circle(top, cx, cy, 2.5)
    assert c is not None and c.visible
    assert not any(c.r == pytest.approx(2.5) for c in views["front"].circles)
    assert views["front"].hidden  # holes/pocket show as hidden lines
    # top view sits above the front view: both share x = world X
    assert top.project((120, 0, 0))[0] - top.project((0, 0, 0))[0] == pytest.approx(120)
    assert views["front"].project((0, 0, 12))[1] - views["front"].project((0, 0, 0))[1] == pytest.approx(12)
