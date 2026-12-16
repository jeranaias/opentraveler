"""Wave 2 regression tests for cylindrical.py (OT-W2-DRAWING-CYLINDRICAL-PY-P1)."""

from __future__ import annotations

from pathlib import Path

from build123d import Align, Axis, Box, Cylinder, Location, Pos, export_step

from mfgr.drawing.cylindrical import (
    CylindricalShellSpec,
    RevisionRow,
    SectionExtractionError,
    analyze_cylindrical_shell,
    draft_cylindrical_shell_sheet,
    extract_section_edges,
)


def _read_ocp(step_path: Path):
    from OCP.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    reader.ReadFile(str(step_path))
    reader.TransferRoots()
    return reader.OneShape()


def _make_slotted_tube(
    step_path: Path,
    *,
    length_x: float = 400.0,
    r_out: float = 50.0,
    r_in: float = 46.0,
    symmetric_slots: bool = True,
    asymmetric_top_cutout: bool = False,
) -> None:
    C = Align.CENTER
    tube = Cylinder(r_out, length_x, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    bore = Pos(-1.0, 0.0, 0.0) * Cylinder(r_in, length_x + 2.0, align=(C, C, Align.MIN)).rotate(Axis.Y, 90.0)
    part = tube - bore
    # Top cutout: offset off Y=0 when asymmetric_top_cutout=True
    cy0, cy1 = (5.0, 22.0) if asymmetric_top_cutout else (-15.0, 15.0)
    top_cut = Box(80.0, cy1 - cy0, 30.0, align=(Align.MIN, Align.MIN, Align.MIN)).locate(Location((120.0, cy0, 35.0)))
    part = part - top_cut
    # Side slots: +Y always present; -Y present only when symmetric_slots=True
    part = part - Box(60.0, 30.0, 24.0, align=(Align.MIN, Align.MIN, C)).locate(Location((240.0, 35.0, 0.0)))
    if symmetric_slots:
        part = part - Box(60.0, 30.0, 24.0, align=(Align.MIN, Align.MAX, C)).locate(Location((240.0, -35.0, 0.0)))
    export_step(part, str(step_path))


def test_rem_ot_0663_date_resolution_and_provenance(tmp_path: Path):
    step_p = tmp_path / "tube.step"
    _make_slotted_tube(step_p)

    # Explicit spec date wins
    res_spec = draft_cylindrical_shell_sheet(
        CylindricalShellSpec(
            step_path=step_p,
            part_number="CYL-D1",
            revision="A",
            description="Tube",
            material="CFRP",
            finish="NONE",
            date="2026-03-15",
        )
    )
    assert res_spec.summary.get("date") == "2026-03-15"
    assert res_spec.summary.get("date_provenance") == "spec.date"

    # Revision row fallback when spec.date is None
    res_rev = draft_cylindrical_shell_sheet(
        CylindricalShellSpec(
            step_path=step_p,
            part_number="CYL-D2",
            revision="B",
            description="Tube",
            material="CFRP",
            finish="NONE",
            revisions=[RevisionRow("B", "ALL", "UPDATED CUTOUT", "2026-04-01", "QA")],
        )
    )
    assert res_rev.summary.get("date") == "2026-04-01"
    assert res_rev.summary.get("date_provenance") == "revisions"


def test_rem_ot_0661_0660_0664_0662_symmetry_kd_tree_intact_spans_and_asymmetric_top(tmp_path: Path):
    step_sym = tmp_path / "sym.step"
    _make_slotted_tube(step_sym, symmetric_slots=True, asymmetric_top_cutout=False)
    geo_sym = analyze_cylindrical_shell(_read_ocp(step_sym))
    assert geo_sym.side_slots and all(s.symmetric for s in geo_sym.side_slots)
    assert len(geo_sym.intact_ring_spans) >= 2

    step_asym = tmp_path / "asym.step"
    _make_slotted_tube(step_asym, symmetric_slots=False, asymmetric_top_cutout=True)
    geo_asym = analyze_cylindrical_shell(_read_ocp(step_asym))
    assert geo_asym.side_slots and all(not s.symmetric for s in geo_asym.side_slots)
    # Asymmetric top cutout must drop "SYM BL 0" label in drafted sheet
    res_asym = draft_cylindrical_shell_sheet(
        CylindricalShellSpec(
            step_path=step_asym,
            part_number="CYL-ASYM",
            revision="A",
            description="Asym tube",
            material="CFRP",
            finish="NONE",
        )
    )
    texts = [t.s for t in res_asym.sheet.texts()]
    assert not any("SYM BL 0" in s and "TOP" in s for s in texts)


def test_rem_ot_0659_0665_0670_section_extraction_errors_zero_bore_and_equatorial_split(tmp_path: Path):
    step_p = tmp_path / "sec_tube.step"
    _make_slotted_tube(step_p)
    shp = _read_ocp(step_p)

    # Cut plane strictly outside solid bounds must raise SectionExtractionError
    try:
        extract_section_edges(shp, x_station=9999.0, r_out=50.0, r_in=46.0)
        raise AssertionError("Expected SectionExtractionError for empty cut plane")
    except SectionExtractionError:
        pass

    # Solid r_in <= 0 must not divide by zero when classifying full/partial ring
    sec_solid = extract_section_edges(shp, x_station=50.0, r_out=50.0, r_in=0.0)
    assert sec_solid.polylines

    # Normal section slice splits equatorial z == 0 cleanly
    sec_ok = extract_section_edges(shp, x_station=50.0, r_out=50.0, r_in=46.0)
    assert sec_ok.is_closed_ring is True
