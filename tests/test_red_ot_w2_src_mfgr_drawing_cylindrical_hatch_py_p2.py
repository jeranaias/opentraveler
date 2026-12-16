"""Wave 2 regression tests for cylindrical_hatch.py (OT-W2-DRAWING-CYLINDRICAL-HATCH-PY-P2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from build123d import Align, Axis, Box, Cylinder, Location, Pos, export_step

from mfgr.drawing.cylindrical_hatch import (
    CylindricalHatchSpec,
    _draw_a3_revision_block,
    _extract_bom_wall_mm,
    _resolve_material_density_g_cm3,
    draft_cylindrical_hatch_from_part,
    draft_cylindrical_hatch_sheet,
    write_cylindrical_hatch_drawing,
)
from mfgr.drawing.sheet import Sheet
from mfgr.model import BBox, PartGeometry, PartInput, StockKind, Vec3


def _make_hatch_seg(step_path: Path, *, length_x: float = 180.0, r_out: float = 48.0, r_in: float = 44.0) -> None:
    C = Align.CENTER
    tube = Cylinder(r_out, length_x, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    bore = Pos(-1.0, 0.0, 0.0) * Cylinder(r_in, length_x + 2.0, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    sector = Box(length_x + 4.0, 110.0, 65.0, align=(Align.MIN, C, Align.MIN)).locate(Location((-2.0, 0.0, 20.0)))
    export_step((tube - bore) & sector, str(step_path))


def test_rem_ot_0699_0693_revision_block_width_validation_and_frame_clamp():
    sh = Sheet(420.0, 297.0, "A3")
    with pytest.raises(ValueError):
        _draw_a3_revision_block(sh, [], width=60.0)
    rect = _draw_a3_revision_block(sh, [], width=180.0, max_height=40.0)
    assert rect[2] - rect[0] <= 180.0 + 1e-6
    assert rect[3] - rect[1] <= 40.0 + 1e-6


def test_rem_ot_0705_0706_material_density_and_bom_wall_parsing():
    # Option override beats material keywords
    assert _resolve_material_density_g_cm3("CFRP", {"density_g_cm3": 1.62}) == pytest.approx(1.62)
    # Material keywords map cleanly
    d_al = _resolve_material_density_g_cm3("6061-T6 Aluminum", {})
    assert 2.6 <= d_al <= 2.85

    # Unit-aware BOM wall parsing ignores OD/ID tokens
    assert _extract_bom_wall_mm("CF tube OD 100mm ID 92mm 1.8 mm wall") == pytest.approx(1.8)
    assert _extract_bom_wall_mm("Tube 0.08 in wall thickness") == pytest.approx(0.08 * 25.4)
    assert _extract_bom_wall_mm("Carbon tube OD 96mm ID 92mm") is None


def test_rem_ot_0700_0698_0708_0696_0707_0704_hatch_sheet_scale_bounds_export_and_from_part(tmp_path: Path):
    step_p = tmp_path / "hatch_seg.step"
    _make_hatch_seg(step_p)
    spec = CylindricalHatchSpec(
        step_path=step_p,
        part_number="HAT-FULL",
        revision="A",
        description="A3 Hatch Segment",
        material="Filament-wound CFRP",
        finish="NONE",
        sheet_size="A3",
    )
    res = draft_cylindrical_hatch_sheet(spec)
    assert "plan_scale_fits" in res.summary
    assert "iso_scale_fits" in res.summary
    for t in res.sheet.texts():
        bb = t.bbox()
        assert bb[0] >= 0.0 and bb[2] <= 420.0 + 1.0
        assert bb[1] >= 0.0 and bb[3] <= 297.0 + 1.0

    out_dir = tmp_path / "out_hatch"
    _, files = write_cylindrical_hatch_drawing(spec, out_dir, png_dpi=96)
    assert files["pdf"].read_bytes().startswith(b"%PDF")
    assert [p for p in out_dir.iterdir() if ".tmp." in p.name] == []

    # draft_cylindrical_hatch_from_part avoids hardcoded "2026-12-03"
    part = PartInput(
        part_number="HAT-PART",
        revision="A",
        description="Segment part",
        material="CFRP",
        finish="NONE",
        step_path=str(step_p),
    )
    geo = PartGeometry(
        source_file=str(step_p),
        bbox=BBox(min=Vec3(x=0.0, y=-48.0, z=20.0), max=Vec3(x=180.0, y=48.0, z=48.0)),
        volume_mm3=5000.0,
        surface_area_mm2=2000.0,
        face_count=10,
        is_rotational=True,
        is_sheet_metal=False,
        stock=StockKind.tube,
        stock_size_mm=(180.0, 96.0, 28.0),
        removed_volume_mm3=0.0,
        features=[],
    )
    dwg = draft_cylindrical_hatch_from_part(part, str(step_p), geo, None, str(tmp_path / "out_part"))
    svg_txt = Path(dwg.svg_path).read_text(encoding="utf-8")
    assert "HAT-PART" in svg_txt
    assert "2026-12-03" not in svg_txt
