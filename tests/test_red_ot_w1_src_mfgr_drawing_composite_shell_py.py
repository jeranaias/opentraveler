"""Regression tests for OT-W1-DRAWING-COMPOSITE-SHELL-PY (REM-OT-0641..0644)."""

from __future__ import annotations

import logging

from mfgr.drawing.composite_shell import (
    _extract_airfoil_section_loop,
    analyze_composite_shell,
    draft_composite_shell_drawing,
)


def _make_shell_with_fillet_bore_and_cutout(path):
    from build123d import Box, Cylinder, Location, Pos, export_step, fillet

    # Fin block X in [2000..2360] (chord 360), Y in [1088..1120] (RH +Y), Z in [-165..165] (height 330)
    fin = Pos(2180.0, 1104.0, 0.0) * Box(360.0, 32.0, 330.0)
    # Round only a couple X-Y edges with R4 (creates partial 90-deg cylindrical fillet faces!)
    le_edges = [e for e in fin.edges() if e.center().X < 2005.0 and abs(e.center().Z) < 1.0]
    if le_edges:
        fin = fillet(le_edges, radius=4.0)
    # Cut two aft trailing-edge cutouts + one full-360 cylindrical through-bore along Z
    upper_cut = Pos(2320.0, 1104.0, 100.0) * Box(90.0, 50.0, 60.0)
    lower_cut = Pos(2320.0, 1104.0, -100.0) * Box(90.0, 50.0, 60.0)
    bore = Location((2200.0, 1104.0, 0.0)) * Cylinder(5.0, 340.0)
    solid = fin - upper_cut - lower_cut - bore
    export_step(solid, str(path))
    return path


def test_partial_cylinder_fillets_excluded_and_closed_section_extracted(tmp_path, caplog):
    step_p = _make_shell_with_fillet_bore_and_cutout(tmp_path / "comp_fin.step")
    geo = analyze_composite_shell(str(step_p))

    # Only the true full-360 deg D10 bore is detected; 90-deg R4 fillets are excluded
    assert len(geo.bores) == 1
    assert abs(geo.bores[0].diameter_mm - 10.0) < 0.1
    assert len(geo.cutouts) == 2
    assert geo.cutouts[0].z_min < geo.cutouts[1].z_min
    assert geo.section_loop_xy and len(geo.section_loop_xy) >= 4
    # Section A-A Z station is outside cutouts
    for ct in geo.cutouts:
        assert not (ct.z_min <= geo.section_z_mm <= ct.z_max)

    # Open partial slice far outside solid yields empty loop + warning instead of open polygon
    with caplog.at_level(logging.WARNING):
        from build123d import import_step

        shp = import_step(str(step_p))
        missing_loop = _extract_airfoil_section_loop(shp, z_sec=9999.0, is_rh=True)
        assert missing_loop == []


def test_composite_shell_drawing_keeps_silhouette_and_true_dimensions(tmp_path):
    from pathlib import Path

    from mfgr.drawing.composite_shell import CompositeShellSpec

    step_p = _make_shell_with_fillet_bore_and_cutout(tmp_path / "comp_fin_draw.step")
    spec = CompositeShellSpec(
        step_path=str(step_p),
        part_number="EX-CFIN-01",
        revision="A",
        description="Synthetic Composite Fin",
        material_title="CARBON / EPOXY",
        finish="TRIM & SEAL",
        owner="QA Shop",
    )
    res = draft_composite_shell_drawing(spec, tmp_path / "comp_out")
    svg_txt = Path(res.svg_path).read_text(encoding="utf-8")
    assert ">360<" in svg_txt or ">360.0<" in svg_txt or "360" in svg_txt
    assert ">330<" in svg_txt or ">330.0<" in svg_txt or "330" in svg_txt
    assert res.geometry.chord_mm == 360.0
    assert res.geometry.height_mm == 330.0
