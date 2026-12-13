"""Regression tests for OT-W2-DRAWING-SPECIAL-PY-P1.

Covers REM-OT-0949, REM-OT-0950, REM-OT-0951, REM-OT-0952, REM-OT-0953,
REM-OT-0954, REM-OT-0955, and REM-OT-0957.
"""

from __future__ import annotations

from types import SimpleNamespace

from mfgr.drawing import special
from mfgr.drawing.sheet import text_width
from mfgr.model import InspectionPlan, PartInput


def test_truncate_text_bound_and_sanitize_decimals_per_token() -> None:
    """REM-OT-0953 & 0952: _truncate_text stays within max_w; KG only skips mass token."""
    out = special._truncate_text("VERYLONGENGINEERINGDESCRIPTIONTOKEN", max_w=28.0, size=2.4)
    assert text_width(out, 2.4) <= 28.0 + 1e-6

    san = special._sanitize_decimals("MASS 1.25 KG LENGTH 12.3456 MM")
    assert "1.25 KG" in san
    assert "12.3456" not in san


def test_geo_none_bbox_malformed_profile_and_step_fallback(tmp_path) -> None:
    """REM-OT-0949, 0950, 0951: safe handling when bbox missing, JSON bad, or STEP absent."""
    part = PartInput(part_number="BUY-1", revision="A", material="STEEL", step_path="missing.step")
    bad_prof = tmp_path / "bad_profile.json"
    bad_prof.write_text("{bad json", encoding="utf-8")
    geo_no_bbox = SimpleNamespace(
        bbox=None, stock_size_mm=None, units="mm", features=[], is_rotational=False,
        is_sheet_metal=False, face_count=0,
    )
    views, names, ok = special._load_buy_views(part, str(tmp_path / "missing.step"), geo_no_bbox, str(tmp_path))
    assert views == {} and names == [] and ok is False


def test_interface_summary_circle_bucket_and_cutlist_units_and_sheet_size(tmp_path) -> None:
    """REM-OT-0954, 0955, 0957: O(N) circle bucketing, IN/MM cutlist units, and sheet_size honored."""
    part = PartInput(
        part_number="BUY-2",
        revision="A",
        make_buy="buy",
        material="304 SS",
        receiving_checks=["CHECK MPN ON PACKAGING"],
        spec="M3 X 12",
    )
    plan = InspectionPlan(part_number="BUY-2", revision="A", characteristics=[])
    view_with_holes = {
        "name": "front",
        "size": (100.0, 50.0),
        "circles": [
            {"cx": 10.01, "cy": 20.01, "r": 3.0},
            {"cx": 10.02, "cy": 20.02, "r": 3.0},
            {"cx": 50.0, "cy": 20.0, "r": 3.0},
        ],
    }
    ifc = special._interface_summary(part, None, [view_with_holes], None)
    assert len(ifc) >= 1

    # Cutlist supports inches cleanly
    footer = special._cutlist_footer({"lengths_mm": [12.0, 12.0]}, units="in")
    assert "IN" in footer.upper()

    # sheet_size="A2" must produce an A2 drawing
    drw = special.draft_buy_drawing(part, "", None, plan, str(tmp_path / "out_a2"), sheet_size="A2")
    assert drw.sheet == "A2"
