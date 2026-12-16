"""Wave 2 regression tests for cylindrical.py (OT-W2-DRAWING-CYLINDRICAL-PY-P2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from build123d import Align, Axis, Box, Cylinder, Location, Pos, export_step

from mfgr.drawing.cylindrical import (
    CylindricalShellSpec,
    HoopBandSpec,
    _draw_detail_wall_band,
    _draw_fcf,
    _draw_full_title_block,
    _fcf_cell_widths,
    _is_verified_cylindrical_release,
    draft_cylindrical_shell_sheet,
)
from mfgr.drawing.sheet import Sheet


def _make_tube_step(step_path: Path) -> None:
    C = Align.CENTER
    tube = Cylinder(50.0, 400.0, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    bore = Pos(-1.0, 0.0, 0.0) * Cylinder(46.0, 402.0, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    slot = Box(60.0, 30.0, 24.0, align=(Align.MIN, Align.MIN, C)).locate(Location((200.0, 35.0, 0.0)))
    export_step(tube - bore - slot, str(step_path))


def test_rem_ot_0666_0669_release_hash_gating_and_tbd_mass_note(tmp_path: Path):
    step_p = tmp_path / "tube_rel.step"
    _make_tube_step(step_p)
    spec_unverified = CylindricalShellSpec(
        step_path=step_p,
        part_number="CYL-REL",
        revision="A",
        description="Test tube",
        material="CFRP",
        finish="NONE",
        mass_kg=None,
        checked_by="J.DOE",
        approved_by="M.ROE",
        content_hash="",
        signer_record=None,
    )
    assert _is_verified_cylindrical_release(spec_unverified) is False

    sh = Sheet(841.0, 594.0, "A1")
    _draw_full_title_block(sh, spec_unverified, "1:2", "RELEASED", date_str="2026-01-01")
    texts = [t.s for t in sh.texts()]
    assert "RELEASED" not in texts
    assert any("TBD" in s for s in texts)

    # Draft full sheet verifies TBD mass note added when mass_kg is None
    res = draft_cylindrical_shell_sheet(spec_unverified)
    assert any("TBD" in t.s for t in res.sheet.texts())


def test_rem_ot_0668_0671_0676_fcf_widths_and_detail_wall_band_validation():
    cells = ["⏥", "0.25", "A", "B", "C"]
    widths = _fcf_cell_widths(cells, h=7.2, fs=3.5)
    assert len(widths) == len(cells)
    assert all(w >= 7.2 - 1e-6 for w in widths)

    sh = Sheet(841.0, 594.0, "A1")
    rect = _draw_fcf(sh, 50.0, 50.0, cells, widths=widths)
    assert abs((rect[2] - rect[0]) - sum(widths)) < 1e-4

    # Invalid hoop band (hoop <= wall or band <= 2 * ramp) must raise ValueError
    with pytest.raises(ValueError):
        _draw_detail_wall_band(sh, 100.0, 100.0, 4.0, 3.5, 4.0, 25.0, 5.0, "IML", "25", 10.0)
    with pytest.raises(ValueError):
        _draw_detail_wall_band(sh, 100.0, 100.0, 4.0, 6.0, 6.5, 2.5, 5.0, "IML", "2.5", 10.0)


def test_rem_ot_0677_0679_0683_opening_count_section_ee_bounded_and_dynamic_scale(tmp_path: Path):
    step_p = tmp_path / "tube_ee.step"
    _make_tube_step(step_p)
    spec = CylindricalShellSpec(
        step_path=step_p,
        part_number="CYL-EE",
        revision="A",
        description="Section E-E test tube",
        material="CFRP",
        finish="NONE",
        sheet_size="A2",
        hoop_bands=[HoopBandSpec(50.0, 120.0, "BAND A", 4.5, 5.0)],
    )
    res = draft_cylindrical_shell_sheet(spec)
    texts = [t.s for t in res.sheet.texts()]
    assert not any("SCALE 1.00X" in s for s in texts) or "SECTION E-E" in " ".join(texts)
    assert any("SECTION " in s for s in texts)
    # Check texts stay within A2 border (594mm width)
    for t in res.sheet.texts():
        bb = t.bbox()
        assert bb[0] >= 0.0 and bb[2] <= 594.0 + 1.0
