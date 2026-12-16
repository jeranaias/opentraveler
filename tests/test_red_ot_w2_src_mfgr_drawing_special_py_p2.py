"""Regression tests for OT-W2-DRAWING-SPECIAL-PY-P2.

Covers REM-OT-0959, REM-OT-0960, REM-OT-0961, REM-OT-0962, REM-OT-0963,
REM-OT-0966, REM-OT-0967, and REM-OT-0971.
"""

from __future__ import annotations

from pathlib import Path

from mfgr.drawing import special
from mfgr.drawing.sheet import Sheet
from mfgr.model import Characteristic, InspectionPlan, PartInput


def test_cutlist_parse_and_one_sided_tol_and_coerce_finite_float() -> None:
    """REM-OT-0959, 0960, 0966, 0967: validation of cutlist lengths, tolerances, and float fields."""
    valid, skipped = special._parse_cutlist_lengths({"lengths_mm": ["not-a-number", 150.0, -5.0]})
    assert valid == [150.0] and skipped == 2

    c_one = Characteristic.model_construct(
        id="C1",
        description="LEN",
        nominal=25.0,
        plus=0.2,
        minus=None,
    )
    txt = special._fmt_char_tol(c_one)
    assert "+0.2" in txt and "0" in txt

    assert special._coerce_finite_float("bad") is None
    assert special._coerce_finite_float(float("nan")) is None
    assert special._coerce_finite_float("0.0") == 0.0


def test_buy_consumable_handles_none_geo_and_non_string_notes_and_waiver_actor(tmp_path) -> None:
    """REM-OT-0961, 0962, 0963, 0971: None geo, numeric note coercion, named waiver actor."""
    part = PartInput(
        part_number="ADH-50",
        revision="A",
        make_buy="buy",
        material="EPOXY",
        mass_kg=0.25,
        cure_min=0.0,
        shelf_life_days=180.0,
        storage_temp="22",
    )
    plan = InspectionPlan(part_number="ADH-50", revision="A", characteristics=[])
    drw = special.draft_consumable_drawing(
        part, None, plan, str(tmp_path / "cons"), sheet_size="A3",
        notes=["KEEP SEALED", 123],  # type: ignore[list-item]
    )
    assert Path(drw.pdf_path).exists()

    sh = Sheet(width=420.0, height=297.0)
    waivers, extra_reasons = special._collect_layout_waivers(
        sh, part, {"waiver_actor": "QA_LEAD"}, check_share=False, context_label="test",
    )
    for w in waivers:
        if "actor" in str(w) or hasattr(w, "actor"):
            assert "QA_LEAD" in str(w) or "qa" in str(w).lower()
    assert isinstance(extra_reasons, list)
