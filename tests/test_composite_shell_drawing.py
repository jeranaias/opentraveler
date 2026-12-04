"""Regression tests for composite bonded-shell / flat-pattern envelope drawings
(mfgr.drawing.composite_shell): true mirrored RH/LH projection, clean airfoil Section A-A,
zero false machined slot/chamfer callouts, zero orphaned datums, ASME Y14.37 ply schedule
+ 0-deg warp arrow, >= 2.50 mm lettering, and zero ellipsis."""

from __future__ import annotations

import re
from pathlib import Path

from mfgr.drawing.composite_shell import (
    CompositeShellSpec,
    LaminateSpecRow,
    SubComponentRow,
    analyze_composite_shell,
    draft_composite_shell_drawing,
)


def _make_synthetic_fin_step(path: Path, y_center: float) -> None:
    """Build a synthetic tapered-airfoil tip fin (tapering to sharp TE < 4 mm half-thickness)
    with upper/lower rudder cutouts and interior Ø7 bore."""
    from build123d import Box, Cylinder, Face, Line, Pos, Wire, export_step, extrude

    # Symmetric faceted airfoil-like hexagon tapering to a sharp trailing edge at X=2345
    pts = [
        (1985.0, y_center),
        (2065.0, y_center + 16.2),
        (2231.5, y_center + 10.5),
        (2308.7, y_center + 3.7),
        (2345.0, y_center),
        (2308.7, y_center - 3.7),
        (2231.5, y_center - 10.5),
        (2065.0, y_center - 16.2),
    ]
    wire = Wire([Line((a[0], a[1], -190.0), (b[0], b[1], -190.0)) for a, b in zip(pts, pts[1:] + pts[:1])])
    fin = extrude(Face(wire), amount=330.0, dir=(0, 0, 1))
    upper_cut = Pos(2288.25, y_center, 75.3) * Box(113.5, 40.0, 94.4)
    lower_cut = Pos(2288.25, y_center, -102.9) * Box(113.5, 40.0, 139.2)
    bore = Pos(2238.5, y_center, -2.6) * Cylinder(3.5, 70.0)
    solid = fin - upper_cut - lower_cut - bore
    export_step(solid, str(path))


def test_composite_shell_mirrored_rh_lh_and_zero_false_machined_callouts(tmp_path: Path):
    rh_step = tmp_path / "fin_rh.step"
    lh_step = tmp_path / "fin_lh.step"
    _make_synthetic_fin_step(rh_step, +1104.0)
    _make_synthetic_fin_step(lh_step, -1104.0)

    g_rh = analyze_composite_shell(str(rh_step))
    g_lh = analyze_composite_shell(str(lh_step))

    assert g_rh.handed_side == "RH (+Y)" and abs(g_rh.y_center_mm - 1104.0) < 0.1
    assert g_lh.handed_side == "LH (-Y)" and abs(g_lh.y_center_mm + 1104.0) < 0.1
    assert abs(g_rh.chord_mm - 360.0) < 0.1
    assert abs(g_rh.height_mm - 330.0) < 0.1
    assert abs(g_rh.thickness_mm - 32.4) < 0.1
    assert len(g_rh.cutouts) == 2
    assert len(g_rh.bores) == 1 and abs(g_rh.bores[0].diameter_mm - 7.0) < 0.05
    # Mirrored elevation bounds must be strictly distinct (u = -X for RH vs +X for LH)
    assert g_rh.elev_bbox[0] < 0 and g_lh.elev_bbox[0] > 0
    # All 6 horizontal Z-boundary & cutout edges must extend all the way to the sharp TE (X=2345)
    # without being dropped by the thin trailing-edge half-thickness (< 4 mm) region!
    for z_expect in (-190.0, -172.5, -33.3, 28.1, 122.5, 140.0):
        rh_us = [u for (u0, z0), (u1, z1) in g_rh.elev_edges_uv
                 if abs(z0 - z_expect) < 0.2 and abs(z1 - z_expect) < 0.2 for u in (u0, u1)]
        lh_us = [u for (u0, z0), (u1, z1) in g_lh.elev_edges_uv
                 if abs(z0 - z_expect) < 0.2 and abs(z1 - z_expect) < 0.2 for u in (u0, u1)]
        assert rh_us and min(rh_us) <= -2344.9, f"RH missing TE closure at Z={z_expect}: min_u={min(rh_us) if rh_us else None}"
        assert lh_us and max(lh_us) >= 2344.9, f"LH missing TE closure at Z={z_expect}: max_u={max(lh_us) if lh_us else None}"

    subs = [
        SubComponentRow("1", "Tip fin outer skin", "EX-MAT-102", 0.68, 1, "EX-NEST-G1C", "G33"),
        SubComponentRow("2", "Tip fin inner skin", "EX-MAT-102", 0.68, 1, "EX-NEST-G1C", "G34"),
        SubComponentRow("3", "Fin ribs 1-3", "EX-MAT-103", 3.35, 3, "EX-NEST-C1", "C05-C07"),
        SubComponentRow("4", "Fin spar web", "EX-MAT-101", 6.35, 1, "EX-NEST-S1", "S19"),
    ]
    lams = [
        LaminateSpecRow("EX-MAT-102", "2x390 g/m² [0/90]_2", "None", "0.68 ±0.034 mm", "Inner face only"),
        LaminateSpecRow("EX-MAT-103", "1x200 g/m²/face", "3 mm PVC 80", "3.35 ±0.17 mm", "Both faces"),
        LaminateSpecRow("EX-MAT-101", "1x200 g/m²/face", "6 mm PVC 80", "6.35 ±0.32 mm", "Both faces"),
    ]
    svgs: dict[str, str] = {}
    for side, sp, pn, opp in [
        ("RH", rh_step, "TEST-FIN-RH", "TEST-FIN-LH"),
        ("LH", lh_step, "TEST-FIN-LH", "TEST-FIN-RH"),
    ]:
        spec = CompositeShellSpec(
            part_number=pn,
            revision="B",
            description=f"Tip fin {side}",
            step_path=str(sp),
            dxf_file=f"{pn}_B.dxf",
            project="DEMO-AIRFRAME",
            mass_kg=0.3564,
            opposite_pn=opp,
            sub_components=subs,
            laminate_rows=lams,
            date="2026-12-03",
            notes=["UPSTREAM REV B HOLD: 6-PART SPLIT QUEUED FOR NEXT REVISION."],
        )
        res = draft_composite_shell_drawing(spec, tmp_path / f"out_{side}")
        assert res.outputs_valid
        svg_txt = Path(res.svg_path).read_text(encoding="utf-8")
        svgs[side] = svg_txt
        assert "REVISIONS" in svg_txt
        assert "CHECK PRINT" in svg_txt
        assert "LAMINATE / PLY SCHEDULE" in svg_txt
        assert "0° WARP" in svg_txt
        assert "SKIN WALL 0.68 ±0.034 mm" in svg_txt
        assert "Ø7.0 THRU" in svg_txt
        assert "SECTION A-A" in svg_txt
        assert "ENVELOPE SHOWN SOLID" in svg_txt
        assert "EST" in svg_txt
        assert "SLOT" not in svg_txt
        assert "71.1°" not in svg_txt
        assert "…" not in svg_txt
        sizes = [float(m) for m in re.findall(r'font-size="([0-9.]+)"', svg_txt)]
        assert sizes and min(sizes) >= 2.50, f"Font below 2.50 mm on {side}: {min(sizes)}"

    # Confirm genuine graphical mirroring between RH and LH (many differing SVG lines!)
    rh_lines = svgs["RH"].splitlines()
    lh_lines = svgs["LH"].splitlines()
    diff_lines = sum(1 for a, b in zip(rh_lines, lh_lines) if a != b) + abs(len(rh_lines) - len(lh_lines))
    assert diff_lines > 25, f"RH and LH should be genuinely mirrored, got only {diff_lines} differing lines"
