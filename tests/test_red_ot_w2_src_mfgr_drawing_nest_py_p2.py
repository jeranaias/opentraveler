"""Regression tests for OT-W2-DRAWING-NEST-PY-P2.

Covers REM-OT-0892, REM-OT-0893, REM-OT-0896, REM-OT-0897, REM-OT-0898,
REM-OT-0900, REM-OT-0901, and REM-OT-0904.
"""

from __future__ import annotations

import pytest

from mfgr.drawing import nest


def _nest_with_part(
    *,
    holes=None,
    notes=None,
    desc: str = "BRACKET 12.5MM",
    num_parts: int = 1,
) -> nest.NestInput:
    parts = []
    for i in range(num_parts):
        x0 = 15.0 + i * 15.0
        parts.append(
            nest.NestPart(
                nest_id=f"P{i+1}",
                part_number=f"PN-{i+1}",
                revision="A",
                description=desc,
                outer=[(x0, 15.0), (x0 + 12.0, 15.0), (x0 + 12.0, 45.0), (x0, 45.0)],
                holes=holes if (holes and i == 0) else [],
                drills=[(x0 + 6.0, 30.0, 4.0)] if i == 0 else [],
                scribes=[[(x0 + 2.0, 22.0), (x0 + 10.0, 22.0)]] if i == 0 else [],
                thickness_mm=2.5,
                warp_angle_deg=0.0,
                placed_angle_deg=0.0,
            )
        )
    return nest.NestInput(
        nest_id="NST-P2",
        material_code="CF-PREPREG",
        stock_length_mm=600.0,
        stock_width_mm=300.0,
        stock_thickness_mm=2.5,
        margin_mm=10.0,
        parts=parts,
        notes=notes or [],
    )


def test_nst07_nst08_resolve_parts_when_no_cut_list_and_thickness_regex_exact() -> None:
    """REM-OT-0892 & 0893: check_nest resolves part specs cleanly without decimal substring mismatch."""
    ni = _nest_with_part(desc="PLATE 12.5 MM STOCK")
    # Pass raw unresolved parts list as [] so check_nest must resolve parts for NST-07/08 too
    checks = nest.check_nest(ni, [], [], include_extended=True)
    c07 = next(c for c in checks if c.id == "NST-07")
    assert c07.ok is True
    # _format_material_with_thk must not mistake '2.5' inside '12.5 MM' for standalone '2.5 mm'
    assert "2.5 mm" in nest._format_material_with_thk("LAMINATE 12.5 MM", 2.5)
    # Mismatched thickness_mm fails NST-07
    part_bad = nest.NestPart(
        nest_id="P_SUB",
        thickness_mm=12.5,
        outer=[(20.0, 20.0), (80.0, 20.0), (80.0, 80.0), (20.0, 80.0)],
    )
    ni_mismatch = nest.NestInput(
        nest_id="NST-THK",
        material_code="CF",
        stock_length_mm=400.0,
        stock_width_mm=200.0,
        stock_thickness_mm=2.5,
        parts=[part_bad],
    )
    thk_chk = nest.check_nest_thickness(ni_mismatch, [part_bad])
    assert thk_chk.ok is False


def test_legend_renders_full_drill_and_scribe_semantics() -> None:
    """REM-OT-0896: wrapped toolpath legend does not drop drill/scribe lines."""
    ni = _nest_with_part()
    res = nest.nest_sheet(ni, requested_sheet="A3")
    legend_texts = " ".join(t.s for t in res.sheet.texts() if (t.owner or "") == "legend").upper()
    assert "DRILL" in legend_texts
    assert "SCRIBE" in legend_texts


def test_notes_and_parts_index_overflow_tracked_instead_of_silently_dropped() -> None:
    """REM-OT-0897 & 0904: overflowing notes / many parts emit explicit overflow check findings."""
    many_notes = [f"SPECIAL SHOP INSTRUCTION LINE {i} VERIFY FIBER ALIGNMENT." for i in range(45)]
    ni = _nest_with_part(notes=many_notes, num_parts=18)
    res = nest.nest_sheet(ni, requested_sheet="A3")
    check_ids = {c.id for c in res.document.checks}
    assert "NST-09" in check_ids or "NST-10" in check_ids
    # Parts-index text must stay clear of title block top
    pidx_texts = [t for t in res.sheet.texts() if (t.owner or "") == "parts_index"]
    if pidx_texts:
        assert min(t.bbox()[1] for t in pidx_texts) >= 44.0


def test_clockwise_hole_area_and_include_all_checks_flag() -> None:
    """REM-OT-0900 & 0901: clockwise hole subtracts area properly and extended gating skips discarded checks."""
    cw_hole = [(30.0, 25.0), (30.0, 40.0), (45.0, 40.0), (45.0, 25.0)]
    ni = nest.NestInput(
        nest_id="NST-CW",
        material_code="AL",
        stock_length_mm=300.0,
        stock_width_mm=200.0,
        stock_thickness_mm=2.0,
        margin_mm=5.0,
        parts=[
            nest.NestPart(
                nest_id="P1",
                outer=[(10.0, 10.0), (110.0, 10.0), (110.0, 110.0), (10.0, 110.0)],
                holes=[cw_hole],
            )
        ],
    )
    res_fast = nest.nest_sheet(ni, requested_sheet="A3", include_all_checks=False)
    # 100*100 - 15*15 = 10000 - 225 = 9775 mm^2 (NOT 10225!)
    assert res_fast.document.metrics.net_part_area_mm2 == pytest.approx(9775.0, abs=20.0)
    assert res_fast.document.metrics.net_part_area_mm2 >= 0.0
    # Extended checks NST-07/NST-08 omitted when include_all_checks=False and no extended criteria fail
    assert not any(c.id == "NST-07" for c in res_fast.document.checks)
