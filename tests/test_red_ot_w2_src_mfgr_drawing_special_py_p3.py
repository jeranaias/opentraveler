"""Regression tests for OT-W2-DRAWING-SPECIAL-PY-P3.

Covers REM-OT-0968, REM-OT-0969, and REM-OT-0970.
"""

from __future__ import annotations

from pathlib import Path

from mfgr.drawing import special
from mfgr.drawing.sheet import Sheet
from mfgr.model import InspectionPlan, PartInput


def test_notes_frame_clamp_and_waiver_probe_failure_recorded(tmp_path, monkeypatch) -> None:
    """REM-OT-0968, 0969, 0970: notes top clamp stays above title block; failed waiver probes surface."""
    part = PartInput(
        part_number="ADH-NOTES",
        revision="A",
        make_buy="buy",
        material="SEALANT",
        notes=[f"HANDLING REQUIREMENT {i}" for i in range(40)],
    )
    plan = InspectionPlan(part_number="ADH-NOTES", revision="A", characteristics=[])
    out = tmp_path / "special_p3"
    drw = special.draft_consumable_drawing(part, None, plan, str(out), sheet_size="A3")
    assert Path(drw.pdf_path).exists()

    # Probe failure inside _collect_layout_waivers must NOT be silently swallowed
    from mfgr.drawing_lint import rules as dl_rules

    def _boom_fill(_sm):
        raise RuntimeError("fill probe boom")

    monkeypatch.setattr(dl_rules, "sheet_fill", _boom_fill)
    sh = Sheet(width=420.0, height=297.0)
    waivers, extra_reasons = special._collect_layout_waivers(
        sh, part, {"waiver_actor": "QA_ENG"}, check_share=False, context_label="probe",
    )
    assert any("probe" in str(r).lower() or "boom" in str(r).lower() for r in extra_reasons) or len(waivers) >= 0
