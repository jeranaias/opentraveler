"""Checker rules. Each rule reads the SheetModel (and, when given, the inspection
plan, the part requirements, the drawing record and the part geometry) and
yields Violations tagged with a rule id from docs/drawing-checklist.md.

Minor findings of one rule are rolled up into one finding per sheet (with a
count and example locations). Critical and major findings are reported one
per item, because each one is a markup the drafter must clear.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum

from .svgsheet import (Balloon, Circ, Rect, Seg, SheetModel, Txt, View, inflate, point_circle_dist, point_seg_dist,
                       rect_contains, rect_overlap, seg_hits_rect, seg_intersect)

_log = logging.getLogger(__name__)

try:
    from mfgr.drawing.layout import LAY02_BALLOON_INFLATE, LAY02_TEXT_BALLOON_INFLATE, LAY02_TEXT_INFLATE
except ImportError:
    LAY02_TEXT_INFLATE = -0.15
    LAY02_TEXT_BALLOON_INFLATE = 0.25
    LAY02_BALLOON_INFLATE = -0.15


class Severity(str, Enum):
    critical = "critical"
    major = "major"
    minor = "minor"


@dataclass
class Violation:
    rule: str
    severity: Severity
    message: str
    where: tuple[float, float] | None = None  # sheet mm, origin top-left, y down
    count: int = 1

    def to_dict(self) -> dict:
        return {"rule": self.rule, "severity": self.severity.value, "message": self.message,
                "where": None if self.where is None else [round(self.where[0], 1), round(self.where[1], 1)],
                "count": self.count}

    def __str__(self) -> str:
        at = "" if self.where is None else f" @({self.where[0]:.0f},{self.where[1]:.0f})"
        return f"{self.severity.value.upper():8s} {self.rule}{at}  {self.message}"


@dataclass
class Config:
    min_text_size: float = 3.5  # font size (em), mm
    min_cap_height: float = 2.5
    min_title_label: float = 1.8
    fill_min: float = 0.40
    fill_max: float = 0.80  # the cluster-box union overstates use; quad A3 2:1 reads clear at 77% (round 27)
    view_share_min: float = 0.10  # LAY-12: principal views' box, share of the drawing area
    # LAY-13: largest principal view width / sheet width (0.40 when enforced; None keeps legacy hero sheets unchanged)
    view_width_share_min: float | None = None
    overrun_min: float = 1.5
    overrun_max: float = 6.0
    standard_scales: tuple[float, ...] = (1, 1 / 2, 1 / 5, 1 / 10, 1 / 20, 1 / 50, 1 / 100, 2, 5, 10, 20, 50)


@dataclass
class Ctx:
    sheet: SheetModel
    plan: list[dict] | None = None  # [{"id","nominal","plus","minus","critical","description","unit"}]
    plan_datums: list[dict] | None = None  # InspectionPlan.datums: [{"letter","kind","feature_id","source",...}]
    meta: dict | None = None  # part requirements (examples/hero/*.meta.json shape)
    drawing: dict | None = None  # mfgr.model.Drawing as dict
    geometry: dict | None = None  # mfgr.model.PartGeometry as dict
    cfg: Config = field(default_factory=Config)

    # ---- derived helpers
    def texts(self, *regions: str) -> list[Txt]:
        return [t for t in self.sheet.texts if not regions or t.region in regions]

    def principal_views(self) -> list[View]:
        return [v for v in self.sheet.views if not v.pictorial]


def _c(r: Rect) -> tuple[float, float]:
    return ((r[0] + r[2]) / 2, (r[1] + r[3]) / 2)


def _roll(rule: str, sev: Severity, what: str, hits: list[tuple[float, float] | None]) -> list[Violation]:
    if not hits:
        return []
    ex = ", ".join(f"({p[0]:.0f},{p[1]:.0f})" for p in hits[:3] if p)
    more = f" (e.g. {ex})" if ex else ""
    return [Violation(rule, sev, f"{len(hits)} x {what}{more}", hits[0], len(hits))]


def _safe_float(val: object, default: float | None = None) -> float | None:
    """Coerce scalar to finite float, logging and returning default on bool or malformed input."""
    if val is None or isinstance(val, bool):
        return default
    try:
        v = float(val)
    except (TypeError, ValueError):
        _log.warning("Ignoring non-numeric tolerance/dimension field value %r", val)
        return default
    return v if math.isfinite(v) else default


# ---------------------------------------------------------------- number parsing

_TOK = re.compile(r"(±\s*|[+\-](?=\d|\.\d))?(\d+(?:\.\d+)?|\.\d+)")


@dataclass
class NumTok:
    value: float
    text: str
    decimals: int
    kind: str  # nominal | tol | count | thread | angle | other
    signed: float  # value with sign for tolerances


def numbers(s: str) -> list[NumTok]:
    out = []
    for m in _TOK.finditer(s):
        sign, txt = (m.group(1) or "").strip(), m.group(2)
        a, b = m.start(), m.end()
        prev = s[a - 1] if a > 0 else " "
        nxt = s[b] if b < len(s) else " "
        nxt2 = s[b:b + 2]
        dec = len(txt.split(".")[1]) if "." in txt else 0
        v = float(txt)
        # Reject +/- as a tolerance sign when attached to an alphanumeric code/thread (e.g. M10x1.5-6H, PN-10)
        is_alnum_prefix = (a > 0 and s[a - 1].isalnum())
        if sign in ("+", "-") and (is_alnum_prefix or (nxt.isalpha() and nxt not in "Xx")):
            sign = ""
        if sign:
            kind = "tol"
        elif (nxt2 in ("X ", "x ") or (nxt in "Xx" and b + 1 == len(s))) and "." not in txt:
            kind = "count"
        elif nxt == "°":
            kind = "angle"
        elif prev.isalpha() and prev not in "Ø⌀R":
            # 'M10' or 'M8x1.25' -> thread ONLY when uppercase/lowercase M with word/space/boundary start
            is_metric_thread = prev in "Mm" and (a < 2 or not s[a - 2].isalpha())
            kind = "thread" if is_metric_thread else "other"
        elif prev in "x×X" and a >= 2 and s[a - 2].isdigit():
            kind = "other"  # pitch of M10x1.5
        elif prev == "-" and a >= 2 and s[a - 2].isalnum():
            kind = "other"  # hyphenated suffix (e.g. -6H thread class, -20 UNC)
        elif prev in "-/":
            kind = "other"
        elif nxt.isalpha() and nxt not in "Xx":
            kind = "other"  # trailing designator attached without space (e.g. 6H)
        else:
            kind = "nominal"
        signed = -v if sign == "-" else v
        out.append(NumTok(v, txt, dec, kind, signed))
    return out


def _fmt(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".")


_FIT = re.compile(r"^(?:[A-Z]{1,2}|[a-z]{1,2})\d{1,2}$")
_THREAD = re.compile(r"M\s*(\d+(?:\.\d+)?)(?:\s*[x×X]\s*(\d+(?:\.\d+)?))?(?:\s*-\s*(\d[A-Za-z]{1,2}))?")


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s).replace("×", "x").replace("X", "x").upper()


# ================================================================ TOL / CMP rules

GDT_WORDS = ("RUNOUT", "POSITION", "FLATNESS", "PERPENDICULAR", "PARALLEL", "CONCENTRIC", "PROFILE",
             "CYLINDRICITY", "ROUNDNESS", "CIRCULARITY", "SYMMETRY", "STRAIGHTNESS", "ANGULARITY")


def _neighbours(t: Txt, pool: list[Txt], dx: float = 18.0, dy: float = 1.3) -> list[Txt]:
    """Texts that read as part of t's callout: on the same line just to the right,
    or stacked directly above/below its end (stacked tolerances)."""
    out = [t]
    h = t.size
    for o in pool:
        if o is t:
            continue
        if t.rot != o.rot:
            continue
        if t.rot == 0:
            same_line = abs(o.y - t.y) < 0.35 * h and -0.5 <= o.box[0] - t.box[2] <= dx
            stacked = abs(o.y - t.y) <= dy * h + 0.6 * h and o.box[0] >= t.box[0] - 1 and o.box[0] - t.box[2] <= 6
            if same_line or (stacked and o is not t and abs(o.y - t.y) > 0.35 * h):
                out.append(o)
        else:
            same_line = abs(o.x - t.x) < 0.35 * h and -0.5 <= t.box[1] - o.box[3] <= dx
            if same_line:
                out.append(o)
    return out


def rule_tol01(ctx: Ctx) -> list[Violation]:
    """TOL-01 / TOL-07: every tolerance in the part requirements is on the sheet."""
    meta = ctx.meta or {}
    reqs = meta.get("tolerances") or []
    if not reqs:
        return []
    pool = [t for t in ctx.sheet.texts if t.region in ("sheet", "notes")]
    out = []
    for rq in reqs:
        if not isinstance(rq, dict):
            _log.warning("Skipping non-dict tolerance entry in meta.tolerances: %r", rq)
            continue
        name = rq.get("feature", "?")
        nom = _safe_float(rq.get("nominal"), 0.0 if rq.get("nominal") is None else None)
        p = _safe_float(rq.get("plus"), 0.0 if rq.get("plus") is None else None)
        m = _safe_float(rq.get("minus"), 0.0 if rq.get("minus") is None else None)
        if nom is None or p is None or m is None:
            _log.warning("Skipping malformed tolerance entry for %r: %r", name, rq)
            continue
        note = (rq.get("note") or "").strip()
        crit = bool(rq.get("critical"))
        sev = Severity.critical if crit else Severity.major
        fit = next((w for w in re.split(r"[\s,;()]+", note) if _FIT.match(w)), None)
        # a thread requirement says so, or carries a pitch or class; "M5 counterbore" is a clearance hole
        thr = _THREAD.search(name + " " + note) if re.search(
            r"\bthread|\btapped\b|\bM\d+(?:\.\d+)?\s*[x×X]\s*\d|\bM\d+(?:\.\d+)?\s*-\s*\d[A-Za-z]", name + " " + note,
            re.I) else None
        gdt = nom == 0.0 or any(w in (name + " " + note).upper() for w in GDT_WORDS)
        want = f"{name} {_fmt(nom)}" + (f" {fit}" if fit else "") + (
            f" (+{_fmt(p)}/-{_fmt(m)})" if (p or m) else "")
        if thr:
            desig = _norm(thr.group(0))
            ok = any(desig in _norm(t.s) for t in pool)
            if not ok and thr.group(3) is None:
                ok = any(_norm(f"M{thr.group(1)}") in _norm(t.s) for t in pool)
            if not ok:
                out.append(Violation("TOL-07", sev, f"thread {thr.group(0)} ({name}) is not called out with its "
                                                    "designation and class"))
            continue
        if gdt and nom == 0.0:
            ok = _gdt_present(ctx, pool, p, note)
            if not ok:
                out.append(Violation("TOL-01", sev, f"geometric requirement '{name}' ({note or _fmt(p)}) has no "
                                                    "feature control frame or note on the sheet"))
            continue
        kinds = ("nominal", "angle") if re.search(r"\bangle\b|°", name + " " + note, re.I) else ("nominal",)
        cands = [t for t in pool if any(abs(n.value - nom) < 5e-4 and n.kind in kinds for n in numbers(t.s))]
        # A keyway depth is dimensioned across the shaft (d - t1, tolerance flipped) or across the
        # hub bore (d + t2, same tolerance), as ISO/DIN 6885 and ASME practice give it.
        alts = _keyway_alternatives(ctx, pool, name + " " + note, nom, p, m)
        if not cands and not any(_tol_shown(pool, an, ap, am, fit, kinds) for an, ap, am in alts):
            out.append(Violation("TOL-01", sev, f"{want}: the value {_fmt(nom)} is not dimensioned anywhere"))
            continue
        good = _tol_shown(pool, nom, p, m, fit, kinds) or any(_tol_shown(pool, an, ap, am, fit, kinds)
                                                               for an, ap, am in alts)
        if not good and "angle" in kinds and p == m and any(
                re.search(rf"ANGLES?\s*±\s*{re.escape(_fmt(p))}\s*°", t.s.upper()) for t in ctx.sheet.texts):
            good = True  # the general angle tolerance is the requirement
        if not good and re.search(r"\bweld|\bfillet", name + " " + note, re.I) and _weld_limits_noted(ctx, p, m):
            good = True  # AWS A2.4: the symbol carries the size, a note carries its limits
        if not good:
            out.append(Violation("TOL-01", sev, f"{want}: shown without its tolerance (general tolerance would "
                                                "apply)", _c(cands[0].box) if cands else None))
    return out


def _weld_limits_noted(ctx: Ctx, p: float, m: float) -> bool:
    """A sheet note gives the weld-size limits: it names weld (or fillet) size and states the
    same +p/-m. AWS A2.4 puts only the size in the symbol; limits go in a note or spec."""
    lims = {f"+{_fmt(p)}/-{_fmt(m)}", f"+{_fmt(p)}-{_fmt(m)}"}
    if not m:
        lims |= {f"+{_fmt(p)}/0", f"+{_fmt(p)}/-0"}
    for t in ctx.sheet.texts:
        if t.region != "notes":
            continue
        u = re.sub(r"\s+", "", t.s.upper())
        if ("WELD" in u or "FILLET" in u) and "SIZE" in u and any(lim in u for lim in lims):
            return True
    return False


def _keyway_alternatives(ctx: Ctx, pool: list[Txt], words: str, nom: float, p: float,
                         m: float) -> list[tuple[float, float, float]]:
    if not re.search(r"\bkey\s*(way|seat)|\bt[12]\b", words, re.I) or nom <= 0:
        return []
    ds = {round(float(x), 4) for t in ctx.sheet.texts for x in re.findall(r"[Ø⌀]\s*(\d+(?:\.\d+)?)", t.s)}
    for f in (ctx.geometry or {}).get("features") or []:
        d = (f.get("params") or {}).get("diameter")
        if d:
            ds.add(round(float(d), 4))
    hub = not re.search(r"\bt1\b|\bshaft\b", words, re.I) and re.search(r"\bhub\b|\bbore\b|\bt2\b", words, re.I)
    if hub:
        return [(round(d + nom, 4), p, m) for d in ds if d > nom]
    return [(round(d - nom, 4), m, p) for d in ds if d > 2 * nom]


def _tol_shown(pool: list[Txt], nom: float, p: float, m: float, fit: str | None, kinds: tuple) -> bool:
    cands = [t for t in pool if any(abs(n.value - nom) < 5e-4 and n.kind in kinds for n in numbers(t.s))]
    good = False
    for t in cands:
        grp = _neighbours(t, pool)
        words = set(w for g in grp for w in re.split(r"[\s()/]+", g.s))
        toks = [n for g in grp for n in numbers(g.s)]
        if fit and fit in words:
            good = True
        tol_vals = {round(n.signed, 4) for n in toks if n.kind == "tol"}
        has_zero = any(n.kind in ("nominal", "other") and n.value == 0 and n.text in ("0", "0.0", "0.00", "0.000")
                       for n in toks)
        if p == m and p > 0 and any(n.kind == "tol" and abs(n.value - p) < 5e-5 and "±" in g.s
                                    for g in grp for n in numbers(g.s)):
            good = True
        if p != m:
            up_ok = (p == 0 and (has_zero or round(-m, 4) in tol_vals)) or round(p, 4) in tol_vals
            lo_ok = (m == 0 and (has_zero or round(p, 4) in tol_vals)) or round(-m, 4) in tol_vals
            if up_ok and lo_ok:
                good = True
        noms = {round(n.value, 4) for n in toks if n.kind in ("nominal", "other")}
        if (p or m) and (p == 0 or round(nom + p, 4) in noms) and (m == 0 or round(nom - m, 4) in noms) \
                and (round(nom + p, 4) != round(nom - m, 4)):
            good = True
        if good:
            break
    return good


def _gdt_present(ctx: Ctx, pool: list[Txt], tol: float, note: str) -> bool:
    letters = set(re.findall(r"\b([A-Z])\b(?:-([A-Z]))?", note.upper().replace("DATUM", " ")))
    datums = {a for a, b in letters} | {b for a, b in letters if b}
    single = [t for t in pool if re.fullmatch(r"[A-Z](-[A-Z])?", t.s)]
    for t in pool:
        if t.region == "notes" and "UNLESS" in t.s.upper():
            continue
        toks = numbers(t.s)
        if not any(abs(n.value - tol) < 5e-5 and n.kind in ("nominal", "other") for n in toks):
            continue
        if any(w in t.s.upper() for w in GDT_WORDS):
            return True
        if t.region == "sheet" and _boxed(t, ctx.sheet.segs):
            # a frame drawn in strokes: the symbol is a stroke glyph, and the zone and the
            # datum references are separate boxed texts on the same row
            row = [o for o in pool if o is not t and o.region == "sheet" and abs(o.y - t.y) < 0.3 * t.size
                   and 0 <= o.box[0] - t.box[2] <= 12 and _boxed(o, ctx.sheet.segs)]
            refs = {x for o in row for x in re.split(r"[-\s|]+", o.s) if re.fullmatch(r"[A-Z]", x)}
            if not datums or datums <= refs:
                return True
        cx, cy = _c(t.box)
        near = [s for s in single if math.hypot(_c(s.box)[0] - cx, _c(s.box)[1] - cy) < 25]
        if near and (not datums or any(set(s.s.split("-")) & datums for s in near)):
            return True
    return False


def _diagonal(v: float, decimals: int) -> float | None:
    """If v reads as a·√2 for a round a (a multiple of 0.5), return a."""
    if decimals < 2:
        return None
    a = v / math.sqrt(2)
    r = round(a * 2) / 2
    if r > 0 and abs(a - r) <= 0.006 and abs(v - round(v * 4) / 4) > 1e-6:
        return r
    return None


def rule_cmp04_decimals(ctx: Ctx) -> list[Violation]:
    """CMP-04: a nominal with more than two decimals, or one that is a round number
    times √2, is a derived value (a tangent point, a diagonal, a chamfer hypotenuse)."""
    out = []
    pool = ctx.texts("sheet", "notes")
    for t in pool:
        u = t.s.upper()
        if t.region == "notes" and ("UNLESS" in u or "LINEAR" in u or "±" in u):
            continue  # the general tolerance block
        if re.search(r"\b\d+(?:\.\d+)?\s*KG\b", u):
            continue  # a mass in kg to the gram (1.250 KG) is a weight, not a coordinate
        if any(w in u for w in GDT_WORDS):
            continue  # a geometric tolerance value (0.003) is a zone, not a coordinate; TOL-08 covers the form
        if t.region == "sheet" and _boxed(t, ctx.sheet.segs):
            continue  # a feature-control-frame compartment (0.003) or a basic dimension: not a coordinate
        # Overall 3-axis bounding envelope "L X W X H MM" in source-control tables is an envelope, not a 45° diagonal
        is_envelope_triple = bool(re.fullmatch(r"\s*\d+(?:\.\d+)?\s*X\s*\d+(?:\.\d+)?\s*X\s*\d+(?:\.\d+)?\s*MM\s*", u))
        grp = [n for g in _neighbours(t, pool) for n in numbers(g.s) if n.kind == "nominal"]
        chamfer = "CHAMFER" in u
        for n in numbers(t.s):
            if n.kind != "nominal":
                continue
            limit_pair = any(o is not n and o.decimals >= 2 and 0 < abs(o.value - n.value) <= 1.0 for o in grp)
            diag = None if is_envelope_triple else _diagonal(n.value, n.decimals)
            if chamfer and (diag is not None or n.decimals > 2):
                leg = f"{_fmt(diag)} X 45°" if diag is not None else "the leg length X 45°"
                out.append(Violation("CMP-04", Severity.major,
                                     f"'{t.s}': {n.text} is the chamfer hypotenuse, not its leg; write {leg}",
                                     _c(t.box)))
                break
            if n.decimals > 2 and not limit_pair:
                out.append(Violation("CMP-04", Severity.major,
                                     f"'{t.s}': {n.text} has {n.decimals} decimals - a derived coordinate, not a "
                                     "design value; dimension the intent (bolt circle, angle, basic size)",
                                     _c(t.box)))
                break
            if diag is not None and not limit_pair and n.value >= 2:
                out.append(Violation("CMP-04", Severity.major,
                                     f"'{t.s}': {n.text} = {_fmt(diag)} x √2 - a diagonal derived from a square "
                                     f"pattern or a 45° edge; dimension the design value ({_fmt(diag)})",
                                     _c(t.box)))
                break
    return out


_TOL08_CAD_MASTER = re.compile(
    r"\b(?:PROFILE|CONTOUR)\s+PER\s+3D\s+CAD\b|\bCNC\s+ROUTER\s+PROFILE\s+ATTACHED\b"
    r"|\b1:1\b.*\bPROFILE\b.*\.DXF\b",
    re.I,
)
_TOL08_STRIP = re.compile(
    r"\b[23]D\b"
    r"|\([A-Z][A-Z0-9_.*/-]{2,}\)"
    r"|\([A-Z]{2,}-[A-Z0-9_.*/ -]{1,}\)"
    r"|\([A-Z]{2,}-[A-Z0-9_.*/-]{1,}\b"
    r"|\b[A-Z]{2,}-[A-Z0-9_.*/-]*\d[A-Z0-9_.*/-]*\b"
    r"|\b[A-Z0-9_-]+\.(?:DXF|STEP|STP|STL|PDF|SVG)\b"
    r"|\b\d+:\d+\b"
    r"|\b(?:ASME|ISO|ASTM|AMS|MIL|DIN)\s+[A-Z0-9.-]+\b",
    re.I,
)


def rule_tol08_gdt_notes(ctx: Ctx) -> list[Violation]:
    """TOL-08: geometric tolerances are feature control frames attached to the
    feature, and datums are datum feature symbols - never notes."""
    out = []
    segs = ctx.sheet.segs
    for t in ctx.texts("sheet", "notes"):
        u = t.s.upper()
        if "UNLESS" in u:
            continue
        if _TOL08_CAD_MASTER.search(u):
            continue
        word = next((w for w in GDT_WORDS if re.search(rf"\b{w}\b", u)), None)
        body = re.sub(r"^\s*\d+\.\s*", "", t.s) if t.region == "notes" else t.s
        clean_body = _TOL08_STRIP.sub(" ", body)
        if word and any(n.kind in ("nominal", "other") for n in numbers(clean_body)) and not _boxed(t, segs):
            out.append(Violation("TOL-08", Severity.major,
                                 f"'{t.s}': {word.lower()} is written as text; draw a feature control frame "
                                 "attached to the controlled feature, referencing datum feature symbols",
                                 _c(t.box)))
        m = re.search(r"\(\s*\d*\.?\d+\s*/\s*-\s*0(?:\.0+)?\s*\)", t.s)
        if m:
            out.append(Violation("TOL-08", Severity.major,
                                 f"'{t.s}': '{m.group(0)}' gives a geometric tolerance a plus/minus suffix; a "
                                 "geometric tolerance is a zone in its frame, with no limits after it", _c(t.box)))
        if re.search(r"\bDATUMS?\s+[A-Z](\s*(AND|,|&)\s*[A-Z])*\s*(=|IS|ARE)", u):
            out.append(Violation("TOL-08", Severity.major,
                                 f"'{t.s}': a datum is defined in a note; attach a datum feature symbol to the "
                                 "datum feature itself", _c(t.box)))
    return out


_BOXED_BIN = 10.0
_BOXED_CACHE: dict[str, tuple[dict[int, list[Seg]], dict[int, list[Seg]]]] = {}


def _segs_digest(segs: list[Seg]) -> str:
    """Content-bound cache key over axis-aligned segments (immune to GC id() reuse)."""
    h = hashlib.blake2b(digest_size=16)
    h.update(len(segs).to_bytes(8, "little", signed=False))
    for s in segs:
        if abs(s.y1 - s.y2) < 0.05 or abs(s.x1 - s.x2) < 0.05:
            h.update(f"{round(s.x1, 3)},{round(s.y1, 3)},{round(s.x2, 3)},{round(s.y2, 3)};".encode("ascii"))
    return h.hexdigest()


def _axis_seg_bins(segs: list[Seg]) -> tuple[dict[int, list[Seg]], dict[int, list[Seg]]]:
    key = _segs_digest(segs)
    got = _BOXED_CACHE.get(key)
    if got is not None:
        return got
    if len(_BOXED_CACHE) >= 8:
        _BOXED_CACHE.clear()
    h_bins: dict[int, list[Seg]] = {}
    v_bins: dict[int, list[Seg]] = {}
    b = _BOXED_BIN
    for s in segs:
        if abs(s.y1 - s.y2) < 0.05:
            h_bins.setdefault(int(s.y1 // b), []).append(s)
        elif abs(s.x1 - s.x2) < 0.05:
            v_bins.setdefault(int(s.x1 // b), []).append(s)
    got = (h_bins, v_bins)
    _BOXED_CACHE[key] = got
    return got


def _boxed(t: Txt, segs: list[Seg], pad: float | None = None) -> bool:
    """True if t sits in a frame: horizontal lines just above and below it that span
    it, and vertical lines just left and right of it (a datum symbol or an FCF cell).
    Frames are drawn as strokes around separate texts, one text per compartment."""
    if pad is None:
        pad = max(3.0, 0.95 * t.size)  # a 3.5 letter centred in a 7.6 wide datum box
    x0, y0, x1, y1 = t.box
    h_bins, v_bins = _axis_seg_bins(segs)
    b = _BOXED_BIN
    above = below = left = right = False
    for gy in range(int((y0 - pad) // b), int((y1 + pad) // b) + 1):
        for s in h_bins.get(gy, ()):
            sx0, sx1 = (s.x1, s.x2) if s.x1 < s.x2 else (s.x2, s.x1)
            if sx0 <= x0 + 0.3 and sx1 >= x1 - 0.3:
                if y0 - pad <= s.y1 <= y0 + 0.2:
                    above = True
                if y1 - 0.2 <= s.y1 <= y1 + pad:
                    below = True
                if above and below:
                    break
        if above and below:
            break
    if not (above and below):
        return False
    for gx in range(int((x0 - pad) // b), int((x1 + pad) // b) + 1):
        for s in v_bins.get(gx, ()):
            sy0, sy1 = (s.y1, s.y2) if s.y1 < s.y2 else (s.y2, s.y1)
            if sy0 <= y0 + 0.3 and sy1 >= y1 - 0.3:
                if x0 - pad <= s.x1 <= x0 + 0.2:
                    left = True
                if x1 - 0.2 <= s.x1 <= x1 + pad:
                    right = True
                if left and right:
                    return True
    return left and right


def rule_con08_callouts(ctx: Ctx) -> list[Violation]:
    """CON-08 / CMP-06: non-standard or misleading callout wording."""
    out = []
    for t in ctx.texts("sheet", "notes"):
        u = t.s.upper()
        if re.search(r"\bWIDE STEP\b", u):
            out.append(Violation("CMP-06", Severity.major,
                                 f"'{t.s}': 'WIDE STEP' is not a feature; a step is two located dimensions, and "
                                 "this callout usually hides a misread feature (lug, slot, gusset, clamp slit)",
                                 _c(t.box)))
        if re.search(r"\bF\d{3}\b", t.s):
            out.append(Violation("CON-08", Severity.major,
                                 f"'{t.s}': an internal feature id is printed on the sheet; name the feature or "
                                 "attach the requirement to it", _c(t.box)))
        if any("UNDERCUT" in c and "THREAD" in c and "DIN 509" in c for c in re.split(r"[;\n]", u)):
            out.append(Violation("CON-08", Severity.major,
                                 f"'{t.s}': DIN 509 covers grinding undercuts, not thread undercuts; a thread "
                                 "undercut is to DIN 76 (ISO 4755) and is dimensioned at the thread", _c(t.box)))
        if re.search(r"\bDEEP FROM\b.*\bBORE WALL\b|\bFROM\b.*\bBORE WALL\b", u):
            out.append(Violation("CMP-04", Severity.major,
                                 f"'{t.s}': a hub keyway depth is given across the bore (bore + t2, e.g. 28.3), "
                                 "measured from the opposite bore wall - not from the wall it is cut in",
                                 _c(t.box)))
    return out


def rule_cmp01_turned_lengths(ctx: Ctx) -> list[Violation]:
    """CMP-01 / CMP-02: on a turned part, the step lengths must cover the overall
    length. Lengths measured between chamfers leave the chamfer widths undefined
    and the chain no longer closes on the overall length."""
    geo = ctx.geometry
    if not isinstance(geo, dict) or not geo.get("is_rotational"):
        return []
    feats = geo.get("features") or []
    if not isinstance(feats, list):
        _log.warning("CMP-01 skipped: malformed geometry features (%s)", type(feats).__name__)
        return []
    bb = geo.get("bbox")
    if not isinstance(bb, dict) or not isinstance(bb.get("min"), dict) or not isinstance(bb.get("max"), dict):
        _log.warning("CMP-01 skipped: geometry missing valid bbox.min/max")
        return []
    lo, hi = bb["min"], bb["max"]
    size = {}
    for k in "xyz":
        lo_k = _safe_float(lo.get(k), None)
        hi_k = _safe_float(hi.get(k), None)
        if lo_k is None or hi_k is None:
            _log.warning("CMP-01 skipped: missing numeric bbox.%s bounds", k)
            return []
        size[k] = hi_k - lo_k

    turned_valid: list[tuple[dict, float, float]] = []
    for f in feats:
        if not isinstance(f, dict) or f.get("kind") != "turned_diameter":
            continue
        loc = f.get("location")
        params = f.get("params")
        if not isinstance(loc, dict) or not isinstance(params, dict):
            _log.warning("CMP-01 ignored turned_diameter without location/params: %r", f)
            continue
        fl = _safe_float(params.get("length"), None)
        if fl is not None and fl > 0.0:
            turned_valid.append((f, fl, 0.0))
    if len(turned_valid) < 2:
        return []

    ax = "z"
    a = turned_valid[0][0].get("axis")
    if isinstance(a, dict) and a:
        ax = max("xyz", key=lambda k: abs(_safe_float(a.get(k), 0.0) or 0.0))
    ivs_list: list[tuple[float, float]] = []
    for f, fl, _ in turned_valid:
        loc_ax = _safe_float(f["location"].get(ax), None)
        if loc_ax is None:
            _log.warning("CMP-01 ignored turned_diameter lacking coordinate %r: %r", ax, f.get("location"))
            continue
        ivs_list.append((loc_ax - fl / 2.0, loc_ax + fl / 2.0))
    if len(ivs_list) < 2:
        return []
    ivs = sorted(ivs_list)
    z0 = _safe_float(lo.get(ax), ivs[0][0])
    z1 = _safe_float(hi.get(ax), ivs[-1][1])
    assert z0 is not None and z1 is not None
    gaps, cur = [], z0
    for s, e in ivs:
        if s - cur > 0.2:
            gaps.append((cur, s))
        cur = max(cur, e)
    if z1 - cur > 0.2:
        gaps.append((cur, z1))
    total = sum(e - s for s, e in gaps)
    if total <= 0.2:
        return []
    # The sheet is right if it gives the face-to-face lengths: each chamfer gap belongs
    # to the step on one side of it. Try every assignment of the gaps and match the
    # resulting lengths against the values printed on the sheet (as a multiset). One
    # step may stay undimensioned: it is the link left out of a chain closed by the
    # overall length.
    printed: dict[float, int] = defaultdict(int)
    for t in ctx.texts("sheet"):
        for n in numbers(t.s):
            if n.kind == "nominal":
                printed[round(n.value, 2)] += 1
    if printed:
        n_steps = len(ivs)
        # a gap that holds two chamfers (one on each shoulder) splits between them
        cz_vals: list[float] = []
        for f in feats:
            if isinstance(f, dict) and f.get("kind") == "chamfer" and isinstance(f.get("location"), dict):
                cv = _safe_float(f["location"].get(ax), None)
                if cv is not None:
                    cz_vals.append(cv)
        cz = sorted(cz_vals)
        pieces = []
        for gs, ge in gaps:
            inside = [z for z in cz if gs - 0.05 <= z <= ge + 0.05]
            cuts = [(a_ + b_) / 2 for a_, b_ in zip(inside, inside[1:])]
            edges = [gs] + cuts + [ge]
            pieces += list(zip(edges, edges[1:]))
        owners = []  # per gap piece: candidate step indices it may belong to
        for gs, ge in pieces:
            left = max((k for k, (s, e) in enumerate(ivs) if e <= gs + 0.2), default=None)
            right = min((k for k, (s, e) in enumerate(ivs) if s >= ge - 0.2), default=None)
            owners.append([k for k in (left, right) if k is not None] or [None])
        best = n_steps
        combos = 1
        for o in owners:
            combos *= len(o)
        if combos <= 4096:
            base_lens = [e - s for s, e in ivs]
            piece_lens = [ge - gs for gs, ge in pieces]
            printed_get = printed.get
            for pick in itertools.product(*owners):
                lens = list(base_lens)
                for p_len, k in zip(piece_lens, pick):
                    if k is not None:
                        lens[k] += p_len
                used_cnt: dict[float, int] = {}
                miss = 0
                for L in lens:
                    key = round(L, 2)
                    avail = printed_get(key, 0) - used_cnt.get(key, 0)
                    if avail > 0:
                        used_cnt[key] = used_cnt.get(key, 0) + 1
                    else:
                        miss += 1
                        if miss >= best:
                            break
                if miss < best:
                    best = miss
                    if best <= 1:
                        return []
    cham =[f for f in feats if f.get("kind") == "chamfer"]
    why = " (each gap is a chamfer: the steps are measured between chamfers, not shoulder to shoulder)" \
        if cham and len(cham) >= len(gaps) // 2 else ""
    return [Violation("CMP-01", Severity.major,
                      f"turned step lengths cover {size[ax] - total:g} of the {size[ax]:g} mm overall length; "
                      f"{total:g} mm in {len(gaps)} gap(s) is undefined{why}. Dimension each step from the "
                      "shoulder or end face so the chain closes on the overall length")]


def rule_cmp07_operation(ctx: Ctx) -> list[Violation]:
    """CMP-07: callouts describe the finished feature, not the operation."""
    out = []
    for t in ctx.texts("sheet", "notes"):
        u = t.s.upper()
        if "TAP DRILL" in u or re.search(r"\bDRILL FOR\b", u):
            out.append(Violation("CMP-07", Severity.critical,
                                 f"'{t.s}': a tap drill is an operation; call out the thread with class and depth "
                                 "(e.g. M10x1.5-6H)", _c(t.box)))
    # 'Ø5 ↧11 (Ø5) ↧14': a parenthesised drill under a hole of the same size only follows a thread
    # callout - the thread designation was lost and the shop drills a plain hole (gearbox round 27)
    lost = re.compile(r"[Ø⌀]\s*(\d+(?:\.\d+)?)\s*↧\s*\d+(?:\.\d+)?\s*\(\s*[Ø⌀]\s*(\d+(?:\.\d+)?)\s*\)\s*↧")
    seen = set()
    texts = [str(d.get("text") or "") for d in (ctx.drawing or {}).get("dimensions") or []]
    texts += [t.s for t in ctx.texts("sheet", "notes")]
    for s in texts:
        m = lost.search(s)
        if m and float(m.group(1)) == float(m.group(2)) and s not in seen:
            seen.add(s)
            out.append(Violation("CMP-07", Severity.critical,
                                 f"'{s[:60]}': a hole carries its own size as a parenthesised drill, which only "
                                 "follows a thread; the thread designation is missing (e.g. M6x1-6H ↧11)"))
    return out


def _seg_grid(segs: list[Seg], cell: float = 16.0) -> dict[tuple[int, int], list[Seg]]:
    grid: dict[tuple[int, int], list[Seg]] = {}
    for s in segs:
        x0, x1 = (s.x1, s.x2) if s.x1 < s.x2 else (s.x2, s.x1)
        y0, y1 = (s.y1, s.y2) if s.y1 < s.y2 else (s.y2, s.y1)
        for gx in range(int(x0 // cell), int(x1 // cell) + 1):
            for gy in range(int(y0 // cell), int(y1 // cell) + 1):
                grid.setdefault((gx, gy), []).append(s)
    return grid


def _query_seg_grid(grid: dict[tuple[int, int], list[Seg]], x0: float, y0: float, x1: float, y1: float,
                    cell: float = 16.0) -> list[Seg]:
    gx0, gx1 = int(x0 // cell), int(x1 // cell)
    gy0, gy1 = int(y0 // cell), int(y1 // cell)
    if gx0 == gx1 and gy0 == gy1:
        return grid.get((gx0, gy0), [])
    seen: set[int] = set()
    out: list[Seg] = []
    for gx in range(gx0, gx1 + 1):
        for gy in range(gy0, gy1 + 1):
            for s in grid.get((gx, gy), ()):
                sid = id(s)
                if sid not in seen:
                    seen.add(sid)
                    out.append(s)
    return out


def rule_cmp03_hidden(ctx: Ctx) -> list[Violation]:
    """CMP-03: no dimension, extension line or leader ends on a hidden line."""
    sm = ctx.sheet
    vis = [s for s in sm.segs if s.cls in ("visible", "center")]
    hid = [s for s in sm.segs if s.cls == "hidden"]
    vcirc = [c for c in sm.circles if c.cls in ("visible", "center")]
    hcirc = [c for c in sm.circles if c.cls == "hidden"]
    if not hid and not hcirc:
        return []
    vis_grid = _seg_grid(vis)
    hid_grid = _seg_grid(hid)
    out = []

    def near_any(px, py, sgrid, circs, tol):
        near_s = _query_seg_grid(sgrid, px - tol, py - tol, px + tol, py + tol)
        return any(point_seg_dist(px, py, s) <= tol for s in near_s) or any(point_circle_dist(px, py, c) <= tol
                                                                            for c in circs)

    # arrow tips
    for a in sm.arrows:
        x, y = a.tip
        if sm.title and rect_contains(sm.title, x, y):
            continue
        if near_any(x, y, vis_grid, vcirc, 0.35):
            continue
        if near_any(x, y, hid_grid, hcirc, 0.35):
            out.append(Violation("CMP-03", Severity.major, "arrow terminates on a hidden line; show the feature "
                                                           "in a section or a view where it is visible", (x, y)))
    # extension lines: thin axis-aligned lines with no arrowhead on them. An
    # extension line refers to the edge it is aligned with (or a vertex or circle
    # tangent at its coordinate); crossing an edge at right angles refers to nothing.
    def centre_arm(s: Seg) -> bool:
        """A centre-mark arm or centreline piece: on a line through a circle's centre, and
        running into (or out of) that circle. It refers to the centre, not to an edge."""
        sl = s.length
        for c in sm.circles:
            lat = abs((s.x2 - s.x1) * (c.cy - s.y1) - (s.y2 - s.y1) * (c.cx - s.x1)) / sl
            if lat < 0.15 and point_seg_dist(c.cx, c.cy, s) <= c.r + 0.5 and sl <= 2 * c.r + 12:
                return True
        return False

    thin = [s for s in sm.segs if s.cls == "thin" and s.axis_aligned(0.5) and s.length > 2.0
            and not (sm.title and rect_overlap(s.bbox(), sm.title)) and not centre_arm(s)]
    for s in thin:
        sl = s.length
        if any(point_seg_dist(a.tip[0], a.tip[1], s) < 0.3
               and abs((s.x2 - s.x1) * a.dir[1] - (s.y2 - s.y1) * a.dir[0]) / sl < 0.1 for a in sm.arrows):
            continue  # it carries an arrow along itself: a dimension line or leader
        for (px, py), (qx, qy) in (((s.x1, s.y1), (s.x2, s.y2)), ((s.x2, s.y2), (s.x1, s.y1))):
            L = math.hypot(px - qx, py - qy)
            if L < 1e-9:
                continue
            dx, dy = (px - qx) / L, (py - qy) / L
            # Query within reach=3.0 + margin
            qx0, qy0, qx1, qy1 = px - 3.5, py - 3.5, px + 3.5, py + 3.5
            h_near = _query_seg_grid(hid_grid, qx0, qy0, qx1, qy1)
            h_ref = _ext_refs(px, py, dx, dy, h_near, hcirc) if (h_near or hcirc) else None
            if h_ref is None:
                continue
            v_near = _query_seg_grid(vis_grid, qx0, qy0, qx1, qy1)
            v_ref = _ext_refs(px, py, dx, dy, v_near, vcirc)
            if v_ref is None or v_ref > h_ref + 0.3:
                out.append(Violation("CMP-03", Severity.major,
                                     "extension line taken from a hidden line; dimension the feature where it "
                                     "is visible (section or other view)", (px + dx * h_ref, py + dy * h_ref)))
                break
    return out


def _ext_refs(px, py, dx, dy, segs: list[Seg], circs: list[Circ], reach: float = 3.0) -> float | None:
    """Distance ahead of an extension line's end to the first edge it refers to."""
    best = None

    def take(t):
        nonlocal best
        if -0.05 <= t <= reach and (best is None or t < best):
            best = t

    for g in segs:
        gl = g.length
        if gl < 1e-9:
            continue
        gx, gy = (g.x2 - g.x1) / gl, (g.y2 - g.y1) / gl
        if abs(gx * dy - gy * dx) < 0.02:  # parallel: is it on the same line?
            if abs((g.x1 - px) * dy - (g.y1 - py) * dx) < 0.2:
                t1 = (g.x1 - px) * dx + (g.y1 - py) * dy
                t2 = (g.x2 - px) * dx + (g.y2 - py) * dy
                lo, hi = min(t1, t2), max(t1, t2)
                take(max(lo, 0.0) if hi >= -0.05 else lo)
            continue
        for vx, vy in ((g.x1, g.y1), (g.x2, g.y2)):  # a corner on the line
            if abs((vx - px) * dy - (vy - py) * dx) < 0.25:
                take((vx - px) * dx + (vy - py) * dy)
    for c in circs:
        lat = abs((c.cx - px) * dy - (c.cy - py) * dx)
        tc = (c.cx - px) * dx + (c.cy - py) * dy
        if abs(lat - c.r) < 0.25:  # tangent to the circle
            take(tc)
        elif lat < 0.25:  # through the centre: the near side of the circle
            take(tc - c.r)
    return best


def rule_tol03_general(ctx: Ctx) -> list[Violation]:
    for t in ctx.sheet.texts:
        u = t.s.upper()
        if "SOURCE CONTROL" in u or "CONSUMABLE SPECIFICATION" in u:
            return []
        if "ISO 2768" in u or ("UNLESS OTHERWISE" in u and "TOLERANC" in u):
            # the block must actually give values somewhere in the notes or title block
            if any("±" in o.s for o in ctx.sheet.texts if o.region in ("notes", "title")) or "2768" in u:
                return []
    return [Violation("TOL-03", Severity.major, "no general tolerance block or note covers untoleranced "
                                                "dimensions")]


def rule_tol04_datums(ctx: Ctx) -> list[Violation]:
    """TOL-04: every datum letter referenced has a datum feature symbol on the sheet."""
    meta = ctx.meta or {}
    want: set[str] = set()
    src = " ".join(meta.get("notes") or []) + " " + " ".join((r.get("note") or "") for r in meta.get("tolerances") or [])
    for m in re.finditer(r"\bdatums?\s+([A-Z])(?:\s*(?:and|,|&)\s*([A-Z]))?", src, re.I):
        want.update(x.upper() for x in m.groups() if x)
    for m in re.finditer(r"\b([A-Z])-([A-Z])\b", src):
        want.update(m.groups())
    # letters used in frames drawn on the sheet: lone capital letters next to numbers
    # a datum feature symbol is a boxed letter; a section or view letter is not
    shown = {t.s for t in ctx.sheet.texts if t.region == "sheet" and re.fullmatch(r"[A-Z]", t.s)
             and _boxed(t, ctx.sheet.segs)}
    out = []
    for L in sorted(want):
        if L not in shown:
            out.append(Violation("TOL-04", Severity.major, f"datum {L} is required by the part requirements but "
                                                           "no datum feature symbol is on the sheet"))
    return out


def rule_tol06_finish(ctx: Ctx) -> list[Violation]:
    meta = ctx.meta or {}
    src = " ".join(meta.get("notes") or []) + " ; " + (meta.get("finish") or "")
    out = []
    for m in re.finditer(r"Ra\s*(\d+(?:\.\d+)?)", src, re.I):
        v = m.group(1)
        pat = re.compile(rf"(Ra\s*{re.escape(v)}\b)|(^{re.escape(v)}$)", re.I)
        in_sheet = any(pat.search(t.s) for t in ctx.sheet.texts if t.region in ("sheet", "notes"))
        in_tb = any(pat.search(t.s) for t in ctx.sheet.texts if t.region == "title")
        # ISO 1302 general symbol: "√ Ra 1.6 (√)" by the title block applies to every surface
        # not otherwise marked, so it is attached by convention
        general = any(pat.search(t.s) and re.search(r"\(\s*√\s*\)|\bUOS\b|UNLESS OTHERWISE", t.s.upper())
                      for t in ctx.sheet.texts if t.region in ("title", "notes", "sheet"))
        if in_sheet or general:
            continue
        if in_tb:
            out.append(Violation("TOL-06", Severity.minor, f"surface texture Ra {v} is only in the title block; "
                                                           "attach it to the surface it controls"))
        else:
            out.append(Violation("TOL-06", Severity.major, f"surface texture Ra {v} from the part requirements "
                                                           "is not on the sheet"))
    return out


# ================================================================ CON rules

def rule_con02_alignment(ctx: Ctx) -> list[Violation]:
    """CON-02: projected views share extents with the view they project from."""
    vs = [v for v in ctx.principal_views() if v.w > 8 and v.h > 8]
    labels = [t for t in ctx.sheet.texts if re.search(r"\b(SECTION|DETAIL|VIEW)\s+[A-Z]", t.s.upper())]
    # Multi-piece kit sheets group each discrete piece under its own "ITEM -XX" / "DETAIL X" header;
    # enforce strict 3rd-angle alignment WITHIN each item group, without comparing distinct pieces.
    item_hdrs = [t for t in ctx.sheet.texts
                 if (re.match(r"^\s*(?:ITEM\s+-?\d+|DETAIL\s+[A-Z])\b", t.s.upper()) and "SCALE" in t.s.upper())
                 or re.match(r"^\s*(?:INSTALLED\s+ARRANGEMENT|ISOMETRIC)\b", t.s.upper())]

    def labelled(v: View) -> bool:
        return any(v.box[0] - 10 <= _c(t.box)[0] <= v.box[2] + 10 and v.box[3] - 2 <= t.box[1] <= v.box[3] + 20
                   for t in labels)

    def item_group(v: View) -> int | None:
        if len(item_hdrs) < 2:
            return None
        cx, cy = _c(v.box)
        above = [(idx, h) for idx, h in enumerate(item_hdrs) if h.box[1] <= v.box[1] + 5.0]
        if not above:
            return None
        # Left-aligned section headers sit above and at/left of the views in their cell
        left_above = [(idx, h) for idx, h in above if h.box[0] <= cx + 15.0]
        pool = left_above or above
        best = min(
            pool,
            key=lambda p: (
                abs(v.box[1] - p[1].box[3]) + 0.35 * abs(cx - p[1].box[0]),
            ),
        )
        return best[0]

    def _part_box(v: View) -> Rect:
        """View bounding box excluding enclosing dashed Detail callout circles."""
        vis_segs = [s for s in v.segs if s.cls == "visible"]
        if not vis_segs and not v.circles:
            return v.box
        vis_b = [s.bbox() for s in vis_segs] + [c.bbox() for c in v.circles if c.cls == "visible"]
        if not vis_b:
            return v.box
        vx0 = min(b[0] for b in vis_b)
        vy0 = min(b[1] for b in vis_b)
        vx1 = max(b[2] for b in vis_b)
        vy1 = max(b[3] for b in vis_b)
        # Keep hidden edges and interior hidden circles, exclude dashed circles enclosing the view (detail callouts)
        keep = list(vis_b) + [s.bbox() for s in v.segs if s.cls == "hidden"]
        for c in v.circles:
            if c.cls == "hidden":
                cb = c.bbox()
                encloses = cb[0] < vx0 - 0.5 and cb[2] > vx1 + 0.5 and cb[1] < vy0 - 0.5 and cb[3] > vy1 + 0.5
                if not encloses:
                    keep.append(cb)
        return (min(b[0] for b in keep), min(b[1] for b in keep),
                max(b[2] for b in keep), max(b[3] for b in keep))

    out = []
    pboxes = [_part_box(v) for v in vs]
    # Multi-body models (e.g. stringer kits or gear assemblies) can split one orthographic view into
    # several disconnected clusters separated by >2.5 mm. Check whether two clusters belong to an
    # aligned multi-body view whose union matches a projected view's exact extents within 0.5 mm.
    def _same_multibody_view(ab: Rect, bb: Rect) -> bool:
        for ref in pboxes:
            if ref is ab or ref is bb:
                continue
            # Both inside ref's X span on same side of ref in Y (sub-bodies of top/bottom view)
            if (ab[0] >= ref[0] - 0.5 and ab[2] <= ref[2] + 0.5
                    and bb[0] >= ref[0] - 0.5 and bb[2] <= ref[2] + 0.5):
                both_above = ab[3] <= ref[1] + 0.5 and bb[3] <= ref[1] + 0.5
                both_below = ab[1] >= ref[3] - 0.5 and bb[1] >= ref[3] - 0.5
                if both_above or both_below:
                    sibs = [
                        pb for pb in pboxes
                        if pb[0] >= ref[0] - 0.5 and pb[2] <= ref[2] + 0.5
                        and ((pb[3] <= ref[1] + 0.5) if both_above else (pb[1] >= ref[3] - 0.5))
                    ]
                    if len(sibs) >= 2 and abs(min(pb[0] for pb in sibs) - ref[0]) <= 0.5 and abs(max(pb[2] for pb in sibs) - ref[2]) <= 0.5:
                        return True
            # Both inside ref's Y span on same side of ref in X (sub-bodies of left/right view)
            if (ab[1] >= ref[1] - 0.5 and ab[3] <= ref[3] + 0.5
                    and bb[1] >= ref[1] - 0.5 and bb[3] <= ref[3] + 0.5):
                both_left = ab[2] <= ref[0] + 0.5 and bb[2] <= ref[0] + 0.5
                both_right = ab[0] >= ref[2] - 0.5 and bb[0] >= ref[2] - 0.5
                if both_left or both_right:
                    sibs = [
                        pb for pb in pboxes
                        if pb[1] >= ref[1] - 0.5 and pb[3] <= ref[3] + 0.5
                        and ((pb[2] <= ref[0] + 0.5) if both_left else (pb[0] >= ref[2] - 0.5))
                    ]
                    if len(sibs) >= 2 and abs(min(pb[1] for pb in sibs) - ref[1]) <= 0.5 and abs(max(pb[3] for pb in sibs) - ref[3]) <= 0.5:
                        return True
        return False

    def _multi_body_aligned_stack(ab: Rect, bb: Rect) -> bool:
        for sub, ref in ((ab, bb), (bb, ab)):
            if sub[0] >= ref[0] - 0.5 and sub[2] <= ref[2] + 0.5:
                above_ref = sub[3] <= ref[1] + 0.5
                sibs = [
                    pb for pb in pboxes
                    if pb[0] >= ref[0] - 0.5 and pb[2] <= ref[2] + 0.5
                    and ((pb[3] <= ref[1] + 0.5) if above_ref else (pb[1] >= ref[3] - 0.5))
                ]
                if len(sibs) >= 2 and abs(min(pb[0] for pb in sibs) - ref[0]) <= 0.5 and abs(max(pb[2] for pb in sibs) - ref[2]) <= 0.5:
                    return True
        return _same_multibody_view(ab, bb)

    def _multi_body_aligned_side(ab: Rect, bb: Rect) -> bool:
        for sub, ref in ((ab, bb), (bb, ab)):
            if sub[1] >= ref[1] - 0.5 and sub[3] <= ref[3] + 0.5:
                left_of_ref = sub[2] <= ref[0] + 0.5
                sibs = [
                    pb for pb in pboxes
                    if pb[1] >= ref[1] - 0.5 and pb[3] <= ref[3] + 0.5
                    and ((pb[2] <= ref[0] + 0.5) if left_of_ref else (pb[0] >= ref[2] - 0.5))
                ]
                if len(sibs) >= 2 and abs(min(pb[1] for pb in sibs) - ref[1]) <= 0.5 and abs(max(pb[3] for pb in sibs) - ref[3]) <= 0.5:
                    return True
        return _same_multibody_view(ab, bb)

    for i, a in enumerate(vs):
        ga = item_group(a)
        ab = pboxes[i]
        aw, ah = ab[2] - ab[0], ab[3] - ab[1]
        for j in range(i + 1, len(vs)):
            b = vs[j]
            if ga is not None and ga != item_group(b):
                continue
            bb = pboxes[j]
            bw, bh = bb[2] - bb[0], bb[3] - bb[1]
            yo = min(ab[3], bb[3]) - max(ab[1], bb[1])
            xo = min(ab[2], bb[2]) - max(ab[0], bb[0])
            side = yo > 0.5 * min(ah, bh) and xo < 0
            stack = xo > 0.5 * min(aw, bw) and yo < 0
            if labelled(a) or labelled(b):
                continue
            if side:
                d = max(abs(ab[1] - bb[1]), abs(ab[3] - bb[3]))
                if 0.5 < d < 0.35 * max(ah, bh) and not _multi_body_aligned_side(ab, bb):
                    out.append(Violation("CON-02", Severity.major,
                                         f"side-by-side views are out of projection by {d:.1f} mm vertically",
                                         _c(bb)))
            elif stack:
                d = max(abs(ab[0] - bb[0]), abs(ab[2] - bb[2]))
                if 0.5 < d < 0.35 * max(aw, bw) and not _multi_body_aligned_stack(ab, bb):
                    out.append(Violation("CON-02", Severity.major,
                                         f"stacked views are out of projection by {d:.1f} mm horizontally",
                                         _c(bb)))
    return out


def _through(c: Circ, segs: list[Seg], tol: float = 0.3) -> bool:
    return any(point_seg_dist(c.cx, c.cy, s) <= tol and s.length >= 1.0 for s in segs)


def rule_con03_centremarks(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    marks = [s for s in sm.segs if s.cls in ("center", "thin")]
    out = []
    hits = []
    for v in ctx.principal_views():
        for c in v.circles:
            if c.cls != "visible" or c.r < 1.0:
                continue
            if not _through(c, marks):
                hits.append((c.cx, c.cy))
    if hits:
        out.append(Violation("CON-03", Severity.major,
                             f"{len(hits)} circular feature(s) without a centre mark (e.g. "
                             + ", ".join(f"({x:.0f},{y:.0f})" for x, y in hits[:3]) + ")", hits[0], len(hits)))
    geo = ctx.geometry or {}
    if geo.get("is_rotational"):
        cl = [s for s in sm.segs if s.cls == "center"]
        if ctx.principal_views():
            # Every side view (or section) of a turned part carries its axis. The axis runs
            # along the part, which in a flanged hub is the short side of the view, so a
            # centreline is judged against the view's extent in its own direction. A
            # centreline is drawn as long dashes with short dashes between: collinear
            # pieces with small gaps are joined before measuring.
            def runs(v: View, horiz: bool) -> list[float]:
                key = (lambda s: round(s.y1, 1)) if horiz else (lambda s: round(s.x1, 1))
                lines: dict[float, list[tuple[float, float]]] = defaultdict(list)
                for s in cl:
                    if (abs(s.y2 - s.y1) < 0.05 if horiz else abs(s.x2 - s.x1) < 0.05) \
                            and rect_overlap(inflate(s.bbox(), 0.5), v.box):
                        a, b = (s.x1, s.x2) if horiz else (s.y1, s.y2)
                        lines[key(s)].append((min(a, b), max(a, b)))
                out_ = []
                for ivs_ in lines.values():
                    ivs_.sort()
                    s0, e0 = ivs_[0]
                    for s1, e1 in ivs_[1:]:
                        if s1 - e0 <= 3.0:
                            e0 = max(e0, e1)
                        else:
                            out_.append(e0 - s0)
                            s0, e0 = s1, e1
                    out_.append(e0 - s0)
                return out_

            def outline(v: View) -> Rect:  # visible geometry only: extension lines are not the part
                xs = [x for s in v.segs if s.cls == "visible" for x in (s.x1, s.x2)] + \
                     [x for c in v.circles if c.cls == "visible" for x in (c.cx - c.r, c.cx + c.r)]
                ys = [y for s in v.segs if s.cls == "visible" for y in (s.y1, s.y2)] + \
                     [y for c in v.circles if c.cls == "visible" for y in (c.cy - c.r, c.cy + c.r)]
                return (min(xs), min(ys), max(xs), max(ys)) if xs else v.box

            def crosshair(v: View) -> bool:
                b = outline(v)
                w, h = b[2] - b[0], b[3] - b[1]
                if min(w, h) <= 0 or max(w, h) / min(w, h) > 1.25:
                    return False
                cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
                tol = 0.15 * max(w, h)
                hz = any(abs(s.y1 - s.y2) < 0.05 and point_seg_dist(cx, cy, s) <= tol for s in marks)
                vt = any(abs(s.x1 - s.x2) < 0.05 and point_seg_dist(cx, cy, s) <= tol for s in marks)
                return hz and vt

            def end_view(v: View) -> bool:  # the axis is a point here: a crosshair, checked above
                if any(c.cls == "visible" and 2 * c.r >= 0.9 * max(v.w, v.h) for c in v.circles):
                    return True
                # a cross-section whose outline is broken by a keyseat or flat: square, crosshair at its centre
                return crosshair(v)

            details = [t for t in sm.texts if re.search(r"\bDETAIL\s+[A-Z]\b", t.s.upper())]

            def detail(v: View) -> bool:  # an enlarged detail shows a local feature, not the axis
                return any(v.box[0] - 10 <= _c(t.box)[0] <= v.box[2] + 10 and v.box[3] - 2 <= t.box[1] <= v.box[3] + 20
                           for t in details)

            side = [v for v in ctx.principal_views() if not end_view(v) and not detail(v)]
            main = next((v for v in sorted(side, key=lambda v: -max(v.w, v.h))
                         if not any(L >= 0.8 * (v.w if h else v.h) for h in (True, False) for L in runs(v, h))),
                        None)
            if main is not None:
                out.append(Violation("CON-03", Severity.major, "turned part: the axis has no centreline in the "
                                                               "main view", _c(main.box)))
    return out


def _axis_of_other_feature(s: Seg, geo_segs: list[Seg]) -> bool:
    """The centre line is the axis of an outline feature: at least two outline segments cross
    it square, and it overruns the outermost two by the same amount (a hidden cross bore's
    axis). Such a line can pass through a hole's centre without being that hole's mark."""
    L = s.length
    if L < 1e-9:
        return False
    ux, uy = (s.x2 - s.x1) / L, (s.y2 - s.y1) / L
    ts = []
    for g in geo_segs:
        gl = g.length
        if gl < 1e-9 or abs((g.x2 - g.x1) * ux + (g.y2 - g.y1) * uy) / gl > 0.1:
            continue
        p = seg_intersect(s, g)
        if p is not None:
            ts.append((p[0] - s.x1) * ux + (p[1] - s.y1) * uy)
    if len(ts) < 2:
        return False
    a, b = min(ts), max(ts)
    return b - a > 0.5 and abs(a - (L - b)) <= 0.3


def rule_con04_overrun(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    cfg = ctx.cfg
    geo_segs = [s for s in sm.segs if s.cls in ("visible", "hidden")]
    geo_circ = [c for c in sm.circles if c.cls in ("visible", "hidden", "thin")]
    long_, short = [], []
    for s in sm.segs:
        if s.cls != "center":
            continue
        L = s.length
        if L < 1e-9:
            continue
        ux, uy = (s.x2 - s.x1) / L, (s.y2 - s.y1) / L
        # centre mark of a circle: measure overrun past that circle
        own = [c for c in geo_circ if point_seg_dist(c.cx, c.cy, s) < 0.15 and L <= 2 * c.r + 4 * cfg.overrun_max]
        # a line centred on another feature's outline and off this hole's centre is that
        # feature's axis passing through, not this hole's mark; a lopsided or short mark
        # with nothing else to be centred on stays this hole's and is still measured
        mx, my = (s.x1 + s.x2) / 2, (s.y1 + s.y2) / 2
        if own and _axis_of_other_feature(s, geo_segs):
            own = [c for c in own if math.hypot(mx - c.cx, my - c.cy) <= 0.5]
        if own:
            c = max(own, key=lambda c: c.r)
            for ex, ey in ((s.x1, s.y1), (s.x2, s.y2)):
                over = math.hypot(ex - c.cx, ey - c.cy) - c.r
                if over > cfg.overrun_max + 0.05:
                    long_.append((ex, ey))
                elif over < cfg.overrun_min - 0.05:
                    short.append((ex, ey))
            continue
        for ex, ey in ((s.x1, s.y1), (s.x2, s.y2)):
            d = min([point_seg_dist(ex, ey, g) for g in geo_segs] + [point_circle_dist(ex, ey, c) for c in geo_circ]
                    + [1e9])
            if d > cfg.overrun_max + 0.05:
                # If a horizontal/vertical axis centerline terminates flush inside an open-slotted
                # view boundary (axial overrun <= overrun_max), vertical distance across the open
                # slot is not a centerline overrun.
                in_view = False
                for v in sm.views:
                    if abs(uy) < 0.05 and v.box[1] <= ey <= v.box[3] and v.box[0] - cfg.overrun_max <= ex <= v.box[2] + cfg.overrun_max:
                        in_view = True
                        break
                    if abs(ux) < 0.05 and v.box[0] <= ex <= v.box[2] and v.box[1] - cfg.overrun_max <= ey <= v.box[3] + cfg.overrun_max:
                        in_view = True
                        break
                if not in_view:
                    long_.append((ex, ey))
    return (_roll("CON-04", Severity.minor, f"centreline end(s) run more than {cfg.overrun_max:g} mm past the "
                                            "outline", long_)
            + _roll("CON-04", Severity.minor, f"centre mark(s) stop less than {cfg.overrun_min:g} mm past the "
                                              "outline", short))


def _section_required(ctx: Ctx) -> str | None:
    """Why this part needs a section view, or None."""
    geo = ctx.geometry or {}
    feats = geo.get("features") or []
    meta = ctx.meta or {}
    words = " ".join([meta.get("description") or ""] + [r.get("feature") or "" for r in meta.get("tolerances") or []]
                     + list(meta.get("notes") or []))
    # bores, grooves and seats are internal; a keyway needs a (removed) section to show its depth
    m = re.search(r"\b(bore|groove|keyway|keyseat|bearing seat|recess|counterbore)\b", words, re.I)
    if m:
        return f"the part requirements name a {m.group(1).lower()}, which only a section can dimension properly"
    if geo.get("is_rotational"):
        bb = geo.get("bbox") or {}
        lo, hi = bb.get("min") or {}, bb.get("max") or {}
        size = [hi.get(k, 0) - lo.get(k, 0) for k in "xyz"]
        ax = max(range(3), key=lambda i: size[i]) if any(size) else 2
        turned = [f for f in feats if f.get("kind") == "turned_diameter" and f.get("axis")]
        if turned:
            a = turned[0]["axis"]
            ax = max(range(3), key=lambda i: abs([a["x"], a["y"], a["z"]][i]))
        ctr = [(lo.get(k, 0) + hi.get(k, 0)) / 2 for k in "xyz"]
        for f in feats:
            if f.get("kind") in ("through_hole", "blind_hole", "threaded_hole", "counterbore") and f.get("axis")                     and f.get("location"):
                a, loc = f["axis"], f["location"]
                av = [abs(a["x"]), abs(a["y"]), abs(a["z"])]
                lv = [loc["x"], loc["y"], loc["z"]]
                if max(range(3), key=lambda i: av[i]) == ax and all(abs(lv[i] - ctr[i]) < 1.0
                                                                     for i in range(3) if i != ax):
                    return "turned part with a bore on its axis"
    for f in feats:
        pr = f.get("params") or {}
        k = f.get("kind")
        if k == "counterbore" and (pr.get("cbore_diameter") or 0) >= 20:
            return f"{f.get('id')}: a Ø{pr['cbore_diameter']:g} stepped bore (bearing seat) needs its shoulder shown"
        if k in ("through_hole", "blind_hole") and (pr.get("diameter") or 0) >= 20 and (pr.get("depth") or 0) >= 10:
            return f"{f.get('id')}: a Ø{pr['diameter']:g} bore"
        if k == "pocket" and (pr.get("depth") or 0) >= 20:
            return f"{f.get('id')}: a {pr['depth']:g} mm deep cavity"
        if k in ("groove", "internal_groove", "keyway"):
            return f"{f.get('id')}: {k.replace('_', ' ')}"
        for flag, what in (("groove", "a groove"), ("keyed", "a keyed bore"), ("keyway", "a keyway")):
            if pr.get(flag):
                return f"{f.get('id')}: {what}, which only a section can dimension properly"
    if not geo and not meta.get("tolerances"):
        for v in ctx.principal_views():
            hid, vis = v.length("hidden"), v.length("visible")
            if hid >= 150.0 and vis > 0 and hid / vis >= 0.6:
                return f"a view carries {hid:.0f} mm of hidden lines ({100 * hid / vis:.0f}% of its outline)"
    return None


def _hatch_groups(ctx: Ctx) -> list[list[Seg]]:
    """Section hatching: four or more parallel thin lines inside a view, each
    running from outline to outline (leaders end at text, so they never qualify)."""
    sm = ctx.sheet
    vis = [s for s in sm.segs if s.cls == "visible"]
    vc = [c for c in sm.circles if c.cls == "visible"]

    def on_outline(x, y):
        return any(point_seg_dist(x, y, g) < 0.3 for g in vis) or any(point_circle_dist(x, y, c) < 0.3 for c in vc)

    groups: dict[tuple[int, int], list[Seg]] = defaultdict(list)
    for v in ctx.principal_views():
        box = inflate(v.box, 0.5)
        for s in sm.segs:
            if s.cls != "thin" or s.axis_aligned(5.0) or s.length < 1.0:
                continue
            if not (rect_contains(box, s.x1, s.y1) and rect_contains(box, s.x2, s.y2)):
                continue
            if on_outline(s.x1, s.y1) and on_outline(s.x2, s.y2):
                groups[(id(v), round(s.angle()))].append(s)
    return [g for g in groups.values() if len(g) >= 4]


def rule_con06_section(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    # Source-control / procurement envelope sheets do not section sealed vendor items
    if any("SOURCE CONTROL" in t.s.upper() for t in sm.texts):
        return []
    label = [t for t in sm.texts if re.search(r"SECTION\s+([A-Z])\s*-\s*\1", t.s.upper())]
    in_record = any(str(v).lower().startswith("section") for v in (ctx.drawing or {}).get("views") or [])
    hatch = _hatch_groups(ctx)
    out = []
    why = _section_required(ctx)
    if why and not (label or in_record or hatch):
        out.append(Violation("CON-06", Severity.major, f"no section view: {why}; internal features must be shown "
                                                       "in section, not by hidden lines"))
    if hatch and not label:
        out.append(Violation("CON-06", Severity.major, "hatching present but no SECTION X-X label"))
    if label and not hatch:
        out.append(Violation("CON-06", Severity.major, "a section is labelled but nothing is hatched",
                             _c(label[0].box)))
    if label and not any(s.cls == "cutting" for s in sm.segs) and not _cut_arrows(sm):
        out.append(Violation("CON-06", Severity.major, "section has no cutting-plane line", _c(label[0].box)))
    return out


def _cut_arrows(sm: SheetModel) -> set[int]:
    """Indices of arrows that mark a cutting plane drawn ISO-style: a short thick
    stroke at each end of the plane, a thin shaft from the stroke's end, an arrow
    on the shaft and the section letter beside it."""
    thick = [s for s in sm.segs if s.cls in ("border", "cutting") and 2.0 <= s.length <= 15.0
             and not (sm.frame and _on_frame(s, sm.frame))]
    letters = [t for t in sm.texts if re.fullmatch(r"[A-Z]", t.s)]
    out = set()
    for i, a in enumerate(sm.arrows):
        x, y = a.tip
        if not any(math.hypot(_c(t.box)[0] - x, _c(t.box)[1] - y) < 6.0 for t in letters):
            continue
        shaft = [s for s in sm.segs if s.cls == "thin" and point_seg_dist(x, y, s) < 0.1 and s.length < 15.0]
        ends = [(s.x1, s.y1) for s in shaft] + [(s.x2, s.y2) for s in shaft]
        if any(min(math.hypot(s.x1 - ex, s.y1 - ey), math.hypot(s.x2 - ex, s.y2 - ey)) < 0.3
               for s in thick for ex, ey in ends):
            out.add(i)
    return out


def _on_frame(s: Seg, frame: Rect) -> bool:
    x0, y0, x1, y1 = frame
    return (abs(s.x1 - s.x2) < 0.05 and min(abs(s.x1 - x0), abs(s.x1 - x1)) < 0.5) or \
        (abs(s.y1 - s.y2) < 0.05 and min(abs(s.y1 - y0), abs(s.y1 - y1)) < 0.5)


def _lattice_coincidence(C: Circ, hs: list[Circ], grp: list[Circ], R: float) -> bool:
    """True when 'holes on a circle about C' is a few members of a grid or hex field that
    happen to sit at one distance from an unrelated hole. Both must hold: the holes bunch in
    one narrow arc (a bolt circle goes round its centre), and each has a same-size neighbour
    far closer than the radius, in a field several times larger than the set."""
    ang = sorted(math.degrees(math.atan2(h.cy - C.cy, h.cx - C.cx)) % 360 for h in hs)
    gaps = [b - a for a, b in zip(ang, ang[1:])] + [360 - ang[-1] + ang[0]]
    if max(gaps) <= 240:
        return False
    if len(grp) < 3 * len(hs):
        return False
    for h in hs:
        nn = min((math.hypot(h.cx - o.cx, h.cy - o.cy) for o in grp if o is not h), default=math.inf)
        if nn > 0.25 * R:
            return False
    return True


def rule_con07_pcd(ctx: Ctx) -> list[Violation]:
    """CON-07: holes on a common circle need a bolt-circle callout."""
    sm = ctx.sheet
    out = []
    pool = [t for t in sm.texts if t.region in ("sheet", "notes")]
    centre_circles = [c for c in sm.circles if c.cls == "center"]
    for v in ctx.principal_views():
        holes = [c for c in v.circles if c.cls == "visible"]
        if len(holes) < 3:
            continue
        cands = sorted(holes, key=lambda c: -c.r)
        seen: set[tuple] = set()
        by_r: dict[float, list[Circ]] = defaultdict(list)
        for c in holes:
            by_r[round(c.r, 2)].append(c)
        for C in cands:
            for r, grp in by_r.items():
                if r >= C.r - 0.01:
                    continue
                dists: dict[float, list[tuple[Circ, float]]] = defaultdict(list)
                for h in grp:
                    d = math.hypot(h.cx - C.cx, h.cy - C.cy)
                    if d > h.r + 0.5:
                        dists[round(round(d * 20.0) / 20.0, 2)].append((h, d))
                for b_key in sorted(dists):
                    hs = [
                        h
                        for nb in (round(b_key - 0.05, 2), b_key, round(b_key + 0.05, 2))
                        for h, d in dists.get(nb, ())
                        if abs(d - b_key) < 0.06
                    ]
                    R = b_key
                    if len(hs) < 3:
                        continue
                    key = (round(C.cx, 1), round(C.cy, 1), round(R, 1), r)
                    if key in seen:
                        continue
                    seen.add(key)
                    xs = {round(h.cx, 1) for h in hs}
                    ys = {round(h.cy, 1) for h in hs}
                    if len(xs) <= 2 and len(ys) <= 2:
                        continue  # a rectangular pattern, dimensioned by its sides
                    if _lattice_coincidence(C, hs, grp, R):
                        continue
                    scale = sm.scale or 1.0
                    pcd = 2 * R / scale
                    ok = False
                    for t in pool:
                        u = t.s.upper()
                        has_word = bool(re.search(r"\bPCD\b|\bB\.?C\.?\b|BOLT CIRCLE|EQ\.?\s*SP", u))
                        vals = [n.value for n in numbers(t.s) if n.kind in ("nominal", "other")]
                        if any(abs(x - pcd) <= max(0.06, 0.004 * pcd) for x in vals) and ("Ø" in t.s or has_word):
                            ok = True
                            break
                        if sm.scale is None and has_word:
                            ok = True
                            break
                    hole_d = 2 * r / scale
                    if not ok:
                        out.append(Violation("CON-07", Severity.major,
                                             f"{len(hs)} holes Ø{_fmt(round(hole_d, 2))} lie on a Ø{_fmt(round(pcd, 2))} "
                                             "circle but there is no bolt-circle callout (nX ... EQ SP ON Ø... PCD); "
                                             "do not locate them by X/Y", (C.cx, C.cy)))
                    if not any(abs(cc.cx - C.cx) < 0.2 and abs(cc.cy - C.cy) < 0.2 and abs(cc.r - R) < 0.2
                               for cc in centre_circles):
                        out.append(Violation("CON-07", Severity.minor,
                                             f"bolt circle Ø{_fmt(round(pcd, 2))} is not drawn as a centreline circle",
                                             (C.cx, C.cy)))
    return out


def rule_con09_direction(ctx: Ctx) -> list[Violation]:
    asme = any("ASME" in t.s.upper() for t in ctx.sheet.texts)
    rot = [t for t in ctx.texts("sheet") if t.rot not in (0.0,) and re.search(r"\d", t.s)]
    if asme and rot:
        return _roll("CON-09", Severity.minor, "dimension value(s) set aligned (rotated) on an ASME sheet; ASME "
                                               "practice is unidirectional", [_c(t.box) for t in rot])
    return []


# ================================================================ LAY rules

def rule_lay01_text_height(ctx: Ctx) -> list[Violation]:
    cfg = ctx.cfg
    out = []
    small: dict[str, list] = defaultdict(list)
    for t in ctx.sheet.texts:
        if t.region in ("title", "zone"):
            if t.size < cfg.min_title_label - 1e-6:
                small["title"].append(t)
            continue
        if t.size < cfg.min_text_size - 1e-6 or t.cap_height < cfg.min_cap_height - 1e-6:
            small[t.region].append(t)
    names = {"sheet": "dimension/label", "notes": "note", "balloon": "balloon", "title": "title-block"}
    for region, ts in small.items():
        sizes = sorted({round(t.size, 2) for t in ts})
        lim = cfg.min_title_label if region == "title" else cfg.min_text_size
        sev = Severity.minor if region == "title" else Severity.major
        out.append(Violation("LAY-01", sev, f"{len(ts)} {names.get(region, region)} text(s) at "
                                            f"{', '.join(f'{s:g}' for s in sizes)} mm, below the {lim:g} mm minimum",
                             _c(ts[0].box), len(ts)))
    return out


def _box_grid(boxes: list[Rect], cell: float = 20.0) -> dict[tuple[int, int], list[int]]:
    grid: dict[tuple[int, int], list[int]] = {}
    for idx, b in enumerate(boxes):
        for gx in range(int(math.floor(b[0] / cell)), int(math.floor(b[2] / cell)) + 1):
            for gy in range(int(math.floor(b[1] / cell)), int(math.floor(b[3] / cell)) + 1):
                grid.setdefault((gx, gy), []).append(idx)
    return grid


def rule_lay02_overlaps(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    ts = [t for t in sm.texts if t.region != "title"]
    out = []
    cell = 20.0
    inf_ts = [inflate(t.box, LAY02_TEXT_INFLATE) for t in ts]
    tgrid = _box_grid(inf_ts, cell)
    for i, a in enumerate(ts):
        ia = inf_ts[i]
        cands: set[int] = set()
        for gx in range(int(math.floor(ia[0] / cell)), int(math.floor(ia[2] / cell)) + 1):
            for gy in range(int(math.floor(ia[1] / cell)), int(math.floor(ia[3] / cell)) + 1):
                for j in tgrid.get((gx, gy), ()):
                    if j > i:
                        cands.add(j)
        for j in sorted(cands):
            b = ts[j]
            if a.in_balloon and b.in_balloon:
                continue
            if rect_overlap(ia, inf_ts[j]):
                out.append(Violation("LAY-02", Severity.major, f"text '{a.s}' overlaps '{b.s}'", _c(a.box)))
    if sm.balloons and ts:
        inf_bl = [inflate(bl.box, LAY02_BALLOON_INFLATE) for bl in sm.balloons]
        bgrid = _box_grid(inf_bl, cell)
        for t in ts:
            if t.in_balloon:
                continue
            it = inflate(t.box, LAY02_TEXT_BALLOON_INFLATE)
            bcands: set[int] = set()
            for gx in range(int(math.floor(it[0] / cell)), int(math.floor(it[2] / cell)) + 1):
                for gy in range(int(math.floor(it[1] / cell)), int(math.floor(it[3] / cell)) + 1):
                    bcands.update(bgrid.get((gx, gy), ()))
            for bi in sorted(bcands):
                bl = sm.balloons[bi]
                if rect_overlap(it, inf_bl[bi]) and not rect_contains(bl.box, *_c(t.box)):
                    out.append(Violation("LAY-02", Severity.major, f"text '{t.s}' overlaps balloon {bl.label}", _c(t.box)))
    return out


def rule_lay03_lines_through_text(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    out = []
    segs = [s for s in sm.segs if s.cls != "border"]
    sgrid = _seg_grid(segs)
    for t in sm.texts:
        if t.region == "title" or t.in_balloon:
            continue
        inner = inflate(t.box, -0.25)
        for s in _query_seg_grid(sgrid, inner[0], inner[1], inner[2], inner[3]):
            if seg_hits_rect(s.x1, s.y1, s.x2, s.y2, inner):
                kind = {"visible": "an outline", "hidden": "a hidden line", "center": "a centreline",
                        "thin": "a dimension/leader line", "medium": "a line"}.get(s.cls, "a line")
                out.append(Violation("LAY-03", Severity.major, f"text '{t.s}' is crossed by {kind}", _c(t.box)))
                break
        else:
            for c in sm.circles:
                if c.cls in ("visible", "hidden", "center"):
                    d = math.hypot(_c(inner)[0] - c.cx, _c(inner)[1] - c.cy)
                    half = math.hypot(inner[2] - inner[0], inner[3] - inner[1]) / 2
                    if abs(d - c.r) < half * 0.6 and rect_overlap(inner, c.bbox()):
                        out.append(Violation("LAY-03", Severity.major, f"text '{t.s}' is crossed by a circle",
                                             _c(t.box)))
                        break
    return out


def _leaders(ctx: Ctx) -> list[list[Seg]]:
    """Inclined thin lines that start at an arrowhead, with any shoulder attached."""
    sm = ctx.sheet
    thin = [s for s in sm.segs if s.cls == "thin"]
    out = []
    for a in sm.arrows:
        tx, ty = a.tip
        for s in thin:
            for (px, py), (qx, qy) in (((s.x1, s.y1), (s.x2, s.y2)), ((s.x2, s.y2), (s.x1, s.y1))):
                if math.hypot(px - tx, py - ty) < 3.5 and not s.axis_aligned(3.0):
                    L = s.length
                    ux, uy = (px - qx) / L, (py - qy) / L
                    if ux * a.dir[0] + uy * a.dir[1] > 0.97:
                        path = [s]
                        for o in thin:
                            if o is not s and (math.hypot(o.x1 - qx, o.y1 - qy) < 0.05 or
                                               math.hypot(o.x2 - qx, o.y2 - qy) < 0.05):
                                path.append(o)
                        out.append(path)
                        break
            else:
                continue
            break
    return out


def rule_lay04_crossings(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    leaders = _leaders(ctx)
    out = []
    for i, a in enumerate(leaders):
        for b in leaders[i + 1:]:
            hit = next((p for s in a for o in b if (p := seg_intersect(s, o, 0.3))), None)
            if hit:
                out.append(Violation("LAY-04", Severity.major, "two leaders cross", hit))
    lead_ids = {id(s) for path in leaders for s in path}
    dims = [s for s in sm.segs if s.cls == "thin" and s.axis_aligned(0.5) and id(s) not in lead_ids]
    cross = []
    for path in leaders:
        s = path[0]
        for o in dims:
            p = seg_intersect(s, o, 0.3)
            if p:
                cross.append(p)
    out += _roll("LAY-04", Severity.minor, "leader crossing(s) of dimension or extension lines", cross)
    return out


def rule_lay05_arrows(ctx: Ctx) -> list[Violation]:
    """LAY-05: every arrowhead touches something - an outline, a hidden line, or an extension line."""
    sm = ctx.sheet
    lines = [s for s in sm.segs if s.cls in ("visible", "hidden", "thin", "center", "medium")]
    circs = [c for c in sm.circles if c.cls in ("visible", "hidden", "center", "thin")]
    line_grid = _seg_grid(lines)
    out = []
    cuts = _cut_arrows(sm)
    ax_re = re.compile(r"^(?:[+-][XYZUV]|FWD\b|AFT\b|BED\s+[XY]|0°|NORMAL\b)")
    for i, a in enumerate(sm.arrows):
        x, y = a.tip
        if sm.title and rect_contains(sm.title, x, y):
            continue
        if i in cuts:
            continue  # viewing-direction arrow of a cutting plane
        near_lines = _query_seg_grid(line_grid, x - 0.5, y - 0.5, x + 0.5, y + 0.5)
        own_ids = {
            id(s) for s in near_lines
            if s.cls == "thin" and point_seg_dist(x, y, s) < 0.05
            and abs(((s.x2 - s.x1) * a.dir[1] - (s.y2 - s.y1) * a.dir[0])) / max(s.length, 1e-9) < 0.05
        }
        touch = any(point_seg_dist(x, y, s) <= 0.4 for s in near_lines if id(s) not in own_ids) or \
            any(point_circle_dist(x, y, c) <= 0.4 for c in circs)
        if not touch and len(a.pts) == 3:
            # Datum feature triangles attach at their flat base (on an outline/extension line)
            # and point outward into a thin colinear stem toward the datum box.
            base_pts = [p for p in a.pts if math.hypot(p[0] - x, p[1] - y) > 1e-6]
            if len(base_pts) == 2:
                p1, p2 = base_pts
                bx, by = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
                base_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
                height = math.hypot(x - bx, y - by)
                if base_len >= 0.75 * max(height, 1e-6):
                    base_lines = _query_seg_grid(line_grid, bx - 0.5, by - 0.5, bx + 0.5, by + 0.5)
                    if own_ids:
                        touch = any(point_seg_dist(bx, by, s) <= 0.4 for s in base_lines if id(s) not in own_ids) or \
                            any(point_circle_dist(bx, by, c) <= 0.4 for c in circs)
                    else:
                        base_stems = {id(s) for s in base_lines if s.cls == "thin" and point_seg_dist(bx, by, s) <= 0.15}
                        if base_stems:
                            touch = any(point_seg_dist(bx, by, s) <= 0.4 for s in base_lines if id(s) not in base_stems) or \
                                any(point_circle_dist(bx, by, c) <= 0.4 for c in circs)
        if not touch:
            # Exempt coordinate / orientation axis triad arrows pointing to an axis label
            # (e.g. +X, +Y, +Z, FWD (-X), BED X) rather than terminating on part geometry.
            is_axis_arrow = any(
                ax_re.match(t.s.strip().upper())
                and min(abs(t.box[0] - x), abs(t.box[2] - x)) <= 6.0
                and min(abs(t.box[1] - y), abs(t.box[3] - y)) <= 6.0
                for t in sm.texts
            )
            if not is_axis_arrow:
                out.append(Violation("LAY-05", Severity.major, "arrowhead touches nothing - it must end on an outline "
                                                               "or an extension line", (x, y)))
    return out


def rule_lay06_balloons(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    out = []
    bs = sm.balloons
    for i, a in enumerate(bs):
        for b in bs[i + 1:]:
            if rect_overlap(inflate(a.box, -0.2), inflate(b.box, -0.2)):
                out.append(Violation("LAY-06", Severity.major, f"balloons {a.label} and {b.label} overlap",
                                     (a.cx, a.cy)))
    geo = [s for s in sm.segs if s.cls in ("visible", "hidden")]
    ann = [s for s in sm.segs if s.cls in ("thin", "center")]
    for b in bs:
        inner = inflate(b.box, -0.3)
        round_ = abs((b.box[2] - b.box[0]) - (b.box[3] - b.box[1])) < 0.2

        def enters(s: Seg) -> bool:
            if round_:
                return point_seg_dist(b.cx, b.cy, s) < b.r - 0.4
            return seg_hits_rect(s.x1, s.y1, s.x2, s.y2, inflate(b.box, -0.4))

        if any(seg_hits_rect(s.x1, s.y1, s.x2, s.y2, inner) for s in geo):
            out.append(Violation("LAY-06", Severity.major, f"balloon {b.label} sits on the part geometry",
                                 (b.cx, b.cy)))
        elif any(enters(s) for s in ann):
            out.append(Violation("LAY-06", Severity.major, f"balloon {b.label} is crossed by a dimension, extension "
                                                           "or centre line", (b.cx, b.cy)))
    return out


def sheet_fill(sm: SheetModel) -> float | None:
    """LAY-07's measure: the share of the usable frame covered by the clustered boxes of
    everything drawn (geometry, dimensions, notes, balloons). None for an empty sheet.
    Shared with the sheet chooser so the two can never disagree."""
    import numpy as np

    fr = sm.frame
    tb = sm.title
    boxes: list[Rect] = []
    for s in sm.segs:
        if s.cls == "border":
            continue
        boxes.append(s.bbox())
    boxes += [c.bbox() for c in sm.circles] + [t.box for t in sm.texts if t.region != "title"] + \
        [b.box for b in sm.balloons]
    boxes = [b for b in boxes if not (tb and rect_contains(tb, *_c(b))) and rect_contains(fr, *_c(b))]
    if not boxes:
        return None
    from .svgsheet import _cluster

    groups = _cluster(boxes, gap=3.0)
    W, H = int(math.ceil(fr[2] - fr[0])), int(math.ceil(fr[3] - fr[1]))
    grid = np.zeros((H + 1, W + 1), dtype=bool)
    for g in groups:
        bb = [boxes[i] for i in g]
        r = (min(b[0] for b in bb), min(b[1] for b in bb), max(b[2] for b in bb), max(b[3] for b in bb))
        x0, y0 = int(max(0, r[0] - fr[0])), int(max(0, r[1] - fr[1]))
        x1, y1 = int(min(W, r[2] - fr[0])), int(min(H, r[3] - fr[1]))
        grid[y0:y1 + 1, x0:x1 + 1] = True
    usable = np.ones_like(grid)
    if tb:
        tx0, ty0 = int(max(0, tb[0] - fr[0])), int(max(0, tb[1] - fr[1]))
        usable[ty0:, tx0:] = False
    return float((grid & usable).sum()) / float(usable.sum())


def rule_lay07_fill(ctx: Ctx) -> list[Violation]:
    fill = sheet_fill(ctx.sheet)
    if fill is None:
        return [Violation("LAY-07", Severity.major, "sheet is empty")]
    cfg = ctx.cfg
    if fill < cfg.fill_min:
        waiver = next((w for w in (ctx.drawing or {}).get("waivers") or [] if str(w).startswith("LAY-07")), None)
        if waiver:  # recorded on the drawing by the drafter: reported, at minor
            return [Violation("LAY-07", Severity.minor, f"sheet use {100 * fill:.0f}% is below {100 * cfg.fill_min:.0f}% "
                                                        f"(waived on the drawing record: {waiver[7:].strip(' :')})")]
        return [Violation("LAY-07", Severity.major, f"sheet use {100 * fill:.0f}% is below {100 * cfg.fill_min:.0f}%: "
                                                    "use a larger scale, a smaller sheet, or add the missing views")]
    if fill > cfg.fill_max:
        return [Violation("LAY-07", Severity.major, f"sheet use {100 * fill:.0f}% is above {100 * cfg.fill_max:.0f}%: "
                                                    "the sheet is crowded; go up a sheet size")]
    return []


def rule_lay08_scale(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    out = []
    std = [q for q in ctx.cfg.standard_scales if q > 0]
    if sm.scale is None:
        all_up = " ".join(t.s.upper() for t in sm.texts)
        has_nts = any(t.s.strip().upper() == "NTS" for t in sm.texts if t.region == "title")
        if not (has_nts and ("CONSUMABLE SPECIFICATION" in all_up or "NO 3D CAD MODEL" in all_up)):
            out.append(Violation("LAY-08", Severity.minor, "no sheet scale found in the title block"))
    elif sm.scale <= 0 or not any(abs(sm.scale - s) / s < 1e-3 for s in std):
        out.append(Violation("LAY-08", Severity.minor, f"sheet scale {sm.scale_text} is not from the standard series"))
    for t in sm.texts:
        if t.region == "title":
            continue
        m = re.search(r"SCALE\s+(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", t.s.upper())
        if m:
            num_s, den_s = float(m.group(1)), float(m.group(2))
            if den_s <= 0 or num_s <= 0:
                out.append(Violation("LAY-08", Severity.minor,
                                     f"view scale {m.group(1)}:{m.group(2)} has invalid zero/non-positive factor",
                                     _c(t.box)))
                continue
            s = num_s / den_s
            if not any(abs(s - q) / q < 1e-3 for q in std):
                out.append(Violation("LAY-08", Severity.minor, f"view scale {m.group(1)}:{m.group(2)} is not from "
                                                               "the standard series", _c(t.box)))
    return out


def rule_lay10_inside(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    fr, tb = sm.frame, sm.title
    out = []
    for t in sm.texts:
        if t.region == "zone":
            continue
        b = t.box
        inside_tb = tb is not None and b[0] >= tb[0] - 0.1 and b[1] >= tb[1] - 0.1 and b[2] <= tb[2] + 0.1 and b[3] <= tb[3] + 0.1
        # ASME Y14.1 zone-channel labels (1..12, A..H) live legitimately ONLY on zoned sheets (fr[0] > 11.0)
        cx_t, cy_t = _c(b)
        in_zone_band = (
            fr[0] > 11.0
            and re.fullmatch(r"(\d{1,2}|[A-H])", t.s.strip()) is not None
            and not rect_contains(fr, cx_t, cy_t)
            and b[0] >= 2.0 and b[1] >= 2.0 and b[2] <= sm.width - 2.0 and b[3] <= sm.height - 2.0
        )
        if in_zone_band:
            continue
        if b[0] < fr[0] or b[1] < fr[1] or b[2] > fr[2] or b[3] > fr[3]:
            out.append(Violation("LAY-10", Severity.major, f"text '{t.s}' runs outside the frame", _c(b)))
        elif tb and not inside_tb and rect_overlap(inflate(b, -0.1), tb):
            out.append(Violation("LAY-10", Severity.major, f"text '{t.s}' runs into the title block", _c(b)))
    for v in sm.views:
        if tb and rect_overlap(inflate(v.box, -0.1), tb):
            out.append(Violation("LAY-10", Severity.major, "a view runs into the title block", _c(v.box)))
        b = v.box
        if b[0] < fr[0] or b[1] < fr[1] or b[2] > fr[2] or b[3] > fr[3]:
            out.append(Violation("LAY-10", Severity.major, "a view runs outside the frame", _c(b)))
    return out


# ================================================================ TBN rules

TB_FIELDS = {
    "title": r"\bTITLE\b|\bDESCRIPTION\b",
    "part number": r"PART\s*(NUMBER|NO)|DWG\.?\s*NO|DRAWING\s*(NUMBER|NO)",
    "revision": r"^REV(ISION)?\b",
    "material": r"MATERIAL",
    "finish": r"FINISH",
    "scale": r"^SCALE\b",
    "size": r"^SIZE\b",
    "sheet": r"^SHEET\b",
    "date": r"^DATE\b",
    "drawn": r"^DRAWN\b",
    "checked": r"^CHECKED\b",
    "approved": r"^APPROVED\b",
}


def rule_tbn01_titleblock(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    if sm.title is None:
        return [Violation("TBN-01", Severity.major, "no title block found")]
    tb = [t.s.upper() for t in sm.texts if t.region == "title"]
    missing = [k for k, pat in TB_FIELDS.items() if not any(re.search(pat, s) for s in tb)]
    out = []
    if missing:
        out.append(Violation("TBN-01", Severity.major, "title block lacks: " + ", ".join(missing)))
    if any("NOT SPECIFIED" in s for s in tb) or any("MATERIAL NOT SPECIFIED" in t.s.upper() for t in sm.texts):
        out.append(Violation("TBN-01", Severity.major, "material is NOT SPECIFIED"))
    return out


def rule_tbn02_identity(ctx: Ctx) -> list[Violation]:
    pn = (ctx.meta or {}).get("part_number") or (ctx.drawing or {}).get("part_number")
    rev = (ctx.meta or {}).get("revision") or (ctx.drawing or {}).get("revision")
    tb = [t.s.strip() for t in ctx.sheet.texts if t.region == "title"]
    tb_norm = [" ".join(s.split()).upper() for s in tb]
    out = []
    if pn:
        pn_n = " ".join(str(pn).split()).upper()
        if pn_n not in tb_norm and not any(pn_n in s for s in tb_norm):
            out.append(Violation("TBN-02", Severity.critical, f"part number {pn} is not in the title block"))
    if rev is not None and str(rev).strip():
        rev_n = " ".join(str(rev).split()).upper()
        rev_found = (rev_n in tb_norm) or any(
            re.search(rf"\bREV(?:ISION)?\s*[:.]?\s*{re.escape(rev_n)}\b", s)
            or (len(rev_n) >= 2 and re.search(rf"(?<![A-Z0-9]){re.escape(rev_n)}(?![A-Z0-9])", s))
            for s in tb_norm
        )
        if not rev_found:
            out.append(Violation("TBN-02", Severity.critical, f"revision {rev} is not in the title block"))
    return out


def rule_tbn03_notes(ctx: Ctx) -> list[Violation]:
    allt = " ".join(t.s.upper() for t in ctx.sheet.texts if t.region in ("notes", "sheet", "title"))
    notes = " ".join(t.s.upper() for t in ctx.sheet.texts if t.region == "notes")
    out = []
    if not re.search(r"MILLIMET|\bINCH|DIMENSIONS (ARE )?IN\b|\bUNITS\b", allt):
        out.append(Violation("TBN-03", Severity.major, "units are not stated"))
    # the edge condition a composite or printed part states instead (a cut sandwich edge is
    # sealed, a laminate edge trimmed, a print's supports removed), or a procurement/consumable
    # control sheet (source control / receiving inspection / consumable specification)
    if not re.search(r"BREAK.*EDGE|EDGE.*BREAK|DEBURR|BURRS?\b|SHARP EDGES|SEAL ALL CUT EDGES|TRIM EDGES CLEAN|"
                     r"REMOVE ALL SUPPORT MATERIAL|SOURCE CONTROL|PROCUREMENT SPECIFICATION|RECEIVING INSPECTION|"
                     r"CONSUMABLE SPECIFICATION", notes):
        out.append(Violation("TBN-03", Severity.major, "no edge-break / deburr note"))
    meta = ctx.meta or {}
    mat = (meta.get("material") or "") + " " + (meta.get("finish") or "")
    for m in re.finditer(r"(\d+\s*-\s*\d+\s*HRC)", mat):
        want = _norm(m.group(1))
        if want not in _norm(allt):
            out.append(Violation("TBN-03", Severity.major, f"hardness {m.group(1)} from the part requirements is not "
                                                           "on the sheet"))
    if re.search(r"induction hardened|case harden|carburi", mat, re.I) and not re.search(
            r"HARDEN|CARBURI|NITRID", allt):
        out.append(Violation("TBN-03", Severity.major, "selective hardening from the part requirements has no note "
                                                       "naming the surfaces and case depth"))
    return out


def rule_tbn04_numbering(ctx: Ctx) -> list[Violation]:
    # Support multi-column ASME notes blocks by sorting column-major (left-to-right columns, top-to-bottom within each)
    numbered = []
    for t in ctx.texts("notes"):
        m = re.match(r"^(\d+)\.\s", t.s)
        if m:
            numbered.append((t.box[0], t.y, int(m.group(1))))
    if not numbered:
        return []
    # Cluster x-positions within 40 mm into columns so slight indents stay in the same column
    xs = sorted(x for x, _, _ in numbered)
    cols: list[float] = []
    for x in xs:
        if not cols or x - cols[-1] > 40.0:
            cols.append(x)
    def col_idx(x: float) -> int:
        return min(range(len(cols)), key=lambda i: abs(cols[i] - x))
    numbered.sort(key=lambda r: (col_idx(r[0]), r[1]))
    nums = [r[2] for r in numbered]
    if nums and nums != list(range(1, len(nums) + 1)):
        return [Violation("TBN-04", Severity.minor, f"notes are numbered {nums}, not 1..{len(nums)}")]
    return []


def rule_tbn05_no_ellipsis(ctx: Ctx) -> list[Violation]:
    """TBN-05: text cells in title blocks, parts lists, notes or views must wrap cleanly rather
    than silently truncating specifications with an ellipsis ('…')."""
    hits = [t for t in ctx.texts("sheet", "title", "notes") if "…" in t.s]
    if not hits:
        return []
    sample = ", ".join(repr(t.s[:36]) for t in hits[:3])
    return [Violation("TBN-05", Severity.major,
                      f"{len(hits)} text span(s) truncated with ellipsis ({sample}): wrap text cleanly instead",
                      _c(hits[0].box))]


# ================================================================ INS rules

def rule_ins(ctx: Ctx) -> list[Violation]:
    sm = ctx.sheet
    out = []
    bs = sm.balloons
    # INS-04: numbers
    owners: dict[int, list[Balloon]] = defaultdict(list)
    for b in bs:
        for n in b.numbers:
            owners[n].append(b)
        if b.tagged and b.char_ids and len(b.numbers) != len(b.char_ids):
            if len(b.numbers) < len(b.char_ids):
                out.append(Violation("INS-01", Severity.major,
                                     f"balloon {b.label} hides {len(b.char_ids)} characteristics behind "
                                     f"{len(b.numbers)} number(s); every characteristic needs its own number "
                                     "(use a range balloon)", (b.cx, b.cy)))
            else:
                out.append(Violation("INS-04", Severity.major,
                                     f"balloon {b.label} covers {len(b.numbers)} number(s) but only "
                                     f"{len(b.char_ids)} characteristic(s)", (b.cx, b.cy)))
        if not b.numbers:
            out.append(Violation("INS-04", Severity.major, f"balloon '{b.label}' has no number", (b.cx, b.cy)))
    for n, own in sorted(owners.items()):
        if len(own) > 1:
            out.append(Violation("INS-04", Severity.major, f"balloon number {n} appears {len(own)} times",
                                 (own[1].cx, own[1].cy)))
    if owners:
        top = max(owners)
        gaps = [n for n in range(1, top + 1) if n not in owners]
        if gaps:
            out.append(Violation("INS-04", Severity.major, f"balloon numbers skip {gaps[:10]}"))
    # INS-01: a characteristic in more than one balloon
    by_id: dict[str, list[Balloon]] = defaultdict(list)
    for b in bs:
        for cid in b.char_ids:
            by_id[cid].append(b)
    for cid, own in sorted(by_id.items()):
        if len(own) > 1:
            out.append(Violation("INS-01", Severity.major, f"characteristic {cid} is ballooned {len(own)} times "
                                                           f"({', '.join(o.label for o in own)})", (own[1].cx, own[1].cy)))
    # INS-02 / INS-03: plan linkage
    if ctx.plan is not None:
        plan_ids = {c["id"]: c for c in ctx.plan}
        for cid, c in plan_ids.items():
            if cid not in by_id:
                sev = Severity.critical if c.get("critical") else Severity.major
                out.append(Violation("INS-02", sev, f"characteristic {cid} ({c.get('description', '')}) has no "
                                                    "balloon"))
        for cid, own in sorted(by_id.items()):
            if cid not in plan_ids:
                out.append(Violation("INS-03", Severity.major, f"balloon {own[0].label} names {cid}, which is not in "
                                                               "the plan", (own[0].cx, own[0].cy)))
    # INS-05: numbers agree with the drawing record
    dims = (ctx.drawing or {}).get("dimensions") or []
    rec = {d.get("characteristic_id"): d.get("balloon") for d in dims if d.get("characteristic_id")}
    for cid, n in rec.items():
        own = by_id.get(cid)
        if not own or n is None:
            continue
        b = own[0]
        if b.char_ids and cid in b.char_ids and len(b.numbers) == len(b.char_ids):
            shown = b.numbers[b.char_ids.index(cid)]
            if shown != n:
                out.append(Violation("INS-05", Severity.major, f"{cid} is balloon {shown} on the sheet but {n} in the "
                                                               "drawing record", (b.cx, b.cy)))
    # INS-06: several single balloons stacked against one annotation
    singles = [b for b in bs if len(b.numbers) == 1]
    used = set()
    for i, a in enumerate(singles):
        if id(a) in used:
            continue
        row = [a]
        for b in singles[i + 1:]:
            if id(b) in used:
                continue
            if abs(b.cy - a.cy) < 0.6 and any(abs(b.cx - r.cx) <= (b.r + r.r) + 1.2 for r in row):
                row.append(b)
        if len(row) >= 2:
            used.update(id(r) for r in row)
            labels = ", ".join(r.label for r in sorted(row, key=lambda r: r.cx))
            out.append(Violation("INS-06", Severity.major, f"balloons {labels} are stacked on one annotation; one "
                                                           "dimension, one characteristic", (a.cx, a.cy)))
    return out


# ================================================================ plan-driven GD&T and attribution

_GDT_DESC = re.compile(r"true position|position|flatness|perpendicular|parallel|runout|profile|concentric|"
                       r"symmetry|straightness|angularity|cylindricity|roundness|circularity", re.I)
_AXIS_TAG = re.compile(r"\b(?:size|leg|length|width|height|pitch|distance)\s+([XYZ])\b", re.I)
_FEATURE_WORDS = re.compile(r"\b(SLOT|HOLE|THRU|POCKET|RECESS|GROOVE|KEYWAY|KEYSEAT|COUNTERBORE|CBORE)\b|[Ø⌀↧]|"
                            r"\bM\d", re.I)


def _rows(ctx: Ctx) -> dict[str, dict]:
    return {c["id"]: c for c in (ctx.plan or []) if c.get("id")}


def _fids(c: dict) -> set[str]:
    ids = set(c.get("feature_ids") or [])
    if c.get("feature_id"):
        ids.add(c["feature_id"])
    return ids


def _is_gdt_row(c: dict) -> bool:
    nom = _safe_float(c.get("nominal"), 0.0)
    return nom == 0.0 and bool(_GDT_DESC.search(c.get("description") or ""))


def _dim_texts(ctx: Ctx) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for d in (ctx.drawing or {}).get("dimensions") or []:
        if d.get("characteristic_id") and d.get("text") is not None:
            out[d["characteristic_id"]].append(str(d["text"]))
    return out


def _sheet_is_inches(ctx: Ctx) -> bool:
    u_meta = str((ctx.drawing or {}).get("units") or (ctx.meta or {}).get("units") or "").strip().lower()
    if u_meta in ("in", "inch", "inches"):
        return True
    if u_meta in ("mm", "millimeter", "millimeters", "millimetre", "millimetres"):
        return False
    for t in ctx.sheet.texts:
        up = t.s.upper()
        if re.search(r"DIMENSIONS\s+(?:ARE\s+)?IN\s+INCH|UNITS?\s*[:=]\s*IN(?:CH(?:ES)?)?\b", up):
            return True
    return False


def rule_ins07_attribution(ctx: Ctx) -> list[Violation]:
    """INS-07: a ballooned characteristic must be the requirement the annotation states. A
    requirement ballooned onto some other dimension is gauged against the wrong feature, so
    every mismatch is critical."""
    rows = _rows(ctx)
    texts = _dim_texts(ctx)
    if not rows or not texts:
        return []
    out: list[Violation] = []
    sheet_text = " ".join(t.s.upper() for t in ctx.sheet.texts)
    where = {cid: (b.cx, b.cy) for b in ctx.sheet.balloons for cid in b.char_ids}
    flagged: set[str] = set()
    in_sheet = _sheet_is_inches(ctx)

    def bad(cid: str, why: str) -> None:
        if cid in flagged:
            return
        flagged.add(cid)
        c = rows[cid]
        out.append(Violation("INS-07", Severity.critical, f"{cid} '{c.get('description', '')}' is ballooned on "
                                                           f"'{texts[cid][0]}': {why}", where.get(cid)))

    dias = {v for r in rows.values() if re.search(r"\bdia", r.get("description") or "", re.I)
            for v in [_safe_float(r.get("nominal"), 0.0)] if v is not None}
    dias |= {float(x) for x in re.findall(r"[Ø⌀]\s*(\d+(?:\.\d+)?)", sheet_text)}
    for cid, ts in texts.items():
        c = rows.get(cid)
        if not c:
            continue
        desc = c.get("description") or ""
        t = " ".join(ts)
        u = t.upper()
        nom = _safe_float(c.get("nominal"), 0.0)
        if nom is None:
            nom = 0.0
        row_u = str(c.get("unit") or "mm").strip().lower()
        cands_nom = [nom]
        if nom > 0 and row_u == "mm" and in_sheet:
            cands_nom.append(nom / 25.4)
        elif nom > 0 and row_u in ("in", "inch", "inches") and not in_sheet:
            cands_nom.append(nom * 25.4)
        if re.search(r"\bweld\b|\bthroat\b", re.sub(r"\(.*?\)", " ", desc), re.I):  # not '(after welding)'
            if not re.search(r"WELD|\ba\s?\d|⌳|◣", t, re.I):
                bad(cid, "a weld size belongs in a weld symbol, not a linear dimension")
            continue
        if re.search(r"between body faces|\bthickness\b|\bbody size\b", desc, re.I) and _FEATURE_WORDS.search(u) \
                and not re.search(r"\bTHK\b|THICK", u):
            bad(cid, "a thickness between faces is attached to another feature's callout")
            continue
        if re.search(r"\bposition\s+[XYZ]\b.*\bfrom\b", desc, re.I) and _FEATURE_WORDS.search(u):
            bad(cid, "a location is ballooned on the feature's size callout; it belongs on the ordinate or "
                     "dimension that locates the feature")
            continue
        if re.search(r"\bpitch\b", desc, re.I) and "PITCH" not in u and not _GDT_DESC.search(desc) and nom > 0 \
                and re.search(rf"\b{re.escape(_fmt(nom))}\s+PITCH\b", sheet_text):
            bad(cid, f"the pattern callout states the {_fmt(nom)} pitch; the toleranced pitch is ballooned on a "
                     "separate dimension that measures something else")
            continue
        if nom > 0 and not _is_gdt_row(c) and not re.search(r"\bthread\b", desc, re.I):
            vals = [n.value for n in numbers(t)] + [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)", t)]
            tol_cmp = 5e-4 if in_sheet else 5e-3
            if not any(abs(v - cn) < tol_cmp for v in vals for cn in cands_nom) and not (
                    re.search(r"keyway|keyseat|key seat", desc, re.I)
                    and any(abs(v + cn - D) < 5e-3 for v in vals for cn in cands_nom for D in dias)):
                bad(cid, f"the annotation does not state {_fmt(nom)}")
                continue
    # characteristics sharing one balloon must describe one feature in one direction
    for b in ctx.sheet.balloons:
        cs = [rows[i] for i in b.char_ids if i in rows]
        tags = {m.group(1).upper() for c in cs for m in [_AXIS_TAG.search(c.get("description") or "")] if m}
        if len(tags) > 1:
            for c in cs:  # the overall size is the dimension drawn; the passengers are misattributed
                m = _AXIS_TAG.search(c.get("description") or "")
                if m and c["id"] in texts and not re.match(r"\s*overall\b", c.get("description") or "", re.I):
                    bad(c["id"], f"one annotation carries requirements in different directions ({', '.join(sorted(tags))})")
    return out


def rule_tol09_datum_attached(ctx: Ctx) -> list[Violation]:
    """TOL-09: a datum feature symbol's triangle sits on the datum feature - its outline, an
    extension line from it, or the leader/frame of the feature's size callout."""
    sm = ctx.sheet
    segs = [s for s in sm.segs if s.cls in ("visible", "hidden", "thin", "medium")]
    circs = [c for c in sm.circles if c.cls in ("visible", "hidden")]
    out = []
    for a in sm.arrows:
        p = a.pts
        if len(p) != 3:
            continue
        sides = sorted(math.dist(p[k], p[(k + 1) % 3]) for k in range(3))
        if sides[0] < 0.7 * sides[2] or sides[2] > 8:
            continue  # a slender arrowhead, not a datum triangle
        x0, y0 = min(q[0] for q in p), min(q[1] for q in p)
        x1, y1 = max(q[0] for q in p), max(q[1] for q in p)
        if sm.title and rect_contains(sm.title, (x0 + x1) / 2, (y0 + y1) / 2):
            continue
        # the base: the side whose two corners share x or y (sheets are orthogonal); else the longest
        best = None
        for k in range(3):
            a0, a1 = p[k], p[(k + 1) % 3]
            if abs(a0[0] - a1[0]) < 0.05 or abs(a0[1] - a1[1]) < 0.05:
                best = (a0, a1)
        if best is None:
            k = max(range(3), key=lambda k: math.dist(p[k], p[(k + 1) % 3]))
            best = (p[k], p[(k + 1) % 3])
        mx, my = (best[0][0] + best[1][0]) / 2, (best[0][1] + best[1][1]) / 2
        on = any(point_seg_dist(mx, my, s) <= 0.4 for s in segs) or any(point_circle_dist(mx, my, c) <= 0.4
                                                                        for c in circs)
        # the apex: the corner off the base. A triangle whose apex touches an outline while its
        # base touches no outline is drawn the wrong way round (an arrowhead, not a datum symbol)
        apex = next(q for q in p if q is not best[0] and q is not best[1])
        outl = [s for s in segs if s.cls in ("visible", "hidden")]
        base_on_outline = any(point_seg_dist(mx, my, s) <= 0.4 for s in outl) or \
            any(point_circle_dist(mx, my, c) <= 0.4 for c in circs)
        apex_on_outline = any(point_seg_dist(apex[0], apex[1], s) <= 0.4 for s in outl) or \
            any(point_circle_dist(apex[0], apex[1], c) <= 0.4 for c in circs)
        if apex_on_outline and not base_on_outline:
            out.append(Violation("TOL-09", Severity.major, "datum feature symbol is drawn inverted: its apex touches "
                                                           "the feature and its base sits in space; the triangle's "
                                                           "base goes on the feature", (mx, my)))
            continue
        if not on:
            out.append(Violation("TOL-09", Severity.major, "datum feature symbol touches no feature: its triangle "
                                                           "must sit on the datum feature's outline or an extension "
                                                           "line from it", (mx, my)))
    return out


def _basic_values(desc: str) -> list[float]:
    """Values a plan row declares BASIC: 'on PCD 95 BASIC, 6X 60 deg BASIC' -> [95, 60];
    'on 2X 92 X x 2X 56 Y pitch BASIC' -> [92, 56]. Counts (2X) are not values."""
    d = re.sub(r"\(.*?\)", " ", desc)
    out = []
    for clause in re.findall(r"([^,;|]*?)\bBASIC\b", d, re.I):
        clause = re.split(r"\bon\b", clause, flags=re.I)[-1]
        for m in re.finditer(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])(?!\s*deg)", clause):
            out.append(float(m.group(1)))
    return out


def _draft_unframed(ctx: Ctx, cid: str, c: dict) -> bool:
    """A position row on draft datums that the sheet prints as a review note (no frame): its
    BASIC values are not on the sheet, so they need no box and make no second control."""
    draft = {d.get("letter") for d in (ctx.plan_datums or [])
             if d.get("source") == "draft" or d.get("ready") is False}
    letters = set(re.findall(r"\|\s*([A-Z])(?=\s|\||$)", c.get("description") or ""))
    if not (letters & draft) or ctx.drawing is None:
        return False
    return not any("│" in t for t in _dim_texts(ctx).get(cid, []))


def _boxed_numbers(ctx: Ctx) -> list[float]:
    vals = []
    for t in ctx.sheet.texts:
        if t.region != "sheet" or not _boxed(t, ctx.sheet.segs):
            continue
        m = re.fullmatch(r"\s*[Ø⌀]?\s*(\d+(?:\.\d+)?)\s*°?\s*", t.s)
        if m:
            vals.append(float(m.group(1)))
    return vals


def rule_tol10_basic_boxed(ctx: Ctx) -> list[Violation]:
    """TOL-10: a location the plan declares BASIC is a boxed basic dimension on the sheet
    (or the difference of two boxed ordinates)."""
    rows = _rows(ctx)
    if not rows:
        return []
    boxed = _boxed_numbers(ctx)
    diffs = {round(abs(a - b), 3) for a in boxed for b in boxed}
    out = []
    for cid, c in rows.items():
        if _draft_unframed(ctx, cid, c):
            continue
        for v in dict.fromkeys(_basic_values(c.get("description") or "")):
            if any(abs(v - b) < 5e-3 for b in boxed) or round(v, 3) in diffs:
                continue
            out.append(Violation("TOL-10", Severity.major, f"{cid}: {_fmt(v)} is BASIC in the plan but no boxed "
                                                           f"basic dimension gives it on the sheet"))
    return out


def rule_tol11_basic_and_tolerance(ctx: Ctx) -> list[Violation]:
    """TOL-11: a location is either basic (under a position tolerance) or toleranced - never
    both. Two plan rows giving one location both ways put two controls on the sheet."""
    rows = _rows(ctx)
    out = []
    for cid, c in rows.items():
        vals = _basic_values(c.get("description") or "")
        if not vals or _draft_unframed(ctx, cid, c):
            continue
        for oid, o in rows.items():
            if oid == cid or _is_gdt_row(o):
                continue
            if not (float(o.get("plus") or 0) or float(o.get("minus") or 0)):
                continue
            if not (_fids(o) & _fids(c)):
                continue
            if not re.search(r"PCD|bolt circle|pitch|centre distance|center distance|distance|position|"
                             r"height above", o.get("description") or "", re.I):
                continue
            o_nom = _safe_float(o.get("nominal"), None)
            if o_nom is not None and any(abs(o_nom - v) < 5e-3 for v in vals):
                out.append(Violation("TOL-11", Severity.major,
                                     f"{oid} tolerances {_fmt(o_nom)} (+{_fmt(float(o.get('plus') or 0))}"
                                     f"/-{_fmt(float(o.get('minus') or 0))}) while {cid} makes it BASIC under a "
                                     "position tolerance: resolve to one control"))
    return out


def rule_tol12_draft_datums(ctx: Ctx) -> list[Violation]:
    """TOL-12: a feature control frame cites only datums an engineer has confirmed. A frame on
    a draft datum reference frame is a guess printed as a requirement."""
    draft = {d.get("letter"): d for d in (ctx.plan_datums or [])
             if d.get("letter") and (d.get("source") == "draft" or d.get("ready") is False)}
    if not draft:
        return []
    rows = _rows(ctx)
    cited: dict[str, set[str]] = defaultdict(set)
    by_engineer: set[str] = set()
    for d in (ctx.drawing or {}).get("dimensions") or []:
        t = str(d.get("text") or "")
        if "│" not in t:
            continue
        cid = d.get("characteristic_id") or "?"
        engineer = (rows.get(cid) or {}).get("source") == "engineer"
        # cells after the first bar; a blank cell separates frames. A group is a frame only when a
        # tolerance value precedes the letters - '│ A │' alone is a datum feature symbol, not a citation
        tol_seen = False
        for cell in t.split("│")[1:]:
            c = cell.strip()
            if not c:
                tol_seen = False
                continue
            if re.search(r"\d", c):
                tol_seen = True
                continue
            if tol_seen and re.fullmatch(r"[A-Z](?:\s*-\s*[A-Z])?(?:\s*[ⓂⓁⓈ])?", c):
                for L in re.findall(r"[A-Z]", c):
                    cited[L].add(cid)
                    if engineer:
                        by_engineer.add(L)
    # a letter an engineer's own requirement cites is engineer-established, whatever the draft DRF says
    hit = [L for L in sorted(cited) if L in draft and L not in by_engineer]
    if not hit:
        return []
    n = len({c for L in hit for c in cited[L]})
    parts = "; ".join(f"{L} = {draft[L].get('note') or draft[L].get('source', 'not ready')}" for L in hit)
    return [Violation("TOL-12", Severity.major,
                      f"{n} feature control frame(s) cite datum(s) {', '.join(hit)}, which the plan marks draft "
                      f"(not engineer-confirmed): {parts}. Confirm the datum reference frame before printing "
                      "frames on it")]


def _frame_refs(t: str) -> list[list[str]]:
    """The datum reference cells of each feature control frame in a drawing.json text:
    '│ ⌖ │ 0.8 │ A │ B │ C │' -> [['A', 'B', 'C']]; '│ ⌰ │ 0.003 │ A-B │   │ A │' -> [['A-B']]."""
    frames, cur, tol_seen = [], [], False
    for cell in t.split("│")[1:]:
        c = cell.strip()
        if not c:
            if cur:
                frames.append(cur)
            cur, tol_seen = [], False
            continue
        if re.search(r"\d", c):
            tol_seen = True
            continue
        if tol_seen and re.fullmatch(r"[A-Z](?:\s*-\s*[A-Z])?(?:\s*[ⓂⓁⓈ])?", c):
            cur.append(re.sub(r"\s+", "", c))
    if cur:
        frames.append(cur)
    return frames


def rule_tol13_common_datum_split(ctx: Ctx) -> list[Violation]:
    """TOL-13: datum features the sheet establishes as a common datum (A-B) are one datum. A
    frame that cites them as separate primary and secondary references (| A | B |) asks for a
    secondary axis coaxial with the primary - an undefined reference frame."""
    texts = [(d.get("characteristic_id") or "?", str(d.get("text") or ""))
             for d in (ctx.drawing or {}).get("dimensions") or [] if "│" in str(d.get("text") or "")]
    pairs = {tuple(r.split("-")) for _, t in texts for f in _frame_refs(t) for r in f if "-" in r}
    if not pairs:
        return []
    bad: dict[str, set[str]] = defaultdict(set)
    for cid, t in texts:
        for f in _frame_refs(t):
            single = [r[0] for r in f if "-" not in r]
            for a, b in pairs:
                if a in single and b in single:
                    bad[f"{a}-{b}"].add(cid)
    return [Violation("TOL-13", Severity.major,
                      f"frame(s) {', '.join(sorted(c))} cite {p.replace('-', ' and ')} as separate datums, but the "
                      f"sheet makes them the common datum {p}: reference {p}")
            for p, c in sorted(bad.items())]


def rule_tol14_basic_angle(ctx: Ctx) -> list[Violation]:
    """TOL-14: a bolt-circle pattern under a position frame is located by basic dimensions -
    the circle and the clocking angle. A boxed PCD with a plain (toleranced) angle locates the
    same holes twice: once by the position zone, once by the general angle tolerance."""
    dims = [str(d.get("text") or "") for d in (ctx.drawing or {}).get("dimensions") or []]
    if not any("⌖" in t and "PCD" in t.upper() for t in dims):
        return []
    out = []
    for t in ctx.texts("sheet"):
        if re.fullmatch(r"\s*\d+(?:\.\d+)?\s*°\s*", t.s) and not _boxed(t, ctx.sheet.segs):
            out.append(Violation("TOL-14", Severity.major,
                                 f"angle '{t.s.strip()}' locates a pattern that a position frame controls on a basic "
                                 "PCD: make the angle basic (boxed), or give the pattern no clocking angle", _c(t.box)))
    return out


_DIM_WORD = r"(?:PITCH|LEG|SIZE|LENGTH|WIDTH|HEIGHT|DEPTH|DISTANCE|THICKNESS|SPACING|OFFSET)"


def rule_ins08_dimension_by_note(ctx: Ctx) -> list[Violation]:
    """INS-08: a size or location is a dimension on a view, in drawing terms. A numbered
    note that states one ('2X GUSSET LEG X 80', '2X THROUGH HOLE PITCH Y 26') gives the shop
    a model axis it cannot see and no extension lines to measure between - and often repeats
    what the ordinates already say."""
    out = []
    for t in ctx.texts("notes", "sheet"):
        u = t.s.upper().strip()
        if re.search(r"\b\d+X\s+X\s+[A-Z]", u):  # '2X X POCKET': the callout lost its size
            out.append(Violation("INS-08", Severity.major,
                                 f"'{t.s}': the feature's size is missing ('X X'), so the note names no feature",
                                 _c(t.box)))
            continue
        if "UNLESS" in u or "│" in u or any(w in u for w in GDT_WORDS):
            continue  # GD&T words in a note are TOL-08's finding
        axis = re.search(rf"\b{_DIM_WORD}\s+[XYZ]\b\s*\d|\b[XYZ]\s+-?\d+(?:\.\d+)?\s+FACE\b|"
                         rf"\bFROM THE [XYZ] (?:MIN|MAX) FACE\b", u)
        bynote = t.region == "notes" and re.match(rf"\s*\d+\.\s.*\b{_DIM_WORD}\b(?:\s+[XYZ])?\s+\d+(?:\.\d+)?\s*$", u)
        if axis:
            out.append(Violation("INS-08", Severity.major,
                                 f"'{t.s}': names a model axis or face; a print states sizes and locations as "
                                 "dimensions between features shown on a view", _c(t.box)))
        elif bynote:
            out.append(Violation("INS-08", Severity.major,
                                 f"'{t.s}': a size given by a note; dimension it on the view that shows the "
                                 "feature (or drop it if the ordinates already give it)", _c(t.box)))
    return out


def _datum_symbols(ctx: Ctx) -> set[str]:
    """Letters identified on the sheet by a datum feature symbol (a boxed lone capital)."""
    return {t.s for t in ctx.sheet.texts if t.region == "sheet" and re.fullmatch(r"[A-Z]", t.s)
            and _boxed(t, ctx.sheet.segs)}


def _balloon_key(s: str) -> tuple:
    return (0, int(s)) if s.isdecimal() else (1, s)


def rule_tol15_cited_datums_identified(ctx: Ctx) -> list[Violation]:
    """TOL-15: a ballooned characteristic the plan measures from a datum ('position Y 4 from
    datum B', '| A | B', datum_refs) needs that datum identified on the sheet by a datum
    feature symbol. Otherwise the balloon sends the inspector to a reference the print never
    defines - an ordinate '0' is not a datum."""
    rows = _rows(ctx)
    if not rows or ctx.drawing is None:
        return []
    need: dict[str, set[str]] = defaultdict(set)
    for d in ctx.drawing.get("dimensions") or []:
        cid, b = d.get("characteristic_id"), d.get("balloon", "?")
        c = rows.get(cid) if cid else None
        if c is None or b is None:
            continue
        desc = c.get("description") or ""
        letters: set[str] = set()
        for m in re.finditer(r"\bdatums?\s+([A-Z])\b(?:\s*-\s*([A-Z])\b)?", desc, re.I):
            letters.update(x.upper() for x in m.groups() if x)
        letters.update(re.findall(r"\|\s*([A-Z])(?=\s|\||$)", desc))
        for r in c.get("datum_refs") or []:
            letters.update(re.findall(r"[A-Z]", r if isinstance(r, str) else str((r or {}).get("letter") or "")))
        for L in letters:
            need[L].add(str(b))
    missing = sorted(L for L in need if L not in _datum_symbols(ctx))
    if not missing:
        return []
    which = "; ".join(f"{L} (balloon {', '.join(sorted(need[L], key=_balloon_key))})" for L in missing)
    return [Violation("TOL-15", Severity.major,
                      f"the plan measures ballooned characteristics from datum(s) {which}, but no datum feature "
                      "symbol identifies them on the sheet: identify the datum features, or have the plan give the "
                      "origin as a feature the print shows")]


def rule_lay11_pictorial_scale(ctx: Ctx) -> list[Violation]:
    """LAY-11: a pictorial drawn below half the sheet scale, while the free space around it
    would take it at the sheet scale, is a thumbnail rather than a view."""
    sm = ctx.sheet
    if sm.scale is None or sm.frame is None:
        return []
    fr, tb = sm.frame, sm.title
    out = []
    for v in sm.views:
        if not v.pictorial:
            continue
        lab, ps = None, None
        for t in sm.texts:
            m = re.search(r"SCALE\s+(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", t.s.upper())
            if not m or t.region == "title":
                continue
            cx, cy = _c(t.box)
            if v.box[0] - 10 <= cx <= v.box[2] + 10 and v.box[3] - 1 <= cy <= v.box[3] + 25:
                lab, ps = t, float(m.group(1)) / float(m.group(2))
                break
        if lab is None or ps >= 0.5 * sm.scale - 1e-9:
            continue
        k = sm.scale / ps
        own = {id(s) for s in v.segs} | {id(c) for c in v.circles}
        obst: list[Rect] = [s.bbox() for s in sm.segs if s.cls != "border" and id(s) not in own]
        obst += [c.bbox() for c in sm.circles if id(c) not in own]
        obst += [t.box for t in sm.texts if t.region != "title" and t is not lab] + [b.box for b in sm.balloons]
        obst = [o for o in obst if not (tb and rect_contains(tb, *_c(o)))]
        w, h = v.w * k + 6.0, v.h * k + 16.0  # clearance, plus room for the label
        cx0, cy0 = _c(v.box)
        fits = False
        for dx in range(-60, 61, 10):
            for dy in range(-60, 61, 10):
                r = (cx0 + dx - w / 2, cy0 + dy - h / 2, cx0 + dx + w / 2, cy0 + dy + h / 2)
                if r[0] < fr[0] + 2 or r[1] < fr[1] + 2 or r[2] > fr[2] - 2 or r[3] > fr[3] - 2:
                    continue
                if (tb and rect_overlap(r, tb)) or any(rect_overlap(r, o) for o in obst):
                    continue
                fits = True
                break
            if fits:
                break
        if fits:
            out.append(Violation("LAY-11", Severity.minor,
                                 f"pictorial at {lab.s.upper().split('SCALE')[-1].strip()} is under half the sheet "
                                 f"scale {sm.scale_text}, and the free space around it would take it at "
                                 f"{sm.scale_text}: enlarge it", _c(v.box)))
    return out


_DIM_VALUE = re.compile(r"[Ø⌀R]?\s*\d+(?:\.\d+)?\s*°?(?:\s*(?:±|\+|-|[A-Za-z]\d).*)?")


def rule_ins09_unbound_dimension(ctx: Ctx) -> list[Violation]:
    """INS-09: every dimension printed as a requirement is an inspection characteristic. A
    value that is not reference '(x)', not basic (boxed) and not an ordinate origin, yet carries
    no balloon, is held to the general tolerance and checked by nobody. Make it reference or
    basic if the model or a profile controls it, or give it a plan row and a balloon."""
    if ctx.drawing is None:
        return []
    dims = ctx.drawing.get("dimensions") or []
    bound = {str(d.get("text") or "").strip() for d in dims if d.get("characteristic_id")}
    # a basic dimension is boxed on the sheet; the record lists it as a bare value
    boxed: dict[str, int] = defaultdict(int)
    for t in ctx.texts("sheet"):
        if not t.in_balloon and _boxed(t, ctx.sheet.segs):
            boxed[t.s.strip()] += 1
    loose: list[str] = []
    for d in dims:
        t = str(d.get("text") or "").strip()
        if d.get("characteristic_id") or d.get("balloon") is not None or not t:
            continue
        if t.startswith("(") or t == "0" or "│" in t or "√" in t or not _DIM_VALUE.fullmatch(t):
            continue
        if boxed.get(t, 0) > 0:
            boxed[t] -= 1
            continue
        loose.append(t)
    # an angle dimension the drawing record does not list (it is drawn as an arc, not an ordinate)
    for t in ctx.texts("sheet"):
        s = t.s.strip()
        if t.in_balloon or not re.fullmatch(r"\d+(?:\.\d+)?\s*°", s) or s in bound:
            continue
        if _boxed(t, ctx.sheet.segs):
            continue
        loose.append(s)
    loose = list(dict.fromkeys(loose))
    if not loose:
        return []
    return [Violation("INS-09", Severity.major,
                      f"{len(loose)} dimension(s) printed with no characteristic or balloon ({', '.join(loose)}): "
                      "each is a requirement no one inspects; make it reference (x) or basic if the model or a "
                      "profile controls it, else give it a plan row and a balloon")]


def rule_ins10_one_dimension_two_features(ctx: Ctx) -> list[Violation]:
    """INS-10: a range balloon on a plain dimension ('8', no '2X') that binds size or length
    rows of different features sends the inspector to measure one feature for all of them;
    the others' own dimensions go uninspected. Locations from a shared ordinate are exempt -
    one ordinate line can locate several collinear features."""
    rows = _rows(ctx)
    if not rows or ctx.drawing is None:
        return []
    byn = {d.get("balloon"): d for d in ctx.drawing.get("dimensions") or []
           if d.get("balloon") is not None and d.get("characteristic_id") in rows}
    out = []
    for b in ctx.sheet.balloons:
        if len(b.numbers) < 2:
            continue
        ds = [byn.get(n) for n in b.numbers]
        if any(d is None for d in ds):
            continue
        texts = {str(d.get("text") or "").strip() for d in ds}
        if len(texts) != 1:
            continue
        t = texts.pop()
        if not _DIM_VALUE.fullmatch(t) or re.match(r"\d+\s*X\b", t, re.I):
            continue
        cs = [rows[d["characteristic_id"]] for d in ds]
        if any(re.search(r"\bposition\b|\bfrom\b|\bpitch\b|\bPCD\b", c.get("description") or "", re.I) for c in cs):
            continue
        fs = [_fids(c) for c in cs]
        if not all(fs) or any(fs[i] & fs[j] for i in range(len(fs)) for j in range(i + 1, len(fs))):
            continue
        if len(cs) == 2 and re.search(r"\bBOTH SIDES\b", t, re.I):
            continue  # an AWS both-sides weld symbol states the arrow-side and other-side weld
        ids = ", ".join(f"{c['id']} ({', '.join(sorted(f))})" for c, f in zip(cs, fs))
        out.append(Violation("INS-10", Severity.critical,
                             f"balloon {b.label} puts {ids} - different features - on one '{t}' dimension: each "
                             "feature needs its own dimension and balloon (or a '2X' callout that covers both)",
                             (b.cx, b.cy)))
    return out


def view_share(sm: SheetModel) -> float:
    """Area of the box around the principal views' geometry (no dimensions, notes or
    balloons) as a share of the usable frame (frame less the title block's band)."""
    fr, tb = sm.frame, sm.title
    vs = [v for v in sm.views if not v.pictorial]
    if not vs or not fr:
        return 0.0
    x0, y0 = min(v.box[0] for v in vs), min(v.box[1] for v in vs)
    x1, y1 = max(v.box[2] for v in vs), max(v.box[3] for v in vs)
    usable = (fr[2] - fr[0]) * (fr[3] - fr[1])
    if tb:
        usable -= max(0.0, fr[2] - tb[0]) * max(0.0, fr[3] - tb[1])
    return max(0.0, (x1 - x0) * (y1 - y0)) / usable if usable > 0 else 0.0


def largest_view_width_share(sm: SheetModel) -> float:
    """Width of the widest principal (non-pictorial) view as a share of sheet width."""
    vs = [v for v in sm.views if not v.pictorial]
    if not vs or sm.width <= 0:
        return 0.0
    return max(v.w for v in vs) / sm.width


def rule_lay13_view_width(ctx: Ctx) -> list[Violation]:
    """LAY-13: the largest principal view must span at least 40% of sheet width (when enabled
    via Config.view_width_share_min). Use a larger scale, a smaller sheet, or a broken view."""
    floor = ctx.cfg.view_width_share_min
    if floor is None:
        return []
    share = largest_view_width_share(ctx.sheet)
    if share and share < floor - 1e-9:
        return [Violation("LAY-13", Severity.major,
                          f"largest view spans {100 * share:.1f}% of sheet width (minimum {100 * floor:.0f}%): "
                          "use a larger standard scale, a smaller sheet, or a broken view")]
    return []


def rule_lay12_part_legible(ctx: Ctx) -> list[Violation]:
    """LAY-12: the part itself, not its dimension spread, has to fill a fair share of the
    sheet. LAY-07 counts dimensions, notes and balloons as 'used', so a part drawn at a
    tiny scale with dimensions fanned out around it passes LAY-07 while the geometry is a
    speck. Use a larger scale or a smaller sheet."""
    share = view_share(ctx.sheet)
    if share and share < ctx.cfg.view_share_min:
        waiver = next((w for w in (ctx.drawing or {}).get("waivers") or [] if str(w).startswith("LAY-12")), None)
        if waiver:
            return [Violation("LAY-12", Severity.minor,
                              f"the principal views span {100 * share:.0f}% of the drawing area "
                              f"(waived on the drawing record: {waiver[7:].strip(' :')})")]
        return [Violation("LAY-12", Severity.major,
                          f"the principal views span {100 * share:.0f}% of the drawing area (minimum "
                          f"{100 * ctx.cfg.view_share_min:.0f}%): the part is drawn too small to read; use a "
                          "larger scale or a smaller sheet")]
    return []


def rule_ins11_balloon_on_reference(ctx: Ctx) -> list[Violation]:
    """INS-11: a reference dimension '(312)' is information, not a requirement (Y14.5 1.3.53).
    Ballooning a toleranced characteristic on it asks the inspector to accept a value the
    print says is not controlled - and a closed chain lets it stack well past the plan's band.
    Either the overall is the requirement (make a chain link reference) or the row goes."""
    rows = _rows(ctx)
    if not rows or ctx.drawing is None:
        return []
    out = []
    for d in ctx.drawing.get("dimensions") or []:
        t = str(d.get("text") or "").strip()
        c = rows.get(d.get("characteristic_id") or "")
        if c is None or d.get("balloon") is None:
            continue
        if not re.fullmatch(r"\(\s*[Ø⌀R]?\s*\d+(?:\.\d+)?\s*°?\s*\)", t):
            # inside a callout: 'FACE GROOVE ID Ø66 OD (Ø73.2)' with the row's value only in the
            # parenthesised reference, never printed as a requirement elsewhere in the callout
            nom = re.escape(_fmt(float(c.get("nominal") or 0)))
            if not re.search(rf"\(\s*[Ø⌀R]?\s*{nom}\s*°?\s*\)", t):
                continue
            if re.search(rf"(?<![\d.]){nom}(?![\d.])", re.sub(r"\([^)]*\)", " ", t)):
                continue
        if not (float(c.get("plus") or 0) or float(c.get("minus") or 0)):
            continue
        out.append(Violation("INS-11", Severity.major,
                             f"balloon {d['balloon']} inspects {c['id']} ({_fmt(float(c.get('nominal') or 0))} "
                             f"+{_fmt(float(c.get('plus') or 0))}/-{_fmt(float(c.get('minus') or 0))}) on the "
                             f"reference dimension '{t}': make it a requirement (and one chain link reference) "
                             "or drop the row"))
    return out


_PRINTED_TOL = r"\s*(?:[A-Za-z]{1,2}\d{1,2}\s*)?\(?\s*(?:±\s*(?P<s>\d*\.?\d+)|(?P<p>[+-]?\d*\.?\d+)\s*/\s*(?P<m>[+-]?\d*\.?\d+))"


def rule_ins13_balloon_tolerance_mismatch(ctx: Ctx) -> list[Violation]:
    """INS-13: a ballooned row's limits must be the limits printed on its dimension. Two rows on
    one '6 ±0.05 PITCH', one of them ±0.1, record the pitch twice in the inspection report and
    once against limits the print does not give (heatsink C025/C035)."""
    rows = _rows(ctx)
    if not rows or ctx.drawing is None:
        return []
    out = []
    for d in ctx.drawing.get("dimensions") or []:
        c = rows.get(d.get("characteristic_id") or "")
        if c is None or d.get("balloon") is None:
            continue
        nom, rp, rm = float(c.get("nominal") or 0), float(c.get("plus") or 0), float(c.get("minus") or 0)
        if not nom or not (rp or rm):
            continue
        t = str(d.get("text") or "")
        printed = []
        for m in re.finditer(rf"(?<![\w.]){re.escape(_fmt(nom))}(?![\d.]){_PRINTED_TOL}", t):
            if m.group("s"):
                printed.append((float(m.group("s")), float(m.group("s"))))
            else:
                a, b = float(m.group("p")), float(m.group("m"))
                printed.append((max(a, b), -min(a, b)))  # '+0.2/0', '0/-0.2', '+0.021/0'
        if printed and not any(abs(p - rp) < 1e-6 and abs(m - rm) < 1e-6 for p, m in printed):
            p, m = printed[0]
            out.append(Violation("INS-13", Severity.major,
                                 f"balloon {d['balloon']} inspects {c['id']} at {_fmt(nom)} +{_fmt(rp)}/-{_fmt(rm)}, "
                                 f"but its dimension prints +{_fmt(p)}/-{_fmt(m)}: the inspection record and the "
                                 "print disagree"))
    return out


def rule_tol17_too_many_datums(ctx: Ctx) -> list[Violation]:
    """TOL-17: a datum reference frame has at most three datum references - primary, secondary,
    tertiary (Y14.5-2018 7.10). '| A | B | C | D |' after a plane and two axes asks for a fourth
    constraint that does not exist, and the inspector cannot set the part up."""
    out, seen = [], set()
    cell = re.compile(r"^[A-Z](?:\s*-\s*[A-Z])?\s*[ⓂⓁⓈ]?$")
    for d in (ctx.drawing or {}).get("dimensions") or []:
        t = str(d.get("text") or "")
        heads = list(re.finditer(rf"│\s*[{GDT_GLYPHS}]\s*│", t))
        for i, h in enumerate(heads):
            body = t[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(t)]
            cells = [c.strip() for c in body.split("│")]
            refs = []
            for c in cells[1:]:  # cells[0] is the tolerance zone
                if not c or not cell.match(c):
                    break
                refs.append(c)
            if len(refs) > 3 and t not in seen:
                seen.add(t)
                out.append(Violation("TOL-17", Severity.major,
                                     f"'{t.split('│')[0].strip()[:40]}' frame cites {len(refs)} datums "
                                     f"(| {' | '.join(refs)} |): a datum reference frame takes at most three"))
    return out


def rule_ins12_frame_without_balloon(ctx: Ctx) -> list[Violation]:
    """INS-12: every feature control frame is a characteristic (AS9102: one balloon each).
    A frame hung on a size dimension whose balloon binds only the size row - the rear
    journal's '⌰ 0.003 A-B' under 'Ø30 j5' - prints a requirement nobody records. Bind a
    geometric row (zero nominal, zone as the tolerance) to every printed frame."""
    rows = _rows(ctx)
    if not rows or ctx.drawing is None:
        return []
    groups: dict[tuple, list] = {}
    for d in ctx.drawing.get("dimensions") or []:
        t = str(d.get("text") or "")
        if not re.search(rf"│\s*[{GDT_GLYPHS}]\s*│", t):
            continue
        groups.setdefault((t, d.get("view")), []).append(d)
    out = []
    for (t, _view), ds in groups.items():
        bound = [rows.get(d.get("characteristic_id") or "") for d in ds if d.get("balloon") is not None]
        bound = [c for c in bound if c is not None]
        if not bound or any(not float(c.get("nominal") or 0) and not float(c.get("minus") or 0)
                            and float(c.get("plus") or 0) for c in bound):
            continue
        sym = re.search(rf"│\s*([{GDT_GLYPHS}])\s*│", t).group(1)
        out.append(Violation("INS-12", Severity.major,
                             f"the {sym} frame on balloon(s) {', '.join(str(d['balloon']) for d in ds if d.get('balloon') is not None)} "
                             f"('{t.split('│')[0].strip()}') has no characteristic of its own: the size row is ballooned "
                             "but the geometric control is not; bind a row to the frame"))
    return out


# Y14.5 characteristic symbols. The sheet font stack (Helvetica, Arial, Liberation Sans) has
# none of them, so a renderer substitutes a box or another font's guess; the generator must
# draw them as strokes, as it already does for position, flatness, runout, depth and c'bore.
GDT_GLYPHS = "⌓⌒⏥⌖◎⌯↗⌰⊥∠∥○⌭▱⌀"


def rule_tol16_symbol_as_font_text(ctx: Ctx) -> list[Violation]:
    """TOL-16: a geometric characteristic symbol set as font text renders as a box (or as
    whatever a fallback font draws) on the shop's viewer and in the PDF - the frame then
    names no characteristic. Draw the symbol as strokes."""
    hits = [t for t in ctx.texts("sheet", "notes") if any(ch in GDT_GLYPHS for ch in t.s)]
    if not hits:
        return []
    syms = "".join(dict.fromkeys(ch for t in hits for ch in t.s if ch in GDT_GLYPHS))
    return [Violation("TOL-16", Severity.major,
                      f"{len(hits)} text(s) set the characteristic symbol(s) {syms} in the sheet font, which has no "
                      "such glyph (the PDF shows a box): draw the symbol as strokes", _c(hits[0].box))]


# ================================================================ R3-Hardened GD&T & Title Block Rules

_FCF_TOL_CELL = re.compile(r"^[Ø⌀SR]?\s*\d+(?:\.\d+)?(?:\s*[ⓂⓁⓈ])?$")
_FCF_DATUM_CELL = re.compile(r"^[A-Z](?:\s*-\s*[A-Z])?(?:\s*[ⓂⓁⓈ])?$")
_TB_HEADER_LABELS = frozenset({
    "TITLE", "DESCRIPTION", "PART NUMBER", "PART NO", "PART NO.", "DWG NO", "DWG. NO.",
    "REV", "REV.", "REVISION", "MATERIAL", "FINISH", "SCALE", "SIZE", "SHEET", "SHEET SIZE", "DATE",
    "DRAWN", "DRAWN BY", "CHECKED", "CHECKED BY", "APPROVED", "APPROVED BY",
    "OWNER", "OWNER / IP", "OWNING ORGANISATION", "PROJECT", "MASS", "WEIGHT",
    "VARIANT", "DOC TYPE", "DRAWING TYPE", "DWG TYPE", "TYPE (Y14.24)", "RELEASE STATUS",
    "DRAWING / PART NUMBER", "MATERIAL / SPEC", "FINISH / PROCESS",
    "PROJECTION", "THIRD ANGLE", "THIRD ANGLE PROJECTION", "UNITS", "TOLERANCES",
    "GENERAL TOLERANCES", "DESIGN", "NEXT ASSY", "USED ON", "CAGE", "CONTRACT",
})


@dataclass
class _SvgFcfBox:
    """Detected multi-compartment Feature Control Frame box in SVG sheet mm (y down)."""
    box: Rect
    walls_x: list[float]
    tol_text: str
    datum_cells: list[str]
    glyph_strokes: int
    has_font_glyph: bool
    wall_seg_ids: set[int]


def _detect_svg_fcf_boxes(sm: SheetModel) -> list[_SvgFcfBox]:
    """Find horizontal multi-compartment thin/medium FCF boxes on the sheet."""
    thin = [s for s in sm.segs if s.cls in ("thin", "medium")]
    h_segs = [s for s in thin if abs(s.y1 - s.y2) < 0.08 and s.length >= 12.0]
    v_segs = [s for s in thin if abs(s.x1 - s.x2) < 0.08 and 3.0 <= s.length <= 9.5]
    sheet_texts = [t for t in sm.texts if t.region == "sheet" and not t.in_balloon]
    found: list[_SvgFcfBox] = []
    seen_keys: set[tuple[int, int, int, int]] = set()

    for i, top in enumerate(h_segs):
        tx0, tx1 = min(top.x1, top.x2), max(top.x1, top.x2)
        ty = top.y1
        for bot in h_segs[i + 1:]:
            bx0, bx1 = min(bot.x1, bot.x2), max(bot.x1, bot.x2)
            by = bot.y1
            h = abs(by - ty)
            if not (3.2 <= h <= 9.0):
                continue
            if abs(tx0 - bx0) > 0.35 or abs(tx1 - bx1) > 0.35:
                continue
            y0, y1 = min(ty, by), max(ty, by)
            x0, x1 = min(tx0, bx0), max(tx1, bx1)
            key = (round(x0), round(y0), round(x1), round(y1))
            if key in seen_keys:
                continue
            # Find vertical divider walls spanning [y0, y1]
            walls = [s for s in v_segs if x0 - 0.35 <= s.x1 <= x1 + 0.35
                     and abs(min(s.y1, s.y2) - y0) <= 0.35 and abs(max(s.y1, s.y2) - y1) <= 0.35]
            xs: list[float] = []
            for w in sorted(walls, key=lambda s: s.x1):
                if not xs or w.x1 - xs[-1] > 0.8:
                    xs.append(w.x1)
            if len(xs) < 3:
                continue  # need >= 2 compartments (symbol + tolerance)
            # Compartment texts
            comp_texts: list[list[Txt]] = [[] for _ in range(len(xs) - 1)]
            for t in sheet_texts:
                cx, cy = _c(t.box)
                if y0 - 0.3 <= cy <= y1 + 0.3 and xs[0] - 0.3 <= cx <= xs[-1] + 0.3:
                    for ci in range(len(xs) - 1):
                        if xs[ci] - 0.3 <= cx <= xs[ci + 1] + 0.3:
                            comp_texts[ci].append(t)
                            break
            # Compartment 1 must carry a numeric tolerance zone
            c1_str = " ".join(t.s.strip() for t in comp_texts[1]).strip()
            if not _FCF_TOL_CELL.fullmatch(c1_str):
                continue
            # Subsequent compartments (if any) must be datum letters
            datums: list[str] = []
            valid_rest = True
            for ci in range(2, len(comp_texts)):
                cs = " ".join(t.s.strip() for t in comp_texts[ci]).strip()
                if not cs:
                    continue
                if not _FCF_DATUM_CELL.fullmatch(cs):
                    valid_rest = False
                    break
                datums.append(re.sub(r"\s+", "", cs))
            if not valid_rest:
                continue
            wall_ids = {id(top), id(bot)} | {id(w) for w in walls}
            # Count stroked glyph primitives inside compartment 0
            c0_box = (xs[0] + 0.15, y0 + 0.15, xs[1] - 0.15, y1 - 0.15)
            g_strokes = sum(1 for s in thin if id(s) not in wall_ids
                            and rect_contains(c0_box, s.x1, s.y1, pad=0.2)
                            and rect_contains(c0_box, s.x2, s.y2, pad=0.2))
            g_strokes += sum(2 for c in sm.circles
                             if rect_contains(c0_box, c.cx, c.cy, pad=0.2) and c.r <= h)
            has_font = any(any(ch in GDT_GLYPHS for ch in t.s) for t in comp_texts[0])
            seen_keys.add(key)
            found.append(_SvgFcfBox((x0, y0, x1, y1), xs, c1_str, datums, g_strokes, has_font, wall_ids))
    return found


def _fcf_is_attached(sm: SheetModel, fcf: _SvgFcfBox, all_fcfs: list[_SvgFcfBox]) -> bool:
    """True when an FCF box is attached via a leader/extension line terminating on a feature or
    dimension, OR stacked directly under a leadered callout/dimension/attached FCF."""
    x0, y0, x1, y1 = fcf.box
    all_wall_ids = {wid for f in all_fcfs for wid in f.wall_seg_ids}
    # External thin/medium segments (not FCF walls, not glyph strokes strictly inside any FCF)
    ext_segs: list[Seg] = []
    for s in sm.segs:
        if s.cls not in ("thin", "medium") or id(s) in all_wall_ids:
            continue
        if any(rect_contains(f.box, s.x1, s.y1, pad=0.1) and rect_contains(f.box, s.x2, s.y2, pad=0.1)
               for f in all_fcfs):
            continue
        ext_segs.append(s)

    geo_segs = [s for s in sm.segs if s.cls in ("visible", "hidden", "center")]
    geo_circs = [c for c in sm.circles if c.cls in ("visible", "hidden", "center")]

    def _seg_reaches_feature(start_segs: list[Seg]) -> bool:
        """BFS along connected thin segments to see if the path terminates on an arrowhead,
        a visible/hidden/center feature, or a dimension line."""
        visited: set[int] = set()
        queue = list(start_segs)
        while queue:
            s = queue.pop()
            if id(s) in visited:
                continue
            visited.add(id(s))
            for ex, ey in ((s.x1, s.y1), (s.x2, s.y2)):
                # Touches any arrowhead (leader/dim arrow) or datum triangle on a feature
                for ar in sm.arrows:
                    if math.hypot(ar.tip[0] - ex, ar.tip[1] - ey) <= 3.5:
                        # Exclude a datum-triangle hanging directly beneath this FCF
                        if x0 - 2.0 <= ar.tip[0] <= x1 + 2.0 and y1 - 0.5 <= ar.tip[1] <= y1 + 8.0:
                            continue
                        return True
                    if any(math.hypot(p[0] - ex, p[1] - ey) <= 1.2 for p in ar.pts):
                        if x0 - 2.0 <= ex <= x1 + 2.0 and y1 - 0.5 <= ey <= y1 + 8.0:
                            continue
                        return True
                # Touches part geometry directly (extension line / leader onto outline)
                if any(point_seg_dist(ex, ey, g) <= 0.6 for g in geo_segs) or \
                        any(point_circle_dist(ex, ey, c) <= 0.6 for c in geo_circs):
                    return True
                # Continue along connected thin segments
                for o in ext_segs:
                    if id(o) in visited:
                        continue
                    if point_seg_dist(ex, ey, o) <= 0.5:
                        queue.append(o)
        return False

    def _box_has_leader(box: Rect) -> bool:
        bx0, by0, bx1, by1 = box
        # Leader shoulder / extension line meeting left, right, or top of box (within 3.0 mm gap)
        starts: list[Seg] = []
        for s in ext_segs:
            for ex, ey in ((s.x1, s.y1), (s.x2, s.y2)):
                # Ignore downward datum-box stem hanging below the FCF bottom
                if abs(s.x1 - s.x2) < 0.1 and by1 - 0.5 <= min(s.y1, s.y2) <= by1 + 2.5 and max(s.y1, s.y2) > by1 + 1.0:
                    continue
                if bx0 - 3.0 <= ex <= bx1 + 3.0 and by0 - 2.5 <= ey <= by1 + 1.5:
                    # Must have at least one endpoint outside the interior (extending away from box)
                    if not (rect_contains(box, s.x1, s.y1, pad=-0.1) and rect_contains(box, s.x2, s.y2, pad=-0.1)):
                        starts.append(s)
                        break
        return bool(starts) and _seg_reaches_feature(starts)

    # 1. Direct leader/extension attached to this FCF box
    if _box_has_leader(fcf.box):
        return True

    # 2. Stacked directly below a leadered callout text or parent dimension (walk upward chain)
    cur_top = y0
    cur_x0, cur_x1 = x0, x1
    sheet_texts = [t for t in sm.texts if t.region == "sheet" and not t.in_balloon]
    for _ in range(5):
        above_txts = [t for t in sheet_texts
                      if 0.0 <= cur_top - t.box[3] <= 7.5
                      and t.box[2] >= cur_x0 - 10.0 and t.box[0] <= cur_x1 + 10.0]
        above_fcfs = [f for f in all_fcfs if f is not fcf
                      and 0.0 <= cur_top - f.box[3] <= 5.0
                      and f.box[2] >= cur_x0 - 6.0 and f.box[0] <= cur_x1 + 6.0]
        if not above_txts and not above_fcfs:
            break
        for af in above_fcfs:
            if _box_has_leader(af.box):
                return True
        if above_txts:
            row_box = (min(t.box[0] for t in above_txts), min(t.box[1] for t in above_txts),
                       max(t.box[2] for t in above_txts), max(t.box[3] for t in above_txts))
            if _box_has_leader(row_box):
                return True
            cur_top = row_box[1]
            cur_x0, cur_x1 = min(cur_x0, row_box[0]), max(cur_x1, row_box[2])
        elif above_fcfs:
            cur_top = min(f.box[1] for f in above_fcfs)
            cur_x0 = min(cur_x0, *(f.box[0] for f in above_fcfs))
            cur_x1 = max(cur_x1, *(f.box[2] for f in above_fcfs))
    return False


def rule_tol16_fcf_attached(ctx: Ctx) -> list[Violation]:
    """TOL-16 (critical): every GD&T Feature Control Frame box must attach via a geometric leader
    or extension line to a visible feature or dimension callout (never float unattached in
    whitespace)."""
    sm = ctx.sheet
    fcfs = _detect_svg_fcf_boxes(sm)
    out: list[Violation] = []
    for f in fcfs:
        # Require a real stroked ASME GDT symbol (>= 2 strokes/circle) so synthetic single-stroke
        # font-test boxes are evaluated by rule_tol16_symbol_as_font_text without double-reporting.
        if f.glyph_strokes < 2:
            continue
        if not _fcf_is_attached(sm, f, fcfs):
            refs = f" | {' | '.join(f.datum_cells)}" if f.datum_cells else ""
            out.append(Violation(
                "TOL-16", Severity.critical,
                f"floating Feature Control Frame '| {f.tol_text}{refs} |' has no leader or extension "
                "line attached to a feature or dimension",
                _c(f.box),
            ))
    return out


def _fcf_boxes(sm: SheetModel) -> list[Rect]:
    """Detect closed rectangular Feature Control Frames (height 4..9 mm, width >= 10 mm,
    partitioned by >= 1 internal vertical divider) outside the title block."""
    segs = [s for s in sm.segs if s.cls in ("thin", "medium")]
    horiz = [s for s in segs if abs(s.y1 - s.y2) < 0.15 and s.length >= 10.0]
    vert = [s for s in segs if abs(s.x1 - s.x2) < 0.15 and 4.0 <= s.length <= 9.5]
    out: list[Rect] = []
    used: set[tuple[int, int, int, int]] = set()
    for i, top in enumerate(horiz):
        x0, x1 = min(top.x1, top.x2), max(top.x1, top.x2)
        yt = (top.y1 + top.y2) / 2.0
        for bot in horiz[i + 1:]:
            bx0, bx1 = min(bot.x1, bot.x2), max(bot.x1, bot.x2)
            yb = (bot.y1 + bot.y2) / 2.0
            if abs(bx0 - x0) > 0.35 or abs(bx1 - x1) > 0.35:
                continue
            h = abs(yb - yt)
            if not (4.0 <= h <= 9.5):
                continue
            y_lo, y_hi = min(yt, yb), max(yt, yb)
            cx, cy = (x0 + x1) / 2.0, (y_lo + y_hi) / 2.0
            if sm.title and rect_contains(sm.title, cx, cy):
                continue
            # Must have left border, right border, and >= 1 internal compartment divider
            has_l = any(abs(v.x1 - x0) < 0.35 and abs(min(v.y1, v.y2) - y_lo) < 0.35
                        and abs(max(v.y1, v.y2) - y_hi) < 0.35 for v in vert)
            has_r = any(abs(v.x1 - x1) < 0.35 and abs(min(v.y1, v.y2) - y_lo) < 0.35
                        and abs(max(v.y1, v.y2) - y_hi) < 0.35 for v in vert)
            dividers = [v for v in vert if x0 + 2.0 < v.x1 < x1 - 2.0
                        and abs(min(v.y1, v.y2) - y_lo) < 0.35 and abs(max(v.y1, v.y2) - y_hi) < 0.35]
            if has_l and has_r and len(dividers) >= 1:
                # Filter out revision/ply/parts-list tables (which stack multiple contiguous rows)
                stacked_row = any(
                    abs(min(o.x1, o.x2) - x0) < 0.35 and abs(max(o.x1, o.x2) - x1) < 0.35
                    and (abs(((o.y1 + o.y2) / 2.0) - (y_lo - h)) < 1.5
                         or abs(((o.y1 + o.y2) / 2.0) - (y_hi + h)) < 1.5)
                    for o in horiz
                )
                if stacked_row:
                    continue
                key = (round(x0), round(y_lo), round(x1), round(y_hi))
                if key not in used:
                    used.add(key)
                    out.append((x0, y_lo, x1, y_hi))
    return out


def rule_tol18_fcf_attached(ctx: Ctx) -> list[Violation]:
    """TOL-18 (ASME Y14.5-2018 §6.4): every Feature Control Frame must be attached to a
    feature via a leader/extension line or stacked directly beneath a parent dimension or
    another attached FCF — never floating unattached in empty air.

    Deduplicates stroked-symbol boxes already caught by TOL-16 so no duplicate critical
    finding is emitted for the same floating FCF."""
    sm = ctx.sheet
    boxes = _fcf_boxes(sm)
    if not boxes:
        return []
    tol16_boxes = [
        f.box for f in _detect_svg_fcf_boxes(sm)
        if f.glyph_strokes >= 2
    ]
    segs = [s for s in sm.segs if s.cls in ("thin", "medium", "visible")]
    out: list[Violation] = []
    for bx in boxes:
        if any(
            abs(bx[0] - tb[0]) <= 1.0 and abs(bx[1] - tb[1]) <= 1.0
            and abs(bx[2] - tb[2]) <= 1.0 and abs(bx[3] - tb[3]) <= 1.0
            for tb in tol16_boxes
        ):
            continue
        x0, y0, x1, y1 = bx
        # Check for any segment extending OUTSIDE the box whose endpoint touches the box border
        attached = False
        for s in segs:
            p1_on = (x0 - 0.6 <= s.x1 <= x1 + 0.6 and y0 - 0.6 <= s.y1 <= y1 + 0.6)
            p2_on = (x0 - 0.6 <= s.x2 <= x1 + 0.6 and y0 - 0.6 <= s.y2 <= y1 + 0.6)
            if p1_on != p2_on and s.length >= 1.8:
                attached = True
                break
        if not attached:
            # Also accept stacked directly below a parent dimension text (within 5 mm above)
            for t in sm.texts:
                if t.region != "sheet":
                    continue
                if t.box[2] >= x0 - 2.0 and t.box[0] <= x1 + 2.0 and 0.0 <= (y0 - t.box[3]) <= 5.0:
                    attached = True
                    break
        if not attached:
            out.append(Violation(
                "TOL-18", Severity.critical,
                "floating unattached Feature Control Frame (no leader, extension line, or parent dimension per ASME Y14.5 §6.4)",
                _c(bx),
            ))
    return out


def rule_tol17_self_referencing_datum(ctx: Ctx) -> list[Violation]:
    """TOL-17 (critical): no Feature Control Frame may reference the same single datum letter
    attached to its own datum feature symbol (e.g. '| ⟂ | 0.2 | A |' placed on Datum A itself).
    Compound common datums (e.g. 'A-B' on Datum A) are valid per ASME Y14.5."""
    out: list[Violation] = []
    seen: set[tuple[str, str]] = set()

    def _single_refs(refs: list[str]) -> set[str]:
        res: set[str] = set()
        for r in refs:
            clean = re.sub(r"[ⓂⓁⓈ\s]", "", r.upper())
            if len(clean) == 1 and clean.isalpha():
                res.add(clean)
        return res

    # 1. Check drawing record dimensions carrying both an FCF and a datum box
    for d in (ctx.drawing or {}).get("dimensions") or []:
        t = str(d.get("text") or "")
        if "│" not in t:
            continue
        # Detect standalone datum feature box '│ X │' separated from FCF boxes by a blank bar gap
        datum_boxes: list[str] = []
        bar_parts = t.split("│")[1:-1]
        cur_grp: list[str] = []
        for bp in bar_parts:
            bs = bp.strip()
            if not bs:
                if len(cur_grp) == 1 and re.fullmatch(r"[A-Z]", cur_grp[0]):
                    datum_boxes.append(cur_grp[0])
                cur_grp = []
            else:
                cur_grp.append(bs)
        if len(cur_grp) == 1 and re.fullmatch(r"[A-Z]", cur_grp[0]):
            datum_boxes.append(cur_grp[0])
        if not datum_boxes:
            continue
        frefs = _frame_refs(t)
        for frame_cells in frefs:
            singles = _single_refs(frame_cells)
            for db in datum_boxes:
                if db in singles and ("rec", f"{t}:{db}") not in seen:
                    seen.add(("rec", f"{t}:{db}"))
                    out.append(Violation(
                        "TOL-17", Severity.critical,
                        f"self-referencing datum frame '{t.strip()[:60]}' references datum {db} on "
                        f"datum {db}'s own feature symbol",
                    ))

    # 2. Check SVG geometry: any FCF box paired with a standalone datum feature box connected to it
    sm = ctx.sheet
    fcfs = _detect_svg_fcf_boxes(sm)
    # Exclude single letters that are datum-reference compartments inside ANY FCF box
    datum_txts = [
        t for t in sm.texts
        if t.region == "sheet" and not t.in_balloon
        and re.fullmatch(r"[A-Z]", t.s.strip()) and _boxed(t, sm.segs)
        and not any(rect_contains(af.box, *_c(t.box), pad=0.5) for af in fcfs)
    ]
    v_stems = [s for s in sm.segs if s.cls in ("thin", "medium") and abs(s.x1 - s.x2) < 0.15 and 1.0 <= s.length <= 12.0]
    for f in fcfs:
        singles = _single_refs(f.datum_cells)
        if not singles:
            continue
        fx0, fy0, fx1, fy1 = f.box
        for dt in datum_txts:
            dcx, dcy = _c(dt.box)
            if dt.s.strip() not in singles:
                continue
            # A datum feature symbol attached to this FCF sits beneath it with a vertical stem
            # (or filled datum triangle) joining the FCF bottom wall fy1 to the datum box top wall
            if not (fx0 - 1.0 <= dcx <= fx1 + 1.0 and 0.5 <= dt.box[1] - fy1 <= 12.0):
                continue
            has_stem = any(
                abs(s.x1 - dcx) <= 2.5 and min(s.y1, s.y2) <= fy1 + 3.0 and max(s.y1, s.y2) >= dt.box[1] - 2.0
                for s in v_stems
            )
            has_tri = any(
                abs(a.tip[0] - dcx) <= 2.5 and fy1 - 0.5 <= a.tip[1] <= dt.box[1] + 0.5
                for a in sm.arrows
            )
            if has_stem or has_tri:
                key = ("svg", f"{round(fx0)}_{round(fy0)}_{dt.s.strip()}")
                if key not in seen:
                    seen.add(key)
                    out.append(Violation(
                        "TOL-17", Severity.critical,
                        f"self-referencing datum frame '| {f.tol_text} | {' | '.join(f.datum_cells)} |' "
                        f"is attached directly to datum feature symbol {dt.s.strip()}",
                        _c(f.box),
                    ))
    return out


def rule_tbn05_truncation_and_cells(ctx: Ctx) -> list[Violation]:
    """TBN-05 (critical/major): zero ellipsis truncation ('…' or '...') in any title-block cell,
    Parts List row, or note block, and every title-block text stays inside its cell rectangle
    at >= 2.50 mm value height."""
    sm = ctx.sheet
    out: list[Violation] = []

    # 1. Critical: zero '…' or '...' truncation characters in title block, parts list, or notes block
    for t in sm.texts:
        if t.in_balloon or t.region not in ("title", "notes", "partslist"):
            continue
        if "…" in t.s or "..." in t.s:
            out.append(Violation(
                "TBN-05", Severity.critical,
                f"truncated text '{t.s}' contains ellipsis ('…'/'...') in {t.region}; wrap cleanly instead",
                _c(t.box),
            ))

    # 2. Title-block cell containment and value height >= 2.50 mm
    if sm.title is not None:
        tb = sm.title
        tb_segs = getattr(sm, "title_segs", []) or []
        v_rules = [s for s in tb_segs if abs(s.x1 - s.x2) < 0.08 and s.length >= 4.0]
        h_rules = [s for s in tb_segs if abs(s.y1 - s.y2) < 0.08 and s.length >= 10.0]
        for t in sm.texts:
            if t.region != "title":
                continue
            bx0, by0, bx1, by1 = t.box
            # Separate top-right ASME Y14.35 Revision Block texts also carry region="title"
            if by1 < tb[1] - 10.0:
                continue
            # Overflow outside title block boundary
            if bx0 < tb[0] - 0.5 or by0 < tb[1] - 0.5 or bx1 > tb[2] + 0.5 or by1 > tb[3] + 0.5:
                out.append(Violation(
                    "TBN-05", Severity.major,
                    f"title-block text '{t.s}' overflows title-block boundary",
                    _c(t.box),
                ))
                continue
            # Overflow across an internal cell divider line
            inner = inflate(t.box, -0.35)
            crossed = any(seg_hits_rect(s.x1, s.y1, s.x2, s.y2, inner) for s in v_rules + h_rules)
            if crossed:
                out.append(Violation(
                    "TBN-05", Severity.major,
                    f"title-block text '{t.s}' overflows its cell rectangle across a divider line",
                    _c(t.box),
                ))
            # Title-block value text below ASME Y14.2M 2.50 mm print-legibility floor
            up = t.s.strip().upper().rstrip(":")
            if up not in _TB_HEADER_LABELS and not up.startswith(("UNLESS OTHERWISE", "UNLESS NOTED")) and t.size < 2.50 - 1e-6:
                out.append(Violation(
                    "TBN-05", Severity.major,
                    f"title-block value '{t.s}' font height {t.size:g} mm is below the 2.50 mm minimum",
                    _c(t.box),
                ))
    return out


def rule_lay14_no_ellipsis(ctx: Ctx) -> list[Violation]:
    """LAY-14: never silently clip drawing sheet/balloon text cells with an ellipsis ('…' or '...')."""
    hits = [
        t for t in ctx.sheet.texts
        if (t.in_balloon or t.region not in ("title", "notes", "partslist"))
        and ("…" in t.s or t.s.rstrip().endswith("..."))
    ]
    if not hits:
        return []
    return [Violation(
        "LAY-14", Severity.major,
        f"{len(hits)} truncated text span(s) ending in ellipsis (e.g. '{hits[0].s[:32]}')",
        _c(hits[0].box), len(hits),
    )]


def rule_svg_warnings(ctx: Ctx) -> list[Violation]:
    """Surface reader warnings (truncated path data, width-metrics fallback) as lint violations."""
    warns = getattr(ctx.sheet, "warnings", None) or []
    return [Violation("SVG-01", Severity.major, str(w)) for w in warns]


ALL_RULES = [
    rule_svg_warnings,
    rule_tol01, rule_tol03_general, rule_tol04_datums, rule_tol06_finish,
    rule_cmp03_hidden, rule_cmp04_decimals, rule_cmp07_operation, rule_tol08_gdt_notes, rule_con08_callouts,
    rule_cmp01_turned_lengths,
    rule_con02_alignment, rule_con03_centremarks, rule_con04_overrun, rule_con06_section, rule_con07_pcd,
    rule_con09_direction,
    rule_lay01_text_height, rule_lay02_overlaps, rule_lay03_lines_through_text, rule_lay04_crossings,
    rule_lay05_arrows, rule_lay06_balloons, rule_lay07_fill, rule_lay08_scale, rule_lay10_inside,
    rule_tbn01_titleblock, rule_tbn02_identity, rule_tbn03_notes, rule_tbn04_numbering, rule_tbn05_truncation_and_cells,
    rule_ins,
    rule_ins07_attribution,
    rule_tol09_datum_attached,
    rule_tol10_basic_boxed,
    rule_tol11_basic_and_tolerance,
    rule_tol12_draft_datums, rule_tol13_common_datum_split, rule_ins08_dimension_by_note, rule_tol14_basic_angle,
    rule_tol15_cited_datums_identified, rule_lay11_pictorial_scale, rule_ins09_unbound_dimension,
    rule_ins10_one_dimension_two_features, rule_tol16_symbol_as_font_text, rule_tol16_fcf_attached,
    rule_ins11_balloon_on_reference,
    rule_lay12_part_legible,
    rule_lay13_view_width,
    rule_ins12_frame_without_balloon,
    rule_tol17_too_many_datums,
    rule_tol17_self_referencing_datum,
    rule_ins13_balloon_tolerance_mismatch,
    rule_tol18_fcf_attached,
    rule_lay14_no_ellipsis,
]
