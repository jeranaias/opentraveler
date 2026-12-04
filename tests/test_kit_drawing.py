"""Regression tests for multi-body disconnected kit drawings, ASME Y14.100/Y14.2M
title/revision blocks, vector GD&T symbols, and PDF metadata."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mfgr.drawing.kit import is_disconnected_kit
from mfgr.drawing.sheet import SYMBOLS, symbol_strokes
from mfgr.drawing_lint import Severity, lint as lint_file
from mfgr.model import BBox, Member, PartGeometry, PartInput, PrintSpec, StockKind, TitleBlockOptions, Vec3
from mfgr.pipeline import load_shop, run as run_pipeline


def _mk_bbox(x0, y0, z0, x1, y1, z1) -> BBox:
    return BBox(min=Vec3(x=x0, y=y0, z=z0), max=Vec3(x=x1, y=y1, z=z1))


def test_is_disconnected_kit_detection():
    # Three spatially separated pieces along -Y (disconnected kit)
    members = [
        Member(index=0, kind="other", bbox=_mk_bbox(0, -471.5, -7, 33, -451.0, 2), volume_mm3=3100, thickness_mm=9.0),
        Member(index=1, kind="other", bbox=_mk_bbox(10, -771.5, -5, 33, -763.5, 1.5), volume_mm3=580, thickness_mm=6.5),
        Member(index=2, kind="other", bbox=_mk_bbox(20, -1100.0, -3, 33, -1048.5, 1), volume_mm3=1080, thickness_mm=4.0),
    ]
    geo_kit = PartGeometry(
        source_file="kit.step",
        bbox=_mk_bbox(0, -1100.0, -7, 33, -451.0, 2),
        volume_mm3=4760.0,
        surface_area_mm2=2500.0,
        face_count=15,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_rect,
        stock_size_mm=(33.0, 649.0, 9.0),
        removed_volume_mm3=0.0,
        features=[],
        bodies=3,
        members=members,
    )
    assert is_disconnected_kit(geo_kit) is True

    # Single solid is NOT a kit
    geo_single = geo_kit.model_copy(update={"bodies": 1, "members": [members[0]]})
    assert is_disconnected_kit(geo_single) is False

    # Touching stacked sandwich panel (3 touching Z layers) is NOT a disconnected kit
    stack = [
        Member(index=0, kind="plate", bbox=_mk_bbox(0, 0, 0.0, 200, 100, 0.5), volume_mm3=10000, thickness_mm=0.5),
        Member(index=1, kind="plate", bbox=_mk_bbox(0, 0, 0.5, 200, 100, 4.5), volume_mm3=80000, thickness_mm=4.0),
        Member(index=2, kind="plate", bbox=_mk_bbox(0, 0, 4.5, 200, 100, 5.0), volume_mm3=10000, thickness_mm=0.5),
    ]
    geo_stack = geo_kit.model_copy(update={"bbox": _mk_bbox(0, 0, 0, 200, 100, 5), "bodies": 3, "members": stack})
    assert is_disconnected_kit(geo_stack) is False


def test_straightness_and_angularity_symbol_strokes():
    assert "⎯" in SYMBOLS and SYMBOLS["⎯"] == "straightness"
    assert "∠" in SYMBOLS and SYMBOLS["∠"] == "angularity"
    for sym in ("⎯", "∠", "⏥", "⌓", "⊥", "∥"):
        strokes = symbol_strokes(SYMBOLS[sym], 3.5)
        assert strokes, f"expected vector strokes for {sym}"


def _build_synthetic_wedge_kit(step_path: Path, sign: float) -> None:
    """Build a synthetic 3-piece tapered airfoil-wedge STEP on LH (sign=-1) or RH (sign=+1)."""
    from build123d import Compound, Face, Line, Wire, export_step, loft

    def _wedge_piece(y_inb: float, y_out: float, x_te_inb: float, c_inb: float, h_inb: float,
                     x_te_out: float, c_out: float, h_out: float):
        # Cross-section in XZ at y_inb and y_out: flat fwd face, sharp TE apex at x_te
        def _sec(y_val: float, x_te: float, chord: float, h: float):
            x_fwd = x_te - chord
            z_top = 0.25 * h
            z_bot = -0.75 * h
            p1 = (x_fwd, y_val, z_top)
            p2 = (x_fwd, y_val, z_bot)
            p3 = (x_te, y_val, 0.0)
            w = Wire([Line(p1, p2), Line(p2, p3), Line(p3, p1)])
            return Face(w)

        return loft([_sec(y_inb, x_te_inb, c_inb, h_inb), _sec(y_out, x_te_out, c_out, h_out)])

    sols = [
        _wedge_piece(sign * 451.0, sign * 471.5, 2380.0, 33.3, 9.5, 2378.3, 32.6, 9.3),
        _wedge_piece(sign * 763.5, sign * 771.5, 2354.5, 22.7, 6.5, 2353.8, 22.4, 6.4),
        _wedge_piece(sign * 1048.5, sign * 1100.0, 2331.2, 13.0, 3.7, 2327.0, 11.25, 3.2),
    ]
    export_step(Compound(children=sols), str(step_path))


@pytest.mark.parametrize("side,sign,expect_tag,expect_sta,forbid_sta", [
    ("LH", -1.0, "LH (-Y)", "-451.0", "+451.0"),
    ("RH", 1.0, "RH (+Y)", "+451.0", "-451.0"),
])
def test_kit_drawing_pipeline_lh_and_rh_zero_lint(tmp_path: Path, side: str, sign: float,
                                                  expect_tag: str, expect_sta: str, forbid_sta: str):
    step_path = tmp_path / f"wedge_{side.lower()}.step"
    _build_synthetic_wedge_kit(step_path, sign)
    out_dir = tmp_path / f"out_{side.lower()}"

    part = PartInput(
        part_number=f"TEST-KIT-{side}",
        revision="B",
        description=f"TE wedge outer {side}",
        material="PETG (FDM)",
        finish="AS PRINTED",
        step_path=str(step_path),
        process_family="printed",
        mass_kg=0.0062,
        project="Test training target",
        variant="Flat-cut",  # stale variant must normalize to FDM Printed for printed family
        print_spec=PrintSpec(
            process="FDM", material="PETG", nozzle_mm=0.4, layer_mm=0.20,
            walls=3, top_layers=4, bottom_layers=4, infill_pct=25.0,
            infill_pattern="gyroid", orientation="+z", supports="none",
        ),
        notes=[
            "FDM PRINT: DRY PETG 4 H @ 60 C (ESTIMATE); 0.4 MM NOZZLE, 0.20 MM LAYERS.",
            "DESIGN MASS: 0.0062 kg (6.2 g ±10% ESTIMATE).",
        ],
    )
    shop = load_shop().model_copy(update={
        "title_block": TitleBlockOptions(
            owner="Example Manufacturing",
            show_project=True,
            show_mass=True,
            show_variant=True,
            pdf_author="Example Manufacturing",
            pdf_creator="Example Manufacturing",
            pdf_producer="Example Manufacturing",
        )
    })

    draft = run_pipeline(part, out_dir, shop=shop)
    dwg = draft.drawing
    assert dwg.sheet == "A2"
    assert dwg.checks["outputs_valid"] is True
    assert Path(dwg.svg_path).is_file()
    assert Path(dwg.pdf_path).is_file()
    assert Path(dwg.dxf_path).is_file()

    svg_txt = Path(dwg.svg_path).read_text(encoding="utf-8")
    assert expect_tag in svg_txt
    assert expect_sta in svg_txt
    assert forbid_sta not in svg_txt
    assert "CHECK PRINT" in svg_txt
    assert "FDM Printed" in svg_txt
    assert "…" not in svg_txt  # zero ellipsis clipping
    # ASME Y14.3 / Y14.41 / Y14.5 & SI formatting invariants (Checker Round 1 regressions)
    assert "END VIEW  (SCALE" in svg_txt
    assert "ITEM -03 SECTION" not in svg_txt
    assert "UNTOLERANCED 3D CAD MODEL GEOMETRY IS BASIC PER ASME Y14.41-2019." in svg_txt
    assert "UPPER AIRFOIL" in svg_txt
    assert "LOWER AIRFOIL" in svg_txt
    assert "LOFTED FACES (TYP)" not in svg_txt
    assert "PRINT 0.4-0.6 mm TIP" in svg_txt
    assert "60 °C" in svg_txt
    assert "60 C" not in svg_txt

    # Strict ASME Y14.2M font floor (>= 2.50 mm everywhere in SVG)
    sizes = [float(m) for m in re.findall(r'font-size="([0-9.]+)"', svg_txt)]
    assert sizes and min(sizes) >= 2.50

    # PDF metadata must contain explicit Subject (never 'unspecified')
    raw_pdf = Path(dwg.pdf_path).read_bytes()
    assert b"/Subject" in raw_pdf
    assert b"unspecified" not in raw_pdf.lower()
    assert b"Example Manufacturing" in raw_pdf

    # Full OpenTraveler linter: 0 Critical, 0 Major!
    viols = lint_file(dwg.svg_path, plan=draft.inspection, meta=part, drawing=dwg, geometry=draft.geometry)
    serious = [v for v in viols if v.severity in (Severity.critical, Severity.major)]
    assert serious == [], f"Unexpected serious lint findings for {side}: {serious}"


def test_z_stacked_routed_composite_shelf_kit_zero_lint_and_no_fdm_boilerplate(tmp_path: Path):
    """Z-stacked 2-piece tapered CNC-routed sandwich shelves must detect Z separation axis,
    place narrow aft (17.69) strictly on the narrow right edge (never on the 26.28 left edge),
    omit illegal FOS centerplane Datum C on curved/tapered flanks ([⌓|0.40|A|B]), label schedule
    columns CHORD (X) x WIDTH (Y) x THK (Z), consolidate DXF master into Note 4 (no contradictory
    OUTLINE DIMENSIONS ARE REFERENCE), preserve SI g/m², and suppress FDM boilerplate."""
    from build123d import Compound, Face, Line, Wire, export_step, extrude

    def _tapered_shelf(z0: float):
        pts = [
            (2152.80, 1104.0 - 13.14, z0),
            (2227.15, 1104.0 - 8.845, z0),
            (2227.15, 1104.0 + 8.845, z0),
            (2152.80, 1104.0 + 13.14, z0),
        ]
        w = Wire([Line(a, b) for a, b in zip(pts, pts[1:] + pts[:1])])
        return extrude(Face(w), amount=3.35)

    step_path = tmp_path / "shelves_z.step"
    export_step(Compound(children=[_tapered_shelf(49.95), _tapered_shelf(97.30)]), str(step_path))

    part = PartInput(
        part_number="TEST-SHELF-RH",
        revision="B",
        description="Rudder servo mount right",
        material="Infused sandwich sheet 3.35 mm (EX-MAT-103): 1 x 200 g/m2 glass each face, 3 mm PVC 80",
        finish="None",
        step_path=str(step_path),
        process_family="routed_panel",
        mass_kg=0.0137,
        project="Test training target",
        variant="Flat-cut",
        dxf_controlled=True,
        dxf_file="TEST-SHELF-RH_B.dxf",
        notes=[
            "LAMINATE PLY SCHEDULE (EX-MAT-103): 1 x 200 g/m² [0/90] E-GLASS EACH FACE, 3.0 mm PVC 80.",
            "REV B CHECK PACKAGE — LOADED FOR INTERNAL REVIEW.",
            "CALCULATED MASS 14 g.",
            "RELEASE STATUS: PRE-RELEASE CHECK PRINT PENDING HUMAN SIGN-OFF.",
        ],
    )
    shop = load_shop().model_copy(update={
        "title_block": TitleBlockOptions(
            owner="Example Manufacturing",
            show_project=True,
            show_mass=True,
            show_variant=True,
            pdf_author="Example Manufacturing",
            pdf_creator="Example Manufacturing",
            pdf_producer="Example Manufacturing",
        )
    })
    draft = run_pipeline(part, tmp_path / "out_z", shop=shop)
    dwg = draft.drawing
    svg_txt = Path(dwg.svg_path).read_text(encoding="utf-8")

    # True Z separation axis, schedule header, & labels
    assert "Z STA (mm)" in svg_txt
    assert "CHORD (X) x WIDTH (Y) x THK (Z)" in svg_txt
    assert "SPAN x CHORD x H" not in svg_txt
    assert "LOWER SHELF" in svg_txt and "UPPER SHELF" in svg_txt
    assert "X-Z ELEV" in svg_txt
    assert "+Z (UP)" in svg_txt and "+V" not in svg_txt
    # Narrow (17.69) aft width must sit to the RIGHT of Plan View center (on the narrow aft edge, NOT left!)
    xs_1769 = [float(m) for m in re.findall(r'<text x="([0-9.]+)"[^>]*>\(17\.69\)</text>', svg_txt)]
    xs_7435 = [float(m) for m in re.findall(r'<text x="([0-9.]+)"[^>]*>74\.35</text>', svg_txt)]
    assert len(xs_1769) == 2 and len(xs_7435) == 2
    assert all(x17 > x74 + 60.0 for x17, x74 in zip(xs_1769, xs_7435)), f"(17.69) not on right aft edge: {xs_1769} vs {xs_7435}"
    # No illegal FOS centerplane Datum C on tapered flanks; Profile FCF references only |A|B|
    assert any(d.text == "⌓ 0.40 A B" for d in dwg.dimensions)
    assert not any("A B C" in d.text for d in dwg.dimensions)
    # Consolidated DXF master note (no contradictory 'OUTLINE DIMENSIONS ARE REFERENCE') and lowercase SI g/m²
    assert "TEST-SHELF-RH_B.dxf" in svg_txt
    assert "OUTLINE DIMENSIONS ARE REFERENCE" not in svg_txt
    assert "200 g/m²" in svg_txt and "g/M²" not in svg_txt
    # No FDM boilerplate, no None finish, no stale ISSUED PACKAGE or untagged CALCULATED MASS
    assert "BUILD PLATE" not in svg_txt
    assert "LOFTED SURFACES" not in svg_txt
    assert ">None<" not in svg_txt
    assert "LOADED FOR INTERNAL REVIEW" not in svg_txt
    assert "CALCULATED MASS 14" not in svg_txt
    # Symmetric thickness 3.35 & equal mass 6.85 on both pieces
    assert "3.35" in svg_txt and "6.85" in svg_txt
    # Composite 0-deg warp + ply schedule & FAI balloon note present
    assert "0° WARP" in svg_txt
    assert "BROAD PLANAR FACE" in svg_txt
    assert "CIRCLED NUMBERS DENOTE FIRST-ARTICLE INSPECTION" in svg_txt
    # Zero runaway negative Y coordinates in SVG lines
    neg_coords = [float(m) for m in re.findall(r'\b[xy][12]="(-[0-9.]+)"', svg_txt)]
    assert not neg_coords, f"Found off-page negative line coords: {neg_coords}"
    # >= 2.50 mm font floor and zero ellipsis
    assert "…" not in svg_txt
    sizes = [float(m) for m in re.findall(r'font-size="([0-9.]+)"', svg_txt)]
    assert sizes and min(sizes) >= 2.50

    viols = lint_file(dwg.svg_path, plan=draft.inspection, meta=part, drawing=dwg, geometry=draft.geometry)
    serious = [v for v in viols if v.severity in (Severity.critical, Severity.major)]
    assert serious == [], f"Unexpected serious lint findings for Z-stacked shelf kit: {serious}"
