"""draft_plan: the characteristics a shop would balloon, with gauge, sampling and
the operation that makes it.

What gets a characteristic (the way an inspector reads a drawing):
* every semantic PMI dimension and geometric tolerance in the model (source "pmi");
* overall size;
* each feature's sizes; repeated features (same kind, size and tolerance on the same
  axis) are one pattern: "4X hole dia 4.50", listing every feature it covers;
* locations: a datum reference frame (A, B, C: PMI datums, else the largest face and
  the functional bores), and one true-position characteristic per feature or pattern
  with its basic locations from the DRF origin;
* print requirements (PartInput.requirements) set the limits and critical flag of the
  characteristic they constrain; a PCD, centre distance or floor thickness joins the
  plan only when a requirement names it;
* countersinks: diameter and included angle;
* untoleranced edge breaks (chamfers, fillets) are not ballooned one by one: one
  "per general note" characteristic per kind covers them all.

Ids are "C001", "C002", ... in a fixed order: PMI first, overall size, then features
in geometry order. The same geometry always gives the same ids.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field

from mfgr.model import (BasicLocation, Characteristic, Confidence, Datum, Feature, FeatureKind, InspectionPlan, Measure,
                        PartGeometry, PartInput, Requirement, Routing, SamplingRule, Tolerance, Vec3)

from . import gauges, tolerances

log = logging.getLogger(__name__)
K = FeatureKind

CRITICAL_HALF_BAND_MM = 0.05  # same threshold the routing uses for in-process inspection
PM_LOCATION = "located by plus/minus dimensions from the part faces (no datum frame on the print)"
AQL_LOT_SIZE = 500  # non-critical characteristics on lots this big go to AQL sampling
CONFIRMED_SOURCES = ("pmi", "drawing", "engineer")
HOLE_KINDS = {K.through_hole, K.blind_hole, K.threaded_hole, K.counterbore}
EDGE_BREAKS = (K.chamfer, K.fillet)
SAME_MM = 0.01  # two sizes or coordinates within this are the same dimension
NOMINAL_DP = 2  # a drafted nominal is a design dimension: at most this many decimals


@dataclass
class _Draft:
    feature: Feature | None
    char_type: str  # gauges.BY_TYPE key
    description: str
    nominal: float | None
    unit: str = "mm"
    primary: bool = False  # carries the feature's own tolerance
    tol: Tolerance | None = None  # forced tolerance (thread: attribute; PMI)
    default_kind: str = "linear"  # linear | edge | angle | sheet_angle | none
    feature_ids: list[str] = field(default_factory=list)  # every feature covered (pattern)
    reasons: list[str] = field(default_factory=list)
    zone: str | None = None  # "diameter" for a cylindrical tolerance zone
    datum_refs: list[str] = field(default_factory=list)
    basic: list = field(default_factory=list)  # BasicLocation per feature (true position)
    ref_size: float | None = None  # size the default zone is read for (distance from the DRF origin)
    zone_mm: float | None = None  # a default zone set by the rule that drafted the row (pilot pattern)
    requirement: str | None = None  # the print requirement it carries
    critical: bool | None = None  # set by a print requirement
    optional: str | None = None  # candidate kept only when a requirement claims it (pcd, distance, thickness)
    group: str | None = None  # the feature group a split pattern came from (both bolt circles of a 10X)
    match_kind: str | None = None  # what a print requirement may claim it as: location, distance, pcd
    count: int | None = None  # pattern size (one characteristic, n features)
    pattern: dict | None = None  # bolt circle: pcd, start_angle_deg, pitch_angle_deg (basic)
    # what the row measures, as its creator knows it (Measure fields: quantity, what,
    # from_ref, from_face, direction); the rest is derived in _measure
    measure: dict = field(default_factory=dict)

    def fids(self) -> list[str]:
        if self.feature_ids:
            return list(self.feature_ids)
        return [self.feature.id] if self.feature is not None else []


def _p(f: Feature, *names: str) -> float | None:
    for n in names:
        v = f.params.get(n)
        if v is None or isinstance(v, bool):
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            return fv
    return None


def _flag(f: Feature, *names: str) -> bool:
    for n in names:
        v = f.params.get(n)
        if isinstance(v, bool):
            if v:
                return True
            continue
        if v is not None:
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if math.isfinite(fv) and fv > 0:
                return True
    return False


def _pos_p(f: Feature, *names: str, reasons: list[str] | None = None, label: str | None = None) -> float | None:
    for n in names:
        v = _p(f, n)
        if v is None:
            continue
        if v > 0:
            return v
        if reasons is not None:
            msg = f"{label or n} has non-positive model value ({v:g})"
            if msg not in reasons:
                reasons.append(msg)
        log.debug("%s %s has non-positive param %s=%g", f.id, f.kind.value, n, v)
    return None


def _axis_from_param(val: object) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)) and math.isfinite(val):
        idx = int(val)
        if val == idx and 0 <= idx < 3:
            return idx
    log.debug("ignoring invalid width_axis param %r", val)
    return None


def _axis_index(f: Feature) -> int | None:
    if f.axis is None:
        return None
    a = (abs(f.axis.x), abs(f.axis.y), abs(f.axis.z))
    n = math.sqrt(sum(x * x for x in a))
    if n < 1e-12:
        return None
    i = max(range(3), key=lambda k: a[k])
    return i if a[i] / n >= math.cos(math.radians(1.0)) else None


def _label(f: Feature) -> str:
    if f.kind == K.pocket and f.params.get("cutout"):
        return "rectangular cutout"
    if f.params.get("unrecognised"):
        return "through opening"
    return f.kind.value.replace("_", " ")


def _xyz(v) -> tuple[float, float, float]:
    return (v.x, v.y, v.z)


# ---------------------------------------------------------------- sizes

def _shoulder_length(f: Feature, geo: PartGeometry, L: float | None) -> float | None:
    """A turned diameter's length as drawn and measured: shoulder to shoulder, through
    the chamfers on its ends (the geometry gives the cylindrical run only)."""
    if not L or f.location is None or f.axis is None:
        return L
    a = (f.axis.x, f.axis.y, f.axis.z)
    n = math.sqrt(sum(x * x for x in a)) or 1.0
    a = tuple(x / n for x in a)
    c = (f.location.x, f.location.y, f.location.z)
    tc = sum(p * q for p, q in zip(c, a))
    dia = _pos_p(f, "diameter")
    add = 0.0
    for g in geo.features:
        if g.kind != K.chamfer or g.location is None or g.axis is None or not _pos_p(g, "radial"):
            continue
        gd, gr = _pos_p(g, "diameter") or -1.0, _pos_p(g, "radial") or 0.0
        if dia is None or min(abs(gd - dia), abs(gd - 2 * gr - dia)) > 0.01:
            continue  # the chamfer's large or small end sits on this diameter
        if abs(gd - dia) > 0.01 and any(x.kind == K.turned_diameter and abs((_pos_p(x, "diameter") or 0) - gd) < 0.01
                                        for x in geo.features):
            continue  # a transition cone between two diameters belongs to the larger
        gl = (g.location.x, g.location.y, g.location.z)
        rad = [p - q for p, q in zip(gl, c)]
        tg = sum(p * q for p, q in zip(gl, a))
        off = math.sqrt(max(0.0, sum(x * x for x in rad) - (tg - tc) ** 2))
        w = _pos_p(g, "width") or 0.0
        if off < 0.01 and abs(abs(tg - tc) - (L / 2 + w / 2)) < 0.01:
            add += w
    return round(L + add, 4)


def _size_drafts(f: Feature, geo: PartGeometry) -> list[_Draft]:
    """The feature's own sizes (no locations)."""
    k = f.kind
    d: list[_Draft] = []

    def _sized(draft: _Draft, *pnames: str, label: str | None = None) -> _Draft:
        if draft.nominal is not None and draft.nominal <= 0:
            draft.reasons.append(f"{label or pnames[0]} has non-positive model value ({draft.nominal:g})")
            draft.nominal = None
        elif draft.nominal is None:
            _pos_p(f, *pnames, reasons=draft.reasons, label=label)
        return draft

    if k in HOLE_KINDS:
        dia_r: list[str] = []
        dia = _pos_p(f, "diameter", reasons=dia_r, label="hole dia")
        if k == K.threaded_hole:
            pitch = _pos_p(f, "pitch", "thread_pitch")
            nom = _pos_p(f, "thread_nominal") or dia
            name = f"M{nom:g}" + (f"x{pitch:g}" if pitch else "") if nom else "thread"
            d.append(_Draft(f, "thread", f"thread {name}", nom, primary=True,
                            tol=Tolerance(plus=0.0, minus=0.0, source=f.tolerance.source if f.tolerance else "default"),
                            default_kind="none", reasons=dia_r))
            dep_r: list[str] = []
            depth = _pos_p(f, "thread_depth", "depth", reasons=dep_r, label="thread depth")
            if depth and not _flag(f, "through"):
                d.append(_Draft(f, "depth", f"thread depth {depth:g}", depth))
            elif dep_r and not _flag(f, "through"):
                d.append(_Draft(f, "depth", "thread depth", None, reasons=dep_r))
        else:
            d.append(_Draft(f, "hole_diameter", f"hole dia {dia:.2f}" if dia else "hole dia", dia, primary=True,
                            reasons=dia_r))
            if k == K.counterbore:
                cd_r, cdep_r = [], []
                cd = _pos_p(f, "cbore_diameter", "counterbore_diameter", reasons=cd_r, label="counterbore dia")
                cdep = _pos_p(f, "cbore_depth", "counterbore_depth", reasons=cdep_r, label="counterbore depth")
                d.append(_Draft(f, "hole_diameter", "counterbore dia", cd, reasons=cd_r))
                d.append(_Draft(f, "depth", "counterbore depth", cdep, reasons=cdep_r))
            if k == K.blind_hole:
                dep_r = []
                d.append(_Draft(f, "depth", "hole depth", _pos_p(f, "depth", reasons=dep_r, label="hole depth"),
                                reasons=dep_r))
    elif k == K.slot and _flag(f, "groove"):
        # face groove: checked by its diameters, width and depth (no length: it is a ring)
        w_r, dep_r, od_r, id_r = [], [], [], []
        w = _pos_p(f, "width", reasons=w_r, label="groove width")
        dep = _pos_p(f, "depth", reasons=dep_r, label="groove depth")
        od = _pos_p(f, "outer_diameter", reasons=od_r, label="groove outer dia")
        idia = _pos_p(f, "inner_diameter", reasons=id_r, label="groove inner dia")
        d.append(_Draft(f, "inside_size", "groove width", w, primary=True, reasons=w_r))
        d.append(_Draft(f, "depth", "groove depth", dep, reasons=dep_r))
        if not (od and idia and w and abs(idia + 2 * w - od) < SAME_MM):
            # the OD of a groove whose ID and width are rows is fixed by them: no row of its own
            d.append(_Draft(f, "hole_diameter", "groove outer dia", od, reasons=od_r))
        d.append(_Draft(f, "outside_diameter", "groove inner dia", idia, reasons=id_r))
    elif k == K.slot and _flag(f, "keyway"):
        w_r: list[str] = []
        d.append(_Draft(f, "inside_size", "keyway width", _pos_p(f, "width", reasons=w_r, label="keyway width"),
                        primary=True, reasons=w_r))
        if _flag(f, "internal") and _pos_p(f, "bore_diameter") and _pos_p(f, "depth"):
            # a hub keyway is gauged across the bore to its floor (DIN 6885-1 t2: +0.2/0)
            over = round((_pos_p(f, "bore_diameter") or 0.0) + (_pos_p(f, "depth") or 0.0), 4)
            d.append(_Draft(f, "depth", f"keyway depth over bore {over:g}", over,
                            tol=Tolerance(plus=0.2, minus=0.0, source="default")))
        else:
            dep_r = []
            d.append(_Draft(f, "depth", "keyway depth", _pos_p(f, "depth", reasons=dep_r, label="keyway depth"),
                            reasons=dep_r))
        if not _flag(f, "internal"):
            len_r = []
            d.append(_Draft(f, "inside_size", "keyway length", _pos_p(f, "length", reasons=len_r, label="keyway length"),
                            reasons=len_r))
    elif k == K.pocket and _flag(f, "irregular"):
        # an outline with sides at odd angles: its envelope is no design size; the depth
        # is a size, the outline a profile to the model (see _unit_drafts)
        dep_r = []
        d.append(_Draft(f, "depth", f"{_label(f)} depth", _pos_p(f, "depth", reasons=dep_r, label="depth"),
                        primary=True, reasons=dep_r))
    elif k in (K.pocket, K.slot):
        w_r, l_r, dep_r = [], [], []
        w = _pos_p(f, "width", reasons=w_r, label=f"{_label(f)} width")
        L = _pos_p(f, "length", reasons=l_r, label=f"{_label(f)} length")
        D = _pos_p(f, "depth", reasons=dep_r, label=f"{_label(f)} depth")
        d.append(_Draft(f, "inside_size", f"{_label(f)} width", w, primary=True, reasons=w_r))
        d.append(_Draft(f, "inside_size", f"{_label(f)} length", L, reasons=l_r))
        through = _flag(f, "through")
        sheet_through = geo.is_sheet_metal and D and geo.sheet_thickness_mm and abs(D - geo.sheet_thickness_mm) < 1e-6
        if not (through or sheet_through):
            d.append(_Draft(f, "depth", f"{_label(f)} depth", D, reasons=dep_r))
        if f.params.get("unrecognised"):
            for x in d:
                x.reasons.append("through opening of a shape the geometry does not recognise: sizes are its "
                                 "envelope; take the shape and sizes from the print")
    elif k == K.step and _flag(f, "flat"):
        # wrench flats: across-flats size and length
        af_r, fl_r = [], []
        af = _pos_p(f, "across_flats", reasons=af_r, label="across flats")
        fl = _pos_p(f, "length", reasons=fl_r, label="flat length")
        d.append(_Draft(f, "outside_size", f"across flats {af:g}" if af is not None else "across flats",
                        af, primary=True,
                        reasons=af_r if af is not None or af_r else ["wrench flat across-flats size not in model"]))
        d.append(_Draft(f, "outside_size", f"flat length {fl:g}" if fl is not None else "flat length", fl,
                        reasons=fl_r if fl is not None or fl_r else ["wrench flat length not in model"]))
    elif k == K.step and _flag(f, "boss"):
        # a lug standing out of a wall: its thickness and width are what is made and checked
        th_r, bw_r = [], []
        th = _pos_p(f, "thickness", reasons=th_r, label="lug thickness")
        bw = _pos_p(f, "width", reasons=bw_r, label="lug width")
        d.append(_Draft(f, "height", f"lug thickness {th:g}" if th is not None else "lug thickness",
                        th, primary=True,
                        reasons=th_r if th is not None or th_r else ["lug thickness not in model"]))
        d.append(_Draft(f, "outside_size", f"lug width {bw:g}" if bw is not None else "lug width", bw,
                        reasons=bw_r if bw is not None or bw_r else ["lug width not in model"]))
    elif k == K.step:
        h_r, w_r = [], []
        h = _pos_p(f, "height", "depth", reasons=h_r, label="step height")
        w = _pos_p(f, "width", reasons=w_r, label="step width")
        ai, wa_idx = _axis_index(f), _axis_from_param(f.params.get("width_axis"))
        if ai is not None and ai != 2:
            # a step in a side wall: its depth runs across (X / Y) and its width up the
            # wall is a height when it runs along Z, as the views show them
            wn = "XYZ"[wa_idx] if wa_idx is not None else None
            w = _pos_p(f, "width_to_wall") or w  # to the face it blends into, not the fillet's tangent line
            d.append(_Draft(f, "height", f"step depth {'XYZ'[ai]}", h, primary=True, reasons=h_r,
                            measure={"quantity": "size", "what": "height", "direction": "xyz"[ai]}))
            d.append(_Draft(f, "height", f"step height {wn}" if wn == "Z" else
                            f"step width {wn}" if wn else "step width", w, reasons=w_r if w is None else [],
                            measure={"quantity": "size", "what": "width",
                                     **({"direction": wn.lower()} if wn else {})}))
        else:
            d.append(_Draft(f, "height", "step height", h, primary=True, reasons=h_r))
            if not _overhang(f, geo):
                d.append(_Draft(f, "height", "step width", w, reasons=w_r))
    elif k == K.turned_diameter:
        dia_r, len_r = [], []
        dia = _pos_p(f, "diameter", reasons=dia_r, label="dia")
        L = _pos_p(f, "length", reasons=len_r, label="length")
        L = _shoulder_length(f, geo, L)
        d.append(_Draft(f, "outside_diameter", f"dia {dia:.2f}" if dia else "dia", dia, primary=True, reasons=dia_r))
        if L:
            d.append(_Draft(f, "outside_size", f"length {L:g}", L))
    elif k == K.chamfer:
        ch_r = []
        d.append(_Draft(f, "chamfer", "chamfer", _pos_p(f, "size", "width", reasons=ch_r, label="chamfer"),
                        primary=True, default_kind="edge", reasons=ch_r))
    elif k == K.fillet:
        fil_r = []
        d.append(_Draft(f, "radius", "radius", _pos_p(f, "radius", reasons=fil_r, label="radius"),
                        primary=True, default_kind="edge", reasons=fil_r))
    elif k == K.gusset:
        th_r = []
        th = _pos_p(f, "thickness", reasons=th_r, label="gusset thickness")
        d.append(_Draft(f, "outside_size", f"gusset thickness {th or 0:g}",
                        th, primary=True, reasons=th_r))
        for key in sorted(x for x in f.params if re.fullmatch(r"leg_[xyz]", x)):  # heel to leg end (leg_x_end)
            leg_r: list[str] = []
            lv = _pos_p(f, key, reasons=leg_r, label=f"gusset leg {key[-1].upper()}")
            d.append(_Draft(f, "outside_size", f"gusset leg {key[-1].upper()} {lv:g}" if lv is not None else f"gusset leg {key[-1].upper()}",
                            lv, reasons=leg_r))
    elif k == K.weld:
        # the joint list: throat a (ISO 2553), legs on each plate, length, the faces joined
        a, L = _pos_p(f, "throat"), _pos_p(f, "length")
        legs_raw: list[float] = []
        for x in f.params:
            if re.fullmatch(r"leg_[xyz]", x):
                val = f.params[x]
                if isinstance(val, bool):
                    continue
                try:
                    fv = float(val)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(fv):
                    legs_raw.append(fv)
        legs = sorted(set(legs_raw))
        joint_parts: list[str] = []
        for x in sorted(f.params):
            if x.startswith("toe_face_"):
                val = f.params[x]
                if isinstance(val, bool):
                    continue
                try:
                    fv = float(val)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(fv):
                    joint_parts.append(f"{x[-1].upper()} {fv:g} face")
        joint = " to ".join(joint_parts)
        leg_txt = f" (leg {' x '.join(f'{x:g}' for x in legs)})" if legs else ""
        joint_txt = f", {joint}" if joint else ""
        if a is None or L is None:
            parts = ["fillet weld"]
            if a is not None:
                parts.append(f"a{round(a, 1):g}")
            if leg_txt:
                parts.append(leg_txt.strip())
            if L is not None:
                parts.append(f"x {L:g} long")
            d.append(_Draft(f, "weld", " ".join(parts) + joint_txt,
                            round(a, 1) if a is not None else None, primary=True,
                            tol=Tolerance(plus=0.0, minus=0.0, source="default"), default_kind="none",
                            reasons=["weld size not in model: confirm throat and length on the print"]))
        else:
            d.append(_Draft(f, "weld", f"fillet weld a{round(a, 1):g}{leg_txt} x {L:g} long{joint_txt}",
                            round(a, 1), primary=True,
                            tol=Tolerance(plus=0.0, minus=0.0, source="default"), default_kind="none",
                            reasons=["weld size and length from the bead in the model; take them from the weld "
                                     "symbols on the print; acceptance limits per the print's weld quality class "
                                     "(none drafted)"]))
    elif k == K.bend:
        ang_r, fl_r = [], []
        ang = _pos_p(f, "angle", reasons=ang_r, label="bend angle")
        d.append(_Draft(f, "angle", f"bend angle {ang:g} deg" if ang else "bend angle", ang,
                        unit="deg", primary=True, default_kind="sheet_angle", reasons=ang_r))
        fl = _pos_p(f, "flange")
        if fl:  # a free leg (a return lip): its length is what the flat pattern is cut to
            d.append(_Draft(f, "outside_size", f"flange length {fl:g} (outside of the bend to the free edge)", fl,
                            measure={"quantity": "size", "what": "flange"}))
    elif k == K.plate:
        t_r = []
        t = _pos_p(f, "thickness", reasons=t_r, label="plate thickness")
        ai = _axis_index(f)
        d.append(_Draft(f, "outside_size", f"plate thickness {t or 0:g}", t, primary=True, reasons=t_r,
                        measure={"quantity": "size", "what": "thickness",
                                 **({"direction": "xyz"[ai]} if ai is not None else {})}))
    elif k == K.planar_face and f.tolerance is not None:
        ai = _axis_index(f)
        if ai is not None and f.location is not None:
            loc = _xyz(f.location)[ai]
            lo = _xyz(geo.bbox.min)[ai]
            d.append(_Draft(f, "height", f"face height {'XYZ'[ai]}", round(loc - lo, 4), primary=True,
                            measure={"quantity": "location", "what": "height", "from_face": "-" + "xyz"[ai],
                                     "direction": "xyz"[ai]}))
        else:
            d.append(_Draft(f, "profile", "face profile", 0.0, primary=True))
    elif k == K.outer_profile and f.tolerance is not None:
        d.append(_Draft(f, "profile", "outer profile", 0.0, primary=True))
    return d


def _countersink_drafts(f: Feature) -> list[_Draft]:
    dia_r = []
    dia, half = _pos_p(f, "diameter", reasons=dia_r, label="countersink dia"), _pos_p(f, "angle")
    out = [_Draft(f, "hole_diameter", f"countersink dia {dia:.2f}" if dia else "countersink dia", dia, primary=True,
                  reasons=dia_r)]
    if half:
        inc = round(2 * half, 3)
        out.append(_Draft(f, "angle", f"countersink angle {inc:g} deg", inc, unit="deg", default_kind="angle"))
    return out


# ---------------------------------------------------------------- locations

def _pattern_fit(pts: list[tuple[float, float]]):
    """(grid, circle) with at most one set: the design intent of a hole field. When
    both fit (a square's corners are on a circle too) the one with the rounder values
    wins: 2X 32 x 2X 32 over PCD 45.25, PCD 38 over 2X 26.87 x 2X 26.87; ties go to the grid."""
    grid = _grid(pts)
    circ = _circle(pts, allow_grid=True) if len(pts) >= 3 else None
    if grid is not None and circ is not None:
        cols, rows = grid
        pitches = [(a[-1] - a[0]) / (len(a) - 1) for a in (cols, rows) if len(a) > 1]
        if _roundness([2 * circ[1]]) < _roundness(pitches):
            grid = None
        else:
            circ = None
    return grid, circ


def _hex(pts: list[tuple[float, float]], tol: float = 0.01):
    """(centre, pitch, row axis 0 / 1, field radius) when the points are a hexagonal
    field: rows a pitch * sqrt(3) / 2 apart, holes a pitch apart along a row, every
    other row shifted half a pitch (a fan grille, a vent). None otherwise."""
    n = len(pts)
    if n < 7:
        return None
    p = min(math.dist(a, b) for i, a in enumerate(pts) for b in pts[i + 1:])
    if p < 10 * tol:
        return None
    h = p * math.sqrt(3) / 2
    for along in (0, 1):
        u = [q[along] for q in pts]
        v = [q[1 - along] for q in pts]
        cv = (min(v) + max(v)) / 2
        ref = min(v, key=lambda x: abs(x - cv))
        row = [uu for uu, vv in zip(u, v) if abs(vv - ref) < tol]
        if len(row) < 2:
            continue
        cu = (min(row) + max(row)) / 2
        ok = True
        for uu, vv in zip(u, v):
            j = (vv - ref) / h
            if abs(j - round(j)) * h > tol:
                ok = False
                break
            i = (uu - cu) / p - 0.5 * (round(j) % 2)
            if abs(i - round(i)) * p > tol:
                ok = False
                break
        rows = {round((vv - ref) / h) for vv in v}
        if ok and len(rows) >= 3 and abs(cv - ref) < tol:
            c = [0.0, 0.0]
            c[along], c[1 - along] = cu, ref
            rad = max(math.dist(q, c) for q in pts)
            return (c[0], c[1]), p, along, rad
    return None


def _rings_on_hub(fs: list[Feature], geo: PartGeometry, ai: int):
    """(hub, [(pcd, first angle, n, holes)]) when same-size holes sit on two or more
    circles round one larger bore on their axis, each circle evenly spaced with at
    least two holes (a 16 x 19 motor pattern: two opposite pairs). None otherwise."""
    plane = [i for i in range(3) if i != ai]
    d0 = _pos_p(fs[0], "diameter") or 0.0
    ids = {f.id for f in fs}
    pts = {f.id: tuple(_xyz(f.location)[i] for i in plane) for f in fs}
    for hub in geo.features:
        if hub.kind not in HOLE_KINDS or hub.id in ids or hub.location is None or _axis_index(hub) != ai \
                or (_pos_p(hub, "diameter") or 0.0) <= d0:
            continue
        c = tuple(_xyz(hub.location)[i] for i in plane)
        rings: list[list[Feature]] = []
        for f in sorted(fs, key=lambda f: math.dist(pts[f.id], c)):
            r = math.dist(pts[f.id], c)
            if r < 1e-3:
                continue
            if rings and abs(math.dist(pts[rings[-1][0].id], c) - r) < 0.01:
                rings[-1].append(f)
            else:
                rings.append([f])
        if len(rings) < 2 or any(len(g) < 2 for g in rings):
            continue
        groups = []
        for g in rings:
            angs = sorted(math.degrees(math.atan2(pts[f.id][1] - c[1], pts[f.id][0] - c[0])) % 360.0
                          for f in g)
            steps = [b - a for a, b in zip(angs, angs[1:])] + [angs[0] + 360.0 - angs[-1]]
            if max(steps) - min(steps) > 0.05:
                break
            pcd = round(_snap(2 * math.dist(pts[g[0].id], c)), NOMINAL_DP)
            groups.append((pcd, round(angs[0], 2), len(g), sorted(g, key=lambda f: f.id)))
        else:
            return hub, groups
    return None


def _split_on_bores(fs: list[Feature], geo: PartGeometry, ai: int):
    """Same-size holes that are several bolt circles (cap screws round two bearing
    bores): each hole goes to the nearest larger parallel bore; every group must be a
    circle centred on its bore, else no split."""
    plane = [i for i in range(3) if i != ai]
    d0 = _pos_p(fs[0], "diameter") or 0.0
    ids = {f.id for f in fs}
    bores = [b for b in geo.features if b.kind in HOLE_KINDS and b.id not in ids and b.location is not None
             and _axis_index(b) == ai and (_pos_p(b, "diameter") or 0.0) > 2 * d0]
    if len(bores) < 2:
        return None

    def xy(f):
        loc = _xyz(f.location)
        return (loc[plane[0]], loc[plane[1]])

    groups: dict[str, list[Feature]] = {}
    for f in fs:
        b = min(bores, key=lambda b: math.dist(xy(b), xy(f)))
        groups.setdefault(b.id, []).append(f)
    if len(groups) < 2:
        return None
    by_id = {b.id: b for b in bores}
    out = []
    for bid, g in groups.items():
        c = _circle([xy(f) for f in g], allow_grid=True) if len(g) >= 3 else None
        if c is None or math.dist(c[0], xy(by_id[bid])) > SAME_MM:
            return None
        out.append((by_id[bid], g))
    return sorted(out, key=lambda t: _fnum(t[0]))


def _roundness(vals: list[float]) -> tuple[float, float]:
    """How far values sit from design numbers: first distance from clean 0.1 mm steps
    (so e.g. 82.3 x 35.2 beats an irrational diagonal like 89.512), then distance from
    0.5 mm steps (so 38.0 beats 26.87 and 25.0 beats 25.4)."""
    if not vals:
        return (1.0, 1.0)
    e01 = max(abs(v * 10 - round(v * 10)) / 10 for v in vals)
    e05 = max(abs(v * 2 - round(v * 2)) / 2 for v in vals)
    return (0.0 if e01 < 1e-4 else round(e01, 6), round(e05, 6))


def _circle(pts: list[tuple[float, float]], allow_grid: bool = False) -> tuple[tuple[float, float], float] | None:
    """Bolt circle: three or more points equidistant and equally spaced about their centroid."""
    if len(pts) < 3:
        return None
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    r = [math.hypot(p[0] - cx, p[1] - cy) for p in pts]
    if min(r) < 0.5 or max(r) - min(r) > SAME_MM:
        return None
    angs = sorted(math.degrees(math.atan2(p[1] - cy, p[0] - cx)) % 360.0 for p in pts)
    steps = [b - a for a, b in zip(angs, angs[1:])] + [angs[0] + 360.0 - angs[-1]]
    exp = 360.0 / len(pts)
    if any(abs(s - exp) > 2.0 for s in steps):
        return None  # non-square rectangles or irregular arcs are not equally spaced bolt circles
    if not allow_grid and _grid(pts) is not None:
        return None  # an axis-aligned grid: the simpler intent (a square's corners are on a circle too)
    return (cx, cy), sum(r) / len(r)


GRID_MM = 0.05  # coordinates within this are one row / column of a grid


def _cluster(vals: list[float]) -> list[float]:
    out: list[list[float]] = []
    for x in sorted(vals):
        if out and x - out[-1][-1] <= GRID_MM:
            out[-1].append(x)
        else:
            out.append([x])
    return [sum(c) / len(c) for c in out]


def _grid(pts: list[tuple[float, float]]) -> tuple[list[float], list[float]] | None:
    """Rows and columns when the points fill an axis-aligned grid (every row x column
    position holds exactly one point): a rectangular pattern, e.g. 4 holes on a 32 x 32
    square, which a print dimensions as pitches, not as a bolt circle."""
    if len(pts) < 2:
        return None
    cols, rows = _cluster([p[0] for p in pts]), _cluster([p[1] for p in pts])
    if len(cols) * len(rows) != len(pts) or (len(cols) == 1 and len(rows) == 1):
        return None
    seen = set()
    for x, y in pts:
        i = min(range(len(cols)), key=lambda k: abs(cols[k] - x))
        j = min(range(len(rows)), key=lambda k: abs(rows[k] - y))
        seen.add((i, j))
    if len(seen) != len(pts):
        return None
    for axis in (cols, rows):  # even pitch only: a print gives n x pitch
        steps = [b - a for a, b in zip(axis, axis[1:])]
        if steps and max(steps) - min(steps) > GRID_MM:
            return None
    return cols, rows


# ---------------------------------------------------------------- datum reference frame

@dataclass
class _DRF:
    datums: list[Datum]
    origin: tuple[float, float, float]
    letters: list[str]
    feature_of: dict[str, str]  # letter -> feature id
    reasons: list[str]  # why positions to this DRF are not final
    profile_from: list[str] = field(default_factory=list)  # print: profiles per model, basic from these datums


def _unit_vec(v) -> tuple[float, float, float] | None:
    if v is None:
        return None
    a = _xyz(v) if not isinstance(v, tuple) else v
    n = math.sqrt(sum(x * x for x in a))
    return None if n < 1e-12 else (a[0] / n, a[1] / n, a[2] / n)


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _cross(a, b) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _v3(t) -> Vec3:
    return Vec3(x=round(t[0], 4), y=round(t[1], 4), z=round(t[2], 4))


def _req_hits(f: Feature, reqs: list[Requirement]) -> list[Requirement]:
    d = _p(f, "diameter")
    return [r for r in reqs if d and r.unit == "mm" and abs(r.nominal - d) <= SAME_MM]


def _fnum(f: Feature) -> int:
    return int(f.id[1:]) if f.id[1:].isdigit() else 0


def _body_planes(geo: PartGeometry, a_dir: tuple[float, float, float]) -> list[Datum]:
    """Datum planes on the body's own flat sides (the largest flat facing -X / -Y / ...,
    from the outer profile), in-plane with A: the face a print dimensions from, not a
    lug tip. Falls back to the envelope edges, flagged by the caller."""
    prof = next((f for f in geo.features if f.kind == K.outer_profile), None)
    lo = _xyz(geo.bbox.min)
    k_a = max(range(3), key=lambda k: abs(a_dir[k]))
    cands = []
    for k in range(3):
        if k == k_a:
            continue
        for side in ("min", "max"):
            key = f"flat_{side}{'xyz'[k]}"
            pos = _p(prof, key) if prof is not None else None
            if pos is not None:
                raw_area = _p(prof, key + "_area")
                area = raw_area if raw_area is not None and raw_area >= 0.0 else 0.0
                cands.append((area, k, side, pos, True))
    out: list[Datum] = []
    used_axes: set[int] = set()
    for area, k, side, pos, real in sorted(cands, key=lambda c: (-c[0], c[1], c[2] != "min")):
        if k in used_axes:
            continue
        used_axes.add(k)
        o = list(lo)
        o[k] = pos
        d = [0.0, 0.0, 0.0]
        d[k] = -1.0 if side == "min" else 1.0
        out.append(Datum(letter="?", kind="plane", feature_id=prof.id if prof else None, origin=_v3(o),
                         direction=_v3(d), note=f"body face {'-' if side == 'min' else '+'}{'XYZ'[k]}"))
    for k in range(3):  # no flat recognised on this axis: the envelope edge
        if k == k_a or k in used_axes:
            continue
        o, d = list(lo), [0.0, 0.0, 0.0]
        d[k] = -1.0
        out.append(Datum(letter="?", kind="plane", origin=_v3(o), direction=_v3(d),
                         note=f"part edge (envelope {'XYZ'[k]} min), assumed"))
    return out


_DATUM_NOTE = re.compile(r"^\s*datums?\s+([A-Z](?:\s*(?:,|and|&)\s*[A-Z])*)\s*=\s*(.+?)\.?\s*$", re.I)


def _engineer_datums(geo: PartGeometry, part: PartInput, reasons: list[str]) -> tuple[list[Datum], set[str]]:
    """The print's own datums ("Datum A = 25 H7 bore", "Datums A and B = front and rear
    journals", "Datum A = split flange face"), found on the model. Returns the datums
    found and every letter the print uses (a letter it names but the model cannot show
    stays reserved: a draft datum never takes it)."""
    out: list[Datum] = []
    letters: set[str] = set()
    for note in part.notes or []:
        m = _DATUM_NOTE.match(note)
        if not m:
            continue
        ls = re.findall(r"[A-Z]", m.group(1))
        letters.update(ls)
        what = m.group(2).strip()
        wl = what.lower()
        found: list[Feature] = []
        fid = re.match(r"(F\d+)\b", what)
        if fid and fid.group(1) in {f.id for f in geo.features}:
            # the engineer named the model feature itself ("Datum A = F012 planar face")
            found = [next(f for f in geo.features if f.id == fid.group(1))]
        elif "journal" in wl:
            jr = [r for r in part.requirements if "journal" in r.feature.lower() and r.unit == "mm"]
            dias = {round(r.nominal, 3) for r in jr}
            cands = [f for f in geo.features if f.kind == K.turned_diameter and f.location is not None
                     and round(_pos_p(f, "diameter") or 0, 3) in dias]
            threads = {_thread_nominal(r.feature) for r in part.requirements if "thread" in r.feature.lower()}
            pos = [(f, _main_axis_pos(geo, f)) for f in cands]
            pos = [(f, q) for f, q in pos if q is not None]
            for t in threads:  # a thread of the journal size is the end-most diameter, not a journal
                same = [x for x in pos if abs((_pos_p(x[0], "diameter") or 0) - (t or -1)) < 0.01]
                if same:
                    end = min(same, key=lambda x: min(x[1][0] - x[1][1], x[1][2] - x[1][0]))
                    pos.remove(end)
            found = [f for f, _ in sorted(pos, key=lambda x: x[1][0])]
            if len(found) > len(ls):
                found = [found[0], found[-1]] if len(ls) == 2 else found[:len(ls)]
        elif re.search(r"\bkey ?(?:way|seat|slot)\b", wl):
            # a keyway clocks the frame: its centre plane (through the bore axis, square to
            # the key's width) stops rotation about the axis datum
            kw = [f for f in geo.features if f.kind == K.slot and _flag(f, "keyway") and f.location is not None
                  and _unit_vec(f.axis) is not None]
            ax = tuple(1.0 if k == _turn_axis(geo) else 0.0 for k in range(3))
            n = _unit_vec(_cross(_unit_vec(kw[0].axis), ax)) if len(kw) == 1 else None
            if n is None:
                reasons.append(f"print datum {' '.join(ls)} ('{what}') not found on the model; set it on the drawing")
                continue
            if max(n, key=abs) < 0:
                n = (-n[0], -n[1], -n[2])
            out.append(Datum(letter=ls[0], kind="plane", feature_id=kw[0].id, origin=_v3(_xyz(kw[0].location)),
                             direction=_v3(n), source="engineer", clocking=True,
                             note=f"print: {what}"
                             + ("" if re.search(r"\bcent(?:re|er)\b", wl) else " (centre plane)")))
            continue
        elif "bore" in wl or "hole" in wl:
            dm = re.search(r"(\d+(?:\.\d+)?)", wl)
            d = float(dm.group(1)) if dm else None
            found = sorted((f for f in geo.features if f.kind in HOLE_KINDS and f.location is not None
                            and (d is None or abs((_pos_p(f, "diameter") or 0) - d) < 0.01)), key=_fnum)[:1]
            if not found and d is not None:  # the seat of a counterbore (a bearing seat over a through bore)
                found = sorted((f for f in geo.features if f.kind == K.counterbore and f.location is not None
                                and abs((_pos_p(f, "cbore_diameter") or 0) - d) < 0.01), key=_fnum)[:1]
        elif (any(f.kind == K.turned_diameter for f in geo.features) and "face" in wl
              and re.search(r"\b(end|flange)\b", wl)):
            hit = _turned_face(geo, part, wl)
            if hit is None:
                reasons.append(f"print datum {' '.join(ls)} ('{what}') not found on the model; set it on the drawing")
                continue
            fid, o, n = hit
            nu = _unit_vec(n)
            if nu is None:
                reasons.append(f"print datum {' '.join(ls)} ('{what}') has no valid face normal; set it on the drawing")
                continue
            out.append(Datum(letter=ls[0], kind="plane", feature_id=fid, origin=_v3(o), direction=_v3(nu),
                             source="engineer", note=f"print: {what}"))
            continue
        elif "face" in wl or "surface" in wl:
            faces = [f for f in geo.features if f.kind == K.planar_face and f.axis is not None and f.location is not None]
            if re.search(r"\b(device|bottom|base|under|lower)\b", wl):
                down = [f for f in faces if (u := _unit_vec(f.axis)) is not None and u[2] < -0.999]
                if not down:
                    # the named bottom is the part's -Z face even when the geometry has no
                    # planar-face feature for it (slots and holes split it): never a side face
                    lo = _xyz(geo.bbox.min)
                    cx = (geo.bbox.min.x + geo.bbox.max.x) / 2
                    cy = (geo.bbox.min.y + geo.bbox.max.y) / 2
                    out.append(Datum(letter=ls[0], kind="plane", origin=_v3((cx, cy, lo[2])),
                                     direction=_v3((0.0, 0.0, -1.0)), source="engineer",
                                     note=f"print: {what} (the part's bottom face)"))
                    continue
                faces = down
            found = sorted(faces, key=lambda f: (-(_pos_p(f, "area") or 0), _fnum(f)))[:1]
        if len(found) < len(ls):
            reasons.append(f"print datum{'s' if len(ls) > 1 else ''} {' '.join(ls)} ('{what}') not found on the "
                           "model; set it on the drawing")
            continue
        for L, f in zip(ls, found):
            kind = "axis" if f.kind in HOLE_KINDS | {K.turned_diameter} else "plane"
            u = _unit_vec(f.axis) if f.axis is not None else None
            if f.location is None or u is None:
                reasons.append(f"print datum {L} ('{what}') feature {f.id} lacks origin or direction; "
                               "set it on the drawing")
                continue
            out.append(Datum(letter=L, kind=kind, feature_id=f.id, origin=_v3(_xyz(f.location)),
                             direction=_v3(u), source="engineer", note=f"print: {what}"))
    return out, letters


_LOW_END = r"\b(front|first|left|lower|bottom)\b"
_HIGH_END = r"\b(rear|back|second|right|upper|top)\b"


def _turned_face(geo: PartGeometry, part: PartInput, wl: str):
    """(feature id, origin, outward normal) of a turned part's named face: an end face
    ("front end face": front is the low end along the axis, as for the journals) or a
    flange face ("flange face, spigot side": the largest turned diameter's face toward
    the turned diameter a requirement names). None when the wording does not pick one."""
    ai = _turn_axis(geo)
    lo, hi = _xyz(geo.bbox.min)[ai], _xyz(geo.bbox.max)[ai]
    if "flange" not in wl:
        end = lo if re.search(_LOW_END, wl) else hi if re.search(_HIGH_END, wl) else None
        if end is None:
            return None
        f = next((f for f in geo.features if f.kind == K.planar_face and f.location is not None
                  and f.axis is not None and abs(_xyz(f.location)[ai] - end) < SAME_MM), None)
        if f is None:
            return None
        return f.id, _xyz(f.location), _xyz(f.axis)
    tds = [f for f in geo.features if f.kind == K.turned_diameter and f.location is not None]
    if not tds:
        return None
    fl = max(tds, key=lambda f: (_p(f, "diameter") or 0, -_fnum(f)))
    D, c, L = _p(fl, "diameter") or 0.0, _xyz(fl.location)[ai], _p(fl, "length") or 0.0
    a, b = c - L / 2, c + L / 2
    for ch in geo.features:  # the edge breaks on the flange's rim carry its faces out to the end planes
        if ch.kind == K.chamfer and ch.location is not None and abs((_p(ch, "diameter") or 0) - D) < SAME_MM:
            w, q = _p(ch, "width") or 0.0, _xyz(ch.location)[ai]
            if q < a + SAME_MM:
                a = min(a, q - w / 2)
            elif q > b - SAME_MM:
                b = max(b, q + w / 2)
    side = None
    for r in part.requirements:
        words = set(re.split(r"[^a-z]+", r.feature.lower()))
        if words & set(re.split(r"[^a-z]+", wl)) - {"face", "flange", "side", "", "dia", "diameter"}:
            g = next((f for f in tds if f is not fl and abs((_p(f, "diameter") or 0) - r.nominal) < SAME_MM), None)
            if g is not None:
                side = -1.0 if _xyz(g.location)[ai] < c else 1.0
                break
    if side is None:
        return None
    o = list(_xyz(fl.location))
    o[ai] = a if side < 0 else b
    n = [0.0, 0.0, 0.0]
    n[ai] = side
    return fl.id, (o[0], o[1], o[2]), (n[0], n[1], n[2])


def _same_datum(a: Datum, b: Datum) -> bool:
    """Two datums on one feature, two coaxial axes, or one plane. Two flat sides of one
    outer profile (body faces -X and -Y) are two datums."""
    if a.feature_id and a.feature_id == b.feature_id:
        ua, ub = _unit_vec(a.direction) if a.direction else None, _unit_vec(b.direction) if b.direction else None
        if a.kind != b.kind or ua is None or ub is None or abs(abs(_dot(ua, ub)) - 1.0) <= 1e-6:
            return True
        return False
    if a.origin is None or b.origin is None or a.direction is None or b.direction is None or a.kind != b.kind:
        return False
    ua, ub = _unit_vec(a.direction), _unit_vec(b.direction)
    if ua is None or ub is None or abs(abs(_dot(ua, ub)) - 1.0) > 1e-6:
        return False
    d = [p - q for p, q in zip(_xyz(a.origin), _xyz(b.origin))]
    along = _dot(d, ua)
    if a.kind == "plane":
        return abs(along) < 0.01
    return math.sqrt(max(0.0, _dot(d, d) - along * along)) < 0.01


def _common_pair(a: Datum | None, b: Datum | None) -> bool:
    """Two print datums named together on coaxial features ("Datums A and B = front and
    rear journals"): one common datum axis A-B, never a primary A and a secondary B."""
    return (a is not None and b is not None and a.kind == b.kind == "axis" and a.source == b.source == "engineer"
            and a.note == b.note and a.feature_id != b.feature_id and _same_datum(a, b))


def _common_refs(refs: list[str], datums: list[Datum]) -> list[str]:
    """A frame's datum letters with each coaxial pair named together merged into one
    common datum: [A, B, C] on two journals -> [A-B, C] (ASME Y14.5 common datum)."""
    by = {d.letter: d for d in datums}
    out: list[str] = []
    i = 0
    while i < len(refs):
        if i + 1 < len(refs) and _common_pair(by.get(refs[i]), by.get(refs[i + 1])):
            out.append(f"{refs[i]}-{refs[i + 1]}")
            i += 2
        else:
            out.append(refs[i])
            i += 1
    return out


def _frame_complete(eng: list[Datum]) -> bool:
    """The print's datums fix all six degrees of freedom: a plane and either two separate
    axes square to it (a flange face and two bearing bores) or one axis (including a
    common datum pair) plus a clocking plane square to the plane."""
    for p in eng:
        n = _unit_vec(p.direction) if p.kind == "plane" and p.direction is not None else None
        if n is None:
            continue
        axes = [d for d in eng if d.kind == "axis" and d.direction is not None and d.origin is not None
                and (u := _unit_vec(d.direction)) is not None and abs(abs(_dot(u, n)) - 1.0) < 1e-6]
        # Collapse coaxial common-datum pairs (_common_pair) into a single axis constraint.
        unique_axes: list[Datum] = []
        for d in axes:
            if not any(_common_pair(u_ax, d) for u_ax in unique_axes):
                unique_axes.append(d)
        for i, a in enumerate(unique_axes):
            for b in unique_axes[i + 1:]:
                d = [x - y for x, y in zip(_xyz(a.origin), _xyz(b.origin))]
                t = _dot(d, n)
                if math.sqrt(max(0.0, _dot(d, d) - t * t)) > 1.0:
                    return True
        if unique_axes and any(
                c.kind == "plane" and c is not p and c.clocking and c.direction is not None
                and (cu := _unit_vec(c.direction)) is not None and abs(_dot(cu, n)) < 1e-6
                for c in eng):
            return True
    return False


def _merge_datums(eng: list[Datum], reserved: set[str], draft: list[Datum], reasons: list[str]) -> list[Datum]:
    """The print's datums keep their letters; a draft datum that repeats one is dropped,
    the others take the next free letters (never a letter the print uses); a draft datum
    on no real feature (an envelope edge) is not offered at all."""
    out = sorted(eng, key=lambda d: d.letter)
    used = set(reserved) | {d.letter for d in out}
    if _frame_complete(out):
        return out  # the print fixes every degree of freedom: a draft datum adds nothing but doubt
    if draft and draft[0].feature_id is None:
        # no real primary: the draft's B / C were chosen square to it and mean nothing on
        # their own (a bore would become a primary axis); the print sets the frame
        reasons.append(f"no datum feature for the draft's primary ({draft[0].note or draft[0].kind}): no draft "
                       "datums offered; the print must set the reference frame")
        draft = []
    for d in draft:
        if d.feature_id is None:
            reasons.append(f"no datum feature for the draft's {d.note or d.kind}: not offered as a datum; the print "
                           "must set the reference frame")
            continue
        if any(_same_datum(d, e) for e in out):
            continue
        u = _unit_vec(d.direction) if d.direction is not None else None
        if d.kind == "plane" and u is not None and any(
                e.kind == "plane" and e.direction is not None and (v := _unit_vec(e.direction)) is not None
                and abs(abs(_dot(u, v)) - 1.0) < 1e-6 for e in out):
            continue  # a second face square to the same direction fixes nothing new (an end face beside B)
        letter = next((c for c in "ABCDEFGHJKLMNPRSTUVWXYZ" if c not in used), None)
        if letter is None:
            reasons.append(f"draft datum '{d.note or d.kind}' omitted: all datum letters exhausted")
            log.warning("draft datum %s omitted: all datum letters exhausted", d.note or d.kind)
            continue
        used.add(letter)
        out.append(d.model_copy(update={"letter": letter}))
    return sorted(out, key=lambda d: d.letter)


def _select_drf(geo: PartGeometry, part: PartInput) -> _DRF:
    """Datums: the model's PMI datums when it has them. Otherwise A = the largest face
    (rotational: the turning axis, B its end face); B = the most functional bore square
    to A (one a print requirement or tolerance names), C = a second functional bore that
    clocks it; where no functional bore exists, B / C are the body's own flat sides (the
    largest flat facing each direction, never a lug tip). Positions are basic dimensions
    from the DRF origin."""
    feats = {f.id: f for f in geo.features}
    reasons: list[str] = []
    datums: list[Datum] = []
    pmi_d = [a for a in geo.pmi if a.kind == "datum" and a.name and a.feature_ids]
    lo, hi = _xyz(geo.bbox.min), _xyz(geo.bbox.max)
    centre = tuple((a + b) / 2 for a, b in zip(lo, hi))
    if pmi_d:
        for a in sorted(pmi_d, key=lambda a: a.name)[:3]:
            f = feats.get(a.feature_ids[0])
            if f is None:
                continue
            kind = "axis" if f.kind in HOLE_KINDS | {K.turned_diameter} else "plane"
            datums.append(Datum(letter=a.name, kind=kind, feature_id=f.id, origin=f.location, direction=f.axis,
                                source="pmi", note=f"{f.kind.value} {f.id}"))
    elif geo.is_rotational:
        tds = sorted((f for f in geo.features if f.kind == K.turned_diameter),
                     key=lambda f: -((_p(f, "length") or 0) * (_p(f, "diameter") or 0)))
        ax = _unit_vec(tds[0].axis) if tds else None
        if ax is None:
            i = max(range(3), key=lambda k: hi[k] - lo[k])
            ax = tuple(1.0 if k == i else 0.0 for k in range(3))
        datums.append(Datum(letter="A", kind="axis", feature_id=tds[0].id if tds else None, origin=_v3(centre),
                            direction=_v3(ax), note="turning axis (largest turned diameter)"))
        ends = [f for f in geo.features if f.kind == K.planar_face and f.location is not None
                and (u := _unit_vec(f.axis)) is not None and abs(_dot(u, ax)) > 0.999]
        if ends:
            b = max(ends, key=lambda f: _p(f, "area") or 0)
            datums.append(Datum(letter="B", kind="plane", feature_id=b.id, origin=b.location, direction=b.axis,
                                note="end face"))
        reasons.append("datum reference frame chosen by the draft (A turning axis, B end face); confirm on the print")
    else:
        non_datum = {fid for f in geo.features if f.kind in (K.gusset, K.weld) for fid in f.face_ids}
        faces = [f for f in geo.features if f.kind == K.planar_face and f.axis is not None and f.location is not None
                 and not (set(f.face_ids) & non_datum)]
        a_face = max(faces, key=lambda f: (_p(f, "area") or 0, -_fnum(f)), default=None)
        n = _unit_vec(a_face.axis) if a_face is not None else (0.0, 0.0, -1.0)
        if a_face is not None:
            datums.append(Datum(letter="A", kind="plane", feature_id=a_face.id, origin=a_face.location,
                                direction=a_face.axis, note="largest face"))
        else:
            k = 2
            o = list(lo)
            datums.append(Datum(letter="A", kind="plane", origin=_v3(o), direction=_v3((0.0, 0.0, -1.0)),
                                note="no planar face recognised: part bottom assumed"))
            reasons.append(f"datum A assumed at the part bottom ({'XYZ'[k]} min; no planar face recognised)")

        def functional(f: Feature) -> bool:
            return f.tolerance is not None or bool(_req_hits(f, part.requirements))

        bores = [f for f in geo.features if f.kind in HOLE_KINDS and f.location is not None and functional(f)
                 and (u := _unit_vec(f.axis)) is not None and abs(_dot(u, n)) > 0.999]

        def rank(f: Feature):
            hits = _req_hits(f, part.requirements)
            tol = f.tolerance
            band = (tol.plus + tol.minus) if tol is not None else min(r.plus + r.minus for r in hits)
            return (-int(any(r.critical for r in hits)), band, -(_p(f, "diameter") or 0.0), _fnum(f))

        bores.sort(key=rank)
        planes = _body_planes(geo, n)
        if bores:
            # equally functional bores (a dowel pair): the primary is the one nearest the
            # envelope's low corner in A's plane (where the DRF origin sits), the other clocks
            top = [f for f in bores if rank(f)[:3] == rank(bores[0])[:3]]

            def corner_dist(f: Feature) -> float:
                q = [a - b for a, b in zip(_xyz(f.location), lo)]
                t = _dot(q, n)
                return math.sqrt(max(0.0, _dot(q, q) - t * t))
            b = min(top, key=lambda f: (corner_dist(f), _fnum(f)))
            datums.append(Datum(letter="B", kind="axis", feature_id=b.id, origin=b.location, direction=b.axis,
                                note=f"functional bore dia {_p(b, 'diameter') or 0:g}"
                                + (" (the one nearest the DRF corner)" if len(top) > 1 else "")))
            far = [f for f in bores if f is not b and math.dist(_xyz(f.location), _xyz(b.location)) > 1.0]
            if far:
                c = sorted(far, key=lambda f: (rank(f)[:2], -math.dist(_xyz(f.location), _xyz(b.location))))[0]
                datums.append(Datum(letter="C", kind="axis", feature_id=c.id, origin=c.location, direction=c.axis,
                                    clocking=True,
                                    note=f"clocking bore dia {_p(c, 'diameter') or 0:g} (rotation about B only)"))
            elif planes:
                datums.append(planes[0].model_copy(update={"letter": "C"}))
        else:
            for letter, pl in zip("BC", planes):
                datums.append(pl.model_copy(update={"letter": letter}))
        if any("assumed" in d.note for d in datums):
            reasons.append("datum on an assumed part edge (no flat side face recognised); confirm on the print")
        reasons.append("datum reference frame chosen by the draft (A largest face, B / C functional bores or body "
                       "faces); confirm on the print")
    if not pmi_d:
        eng, reserved = _engineer_datums(geo, part, reasons)
        datums = _merge_datums(eng, reserved, datums, reasons)
        if datums and all(d.source != "draft" for d in datums):
            # the print sets the whole frame: the draft's own choices and doubts are moot
            reasons = [x for x in reasons if "draft" not in x and "assumed" not in x]
    origin = _drf_origin(datums, lo)
    prof: list[str] = []
    for note in part.notes or []:
        m = _PROFILE_NOTE.search(note)
        if m:
            prof += re.findall(r"[A-Z]", m.group(1))
    return _DRF(datums=datums, origin=origin, letters=[d.letter for d in datums],
                feature_of={d.letter: d.feature_id for d in datums if d.feature_id},
                reasons=reasons, profile_from=prof)


# "Pocket outlines per CAD model; basic dimensions from datums A and D"
_PROFILE_NOTE = re.compile(r"(?i:\b(?:profiles?|outlines?)\s+per\s+(?:cad\s+)?model\b.*?\bdatums?)"
                           r"\s+([A-Z](?:\s*(?:,|and|&)\s*[A-Z])*)\b")


def _drf_origin(datums: list[Datum], lo) -> tuple[float, float, float]:
    """The DRF origin: start at the envelope corner, put it on each datum in order (onto
    a plane; onto an axis line for the first axis datum, a later axis only clocks)."""
    origin = list(lo)
    seen_axis, axis_dir = False, (0.0, 0.0, 0.0)
    for d in datums:
        if d.origin is None or d.direction is None:
            continue
        nv = _unit_vec(d.direction)
        if nv is None:
            continue
        p = _xyz(d.origin)
        if d.kind == "plane":
            if seen_axis and abs(_dot(nv, axis_dir)) < 1e-6:
                continue  # an axis datum already fixed the origin across it: this plane only clocks
            t = _dot([o - q for o, q in zip(origin, p)], nv)
            origin = [o - t * k for o, k in zip(origin, nv)]
        elif not seen_axis:
            seen_axis, axis_dir = True, nv
            t = _dot([o - q for o, q in zip(origin, p)], nv)  # keep the component along the axis
            origin = [q + t * k for q, k in zip(p, nv)]
    return (origin[0], origin[1], origin[2])


SNAP_MM = 0.01  # a model value this close to a clean design value (0.5 mm steps) is that value
SNAP_STEP = 0.5


def _snap(v: float) -> float:
    """Design intent: 22.99 or 68.505 from the model is 23 / 68.5 on the print. Values
    further from a clean step keep their (2-decimal) model value and are flagged.
    (tolerances.snap: the one rounding source the drawing uses too.)"""
    return tolerances.snap(v)


def _basic_at(fid: str, loc, drf: _DRF, odd: list[str]) -> BasicLocation:
    raw = [_snap(v - o) for v, o in zip(loc, drf.origin)]
    x, y, z = (round(v, NOMINAL_DP) for v in raw)
    if any(abs(v - round(v, NOMINAL_DP)) > 1e-3 for v in raw):
        odd.append(fid)
    return BasicLocation(feature_id=fid, x=x, y=y, z=z)


def _basic(fs: list[Feature], drf: _DRF, odd: list[str] | None = None) -> list[BasicLocation]:
    odd = [] if odd is None else odd
    return [_basic_at(f.id, _xyz(f.location), drf, odd) for f in fs if f.location is not None]


def _on_axis(geo: PartGeometry, f: Feature) -> bool:
    lo, hi = _xyz(geo.bbox.min), _xyz(geo.bbox.max)
    c = [(a + b) / 2 for a, b in zip(lo, hi)]
    ai = _axis_index(f)
    loc = _xyz(f.location)
    return ai is not None and all(abs(loc[k] - c[k]) < 0.01 for k in range(3) if k != ai)


def _position_drafts(fs: list[Feature], geo: PartGeometry, name: str, drf: _DRF) -> list[_Draft]:
    """One true-position characteristic per feature or pattern, to the DRF, with the
    basic locations from the DRF origin. A datum feature is not positioned to itself or
    to a later datum; features on a turning axis are located by the lathe."""
    f0 = fs[0]
    if any(f.location is None for f in fs):
        return []
    if not _drf_final(drf):
        return _pm_locations(fs, geo, name, drf)
    ids = {f.id for f in fs}
    own = sorted(L for L, fid in drf.feature_of.items() if fid in ids)
    if own and len(fs) > 1:
        # a datum hole of a pattern (B a standoff of four): the pattern's other features
        # are located to the DRF it starts
        datum_ids = set(drf.feature_of.values())
        rest = [f for f in fs if f.id not in datum_ids]
        if not rest:
            return []
        n = len(rest)
        sub = f"{rest[0].id}{'..' + rest[-1].id if n > 1 else ''} {f'{n}X ' if n > 1 else ''}{_label(f0)}"
        return _position_drafts(rest, geo, sub, drf)
    if own and own[0] in ("A", "B"):
        return []
    # primary, secondary, tertiary: a frame cites at most three datums (Y14.5; a fourth cannot
    # be applied once three fix the part, TOL-17)
    refs = [L for L in drf.letters if L not in own and not (own and L > own[0])][:3]
    if geo.is_rotational and all(_on_axis(geo, f) for f in fs):
        return []
    if f0.kind in (K.gusset, K.weld, K.plate):
        return []  # located by the weld fixture, not a machined position
    dist = max(math.dist(_xyz(f.location), drf.origin) for f in fs)
    zone = "diameter" if f0.kind in HOLE_KINDS else None
    sym = "dia " if zone else ""
    zone_val = round(2 * tolerances.linear(dist), 4)
    tapped = f0.kind == K.threaded_hole or _flag(f0, "tap_drill_for_M")
    compound = _axis_index(f0) is None
    tail = " (compound axis)" if compound else ""
    pattern: dict | None = None
    centre = None
    pil: dict | None = None
    ai = _axis_index(f0)
    if ai is not None and len(fs) >= 2:
        plane = [i for i in range(3) if i != ai]
        pts = [tuple(_xyz(f.location)[i] for i in plane) for f in fs]
        grid, circ = _pattern_fit(pts)  # type: ignore[arg-type]
        clk = _clock_ref(drf, refs, ai)
        pil = _pilot_ref(drf, refs, own, ai, plane, pts) if clk is None else None
        if pil is not None:
            # a bolt pattern round a datum pilot bore (a bearing cover on its seat): located
            # by the part it mates with, |primary|pilot|clocking feature|, PCD and angle BASIC
            refs = list(dict.fromkeys([refs[0], pil["letter"], pil["clock"]]))
            grid, circ = None, (pil["centre"], pil["r"])
            clk = (pil["datum"], pil["u"], pil["v"], pil["clock"])
        if clk is not None and grid is None and circ is None:
            # holes round the axis datum (a jacking pair): a PCD on that axis, clocked by the plane
            c0 = tuple(_xyz(clk[0].origin)[i] for i in plane)
            rs = [math.dist(q, c0) for q in pts]
            if min(rs) > 1.0 and max(rs) - min(rs) < 0.01:
                circ = (c0, sum(rs) / len(rs))
        hexf = _hex(pts) if grid is None and circ is None and len(fs) >= 7 else None  # type: ignore[arg-type]
        if grid is None and circ is None and hexf is None and len(fs) >= 6:
            split = _split_on_bores(fs, geo, ai)
            if split:
                out: list[_Draft] = []
                for bore, g in split:
                    sub = f"{g[0].id}..{g[-1].id} {len(g)}X {_label(f0)} around {bore.id}"
                    out += _position_drafts(g, geo, sub, drf)
                return out
        ax_n = "XYZ"
        if grid is not None:  # the simplest intent first: n x pitch along each axis
            cols, rows = grid
            px = round((cols[-1] - cols[0]) / (len(cols) - 1), 2) if len(cols) > 1 else None
            py = round((rows[-1] - rows[0]) / (len(rows) - 1), 2) if len(rows) > 1 else None
            pattern = {"count_" + ax_n[plane[0]].lower(): float(len(cols)), "pitch_" + ax_n[plane[0]].lower(): px,
                       "count_" + ax_n[plane[1]].lower(): float(len(rows)), "pitch_" + ax_n[plane[1]].lower(): py}
            parts = [f"{n}X {p:g} {ax_n[k]}" for n, p, k in ((len(cols), px, plane[0]), (len(rows), py, plane[1]))
                     if p is not None]
            tail += f" on {' x '.join(parts)} pitch BASIC"
            c2 = ((cols[0] + cols[-1]) / 2, (rows[0] + rows[-1]) / 2)
        elif hexf is not None:  # a vent field: hex pitch round a centre, no per-hole location
            c2, p, along, rad = hexf
            field = math.ceil(2 * rad / SNAP_STEP - 1e-6) * SNAP_STEP
            pattern = {"hex_pitch": round(p, 4), "rows_along_" + ax_n[plane[along]].lower(): 1.0,
                       "field_dia": field}
            tail += f" on hex pitch {p:g} BASIC, rows along {ax_n[plane[along]]}, within dia {field:g}"
        elif circ is not None:
            (cx, cy), r = circ
            uv = (clk[1], clk[2]) if clk is not None else None

            def ang(p) -> float:
                if uv is None:
                    return math.degrees(math.atan2(p[1] - cy, p[0] - cx))
                w = [0.0, 0.0, 0.0]  # from the line through the axis square to the clocking plane
                w[plane[0]], w[plane[1]] = p[0] - cx, p[1] - cy
                return math.degrees(math.atan2(_dot(w, uv[1]), _dot(w, uv[0])))
            angs = sorted(round(ang(p), 6) % 360.0 for p in pts)
            steps = [b - a for a, b in zip(angs, angs[1:])] + [angs[0] + 360.0 - angs[-1]]
            even = max(steps) - min(steps) < 0.05
            pattern = {"pcd": round(2 * r, 2), "start_angle_deg": round(angs[0], 2),
                       "pitch_angle_deg": round(360.0 / len(fs), 2) if even else None}
            spacing = f", {len(fs)}X {pattern['pitch_angle_deg']:g} deg BASIC" if even else ", angles BASIC"
            tail += f" on PCD {pattern['pcd']:g} BASIC{spacing}"
            if pil is not None:
                tail += f", first at {pattern['start_angle_deg']:g} deg BASIC from {pil['line']}"
            elif clk is not None:
                tail += (f", first at {pattern['start_angle_deg']:g} deg BASIC from the centre line square to "
                         f"datum {clk[3]}")
            c2 = (cx, cy)
        if pattern is not None:
            loc = list(_xyz(f0.location))
            loc[plane[0]], loc[plane[1]] = c2
            centre = loc
    odd: list[str] = []
    if pil is not None:  # the pattern's zone is its own (it mates with the cover), not one from the DRF corner
        zone_val, dist = PILOT_PATTERN_ZONE_MM, pil["r"]
        if tapped:
            tail += " (RFS, thread pitch diameter)"
    if centre is not None:  # a pattern is located once, at its centre, from the DRF
        basic = [_basic_at(f0.id, centre, drf, odd)]
        tail += (f" (pattern centre on datum {pil['letter']})" if pil is not None
                 else " (pattern centre BASIC from the DRF)")
    else:
        basic = _basic(fs, drf, odd)
    d = _Draft(f0, "profile" if compound else "position",
               f"{name} true position {sym}{zone_val:g} | {' | '.join(refs)}{tail}", 0.0,
               default_kind="zone", feature_ids=[f.id for f in fs], zone=zone, datum_refs=refs,
               basic=basic, ref_size=dist, count=len(fs) if len(fs) > 1 else None)
    if pattern is not None:
        for key in [k for k in pattern if k.startswith(("pcd", "pitch_", "hex_pitch")) and pattern[k] is not None]:
            pattern[key] = round(_snap(pattern[key]), NOMINAL_DP)
            if abs(pattern[key] / SNAP_STEP - round(pattern[key] / SNAP_STEP)) > 1e-6:
                d.reasons.append(f"pattern {key.replace('_', ' ')} {pattern[key]:g} from the model is not a clean "
                                 "design value; confirm against the print")
    d.pattern = pattern
    if pil is not None:
        d.zone_mm = zone_val
    if not all(_drf_fixes(drf, refs, b, along=ai if pil is not None else None) for b in basic):
        # the frame's datums leave a basic coordinate without an origin (two coaxial
        # axes and no face): not a printable position
        return _pm_locations(fs, geo, name, drf, "the datums it would cite do not fix every basic coordinate")
    if odd:
        d.reasons.append(f"basic location of {', '.join(odd)} from the model is not a round design value: enter "
                         "the print value (drafted rounded)")
    d.reasons += drf.reasons
    return [d]


def _one_location_one_row(drafts: list[_Draft], geo: PartGeometry, drf: _DRF | None = None) -> list[_Draft]:
    """A location the print tolerances (a centre distance, a PCD, a height above the
    base) is that characteristic only: the drafted true position or plus/minus location
    of the same features along that direction is dropped (the engineer's row wins)."""
    req = [d for d in drafts if d.requirement and d.unit == "mm" and (d.match_kind or d.optional or d.char_type)
           in ("distance", "pcd", "location", "position")]
    if not req:
        return drafts
    feats = {f.id: f for f in geo.features}
    out = list(drafts)
    by_fid: dict[str, list[_Draft]] = {}

    def _index_draft(d: _Draft) -> None:
        for fid in d.fids():
            by_fid.setdefault(fid, []).append(d)

    for d in out:
        _index_draft(d)

    def _cands_for(rids: set[str]) -> list[_Draft]:
        seen_c: set[int] = set()
        hits: list[_Draft] = []
        for fid in rids:
            for d in by_fid.get(fid, ()):
                did = id(d)
                if did not in seen_c:
                    seen_c.add(did)
                    hits.append(d)
        return hits

    drop: set[int] = set()
    # a drafted frame over a toleranced location: the print wins; the frame's other
    # locations (a bolt circle's centre) become plus/minus rows from the part faces
    for r in req:
        rids = set(r.fids())
        if not rids:
            log.debug("_one_location_one_row skipping requirement %r with empty feature_ids", r.requirement)
            continue
        for d in _cands_for(rids):
            if d is r or d.requirement or id(d) in drop or d.char_type != "position" or (d.nominal or 0) != 0 \
                    or not d.datum_refs:
                continue
            drop.add(id(d))
            fs = [feats[i] for i in (d.feature_ids or []) if i in feats and feats[i].location is not None]
            if fs:
                name = d.description.split(" true position")[0]
                for nd in _pm_locations(fs, geo, name, drf,
                                        why=f"the print tolerances {r.description} with plus/minus limits"):
                    out.append(nd)
                    _index_draft(nd)
    for r in req:
        rids = set(r.fids())
        if not rids:
            continue
        # the second feature of a centre distance is located by it along their separation
        sep: set[int] = set()
        if len(r.feature_ids) == 2 and all(i in feats and feats[i].location is not None for i in r.feature_ids):
            a, b = (_xyz(feats[i].location) for i in r.feature_ids)
            sep = {k for k in range(3) if abs(a[k] - b[k]) > 0.01}
            lo = _xyz(geo.bbox.min)
            far = max(r.feature_ids, key=lambda i: sum(_xyz(feats[i].location)[k] - lo[k] for k in sep))
        for d in _cands_for(rids):
            if d is r or d.requirement or id(d) in drop:
                continue
            dids = set(d.fids())
            if not dids & rids:
                continue
            if d.char_type == "position" and (d.nominal or 0) == 0 and d.datum_refs:
                drop.add(id(d))  # a drafted frame over a toleranced location: the print wins
            elif d.match_kind == "location" and sep:
                pos_tail = d.description.split(" position ")[-1] if " position " in d.description else ""
                axis = "XYZ".index(pos_tail[0]) if pos_tail and pos_tail[0] in "XYZ" else None
                if axis in sep and far in dids:
                    drop.add(id(d))
            elif d.match_kind in ("distance", "pcd") and abs((d.nominal or 0) - r.nominal) <= SAME_MM:
                drop.add(id(d))
    return [d for d in out if id(d) not in drop]


#: position zone of a bolt pattern located on a datum pilot bore (the mating part's
#: clearance holes take it up); a default zone the engineer confirms like any other
PILOT_PATTERN_ZONE_MM = 0.2


def _pilot_ref(drf: _DRF, refs: list[str], own: list[str], ai: int, plane: list[int], pts) -> dict | None:
    """The datum pilot a circular hole pattern sits on: an axis datum of the frame
    (not the primary, not the pattern's own) along model axis ``ai`` with every hole at
    one radius from it. Its clocking feature is the nearest other datum axis, else a
    datum face square to the plane; angles go from the pilot toward it (``u``), turning
    toward ``v``. None: no pilot (the pattern keeps its own frame)."""
    by = {d.letter: d for d in drf.datums}
    axes = []
    for d in drf.datums:
        n = _unit_vec(d.direction) if d.direction is not None else None
        if d.kind == "axis" and n is not None and d.origin is not None and abs(abs(n[ai]) - 1.0) < 1e-6:
            axes.append((d, n, tuple(_xyz(d.origin)[i] for i in plane)))
    if not refs or len(pts) < 2:
        return None
    for d, n, c0 in axes:
        if d.letter == refs[0] or d.letter in own:
            continue
        rs = [math.dist(q, c0) for q in pts]
        if min(rs) <= 1.0 or max(rs) - min(rs) >= 0.01:
            continue
        others = [(math.dist(c, c0), e) for e, _, c in axes if e is not d and e.letter not in own
                  and e.letter != refs[0] and math.dist(c, c0) > 1.0]
        u = None
        if others:
            _, e = min(others, key=lambda x: (x[0], x[1].letter))
            ce = _xyz(e.origin)
            w = [0.0, 0.0, 0.0]
            for i in plane:
                w[i] = ce[i] - _xyz(d.origin)[i]
            u, clock, line = _unit_vec(tuple(w)), e.letter, f"the line datum {d.letter} to datum {e.letter}"
        else:
            faces = [e for e in drf.datums if e.kind == "plane" and e.direction is not None and e.letter != refs[0]
                     and e.letter not in own and abs(_dot(_unit_vec(e.direction) or (0, 0, 0), n)) < 1e-6]
            if faces:
                e = faces[0]
                u, clock, line = _unit_vec(e.direction), e.letter, f"the centre line square to datum {e.letter}"
            elif ((p := by.get(refs[0])) is not None and p.kind == "plane" and p.direction is not None
                  and abs(_dot(_unit_vec(p.direction) or (0.0, 0.0, 0.0), n)) < 1e-6):
                # nothing else clocks it: the primary face, parallel to the pilot axis (a cover
                # on a side bore of a split housing), stops the turn about the pilot: |A|D|
                u, clock, line = _unit_vec(p.direction), p.letter, f"the centre line square to datum {p.letter}"
        if u is None:
            return None
        return {"datum": d, "letter": d.letter, "centre": c0, "r": sum(rs) / len(rs), "u": u, "v": _cross(n, u),
                "clock": clock, "line": line}
    return None


def _clock_ref(drf: _DRF, refs: list[str], ai: int):
    """(axis datum, u, v, clocking letter) when the cited frame has an axis datum along
    model axis ``ai`` and a clocking plane through it (a keyway): angles round the axis
    are measured from ``u`` (the clocking plane's normal) toward ``v``. None otherwise."""
    by = {d.letter: d for d in drf.datums}
    axis = clk = None
    for L in refs:
        d = by.get(L)
        n = _unit_vec(d.direction) if d is not None and d.direction is not None else None
        if n is None:
            continue
        if axis is None and d.kind == "axis" and d.origin is not None and abs(abs(n[ai]) - 1.0) < 1e-6:
            axis = (d, n)
        elif axis is not None and clk is None and d.kind == "plane" and d.clocking and abs(_dot(n, axis[1])) < 1e-6:
            clk = (L, n)
    if axis is None or clk is None:
        return None
    return axis[0], clk[1], _cross(axis[1], clk[1]), clk[0]


def _drf_final(drf: _DRF) -> bool:
    """Every datum comes from the print or the model's PMI: a frame may cite it."""
    return bool(drf.datums) and all(d.source != "draft" for d in drf.datums)


def _drf_fixes(drf: _DRF, refs: list[str], b: BasicLocation, along: int | None = None) -> bool:
    """The cited datums fix the origin of every non-zero basic coordinate: a plane fixes
    its normal, an axis the two directions across it. ``along``: the holes' own axis,
    whose coordinate is the face they start on, not a location the position controls."""
    cons: list[tuple[float, float, float]] = []
    if along is not None:
        cons.append(tuple(1.0 if k == along else 0.0 for k in range(3)))
    for d in drf.datums:
        if d.letter not in refs or d.direction is None:
            continue
        n = _unit_vec(d.direction)
        if n is None:
            continue
        if d.kind == "plane":
            cons.append(n)
        else:
            k = min(range(3), key=lambda i: abs(n[i]))
            e = [0.0, 0.0, 0.0]
            e[k] = 1.0
            u = (n[1] * e[2] - n[2] * e[1], n[2] * e[0] - n[0] * e[2], n[0] * e[1] - n[1] * e[0])
            u = _unit_vec(u)
            w = (n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0])
            cons += [u, w]
    basis: list[tuple[float, ...]] = []
    for c in cons:  # Gram-Schmidt
        r = list(c)
        for e in basis:
            t = _dot(r, e)
            r = [x - t * y for x, y in zip(r, e)]
        nr = math.sqrt(_dot(r, r))
        if nr > 1e-6:
            basis.append(tuple(x / nr for x in r))
    v = [b.x, b.y, b.z]
    for e in basis:
        t = _dot(v, e)
        v = [x - t * y for x, y in zip(v, e)]
    return math.sqrt(_dot(v, v)) < 0.01


def _in_lug(f: Feature, geo: PartGeometry, i: int) -> bool:
    """The hole sits in a full-round lug outside the body along axis i, concentric
    with the lug's round end (the drawing's lug callout locates it)."""
    try:
        from mfgr.drawing.bodyfaces import on_lug
    except Exception:  # noqa: BLE001
        return False
    if not on_lug(f, geo, i):
        return False
    p = _xyz(f.location)
    for g in geo.features:
        if g.kind == K.step and g.params.get("boss") and g.location is not None:
            r = max(g.params.get("length") or 0.0, g.params.get("width") or 0.0) / 2
            q = _xyz(g.location)
            if r > 0 and all(abs(p[k] - q[k]) <= r + 0.01 for k in range(3) if k != _axis_index(g)):
                return True
    return False


def _datum_plane(drf: _DRF | None, i: int, x: float) -> tuple[float, str, bool] | None:
    """(signed distance along axis i, letter, outside) from a datum plane of the frame
    normal to axis i; ``outside``: the point lies beyond the face, on the side its
    outward normal points to (a hole in a lug standing out of it). None when there is
    none or the point lies on it."""
    for d in (drf.datums if drf is not None else []):
        if d.kind != "plane" or d.direction is None or d.origin is None:
            continue
        n = _xyz(d.direction)[i]
        if abs(abs(n) - 1.0) <= 1e-6:
            dist = x - _xyz(d.origin)[i]
            return (dist, d.letter, dist * n > 0) if abs(dist) > 0.01 else None
    return None


def _face_ref(geo: PartGeometry, drf: _DRF | None, i: int, x: float) -> tuple[float, str] | None:
    """(distance, letter) of a coordinate from the body face the drawing measures from
    on axis i (the body's min face, the face lugs stand out of when there are lugs),
    when a datum plane of the frame is that face. None otherwise (the part's min face
    locates it, as before), and for a point outside the body (a hole in a lug)."""
    if drf is None:
        return None
    try:
        from mfgr.drawing.bodyfaces import body_datums
    except Exception:  # noqa: BLE001  (the drawing package is optional for a plan)
        return None
    lo = body_datums(geo)[0][i]
    if x < lo - 0.01:
        return None
    for d in drf.datums:
        if d.kind != "plane" or d.direction is None or d.origin is None:
            continue
        n = _xyz(d.direction)
        if abs(abs(n[i]) - 1.0) <= 1e-6 and abs(_xyz(d.origin)[i] - lo) < 0.01:
            return x - lo, d.letter
    return None


def _min_end(geo: PartGeometry, i: int) -> str:
    """The part's min end along model axis i in a shop's words: its face ("left end
    face"), or the boss tip when geometry found no flat face there, only the tangent line
    of an outside boss (tip_min*: a round end has no face to measure from)."""
    prof = next((f for f in geo.features if f.kind == K.outer_profile), None)
    if prof is not None and not geo.is_rotational and prof.params.get(f"tip_min{'xyz'[i]}"):
        return f"boss tip at {'XYZ'[i]} min"
    return _MIN_FACE["XYZ"[i]]


def _pm_locations(fs: list[Feature], geo: PartGeometry, name: str, drf: _DRF | None, why: str | None = None) -> list[_Draft]:
    """Locations as plus/minus dimensions from the part's faces when no final DRF exists
    (a draft frame is never printed as the print's): a pattern once (its PCD or pitches
    and where its first member or centre sits), a single feature by each coordinate.
    Coordinates on the turning axis are made by the lathe and not listed."""
    f0 = fs[0]
    if f0.kind in (K.gusset, K.weld, K.plate) or (geo.is_rotational and all(_on_axis(geo, f) for f in fs)):
        return []
    reason = PM_LOCATION  # a draft-level confirmation (one for the draft), not a line flag
    ai = _axis_index(f0)
    if ai is None:
        return [_Draft(f0, "profile", f"{name} true position (compound axis)", 0.0, feature_ids=[f.id for f in fs],
                       reasons=[f"{f0.id} sits on a compound angle: no datums on the print to locate it from; "
                                "name the datums, then it is checked as a true position on the CMM"])]
    lo, hi = _xyz(geo.bbox.min), _xyz(geo.bbox.max)
    plane = [i for i in range(3) if i != ai]
    ax = "XYZ"
    out: list[_Draft] = []

    def loc_row(f: Feature | None, p, i: int, what: str, ids: list[str]) -> None:
        if geo.is_rotational and abs(p[i] - (lo[i] + hi[i]) / 2) < 0.01:
            return  # on the turning axis
        if f is not None and f.kind in HOLE_KINDS and _in_lug(f, geo, i):
            return  # a hole in a lug: the lug's full round (its R) places it along the lug
        ref = _face_ref(geo, drf, i, p[i])
        if ref is not None:  # from the datum face the drawing's ordinates start at
            v = _snap(ref[0])
            out.append(_Draft(f, "position", f"{what} position {ax[i]} {v:.2f} from datum {ref[1]}", round(v, 4),
                              feature_ids=ids, match_kind="location", reasons=[reason],
                              measure={"quantity": "location", "what": "offset", "from_ref": ref[1],
                                       "direction": "xyz"[i]}))
            return
        dp = _datum_plane(drf, i, p[i])
        if dp is not None:  # another datum face across this direction (a seat, a flange face)
            dist, letter, outside = dp
            word = ("below" if dist < 0 else "above") if i == 2 else "outside" if outside else "from"
            v = _snap(abs(dist))
            out.append(_Draft(f, "position", f"{what} position {ax[i]} {v:.2f} {word} datum {letter}", round(v, 4),
                              feature_ids=ids, match_kind="location", reasons=[reason],
                              measure={"quantity": "location", "what": "offset", "from_ref": letter,
                                       "direction": "xyz"[i]}))
            return
        v = _snap(p[i] - lo[i])
        out.append(_Draft(f, "position", f"{what} position {ax[i]} {v:.2f} from the {_min_end(geo, i)}", round(v, 4),
                          feature_ids=ids, match_kind="location", reasons=[reason],
                          measure={"quantity": "location", "what": "offset", "from_face": "-" + "xyz"[i],
                                   "direction": "xyz"[i]}))

    ids = [f.id for f in fs]
    if len(fs) >= 2:
        pts = [tuple(_xyz(f.location)[i] for i in plane) for f in fs]
        grid, circ = _pattern_fit(pts)  # type: ignore[arg-type]
        hexf = _hex(pts) if grid is None and circ is None and len(fs) >= 7 else None  # type: ignore[arg-type]
        if grid is None and circ is None and hexf is None and len(fs) >= 6:
            split = _split_on_bores(fs, geo, ai)
            if split:  # cap screws round two bearing bores: a bolt circle round each
                for bore, g in split:
                    out += _pm_locations(g, geo, f"{g[0].id}..{g[-1].id} {len(g)}X {_label(f0)}", drf, why)
                return out
        centre = list(_xyz(f0.location))
        if circ is not None:
            (cx, cy), r = circ
            raw_pcd = _snap(2 * r)
            pcd = round(raw_pcd, NOMINAL_DP)
            d0 = _pos_p(f0, "diameter") or 0.0
            hub = next((b for b in geo.features if b.kind in HOLE_KINDS and b.id not in ids and b.location is not None
                        and _axis_index(b) == ai and (_pos_p(b, "diameter") or 0.0) > 2 * d0
                        and math.dist((cx, cy), tuple(_xyz(b.location)[i] for i in plane)) <= SAME_MM), None)
            out.append(_Draft(f0, "position", f"{name} bolt circle PCD {pcd:g}"
                              + (f" on the {hub.id} axis" if hub is not None else ""), raw_pcd, feature_ids=ids,
                              match_kind="pcd", reasons=[reason],
                              measure={"quantity": "pitch", "what": "pcd",
                                       "from_ref": hub.id if hub is not None else None}))
            if hub is not None:
                return out  # centred on a bore: the bore's own location places it
            centre[plane[0]], centre[plane[1]] = cx, cy
            for i in plane:
                loc_row(f0, centre, i, f"{name} bolt circle centre", ids)
            return out
        if grid is not None:
            cols, rows = grid
            for vals, i in ((cols, plane[0]), (rows, plane[1])):
                if len(vals) > 1:
                    p = round(_snap((vals[-1] - vals[0]) / (len(vals) - 1)), NOMINAL_DP)
                    out.append(_Draft(f0, "position", f"{name} pitch {ax[i]} {p:g}", p, feature_ids=ids,
                                      match_kind="distance", reasons=[reason],
                                      measure={"quantity": "pitch", "what": "pitch", "direction": "xyz"[i]}))
            if len(cols) == 2 and len(rows) == 2 and abs((cols[1] - cols[0]) - (rows[1] - rows[0])) < 0.01:
                # four holes on a square: the drawing draws and locates the square's
                # centre (ON 32 X 32 SQUARE), so the pattern is located there
                centre[plane[0]], centre[plane[1]] = (cols[0] + cols[1]) / 2, (rows[0] + rows[1]) / 2
                for i in plane:
                    loc_row(f0, centre, i, f"{name} square centre", ids)
                return out
            first = min(fs, key=lambda f: tuple(_xyz(f.location)[i] for i in plane))
            for i in plane:
                loc_row(first, _xyz(first.location), i, f"{name} first of field", ids)
            return out
        if hexf is not None:
            c2, p, along, rad = hexf
            out.append(_Draft(f0, "position", f"{name} hex pitch {p:g}", round(p, 4), feature_ids=ids,
                              match_kind="distance", reasons=[reason],
                              measure={"quantity": "pitch", "what": "hex_pitch"}))
            centre[plane[0]], centre[plane[1]] = c2
            for i in plane:
                loc_row(f0, centre, i, f"{name} field centre", ids)
            return out
        rings = _rings_on_hub(fs, geo, ai) if grid is None and circ is None and hexf is None else None
        if rings is not None:
            # a motor pattern (16 x 19): pairs on two circles round a centre bore. Each
            # circle is its PCD and the angle of its first hole; the bore places them.
            hub, groups = rings
            for pcd, start, n, g in groups:
                gids = [f.id for f in g]
                gname = f"{g[0].id}..{g[-1].id} {n}X {_label(f0)}"
                out.append(_Draft(g[0], "position", f"{gname} on PCD {pcd:g} around {hub.id}", pcd,
                                  feature_ids=gids, match_kind="pcd", reasons=[reason],
                                  measure={"quantity": "pitch", "what": "pcd", "from_ref": hub.id}))
                out.append(_Draft(g[0], "angle", f"{gname} on PCD {pcd:g} first hole at {start:g} deg from the "
                                  f"{ax[plane[0]]} axis, {n}X {360.0 / n:g} deg apart", start, unit="deg",
                                  default_kind="angle", feature_ids=gids, match_kind="angle", reasons=[reason],
                                  measure={"quantity": "angle", "what": "clocking", "from_ref": hub.id,
                                           "direction": "xyz"[plane[0]]}))
            return out
    # coaxial like features (a clevis's pin bores through both lugs) share one location:
    # one row per direction for the set, never a copy per lug
    sets: list[tuple[list[int], list[Feature]]] = []
    for f in fs:
        if f.location is None:
            continue
        fai = _axis_index(f)
        fplane = [i for i in range(3) if i != fai] if fai is not None else plane
        q = tuple(_xyz(f.location)[i] for i in fplane)
        hit = next((s for sp, s in sets
                    if sp == fplane and math.dist(q, tuple(_xyz(s[0].location)[i] for i in sp)) < 0.01), None)
        if hit is not None:
            hit.append(f)
        else:
            sets.append((fplane, [f]))
    for s_plane, s in sets:
        f = s[0]
        what = f"{f.id} {_label(f)}" if len(s) == 1 else f"{f.id}..{s[-1].id} {len(s)}X {_label(f)} (coaxial)"
        for i in s_plane:
            loc_row(f, _xyz(f.location), i, what, [g.id for g in s])
    return out


# ---------------------------------------------------------------- requirement candidates

def _candidates(geo: PartGeometry, units: list[list[Feature]]) -> list[_Draft]:
    """Dimensions a print may tolerance that the plan does not balloon unless a
    requirement asks for them: a bolt-circle PCD, centre distances between bores,
    pocket floor thickness."""
    out: list[_Draft] = []
    for fs in units:
        f0 = fs[0]
        ai = _axis_index(f0)
        if f0.kind in HOLE_KINDS and len(fs) >= 3 and ai is not None:
            plane = [i for i in range(3) if i != ai]
            pts = [tuple(_xyz(f.location)[i] for i in plane) for f in fs if f.location is not None]
            circ = _pattern_fit(pts)[1] if len(pts) == len(fs) else None  # type: ignore[arg-type]
            if circ is not None:
                dia = 2 * circ[1]
                out.append(_Draft(f0, "position", f"{f0.id}..{fs[-1].id} {len(fs)}X {_label(f0)} PCD {dia:.2f}",
                                  round(dia, 4), feature_ids=[f.id for f in fs], optional="pcd",
                                  measure={"quantity": "pitch", "what": "pcd"}))
        if f0.kind == K.pocket and not _flag(f0, "through") and ai is not None:
            D = _pos_p(f0, "depth")
            if D:
                for f in fs:
                    # floor to the part face behind it (the floor sits in a web thinner
                    # than the part: robot pockets 10 deep in a 16 web beside 28 hubs)
                    flag = None
                    if "floor_thickness" in f.params and _p(f, "floor_thickness") is not None:
                        t = float(_p(f, "floor_thickness"))
                    elif f.location is not None and f.axis is not None and f.face_ids:
                        t, flag = geo.bbox.size[ai] - D, ("no plane face straight behind the floor: floor "
                                                          "thickness not measured from the model; confirm")
                    elif f.location is not None and f.axis is not None:
                        up = _xyz(f.axis)[ai] > 0
                        t = (_xyz(f.location)[ai] - _xyz(geo.bbox.min)[ai]) if up \
                            else (_xyz(geo.bbox.max)[ai] - _xyz(f.location)[ai])
                        if t >= geo.bbox.size[ai] - SAME_MM:
                            t -= D  # located at its opening (on the envelope face), not its floor
                    else:
                        t = geo.bbox.size[ai] - D
                    out.append(_Draft(f, "height", f"{f.id} pocket floor thickness {t:.2f}", round(t, 4),
                                      feature_ids=[f.id], optional="thickness", reasons=[flag] if flag else [],
                                      measure={"quantity": "size", "what": "thickness", "direction": "axial"}))
    bores = [f for f in geo.features if f.kind in HOLE_KINDS and f.location is not None and f.axis is not None]
    bores = sorted(bores, key=lambda f: (-(_pos_p(f, "diameter") or 0), _fnum(f)))[:40]
    for i, a in enumerate(bores):
        for b in bores[i + 1:]:
            ua, ub = _unit_vec(a.axis), _unit_vec(b.axis)
            if ua is None or ub is None or abs(_dot(ua, ub)) < 0.999:
                continue
            d = _line_dist(a, b)
            if d is None or d < 1.0:
                continue
            sep = [q - p for p, q in zip(_xyz(a.location), _xyz(b.location))]
            along = _dot(sep, ua)
            perp = [s - along * u for s, u in zip(sep, ua)]
            pnorm = math.sqrt(_dot(perp, perp))
            ax = next(("xyz"[k] for k in range(3) if pnorm > 1e-9 and abs(abs(perp[k]) - pnorm) < 1e-6), None)
            out.append(_Draft(a, "position", f"{a.id}-{b.id} centre distance {d:.2f}", round(d, 4),
                              feature_ids=[a.id, b.id], optional="distance",
                              measure={"quantity": "location", "what": "distance", "from_ref": a.id,
                                       "direction": ax or "radial"}))
    return out


GDT_WORDS = ("flatness", "flat", "perpendicularity", "perpendicular", "parallelism", "parallel", "runout",
             "concentricity", "coaxiality", "cylindricity", "roundness", "circularity", "straightness", "profile",
             "position", "symmetry", "squareness")

_FAMILY = (
    (("thread",), {"thread"}),
    (("weld", "fillet", "throat"), {"weld"}),
    (("above", "below", "offset", "location", "located"), {"location"}),
    (("pcd", "bolt circle", "pitch circle"), {"pcd"}),
    # a pattern's pitch ("Fin pitch": the slots between the fins are cut on it): the
    # pattern's own pitch row carries it, never a second row on the same value
    (("pitch",), {"distance"}),
    (("distance", "centre", "center", "spacing", "pattern"), {"distance"}),
    (("thickness", "floor", "wall"), {"thickness", "outside_size", "height"}),
    (("depth",), {"depth"}),
    (("dia", "diameter", "bore", "seat", "hole", "od", "id"), {"hole_diameter", "outside_diameter"}),
    (("radius",), {"radius"}),
    (("angle",), {"angle"}),
    (("width", "length", "size"), {"inside_size", "outside_size", "height"}),
)


def _weld_by_leg(r: Requirement) -> bool:
    """The print sizes a fillet weld by its leg (z6, 'leg') rather than its throat (a6)."""
    text = f"{r.feature} {r.note or ''}".lower()
    return bool(re.search(r"\bleg\b|\bz\d", text))


def _weld_hits(r: Requirement, drafts: list, taken: set[int]) -> list:
    """Every modelled weld joint of the size a weld requirement gives: its leg (z) or its
    throat (a, to 0.1 as the joint row rounds it), and the members the wording names
    (upright / gusset) when it names them."""
    leg = _weld_by_leg(r)
    out = []
    for d in drafts:
        if id(d) in taken or d.char_type != "weld" or d.feature is None or d.requirement:
            continue
        f = d.feature
        legs: list[float] = []
        for k, v in f.params.items():
            if re.fullmatch(r"leg_[xyz]", k) and v is not None and not isinstance(v, bool):
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(fv) and fv > 0:
                    legs.append(fv)
        if leg:
            if not legs:
                continue  # a leg requirement never matches a bead that carries no leg size
            size = min(legs)
        else:
            throat = _pos_p(f, "throat")
            size = round(throat, 1) if throat is not None else None
            if size is None:
                continue
        if abs(size - r.nominal) <= (SAME_MM if leg else 0.05):
            out.append(d)
    return out


def _families(label: str) -> set[str]:
    """The kind of dimension a requirement names, from its wording (most specific first)."""
    words = set(label.lower().replace("(", " ").replace(")", " ").replace("-", " ").split())
    for keys, fam in _FAMILY:
        if any(k in words or (" " in k and k in label.lower()) for k in keys):
            return fam
    return set()


def _thread_nominal(label: str) -> float | None:
    m = re.search(r"\bM(\d+(?:\.\d+)?)", label)
    return float(m.group(1)) if m else None


_POS_WORDS = re.compile(r"\b(thread|front|rear|first|second|left|right|upper|lower|top|bottom|back)\b")
_THREAD_DES = re.compile(r"\bM(\d+(?:\.\d+)?)\s*[xX]\s*(\d+(?:\.\d+)?)(?:-(\w+))?")


def _thread_text(r: Requirement, internal: bool) -> str:
    """'thread M8x1.25-6H' (+ ' depth 4.5' for a stated full-thread depth): the
    designation and class the drawing calls out; the gauge is the tolerance."""
    m = _THREAD_DES.search(r.feature + " " + (r.note or ""))
    if m is None:
        return "thread"
    t = f"thread M{float(m.group(1)):g}x{float(m.group(2)):g}-{m.group(3) or ('6H' if internal else '6g')}"
    dm = re.search(r"(?:full thread|thread depth)\s*([\d.]+)", r.note or "", re.I)
    return t + (f" depth {float(dm.group(1)):g}" if dm else "")


def _main_axis_pos(geo: PartGeometry | None, f: Feature | None) -> tuple[float, float, float] | None:
    """(position, lo, hi) of a feature along the part's longest axis."""
    if geo is None or f is None or f.location is None:
        return None
    s = geo.bbox.size
    i = max(range(3), key=lambda k: s[k])
    return (_xyz(f.location)[i], _xyz(geo.bbox.min)[i], _xyz(geo.bbox.max)[i])


def _pick_by_position(label: str, ds: list[_Draft], geo: PartGeometry | None) -> _Draft:
    """Equal candidates told apart by the requirement's position words: a thread is at
    an end of the part, front / first / left / lower / bottom the lowest along the main
    axis, rear / back / second / right / upper / top the highest."""
    n = label.lower()
    pos = [(d, _main_axis_pos(geo, d.feature)) for d in ds]
    pos = [(d, q) for d, q in pos if q is not None]
    if not pos:
        return ds[0]
    if "thread" in n:
        return min(pos, key=lambda x: min(x[1][0] - x[1][1], x[1][2] - x[1][0]))[0]
    if re.search(r"\b(front|first|left|lower|bottom)\b", n):
        return min(pos, key=lambda x: x[1][0])[0]
    if re.search(r"\b(rear|back|second|right|upper|top)\b", n):
        return max(pos, key=lambda x: x[1][0])[0]
    return ds[0]


def _req_critical(r: Requirement) -> bool | None:
    if r.critical:
        return True
    return False if "critical" in getattr(r, "model_fields_set", set()) else None


def _apply_requirements(reqs: list[Requirement], drafts: list[_Draft], cands: list[_Draft],
                        geo: PartGeometry | None = None) -> list[_Draft]:
    """Each print requirement claims the one characteristic it constrains (same value,
    same kind of dimension) and sets its limits and critical flag; a candidate it claims
    joins the plan; a requirement that matches no model dimension becomes its own
    characteristic, flagged. Threads go first (a thread is a diameter too), then the
    requirements with position words, so a plain one does not take their match."""
    extra: list[_Draft] = []
    taken: set[int] = set()
    reqs = sorted(reqs, key=lambda r: -1 if "thread" in _families(r.feature)
                  else 0 if _POS_WORDS.search(r.feature.lower()) else 1)
    for r in reqs:
        words = set(re.split(r"[^a-z]+", r.feature.lower()))
        tol = Tolerance(plus=abs(r.plus), minus=abs(r.minus), source=r.source)
        tag = r.feature + (f" {r.note}" if r.note else "")
        req_crit = _req_critical(r)
        if words & set(GDT_WORDS):  # a geometric tolerance: its own characteristic, the zone is the limit
            zone = abs(r.plus) + abs(r.minus) if r.nominal == 0 else abs(r.nominal) or abs(r.plus) + abs(r.minus)
            extra.append(_Draft(None, "profile", f"{tag} {zone:g}", 0.0, tol=Tolerance(plus=zone, minus=0.0,
                                                                                     source=r.source),
                                requirement=r.feature, critical=req_crit,
                                reasons=[f"print calls for '{tag}': pick the feature (and datum) it applies to"]))
            continue
        fam = _families(r.feature)
        if "thread" in fam:
            m = _thread_nominal(r.feature) or r.nominal
            hit = next((d for d in drafts if d.feature is not None and id(d) not in taken and not d.requirement
                        and d.char_type in ("hole_diameter", "thread") and d.feature.kind in HOLE_KINDS
                        and (abs((d.feature.params.get("tap_drill_for_M") or 0) - m) < 1e-6
                             or abs((d.feature.params.get("thread_nominal") or 0) - m) < 1e-6)), None)
            if hit is not None:
                # a split pattern (two bolt circles of one "10X") is one requirement on every circle
                same = [hit] + ([d for d in drafts if d is not hit and hit.group and d.group == hit.group
                                 and id(d) not in taken and not d.requirement and d.char_type == hit.char_type
                                 and d.feature is not None and d.feature.kind == hit.feature.kind
                                 and (abs((d.feature.params.get("tap_drill_for_M") or 0) - m) < 1e-6
                                      or abs((d.feature.params.get("thread_nominal") or 0) - m) < 1e-6)]
                                if hit.group else [])
                for h in same:
                    taken.add(id(h))
                    h.char_type, h.nominal, h.unit = "thread", m, "mm"
                    h.tol = Tolerance(plus=0.0, minus=0.0, source=r.source)
                    h.default_kind, h.requirement, h.critical = "none", r.feature, req_crit
                    h.description = h.description.split(" hole dia")[0] + " " + _thread_text(r, True)
                continue
            # an external thread: the turned diameter at the thread size nearest an end
            turned = [d for d in drafts if d.feature is not None and id(d) not in taken and not d.requirement
                      and d.primary and d.feature.kind == K.turned_diameter
                      and abs((d.feature.params.get("diameter") or 0) - m) < 0.01]
            if turned:
                hit = _pick_by_position(r.feature, turned, geo)
                taken.add(id(hit))
                hit.char_type, hit.nominal, hit.unit = "thread", m, "mm"
                hit.tol = Tolerance(plus=0.0, minus=0.0, source=r.source)
                hit.default_kind, hit.requirement, hit.critical = "none", r.feature, req_crit
                hit.description = f"{hit.feature.id} " + _thread_text(r, False)
                continue
            extra.append(_Draft(None, "thread", f"{tag}", m, tol=Tolerance(plus=0.0, minus=0.0, source=r.source),
                                default_kind="none", requirement=r.feature, critical=req_crit,
                                reasons=["thread callout not located on a model hole; locate it on the drawing"]))
            continue
        if "weld" in fam:
            hits = _weld_hits(r, drafts, taken)
            if hits:
                leg = _weld_by_leg(r)
                for d in hits:
                    taken.add(id(d))
                    if leg:  # the print sizes the leg (z): the row's nominal and limits are the leg's
                        d.nominal = r.nominal
                        if "fillet weld a" in d.description and " (leg " in d.description:
                            pre, rest = d.description.split("fillet weld a", 1)
                            a_txt, rest = rest.split(" (leg ", 1)
                            d.description = f"{pre}fillet weld z{r.nominal:g} (a{a_txt}){rest.split(')', 1)[1]}"
                    d.tol, d.requirement, d.critical = tol, r.feature, _req_critical(r)
                    d.description += f" [{tag}]"
                    d.reasons = [x for x in d.reasons if not x.startswith("weld size and length from the bead")]
                continue
        if fam & {"thickness"} and words & {"pocket", "pockets", "floor"}:
            hits = [d for d in cands if id(d) not in taken and d.optional == "thickness" and d.nominal is not None
                    and abs(d.nominal - r.nominal) <= SAME_MM]
            if len(hits) > 1:  # every pocket the print's floor thickness sizes, not the first one
                for d in hits:
                    taken.add(id(d))
                    d.tol, d.requirement, d.critical, d.optional = tol, r.feature, req_crit, None
                    d.description += f" [{tag}]"
                    extra.append(d)
                unbacked = [d.feature.id for d in cands if d.optional == "thickness" and d.feature is not None
                            and d not in hits and "floor_thickness" not in d.feature.params]
                if unbacked:
                    hits[0].reasons.append(f"pocket(s) {', '.join(unbacked)} have no plane face behind the floor: "
                                           "floor thickness not checked there; confirm")
                continue
        best, best_score, ties = None, -1, []
        if "weld" not in fam:
            for pool, bonus in ((drafts, 1), (cands, 0)):
                for d in pool:
                    if id(d) in taken or d.nominal is None or d.unit != r.unit or d.requirement:
                        continue
                    v = d.nominal
                    if not (abs(v - r.nominal) <= SAME_MM
                            or (d.char_type == "radius" and abs(2 * v - r.nominal) <= SAME_MM)):
                        continue
                    kind = d.match_kind or d.optional or d.char_type
                    if not fam or kind not in fam:
                        continue  # never claim a dimension of another kind on a value coincidence
                    score = 2 + bonus
                    if score > best_score:
                        best, best_score, ties = d, score, [d]
                    elif score == best_score:
                        ties.append(d)
        if best is not None and len(ties) > 1:
            best = _pick_by_position(r.feature, ties, geo)
        if best is not None:
            taken.add(id(best))
            best.tol, best.requirement, best.critical = tol, r.feature, req_crit
            best.description += f" [{tag}]"
            if best.optional:
                best.optional = None
                extra.append(best)
        else:
            why = [f"print requirement '{tag}' {r.nominal:g} matches no dimension of the model: pick the feature "
                   "it applies to"]
            desc = f"{tag} {r.nominal:g}"
            if "weld" in fam:
                welds = sorted({round(d.nominal, 1) for d in drafts if d.char_type == "weld" and d.nominal})
                leg = _weld_by_leg(r)
                throat_specified = bool(re.search(r"\bthroat\b|\ba\d", f"{r.feature} {r.note or ''}".lower()))
                if welds:
                    # a weld size the model's beads do not show (a leg read as a throat, or the other way)
                    why.append(f"the model's fillet weld beads are a{' / a'.join(f'{w:g}' for w in welds)} "
                               f"(throat); the print says {r.nominal:g}: confirm throat (a) or leg (z)")
                elif not leg and not throat_specified:
                    why.append("weld callout does not state throat (a) or leg (z); confirm measurement basis")
                if leg and r.nominal > 0:
                    throat_eq = round(r.nominal / math.sqrt(2.0), 4)
                    desc = f"{tag} (leg z{r.nominal:g}, throat ~a{throat_eq:g}) {r.nominal:g}"
                elif throat_specified and r.nominal > 0:
                    desc = f"{tag} (throat a{r.nominal:g}) {r.nominal:g}"
            extra.append(_Draft(None, "weld" if "weld" in fam else "outside_size" if r.unit == "mm" else "angle",
                                desc, r.nominal, unit=r.unit, tol=tol, requirement=r.feature,
                                critical=_req_critical(r), reasons=why))
    return extra


# ---------------------------------------------------------------- grouping

def _tol_key(f: Feature):
    t = f.tolerance
    return None if t is None else (round(t.plus, 4), round(t.minus, 4), t.source)


def _pattern_key(f: Feature, is_sheet_metal: bool = False):
    """Features that are the same dimension: same kind, size, axis direction, tolerance.
    On sheet metal, holes on parallel bent flanges (different coordinate along the axis)
    are separate flange patterns, never merged across air."""
    if f.kind not in HOLE_KINDS | {K.pocket, K.slot, K.step} and f.kind != K.chamfer:
        return None
    ai = _axis_index(f)
    sign = None
    if ai is not None and f.axis is not None:
        sign = (ai, _xyz(f.axis)[ai] > 0) if f.kind != K.through_hole else (ai,)
        if is_sheet_metal and f.location is not None:
            sign = (*sign, round(_xyz(f.location)[ai], 1))
    keys = ("diameter", "depth", "height", "pitch", "thread_nominal", "cbore_diameter", "cbore_depth", "length",
            "width", "angle", "through")
    sizes = tuple(round(float(f.params.get(k) or 0.0), 2) for k in keys)
    return (f.kind.value, sign, sizes, _tol_key(f))


def _line_dist(f: Feature, g: Feature) -> float | None:
    """Distance from g's location to f's axis line."""
    if f.axis is None or f.location is None or g.location is None:
        return None
    a = _xyz(f.axis)
    n = math.sqrt(sum(x * x for x in a)) or 1.0
    a = tuple(x / n for x in a)
    d = [gx - fx for gx, fx in zip(_xyz(g.location), _xyz(f.location))]
    t = sum(x * y for x, y in zip(d, a))
    return math.sqrt(max(sum(x * x for x in d) - t * t, 0.0))


def _countersinks(geo: PartGeometry) -> set[str]:
    """Conical chamfers coaxial with a hole on a prismatic part: functional countersinks."""
    if geo.is_rotational:
        return set()
    holes = [f for f in geo.features if f.kind in HOLE_KINDS]
    out = set()
    for f in geo.features:
        if f.kind != K.chamfer or not _pos_p(f, "diameter") or f.axis is None:
            continue
        if f.params.get("concave") == 0.0:
            continue  # an outside edge chamfer round a hole, not a countersink
        hole_dias = [(_pos_p(h, "diameter") or 0.0) for h in holes if (dd := _line_dist(h, f)) is not None and dd < 0.05]
        if any(0 < hd < (_pos_p(f, "diameter") or 0.0) for hd in hole_dias):
            out.add(f.id)
    return out


def _feature_units(geo: PartGeometry) -> tuple[list[list[Feature]], dict[K, list[Feature]]]:
    """Groups of features ballooned together (patterns, in first-feature order), and the
    untoleranced edge breaks left to the general note."""
    csk = _countersinks(geo)
    units: list[list[Feature]] = []
    by_key: dict[object, list[Feature]] = {}
    general: dict[K, list[Feature]] = {}
    for f in geo.features:
        if f.kind in EDGE_BREAKS and f.id not in csk and f.tolerance is None:
            general.setdefault(f.kind, []).append(f)
            continue
        key = _pattern_key(f, geo.is_sheet_metal)
        if key is not None:
            key = (key, f.id in csk)
            if key in by_key:
                by_key[key].append(f)
                continue
            by_key[key] = grp = [f]
            units.append(grp)
        else:
            units.append([f])
    return units, general


def _bolt_circles(fs: list[Feature], geo: PartGeometry):
    """Same-size holes that fit no single pattern but are a bolt circle round each of
    several bores (_split_on_bores), else None."""
    f0 = fs[0]
    ai = _axis_index(f0)
    if len(fs) < 6 or f0.kind not in HOLE_KINDS or ai is None or any(f.location is None for f in fs):
        return None
    plane = [i for i in range(3) if i != ai]
    pts = [tuple(_xyz(f.location)[i] for i in plane) for f in fs]
    grid, circ = _pattern_fit(pts)  # type: ignore[arg-type]
    if grid is not None or circ is not None or (len(fs) >= 7 and _hex(pts) is not None):  # type: ignore[arg-type]
        return None
    return _split_on_bores(fs, geo, ai)


def _overhang(f: Feature, geo: PartGeometry) -> bool:
    """A step under a plate that runs from a body face out to the part's envelope end (the
    motor plate beyond the clamp block): its width is the overall less the body size,
    both already rows, and its floor's own edge is only a fillet's tangent line, which no
    gauge can find. Its width gets no row of its own."""
    wa = _axis_from_param(f.params.get("width_axis"))
    lo, hi = f.params.get("wall_lo"), f.params.get("wall_hi")
    prof = next((g for g in geo.features if g.kind == K.outer_profile), None)
    if wa is None or lo is None or hi is None or prof is None:
        return False
    if f.axis is None or f.axis.z > -0.5:
        # under a plate: the step is reached from below. Steps cut from above (the fins of
        # the published heatsink, whose widths are their own rows) are not overhangs
        return False
    n = "xyz"[wa]
    blo, bhi = _xyz(geo.bbox.min)[wa], _xyz(geo.bbox.max)[wa]
    a, b = prof.params.get(f"flat_min{n}"), prof.params.get(f"flat_max{n}")
    at_body = any(x is not None and (abs(lo - x) < SAME_MM or abs(hi - x) < SAME_MM) for x in (a, b))
    at_end = abs(lo - blo) < SAME_MM or abs(hi - bhi) < SAME_MM
    body = a is not None and b is not None and (abs(a - blo) > SAME_MM or abs(b - bhi) > SAME_MM)
    return at_body and at_end and body


def _hub_rings(fs: list[Feature], geo: PartGeometry) -> list[list[Feature]] | None:
    """The circles of same-size holes round one bore (_rings_on_hub) when they fit no
    single pattern, as feature groups; None otherwise."""
    f0 = fs[0]
    ai = _axis_index(f0)
    if len(fs) < 4 or f0.kind not in HOLE_KINDS or ai is None or any(f.location is None for f in fs):
        return None
    plane = [i for i in range(3) if i != ai]
    pts = [tuple(_xyz(f.location)[i] for i in plane) for f in fs]
    grid, circ = _pattern_fit(pts)  # type: ignore[arg-type]
    if grid is not None or circ is not None:
        return None
    hit = _rings_on_hub(fs, geo, ai)
    return [g for _pcd, _a, _n, g in hit[1]] if hit else None


def _unit_drafts(fs: list[Feature], geo: PartGeometry, csk: set[str], drf: _DRF, around: str | None = None) -> list[_Draft]:
    f0 = fs[0]
    n = len(fs)
    prefix = f"{n}X " if n > 1 else ""
    ids = [f.id for f in fs]
    head = f"{f0.id}{'..' + fs[-1].id if n > 1 else ''}"
    split = _bolt_circles(fs, geo) if (f0.id not in csk and around is None) else None
    if split:
        # cap screws round two bearing bores: each bolt circle is its own pattern, its size,
        # thread and depth rows beside its own position (one balloon group per circle); the
        # rows remember the one feature group they came from, so a print requirement on
        # "10X" claims every circle
        grouped: list[_Draft] = []
        for bore, g in split:
            for d in _unit_drafts(g, geo, csk, drf, around=bore.id):
                d.group = head
                grouped.append(d)
        return grouped
    out: list[_Draft] = []
    rings = _hub_rings(fs, geo) if (f0.id not in csk and around is None) else None
    if rings:
        # a motor pattern (2X on PCD 16, 2X on PCD 19 round one bore): each circle's
        # callout states its own hole size, so each circle has its own size rows; the
        # circles are still placed together (PCD and angle rows of the whole pattern)
        for g in rings:
            gh = f"{g[0].id}{'..' + g[-1].id if len(g) > 1 else ''}"
            for d in _size_drafts(f0, geo):
                d.description = f"{gh} {len(g)}X {d.description}"
                d.feature_ids = [f.id for f in g]
                d.count = len(g)
                d.group = head
                out.append(d)
        sizes = []
    else:
        sizes = _countersink_drafts(f0) if f0.id in csk else _size_drafts(f0, geo)
    for d in sizes:
        d.description = f"{head} {prefix}{d.description}"
        d.feature_ids = ids
        d.count = n if n > 1 else None
        out.append(d)
    around_sfx = f" around {around}" if around else ""
    if f0.kind == K.pocket and _flag(f0, "irregular"):
        out += _outline_profile(fs, f"{head} {prefix}{_label(f0)}{around_sfx}", drf)
    elif f0.kind in HOLE_KINDS | {K.pocket, K.slot} and f0.id not in csk:
        out += _position_drafts(fs, geo, f"{head} {prefix}{_label(f0)}{around_sfx}", drf)
    elif f0.kind == K.step and _flag(f0, "flat") and geo.is_rotational and f0.location is not None:
        # wrench flats: where they start along the shaft (from its end)
        i = _turn_axis(geo)
        lo = _xyz(geo.bbox.min)[i]
        start = _snap(_xyz(f0.location)[i] - (_pos_p(f0, "length") or 0) / 2 - lo)
        out.append(_Draft(f0, "position", f"{head} flat position {'XYZ'[i]} {start:.2f} from the left end face{around_sfx}",
                          round(start, 4), feature_ids=ids, match_kind="location",
                          measure={"quantity": "location", "what": "offset", "from_face": "-" + "xyz"[i],
                                   "direction": "xyz"[i]}))
    elif around is not None:
        log.debug("_unit_drafts around=%s ignored for feature kind %s (csk=%s)", around, f0.kind.value, f0.id in csk)
    return out


def _turn_axis(geo: PartGeometry) -> int:
    t = next((g for g in geo.features if g.kind == K.turned_diameter and g.axis is not None), None)
    if t is not None:
        a = _xyz(t.axis)
        return max(range(3), key=lambda k: abs(a[k]))
    s = geo.bbox.size
    return max(range(3), key=lambda k: s[k])


def _outline_profile(fs: list[Feature], name: str, drf: _DRF) -> list[_Draft]:
    """An irregular pocket (sides at odd angles): its outline is a profile of a surface
    to the CAD model from the DRF. That one frame sizes and locates it: no envelope
    sizes, no centroid location (neither is a design value)."""
    f0 = fs[0]
    if any(f.location is None for f in fs):
        return []
    dist = max(math.dist(_xyz(f.location), drf.origin) for f in fs)
    zone = round(2 * tolerances.linear(dist), 4)
    refs = list(drf.letters) if _drf_final(drf) else []
    frame = f" | {' | '.join(refs)}" if refs else ""
    # the true profile's basic dimensions run from the datums the print names for them
    # ("profile per model, basic from datums A and D"), else from the frame's first axis
    # datum square to the pocket floor: never from a body face the frame does not cite
    ai = _axis_index(f0)
    axes = [d.letter for d in drf.datums if d.letter in refs and d.kind == "axis" and d.direction is not None
            and ai is not None and abs(abs(_xyz(d.direction)[ai]) - 1.0) < 1e-6]
    named = [x for x in drf.profile_from if x in axes]
    hint = {"from_ref": (named or axes)[0]} if refs and (named or axes) else {}
    if hint and hint["from_ref"] != refs[0]:
        # the datum the basics run from is the frame's secondary (|A|D|B|, as the pilot
        # pattern on the same seat reads): the origin of the true profile is on it
        refs = [refs[0], hint["from_ref"]] + [x for x in refs[1:] if x != hint["from_ref"]]
    refs = refs[:3]  # primary, secondary, tertiary (TOL-17)
    frame = f" | {' | '.join(refs)}" if refs else ""
    d = _Draft(f0, "profile", f"{name} outline profile {zone:g}{frame} (to the model)", 0.0,
               default_kind="zone", feature_ids=[f.id for f in fs], datum_refs=refs, ref_size=dist,
               count=len(fs) if len(fs) > 1 else None, measure=hint,
               reasons=[] if refs else [
                   f"{name.split(' ')[0]} outline has angled sides: it is checked as a profile to the CAD model, "
                   "which needs datums on the print to place it; name the datums (or accept a form-only check)"])
    return [d]


def _general_note_drafts(general: dict[K, list[Feature]]) -> list[_Draft]:
    """One row per edge-break size: "4X chamfers ... 1" and "1X chamfer ... 2.5" are
    different callouts (a typ value covers only the edges that size)."""
    out = []
    for kind in EDGE_BREAKS:
        fs = general.get(kind, [])
        if not fs:
            continue
        by_size: dict[float | None, list[Feature]] = {}
        for f in fs:
            sz = _pos_p(f, "size", "width") if kind == K.chamfer else _pos_p(f, "radius")
            by_size.setdefault(round(sz, 2) if sz else None, []).append(f)
        for nominal in sorted(by_size, key=lambda v: (v is None, -len(by_size[v]), v or 0.0)):
            grp = by_size[nominal]
            n = len(grp)
            what = ("chamfers" if n > 1 else "chamfer") if kind == K.chamfer else                 ("fillets / radii" if n > 1 else "fillet / radius")
            d = _Draft(grp[0], "chamfer" if kind == K.chamfer else "radius",
                       f"{n}X {what} untoleranced, per general note" + (f" ({nominal:g})" if nominal else ""),
                       nominal if nominal else 0.0, primary=False, default_kind="edge",
                       feature_ids=[f.id for f in grp], count=n)
            if not nominal:
                d.reasons.append("edge-break size not read from the geometry; the general note governs")
            out.append(d)
    return out


# ---------------------------------------------------------------- PMI

_PMI_TYPE = {
    "Size_Diameter": "hole_diameter", "Size_Radius": "radius", "Size_CurveLength": "outside_size",
    "Size_Thickness": "outside_size", "Size_Angular": "angle", "Location_Angular": "angle",
}

_GDT_TYPE_MAP = (
    ("total_runout", "total_runout"),
    ("circular_runout", "runout"),
    ("runout", "runout"),
    ("perpendicularity", "perpendicularity"),
    ("squareness", "perpendicularity"),
    ("parallelism", "parallelism"),
    ("angularity", "angularity"),
    ("flatness", "flatness"),
    ("straightness", "straightness"),
    ("cylindricity", "cylindricity"),
    ("circularity", "circularity"),
    ("roundness", "circularity"),
    ("true_position", "position"),
    ("position", "position"),
    ("concentricity", "concentricity"),
    ("coaxiality", "coaxiality"),
    ("symmetry", "symmetry"),
    ("surface_profile", "profile"),
    ("line_profile", "profile"),
    ("profile", "profile"),
)
_GDT_CHAR_TYPES = frozenset(v for _, v in _GDT_TYPE_MAP)


def _gdt_char_type(raw_type: str | None) -> str:
    if not raw_type:
        return "profile"
    norm = re.sub(r"([a-z])([A-Z])", r"\1_\2", raw_type)
    norm = re.sub(r"[^a-z]+", "_", norm.lower()).strip("_")
    for key, mapped in _GDT_TYPE_MAP:
        if norm == key or key in norm:
            return mapped
    return "profile"


def _pmi_drafts(geo: PartGeometry) -> list[_Draft]:
    by_id = {f.id: f for f in geo.features}
    out: list[_Draft] = []
    for a in geo.pmi:
        feat = next((by_id[i] for i in a.feature_ids if i in by_id), None)
        if a.kind == "dimension":
            if a.value is None or a.value <= 0:
                continue
            ct = "angle" if a.unit == "deg" else _PMI_TYPE.get(a.type, "position" if a.type.startswith("Location")
                                                              else "outside_size")
            if ct == "hole_diameter" and feat is not None and feat.kind not in HOLE_KINDS:
                ct = "outside_diameter"
            label = a.name or a.type.replace("_", " ")
            desc = f"PMI {label} {a.value:g}{' deg' if a.unit == 'deg' else ''}"
            reasons = []
            if a.plus is not None or a.minus is not None:
                tol = Tolerance(plus=abs(a.plus or 0.0), minus=abs(a.minus or 0.0), source="pmi")
            else:
                tol = None
                reasons.append("PMI dimension carries no tolerance; general tolerance applies")
            out.append(_Draft(feat, ct, desc, a.value, unit=a.unit, primary=False, tol=tol,
                              default_kind="angle" if a.unit == "deg" else "linear",
                              feature_ids=list(a.feature_ids), reasons=reasons))
        elif a.kind == "geometric_tolerance":
            ct = _gdt_char_type(a.type)
            zone_kind = "diameter" if a.zone == "diameter" else None
            refs = list(a.datums)
            if a.value is None or a.value <= 0:
                out.append(_Draft(feat, ct, f"PMI {a.type or 'geometric tolerance'} (no zone value)", 0.0,
                                  default_kind="zone", zone=zone_kind, datum_refs=refs,
                                  feature_ids=list(a.feature_ids),
                                  reasons=["geometric tolerance without a zone value; enter it"]))
                continue
            zone = "dia " if zone_kind else ""
            ref = f" | {' | '.join(refs)}" if refs else ""
            out.append(_Draft(feat, ct, f"PMI {a.type or 'geometric tolerance'} {zone}{a.value:g}{ref}", 0.0,
                              default_kind="zone", zone=zone_kind, datum_refs=refs,
                              tol=Tolerance(plus=a.value, minus=0.0, source="pmi"), feature_ids=list(a.feature_ids)))
    return out


def _covered_by_pmi(dr: _Draft, pmi: list[_Draft]) -> bool:
    """A derived characteristic the model's PMI already states (same feature, same value)."""
    if dr.nominal is None:
        return False
    for p in pmi:
        if p.nominal is None or p.unit != dr.unit or not set(p.fids()) & set(dr.fids()):
            continue
        if abs(p.nominal - dr.nominal) <= SAME_MM or (p.char_type == "radius" and abs(2 * p.nominal - dr.nominal) <= SAME_MM):
            return True
    return False


# ---------------------------------------------------------------- overall

def _turning_axis(geo: PartGeometry) -> int:
    s = geo.bbox.size
    for f in geo.features:
        if f.kind == K.turned_diameter and (i := _axis_index(f)) is not None:
            return i
    rad = [i for i in range(3) for j in range(3) if i != j and abs(s[i] - s[j]) < 0.01]
    if len(rad) == 2:  # two equal extents are the diameter; the third is the axis
        return next(i for i in range(3) if i not in rad)
    return max(range(3), key=lambda k: s[k])


def _overall(geo: PartGeometry, part: PartInput | None = None, routing: Routing | None = None) -> list[_Draft]:
    s = geo.bbox.size
    if geo.is_rotational:
        i = _turning_axis(geo)
        dia = max(s[k] for k in range(3) if k != i)
        return [_Draft(None, "outside_size", f"Overall length {s[i]:.2f}", s[i],
                       measure={"quantity": "size", "what": "overall", "direction": "xyz"[i]}),
                _Draft(None, "outside_diameter", f"Overall dia {dia:.2f}", dia,
                       measure={"quantity": "size", "what": "diameter", "direction": "radial"})]
    out = [_Draft(None, "outside_size", f"Overall size {n} {v:.2f}", v,
                  measure={"quantity": "size", "what": "overall", "direction": n.lower()}) for n, v in zip("XYZ", s)]
    is_printed = (
        (routing is not None and (routing.family == "printed" or routing.print_spec is not None))
        or (part is not None and (part.process_family == "printed" or part.print_spec is not None))
    )
    if geo.is_sheet_metal and geo.sheet_thickness_mm and not is_printed:
        out.append(_Draft(None, "outside_size", f"Sheet thickness {geo.sheet_thickness_mm:g}",
                          geo.sheet_thickness_mm, measure={"quantity": "size", "what": "thickness"}))
    # a body with lugs standing out: the body between its own flat sides is a size of its own
    prof = next((f for f in geo.features if f.kind == K.outer_profile), None)
    if prof is not None and geo.bodies <= 1:
        lo, hi = _xyz(geo.bbox.min), _xyz(geo.bbox.max)
        for k, n in enumerate("xyz"):
            a, b = prof.params.get(f"flat_min{n}"), prof.params.get(f"flat_max{n}")
            if a is None or b is None or b - a <= SAME_MM:
                continue
            if abs(a - lo[k]) > SAME_MM or abs(b - hi[k]) > SAME_MM:
                if prof.params.get(f"flat_min{n}_inner") or prof.params.get(f"flat_max{n}_inner"):
                    # one of the two faces looks into the part (a cavity's end wall): the span
                    # is that wall's thickness, from the cavity wall to the body's end face
                    out.append(_Draft(None, "outside_size", f"End wall thickness {n.upper()} {b - a:.2f} "
                                      "(cavity end wall to body end face)", b - a,
                                      measure={"quantity": "size", "what": "thickness", "direction": n}))
                    continue
                out.append(_Draft(None, "outside_size", f"Body size {n.upper()} {b - a:.2f} (between body faces)",
                                  b - a, measure={"quantity": "size", "what": "body", "direction": n}))
    return out


def _making_ops(routing: Routing) -> tuple[dict[str, int], int | None]:
    """feature id -> seq of the first op that lists it (the op that makes it; inspection
    ops list features again later). Also the last op that makes something new."""
    first: dict[str, int] = {}
    last_new = None
    for op in sorted(routing.operations, key=lambda o: o.seq):
        new = [fid for fid in op.feature_ids if fid not in first]
        for fid in new:
            first[fid] = op.seq
        if new:
            last_new = op.seq
    return first, last_new


_ORIENT_RE = re.compile(r"(perpendicular|parallel|square)\w*\s+to\s+(?:the\s+)?(.+?)\s+within\s+(\d+(?:\.\d+)?)",
                        re.I)
_GENERIC = {"bore", "axis", "face", "hole", "dia", "diameter", "the", "datum", "surface", "seat"}


def requirements_from_meta(entries: list[dict] | None, reasons: list[str] | None = None) -> list[Requirement]:
    """meta.json "tolerances" entries -> Requirements (source "engineer")."""
    out = []
    for idx, t in enumerate(entries or []):
        if not isinstance(t, dict) or not isinstance(t.get("feature"), str) or not t["feature"].strip():
            msg = f"ignored meta tolerance entry #{idx + 1}: missing feature name"
            log.warning(msg)
            if reasons is not None:
                reasons.append(msg)
            continue
        raw_nom = t.get("nominal")
        if raw_nom is None or isinstance(raw_nom, bool):
            msg = f"ignored meta tolerance '{t['feature']}': missing nominal value"
            log.warning(msg)
            if reasons is not None:
                reasons.append(msg)
            continue
        try:
            nom = float(raw_nom)
            raw_plus = t.get("plus")
            raw_minus = t.get("minus")
            if isinstance(raw_plus, bool) or isinstance(raw_minus, bool):
                raise TypeError("boolean tolerance limit")
            plus = abs(float(raw_plus)) if raw_plus is not None else 0.0
            minus = abs(float(raw_minus)) if raw_minus is not None else 0.0
        except (TypeError, ValueError) as exc:
            msg = f"ignored meta tolerance '{t['feature']}': invalid numeric field ({exc})"
            log.warning(msg)
            if reasons is not None:
                reasons.append(msg)
            continue
        if not (math.isfinite(nom) and math.isfinite(plus) and math.isfinite(minus)):
            msg = f"ignored meta tolerance '{t['feature']}': non-finite numeric field"
            log.warning(msg)
            if reasons is not None:
                reasons.append(msg)
            continue
        kw: dict = {
            "feature": t["feature"],
            "nominal": nom,
            "plus": plus,
            "minus": minus,
            "unit": "deg" if t.get("unit") == "deg" else "mm",
            "note": t.get("note"),
            "source": "engineer",
        }
        if "critical" in t and t["critical"] is not None:
            kw["critical"] = bool(t["critical"])
        out.append(Requirement(**kw))
    return out


def _note_orientations(part: PartInput, drafts: list[_Draft], drf: _DRF) -> list[_Draft]:
    """A print note such as "Motor seat perpendicular to tube axis within 0.1" is an
    orientation tolerance: its own characteristic, referenced to a datum on the feature
    the note names. That feature is found through the requirement that claimed it (the
    note's "tube" matches "Arm tube bore dia"); it becomes the next datum letter. With no
    such feature the row is drafted without a datum and flagged."""
    out: list[_Draft] = []
    used_letters = set(drf.letters)
    pending_datums: list[Datum] = []
    for note in part.notes:
        m = _ORIENT_RE.search(note)
        if not m:
            continue
        kind, target, zone = m.group(1).lower(), m.group(2), float(m.group(3))
        subject = note[:m.start()].strip() or "feature"
        words = {w for w in re.split(r"[^a-z]+", target.lower()) if len(w) >= 3} - _GENERIC
        hit = next((d for d in drafts if d.feature is not None and d.requirement and d.feature.kind in HOLE_KINDS
                    and words & set(re.split(r"[^a-z]+", d.requirement.lower()))), None)
        name = {"perpendicular": "perpendicularity", "parallel": "parallelism", "square": "perpendicularity"}[kind]
        d = _Draft(None, "profile", f"{subject} {name} {zone:g}", 0.0,
                   tol=Tolerance(plus=zone, minus=0.0, source="drawing"), requirement=note,
                   reasons=[f"print note '{note}': drafted as a {name} frame; confirm the feature and datum"])
        if hit is not None:
            f = hit.feature
            have = next((x for x in drf.datums + pending_datums if x.feature_id == f.id), None)
            if have is None:
                letter = next((c for c in "ABCDEFGHJKLMNPRSTUVWXYZ" if c not in used_letters), None)
                if letter is None:
                    d.reasons.append("datum letters exhausted: cannot allocate datum for orientation note")
                    out.append(d)
                    continue
                used_letters.add(letter)
                have = Datum(letter=letter, kind="axis", feature_id=f.id, origin=f.location, direction=f.axis,
                             note=f"{hit.requirement} (datum for: {note})")
                pending_datums.append(have)
            d.datum_refs = [have.letter]
            d.description += f" to datum {have.letter} ({target})"
        else:
            d.reasons.append(f"no feature found for the datum '{target}'; add the datum on the drawing")
        out.append(d)
    for dat in pending_datums:
        drf.datums.append(dat)
        drf.letters.append(dat.letter)
        if dat.feature_id:
            drf.feature_of[dat.letter] = dat.feature_id
    return out


#: the plate between the two beads of a both-sides fillet joint is no thicker than this
JOINT_PLATE_MM = 30.0


_FLANGE_DATUM = re.compile(r"\bdatum\s+([A-Z])\s*(?:=|is)\s*[^.;]*\bflange\b", re.I)


def _flange_rows(geo: PartGeometry, drf: _DRF, part: PartInput) -> list[_Draft]:
    """A flange face the print names as a datum ("Datum A = split flange face"): the
    flange's thickness under it, measured from that datum (the clearance holes go
    through it; the drawing has no other value for it)."""
    out: list[_Draft] = []
    if geo.is_rotational:
        return out  # a turned flange's thickness is its own turned length row
    feats = {f.id: f for f in geo.features}
    for note in part.notes:
        m = _FLANGE_DATUM.search(note)
        if m is None or m.group(1).upper() not in drf.feature_of:
            continue
        letter = m.group(1).upper()
        f = feats.get(drf.feature_of[letter])
        t = f.params.get("rim_thickness") if f is not None and f.kind == K.planar_face else None
        ai = _axis_index(f) if f is not None else None
        if not t or ai is None:
            continue
        t = _snap(t)
        out.append(_Draft(f, "outside_size", f"{f.id} flange thickness {t:g} from datum {letter}", t,
                          feature_ids=[f.id],
                          measure={"quantity": "size", "what": "thickness", "from_ref": letter,
                                   "direction": "xyz"[ai]}))
    return out


def _outline_from_bore(drafts: list[_Draft], geo: PartGeometry, drf: _DRF) -> list[_Draft]:
    """A casting located from its bores (datum B a bore square to datum A): with the
    ordinates zeroed on B, nothing ties the outline to the bores along an in-plane axis
    unless a row does. One row per such axis: B's bore located from the outline face at the
    envelope's low end (the left / front edge the sheet zeroes its outline on), general
    tolerance. An axis a row already locates from an outline face is left alone."""
    if geo.is_rotational or geo.is_sheet_metal:
        return []
    prof = next((f for f in geo.features if f.kind == K.outer_profile), None)
    a = next((d for d in drf.datums if d.letter == "A" and d.kind == "plane" and d.direction is not None), None)
    b = next((d for d in drf.datums if d.letter == "B" and d.kind == "axis" and d.origin is not None
              and d.direction is not None), None)
    feats = {f.id: f for f in geo.features}
    if prof is None or a is None or b is None or b.feature_id not in feats or feats[b.feature_id].kind not in HOLE_KINDS:
        return []
    na, nb = _unit_vec(a.direction), _unit_vec(b.direction)
    if na is None or nb is None or abs(abs(_dot(na, nb)) - 1.0) > 1e-6:
        return []
    ai = max(range(3), key=lambda k: abs(na[k]))
    if abs(na[ai]) < 1 - 1e-6:
        return []
    located = {d.measure.get("direction") for d in drafts
               if d.measure.get("quantity") == "location" and d.measure.get("from_face")}
    out: list[_Draft] = []
    lo = _xyz(geo.bbox.min)
    for k, n in enumerate("xyz"):
        if k == ai or n in located:
            continue
        v = _snap(_xyz(b.origin)[k] - lo[k])
        if v <= SAME_MM:
            continue
        # read the sheet's way: datum B's bore located from the outline face the
        # ordinates were zeroed on before they moved onto B (the drawing turns that value
        # into a toleranced linear dimension from the face to B; same distance)
        bf = feats[b.feature_id]
        out.append(_Draft(bf, "position", f"{bf.id} datum B position {n.upper()} {v:.2f} from the "
                          f"{_MIN_FACE[n.upper()]} (flange outline to datum B)", round(v, 4),
                          feature_ids=[bf.id], match_kind="location",
                          measure={"quantity": "location", "what": "offset", "from_face": "-" + n,
                                   "direction": n}))
    return out


def _weld_joints(drafts: list[_Draft]) -> list[_Draft]:
    """One row per weld joint: two like beads mirrored across one member (either side of a
    gusset or an upright plate, on the face it stands on) are that joint welded both sides,
    one inspection row covering both beads, as its weld symbol calls it out."""
    welds = [d for d in drafts if d.char_type == "weld" and d.feature is not None and d.feature.kind == K.weld
             and d.feature.location is not None and len(d.fids()) == 1]

    def _toe_faces(feat: Feature) -> dict[str, float] | None:
        out_t: dict[str, float] = {}
        for key, raw in feat.params.items():
            if re.fullmatch(r"toe_face_[xyz]", key):
                val = _p(feat, key)
                if val is None:
                    return None
                out_t[key] = val
        return out_t or None

    drop: set[int] = set()
    for i, a in enumerate(welds):
        if id(a) in drop:
            continue
        ta = _toe_faces(a.feature)
        if not ta:
            continue
        la_len = _p(a.feature, "length") or 0.0
        for b in welds[i + 1:]:
            if id(b) in drop:
                continue
            tb = _toe_faces(b.feature)
            if (not tb or set(ta) != set(tb) or abs((a.nominal or 0) - (b.nominal or 0)) > 1e-6
                    or abs(la_len - (_p(b.feature, "length") or 0.0)) > 0.5):
                continue
            shared = [k for k in ta if abs(ta[k] - tb[k]) < 1e-6]
            across = [k for k in ta if abs(ta[k] - tb[k]) >= 1e-6]
            if len(shared) != 1 or len(across) != 1 or abs(ta[across[0]] - tb[across[0]]) > JOINT_PLATE_MM:
                continue
            axis_ch = across[0][-1]
            if axis_ch not in "xyz":
                continue
            k = "xyz".index(axis_ch)
            la, lb = _xyz(a.feature.location), _xyz(b.feature.location)
            if any(abs(la[j] - lb[j]) > 0.5 for j in range(3) if j != k):
                continue  # not mirror images across the member: two joints
            ax = axis_ch.upper()
            lo, hi = sorted((ta[across[0]], tb[across[0]]))
            desc, n_face = re.subn(rf"\b{ax} {re.escape(f'{ta[across[0]]:g}')} face\b",
                                   f"{ax} {lo:g} and {hi:g} faces", a.description, count=1)
            desc = desc.replace(" long,", " long both sides,", 1)
            desc, n_id = re.subn(rf"^{re.escape(a.feature.id)}\b", f"{a.feature.id}..{b.feature.id}", desc, count=1)
            if not n_face and not n_id:
                log.debug("_weld_joints skipped non-matching description %r", a.description)
                continue
            a.description = desc
            a.feature_ids = [a.feature.id, b.feature.id]
            a.reasons = list(dict.fromkeys(a.reasons + b.reasons))
            drop.add(id(b))
            break
    return [d for d in drafts if id(d) not in drop]


CHAIN_GAP_MM = 2.5  # a link's run may stop short of its shoulder by an edge break this wide
_LINK = re.compile(r"(?:^|\s)length (\d+(?:\.\d+)?)$")


def _close_chains(drafts: list[_Draft], geo: PartGeometry, drf: _DRF, part: PartInput) -> list[_Draft]:
    """Over-dimensioning: when the lengths along the turning axis run end to end from one
    end of the part to the other, the overall and every link cannot all be requirements
    (one value is fixed by the rest: Y14.5 1.3.53). The overall stays the inspected row;
    the least functional link gets no row, so the drawing shows it for reference only.
    A link is functional when its feature is a datum or a print requirement names it, or
    its own row carries a print value or a tolerance of its own. When every link is
    functional, the overall's row says so and nothing is dropped."""
    if not geo.is_rotational:
        return _close_prismatic_chains(drafts, geo, drf, part)
    ai = _turn_axis(geo)
    lo, hi = _xyz(geo.bbox.min)[ai], _xyz(geo.bbox.max)[ai]
    overall = next((d for d in drafts if d.feature is None and d.description.startswith("Overall length")), None)
    if overall is None or not overall.nominal:
        return drafts
    links = []
    for d in drafts:
        f = d.feature
        m = _LINK.search(d.description)
        if (f is None or f.kind != K.turned_diameter or d.char_type != "outside_size" or not m or not d.nominal
                or f.location is None):
            continue
        c = _xyz(f.location)[ai]
        links.append((c - d.nominal / 2, c + d.nominal / 2, d))
    links.sort(key=lambda x: x[0])
    if len(links) < 2 or abs(sum(x[2].nominal for x in links) - overall.nominal) > SAME_MM:
        return drafts
    ends = [lo] + [x for a, b, _ in links for x in (a, b)] + [hi]
    if any(abs(ends[i + 1] - ends[i]) > CHAIN_GAP_MM for i in range(0, len(ends), 2)):
        return drafts  # the links leave gaps or overlap: not one chain end to end
    datum_feats = set(drf.feature_of.values())

    def functional(d: _Draft) -> bool:
        f = d.feature
        return (f.id in datum_feats or bool(_req_hits(f, part.requirements)) or d.requirement is not None
                or d.tol is not None)

    free = [d for _, _, d in links if not functional(d)]
    if not free:
        overall.reasons.append(
            f"the lengths {' + '.join(f'{d.nominal:g}' for _, _, d in links)} close on the overall "
            f"{overall.nominal:g} and every link is functional: name the link the print leaves as reference")
        return drafts
    # the least functional link: fewest other rows on its feature, prefer a free end
    # segment (whose length is directly Overall - sum(rest)), then the longest
    rows_on = {}
    for d in drafts:
        for x in d.fids():
            rows_on[x] = rows_on.get(x, 0) + 1
    end_feats = {links[0][2].feature.id, links[-1][2].feature.id}
    drop = min(free, key=lambda d: (rows_on.get(d.feature.id, 0), d.feature.id not in end_feats,
                                    -d.nominal, _fnum(d.feature)))
    return [d for d in drafts if d is not drop]


def _link_span(d: _Draft, ai: int) -> tuple[float, float] | None:
    """Where a size row runs along world axis `ai` (lo, hi), when the row measures a
    height-like size of a face-bounded feature along that axis: a flange thickness from
    its datum face, a step's depth along its access axis, a side-wall step's height."""
    f = d.feature
    if f is None or f.location is None or not d.nominal or d.char_type not in ("outside_size", "height", "depth"):
        return None
    n = "xyz"[ai]
    loc = _xyz(f.location)[ai]
    fa = _axis_index(f)
    sign = (1.0 if _xyz(f.axis)[ai] > 0 else -1.0) if f.axis is not None else 0.0
    what = d.measure.get("what")
    if f.kind == K.planar_face and what == "thickness" and d.measure.get("direction") == n and fa == ai:
        a, b = loc, loc - sign * d.nominal  # the face, then the thickness under it
    elif f.kind == K.step and d.measure.get("direction") == n and fa != ai:
        lo_, hi_ = f.params.get("wall_lo"), f.params.get("wall_hi")  # a side-wall step up the wall
        if lo_ is None or hi_ is None or abs((hi_ - lo_) - d.nominal) > SAME_MM:
            return None
        a, b = lo_, hi_
    elif (f.kind in (K.step, K.pocket) and fa == ai and d.measure.get("direction") in (None, "axial", n)
          and (d.primary or what == "depth") and abs((_p(f, "height", "depth") or 0.0) - d.nominal) <= SAME_MM):
        a, b = loc, loc + sign * d.nominal  # floor, then up its walls along the access axis
    else:
        return None
    return (min(a, b), max(a, b))


def _close_prismatic_chains(drafts: list[_Draft], geo: PartGeometry, drf: _DRF,
                            part: PartInput) -> list[_Draft]:
    """The prismatic form of the closed chain: along one world axis, the overall size and
    links that run end to end from one face of the envelope to the other (a flange
    thickness from datum A, the wall below it, the bosses standing under the body:
    12 + 60 + 8 = 80). One value is fixed by the rest (Y14.5 1.3.53), so the least
    functional link gets no row and prints as a reference; the overall (the installed
    height, face to face) stays inspected. Least functional: not a datum feature and no
    print value or tolerance of its own; of those, the longest (where the stack of the
    others lands harmlessly)."""
    lo3, hi3 = _xyz(geo.bbox.min), _xyz(geo.bbox.max)
    datum_feats = set(drf.feature_of.values())
    out = list(drafts)
    for ai, n in enumerate("xyz"):
        overall = next((d for d in out if d.feature is None and d.measure.get("what") == "overall"
                        and d.measure.get("direction") == n and d.nominal), None)
        if overall is None:
            continue
        links = sorted(((sp, d) for d in out if (sp := _link_span(d, ai)) is not None),
                       key=lambda x: (x[0][1], _fnum(x[1].feature)))
        lo, hi = lo3[ai], hi3[ai]
        dead: set[tuple[int, bool]] = set()
        max_depth = len(links)

        def walk(at: float, used: list[_Draft], used_ids: set[int]) -> list[_Draft] | None:
            if abs(at - hi) <= CHAIN_GAP_MM and len(used) >= 2:
                return used
            if len(used) >= max_depth:
                return None
            state = (round(at * 1000), len(used) >= 2)
            if state in dead:
                return None
            for (a, b), d in links:
                did = id(d)
                if did not in used_ids and abs(a - at) <= SAME_MM and b > at + SAME_MM:
                    got = walk(b, used + [d], used_ids | {did})
                    if got:
                        return got
            dead.add(state)
            return None

        chain = walk(lo, [], set())
        if not chain or abs(sum(d.nominal for d in chain) - overall.nominal) > SAME_MM:
            continue

        def functional(d: _Draft) -> bool:
            f = d.feature
            return (f.id in datum_feats or bool(_req_hits(f, part.requirements)) or d.requirement is not None
                    or d.tol is not None)

        free = [d for d in chain if not functional(d)]
        if not free:
            overall.reasons.append(
                f"the sizes {' + '.join(f'{d.nominal:g}' for d in chain)} along {n.upper()} close on the overall "
                f"{overall.nominal:g} and every link is functional: name the link the print leaves as reference")
            continue
        drop = max(free, key=lambda d: (d.nominal, -_fnum(d.feature)))
        out = [d for d in out if d is not drop]
    return out


def _body_width_once(drafts: list[_Draft], geo: PartGeometry) -> list[_Draft]:
    """A step that runs across the whole body (the body below a flange, seen from under
    it as a recess) has a width between the same two body faces the body size row
    measures: one row, the body's. The step's own width prints as a reference."""
    body = [d for d in drafts if d.feature is None and d.measure.get("what") in ("body", "overall") and d.nominal]
    out = []
    for d in drafts:
        f = d.feature
        wa = _axis_from_param(f.params.get("width_axis")) if f is not None and f.kind == K.step else None
        if (wa is not None and d.measure.get("what", "width") == "width" and "step width" in d.description
                and d.nominal and any(b.measure.get("direction") == "xyz"[wa]
                                      and abs(b.nominal - d.nominal) <= SAME_MM for b in body)
                and not d.requirement and d.tol is None):
            continue
        out.append(d)
    return out


def _plate_rows(geo: PartGeometry, drf: _DRF) -> list[_Draft]:
    """Upright plates of a weldment across the base: the gap between two facing twin
    plates (a clevis opening, the pin joint's fit) and where the first plate stands from
    the datum face (or the part's min face) along its normal. With each plate's thickness
    (its own row) that places every plate once: the second follows from the gap."""
    out: list[_Draft] = []
    plates = [f for f in geo.features if f.kind == K.plate and _axis_index(f) is not None]
    for ai in sorted({_axis_index(f) for f in plates}):
        row = sorted((f for f in plates if _axis_index(f) == ai), key=lambda f: f.params.get("face_lo", 0.0))
        if not row:
            continue
        n = "XYZ"[ai]
        # a datum face across the plates (the base edge, datum B): from it to the near face
        # of the plate nearest it; otherwise the first plate's outside face from the min face
        plane = next((d for d in (drf.datums if drf is not None else []) if d.kind == "plane"
                      and d.direction is not None and d.origin is not None
                      and abs(abs(_xyz(d.direction)[ai]) - 1.0) <= 1e-6), None)
        ref = None
        a0, x0 = row[0], float(row[0].params.get("face_lo", 0.0))
        a_near = a0
        if plane is not None:
            o = _xyz(plane.origin)[ai]
            faces = [(abs(o - float(f.params.get(k, 0.0))), f) for f in row for k in ("face_lo", "face_hi")]
            dist, a_near = min(faces, key=lambda t: t[0])
            if dist > SAME_MM:
                ref = (dist, plane.letter)
        if ref is not None:
            v = _snap(ref[0])
            out.append(_Draft(a_near, "position", f"{a_near.id} plate position {n} {v:.2f} from datum {ref[1]} (to its outside face)",
                              round(v, 4), feature_ids=[a_near.id], match_kind="location",
                              measure={"quantity": "location", "what": "offset", "from_ref": ref[1],
                                       "direction": "xyz"[ai]}))
        else:
            v = _snap(x0 - _xyz(geo.bbox.min)[ai])
            out.append(_Draft(a0, "position", f"{a0.id} plate position {n} {v:.2f} from the {_MIN_FACE[n]} "
                              "(to its outside face)", round(v, 4), feature_ids=[a0.id], match_kind="location",
                              measure={"quantity": "location", "what": "offset", "from_face": "-" + "xyz"[ai],
                                       "direction": "xyz"[ai]}))
        for p, q in zip(row, row[1:]):
            g = float(q.params.get("face_lo", 0.0)) - float(p.params.get("face_hi", 0.0))
            if g <= SAME_MM:
                continue
            out.append(_Draft(None, "inside_size", f"{p.id}..{q.id} gap between plates {_snap(g):g} (clevis opening)",
                              _snap(g), feature_ids=[p.id, q.id],
                              measure={"quantity": "size", "what": "gap", "direction": "xyz"[ai]}))
    return out


def _sheet_chain(drafts: list[_Draft], geo: PartGeometry) -> list[_Draft]:
    """A bent part's inside width and its overall across the same walls close through the
    stock: overall = inside + 2 x thickness. Both inspected stack the stock tolerance on
    the inside requirement. The print requirement (the inside width the contents set)
    stays the row; the overall gets none and prints as reference. When neither carries a
    print requirement, the overall's row says to pick one."""
    t = geo.sheet_thickness_mm
    if not geo.is_sheet_metal or not t:
        return drafts
    out = list(drafts)
    overall = [d for d in drafts if d.feature is None and d.description.startswith("Overall size") and d.nominal]
    overall_ids = {id(d) for d in overall}
    inside = [d for d in drafts if d.feature is None and id(d) not in overall_ids and d.nominal
              and d.char_type in ("outside_size", "inside_size") and d.measure.get("what") != "thickness"
              and not d.description.startswith("Sheet thickness")]
    drop_ids: set[int] = set()
    for o in overall:
        hit = [d for d in inside if abs(d.nominal + 2 * t - o.nominal) < 0.01]
        if not hit:
            continue
        if any(d.requirement for d in hit) and not o.requirement:
            drop_ids.add(id(o))
        elif not o.requirement or not any(d.requirement for d in hit):
            o.reasons.append(f"{hit[0].description} + 2 x {t:g} stock closes on the overall {o.nominal:g}: "
                             "one of the two widths is the requirement, the other a reference")
    return [d for d in out if id(d) not in drop_ids]


def _one_row_per_surface(drafts: list[_Draft]) -> list[_Draft]:
    """One row per (surface, quantity): the overall diameter of a turned part is the
    largest turned diameter's own size. The feature's row stays (it names the surface);
    a print requirement on the overall moves to it."""
    drop_ids: set[int] = set()
    for ov in [d for d in drafts if d.feature is None and d.description.startswith("Overall dia")]:
        same = next((d for d in drafts if d.feature is not None and d.feature.kind == K.turned_diameter
                     and d.char_type == "outside_diameter" and d.nominal is not None and ov.nominal is not None
                     and abs(d.nominal - ov.nominal) < SAME_MM), None)
        if same is None:
            continue
        if ov.requirement and not same.requirement:
            same.tol, same.requirement, same.critical = ov.tol, ov.requirement, ov.critical
            same.reasons = list(dict.fromkeys(same.reasons + ov.reasons))
        elif ov.requirement:
            continue  # two print values on one surface: both kept, the drawing reports it
        drop_ids.add(id(ov))
    return [d for d in drafts if id(d) not in drop_ids]


_COMMON = re.compile(r"\b([A-Z])-([A-Z])\b")


def _runout_per_journal(drafts: list[_Draft], drf: _DRF) -> list[_Draft]:
    """A runout to the common journal axis A-B is one frame on each journal: one row per
    frame, each on its journal (feature_ids), so every frame on the sheet has a balloon."""
    out: list[_Draft] = []
    for d in drafts:
        m = _COMMON.search(d.description)
        if (d.feature is not None or "runout" not in d.description.lower() or "journal" not in d.description.lower()
                or m is None):
            out.append(d)
            continue
        fids = [drf.feature_of.get(m.group(1)), drf.feature_of.get(m.group(2))]
        if not all(fids) or fids[0] == fids[1]:
            out.append(d)
            continue
        for fid, which in zip(fids, ("front", "rear")):
            out.append(_Draft(None, d.char_type, f"{d.description} on the {which} journal {fid}", d.nominal,
                              unit=d.unit, tol=d.tol, default_kind=d.default_kind, feature_ids=[fid],
                              # the feature is now named: the journal its datum letter is on
                              reasons=[r for r in d.reasons if "pick the feature" not in r],
                              requirement=d.requirement, critical=d.critical,
                              measure=dict(d.measure)))
    return out


def draft_plan(part: PartInput, geo: PartGeometry, routing: Routing,
               engineer_tolerances: list[dict] | None = None,
               shop=None) -> InspectionPlan:
    """Draft the inspection plan. Also writes each characteristic id onto the routing
    operations that make or re-check it (`Operation.inspection_characteristic_ids`).

    `engineer_tolerances`: the part's stated tolerances (meta.json "tolerances" entries)
    for callers that do not put them on the PartInput; they join `part.requirements`, the
    single requirement source the plan (and the drawing, from the plan) reads."""
    meta_reasons: list[str] = []
    if engineer_tolerances:
        seen_reqs = {(q.feature, round(q.nominal, 6), q.unit) for q in part.requirements}
        meta_reqs = []
        for r in requirements_from_meta(engineer_tolerances, reasons=meta_reasons):
            rk = (r.feature, round(r.nominal, 6), r.unit)
            if rk not in seen_reqs:
                seen_reqs.add(rk)
                meta_reqs.append(r)
        if meta_reqs:
            part = part.model_copy(update={"requirements": list(part.requirements) + meta_reqs})
    made_by, last_op = _making_ops(routing)
    drf = _select_drf(geo, part)
    pmi = _pmi_drafts(geo)
    csk = _countersinks(geo)
    units, general = _feature_units(geo)
    derived: list[_Draft] = []
    for fs in units:
        derived += _unit_drafts(fs, geo, csk, drf)
    derived += _general_note_drafts(general)
    drafts = pmi + _overall(geo, part=part, routing=routing) + [d for d in derived if not _covered_by_pmi(d, pmi)]
    drafts += _apply_requirements(part.requirements, drafts, _candidates(geo, units), geo)
    drafts = _one_location_one_row(drafts, geo, drf)
    drafts += _note_orientations(part, drafts, drf)
    drafts = _weld_joints(drafts)
    drafts += _plate_rows(geo, drf)
    drafts += _flange_rows(geo, drf, part)
    drafts += _outline_from_bore(drafts, geo, drf)
    drafts = _body_width_once(drafts, geo)
    drafts = _close_chains(drafts, geo, drf, part)
    drafts = _sheet_chain(drafts, geo)
    drafts = _one_row_per_surface(drafts)
    drafts = _runout_per_journal(drafts, drf)

    chars: list[Characteristic] = []
    n_general = n_aql = n_crit_override = 0
    feat_by = {f.id: f for f in geo.features}
    n_pm = sum(1 for dr in drafts if PM_LOCATION in dr.reasons)
    for i, dr in enumerate(drafts, start=1):
        reasons: list[str] = list(dr.reasons)
        f = dr.feature
        nominal = dr.nominal
        if nominal is None:
            reasons.append("the model gives no value for this dimension: enter the nominal")
            nominal = 0.0
        exact = dr.tol is not None and dr.tol.source in CONFIRMED_SOURCES  # a print / PMI value stays as given
        if not exact and dr.unit == "mm":
            nominal = _snap(nominal)
        if not exact and abs(nominal - round(nominal, NOMINAL_DP)) > 1e-9:
            reasons.append(f"model value {nominal:g} is not a round design value: enter the print value "
                           f"(drafted {round(nominal, NOMINAL_DP):g})")
            nominal = round(nominal, NOMINAL_DP)
        # tolerance
        if dr.tol is not None:
            plus, minus, source = dr.tol.plus, dr.tol.minus, dr.tol.source
        elif dr.primary and f is not None and f.tolerance is not None:
            plus, minus, source = abs(f.tolerance.plus), abs(f.tolerance.minus), f.tolerance.source
        else:
            source = "general"  # the shop's general tolerance block
            if dr.default_kind == "zone":
                dev = 0.0
            elif dr.char_type == "profile":
                dev = 0.25  # default profile/position zone (half-width)
            elif dr.default_kind == "edge":
                dev = tolerances.edge(nominal)
            elif dr.default_kind == "sheet_angle":
                dev = tolerances.angle(None, sheet=True)
            elif dr.default_kind == "angle":
                dev = tolerances.angle(None)
            else:
                dev = tolerances.linear(nominal)
            plus = minus = dev
            if dr.default_kind == "zone":  # true position: total zone, nothing below zero
                full = dr.zone_mm if dr.zone_mm is not None else 2 * tolerances.linear(dr.ref_size or 50.0)
                plus, minus = full, 0.0
        if source == "default":
            source = "general"  # a drafted standard value (DIN keyway depth): the general block's
        if source == "general" and dr.char_type not in ("thread", "weld"):
            n_general += 1
        band = plus + minus
        half = band / 2.0
        critical = (source in CONFIRMED_SOURCES and dr.char_type != "thread" and half <= CRITICAL_HALF_BAND_MM + 1e-12)
        if dr.critical is not None:
            if bool(dr.critical) != critical:
                n_crit_override += 1
                log.debug("characteristic '%s' critical overridden from %s to %s by requirement",
                          dr.description, critical, bool(dr.critical))
            critical = bool(dr.critical)
        if dr.unit == "deg":
            gauge_type = dr.char_type if dr.char_type in _GDT_CHAR_TYPES else "angle"
            gauge, why = gauges.select(gauge_type, nominal, band)
        elif dr.char_type == "thread":
            pitch = _pos_p(f, "pitch", "thread_pitch") if f is not None else None
            thread_band = band if band > 0 else (pitch or 0.0)
            gauge, why = gauges.select("thread", nominal, thread_band)
        elif dr.char_type in _GDT_CHAR_TYPES and dr.default_kind == "zone" and (
                dr.char_type not in gauges.BY_TYPE or (dr.tol is not None and dr.tol.source == "pmi")):
            gauge, why = gauges.select("profile", nominal, band)
        else:
            gauge, why = gauges.select(dr.char_type, nominal, band)
        if why:
            reasons.append(why)
        # sampling
        if critical or part.serialized or part.critical or part.flight_critical:
            sampling = SamplingRule(kind="all")
        elif part.quantity is not None and part.quantity >= AQL_LOT_SIZE:
            sampling = SamplingRule(kind="aql", aql=1.0)
            n_aql += 1
        else:
            sampling = SamplingRule(kind="first_last")
        # operation link: the last op that makes any of the features (a pattern is done then)
        fids = dr.fids()
        if fids:
            seqs = [made_by[x] for x in fids if x in made_by]
            seq = max(seqs) if seqs else None
        else:
            seq = last_op
        if seq is None:
            reasons.append(f"no operation in the routing makes {', '.join(fids) or 'this feature'}: add the "
                           "operation that makes it")
        had_pm_loc = PM_LOCATION in reasons
        reasons = [x for x in reasons if x != PM_LOCATION]
        odd = [x for x in fids if (g := feat_by.get(x)) is not None and g.params.get("unrecognised")]
        if odd:
            odd_msg = (f"{', '.join(odd)}: an opening of a shape the geometry does not recognise; take its "
                       "place from the print")
            if odd_msg not in reasons:
                reasons.append(odd_msg)
        ready = not reasons and not had_pm_loc
        score = 0.95 if ready else 0.2
        r_plus, r_minus = round(plus, 4), round(minus, 4)
        ests: dict[str, float] = {"band": round(r_plus + r_minus, 4)}
        if had_pm_loc:
            ests["needs_confirmation"] = 1.0
        fid = f.id if f is not None else (fids[0] if fids else None)
        refs = _common_refs(list(dr.datum_refs), drf.datums)
        chars.append(Characteristic(
            id=f"C{i:03d}", feature_id=fid, description=tolerances.restate(dr.description, dr.nominal, round(nominal, 4)),
            nominal=round(nominal, 4), plus=r_plus, minus=r_minus, unit=dr.unit,  # type: ignore[arg-type]
            gauge=gauge, sampling=sampling, operation_seq=seq, critical=critical,
            confidence=Confidence(score=score, ready=ready, reasons=reasons, estimates=ests),
            feature_ids=fids, source=source,  # type: ignore[arg-type]
            count=dr.count,
            kind=dr.char_type, zone=dr.zone, datum_refs=refs,  # type: ignore[arg-type]
            basic=list(dr.basic), requirement=dr.requirement, pattern=dr.pattern,
            measure=_measure(dr, fids, refs),
        ))

    unmatched_datums: list[str] = []
    _flag_datum_rows(chars, drf.datums, unmatched=unmatched_datums)
    for c in chars:
        c.label = engineer_label(c, drf.datums, geo)
    _link_routing(routing, chars)
    confirmations, notes = [], []
    if meta_reasons:
        confirmations.extend(meta_reasons)
    if n_crit_override:
        confirmations.append(f"Print critical flag explicitly overrode computed threshold on {n_crit_override} line(s)")
    if unmatched_datums:
        confirmations.extend(unmatched_datums)
    if n_general:
        std = (shop.drafting.standard if (shop is not None and getattr(shop, "drafting", None)
                                          and shop.drafting.standard) else "ISO 2768-m")
        confirmations.append(f"General tolerance block applies to {n_general} line(s): confirm the shop's general "
                             f"tolerances (title block / {std}) hold for every dimension without its own "
                             "tolerance")
    if n_pm:
        draft_datums = [d for d in drf.datums if d.source == "draft"]
        frame = ", ".join(f"{d.letter} {d.note}" for d in draft_datums)
        if frame:
            confirmations.append(f"{n_pm} location(s) are drafted as plus/minus dimensions from the part faces: the "
                                 f"print gives no complete datum frame (the draft's suggested datums: {frame}); "
                                 "confirm them, or name the datums on the print to locate by true position")
        else:  # the print's frame is complete; these locations it does not tie to it
            confirmations.append(f"{n_pm} location(s) are drafted as plus/minus dimensions from the part faces where "
                                 "the print's datum frame does not locate them; confirm them against the print")
    if n_aql:
        confirmations.append(f"Sampling: AQL 1.0 is drafted for {n_aql} line(s) (lot of {part.quantity}); confirm "
                             "the sampling standard and level")
    if not geo.has_pmi:
        notes.append("No PMI in the model: sizes come from the model and the print requirements")
    prof = [c for c in chars if c.kind == "profile" and "outline profile" in c.description and c.datum_refs]
    if prof:
        # the basis of a profile to the model: the outline is the CAD model's, its basic
        # dimensions run from the datums (the primary, and the one the row reads from)
        frm = list(dict.fromkeys([prof[0].datum_refs[0]] + [c.measure.from_ref for c in prof
                                                             if c.measure and c.measure.from_ref]))
        ids = ", ".join(x for c in prof for x in c.feature_ids)
        notes.append(f"PROFILE PER MODEL: the outlines of {ids} are the CAD model's; their basic dimensions run "
                     f"from datum{'s' if len(frm) > 1 else ''} {' and '.join(frm)}")
    return InspectionPlan(part_number=part.part_number, revision=part.revision, characteristics=chars,
                          datums=drf.datums, confirmations=confirmations, notes=notes)


# the geometric control a row's words name -> (Measure quantity, its name)
_CONTROL_WORDS = (
    (("total runout",), ("runout", "total_runout")), (("runout",), ("runout", "runout")),
    (("flatness", "flat "), ("form", "flatness")), (("straightness",), ("form", "straightness")),
    (("circularity", "roundness"), ("form", "circularity")), (("cylindricity",), ("form", "cylindricity")),
    (("perpendicularity", "perpendicular", "squareness"), ("orientation", "perpendicularity")),
    (("parallelism", "parallel"), ("orientation", "parallelism")), (("angularity",), ("orientation", "angularity")),
    (("true position", "position"), ("position", "position")),
    (("concentricity", "coaxiality"), ("position", "coaxiality")),
    (("symmetry",), ("position", "symmetry")), (("surface finish", " ra "), ("surface", "roughness")),
    (("profile",), ("form", "profile")),
)
_SIZE_WORDS = (("across flats", "across_flats"), ("thickness", "thickness"), ("width", "width"),
               ("length", "length"), ("height", "height"), ("depth", "depth"), ("leg", "length"),
               ("overall", "overall"), ("dia", "diameter"))


def _measure(dr: _Draft, fids: list[str], refs: list[str]) -> Measure:
    """The row as data, from the facts it was drafted from: its kind, features, frame
    and the hints its creator set (a location's datum or face and direction)."""
    h = dict(dr.measure)
    desc = f" {dr.description.lower()} "
    own = re.sub(r"\[[^\]]*\]", " ", desc)  # the row's own words, not the print's name for it
    ct = dr.char_type
    if "quantity" not in h:
        if ct == "thread":
            h["quantity"] = "thread"
        elif ct == "weld":
            h["quantity"] = "weld"
        elif ct == "angle":
            h["quantity"] = "angle"
        elif ct not in _GDT_CHAR_TYPES and " pitch " in own and "thread" not in own:
            h["quantity"], h["what"] = "pitch", "pitch"  # a pitch with no pattern features (the fins')
        elif ct in _GDT_CHAR_TYPES:
            q = next((qw for words, qw in _CONTROL_WORDS if any(w in desc for w in words)), None)
            if ct == "position" and not refs and (dr.match_kind or dr.optional) in ("pcd",):
                q = ("pitch", "pcd")
            elif ct == "position" and not refs and (dr.match_kind or dr.optional) == "distance":
                q = ("location", "distance")
            elif ct == "position" and not refs and q == ("position", "position"):
                q = ("location", "offset")
            q = q or (("position", "position") if ct == "position" else ("form", "profile"))
            h["quantity"] = q[0]
            h.setdefault("what", q[1])
        else:
            h["quantity"] = "size"
    if h["quantity"] == "size" and "what" not in h:
        if " counterbore " in own and (" dia" in own or ct == "hole_diameter"):
            h["what"] = "cbore_diameter"
        elif " counterbore " in own and " depth" in own:
            h["what"] = "cbore_depth"
        elif " inner dia" in own or " outer dia" in own:
            h["what"] = "inner_diameter" if " inner dia" in own else "outer_diameter"  # a face groove's ID / OD
        elif ct in ("hole_diameter", "outside_diameter"):
            h["what"] = "diameter"
        elif ct in ("chamfer", "radius"):
            h["what"] = ct
        elif ct == "depth":
            h["what"] = "depth"
        else:
            h["what"] = next((w for k, w in _SIZE_WORDS if k in own), None)
    if h.get("what") in ("depth", "cbore_depth") and "direction" not in h:
        h["direction"] = "axial"
    n = dr.count or (len(fids) if len(fids) > 1 and h.get("what") != "distance" else None)
    return Measure(feature_ids=list(fids), datums=list(refs), scope="pattern" if n and n > 1 else "individual",
                   n=n if n and n > 1 else None, **h)


def _flag_datum_rows(chars: list[Characteristic], datums: list[Datum], unmatched: list[str] | None = None) -> None:
    """A print datum's feature carries its letter on its own size row (the seat that is
    datum D): the one whose value the datum names ("47 H7 seat"), else its first size row
    when no numeric value was named."""
    for d in datums:
        if d.source == "draft" or not d.feature_id or d.kind != "axis":
            continue
        rows = [c for c in chars if c.feature_id == d.feature_id and c.kind in ("hole_diameter", "outside_diameter")]
        m = re.search(r"(\d+(?:\.\d+)?)", d.note)
        named = float(m.group(1)) if m else None
        if named is not None:
            hit = next((c for c in rows if abs(c.nominal - named) < 0.01), None)
            if hit is None:
                msg = f"print datum {d.letter} ('{d.note}') names {named:g} mm, matching no size row on {d.feature_id}"
                log.warning(msg)
                if unmatched is not None:
                    unmatched.append(msg)
                continue
        else:
            hit = rows[0] if rows else None
        if hit is not None and hit.datum is None:
            hit.datum = d.letter


# ---------------------------------------------------------------- reviewer labels

_GDT_NAMES = (("total runout", "Total runout"), ("runout", "Runout"), ("perpendicular", "Perpendicularity"),
              ("squareness", "Perpendicularity"), ("parallel", "Parallelism"), ("flat", "Flatness"),
              ("concentric", "Concentricity"), ("coaxial", "Coaxiality"), ("cylindric", "Cylindricity"),
              ("roundness", "Roundness"), ("circularity", "Circularity"), ("straightness", "Straightness"),
              ("symmetry", "Symmetry"), ("profile", "Profile"), ("position", "Position"))
# the part's min face along each model axis, in the words a shop uses for the plan view
_MIN_FACE = {"X": "left end face", "Y": "front face", "Z": "bottom face"}
_DIRECTION = {"X": "left to right", "Y": "front to back", "Z": "bottom to top"}
_FID = re.compile(r"\bF\d{2,4}\b")


def _gdt_label(c: Characteristic) -> str | None:
    """'Flatness 0.05 (motor seat)', 'Total runout 0.003 | A-B (journals)': a geometric
    tolerance from the print, its zone, its datums, what it is on."""
    text = f"{c.requirement or ''} {c.description}".lower()
    name = next((n for w, n in _GDT_NAMES if w in text), None)
    if name is None or c.kind not in _GDT_CHAR_TYPES or abs(c.nominal) > 1e-9 or c.feature_id:
        return None
    zone = c.plus + c.minus
    subj = c.requirement or ""
    for w in ("total runout", "flatness", "flat", "perpendicularity", "perpendicular", "parallelism", "parallel",
              "runout", "squareness", "profile", "position", "within"):
        subj = re.sub(rf"\b{w}\b", " ", subj, flags=re.I)
    subj = re.sub(r"\s+", " ", re.sub(r"[\d.]+", " ", subj)).strip(" ,;:-").lower()
    refs = " | ".join(c.datum_refs)
    m = re.search(r"\bto (?:datum )?([A-Z](?:-[A-Z])?)\b", c.description) if not refs else None
    refs = refs or (m.group(1) if m else "")
    return f"{name} {'dia ' if c.zone == 'diameter' else ''}{zone:g}" + (f" | {refs}" if refs else "") + (
        f" ({subj})" if subj else "")


def engineer_label(c: Characteristic, datums: list[Datum], geo: PartGeometry) -> str:
    """The reviewer's text for a plan row, from its drafting description."""
    g = _gdt_label(c)
    if g is not None:
        return g
    d = c.description
    lo = _xyz(geo.bbox.min)

    def from_face(m: re.Match) -> str:
        a, v = m.group(1), float(m.group(2))
        k = "XYZ".index(a)
        hit = next((x for x in datums if x.kind == "plane" and x.direction is not None and x.origin is not None
                    and abs(abs(_xyz(x.direction)[k]) - 1.0) < 1e-6 and abs(_xyz(x.origin)[k] - lo[k]) < 0.01),
                   None)
        where = f"datum {hit.letter}" if hit is not None else f"the {_MIN_FACE[a]}"
        return f"position {v:g} from {where}"

    d = re.sub(r"\bposition ([XYZ]) (-?[\d.]+) from the \1 min face", lambda m: from_face(m).strip(), d)
    d = re.sub(r"\bposition [XYZ] (-?[\d.]+) (from|below|above|outside) datum ([A-Z])\b",
               lambda m: f"position {float(m.group(1)):g} {m.group(2)} datum {m.group(3)}", d)
    d = re.sub(r"\bposition [XYZ] (-?[\d.]+) from the (left end face|front face|bottom face)",
               lambda m: f"position {float(m.group(1)):g} from the {m.group(2)}", d)
    d = re.sub(r"\bposition ([XYZ]) (-?[\d.]+) from the boss tip at \1 min",
               lambda m: f"position {float(m.group(2)):g} from the boss tip ({_MIN_FACE[m.group(1)].split()[0]} end)", d)
    d = re.sub(r"\bpitch ([XYZ]) ([\d.]+)", lambda m: f"pitch {float(m.group(2)):g} ({_DIRECTION[m.group(1)]})", d)
    d = re.sub(r"\bdeg from the [XYZ] axis\b", "deg from the horizontal centre line", d)
    d = d.replace("first of field", "pattern, first hole").replace("field centre", "pattern centre")
    d = re.sub(r"\bon the F\d{2,4} axis\b", "on the bore axis", d)
    d = re.sub(r"\baround F\d{2,4}\b", "around the bore", d)
    d = re.sub(r"\bF\d{2,4}(?:\.\.|-)F\d{2,4}\b", " ", d)
    d = _FID.sub(" ", d)
    d = re.sub(r"\b(\w+)( \1\b)+", r"\1", d, flags=re.I)  # "flatness flatness"
    d = re.sub(r"\b(\d+\.\d*?)0+\b", lambda m: m.group(1).rstrip("."), d)  # 6.50 -> 6.5
    d = re.sub(r"\s+", " ", d).strip(" ,;")
    if c.nominal and not re.search(r"\d", re.sub(r"^\d+X\s*", "", d)):
        d += f" {c.nominal:g}" + ("°" if c.unit == "deg" else "")
    return d[:1].upper() + d[1:]


def _covers(c: Characteristic) -> list[str]:
    return list(c.feature_ids) or ([c.feature_id] if c.feature_id else [])


def _link_routing(routing: Routing, chars: list[Characteristic]) -> None:
    by_seq = {op.seq: op for op in routing.operations}
    op_fids = {op.seq: set(op.feature_ids) for op in routing.operations}
    for op in routing.operations:
        op.inspection_characteristic_ids = []
    for c in chars:
        targets = set()
        if c.operation_seq is not None:
            targets.add(c.operation_seq)
        cov = set(_covers(c))
        if cov:  # ops that re-list the feature (in-process, CMM)
            for op in routing.operations:
                if cov & op_fids[op.seq]:
                    targets.add(op.seq)
        for s in sorted(targets):
            op = by_seq.get(s)
            if op is None:
                log.warning("characteristic %s references missing operation_seq %s", c.id, s)
                continue
            if c.id not in op.inspection_characteristic_ids:
                op.inspection_characteristic_ids.append(c.id)


def coverage_gaps(geo: PartGeometry, plan: InspectionPlan, part: PartInput | None = None) -> list[str]:
    """Every toleranced feature (and every dimensional feature) has a characteristic,
    an explicit tolerance is carried onto one of them, and every print requirement is
    carried by a characteristic with its limits and critical flag."""
    gaps = []
    for r in (part.requirements if part is not None else []):
        cs = [c for c in plan.characteristics if c.requirement == r.feature]
        if not cs:
            gaps.append(f"requirement '{r.feature}' has no characteristic")
        elif not any(abs(c.plus - round(abs(r.plus), 4)) < 1e-9
                     and abs(c.minus - round(abs(r.minus), 4)) < 1e-9
                     and (c.critical or not r.critical) for c in cs):
            gaps.append(f"requirement '{r.feature}' limits or critical flag not carried")
    by_feat: dict[str, list[Characteristic]] = {}
    for c in plan.characteristics:
        for fid in _covers(c):
            by_feat.setdefault(fid, []).append(c)
    dimensional = HOLE_KINDS | {K.pocket, K.slot, K.step, K.turned_diameter, K.chamfer, K.fillet, K.bend,
                                K.gusset, K.weld, K.plate}
    for f in geo.features:
        cs = by_feat.get(f.id, [])
        if (f.tolerance is not None or f.kind in dimensional) and not cs:
            gaps.append(f"{f.id} ({f.kind.value}) has no characteristic")
            continue
        if f.tolerance is not None and f.kind != K.threaded_hole:
            t = f.tolerance
            if not any(abs(c.plus - round(abs(t.plus), 4)) < 1e-9
                         and abs(c.minus - round(abs(t.minus), 4)) < 1e-9 for c in cs):
                gaps.append(f"{f.id} tolerance +{t.plus}/-{t.minus} not carried to any characteristic")
    if not any(c.description.startswith(("Overall", "Sheet thickness")) for c in plan.characteristics):
        gaps.append("no overall-size characteristic")
    return gaps
