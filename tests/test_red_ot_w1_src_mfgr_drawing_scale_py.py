"""Regression tests for OT-W1-DRAWING-SCALE-PY (REM-OT-0919, REM-OT-0920, REM-OT-0927)."""

from __future__ import annotations

from mfgr.drawing.scale import BrokenPartSpec, choose_sheet_and_scale, write_broken_part_sheet


def test_unknown_candidate_sheets_filtered_and_recorded_without_keyerror():
    ch = choose_sheet_and_scale(
        {"front": (120.0, 60.0)},
        layout="single",
        requested_sheet="A3",
        candidate_sheets=("BOGUS", "A3"),
    )
    assert ch.sheet_size == "A3"
    assert any(row.get("sheet") == "BOGUS" and row.get("error") == "unknown sheet size" for row in ch.tried)

    ch_all_bad = choose_sheet_and_scale(
        {"front": (120.0, 60.0)},
        layout="single",
        requested_sheet="A4",
        candidate_sheets=("NOT_A_SHEET",),
    )
    assert ch_all_bad.sheet_size in ("A4", "A3", "A2", "A1", "A0")


def test_empty_views_normalizes_invalid_requested_sheet():
    ch = choose_sheet_and_scale({}, requested_sheet="UNKNOWN_SZ")
    assert ch.sheet_size == "A3"
    assert "normalized unknown requested_sheet" in ch.note


def test_write_broken_part_sheet_sanitizes_traversal_components(tmp_path):
    spec = BrokenPartSpec(
        part_number="../../escape/PART",
        revision="../REV_A",
        description="Slender beam",
        material="6061-T6",
        finish="NONE",
        length_mm=1500.0,
        width_mm=24.0,
        height_mm=32.0,
    )
    out = tmp_path / "sub"
    _, paths = write_broken_part_sheet(spec, out)
    for p in paths.values():
        assert p.is_file()
        assert p.resolve().is_relative_to(out.resolve())
        assert ".." not in p.name
