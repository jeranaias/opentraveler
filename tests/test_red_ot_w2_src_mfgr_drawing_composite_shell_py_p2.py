"""Wave 2 regression tests for composite_shell.py (OT-W2-DRAWING-COMPOSITE-SHELL-PY-P2)."""

from __future__ import annotations

from pathlib import Path

from build123d import Align, Axis, Box, Cylinder, Location, export_step

from mfgr.drawing import composite_shell as cs
from mfgr.drawing.composite_shell import (
    CompositeShellSpec,
    SubComponentRow,
    _build_composite_shell_notes,
    draft_composite_shell_drawing,
)


def _simple_shell(step_path: Path, chord_x: float = 160.0, width_y: float = 16.0, length_z: float = 140.0) -> None:
    C = Align.CENTER
    s = Box(chord_x, width_y, length_z, align=(Align.MIN, Align.MIN, Align.MIN))
    s = s - Cylinder(5.0, width_y + 4.0, align=(C, C, C)).rotate(Axis.X, 90.0).locate(
        Location((40.0, width_y * 0.5, 70.0))
    )
    export_step(s, str(step_path))


def test_rem_ot_0653_notes_interpolate_component_count_and_skin_thickness(tmp_path: Path):
    step_p = tmp_path / "shell_notes.step"
    _simple_shell(step_p)
    spec = CompositeShellSpec(
        part_number="CS-NOTES",
        revision="B",
        description="Notes interpolation test",
        step_path=str(step_p),
        mass_kg=0.45,
        skin_thickness_mm=0.85,
        sub_components=[
            SubComponentRow("1", "RH SKIN", "M1", 0.85, 2, "S1", "A1"),
            SubComponentRow("2", "WEB", "M2", 1.5, 3, "S1", "A2"),
        ],
    )
    res = draft_composite_shell_drawing(spec, tmp_path / "out_notes")
    notes = _build_composite_shell_notes(spec, res.geometry)
    joined = "\n".join(notes)
    assert "5" in joined  # sum(r.qty) == 2 + 3
    assert "0.85" in joined

    # Empty sub_components fallback still mentions laminate thickness cleanly
    spec_empty = CompositeShellSpec(
        part_number="CS-EMPTY-BOM",
        revision="A",
        description="Empty BOM shell",
        step_path=str(step_p),
        mass_kg=0.45,
        skin_thickness_mm=1.15,
        sub_components=[],
    )
    notes_empty = _build_composite_shell_notes(spec_empty, res.geometry)
    assert any("1.15" in ln for ln in notes_empty)


def test_rem_ot_0654_0655_0656_outputs_valid_warp_fwd_fallback_and_issue_gating(tmp_path: Path, monkeypatch):
    step_p = tmp_path / "wide_shell.step"
    # Wide plan geometry exercises _draw_warp_and_fwd fallback inside main bay
    _simple_shell(step_p, chord_x=220.0, width_y=12.0, length_z=140.0)
    spec = CompositeShellSpec(
        part_number="CS-VALID",
        revision="A",
        description="Wide composite shell",
        step_path=str(step_p),
        owner="ACME",
    )
    res = draft_composite_shell_drawing(spec, tmp_path / "out_ok")
    assert res.outputs_valid is True
    assert isinstance(res.lint_ok, bool)
    assert isinstance(res.lint_findings, list)
    assert res.notes_dropped == 0
    assert res.issues == []

    svg_txt = Path(res.svg_path).read_text(encoding="utf-8")
    assert "FWD" in svg_txt
    assert "WARP" in svg_txt

    # Force a sub-2.50mm text or ellipsis via write_svg wrapper -> outputs_valid flips False
    orig_write_svg = cs.write_svg

    def _inject_small_text(sh, path):
        from mfgr.drawing.sheet import Text
        sh.add(Text(100.0, 100.0, "TOO SMALL...", 1.8))
        orig_write_svg(sh, path)

    monkeypatch.setattr(cs, "write_svg", _inject_small_text)
    res_bad = draft_composite_shell_drawing(spec, tmp_path / "out_bad")
    assert res_bad.outputs_valid is False
    assert any(i.startswith("sub_2_5mm_text:") for i in res_bad.issues)
    assert any(i.startswith("ellipsis_truncation:") for i in res_bad.issues)
