"""Rules engine: picks the operations of a routing from the part geometry.

Output is a list of `PlannedOp` in routing order, with no times yet. Each
planned op carries the rule problems that must block `ready` (`blockers`) and
the routing-level questions it raised. Times are added by `physics`.

Rule ids match `ShopConfig.rules`; a rule that the shop has disabled is skipped.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from mfgr.model import Feature, FeatureKind, Material, PartGeometry, PartInput, ShopConfig, Vec3, WorkCenter
from mfgr.shopconf.match import shop_finish, words

from .shop import cutting_data, sheet_gauge_mm, wc_data

K = FeatureKind

HOLE_KINDS = {K.through_hole, K.blind_hole, K.threaded_hole, K.counterbore}
# features that need a known access axis to be put in a setup
AXIS_REQUIRED = HOLE_KINDS | {K.pocket, K.slot, K.step}
# features a fiber laser cuts in sheet
LASER_KINDS = {K.through_hole, K.slot, K.outer_profile, K.pocket, K.fillet}

CRITICAL_HALF_BAND_MM = 0.05  # explicit tolerance at or tighter than +/-0.05 -> in-process inspection
CMM_HALF_BAND_MM = 0.025  # at or tighter than +/-0.025 -> CMM

_COS_1DEG = math.cos(math.radians(1.0))


@dataclass
class PlannedOp:
    tag: str  # stock_saw, laser, turn, mill, mill5, brake, deburr, wash, outside, inspect_inproc, cmm, inspect_final, pack
    wc: WorkCenter
    description: str
    feature_ids: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)  # rule problems: keep the line not ready
    ctx: dict = field(default_factory=dict)  # data for the time model (axis, bulk share, ...)


@dataclass
class Plan:
    ops: list[PlannedOp]
    questions: list[str]
    global_blockers: list[str]  # problems that make every line not ready
    material: Material | None
    material_placeholder: bool
    confirmations: list[str] = field(default_factory=list)  # draft-level, confirmed once at approval


# ---------------------------------------------------------------------------
# geometry helpers
# ---------------------------------------------------------------------------

def half_band(f: Feature) -> float | None:
    if f.tolerance is None:
        return None
    return (abs(f.tolerance.plus) + abs(f.tolerance.minus)) / 2.0


def fits(wc: WorkCenter, dims: tuple[float, float, float]) -> bool:
    """Part (any orientation) fits the work center envelope."""
    a = sorted(float(d) for d in dims)
    b = sorted(float(d) for d in wc.max_envelope_mm)
    return all(x <= y + 1e-9 for x, y in zip(a, b))


def pick_wc(shop: ShopConfig, kind: str, dims: tuple[float, float, float]) -> tuple[WorkCenter | None, str | None]:
    """Cheapest (then smallest) work center of `kind` whose envelope fits."""
    cands = [wc for wc in shop.work_centers if wc.kind == kind]
    if not cands:
        return None, f"shop has no {kind} work center (add a work center of kind '{kind}' on the Shop page)"
    ok = [wc for wc in cands if fits(wc, dims)]
    if not ok:
        d = " x ".join(f"{x:.0f}" for x in dims)
        return None, f"part/stock {d} mm does not fit any {kind} work center ({', '.join(w.id for w in cands)})"
    ok.sort(key=lambda w: (w.machine_rate_per_hr, math.prod(w.max_envelope_mm), w.id))
    return ok[0], None


def unit(v: Vec3) -> tuple[float, float, float] | None:
    n = math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)
    if n < 1e-12:
        return None
    return (v.x / n, v.y / n, v.z / n)


def axis_key(v: Vec3) -> str | None:
    u = unit(v)
    if u is None:
        return None
    names = ("X", "Y", "Z")
    for i, c in enumerate(u):
        if abs(c) >= _COS_1DEG:
            return ("+" if c > 0 else "-") + names[i]
    return "(" + ",".join(f"{c:+.3f}" for c in u) + ")"


def is_principal(key: str) -> bool:
    return not key.startswith("(")


def part_dims(geo: PartGeometry) -> tuple[float, float, float]:
    return tuple(float(x) for x in geo.bbox.size)  # type: ignore[return-value]


def stock_dims(geo: PartGeometry) -> tuple[float, float, float]:
    s = geo.stock_size_mm
    if s and all(x > 0 for x in s):
        return (float(s[0]), float(s[1]), float(s[2]))
    return part_dims(geo)


def rotation_axis(geo: PartGeometry) -> tuple[float, float, float]:
    for f in geo.features:
        if f.kind == K.turned_diameter and f.axis is not None:
            u = unit(f.axis)
            if u:
                return u
    size = part_dims(geo)
    i = max(range(3), key=lambda k: size[k])
    return tuple(1.0 if k == i else 0.0 for k in range(3))  # type: ignore[return-value]


def _parallel(u: tuple[float, float, float], v: Vec3 | None) -> bool:
    if v is None:
        return False
    w = unit(v)
    if w is None:
        return False
    return abs(sum(a * b for a, b in zip(u, w))) >= _COS_1DEG


def _on_axis(geo: PartGeometry, axis: tuple[float, float, float], loc: Vec3 | None, tol: float = 0.5) -> bool:
    if loc is None:
        return True  # unknown location on a parallel hole: assume a center hole
    c = ((geo.bbox.min.x + geo.bbox.max.x) / 2, (geo.bbox.min.y + geo.bbox.max.y) / 2,
         (geo.bbox.min.z + geo.bbox.max.z) / 2)
    d = (loc.x - c[0], loc.y - c[1], loc.z - c[2])
    t = sum(a * b for a, b in zip(d, axis))
    perp = [d[i] - t * axis[i] for i in range(3)]
    return math.sqrt(sum(p * p for p in perp)) <= tol


# ---------------------------------------------------------------------------
# finish parsing
# ---------------------------------------------------------------------------

_NO_FINISH = ("none", "as machined", "as-machined", "break edges", "deburr", "n/a", "na", "raw")

# a clause that only qualifies the process before it: a spec number, type / class /
# grade, a colour or a thickness ("MIL-A-8625 Type II Class 1", "clear", "0.0004 in")
_SPEC_RE = re.compile(r"^(?:(?:MIL|AMS|ASTM|ISO|SAE|DIN|EN|BS|JIS|QQ|DTL|PRF|A|STD)[- ]?[A-Z0-9-]*\d[\w./-]*"
                      r"|TYPE\s+[IVX0-9]+[A-Z]?|CLASS\s+[0-9A-Z]+|GRADE\s+[0-9A-Z]+|METHOD\s+[0-9A-Z]+"
                      r"|CLEAR|BLACK|RED|BLUE|GOLD|GREEN|NATURAL|UNDYED|UNSEALED|SEALED|DYED"
                      r"|[0-9.]+\s*(?:MM|UM|IN|MILS?|\"|MICRONS?)(?:\s+(?:THK|THICK|MIN|MAX))?"
                      r"|PER\s+.+)$")
_SPEC_IMPLIES = (("MIL-A-8625", "anodize"), ("AMS 2469", "anodize"), ("AMS2469", "anodize"),
                 ("AMS-A-8625", "anodize"), ("AMS 2471", "anodize"), ("AMS2471", "anodize"),
                 ("MIL-DTL-5541", "chem_film"), ("MIL-C-5541", "chem_film"), ("ASTM A967", "passivate"),
                 ("ASTM A380", "passivate"), ("AMS 2700", "passivate"), ("AMS2700", "passivate"),
                 ("ASTM B633", "zinc"), ("MIL-DTL-13924", "black_oxide"), ("AMS 2485", "black_oxide"),
                 ("AMS2485", "black_oxide"))

# (process, words that name it). The first match wins, so "induction hardened" is not a
# furnace heat treat and "zinc-rich primer" is a primer, not zinc plating.
FINISH_PROCESSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("hardware", ("pem", "press-in", "press in", "self-clinch", "clinch nut", "clinch stud", "install hardware",
                  "insert hardware")),
    ("anodize", ("anod",)),
    ("induction_harden", ("induction",)),
    ("heat_treat", ("heat treat", "harden", "temper", "quench", "normaliz", "normalis", "stress reliev",
                    "stress-reliev", "stress reli", "carburiz", "carburis", "nitrid")),
    ("grind", ("grind", "ground")),
    ("chem_film", ("chromate", "chem film", "chem-film", "chemfilm", "conversion coat", "alodine", "iridite")),
    ("passivate", ("passivat",)),
    ("paint", ("primer", "primed", "prime coat", "paint", "e-coat", "ecoat")),
    ("powder_coat", ("powder",)),
    ("black_oxide", ("black oxide", "blacken", "gun blue", "bluing")),
    ("zinc", ("zinc", "galvaniz", "galvanis")),
    ("bead_blast", ("bead", "blast")),
)
COATINGS = ("anodize", "chem_film", "passivate", "paint", "powder_coat", "black_oxide", "zinc")
_RA_RE = re.compile(r"\b(?:ra|rz)\s*[0-9.]+", re.I)


def _qualifier_only(t: str) -> bool:
    """Every word group of the clause is a spec / type / class / colour qualifier."""
    words = t.upper().replace(",", " ").split()
    if not words:
        return True
    # greedy: consume qualifiers left to right (two-word ones first)
    i = 0
    while i < len(words):
        if i + 1 < len(words) and _SPEC_RE.match(words[i] + " " + words[i + 1]):
            i += 2
        elif _SPEC_RE.match(words[i]):
            i += 1
        else:
            return False
    return True


def _process_of(t: str) -> str | None:
    if re.match(r"ht\b", t):
        return "heat_treat"
    return next((p for p, words in FINISH_PROCESSES if any(w in t for w in words)), None)


def parse_finish(finish: str | None) -> dict:
    """-> {<process>: bool for each of FINISH_PROCESSES, "unknown": [clauses], "specs":
    [qualifier clauses], "roughness": [Ra clauses], "order": [processes in text order],
    "src": {process: clause}, "hardware_first": bool}.
    Delimiters ';', '+', and '/' separate alternative/chained finish clauses; a clause
    that is only a specification, type, class or colour ("MIL-A-8625 Type II Class 1")
    qualifies the process before it (or implies its process via ``_SPEC_IMPLIES`` in
    either 'spec / process' or 'process / spec' order). "as machined" is no finish, and an
    Ra clause ("elsewhere Ra 1.6") is a surface requirement, not a process. Press-in
    hardware goes after the coatings unless the text puts it first ("install PEM nuts,
    then zinc plate")."""
    out: dict = {p: False for p, _ in FINISH_PROCESSES}
    out.update({"unknown": [], "specs": [], "roughness": [], "order": [], "src": {}, "hardware_first": False})
    if not finish:
        return out
    last: str | None = None
    clauses: list[tuple[str, str]] = []
    for raw in finish.replace(";", ",").replace("+", ",").replace("/", ",").split(","):
        t = raw.strip().lower()
        if not t:
            continue
        implied = next((proc for spec, proc in _SPEC_IMPLIES if spec.lower() in t), None)
        proc = _process_of(t)
        if proc is not None:
            out[proc] = True
            out["src"].setdefault(proc, raw.strip())
            if proc not in out["order"]:
                out["order"].append(proc)
            clauses.append((proc, t))
            last = proc
        elif t in _NO_FINISH or "as machined" in t or "as-machined" in t:
            pass
        elif implied is not None and _qualifier_only(t):
            out[implied] = True
            out["specs"].append(raw.strip())
            out["src"].setdefault(implied, raw.strip())
            if implied not in out["order"]:
                out["order"].append(implied)
            last = implied
        elif last is not None and _qualifier_only(t):
            out["specs"].append(raw.strip())
            if last in out["src"]:
                out["src"][last] += ", " + raw.strip()
        elif _RA_RE.search(t):
            out["roughness"].append(raw.strip())
        else:
            out["unknown"].append(raw.strip())
    if out["hardware"]:
        hw = next(i for i, (p, _) in enumerate(clauses) if p == "hardware")
        later = [t for p, t in clauses[hw + 1:] if p in COATINGS]
        out["hardware_first"] = bool(later) and (any("then" in t or "after" in t for t in later)
                                                 or "before" in clauses[hw][1])
    return out


# ---------------------------------------------------------------------------
# one machined body from one stock?
# ---------------------------------------------------------------------------

WELD_WORDS = ("weld", "weldment", "fillet weld", "braze", "fabricat")
MAX_REMOVED_SHARE = 0.90  # machining away more than this of a bar / plate is not a believable plan
MAX_UNCLAIMED_FACES = 0.50  # faces no recognised feature explains


WPS_CONFIRM = ("Weldment: the route is drafted from the recognised plates, gussets and weld beads (cut, fit up "
               "and weld, then machine). Confirm the weld procedure (WPS), the welder qualification and the weld "
               "sizes on the print.")


def is_tube_stock(part: PartInput, geo: PartGeometry) -> bool:
    """Hollow tube cut from tube stock (explicit StockKind.tube, or a hollow rotational
    part whose material / description names tube stock)."""
    if geo.stock.value == "tube":
        return True
    if not geo.is_rotational or geo.stock.value != "bar_round":
        return False
    text = f"{part.material or ''} {part.description or ''}".lower()
    if "tube" not in text and "tubing" not in text:
        return False
    s = stock_dims(geo)
    solid_vol = math.pi / 4.0 * s[1] * s[2] * s[0] if all(x > 0 for x in s) else 0.0
    has_bore = any(f.kind in HOLE_KINDS for f in geo.features)
    return has_bore or (solid_vol > 0 and geo.volume_mm3 < 0.7 * solid_vol)


def single_body_doubts(part: PartInput, geo: PartGeometry) -> list[str]:
    """Reasons the part may not be one machined body from one stock (a weldment, an
    assembly, a casting). Any reason blocks every line: the route needs an engineer.
    This is a fail-safe that stands whatever the geometry detection gets right."""
    out: list[str] = []
    tag = "possible weldment / multi-body: route needs engineer"
    if geo.bodies > 1:
        hw = sum(1 for m in geo.members if m.kind == "hardware")
        extra = f", {hw} small enough to be hardware" if hw else ""
        out.append(f"{tag} ({geo.bodies} solid bodies in the model{extra})")
    text = " ".join([part.description or "", part.finish or "", *part.notes,
                     *(a.name for a in geo.pmi)]).lower()
    if any(w in text for w in WELD_WORDS):
        out.append(f"{tag} (weld called out on the part or its notes)")
    gus = [f.id for f in geo.features if f.kind == K.gusset]
    if gus:
        out.append(f"{tag} (gusset plate(s) {', '.join(gus)} in the model: weld joints are the gusset legs; "
                   "take weld sizes from the weld symbols)")
    beads = [f.id for f in geo.features if f.kind == K.weld]
    if beads:
        out.append(f"{tag} (fillet weld bead(s) {', '.join(beads)} in the model)")
    has_explicit_stock = bool(geo.stock_size_mm and len(geo.stock_size_mm) == 3 and all(x > 0 for x in geo.stock_size_mm))
    if (has_explicit_stock and not geo.is_sheet_metal and not is_tube_stock(part, geo)
            and geo.stock.value in ("plate", "bar_rect", "bar_round") and fab_bodies(geo) <= 1):
        s = stock_dims(geo)
        stock_vol = s[0] * s[1] * s[2] * (math.pi / 4 if geo.stock.value == "bar_round" else 1.0)
        if stock_vol > 0:
            removed_share = min(geo.removed_volume_mm3 / stock_vol, 1.0)
            if removed_share > MAX_REMOVED_SHARE:
                out.append(f"{tag} (machining would remove {removed_share:.0%} of the "
                           f"{geo.stock.value.replace('_', ' ')} stock: fabricated or cast?)")
    if geo.face_count > 0 and geo.features:
        claimed = {i for f in geo.features for i in f.face_ids}
        if claimed:  # hand-built geometry without face ids is not judged
            share = 1.0 - len(claimed) / geo.face_count
            if share > MAX_UNCLAIMED_FACES:
                out.append(f"{tag} ({share:.0%} of the faces match no recognised feature)")
    return out


def fab_bodies(geo: PartGeometry) -> int:
    """Bodies that are parts of the fabrication (hardware bodies beside a dominant one do
    not count: the main body is machined, the hardware is fitted)."""
    if geo.bodies <= 1 or not geo.members:
        return geo.bodies
    return max(1, sum(1 for m in geo.members if m.kind != "hardware"))


def _contacts(geo: PartGeometry) -> list[tuple[int, int, float]]:
    """Member pairs whose envelopes touch, with the length of the shared edge (the joint)."""
    out = []
    ms = geo.members
    for i, a in enumerate(ms):
        for b in ms[i + 1:]:
            lo = [max(p, q) for p, q in zip((a.bbox.min.x, a.bbox.min.y, a.bbox.min.z),
                                            (b.bbox.min.x, b.bbox.min.y, b.bbox.min.z))]
            hi = [min(p, q) for p, q in zip((a.bbox.max.x, a.bbox.max.y, a.bbox.max.z),
                                            (b.bbox.max.x, b.bbox.max.y, b.bbox.max.z))]
            ext = [h - l for l, h in zip(lo, hi)]
            if min(ext) < -0.05:
                continue
            out.append((a.index, b.index, max(ext)))
    return out


# ---------------------------------------------------------------------------
# setup planning
# ---------------------------------------------------------------------------

EDGE_BREAKS = {K.chamfer, K.fillet}
_NAMES_AX = ("X", "Y", "Z")
_KEY_VEC = {sgn + n: tuple((1.0 if sgn == "+" else -1.0) if k == i else 0.0 for k in range(3))
            for i, n in enumerate(_NAMES_AX) for sgn in "+-"}
REACH_MIN = 0.2  # cos of the angle between an edge break's normal and a setup direction


def opposite(key: str) -> str:
    return ("-" if key[0] == "+" else "+") + key[1:]


def _vec(key: str) -> tuple[float, float, float] | None:
    return _KEY_VEC.get(key)


def break_normal(f: Feature) -> tuple[float, float, float] | None:
    """Outward normal of an edge break (geometry writes nx/ny/nz); for a planar chamfer
    without it the axis is the face normal."""
    if all(k in f.params for k in ("nx", "ny", "nz")):
        return unit(Vec3(x=f.params["nx"], y=f.params["ny"], z=f.params["nz"]))
    if f.kind == K.chamfer and f.axis is not None and "diameter" not in f.params:
        return unit(f.axis)
    return None


def _primary_key(geo: PartGeometry, groups: dict[str, list[Feature]]) -> str:
    """The op-1 direction: where most of the machining is, else the plate face."""
    size = part_dims(geo)
    thin = min(range(3), key=lambda k: size[k])
    default = "+" + _NAMES_AX[thin]
    score = {k: sum(0.2 if f.kind in (K.planar_face, K.outer_profile) else 1.0 for f in fs)
             for k, fs in groups.items() if is_principal(k)}
    if not score:
        return default
    best = max(score.values())
    tops = sorted(k for k, v in score.items() if v >= best - 1e-9)
    return default if default in tops else tops[0]


def _stock_dim_for_axis(geo: PartGeometry, axis_idx: int) -> float:
    """Stock dimension corresponding to part bbox axis `axis_idx` (0=X, 1=Y, 2=Z).

    Geometry emits ``stock_size_mm`` sorted largest-first (length, width, thickness) without
    axis labels, so we pair sorted stock extents with sorted part extents by ascending rank.
    """
    p = part_dims(geo)
    stock_asc = sorted(stock_dims(geo))
    # Sort part axis indices deterministically (smallest dimension first, breaking ties by axis index).
    rank = sorted(range(3), key=lambda k: (p[k], k)).index(axis_idx)
    return stock_asc[rank]


def _back_facing_needed(geo: PartGeometry, key: str) -> bool:
    """Stock is thicker than the part along the op-1 direction: the back must be faced
    to size in a second clamping (op 2), whether or not features sit there."""
    if geo.stock.value not in ("plate", "bar_rect"):
        return False
    i = _NAMES_AX.index(key[1])
    part_t = part_dims(geo)[i]
    return _stock_dim_for_axis(geo, i) > part_t + 0.1


def _has_clamp_flats(geo: PartGeometry) -> bool | None:
    prof = next((f for f in geo.features if f.kind == K.outer_profile), None)
    if prof is None or "clamp_flats" not in prof.params:
        return None
    return prof.params["clamp_flats"] > 0.5


def shop_hold(shop: ShopConfig, wc: WorkCenter, setup: str, geo: PartGeometry):
    """The shop's workholding rule for this setup on this work center and part size, or None."""
    big = max(part_dims(geo))
    for r in getattr(shop, "workholding", None) or []:
        if r.setup != setup or (r.work_center_id and r.work_center_id != wc.id):
            continue
        if r.max_part_mm is not None and big > r.max_part_mm + 1e-9:
            continue
        return r
    return None


def outside_terms(shop: ShopConfig, op: PlannedOp):
    """The shop finish (supplier, lead time, cost) behind an outside op: the one finish on
    its work center, else the one whose keywords the op's text names. None: the shop has
    no terms for it."""
    on_wc = [f for f in getattr(shop, "finishes", None) or [] if f.work_center_id == op.wc.id]
    if len(on_wc) == 1:
        return on_wc[0]
    if on_wc:
        sub = shop.model_copy(update={"finishes": on_wc})
        hit = shop_finish(sub, op.description)
        if hit is not None:
            return hit
        # no keyword in the op's text (stress relief on the heat-treat center): the
        # work center's own finish, the one named as the work center is
        wname = f" {words(op.wc.name)} "
        return next((f for f in on_wc if words(f.name) and f" {words(f.name)} " in wname), None)
    return None


def _workholding(o: PlannedOp, prismatic: bool, flats: bool | None) -> str:
    """How the part is held: the 5-axis on a fixture plate / dovetail, op 1 in a vise on
    the saw-cut stock, op 2 in the vise on parallel flats or in soft jaws on the profile."""
    if o.ctx.get("shop_fixture"):
        return o.ctx["shop_fixture"]
    if o.tag == "mill5":
        return "fixture plate"
    if not prismatic:
        return "vise, V-block on the turned diameter"
    if o.ctx.get("flip"):
        return "soft jaws" if o.ctx.get("soft_jaws") else "vise"
    return "vise"


def plan_setups(geo: PartGeometry, shop: ShopConfig, mill_feats: list[Feature], prismatic: bool, on, need,
                questions: list[str], gblock: list[str], env_dims) -> tuple[list[PlannedOp], list[str]]:
    """Group features into the fewest setups a shop would use.

    * Features reachable from the same side share a setup; edge breaks (chamfers,
      fillets) never open a setup: each goes to a setup whose direction reaches its
      outward normal, vertical ones to the profile (op 1), the rest to hand deburr.
    * A prismatic part from saw stock gets op 1 (main side) and op 2 (flip: face the
      back to thickness, back features), the usual op1 / op2.
    * Side and compound-angle features go into one 5-axis (3+2) setup with the main
      side when the shop has a 5-axis that fits; otherwise one 3-axis setup per side.
    * Workholding the draft cannot know (fixture plate, soft jaws) is flagged.
    Returns (milling ops, edge-break feature ids left to the deburr op)."""
    leaders = [f for f in mill_feats if f.kind not in EDGE_BREAKS]
    breaks = [f for f in mill_feats if f.kind in EDGE_BREAKS]
    groups: dict[str, list[Feature]] = {}
    no_axis: list[Feature] = []
    for f in leaders:
        key = axis_key(f.axis) if f.axis is not None else None
        if key is None:
            no_axis.append(f)
        else:
            groups.setdefault(key, []).append(f)
    need_bulk = prismatic and geo.removed_volume_mm3 > 0
    if not groups and not no_axis and not need_bulk:
        return [], [f.id for f in breaks]  # edge breaks alone never open a setup
    P = _primary_key(geo, groups)
    B = opposite(P)
    # a through hole is drilled from either side: from op 1
    if B in groups:
        thru = [f for f in groups[B] if f.kind == K.through_hole]
        if thru:
            groups.setdefault(P, []).extend(thru)
            groups[B] = [f for f in groups[B] if f.kind != K.through_hole]
            if not groups[B]:
                del groups[B]
    back = need_bulk and _back_facing_needed(geo, P)
    sides = sorted(k for k in groups if is_principal(k) and k not in (P, B))
    if not prismatic and B in groups:
        sides = sorted(sides + [B])  # a turned part indexes round on the 5-axis: no flip needed
    compound = sorted(k for k in groups if not is_principal(k))

    five = None
    if on("five_axis_compound") and (compound or (sides and on("five_axis_consolidate"))):
        if compound:
            five = need("mill_5ax", env_dims, "compound-angle features (5-axis)")
        else:
            five, _why = pick_wc(shop, "mill_5ax", env_dims)  # optional: 3-axis side setups otherwise
    vmc = None
    need_vmc = five is None or back or (B in groups and B not in sides)
    if on("mill_setup_per_axis") and need_vmc:
        vmc = need("mill_3ax", env_dims, "3-axis milling")
    elif need_vmc and not on("mill_setup_per_axis"):
        has_mill = [w.id for w in shop.work_centers if w.kind == "mill_3ax"]
        extra_wc = f" (shop has {', '.join(has_mill)})" if has_mill else ""
        questions.append("Machining rule 'mill_setup_per_axis' is disabled in shop.rules" + extra_wc
                         + ": enable machining rules on the Shop page to generate milling operations.")
        gblock.append("routing incomplete: machining rule 'mill_setup_per_axis' is disabled in shop.rules")

    unassigned: list[Feature] = []
    ops: list[PlannedOp] = []
    # op 1: the main side (on the 5-axis when sides / compound angles ride along)
    op1 = op2 = None
    op1_feats = [f.id for f in groups.get(P, [])]
    if five is not None:
        keys = [P] + sides + compound
        five_feats = [f.id for k in keys for f in groups.get(k, [])]
        if five_feats or need_bulk:
            extra = ", ".join(sides + compound)
            op1 = PlannedOp("mill5", five, "", five_feats)
            op1.ctx["tail"] = f"{P} side and {extra} in one clamping (3+2 indexing)"
            op1.ctx["orientations"] = len(keys)
            rule = shop_hold(shop, five, "five_axis", geo)
            if rule is not None:  # the shop's standing fixture for 3+2 work
                op1.ctx["shop_fixture"] = rule.fixture
            else:
                op1.blockers.append("workholding assumed: part on a fixture plate or dovetail with clearance for the "
                                    f"{extra} faces; confirm the fixture")
    elif vmc is not None and (op1_feats or need_bulk):
        op1 = PlannedOp("mill", vmc, "", op1_feats)
        op1.ctx["tail"] = f"{P} side" + (", face, profile" if prismatic else "")
    if op1 is not None:
        op1.ctx["axis_key"] = P
        ops.append(op1)
    else:
        unassigned += groups.get(P, [])
    # side setups on the 3-axis when there is no 5-axis
    for k in sides:
        if five is not None or k == B:
            continue
        if vmc is None:
            unassigned += groups[k]
            continue
        o = PlannedOp("mill", vmc, "", [f.id for f in groups[k]])
        o.ctx["tail"] = f"{k} side"
        o.ctx["axis_key"] = k
        ops.append(o)
    if five is None:
        unassigned += [f for k in compound for f in groups[k]]
    # op 2: flip to the back
    if back or (B in groups and not (five is not None and B in sides)):
        fs = groups.get(B, [])
        if vmc is None:
            unassigned += fs
        else:
            what = ["face to thickness"] if back else []
            if any(f.kind != K.planar_face for f in fs):
                what.append("back features")
            op2 = PlannedOp("mill", vmc, "", [f.id for f in fs])
            op2.ctx["tail"] = f"{B} side" + ("".join(", " + w for w in what))
            op2.ctx["axis_key"] = B
            op2.ctx["flip"] = True
            if back:
                i = _NAMES_AX.index(P[1])
                op2.ctx["back_skin_mm"] = max((_stock_dim_for_axis(geo, i) - part_dims(geo)[i]) / 2.0, 0.0)
            rule = shop_hold(shop, vmc, "flip", geo) if prismatic and _has_clamp_flats(geo) is False else None
            if rule is not None:  # the shop's default for a flip on the machined profile
                op2.ctx["shop_fixture"] = rule.fixture
                op2.ctx["soft_jaws"] = "soft jaw" in rule.fixture.lower()
            elif prismatic and _has_clamp_flats(geo) is False:
                op2.blockers.append("op 2 holds the part on its machined profile (no parallel flats): soft jaws or "
                                    "a pin fixture through the bores assumed; confirm workholding")
                op2.ctx["soft_jaws"] = True
            ops.append(op2)
    for n, o in enumerate(ops, start=1):
        o.ctx["setup_index"] = n
        o.ctx["workholding"] = hold = _workholding(o, prismatic, _has_clamp_flats(geo))
        head = f"5-axis op {n}" if o.tag == "mill5" else f"Mill op {n}" + (" (flip)" if o.ctx.get("flip") else "")
        o.description = f"{head}, {hold}: {o.ctx['tail']}"
    if unassigned:
        ids = ", ".join(f.id for f in unassigned)
        questions.append(f"Features {ids} have no machining operation.")
        gblock.append(f"routing incomplete: {ids} not assigned to any operation")
    if not ops:
        if no_axis or breaks:
            ids = ", ".join(f.id for f in no_axis + breaks)
            questions.append(f"Features {ids} have no machining operation.")
            gblock.append(f"routing incomplete: {ids} not assigned to any operation")
        return [], []

    # features with no access axis: setup 1, flagged when the axis matters
    if no_axis:
        for f in no_axis:
            ops[0].feature_ids.append(f.id)
            if f.kind in AXIS_REQUIRED:
                ops[0].blockers.append(f"{f.id} ({f.kind.value}) has no access axis; assumed op 1 ({P})")
    # edge breaks follow the setup that reaches them
    dirs = [(o, _vec(o.ctx.get("axis_key", ""))) for o in ops]
    pvec = _vec(P)
    hand: list[str] = []
    for f in breaks:
        n = break_normal(f)
        if n is None:
            ops[0].feature_ids.append(f.id)  # no normal known: made with op 1's tools
            continue
        if pvec is not None and abs(sum(a * b for a, b in zip(n, pvec))) < REACH_MIN:
            ops[0].feature_ids.append(f.id)  # vertical edge: cut with the profile
            continue
        best, score = None, REACH_MIN
        for o, d in dirs:
            cands = [d] if d is not None else []
            if o.tag == "mill5":  # every orientation of the 5-axis setup reaches
                cands += [_vec(k) for k in sides if _vec(k)]
            for dv in cands:
                c = sum(a * b for a, b in zip(n, dv))
                if c > score + 1e-9:
                    best, score = o, c
        if best is None:
            hand.append(f.id)
        else:
            best.feature_ids.append(f.id)

    # bulk removal: op 1 clears the stock, op 2 only faces the back skin
    if need_bulk:
        for o in ops:
            o.ctx["bulk_share"] = 0.0
        ops[0].ctx["bulk_share"] = 1.0
    return ops, hand


# ---------------------------------------------------------------------------
# the rules
# ---------------------------------------------------------------------------

def plan_operations(part: PartInput, geo: PartGeometry, shop: ShopConfig, material: Material | None,
                    material_note: str | None) -> Plan:
    enabled = set(shop.rules) if shop.rules else None

    def on(rule: str) -> bool:
        return enabled is None or rule in enabled

    def weld_on() -> bool:
        # demo_shop().rules does not list a standalone "weld" entry; treat weld as
        # enabled unless shop.rules strips cutting/fab rules (or explicitly opts out).
        if enabled is None or "weld" in enabled:
            return True
        if "no_weld" in enabled:
            return False
        return bool(enabled & {"stock_prep", "sheet_laser_brake"})

    ops: list[PlannedOp] = []
    questions: list[str] = []
    gblock: list[str] = []
    placeholder = material is None
    if material_note:
        questions.append(material_note)
    if material is None:
        # Placeholder for non-material-blocked physics only; draft.py blocks readiness when material_placeholder is True.
        material = next((m for m in shop.materials if m.code == "AL6061-T6"), None) or (
            shop.materials[0] if shop.materials else None)
        if material is not None:
            if not material_note:
                questions.append(
                    f"Material not resolved: assuming {material.code} for provisional physics estimates; confirm material."
                )
        else:
            questions.append("Shop material list is empty: add materials before drafting.")
            gblock.append("routing incomplete: shop material list is empty")
    for w in geo.warnings:
        questions.append(f"Geometry: {w}.")
        gblock.append(f"geometry: {w}")
    doubts = single_body_doubts(part, geo)
    fused = (not geo.is_sheet_metal and fab_bodies(geo) <= 1
             and any(f.kind in (K.gusset, K.weld, K.plate) for f in geo.features))
    # a fused weldment model is routed from what it recognises (plates, gussets, weld
    # beads): those doubts are the route, not a block. The fail-safe stands for the rest
    # (most of the stock machined away, faces no feature claims) and for separate member
    # bodies, whose joints and weld sizes are estimated from contacts.
    explained = [d for d in doubts if fused and (
        "weld called out" in d or "gusset plate(s)" in d or "fillet weld bead(s)" in d)]
    doubts = [d for d in doubts if d not in explained]
    if doubts:
        questions.append("The part may not be one machined body from one stock (" + "; ".join(
            d.split("(", 1)[-1].rstrip(")") for d in doubts) + "): confirm the route.")
        # one reason per line, saying what to decide (not one line flag per symptom)
        tag = "possible weldment / multi-body: route needs engineer"
        gblock.append(f"{tag} (" + "; ".join(d.split(" (", 1)[-1].rstrip(")") for d in doubts)
                      + "): confirm the route (cut, fit up, weld, then machine) and the weld sizes")
    if part.quantity is None:
        questions.append("Lot quantity not given: enter the typical order quantity.")
        gblock.append("lot quantity unknown; setup/fixture plan and history match depend on it")
    elif part.quantity <= 0:
        questions.append(f"Lot quantity {part.quantity} is not valid.")
        gblock.append(f"invalid lot quantity {part.quantity}")

    def need(kind: str, dims, what: str) -> WorkCenter | None:
        wc, why = pick_wc(shop, kind, dims)
        if wc is None:
            questions.append(f"No work center for {what}: {why}.")
            gblock.append(f"routing incomplete: no work center for {what}")
        return wc

    sdims = stock_dims(geo)
    pdims = part_dims(geo)
    feats = list(geo.features)
    used: set[str] = set()
    # a fused weldment model (one body with gussets / weld beads): plates are cut, welded,
    # then only the features the print says are machined after welding are machined
    post = _post_weld(part, feats) if fused else set()

    # ---- stock prep ------------------------------------------------------
    cut_ops: list[PlannedOp] = []
    if geo.is_sheet_metal:
        if on("sheet_laser_brake"):
            wc = need("laser", sdims, "laser cutting the blank")
            if wc is not None:
                lf = [f for f in feats if f.kind in LASER_KINDS]
                op = PlannedOp("laser", wc, "Laser cut blank, holes and cutouts", [f.id for f in lf])
                t = geo.sheet_thickness_mm or min(sdims)
                cd = cutting_data(material) if material else None
                maxt = wc_data(wc).max_sheet_mm.get(cd.group if cd else "", 0.0) if cd else 0.0
                if cd is None or cd.laser_k is None:
                    op.blockers.append(f"{material.code if material else 'material'} is not laser-cut in this shop")
                    questions.append(f"{material.code if material else 'Material'} cannot be laser cut here; "
                                     "choose another cutting method.")
                elif t > maxt:
                    op.blockers.append(f"sheet {t:.1f} mm exceeds {wc.id} capacity {maxt:.0f} mm for {cd.group}")
                    questions.append(f"Sheet thickness {t:.1f} mm is over the laser limit ({maxt:.0f} mm).")
                if geo.sheet_thickness_mm is None:
                    op.blockers.append("sheet thickness not reported by geometry; using smallest stock dimension")
                ga = sheet_gauge_mm(" ".join(x for x in (part.material, getattr(part, "stock", None)) if x),
                                    cd.group if cd else None)
                if ga is not None and ga[1] is not None and abs(ga[1] - t) > max(0.05, 0.05 * ga[1]):
                    op.blockers.append(f"the material calls for {ga[0]} gauge ({ga[1]:.2f} mm) but the model sheet "
                                       f"is {t:.2f} mm: confirm the gauge")
                    questions.append(f"Material says {ga[0]} gauge ({ga[1]:.2f} mm); the model sheet is {t:.2f} mm.")
                op.ctx["thickness"] = t
                odd = [f.id for f in lf if f.params.get("unrecognised")]
                if odd:
                    op.blockers.append(f"through opening(s) {', '.join(odd)} of a shape the geometry does not "
                                       "recognise: cut path and time are from the envelope; confirm on the print")
                cut_ops.append(op)
                used |= {f.id for f in lf}
    elif fab_bodies(geo) > 1 and geo.members:
        plates = [m for m in geo.members if m.kind == "plate"]
        others = [m for m in geo.members if m.kind != "plate"]
        if plates:
            if on("sheet_laser_brake"):
                blank = max((tuple(sorted((m.bbox.max.x - m.bbox.min.x, m.bbox.max.y - m.bbox.min.y,
                                           m.bbox.max.z - m.bbox.min.z), reverse=True)) for m in plates),
                            key=lambda d: d[0] * d[1])
                wc = need("laser", blank, "laser cutting the plate members")
                if wc is not None:
                    lf = [f for f in feats if f.kind in HOLE_KINDS | {K.slot}]
                    op = PlannedOp("laser", wc, f"Laser cut {len(plates)} plate member(s) with their holes",
                                   [f.id for f in lf])
                    op.ctx["thickness"] = max(m.thickness_mm for m in plates)
                    cut_ops.append(op)
                    used |= {f.id for f in lf}
            else:
                questions.append("Fabrication rule 'sheet_laser_brake' is disabled in shop.rules: enable it on the "
                                 "Shop page to include plate laser-cutting operations.")
                gblock.append("routing incomplete: machining rule 'sheet_laser_brake' is disabled in shop.rules")
        if others:
            if on("stock_prep"):
                wc, why = pick_wc(shop, "saw", sdims)
                if wc is not None:
                    cut_ops.append(PlannedOp("stock_saw", wc, f"Saw cut {len(others)} bar / tube member(s)"))
            elif any(w.kind == "saw" for w in shop.work_centers):
                questions.append("Machining rule 'stock_prep' is disabled in shop.rules: enable it on the Shop page "
                                 "to include stock saw-cut operations.")
        if weld_on():
            wc = need("weld", pdims, "welding the members")
            if wc is not None:
                joints = _contacts(geo)
                op = PlannedOp("weld", wc, f"Fit up, tack and weld {len(geo.members)} members ({len(joints)} joint(s))")
                op.ctx["weld_length_mm"] = sum(2 * j[2] for j in joints)
                op.ctx["members"] = len(geo.members)
                op.blockers.append("weld sizes and lengths estimated from member contacts; take them from the "
                                   "weld symbols on the print")
                cut_ops.append(op)
        else:
            questions.append("Fabrication rule 'weld' is disabled in shop.rules: enable it on the Shop page "
                             "to generate weldment assembly operations.")
            gblock.append("routing incomplete: fabrication rule 'weld' is disabled in shop.rules")
    elif fused:
        cut_ops += _fused_weldment(part, geo, shop, material, placeholder, feats, used, post, need, pdims, on,
                                   questions, gblock)
    elif on("stock_prep") and geo.stock.value in ("bar_round", "bar_rect", "plate", "tube"):
        wc, why = pick_wc(shop, "saw", sdims)
        stock_label = "tube" if is_tube_stock(part, geo) else geo.stock.value.replace("_", " ")
        if wc is not None:
            cut_ops.append(PlannedOp("stock_saw", wc, f"Saw cut {stock_label} stock "
                                     f"{' x '.join(f'{x:.0f}' for x in sdims)}"))
        else:
            questions.append(f"Stock {' x '.join(f'{x:.0f}' for x in sdims)} mm does not fit the saw: "
                             "order stock cut to size?")
    elif not on("stock_prep") and geo.stock.value in ("bar_round", "bar_rect", "plate", "tube"):
        if any(w.kind == "saw" for w in shop.work_centers):
            questions.append("Machining rule 'stock_prep' is disabled in shop.rules: enable it on the Shop page "
                             "to include stock saw-cut operations.")
    ops += cut_ops
    qt = _qt_clause(part.material)
    if qt and on("outside_finish") and not geo.is_sheet_metal:
        wc = next((w for w in shop.work_centers if w.id == "OSP-HT" and fits(w, sdims)), None) or next(
            (w for w in shop.work_centers if w.kind == "outside" and "heat" in w.name.lower() and fits(w, sdims)),
            None)
        if wc is None:
            questions.append("No outside-processing work center for heat treat: add the supplier process.")
            gblock.append(f"routing incomplete: no work center for heat treat {qt}")
        else:
            sf = shop_finish(shop, qt)  # the shop's own heat-treat process for this spec
            swc = next((w for w in shop.work_centers if sf and w.id == sf.work_center_id and fits(w, sdims)), None)
            if sf is not None and swc is not None:
                op = PlannedOp("outside" if swc.kind == "outside" else "wash", swc,
                               f"{'Outside processing: ' if swc.kind == 'outside' else ''}{sf.name}, {qt} "
                               "(sawn blank, before machining)")
            else:
                op = PlannedOp("outside", wc, f"Outside processing: heat treat, {qt} (sawn blank, before machining)")
                op.blockers.append(f"heat treat: {qt} is drafted on the sawn blank before machining; if the bar is "
                                   "bought pre-hardened, delete this operation (or add the shop's heat-treat "
                                   "process to its finishes)")
            ops.append(op)

    # ---- turning ---------------------------------------------------------
    machining: list[PlannedOp] = []
    if geo.is_rotational and not geo.is_sheet_metal and not on("turn_rotational"):
        questions.append("Machining rule 'turn_rotational' is disabled in shop.rules: enable machining rules on "
                         "the Shop page to generate turning operations.")
        gblock.append("routing incomplete: machining rule 'turn_rotational' is disabled in shop.rules")
    if geo.is_rotational and on("turn_rotational") and not geo.is_sheet_metal:
        ax = rotation_axis(geo)
        tf = []
        for f in feats:
            if f.id in used:
                continue
            if f.kind == K.turned_diameter:
                tf.append(f)
            elif f.kind in (K.chamfer, K.fillet, K.planar_face) and (f.axis is None or _parallel(ax, f.axis)):
                tf.append(f)
            elif f.kind in HOLE_KINDS and _parallel(ax, f.axis) and _on_axis(geo, ax, f.location):
                tf.append(f)
            elif f.kind == K.step and _parallel(ax, f.axis):
                tf.append(f)
        wc = need("lathe", pdims, "turning")
        if wc is not None:
            ends = _turned_ends(geo, ax, tf)
            if ends is not None and not wc_data(wc).sub_spindle:
                # both ends turned: op 1 turns one end, the part is flipped, op 2 the other
                (a, sa), (b, sb) = ends
                for k, (fs, share, what) in enumerate(((a, sa, "first end"), (b, sb, "flip, second end")), 1):
                    op = PlannedOp("turn", wc, f"Turn op {k} ({what}): OD, face, center", [f.id for f in fs])
                    op.ctx["bulk_share"] = share
                    op.ctx["axis"] = ax
                    machining.append(op)
            else:
                op = PlannedOp("turn", wc, "Turn OD, face, drill on center" if tf else "Turn and face",
                               [f.id for f in tf])
                op.ctx["bulk"] = True
                op.ctx["axis"] = ax
                machining.append(op)
            used |= {f.id for f in tf}

    # ---- milling: the fewest setups a shop would use ----------------------
    mill_feats = [f for f in feats if f.id not in used and f.kind not in (K.bend, K.gusset, K.weld, K.plate)
                  and not (geo.is_sheet_metal and f.kind == K.chamfer)
                  and not (fab_bodies(geo) > 1 and f.kind in (K.planar_face, K.outer_profile, K.chamfer,
                                                              K.fillet))
                  and not (fused and f.id not in post)]
    prismatic = not geo.is_sheet_metal and not machining and fab_bodies(geo) <= 1 and not fused
    mill_ops, deburr_feats = plan_setups(geo, shop, mill_feats, prismatic, on, need, questions, gblock,
                                         pdims if machining or fused else stock_dims(geo))
    for o in mill_ops:
        if fused:  # held on the welded base plate, not on a turned diameter
            hold = "clamped on the base plate (angle plate or weld fixture)"
            cur_hold = o.ctx.get("workholding")
            if o.description:
                body = o.description[0].lower() + o.description[1:]
                if isinstance(cur_hold, str) and cur_hold:
                    body = body.replace(cur_hold, hold)
                o.description = f"Post-weld {body}"
            else:
                o.description = f"Post-weld machining, {hold}"
            o.ctx["workholding"] = hold
    machining += mill_ops
    ops += machining

    # ---- forming ---------------------------------------------------------
    bends = [f for f in feats if f.kind == K.bend]
    if bends:
        if not geo.is_sheet_metal:
            questions.append("Bends found on a part that is not sheet metal; check the geometry.")
            gblock.append("bend features on a non-sheet part")
        elif on("sheet_laser_brake"):
            wc = need("brake", sdims, "press brake forming")
            if wc is not None:
                op = PlannedOp("brake", wc, f"Form {len(bends)} bend(s)", [f.id for f in bends])
                op.ctx["thickness"] = geo.sheet_thickness_mm or min(sdims)
                ops.append(op)

    # ---- deburr + wash ---------------------------------------------------
    cutting = [o for o in ops if o.tag in ("laser", "turn", "mill", "mill5", "weld")]
    if cutting and on("deburr_after_cut"):
        wc = need("deburr", pdims, "deburr")
        if wc is not None:
            chamfers = [f.id for f in feats if geo.is_sheet_metal and f.kind == K.chamfer]
            hand = [fid for fid in deburr_feats if fid not in chamfers]
            what = (", sheet edge breaks" if chamfers else "") + (", hand-break edges no setup reaches" if hand else "")
            ops.append(PlannedOp("deburr", wc, "Deburr all edges" + what, chamfers + hand))
    fin = parse_finish(part.finish)
    if part.finish is None:
        questions.append("Finish not specified: routing assumes no coating or heat treatment.")
    if cutting and on("wash"):
        wc = need("finish", pdims, "wash")
        if wc is not None:
            op = PlannedOp("wash", wc, "Wash and dry" + (", bead blast" if fin["bead_blast"] else ""))
            op.ctx["bead_blast"] = fin["bead_blast"]
            ops.append(op)
    elif fin["bead_blast"]:
        wc = need("finish", pdims, "bead blast")
        if wc is not None:
            op = PlannedOp("wash", wc, "Bead blast")
            op.ctx["bead_blast"] = True
            ops.append(op)

    # ---- outside processing, press-in hardware ---------------------------
    if "induction" in (part.material or "").lower() and not fin["induction_harden"]:
        fin["induction_harden"] = True
        fin["src"]["induction_harden"] = part.material
    press = _press_op(part, geo, fin, on, need, pdims)
    if press is not None and fin["hardware_first"]:
        ops.append(press)
    if on("outside_finish"):
        cd = cutting_data(material) if material is not None and not placeholder else None
        for flag, wid, what in OUTSIDE:
            if not fin[flag] or (flag == "heat_treat" and (qt or (fused and _stress_text(part)))):
                continue  # placed already: on the blank (Q&T) or after welding (stress relief)
            wc = next((w for w in shop.work_centers if w.id == wid and fits(w, pdims)), None)
            if wc is None:
                wc = next((w for w in shop.work_centers if w.kind == "outside" and what.split()[0] in w.name.lower()
                           and fits(w, pdims)), None)
            if wc is None:
                questions.append(f"No outside-processing work center for {what}: add the supplier process.")
                gblock.append(f"routing incomplete: no work center for {what}")
                continue
            src = fin["src"].get(flag) or part.finish or what
            op = PlannedOp("outside", wc, f"Outside processing: {what} ({src})")
            bad = _unsuited(flag, cd)
            if bad:
                op.blockers.append(f"{what} is called for but {material.code} {bad}: change the finish or the "
                                   "material")
                questions.append(f"Finish '{src}' asks for {what}, which does not suit {material.code}.")
            if flag == "heat_treat":
                op.blockers.append("heat treat: decide when it is done (before finish machining, or after with a "
                                   "grind allowance) and the hardness to call out")
            ops.append(op)
    if press is not None and not fin["hardware_first"]:
        ops.append(press)
    for tok in fin["unknown"]:
        sf = shop_finish(shop, tok)  # a finish the shop's Finishes table routes (mfgr.shopconf)
        swc = next((w for w in shop.work_centers if sf and w.id == sf.work_center_id and fits(w, pdims)), None)
        if sf is not None and swc is not None:
            out_ = swc.kind == "outside"
            ops.append(PlannedOp("outside" if out_ else "wash", swc,
                                 f"{'Outside processing: ' if out_ else ''}{sf.name} ({tok})"))
            continue
        # a question for the engineer, not a flag on every line: the route is otherwise sound
        questions.append(f"Finish '{tok}' is not a process this shop routes: add it as an outside operation "
                         "or correct the finish.")

    # ---- inspection -----------------------------------------------------
    tight = [f for f in feats if (hb := half_band(f)) is not None and hb <= CMM_HALF_BAND_MM + 1e-12]
    if on("inspect_after_critical"):
        out: list[PlannedOp] = []
        for o in ops:
            out.append(o)
            if o.tag not in ("turn", "mill", "mill5", "laser", "brake"):
                continue
            crit = [fid for fid in o.feature_ids
                    if (f := _feat(geo, fid)) is not None and (hb := half_band(f)) is not None
                    and hb <= CRITICAL_HALF_BAND_MM + 1e-12]
            if crit:
                wc = need("inspect", pdims, "in-process inspection")
                if wc is not None:
                    ip = PlannedOp("inspect_inproc", wc, f"In-process inspect after {o.wc.id}: {', '.join(crit)}",
                                   list(crit))
                    ip.ctx["after"] = o
                    out.append(ip)
        ops = out
    if tight and on("cmm_tight_tolerance"):
        wc = need("cmm", pdims, "CMM inspection of tolerances at or under +/-0.025 mm")
        if wc is not None:
            ops.append(PlannedOp("cmm", wc, f"CMM inspect {len(tight)} tight feature(s)", [f.id for f in tight]))
    if on("final_inspect"):
        wc = need("inspect", pdims, "final inspection")
        if wc is not None:
            ops.append(PlannedOp("inspect_final", wc, "Final inspection"))
    if on("pack"):
        wc = need("pack", pdims, "pack")
        if wc is not None:
            ops.append(PlannedOp("pack", wc, "Pack"))

    # dedupe questions, keep order
    seen: set[str] = set()
    qs = [q for q in questions if not (q in seen or seen.add(q))]
    confirmations: list[str] = []
    if explained:
        if any(o.tag == "weld" for o in ops):
            confirmations.append(WPS_CONFIRM)
        else:  # the route has no weld op (no weld cell): the fail-safe stands
            gblock.append("possible weldment / multi-body: route needs engineer (" + "; ".join(
                d.split(" (", 1)[-1].rstrip(")") for d in explained) + "): no weld operation in the route")
    for o in ops:
        if o.tag == "outside":
            o.ctx["terms"] = outside_terms(shop, o)
    return Plan(ops=ops, questions=qs, global_blockers=gblock, material=material, material_placeholder=placeholder,
                confirmations=confirmations)


# outside processes in shop order: hardening, then grinding, then coatings
OUTSIDE: tuple[tuple[str, str, str], ...] = (
    ("heat_treat", "OSP-HT", "heat treat"),
    ("induction_harden", "OSP-IH", "induction harden"),
    ("grind", "OSP-GRIND", "cylindrical grind"),
    ("chem_film", "OSP-CHEM", "chem film"),
    ("anodize", "OSP-ANOD", "anodize"),
    ("passivate", "OSP-PASS", "passivate"),
    ("zinc", "OSP-ZINC", "zinc plate"),
    ("black_oxide", "OSP-BOX", "black oxide"),
    ("powder_coat", "OSP-PCOAT", "powder coat"),
    ("paint", "OSP-PAINT", "paint / primer"),
)


def _unsuited(flag: str, cd) -> str | None:
    """Why the material does not take the process, or None (None too when unknown)."""
    if cd is None:
        return None
    g = cd.group
    if flag == "anodize" and not cd.anodizable:
        return "is not normally anodized"
    if flag == "heat_treat" and not cd.heat_treatable:
        return "is not normally heat treated"
    if flag == "induction_harden" and (g != "steel" or not cd.heat_treatable):
        return "is not an induction-hardening steel"
    if flag == "chem_film" and g != "aluminum":
        return "is not aluminium (chem film is an aluminium conversion coat)"
    if flag == "passivate" and g not in ("stainless", "titanium"):
        return "is not stainless (passivation is for stainless steel)"
    if flag in ("zinc", "black_oxide") and g not in ("steel", "stainless"):
        return "is not a steel"
    return None


HW_WORDS = ("pem", "press-in", "press in", "self-clinch", "clinch nut", "clinch stud")
PEM_HOLE_KINDS = ("through_hole", "blind_hole")


def _press_op(part: PartInput, geo: PartGeometry, fin: dict, on, need, pdims) -> PlannedOp | None:
    """Install press-in (self-clinching) hardware: one insert per model hole sized to a
    print requirement that names the hardware ("PEM CLS-M3 hole dia 4.22 +0.08/-0")."""
    texts = [part.finish or "", *part.notes, *(r.feature for r in part.requirements)]
    if not (fin["hardware"] or any(w in t.lower() for t in texts for w in HW_WORDS)) or not on("hardware_insert"):
        return None
    wc = need("press", pdims, "installing press-in hardware")
    if wc is None:
        return None
    holes: list[str] = []
    types: list[str] = []
    for r in part.requirements:
        low = r.feature.lower()
        if r.unit != "mm" or not any(w in low for w in HW_WORDS):
            continue
        lo, hi = r.nominal - r.minus - 0.02, r.nominal + r.plus + 0.02
        hit = [f.id for f in geo.features if f.kind.value in PEM_HOLE_KINDS and f.id not in holes
               and lo <= f.params.get("diameter", -1.0) <= hi]
        if hit:
            m = re.search(r"(?:pem|press-in|self-clinching)\s+([a-z0-9-]+)", low)
            types.append((m.group(1).upper() if m else r.feature) + f" x{len(hit)}")
            holes += hit
    desc = (f"Install press-in hardware: {len(holes)} insert(s) ({', '.join(types)})" if holes
            else "Install press-in hardware")
    op = PlannedOp("press", wc, desc, holes)
    op.ctx["inserts"] = len(holes)
    op.ctx["insert_types"] = max(len(types), 1)
    if not holes:
        op.blockers.append("press-in hardware is called for but no model hole matches an insert hole size on the "
                           "print: enter the insert part numbers and how many of each")
    return op


_QT_RE = re.compile(r"\b(q\s*&\s*t|q\s*\+\s*t|\+\s*qt|quench(?:ed)?\s+(?:and|&)\s+temper(?:ed)?|hardened and "
                    r"tempered)\b(?:\s*(\d+\s*-\s*\d+\s*hrc))?", re.I)


def _qt_clause(material: str | None) -> str | None:
    """"Q&T 28-32 HRC" in the material text: the stock is quenched and tempered. Drafted
    as an outside heat treat of the blank (pre-hardened bar is the engineer's call)."""
    if not material or re.search(r"pre-?hard", material, re.I):
        return None
    m = _QT_RE.search(material)
    if not m:
        return None
    return "quench and temper" + (f" to {m.group(2).replace(' ', '').upper()}" if m.group(2) else "")


def _turned_ends(geo: PartGeometry, ax, tf: list[Feature]):
    """A part turned at both ends (a face or chamfer at each end of the axis, a shoulder
    between): the features of each end, split at the largest diameter (which goes with
    the first end), with each end's share of the stock removal. None: one end only."""
    k = max(range(3), key=lambda i: abs(ax[i]))
    lo, hi = _xyz(geo.bbox.min)[k], _xyz(geo.bbox.max)[k]
    span = hi - lo
    if span <= 0:
        return None
    pos = {f.id: _xyz(f.location)[k] for f in tf if f.location is not None}
    tds = [f for f in tf if f.kind == K.turned_diameter and f.id in pos]
    if len(tds) < 3:
        return None
    big = max(tds, key=lambda f: (f.params.get("diameter", 0.0), -abs(pos[f.id] - (lo + hi) / 2)))
    split = pos[big.id]
    near_lo = any(pos.get(f.id, 1e9) - lo < 0.15 * span for f in tf if f.kind in (K.planar_face, K.chamfer))
    near_hi = any(hi - pos.get(f.id, -1e9) < 0.15 * span for f in tf if f.kind in (K.planar_face, K.chamfer))
    if not (near_lo and near_hi):
        return None
    a = [f for f in tf if pos.get(f.id, lo) <= split]
    b = [f for f in tf if pos.get(f.id, lo) > split]
    if not b:
        return None
    share = (split - lo) / span
    return (a, share), (b, 1.0 - share)


def _xyz(p) -> tuple[float, float, float]:
    return (p.x, p.y, p.z)


def _stress_text(part: PartInput) -> str | None:
    for t in [part.finish or "", *part.notes]:
        if re.search(r"stress[- ]reli", t, re.I):
            return t
    return None


def _post_weld(part: PartInput, feats: list[Feature]) -> set[str]:
    """Features machined after welding: the holes a print requirement sizes and calls
    "after welding", or holds to +/-0.05 or tighter (a fit cannot be laser cut)."""
    out: set[str] = set()
    for r in part.requirements:
        low = r.feature.lower()
        after = "after weld" in low
        fit = r.unit == "mm" and (r.plus + r.minus) / 2 <= CRITICAL_HALF_BAND_MM + 1e-12 and r.nominal > 0
        if not (after or fit) or not re.search(r"\b(bore|hole|dia)", low):
            continue
        for f in feats:
            if f.kind in HOLE_KINDS and abs(f.params.get("diameter", -1.0) - r.nominal) <= 0.05:
                out.add(f.id)
    return out


def _fused_weldment(part, geo, shop, material, placeholder, feats, used, post, need, pdims, on, questions, gblock):
    """Cut the plates (laser, else saw), fit up and weld them, stress relieve when the
    print says so. Holes and slots not machined after welding are cut with the plates."""
    out: list[PlannedOp] = []
    gus = [f for f in feats if f.kind == K.gusset]
    beads = [f for f in feats if f.kind == K.weld]
    n = 2 + len(gus) if gus else 2
    t = max([f.params.get("thickness", 0.0) for f in gus] + [geo.sheet_thickness_mm or 0.0])
    cd = cutting_data(material) if material is not None else None
    cut = [f for f in feats if f.kind in HOLE_KINDS | {K.slot} and f.id not in post]
    sdims = stock_dims(geo)
    sdims_desc = sorted(sdims, reverse=True)
    plate_t = max(t, min(sdims) if not gus else t)
    plate_dims = (sdims_desc[0], sdims_desc[1], plate_t)
    wc: WorkCenter | None = None
    if cd is not None and cd.laser_k is not None:
        lasers = [
            w for w in shop.work_centers
            if w.kind == "laser" and fits(w, plate_dims)
            and plate_t <= wc_data(w).max_sheet_mm.get(cd.group, 0.0) + 1e-9
        ]
        if lasers:
            lasers.sort(key=lambda w: (w.machine_rate_per_hr, math.prod(w.max_envelope_mm), w.id))
            wc = lasers[0]
    if wc is not None:
        op = PlannedOp("laser", wc, f"Laser cut {n} plate member(s) with their holes and slots"
                       + (f" ({len(gus)} gusset(s))" if gus else ""), [f.id for f in cut])
        op.ctx["thickness"] = plate_t
        out.append(op)
        used |= {f.id for f in cut}
    else:
        _, laser_why = pick_wc(shop, "laser", plate_dims)
        wc, saw_why = pick_wc(shop, "saw", sdims)
        if wc is not None:
            out.append(PlannedOp("stock_saw", wc, f"Saw cut {n} plate member(s)"))
        else:
            if laser_why is None and cd is not None and cd.laser_k is not None:
                laser_why = f"plate thickness {plate_t:g} mm exceeds laser capacity for {cd.group}"
            elif laser_why is None:
                laser_why = f"{material.code if material else 'material'} is not laser-cut"
            questions.append(
                f"No work center for cutting the weldment plates (laser: {laser_why}; saw: {saw_why})."
            )
            gblock.append(f"routing incomplete: no work center for cutting the weldment plates ({saw_why})")
    wc = need("weld", pdims, "welding the plates")
    if wc is not None:
        length = sum(f.params.get("length", 0.0) for f in beads) or sum(
            2 * max((v for k, v in f.params.items() if k.startswith("leg_") and not k.endswith("_end") and v is not None),
                    default=0.0)
            for f in gus)
        op = PlannedOp("weld", wc, f"Fit up, tack and weld {n} plates ({len(beads) or 'all'} fillet weld(s))",
                       [f.id for f in beads + gus])
        op.ctx["weld_length_mm"] = length
        op.ctx["members"] = n
        if not any("weld" in r.feature.lower() for r in part.requirements):
            op.blockers.append("weld sizes not on the print: take them from the weld symbols")
        out.append(op)
        used |= {f.id for f in beads + gus}
    st = _stress_text(part)
    if st and on("outside_finish"):
        ht = next((w for w in shop.work_centers if w.id == "OSP-HT" and fits(w, pdims)), None) or next(
            (w for w in shop.work_centers if w.kind == "outside" and "heat" in w.name.lower() and fits(w, pdims)),
            None,
        )
        if ht is not None:
            out.append(PlannedOp("outside", ht, "Outside processing: stress relieve after welding, before "
                                 f"machining ({st})"))
        else:
            questions.append(
                f"Stress relief ('{st}') required after welding, but no fitting heat-treat work center is "
                "available: add the supplier process or a larger furnace."
            )
            gblock.append("routing incomplete: no fitting work center for post-weld stress relief")
    return out


def _feat(geo: PartGeometry, fid: str) -> Feature | None:
    for f in geo.features:
        if f.id == fid:
            return f
    return None
