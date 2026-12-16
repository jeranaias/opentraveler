"""The demo job shop: a realistic but fictional machine shop used by the tests,
the synthetic history generator and the Carbon seed.

Everything here is plain data. `demo_shop()` returns the contract `ShopConfig`;
the extra data that does not fit the contract model (spindle power, overhead
rate, cutting data per material) lives in `WORK_CENTER_DATA` and
`CUTTING_DATA`, keyed by work-center id and material code.

Sources and method (all values are our own, written for this project; nothing
is transcribed from a copyrighted table):

* Labor rates: US BLS Occupational Outlook Handbook, OEWS May 2025 median wages
  (machinists $28.24/h, welders $25.84/h, quality control inspectors $23.35/h,
  cutting/punching/press setters $46,330/yr = $22.27/h), times a burden factor
  of 1.38 (payroll tax, benefits, PTO; the usual range is 1.30-1.45).
* Machine rates: bottom-up cost of ownership, see `machine_rate_per_hr`:
  (price / depreciation years + maintenance + tooling + power + floor space)
  / utilised hours per year. Purchase prices are round market figures.
* Cutting speeds and feeds: magnitudes are kept in line with the public-domain
  Machining Data Handbook, 3rd ed. (Machinability Data Center / Metcut for the
  US Air Force, 1980; DTIC ADA092694 / ADA092695, approved for public release).
  The Kienzle constants are generic textbook-order values.
* Setup and handling: the element structure (default setup + fixture per
  clamping + tool loads + first-article prove-out; load/unload per part)
  follows the US Navy NAVFAC/NAVDOCKS P-700 series engineered performance
  standards for machine shops (1966, US Government work). Element values are
  our own and are sized to common job-shop placeholders (VMC vise job 0.5-1 h,
  lathe 0.5-1 h, saw 0.1-0.25 h, deburr about 3 min, new CMM program 1-3 h,
  press brake about 10 min first bend plus 5 min per added bend).

They are a starting prior: `mfgr.routing.calibration` corrects them from actuals.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from functools import lru_cache
from types import MappingProxyType

from mfgr.model import Material, ShopConfig, WorkCenter

log = logging.getLogger(__name__)

# --- labor: BLS OEWS May 2025 median hourly wage x burden ---------------------
BURDEN = 1.38
WAGE: MappingProxyType[str, float] = MappingProxyType(
    {"machinist": 28.24, "welder": 25.84, "inspector": 23.35, "press_setter": 22.27}
)


def labor_rate(trade: str) -> float:
    if trade not in WAGE:
        raise ValueError(f"Unknown trade {trade!r}; expected one of {sorted(WAGE)}")
    return round(WAGE[trade] * BURDEN, 2)


def machine_rate_per_hr(price: float, years: float = 7.0, maint_frac: float = 0.06, tooling_per_yr: float = 0.0,
                        power_kw: float = 0.0, kwh_price: float = 0.12, floor_ft2: float = 0.0,
                        ft2_cost_per_yr: float = 12.0, hours_per_yr: float = 2400.0) -> float:
    """Cost of ownership per utilised hour (excludes labor and plant overhead).
    Example: a $150k VMC, 7 years, 6% maintenance, $8k/yr tooling, 15 kW at 70%
    average draw, 150 ft2 -> about $20/h."""
    if price < 0:
        raise ValueError(f"price must be >= 0, got {price!r}")
    if years <= 0:
        raise ValueError(f"years must be > 0, got {years!r}")
    if hours_per_yr <= 0:
        raise ValueError(f"hours_per_yr must be > 0, got {hours_per_yr!r}")
    if any(v < 0 for v in (maint_frac, tooling_per_yr, power_kw, kwh_price, floor_ft2, ft2_cost_per_yr)):
        raise ValueError("machine cost parameters must be >= 0")
    yearly = (price / years + maint_frac * price + tooling_per_yr
              + power_kw * kwh_price * hours_per_yr + floor_ft2 * ft2_cost_per_yr)
    return round(yearly / hours_per_yr, 2)


@dataclass(frozen=True)
class WorkCenterData:
    """Physics data per work center that the contract `WorkCenter` lacks."""

    spindle_kw: float = 0.0  # 0 = not a cutting machine
    rapid_mm_min: float = 25000.0
    tool_change_min: float = 0.08  # chip-to-chip, minutes
    load_unload_min: float = 1.0  # per part, operator
    fixture_min: float = 15.0  # per setup/clamping, on top of default_setup_min
    tool_load_min: float = 1.5  # per tool that has to be loaded and touched off
    prove_out_min: float = 10.0  # first-article prove-out per setup
    mrr_factor: float = 1.0  # machine rigidity factor on the material MRR
    max_sheet_mm: dict[str, float] = field(default_factory=dict)  # laser: max thickness per material group
    overhead_rate_per_hr: float = 25.0  # plant overhead (Carbon workCenter.overheadRate)
    sub_spindle: bool = False  # lathe: a sub-spindle turns the second end without a flip


@dataclass(frozen=True)
class CuttingData:
    """Cutting data per material (carbide tooling, flood coolant)."""

    group: str  # "aluminum", "steel", "stainless", "brass", "titanium", "plastic"
    kc11: float  # Kienzle specific cutting force at h = 1 mm, N/mm^2
    mc: float  # Kienzle exponent
    vc_mill: float  # m/min
    vc_drill: float  # m/min
    f_drill_per_mm_dia: float  # drill feed per rev per mm of drill diameter, mm/rev/mm
    vc_turn: float  # m/min
    f_turn_rough: float  # mm/rev
    f_turn_finish: float  # mm/rev
    vc_tap: float  # m/min
    finish_rate_mm2_min: float  # finishing pass area rate (wall + floor), mm^2/min
    saw_rate_cm2_min: float  # bandsaw cross-section rate
    laser_k: float | None  # fiber laser speed constant: v = k / t^1.3 (mm/min, t in mm)
    anodizable: bool = False
    heat_treatable: bool = False
    aliases: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Work centers
# ---------------------------------------------------------------------------

_WC: list[tuple[WorkCenter, WorkCenterData]] = [
    (
        WorkCenter(id="SAW-01", name="Horizontal bandsaw", process_id="PRC-SAW", process_name="Saw cut stock",
                   kind="saw", max_envelope_mm=(330.0, 450.0, 6000.0),
                   labor_rate_per_hr=labor_rate("press_setter"),
                   machine_rate_per_hr=machine_rate_per_hr(30_000, years=10, tooling_per_yr=2_000, power_kw=3,
                                                           floor_ft2=80),
                   default_setup_min=10.0),
        WorkCenterData(load_unload_min=0.8, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="VMC-01", name="3-axis VMC, 762 x 406 x 508", process_id="PRC-MILL", process_name="CNC milling",
                   kind="mill_3ax", max_envelope_mm=(762.0, 406.0, 508.0),
                   labor_rate_per_hr=labor_rate("machinist"),
                   machine_rate_per_hr=machine_rate_per_hr(150_000, tooling_per_yr=8_000, power_kw=10.5,
                                                           floor_ft2=150),
                   default_setup_min=30.0),
        WorkCenterData(spindle_kw=15.0, rapid_mm_min=25400.0, tool_change_min=0.12, load_unload_min=1.0,
                       fixture_min=15.0, mrr_factor=1.0),
    ),
    (
        WorkCenter(id="VMC-02", name="3-axis VMC, 1270 x 508 x 635", process_id="PRC-MILL", process_name="CNC milling",
                   kind="mill_3ax", max_envelope_mm=(1270.0, 508.0, 635.0),
                   labor_rate_per_hr=labor_rate("machinist"),
                   machine_rate_per_hr=machine_rate_per_hr(220_000, tooling_per_yr=10_000, power_kw=15,
                                                           floor_ft2=200),
                   default_setup_min=35.0),
        WorkCenterData(spindle_kw=22.0, rapid_mm_min=25400.0, tool_change_min=0.12, load_unload_min=1.5,
                       fixture_min=20.0, mrr_factor=1.1),
    ),
    (
        WorkCenter(id="5AX-01", name="5-axis trunnion VMC", process_id="PRC-MILL5", process_name="5-axis CNC milling",
                   kind="mill_5ax", max_envelope_mm=(500.0, 500.0, 400.0),
                   labor_rate_per_hr=labor_rate("machinist"),
                   machine_rate_per_hr=machine_rate_per_hr(450_000, tooling_per_yr=15_000, power_kw=15,
                                                           floor_ft2=200),
                   default_setup_min=45.0),
        WorkCenterData(spindle_kw=22.0, rapid_mm_min=30000.0, tool_change_min=0.10, load_unload_min=1.5,
                       fixture_min=25.0, mrr_factor=0.9),
    ),
    (
        WorkCenter(id="LATHE-01", name="CNC turning center, 300 dia x 530", process_id="PRC-TURN", process_name="CNC turning",
                   kind="lathe", max_envelope_mm=(300.0, 300.0, 530.0),
                   labor_rate_per_hr=labor_rate("machinist"),
                   machine_rate_per_hr=machine_rate_per_hr(160_000, tooling_per_yr=6_000, power_kw=10,
                                                           floor_ft2=150),
                   default_setup_min=30.0),
        WorkCenterData(spindle_kw=15.0, rapid_mm_min=24000.0, tool_change_min=0.04, load_unload_min=0.6,
                       fixture_min=10.0, mrr_factor=1.4),
    ),
    (
        WorkCenter(id="LASER-01", name="Fiber laser 4 kW, 3048 x 1524", process_id="PRC-LASER", process_name="Laser cutting",
                   kind="laser", max_envelope_mm=(3048.0, 1524.0, 25.0),
                   labor_rate_per_hr=labor_rate("press_setter"),
                   machine_rate_per_hr=machine_rate_per_hr(550_000, years=8, tooling_per_yr=15_000, power_kw=25,
                                                           floor_ft2=400),
                   default_setup_min=10.0),
        WorkCenterData(rapid_mm_min=100000.0, load_unload_min=0.5, fixture_min=0.0, tool_load_min=0.0,
                       prove_out_min=2.0,
                       max_sheet_mm={"steel": 20.0, "stainless": 12.0, "aluminum": 10.0, "brass": 6.0,
                                     "titanium": 10.0}),
    ),
    (
        WorkCenter(id="BRAKE-01", name="Press brake 135 t x 3100", process_id="PRC-BEND", process_name="Press brake forming",
                   kind="brake", max_envelope_mm=(3100.0, 1000.0, 400.0),
                   labor_rate_per_hr=labor_rate("press_setter"),
                   machine_rate_per_hr=machine_rate_per_hr(180_000, years=10, tooling_per_yr=3_000, power_kw=8,
                                                           floor_ft2=200),
                   default_setup_min=10.0),
        WorkCenterData(load_unload_min=0.3, fixture_min=0.0, tool_load_min=8.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="WELD-01", name="MIG weld cell", process_id="PRC-WELD", process_name="MIG welding",
                   kind="weld", max_envelope_mm=(2000.0, 1000.0, 1000.0),
                   labor_rate_per_hr=labor_rate("welder"),
                   machine_rate_per_hr=machine_rate_per_hr(15_000, tooling_per_yr=6_000, power_kw=8, floor_ft2=150),
                   default_setup_min=15.0),
        WorkCenterData(load_unload_min=1.0, fixture_min=15.0, tool_load_min=0.0, prove_out_min=5.0),
    ),
    (
        WorkCenter(id="DEBURR-01", name="Deburr bench", process_id="PRC-DEBURR", process_name="Deburr",
                   kind="deburr", max_envelope_mm=(1200.0, 1000.0, 1000.0),
                   labor_rate_per_hr=labor_rate("press_setter"),
                   machine_rate_per_hr=machine_rate_per_hr(5_000, tooling_per_yr=2_000, power_kw=1, floor_ft2=60),
                   default_setup_min=3.0),
        WorkCenterData(load_unload_min=0.3, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="FINISH-01", name="Wash and bead blast", process_id="PRC-WASH", process_name="Wash / finish",
                   kind="finish", max_envelope_mm=(1200.0, 800.0, 800.0),
                   labor_rate_per_hr=labor_rate("press_setter"),
                   machine_rate_per_hr=machine_rate_per_hr(40_000, tooling_per_yr=4_000, power_kw=6, floor_ft2=150),
                   default_setup_min=10.0),
        WorkCenterData(load_unload_min=0.3, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="INSP-01", name="Inspection bench, granite 1200 x 900", process_id="PRC-INSP", process_name="Inspection",
                   kind="inspect", max_envelope_mm=(1200.0, 900.0, 900.0),
                   labor_rate_per_hr=labor_rate("inspector"),
                   machine_rate_per_hr=machine_rate_per_hr(25_000, tooling_per_yr=3_000, floor_ft2=80),
                   default_setup_min=10.0),
        WorkCenterData(load_unload_min=0.2, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="CMM-01", name="Bridge CMM 700 x 1000 x 600", process_id="PRC-CMM", process_name="CMM inspection",
                   kind="cmm", max_envelope_mm=(700.0, 1000.0, 600.0),
                   labor_rate_per_hr=labor_rate("inspector"),
                   machine_rate_per_hr=machine_rate_per_hr(180_000, years=10, tooling_per_yr=6_000, power_kw=3,
                                                           floor_ft2=150),
                   default_setup_min=30.0),
        WorkCenterData(load_unload_min=1.0, fixture_min=10.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="PACK-01", name="Pack and ship", process_id="PRC-PACK", process_name="Pack",
                   kind="pack", max_envelope_mm=(2400.0, 1500.0, 1500.0),
                   labor_rate_per_hr=labor_rate("press_setter"),
                   machine_rate_per_hr=machine_rate_per_hr(3_000, floor_ft2=100),
                   default_setup_min=5.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    # Outside-processing (OSP-*) centers carry 0.0 in-house labor/machine/setup rates
    # intentionally: subcontract pricing comes from Finish terms / vendor quotes, and
    # shopconf.validate exempts kind == "outside" from positive in-house rate checks.
    (
        WorkCenter(id="OSP-ANOD", name="Outside: anodize", process_id="PRC-OSP-ANOD", process_name="Anodize (outside)",
                   kind="outside", max_envelope_mm=(2400.0, 1200.0, 1200.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-HT", name="Outside: heat treat", process_id="PRC-OSP-HT", process_name="Heat treat (outside)",
                   kind="outside", max_envelope_mm=(1500.0, 1000.0, 1000.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-IH", name="Outside: induction harden", process_id="PRC-OSP-IH", process_name="Induction harden (outside)",
                   kind="outside", max_envelope_mm=(1500.0, 400.0, 400.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-GRIND", name="Outside: cylindrical grind", process_id="PRC-OSP-GRIND", process_name="Cylindrical grind (outside)",
                   kind="outside", max_envelope_mm=(1000.0, 300.0, 300.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-CHEM", name="Outside: chem film (chromate conversion)", process_id="PRC-OSP-CHEM", process_name="Chem film / chromate conversion (outside)",
                   kind="outside", max_envelope_mm=(2400.0, 1200.0, 1200.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-PASS", name="Outside: passivate", process_id="PRC-OSP-PASS", process_name="Passivate (outside)",
                   kind="outside", max_envelope_mm=(2400.0, 1200.0, 1200.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-ZINC", name="Outside: zinc plate", process_id="PRC-OSP-ZINC", process_name="Zinc plate (outside)",
                   kind="outside", max_envelope_mm=(2400.0, 1200.0, 1200.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-BOX", name="Outside: black oxide", process_id="PRC-OSP-BOX", process_name="Black oxide (outside)",
                   kind="outside", max_envelope_mm=(2400.0, 1200.0, 1200.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-PCOAT", name="Outside: powder coat", process_id="PRC-OSP-PCOAT", process_name="Powder coat (outside)",
                   kind="outside", max_envelope_mm=(3000.0, 1500.0, 2000.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="OSP-PAINT", name="Outside: paint / primer", process_id="PRC-OSP-PAINT", process_name="Paint / primer (outside)",
                   kind="outside", max_envelope_mm=(3000.0, 1500.0, 2000.0),
                   labor_rate_per_hr=0.0, machine_rate_per_hr=0.0, default_setup_min=0.0),
        WorkCenterData(load_unload_min=0.0, fixture_min=0.0, tool_load_min=0.0, prove_out_min=0.0),
    ),
    (
        WorkCenter(id="PRESS-01", name="Hardware insertion press (self-clinching fasteners)", process_id="PRC-PRESS",
                   process_name="Install press-in hardware", kind="press", max_envelope_mm=(1200.0, 600.0, 460.0),
                   labor_rate_per_hr=labor_rate("press_setter"),
                   machine_rate_per_hr=machine_rate_per_hr(30_000, years=10, tooling_per_yr=1_500, power_kw=2,
                                                           floor_ft2=60),
                   default_setup_min=10.0),
        WorkCenterData(load_unload_min=0.4, fixture_min=0.0, tool_load_min=3.0, prove_out_min=2.0),
    ),
]

WORK_CENTER_DATA: MappingProxyType[str, WorkCenterData] = MappingProxyType({wc.id: d for wc, d in _WC})

# ---------------------------------------------------------------------------
# Materials
# ---------------------------------------------------------------------------

_MATERIALS: list[tuple[Material, CuttingData]] = [
    (
        Material(code="AL6061-T6", name="Aluminum 6061-T6", density_g_cm3=2.70, machinability=1.00,
                 mrr_cm3_per_min_baseline=60.0),
        CuttingData(group="aluminum", kc11=700.0, mc=0.25, vc_mill=400.0, vc_drill=120.0,
                    f_drill_per_mm_dia=0.020, vc_turn=350.0, f_turn_rough=0.30, f_turn_finish=0.12,
                    vc_tap=20.0, finish_rate_mm2_min=9000.0, saw_rate_cm2_min=90.0, laser_k=24000.0,
                    anodizable=True, heat_treatable=False,
                    aliases=("6061", "6061-T6", "6061-T651", "AL6061", "AL 6061", "ALUMINUM 6061", "EN AW-6061", "AW-6061", "A96061", "3.3211", "AlMg1SiCu",)),
    ),
    (
        Material(code="AL7075-T6", name="Aluminum 7075-T6", density_g_cm3=2.81, machinability=0.90,
                 mrr_cm3_per_min_baseline=55.0),
        CuttingData(group="aluminum", kc11=800.0, mc=0.25, vc_mill=350.0, vc_drill=100.0,
                    f_drill_per_mm_dia=0.018, vc_turn=300.0, f_turn_rough=0.28, f_turn_finish=0.10,
                    vc_tap=18.0, finish_rate_mm2_min=8000.0, saw_rate_cm2_min=80.0, laser_k=22000.0,
                    anodizable=True, heat_treatable=True,
                    aliases=("7075", "7075-T6", "7075-T651", "AL7075", "AL 7075", "ALUMINUM 7075", "EN AW-7075", "AW-7075", "A97075", "3.4365", "AlZn5.5MgCu",)),
    ),
    (
        Material(code="AL5052-H32", name="Aluminum 5052-H32", density_g_cm3=2.68, machinability=0.80,
                 mrr_cm3_per_min_baseline=50.0),
        CuttingData(group="aluminum", kc11=650.0, mc=0.25, vc_mill=380.0, vc_drill=110.0,
                    f_drill_per_mm_dia=0.020, vc_turn=320.0, f_turn_rough=0.28, f_turn_finish=0.12,
                    vc_tap=18.0, finish_rate_mm2_min=8500.0, saw_rate_cm2_min=85.0, laser_k=23000.0,
                    anodizable=True, heat_treatable=False,
                    aliases=("5052", "5052-H32", "5052-H34", "AL5052", "AL 5052", "ALUMINUM 5052", "EN AW-5052", "AW-5052", "A95052", "3.3523", "AlMg2.5",)),
    ),
    (
        Material(code="AL2024-T3", name="Aluminum 2024-T3", density_g_cm3=2.78, machinability=0.90,
                 mrr_cm3_per_min_baseline=55.0),
        CuttingData(group="aluminum", kc11=780.0, mc=0.25, vc_mill=360.0, vc_drill=110.0,
                    f_drill_per_mm_dia=0.018, vc_turn=320.0, f_turn_rough=0.28, f_turn_finish=0.10,
                    vc_tap=18.0, finish_rate_mm2_min=8000.0, saw_rate_cm2_min=80.0, laser_k=22000.0,
                    anodizable=True, heat_treatable=True,
                    aliases=("2024", "2024-T3", "2024-T351", "AL2024", "AL 2024", "ALUMINUM 2024", "EN AW-2024", "AW-2024", "A92024", "3.1355", "AlCu4Mg1",)),
    ),
    (
        Material(code="AL6063-T5", name="Aluminum 6063-T5", density_g_cm3=2.69, machinability=0.85,
                 mrr_cm3_per_min_baseline=55.0),
        CuttingData(group="aluminum", kc11=650.0, mc=0.25, vc_mill=380.0, vc_drill=115.0,
                    f_drill_per_mm_dia=0.020, vc_turn=330.0, f_turn_rough=0.28, f_turn_finish=0.12,
                    vc_tap=18.0, finish_rate_mm2_min=8500.0, saw_rate_cm2_min=90.0, laser_k=24000.0,
                    anodizable=True, heat_treatable=False,
                    aliases=("6063", "6063-T5", "6063-T52", "6063-T6", "AL6063", "AL 6063", "ALUMINUM 6063", "EN AW-6063", "AW-6063", "A96063", "3.3206", "AlMgSi0.5",)),
    ),
    (
        Material(code="MIC6", name="MIC-6 cast aluminium tooling plate", density_g_cm3=2.80, machinability=0.95,
                 mrr_cm3_per_min_baseline=55.0),
        CuttingData(group="aluminum", kc11=700.0, mc=0.25, vc_mill=380.0, vc_drill=115.0,
                    f_drill_per_mm_dia=0.020, vc_turn=330.0, f_turn_rough=0.28, f_turn_finish=0.12,
                    vc_tap=18.0, finish_rate_mm2_min=8500.0, saw_rate_cm2_min=85.0, laser_k=22000.0,
                    anodizable=False, heat_treatable=False,
                    aliases=("MIC-6", "MIC6", "MIC 6", "CAST TOOLING PLATE", "CAST ALUMINUM TOOLING PLATE",)),
    ),
    (
        Material(code="A356-T6", name="Aluminium casting A356-T6", density_g_cm3=2.68, machinability=0.85,
                 mrr_cm3_per_min_baseline=50.0),
        CuttingData(group="aluminum", kc11=650.0, mc=0.25, vc_mill=350.0, vc_drill=110.0,
                    f_drill_per_mm_dia=0.018, vc_turn=300.0, f_turn_rough=0.25, f_turn_finish=0.10,
                    vc_tap=16.0, finish_rate_mm2_min=8000.0, saw_rate_cm2_min=80.0, laser_k=None,
                    anodizable=False, heat_treatable=True,
                    aliases=("A356", "A356-T6", "A356.0", "A356.0-T6", "AlSi7Mg0.3", "EN AC-42100", "AC-42100", "A13560",)),
    ),
    (
        Material(code="CS1018", name="Carbon steel 1018 cold rolled", density_g_cm3=7.87, machinability=0.45,
                 mrr_cm3_per_min_baseline=20.0),
        CuttingData(group="steel", kc11=1500.0, mc=0.25, vc_mill=180.0, vc_drill=60.0,
                    f_drill_per_mm_dia=0.015, vc_turn=220.0, f_turn_rough=0.25, f_turn_finish=0.10,
                    vc_tap=10.0, finish_rate_mm2_min=4000.0, saw_rate_cm2_min=35.0, laser_k=20000.0,
                    anodizable=False, heat_treatable=False,
                    aliases=("1018", "C1018", "AISI 1018", "SAE 1018", "MILD STEEL 1018", "G10180", "1018 CRS",)),
    ),
    (
        Material(code="CS1045", name="Carbon steel 1045", density_g_cm3=7.85, machinability=0.35,
                 mrr_cm3_per_min_baseline=16.0),
        CuttingData(group="steel", kc11=1700.0, mc=0.25, vc_mill=160.0, vc_drill=55.0,
                    f_drill_per_mm_dia=0.014, vc_turn=200.0, f_turn_rough=0.25, f_turn_finish=0.10,
                    vc_tap=9.0, finish_rate_mm2_min=3500.0, saw_rate_cm2_min=30.0, laser_k=20000.0,
                    anodizable=False, heat_treatable=True,
                    aliases=("1045", "C1045", "AISI 1045", "SAE 1045", "C45", "C45E", "CK45", "1.0503", "1.1191", "G10450",)),
    ),
    (
        Material(code="AS4140", name="Alloy steel 4140 annealed", density_g_cm3=7.85, machinability=0.35,
                 mrr_cm3_per_min_baseline=15.0),
        CuttingData(group="steel", kc11=1800.0, mc=0.26, vc_mill=150.0, vc_drill=50.0,
                    f_drill_per_mm_dia=0.013, vc_turn=180.0, f_turn_rough=0.25, f_turn_finish=0.10,
                    vc_tap=8.0, finish_rate_mm2_min=3200.0, saw_rate_cm2_min=25.0, laser_k=19000.0,
                    anodizable=False, heat_treatable=True,
                    aliases=("4140", "AISI 4140", "SAE 4140", "4140 ANNEALED", "42CrMo4", "42CrMo4 ANNEALED", "1.7225", "G41400", "SCM440",)),
    ),
    (
        Material(code="AS4140-QT", name="Alloy steel 4140 quenched and tempered (28-32 HRC)", density_g_cm3=7.85, machinability=0.25,
                 mrr_cm3_per_min_baseline=11.0),
        CuttingData(group="steel", kc11=2100.0, mc=0.26, vc_mill=120.0, vc_drill=40.0,
                    f_drill_per_mm_dia=0.012, vc_turn=150.0, f_turn_rough=0.22, f_turn_finish=0.10,
                    vc_tap=6.0, finish_rate_mm2_min=2600.0, saw_rate_cm2_min=18.0, laser_k=19000.0,
                    anodizable=False, heat_treatable=True,
                    aliases=("4140 Q&T", "4140 QT", "4140+QT", "4140 HT", "4140PH", "4140 PREHARD", "4140 PRE-HARD", "4140 HTSR", "4140 QUENCHED AND TEMPERED", "AISI 4140 Q&T", "42CrMo4 Q&T", "42CrMo4 QT", "42CrMo4+QT", "42CrMo4 QUENCHED AND TEMPERED", "1.7225 QT", "1.7225+QT",)),
    ),
    (
        Material(code="A36", name="Structural steel A36", density_g_cm3=7.85, machinability=0.40,
                 mrr_cm3_per_min_baseline=18.0),
        CuttingData(group="steel", kc11=1550.0, mc=0.25, vc_mill=170.0, vc_drill=55.0,
                    f_drill_per_mm_dia=0.015, vc_turn=200.0, f_turn_rough=0.25, f_turn_finish=0.10,
                    vc_tap=9.0, finish_rate_mm2_min=3800.0, saw_rate_cm2_min=35.0, laser_k=20000.0,
                    anodizable=False, heat_treatable=False,
                    aliases=("ASTM A36", "A-36", "MILD STEEL", "HRS", "K02600", "S235", "S235JR", "1.0038",)),
    ),
    (
        Material(code="S355", name="Structural steel S355 / A572 Gr 50", density_g_cm3=7.85, machinability=0.38,
                 mrr_cm3_per_min_baseline=17.0),
        CuttingData(group="steel", kc11=1650.0, mc=0.25, vc_mill=160.0, vc_drill=50.0,
                    f_drill_per_mm_dia=0.014, vc_turn=190.0, f_turn_rough=0.25, f_turn_finish=0.10,
                    vc_tap=9.0, finish_rate_mm2_min=3600.0, saw_rate_cm2_min=32.0, laser_k=20000.0,
                    anodizable=False, heat_treatable=False,
                    aliases=("S355", "S355JR", "S355J0", "S355J2", "S355J2+N", "1.0045", "1.0577", "A572", "A572-50", "A572 GR 50", "ASTM A572", "ASTM A572 GR 50",)),
    ),
    (
        Material(code="SS303", name="Stainless steel 303", density_g_cm3=8.00, machinability=0.45,
                 mrr_cm3_per_min_baseline=14.0),
        CuttingData(group="stainless", kc11=1900.0, mc=0.21, vc_mill=140.0, vc_drill=50.0,
                    f_drill_per_mm_dia=0.012, vc_turn=180.0, f_turn_rough=0.22, f_turn_finish=0.08,
                    vc_tap=8.0, finish_rate_mm2_min=3000.0, saw_rate_cm2_min=18.0, laser_k=22000.0,
                    anodizable=False, heat_treatable=False,
                    aliases=("303", "SS 303", "AISI 303", "STAINLESS 303", "303 STAINLESS", "1.4305", "S30300", "X8CrNiS18-9",)),
    ),
    # 304/304L and 316/316L share machinability and cutting parameters as dual-certified
    # mill stock; each pair stays a single canonical Material row so alias normalization
    # (e.g. "316L", "1.4404") never triggers duplicate-alias conflicts across rows.
    (
        Material(code="SS304", name="Stainless steel 304", density_g_cm3=8.00, machinability=0.30,
                 mrr_cm3_per_min_baseline=10.0),
        CuttingData(group="stainless", kc11=2100.0, mc=0.21, vc_mill=110.0, vc_drill=40.0,
                    f_drill_per_mm_dia=0.012, vc_turn=150.0, f_turn_rough=0.22, f_turn_finish=0.08,
                    vc_tap=6.0, finish_rate_mm2_min=2500.0, saw_rate_cm2_min=15.0, laser_k=22000.0,
                    anodizable=False, heat_treatable=False,
                    aliases=("304", "304L", "SS 304", "SS 304L", "AISI 304", "AISI 304L", "STAINLESS 304", "304 STAINLESS", "1.4301", "1.4307", "S30400", "S30403", "X5CrNi18-10", "X2CrNi18-9",)),
    ),
    (
        Material(code="SS316", name="Stainless steel 316 / 316L", density_g_cm3=8.00, machinability=0.28,
                 mrr_cm3_per_min_baseline=9.0),
        CuttingData(group="stainless", kc11=2200.0, mc=0.21, vc_mill=100.0, vc_drill=35.0,
                    f_drill_per_mm_dia=0.011, vc_turn=140.0, f_turn_rough=0.20, f_turn_finish=0.08,
                    vc_tap=5.0, finish_rate_mm2_min=2300.0, saw_rate_cm2_min=14.0, laser_k=22000.0,
                    anodizable=False, heat_treatable=False,
                    aliases=("316", "316L", "SS 316", "SS 316L", "AISI 316", "AISI 316L", "STAINLESS 316", "316 STAINLESS", "316L STAINLESS", "1.4401", "1.4404", "S31600", "S31603", "X5CrNiMo17-12-2", "X2CrNiMo17-12-2",)),
    ),
    (
        Material(code="SS17-4-H900", name="Stainless steel 17-4 PH, H900", density_g_cm3=7.78, machinability=0.20,
                 mrr_cm3_per_min_baseline=8.0),
        CuttingData(group="stainless", kc11=2500.0, mc=0.21, vc_mill=80.0, vc_drill=25.0,
                    f_drill_per_mm_dia=0.010, vc_turn=110.0, f_turn_rough=0.18, f_turn_finish=0.08,
                    vc_tap=4.0, finish_rate_mm2_min=1800.0, saw_rate_cm2_min=10.0, laser_k=21000.0,
                    anodizable=False, heat_treatable=True,
                    aliases=("17-4PH H900", "17-4 PH H900", "17-4 H900", "630 H900", "1.4542 H900", "S17400 H900",)),
    ),
    (
        Material(code="SS17-4-H1150", name="Stainless steel 17-4 PH, H1150", density_g_cm3=7.80, machinability=0.30,
                 mrr_cm3_per_min_baseline=10.0),
        CuttingData(group="stainless", kc11=2200.0, mc=0.21, vc_mill=100.0, vc_drill=32.0,
                    f_drill_per_mm_dia=0.011, vc_turn=135.0, f_turn_rough=0.20, f_turn_finish=0.08,
                    vc_tap=5.0, finish_rate_mm2_min=2200.0, saw_rate_cm2_min=12.0, laser_k=21000.0,
                    anodizable=False, heat_treatable=True,
                    aliases=("17-4PH H1150", "17-4 PH H1150", "17-4 H1150", "630 H1150", "1.4542 H1150", "S17400 H1150",)),
    ),
    (
        Material(code="C360", name="Free-machining brass C360", density_g_cm3=8.50, machinability=1.30,
                 mrr_cm3_per_min_baseline=70.0),
        CuttingData(group="brass", kc11=780.0, mc=0.18, vc_mill=300.0, vc_drill=100.0,
                    f_drill_per_mm_dia=0.020, vc_turn=250.0, f_turn_rough=0.25, f_turn_finish=0.10,
                    vc_tap=20.0, finish_rate_mm2_min=9000.0, saw_rate_cm2_min=80.0, laser_k=15000.0,
                    anodizable=False, heat_treatable=False,
                    aliases=("C360", "C36000", "360 BRASS", "BRASS 360", "BRASS C360", "FREE CUTTING BRASS", "FREE MACHINING BRASS", "CW614N", "CuZn39Pb3", "2.0401",)),
    ),
    (
        Material(code="TI6AL4V", name="Titanium 6Al-4V (grade 5)", density_g_cm3=4.43, machinability=0.18,
                 mrr_cm3_per_min_baseline=5.0),
        CuttingData(group="titanium", kc11=1450.0, mc=0.23, vc_mill=50.0, vc_drill=20.0,
                    f_drill_per_mm_dia=0.010, vc_turn=60.0, f_turn_rough=0.18, f_turn_finish=0.08,
                    vc_tap=3.0, finish_rate_mm2_min=1200.0, saw_rate_cm2_min=6.0, laser_k=20000.0,
                    anodizable=False, heat_treatable=True,
                    aliases=("6Al-4V", "Ti-6Al-4V", "Ti 6Al 4V", "Ti6Al4V", "Ti64", "Ti 6-4", "GRADE 5 TITANIUM", "TITANIUM GRADE 5", "TITANIUM 6AL-4V", "3.7164", "R56400",)),
    ),
    (
        Material(code="POM", name="Acetal homopolymer (Delrin)", density_g_cm3=1.41, machinability=1.30,
                 mrr_cm3_per_min_baseline=80.0),
        CuttingData(group="plastic", kc11=250.0, mc=0.20, vc_mill=500.0, vc_drill=150.0,
                    f_drill_per_mm_dia=0.025, vc_turn=400.0, f_turn_rough=0.30, f_turn_finish=0.12,
                    vc_tap=25.0, finish_rate_mm2_min=10000.0, saw_rate_cm2_min=120.0, laser_k=None,
                    anodizable=False, heat_treatable=False,
                    aliases=("DELRIN", "ACETAL", "POM-H", "POM-C", "DELRIN 150", "ACETAL HOMOPOLYMER", "ACETAL COPOLYMER",)),
    ),
    (
        Material(code="PEEK", name="PEEK (unfilled)", density_g_cm3=1.32, machinability=1.10,
                 mrr_cm3_per_min_baseline=60.0),
        CuttingData(group="plastic", kc11=300.0, mc=0.20, vc_mill=300.0, vc_drill=100.0,
                    f_drill_per_mm_dia=0.020, vc_turn=250.0, f_turn_rough=0.25, f_turn_finish=0.10,
                    vc_tap=18.0, finish_rate_mm2_min=8000.0, saw_rate_cm2_min=90.0, laser_k=None,
                    anodizable=False, heat_treatable=False,
                    aliases=("PEEK", "PEEK 450G", "POLYETHERETHERKETONE", "VICTREX 450G",)),
    ),
    (
        Material(code="UHMW", name="UHMW polyethylene", density_g_cm3=0.94, machinability=1.30,
                 mrr_cm3_per_min_baseline=80.0),
        CuttingData(group="plastic", kc11=180.0, mc=0.20, vc_mill=400.0, vc_drill=150.0,
                    f_drill_per_mm_dia=0.025, vc_turn=350.0, f_turn_rough=0.30, f_turn_finish=0.12,
                    vc_tap=25.0, finish_rate_mm2_min=10000.0, saw_rate_cm2_min=120.0, laser_k=None,
                    anodizable=False, heat_treatable=False,
                    aliases=("UHMW", "UHMW-PE", "UHMWPE", "PE-UHMW", "PE 1000", "PE1000",)),
    ),
]

CUTTING_DATA: MappingProxyType[str, CuttingData] = MappingProxyType({m.code: c for m, c in _MATERIALS})

_ALUMINUM_GAUGE_MM: dict[int, float] = {
    6: 4.115, 8: 3.264, 10: 2.588, 11: 2.305, 12: 2.053, 14: 1.628,
    16: 1.291, 18: 1.024, 20: 0.813, 22: 0.643, 24: 0.511, 26: 0.404,
}

# Sheet gauge -> thickness (mm). Steel: manufacturers' standard gauge; stainless: the
# stainless sheet table; aluminium and brass: Brown & Sharpe (AWG).
SHEET_GAUGE_MM: MappingProxyType[str, MappingProxyType[int, float]] = MappingProxyType({
    "steel": MappingProxyType({
        7: 4.554, 8: 4.176, 9: 3.797, 10: 3.416, 11: 3.038, 12: 2.657, 13: 2.278, 14: 1.897, 15: 1.709,
        16: 1.519, 17: 1.367, 18: 1.214, 19: 1.062, 20: 0.912, 22: 0.759, 24: 0.607, 26: 0.455, 28: 0.378,
    }),
    "stainless": MappingProxyType({
        7: 4.763, 8: 4.191, 10: 3.571, 11: 3.175, 12: 2.778, 14: 1.984, 16: 1.588, 18: 1.270, 20: 0.953,
        22: 0.794, 24: 0.635, 26: 0.476, 28: 0.397,
    }),
    "aluminum": MappingProxyType(dict(_ALUMINUM_GAUGE_MM)),
    "brass": MappingProxyType(dict(_ALUMINUM_GAUGE_MM)),
})

_GAUGE_RE = re.compile(r"(?:#\s*)?\b(\d{1,2})\s*(?:-\s*)?(?:ga|gauge|gage|swg|awg)\b", re.I)
_TOKEN_RE = re.compile(r"[A-Z]+|[0-9]+")


def sheet_gauge_mm(text: str | None, group: str | None) -> tuple[int, float | None] | None:
    """A gauge named in the text ("16 ga", "14 gauge", "#18 gage") -> (gauge, mm for the
    material group). The mm is None when the group has no gauge table; None when no gauge."""
    if not text:
        return None
    m = _GAUGE_RE.search(text)
    if not m:
        return None
    g = int(m.group(1))
    table = SHEET_GAUGE_MM.get(group or "")
    return g, (table.get(g) if table is not None else None)



def demo_shop() -> ShopConfig:
    """The fake job shop: 24 work centers (10 of them outside processes), 23 materials."""
    return ShopConfig(
        name="Demo Precision Machining",
        work_centers=[wc.model_copy(deep=True) for wc, _ in _WC],
        materials=[m.model_copy(deep=True) for m, _ in _MATERIALS],
        rules=[
            "stock_prep", "turn_rotational", "mill_setup_per_axis", "five_axis_compound", "five_axis_consolidate", "price_setup_plans",
            "sheet_laser_brake", "deburr_after_cut", "wash", "outside_finish", "hardware_insert",
            "inspect_after_critical", "cmm_tight_tolerance", "final_inspect", "pack",
        ],
    )


@lru_cache(maxsize=2048)
def _norm(s: str) -> str:
    return "".join(ch for ch in s.upper() if ch.isalnum())


# spelling variants and abbreviations that name the same thing
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ALUMINIUM": ("ALUMINUM",), "ALU": ("ALUMINUM",), "AL": ("ALUMINUM",),
    "SS": ("STAINLESS", "STEEL"), "INOX": ("STAINLESS", "STEEL"),
}
_FILLER = frozenset({"ALLOY", "GRADE"})


@lru_cache(maxsize=2048)
def _tokens(s: str) -> tuple[str, ...]:
    """Order-free token key: upper case, split at every non-alphanumeric and at each
    letter/digit boundary, synonyms expanded, filler words dropped. "6061-T6 aluminium",
    "Aluminum 6061-T6" and "AL6061-T6" all give the same key; "6061" alone does not."""
    out: list[str] = []
    for word in _TOKEN_RE.findall(s.upper()):
        if word in _FILLER:
            continue
        out += list(_SYNONYMS.get(word, (word,)))
    return tuple(sorted(out))


_CUTTING_NORMS: MappingProxyType[str, frozenset[str]] = MappingProxyType(
    {code: frozenset(_norm(t) for t in cd.aliases) for code, cd in CUTTING_DATA.items()}
)
_CUTTING_TOKENS: MappingProxyType[str, tuple[tuple[str, ...], ...]] = MappingProxyType(
    {code: tuple(dict.fromkeys(_tokens(t) for t in cd.aliases)) for code, cd in CUTTING_DATA.items()}
)


def _material_keys(m: Material) -> tuple[frozenset[str], tuple[tuple[str, ...], ...]]:
    own = (m.code, m.name, *m.aliases)
    norms = frozenset(_norm(t) for t in own) | _CUTTING_NORMS.get(m.code, frozenset())
    toks = tuple(dict.fromkeys([*(_tokens(t) for t in own), *_CUTTING_TOKENS.get(m.code, ())]))
    return norms, toks


def resolve_material(name: str | None, shop: ShopConfig) -> Material | None:
    """Match a free-text material name against the shop's materials by code,
    name or alias. Matching ignores case, spacing, punctuation, word order and
    aluminium/aluminum spelling, but every token must match: it returns None
    rather than guess ("6061" never matches 7075; a name that fits two materials matches none)."""
    if not name or not name.strip():
        return None
    key, toks = _norm(name), _tokens(name)
    hits: list[Material] = []
    for m in shop.materials:
        norms, m_toks = _material_keys(m)
        if key in norms or toks in m_toks:
            hits.append(m)
    if hits:
        return hits[0] if len(hits) == 1 else None
    return _resolve_contained(toks, shop)


def _resolve_contained(toks: tuple[str, ...], shop: ShopConfig) -> Material | None:
    """A longer text that contains a material's name: "42CrMo4 (AISI 4140), Q&T 28-32 HRC,
    journals induction hardened" or "5052-H32 aluminium sheet 1.5 mm". A material matches
    when every token of one of its names is in the text. The material whose matched name
    is the longest wins, and only when every other matching material's names are covered
    by the winner's (4140 annealed is covered by "42CrMo4 Q&T" + "AISI 4140 Q&T"); "7075
    replacing 6061" or a bare "17-4" (H900 or H1150?) gives None, not a guess."""
    have = Counter(toks)
    have_set = frozenset(have)
    found: list[tuple[int, Material, list[tuple[str, ...]]]] = []
    for m in shop.materials:
        _, m_toks = _material_keys(m)
        got = [t for t in m_toks if t and frozenset(t) <= have_set and not Counter(t) - have]
        if got:
            found.append((max(len(t) for t in got), m, got))
    if not found:
        return None
    found.sort(key=lambda x: -x[0])
    if len(found) > 1 and found[1][0] == found[0][0]:
        return None
    best, cover = found[0][1], {tok for t in found[0][2] for tok in t}
    for _, _, got in found[1:]:
        if any(not set(t) <= cover for t in got):
            return None
    return best


_DUAL_CERT_CLASS: MappingProxyType[str, str] = MappingProxyType({
    "SS304L": "SS304",
    "SS316L": "SS316",
})

_GROUP_REF: dict[str, tuple[CuttingData, float]] = {}
for _mat, _cd in _MATERIALS:
    _GROUP_REF.setdefault(_cd.group, (_cd, _mat.machinability))


def _scale_cutting_data(ref: CuttingData, scale: float) -> CuttingData:
    return CuttingData(
        group=ref.group,
        kc11=ref.kc11 / scale ** 0.5,
        mc=ref.mc,
        vc_mill=ref.vc_mill * scale,
        vc_drill=ref.vc_drill * scale,
        f_drill_per_mm_dia=ref.f_drill_per_mm_dia,
        vc_turn=ref.vc_turn * scale,
        f_turn_rough=ref.f_turn_rough,
        f_turn_finish=ref.f_turn_finish,
        vc_tap=ref.vc_tap * scale,
        finish_rate_mm2_min=ref.finish_rate_mm2_min * scale,
        saw_rate_cm2_min=ref.saw_rate_cm2_min * scale,
        laser_k=None,
        anodizable=ref.anodizable,
        heat_treatable=ref.heat_treatable,
    )


def cutting_data(material: Material) -> CuttingData:
    """Cutting data for a shop material. Materials outside the demo table get a
    conservative steel-like default (or group-scaled row when `cutting_class`
    names a material group like "aluminum"): the reference row scaled by
    machinability, so a fallback never quotes the aluminium row's much higher
    speeds under a "steel" label. ``laser_k`` stays None: no verified fibre-laser
    speed is claimed for a material the table does not cover."""
    cls = material.cutting_class.strip() if material.cutting_class else ""
    if cls:
        cd = CUTTING_DATA.get(cls) or CUTTING_DATA.get(_DUAL_CERT_CLASS.get(cls.upper(), ""))
        if cd is not None:
            return cd
        grp = _GROUP_REF.get(cls.lower())
        if grp is not None:
            ref_cd, ref_mach = grp
            m = max(material.machinability, 0.1)
            scale = m / max(ref_mach, 0.1)
            return _scale_cutting_data(ref_cd, scale)
        raise ValueError(f"Unknown cutting_class {material.cutting_class!r} for material {material.code!r}")
    cd = CUTTING_DATA.get(material.code) or CUTTING_DATA.get(_DUAL_CERT_CLASS.get(material.code.upper(), ""))
    if cd is not None:
        return cd
    m = max(material.machinability, 0.1)
    ref = CUTTING_DATA.get("CS1018")  # the reference steel row every fallback scales
    if ref is None:  # the demo table always carries it; keep a literal steel row if it ever does not
        ref = CuttingData(group="steel", kc11=1500.0, mc=0.25, vc_mill=180.0, vc_drill=60.0,
                          f_drill_per_mm_dia=0.015, vc_turn=220.0, f_turn_rough=0.25, f_turn_finish=0.10,
                          vc_tap=10.0, finish_rate_mm2_min=4000.0, saw_rate_cm2_min=35.0, laser_k=None)
    return _scale_cutting_data(ref, m)


# what a cutting machine of each kind has when the shop gave no physics for it
_KIND_DEFAULT: MappingProxyType[str, WorkCenterData] = MappingProxyType(
    {wc.kind: d for wc, d in reversed(_WC)}
)
_WC_DATA_FIELDS: frozenset[str] = frozenset(WorkCenterData.__dataclass_fields__)


def wc_data(wc: WorkCenter) -> WorkCenterData:
    """Physics for a work center: the shop's own `WorkCenter.physics` (from its CSV),
    over the demo data for the same id, over the demo data for the same kind. A shop
    VMC with a new id therefore keeps a spindle power limit instead of none."""
    base = WORK_CENTER_DATA.get(wc.id) or _KIND_DEFAULT.get(wc.kind) or WorkCenterData()
    if not wc.physics:
        return replace(base, max_sheet_mm=dict(base.max_sheet_mm))
    unknown = [k for k in wc.physics if k not in _WC_DATA_FIELDS]
    if unknown:
        log.warning("WorkCenter %r ignoring unknown physics keys: %s", wc.id, ", ".join(sorted(unknown)))
    upd = {k: v for k, v in wc.physics.items() if k in _WC_DATA_FIELDS and v is not None}
    if "max_sheet_mm" in upd and isinstance(upd["max_sheet_mm"], dict):
        upd["max_sheet_mm"] = dict(upd["max_sheet_mm"])
    else:
        upd["max_sheet_mm"] = dict(base.max_sheet_mm)
    return replace(base, **upd)
