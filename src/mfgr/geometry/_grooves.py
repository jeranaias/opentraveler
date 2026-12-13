"""Recognizers for grooves and keyways, reported with the existing feature kinds so
the model contract does not change:

- face groove (O-ring groove in a flat face): ``slot`` with ``groove=1`` and
  ``inner_diameter``, ``outer_diameter``, ``width`` (radial), ``depth``,
  ``mean_circumference``;
- keyed bore (a bore interrupted by a keyway): the bore as ``through_hole`` /
  ``blind_hole`` plus a ``slot`` with ``keyway=1, internal=1``, ``width``,
  ``depth`` (t2, from the bore wall to the keyway floor), ``length`` and
  ``bore_diameter``;
- shaft keyseat (an end-milled or open keyway on a turned diameter): ``slot`` with
  ``keyway=1``, ``width``, ``length``, ``depth`` (t1, from the top of the
  diameter to the floor) and ``shaft_diameter``;
- full-radius slot (fin gaps, slots milled with a ball or full-radius cutter):
  ``slot`` with ``full_radius=1``, ``width`` (= 2 R), ``depth``, ``length``.
"""

from __future__ import annotations

import math

import numpy as np

from mfgr.model import FeatureKind

from ._features import TWO_PI, Ctx, RawFeature, _r
from ._occ import LIN_TOL, parallel, perpendicular, unit


def _circle_edges(ctx: Ctx, F) -> list:
    return [ctx.edges[k] for k in F.edges if ctx.edges[k].kind == "circle" and ctx.edges[k].circle_axis is not None]


def find_face_grooves(ctx: Ctx) -> None:
    """An annular floor between two coaxial cylinders (inner convex, outer concave)
    that both rise from the floor toward the face it is cut into."""
    for F in ctx.recs:
        if F.idx in ctx.used or F.stype != "plane":
            continue
        circ = _circle_edges(ctx, F)
        if not circ or len(circ) != len([k for k in F.edges if ctx.edges[k].kind != "degenerate"]):
            continue
        a = circ[0]
        if not all(e.circle_axis.same(a.circle_axis) for e in circ) or not parallel(a.circle_axis.dv, F.normal, 1e-3):
            continue
        radii = sorted({round(e.circle_radius, 4) for e in circ})
        if len(radii) != 2:
            continue
        r1, r2 = radii
        if r2 - r1 <= LIN_TOL:
            continue
        inner = outer = None
        for j in ctx.nb[F.idx]:
            W = ctx.recs[j]
            if W.stype != "cylinder" or W.axis is None or not W.axis.same(a.circle_axis):
                continue
            if float(np.dot(W.centroid - F.point, F.normal)) <= LIN_TOL:
                continue  # the wall must stand above the floor
            if abs(W.radius - r1) < LIN_TOL and not W.concave:
                inner = W
            elif abs(W.radius - r2) < LIN_TOL and W.concave:
                outer = W
        if inner is None or outer is None:
            continue
        depth = min(W.t_range[1] - W.t_range[0] for W in (inner, outer))
        line = a.circle_axis
        params = {"groove": 1.0, "inner_diameter": _r(2 * r1), "outer_diameter": _r(2 * r2), "width": _r(r2 - r1),
                  "mean_circumference": _r(math.pi * (r1 + r2)), "depth": _r(depth)}
        loc = line.at(line.t(F.point))
        ctx.add(RawFeature(FeatureKind.slot, sorted({F.idx, inner.idx, outer.idx}), params, F.normal.copy(), loc))


def _keyway_walls(ctx: Ctx, faces: set[int], line):
    """Two opposed planes parallel to the axis and a floor plane facing the axis,
    reached from the given faces."""
    planes = []
    for i in faces:
        for j in ctx.nb[i]:
            if j in ctx.used or j in faces:
                continue
            P = ctx.recs[j]
            if P.stype == "plane" and perpendicular(P.normal, line.dv, 1e-3) and P not in planes:
                planes.append(P)
    for A in planes:
        for B in planes:
            if B.idx <= A.idx or float(np.dot(A.normal, B.normal)) > -1 + 1e-6:
                continue
            gap = abs(float(np.dot(B.point - A.point, A.normal)))
            # floor: a plane next to both walls, normal perpendicular to them
            for k in ctx.nb[A.idx] & ctx.nb[B.idx]:
                Fl = ctx.recs[k]
                if k in ctx.used or Fl.stype != "plane" or not perpendicular(Fl.normal, A.normal, 1e-3):
                    continue
                if not perpendicular(Fl.normal, line.dv, 1e-3):
                    continue
                return A, B, Fl, gap
    return None


def _solid_extent_along(ctx: Ctx, dv: np.ndarray) -> float:
    """Solid bounding extent projected onto unit direction ``dv``."""
    d = unit(dv)
    pts = [p for r in ctx.recs for p in r.vertices]
    if not pts:
        bmin, bmax = ctx.bb_min, ctx.bb_max
        pts = [
            np.array([x, y, z])
            for x in (bmin[0], bmax[0])
            for y in (bmin[1], bmax[1])
            for z in (bmin[2], bmax[2])
        ]
    proj = [float(np.dot(p, d)) for p in pts]
    return max(proj) - min(proj)


def _keyed_bore_is_through(ctx: Ctx, run: list, line, t0: float, t1: float) -> bool:
    """Classify a keyed bore using end closures and local span along the bore axis."""
    from ._features import _closure

    L = t1 - t0
    run_ids = {f.idx for f in run}
    cand: set[int] = set()
    for fid in run_ids:
        cand |= ctx.nb[fid]
    cand -= run_ids
    cand -= ctx.used
    if _closure(ctx, line, t0, -1.0, cand) is not None or _closure(ctx, line, t1, +1.0, cand) is not None:
        return False

    # Include adjacent chamfer/fillet faces so end chamfers bridge to external end caps.
    end_cand = set(cand)
    for j in cand:
        rj = ctx.recs[j]
        if rj.stype in ("cone", "torus"):
            end_cand |= ctx.nb[j]
    end_cand -= run_ids
    end_cand -= ctx.used

    lo_caps = [
        line.t(ctx.recs[j].point)
        for j in end_cand
        if ctx.recs[j].stype == "plane" and ctx.recs[j].normal is not None
        and float(np.dot(ctx.recs[j].normal, line.dv)) < -0.99
        and line.t(ctx.recs[j].point) <= t0 + 0.1 * L
    ]
    hi_caps = [
        line.t(ctx.recs[j].point)
        for j in end_cand
        if ctx.recs[j].stype == "plane" and ctx.recs[j].normal is not None
        and float(np.dot(ctx.recs[j].normal, line.dv)) > 0.99
        and line.t(ctx.recs[j].point) >= t1 - 0.1 * L
    ]
    if lo_caps and hi_caps:
        local_ext = max(hi_caps) - min(lo_caps)
        if local_ext > LIN_TOL:
            return L >= 0.9 * local_ext

    ext = _solid_extent_along(ctx, line.dv)
    return ext > LIN_TOL and L >= 0.9 * ext


def _coaxial_convex_cylinders(ctx: Ctx, line) -> tuple[list[float], list[tuple[float, float, float]]]:
    """Return sorted ``(t0s, [(t0, t1, radius), ...])`` for convex cylinders coaxial with ``line``."""
    items = sorted(
        (G.t_range[0], G.t_range[1], G.radius)
        for G in ctx.recs
        if G.stype == "cylinder" and not G.concave and G.axis is not None and G.axis.same(line)
    )
    return [x[0] for x in items], items


def _covering_radii(
    cyl_index: tuple[list[float], list[tuple[float, float, float]]],
    min_r: float,
    t_lo: float,
    t_hi: float,
) -> list[float]:
    from bisect import bisect_right

    t0s, items = cyl_index
    hi_idx = bisect_right(t0s, t_lo + 0.5)
    return [r for _, t1, r in items[:hi_idx] if r > min_r and t_hi <= t1 + 0.5]


def find_keyed_bores(ctx: Ctx) -> None:
    """A concave cylinder run that is not a full circle because a keyway cuts it."""
    from ._features import _group_coaxial, _t_span

    cyl = [
        r for r in ctx.recs
        if r.stype == "cylinder" and r.concave and r.axis is not None and r.idx not in ctx.used
    ]
    for run in _group_coaxial(cyl):
        line = run[0].axis
        r = run[0].radius
        if line is None or r <= LIN_TOL:
            continue
        t0, t1 = _t_span(run)
        L = t1 - t0
        if L <= LIN_TOL:
            continue
        denom = TWO_PI * r * L
        if denom <= LIN_TOL:
            continue
        frac = sum(f.area for f in run) / denom
        if not (0.55 <= frac < 0.98):
            continue
        kw = _keyway_walls(ctx, {f.idx for f in run}, line)
        if kw is None:
            continue
        A, B, Fl, gap = kw
        # floor facing the axis: its normal points back toward the axis line
        rad = line.radial(Fl.point)
        dist = float(np.linalg.norm(rad))
        if dist <= r or float(np.dot(Fl.normal, rad)) >= 0:
            continue
        through = _keyed_bore_is_through(ctx, run, line, t0, t1)
        bore = {"diameter": _r(2 * r), "depth": _r(L), "keyed": 1.0}
        if through:
            bore["through"] = 1.0
        kind = FeatureKind.through_hole if through else FeatureKind.blind_hole
        ctx.add(RawFeature(kind, sorted(f.idx for f in run), bore, line.dv.copy(), line.at(t1)))
        ts = [line.t(p) for P in (A, B, Fl) for p in P.vertices] or [t0, t1]
        key = {"keyway": 1.0, "internal": 1.0, "width": _r(gap), "depth": _r(dist - r),
               "length": _r(max(ts) - min(ts)), "bore_diameter": _r(2 * r)}
        ctx.add(RawFeature(FeatureKind.slot, sorted({A.idx, B.idx, Fl.idx}), key, unit(rad), Fl.centroid.copy()))


def find_shaft_keyseats(ctx: Ctx, line) -> None:
    """Keyseats on a turned part: a floor plane parallel to the axis with two opposed
    walls (and, end-milled, two half-cylinder ends)."""
    cyl_index = _coaxial_convex_cylinders(ctx, line)
    for Fl in ctx.recs:
        if Fl.idx in ctx.used or Fl.stype != "plane" or not perpendicular(Fl.normal, line.dv, 1e-3):
            continue
        rad = line.radial(Fl.point)
        if float(np.dot(Fl.normal, rad)) <= 0:
            continue  # the floor must face away from the axis
        walls = [ctx.recs[j] for j in ctx.nb[Fl.idx] if j not in ctx.used]
        planes = [W for W in walls if W.stype == "plane" and perpendicular(W.normal, Fl.normal, 1e-3)
                  and perpendicular(W.normal, line.dv, 1e-3)]
        pair = None
        for A in planes:
            for B in planes:
                if B.idx > A.idx and float(np.dot(A.normal, B.normal)) < -1 + 1e-6:
                    pair = (A, B)
        if pair is None:
            continue
        A, B = pair
        gap = abs(float(np.dot(B.point - A.point, A.normal)))
        ends = [
            W for W in walls
            if W.stype == "cylinder" and W.concave and W.axis is not None
            and abs(W.radius - gap / 2) < LIN_TOL and parallel(W.axis.dv, Fl.normal, 1e-3)
        ]
        # walls must stand above the floor
        if any(float(np.dot(W.centroid - Fl.point, Fl.normal)) <= LIN_TOL for W in (A, B)):
            continue
        ts = [line.t(p) for P in (Fl, A, B, *ends) for p in P.vertices]
        if not ts:
            continue
        # shaft diameter at the keyseat: the turned diameter covering its length
        dist = float(np.linalg.norm(rad))
        covering = _covering_radii(cyl_index, dist, min(ts), max(ts))
        shaft_r = min(covering) if covering else max(float(np.linalg.norm(line.radial(p)))
                                                     for P in (A, B) for p in P.vertices)
        params = {"keyway": 1.0, "width": _r(gap), "length": _r(max(ts) - min(ts)),
                  "depth": _r(shaft_r - dist), "shaft_diameter": _r(2 * shaft_r)}
        ids = sorted({Fl.idx, A.idx, B.idx, *(W.idx for W in ends)})
        loc = line.at(0.5 * (min(ts) + max(ts)))  # on the axis: located along the shaft only
        ctx.add(RawFeature(FeatureKind.slot, ids, params, Fl.normal.copy(), loc))


def find_full_radius_slots(ctx: Ctx) -> None:
    """Two opposed parallel walls joined by a concave half-cylinder of radius gap/2."""
    for C in ctx.recs:
        if C.idx in ctx.used or C.stype != "cylinder" or not C.concave or C.axis is None:
            continue
        if abs(C.u_span - math.pi) > 0.02:
            continue
        r = C.radius
        walls = [ctx.recs[j] for j in ctx.nb[C.idx]
                 if j not in ctx.used and ctx.recs[j].stype == "plane" and perpendicular(ctx.recs[j].normal, C.axis.dv, 1e-3)]
        pair = None
        for A in walls:
            for B in walls:
                if B.idx > A.idx and float(np.dot(A.normal, B.normal)) < -1 + 1e-6:
                    gap = abs(float(np.dot(B.point - A.point, A.normal)))
                    if abs(gap - 2 * r) < LIN_TOL:
                        pair = (A, B)
        if pair is None:
            continue
        A, B = pair
        if any(j != C.idx and ctx.recs[j].stype == "cylinder" and ctx.recs[j].concave
               and abs(ctx.recs[j].radius - r) < LIN_TOL and abs(ctx.recs[j].u_span - math.pi) <= 0.02
               and ctx.recs[j].axis is not None and parallel(ctx.recs[j].axis.dv, C.axis.dv, 1e-3)
               for j in set(ctx.nb[A.idx]) & set(ctx.nb[B.idx])):
            continue  # a round end at both ends: a closed (obround) slot, sized by the slot finder
        opening = unit(np.cross(A.normal, C.axis.dv))
        if float(np.dot(A.centroid - C.centroid, opening)) < 0:
            opening = -opening
        ax_pt = C.axis.at(C.axis.t(C.centroid))
        wall_h = max((float(np.dot(p - ax_pt, opening)) for W in (A, B) for p in W.vertices), default=0.0)
        params = {"full_radius": 1.0, "width": _r(2 * r), "depth": _r(wall_h + r),
                  "length": _r(C.t_range[1] - C.t_range[0])}
        loc = ax_pt + opening * wall_h
        ctx.add(RawFeature(FeatureKind.slot, sorted({C.idx, A.idx, B.idx}), params, opening, loc))


def find_shaft_flats(ctx: Ctx, line) -> None:
    """Wrench flats on a turned part: two planes parallel to the axis, facing away
    from it on opposite sides at the same distance, inside a turned diameter.
    Reported as ``step`` with ``flat=1``, ``across_flats``, ``length``, ``count``."""
    cyl_index = _coaxial_convex_cylinders(ctx, line)
    cands = []
    for Fl in ctx.recs:
        if Fl.idx in ctx.used or Fl.stype != "plane" or not perpendicular(Fl.normal, line.dv, 1e-3):
            continue
        rad = line.radial(Fl.point)
        dist = float(np.linalg.norm(rad))
        if dist < LIN_TOL or float(np.dot(Fl.normal, rad)) <= 0:
            continue
        ts = [line.t(p) for p in Fl.vertices]
        if not ts:
            continue
        cands.append((Fl, dist, min(ts), max(ts)))
    used: set[int] = set()
    for i, (A, da, a0, a1) in enumerate(cands):
        if A.idx in used:
            continue
        for B, db, b0, b1 in cands[i + 1:]:
            if B.idx in used or abs(da - db) > LIN_TOL or float(np.dot(A.normal, B.normal)) > -1 + 1e-6:
                continue
            if abs(a0 - b0) > LIN_TOL or abs(a1 - b1) > LIN_TOL:
                continue
            covering = _covering_radii(cyl_index, da, a0, a1)
            if not covering:
                continue
            ids = [A.idx, B.idx]
            # the shoulders the cutter leaves at the flat ends belong to the flats
            for j in set(ctx.nb[A.idx]) | set(ctx.nb[B.idx]):
                R = ctx.recs[j]
                if j not in ctx.used and j not in used and R.stype == "plane" and parallel(R.normal, line.dv, 1e-3):
                    ids.append(j)
            params = {"flat": 1.0, "across_flats": _r(2 * da), "length": _r(a1 - a0), "count": 2.0,
                      "shaft_diameter": _r(2 * min(covering))}
            used.update(ids)
            ctx.add(RawFeature(FeatureKind.step, sorted(set(ids)), params, A.normal.copy(),
                               line.at(0.5 * (a0 + a1))))
            break
