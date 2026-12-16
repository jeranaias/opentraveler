"""Dimensions for engineer characteristics that no recognized feature carries: a
bore centre distance, a hole pattern spacing, a wall height, a floor thickness.

They are found in the views as two hole centres on one line, a hole centre and an
edge, or two parallel edges that far apart (visible edges first, then a visible
edge to a hidden one).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import logging
import re

import numpy as np

from .annotate import (AXIS_RE, DIA, HOLE_KINDS, Ann, Builder, Val, _extreme_point, hole_visible,
                       is_note_characteristic, is_weld)
from .views import View

_log = logging.getLogger(__name__)
TOL = 0.01


def _axis_lines(view: View, hidden: bool = False) -> list[tuple[str, float, float, float]]:
    """('h', y, x0, x1) / ('v', x, y0, y1) straight lines of a view."""
    if hidden:
        segs = [(a[0], a[1], c[0], c[1]) for pl in view.hidden for a, c in zip(pl, pl[1:])]
    else:
        segs = list(view.lines_v)
    out = []
    for x1, y1, x2, y2 in segs:
        if abs(y1 - y2) < 1e-6 and abs(x2 - x1) > 1e-3:
            out.append(("h", y1, min(x1, x2), max(x1, x2)))
        elif abs(x1 - x2) < 1e-6 and abs(y2 - y1) > 1e-3:
            out.append(("v", x1, min(y1, y2), max(y1, y2)))
    return out


def _span_of(b: Builder, c) -> tuple[int, float, float, np.ndarray] | None:
    """What a row with no annotation measures, as two positions along one model axis and
    a point to stand the dimension at, read from its Measure and its features: a plate's
    thickness (its two faces), the gap between two plates, a plate's position from a
    datum plane, a flange's thickness under its datum face (at the rim). None otherwise."""
    m = getattr(c, "measure", None)
    if m is None or m.direction not in ("x", "y", "z"):
        return None
    k = "xyz".index(m.direction)
    feats = {f.id: f for f in b.geo.features}
    fs = [feats[x] for x in (c.feature_ids or ()) if x in feats]
    if not fs or any(f.location is None for f in fs):
        return None
    kinds = {f.kind.value for f in fs}
    at = np.mean([_v3(f.location) for f in fs], axis=0)
    if kinds == {"plate"} and m.quantity == "size" and m.what == "thickness" and len(fs) == 1:
        p = fs[0].params
        if "face_lo" not in p or "face_hi" not in p:
            return None
        lo, hi = float(p["face_lo"]), float(p["face_hi"])
        if lo >= hi:
            _log.warning("Plate %s has degenerate thickness bounds face_lo=%s >= face_hi=%s", fs[0].id, lo, hi)
            return None
        return k, lo, hi, at
    if kinds == {"plate"} and m.quantity == "size" and m.what == "gap" and len(fs) == 2:
        if any("face_lo" not in f.params or "face_hi" not in f.params for f in fs):
            return None
        a, q = sorted(fs, key=lambda f: float(f.params["face_lo"]))
        a_lo, a_hi = float(a.params["face_lo"]), float(a.params["face_hi"])
        q_lo, q_hi = float(q.params["face_lo"]), float(q.params["face_hi"])
        if a_lo >= a_hi or q_lo >= q_hi or a_hi >= q_lo:
            _log.warning("Plate gap plates %s/%s have invalid/overlapping bounds", a.id, q.id)
            return None
        return k, a_hi, q_lo, at
    if kinds == {"plate"} and m.quantity == "location" and m.from_ref and len(fs) == 1:
        dm = next((d for d in getattr(b, "plan_datums", []) or [] if d.letter == m.from_ref and d.kind == "plane"
                   and d.origin is not None), None)
        if dm is None:
            return None
        p = fs[0].params
        if "face_lo" not in p or "face_hi" not in p:
            return None
        o = float(_v3(dm.origin)[k])
        face = min((float(p["face_lo"]), float(p["face_hi"])), key=lambda x: abs(x - o))
        return k, o, face, at
    if kinds == {"planar_face"} and m.quantity == "size" and m.what == "thickness" and m.from_ref:
        f = fs[0]
        t = f.params.get("rim_thickness")
        if not t or f.axis is None:
            return None
        top = float(_v3(f.location)[k])
        n = float(_v3(f.axis)[k])
        lo_b, hi_b = _v3(b.geo.bbox.min), _v3(b.geo.bbox.max)
        rim = np.array(at, dtype=float)
        j = next(i for i in range(3) if i != k)  # stand it at the rim (the part's outline), not mid-part
        rim[j] = hi_b[j] - 0.5
        return k, top - (1.0 if n > 0 else -1.0) * float(t), top, rim
    return None


def measure_dims(b: Builder, chars: list, names: list[str]) -> list:
    """Rows no annotation carries, dimensioned from what they measure (their Measure and
    features), never by finding a matching value: between the two positions along the
    row's axis, in the first view (the section first) that shows that axis in plane."""
    placed = []
    sec = getattr(b, "section_view", None)
    order = sorted(names, key=lambda n: n != sec)
    for c in chars:
        sp = _span_of(b, c)
        if sp is None:
            continue
        unit = str(getattr(c, "unit", "") or "").strip().lower()
        if unit == "mm":
            nom_mm = float(c.nominal)
        elif unit in ("in", "inch", "inches"):
            nom_mm = float(c.nominal) * 25.4
        else:
            msg = f"{getattr(c, 'id', c.description)}: unsupported unit '{c.unit}' in measure_dims"
            _log.warning(msg)
            if hasattr(b, "reasons"):
                b.reasons.append(msg)
            continue
        k, x0, x1, at = sp
        if abs(abs(x1 - x0) - nom_mm) > TOL:
            continue  # the model does not show the row's value: leave it to the reasons
        for vname in order:
            v = b.views.get(vname)
            if v is None or not v.bbox:
                continue
            e = np.zeros(3)
            e[k] = 1.0
            d = v.project_dir(e)
            if max(abs(d[0]), abs(d[1])) < 1 - 1e-3:
                continue
            p0, p1 = np.array(at, dtype=float), np.array(at, dtype=float)
            p0[k], p1[k] = x0, x1
            q0, q1 = v.project(p0), v.project(p1)
            bb = v.bbox
            if abs(d[0]) > 0.5:
                side = "bottom" if q0[1] < (bb[1] + bb[3]) / 2 else "top"
                a = _lin(b, vname, nom_mm, "h", side, q0, q1)
            else:
                side = "left" if q0[0] < (bb[0] + bb[2]) / 2 else "right"
                a = _lin(b, vname, nom_mm, "v", side, q0, q1)
            val = a.values()[0]
            val.chars.append(c)
            val.feature_ids = tuple(c.feature_ids)
            val.quantity, val.what = c.measure.quantity, c.measure.what or ""
            val.from_ref = c.measure.from_ref or ""
            b.add(a)
            placed.append(c)
            break
    return placed


def engineer_dims(b: Builder, chars: list, names: list[str]) -> list:
    """Adds a dimension for each characteristic it can place; returns those."""
    placed = gusset_dims(b, chars, names) + plate_dims(b, chars, names) + lip_dims(b, chars, names)
    placed += measure_dims(b, [c for c in chars if c not in placed], names)
    pitched: dict[frozenset, set] = {}  # pattern features -> orientations of their pitch dimensions
    for c in chars:
        if c in placed:
            continue
        d0 = c.description.lower()
        # a plan centre distance names its two holes: dimension between those; so does the
        # pitch of a two-feature pattern (no pattern callout carries it)
        a = _from_min_face(b, c, names)
        if a is not None:
            k = 0 if a.orient == "h" else 1
            span = sorted((round(a.p1[k], 3), round(a.p2[k], 3)))

            def on_span(o) -> bool:
                return (o.kind == "linear" and o.view == a.view and o.orient == a.orient and len(o.values()) == 1
                        and abs(o.values()[0].nominal - c.nominal) < TOL
                        and sorted((round(o.p1[k], 3), round(o.p2[k], 3))) == span)

            same = next((o for o in b.anns if on_span(o) and o.values()[0].chars), None)
            if same is not None:
                # coaxial features located alike (a counterbore and the hole it clears, both
                # 'X 7 from datum C'): one dimension carries both rows (balloons 9-10)
                same.values()[0].chars.append(c)
                placed.append(c)
                continue
            # a reference the builder drew over the same span repeats the row's value
            b.anns[:] = [o for o in b.anns if not (on_span(o) and not o.values()[0].chars)]
            b.add(a)
            placed.append(c)
            continue
        pitch2 = len(c.feature_ids) >= 2 and "pitch" in d0
        between = (len(c.feature_ids) == 2 and ("centre distance" in d0 or "center distance" in d0)) or pitch2
        if (c.feature_id is not None and not between) or c.unit != "mm" or c.nominal <= 0                 or is_note_characteristic(c) or is_weld(c):
            continue
        if ("pitch" in d0 and not pitch2) or any(w in d0 for w in ("gusset", " fin ", "fin ")):
            continue  # a pitch is the pattern's own value; never an edge pair that happens to match
        rules = (1,) if any(w in d0 for w in ("pattern", "spacing", "centre distance", "center distance",
                                               "pcd", "bolt circle")) else (1, 2, 3)
        am = AXIS_RE.search(c.description)
        order = list(names)
        if "body size" in d0 or "between body faces" in d0 or d0.startswith("end wall thickness"):
            # a plate thickness is read where the plates are cut: the section first
            sec = getattr(b, "section_view", None)
            order = sorted(order, key=lambda n: n != sec)
        a = _find(b, c.nominal, order, rules, set(c.feature_ids) if between else None,
                  waxis=am.group(1) if am else None)
        if a is None:
            continue
        d = c.description.lower()
        if any(w in d for w in ("dia", "bore", "journal", "spigot")) and "distance" not in d and not pitch2:
            a.values()[0].prefix = DIA  # a bore seen side-on: its silhouette edges are a diameter
        same = next((o for o in b.anns if o.kind == "linear" and o.view == a.view and o.orient == a.orient
                     and {tuple(np.round(o.p1, 3)), tuple(np.round(o.p2, 3))} ==
                     {tuple(np.round(a.p1, 3)), tuple(np.round(a.p2, 3))} and len(o.values()) == 1
                     and abs(o.values()[0].nominal - c.nominal) < TOL), None)
        if same is not None:
            # the same span already dimensioned (coaxial features: a counterbore and the
            # tapped hole it clears): one dimension carries both rows
            same.values()[0].chars.append(c)
            placed.append(c)
            continue
        a.values()[0].chars.append(c)
        b.add(a)
        placed.append(c)
        _ref_far_ordinate(b, a, centres=between)
        if pitch2:
            pitched.setdefault(frozenset(c.feature_ids), set()).add(a.orient)
    # a square both of whose pitches are dimensioned: its side in the callout is a reference
    for fids, orients in pitched.items():
        if orients != {"h", "v"}:
            continue
        for o in b.anns:
            for v in o.values() if o.kind == "callout" else ():
                if v.role == "pattern" and set(v.feature_ids) == set(fids) and not v.chars:
                    v.ref = True
    return placed


def _crowd(b: Builder, vname: str, side: str) -> int:
    """Linear dimensions already standing on that side of the view."""
    return sum(1 for a in b.anns if a.view == vname and a.kind == "linear" and a.side == side)


# the plan names the part's min face along X / Y / Z as a shop does (left end, front,
# bottom face); older plans said "the X min face"
_FROM_MIN = re.compile(r"\bposition ([XYZ]) (\d+(?:\.\d+)?) from the (?:\1 min face|left end face|front face"
                       r"|bottom face|boss tip at \1 min)", re.I)
_FROM_DATUM = re.compile(r"\bposition ([XYZ]) (\d+(?:\.\d+)?) (?:from|below|above|outside|inside) datum ([A-Z])\b", re.I)


def _v3(p) -> np.ndarray:
    return np.array([p.x, p.y, p.z], dtype=float) if hasattr(p, "x") else np.asarray(p, dtype=float)


def _from_min_face(b: Builder, c, names: list[str]) -> Ann | None:
    """'4X hole first of field position X 6.00 from the X min face': a linear dimension
    from that face (seen edge-on, the view outline) to the nearest of the features, in a
    view that shows them; it carries the row's limits."""
    m = _FROM_MIN.search(c.description)
    dm = None
    if not m:
        m = _FROM_DATUM.search(c.description)
        if m:
            dm = next((d for d in getattr(b, "plan_datums", []) or [] if d.letter == m.group(3).upper()
                       and d.kind == "plane" and d.origin is not None and d.direction is not None), None)
            if dm is None:
                return None
            fset = set(c.feature_ids or ())
            if any(o.kind in ("ordinate", "linear") and abs(v.nominal - c.nominal) < TOL and set(v.feature_ids) & fset and c in v.chars
                   for o in b.anns for v in o.values()):
                return None  # an ordinate from that datum already carries it
    if not m or not c.feature_ids:
        return None
    k_w = "XYZ".index(m.group(1).upper())
    fids = set(c.feature_ids)
    fts = [f for f in b.geo.features if f.id in fids]
    order = sorted(names, key=lambda n: not all(hole_visible(b.views[n], f) for f in fts if f.kind in HOLE_KINDS))
    saw_axis_match = False
    datum_aligned = False
    for vname in order:
        v = b.views[vname]
        pts = [p for p in b.hole_pts.get(vname, []) if p[3] in fids]
        if not pts or not v.bbox:
            continue
        for k, d in ((0, v.xdir), (1, v.ydir)):
            if abs(abs(float(d[k_w])) - 1.0) > 1e-3:
                continue
            saw_axis_match = True
            sign = 1.0 if d[k_w] > 0 else -1.0
            if dm is not None:
                if abs(abs(v.project_dir(_v3(dm.direction))[k]) - 1.0) > 1e-3:
                    continue
                datum_aligned = True
                edge = v.project(_v3(dm.origin))[k]  # the datum plane, seen edge-on
            else:
                edge = v.bbox[k] if sign > 0 else v.bbox[k + 2]  # the world min face
            near = min(abs(q[k] - edge) for q in pts)
            if abs(near - c.nominal) > TOL:
                continue
            bb = v.bbox
            p = next(q for q in pts if abs(abs(q[k] - edge) - near) < TOL)
            if k == 0:
                side = "bottom" if p[1] < (bb[1] + bb[3]) / 2 else "top"
                a = _lin(b, vname, c.nominal, "h", side, (edge, bb[1] if side == "bottom" else bb[3]), p[:2],
                         0.0, p[2])
            else:
                side = "left" if p[0] < (bb[0] + bb[2]) / 2 else "right"
                a = _lin(b, vname, c.nominal, "v", side, (bb[0] if side == "left" else bb[2], edge), p[:2],
                         0.0, p[2])
            a.values()[0].chars.append(c)
            a.values()[0].feature_ids = tuple(c.feature_ids)
            if dm is not None:
                # an unballooned ordinate from another origin that lands on this hole
                # (a chain from the lug tip) would locate it twice: it becomes a reference
                axis = "x" if k == 0 else "y"
                for o in b.anns:
                    if (o.kind == "ordinate" and o.view == vname and o.axis == axis and not o.char_ids
                            and abs(o.datum - edge) > TOL and abs(o.p1[k] - p[k]) < 1e-3):
                        o.ref = True
            return a
    if dm is not None and saw_axis_match and not datum_aligned:
        msg = f"{getattr(c, 'id', c.description)}: datum {dm.letter} oblique to all views"
        _log.warning(msg)
        if hasattr(b, "reasons"):
            b.reasons.append(msg)
    return None


def gusset_dims(b: Builder, chars: list, names: list[str]) -> list:
    """A gusset plate's thickness and legs from its own feature (its faces and heel are
    in the model): the thickness where the plate is seen edge-on (the end view), both
    legs where its triangle shows true size (the section first). Like gussets share one
    dimension with an nX prefix."""
    feats = {f.id: f for f in b.geo.features if f.kind.value == "gusset"}
    rows = [c for c in chars if c.feature_id in feats and "gusset" in c.description.lower()]
    if not rows:
        return []
    sec = getattr(b, "section_view", None)
    order = sorted(names, key=lambda n: n != sec)
    groups: dict[tuple, list] = {}
    for c in rows:
        m = AXIS_RE.search(c.description)
        what = "thickness" if "thickness" in c.description.lower() else (f"leg_{m.group(1).lower()}" if m else "")
        if what:
            groups.setdefault((what, round(c.nominal, 3)), []).append(c)
    placed = []
    for (what, nom), cs in groups.items():
        prm = feats[cs[0].feature_id].params
        # the two leg axes carry heel_<a> and leg_<a>_end; the third is the thickness axis
        legs = [a for a in "xyz" if prm.get(f"leg_{a}_end") is not None and prm.get(f"heel_{a}") is not None]
        thk = [a for a in "xyz" if a not in legs]
        if len(legs) != 2 or len(thk) != 1 or prm.get("face_lo") is None or prm.get("face_hi") is None \
                or prm.get(f"heel_{thk[0]}") is None:
            continue
        ia, ib, it = ("xyz".index(legs[0]), "xyz".index(legs[1]), "xyz".index(thk[0]))
        heel = np.zeros(3)
        heel[ia], heel[ib] = float(prm[f"heel_{legs[0]}"]), float(prm[f"heel_{legs[1]}"])
        heel[it] = (float(prm["face_lo"]) + float(prm["face_hi"])) / 2
        e = np.eye(3)
        if what == "thickness":
            # across the plate where it is seen edge-on, at the end of the longer leg
            far = max(legs, key=lambda a: abs(float(prm[f"leg_{a}_end"]) - float(prm[f"heel_{a}"])))
            p = heel.copy()
            p["xyz".index(far)] = float(prm[f"leg_{far}_end"])
            p0, p1_ = p.copy(), p.copy()
            p0[it], p1_[it] = float(prm["face_lo"]), float(prm["face_hi"])
            ends = (p0, p1_)
            other = [a for a in legs if a != far][0]
            normal = e["xyz".index(other)]  # looking along the other leg: the plate edge-on
        elif what[-1:] in legs:
            a = what[-1]
            p = heel.copy()
            p["xyz".index(a)] = float(prm[f"leg_{a}_end"])
            ends = (heel.copy(), p)
            normal = e[it]  # the triangle true size: looking through the plate
        else:
            continue
        v = next((b.views[n] for n in order if b.views[n].looks_along(normal)), None)
        if v is None:
            continue
        p1, p2 = v.project(ends[0]), v.project(ends[1])
        dx, dy = abs(p1[0] - p2[0]), abs(p1[1] - p2[1])
        if abs(max(dx, dy) - nom) > TOL or min(dx, dy) > TOL:
            continue
        bb = v.bbox
        if dx > dy:
            orient = "h"
            side = "top" if (p1[1] + p2[1]) / 2 > (bb[1] + bb[3]) / 2 else "bottom"
        else:
            orient = "v"
            side = "left" if (p1[0] + p2[0]) / 2 < (bb[0] + bb[2]) / 2 else "right"
        val = Val(nom, prefix=f"{len(cs)}X " if len(cs) > 1 else "", feature_ids=tuple(c.feature_id for c in cs))
        val.chars.extend(cs)
        b.add(Ann(b.nid("E"), "linear", v.name, [[val]], orient=orient, side=side, p1=p1, p2=p2, rank=1))
        placed += cs
    return placed


def _band(view: View, k: int, at: float, lo: float, hi: float, tol: float = 0.05) -> bool:
    """A straight edge of the view lying across view axis `k` at `at` whose run on the
    other axis overlaps [lo, hi]."""
    want = "v" if k == 0 else "h"
    for kind, c0, a, b2 in _axis_lines(view):
        if kind == want and abs(c0 - at) < tol and a - tol <= hi and b2 + tol >= lo:
            return True
    return False


def _new_row(b: Builder, vname: str, side: str, orient: str, lo: float, hi: float) -> int:
    """How much a linear dimension over [lo, hi] on that side of the view adds to its band:
    one row when a dimension already there overlaps its span, or ordinates stand there."""
    k = 0 if orient == "h" else 1
    n = 0
    for a in b.anns:
        if a.view != vname or a.side != side:
            continue
        if a.kind == "ordinate":
            n += 1
        elif a.kind == "linear" and a.orient == orient:
            a0, a1 = sorted((a.p1[k], a.p2[k]))
            if min(a1, hi) - max(a0, lo) > TOL:
                n += 1
    return n


def lip_dims(b: Builder, chars: list, names: list[str]) -> list:
    """A bend's free leg (a return lip): its length from the outside of the other leg (the
    outer mold line) to the free edge, where the lip is seen face-on or the bend end-on,
    whichever adds no row to a band already standing there. On a tie the face-on view: the
    end-on view's side over the legs is where the width across them goes, later. Like lips
    share one dimension with an nX prefix."""
    feats = {f.id: f for f in b.geo.features if f.kind.value == "bend" and f.axis is not None
             and f.location is not None and f.params.get("flange") is not None}
    groups: dict[float, list] = {}
    for c in chars:
        m = c.measure
        if (m is not None and m.quantity == "size" and m.what == "flange" and len(m.feature_ids) == 1
                and m.feature_ids[0] in feats and c.nominal > 0):
            groups.setdefault(round(c.nominal, 3), []).append(c)
    placed = []
    for nom, cs in groups.items():
        cands = []  # (new rows, end-on, order, view, p1, p2, orient, side)
        for c in cs:
            f = feats[c.feature_ids[0]]
            ro = float(f.params.get("radius") or 0.0) + float(f.params.get("thickness") or 0.0)
            ax = _v3(f.axis)
            for i, vname in enumerate(names):
                v = b.views[vname]
                end_on = v.looks_along(ax)
                d2 = v.project_dir(ax)
                cx, cy = v.project(_v3(f.location))
                bb = v.bbox
                for k in (0, 1):
                    if not end_on and abs(abs(d2[1 - k]) - 1.0) > 1e-3:
                        continue  # face-on: the bend axis runs along the view's other axis
                    ck, co = (cx, cy) if k == 0 else (cy, cx)
                    for sgn in (1.0, -1.0):
                        # the other leg's outer face is the outside radius from the bend centre
                        oml, free = ck - sgn * ro, ck - sgn * ro + sgn * nom
                        if not (_band(v, k, oml, co - ro, co + ro) and _band(v, k, free, co - ro, co + ro)):
                            continue
                        lo_o, hi_o = (bb[1], bb[3]) if k == 0 else (bb[0], bb[2])
                        if end_on:
                            out = 1.0 if co > (lo_o + hi_o) / 2 else -1.0
                            ats = [(co + out * ro, out)]  # the leg's outer face level: the virtual sharp
                        else:
                            ats = [(at, out) for at, out in ((hi_o, 1.0), (lo_o, -1.0))
                                   if _band(v, k, oml, at, at) and _band(v, k, free, at, at)]
                        for at, out in ats:
                            if k == 0:
                                p1, p2, orient, side = (oml, at), (free, at), "h", "top" if out > 0 else "bottom"
                            else:
                                p1, p2, orient, side = (at, oml), (at, free), "v", "right" if out > 0 else "left"
                            rows = _new_row(b, vname, side, orient, min(oml, free), max(oml, free))
                            cands.append((rows, end_on, i, vname, p1, p2, orient, side))
        if not cands:
            continue
        _, _, _, vname, p1, p2, orient, side = min(cands, key=lambda h: h[:3])
        val = Val(nom, prefix=f"{len(cs)}X " if len(cs) > 1 else "", feature_ids=tuple(c.feature_ids[0] for c in cs))
        val.chars.extend(cs)
        b.add(Ann(b.nid("E"), "linear", vname, [[val]], orient=orient, side=side, p1=p1, p2=p2, rank=1))
        placed += cs
    return placed


def plate_dims(b: Builder, chars: list, names: list[str]) -> list:
    """Upright plates of a weldment (a clevis's lugs) from their own features: each plate's
    thickness, the gap between twin plates and the near plate's position from the datum
    face, across the plates where they are cut (the section first), from the plate feet below
    the base, on the row of the gusset legs (no band above the section: the sheet keeps its scale)."""
    feats = {f.id: f for f in b.geo.features if f.kind.value == "plate" and f.axis is not None
             and f.params.get("face_lo") is not None and f.params.get("face_hi") is not None}
    if not feats:
        return []
    sec = getattr(b, "section_view", None)
    order = sorted(names, key=lambda n: n != sec)
    datums = {d.letter: d for d in getattr(b, "plan_datums", []) or []}
    placed = []
    for c in chars:
        m = c.measure
        fids = [x for x in (m.feature_ids if m is not None else []) if x in feats]
        if m is None or not fids:
            continue
        f0 = feats[fids[0]]
        n = _v3(f0.axis)
        k_w = int(np.argmax(np.abs(n)))
        if m.quantity == "size" and m.what == "thickness" and len(fids) == 1:
            if float(f0.params["face_lo"]) >= float(f0.params["face_hi"]):
                continue
            pairs = [(f0, "face_lo"), (f0, "face_hi")]
        elif m.quantity == "size" and m.what == "gap" and len(fids) == 2:
            a, q = sorted((feats[x] for x in fids), key=lambda f: float(f.params["face_lo"]))
            if (float(a.params["face_lo"]) >= float(a.params["face_hi"])
                    or float(q.params["face_lo"]) >= float(q.params["face_hi"])
                    or float(a.params["face_hi"]) >= float(q.params["face_lo"])):
                continue
            pairs = [(a, "face_hi"), (q, "face_lo")]
        elif m.quantity == "location" and m.from_ref in datums and len(fids) == 1:
            d = datums[m.from_ref]
            if d.kind != "plane" or d.origin is None:
                continue
            o = float(_v3(d.origin)[k_w])
            face = min(("face_lo", "face_hi"), key=lambda key: abs(float(f0.params[key]) - o))
            pairs = [(None, o), (f0, face)]
        else:
            continue
        for vname in order:
            v = b.views[vname]
            d2 = v.project_dir(n)
            k = 0 if abs(abs(d2[0]) - 1.0) < 1e-3 else 1 if abs(abs(d2[1]) - 1.0) < 1e-3 else None
            if k is None:
                continue
            j_w = int(np.argmax(np.abs(v.ydir if k == 0 else v.xdir)))  # the view's other axis
            up = float((v.ydir if k == 0 else v.xdir)[j_w])
            pts = []
            for f, key in pairs:
                if f is None:
                    # the datum face: on the outline at that coordinate (below)
                    ref = feats[fids[0]]
                    p = _v3(ref.location).copy() if ref.location is not None else np.zeros(3)
                    p[k_w] = key
                    ext = float(ref.params.get("extent_" + "xyz"[j_w]) or 0.0)
                else:
                    p = _v3(f.location).copy() if f.location is not None else np.zeros(3)
                    p[k_w] = float(f.params[key])
                    ext = float(f.params.get("extent_" + "xyz"[j_w]) or 0.0)
                p[j_w] -= (ext / 2) * (1.0 if up > 0 else -1.0)  # the plate foot, seen in this view
                pts.append(v.project(p))
            if f0.location is None or abs(abs(pts[1][k] - pts[0][k]) - c.nominal) > TOL:
                continue
            if pairs[0][0] is None:
                # the datum end on the part outline at that coordinate
                pts[0] = _extreme_point(v, pts[0][k], "bottom" if k == 0 else "left", "x" if k == 0 else "y")
            val = Val(c.nominal, feature_ids=tuple(fids))
            val.chars.append(c)
            b.add(Ann(b.nid("E"), "linear", vname, [[val]], orient="h" if k == 0 else "v",
                      side="bottom" if k == 0 else "left", p1=pts[0], p2=pts[1],
                      rank=1))  # one chain: the datum one runs on from the near plate's outside face
            placed.append(c)
            break
    return placed


def _ref_far_ordinate(b: Builder, a: Ann, centres: bool = False) -> None:
    """A hole-to-hole engineer dimension locates the second hole from the first: its
    own ordinate from the datum becomes a reference (no double dimensioning)."""
    if a.kind != "linear" or (not centres and (a.r1 <= 0 or a.r2 <= 0)):  # centres: both ends are feature centres
        return
    axis = "x" if a.orient == "h" else "y"
    idx = 0 if axis == "x" else 1
    for o in b.anns:
        if o.kind != "ordinate" or o.view != a.view or o.axis != axis:
            continue
        far = max((a.p1, a.p2), key=lambda p: abs(p[idx] - o.datum))
        if abs(o.p1[idx] - far[idx]) < 1e-3:
            o.ref = True
            if a.orient == "v" and a.side == "left":
                # the vertical ordinates stand on the left: the hole-to-hole dimension goes
                # to the right, so its extension line does not run through the ordinate values
                a.side = "right"


def _holes(b: Builder, vname: str) -> list:
    """Hole centres of a view (not the reference points of slots, steps and lugs)."""
    kinds = {f.id: f.kind for f in b.geo.features}
    return [p for p in b.hole_pts.get(vname, []) if kinds.get(p[3]) in HOLE_KINDS]


def _lin(b: Builder, vname: str, nom: float, orient: str, side: str, p1, p2, r1=0.0, r2=0.0) -> Ann:
    return Ann(b.nid("E"), "linear", vname, [[Val(nom)]], orient=orient, side=side, p1=p1, p2=p2, r1=r1, r2=r2,
               rank=1)


def _view_axes(v: View) -> tuple[str, str]:
    """World axes ('X', 'Z') the view's horizontal and vertical directions run along."""
    return ("XYZ"[int(np.argmax(np.abs(v.xdir)))], "XYZ"[int(np.argmax(np.abs(v.ydir)))])


def _find(b: Builder, nom: float, names: list[str], rules=(1, 2, 3), fids: set | None = None,
          waxis: str | None = None) -> Ann | None:
    """`waxis`: the world axis the characteristic measures along ("Body size X"); only a
    dimension along that axis may carry it."""
    def along_ok(v: View, orient: str) -> bool:
        if not waxis:
            return True
        hx, vy = _view_axes(v)
        return (hx if orient == "h" else vy) == waxis

    if fids:  # the views that show those holes, not hidden, first
        fts = [f for f in b.geo.features if f.id in fids]
        names = sorted(names, key=lambda n: not all(hole_visible(b.views[n], f) for f in fts))
    for vname in names if 1 in rules else ():
        v = b.views[vname]
        bb = v.bbox
        midx, midy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        # the named features' own centres (slots too); otherwise hole centres only
        pts = [p for p in b.hole_pts.get(vname, []) if p[3] in fids] if fids else _holes(b, vname)
        # 1. two hole centres on one line; of like pairs, the one on the view's quieter side
        hits = []
        for i, p in enumerate(pts):
            for q in pts[i + 1:]:
                if abs(abs(p[0] - q[0]) - nom) < TOL and abs(p[1] - q[1]) < TOL and along_ok(v, "h"):
                    hits.append(("h", "bottom" if p[1] < midy else "top", p, q))
                if abs(abs(p[1] - q[1]) - nom) < TOL and abs(p[0] - q[0]) < TOL and along_ok(v, "v"):
                    hits.append(("v", "left" if p[0] < midx else "right", p, q))
        if hits:
            o, side, p, q = min(hits, key=lambda h: _crowd(b, vname, h[1]))
            return _lin(b, vname, nom, o, side, p[:2], q[:2], p[2], q[2])
    for vname in names if 2 in rules else ():
        v = b.views[vname]
        bb = v.bbox
        midx, midy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        pts = _holes(b, vname)
        # 2. a hole centre from an edge
        for p in pts:
            for kind, c0, lo, hi in _axis_lines(v):
                if kind == "h" and abs(abs(p[1] - c0) - nom) < TOL and along_ok(v, "v"):
                    side = "left" if p[0] < midx else "right"
                    return _lin(b, vname, nom, "v", side, (lo if side == "left" else hi, c0), p[:2], 0.0, p[2])
                if kind == "v" and abs(abs(p[0] - c0) - nom) < TOL and along_ok(v, "h"):
                    side = "bottom" if p[1] < midy else "top"
                    return _lin(b, vname, nom, "h", side, (c0, lo if side == "bottom" else hi), p[:2], 0.0, p[2])
    # 3. two parallel edges (indexed by kind and sorted coordinate for O(N log N) queries)
    for hidden in (False, True) if 3 in rules else ():
        for vname in names:
            v = b.views[vname]
            bb = v.bbox
            vis = _axis_lines(v)
            other = _axis_lines(v, hidden=True) if hidden else vis
            other_by_kind: dict[str, tuple[list[tuple[str, float, float, float]], list[float]]] = {}
            for kind in ("h", "v"):
                items = sorted((ln for ln in other if ln[0] == kind), key=lambda ln: ln[1])
                other_by_kind[kind] = (items, [ln[1] for ln in items])
            ok_orient = {
                "h": along_ok(v, "v"),
                "v": along_ok(v, "h"),
            }
            best = None
            for k1 in vis:
                kind = k1[0]
                if not ok_orient.get(kind):
                    continue
                items, coords = other_by_kind[kind]
                if not items:
                    continue
                c1 = k1[1]
                for target in (c1 + nom, c1 - nom):
                    lo_idx = bisect_left(coords, target - TOL)
                    hi_idx = bisect_right(coords, target + TOL)
                    for idx in range(lo_idx, hi_idx):
                        k2 = items[idx]
                        if k1 is k2:
                            continue
                        ov = min(k1[3], k2[3]) - max(k1[2], k2[2])
                        if ov < -1e-6:
                            continue
                        # prefer long, overlapping edges near the outline
                        score = ov + (k1[3] - k1[2]) + (k2[3] - k2[2])
                        if best is None or score > best[0]:
                            best = (score, k1, k2)
            if best is None:
                continue
            _, k1, k2 = best
            if k1[0] == "h":  # vertical dimension between two horizontal edges
                side = "right" if (k1[3] + k2[3]) / 2 > (bb[0] + bb[2]) / 2 else "left"
                x = min(k1[3], k2[3]) if side == "right" else max(k1[2], k2[2])
                return _lin(b, vname, nom, "v", side, (x, k1[1]), (x, k2[1]))
            side = "top" if (k1[3] + k2[3]) / 2 > (bb[1] + bb[3]) / 2 else "bottom"
            y = min(k1[3], k2[3]) if side == "top" else max(k1[2], k2[2])
            return _lin(b, vname, nom, "h", side, (k1[1], y), (k2[1], y))
    return None
