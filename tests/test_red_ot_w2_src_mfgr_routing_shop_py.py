"""Regression tests for src/mfgr/routing/shop.py."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from types import MappingProxyType

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.model import Material  # noqa: E402
from mfgr.routing import shop as sh  # noqa: E402


def test_labor_and_machine_rate_validation():
    """REM-OT-1517: unknown trade or non-positive years/hours_per_yr raise ValueError cleanly."""
    with pytest.raises(ValueError, match="Unknown trade"):
        sh.labor_rate("unicorn_operator")
    with pytest.raises(ValueError, match="hours_per_yr must be > 0"):
        sh.machine_rate_per_hr(100_000, hours_per_yr=0.0)
    with pytest.raises(ValueError, match="years must be > 0"):
        sh.machine_rate_per_hr(100_000, years=0.0)
    with pytest.raises(ValueError, match="price must be >= 0"):
        sh.machine_rate_per_hr(-1.0)


def test_outside_centers_and_dual_cert_stainless_and_cutting_class():
    """REM-OT-1514, REM-OT-1518, REM-OT-1519: OSP zero rates preserved, dual-cert SS304L/SS316L resolved, group cutting_class works."""
    s = sh.demo_shop()
    osp = [w for w in s.work_centers if w.kind == "outside"]
    assert osp and all(w.labor_rate_per_hr == 0.0 and w.machine_rate_per_hr == 0.0 for w in osp)

    assert sh.resolve_material("304L", s).code == "SS304"  # type: ignore[union-attr]
    assert sh.resolve_material("316L", s).code == "SS316"  # type: ignore[union-attr]

    custom_316l = Material(code="SS316L", name="Stainless 316L", density_g_cm3=8.0, machinability=0.28)
    assert sh.cutting_data(custom_316l).group == "stainless"

    grp_al = Material(code="AL5083", name="Al 5083", density_g_cm3=2.66, machinability=0.90, cutting_class="aluminum")
    cd_al = sh.cutting_data(grp_al)
    assert cd_al.group == "aluminum" and cd_al.vc_mill == pytest.approx(400.0 * 0.90)

    # Group scaling by relative machinability scales consistently off the group baseline
    grp_ss = Material(code="SS321", name="SS 321", density_g_cm3=8.0, machinability=0.30, cutting_class="stainless")
    ref_cd, ref_mach = sh._GROUP_REF["stainless"]
    assert sh.cutting_data(grp_ss).vc_mill == pytest.approx(ref_cd.vc_mill * (0.30 / ref_mach))

    bad = Material(code="MYSTERY", name="Mystery", density_g_cm3=7.8, machinability=0.5, cutting_class="NOPE")
    with pytest.raises(ValueError, match="Unknown cutting_class"):
        sh.cutting_data(bad)


def test_exported_tables_are_immutable_and_max_sheet_is_isolated():
    """REM-OT-1515 & REM-OT-1516: exported tables are frozen MappingProxyType; max_sheet_mm is copied per call."""
    assert isinstance(sh.WAGE, MappingProxyType)
    assert isinstance(sh.CUTTING_DATA, MappingProxyType)
    assert isinstance(sh.WORK_CENTER_DATA, MappingProxyType)
    assert isinstance(sh.SHEET_GAUGE_MM, MappingProxyType)
    assert sh.SHEET_GAUGE_MM["brass"] is not sh.SHEET_GAUGE_MM["aluminum"]
    with pytest.raises(TypeError):
        sh.SHEET_GAUGE_MM["brass"][10] = 999.0  # type: ignore[index]

    s = sh.demo_shop()
    laser = next(w for w in s.work_centers if w.id == "LASER-01")
    d = sh.wc_data(laser)
    d.max_sheet_mm["steel"] = 999.0
    assert sh.WORK_CENTER_DATA["LASER-01"].max_sheet_mm["steel"] == 20.0

    # Cached _norm / _tokens produce consistent cached results across calls
    assert sh._tokens("6061-T6 aluminium") == sh._tokens("Aluminum 6061-T6")


def test_wc_data_warns_on_unknown_physics_keys(caplog):
    """REM-OT-1513: misspelled/unknown WorkCenter.physics keys emit warning instead of silent drop."""
    s = sh.demo_shop()
    vmc = next(w for w in s.work_centers if w.id == "VMC-01")
    bad_wc = vmc.model_copy(update={"physics": {"spindle_kw": 18.0, "spindle_kW_typo": 99.0}})
    with caplog.at_level(logging.WARNING):
        wcd = sh.wc_data(bad_wc)
    assert wcd.spindle_kw == 18.0
    assert any("spindle_kW_typo" in rec.message for rec in caplog.records)
