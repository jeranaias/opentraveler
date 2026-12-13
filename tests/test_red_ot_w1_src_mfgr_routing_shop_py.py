"""Regression coverage for the fallback cutting data in mfgr.routing.shop.

A material that is not in the demo cutting-data table gets a generated default.
The default must not present aluminium-row speeds under a "steel" label: either
it scales the steel reference row by machinability while keeping group="steel",
or it marks the estimate with a distinct non-steel group so routing can flag it
as not steel-verified.
"""

import pytest

from mfgr.model import Material
from mfgr.routing.shop import CUTTING_DATA, cutting_data

# Reference steel row (CS1018) values the fallback must scale by machinability
# when it keeps the "steel" group label.
STEEL_VC_MILL = 180.0
STEEL_VC_TURN = 220.0
STEEL_SAW_RATE_CM2_MIN = 35.0
STEEL_FINISH_RATE_MM2_MIN = 4000.0


def _unknown_material(machinability: float = 0.5, code: str = "CUSTOM-ALLOY") -> Material:
    """A material absent from the demo cutting-data table, so the fallback path runs."""
    assert code not in CUTTING_DATA
    return Material(code=code, name="Custom shop alloy", density_g_cm3=6.0,
                    machinability=machinability)


def test_fallback_steel_label_uses_steel_scaled_speeds():
    """A fallback that keeps group="steel" must scale the steel reference row,
    not the aluminium row, by machinability."""
    m = 0.5
    cd = cutting_data(_unknown_material(machinability=m))
    if cd.group == "steel":
        assert cd.vc_mill == pytest.approx(STEEL_VC_MILL * m, rel=1e-6), (
            f"fallback vc_mill {cd.vc_mill} is not the steel row "
            f"({STEEL_VC_MILL} x {m} = {STEEL_VC_MILL * m}); aluminium speeds must not "
            f"be labelled as steel"
        )
        assert cd.vc_turn == pytest.approx(STEEL_VC_TURN * m, rel=1e-6), (
            f"fallback vc_turn {cd.vc_turn} is not the steel row "
            f"({STEEL_VC_TURN} x {m} = {STEEL_VC_TURN * m})"
        )
        assert cd.saw_rate_cm2_min == pytest.approx(STEEL_SAW_RATE_CM2_MIN * m, rel=1e-6), (
            f"fallback saw rate {cd.saw_rate_cm2_min} is not the steel row "
            f"({STEEL_SAW_RATE_CM2_MIN} x {m} = {STEEL_SAW_RATE_CM2_MIN * m})"
        )
        assert cd.finish_rate_mm2_min == pytest.approx(STEEL_FINISH_RATE_MM2_MIN * m, rel=1e-6), (
            f"fallback finish rate {cd.finish_rate_mm2_min} is not the steel row "
            f"({STEEL_FINISH_RATE_MM2_MIN} x {m} = {STEEL_FINISH_RATE_MM2_MIN * m})"
        )
    # else: the fallback took the distinct-marker route (group != "steel"),
    # which is the other accepted resolution.


def test_fallback_non_steel_estimate_is_marked_distinctly():
    """If the fallback keeps aluminium-row magnitudes it must not claim to be
    steel: the group must say so, so routing can flag the estimate."""
    cd = cutting_data(_unknown_material(machinability=0.5))
    aluminium_row = CUTTING_DATA["AL6061-T6"]
    looks_aluminium = (
        cd.vc_mill == pytest.approx(aluminium_row.vc_mill * 0.5, rel=1e-6)
        and cd.vc_turn == pytest.approx(aluminium_row.vc_turn * 0.5, rel=1e-6)
        and cd.saw_rate_cm2_min == pytest.approx(aluminium_row.saw_rate_cm2_min * 0.5, rel=1e-6)
    )
    if looks_aluminium:
        assert cd.group != "steel", (
            "fallback speeds match the aluminium row but the group claims 'steel'; "
            "a non-steel-verified estimate must carry a distinct group marker"
        )


def test_fallback_scales_linearly_with_machinability():
    """Whatever route the fallback takes, its speeds must stay proportional to
    machinability (the low-machinability case must not be faster than the
    high-machinability case)."""
    slow = cutting_data(_unknown_material(machinability=0.2, code="CUSTOM-SLOW"))
    fast = cutting_data(_unknown_material(machinability=0.8, code="CUSTOM-FAST"))
    assert slow.vc_mill <= fast.vc_mill
    assert slow.vc_turn <= fast.vc_turn
    assert slow.saw_rate_cm2_min <= fast.saw_rate_cm2_min
    assert slow.finish_rate_mm2_min <= fast.finish_rate_mm2_min


def test_known_materials_still_return_their_table_row():
    """Backwards compatibility: materials in the demo table are untouched by the
    fallback fix."""
    for code in ("AL6061-T6", "CS1018", "SS316", "TI6AL4V", "POM"):
        row = CUTTING_DATA[code]
        got = cutting_data(Material(code=code, name=code, density_g_cm3=2.7, machinability=1.0))
        assert got is row or got == row, f"{code} must keep its demo-table cutting data"


def test_cutting_class_borrowing_still_wins_over_code():
    """Backwards compatibility: a shop material that borrows a cutting class gets
    that class's row, not the fallback."""
    mat = Material(code="CUSTOM-STEEL", name="Shop-file steel", density_g_cm3=7.85,
                   machinability=0.45, cutting_class="CS1018")
    got = cutting_data(mat)
    assert got is CUTTING_DATA["CS1018"] or got == CUTTING_DATA["CS1018"]
