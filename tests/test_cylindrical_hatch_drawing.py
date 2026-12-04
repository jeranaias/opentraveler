"""Unit tests for the general partial-arc cylindrical shell / curved hatch drawing generator
(``mfgr.drawing.cylindrical_hatch``) and the ``rotational_axis`` partial-arc guard."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from mfgr.drawing.cylindrical import LaminateRow, RevisionRow
from mfgr.drawing.cylindrical_hatch import (
    CylindricalHatchSpec,
    analyze_cylindrical_segment,
    draft_cylindrical_hatch_from_part,
    is_cylindrical_segment,
    sanitize_drawing_title,
    write_cylindrical_hatch_drawing,
)
from mfgr.drawing.export import read_dxf_texts
from mfgr.drawing_lint import lint
from mfgr.geometry._analyze import analyze_in_process


def _make_synthetic_hatch_step(
    path: Path,
    *,
    length_mm: float = 447.0,
    r_out: float = 150.0,
    wall_mm: float = 0.55,
    arc_deg: float = 77.445,
    x_start: float = 601.5,
) -> Path:
    """Build a synthetic partial-arc cylindrical hatch solid with radial longitudinal cut planes
    (no external CAD files required)."""
    from build123d import Align, Axis, Cylinder, Location, Plane, Solid, export_step

    r_in = r_out - wall_mm
    half = math.radians(arc_deg / 2.0)
    # Build annular cylinder along +X, then intersect with a radial wedge spanning [-half, +half] about +Z
    outer = Cylinder(r_out, length_mm, align=(Align.CENTER, Align.CENTER, Align.MIN)).rotate(Axis.Y, 90)
    inner = Cylinder(r_in, length_mm + 2.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).rotate(Axis.Y, 90).move(
        Location((-1.0, 0.0, 0.0))
    )
    ring = (outer - inner).move(Location((x_start, 0.0, 0.0)))

    # Extrude an angular wedge in Y-Z plane (radius R_big = r_out + 20) along X
    from build123d import BuildLine, BuildPart, BuildSketch, Line, RadiusArc, extrude, make_face

    r_big = r_out + 20.0
    p1 = (r_big * math.sin(-half), r_big * math.cos(-half))
    p2 = (r_big * math.sin(half), r_big * math.cos(half))
    pmid = (0.0, r_big)
    with BuildPart() as bp:
        with BuildSketch(Plane.YZ.offset(x_start - 2.0)):
            with BuildLine():
                Line((0.0, 0.0), p1)
                RadiusArc(p1, p2, r_big, short_sagitta=True) if arc_deg < 170 else Line(p1, pmid)
                Line(p2, (0.0, 0.0))
            make_face()
        extrude(amount=length_mm + 4.0)
    wedge = bp.part
    hatch = ring & wedge
    assert isinstance(hatch, Solid) or len(hatch.solids()) == 1
    export_step(hatch, str(path))
    return path


def test_partial_arc_hatch_is_not_rotational_and_detected_as_segment(tmp_path: Path):
    hatch_p = _make_synthetic_hatch_step(tmp_path / "hatch_wide.step", length_mm=447.0, arc_deg=77.445)
    geo = analyze_in_process(str(hatch_p), str(tmp_path / "g"), write_glb=False)
    assert geo.is_rotational is False, "Partial-arc cylindrical hatch must NOT be classified as a turned shaft"

    assert is_cylindrical_segment(hatch_p) is True
    seg = analyze_cylindrical_segment(hatch_p)
    assert math.isclose(seg.length_mm, 447.0, abs_tol=0.1)
    assert math.isclose(seg.r_out, 150.0, abs_tol=0.05)
    assert math.isclose(seg.r_in, 149.45, abs_tol=0.05)
    assert math.isclose(seg.wall_mm, 0.55, abs_tol=0.02)
    assert math.isclose(seg.included_angle_deg, 77.445, abs_tol=0.1)
    assert math.isclose(seg.oml_chord_width_mm, 187.665, abs_tol=0.2)
    assert math.isclose(seg.oml_arc_length_mm, 202.75, abs_tol=0.2)
    assert math.isclose(seg.sagitta_mm, 33.40, abs_tol=0.15)
    assert seg.radial_cut_edges is True
    assert seg.symmetric_chord is True

    # Full 360-deg tube MUST NOT be classified as a partial-arc cylindrical segment
    from build123d import Align, Axis, Cylinder, Location, export_step

    tube_p = tmp_path / "full_tube.step"
    t_out = Cylinder(150.0, 400.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).rotate(Axis.Y, 90)
    t_in = Cylinder(149.45, 402.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).rotate(Axis.Y, 90).move(
        Location((-1.0, 0.0, 0.0))
    )
    export_step(t_out - t_in, str(tube_p))
    assert is_cylindrical_segment(tube_p) is False
    geo_tube = analyze_in_process(str(tube_p), str(tmp_path / "gt"), write_glb=False)
    assert geo_tube.is_rotational is True


def test_sanitize_drawing_title_strips_internal_tracking_tags():
    assert sanitize_drawing_title(
        "Forward bay access hatch (Rev B.1 CAD rename item)", suffix="Filament-Wound"
    ) == "Forward bay access hatch (Filament-Wound)"
    assert sanitize_drawing_title("Avionics hatch", suffix="Filament-Wound") == "Avionics hatch (Filament-Wound)"


@pytest.mark.parametrize(
    "pn,length_mm,arc_deg,x_start,expected_scale",
    [
        ("SMPL-HAT-101", 447.0, 77.445, 601.5, "1:2"),
        ("SMPL-HAT-106", 167.0, 61.516, 346.5, "1:1"),
    ],
)
def test_cylindrical_hatch_sheet_passes_lint_and_hygiene(
    tmp_path: Path, pn: str, length_mm: float, arc_deg: float, x_start: float, expected_scale: str
):
    import ezdxf

    step_p = _make_synthetic_hatch_step(
        tmp_path / f"{pn}.step", length_mm=length_mm, arc_deg=arc_deg, x_start=x_start
    )
    spec = CylindricalHatchSpec(
        step_path=step_p,
        part_number=pn,
        revision="A",
        description="Access Hatch (Rev B.1 CAD rename item)",
        material="Filament-wound E-glass / epoxy (0.55 mm)",
        finish="TRIM, DEBURR & SEAL CUT EDGES PER PROCESS SPEC",
        owner="Example Manufacturing",
        project="DEMO-AIRFRAME",
        date="2026-12-03",
        drawn_by="Example Manufacturing 2026-12-03",
        checked_by="",
        approved_by="",
        mating_part="SMPL-TUB-102",
        mating_gap_mm=1.5,
        winding_rows=[
            LaminateRow("SHELL", "Continuous E-Glass Roving / Epoxy", "±45°", "0.55 ±10%"),
        ],
        winding_footer="WALL 0.55 ±10% GOVERNS | Vf >=55% | SEAL EDGES",
        revisions=[RevisionRow("A", "ALL", "Initial Rev A check print (pending sign-off)", "2026-12-03")],
        notes=[
            "DIMENSIONS IN MILLIMETRES. INTERPRET PER ASME Y14.5-2018. REF DIMS IN PARENTHESES ( ).",
            "UNLESS OTHERWISE SPECIFIED: LINEAR ±0.5, RADIUS ±0.2, ANGLES ±0.5°, WALL PER WINDING TABLE.",
            f"CAD AUTHORITY (ASME Y14.41): SHELL PER STEP {step_p.name} WITHIN CONTOUR FCF.",
            f"DATUMS: A = FWD END FACE (STA {x_start:.1f}); B = INNER CYLINDER (IML); C = CLOCKING PLANE AT BL 0.",
            "TRIM, DEBURR & SEAL ALL CUT EDGES PER PROCESS SPEC. ULTRASONIC WALL AT 8 POINTS (0.55 ±10%).",
            "MASS (ESTIMATE): BARE 0.55 mm STEP SHELL. UNSIGNED PRE-RELEASE CHECK PRINT.",
        ],
        sheet_size="A3",
    )
    res, files = write_cylindrical_hatch_drawing(spec, tmp_path / "out", png_dpi=None)
    assert res.sheet.size_name == "A3"
    assert res.scale_text == expected_scale
    assert res.detail_scale_text == "5:1"
    assert res.release_status.startswith("PRE-RELEASE / CHECK PRINT")
    assert res.watermark == "PRE-RELEASE — CHECK PRINT"
    assert files["svg"].is_file() and files["pdf"].is_file() and files["dxf"].is_file()

    svg_raw = files["svg"].read_text(encoding="utf-8")
    assert "CAD RENAME ITEM" not in svg_raw.upper()
    assert "OVERALL DIA" not in svg_raw.upper()
    assert f"(Ø{res.geometry.sagitta_mm:.1f})" not in svg_raw
    assert f"({res.geometry.sagitta_mm:.1f})" in svg_raw
    assert "R150.0 ±0.2 OML" in svg_raw
    assert "(Ø300.0 ±0.4 REF)" in svg_raw
    assert "0.55 ±10%" in svg_raw
    assert "(EST)" in svg_raw
    assert "…" not in svg_raw

    pdf_raw = files["pdf"].read_bytes().decode("latin-1", errors="ignore")
    assert "reportlab" not in pdf_raw.lower()
    dxf_raw = files["dxf"].read_text(encoding="utf-8")
    assert "ezdxf" not in dxf_raw.lower()
    dxf_doc = ezdxf.readfile(str(files["dxf"]))
    assert dxf_doc.header.get("$LASTSAVEDBY") == "Example Manufacturing"
    assert dxf_doc.audit().errors == []
    assert len(read_dxf_texts(str(files["dxf"]))) > 20

    vs = lint(str(files["svg"]))
    assert vs == [], f"Expected 0 lint violations on {pn}, got: {vs}"


def test_draft_cylindrical_hatch_from_part_adapter(tmp_path: Path):
    from mfgr.model import InspectionPlan, PartInput

    step_p = _make_synthetic_hatch_step(tmp_path / "adapter_hatch.step", length_mm=447.0, arc_deg=77.445)
    geo = analyze_in_process(str(step_p), str(tmp_path / "g"), write_glb=False)
    part = PartInput(
        part_number="SMPL-ADP-101",
        revision="A",
        description="Avionics hatch (Rev B.1 CAD rename item)",
        material="Filament-wound E-glass / epoxy tube 0.9 mm on a plain mandrel",
        finish="None",
        step_path=str(step_p),
        process_family="wound_tube",
        mass_kg=0.1445,
        project="DEMO-AIRFRAME",
        notes=["Rev B check package — loaded for internal review.", "Calculated mass 144 g."],
    )
    dwg = draft_cylindrical_hatch_from_part(
        part,
        str(step_p),
        geo,
        InspectionPlan(part_number=part.part_number, revision=part.revision, characteristics=[]),
        str(tmp_path / "out_adp"),
        notes=list(part.notes),
        options={"metadata": {"author": "Example Manufacturing"}, "date": "2026-12-03"},
    )
    assert dwg.sheet == "A3"
    assert Path(dwg.pdf_path).is_file() and Path(dwg.svg_path).is_file()
    svg_txt = Path(dwg.svg_path).read_text(encoding="utf-8")
    assert "LOADED FOR INTERNAL REVIEW" not in svg_txt.upper()
    assert "CAD RENAME ITEM" not in svg_txt.upper()
    assert "LAMINATE WALL CONTRADICTION" in svg_txt
    assert "0.095 kg (EST)" in svg_txt
    assert lint(dwg.svg_path) == []
