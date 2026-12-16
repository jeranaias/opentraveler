"""Drawing v2: plan rows bound to printed values by what they measure, never by the number.

Each plan row carries a Measure (quantity, what, features, from datum or face, direction).
Each printed value says the same of itself (Val.quantity / what / from_ref, set where the
Builder creates it, or read from the callout's own words: '8 WIDE', '↧10', 'R2'). A row binds
to the one value whose key agrees:

    (features, quantity, what, from_ref, axis)

A key that agrees but a number that does not is a disagreement between the plan and the
model: reported, never bound. A printed value no row measures becomes a reference '(x)'
(unless it is basic under a frame). On by default (choose.DEFAULT_V2); MFGR_DRAWING_V2=-bind (or v1) binds the v1 way.
"""

from __future__ import annotations

import functools
import re

import numpy as np

from .annotate import DEPTH, DIA, Ann, Val, _vec, bind, is_weld

_COUNT = re.compile(r"^\s*\d+\s*[xX](?![A-Za-z0-9_])")
_UNIT_ALIASES = {
    "mm": "mm",
    "millimeter": "mm",
    "millimeters": "mm",
    "millimetre": "mm",
    "millimetres": "mm",
    "in": "in",
    "inch": "in",
    "inches": "in",
    "\"": "in",
    "deg": "deg",
    "degree": "deg",
    "degrees": "deg",
    "°": "deg",
    "rad": "rad",
    "radian": "rad",
    "radians": "rad",
}


def _norm_unit(u: str | None) -> str:
    s = (u or "").strip().lower()
    return _UNIT_ALIASES.get(s, s)


@functools.lru_cache(maxsize=256)
def _role_pattern(role: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(role.lower())}s?(?!\w)")
_ROLE = {"pitch": ("pitch", "pitch"), "pcd": ("pitch", "pcd"), "pattern": ("pitch", "pattern"),
         "fin": ("size", "fin"), "floor": ("size", "thickness"), "angle": ("angle", "angle")}
_AFTER = (("WIDE", "width"), ("LONG", "length"), ("THK", "thickness"), ("A/F", "across_flats"),
          ("DEEP", "depth"), ("HIGH", "height"))
_NAMED = ("POCKET", "CUTOUT", "SLOT", "RECESS", "STEP", "SQUARE")
# a step's height is the depth its callout gives; a staggered field's pitch is its pitch
_SAME = ({"height", "depth"}, {"pitch", "hex_pitch"})
# rows the later passes place: frames, weld symbols, notes
_ELSEWHERE = ("weld", "position", "form", "orientation", "runout", "surface", "count")


def _s(p) -> str:
    return p if isinstance(p, str) else ""


def val_kind(a: Ann, ln: list, i: int, v: Val) -> tuple[str, str]:
    """(quantity, what) of one printed value: its own tags, else its callout's words."""
    if v.quantity:
        return v.quantity, v.what
    if v.role in _ROLE:
        return _ROLE[v.role]
    if v.unit == "deg":
        return "angle", "angle"  # a bend angle, the 45 of '1 X 45°'
    prv = _s(ln[i - 1]) if i > 0 else ""
    nxt = _s(ln[i + 1]) if i + 1 < len(ln) else ""
    up = nxt.strip().upper()
    if nxt.lstrip().startswith("°"):
        return "angle", "angle"
    if up == "X" and i + 2 < len(ln) and isinstance(ln[i + 2], Val) and ln[i + 2].unit == "deg":
        return "size", "chamfer"  # '1 X 45°'
    if v.generic:
        return "size", "diameter" if v.prefix.startswith(DIA) else "overall"
    if v.remain is not None:
        return "size", "depth"  # a keyseat depth shown as the size left (t1)
    if prv.rstrip().endswith("R") or v.prefix.startswith("R"):
        return "size", "radius"
    if v.prefix.startswith(DIA):
        pu = prv.strip().upper()
        if pu.endswith(" ID") or pu == "ID":
            return "size", "inner_diameter"
        if pu.endswith("OD ("):
            return "size", "outer_diameter"
        return "size", "diameter"
    if v.kind == "edge":
        return "size", "radius"
    if prv.rstrip().endswith(DEPTH):
        return "size", "depth"
    for word, what in _AFTER:
        if up.startswith(word):
            return "size", what
    if up == "X" and i + 3 < len(ln) and any(_s(ln[i + 3]).strip().upper().startswith(w) for w in _NAMED):
        return "size", "length"  # 'L X W POCKET': the first is the length
    if prv.strip().upper() == "X" and any(up.startswith(w) for w in _NAMED):
        return "size", "width"
    if a.kind == "ordinate":
        return "location", "offset"
    return "size", ""


def _view_axis(a: Ann, v: Val, views) -> str | None:
    """World axis a printed value runs along: its own, else its dimension line's."""
    if v.waxis:
        return v.waxis.lower()
    if a.kind != "linear" or not views or a.view not in views:
        return None
    vw = views[a.view]
    d = vw.xdir if a.orient == "h" else vw.ydir
    arr = np.asarray(d, dtype=float)
    if arr.size != 3 or not np.all(np.isfinite(arr)) or float(np.linalg.norm(arr)) < 1e-12:
        return None
    return "xyz"[int(np.argmax(np.abs(arr)))]


def _face_names(geo, datums) -> dict[str, set[str]]:
    """Each zero's other names: a datum plane that is a body face is also that face."""
    out: dict[str, set[str]] = {}
    if geo is None:
        return out
    lo = (geo.bbox.min.x, geo.bbox.min.y, geo.bbox.min.z)
    hi = (geo.bbox.max.x, geo.bbox.max.y, geo.bbox.max.z)
    for d in datums or []:
        if d.kind != "plane" or d.origin is None or d.direction is None or not d.letter:
            continue
        n = _vec(d.direction)
        j = int(np.argmax(np.abs(n)))
        if abs(abs(n[j]) - 1.0) > 1e-3:
            continue
        o = float(_vec(d.origin)[j])
        face = "-" + "xyz"[j] if abs(o - lo[j]) < 0.01 else "+" + "xyz"[j] if abs(o - hi[j]) < 0.01 else None
        if face:
            out.setdefault(d.letter, {d.letter}).add(face)
            out.setdefault(face, {face}).add(d.letter)
    return out


def _what_ok(a: str, b: str) -> bool:
    return not a or not b or a == b or any(a in s and b in s for s in _SAME)


def _axis_of(m) -> str | None:
    d = m.direction
    return d if d in ("x", "y", "z") else None


def bind_by_measure(anns: list[Ann], chars: list, features=None, datums=None, views=None,
                    geo=None) -> tuple[list, list[str]]:
    """Attach each characteristic to the printed value its Measure names. Returns
    (unbound characteristics, reasons). A row whose key no value carries stays unbound
    for the later passes (frames, weld symbols, angles, notes); a row with no Measure
    (a plan from before it) is bound the v1 way."""
    reasons: list[str] = []
    unbound = []
    names = _face_names(geo, datums)
    vals = []  # (ann, val, unit, quantity, what, axis, zero names, nX callout)
    kinds: dict[tuple[int, int], tuple[str, str]] = {}
    by_unit_fid: dict[tuple[str, str], list] = {}
    by_unit_part: dict[str, list] = {}
    for a in anns:
        lead_parts: list[str] = []
        if a.lines and a.lines[0]:
            for item in a.lines[0]:
                if isinstance(item, str):
                    lead_parts.append(item)
                else:
                    break
        counted = bool(lead_parts and _COUNT.match(" ".join(lead_parts)))
        for ln in a.lines:
            for i, v in enumerate(ln):
                if not isinstance(v, Val):
                    continue
                q, w = val_kind(a, ln, i, v)
                kinds[(id(ln), i)] = (q, w)
                vu = _norm_unit(v.unit)
                refs = names.get(v.from_ref, {v.from_ref}) if v.from_ref else set()
                entry = (a, v, vu, q, w, _view_axis(a, v, views), refs, counted)
                vals.append(entry)
                if v.feature_ids:
                    for fid in v.feature_ids:
                        by_unit_fid.setdefault((vu, fid), []).append(entry)
                if v.generic or v.role:
                    by_unit_part.setdefault(vu, []).append(entry)

    def candidates(c, m, *, ignore_unit: bool = False, ignore_location_ref: bool = False) -> list[tuple[int, Ann, Val]]:
        fids = set(m.feature_ids)
        ax = _axis_of(m)
        want_ref = m.from_ref or m.from_face
        cu = _norm_unit(c.unit)
        if ignore_unit:
            pool = vals
        elif not fids:
            pool = by_unit_part.get(cu, ())
        elif m.quantity == "location" and m.what == "distance":
            seen_ids: set[int] = set()
            pool = []
            for fid in fids:
                for entry in by_unit_fid.get((cu, fid), ()):
                    if id(entry[1]) not in seen_ids:
                        seen_ids.add(id(entry[1]))
                        pool.append(entry)
            if not pool:
                pool = [entry for entry in vals if entry[2] == cu and entry[3] == "pitch" and entry[4] == "pcd"]
        else:
            seen_ids = set()
            pool = []
            for fid in fids:
                for entry in by_unit_fid.get((cu, fid), ()):
                    if id(entry[1]) not in seen_ids:
                        seen_ids.add(id(entry[1]))
                        pool.append(entry)
        out = []
        for a, v, vu, q, w, vax, refs, counted in pool:
            if not ignore_unit and vu != cu:
                continue
            vf = set(v.feature_ids)
            score = 0
            if m.quantity == "thread":
                if not fids & vf:
                    continue
                if q == "thread":
                    score += 4
                elif not (q == "size" and w == "diameter"):
                    continue  # a turned diameter is called out by its thread designation
            elif m.quantity == "location" and m.what == "distance":
                # the two holes of a two-hole bolt circle: their centre distance is its PCD
                if not (q == "pitch" and w == "pcd" and len(fids) == 2 and vf == fids):
                    continue
                out.append((3, a, v))
                continue
            else:
                if q != m.quantity or not _what_ok(m.what or "", w):
                    continue
                score += 2 if (m.what and w == m.what) else 1 if not w else 0
            if m.quantity == "location":
                if not ignore_location_ref and (not want_ref or want_ref not in refs):
                    continue  # a location is read from its own zero, never another chain's
                if not fids & vf:
                    continue
                score += 3 if vf == fids else 1 if fids <= vf else 0
                if vf != fids and m.feature_ids and m.feature_ids[0] in vf:
                    score += 1  # the first of the field
            elif not fids:
                # a part-level size is the body's own value: an overall, or a named pattern value
                if not (v.generic or (v.role and _role_pattern(v.role).search(c.description.lower()))):
                    continue
            elif vf == fids:
                score += 3
            elif fids < vf and counted:
                score += 1
            elif vf < fids and counted:
                score -= 20  # one callout of several that share the row: see the split below
            else:
                continue  # one plain value measures one feature; only an nX callout covers several
            if ax and vax and ax != vax:
                continue
            if ax and vax == ax:
                score += 1
            out.append((score, a, v))
        return out

    legacy = [c for c in chars if c.measure is None]
    covered: set[int] = set()
    for c in chars:
        m = c.measure
        if m is None:
            continue  # a plan written before Measure: bound the v1 way below
        if is_weld(c) or m.quantity in _ELSEWHERE:
            unbound.append(c)
            continue
        cs = candidates(c, m)
        if not cs:
            if m.quantity == "location":
                no_ref_cs = candidates(c, m, ignore_location_ref=True)
                if no_ref_cs and not any(x[2].from_ref for x in no_ref_cs):
                    reasons.append(
                        f"{c.id} '{c.description}': location value for "
                        f"{', '.join(m.feature_ids) or 'the part'} has no datum reference matching "
                        f"{(m.from_ref or m.from_face)!r}"
                    )
            unit_cs = candidates(c, m, ignore_unit=True)
            if unit_cs:
                other_units = ", ".join(sorted({x[2].unit for x in unit_cs}))
                reasons.append(
                    f"{c.id} '{c.description}': unit mismatch ({c.unit!r} vs drawing {other_units!r}); not bound"
                )
            unbound.append(c)
            continue
        best = max(s for s, _, _ in cs)
        _, a, v = next(x for x in cs if x[0] == best)  # ties: the first built (nearest the zero)
        split_parts: list[tuple[int, Ann, Val]] | None = None
        if best < 0:
            # the row's features split over several nX callouts (4X on one bolt circle, 6X
            # on another): the first carries the row; the others print the same requirement
            parts = [x for x in cs if x[0] == best]
            if not set().union(*(set(x[2].feature_ids) for x in parts)) >= set(m.feature_ids):
                unbound.append(c)
                continue
            split_parts = parts
        if m.quantity != "thread" and abs(c.nominal) > 1e-9 and abs(v.nominal - c.nominal) > 0.005:
            if m.quantity == "location" and not set(v.feature_ids) >= set(m.feature_ids):
                # an ordinate shared with only some of the field: it locates another member,
                # not the one the row reads; the row is dimensioned on its own later
                unbound.append(c)
                continue
            reasons.append(f"{c.id} '{c.description}': the drawing's {m.what or m.quantity} of "
                           f"{', '.join(m.feature_ids) or 'the part'} reads {v.nominal:g} where the plan says "
                           f"{c.nominal:g}; not bound")
            unbound.append(c)
            continue
        if split_parts is not None:
            covered.update(id(x[2]) for x in split_parts[1:])
            for x in split_parts[1:]:
                x[2].shares = c.id
            if len(split_parts) > 1:
                reasons.append(f"{c.id} '{c.description}' spans {len(split_parts)} callouts; the plan should give "
                               "each its own row")
        if v.chars and (abs(v.chars[0].plus - c.plus) > 1e-9 or abs(v.chars[0].minus - c.minus) > 1e-9):
            reasons.append(f"{c.id} and {v.chars[0].id} measure the same value with different tolerances")
        if v.chars and c.requirement and not v.chars[0].requirement:
            v.chars.insert(0, c)  # the print's row sets the limits shown; a drafted row never overrides it
        else:
            v.chars.append(c)
    if legacy:
        lu, lr = bind(anns, legacy, features, datums=datums, views=views)
        unbound += lu
        reasons += lr
    mark_unplanned(anns, covered, kinds=kinds)
    return unbound, reasons


def designation_part(q: str, w: str) -> bool:
    """Part of a designation, not a size of its own: 'R2', '1 X 45°', 'M8 x 1.25'."""
    return q in ("angle", "thread") or w in ("radius", "chamfer")


def mark_unplanned(
    anns: list[Ann],
    covered: set | None = None,
    *,
    kinds: dict[tuple[int, int], tuple[str, str]] | None = None,
) -> None:
    """A printed size or location no plan row measures is a reference, never a silent
    requirement. Shown '(x)' at render time unless a frame has made it basic by then."""
    for a in anns:
        if a.kind not in ("linear", "ordinate", "callout"):
            continue
        for ln in a.lines:
            for i, v in enumerate(ln):
                if not isinstance(v, Val) or v.chars or v.ref or v.no_tol or v.basic or id(v) in (covered or ()):
                    continue
                qw = kinds.get((id(ln), i)) if kinds is not None else None
                if qw is None:
                    qw = val_kind(a, ln, i, v)
                if designation_part(*qw):
                    continue
                v.unplanned = True
