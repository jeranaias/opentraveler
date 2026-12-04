"""Regression tests for Family F3 machined plate & tubular link drawing fixes:

- `_features.py`: reject convex outer-contour polygon facets as false slot floors/walls
  and guard against physically impossible depression depths (> part span).
- `gdt.py`: route zero-zone / datum-less `true position` callouts to review notes
  instead of emitting valueless GD&T prose.
- `views.py`: suppress smooth planar-to-planar facet creases (< 15 deg dihedral)
  while preserving silhouettes, sharp corners, cylindrical outlines, and dropping
  redundant collinear hidden segments covered by merged visible outlines.
- `machined.py`: hermetic precision machined plate and tubular link A3 drawing
  engine with Revision Block, EST mass, non-`"None"` finish, synchronized FAI
  balloons, and clean `mfgr.drawing_lint` output.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from types import SimpleNamespace

from mfgr.drawing.gdt import Gdt
from mfgr.drawing.machined import (
    FaiCharacteristic,
    MachinedPlateSpec,
    MachinedTubeSpec,
    draft_machined_plate_drawing,
    draft_machined_tube_drawing,
    load_fai_csv,
)
from mfgr.drawing.views import project_view
from mfgr.drawing_lint import Severity, lint as lint_file
from mfgr.geometry import analyze
from mfgr.model import Characteristic, Confidence, FeatureKind, InspectionPlan, PartInput, SamplingRule


def _load_ocp(step_path: Path):
    from build123d import import_step

    shp = import_step(str(step_path))
    return shp.wrapped if hasattr(shp, "wrapped") else shp


def _build_polygonized_bellcrank_step(step_path: Path) -> None:
    """Build a synthetic 8 mm polygonized curved link (100+ planar outer facets,
    3 reamed Ø6 cylindrical bores, 0 slots) reproducing faceted STEP CAD geometry."""
    from build123d import Cylinder, Face, Location, Wire, export_step, extrude

    pts: list[tuple[float, float]] = []
    for deg in range(-90, 91, 5):
        a = math.radians(deg)
        pts.append((88.0 + 7.0 * math.cos(a), 7.0 * math.sin(a)))
    a_top = math.degrees(math.asin(7.0 / 9.0))
    for i in range(41):
        deg = a_top + (270.0 - a_top) * i / 40.0
        a = math.radians(deg)
        pts.append((9.0 * math.cos(a), 9.0 * math.sin(a)))
    hx, hy = 34.415, -8.232
    for i in range(25):
        deg = -115.0 + 115.0 * i / 24.0
        a = math.radians(deg)
        pts.append((hx + 6.0 * math.cos(a), hy + 6.0 * math.sin(a)))
    pts.append((hx + 6.0, -7.0))

    wire = Wire.make_polygon([(x, y, 0.0) for x, y in pts], close=True)
    plate = extrude(Face(wire), amount=8.0)
    for cx, cy in ((0.0, 0.0), (88.0, 0.0), (hx, hy)):
        plate = plate - Location((cx, cy, 4.0)) * Cylinder(radius=3.0, height=12.0)
    export_step(plate, str(step_path))


def _build_bare_tube_step(step_path: Path) -> None:
    """Build a synthetic 4130 hollow tube (OD 12 x ID 9.6 x L 118.94 mm)."""
    from build123d import Cylinder, Location, export_step

    tube = (
        Location((0.0, 0.0, 118.94 / 2.0)) * Cylinder(radius=6.0, height=118.94)
        - Location((0.0, 0.0, 118.94 / 2.0)) * Cylinder(radius=4.8, height=124.0)
    )
    export_step(tube, str(step_path))


def test_polygonized_curved_plate_emits_no_false_slots(tmp_path: Path):
    step = tmp_path / "bellcrank.step"
    _build_polygonized_bellcrank_step(step)
    geo = analyze(str(step), str(tmp_path))
    slots = [f for f in geo.features if f.kind == FeatureKind.slot]
    holes = [f for f in geo.features if f.kind == FeatureKind.through_hole]
    assert slots == [], f"false slot detected on faceted flat plate: {slots}"
    assert len(holes) == 3, f"expected 3 through holes, got {len(holes)}"


def test_smooth_facet_filter_suppresses_barcode_edges_and_covered_hidden(tmp_path: Path):
    step = tmp_path / "bellcrank.step"
    _build_polygonized_bellcrank_step(step)
    shape = _load_ocp(step)
    v_raw = project_view(shape, "front", (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), hidden=True, smooth_angle_deg=0.0)
    v_clean = project_view(shape, "front", (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), hidden=True, smooth_angle_deg=15.0)
    vert_raw = [
        pl for pl in v_raw.visible
        if len(pl) == 2 and abs(pl[0][0] - pl[1][0]) < 1e-2 and abs(pl[0][1] - pl[1][1]) > 7.5
    ]
    vert_clean = [
        pl for pl in v_clean.visible
        if len(pl) == 2 and abs(pl[0][0] - pl[1][0]) < 1e-2 and abs(pl[0][1] - pl[1][1]) > 7.5
    ]
    assert len(vert_raw) > 35, f"expected faceted raw front view to contain many barcode creases, got {len(vert_raw)}"
    assert len(vert_clean) <= 6, (
        f"smooth-edge suppression should eliminate internal barcode creases "
        f"(raw_vert={len(vert_raw)}, clean_vert={len(vert_clean)})"
    )
    vert_hidden = [
        pl for pl in v_clean.hidden
        if len(pl) == 2 and abs(pl[0][0] - pl[1][0]) < 1e-2 and abs(pl[0][1] - pl[1][1]) > 7.5
    ]
    assert len(vert_hidden) >= 6, f"bore hidden lines lost: {len(vert_hidden)}"
    horiz_hidden = [
        pl for pl in v_clean.hidden
        if len(pl) == 2 and abs(pl[0][1] - pl[1][1]) < 1e-2 and abs(pl[0][0] - pl[1][0]) > 1.0
    ]
    assert horiz_hidden == [], f"covered horizontal hidden segments leaked: {len(horiz_hidden)}"


def test_gdt_routes_valueless_true_position_to_review():
    c = Characteristic(
        id="C09",
        feature_id="F004",
        kind="position",
        description="Slot true position (compound axis)",
        nominal=0.0,
        plus=0.0,
        minus=0.0,
        unit="mm",
        datum_refs=[],
        gauge="CMM",
        sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=0.9, ready=True),
    )
    builder = SimpleNamespace(anns=[])
    gdt = Gdt(builder, None, [c], [])
    gdt._positions()
    assert "C09" in builder.review_text, "valueless true position without datums must be routed to review_text"
    assert "TRUE POSITION" not in builder.review_text["C09"].upper()
    assert not gdt.placed, "no FCF frame should be placed for a zero-zone datumless callout"


def test_load_fai_csv_roundtrip(tmp_path: Path):
    csv_path = tmp_path / "sample_FAI.csv"
    csv_path.write_text(
        "char,characteristic,nominal,plus,minus,unit,method,critical\n"
        "C01,Overall length,104.0,0.2,0.2,mm,Vernier caliper,N\n"
        "C04,Pin centres A-K,88.00,0.05,0.05,mm,CMM / pin gauge,Y\n",
        encoding="utf-8",
    )
    rows = load_fai_csv(csv_path)
    assert len(rows) == 2
    assert rows[0].char_id == "C01" and rows[0].balloon == 1 and rows[0].nominal == 104.0 and rows[0].critical is False
    assert rows[1].char_id == "C04" and rows[1].balloon == 4 and rows[1].plus == 0.05 and rows[1].critical is True


def test_draft_machined_plate_drawing_outputs_clean_a3(tmp_path: Path):
    step = tmp_path / "plate.step"
    _build_polygonized_bellcrank_step(step)
    geo = analyze(str(step), str(tmp_path))
    part = PartInput(
        part_number="TST-PLT-201",
        revision="B",
        description="Brace bellcrank (upper link + horn), 7075-T651 8 mm",
        material="7075-T651 aluminium plate 8 mm",
        finish="ANODISE PER GEAR DESIGN SPEC; MASK Ø6 H7 BORES OR REAM AFTER ANODISE",
        step_path=str(step),
        process_family="machined",
        mass_kg=0.034,
        project="DEMO-AIRFRAME",
        variant="CNC Machined",
    )
    plan = InspectionPlan(part_number=part.part_number, revision=part.revision, characteristics=[])
    fai_chars = [
        FaiCharacteristic(f"C0{i}", i, f"Char {i}", 1.0, 0.1, 0.1, "mm", "CMM", i in (4, 5, 7))
        for i in range(1, 9)
    ]
    spec = MachinedPlateSpec(
        sheet_size="A3",
        scale=2.0,
        iso_scale=1.0,
        primary_datum="A",
        pivot_datum="B",
        pivot_origin=(0.0, 0.0),
        hole_callout="3X Ø6.0 H7 (+0.012 / -0.000)\nREAM THRU",
        hole_callout_target=(88.0, 0.0),
        hole_callout_radius=3.0,
        hole_callout_fai=[7],
        hole_labels={"A": (0.0, 0.0), "K": (88.0, 0.0), "H": (34.415, -8.232)},
        pin_spans=[
            {
                "p1": (0.0, 0.0),
                "p2": (88.0, 0.0),
                "label": "88.00 ±0.05",
                "mode": "horizontal",
                "side": "top",
                "offset_mm": 12.0,
                "gap1": 7.5,
                "gap2": 7.5,
                "balloon_side": "right",
                "fai": [4],
            },
            {
                "p1": (0.0, 0.0),
                "p2": (34.415, -8.232),
                "label": "35.39 ±0.05",
                "mode": "aligned",
                "offset_mm": 26.5,
                "side_sign": -1.0,
                "gap1": 8.0,
                "gap2": 7.0,
                "fai": [5],
            },
        ],
        angle_dims=[
            {
                "center": (0.0, 0.0),
                "a0_deg": -13.45,
                "a1_deg": 0.0,
                "radius_model": 47.0,
                "start_ext_m": (41.0, 44.0),
                "label": "13.45° ±0.2°",
                "fai": [6],
            }
        ],
        overall_x=("104.0 ±0.2", [1]),
        overall_y=("23.2 ±0.2", [2]),
        thickness_z=("8.0 ±0.2", [3]),
        boss_radii=[
            {"center": (0.0, 0.0), "radius": 9.0, "angle_deg": 55.0, "leader_mm": 12.0, "label": "R9"},
            {"center": (88.0, 0.0), "radius": 7.0, "angle_deg": -70.0, "leader_mm": 12.0, "label": "R7"},
            {"center": (34.415, -8.232), "radius": 6.0, "angle_deg": -75.0, "leader_mm": 11.0, "label": "R6"},
        ],
        arm_width={"x_model": 88.0, "y1": -7.0, "y2": 7.0, "label": "14"},
        profile_fcf={
            "tol": "0.2",
            "datums": ["A", "B"],
            "target_model": (74.0, -7.0),
            "dx_mm": 6.0,
            "dy_mm": -20.0,
            "all_around": True,
        },
        revisions=[
            {"rev": "B", "zone": "ALL", "description": "Updated A-K to 88.00 mm", "date": "2026-12-03", "appr": ""}
        ],
        notes=[
            ("OWNER: Example Manufacturing. QTY 2 PER AIRCRAFT.", []),
            ("CALCULATED MASS: 34.1 ± 3.4 g ESTIMATE (0.034 kg EST).", [8]),
            ("CIRCLED NUMBERS (1-8) DENOTE FAI CHARACTERISTICS C01-C08.", []),
        ],
        drawn_by="Example Manufacturing",
        date="2026-12-03",
        mass_text="0.034 kg EST",
        fai_chars=fai_chars,
    )
    dwg = draft_machined_plate_drawing(part, str(step), geo, plan, str(tmp_path), spec)
    assert Path(dwg.pdf_path).is_file() and Path(dwg.svg_path).is_file() and Path(dwg.dxf_path).is_file()
    svg_text = Path(dwg.svg_path).read_text(encoding="utf-8")
    assert 'width="420.0mm"' in svg_text and 'height="297.0mm"' in svg_text
    assert "0.034 kg EST" in svg_text
    assert "REVISIONS" in svg_text
    assert "ANODISE PER GEAR DESIGN SPEC" in svg_text and ">None<" not in svg_text
    assert "3X Ø6.0 H7" in svg_text
    assert len(re.findall(r'data-balloon="', svg_text)) == 8
    viols = lint_file(dwg.svg_path, meta=part, drawing=dwg, geometry=geo)
    bad = [v for v in viols if v.severity in (Severity.critical, Severity.major)]
    assert bad == [], f"unexpected critical/major lint findings: {bad}"


def test_draft_machined_tube_drawing_outputs_clean_a3(tmp_path: Path):
    step = tmp_path / "tube.step"
    _build_bare_tube_step(step)
    geo = analyze(str(step), str(tmp_path))
    part = PartInput(
        part_number="TST-TUB-202",
        revision="B.1",
        description="Brace lower link, 4130 tube 12 x 1.2",
        material="4130 steel tube 12 x 1.2 mm with end fittings",
        finish="ZINC PLATE / PRIMER PER GEAR SPEC; MASK BORES",
        step_path=str(step),
        process_family="machined",
        mass_kg=0.038,
        project="DEMO-AIRFRAME-1",
        variant="Tubular Weldment",
    )
    plan = InspectionPlan(part_number=part.part_number, revision=part.revision, characteristics=[])
    fai_chars = [
        FaiCharacteristic(f"C0{i}", i, f"Char {i}", 1.0, 0.1, 0.1, "mm", "CMM", i in (4, 5))
        for i in range(1, 7)
    ]
    spec = MachinedTubeSpec(
        sheet_size="A3",
        scale=2.0,
        iso_scale=0.5,
        detail_scale=5.0,
        od_label="Ø12.0 ±0.2",
        od_fai=[2, 3],
        id_label="Ø9.6 THRU",
        id_fai=[],
        wall_label="1.2 NOM WALL",
        length_label="118.94 ±0.05",
        length_fai=[4],
        revisions=[
            {"rev": "B.1", "zone": "ALL", "description": "Updated l2 = 118.94 mm", "date": "2026-12-03", "appr": ""}
        ],
        notes=[
            ("OWNER: Example Manufacturing. QTY 2 PER AIRCRAFT.", []),
            ("UPSTREAM CAD HOLD: REV B.1 STEP MODELS BARE TUBE ONLY.", []),
            ("END BORES: 2X Ø6.0 H7 (+0.012 / -0.000) REAM IN FIXTURE.", [5]),
            ("FAI LENGTH HOLD: RECONCILE DIM 1 & 4 AT REV B.1.", [1]),
            ("CALCULATED MASS: 38.0 ± 3.8 g ESTIMATE (0.038 kg EST).", [6]),
            ("CIRCLED NUMBERS (1-6) DENOTE FAI CHARACTERISTICS C01-C06.", []),
        ],
        drawn_by="Example Manufacturing",
        date="2026-12-03",
        mass_text="0.038 kg EST",
        fai_chars=fai_chars,
    )
    dwg = draft_machined_tube_drawing(part, str(step), geo, plan, str(tmp_path), spec)
    assert Path(dwg.pdf_path).is_file() and Path(dwg.svg_path).is_file() and Path(dwg.dxf_path).is_file()
    svg_text = Path(dwg.svg_path).read_text(encoding="utf-8")
    assert 'width="420.0mm"' in svg_text and 'height="297.0mm"' in svg_text
    assert "Tubular Weldment" in svg_text
    assert "0.038 kg EST" in svg_text
    assert "SECTION A-A" in svg_text and "DETAIL B" in svg_text
    assert ">None<" not in svg_text
    viols = lint_file(dwg.svg_path, meta=part, drawing=dwg, geometry=geo)
    bad = [v for v in viols if v.severity in (Severity.critical, Severity.major)]
    assert bad == [], f"unexpected critical/major lint findings: {bad}"
