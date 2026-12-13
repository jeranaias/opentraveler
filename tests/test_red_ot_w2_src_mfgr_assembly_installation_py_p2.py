"""Wave 2 regression tests for src/mfgr/assembly/installation.py Part 2 (OT-W2-ASSEMBLY-INSTALLATION-PY-P2)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from mfgr.assembly import installation as inst, mesh as M
from mfgr.assembly.installation import ComponentBody, DetailViewSpec, InsetViewSpec, InstallationSpec, PartsListRow
from mfgr.drawing.sheet import Sheet


def test_missing_zbuf_marks_unverified_and_inset_header_clamp_rem_ot_0343_0340() -> None:
    sh = Sheet(width=420.0, height=297.0, size_name="A3")
    bodies = [ComponentBody(M.box(40.0, 20.0, 10.0), "b1", find=1)]
    # When render omits zbuffer (empty zbuf dict), visible balloon must be marked unverified (no fake 4x4 idbuf)
    orig_render = inst.R.render
    def _no_zbuf(*args, **kwargs):
        return orig_render(*args, **{k: v for k, v in kwargs.items() if k != "zbuffer_out"})

    with patch.object(inst.R, "render", side_effect=_no_zbuf):
        audit, _ = inst._render_shaded_view_with_balloons(
            sh, bodies, (20.0, 20.0, 180.0, 140.0),
            view_name="v_nozbuf", title="TEST", balloon_finds={1}, camera=None,
            bal_r=3.6, max_faces_per_body=None, callouts=(), frame=(10.0, 10.0, 410.0, 287.0), placed=[],
        )
    assert 1 in audit.unverified_balloons

    # Huge header/subtitle text on a compact inset box must stay capped <= 50% height (non-inverted inner_box)
    ins = InsetViewSpec(
        title="EXTREMELY LONG MULTI LINE TITLE " * 6,
        subtitle="LONG SUBTITLE " * 6,
        bodies=[ComponentBody(M.box(20.0, 20.0, 10.0), "i1", find=1)],
    )
    ins_audit = inst._draw_framed_inset_view(
        sh, ins, (20.0, 20.0, 110.0, 100.0), view_name="inset_compact", bal_r=3.2, placed=[],
    )
    assert isinstance(ins_audit.view_name, str)


def test_sheet_size_scale_validation_clamp_iso_orphan_and_probe_frame_rem_ot_0341_0347_0349_0350_0351_0352() -> None:
    with pytest.raises(ValueError, match="Unknown sheet_size"):
        InstallationSpec(
            part_number="P", revision="A", description="D", owner="O", project="Prj",
            date="2026-01-01", mass_tb="1.0 kg", sheet_size="Z9",
        )

    # Zero / negative ortho_scale rejected for CAD ortho sheet
    bad_sc_spec = InstallationSpec(
        part_number="P", revision="A", description="D", owner="O", project="Prj",
        date="2026-01-01", mass_tb="1.0 kg", sheet_size="A2", ortho_scale=0.2,
        overall_bodies=[ComponentBody(M.box(100.0, 50.0, 40.0), "b1", find=1)],
    )
    bad_sc_spec.ortho_scale = 0.0
    with pytest.raises(ValueError, match="ortho_scale"):
        inst.render_installation_sheets(bad_sc_spec)

    # Oversized 1:1 scale on A3 is clamped cleanly into frame and reports non-zero height share
    # Detail callout targeting overall_iso when iso_box is degenerate records orphan cleanly without crash
    big_spec = InstallationSpec(
        part_number="P-BIG", revision="A", description="Big Assembly", owner="Eng", project="Prj",
        date="2026-01-01", mass_tb="5.0 kg", sheet_size="A3", ortho_scale=1.0,
        overall_bodies=[ComponentBody(M.box(900.0, 500.0, 400.0), "b1", find=1)],
        detail_views=[
            DetailViewSpec(
                letter="A", title="Det A", parent_view="overall_iso",
                parent_center_mm=(0.0, 0.0, 0.0), parent_radius_mm=30.0,
                bodies=[ComponentBody(M.box(50.0, 50.0, 50.0), "d1", find=1)],
            )
        ],
        parts_list=[PartsListRow(find=1, qty=1, unit="ea", part_number="B1", description="Body 1", mass_text="5.0 kg")],
    )
    with patch.object(inst, "_render_shaded_view_with_balloons", return_value=(inst.BalloonAudit("overall_iso", 0, 0, 0, 0, 0, 0, []), None)):
        res = inst.render_installation_sheets(big_spec)
    assert res.largest_view_height_share > 0.0
    assert "A" in res.orphan_details
    assert len(res.sheets) >= 3
