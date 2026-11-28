"""Dimensions for engineer characteristics that no recognized feature carries: a
bore centre distance, a hole pattern spacing, a wall height, a floor thickness.

They are found in the views as two hole centres on one line, a hole centre and an
edge, or two parallel edges that far apart (visible edges first, then a visible
edge to a hidden one).
"""

from __future__ import annotations

import numpy as np

from .annotate import AXIS_RE, DIA, HOLE_KINDS, Ann, Builder, Val, hole_visible, is_note_characteristic, is_weld
from .views import View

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


def engineer_dims(b: Builder, chars: list, names: list[str]) -> list:
    """Adds a dimension for each characteristic it can place; returns those."""
    placed = []
    for c in chars:
        d0 = c.description.lower()
        # a plan centre distance names its two holes: dimension between those
        between = len(c.feature_ids) == 2 and ("centre distance" in d0 or "center distance" in d0)
        if (c.feature_id is not None and not between) or c.unit != "mm" or c.nominal <= 0                 or is_note_characteristic(c) or is_weld(c):
            continue
        if "pitch" in d0 or any(w in d0 for w in ("gusset", " fin ", "fin ")):
            continue  # a pitch is the pattern's own value; never an edge pair that happens to match
        rules = (1,) if any(w in d0 for w in ("pattern", "spacing", "centre distance", "center distance",
                                               "pcd", "bolt circle")) else (1, 2, 3)
        am = AXIS_RE.search(c.description)
        order = list(names)
        if "body size" in d0 or "between body faces" in d0:
            # a plate thickness is read where the plates are cut: the section first
            sec = getattr(b, "section_view", None)
            order = sorted(order, key=lambda n: n != sec)
        a = _find(b, c.nominal, order, rules, set(c.feature_ids) if between else None,
                  waxis=am.group(1) if am else None)
        if a is None:
            continue
        d = c.description.lower()
        if any(w in d for w in ("dia", "bore", "journal", "spigot")) and "distance" not in d:
            a.values()[0].prefix = DIA  # a bore seen side-on: its silhouette edges are a diameter
        a.values()[0].chars.append(c)
        b.add(a)
        placed.append(c)
        _ref_far_ordinate(b, a)
    return placed


def _ref_far_ordinate(b: Builder, a: Ann) -> None:
    """A hole-to-hole engineer dimension locates the second hole from the first: its
    own ordinate from the datum becomes a reference (no double dimensioning)."""
    if a.kind != "linear" or a.r1 <= 0 or a.r2 <= 0:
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
        pts = _holes(b, vname)
        if fids:
            pts = [p for p in pts if p[3] in fids]
        # 1. two hole centres on one line
        for i, p in enumerate(pts):
            for q in pts[i + 1:]:
                if abs(abs(p[0] - q[0]) - nom) < TOL and abs(p[1] - q[1]) < TOL and along_ok(v, "h"):
                    return _lin(b, vname, nom, "h", "bottom" if p[1] < midy else "top", p[:2], q[:2], p[2], q[2])
                if abs(abs(p[1] - q[1]) - nom) < TOL and abs(p[0] - q[0]) < TOL and along_ok(v, "v"):
                    return _lin(b, vname, nom, "v", "left" if p[0] < midx else "right", p[:2], q[:2], p[2], q[2])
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
    # 3. two parallel edges
    for hidden in (False, True) if 3 in rules else ():
        for vname in names:
            v = b.views[vname]
            bb = v.bbox
            vis = _axis_lines(v)
            other = _axis_lines(v, hidden=True) if hidden else vis
            best = None
            for k1 in vis:
                for k2 in other:
                    if k1 is k2 or k1[0] != k2[0] or abs(abs(k1[1] - k2[1]) - nom) > TOL:
                        continue
                    if not along_ok(v, "v" if k1[0] == "h" else "h"):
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
