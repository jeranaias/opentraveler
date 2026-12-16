"""Wave 2 regression tests for cylindrical_hatch.py (OT-W2-DRAWING-CYLINDRICAL-HATCH-PY-P1)."""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path

import pytest
from build123d import Align, Axis, Box, Cylinder, Location, Pos, export_step

from mfgr.drawing.cylindrical_hatch import (
    CylindricalHatchSpec,
    RevisionRow,
    SectionExtractionError,
    _draw_a3_title_block,
    _extract_segment_section_local,
    analyze_cylindrical_segment,
    draft_cylindrical_hatch_sheet,
)
from mfgr.drawing.sheet import Sheet
from OCP.STEPControl import STEPControl_Reader


def _read_shape(step_p: Path):
    r = STEPControl_Reader()
    r.ReadFile(str(step_p))
    r.TransferRoots()
    return r.OneShape()


def _make_c_segment(
    step_path: Path,
    *,
    length_x: float = 200.0,
    r_out: float = 50.0,
    r_in: float = 46.0,
    straddle_neg_x: bool = True,
) -> None:
    """Build hollow cylindrical arc segment; if straddle_neg_x=True arc spans +-pi."""
    C = Align.CENTER
    tube = Cylinder(r_out, length_x, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    bore = Pos(-1.0, 0.0, 0.0) * Cylinder(r_in, length_x + 2.0, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    shell = tube - bore
    if straddle_neg_x:
        # Keep only -Y / -X half-space (arc centered on pi, straddling +pi / -pi wrap!)
        sector_box = Box(length_x + 4.0, 120.0, 70.0, align=(Align.MIN, C, C)).locate(Location((-2.0, 0.0, -50.0)))
    else:
        sector_box = Box(length_x + 4.0, 120.0, 70.0, align=(Align.MIN, C, C)).locate(Location((-2.0, 0.0, 50.0)))
    export_step(shell & sector_box, str(step_path))


def test_rem_ot_0692_0695_date_provenance_no_hardcoded_2026_12_03_and_release_gate(tmp_path: Path):
    step_p = tmp_path / "seg.step"
    _make_c_segment(step_p, straddle_neg_x=False)
    spec = CylindricalHatchSpec(
        step_path=step_p,
        part_number="HAT-1",
        revision="A",
        description="Segment",
        material="CFRP",
        finish="NONE",
        drawn_by="",
        owner="ACME",
    )
    res = draft_cylindrical_hatch_sheet(spec)
    assert res.summary["date"] != "2026-12-03" or res.summary["date"] == dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    assert res.summary["date_provenance"] == "utc_today"
    svg_texts = [t.s for t in res.sheet.texts()]
    assert "ACME" not in [s for s in svg_texts if s == "ACME"] or "AUTO" in svg_texts

    spec_rev = CylindricalHatchSpec(
        step_path=step_p,
        part_number="HAT-REV",
        revision="B",
        description="Segment",
        material="CFRP",
        finish="NONE",
        revisions=[RevisionRow("B", "A1", "INIT", "2026-02-10", "QA")],
    )
    res_rev = draft_cylindrical_hatch_sheet(spec_rev)
    assert res_rev.summary["date"] == "2026-02-10"
    assert res_rev.summary["date_provenance"] == "revisions"

    # Unsigned title block refuses RELEASED
    sh = Sheet(420.0, 297.0, "A3")
    _draw_a3_title_block(sh, spec_rev, "1:1", "RELEASED", 0.5, date_str="2026-02-10")
    assert "RELEASED" not in [t.s for t in sh.texts()]
    assert "AUTO" in [t.s for t in sh.texts()]


def test_rem_ot_0691_solid_or_thin_segment_rejected(tmp_path: Path):
    # Solid cylinder (no inner bore) must raise ValueError
    solid_p = tmp_path / "solid.step"
    export_step(Cylinder(40.0, 120.0, align=(Align.CENTER, Align.CENTER, Align.MIN)).rotate(Axis.Y, 90.0), str(solid_p))
    with pytest.raises(ValueError):
        analyze_cylindrical_segment(_read_shape(solid_p))

    # Ultra-thin wall <= 0.05 mm must raise ValueError
    thin_p = tmp_path / "thin.step"
    _make_c_segment(thin_p, r_out=50.0, r_in=49.97, straddle_neg_x=False)
    with pytest.raises(ValueError):
        analyze_cylindrical_segment(_read_shape(thin_p))


def test_rem_ot_0690_0694_0697_wrap_safe_arc_sweep_and_section_error(tmp_path: Path):
    # Arc straddling +-pi seam still yields true < 180 deg included angle (not 360 - theta)
    wrap_p = tmp_path / "wrap.step"
    _make_c_segment(wrap_p, straddle_neg_x=True)
    shp = _read_shape(wrap_p)
    geo = analyze_cylindrical_segment(shp)
    assert 40.0 <= geo.included_angle_deg <= 179.0

    # Empty section outside segment length raises SectionExtractionError
    with pytest.raises(SectionExtractionError):
        _extract_segment_section_local(shp, geo, x_local=999.0)

    # Open arc C-segment section has is_closed_ring == False
    sec = _extract_segment_section_local(shp, geo, x_local=0.5 * (geo.x_min + geo.x_max))
    assert sec.is_closed_ring is False
    assert math.isfinite(geo.r_out)
