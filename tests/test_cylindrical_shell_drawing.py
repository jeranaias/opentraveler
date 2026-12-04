"""Unit tests for the general cylindrical shell drawing generator and ASME lint rules
(TOL-18 floating FCF detection, LAY-14 ellipsis clipping, zoned border handling, and
true-scale B-rep cross-sections)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from mfgr.drawing.cylindrical import (
    CylindricalShellSpec,
    HoopBandSpec,
    LaminateRow,
    RevisionRow,
    analyze_cylindrical_shell,
    draft_cylindrical_shell_sheet,
    extract_section_edges,
    write_cylindrical_shell_drawing,
)
from mfgr.drawing.export import write_svg
from mfgr.drawing.sheet import BORDER, DIMS, TEXT, Line, Poly, Sheet, Text
from mfgr.drawing_lint import lint


def _make_synthetic_slotted_tube_step(path: Path) -> Path:
    """Build a synthetic thin-walled cylindrical shell (1000 x Ø200 x 0.8 mm wall) with
    one top hatch cutout and two symmetric side slots so tests run without external CAD files."""
    from build123d import Align, Axis, Box, Cylinder, Location, export_step

    r_out, r_in, length = 100.0, 99.2, 1000.0
    outer = Cylinder(r_out, length, align=(Align.CENTER, Align.CENTER, Align.MIN)).rotate(Axis.Y, 90)
    inner = Cylinder(
        r_in, length + 2.0, align=(Align.CENTER, Align.CENTER, Align.MIN)
    ).rotate(Axis.Y, 90).move(Location((-1.0, 0.0, 0.0)))
    tube = outer - inner
    # Top hatch cutout X = 120..320, Y = -45..+45, Z > 60
    hatch = Box(200.0, 90.0, 60.0).move(Location((220.0, 0.0, 90.0)))
    # Symmetric side slots X = 520..1005, Z = -35..+35
    slot = Box(490.0, 220.0, 70.0).move(Location((765.0, 0.0, 0.0)))
    shell = tube - hatch - slot
    export_step(shell, str(path))
    return path


def test_cylindrical_shell_analyzer_and_true_scale_sections(tmp_path: Path):
    step_p = _make_synthetic_slotted_tube_step(tmp_path / "synthetic_tube.step")
    from build123d import import_step

    shp = import_step(str(step_p)).wrapped
    geo = analyze_cylindrical_shell(shp)
    assert math.isclose(geo.length_mm, 1000.0, abs_tol=0.1)
    assert math.isclose(geo.od_mm, 200.0, abs_tol=0.1)
    assert math.isclose(geo.id_mm, 198.4, abs_tol=0.1)
    assert math.isclose(geo.wall_mm, 0.8, abs_tol=0.05)
    assert len(geo.top_cutouts) == 1
    assert math.isclose(geo.top_cutouts[0].length, 200.0, abs_tol=0.5)
    assert len(geo.intact_ring_spans) >= 2
    assert geo.discrete_opening_count == 3  # 1 top hatch + 2 symmetric side slots

    # Intact section at X=420 (between hatch end 320 and slot start 520) MUST be closed 360-deg ring
    sec_closed = extract_section_edges(shp, 420.0, geo.r_out, geo.r_in)
    assert sec_closed.is_closed_ring is True

    # Slotted section at X=700 MUST NOT be a closed ring
    sec_open = extract_section_edges(shp, 700.0, geo.r_out, geo.r_in)
    assert sec_open.is_closed_ring is False


def test_cylindrical_shell_sheet_passes_lint_and_gates_unsigned_release(tmp_path: Path):
    import ezdxf

    from mfgr.drawing.export import read_dxf_texts

    step_p = _make_synthetic_slotted_tube_step(tmp_path / "tube2.step")
    spec = CylindricalShellSpec(
        step_path=step_p,
        part_number="EX-TUB-101",
        revision="A",
        description="Synthetic Wound Cylinder",
        material="LAM-TUBE (E-GLASS ROVING)",
        finish="TRIM, DEBURR & SEAL ALL CUT EDGES",
        owner="Example Manufacturing",
        project="Test Vehicle",
        mass_kg=0.950,
        mass_is_estimate=True,
        date="2026-12-03",
        checked_by="",
        approved_by="",
        hoop_bands=[
            HoopBandSpec(0.0, 25.0, "FWD END", 1.2, 1.4, is_estimate=True),
            HoopBandSpec(320.0, 355.0, "HATCH AFT", 1.2, 1.4, is_estimate=True),
        ],
        winding_rows=[LaminateRow("BARREL", "E-Glass Roving", "±45°", "0.80 ±10%", "Full length")],
        revisions=[RevisionRow("A", "ALL", "Initial check print (pending sign-off)", "2026-12-03")],
        notes=[
            "DIMENSIONS IN MILLIMETRES. INTERPRET PER ASME Y14.5-2018.",
            "UNLESS OTHERWISE SPECIFIED: LINEAR ±0.5, ANGLES ±0.5°.",
            "TRIM EDGES CLEAN, DEBURR & SEAL ALL CUT EDGES.",
        ],
        section_a_x=None,  # auto-select strictly inside unreinforced bare-barrel span (355..520)
        section_b_x=700.0,
        sheet_size="A1",
    )
    res, files = write_cylindrical_shell_drawing(spec, tmp_path / "out", png_dpi=None)
    assert res.release_status.startswith("PRE-RELEASE / CHECK PRINT")
    assert res.watermark == "PRE-RELEASE — CHECK PRINT"
    assert res.section_a.is_closed_ring is True
    assert res.summary["section_a_in_hoop_band"] is False
    assert 355.0 < res.summary["section_a_x"] < 520.0
    assert res.section_b is not None and res.section_b.is_closed_ring is False
    assert math.isclose(res.summary["section_a_wall_sheet_mm"], res.geometry.wall_mm * res.section_scale, rel_tol=1e-4)
    assert files["svg"].is_file() and files["pdf"].is_file() and files["dxf"].is_file()

    # Verify GD&T syntax (Ø on axis straightness), EST mass tagging, and discrete opening count
    svg_raw = files["svg"].read_text(encoding="utf-8")
    assert "Ø1.0/1000" in svg_raw
    assert "0.950 kg (EST)" in svg_raw
    assert "3 OPENINGS" in svg_raw

    # Verify PDF & DXF metadata hygiene (zero third-party library strings, valid AutoCAD audit, readable texts)
    pdf_raw = files["pdf"].read_bytes().decode("latin-1", errors="ignore")
    assert "reportlab" not in pdf_raw.lower()
    dxf_raw = files["dxf"].read_text(encoding="utf-8")
    assert "ezdxf" not in dxf_raw.lower()
    dxf_doc = ezdxf.readfile(str(files["dxf"]))
    assert dxf_doc.header.get("$LASTSAVEDBY") == "Example Manufacturing"
    assert dxf_doc.audit().errors == []
    assert len(read_dxf_texts(str(files["dxf"]))) > 20

    # Explicitly requesting section_a_x inside a hoop band must fail loudly when an unreinforced span exists
    bad_spec = CylindricalShellSpec(
        step_path=step_p,
        part_number="EX-TUB-101",
        revision="A",
        description="Synthetic Wound Cylinder",
        material="LAM-TUBE",
        finish="TRIM",
        hoop_bands=[HoopBandSpec(320.0, 355.0, "HATCH AFT", 1.2, 1.4)],
        section_a_x=340.0,
    )
    with pytest.raises(ValueError, match="hoop reinforcement band"):
        draft_cylindrical_shell_sheet(bad_spec)

    # Zero critical lint violations (no floating FCFs, no detached datums, no font-glyph GD&T, no ellipsis)
    vs = lint(str(files["svg"]))
    crits = [v for v in vs if v.severity.value == "critical"]
    assert crits == [], f"Unexpected critical lint violations: {crits}"


def test_tol18_catches_floating_fcf_and_lay14_catches_ellipsis(tmp_path: Path):
    sh = Sheet(width=420.0, height=297.0, size_name="A3")
    sh.add(Poly([(10, 10), (410, 10), (410, 287), (10, 287)], layer=BORDER, style="border", closed=True))
    # Draw an illegal floating 2-compartment FCF in empty air (no leader or extension line)
    x0, y0, w1, w2, h = 100.0, 200.0, 8.0, 16.0, 6.0
    sh.add(Poly([(x0, y0), (x0 + w1 + w2, y0), (x0 + w1 + w2, y0 + h), (x0, y0 + h)],
                layer=DIMS, style="thin", closed=True))
    sh.add(Line(x0 + w1, y0, x0 + w1, y0 + h, layer=DIMS, style="thin"))
    sh.add(Text(x0 + w1 / 2.0, y0 + h / 2.0, "⏥", 3.5, layer=TEXT))
    sh.add(Text(x0 + w1 + w2 / 2.0, y0 + h / 2.0, "0.50", 3.5, layer=TEXT))
    # Also add a silently truncated text span
    sh.add(Text(150.0, 120.0, "TRUNCATED MATERIAL…", 3.5, layer=TEXT))

    svg_p = tmp_path / "bad.svg"
    write_svg(sh, str(svg_p))
    vs = lint(str(svg_p))
    rules_hit = {v.rule for v in vs}
    assert "TOL-18" in rules_hit, f"Expected TOL-18 for floating FCF, got {vs}"
    assert "LAY-14" in rules_hit, f"Expected LAY-14 for ellipsis truncation, got {vs}"
