"""Regression tests for OT-W1-DRAWING-CYLINDRICAL-PY (REM-OT-0657, 0658, 0672, 0673, 0675, 0680)."""

from __future__ import annotations

import math

import pytest

from mfgr.drawing.cylindrical import (
    CylindricalShellSpec,
    HoopBandSpec,
    analyze_cylindrical_shell,
    compute_cylindrical_content_hash,
    draft_cylindrical_shell_sheet,
    extract_section_edges,
    write_cylindrical_shell_drawing,
)


def _make_tube_step(path, *, r_out=60.0, wall=2.0, length=400.0, slot_deg=0.0):
    from build123d import Align, Box, Cylinder, Location, export_step

    outer = Location((0.0, 0.0, 0.0), (0.0, 90.0, 0.0)) * Cylinder(
        r_out, length, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )
    inner = Location((0.0, 0.0, 0.0), (0.0, 90.0, 0.0)) * Cylinder(
        r_out - wall, length + 2.0, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )
    tube = outer - inner
    if slot_deg > 0.0:
        w_slot = 2.0 * r_out * math.sin(math.radians(slot_deg / 2.0))
        cutter = Location((length * 0.5, 0.0, r_out)) * Box(length * 0.5, max(w_slot, 0.5), 20.0)
        tube = tube - cutter
    export_step(tube, str(path))
    return path


def test_analyze_rejects_solid_cylinder_without_coaxial_inner_bore(tmp_path):
    from build123d import Align, Cylinder, Location, import_step, export_step

    solid_bar = Location((0.0, 0.0, 0.0), (0.0, 90.0, 0.0)) * Cylinder(
        50.0, 200.0, align=(Align.CENTER, Align.CENTER, Align.MIN)
    )
    p = tmp_path / "solid_bar.step"
    export_step(solid_bar, str(p))
    raw = import_step(str(p)).wrapped
    with pytest.raises(ValueError, match="no coaxial inner bore face"):
        analyze_cylindrical_shell(raw)


def test_extract_section_edges_distinguishes_nearly_closed_slot_from_full_ring(tmp_path):
    from build123d import import_step

    slotted_p = _make_tube_step(tmp_path / "tiny_slot.step", r_out=60.0, wall=2.0, length=400.0, slot_deg=3.0)
    raw = import_step(str(slotted_p)).wrapped
    sec_open = extract_section_edges(raw, 200.0, 60.0, 58.0)
    assert sec_open.is_closed_ring is False
    sec_closed = extract_section_edges(raw, 40.0, 60.0, 58.0)
    assert sec_closed.is_closed_ring is True


def test_band_check_applies_without_bare_spans_and_release_requires_verified_hash(tmp_path):
    step_p = _make_tube_step(tmp_path / "tube.step", r_out=60.0, wall=2.0, length=300.0, slot_deg=20.0)
    # Hoop band covers the entire barrel (bare_intact_spans is empty)
    spec_band = CylindricalShellSpec(
        step_path=step_p,
        part_number="EX-CYL-1",
        revision="A",
        description="Wound cylinder",
        material="CARBON",
        finish="TRIM",
        hoop_bands=[HoopBandSpec(0.0, 300.0, "FULL", 2.0, 2.2)],
        section_a_x=100.0,
    )
    with pytest.raises(ValueError, match="hoop reinforcement band"):
        draft_cylindrical_shell_sheet(spec_band)

    # Dummy checked_by/approved_by without hash/signer_record must NOT stamp RELEASED FOR PRODUCTION
    unverified = CylindricalShellSpec(
        step_path=step_p,
        part_number="../../bad/EX-CYL-2",
        revision="../A",
        description="Wound cylinder",
        material="CARBON",
        finish="TRIM",
        checked_by="Alice",
        approved_by="Bob",
    )
    res_unv, files = write_cylindrical_shell_drawing(unverified, tmp_path / "out", png_dpi=None)
    assert res_unv.release_status.startswith("PRE-RELEASE / CHECK PRINT")
    for p in files.values():
        assert p.resolve().is_relative_to((tmp_path / "out").resolve())
        assert ".." not in p.name

    # Verified SHA-256 + independent signers unlocks RELEASED FOR PRODUCTION
    verified = CylindricalShellSpec(
        step_path=step_p,
        part_number="EX-CYL-2",
        revision="A",
        description="Wound cylinder",
        material="CARBON",
        finish="TRIM",
        checked_by="Alice",
        approved_by="Bob",
    )
    h = compute_cylindrical_content_hash(verified)
    verified.content_hash = h
    verified.signer_record = {
        "checked_by": "Alice",
        "approved_by": "Bob",
        "rev": "A",
        "content_hash": h,
    }
    res_rel = draft_cylindrical_shell_sheet(verified)
    assert res_rel.release_status == "RELEASED FOR PRODUCTION"
