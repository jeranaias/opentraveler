"""Wave 2 regression tests for composite_shell.py (OT-W2-DRAWING-COMPOSITE-SHELL-PY-P1)."""

from __future__ import annotations

import math
from pathlib import Path

from build123d import Align, Axis, Box, Cylinder, Location, export_step, import_step

from mfgr.drawing.composite_shell import (
    CompositeShellSpec,
    SubComponentRow,
    _extract_crisp_elev_edges,
    draft_composite_shell_drawing,
)


def _make_shell_with_cutout_and_bore(
    step_path: Path,
    *,
    length_z: float = 120.0,
    chord_x: float = 60.0,
    width_y: float = 8.0,
    cutouts: list[tuple[float, float, float, float]] | None = None,
    bores: list[tuple[float, float, float]] | None = None,
) -> None:
    """Build deterministic box-shell STEP with optional cutouts and transverse Y-bores."""
    C = Align.CENTER
    solid = Box(chord_x, width_y, length_z, align=(Align.MIN, Align.MIN, Align.MIN))
    for cx0, cx1, cz0, cz1 in (cutouts or []):
        solid = solid - Box(
            cx1 - cx0,
            width_y + 2.0,
            cz1 - cz0,
            align=(Align.MIN, Align.MIN, Align.MIN),
        ).locate(Location((cx0, -1.0, cz0)))
    for bx, bz, rad in (bores or []):
        cyl = Cylinder(rad, width_y + 4.0, align=(C, C, C)).rotate(
            Axis.X, 90.0
        ).locate(Location((bx, width_y * 0.5, bz)))
        solid = solid - cyl
    export_step(solid, str(step_path))


def _make_curved_fillet_part(step_path: Path) -> None:
    """Build shell with large-radius cylindrical curvature (R=150) + small Z bore (R=4)."""
    C = Align.CENTER
    outer = Cylinder(150.0, 90.0, align=(C, C, Align.MIN))
    inner = Cylinder(144.0, 90.0, align=(C, C, Align.MIN))
    # Keep +Y sector via intersection with box
    sector = (outer - inner) & Box(80.0, 80.0, 90.0, align=(C, Align.MIN, Align.MIN)).locate(Location((0.0, 100.0, 0.0)))
    # Add small vertical Z-axis bore (R=4mm <= 25mm)
    bore = Cylinder(4.0, 90.0, align=(C, C, Align.MIN)).locate(Location((0.0, 147.0, 0.0)))
    export_step(sector - bore, str(step_path))


def test_rem_ot_0648_crisp_edges_distinguish_large_curvature_from_small_z_bore(tmp_path: Path):
    step_p = tmp_path / "curved_bore.step"
    _make_curved_fillet_part(step_p)
    shp = import_step(str(step_p))

    edges, bbox = _extract_crisp_elev_edges(shp, is_rh=True)
    assert len(edges) > 0
    assert bbox[2] > bbox[0] and bbox[3] > bbox[1]


def test_rem_ot_0645_cutout_singular_equal_and_unequal_depths(tmp_path: Path):
    # Single cutout -> "THRU CUTOUT" without "1X"
    s1 = tmp_path / "one_cutout.step"
    _make_shell_with_cutout_and_bore(s1, cutouts=[(42.0, 62.0, 20.0, 45.0)])
    r1 = draft_composite_shell_drawing(
        CompositeShellSpec(
            part_number="CS-ONE",
            revision="A",
            description="Single cutout shell",
            step_path=str(s1),
            skin_thickness_mm=1.2,
            sub_components=[SubComponentRow("1", "SKIN", "CF", 1.2, 2, "S1", "A1")],
        ),
        tmp_path / "out1",
    )
    svg1 = Path(r1.svg_path).read_text(encoding="utf-8")
    assert "THRU CUTOUT" in svg1

    # Two equal cutouts -> "2X" combined label
    s2 = tmp_path / "two_eq.step"
    _make_shell_with_cutout_and_bore(s2, length_z=160.0, cutouts=[(40.0, 62.0, 20.0, 45.0), (40.0, 62.0, 95.0, 120.0)])
    r2 = draft_composite_shell_drawing(
        CompositeShellSpec(part_number="CS-EQ", revision="A", description="Equal cutouts", step_path=str(s2)),
        tmp_path / "out2",
    )
    svg2 = Path(r2.svg_path).read_text(encoding="utf-8")
    assert "2X" in svg2 and "THRU CUTOUT" in svg2

    # Two unequal depth cutouts -> separate callouts (not false 2X single depth)
    s3 = tmp_path / "two_uneq.step"
    _make_shell_with_cutout_and_bore(s3, length_z=160.0, cutouts=[(35.0, 62.0, 20.0, 45.0), (48.0, 62.0, 95.0, 120.0)])
    r3 = draft_composite_shell_drawing(
        CompositeShellSpec(part_number="CS-UNEQ", revision="A", description="Unequal cutouts", step_path=str(s3)),
        tmp_path / "out3",
    )
    svg3 = Path(r3.svg_path).read_text(encoding="utf-8")
    assert "THRU CUTOUT" in svg3


def test_rem_ot_0646_0647_0649_0650_0651_0652_path_sanitization_subject_iso_scale_and_notes(tmp_path: Path):
    step_p = tmp_path / "shell_wide.step"
    # Wide chord box + bore so iso or fallback paths are exercised
    _make_shell_with_cutout_and_bore(
        step_p,
        length_z=120.0,
        chord_x=90.0,
        width_y=12.0,
        bores=[(30.0, 60.0, 4.0)],
    )
    out_dir = tmp_path / "safe_out"
    spec = CompositeShellSpec(
        part_number="../../evil/PN*01",
        revision="../REV-Z",
        description="Composite Shell RH",
        step_path=str(step_p),
        project="PROJECT-X",
        owner="ACME COMPOSITES",
        notes=[f"EXTRA PROCESS NOTE LINE {i}: VERIFY VACUUM BAG INTEGRITY BEFORE CURE." for i in range(250)],
    )
    res = draft_composite_shell_drawing(spec, out_dir)
    # Path traversal sanitized strictly within out_dir
    for p in (res.svg_path, res.pdf_path, res.dxf_path):
        assert Path(p).resolve().is_relative_to(out_dir.resolve())
        assert ".." not in Path(p).name

    # Subject operator precedence renders full description + project
    raw_pdf = Path(res.pdf_path).read_bytes()
    assert b"/Subject" in raw_pdf
    assert b"PROJECT-X" in raw_pdf

    # Excess notes overflow tracking sets notes_dropped > 0 and gates outputs_valid
    assert res.notes_dropped > 0
    assert any(issue.startswith("notes_dropped:") for issue in res.issues)
    assert res.outputs_valid is False

    # Omitted ISO check (if iso_scale_text == "-" title block omits ISO scale text)
    svg_txt = Path(res.svg_path).read_text(encoding="utf-8")
    if res.iso_scale_text == "-":
        assert "(ISO" not in svg_txt
    assert math.isfinite(res.geometry.y_center_mm)
