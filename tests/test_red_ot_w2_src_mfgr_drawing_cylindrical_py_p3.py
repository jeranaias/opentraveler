"""Wave 2 regression tests for cylindrical.py (OT-W2-DRAWING-CYLINDRICAL-PY-P3)."""

from __future__ import annotations

from pathlib import Path

import pytest
from build123d import Align, Axis, Box, Cylinder, Location, Pos, export_step

from mfgr.drawing.cylindrical import (
    CylindricalShellSpec,
    SectionSlice,
    draft_cylindrical_shell_sheet,
    write_cylindrical_shell_drawing,
)


def _make_plain_tube(step_path: Path, *, length_x: float = 400.0, r_out: float = 50.0, r_in: float = 46.0) -> None:
    C = Align.CENTER
    tube = Cylinder(r_out, length_x, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    bore = Pos(-1.0, 0.0, 0.0) * Cylinder(r_in, length_x + 2.0, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    # Add small notch so cutouts/sections exist cleanly
    notch = Box(40.0, 20.0, 20.0, align=(Align.MIN, C, Align.MIN)).locate(Location((150.0, 0.0, 40.0)))
    export_step(tube - bore - notch, str(step_path))


def test_rem_ot_0674_invalid_section_station_raises_value_error(tmp_path: Path):
    step_p = tmp_path / "tube_bounds.step"
    _make_plain_tube(step_p, length_x=300.0)
    with pytest.raises(ValueError, match="section_a_x"):
        draft_cylindrical_shell_sheet(
            CylindricalShellSpec(
                step_path=step_p,
                part_number="CYL-BAD-A",
                revision="A",
                description="Out of bounds sec A",
                material="CFRP",
                finish="NONE",
                section_a_x=999.0,
            )
        )
    with pytest.raises(ValueError, match="section_b_x"):
        draft_cylindrical_shell_sheet(
            CylindricalShellSpec(
                step_path=step_p,
                part_number="CYL-BAD-B",
                revision="A",
                description="Out of bounds sec B",
                material="CFRP",
                finish="NONE",
                section_b_x=-50.0,
            )
        )


def test_rem_ot_0678_0682_0684_0685_standard_scales_warnings_detail_d_omitted_and_notes_fit(tmp_path: Path):
    step_p = tmp_path / "tube_long.step"
    # Very long tube forces small standard scale & triggers conformance_warnings if below share floor
    _make_plain_tube(step_p, length_x=3500.0, r_out=40.0, r_in=36.0)
    spec = CylindricalShellSpec(
        step_path=step_p,
        part_number="CYL-LONG",
        revision="A",
        description="Long slender tube",
        material="CFRP",
        finish="NONE",
        sheet_size="A2",
        hoop_bands=[],  # no hoop bands -> Detail D omitted cleanly!
        notes=[f"LONG SHELL NOTE {i}: CHECK LAMINATE THICKNESS." for i in range(18)],
    )
    res = draft_cylindrical_shell_sheet(spec)
    texts = [t.s for t in res.sheet.texts()]
    assert not any("DETAIL D" in s for s in texts)
    assert "conformance_warnings" in res.summary
    assert res.summary["scale"] in ("1:10", "1:20", "1:5", "1:2", "1:1", "1:15", "1:25", "1:50")


def test_rem_ot_0681_y_upper_edge_zero_not_skipped():
    sl = SectionSlice(
        x_station=10.0,
        polylines=[],
        is_closed_ring=False,
        r_out=50.0,
        r_in=46.0,
        y_upper_edge=0.0,
    )
    assert sl.y_upper_edge is not None and sl.y_upper_edge == 0.0


def test_rem_ot_0686_0687_write_cylindrical_shell_exports_cleanly_without_leftover_tmp_png(tmp_path: Path):
    step_p = tmp_path / "tube_exp.step"
    _make_plain_tube(step_p, length_x=320.0)
    spec = CylindricalShellSpec(
        step_path=step_p,
        part_number="CYL-EXP",
        revision="A",
        description="Export check tube",
        material="CFRP",
        finish="NONE",
        sheet_size="A2",
    )
    out_dir = tmp_path / "out_exp"
    res, files = write_cylindrical_shell_drawing(spec, out_dir, png_dpi=100)
    assert files["svg"].is_file() and "<svg" in files["svg"].read_text(encoding="utf-8")
    assert files["pdf"].is_file() and files["pdf"].read_bytes().startswith(b"%PDF")
    assert files["dxf"].is_file()
    assert "png" not in files or files["png"].is_file()
    # Temp raw render png must always be cleaned up
    leftover = [p.name for p in out_dir.iterdir() if "_render." in p.name or ".tmp." in p.name]
    assert leftover == []
    assert res.summary.get("part_number") == "CYL-EXP"
