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

from dataclasses import dataclass, field, replace

from mfgr.model import Material, ShopConfig, WorkCenter

# --- labor: BLS OEWS May 2025 median hourly wage x burden ---------------------
BURDEN = 1.38
WAGE = {"machinist": 28.24, "welder": 25.84, "inspector": 23.35, "press_setter": 22.27}


def labor_rate(trade: str) -> float:
    return round(WAGE[trade] * BURDEN, 2)


def machine_rate_per_hr(price: float, years: float = 7.0, maint_frac: float = 0.06, tooling_per_yr: float = 0.0,
                        power_kw: float = 0.0, kwh_price: float = 0.12, floor_ft2: float = 0.0,
                        ft2_cost_per_yr: float = 12.0, hours_per_yr: float = 2400.0) -> float:
    """Cost of ownership per utilised hour (excludes labor and plant overhead).
    Example: a $150k VMC, 7 years, 6% maintenance, $8k/yr tooling, 15 kW at 70%
    average draw, 150 ft2 -> about $20/h."""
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


@dataclass(frozen=True)
class CuttingData:
    """Cutting data per material (carbide tooling, flood coolant)."""

    group: str  # "aluminum", "steel", "stainless", "plastic"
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
                       max_sheet_mm={"steel": 20.0, "stainless": 12.0, "aluminum": 10.0}),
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
]

WORK_CENTER_DATA: dict[str, WorkCenterData] = {wc.id: d for wc, d in _WC}

# ---------------------------------------------------------------------------
# Materials
# ---------------------------------------------------------------------------

_MATERIALS: list[tuple[Material, CuttingData]] = [
    (
        Material(code="AL6061-T6", name="Aluminum 6061-T6", density_g_cm3=2.70, machinability=1.00,
                 mrr_cm3_per_min_baseline=60.0),
        CuttingData(group="aluminum", kc11=700.0, mc=0.25, vc_mill=400.0, vc_drill=120.0, f_drill_per_mm_dia=0.020,
                    vc_turn=350.0, f_turn_rough=0.30, f_turn_finish=0.12, vc_tap=20.0,
                    finish_rate_mm2_min=9000.0, saw_rate_cm2_min=90.0, laser_k=24000.0, anodizable=True,
                    aliases=("6061", "6061-T6", "6061-T651", "AL6061", "AL 6061", "ALUMINUM 6061")),
    ),
    (
        Material(code="AL7075-T6", name="Aluminum 7075-T6", density_g_cm3=2.81, machinability=0.90,
                 mrr_cm3_per_min_baseline=55.0),
        CuttingData(group="aluminum", kc11=800.0, mc=0.25, vc_mill=350.0, vc_drill=100.0, f_drill_per_mm_dia=0.018,
                    vc_turn=300.0, f_turn_rough=0.28, f_turn_finish=0.10, vc_tap=18.0,
                    finish_rate_mm2_min=8000.0, saw_rate_cm2_min=80.0, laser_k=22000.0, anodizable=True,
                    heat_treatable=True,
                    aliases=("7075", "7075-T6", "7075-T651", "AL7075", "AL 7075", "ALUMINUM 7075")),
    ),
    (
        Material(code="SS304", name="Stainless steel 304", density_g_cm3=8.00, machinability=0.30,
                 mrr_cm3_per_min_baseline=10.0),
        CuttingData(group="stainless", kc11=2100.0, mc=0.21, vc_mill=110.0, vc_drill=40.0, f_drill_per_mm_dia=0.012,
                    vc_turn=150.0, f_turn_rough=0.22, f_turn_finish=0.08, vc_tap=6.0,
                    finish_rate_mm2_min=2500.0, saw_rate_cm2_min=15.0, laser_k=22000.0,
                    aliases=("304", "304L", "SS 304", "AISI 304", "STAINLESS 304")),
    ),
    (
        Material(code="CS1018", name="Carbon steel 1018 cold rolled", density_g_cm3=7.87, machinability=0.45,
                 mrr_cm3_per_min_baseline=20.0),
        CuttingData(group="steel", kc11=1500.0, mc=0.25, vc_mill=180.0, vc_drill=60.0, f_drill_per_mm_dia=0.015,
                    vc_turn=220.0, f_turn_rough=0.25, f_turn_finish=0.10, vc_tap=10.0,
                    finish_rate_mm2_min=4000.0, saw_rate_cm2_min=35.0, laser_k=20000.0, heat_treatable=False,
                    aliases=("1018", "C1018", "AISI 1018", "MILD STEEL 1018")),
    ),
    (
        Material(code="AS4140", name="Alloy steel 4140 annealed", density_g_cm3=7.85, machinability=0.35,
                 mrr_cm3_per_min_baseline=15.0),
        CuttingData(group="steel", kc11=1800.0, mc=0.26, vc_mill=150.0, vc_drill=50.0, f_drill_per_mm_dia=0.013,
                    vc_turn=180.0, f_turn_rough=0.25, f_turn_finish=0.10, vc_tap=8.0,
                    finish_rate_mm2_min=3200.0, saw_rate_cm2_min=25.0, laser_k=19000.0, heat_treatable=True,
                    aliases=("4140", "AISI 4140", "4140 ANNEALED", "4140 HT", "4140PH")),
    ),
    (
        Material(code="A36", name="Structural steel A36", density_g_cm3=7.85, machinability=0.40,
                 mrr_cm3_per_min_baseline=18.0),
        CuttingData(group="steel", kc11=1550.0, mc=0.25, vc_mill=170.0, vc_drill=55.0, f_drill_per_mm_dia=0.015,
                    vc_turn=200.0, f_turn_rough=0.25, f_turn_finish=0.10, vc_tap=9.0,
                    finish_rate_mm2_min=3800.0, saw_rate_cm2_min=35.0, laser_k=20000.0,
                    aliases=("ASTM A36", "A-36", "MILD STEEL", "HRS")),
    ),
    (
        Material(code="POM", name="Acetal homopolymer (Delrin)", density_g_cm3=1.41, machinability=1.30,
                 mrr_cm3_per_min_baseline=80.0),
        CuttingData(group="plastic", kc11=250.0, mc=0.20, vc_mill=500.0, vc_drill=150.0, f_drill_per_mm_dia=0.025,
                    vc_turn=400.0, f_turn_rough=0.30, f_turn_finish=0.12, vc_tap=25.0,
                    finish_rate_mm2_min=10000.0, saw_rate_cm2_min=120.0, laser_k=None,
                    aliases=("DELRIN", "ACETAL", "POM-H", "POM-C", "DELRIN 150")),
    ),
]

CUTTING_DATA: dict[str, CuttingData] = {m.code: c for m, c in _MATERIALS}


def demo_shop() -> ShopConfig:
    """The fake job shop: 15 work centers, 7 materials."""
    return ShopConfig(
        name="Demo Precision Machining",
        work_centers=[wc.model_copy(deep=True) for wc, _ in _WC],
        materials=[m.model_copy(deep=True) for m, _ in _MATERIALS],
        rules=[
            "stock_prep", "turn_rotational", "mill_setup_per_axis", "five_axis_compound", "five_axis_consolidate", "price_setup_plans",
            "sheet_laser_brake", "deburr_after_cut", "wash", "outside_finish",
            "inspect_after_critical", "cmm_tight_tolerance", "final_inspect", "pack",
        ],
    )


def _norm(s: str) -> str:
    return "".join(ch for ch in s.upper() if ch.isalnum())


# spelling variants and abbreviations that name the same thing
_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ALUMINIUM": ("ALUMINUM",), "ALU": ("ALUMINUM",), "AL": ("ALUMINUM",),
    "SS": ("STAINLESS", "STEEL"), "INOX": ("STAINLESS", "STEEL"),
}
_FILLER = {"ALLOY", "GRADE"}


def _tokens(s: str) -> tuple[str, ...]:
    """Order-free token key: upper case, split at every non-alphanumeric and at each
    letter/digit boundary, synonyms expanded, filler words dropped. "6061-T6 aluminium",
    "Aluminum 6061-T6" and "AL6061-T6" all give the same key; "6061" alone does not."""
    import re

    out: list[str] = []
    for word in re.findall(r"[A-Z]+|[0-9]+", s.upper()):
        if word in _FILLER:
            continue
        out += list(_SYNONYMS.get(word, (word,)))
    return tuple(sorted(out))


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
        texts = [m.code, m.name, *m.aliases]
        cd = CUTTING_DATA.get(m.code)
        if cd:
            texts += list(cd.aliases)
        if key in {_norm(t) for t in texts} or toks in {_tokens(t) for t in texts}:
            hits.append(m)
    return hits[0] if len(hits) == 1 else None


def cutting_data(material: Material) -> CuttingData:
    """Cutting data for a shop material. Materials outside the demo table get a
    conservative steel-like default scaled by machinability."""
    cd = CUTTING_DATA.get(material.cutting_class or material.code)  # the shop file may borrow a class
    if cd is not None:
        return cd
    m = max(material.machinability, 0.1)
    return CuttingData(group="steel", kc11=1500.0 / m ** 0.5, mc=0.25, vc_mill=400.0 * m, vc_drill=120.0 * m,
                       f_drill_per_mm_dia=0.015, vc_turn=350.0 * m, f_turn_rough=0.25, f_turn_finish=0.10,
                       vc_tap=20.0 * m, finish_rate_mm2_min=9000.0 * m, saw_rate_cm2_min=90.0 * m, laser_k=None)


# what a cutting machine of each kind has when the shop gave no physics for it
_KIND_DEFAULT = {wc.kind: d for wc, d in reversed(_WC)}


def wc_data(wc: WorkCenter) -> WorkCenterData:
    """Physics for a work center: the shop's own `WorkCenter.physics` (from its CSV),
    over the demo data for the same id, over the demo data for the same kind. A shop
    VMC with a new id therefore keeps a spindle power limit instead of none."""
    base = WORK_CENTER_DATA.get(wc.id) or _KIND_DEFAULT.get(wc.kind) or WorkCenterData()
    if not wc.physics:
        return base
    known = {f for f in WorkCenterData.__dataclass_fields__}
    upd = {k: v for k, v in wc.physics.items() if k in known and v is not None}
    return replace(base, **upd)
