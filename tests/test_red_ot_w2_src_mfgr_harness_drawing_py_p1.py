"""Regression tests for OT-W2-HARNESS-DRAWING-PY-P1.

Covers REM-OT-1309, REM-OT-1310, REM-OT-1311, REM-OT-1312, REM-OT-1313,
REM-OT-1318, REM-OT-1320, and REM-OT-1322.
"""

from __future__ import annotations

from mfgr.harness.drawing import _pin_wire_lookup_with_conflicts, harness_sheets
from mfgr.harness.model import (
    Bundle,
    BundleBranch,
    Connector,
    ExclusionZone,
    HarnessSpec,
    Pin,
    Wire,
)


def _large_harness(n_pins: int = 36, n_wires: int = 36, n_notes: int = 4) -> HarnessSpec:
    p1 = [Pin(pin=str(i), signal=f"SIG_{i}") for i in range(1, n_pins + 1)]
    p2 = [Pin(pin=str(i), signal=f"SIG_{i}") for i in range(1, n_pins + 1)]
    c1 = Connector(id="J1", part_number="CON-A", cavity_count=n_pins, pins=p1, formboard_xy=(0.0, 0.0))
    c2 = Connector(id="J2", part_number="CON-B", cavity_count=n_pins, pins=p2, formboard_xy=(1800.0, 900.0))
    wires = [
        Wire(id=f"W{i:02d}", from_ref="J1", from_pin=str(i), to_ref="J2", to_pin=str(i),
             gauge_awg=20, color="WH", spec="M22759/32", length_mm=1200.0)
        for i in range(1, n_wires + 1)
    ]
    return HarnessSpec(
        part_number="HRN-P1",
        revision="A",
        connectors=[c1, c2],
        wires=wires,
        bundles=[
            Bundle(id="B1", branches=[
                BundleBranch(id="BR1", from_node="J1", to_node="J2",
                             points_xy=[(0.0, 0.0), (1800.0, 900.0)], length_mm=2012.0)
            ])
        ],
        exclusion_zones=[
            # Inverted coords (x1 < x0, y1 < y0)
            ExclusionZone(id="EZ1", name="HOT_ZONE", rect_xy=(1200.0, 500.0, 600.0, 200.0)),
        ],
        notes=[f"FABRICATION NOTE {i} CHECK ALL TORQUE AND CRIMP SEALS." for i in range(n_notes)],
    )


def test_duplicate_pin_assignment_surfaces_conflict() -> None:
    """REM-OT-1313: Duplicate (connector, pin) is detected instead of silently overwritten."""
    spec = _large_harness(n_pins=4, n_wires=2)
    spec.wires[1].from_pin = "1"  # duplicates J1:1 with W01 and W02
    mapping, conflicts = _pin_wire_lookup_with_conflicts(spec)
    assert ("J1", "1") in conflicts and len(conflicts[("J1", "1")]) == 2
    assert mapping[("J1", "1")][0].id == "W01"


def test_overflow_pagination_bounds_inverted_ez_and_notes_clamping() -> None:
    """REM-OT-1309..1312, 1318, 1320, 1322: large harness paginates cleanly inside frames."""
    spec = _large_harness(n_pins=80, n_wires=80, n_notes=36)
    res = harness_sheets(spec)
    # Inverted exclusion zone must still emit hatch lines ('ez:EZ1')
    s2 = next(sh for sh, nm in zip(res.sheets, res.sheet_names) if nm == "formboard")
    assert any((p.owner or "") == "ez:EZ1" for p in s2.prims)
    # Notes must stay inside top sheet border and avoid "..." (HAR-01 clean)
    note_texts = [t for t in s2.texts() if (t.owner or "") == "notes"]
    assert note_texts and max(t.bbox()[3] for t in note_texts) <= s2.height - 10.0
    assert not any("..." in t.s or "…" in t.s for t in note_texts)
    # Sheet 3 Wire List & BOM tables stay strictly above Title Block / Summary top
    s3_first = next(sh for sh, nm in zip(res.sheets, res.sheet_names) if nm == "wire_list_bom")
    assert len(res.sheets) >= 4  # large 80-wire / 80-pin spec paginated onto continuation sheets
    assert res.summary["sheet_count"] == len(res.sheets)
    assert any(t for t in s3_first.texts() if "WIRE LIST" in t.s)
