"""Standard-data / physics time model. All formulas written for this project
from first principles (spindle speed from cutting speed, feed rate from feed per
rev, Kienzle specific cutting force for the spindle power limit, MRR for bulk
removal). Units: mm, minutes.

The formulas are the standard textbook relations, written out in our own code:
  spindle speed     n  = 1000 * Vc / (pi * D)                [rev/min]
  feed rate         vf = n * f   (drill: f = k_f * D)        [mm/min]
  drill time        t  = (depth + 0.3 D tip + 2 mm approach) / vf, x1.3 / x1.6 peck
                         penalty above 3xD / 6xD
  tap time          t  = 2 * (depth + 2p) / (n * p)          (in and reverse out)
  Kienzle           kc = kc1.1 * h^-mc;  power-limited MRR Q = P * eta / kc
  bulk / pocket     t  = V / MRR (MRR derated for full-width slotting and pockets)
  small end mills   vf = n * fz(D) * z, fz and depth of cut scale with D below 12 mm;
                    pocket t = passes * (area / stepover + perimeter) / vf, a through
                    window or slot is contoured (passes * perimeter / vf) and the slug drops
  finishing         t  = area / area-rate
  turning           t  = L / (n * f) per pass
  laser             t  = cut length / v(t),  v = k / t^1.3,  + pierces + rapids
  press brake       t  = bends * (stroke + handling) + flips
Cutting-data magnitudes are kept in line with the public-domain Machining Data
Handbook, 3rd ed. (US Air Force Machinability Data Center, 1980, DTIC ADA092694 /
ADA092695, approved for public release). Setup is built from elements (default +
fixture per clamping + tool loads + prove-out) after the structure of the US Navy
NAVFAC/NAVDOCKS P-700 engineered performance standards for machine shops (1966).
No values were copied from either; see `shop.py` for the numbers we use.

`op_times(planned_op, ...)` returns setup, labor-run and machine-run minutes per
part plus a breakdown dict and the numeric features that the calibration model
learns on.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from mfgr.model import Feature, FeatureKind, Material, PartGeometry, PartInput

from .rules import HOLE_KINDS, PlannedOp, half_band, part_dims, stock_dims
from .shop import CuttingData, WorkCenterData, cutting_data, wc_data

K = FeatureKind

MAX_RPM_MILL = 12000.0
MAX_RPM_LATHE = 4000.0
POSITION_MIN = 0.03  # rapid + approach per feature
SPOT_DRILL_MIN = 0.05  # spot per hole
ETA_SPINDLE = 0.8
HM_ROUGH = 0.10  # mean chip thickness for roughing, mm
INTERPOLATE_ABOVE_DIA = 25.0  # holes bigger than this are helix-milled, not drilled
FACE_MILL_DIA = 50.0
FACE_MILL_TEETH = 5
FACE_FZ = 0.10
FACE_STEPOVER = 0.7 * FACE_MILL_DIA
# end-mill feed per tooth at the reference diameter, by material group (carbide, flood)
FZ_REF = {"aluminum": 0.08, "plastic": 0.10, "steel": 0.05, "stainless": 0.04, "brass": 0.07, "titanium": 0.04}

# bench work done by hand: labor time only, no machine time
MANUAL_TAGS = frozenset({"deburr", "wash", "inspect_inproc", "inspect_final", "pack"})
_POCKET_ROUGH_REVIEW_MIN = 480.0  # >1 shift roughing one pocket/slot indicates MRR floor/geometry needs review

# press-in (self-clinching) hardware, manual insertion press: pick, place, press one insert
PRESS_MIN_PER_INSERT = 0.12  # min (about 7 s) per insert
PRESS_HANDLE_MIN = 0.3  # min per part: orient the panel at the anvil, put it down
PRESS_TOOLING_MIN = 3.0  # min per insert type: change the anvil and punch, test press
EM_REF_DIA = 12.0  # fz and axial depth stop growing above this diameter
EM_FLUTES = 3
EM_MIN_DIA = 1.0  # smallest end mill the shop runs
EM_MAX_DIA = 16.0
PASS_RETRACT_MIN = 0.01  # retract + plunge between depth passes
SKIN_PER_PASS = 2.0
SOFT_JAW_MIN = 20.0  # cut soft jaws (or set a pin fixture) for op 2 on a profiled part  # mm of stock per face-mill pass on the back


@dataclass
class OpTimes:
    setup_min: float
    labor_min: float  # labor-run per part
    machine_min: float  # machine-run per part
    breakdown: dict[str, float] = field(default_factory=dict)
    features: dict[str, float] = field(default_factory=dict)
    tools: list[str] = field(default_factory=list)  # tool keys (feature_tools) the op loads

    @property
    def run_min(self) -> float:
        """The per-part time history is calibrated on (the op's duration per part)."""
        return max(self.labor_min, self.machine_min)


# ---------------------------------------------------------------------------
# cutting formulas
# ---------------------------------------------------------------------------

def rpm(vc_m_min: float, dia_mm: float, cap: float) -> float:
    return min(1000.0 * vc_m_min / (math.pi * max(dia_mm, 0.5)), cap)


def kienzle_kc(cd: CuttingData, h_mm: float) -> float:
    """Specific cutting force kc = kc1.1 * h^-mc (N/mm^2)."""
    return cd.kc11 * max(h_mm, 0.01) ** (-cd.mc)


def power_limited_mrr_cm3_min(cd: CuttingData, spindle_kw: float, h_mm: float = HM_ROUGH) -> float:
    """MRR at which cutting power reaches the usable spindle power.
    P [W] = kc [N/mm^2] * Q [mm^3/s] / 1000  ->  Q = P*eta*1000/kc."""
    if spindle_kw <= 0:
        return math.inf
    q_mm3_s = spindle_kw * 1000.0 * ETA_SPINDLE * 1000.0 / kienzle_kc(cd, h_mm)
    return q_mm3_s * 60.0 / 1000.0


def effective_mrr_cm3_min(mat: Material, cd: CuttingData, wcd: WorkCenterData) -> float:
    practical = mat.mrr_cm3_per_min_baseline * wcd.mrr_factor
    return max(min(practical, power_limited_mrr_cm3_min(cd, wcd.spindle_kw)), 0.5)


def em_feed_mm_min(cd: CuttingData, dia: float) -> float:
    """End-mill feed: vf = n * fz * z, with fz proportional to D below the reference size."""
    n = rpm(cd.vc_mill, dia, MAX_RPM_MILL)
    fz = FZ_REF.get(cd.group, 0.05) * min(dia / EM_REF_DIA, 1.0)
    return n * fz * EM_FLUTES


def em_passes(dia: float, depth: float, slotting: bool = False) -> int:
    """Depth passes: axial depth 1 x D for D >= 6 mm, 0.5 x D for small tools, halved again
    when slotting full width."""
    ap = dia * (1.0 if dia >= 6.0 else 0.5) * (0.5 if slotting else 1.0)
    ap = min(ap, EM_REF_DIA)
    return max(math.ceil(depth / max(ap, 0.05) - 1e-9), 1)


def pocket_tool_dia(f: Feature) -> float:
    """The end mill a programmer would pick: under the corner radius (0.8 x 2r), under the
    width, between the shop's smallest and largest pocketing tools."""
    r = _p(f, "radius")
    w = _p(f, "width")
    cands = [EM_REF_DIA]
    if r:
        cands.append(1.6 * r)
    if w:
        cands.append(0.8 * w if f.kind == K.slot or (f.params.get("through") or 0) > 0 else w)
    return min(max(min(cands), EM_MIN_DIA), EM_MAX_DIA)


def drill_min(cd: CuttingData, dia: float, depth: float) -> float:
    """Twist-drill cycle: (depth + tip + approach) / (n * f), with peck penalty."""
    n = rpm(cd.vc_drill, dia, MAX_RPM_MILL)
    f = max(cd.f_drill_per_mm_dia * dia, 0.02)
    length = depth + 0.3 * dia + 2.0
    t = length / (n * f)
    ratio = depth / max(dia, 0.1)
    if ratio > 6:
        t *= 1.6
    elif ratio > 3:
        t *= 1.3
    return t


def metric_pitch(dia: float) -> float:
    """Coarse-thread pitch for a nominal diameter (ISO metric coarse series)."""
    table = [(1.6, 0.35), (2, 0.4), (2.5, 0.45), (3, 0.5), (4, 0.7), (5, 0.8), (6, 1.0), (8, 1.25),
             (10, 1.5), (12, 1.75), (14, 2.0), (16, 2.0), (20, 2.5), (24, 3.0), (30, 3.5), (36, 4.0)]
    best = min(table, key=lambda r: abs(r[0] - dia))
    return best[1]


def tap_min(cd: CuttingData, dia: float, depth: float, pitch: float | None) -> float:
    p = pitch or metric_pitch(dia)
    n = rpm(cd.vc_tap, dia, 2000.0)
    return 2.0 * (depth + 2 * p) / (n * p)  # feed in and reverse out


def face_mill_rate_mm2_min(cd: CuttingData) -> float:
    n = rpm(cd.vc_mill, FACE_MILL_DIA, MAX_RPM_MILL)
    vf = FACE_FZ * FACE_MILL_TEETH * n
    return vf * FACE_STEPOVER


# ---------------------------------------------------------------------------
# feature helpers
# ---------------------------------------------------------------------------

def _p(f: Feature, *names: str, default: float | None = None) -> float | None:
    for n in names:
        v = f.params.get(n)
        if v is not None:
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv) and fv > 0:
                return fv
    return default


def _nonpositive(f: Feature, *names: str) -> tuple[str, float] | None:
    for n in names:
        v = f.params.get(n)
        if v is not None:
            try:
                fv = float(v)
            except (TypeError, ValueError):
                return n, math.nan
            if not (math.isfinite(fv) and fv > 0):
                return n, fv
    return None


def axis_extent(geo: PartGeometry, f: Feature) -> float:
    s = part_dims(geo)
    if f.axis is None:
        return min(s)
    a = (abs(f.axis.x), abs(f.axis.y), abs(f.axis.z))
    n = math.sqrt(sum(x * x for x in a)) or 1.0
    return sum(s[i] * a[i] / n for i in range(3))


def hole_depth(geo: PartGeometry, f: Feature) -> float:
    d = _p(f, "depth")
    if d is not None:
        return d
    if f.kind == K.through_hole or geo.is_sheet_metal:
        return geo.sheet_thickness_mm if geo.is_sheet_metal and geo.sheet_thickness_mm else axis_extent(geo, f)
    dia = _p(f, "diameter", default=6.0) or 6.0
    return 2.0 * dia  # blind hole of unknown depth: assume 2xD (flagged by caller)


def feature_volume(geo: PartGeometry, f: Feature) -> float:
    if f.kind in HOLE_KINDS:
        d = _p(f, "diameter", default=0.0) or 0.0
        v = math.pi / 4 * d * d * hole_depth(geo, f)
        if f.kind == K.counterbore:
            cd = _p(f, "cbore_diameter", "counterbore_diameter", default=d * 1.6) or d * 1.6
            cdep = _p(f, "cbore_depth", "counterbore_depth", default=d * 0.6) or d * 0.6
            v += math.pi / 4 * max(cd * cd - d * d, 0.0) * cdep
        return v
    if f.kind in (K.pocket, K.slot, K.step):
        L = _p(f, "length", default=0.0) or 0.0
        W = _p(f, "width", default=0.0) or 0.0
        D = _p(f, "depth", "height", default=0.0) or 0.0
        return (_p(f, "area", default=L * W) or 0.0) * D
    return 0.0


def _missing(f: Feature, names: list[str]) -> bool:
    return not any((f.params.get(n) or 0) > 0 for n in names)


# ---------------------------------------------------------------------------
# per-op models
# ---------------------------------------------------------------------------

def feature_tools(geo: PartGeometry, f: Feature, lathe: bool) -> set[str]:
    """The tools a feature is cut with, as keys: ``spot``, ``drill_<dia .2f>``, ``tap_<dia .1f>``,
    ``cbore_<dia .1f>``, ``em_<dia .1f>``, ``rough_em``, ``finish_em``, ``face_mill``,
    ``chamfer_mill``, ``ball_em``, ``turn_rough``, ``turn_finish``. The same choices the time
    model makes (hole sizes default as it does), so the tool list and the tool-change count agree."""
    out: set[str] = set()
    if f.kind in HOLE_KINDS:
        d = _p(f, "diameter")
        d = 6.0 if d is None else d
        if d > INTERPOLATE_ABOVE_DIA and not lathe:
            return {"rough_em", "finish_em"}
        if not lathe:
            out.add("spot")
        drill_d = d
        if f.kind == K.threaded_hole:
            p = _p(f, "pitch", "thread_pitch")
            drill_d = d - (p or metric_pitch(d))
            if drill_d <= 0:
                drill_d = max(0.5 * d, 0.5)
        out.add(f"drill_{drill_d:.2f}")
        if f.kind == K.threaded_hole:
            out.add(f"tap_{d:.1f}")
        if f.kind == K.counterbore:
            cdia = _p(f, "cbore_diameter", "counterbore_diameter", default=d * 1.6) or d * 1.6
            out.add(f"cbore_{cdia:.1f}")
    elif f.kind in (K.pocket, K.slot):
        out.add(f"em_{pocket_tool_dia(f):.1f}")
    elif f.kind == K.step:
        out |= {"rough_em", "finish_em"}
    elif f.kind == K.planar_face:
        if not lathe:
            out.add("face_mill")
    elif f.kind == K.outer_profile:
        out.add("finish_em")
    elif f.kind == K.turned_diameter:
        out |= {"turn_rough", "turn_finish"}
    elif f.kind == K.chamfer:
        out.add("chamfer_mill" if not lathe else "turn_finish")
    elif f.kind == K.fillet:
        out.add("ball_em" if not lathe else "turn_finish")
    return out


def _machining(op: PlannedOp, part: PartInput, geo: PartGeometry, mat: Material, notes: list[str],
               all_fvol: float | None = None) -> OpTimes:
    cd = cutting_data(mat)
    wcd = wc_data(op.wc)
    lathe = op.tag == "turn"
    mrr_cm3 = effective_mrr_cm3_min(mat, cd, wcd)
    mrr = mrr_cm3 * 1000.0  # mm^3/min
    feats = [f for f in geo.features if f.id in op.feature_ids]
    bd: dict[str, float] = {}

    def add(k: str, v: float) -> None:
        bd[k] = bd.get(k, 0.0) + v

    tools: set[str] = set()
    n_holes = n_threads = n_pockets = 0
    fvol = 0.0
    for f in feats:
        add("positioning", POSITION_MIN)
        tools |= feature_tools(geo, f, lathe)
        if f.kind in HOLE_KINDS:
            n_holes += 1
            d = _p(f, "diameter")
            if d is None:
                bad = _nonpositive(f, "diameter")
                if bad is not None:
                    notes.append(f"{f.id}: degenerate hole diameter ({bad[1]:g} mm); assumed 6 mm")
                else:
                    notes.append(f"{f.id}: hole diameter missing; assumed 6 mm")
                d = 6.0
            depth = hole_depth(geo, f)
            if f.kind == K.blind_hole and _missing(f, ["depth"]):
                notes.append(f"{f.id}: blind hole depth missing; assumed 2 x D")
            fvol += feature_volume(geo, f)
            if d > INTERPOLATE_ABOVE_DIA and not lathe:
                vol = math.pi / 4 * d * d * depth
                add("hole_interpolate", vol / (mrr * 0.6) + math.pi * d * depth / cd.finish_rate_mm2_min)
            else:
                if not lathe:
                    add("spot_drill", SPOT_DRILL_MIN)
                drill_d = d
                if f.kind == K.threaded_hole:
                    p = _p(f, "pitch", "thread_pitch")
                    if p is None and (bad := _nonpositive(f, "pitch", "thread_pitch")) is not None:
                        notes.append(f"{f.id}: non-positive thread {bad[0]} ({bad[1]:g} mm); assumed coarse pitch")
                    pitch = p or metric_pitch(d)
                    drill_d = d - pitch
                    if drill_d <= 0:
                        drill_d = max(0.5 * d, 0.5)
                        notes.append(
                            f"{f.id}: tap drill diameter ({d:g} - {pitch:g}) <= 0; "
                            f"clamped to {drill_d:g} mm — check thread callout"
                        )
                add("drill", drill_min(cd, drill_d, depth))
                if f.kind == K.threaded_hole:
                    n_threads += 1
                    tdepth = _p(f, "thread_depth", default=depth) or depth
                    add("tap", tap_min(cd, d, tdepth, _p(f, "pitch", "thread_pitch")))
                if f.kind == K.counterbore:
                    cdia = _p(f, "cbore_diameter", "counterbore_diameter", default=d * 1.6) or d * 1.6
                    cdep = _p(f, "cbore_depth", "counterbore_depth", default=d * 0.6) or d * 0.6
                    if _missing(f, ["cbore_diameter", "counterbore_diameter"]):
                        notes.append(f"{f.id}: counterbore size missing; assumed 1.6D x 0.6D")
                    if _p(f, "cbore_depth", "counterbore_depth") is None and (
                        bad := _nonpositive(f, "cbore_depth", "counterbore_depth")
                    ) is not None:
                        notes.append(f"{f.id}: non-positive {bad[0]} ({bad[1]:g} mm); assumed 0.6 x D")
                    add("counterbore", drill_min(cd, cdia, cdep) * 0.8)
        elif f.kind in (K.pocket, K.slot):
            n_pockets += 1
            L, W, D = (_p(f, "length"), _p(f, "width"), _p(f, "depth"))
            if None in (L, W, D):
                notes.append(f"{f.id} {f.kind.value}: the model gives no full length/width/depth, so its cut "
                             f"time is understated: check the cycle time for {f.id}")
            if (bad := _nonpositive(f, "radius")) is not None:
                notes.append(f"{f.id}: non-positive corner radius ({bad[1]:g} mm); check model")
            L, W, D = L or 0.0, W or 0.0, D or 0.0
            through = (f.params.get("through") or 0) > 0
            area = _p(f, "area", default=L * W) or 0.0
            per = _p(f, "perimeter", default=2 * (L + W)) or 0.0
            vol = area * D
            fvol += vol
            dt = pocket_tool_dia(f)
            if W and W < EM_MIN_DIA:
                notes.append(f"{f.id}: {f.kind.value} {W:.2f} mm wide is narrower than the smallest end mill "
                             f"({EM_MIN_DIA:.0f} mm); check the model (sliver or text?)")
            vf = em_feed_mm_min(cd, dt)
            full_width = f.kind == K.slot and not through and dt >= W - 1e-6
            passes = em_passes(dt, D, slotting=full_width)
            if through and area > 3.0 * dt * dt:
                path = passes * per  # contour the window, the slug drops out
            elif full_width:
                path = passes * max(L - W, 0.0)
            else:
                path = passes * (area / (0.4 * dt) + per)  # clear at 40 % stepover, then the wall
            t_cut = path / vf + passes * PASS_RETRACT_MIN
            factor = 0.5 if f.kind == K.slot else 0.6  # power limit for big tools
            rough_min = max(t_cut, vol / (mrr * factor))
            if rough_min > _POCKET_ROUGH_REVIEW_MIN:
                notes.append(
                    f"{f.id} {f.kind.value}: estimated roughing time ({rough_min:.0f} min) exceeds "
                    f"{_POCKET_ROUGH_REVIEW_MIN:.0f} min (MRR {mrr_cm3:.2f} cm3/min); confirm tooling and feed"
                )
            add(f.kind.value + "_rough", rough_min)
            add(f.kind.value + "_finish", per * D / (cd.finish_rate_mm2_min * min(dt / EM_REF_DIA, 1.0)))
        elif f.kind == K.step and _p(f, "flat") and _p(f, "across_flats") and _p(f, "shaft_diameter") \
                and _p(f, "length") and _p(f, "shaft_diameter") > _p(f, "across_flats"):
            # wrench flats on a shaft: each flat cuts a circular segment off the round,
            # its chord wide and (dia - across flats) / 2 deep over the flat length
            L, R, h = _p(f, "length"), _p(f, "shaft_diameter") / 2, _p(f, "across_flats") / 2
            n_flats = int(_p(f, "count") or 1)
            W = 2 * math.sqrt(R * R - h * h)
            seg = R * R * math.acos(h / R) - h * math.sqrt(R * R - h * h)
            fvol += n_flats * seg * L
            add("flat_rough", n_flats * seg * L / (mrr * 0.8))
            add("flat_finish", n_flats * L * W / cd.finish_rate_mm2_min)
        elif f.kind == K.step:
            L, W, D = (_p(f, "length"), _p(f, "width"), _p(f, "depth", "height"))
            if D is None and _p(f, "boss") and _p(f, "thickness") and axis_extent(geo, f) > _p(f, "thickness"):
                # a lug left standing at its thickness: the stock above it along the
                # axis is what the step removes
                D = axis_extent(geo, f) - _p(f, "thickness")
            if None in (L, W, D):
                notes.append(f"{f.id} step: the model gives no full length/width/height, so its cut time is "
                             f"understated: check the cycle time for {f.id}")
            L, W, D = L or 0.0, W or 0.0, D or 0.0
            fvol += L * W * D
            add("step_rough", L * W * D / (mrr * 0.8))
            add("step_finish", (L * W + L * D) / cd.finish_rate_mm2_min)
        elif f.kind == K.planar_face:
            area = _p(f, "area")
            if area is None:
                L, W = _p(f, "length"), _p(f, "width")
                area = (L * W) if (L and W) else None
            if area is None:
                s = sorted(part_dims(geo))
                area = s[1] * s[2]
            if lathe:
                d = math.sqrt(4 * area / math.pi)
                n = rpm(cd.vc_turn, d, MAX_RPM_LATHE)
                add("face", (d / 2) / (n * cd.f_turn_finish) + 0.1)
            else:
                add("face_mill", area / face_mill_rate_mm2_min(cd))
        elif f.kind == K.outer_profile:
            per = _p(f, "length", "perimeter")
            dep = _p(f, "depth", "height")
            s = part_dims(geo)
            per = per or 2 * (s[0] + s[1])
            dep = dep or min(s)
            vf = em_feed_mm_min(cd, EM_REF_DIA)
            passes = em_passes(EM_REF_DIA, dep)
            add("profile", (passes + 1) * per / vf + passes * PASS_RETRACT_MIN)  # rough passes + finish
        elif f.kind == K.turned_diameter:
            d = _p(f, "diameter")
            if d is None:
                d = max(part_dims(geo))
                bad = _nonpositive(f, "diameter")
                if bad is not None:
                    notes.append(f"{f.id}: degenerate turned diameter ({bad[1]:g} mm); assumed {d:g} mm")
                else:
                    notes.append(f"{f.id}: turned diameter missing")
            L = _p(f, "length") or axis_extent(geo, f)
            n = rpm(cd.vc_turn, d, MAX_RPM_LATHE)
            add("turn_finish", L / (n * cd.f_turn_finish) + L / (n * cd.f_turn_rough))  # semi + finish
        elif f.kind == K.chamfer:
            L = _p(f, "length", default=None)
            if L is None:
                d = _p(f, "diameter")
                L = math.pi * d if d else 40.0
                if d is None and (bad := _nonpositive(f, "length", "diameter")) is not None:
                    notes.append(f"{f.id}: non-positive chamfer {bad[0]} ({bad[1]:g} mm); assumed {L:g} mm")
            add("chamfer", L / (1200.0 * max(cd.vc_mill / 400.0, 0.25)) + 0.05)
        elif f.kind == K.fillet:
            if (bad := _nonpositive(f, "radius", "length")) is not None:
                notes.append(f"{f.id}: non-positive fillet {bad[0]} ({bad[1]:g} mm)")
            r = _p(f, "radius", default=2.0) or 2.0
            L = _p(f, "length", default=40.0) or 40.0
            add("fillet", (math.pi / 2 * r * L) / (cd.finish_rate_mm2_min * 0.3) + 0.05)

    # bulk removal (stock to envelope) assigned to this op
    bulk = 0.0
    share = 1.0 if op.ctx.get("bulk") else float(op.ctx.get("bulk_share") or 0.0)
    if share > 0:
        total_fvol = _cached_all_feature_volume(geo) if all_fvol is None else all_fvol
        bulk = max(geo.removed_volume_mm3 - total_fvol, 0.0) * share
        add("bulk_rough", bulk / mrr)
        # finish skin on the outside: lathe skins handled by turned diameters; mills face the top
        if not lathe and bulk > 0:
            s = sorted(part_dims(geo))
            add("bulk_finish", s[1] * s[2] / face_mill_rate_mm2_min(cd))
            tools |= {"face_mill", "rough_em"}
        elif lathe and bulk > 0:
            tools.add("turn_rough")

    # op 2: face the back skin to thickness
    skin = float(op.ctx.get("back_skin_mm") or 0.0)
    if skin > 0 and not lathe:
        s = sorted(part_dims(geo))
        add("back_face", s[1] * s[2] / face_mill_rate_mm2_min(cd) * max(math.ceil(skin / SKIN_PER_PASS), 1))
        tools.add("face_mill")
    if op.tag == "mill5":
        add("index", 0.15 * max(int(op.ctx.get("orientations", 1)), 1))
    n_tools = max(len(tools), 1)
    add("tool_change", n_tools * wcd.tool_change_min)
    cycle = sum(bd.values())
    machine = cycle + wcd.load_unload_min
    labor = wcd.load_unload_min + min(0.5, 0.1 * cycle)
    setup = (op.wc.default_setup_min + wcd.fixture_min + n_tools * wcd.tool_load_min + wcd.prove_out_min)
    if op.tag == "mill5":
        setup += 5.0 * max(int(op.ctx.get("orientations", 1)) - 1, 0)
    if op.ctx.get("soft_jaws"):
        setup += SOFT_JAW_MIN
    tight = [hb for f in feats if (hb := half_band(f)) is not None and hb > 0]
    for f in feats:
        hb = half_band(f)
        if hb is not None and hb <= 0:
            notes.append(f"{f.id}: zero tolerance band; excluded from tightest_half_band")
    return OpTimes(setup, labor, machine, bd, {
        "n_features": float(len(feats)), "n_holes": float(n_holes), "n_threads": float(n_threads),
        "n_pockets": float(n_pockets), "n_tools": float(n_tools),
        "removed_cm3": (fvol + bulk) / 1000.0, "cycle_min": cycle,
        "tightest_half_band": min(tight) if tight else 1.0,
    }, sorted(tools))


_FVOL_CACHE: dict[int, tuple[tuple, float]] = {}


def _cached_all_feature_volume(geo: PartGeometry) -> float:
    fp = (
        geo.stock_size_mm,
        geo.sheet_thickness_mm,
        tuple(
            (
                f.id,
                f.kind.value,
                f.params.get("diameter"),
                f.params.get("depth"),
                f.params.get("height"),
                f.params.get("length"),
                f.params.get("width"),
                f.params.get("area"),
                f.params.get("cbore_diameter"),
                f.params.get("cbore_depth"),
            )
            for f in geo.features
        ),
    )
    hit = _FVOL_CACHE.get(id(geo))
    if hit is not None and hit[0] == fp:
        return hit[1]
    val = _all_feature_volume(geo)
    if len(_FVOL_CACHE) > 256:
        _FVOL_CACHE.clear()
    _FVOL_CACHE[id(geo)] = (fp, val)
    return val


def _all_feature_volume(geo: PartGeometry) -> float:
    return sum(feature_volume(geo, f) for f in geo.features)


def _saw(op: PlannedOp, geo: PartGeometry, mat: Material) -> OpTimes:
    cd = cutting_data(mat)
    wcd = wc_data(op.wc)
    s = sorted(stock_dims(geo))
    if geo.stock.value == "bar_round":
        area = math.pi / 4 * s[0] * s[1]
    else:
        area = s[0] * s[1]
    cut = (area / 100.0) / cd.saw_rate_cm2_min
    run = cut + wcd.load_unload_min
    setup = op.wc.default_setup_min
    # the saw cuts unattended: the operator loads and unloads
    return OpTimes(setup, wcd.load_unload_min, run, {"cut": cut, "handling": wcd.load_unload_min},
                   {"cut_area_cm2": area / 100.0})


def laser_speed_mm_min(cd: CuttingData, t: float) -> float:
    k = cd.laser_k or 15000.0
    return min(k / max(t, 0.5) ** 1.3, 30000.0)


def _laser(op: PlannedOp, geo: PartGeometry, mat: Material, notes: list[str] | None = None) -> OpTimes:
    cd = cutting_data(mat)
    wcd = wc_data(op.wc)
    t = float(op.ctx.get("thickness") or min(stock_dims(geo)))
    feats = [f for f in geo.features if f.id in op.feature_ids]
    cut = 0.0
    pierces = 0
    has_outer = False
    for f in feats:
        if f.kind == K.outer_profile:
            has_outer = True
            s = stock_dims(geo)
            per = _p(f, "length", "perimeter")
            if per is None and notes is not None and (bad := _nonpositive(f, "length", "perimeter")) is not None:
                notes.append(f"{f.id}: non-positive outer profile {bad[0]} ({bad[1]:g} mm); using stock perimeter")
            cut += per if per is not None else 2 * (s[0] + s[1])
            pierces += 1
        elif f.kind == K.through_hole:
            d = _p(f, "diameter")
            if d is None:
                if notes is not None:
                    bad = _nonpositive(f, "diameter")
                    if bad is not None:
                        notes.append(f"{f.id}: degenerate laser hole diameter ({bad[1]:g} mm); assumed 6 mm")
                    else:
                        notes.append(f"{f.id}: laser hole diameter missing; assumed 6 mm")
                d = 6.0
            cut += math.pi * d
            pierces += 1
        elif f.kind in (K.slot, K.pocket):
            L = _p(f, "length")
            W = _p(f, "width")
            if L is None or W is None:
                if notes is not None:
                    notes.append(f"{f.id} {f.kind.value}: missing/non-positive length or width for laser cut; check model")
                L = L or 10.0
                W = W or 5.0
            cut += 2 * (L + W)
            pierces += 1
    if not has_outer:
        s = stock_dims(geo)
        sd = sorted(s, reverse=True)
        cut += 2 * (sd[0] + sd[1])
        pierces += 1
    v = laser_speed_mm_min(cd, t)
    t_cut = cut / v
    t_pierce = pierces * (0.5 + 0.25 * t) / 60.0
    t_rapid = pierces * 150.0 / wcd.rapid_mm_min
    machine = t_cut + t_pierce + t_rapid + wcd.load_unload_min
    labor = wcd.load_unload_min
    setup = op.wc.default_setup_min + 5.0 + wcd.prove_out_min  # sheet load + nest prove
    return OpTimes(setup, labor, machine, {"cut": t_cut, "pierce": t_pierce, "rapid": t_rapid,
                                           "handling": wcd.load_unload_min},
                   {"cut_length_mm": cut, "pierces": float(pierces), "thickness_mm": t})


def _brake(op: PlannedOp, geo: PartGeometry, mat: Material) -> OpTimes:
    wcd = wc_data(op.wc)
    bends = [f for f in geo.features if f.id in op.feature_ids]
    n = len(bends)
    tooling = {(round(_p(f, "angle", default=90.0) or 90.0), round(_p(f, "radius", default=1.0) or 1.0, 1))
               for f in bends}
    big = max(part_dims(geo)) / 1000.0
    # per bend: about 4 s of stroke plus about 15 s of manual positioning; long parts handle slower
    per_bend = (4.0 + 15.0) / 60.0 + 0.15 * big
    flips = max(n - 1, 0) * 0.5 * 0.2  # about half the bends need a flip or rotate (12 s each)
    run = n * per_bend + flips + wcd.load_unload_min
    # setup: default covers the first bend with its tooling; +5 min per added bend in the program,
    # + a tool change for every extra punch/die combination
    setup = (op.wc.default_setup_min + 5.0 * max(n - 1, 0) + wcd.tool_load_min * max(len(tooling) - 1, 0)
             + wcd.prove_out_min)
    return OpTimes(setup, run, run, {"bends": n * per_bend, "flips": flips, "handling": wcd.load_unload_min},
                   {"n_bends": float(n), "n_bend_tools": float(len(tooling))})


WELD_MM_PER_MIN = 150.0  # MIG fillet weld travel, arc-on
TACK_MIN_PER_MEMBER = 1.5  # fit up and tack each member


def _weld(op: PlannedOp, geo: PartGeometry, notes: list[str]) -> OpTimes:
    wcd = wc_data(op.wc)
    length = float(op.ctx.get("weld_length_mm") or 0.0)
    if length <= 0:
        s = part_dims(geo)
        length = 2 * (s[0] + s[1])
        notes.append("weld length unknown; assumed twice the base perimeter")
    n = int(op.ctx.get("members") or 2)
    arc = length / WELD_MM_PER_MIN
    run = arc + TACK_MIN_PER_MEMBER * n + wcd.load_unload_min
    setup = op.wc.default_setup_min + wcd.fixture_min
    return OpTimes(setup, run, run, {"arc": arc, "fit_tack": TACK_MIN_PER_MEMBER * n,
                                     "handling": wcd.load_unload_min},
                   {"weld_length_mm": length, "members": float(n)})


def _edge_length(geo: PartGeometry) -> float:
    s = part_dims(geo)
    e = 4 * (s[0] + s[1] + s[2])
    for f in geo.features:
        d = _p(f, "diameter")
        if f.kind in HOLE_KINDS and d:
            e += math.pi * d * (2 if f.kind == K.through_hole else 1)
        elif f.kind in (K.pocket, K.slot):
            e += 2 * ((_p(f, "length", default=0.0) or 0.0) + (_p(f, "width", default=0.0) or 0.0))
    if geo.is_sheet_metal:
        e *= 2  # both faces of a cut edge
    return e


def _deburr(op: PlannedOp, geo: PartGeometry) -> OpTimes:
    wcd = wc_data(op.wc)
    e = _edge_length(geo)
    rate = 3000.0 if geo.is_sheet_metal else 2000.0  # mm of edge per minute by hand tool
    run = e / rate + wcd.load_unload_min + 0.05 * len(op.feature_ids)
    return OpTimes(op.wc.default_setup_min, run, 0.0, {"edges": e / rate}, {"edge_length_mm": e})


def _press(op: PlannedOp, geo: PartGeometry) -> OpTimes:
    """Install press-in hardware: per insert, per part handling, tooling per insert type."""
    wcd = wc_data(op.wc)
    n = int(op.ctx.get("inserts") or 0)
    types = max(int(op.ctx.get("insert_types") or 1), 1)
    run = PRESS_HANDLE_MIN + wcd.load_unload_min + PRESS_MIN_PER_INSERT * n
    setup = op.wc.default_setup_min + PRESS_TOOLING_MIN * types + wcd.prove_out_min
    return OpTimes(setup, run, run, {"inserts": PRESS_MIN_PER_INSERT * n, "handle": PRESS_HANDLE_MIN},
                   {"n_inserts": float(n), "n_insert_types": float(types)})


def _wash(op: PlannedOp, geo: PartGeometry) -> OpTimes:
    wcd = wc_data(op.wc)
    area_m2 = geo.surface_area_mm2 / 1e6
    run = 0.3 + 2.0 * area_m2 + wcd.load_unload_min
    if op.ctx.get("bead_blast"):
        run += 8.0 * area_m2 + 0.5
    return OpTimes(op.wc.default_setup_min, run, 0.0, {"wash": run}, {"area_m2": area_m2})


def _n_tol(geo: PartGeometry, fids: list[str] | None = None) -> tuple[int, int]:
    feats = geo.features if fids is None else [f for f in geo.features if f.id in fids]
    n = len(feats)
    tight = sum(1 for f in feats if (hb := half_band(f)) is not None and hb <= 0.05 + 1e-12)
    return n, tight


def _inspect_inproc(op: PlannedOp, geo: PartGeometry) -> OpTimes:
    n = len(op.feature_ids)
    run = 0.3 + 0.4 * n
    return OpTimes(op.wc.default_setup_min, run, 0.0, {"checks": 0.4 * n}, {"n_checks": float(n)})


def _inspect_final(op: PlannedOp, geo: PartGeometry) -> OpTimes:
    n, _ = _n_tol(geo)
    chars = n + 3  # + overall size
    setup = op.wc.default_setup_min + 0.5 * chars  # first-article layout and paperwork
    run = 0.5 + 0.15 * chars
    return OpTimes(setup, run, 0.0, {"visual": 0.5, "sample_checks": 0.15 * chars}, {"n_checks": float(chars)})


def _cmm(op: PlannedOp, geo: PartGeometry) -> OpTimes:
    wcd = wc_data(op.wc)
    n_tight = len(op.feature_ids)
    n_all = len(geo.features)
    setup = op.wc.default_setup_min + wcd.fixture_min + 2.0 * n_tight + 0.5 * n_all  # program + fixture
    machine = wcd.load_unload_min + 1.0 + 0.6 * n_tight + 0.1 * n_all  # alignment + features
    labor = wcd.load_unload_min + 0.5
    return OpTimes(setup, labor, machine, {"align": 1.0, "measure": 0.6 * n_tight + 0.1 * n_all},
                   {"n_checks": float(n_tight)})


def _pack(op: PlannedOp, geo: PartGeometry, mat: Material) -> OpTimes:
    s = part_dims(geo)
    vol_l = s[0] * s[1] * s[2] / 1e6
    mass = geo.volume_mm3 / 1000.0 * mat.density_g_cm3 / 1000.0
    run = 0.5 + 0.05 * vol_l + 0.1 * mass
    return OpTimes(op.wc.default_setup_min, run, 0.0, {"pack": run}, {})


def op_times(op: PlannedOp, part: PartInput, geo: PartGeometry, mat: Material,
             all_fvol: float | None = None) -> tuple[OpTimes, list[str]]:
    """Physics/standard-data times for one planned op. Returns (times, notes);
    notes are assumptions that must block `ready`."""
    notes: list[str] = []
    if op.tag in ("turn", "mill", "mill5"):
        t = _machining(op, part, geo, mat, notes, all_fvol=all_fvol)
    elif op.tag == "stock_saw":
        t = _saw(op, geo, mat)
    elif op.tag == "laser":
        t = _laser(op, geo, mat, notes)
    elif op.tag == "brake":
        t = _brake(op, geo, mat)
    elif op.tag == "weld":
        t = _weld(op, geo, notes)
    elif op.tag == "deburr":
        t = _deburr(op, geo)
    elif op.tag == "wash":
        t = _wash(op, geo)
    elif op.tag == "inspect_inproc":
        t = _inspect_inproc(op, geo)
    elif op.tag == "inspect_final":
        t = _inspect_final(op, geo)
    elif op.tag == "cmm":
        t = _cmm(op, geo)
    elif op.tag == "pack":
        t = _pack(op, geo, mat)
    elif op.tag == "press":
        t = _press(op, geo)
    elif op.tag == "outside":
        t = OpTimes(0.0, 0.0, 0.0, {}, {})
    else:  # pragma: no cover - every tag above is handled
        raise ValueError(f"unknown op tag {op.tag}")
    if op.tag in MANUAL_TAGS:
        # Bench work has zero machine time; breakdown keys here track manual labor-effort elements.
        t.machine_min = 0.0
    # part-level context features for the calibration model (omit unknown quantity instead of emitting NaN)
    s = sorted(part_dims(geo), reverse=True)
    mass = geo.volume_mm3 / 1000.0 * mat.density_g_cm3 / 1000.0
    base: dict[str, float] = {
        "bbox_max": s[0], "bbox_mid": s[1], "bbox_min": s[2], "mass_kg": mass,
        "machinability": mat.machinability, "part_features": float(len(geo.features)),
    }
    if part.quantity is not None and part.quantity > 0:
        base["quantity"] = float(part.quantity)
    t.features = {**base, **t.features}
    return t, notes
