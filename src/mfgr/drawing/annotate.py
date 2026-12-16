"""Decide WHAT goes on the drawing: dimensions, callouts and notes, each with the
values it displays so inspection characteristics can bind to them by number.

Rules (ASME Y14.5 style):
- every dimension is taken from geometry the view shows as visible lines;
- each size appears once (no duplicates); overall sizes sit outermost;
- hole positions are baseline (<= 3 unique positions per axis) or ordinate
  dimensions from the datum corner of the view that shows the holes as circles;
- holes, pockets, bends get leader callouts in standard form.
"""

from __future__ import annotations

from mfgr.inspection.tolerances import design_value

import logging
import math
import re
from dataclasses import dataclass, field

import numpy as np

from mfgr.model import Feature, FeatureKind, PartGeometry

from .fmt import num, tol_suffix, value_text
from .views import View, ViewCircle, find_circle, is_diameter_sweep, obb_axes, planar_face_alignment

_log = logging.getLogger(__name__)

DIA = "Ø"
CBORE = "⌴"
CSINK = "⌵"
DEPTH = "↧"


def _odd_step(ft: Feature) -> bool:
    """A step face that is not a rectangle (its area short of length x width)."""
    if ft.kind != FeatureKind.step:
        return False
    L, W, A = (ft.params.get(k) or 0 for k in ("length", "width", "area"))
    return L > 0 and W > 0 and 0 < A < 0.97 * L * W


@dataclass
class Val:
    nominal: float
    unit: str = "mm"
    feature_ids: tuple[str, ...] = ()
    generic: bool = False  # an overall size: may bind to characteristics without a feature
    prefix: str = ""
    chars: list = field(default_factory=list)  # bound Characteristic objects
    no_tol: bool = False  # thread sizes etc.: the class, not a +/- tolerance, applies
    ref: bool = False
    kind: str = "linear"  # linear | edge | bend: which general-tolerance row covers it
    waxis: str = ""  # world axis a position/size runs along (binds "position X" to an X value)
    remain: float | None = None  # shown as remain - nominal (a keyseat depth as t1 from the far side)
    role: str = ""  # pitch | pcd | pattern | angle: what a pattern value locates (binding by meaning)
    basic: bool = False  # a basic location inside a callout line: drawn in its own frame
    # what the value measures, as the plan's Measure says it (drawing v2 binds on these,
    # never on the number): quantity size|location|pitch|thread, what diameter|length|...,
    # from_ref the datum letter or face ('-x') a location runs from
    quantity: str = ""
    what: str = ""
    from_ref: str = ""
    unplanned: bool = False  # no plan row measures it: shown as a reference '(x)' unless basic
    shares: str = ""  # the row another callout carries for this one too (a row split over callouts)

    def render(self) -> str:
        t = self._text()
        # a basic location in a callout line ("EQ SP ON [Ø95] PCD") carries its own frame;
        # a value an engineer tolerance is bound to is never basic
        return f"│ {t} │" if self.basic and not self.chars else t

    def _text(self) -> str:
        th = thread_of(self.chars[0]) if self.chars else None
        if th:
            return th  # a thread is called out by its designation; the gauge is the tolerance
        if self.remain is not None:
            t = self.prefix + value_text(round(self.remain - self.nominal, 4), self.unit)
            if self.chars and not self.ref:
                c = self.chars[0]
                # depth +a/-b from the surface is -a/+b on the remaining size
                remain_plus, remain_minus = c.minus, c.plus
                t += tol_suffix(self.remain - self.nominal, remain_plus, remain_minus, self.unit, "explicit")
            return t
        if (not self.chars and not self.ref and self.unit == "mm"
                and abs(self.nominal * 100 - round(self.nominal * 100)) > 1e-6):
            # a size the model gives to more decimals than any design value has (a
            # bounding size of an odd-shaped pocket, a computed coordinate) and the plan
            # does not check: shown for reference, rounded, never as a requirement
            return f"({self.prefix}{value_text(round(self.nominal, 1), self.unit)})"
        shown = self.nominal
        if self.chars and abs(self.chars[0].nominal - self.nominal) < 0.006:
            shown = self.chars[0].nominal  # the plan's design value, not the model's float
        t = self.prefix + value_text(shown, self.unit)
        if self.chars and not self.no_tol and not self.ref:
            c = self.chars[0]
            fit = fit_of(c)
            if fit:
                # ISO fit with its limits, e.g. "Ø25 H7 (+0.021/0)"
                lim = tol_suffix(self.nominal, c.plus, c.minus, self.unit, "explicit").strip()
                t += f" {fit} ({lim})"
            else:
                t += tol_suffix(self.nominal, c.plus, c.minus, self.unit, self.kind)
        return t


_ISO_FIT_LETTERS = frozenset({
    "A", "B", "C", "CD", "D", "E", "EF", "F", "FG", "G", "H", "J", "JS",
    "K", "M", "N", "P", "R", "S", "T", "U", "V", "X", "Y", "Z", "ZA", "ZB", "ZC",
    "a", "b", "c", "cd", "d", "e", "ef", "f", "fg", "g", "h", "j", "js",
    "k", "m", "n", "p", "r", "s", "t", "u", "v", "x", "y", "z", "za", "zb", "zc",
})
_FIT_NON_FIT_CONTEXT = re.compile(r"\b(?:radius|radii|fillet|chamfer|edge|temper|tap|tool)\b", re.I)
FIT_RE = re.compile(r"(?:^|[\s\[])([A-Za-z]{1,2}\d{1,2})\]?$")  # "... H7" or "... [Shaft bore dia H7]"
THREAD_RE = re.compile(r"\bthread (M\d+(?:\.\d+)?(?:\s*[xX]\s*\d+(?:\.\d+)?)?(?:-\w+)?)", re.IGNORECASE)


def thread_of(c) -> str | None:
    """'M30X1.5-6g' when the characteristic is a thread on a turned diameter."""
    m = THREAD_RE.search(c.description)
    if not m or c.plus or c.minus:
        return None
    s = m.group(1).replace(" ", "")
    head, _, cls = s.partition("-")
    return head.upper() + (f"-{cls}" if cls else "")


def fit_of(c) -> str | None:
    """The ISO fit designation the plan carries at the end of the description ('... H7')."""
    desc = c.description.strip()
    m = FIT_RE.search(desc)
    if not m:
        return None
    code = m.group(1)
    parts = re.match(r"^([A-Za-z]{1,2})(\d{1,2})$", code)
    if not parts:
        return None
    letters, grade_str = parts.group(1), parts.group(2)
    if grade_str.startswith("0") or letters not in _ISO_FIT_LETTERS:
        return None
    grade = int(grade_str)
    # not a feature id / thread size / radius / chamfer / temper token (e.g. M6, R3, C2, T4)
    if letters.upper() == "M" or not (4 <= grade <= 13):
        return None
    if letters in ("F", "C", "R", "T") and grade < 6:
        return None
    if letters in ("F", "C") and grade >= 10:
        return None
    if _FIT_NON_FIT_CONTEXT.search(desc) and letters in ("R", "r", "C", "c", "T", "t", "F", "f"):
        return None
    return code


Part = "str | Val"


@dataclass
class Ann:
    id: str
    kind: str  # linear | ordinate | callout | note
    view: str | None
    lines: list[list]  # list of lines, each a list of str | Val
    # linear
    orient: str = "h"
    side: str = "bottom"
    p1: tuple[float, float] = (0.0, 0.0)
    p2: tuple[float, float] = (0.0, 0.0)
    r1: float = 0.0  # model radius around p1 the extension line must clear
    r2: float = 0.0
    rank: int = 1  # 0 positions, 1 features, 2 overall (outermost)
    omittable: bool = False
    ref: bool = False
    basic: bool = False  # locates a true-position feature: drawn in a basic-dimension frame
    # ordinate
    axis: str = "x"
    datum: float = 0.0
    # callout
    target: tuple[float, float] = (0.0, 0.0)
    target_r: float = 0.0
    edge_snap: bool = False  # leader arrow stops on the first visible edge (pockets, slots)
    edge_dir: tuple[float, float] | None = None  # datum tip: the edge the triangle stands on (view axes)
    notes: list[str] = field(default_factory=list)  # reasons attached to this annotation
    extra_chars: list = field(default_factory=list)  # characteristics shown by a note line
    extra_targets: list = field(default_factory=list)  # callout: more leaders from the elbow (same view)
    overall_linear: Ann | None = None  # original overall linear dim when promoted to ordinate

    def values(self) -> list[Val]:
        return [p for ln in self.lines for p in ln if isinstance(p, Val)]

    def _part(self, p) -> str:
        if not isinstance(p, Val):
            return p
        t = p.render()
        if (p.unplanned and not p.chars and not p.basic and not self.basic and not self.ref
                and not t.startswith("(")):
            return f"({t})"  # a value no plan row inspects: reference, never a silent requirement
        return t

    def text_lines(self) -> list[str]:
        vals = self.values()
        orig_self_ref = self.ref
        orig_val_refs = [v.ref for v in vals]
        try:
            if self.basic:
                # basic (boxed) and reference (parenthesised) never together: a frame controls it
                self.ref = False
                for v in vals:
                    v.ref = False
            out = []
            for ln in self.lines:
                s = "".join(self._part(p) for p in ln)
                out.append(s)
            if self.ref and out:
                for v in vals:
                    v.ref = True
                out = ["".join(self._part(p) for p in ln) for ln in self.lines]
                out[0] = f"({out[0]})"
            return out
        finally:
            self.ref = orig_self_ref
            for v, was_ref in zip(vals, orig_val_refs):
                v.ref = was_ref

    def text(self) -> str:
        return " ".join(self.text_lines())

    @property
    def char_ids(self) -> list[str]:
        ids = [c.id for c in self.extra_chars]
        for v in self.values():
            for c in v.chars:
                if c.id not in ids:
                    ids.append(c.id)
        return sorted(ids)


# ---------- helpers ----------

def P(params: dict, *names: str) -> float | None:
    for n in names:
        if n in params and params[n] is not None:
            return float(params[n])
    return None


def principal(v) -> int:
    a = np.abs(np.asarray(v, dtype=float))
    return int(np.argmax(a))


AXES = [np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0])]


HOLE_KINDS: tuple[FeatureKind, ...] = tuple(
    k for k in FeatureKind if "hole" in k.value or k.value in ("counterbore", "countersink", "tapped_hole")
)
HOLE_KINDS_ALL: tuple[str, ...] = tuple(k.value for k in HOLE_KINDS)


@dataclass
class Orientation:
    A: np.ndarray
    V: np.ndarray
    family: str  # prismatic | rotational | sheet


def choose_orientation(geo: PartGeometry, shape=None) -> Orientation:
    size = np.array(geo.bbox.size)
    feats = geo.features
    if shape is not None and not geo.is_rotational:
        obb = obb_axes(shape)
        if obb is not None:
            e0, e1, e2, spans = obb
            a0 = max(abs(float(e0 @ ax)) for ax in AXES)
            a1 = max(abs(float(e1 @ ax)) for ax in AXES)
            aabb_vol = max(float(size[0] * size[1] * size[2]), 1e-6)
            obb_vol = max(float(spans[0] * spans[1] * spans[2]), 1e-6)
            # Only switch from canonical world axes when the part is genuinely tilted/swept
            # (e.g. swept skins, canted ribs): if planar faces dominate, require OBB axes to
            # align strictly better with the planar faces than world XYZ does.
            if min(a0, a1) < 0.96 or (obb_vol < 0.72 * aabb_vol and min(a0, a1) < 0.995):
                world_align, planar_frac = planar_face_alignment(shape, AXES)
                obb_align, _ = planar_face_alignment(shape, (e0, e1, e2))
                is_thin_panel = bool(geo.is_sheet_metal or (spans[2] < 0.15 * max(spans[0], 1e-6)))
                use_obb = (
                    (is_thin_panel and (world_align is None or planar_frac < 0.30))
                    or (obb_align is not None and world_align is not None and obb_align > world_align + 0.04)
                )
                if use_obb:
                    fam = "sheet" if (geo.is_sheet_metal or (spans[2] < 0.08 * max(spans[0], 1e-6))) else "prismatic"
                    return Orientation(e0, e1, fam)
    if geo.is_rotational:
        turned = [f for f in feats if f.kind == FeatureKind.turned_diameter and f.axis]
        ax = principal([turned[0].axis.x, turned[0].axis.y, turned[0].axis.z]) if turned else int(np.argmax(size))
        others = [i for i in range(3) if i != ax]
        v = 2 if 2 in others else others[-1]
        # cross holes should show as circles in the front view (there is no top view)
        # keyseats first: the key face is what the front view must show
        cross = [principal([f.axis.x, f.axis.y, f.axis.z]) for f in feats
                 if f.axis is not None and f.kind == FeatureKind.slot and f.params.get("keyway")
                 and not f.params.get("internal")]
        cross += [principal([f.axis.x, f.axis.y, f.axis.z]) for f in feats
                  if f.axis is not None and f.kind in HOLE_KINDS_ALL]
        cross = [k for k in cross if k != ax]
        # a bored part is drawn with a full section through the axis (drawing.section):
        # then the radial holes and the bore keyway stand vertical, so the cut shows them
        internal = [f for f in feats if f.axis is not None and (
            (f.kind in HOLE_KINDS_ALL and principal([f.axis.x, f.axis.y, f.axis.z]) == ax) or
            (f.kind == FeatureKind.slot and (f.params.get("groove") or f.params.get("internal"))))]
        ext_key = any(f.kind == FeatureKind.slot and f.params.get("keyway") and not f.params.get("internal")
                      for f in feats)
        radial = [f for f in feats if f.axis is not None and f.location is not None and (
            (f.kind == FeatureKind.slot and f.params.get("keyway") and f.params.get("internal")) or
            f.kind in HOLE_KINDS_ALL) and principal([f.axis.x, f.axis.y, f.axis.z]) != ax]
        if internal and not ext_key and radial:
            f0 = radial[0]
            v = principal([f0.axis.x, f0.axis.y, f0.axis.z])
            c = np.array(geo.bbox.center) if hasattr(geo.bbox, "center") else (
                np.array([geo.bbox.min.x + geo.bbox.max.x, geo.bbox.min.y + geo.bbox.max.y,
                          geo.bbox.min.z + geo.bbox.max.z]) / 2)
            loc = np.array([f0.location.x, f0.location.y, f0.location.z])
            sgn = -1.0 if float((loc - c) @ AXES[v]) < -1e-6 else 1.0
            return Orientation(AXES[ax], sgn * np.asarray(AXES[v], dtype=float), "rotational")
        if cross:
            v = [i for i in others if i != cross[0]][0]
        return Orientation(AXES[ax], AXES[v], "rotational")
    if geo.is_sheet_metal:
        bends = [f for f in feats if f.kind == FeatureKind.bend and f.axis]
        if bends:
            d = principal([bends[0].axis.x, bends[0].axis.y, bends[0].axis.z])
            others = sorted([i for i in range(3) if i != d], key=lambda i: -size[i])
            a = others[0]
            v = others[1]
            if 2 in others:  # keep Z vertical when it is in the profile plane
                v = 2
                a = [i for i in others if i != 2][0]
            return Orientation(AXES[a], AXES[v], "sheet")
    counts = [0, 0, 0]
    for f in feats:
        if f.axis and f.kind in (FeatureKind.through_hole, FeatureKind.blind_hole, FeatureKind.threaded_hole,
                                 FeatureKind.counterbore, FeatureKind.pocket, FeatureKind.slot):
            counts[principal([f.axis.x, f.axis.y, f.axis.z])] += 1
    v = int(np.argmax(counts)) if max(counts) > 0 else int(np.argmin(size))
    others = sorted([i for i in range(3) if i != v], key=lambda i: -size[i])
    return Orientation(AXES[others[0]], AXES[v], "sheet" if geo.is_sheet_metal else "prismatic")


def _vec(v) -> np.ndarray | None:
    return None if v is None else np.array([v.x, v.y, v.z])


VIEW_PREF = ("top", "front", "right", "bottom", "left", "rear")


def hole_visible(view: View, ft: Feature) -> bool:
    """True when the hole shows as a visible circle in this view."""
    cx, cy = view.project(_vec(ft.location))
    d = P(ft.params, "diameter", "dia", "drill_diameter", "thread_diameter", "major_diameter") or 0
    rmax = max(d, P(ft.params, "cbore_diameter", "cb_diameter", "counterbore_diameter") or 0,
               P(ft.params, "csink_diameter", "countersink_diameter") or 0) / 2
    return any(c.visible and math.hypot(c.cx - cx, c.cy - cy) < 0.05 and c.r <= rmax + 0.05 for c in view.circles)


def view_for_axis(views: dict[str, View], axis, ft: Feature | None = None) -> View | None:
    cands = [views[n] for n in VIEW_PREF if n in views and views[n].looks_along(axis)]
    if not cands:
        return None
    if ft is not None and ft.kind in HOLE_KINDS and ft.location is not None:
        for v in cands:  # the view that sees the hole as a visible circle
            if hole_visible(v, ft):
                return v
    if ft is not None and ft.kind not in HOLE_KINDS:
        facing = [v for v in cands if float(_n3(axis) @ v.zdir) > 1e-6]
        if facing:  # the opening faces the viewer: its edges are visible
            return facing[0]
    return cands[0]


def _n3(v) -> np.ndarray:
    a = np.asarray(v, dtype=float)
    return a / (np.linalg.norm(a) or 1.0)


def _extreme_point(view: View, x: float, side: str, along: str) -> tuple[float, float]:
    """Point on visible geometry at coordinate x (along `along`) that is nearest `side`."""
    pts = [p for pl in view.visible for p in pl]
    idx = 0 if along == "x" else 1
    other = 1 - idx
    cand = [p for p in pts if abs(p[idx] - x) < 1e-3]
    if not cand:
        # no vertex there: where an outline edge crosses that coordinate (a datum plane
        # inside the outline seen from the side it does not face)
        for pl in view.visible:
            for a, c in zip(pl, pl[1:]):
                lo, hi = sorted((a[idx], c[idx]))
                if lo - 1e-6 <= x <= hi + 1e-6 and hi - lo > 1e-9:
                    t = (x - a[idx]) / (c[idx] - a[idx])
                    q = [0.0, 0.0]
                    q[idx] = x
                    q[other] = a[other] + t * (c[other] - a[other])
                    cand.append((q[0], q[1]))
    if not cand:
        b = view.bbox
        y = {"top": b[3], "bottom": b[1], "right": b[2], "left": b[0]}[side]
        return (x, y) if along == "x" else (y, x)
    if side in ("top", "right"):
        q = max(cand, key=lambda p: p[other])
    else:
        q = min(cand, key=lambda p: p[other])
    return (q[0], q[1])


# ---------- generation ----------

def _wall_span(v: View, p, u, r: float) -> tuple[float, float] | None:
    """Along the axis through p (direction u, view units), the extent of the straight lines
    the view draws parallel to it at distance r either side: a hole's walls seen side-on."""
    ts = []
    for pl in list(v.visible) + list(v.hidden):
        for a, b in zip(pl, pl[1:]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 1e-6 or abs(dx * u[1] - dy * u[0]) > 1e-3 * L:
                continue
            off = abs((a[0] - p[0]) * u[1] - (a[1] - p[1]) * u[0])
            if abs(off - r) > 0.02:
                continue
            ts += [(a[0] - p[0]) * u[0] + (a[1] - p[1]) * u[1], (b[0] - p[0]) * u[0] + (b[1] - p[1]) * u[1]]
    return (min(ts), max(ts)) if ts else None


class Builder:
    def __init__(self, geo: PartGeometry, views: dict[str, View], orient: Orientation):
        self.geo = geo
        self.views = views
        self.o = orient
        self.anns: list[Ann] = []
        self.reasons: list[str] = []
        self.threads: dict[str, str] = {}  # feature id -> thread designation (tapped holes)
        self.removed: dict[str, View] = {}  # feature id -> its removed section view
        self.thread_depth: dict[str, float] = {}  # feature id -> full-thread depth (blind tapped holes)
        self.plan_chars: list = []  # the inspection plan (set by the caller before build)
        self.section_view: str | None = None  # the view that will be drawn as SECTION A-A
        self.done_edges: set[str] = set()  # fillets/chamfers already called out with a feature
        self.datum_faces: list = []  # (view, axis, coordinate): ordinate zero on a body face
        self.tap_flagged: set[str] = set()
        self.hole_pts: dict[str, list] = {}  # view -> (x, y, r, feature id) of every hole drawn
        self.pcd_circles: list = []  # (view, cx, cy, r) bolt-circle centrelines
        from mfgr.inspection.patterns import find_patterns
        self.patterns = find_patterns(geo.features)
        self.centermarks: list[tuple[str, float, float, float]] = []  # view, cx, cy, r (view coords)
        self.centerlines: list[tuple[str, tuple[float, float], tuple[float, float]]] = []
        # ISO 6410 thin thread lines: (view, p, q) -- minor diameter outside, major inside
        self.thread_lines: list[tuple[str, tuple[float, float], tuple[float, float]]] = []
        # angular dimensions: (view, cx, cy, from_deg, to_deg, radius) in view coordinates
        self.angle_dims: list[tuple[str, float, float, float, float, float]] = []
        self._n = 0

    def nid(self, p: str) -> str:
        self._n += 1
        return f"{p}{self._n}"

    def add(self, a: Ann) -> Ann:
        self.anns.append(a)
        return a

    # overall size along a view axis
    def overall(self, view: View, along: str, side: str, rank: int = 2, generic: bool = True) -> Ann:
        b = view.bbox
        if along == "x":
            p1 = _extreme_point(view, b[0], side, "x")
            p2 = _extreme_point(view, b[2], side, "x")
            n = b[2] - b[0]
            orient = "h"
        else:
            p1 = _extreme_point(view, b[1], side, "y")
            p2 = _extreme_point(view, b[3], side, "y")
            n = b[3] - b[1]
            orient = "v"
        jw = int(np.argmax(np.abs(view.xdir if along == "x" else view.ydir)))
        # the size is drawn at the plan's design value (one rounding source: tolerances.design_value)
        return self.add(Ann(self.nid("D"), "linear", view.name, [[Val(design_value(n), generic=generic, waxis="XYZ"[jw])]],
                            orient=orient, side=side, p1=p1, p2=p2, rank=rank))

    def set_plan(self, chars: list) -> None:
        """Attach inspection plan characteristics and validate label/description presence."""
        for c in chars:
            if not (getattr(c, "label", None) or getattr(c, "description", None)):
                _log.warning("plan characteristic %r has empty label and description", getattr(c, "id", c))
        self.plan_chars = list(chars)

    def build(self) -> None:
        for c in self.plan_chars:
            if not (getattr(c, "label", None) or getattr(c, "description", None)):
                _log.warning("plan characteristic %r has empty label and description", getattr(c, "id", c))
        fam = self.o.family
        if fam == "rotational":
            self.turned()
        elif fam == "sheet":
            f, t = self.views["front"], self.views["top"]
            self.overall(f, "x", "bottom")
            self.overall(f, "y", "left")
            self.overall(t, "y", "left")
            if self.geo.sheet_thickness_mm and not any(
                "thickness" in (getattr(c, "label", None) or getattr(c, "description", None) or "").lower()
                and c.feature_id is None
                for c in self.plan_chars
            ):
                # with a plan row the thickness is dimensioned where a wall is seen edge-on
                # (engineer.py); a note only when nothing asks for it
                self.add(Ann(self.nid("N"), "note", None,
                             [["MATERIAL THICKNESS ", Val(self.geo.sheet_thickness_mm, generic=True)]]))
            self.bends()
        else:
            t, f = self.views["top"], self.views["front"]
            self.overall(t, "x", "top")
            self._body_size(t)
            self.overall(t, "y", "left")
            self.overall(f, "y", "left")
        self.holes_and_pockets()
        self.other_features()
        self._overall_into_ordinates()

    def _body_size(self, v: View) -> None:
        """Between the body faces when lugs stand out of them (the lug length follows)."""
        from .bodyfaces import body_datums
        lo, hi = body_datums(self.geo)
        wlo = (self.geo.bbox.min.x, self.geo.bbox.min.y, self.geo.bbox.min.z)
        for k, d in enumerate((v.xdir, v.ydir)):
            j = int(np.argmax(np.abs(d)))
            if abs(lo[j] - wlo[j]) < 1e-6:
                continue
            a, c = sorted((float(lo[j] * d[j]), float(hi[j] * d[j])))
            along = "x" if k == 0 else "y"
            side = "bottom" if along == "x" else "right"
            p1 = _extreme_point(v, a, side, along)
            p2 = _extreme_point(v, c, side, along)
            self.add(Ann(self.nid("D"), "linear", v.name, [[Val(design_value(c - a), generic=True, waxis="XYZ"[j])]],
                         orient="h" if along == "x" else "v", side=side, p1=p1, p2=p2, rank=2))

    def _overall_into_ordinates(self) -> None:
        """Where a side carries ordinate dimensions, the overall size along that
        axis becomes the last ordinate value instead of a separate linear dim
        (its extension line would run through the zero ordinate)."""
        for a in list(self.anns):
            if a.kind != "linear" or a.rank != 2:
                continue
            axis = "x" if a.orient == "h" else "y"
            ords = [o for o in self.anns if o.kind == "ordinate" and o.view == a.view and o.axis == axis]
            if not ords:
                continue
            datum = ords[0].datum
            idx = 0 if axis == "x" else 1
            if min(abs(a.p1[idx] - datum), abs(a.p2[idx] - datum)) > 1e-3:
                continue  # an overall over the lugs: it stays a linear dimension
            far = a.p2 if abs(a.p1[idx] - datum) < 1e-3 else a.p1
            side = ords[0].side
            far = _extreme_point(self.views[a.view], far[idx], side, axis)
            self.anns.remove(a)
            o = self.add(Ann(self.nid("O"), "ordinate", a.view, a.lines, axis=axis, side=side, datum=datum, p1=far,
                             rank=0))
            # the overall it was: it goes back to a linear dimension when the ordinate
            # zero moves onto a datum feature inside the part (gdt._ordinate_origins)
            o.overall_linear = a

    # ----- turned parts -----
    def turned(self) -> None:
        f = self.views["front"]
        b = f.bbox
        ya = (b[1] + b[3]) / 2
        horiz: dict[float, list[tuple[float, float]]] = {}
        verts: list[tuple[float, float]] = []  # (x, top radius)
        for x1, y1, x2, y2 in f.lines_v:
            if abs(y1 - y2) < 1e-6 and y1 > ya + 1e-3:
                r = round(y1 - ya, 3)
                horiz.setdefault(r, []).append((min(x1, x2), max(x1, x2)))
            elif abs(x1 - x2) < 1e-6 and max(y1, y2) > ya + 1e-3:
                verts.append((round(x1, 3), max(y1, y2) - ya))
        sections = []  # (r, x0, x1)
        for r, ivs in horiz.items():
            ivs.sort()
            cur = list(ivs[0])
            for a, c in ivs[1:]:
                if a <= cur[1] + 1e-3:
                    cur[1] = max(cur[1], c)
                else:
                    sections.append((r, cur[0], cur[1]))
                    cur = [a, c]
            sections.append((r, cur[0], cur[1]))
        # the profile is the outline: a line inside it (the edge of a flat, a keyway)
        # is not a diameter
        sections = [s for s in sections
                    if not any(o[0] > s[0] + 1e-3 and min(o[2], s[2]) - max(o[1], s[1]) > 1e-3 for o in sections)]

        def r_near(x: float) -> float:
            rs = [s[0] for s in sections if s[1] - 1e-3 <= x <= s[2] + 1e-3]
            if rs:
                return max(rs)
            near = min(sections, key=lambda s: min(abs(s[1] - x), abs(s[2] - x)), default=None)
            return near[0] if near else 0.0

        edge_max = max([P(x.params, "width", "size", "radius") or 0.0 for x in self.geo.features
                        if x.kind in (FeatureKind.chamfer, FeatureKind.fillet)] + [0.0])
        # a shoulder or end face reaches the outline (less any chamfer on its edge);
        # the edges of flats and keyways stop short of it
        steps = {x for x, top in verts if top >= r_near(x) - edge_max - 0.5}
        for ch in self.geo.features:
            if ch.kind != FeatureKind.chamfer or ch.location is None or P(ch.params, "radial") is None:
                continue
            cx = f.project(_vec(ch.location))[0]
            w = P(ch.params, "width") or 0
            gd, gr = P(ch.params, "diameter") or -1.0, P(ch.params, "radial") or 0.0
            c_ends = (cx - w / 2, cx + w / 2)
            for t in self.geo.features:
                if t.kind != FeatureKind.turned_diameter or t.location is None:
                    continue
                td = P(t.params, "diameter") or 0
                if min(abs(td - gd), abs(td - (gd - 2 * gr))) > 0.01:
                    continue
                if abs(td - gd) > 0.01 and any(x.kind == FeatureKind.turned_diameter and
                                               abs((P(x.params, "diameter") or 0) - gd) < 0.01
                                               for x in self.geo.features):
                    continue  # a transition cone: it breaks the larger diameter's edge
                tx = f.project(_vec(t.location))[0]
                tl = (P(t.params, "length") or 0) / 2
                for e in (tx - tl, tx + tl):
                    if any(abs(e - ce) < 0.01 for ce in c_ends):
                        for x in [x for x in steps if abs(x - e) < 0.01 and
                                  min(abs(x - b[0]), abs(x - b[2])) > 0.01]:
                            steps.discard(x)
        turned_feats = [x for x in self.geo.features if x.kind == FeatureKind.turned_diameter]
        self.centerlines.append(("front", (b[0], ya), (b[2], ya)))
        self._external_thread_lines(sections, turned_feats, b, ya)
        done_r: set = set()
        fv = self.views["front"]
        n_side = {"left": 0, "right": 0}
        for r, x0, x1 in sorted(sections, key=lambda s: s[0]):
            d = 2 * r
            fids = tuple(x.id for x in turned_feats if abs((P(x.params, "diameter", "dia") or -1.0) - d) < 0.01)
            # two sections of one size that are different features (a journal and a
            # thread) are dimensioned apart: each has its own tolerance
            here = tuple(x.id for x in turned_feats if x.id in fids and x.location is not None
                         and x0 - 0.5 <= fv.project(_vec(x.location))[0] <= x1 + 0.5)
            if here and len(here) < len(fids):
                fids = here
            key = (r, fids)
            if key in done_r or (r in {k[0] for k in done_r} and not here):
                continue
            done_r.add(key)
            # Verify cylindrical eligibility (>= 270 deg) before emitting Ø: avoid misbinding Ø
            # to open-arc shells (< 270 deg) or multi-body air gaps.
            matched_ft = [x for x in turned_feats if x.id in fids]
            sweeps = [P(x.params, "sweep_deg", "arc_deg", "angle_deg") for x in matched_ft]
            sweeps = [sw for sw in sweeps if sw is not None]
            bot_ivs = sorted(
                (min(lx1, lx2), max(lx1, lx2))
                for lx1, ly1, lx2, ly2 in f.lines_v
                if abs(ly1 - ly2) < 1e-4 and abs((ya - r) - ly1) < 0.05
            )
            merged_bot: list[list[float]] = []
            for a_x, c_x in bot_ivs:
                if merged_bot and a_x <= merged_bot[-1][1] + 1e-3:
                    merged_bot[-1][1] = max(merged_bot[-1][1], c_x)
                else:
                    merged_bot.append([a_x, c_x])
            has_bottom = any(bx0 <= x0 + 0.05 and bx1 >= x1 - 0.05 for bx0, bx1 in merged_bot)
            rv = self.views.get("right")
            has_end_circle = bool(rv and any(c.visible and abs(c.r - r) < 0.1 for c in rv.circles))
            if len(getattr(self.geo, "members", []) or []) > 1 and not matched_ft and not has_end_circle:
                continue  # multi-body air gap between disconnected solids — never emit Ø
            open_arc = (bool(sweeps) and not any(is_diameter_sweep(sw) for sw in sweeps)) or (
                not matched_ft and not has_bottom and not has_end_circle
            )
            left_ok = all(s[0] <= r + 1e-6 for s in sections if s[2] <= x0 + 1e-6)
            right_ok = all(s[0] <= r + 1e-6 for s in sections if s[1] >= x1 - 1e-6)
            if open_arc:
                val = Val(round(r, 4), feature_ids=fids, prefix="R", generic=False,
                          quantity="size", what="radius")
                left_ok = False
                right_ok = False
            else:
                val = Val(round(d, 4), feature_ids=fids, prefix=DIA, generic=(r == max(s[0] for s in sections)),
                          quantity="size", what="diameter")
            # at most two stacked diameters per side: more rows push the view off a
            # long shaft's sheet; the rest are called out on their outline
            # a diameter is dimensioned on its own section: beyond the part's end only
            # for the section at that end (one per side), otherwise a leader to its outline
            if left_ok and (n_side["left"] >= 1 or x0 > b[0] + 0.01):
                left_ok = False
            if right_ok and (n_side["right"] >= 1 or x1 < b[2] - 0.01):
                right_ok = False
            if left_ok:
                n_side["left"] += 1
            elif right_ok:
                n_side["right"] += 1
            if left_ok:
                self.add(Ann(self.nid("D"), "linear", "front", [[val]], orient="v", side="left",
                             p1=(x0, ya - r), p2=(x0, ya + r), rank=1))
            elif right_ok:
                self.add(Ann(self.nid("D"), "linear", "front", [[val]], orient="v", side="right",
                             p1=(x1, ya - r), p2=(x1, ya + r), rank=1))
            else:
                lines = [[val]]
                if self._is_thread_undercut(r, x0, x1, sections):
                    lines.append(["THREAD UNDERCUT DIN 76"])
                tx = (x0 + x1) / 2
                ks = [k for f2 in self.geo.features if f2.kind == FeatureKind.slot and P(f2.params, "keyway")
                      and not P(f2.params, "internal") and f2.location is not None
                      for k in [fv.project(_vec(f2.location))[0]] if x0 <= k <= x1]
                if ks and abs(tx - ks[0]) < 0.15 * (x1 - x0):
                    # off the keyseat's centre line: one leader, one extension line, no pile-up there
                    tx = x0 + 0.3 * (x1 - x0) if ks[0] > (x0 + x1) / 2 else x0 + 0.7 * (x1 - x0)
                la = self.add(Ann(self.nid("L"), "callout", "front", lines, target=(tx, ya + r),
                                  target_r=0.0))
                la.alt_target = (tx, ya - r)
        # axial lengths: chain between steps + overall
        xs = sorted({round(b[0], 3), round(b[2], 3)} | {s for s in steps})
        merged: list[float] = []
        for x in xs:
            if not merged or x - merged[-1] > 0.01:
                merged.append(x)

        def r_at(x: float) -> float:
            rs = [s[0] for s in sections if s[1] - 1e-3 <= x <= s[2] + 1e-3]
            return max(rs) if rs else (b[3] - ya)

        def link_fids(a: float, c: float) -> tuple[str, ...]:
            rs = [sec[0] for sec in sections if sec[1] <= a + 1e-3 and sec[2] >= c - 1e-3]
            if not rs:  # a radial hole breaks the outline: take the section covering most of it
                rs = [sec[0] for sec in sections if min(sec[2], c) - max(sec[1], a) >= 0.5 * (c - a)]
            if not rs:
                return ()
            d = 2 * max(rs)
            fids = tuple(x.id for x in turned_feats if abs((P(x.params, "diameter", "dia") or -1.0) - d) < 0.01)
            # two collars of one size are two features: the link is the one it spans
            here = tuple(x.id for x in turned_feats if x.id in fids and x.location is not None
                         and a - 0.5 <= fv.project(_vec(x.location))[0] <= c + 0.5)
            return here or fids

        if len(merged) > 2:
            for a, c in zip(merged, merged[1:]):
                self.add(Ann(self.nid("D"), "linear", "front", [[Val(round(c - a, 4), feature_ids=link_fids(a, c),
                                                                      quantity="size", what="length")]],
                             p1=(a, ya - r_at(a)), p2=(c, ya - r_at(c)), rank=1, omittable=True))
        ov = self.add(Ann(self.nid("D"), "linear", "front", [[Val(round(b[2] - b[0], 4), generic=True, quantity="size",
                                                                   what="overall")]],
                          orient="h", side="bottom", p1=(b[0], ya - r_at(b[0])), p2=(b[2], ya - r_at(b[2])), rank=2))

        # end view gets a centre mark
        rv = self.views.get("right")
        if rv:
            rb = rv.bbox
            self.centermarks.append(("right", (rb[0] + rb[2]) / 2, (rb[1] + rb[3]) / 2, (rb[2] - rb[0]) / 2))

    def _external_thread_lines(self, sections, turned_feats, b, ya) -> None:
        """A turned thread shows its minor diameter as a thin line along the threaded
        length (ISO 6410-1); the chamfered end starts it where the chamfer meets it."""
        f = self.views["front"]
        for t in turned_feats:
            if t.location is None:
                continue
            des = next((thread_of(c) for c in self.plan_chars if c.feature_id == t.id and thread_of(c)), None)
            if not des:
                continue
            m = re.match(r"M(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)", des)
            if not m:
                continue
            major, pitch = float(m.group(1)), float(m.group(2))
            # Standard ISO 6410 metric thread minor radius approximation
            rmin = (major - 1.226869 * pitch) / 2
            if pitch <= 0.0 or rmin <= 0.0:
                _log.warning("skipping thread minor line for %s: invalid pitch/minor radius", des)
                continue
            tx = f.project(_vec(t.location))[0]
            for r, x0, x1 in sections:
                if abs(2 * r - major) > 0.05 or not (x0 - 0.5 <= tx <= x1 + 0.5):
                    continue
                inset = r - rmin
                a = x0 + (inset if x0 <= b[0] + 0.01 else 0.0)
                c = x1 - (inset if x1 >= b[2] - 0.01 else 0.0)
                if c - a > 1.0:
                    for s in (1, -1):
                        self.thread_lines.append(("front", (a, ya + s * rmin), (c, ya + s * rmin)))

    def _is_thread_undercut(self, r: float, x0: float, x1: float, sections) -> bool:
        """A short relief just below a thread's major diameter, next to the thread."""
        f = self.views["front"]
        for t in self.geo.features:
            if t.kind != FeatureKind.turned_diameter or t.location is None:
                continue
            if not any(c.feature_id == t.id and "thread" in c.description.lower() for c in self.plan_chars):
                continue
            dt = P(t.params, "diameter") or 0
            if not (0.8 * dt < 2 * r < dt) or x1 - x0 > 0.25 * dt:
                continue
            tx = f.project(_vec(t.location))[0]
            tl = (P(t.params, "length") or 0) / 2
            if min(abs(tx - tl - x1), abs(tx + tl - x0)) < 2.0:
                return True
        return False

    # ----- sheet metal -----
    def bends(self) -> None:
        """Bends of one angle and radius are one callout: "4X 90° BEND R1.5"."""
        f = self.views["front"]
        groups: dict[tuple, list[Feature]] = {}
        for ft in self.geo.features:
            if ft.kind != FeatureKind.bend:
                continue
            ang = P(ft.params, "angle", "bend_angle")
            rad = P(ft.params, "radius", "inner_radius", "bend_radius")
            if ang is None and rad is None:
                continue
            groups.setdefault((ang, rad), []).append(ft)
        for (ang, rad), g in groups.items():
            fid = tuple(ft.id for ft in g)
            line: list = [f"{len(g)}X "] if len(g) > 1 else []
            if ang is not None:
                line.append(Val(ang, unit="deg", feature_ids=fid, kind="bend"))
                line.append(" BEND")
            if rad is not None:
                line += [" R", Val(rad, feature_ids=fid, kind="edge")]
            located = [ft for ft in g if ft.location is not None]
            if not located:
                self.add(Ann(self.nid("N"), "note", None, [line]))
                continue
            # leader to the bend nearest the upper right of the view
            pts = [f.project(_vec(ft.location)) for ft in located]
            tx, ty = max(pts, key=lambda q: q[0] + q[1])
            self.add(Ann(self.nid("L"), "callout", "front", [line], target=self._snap_to_geometry(f, tx, ty),
                         target_r=0.0))

    def _snap_to_geometry(self, view: View, x: float, y: float) -> tuple[float, float]:
        best, bd = (x, y), 1e18
        for pl in view.visible:
            for a, c in zip(pl, pl[1:]):
                q = _closest_on_seg(a, c, (x, y))
                d = math.hypot(q[0] - x, q[1] - y)
                if d < bd:
                    best, bd = q, d
        return best

    # ----- holes / pockets -----
    def holes_and_pockets(self) -> None:
        feats = [f for f in self.geo.features if f.axis is not None and
                 (f.kind in HOLE_KINDS or f.kind in (FeatureKind.pocket, FeatureKind.slot, FeatureKind.step))]
        by_view: dict[str, list[Feature]] = {}
        incl: dict[tuple, list[Feature]] = {}

        def _sig(f: Feature) -> tuple:
            return (f.kind, tuple(sorted((k, round(x, 3)) for k, x in f.params.items())))

        for ft in feats:
            v = view_for_axis(self.views, _vec(ft.axis), ft)
            if v is None:
                incl.setdefault(_sig(ft), []).append(ft)
                continue
            if ft.location is None:
                self.reasons.append(f"{ft.id} ({ft.kind.value}): no location; not dimensioned")
                continue
            if (self.o.family == "rotational" and ft.kind == FeatureKind.slot and P(ft.params, "groove")
                    and self.section_view == "front" and self._groove_in_section(ft)):
                continue
            if self.o.family == "rotational" and ft.kind == FeatureKind.step and P(ft.params, "flat"):
                self._shaft_flat(ft)
                continue
            if self.o.family == "rotational" and v.name not in ("front", "right"):
                # a turned part has no top view: a bore keyway reads in the end view, a
                # radial hole in the (sectioned) front view
                if ft.kind == FeatureKind.slot and P(ft.params, "internal"):
                    v = self.views["right"]
                elif ft.kind in HOLE_KINDS:
                    self._radial_hole(ft)
                    continue
            by_view.setdefault(v.name, []).append(ft)
        for vname, fs in by_view.items():
            self._holes_in_view(self.views[vname], fs)
        # features on an inclined face (no principal view sees them true size): a
        # ballooned note, and the sheet says an auxiliary view is wanted
        for g in incl.values():
            g0 = g[0]
            fid = tuple(f.id for f in g)
            pp = g0.params
            pre = f"{len(g)}X " if len(g) > 1 else ""
            word = {FeatureKind.pocket: "POCKET", FeatureKind.slot: "SLOT"}.get(g0.kind, g0.kind.value.upper())
            line: list = [pre + word + " "]
            if g0.kind in HOLE_KINDS:
                line += [Val(P(pp, "diameter") or 0, feature_ids=fid, prefix=DIA)]
            else:
                if P(pp, "width") is not None:
                    line += [Val(P(pp, "width"), feature_ids=fid), " WIDE"]
                if P(pp, "length") is not None:
                    line += [" X ", Val(P(pp, "length"), feature_ids=fid), " LONG"]
            if P(pp, "depth") is not None:
                line += [f" {DEPTH}", Val(P(pp, "depth"), feature_ids=fid)]
            line += [" ON INCLINED FACE"]
            self.add(Ann(self.nid("N"), "note", None, [line]))
            self.reasons.append(f"{', '.join(fid)} ({g0.kind.value}): on an inclined face; given as a note, "
                                "an auxiliary view is wanted")

    @staticmethod
    def _far_side(view: View, ft: Feature) -> bool:
        """The feature's outline in this view is hidden lines only (it is on a wall away
        from the viewer, behind the near one)."""
        if ft.location is None:
            return False
        cx, cy = view.project(_vec(ft.location))
        r = max(P(ft.params, "length") or 0.0, P(ft.params, "width") or 0.0) / 2 + 0.1
        if r <= 0.1:
            return False

        def near(polys) -> bool:
            return any(abs(p[0] - cx) <= r and abs(p[1] - cy) <= r for pl in polys for p in pl)

        return near(view.hidden) and not near(view.visible)

    def _hole_extent(self, ft: Feature) -> float:
        i = principal([ft.axis.x, ft.axis.y, ft.axis.z])
        return self.geo.bbox.size[i]

    def _hole_lines(self, ft: Feature, count: int) -> list[list]:
        """Build callout lines for a hole group. Extractor guarantees depth=None means through-hole."""
        p = ft.params
        fid = (ft.id,)
        pre = f"{count}X " if count > 1 else ""
        d = P(p, "diameter", "dia", "drill_diameter")
        depth = P(p, "depth")
        through_param = (P(p, "through") or 0) > 0.5
        if ft.kind == FeatureKind.blind_hole and (depth is None or through_param):
            _log.warning("blind_hole %s has through-hole semantics (depth=%r, through=%r)", ft.id, depth, through_param)
        thru = (ft.kind == FeatureKind.through_hole or through_param or depth is None
                or depth >= self._hole_extent(ft) - 1e-3)
        lines: list[list] = []
        if ft.kind == FeatureKind.threaded_hole:
            major = P(p, "thread_nominal", "thread_diameter", "major_diameter", "nominal_diameter") or d
            pitch = P(p, "pitch", "thread_pitch")
            tdepth = P(p, "thread_depth") or (None if thru else depth)
            ln = [pre, "M", Val(major or 0, feature_ids=fid, no_tol=True, quantity="thread")]
            if pitch:
                ln += ["x", Val(pitch, feature_ids=fid, no_tol=True, quantity="thread", what="pitch")]
            if tdepth and not thru:
                ln += [f" {DEPTH}", Val(tdepth, feature_ids=fid, quantity="size", what="thread_depth")]
            else:
                ln += [" THRU"]
            lines.append(ln)
            return lines
        sweep = P(p, "sweep_deg", "arc_deg", "angle_deg")
        if sweep is not None and not is_diameter_sweep(sweep):
            first = [pre, Val((d or 0) / 2.0, feature_ids=fid, prefix="R", quantity="size", what="radius")]
        else:
            first = [pre, Val(d or 0, feature_ids=fid, prefix=DIA, quantity="size", what="diameter")]
        if thru:
            first.append(" THRU")
        else:
            first += [f" {DEPTH}", Val(depth, feature_ids=fid, quantity="size", what="depth")]
        lines.append(first)
        tap = P(p, "tap_drill_for_M")
        dep = P(p, "depth", "length")
        if tap and dep and d and dep > 4.0 * d:
            tap = None  # a long bore of that size is a bore, not a tap drill
        th = self.threads.get(ft.id)
        if th:
            # tapped: the thread is the callout, the tap drill only for a blind hole
            tl = [pre, Val(d or 0, feature_ids=fid, prefix=DIA, quantity="thread")]  # renders as the thread designation
            tdp = self.thread_depth.get(ft.id)
            tl += [" THRU"] if thru else ([f" {DEPTH}{num(tdp)}"] if tdp else [])
            lines[-1] = tl
            if not thru:
                lines.append([Val(d or 0, feature_ids=fid, prefix=DIA, quantity="size", what="tap_drill"), f" {DEPTH}",
                              Val(depth, feature_ids=fid, quantity="size", what="depth")])
        elif tap and ft.id not in self.tap_flagged and not any(
                c.feature_id == ft.id and c.confidence.estimates.get("source_engineer") and (c.plus + c.minus) <= 0.1
                for c in self.plan_chars):
            self.tap_flagged.add(ft.id)
            self.reasons.append(f"{ft.id}: {DIA}{num(d or 0)} is the M{num(tap)} tap drill size; the part data does "
                                "not say whether it is tapped. Engineer to confirm (name the thread in the "
                                "part's tolerances, e.g. 'M10x1.5-6H holes').")
        if ft.kind == FeatureKind.counterbore:
            cd = P(p, "cbore_diameter", "cb_diameter", "counterbore_diameter", "cbore_dia")
            cdep = P(p, "cbore_depth", "cb_depth", "counterbore_depth")
            ln = [CBORE, " "]
            if cd is not None:
                ln.append(Val(cd, feature_ids=fid, prefix=DIA, quantity="size", what="cbore_diameter"))
            if cdep is not None:
                ln += [f" {DEPTH}", Val(cdep, feature_ids=fid, quantity="size", what="cbore_depth")]
            lines.append(ln)
        return lines

    def _holes_in_view(self, view: View, fs: list[Feature]) -> None:
        b = view.bbox
        # datum corner = the world-minimum corner of the body (the inspection plan
        # measures from there; lug tips are not datum faces)
        x0 = b[0] if float(view.xdir.sum()) > 0 else b[2]
        y0 = b[1] if float(view.ydir.sum()) > 0 else b[3]
        from .bodyfaces import body_datums
        blo, _ = body_datums(self.geo)
        wlo = (self.geo.bbox.min.x, self.geo.bbox.min.y, self.geo.bbox.min.z)
        self.lug_axes: dict[str, set] = getattr(self, "lug_axes", {})
        for k, d in enumerate((view.xdir, view.ydir)):
            j = int(np.argmax(np.abs(d)))
            if abs(blo[j] - wlo[j]) > 1e-6 and float(d.sum()) > 0:
                if k == 0:
                    x0 = float(blo[j] * d[j])
                else:
                    y0 = float(blo[j] * d[j])
                self.lug_axes.setdefault(view.name, set()).add("xy"[k])
                self.datum_faces.append((view.name, "xy"[k], float(blo[j] * d[j])))
        # patterns (bolt circles, rows) are one group each; then identical features
        def _group_key(feat: Feature) -> tuple:
            return (
                feat.kind,
                tuple(
                    sorted(
                        (k, round(float(v), 3) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
                        for k, v in (feat.params or {}).items()
                    )
                ),
            )

        groups: list[list[Feature]] = []
        group_pat: dict[int, object] = {}
        group_map: dict[tuple, list[Feature]] = {}
        in_view = {ft.id for ft in fs}
        taken: set[str] = set()
        for p in self.patterns:
            if set(p.ids) <= in_view and not (set(p.ids) & taken):
                group_pat[len(groups)] = p
                mem = list(p.members)
                groups.append(mem)  # in pattern order: the first member is located
                if mem:
                    group_map.setdefault(_group_key(mem[0]), mem)
                taken |= set(p.ids)
        for ft in fs:
            if ft.id in taken:
                continue
            key = _group_key(ft)
            bucket = group_map.get(key)
            if bucket is None:
                bucket = []
                groups.append(bucket)
                group_map[key] = bucket
            bucket.append(ft)
        pos_pts: list[tuple[float, float, float, tuple[str, ...]]] = []  # x, y, r, fids
        for gi, g in enumerate(groups):
            g0 = g[0]
            pat = group_pat.get(gi)
            pts = []
            # a bore keyway or a face groove is located by the turning axis itself
            on_axis = (self.o.family == "rotational" and g0.kind == FeatureKind.slot
                       and bool(P(g0.params, "internal") or P(g0.params, "groove")))
            for ft in g:
                cx, cy = view.project(_vec(ft.location))
                if g0.kind in HOLE_KINDS:
                    d = P(ft.params, "diameter", "dia", "drill_diameter", "thread_diameter", "major_diameter") or 0
                    r = d / 2
                    if g0.kind == FeatureKind.counterbore:
                        r = (P(ft.params, "cbore_diameter", "cb_diameter", "counterbore_diameter") or d) / 2
                    c = find_circle(view, cx, cy, r, tol=0.05) or find_circle(view, cx, cy, d / 2, tol=0.05)
                    r_cm = r  # the centre mark spans the whole hole, hidden rings included
                    if c is not None and not c.visible:
                        # counterbored from the far side, or a clearance hole behind a
                        # coaxial tapped one: the largest visible circle on that axis is
                        # what the extension lines and leader stand off from
                        cv = max((k for k in view.circles if k.visible and k.r <= r + 0.05
                                  and math.hypot(k.cx - cx, k.cy - cy) < 0.05), key=lambda k: k.r, default=None)
                        if cv is not None:
                            c, r = cv, cv.r
                    if c is None:
                        # thread holes may be modelled at the tap drill size: accept any circle centred here
                        c = next((k for k in view.circles if math.hypot(k.cx - cx, k.cy - cy) < 0.05 and k.r <= r + 0.05), None)
                    if c is None and (P(ft.params, "keyed") or P(ft.params, "split")):
                        # a keyed or split clamp bore is an arc broken by its slot/keyway, not a full circle
                        c = ViewCircle(cx, cy, r, True)
                    if c is None:
                        self.reasons.append(f"{ft.id}: hole {DIA}{num(d)} not found in the {view.name} view geometry")
                    elif not c.visible:
                        # CMP-03: never attach a dimension leader to a hidden dashed circle when a
                        # visible view exists; otherwise record clearly.
                        vis_alt = next((ov for ov in self.views.values()
                                        if ov is not view and ov.name != "iso" and hole_visible(ov, ft)), None)
                        if vis_alt is not None:
                            self.reasons.append(f"{ft.id}: hole is hidden in {view.name}; visible in {vis_alt.name}")
                        else:
                            self.reasons.append(f"{ft.id}: hole is hidden in the {view.name} view; dimensioned to hidden lines")
                    self.centermarks.append((view.name, cx, cy, max(r, r_cm)))
                    pts.append((cx, cy, r))
                else:
                    if not on_axis and not (P(ft.params, "boss") or P(ft.params, "flat")) and not _odd_step(ft):
                        self.centermarks.append((view.name, cx, cy, 0.0))
                    pts.append((cx, cy, 0.0))
                coaxial = on_axis or (self.o.family == "rotational" and
                                      abs(abs(float(_vec(ft.axis) @ self.o.A)) - 1.0) < 1e-3)
                self.hole_pts.setdefault(view.name, []).append((cx, cy, pts[-1][2], ft.id))
                located_by_pattern = pat is not None and (pat.kind == "circular" or ft is not g[0])
                if P(ft.params, "boss") or P(ft.params, "flat") or _odd_step(ft):
                    # a lug is the outline; a flat is located along the axis; a step that is
                    # not a rectangle is bounded by the part's own edges (its centroid is no
                    # design point to dimension to)
                    located_by_pattern = True
                if not coaxial and not located_by_pattern:
                    skip = self._lug_axes_of(view, ft)
                    if ft.kind == FeatureKind.step:
                        # a step open to a body edge is located by its own width from that
                        # edge: its centre is no design point to dimension to. A floor fillet
                        # pulls the centroid off the floor's middle by up to its radius (round
                        # 28: the quad step's centroid 0.9 off, dimensioned as a '(43.4)')
                        hw = (P(ft.params, "width") or 0) / 2
                        pull = P(ft.params, "floor_radius", "radius") or 0.0
                        for k, c in enumerate((cx, cy)):
                            if hw > 0 and min(abs(c - b[k]), abs(c - b[k + 2])) < hw + pull + 0.05:
                                skip = tuple(skip) + ("xy"[k],)
                    pos_pts.append((cx, cy, pts[-1][2], (ft.id,), skip))
                if g0.kind in HOLE_KINDS or g0.kind == FeatureKind.slot:
                    self._side_centerline(ft)  # an axis of a round feature; a pocket or step has none
            # callout on the member nearest the upper-right
            tgt = max(pts, key=lambda q: q[0] + q[1])
            special = self._special_slot_lines(g0) if g0.kind == FeatureKind.slot else None
            if g0.kind == FeatureKind.step and P(g0.params, "boss"):
                fid = tuple(ft.id for ft in g)
                pre = f"{len(g)}X " if len(g) > 1 else ""
                special = [[pre + "LUG ", Val(P(g0.params, "width") or 0, feature_ids=fid), " WIDE"],
                           [Val(P(g0.params, "thickness") or 0, feature_ids=fid), " THK"]]
                rw = (P(g0.params, "width") or 0) / 2
                ends = [x for x in self.geo.features if x.kind == FeatureKind.fillet
                        and abs((P(x.params, "radius") or 0) - rw) < 0.01 and not P(x.params, "concave")]
                if ends and len(ends) == len(g):
                    # the lug ends are full rounds: called with the lug, not as loose fillets
                    efid = tuple(x.id for x in ends)
                    special.append(["R", Val(rw, feature_ids=efid, kind="edge"), " FULL ROUND"])
                    self.done_edges |= set(efid)
            if special is not None:
                lines = special
            elif g0.kind in HOLE_KINDS:
                lines = self._hole_lines(g0, len(g))
                for v in [v for ln in lines for v in ln if isinstance(v, Val)]:
                    v.feature_ids = tuple(ft.id for ft in g)
            else:
                pp = g0.params
                L = P(pp, "length")
                W = P(pp, "width")
                dep = P(pp, "depth") if g0.kind != FeatureKind.step else P(pp, "height", "depth")
                rad = P(pp, "corner_radius", "radius")
                if rad is None and g0.kind == FeatureKind.slot and P(pp, "full_radius") and W is not None:
                    rad = W / 2
                fid = tuple(ft.id for ft in g)
                pre = f"{len(g)}X " if len(g) > 1 else ""
                word = {FeatureKind.pocket: "POCKET", FeatureKind.slot: "SLOT"}.get(g0.kind, "STEP")
                cutout = g0.kind == FeatureKind.pocket and bool(P(pp, "through"))
                if cutout:
                    word = "CUTOUT"  # through the wall: a cutout, not a pocket (round 26)
                first = [pre]
                if g0.kind == FeatureKind.step:
                    # a step is checked by its height and width (inspection plan)
                    L = None
                    if len(g) == 1 and self._step_dims(g0):
                        continue  # two linear dimensions where the step is seen edge-on
                    if P(pp, "length") and W is not None:
                        # floor not edge-on anywhere: called out as the recess it is, by its
                        # floor size and depth (a 'WIDE STEP' names no feature)
                        L = P(pp, "length")
                        word = "RECESS"
                if L is not None and W is not None:
                    first += [Val(L, feature_ids=fid), " X ", Val(W, feature_ids=fid), f" {word}"]
                elif W is not None:
                    first += [Val(W, feature_ids=fid), f" WIDE {word}"]
                else:
                    first += [word]
                lines = [first]
                second = []
                if P(pp, "through"):
                    second += ["THRU"]  # through the plate: a depth would read as blind
                elif dep is not None:
                    second += [DEPTH, Val(dep, feature_ids=fid)]
                if rad is not None:
                    second += ([" "] if second else []) + ["R", Val(rad, feature_ids=fid, kind="edge")]
                    if cutout:
                        second += [" CORNERS"]
                if second:
                    lines.append(second)
                if cutout and self._far_side(view, g0):
                    # seen only as hidden lines (the wall away from the viewer): said so,
                    # or the callout reads as the near wall's
                    lines.append(["FAR SIDE"])
                flo = P(pp, "floor_thickness")
                if flo and g0.kind == FeatureKind.pocket and any(
                        "floor thickness" in ch.description.lower() and set(ch.feature_ids or [ch.feature_id]) & set(fid)
                        for ch in getattr(self, "plan_chars", [])):
                    # the web left under a blind pocket, stated on the pocket it belongs to
                    lines.append([Val(flo, feature_ids=fid, role="floor"), " FLOOR THK"])
            if pat is not None:
                lines = lines + self._pattern_lines(view, pat, g, pos_pts)
            ann = Ann(self.nid("L"), "callout", view.name, lines, target=(tgt[0], tgt[1]), target_r=tgt[2],
                      edge_snap=g0.kind not in HOLE_KINDS and not P(g0.params, "keyway"))
            if P(g0.params, "keyed"):
                # the leader meets the bore's arc, not the gap its keyway cuts
                kw = next((x for x in self.geo.features if x.kind == FeatureKind.slot and P(x.params, "keyway")
                           and P(x.params, "internal") and x.location is not None), None)
                if kw is not None and tgt[2] is not None and tgt[2] > 1e-6:
                    kx, ky = view.project(_vec(kw.location))
                    gx, gy = kx - tgt[0], ky - tgt[1]
                    gn = math.hypot(gx, gy)
                    kw_w = P(kw.params, "width") or 0.0
                    if gn > 1e-6 and kw_w > 0.0:
                        ratio = kw_w / (2.0 * tgt[2])
                        half = (math.degrees(math.asin(ratio)) if ratio < 1.0 else 90.0) + 8.0
                        ann.gap = (gx / gn, gy / gn, half)
            self.add(ann)
        # positions from the datum corner; the plan locates features from its datum planes
        # ('position Y 12 from datum B'): a plane datum seen edge-on across an axis is that
        # axis's ordinate zero when every located feature lies on one side of it
        zero = [x0, y0]
        zref = ["", ""]
        for k, ax in enumerate("xy"):
            qs = [q for q in pos_pts if ax not in (q[4] if len(q) > 4 else ())]
            for dm in getattr(self, "plan_datums", []) or []:
                if getattr(dm, "kind", None) != "plane" or dm.origin is None or dm.direction is None or not qs:
                    continue
                nd = view.project_dir(_vec(dm.direction))
                if abs(abs(nd[k]) - 1.0) > 1e-3:
                    continue
                at = view.project(_vec(dm.origin))[k]
                s = [q[k] - at for q in qs]
                if not (b[k] - 1e-3 <= at <= b[k + 2] + 1e-3):
                    continue
                if all(z >= -1e-6 for z in s) or all(z <= 1e-6 for z in s):
                    zero[k] = float(at)
                    zref[k] = dm.letter
                    break
        x0, y0 = zero
        self._positions(view, [q for q in pos_pts if "x" not in (q[4] if len(q) > 4 else ())], "x", x0, zref[0])
        self._positions(view, [q for q in pos_pts if "y" not in (q[4] if len(q) > 4 else ())], "y", y0, zref[1])

    def _step_dims(self, ft: Feature) -> bool:
        """A step is two dimensions, not a word: its height (floor to the face above)
        and its width across the floor, in a view that sees the floor edge-on."""
        if ft.location is None or ft.axis is None:
            return False
        H = P(ft.params, "height", "depth")
        W = P(ft.params, "width")
        if not H or not W:
            return False
        n = _vec(ft.axis)
        c = _vec(ft.location)
        fid = (ft.id,)
        for name in ("front", "right", "top"):
            v = self.views.get(name)
            if v is None or abs(float(n @ np.asarray(v.zdir, dtype=float))) > 1e-3:
                continue
            p0 = v.project(c)
            p1 = v.project(c + n * H)
            nu = (p1[0] - p0[0], p1[1] - p0[1])
            vert_h = abs(nu[1]) > abs(nu[0])
            # the floor seen edge-on: a visible line through the centroid, across the normal
            ends = None
            for x1, y1, x2, y2 in v.lines_v:
                if vert_h and abs(y1 - y2) < 1e-6 and abs(y1 - p0[1]) < 0.05 and min(x1, x2) - 0.05 <= p0[0] <= max(x1, x2) + 0.05:
                    ends = sorted((x1, x2))
                elif not vert_h and abs(x1 - x2) < 1e-6 and abs(x1 - p0[0]) < 0.05 and min(y1, y2) - 0.05 <= p0[1] <= max(y1, y2) + 0.05:
                    ends = sorted((y1, y2))
                if ends is not None and abs(ends[1] - ends[0] - W) < 0.1:
                    break
                ends = None
            if ends is None:
                continue
            b = v.bbox
            mid = [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]
            # from the floor line's own ends: the centroid is off its middle when a fillet or
            # a hole pulls it (round 28: the quad's 26.5 stood 0.9 mm off both edges)
            a = (ends[0], p0[1]) if vert_h else (p0[0], ends[0])
            e = (ends[1], p0[1]) if vert_h else (p0[0], ends[1])
            wa, lo_w, hi_w = ft.params.get("width_axis"), ft.params.get("wall_lo"), ft.params.get("wall_hi")
            if abs(float(n[2])) < 0.5 and wa is not None and lo_w is not None and hi_w is not None:
                # a side-wall step: its width runs to the wall its floor blends into (the
                # plan row's value), not to the root fillet's tangent line
                k = 0 if vert_h else 1
                q0, q1 = np.array(c, dtype=float), np.array(c, dtype=float)
                q0[int(wa)], q1[int(wa)] = lo_w, hi_w
                pa, pe = v.project(q0), v.project(q1)
                a, e = (pa[0], pa[1]), (pe[0], pe[1])
                if e[k] < a[k]:  # a at the low end across the view, as above
                    a, e = e, a
                W = round(hi_w - lo_w, 6)
            if vert_h:
                wside = "bottom" if nu[1] > 0 else "top"  # on the open side, clear of the material above
                hside = "left" if p0[0] < mid[0] else "right"
                self.add(Ann(self.nid("D"), "linear", name, [[Val(W, feature_ids=fid, quantity="size", what="width")]], orient="h", side=wside,
                             p1=a, p2=e, rank=1))
                self.add(Ann(self.nid("D"), "linear", name, [[Val(H, feature_ids=fid, quantity="size", what="height")]], orient="v", side=hside,
                             p1=(a[0] if hside == "left" else e[0], p0[1]),
                             p2=(a[0] if hside == "left" else e[0], p1[1]), rank=1))
            else:
                wside = "left" if nu[0] > 0 else "right"
                hside = "bottom" if p0[1] < mid[1] else "top"
                self.add(Ann(self.nid("D"), "linear", name, [[Val(W, feature_ids=fid, quantity="size", what="width")]], orient="v", side=wside,
                             p1=a, p2=e, rank=1))
                self.add(Ann(self.nid("D"), "linear", name, [[Val(H, feature_ids=fid, quantity="size", what="height")]], orient="h", side=hside,
                             p1=(p0[0], a[1] if hside == "bottom" else e[1]),
                             p2=(p1[0], a[1] if hside == "bottom" else e[1]), rank=1))
            return True
        return False

    @staticmethod
    def _centre_pt(pos_pts, cx: float, cy: float, ids: tuple) -> None:
        """A pattern centre to locate: a point already there (another pattern's centre)
        takes these features too, so its ordinates bind both patterns' rows."""
        for i, q in enumerate(pos_pts):
            if math.hypot(q[0] - cx, q[1] - cy) < 0.02:
                if not set(ids) <= set(q[3]) and q[2] == 0.0:
                    pos_pts[i] = (q[0], q[1], q[2], tuple(q[3]) + tuple(f for f in ids if f not in q[3])) + tuple(q[4:])
                return
        pos_pts.append((cx, cy, 0.0, ids))

    def _pattern_lines(self, view: View, pat, g: list[Feature], pos_pts) -> list[list]:
        ids = tuple(ft.id for ft in g)
        if pat.kind == "rect_grid":
            wu = "XYZ"[int(np.argmax(np.abs(pat.direction)))] if pat.direction is not None else ""
            wv = "XYZ"[int(np.argmax(np.abs(pat.direction_y)))] if getattr(pat, "direction_y", None) is not None else ""
            return [["ON ", Val(pat.pitch, feature_ids=ids, role="pitch", quantity="pitch", what="pitch", waxis=wu),
                     " X ", Val(pat.pitch_y, feature_ids=ids, role="pitch", quantity="pitch", what="pitch", waxis=wv),
                     " PITCH"]]
        if pat.kind == "grid":
            if self.o.family != "rotational":
                # the field is located by its centre (the plan's 'field centre position' rows)
                xs = [view.project(_vec(ft.location)) for ft in g if ft.location is not None]
                if xs:
                    self._centre_pt(pos_pts, float(np.mean([p[0] for p in xs])),
                                    float(np.mean([p[1] for p in xs])), ids)
            return [[("STAGGERED 60° " if pat.hexagonal else "SQUARE GRID ") + "ON ",
                     Val(pat.pitch, feature_ids=ids, role="pitch", quantity="pitch", what="pitch"), " PITCH"]]
        if pat.kind == "linear":
            out = [["ON ", Val(pat.pitch, feature_ids=ids, role="pitch", quantity="pitch", what="pitch"), " PITCH"]]
            g0 = g[0]
            w, dep = P(g0.params, "width"), P(g0.params, "depth")
            if g0.kind == FeatureKind.slot and w and dep and dep >= 2 * w and pat.pitch > w:
                # deep slots on a pitch leave fins: the fin is what the part is for
                out.append([f"{len(g) + 1}X FIN ", Val(round(pat.pitch - w, 4), kind="explicit", role="fin", quantity="size",
                                                       what="fin"), " THK"])
            return out
        cx, cy = view.project(pat.center)
        r = pat.diameter / 2
        side = pat.diameter / math.sqrt(2.0)
        if (pat.count == 4 and pat.equal and abs(side - round(side, 1)) < 0.01
                and abs(pat.diameter - round(pat.diameter, 1)) > 0.01):
            angs = [math.degrees(math.atan2(*reversed(np.subtract(view.project(_vec(ft.location)), (cx, cy))))) % 90.0
                    for ft in g]
            if all(abs(a - 45.0) < 0.5 for a in angs):
                # four holes on the corners of a square: the square's side is the design
                # value (its diagonal, the bolt circle, is derived)
                self.centermarks.append((view.name, cx, cy, 0.0))
                if self.o.family != "rotational":
                    self._centre_pt(pos_pts, cx, cy, ids)  # the pattern centre locates its members
                return [["ON ", Val(round(side, 1), feature_ids=ids, role="pattern", quantity="pitch", what="pattern"), " X ",
                         Val(round(side, 1), feature_ids=ids, role="pattern", quantity="pitch", what="pattern"), " SQUARE"]]
        self.pcd_circles.append((view.name, cx, cy, r))
        self.centermarks.append((view.name, cx, cy, 0.0))
        out = [[("EQ SP ON " if pat.count >= 3 and pat.equal else "ON "), Val(pat.diameter, feature_ids=ids,
                                                                              prefix=DIA, role="pcd",
                                                                              quantity="pitch", what="pcd"), " PCD"]]
        # angular reference when no member sits on a centreline of the view
        angs = []
        for ft in g:
            x, y = view.project(_vec(ft.location))
            angs.append(math.degrees(math.atan2(y - cy, x - cx)) % 360.0)
        off = min(min(a % 90.0, 90.0 - a % 90.0) for a in angs)
        if off > 0.5:
            first = min(angs, key=lambda a: a if a <= 90 else a + 360)
            # dimensioned as an angle from the horizontal centre line, inside the bolt circle
            # (never in words: "45° FROM HORIZ CL" is not a dimension)
            self.angle_dims.append((view.name, cx, cy, 0.0, first, max(0.6 * r, r - 9.0), ids))
            if self.o.family != "rotational":
                # the angle's zero leg is the horizontal centre line: carried out across the circle
                self.centermarks.append((view.name, cx, cy, r))
        # the circle centre is located unless a feature already sits on it
        if not any(math.hypot(q[0] - cx, q[1] - cy) < 0.02 for q in pos_pts) and \
                not any(math.hypot(q[0] - cx, q[1] - cy) < 0.02 for q in self.hole_pts.get(view.name, [])
                        if q[3] not in ids):
            if not (self.o.family == "rotational"):
                pos_pts.append((cx, cy, 0.0, ids))  # the circle centre locates its members
        return out

    def _special_slot_lines(self, ft: Feature) -> list[list] | None:
        p = ft.params
        fid = (ft.id,)
        if P(p, "groove") and getattr(self, "groove_detail", None) == ft.id and self._groove_detail_dims(ft):
            # width and depth where they can be read: in the enlarged detail
            return [["FACE GROOVE ID ", Val(P(p, "inner_diameter"), feature_ids=fid, prefix=DIA),
                     " OD (", Val(P(p, "outer_diameter"), feature_ids=fid, prefix=DIA, ref=True), ")"],
                    ["SEE DETAIL"]]
        if P(p, "groove"):
            # ID, width and depth define it; the OD is their sum: a reference
            return [["FACE GROOVE ID ", Val(P(p, "inner_diameter"), feature_ids=fid, prefix=DIA),
                     " OD (", Val(P(p, "outer_diameter"), feature_ids=fid, prefix=DIA, ref=True), ")"],
                    [Val(P(p, "width"), feature_ids=fid), " WIDE ", DEPTH, Val(P(p, "depth"), feature_ids=fid)]]
        if P(p, "keyway") and P(p, "internal"):
            self._keyway_over_bore(ft)
            return [["KEYWAY ", Val(P(p, "width"), feature_ids=fid), " WIDE"]]
        if P(p, "keyway") and ft.id in self.removed:
            self._across_in_section(ft, self.removed[ft.id], P(p, "depth"), P(p, "shaft_diameter") or 0,
                                    P(p, "width") or 0, keyseat=True)
            fv = self.views.get("front")
            if fv is not None and ft.location is not None:
                # the keyseat's own centre line across it: its axial location is read to this line
                kx, ky = fv.project(_vec(ft.location))
                hw = (P(p, "width") or 0) / 2 + 3.0
                self.centerlines.append(("front", (kx, ky - hw), (kx, ky + hw)))
                self.keyseat_x = getattr(self, "keyseat_x", []) + [kx]
            return [["KEYSEAT ", Val(P(p, "width"), feature_ids=fid), " WIDE X ",
                     Val(P(p, "length"), feature_ids=fid), " LONG"]]
        if P(p, "keyway"):
            return [["KEYSEAT ", Val(P(p, "width"), feature_ids=fid), " WIDE X ",
                     Val(P(p, "length"), feature_ids=fid), " LONG"],
                    [DEPTH, Val(P(p, "depth"), feature_ids=fid), " FROM ", DIA, num(P(p, "shaft_diameter") or 0)]]
        if P(p, "full_radius"):
            return None
        return None

    def _groove_geom(self, ft: Feature):
        """(face x, floor x, inner y, outer y) of a face groove in the front view."""
        inner_d = P(ft.params, "inner_diameter") or 0.0
        outer_d = P(ft.params, "outer_diameter") or 0.0
        dep = P(ft.params, "depth") or 0.0
        if (inner_d <= 0.0 and outer_d <= 0.0) or dep <= 0.0:
            return None
        f = self.views["front"]
        b = f.bbox
        ya = (b[1] + b[3]) / 2
        yi = ya + inner_d / 2
        yo = ya + outer_d / 2
        px, _ = f.project(_vec(ft.location))
        segs = list(f.lines_v) + [(a[0], a[1], c[0], c[1]) for pl in f.hidden for a, c in zip(pl, pl[1:])]
        # Pre-index vertical segments by rounded x so reach/beyond lookups are O(1).
        vert_by_x: dict[int, list[tuple[float, float]]] = {}
        xs_set: set[float] = set()
        for x1, y1, x2, y2 in segs:
            if abs(x1 - x2) < 1e-6:
                y_hi = max(y1, y2)
                bx = round(x1 * 100)
                vert_by_x.setdefault(bx, []).append((x1, y_hi))
                if abs(x1 - px) <= dep + 0.5:
                    xs_set.add(round(x1, 3))
        xs = sorted(xs_set)
        if not xs:
            return None

        reach_i: dict[float, bool] = {}
        reach_o: dict[float, bool] = {}
        beyond_o: dict[float, bool] = {}
        for x in xs:
            bx = round(x * 100)
            r_i = r_o = b_o = False
            for bk in range(bx - 3, bx + 4):
                for x1, y_hi in vert_by_x.get(bk, ()):
                    if abs(x1 - x) >= 0.02:
                        continue
                    if abs(y_hi - yi) < 0.05:
                        r_i = True
                    if abs(y_hi - yo) < 0.05:
                        r_o = True
                    if y_hi > yo + 0.5:
                        b_o = True
            reach_i[x] = r_i
            reach_o[x] = r_o
            beyond_o[x] = b_o

        for a in xs:
            if not (reach_i[a] and reach_o[a] and beyond_o[a]):
                continue
            for c in xs:
                if abs(abs(a - c) - dep) < 0.02 and reach_i[c] and reach_o[c] and not beyond_o[c]:
                    return (a, c, yi, yo)
        return None

    def _groove_detail_dims(self, ft: Feature) -> bool:
        if getattr(self, "groove_geom", None) is not None:
            return True  # already dimensioned
        g = self._groove_geom(ft)
        if g is None:
            return False
        fx, fl, yi, yo = g
        self.groove_geom = g
        fid = (ft.id,)
        out = -1.0 if fl > fx else 1.0  # away from the material, outside the face
        self.add(Ann(self.nid("D"), "linear", "detail", [[Val(P(ft.params, "width"), feature_ids=fid, quantity="size",
                                                                         what="width")]],
                     orient="v", side="left" if out < 0 else "right", p1=(fx, yi), p2=(fx, yo), rank=1))
        self.add(Ann(self.nid("D"), "linear", "detail", [[Val(P(ft.params, "depth"), feature_ids=fid, quantity="size",
                                                                         what="depth")]],
                     orient="h", side="top", p1=(fx, yo + 0.6), p2=(fl, yo), rank=1))
        return True

    def _groove_in_section(self, ft: Feature) -> bool:
        """A face groove is called out where the section shows it: a leader to its floor."""
        f = self.views["front"]
        if ft.location is None:
            return False
        px, _ = f.project(_vec(ft.location))
        b = f.bbox
        ya = (b[1] + b[3]) / 2
        rm = ((P(ft.params, "inner_diameter") or 0) + (P(ft.params, "outer_diameter") or 0)) / 4
        y = ya + rm
        best = None
        segs = list(f.lines_v) + [(a[0], a[1], c[0], c[1]) for pl in f.hidden for a, c in zip(pl, pl[1:])]
        for x1, y1, x2, y2 in segs:
            if abs(x1 - x2) < 1e-6 and min(y1, y2) - 1e-6 <= y <= max(y1, y2) + 1e-6:
                d = abs(x1 - px)
                if d <= (P(ft.params, "depth") or 0) + 0.5 and (best is None or d < best[0]):
                    best = (d, x1)
        if best is None:
            return False
        lines = self._special_slot_lines(ft)
        ann = Ann(self.nid("L"), "callout", "front", lines, target=(best[1], y), target_r=0.0, edge_snap=False)
        # the leader comes in short from the open side of the grooved face, not across the section
        mid = (f.bbox[0] + f.bbox[2]) / 2 if getattr(f, "bbox", None) else best[1]
        ann.cone = (-1.0 if best[1] < mid else 1.0, 0.0, 75.0)
        self.add(ann)
        return True

    def _keyway_over_bore(self, ft: Feature) -> None:
        """Keyway depth as the hub is gauged: across the bore, from the far bore wall to
        the keyway floor, in the end view."""
        v = self.views.get("right")
        if v is None or ft.location is None or ft.axis is None:
            return
        u = _vec(ft.axis)
        loc = _vec(ft.location)
        bd = P(ft.params, "bore_diameter") or 0
        dep = P(ft.params, "depth") or 0
        over = round(bd + dep, 4)
        far = loc - u * over
        p1, p2 = v.project(far), v.project(loc)
        uu = v.project_dir(u)
        vert = abs(uu[1]) >= abs(uu[0])
        b = v.bbox
        if vert:
            side = "right" if p2[0] >= (b[0] + b[2]) / 2 else "left"
            self.add(Ann(self.nid("D"), "linear", v.name, [[Val(over, feature_ids=(ft.id,))]], orient="v",
                         side=side, p1=p1, p2=p2, rank=1))
        else:
            side = "top" if p2[1] >= (b[1] + b[3]) / 2 else "bottom"
            self.add(Ann(self.nid("D"), "linear", v.name, [[Val(over, feature_ids=(ft.id,))]], orient="h",
                         side=side, p1=p1, p2=p2, rank=1))

    def _across_in_section(self, ft: Feature, v: View, size: float, shaft_d: float, width: float,
                           keyseat: bool) -> None:
        """In a removed section: a keyseat's depth as the size left from its floor to the
        far side of the shaft (t1), or the size across a pair of flats."""
        if shaft_d <= 1e-6 or size <= 0.0:
            _log.warning("skipping across-section for %s: invalid shaft_d=%r size=%r", ft.id, shaft_d, size)
            return
        r = shaft_d / 2
        if not keyseat and r * r - (size / 2) ** 2 <= 1e-9:
            _log.warning("skipping across-flats for %s: size=%r >= shaft_d=%r", ft.id, size, shaft_d)
            return
        c3 = np.array(self.geo.bbox.center) if hasattr(self.geo.bbox, "center") else np.array(
            [(self.geo.bbox.min.x + self.geo.bbox.max.x) / 2, (self.geo.bbox.min.y + self.geo.bbox.max.y) / 2,
             (self.geo.bbox.min.z + self.geo.bbox.max.z) / 2])
        cx, cy = v.project(c3)
        n = np.array(v.project_dir(_vec(ft.axis)), dtype=float)
        if np.linalg.norm(n) < 1e-6:
            return
        n /= np.linalg.norm(n)
        lx, ly = v.project(_vec(ft.location))
        if (lx - cx) * n[0] + (ly - cy) * n[1] < 0:
            n = -n
        horiz = abs(n[0]) >= abs(n[1])
        q = np.array([-n[1], n[0]])  # along the cut face
        if (q[1] if horiz else q[0]) < 0:
            q = -q
        fid = (ft.id,)
        if keyseat:
            wants_t1 = any(
                ft.id in (c.feature_ids or ([c.feature_id] if c.feature_id else []))
                and getattr(c, "kind", None) == "depth"
                and (
                    any(w in ((c.requirement or "") + " " + (c.description or "")).lower()
                        for w in ("t1", "t2", "across", "over"))
                    or abs(c.nominal - (shaft_d - size)) < 0.05
                )
                for c in self.plan_chars
            )
            p1 = (cx + n[0] * (r - size) + q[0] * width / 2, cy + n[1] * (r - size) + q[1] * width / 2)
            if wants_t1:
                p2 = (cx - n[0] * r, cy - n[1] * r)
                val = Val(size, feature_ids=fid, remain=shaft_d, kind="explicit")
            else:
                # Direct keyseat depth from shaft crest down to floor when print does not ask for t1
                p2 = (cx + n[0] * r, cy + n[1] * r)
                val = Val(size, feature_ids=fid)
        else:
            half = math.sqrt(max(0.0, r * r - (size / 2) ** 2))
            p1 = (cx + n[0] * size / 2 + q[0] * half, cy + n[1] * size / 2 + q[1] * half)
            p2 = (cx - n[0] * size / 2 + q[0] * half, cy - n[1] * size / 2 + q[1] * half)
            val = Val(size, feature_ids=fid)
        self.add(Ann(self.nid("D"), "linear", v.name, [[val]], orient="h" if horiz else "v",
                     side="top" if horiz else "right", p1=p1, p2=p2, rank=1))

    def _shaft_flat(self, ft: Feature) -> None:
        """Wrench flats on a turned part: across-flats and length on a callout to the
        flat the front view sees face-on, its start located along the axis."""
        f = self.views["front"]
        n = _vec(ft.axis)
        if float(n @ f.zdir) < 0:
            n = -n  # the flat facing the viewer (the pair is symmetric)
        af = P(ft.params, "across_flats") or 0
        L = P(ft.params, "length") or 0
        loc = _vec(ft.location)
        fid = (ft.id,)
        on_face = abs(abs(float(n @ f.zdir)) - 1.0) < 1e-3
        pt = f.project(loc + n * af / 2) if not on_face else f.project(loc)
        A = np.asarray(self.o.A, dtype=float)
        i = int(np.argmax(np.abs(A)))
        lo = (self.geo.bbox.min.x, self.geo.bbox.min.y, self.geo.bbox.min.z)[i]
        a_dir = np.zeros(3)
        a_dir[i] = 1.0
        x0p = f.project(loc - a_dir * L / 2)
        x1p = f.project(loc + a_dir * L / 2)
        sd = P(ft.params, "shaft_diameter") or af
        half = math.sqrt(max(0.0, (sd / 2) ** 2 - (af / 2) ** 2)) if on_face else af / 2
        b0 = f.bbox
        y_ax = (b0[1] + b0[3]) / 2
        if on_face:
            # target the flat's outline (its upper edge), not its middle
            pt = (pt[0], y_ax + half)
        if ft.id in self.removed:
            # the size across the flats where it is seen: in the removed section
            self._across_in_section(ft, self.removed[ft.id], af, sd, 0.0, keyseat=False)
            lines = [["2X FLAT ", Val(L, feature_ids=fid, quantity="size", what="length"), " LONG"]]
        else:
            lines = [["2X FLAT ", Val(af, feature_ids=fid, quantity="size", what="across_flats"), " A/F"],
                     [Val(L, feature_ids=fid, quantity="size", what="length"), " LONG"]]
        self.add(Ann(self.nid("L"), "callout", "front", lines, target=pt, target_r=0.0, edge_snap=False))
        start = round(float(loc[i]) - L / 2 - lo, 4)
        b = f.bbox
        x_from = b[0] if A[i] > 0 else b[2]
        near = x0p if A[i] > 0 else x1p
        ya = (b[1] + b[3]) / 2
        self.add(Ann(self.nid("D"), "linear", "front", [[Val(start, feature_ids=fid, quantity="location", what="offset",
                                                                     from_ref="-" + "xyz"[i])]],
                     orient="h", side="top",
                     p1=(x_from, _extreme_point(f, x_from, "top", "x")[1]), p2=(near[0], ya + half), rank=1))

    def _radial_hole(self, ft: Feature) -> None:
        """A hole across the turning axis, seen side-on in the front view: a callout to
        its entry and its axial position from the end the plan measures from."""
        f = self.views["front"]
        loc = _vec(ft.location)
        px, py = f.project(loc)
        b = f.bbox
        lines = self._hole_lines(ft, 1)
        self.add(Ann(self.nid("L"), "callout", "front", lines, target=(px, py), target_r=0.0, edge_snap=False))
        self._side_centerline(ft)
        A = np.asarray(self.o.A, dtype=float)
        i = int(np.argmax(np.abs(A)))
        lo = (self.geo.bbox.min.x, self.geo.bbox.min.y, self.geo.bbox.min.z)[i]
        dist = round(float(loc[i]) - lo, 4)
        x_from = b[0] if A[i] > 0 else b[2]
        side = "top" if py > (b[1] + b[3]) / 2 else "bottom"
        y_edge = b[3] if side == "top" else b[1]
        self.add(Ann(self.nid("D"), "linear", "front", [[Val(dist, feature_ids=(ft.id,), quantity="location", what="offset",
                                                                   from_ref="-" + "xyz"[i])]],
                     orient="h", side=side,
                     p1=(x_from, y_edge), p2=(px, py), rank=1))

    def _side_centerline(self, ft: Feature) -> None:
        if ft.kind == FeatureKind.slot and P(ft.params, "keyway"):
            return  # a keyway runs along its shaft or bore: no centre line of its own
        ax = _vec(ft.axis)
        loc = _vec(ft.location)
        for name in ("front", "top", "right"):
            v = self.views.get(name)
            if v is None or v.looks_along(ax) or abs(float(ax @ v.zdir)) > 1e-3:
                continue
            dep_sec = getattr(self, "section_depth", None)
            if name == getattr(self, "section_view", None) and dep_sec is not None:
                d = P(ft.params, "diameter", "dia", "drill_diameter", "thread_diameter", "major_diameter") or 0
                if abs(float(loc @ np.asarray(v.zdir, dtype=float)) - dep_sec) > d / 2:
                    continue  # the plane misses this hole: nothing of it is in the section
            p = v.project(loc)
            u = v.project_dir(ax)
            n = math.hypot(*u)
            if n < 1e-9:
                continue
            u = (u[0] / n, u[1] / n)
            b = v.bbox
            if name == getattr(self, "section_view", None) and ft.id in self.threads:
                self._internal_thread_lines(ft, v, p, u)
            # clip the infinite axis line to the view box
            ts = []
            for i, (lo, hi) in enumerate(((b[0], b[2]), (b[1], b[3]))):
                if abs(u[i]) > 1e-9:
                    ts += [(lo - p[i]) / u[i], (hi - p[i]) / u[i]]
            if not ts:
                continue
            ts.sort()
            t0, t1 = ts[len(ts) // 2 - 1], ts[len(ts) // 2]
            dep = P(ft.params, "depth")
            if dep is not None and dep < (t1 - t0) - 1e-3:
                # the hole runs from its entry face (loc) into the material by its depth;
                # axis points outward, so go along -axis unless that leaves the part
                mid_in = (p[0] - u[0] * dep / 2, p[1] - u[1] * dep / 2)
                inside = b[0] - 1e-6 <= mid_in[0] <= b[2] + 1e-6 and b[1] - 1e-6 <= mid_in[1] <= b[3] + 1e-6
                t0, t1 = (-dep, 0.0) if inside else (0.0, dep)

                def within(t):
                    q = (p[0] + u[0] * t, p[1] + u[1] * t)
                    return b[0] - 0.5 <= q[0] <= b[2] + 0.5 and b[1] - 0.5 <= q[1] <= b[3] + 0.5
                if not (within(t0) and within(t1)):
                    # a location at mid-length (a split clamp bore): the axis runs half the
                    # depth each way, never out past the part
                    for c0, c1 in ((-dep, 0.0), (0.0, dep), (-dep / 2, dep / 2)):
                        if within(c0) and within(c1):
                            t0, t1 = c0, c1
                            break
                # the view box is not the material (an L bracket's flange widens it): where the
                # hole's own walls are drawn, the axis runs between their ends
                d = P(ft.params, "diameter", "dia", "drill_diameter", "thread_diameter", "major_diameter")
                span = _wall_span(v, p, u, d / 2) if d else None
                if span is not None and abs((span[1] - span[0]) - dep) <= max(0.5, 0.05 * dep):
                    t0, t1 = span
            self.centerlines.append((name, (p[0] + u[0] * t0, p[1] + u[1] * t0), (p[0] + u[0] * t1, p[1] + u[1] * t1)))

    def _internal_thread_lines(self, ft: Feature, v: View, p, u) -> None:
        """A tapped hole cut by the section: the drilled walls are the minor diameter
        (thick, hatched up to them); the major diameter is a thin line (ISO 6410-1)."""
        m = re.match(r"M(\d+(?:\.\d+)?)", self.threads.get(ft.id, ""))
        if not m:
            return
        rmaj = float(m.group(1)) / 2
        w = (-u[1], u[0])
        ts = []
        # before the cut is applied the drilled walls are hidden edges
        segs = list(v.lines_v) + [(q[0], q[1], r[0], r[1]) for pl in v.hidden for q, r in zip(pl, pl[1:])]
        for x1, y1, x2, y2 in segs:
            dx, dy = x2 - x1, y2 - y1
            L = math.hypot(dx, dy)
            if L < 0.5 or abs(dx * u[1] - dy * u[0]) > 0.02 * L:
                continue  # not along the hole axis
            o = (x1 - p[0]) * w[0] + (y1 - p[1]) * w[1]
            if not (0.3 * rmaj <= abs(o) < rmaj - 0.05):
                continue
            ta = (x1 - p[0]) * u[0] + (y1 - p[1]) * u[1]
            tb = (x2 - p[0]) * u[0] + (y2 - p[1]) * u[1]
            ts.append((min(ta, tb), max(ta, tb)))
        if not ts:
            return
        spans: list[list[float]] = []
        for a, c in sorted(ts):
            if spans and a <= spans[-1][1] + 0.05:
                spans[-1][1] = max(spans[-1][1], c)
            else:
                spans.append([a, c])
        for a, c in spans:
            for s in (1, -1):
                q0 = (p[0] + u[0] * a + w[0] * s * rmaj, p[1] + u[1] * a + w[1] * s * rmaj)
                q1 = (p[0] + u[0] * c + w[0] * s * rmaj, p[1] + u[1] * c + w[1] * s * rmaj)
                self.thread_lines.append((v.name, q0, q1))

    def _lug_axes_of(self, view: View, ft: Feature) -> tuple:
        """View axes along which a hole sits in a lug (located by the lug's full round)."""
        if ft.kind not in HOLE_KINDS:
            return ()
        from .bodyfaces import on_lug as _on_lug
        out = []
        for k, d in enumerate((view.xdir, view.ydir)):
            j = int(np.argmax(np.abs(d)))
            if _on_lug(ft, self.geo, j):
                out.append("xy"[k])
        return tuple(out)

    def _axis_point(self) -> np.ndarray:
        bb = self.geo.bbox
        return np.array([(bb.min.x + bb.max.x) / 2, (bb.min.y + bb.max.y) / 2, (bb.min.z + bb.max.z) / 2])

    def _positions(self, view: View, pts, axis: str, datum: float, ref: str = "") -> None:
        """`ref`: the datum letter the zero is, or the world face ('-x') it lies on."""
        idx = 0 if axis == "x" else 1
        uniq: dict[float, list] = {}
        on_axis = None
        if self.o.family == "rotational":
            # a feature on the turning axis is located by the axis, not from an edge
            ctr = view.project(np.zeros(3) + self._axis_point())
            on_axis = ctr[idx] if view.name == "front" and not view.looks_along(self.o.A) else None
        for q in pts:
            key = round(abs(q[idx] - datum), 3)
            if abs(key) < 1e-3:
                continue
            if on_axis is not None and abs(q[idx] - on_axis) < 0.01:
                continue
            uniq.setdefault(key, []).append(q)
        if not uniq:
            return
        side = "top" if axis == "x" else "left"
        if view.name == "bottom":  # away from the front view above it
            side = "bottom" if axis == "x" else "left"
        if self.o.family == "rotational" and view.name == "right":
            side = "bottom" if axis == "x" else "left"
        ordinate = len(uniq) >= 3  # three positions and the overall read better as ordinates
        for key in sorted(uniq):
            qs = uniq[key]
            fids = tuple(f for q in qs for f in q[3])
            # the member nearest the dimension side carries the extension line
            if side == "top":
                q = max(qs, key=lambda z: z[1])
            elif side == "bottom":
                q = min(qs, key=lambda z: z[1])
            else:
                q = min(qs, key=lambda z: z[0])
            jw = int(np.argmax(np.abs(view.xdir if axis == "x" else view.ydir)))
            val = Val(key, feature_ids=fids, waxis="XYZ"[jw], quantity="location", what="offset",
                      from_ref=ref or "-" + "xyz"[jw])
            if ordinate:
                self.add(Ann(self.nid("O"), "ordinate", view.name, [[val]], axis=axis, side=side, datum=datum,
                             p1=(q[0], q[1]), r1=q[2], rank=0))
            else:
                if axis == "x":
                    dpt = _extreme_point(view, datum, side, "x")
                    self.add(Ann(self.nid("D"), "linear", view.name, [[val]], orient="h", side=side,
                                 p1=dpt, p2=(q[0], q[1]), r2=q[2], rank=0))
                else:
                    dpt = _extreme_point(view, datum, side, "y")
                    self.add(Ann(self.nid("D"), "linear", view.name, [[val]], orient="v", side=side,
                                 p1=dpt, p2=(q[0], q[1]), r2=q[2], rank=0))
        if ordinate:
            # the zero line at the datum
            dpt = _extreme_point(view, datum, side, axis)
            self.add(Ann(self.nid("O"), "ordinate", view.name, [["0"]], axis=axis, side=side, datum=datum,
                         p1=dpt, rank=0))

    def _chamfer_spot(self, ft: Feature):
        """(view, point) on a visible line of the chamfer seen edge-on."""
        if ft.location is None or ft.axis is None:
            return None
        loc = _vec(ft.location)
        ax = _vec(ft.axis)
        names = [n for n in ("front", "top", "right", "bottom", "left", "rear") if n in self.views]
        if P(ft.params, "radial") is not None and P(ft.params, "diameter") is not None:
            # turned: the cone's silhouette, half way up the chamfer, at the top and bottom
            r = (P(ft.params, "diameter") - P(ft.params, "radial")) / 2
            for n in names:
                v = self.views[n]
                if abs(float(ax @ v.zdir)) > 1e-3:
                    continue
                for sgn in (1.0, -1.0):
                    w = loc + v.ydir * r * sgn if abs(float(ax @ v.ydir)) < 1e-3 else loc + v.xdir * r * sgn
                    p = v.project(w)
                    q = _seg_near(v, p, tol=0.15, hidden=(n == self.section_view))
                    if q is not None:
                        return n, q
            rr = P(ft.params, "diameter") / 2
            for n in names:
                v = self.views[n]
                if not v.looks_along(ax):
                    continue
                cx, cy = v.project(loc)
                c = next((k for k in v.circles if k.visible and math.hypot(k.cx - cx, k.cy - cy) < 0.05
                          and abs(k.r - rr) < 0.05), None)
                if c is not None:
                    return n, (c.cx + c.r * 0.7071, c.cy + c.r * 0.7071)
            return None
        for n in names:  # planar: seen edge-on, the face is a diagonal line
            v = self.views[n]
            if abs(float(ax @ v.zdir)) > 1e-3:
                continue
            q = _seg_near(v, v.project(loc))
            if q is not None:
                return n, q
        return None

    def other_features(self) -> None:
        """Edge breaks as grouped notes ("4X FILLET R2"), one balloon per characteristic."""
        groups: dict[tuple, list[Feature]] = {}
        for ft in self.geo.features:
            p = ft.params
            if ft.kind == FeatureKind.chamfer:
                s = P(p, "size", "width", "distance")
                if s is not None:
                    groups.setdefault(("C", round(s, 3), round(P(p, "angle") or 45.0, 2)), []).append(ft)
            elif ft.kind == FeatureKind.fillet and ft.id not in self.done_edges:
                r = P(p, "radius")
                if r is not None:
                    groups.setdefault(("R", round(r, 3)), []).append(ft)
        # the most common chamfer (three or more edges) is a general note; the others
        # are leadered to their edges
        cgroups = [(k, fs) for k, fs in groups.items() if k[0] == "C" and len(fs) >= 3]
        common = max(cgroups, key=lambda kv: len(kv[1]))[0] if cgroups else None
        for key, fs in sorted(groups.items(), key=lambda kv: kv[0]):
            fids = tuple(f.id for f in fs)
            pre = f"{len(fs)}X " if len(fs) > 1 else ""
            if key == common:
                self.add(Ann(self.nid("N"), "note", None, [[
                    "ALL CHAMFERS SHOWN ", Val(key[1], feature_ids=fids, kind="edge"), " X ",
                    Val(key[2], unit="deg", feature_ids=fids, no_tol=True), " UNLESS OTHERWISE SPECIFIED"]]))
                continue
            if key[0] == "C":
                line = [pre, Val(key[1], feature_ids=fids, kind="edge"), " X ",
                        Val(key[2], unit="deg", feature_ids=fids, no_tol=True)]
                by_view: dict[str, list] = {}
                lost = []
                for ft in fs:
                    spot = self._chamfer_spot(ft)
                    if spot is None:
                        lost.append(ft)
                    else:
                        by_view.setdefault(spot[0], []).append((ft, spot[1]))
                for vn, items in by_view.items():
                    ids = tuple(ft.id for ft, _ in items)
                    # a leader to every edge: no "nX" needed
                    uniq = []
                    for _, q in items:
                        if not any(math.hypot(q[0] - u[0], q[1] - u[1]) < 0.05 for u in uniq):
                            uniq.append(q)
                    if any(math.hypot(q[0] - uniq[0][0], q[1] - uniq[0][1]) > 15.0 for q in uniq[1:]):
                        uniq = uniq[:1]  # far apart: one leader and the count, not a fan across the view
                    ln = [f"{len(items)}X " if len(uniq) < len(items) else "",
                          Val(key[1], feature_ids=ids, kind="edge"), " X ",
                          Val(key[2], unit="deg", feature_ids=ids, no_tol=True)]
                    self.add(Ann(self.nid("L"), "callout", vn, [ln], target=uniq[0], target_r=0.0,
                                 edge_snap=False, extra_targets=uniq[1:]))
                if not lost:
                    continue
                fids = tuple(f.id for f in lost)
                pre = f"{len(lost)}X " if len(lost) > 1 else ""
                line = [pre + "CHAMFER ", Val(key[1], feature_ids=fids, kind="edge"), " X ",
                        Val(key[2], unit="deg", feature_ids=fids, no_tol=True)]
                self.reasons.append(f"{', '.join(fids)}: chamfer {num(key[1])} not found as an edge in any view; "
                                    "given as a note (unlocated)")
            else:
                n_cyl = sum(1 for f in fs if f.axis is not None)
                n_sph = sum(1 for f in fs if f.axis is None)
                if n_cyl >= 8 and n_sph >= 4:
                    line = ["ALL EDGES & CORNERS R", Val(key[1], feature_ids=fids, kind="edge")]
                else:
                    line = [pre + "FILLET R", Val(key[1], feature_ids=fids, kind="edge")]
            self.add(Ann(self.nid("N"), "note", None, [line]))


def _seg_near(view: View, p, tol: float = 0.08, diagonal: bool = True, hidden: bool = False):
    segs = list(view.lines_v)
    if hidden:
        segs += [(a[0], a[1], c[0], c[1]) for pl in view.hidden for a, c in zip(pl, pl[1:])]
    for x1, y1, x2, y2 in segs:
        if diagonal and (abs(x1 - x2) < 1e-4 or abs(y1 - y2) < 1e-4):
            continue
        q = _closest_on_seg((x1, y1), (x2, y2), p)
        if math.hypot(q[0] - p[0], q[1] - p[1]) < tol:
            return q
    return None


def _closest_on_seg(a, c, p):
    ax, ay = a
    dx, dy = c[0] - ax, c[1] - ay
    L = dx * dx + dy * dy
    if L < 1e-12:
        return a
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L))
    return (ax + t * dx, ay + t * dy)


# ---------- binding characteristics ----------

GDT_WORDS = ("flat", "parallel", "perpendic", "true pos", "roughness", " ra", "ra ", "finish",
             "concentric", "runout", "cylindric", "profile", "straight", "circular", "angular", "symmetr",
             "thread", "surface", "visual", "burr", "hardness", "coating")


# a value that belongs to a feature binds to a characteristic with no feature id only
# when the characteristic names that kind of feature ("pin bore height" -> a hole)
KIND_WORDS = {
    "hole": ("hole", "bore", "pin", "thread", "tap", "counterbore", "cbore", "countersink", "csk", "spot"),
    "slot": ("slot", "fin", "groove", "keyway", "keyseat"),
    "pocket": ("pocket", "floor", "recess", "cutout", "window"),
    "step": ("step", "shoulder", "upright", "flange", "base", "lug", "boss", "web", "wall"),
    "gusset": ("gusset", "rib"),
}
# words of a characteristic that is not the body's own size: never an overall dimension
NOT_BODY = ("gusset", "rib", "lug", "fin", "weld", "boss", "pitch")
AXIS_RE = re.compile(r"\b(?:position|size|leg|width|length|height|thickness|depth|pitch) ([XYZ])\b")


def is_weld(c) -> bool:
    d = c.description.lower()
    return "weld" in d and any(w in d for w in ("throat", "leg", "size", "fillet", "groove", "butt"))


def _kind_group(kind) -> str | None:
    k = getattr(kind, "value", str(kind))
    if kind in HOLE_KINDS or "hole" in k or k in ("counterbore", "countersink", "tapped_hole"):
        return "hole"
    return k if k in KIND_WORDS else None


def bind(anns: list[Ann], chars: list, features=None, datums=None, views=None) -> tuple[list, list[str]]:
    """Attach each characteristic to the displayed value it measures. A balloon goes only
    on a value whose feature and meaning match its characteristic: a value of the same
    size elsewhere (a lug offset for a fin pitch, a slot for a plate thickness, the
    part's width for a gusset leg) is never borrowed; the characteristic stays unbound
    and is shown as a flagged note instead.
    Returns (unbound characteristics, reasons)."""
    reasons: list[str] = []
    unbound = []
    vals = [(a, v) for a in anns for v in a.values()]
    group = {f.id: _kind_group(f.kind) for f in (features or [])}

    def names_feature(dl: str, v: Val) -> bool:
        gs = {group.get(fid) for fid in v.feature_ids} - {None}
        if not gs:
            return True
        return any(w in dl for g in gs for w in KIND_WORDS[g])

    for c in chars:
        unit = c.unit
        dl = c.description.lower()
        if is_weld(c):
            # a weld size belongs in a weld symbol on its joint, never on a linear dimension
            unbound.append(c)
            continue
        am = AXIS_RE.search(c.description)
        pitch = "pitch" in dl and "thread" not in dl
        # a location ('position Y 4 from datum B') is a location dimension, never a size in a
        # callout that happens to read the same number (a 4 wide slot)
        locn = bool(re.search(r"\bposition [xyz] [\d.]+ (?:from|below|above|outside|inside)\b", dl))
        loc_vals = {id(v) for a in anns if a.kind in ("linear", "ordinate") for v in a.values()}
        # a location from a datum plane binds to an ordinate only when that chain's zero is
        # the plane (a chain from a lug tip reads the same number for a centred lug hole)
        dmm = re.search(r"\bdatum ([a-z])\b", dl) if locn else None
        dplane = next((d for d in (datums or []) if dmm and d.letter == dmm.group(1).upper()
                       and d.kind == "plane" and d.origin is not None and d.direction is not None), None)
        wrong_zero = set()
        if dplane is not None and views:
            for a in anns:
                if a.kind != "ordinate" or a.view not in views or a.datum is None:
                    continue
                vw = views[a.view]
                k = 0 if a.axis == "x" else 1
                nd = vw.project_dir(_vec(dplane.direction))
                if abs(abs(nd[k]) - 1.0) > 1e-3 or abs(vw.project(_vec(dplane.origin))[k] - a.datum) > 0.01:
                    wrong_zero |= {id(v) for v in a.values()}

        def ok(v: Val) -> bool:
            if v.unit != unit or abs(v.nominal - c.nominal) > 0.005:
                return False
            if locn and id(v) not in loc_vals:
                return False
            if id(v) in wrong_zero:
                return False
            if am and v.waxis and v.waxis != am.group(1):
                return False  # an X position is not a Y position of the same value
            if v.role == "pitch" and not pitch:
                return False  # the pattern's pitch is only ever a pitch
            if v.role == "pattern" and am and not v.waxis:
                return False  # a square's side runs both ways: an X pitch gets its own dimension
            if pitch and not c.feature_id and v.role != "pitch":
                return False  # an unattached pitch (the fins') is the pattern's own value, never an offset
            if not c.feature_id:
                # a width is not a radius, a height is not a diameter
                if (v.prefix.startswith("R") or v.kind == "edge") and not any(
                        w in dl for w in ("radius", "chamfer", "fillet", "edge")):
                    return False
                if v.prefix == DIA and not any(w in dl for w in ("dia", "bore", "pcd", "circle", "journal",
                                                                 "spigot", "thread")):
                    return False
            return True

        body_ok = not any(w in dl for w in NOT_BODY)
        hit = None
        if c.feature_id and (c.kind == "thread" or THREAD_RE.search(c.description)):
            # a thread is the hole's (or the diameter's) callout, whatever size the model carries
            fids = set(c.feature_ids or [c.feature_id])
            hit = next(((a, v) for a, v in vals if v.unit == unit and v.prefix == DIA and fids & set(v.feature_ids)),
                       None)
        if hit is not None:
            pass
        elif c.feature_id:
            def other_feature(a, v) -> bool:
                """A plain dimension already ballooned for another feature (the twin collar
                of the same length): one dimension measures one feature; only an nX
                callout covers several."""
                if a.kind != "linear" or locn:
                    return False  # an ordinate value locates every feature on its line
                cf = set(c.feature_ids or [c.feature_id])
                return any((set(ch.feature_ids or [ch.feature_id]) - {None}) and
                           not (set(ch.feature_ids or [ch.feature_id]) & cf) for ch in v.chars)
            hit = next(((a, v) for a, v in vals if ok(v) and c.feature_id in v.feature_ids
                        and not other_feature(a, v)), None)
            if hit is None and body_ok:
                # a size of the feature that is the body's own (a full-width step)
                hit = next(((a, v) for a, v in vals if ok(v) and v.generic and not other_feature(a, v)
                            and (not am or v.waxis == am.group(1))), None)
        elif pitch:
            hit = next(((a, v) for a, v in vals if ok(v) and names_feature(dl, v)), None)
        else:
            # a value that says what it is (the fins between slots) binds by that name
            hit = next(((a, v) for a, v in vals if ok(v) and v.role and re.search(rf"\b{v.role}s?\b", dl)), None)
        if hit is not None or c.feature_id or pitch:
            pass
        else:
            if body_ok:
                hit = next(((a, v) for a, v in vals if ok(v) and v.generic), None)
            if hit is None:
                cands = [(a, v) for a, v in vals if ok(v) and not v.generic and names_feature(dl, v)]
                if len(cands) == 1:
                    hit = cands[0]
        if hit is None and c.feature_id and abs(c.nominal) < 1e-9 and not is_note_characteristic(c):
            # the plan has no nominal (it asks the engineer); show it on the feature's note
            # and say so, never silently
            hit = next(((a, v) for a, v in vals if c.feature_id in v.feature_ids and a.kind == "note"), None)
            if hit is not None:
                reasons.append(f"{c.id} '{c.description}' has no nominal in the inspection plan; "
                               f"the drawing shows {hit[1].render()} from the geometry")
        if hit is None:
            unbound.append(c)
            continue
        a, v = hit
        if v.chars and (abs(v.chars[0].plus - c.plus) > 1e-9 or abs(v.chars[0].minus - c.minus) > 1e-9):
            reasons.append(f"{c.id} and {v.chars[0].id} measure the same value with different tolerances")
        if v.chars and c.requirement and not v.chars[0].requirement:
            v.chars.insert(0, c)  # the print's row sets the limits shown; a drafted row never overrides it
        else:
            v.chars.append(c)
    return _onto_overall(unbound, vals, reasons), reasons


def _onto_overall(unbound: list, vals: list, reasons: list[str]) -> list:
    """A feature's length that is the part's own overall size in that direction (the
    plate's thickness read as its rim's length, a disc's width as its outside face's
    length) is the overall dimension already drawn on the edge view: it shares that
    dimension and its balloon, never a 'LENGTH 6.35' note beside it. Only a plain length
    or thickness row, only onto a value that already carries a featureless overall row of
    the same size and limits, and never across axes."""
    out = []
    for c in unbound:
        dl = (c.description or "").lower()
        if (not c.feature_id or is_weld(c) or not re.search(r"\b(length|thickness|width)\b", dl)
                or re.search(r"\b(position|pitch|from|dia|radius|depth|thread)\b", dl) or AXIS_RE.search(c.description)):
            out.append(c)
            continue
        hit = next((v for a, v in vals if a.kind == "linear" and v.unit == c.unit and abs(v.nominal - c.nominal) <= 0.005
                    and any(not ch.feature_id and re.match(r"\s*(overall|sheet thickness)\b", (ch.description or ""), re.I)
                            and abs(ch.plus - c.plus) < 1e-9 and abs(ch.minus - c.minus) < 1e-9 for ch in v.chars)), None)
        if hit is None:
            out.append(c)
            continue
        hit.chars.append(c)
        reasons.append(f"{c.id} '{c.description}' is the overall size already dimensioned; it shares that dimension")
    return out


def is_note_characteristic(c) -> bool:
    if getattr(c, "kind", None) == "note":
        return True  # a process check (wall thickness at n points, tap test, mass): a ballooned note
    d = f" {c.description.lower()} "
    if "position" in d and abs(c.nominal) < 1e-9:
        return True  # true position tolerance, not a size
    return any(w in d for w in GDT_WORDS)
