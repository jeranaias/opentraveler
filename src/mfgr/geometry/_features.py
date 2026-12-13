"""Rule-based feature recognition on the face records built in `_occ`.

Each recognizer claims the faces it uses (``ctx.used``) so later passes do not
re-interpret them. Order: holes -> (rotational: turned diameters | sheet: bends |
prismatic: pockets/slots/steps) -> chamfers -> fillets -> outer profile -> planar faces.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
import logging
import math

import numpy as np

from mfgr.model import FeatureKind

from ._occ import (
    LIN_TOL,
    AxisLine,
    EdgeRec,
    FaceRec,
    angle_between,
    classify_point,
    interior_points,
    neighbors,
    outer_wire_area,
    parallel,
    perpendicular,
    ray_backing_plane,
    unit,
)
from ._step import OCC_ERRORS

log = logging.getLogger(__name__)

TWO_PI = 2.0 * math.pi
K_FACTOR = 0.44  # neutral-axis factor for flat-pattern estimates

# ISO 2306 metric coarse tap drills -> nominal thread size (flag only, never asserted as a thread)
TAP_DRILLS = {2.5: 3, 3.3: 4, 4.2: 5, 5.0: 6, 6.8: 8, 8.5: 10, 10.2: 12, 12.0: 14, 14.0: 16, 17.5: 20}
_SHEET_OPPOSE_COS_TOL = 1.5e-4  # ~1.0 deg anti-parallel plane gate aligned with 0.01 normal bucketing


def _tag_tap_drill(params: dict[str, float], dia: float, table: dict[float, int] | None = None) -> None:
    """Attach tap_drill_for_M when diameter matches a metric coarse tap drill within 0.05 mm."""
    d_round = round(float(dia), 2)
    for drill, m_size in (TAP_DRILLS if table is None else table).items():
        if abs(d_round - drill) < 0.051:
            params["tap_drill_for_M"] = float(m_size)
            return


@dataclass
class RawFeature:
    kind: FeatureKind
    face_ids: list[int]
    params: dict[str, float] = field(default_factory=dict)
    axis: np.ndarray | None = None
    location: np.ndarray | None = None


@dataclass
class SheetInfo:
    thickness: float
    paired_fraction: float
    pairs: list[tuple[int, int]]
    bends: list[tuple[int, int]]  # (inner concave cylinder, outer convex cylinder)


@dataclass
class Ctx:
    shape: object
    recs: list[FaceRec]
    edges: dict[int, EdgeRec]
    bb_min: np.ndarray
    bb_max: np.ndarray
    used: set[int] = field(default_factory=set)
    feats: list[RawFeature] = field(default_factory=list)
    nb: dict[int, set[int]] = field(default_factory=dict)
    weld_faces: set[int] = field(default_factory=set)  # fillet weld bead faces (find_welds)
    l_inner_faces: set[int] = field(default_factory=set)  # open 90-deg L-bracket inner corner faces
    obb_normal: np.ndarray | None = None  # dominant cap-plane normal when solid is tilted / prismatic
    prismatic_polygonal: bool = False  # True when constant-thickness 2.5D extrusion with polygonalized contour
    _intersector: object = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.nb = {r.idx: neighbors(r, self.edges) for r in self.recs}

    def ray_blocked(self, origin: np.ndarray, direction: np.ndarray, start: float = 1e-2) -> bool:
        """Cached ray intersection against ctx.shape (loads shape once per analysis)."""
        if self._intersector is None:
            from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector

            inter = IntCurvesFace_ShapeIntersector()
            inter.Load(self.shape, 1e-6)
            self._intersector = inter
        from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

        d = unit(direction)
        if float(np.linalg.norm(d)) < 0.5:
            return False
        self._intersector.Perform(gp_Lin(gp_Pnt(*map(float, origin)), gp_Dir(*map(float, d))), start, 1e9)
        return self._intersector.NbPnt() > 0

    @property
    def size(self) -> np.ndarray:
        return self.bb_max - self.bb_min

    @property
    def max_dim(self) -> float:
        return float(max(self.size))

    @property
    def mid_dim(self) -> float:
        return float(sorted(self.size)[1])

    @property
    def primary_axis(self) -> np.ndarray:
        """Direction of the smallest bbox extent (plate thickness / setup direction)."""
        k = int(np.argmin(self.size))
        a = np.zeros(3)
        a[k] = 1.0
        return a

    def add(self, f: RawFeature, *, claim: bool = True) -> None:
        self.feats.append(f)
        if claim:
            self.used.update(f.face_ids)


# ---------------------------------------------------------------- helpers

def _full_cylinder(faces: list[FaceRec]) -> bool:
    r = faces[0].radius
    t0 = min(f.t_range[0] for f in faces)
    t1 = max(f.t_range[1] for f in faces)
    length = t1 - t0
    if length <= LIN_TOL:
        return False
    return sum(f.area for f in faces) >= 0.98 * TWO_PI * r * length


def _group_coaxial(faces: list[FaceRec]) -> list[list[FaceRec]]:
    """Group by (axis line, radius), then split into contiguous axial runs."""
    groups: list[list[FaceRec]] = []
    for f in faces:
        for g in groups:
            if g[0].axis.same(f.axis) and abs(g[0].radius - f.radius) < LIN_TOL:
                g.append(f)
                break
        else:
            groups.append([f])
    runs: list[list[FaceRec]] = []
    for g in groups:
        g.sort(key=lambda r: (r.t_range[0], r.idx))
        cur = [g[0]]
        hi = g[0].t_range[1]
        for f in g[1:]:
            if f.t_range[0] <= hi + LIN_TOL:
                cur.append(f)
                hi = max(hi, f.t_range[1])
            else:
                runs.append(cur)
                cur, hi = [f], f.t_range[1]
        runs.append(cur)
    return runs


def _t_span(faces: list[FaceRec]) -> tuple[float, float]:
    return min(f.t_range[0] for f in faces), max(f.t_range[1] for f in faces)


def _plane_all_circles_on(rec: FaceRec, line: AxisLine, edges: dict[int, EdgeRec]) -> bool:
    for k in rec.edges:
        e = edges[k]
        if e.kind == "degenerate":
            continue
        if e.kind != "circle" or e.circle_axis is None or not e.circle_axis.same(line):
            return False
    return True


def _plane_mostly_on(rec: FaceRec, line: AxisLine, edges: dict[int, EdgeRec]) -> bool:
    """The face's outer boundary is circles on the axis, holes inside it allowed (a
    flange face with bolt holes, an end face cut by a keyway)."""
    if _plane_all_circles_on(rec, line, edges):
        return True
    on = sum(edges[k].length for k in rec.outer_edges
             if edges[k].kind == "circle" and edges[k].circle_axis is not None and edges[k].circle_axis.same(line))
    tot = sum(edges[k].length for k in rec.outer_edges if edges[k].kind != "degenerate")
    return tot > 0 and on >= 0.85 * tot


def _r(v) -> float:
    return round(float(v), 6)


# ---------------------------------------------------------------- holes

@dataclass
class _Seg:
    line: AxisLine
    radius: float
    t0: float
    t1: float
    faces: list[FaceRec]


def find_holes(ctx: Ctx) -> None:
    cyl = [r for r in ctx.recs if r.stype == "cylinder" and r.concave and r.idx not in ctx.used]
    segs = [
        _Seg(run[0].axis, run[0].radius, *_t_span(run), run)
        for run in _group_coaxial(cyl)
        if _full_cylinder(run)
    ]
    # stacks: coaxial segments touching end to end (counterbores, stepped holes)
    by_line: list[list[_Seg]] = []
    for s in segs:
        for g in by_line:
            if g[0].line.same(s.line):
                g.append(s)
                break
        else:
            by_line.append([s])
    stacks: list[list[_Seg]] = []
    for g in by_line:
        g.sort(key=lambda s: s.t0)
        cur = [g[0]]
        for s in g[1:]:
            if abs(s.t0 - cur[-1].t1) < LIN_TOL:
                cur.append(s)
            else:
                stacks.append(cur)
                cur = [s]
        stacks.append(cur)
    for st in stacks:
        _emit_hole(ctx, st)


SPLIT_MIN_SPAN = 1.5 * math.pi  # a bore cut by a clamp slit still wraps most of the way round


def find_split_bores(ctx: Ctx) -> None:
    """Clamp bores split by a slit: coaxial concave cylinders of one radius that wrap at
    least SPLIT_MIN_SPAN but not the full turn. A through hole with `split` = 1 and the
    gap angle, so a fit requirement on the bore (16 H8) and datum selection can use it."""
    cyl = [r for r in ctx.recs if r.stype == "cylinder" and r.concave and r.idx not in ctx.used
           and r.axis is not None]
    for run in _group_coaxial(cyl):
        if _full_cylinder(run):
            continue
        span = sum(r.u_span for r in run)
        if span < SPLIT_MIN_SPAN or span >= TWO_PI - 1e-6:
            continue
        r0 = run[0]
        if any(abs(r.radius - r0.radius) > LIN_TOL for r in run):
            continue
        t0, t1 = _t_span(run)
        params = {"diameter": _r(2 * r0.radius), "depth": _r(t1 - t0), "split": 1.0,
                  "split_gap_deg": _r(math.degrees(TWO_PI - span))}
        ctx.add(RawFeature(FeatureKind.through_hole, sorted(r.idx for r in run), params, r0.axis.dv.copy(),
                           r0.axis.at(0.5 * (t0 + t1))))


def _closure(ctx: Ctx, line: AxisLine, t_end: float, outward: float, cand: set[int]):
    """Face closing the stack at t_end (blind floor or drill point), or None if open."""
    q = line.at(t_end)
    for j in sorted(cand):
        c = ctx.recs[j]
        if c.stype == "plane" and parallel(c.normal, line.dv) and abs(line.t(c.point) - t_end) < LIN_TOL:
            if classify_point(c.face, q) == "in":
                return c
        if c.stype == "cone" and c.axis is not None and c.axis.same(line) and c.r_range[0] < 1e-3:
            t0, t1 = c.t_range
            if outward > 0 and abs(t0 - t_end) < LIN_TOL and t1 > t_end:
                return c
            if outward < 0 and abs(t1 - t_end) < LIN_TOL and t0 < t_end:
                return c
    return None


def _emit_hole(ctx: Ctx, st: list[_Seg]) -> None:
    line = st[0].line
    seg_faces = {f.idx for s in st for f in s.faces}
    cand: set[int] = set()
    for i in seg_faces:
        cand |= ctx.nb[i]
    cand -= seg_faces
    cand -= ctx.used
    t0, t1 = st[0].t0, st[-1].t1
    close0 = _closure(ctx, line, t0, -1.0, cand)
    close1 = _closure(ctx, line, t1, +1.0, cand)
    if close0 is not None and close1 is not None:
        return  # enclosed void, not a machinable hole
    through = close0 is None and close1 is None
    if through:
        # open toward the counterbore side; a plain through hole points along +axis
        open_hi = len(st) == 1 or st[-1].radius > st[0].radius
    else:
        open_hi = close1 is None
    ordered = list(reversed(st)) if open_hi else list(st)  # from the opening inward
    t_open = t1 if open_hi else t0
    axis = line.dv if open_hi else -line.dv
    face_ids = sorted(seg_faces)
    # counterbore floors (annular planes at internal junctions)
    for a, b in zip(st, st[1:]):
        tj = a.t1
        for j in sorted(cand):
            c = ctx.recs[j]
            if (
                c.stype == "plane"
                and parallel(c.normal, line.dv)
                and abs(line.t(c.point) - tj) < LIN_TOL
                and _plane_all_circles_on(c, line, ctx.edges)
            ):
                face_ids.append(j)
    closer = close0 if close0 is not None else close1
    params: dict[str, float] = {}
    radii = [s.radius for s in ordered]
    decreasing = all(radii[k] > radii[k + 1] + LIN_TOL for k in range(len(radii) - 1))
    if len(ordered) == 1 or not decreasing:
        kind = FeatureKind.through_hole if through else FeatureKind.blind_hole
        rmin = min(radii)
        params["diameter"] = _r(2 * rmin)
        params["depth"] = _r(t1 - t0)
        if len(ordered) > 1:
            params["stepped"] = 1.0
        _tag_tap_drill(params, 2 * rmin)
    else:
        kind = FeatureKind.counterbore
        params["cbore_diameter"] = _r(2 * ordered[0].radius)
        params["cbore_depth"] = _r(ordered[0].t1 - ordered[0].t0)
        params["diameter"] = _r(2 * ordered[-1].radius)
        params["depth"] = _r(sum(s.t1 - s.t0 for s in ordered[1:]))
        params["through"] = 1.0 if through else 0.0
        for k, s in enumerate(ordered[1:-1], start=2):
            params[f"step{k}_diameter"] = _r(2 * s.radius)
            params[f"step{k}_depth"] = _r(s.t1 - s.t0)
    if closer is not None:
        face_ids.append(closer.idx)
        if closer.stype == "cone":
            params["point_angle"] = _r(math.degrees(2 * closer.semi_angle))
    ctx.add(RawFeature(kind, sorted(set(face_ids)), params, axis, line.at(t_open)))


# ---------------------------------------------------------------- prismatic depressions

def _is_wall(ctx: Ctx, F: FaceRec, W: FaceRec) -> bool:
    if W.stype == "plane" and perpendicular(W.normal, F.normal, 1e-3):
        return True
    return W.stype == "cylinder" and parallel(W.axis.dv, F.normal, 1e-3)


def _is_floor_blend(F: FaceRec, W: FaceRec) -> bool:
    """A concave fillet between the floor and a wall: a partial cylinder lying on the
    floor (axis in the floor plane) or a torus at a corner (axis along the floor normal)."""
    if not W.concave or W.axis is None:
        return False
    if W.stype == "cylinder":
        return perpendicular(W.axis.dv, F.normal, 1e-3) and not _full_cylinder([W])
    return W.stype == "torus" and parallel(W.axis.dv, F.normal, 1e-3)


def _above(ctx: Ctx, F: FaceRec, j: int) -> bool:
    return float(np.dot(ctx.recs[j].centroid - F.point, F.normal)) > LIN_TOL


def _wall_faces_floor(F: FaceRec, W: FaceRec) -> bool:
    """True when planar wall W faces into floor F (concave join), never away from it
    (e.g. top/bottom plate faces meeting a convex outer-contour polygon facet)."""
    if W.stype != "plane":
        return True
    pts = F.vertices or [F.point]
    return any(float(np.dot(v - W.point, W.normal)) > LIN_TOL for v in pts)


def _walls(ctx: Ctx, F: FaceRec, blends: list[int] | None = None) -> list[int]:
    """Faces rising from floor F (perpendicular planes, cylinders along its normal),
    found directly or through the floor fillets between them; the fillets go to
    `blends` when a list is given."""
    out: list[int] = []
    seen_blends: list[int] = []
    todo = sorted(ctx.nb[F.idx])
    for j in todo:
        if j in ctx.used:
            continue
        W = ctx.recs[j]
        if _is_wall(ctx, F, W):
            if _above(ctx, F, j) and (not ctx.prismatic_polygonal or _wall_faces_floor(F, W)) and j not in out:
                out.append(j)
        elif _is_floor_blend(F, W) and j not in seen_blends:
            seen_blends.append(j)
            for k in sorted(ctx.nb[j]):
                if k == F.idx or k in ctx.used or k in out:
                    continue
                V = ctx.recs[k]
                if _is_wall(ctx, F, V) and _above(ctx, F, k) and (not ctx.prismatic_polygonal or _wall_faces_floor(F, V)):
                    if V.stype == "cylinder" and not V.concave:
                        continue  # behind a blend only a pocket wall counts, not a boss rising from the face
                    out.append(k)
                elif _is_floor_blend(F, V) and k not in seen_blends and k not in todo:
                    todo.append(k)  # corner blend (torus) between two floor fillets
    if blends is not None:
        blends.extend(seen_blends)
    return out


def _in_plane_extent(ctx: Ctx, F: FaceRec) -> tuple[float, float, np.ndarray]:
    lines = [ctx.edges[k] for k in F.outer_edges if ctx.edges[k].kind == "line"]
    if lines:
        u = unit(max(lines, key=lambda e: e.length).direction)
    else:
        u = unit(np.cross(F.normal, [1.0, 0, 0]))
        if np.linalg.norm(u) < 0.5:
            u = unit(np.cross(F.normal, [0, 1.0, 0]))
    v = unit(np.cross(F.normal, u))
    pts = [p for k in F.outer_edges for p in ctx.edges[k].samples] or F.vertices
    pu = [float(np.dot(p, u)) for p in pts]
    pv = [float(np.dot(p, v)) for p in pts]
    return max(pu) - min(pu), max(pv) - min(pv), u


def _boss_top(ctx: Ctx, F: FaceRec, ws: list[int], u, length: float, width: float) -> float | None:
    """Thickness of a lug whose top is F: F touches one wall plane along a short edge
    while the wall runs on well past it (a step milled along an edge shares the wall's
    length). Returns the height of F above the part's far side along F's normal."""
    planes = [ctx.recs[w] for w in ws if ctx.recs[w].stype == "plane"]
    if len(planes) != 1 or len(ws) != 1:
        return None
    W = planes[0]
    d = unit(np.cross(W.normal, F.normal))
    if np.linalg.norm(d) < 0.5:
        return None
    wspan = [float(np.dot(p, d)) for p in W.vertices]
    fspan = [float(np.dot(p, d)) for k in F.outer_edges for p in ctx.edges[k].samples] or \
        [float(np.dot(p, d)) for p in F.vertices]
    if not wspan or not fspan:
        return None
    if (max(wspan) - min(wspan)) < 2.0 * (max(fspan) - min(fspan)):
        return None
    # the floor must stand out from the wall (the lug), not be cut into the part
    out = [float(np.dot(p - W.point, W.normal)) for k in F.outer_edges for p in ctx.edges[k].samples]
    if not out or max(out) < LIN_TOL:
        return None
    lo = min(float(np.dot(p, F.normal)) for R in ctx.recs for p in R.vertices)
    return float(np.dot(F.point, F.normal)) - lo


def _axis_aligned(n: np.ndarray) -> bool:
    return float(np.max(np.abs(unit(n)))) > 1 - 1e-6


WELD_MAX_LEG = 25.0  # a bead leg above this is a plate, not a weld


def find_welds(ctx: Ctx) -> None:
    """Fillet weld beads in a fused weldment model: a slanted plane filling the inside
    corner between two square plate faces (both toes concave: the bead stands in front
    of each plate face, where a chamfer would cut behind it), long against its legs.
    Reported with its legs along each plate, the throat (a = legs' altitude), its
    length and the two plate faces it joins: the weld joint list."""
    for F in ctx.recs:
        if F.stype != "plane" or F.idx in ctx.used or _axis_aligned(F.normal):
            continue
        n = unit(F.normal)
        flat = [i for i in range(3) if abs(float(n[i])) < 1e-6]
        if len(flat) != 1 or not F.vertices:
            continue
        L = flat[0]
        others = [i for i in range(3) if i != L]
        toes = {}
        for j in ctx.nb[F.idx]:
            N = ctx.recs[j]
            if N.stype != "plane" or not _axis_aligned(N.normal):
                continue
            m = unit(N.normal)
            k = int(np.argmax(np.abs(m)))
            if k not in others or float(np.dot(m, n)) <= 1e-3:
                continue
            if float(np.dot(F.centroid - N.point, m)) <= LIN_TOL:
                continue  # behind the face: a chamfer on an outside edge
            toes.setdefault(k, N)
        if len(toes) != 2:
            continue
        pts = np.array(F.vertices)
        legs = [float(pts[:, i].max() - pts[:, i].min()) for i in others]
        length = float(pts[:, L].max() - pts[:, L].min())
        if min(legs) < 1.0 or max(legs) > WELD_MAX_LEG or length < 4 * max(legs):
            continue
        a, b = legs
        params = {"leg_" + "xyz"[others[0]]: _r(a), "leg_" + "xyz"[others[1]]: _r(b), "length": _r(length),
                  "throat": _r(a * b / math.hypot(a, b))}
        for k, N in toes.items():
            params["toe_face_" + "xyz"[k]] = _r(float(N.point[k]))  # the plate face it stands on
        ax = np.zeros(3)
        ax[L] = 1.0
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        ctx.weld_faces.add(F.idx)
        ctx.add(RawFeature(FeatureKind.weld, [F.idx], params, ax, (lo + hi) / 2))


def find_gussets(ctx: Ctx) -> None:
    """Gusset plates in a fused weldment model: a slanted face (square to no principal
    axis) between two parallel, opposed, outward side faces a plate thickness apart.
    Reported with its thickness and the leg lengths along the two plates it braces (the
    weld joint lengths), located at the centre of its envelope, never as a step at the
    slanted face's centroid."""
    for F in ctx.recs:
        if F.stype != "plane" or F.idx in ctx.used or _axis_aligned(F.normal):
            continue
        sides = [ctx.recs[j] for j in ctx.nb[F.idx] if ctx.recs[j].stype == "plane" and j not in ctx.used
                 and perpendicular(ctx.recs[j].normal, F.normal, 1e-3) and _axis_aligned(ctx.recs[j].normal)]
        pair = None  # the opposed side pair with the most area: the plate faces, not a cope's
        for i, a in enumerate(sides):
            for b in sides[i + 1:]:
                if float(np.dot(a.normal, b.normal)) < -1 + 1e-6 and (
                        pair is None or a.area + b.area > pair[0].area + pair[1].area):
                    pair = (a, b)
        if pair is None:
            continue
        a, b = pair
        t = abs(float(np.dot(b.point - a.point, a.normal)))
        if t <= LIN_TOL or ctx.ray_blocked(F.point, F.normal):
            continue  # the slanted edge of a gusset faces open air (its sides may face a twin gusset)
        k = int(np.argmax(np.abs(a.normal)))
        # the plate's envelope: its sides, the slanted edge and the small end faces at the
        # toe and heel (weld beads on the sides do not shorten a leg)
        ends = [ctx.recs[j] for j in ctx.nb[F.idx] if ctx.recs[j].stype == "plane" and j not in (a.idx, b.idx)
                and _axis_aligned(ctx.recs[j].normal) and ctx.recs[j].area < 0.25 * F.area]
        pts = np.array([v for r in (a, b, F, *ends) for v in r.vertices] or [a.centroid])
        others = [i for i in range(3) if i != k]
        legs = [float(pts[:, i].max() - pts[:, i].min()) for i in others]
        if min(legs) < 3 * t:
            continue  # a chamfered rib or a bevel, not a plate between two plates
        # A real gusset's slanted edge spans a major diagonal of the plate, not a tiny facet
        # of a polygonalized contour on a flat rib or bracket.
        f_pts = np.array(F.vertices) if F.vertices else np.array([F.centroid])
        f_span = math.hypot(
            float(f_pts[:, others[0]].max() - f_pts[:, others[0]].min()),
            float(f_pts[:, others[1]].max() - f_pts[:, others[1]].min()),
        )
        if f_span < 0.4 * min(legs):
            continue
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        centre = (lo + hi) / 2
        centre[k] = (float(a.point[k]) + float(b.point[k])) / 2
        params = {"thickness": _r(t), "leg_" + "xyz"[others[0]]: _r(legs[0]), "leg_" + "xyz"[others[1]]: _r(legs[1]),
                  "slant_angle": _r(math.degrees(math.acos(min(1.0, abs(float(unit(F.normal)[others[0]]))))))}
        # dimension geometry: the heel (the envelope corner away from the slanted edge,
        # where the two braced plates meet), each leg's far end along its axis, and the
        # two plate faces the thickness is taken between
        corners = [(x, y) for x in (lo[others[0]], hi[others[0]]) for y in (lo[others[1]], hi[others[1]])]
        heel = min(corners, key=lambda c: c[0] * F.normal[others[0]] + c[1] * F.normal[others[1]])
        h = np.array(centre, dtype=float)
        h[others[0]], h[others[1]] = heel
        for i, ax in enumerate(others):
            params["heel_" + "xyz"[ax]] = _r(float(h[ax]))
            far = hi[ax] if abs(heel[i] - lo[ax]) < abs(heel[i] - hi[ax]) else lo[ax]
            params["leg_" + "xyz"[ax] + "_end"] = _r(float(far))
        params["heel_" + "xyz"[k]] = _r(float(centre[k]))
        f0, f1 = sorted((float(a.point[k]), float(b.point[k])))
        params["face_lo"], params["face_hi"] = _r(f0), _r(f1)
        n = np.zeros(3)
        n[k] = 1.0
        ctx.add(RawFeature(FeatureKind.gusset, sorted({F.idx, a.idx, b.idx}), params, n, centre))
        comp: set[int] = {F.idx}
        stack = [F.idx]
        while stack and len(comp) <= 8:
            cur = stack.pop()
            for nb_i in ctx.nb[cur]:
                if nb_i not in comp:
                    comp.add(nb_i)
                    stack.append(nb_i)
        if len(comp) <= 7 and all(ctx.recs[j].stype == "plane" for j in comp):
            # Claim all faces (incl. back/bottom heels) of a standalone gusset prism so
            # weld-gap rays or datums never misclassify them as pockets or body faces.
            ctx.used.update(comp)
            ctx.weld_faces.update(comp)


PLATE_MAX_T = 40.0  # mm: thicker than this between two welded faces is a block, not a plate


def find_plates(ctx: Ctx) -> None:
    """Upright plate members of a fused weldment (a lug, an upright): two opposed parallel
    faces a plate thickness apart that weld beads stand against on both sides (the joint
    welded both faces). Gusset faces are the gusset's. Reported with the thickness, the
    two face positions along its normal and its extents, so the plan can size it, the gap
    to a twin plate (a clevis) and its position across the base. The faces stay free for
    the other features (the outline and its extremes read them as before)."""
    if not ctx.weld_faces:
        return
    gus = {i for f in ctx.feats if f.kind == FeatureKind.gusset for i in f.face_ids}
    toes: dict[tuple[int, int], dict[float, list[FaceRec]]] = {}
    for w in ctx.weld_faces:
        for j in ctx.nb[w]:
            N = ctx.recs[j]
            if N.stype != "plane" or j in gus or j in ctx.weld_faces or not _axis_aligned(N.normal):
                continue
            n = unit(N.normal)
            k = int(np.argmax(np.abs(n)))
            plane = toes.setdefault((k, 1 if n[k] > 0 else -1), {})
            key = round(float(N.point[k]), 3)
            if all(F.idx != j for F in plane.get(key, [])):
                plane.setdefault(key, []).append(N)

    def box(fs: list[FaceRec], k: int):
        pts = np.array([v for F in fs for v in F.vertices])
        return [(float(pts[:, i].min()), float(pts[:, i].max())) for i in range(3) if i != k]

    for k in range(3):
        neg, pos = toes.get((k, -1), {}), toes.get((k, 1), {})
        for a in sorted(neg):
            above = sorted(b for b in pos if LIN_TOL < b - a <= PLATE_MAX_T)
            fa = [F for F in neg[a] if F.vertices]
            hit = None
            for b in above:
                fb = [F for F in pos[b] if F.vertices]
                if not fa or not fb:
                    continue
                ba, bb = box(fa, k), box(fb, k)
                if all(min(x[1], y[1]) - max(x[0], y[0]) > 0.5 * min(x[1] - x[0], y[1] - y[0]) for x, y in zip(ba, bb)):
                    hit = (b, fb)
                    break
            if hit is None:
                continue
            b, fb = hit
            t = b - a
            ext = [(min(x[0], y[0]), max(x[1], y[1])) for x, y in zip(box(fa, k), box(fb, k))]
            spans = [hi - lo for lo, hi in ext]
            if min(spans) < 3 * t:
                continue  # a bar or a block, not a plate
            others = [i for i in range(3) if i != k]
            centre = np.zeros(3)
            centre[k] = (a + b) / 2
            for i, (lo, hi) in zip(others, ext):
                centre[i] = (lo + hi) / 2
            params = {"thickness": _r(t), "face_lo": _r(a), "face_hi": _r(b),
                      "extent_" + "xyz"[others[0]]: _r(spans[0]), "extent_" + "xyz"[others[1]]: _r(spans[1])}
            n = np.zeros(3)
            n[k] = 1.0
            # Plate faces deliberately stay unclaimed so downstream recognizers (depressions, extremes) still see them.
            ctx.add(RawFeature(FeatureKind.plate, sorted({F.idx for F in fa + fb}), params, n, centre), claim=False)


def _solid_extent_along(ctx: Ctx, direction: np.ndarray) -> tuple[float, float]:
    """(min, max) projection of all solid vertices along unit `direction`."""
    n = unit(direction)
    pts = [v for r in ctx.recs for v in r.vertices]
    if not pts:
        corners = np.array([[x, y, z] for x in (ctx.bb_min[0], ctx.bb_max[0])
                            for y in (ctx.bb_min[1], ctx.bb_max[1])
                            for z in (ctx.bb_min[2], ctx.bb_max[2])], dtype=float)
        projs = corners @ n
        return float(projs.min()), float(projs.max())
    arr = np.asarray(pts, dtype=float)
    projs = arr @ n
    return float(projs.min()), float(projs.max())


def _slot_depth_valid(ctx: Ctx, floor_pt: np.ndarray, normal: np.ndarray, depth: float,
                      tol: float = 0.05) -> bool:
    """Physical depth guard for slots: floor must sit inside the solid's bounds along
    the entry normal, and slot depth must not exceed the solid extent along that normal."""
    if depth <= LIN_TOL:
        return False
    lo, hi = _solid_extent_along(ctx, normal)
    extent = hi - lo
    if extent <= LIN_TOL or depth > extent + tol:
        return False
    fp = float(np.dot(floor_pt, unit(normal)))
    if fp < lo - tol or fp > hi + tol:
        return False
    return depth <= (hi - fp) + tol


def find_depressions(ctx: Ctx) -> None:
    """Pockets, slots and steps: a planar floor with walls rising from it. (Keyseats
    and flats on turned parts are _grooves.find_shaft_keyseats / find_shaft_flats.)"""
    prim = ctx.primary_axis
    cands = []
    for F in ctx.recs:
        if F.stype != "plane" or F.idx in ctx.used:
            continue
        raw_blends: list[int] = []
        ws = _walls(ctx, F, raw_blends)
        if ws:
            cands.append((F, ws, raw_blends))
    cands.sort(key=lambda c: (-round(abs(float(np.dot(c[0].normal, prim))), 6), -round(c[0].area, 6), c[0].idx))
    claimed: set[int] = set()
    boss_walls: set[int] = set()  # the faces lugs stand out of: not a step floor
    for F, raw_ws, raw_blends in cands:
        if F.idx in claimed or F.idx in ctx.used or F.idx in boss_walls:
            continue
        ws = [w for w in raw_ws if w not in claimed and w not in ctx.used]
        blends = [b for b in raw_blends if b not in claimed and b not in ctx.used]
        if not ws:
            continue
        if ctx.ray_blocked(F.point, F.normal):
            continue
        if ctx.weld_faces & ctx.nb[F.idx]:
            continue  # a plate face a weld bead stands on: a weldment member's face, not a machined step
        wall_set = set(ws) | set(blends)
        walled = sum(ctx.edges[k].length for k in F.outer_edges if wall_set & set(ctx.edges[k].faces))
        perim = sum(ctx.edges[k].length for k in F.outer_edges)
        closed = perim > 0 and walled >= 0.999 * perim
        if blends and not closed and perim > 0 and walled >= 0.8 * perim:
            # floor fillets meeting rounded corners leave short corner blends (tori,
            # splines) between floor and wall: the pocket is still closed
            closed = True
        depth = max(
            float(np.dot(v - F.point, F.normal)) for w in ws for v in ctx.recs[w].vertices
        ) if any(ctx.recs[w].vertices for w in ws) else 0.0
        n_proj = [float(np.dot(v, F.normal)) for r in ctx.recs for v in r.vertices]
        part_span = (max(n_proj) - min(n_proj)) if n_proj else 0.0
        if depth <= LIN_TOL or (part_span > 0.0 and depth > part_span + LIN_TOL):
            continue
        a, b, u = _in_plane_extent(ctx, F)
        length, width = max(a, b), min(a, b)
        planes = [ctx.recs[w] for w in ws if ctx.recs[w].stype == "plane"]
        cyls = [ctx.recs[w] for w in ws if ctx.recs[w].stype == "cylinder"]
        params = {"length": _r(length), "width": _r(width), "depth": _r(depth)}
        pw = [ctx.recs[w].normal for w in ws if ctx.recs[w].stype == "plane"]
        if len(pw) >= 2 and any(abs(float(np.dot(unit(n), unit(pw[0])))) > 1e-3
                                and abs(abs(float(np.dot(unit(n), unit(pw[0])))) - 1.0) > 1e-3 for n in pw[1:]):
            # walls at odd angles (a triangle, a truss pocket): length and width are its
            # envelope, not design sizes
            params["irregular"] = 1.0
        if blends:
            params["floor_radius"] = _r(min(ctx.recs[b].minor_radius if ctx.recs[b].stype == "torus"
                                            else ctx.recs[b].radius for b in blends))
        try:
            params["area"] = _r(outer_wire_area(F.face) + sum(ctx.recs[b].area for b in blends))
        except OCC_ERRORS as exc:  # the time model falls back to length x width
            log.warning("pocket floor face %s: area not computed (%s: %s); length x width is used",
                        getattr(F, "idx", "?"), type(exc).__name__, exc)
        # Opposed walls of a slot must face EACH OTHER across the opening (dot > 0),
        # never outward away from each other like the two cap faces of a thin plate.
        parallel_opp = (
            len(planes) == 2
            and float(np.dot(planes[0].normal, planes[1].normal)) < -1 + 1e-6
        )
        if parallel_opp and float(np.dot(planes[1].point - planes[0].point, planes[0].normal)) < -LIN_TOL:
            continue
        opposed = (
            parallel_opp
            and float(np.dot(planes[1].point - planes[0].point, planes[0].normal)) > LIN_TOL
        )
        if opposed:
            gap = abs(float(np.dot(planes[1].point - planes[0].point, planes[0].normal)))
        if closed:
            if opposed and len(cyls) == 2 and all(abs(c.radius - gap / 2) < LIN_TOL for c in cyls):
                if not _slot_depth_valid(ctx, F.point, F.normal, depth):
                    continue
                kind = FeatureKind.slot
                params["width"] = _r(gap)
            else:
                kind = FeatureKind.pocket
                if cyls:
                    params["radius"] = _r(min(c.radius for c in cyls))
        elif opposed and not cyls:
            if not _slot_depth_valid(ctx, F.point, F.normal, depth):
                continue
            kind = FeatureKind.slot
            params["width"] = _r(gap)
            # slot length runs along the walls
            wdir = unit(np.cross(planes[0].normal, F.normal))
            pts = [p for k in F.outer_edges for p in ctx.edges[k].samples]
            if pts:
                proj = [float(np.dot(p, wdir)) for p in pts]
                params["length"] = _r(max(proj) - min(proj))
            # Reject false blind slots on stepped / multi-body notches where wall height
            # vastly exceeds the floor's contact length (e.g. narrow end-edge cutout whose
            # side walls are large outer body faces, not machined slot walls).
            if params["length"] > LIN_TOL and depth > 4.0 * params["length"] and gap > 4.0 * params["length"]:
                continue
        else:
            kind = FeatureKind.step
            boss = _boss_top(ctx, F, ws, u, length, width)
            if boss is not None:
                # a lug standing out of a wall: its thickness is what is made and checked;
                # the wall is shared with the other lugs, so it is not claimed
                params = {"boss": 1.0, "thickness": _r(boss), "width": _r(width), "length": _r(length)}
                ctx.add(RawFeature(kind, [F.idx], params, F.normal.copy(), F.centroid.copy()))
                claimed.add(F.idx)
                boss_walls |= set(ws)
                continue
            in_planes = [w for w in planes if _wall_faces_floor(F, w)]
            if len(in_planes) == 1 and not cyls and not blends:
                fn, wn = unit(F.normal), unit(in_planes[0].normal)
                if abs(float(np.dot(fn, wn))) < 1e-4 and _axis_aligned(fn) and _axis_aligned(wn):
                    ax_f = int(np.argmax(np.abs(fn)))
                    ax_w = int(np.argmax(np.abs(wn)))
                    ax_k = 3 - ax_f - ax_w
                    f_pts = F.vertices or [F.centroid]
                    w_span = max(float(p[ax_k]) for p in f_pts) - min(float(p[ax_k]) for p in f_pts)
                    f_len = max(float(p[ax_w]) for p in f_pts) - min(float(p[ax_w]) for p in f_pts)
                    t_floor = float(ctx.size[ax_f]) - depth
                    t_wall = float(ctx.size[ax_w]) - f_len
                    if (abs(w_span - float(ctx.size[ax_k])) < 1.0
                            and abs(t_floor - t_wall) <= 0.1
                            and depth > 0.5 * float(ctx.size[ax_f])
                            and f_len > 0.5 * float(ctx.size[ax_w])):
                        ctx.l_inner_faces.update((F.idx, in_planes[0].idx))
                        continue
        if blends and kind == FeatureKind.pocket:
            # the floor fillets narrow the floor: size the pocket at its walls
            wp = [p for w in ws for p in ctx.recs[w].vertices]
            if wp:
                v = unit(np.cross(F.normal, u))
                a2 = max(float(np.dot(p, u)) for p in wp) - min(float(np.dot(p, u)) for p in wp)
                b2 = max(float(np.dot(p, v)) for p in wp) - min(float(np.dot(p, v)) for p in wp)
                params["length"], params["width"] = _r(max(a2, b2)), _r(min(a2, b2))
        if kind == FeatureKind.step:
            # the floor fillet's tangent line is no surface: the step's width out to the wall
            # its floor blends into (the face a gauge sits on; width_to_wall), and which way
            # the width runs. width itself stays the floor's (fin and slot rules read it)
            v = unit(np.cross(F.normal, u))
            pts = [p for k in F.outer_edges for p in ctx.edges[k].samples] or list(F.vertices)
            pts += [p for b in blends for p in ctx.recs[b].vertices]
            if pts:
                a2 = max(float(np.dot(p, u)) for p in pts) - min(float(np.dot(p, u)) for p in pts)
                b2 = max(float(np.dot(p, v)) for p in pts) - min(float(np.dot(p, v)) for p in pts)
                wdir = v if b2 <= a2 else u
                if blends and min(a2, b2) - width > LIN_TOL and _axis_aligned(wdir):
                    k = int(np.argmax(np.abs(wdir)))
                    params["width_to_wall"] = _r(min(a2, b2))
                    params["wall_lo"] = _r(min(float(p[k]) for p in pts))  # its ends along the width axis
                    params["wall_hi"] = _r(max(float(p[k]) for p in pts))
                if _axis_aligned(wdir):
                    params["width_axis"] = float(int(np.argmax(np.abs(wdir))))
        if kind == FeatureKind.pocket and cyls and "radius" not in params:
            params["radius"] = _r(min(c.radius for c in cyls))
        if kind == FeatureKind.pocket:
            # the floor's thickness: to the plane face straight behind it (none when the
            # material behind the floor ends on a curved or slanted face)
            t = ray_backing_plane(ctx.shape, F.point, -unit(F.normal))
            if t is not None:
                params["floor_thickness"] = _r(t)
        claimed |= {F.idx, *ws, *blends}
        loc = F.centroid.copy()
        if kind == FeatureKind.pocket and not params.get("irregular"):
            # a pocket sits at the centre of its outline: the floor's centroid moves off
            # it when bosses rise from the floor (a gear cavity round its bearing bosses)
            pts = [p for k in F.outer_edges for p in ctx.edges[k].samples]
            if pts:
                v = unit(np.cross(F.normal, u))
                for d in (u, v):
                    proj = [float(np.dot(p, d)) for p in pts]
                    loc = loc + ((max(proj) + min(proj)) / 2 - float(np.dot(loc, d))) * d
        ctx.add(RawFeature(kind, sorted({F.idx, *ws, *blends}), params, F.normal.copy(), loc))


POLY_CIRCLE_MIN_EDGES = 8
POLY_CIRCLE_RMS_MAX = 0.015  # 1.5% of radius
POLY_CIRCLE_DEV_MAX = 0.030  # 3.0% of radius


def _fit_polygonal_circle(pts_2d: list[tuple[float, float]]) -> tuple[float, float, float] | None:
    """Fit a circle to unique 2D vertices of a closed polygonalized inner loop.
    Returns (cx, cy, radius) when >= POLY_CIRCLE_MIN_EDGES unique vertices lie on a circle
    within RMS <= 1.5% and max deviation <= 3.0% of radius with full angular coverage."""
    # Deduplicate (top/bottom faces share the same 2D projected vertices); enforce min unique count post-dedup
    buckets: dict[tuple[int, int], list[tuple[float, float]]] = {}
    for x, y in pts_2d:
        key = (int(round(x * 1000.0)), int(round(y * 1000.0)))
        buckets.setdefault(key, []).append((x, y))
    if len(buckets) < POLY_CIRCLE_MIN_EDGES:
        return None
    ring = np.array([[sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v)]
                     for v in buckets.values()], dtype=float)
    x, y = ring[:, 0], ring[:, 1]
    xm, ym = float(x.mean()), float(y.mean())
    dx, dy = x - xm, y - ym
    A = np.column_stack([2.0 * dx, 2.0 * dy, np.ones(len(dx))])
    b = dx * dx + dy * dy
    try:
        sol, _, _, _ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    cx, cy = xm + float(sol[0]), ym + float(sol[1])
    r2 = float(sol[2] + sol[0] ** 2 + sol[1] ** 2)
    if r2 <= 0.0625:  # radius <= 0.25 mm
        return None
    r = math.sqrt(r2)
    err = np.abs(np.hypot(x - cx, y - cy) - r)
    rms_rel = float(np.sqrt(np.mean(err ** 2))) / r
    max_rel = float(np.max(err)) / r
    if rms_rel > POLY_CIRCLE_RMS_MAX or max_rel > POLY_CIRCLE_DEV_MAX:
        return None
    # Require full closed loop around the fitted center (reject arcs / D-shapes)
    ang = np.sort(np.arctan2(y - cy, x - cx))
    gaps = np.diff(np.append(ang, ang[0] + TWO_PI))
    if float(gaps.max()) > math.radians(65.0):
        return None
    return cx, cy, r


def find_through_cutouts(ctx: Ctx) -> None:
    """Windows and through slots: a closed loop of walls along a principal axis with no
    floor, every wall facing the material across the opening. The plate axis first, then
    the other two (a slot through the base plate of a tall weldment), plus the tilted OBB
    cap normal when the solid is rotated off the global axes."""
    prim = ctx.primary_axis
    axes: list[np.ndarray] = []
    if ctx.obb_normal is not None:
        n = unit(ctx.obb_normal)
        if not _axis_aligned(n):
            axes.append(n)
    for k in sorted(range(3), key=lambda k: -abs(float(prim[k]))):
        ax = np.zeros(3)
        ax[k] = 1.0
        axes.append(ax)
    for ax in axes:
        _through_cutouts_along(ctx, ax)


def _through_cutouts_along(ctx: Ctx, ax: np.ndarray) -> None:
    cand = {
        r.idx for r in ctx.recs
        if r.idx not in ctx.used and (
            (r.stype == "plane" and perpendicular(r.normal, ax, 1e-3))
            or (r.stype == "cylinder" and r.concave and parallel(r.axis.dv, ax, 1e-3) and not _full_cylinder([r])))
    }
    if len(cand) < 2:
        return
    blocked = {i for i in cand if ctx.ray_blocked(ctx.recs[i].point, ctx.recs[i].normal)}
    lo_ax, hi_ax = _solid_extent_along(ctx, ax)
    extent_ax = hi_ax - lo_ax
    seen: set[int] = set()
    for start in sorted(cand):
        if start in seen:
            continue
        group, todo = [], [start]
        seen.add(start)
        while todo:
            i = todo.pop()
            group.append(i)
            for j in ctx.nb[i]:
                if j in cand and j not in seen:
                    seen.add(j)
                    todo.append(j)
        if len(group) < 2 or not all(i in blocked for i in group):
            continue
        if len(group) < 3 and all(ctx.recs[i].stype == "plane" for i in group):
            continue  # two flat planes (e.g. a weld gap or open L-corner) cannot enclose a pocket
        gset = set(group)
        if not all(len(ctx.nb[i] & gset) >= 2 for i in group) and len(group) > 2:
            continue  # not a closed loop
        recs = [ctx.recs[i] for i in group]
        cyls = [r for r in recs if r.stype == "cylinder"]
        planes = [r for r in recs if r.stype == "plane"]
        pts = [v for r in recs for v in r.vertices] or [r.centroid for r in recs]
        t = [float(np.dot(p, ax)) for p in pts]
        depth = max(t) - min(t)
        if depth <= LIN_TOL or depth > extent_ax + 0.05:
            continue
        u = unit(np.cross(ax, [1.0, 0.0, 0.0]) if abs(ax[0]) < 0.9 else np.cross(ax, [0.0, 1.0, 0.0]))
        v = unit(np.cross(ax, u))
        pu, pv = [float(np.dot(p, u)) for p in pts], [float(np.dot(p, v)) for p in pts]
        # Promote polygonalized circular through-bores (regular/near-regular N-gon loops,
        # N >= 8, RMS <= 1.5%, max dev <= 3%) to recognized circular through_hole features.
        if not cyls and len(planes) >= POLY_CIRCLE_MIN_EDGES:
            fit = _fit_polygonal_circle(list(zip(pu, pv)))
            if fit is not None:
                cx, cy, radius = fit
                dia = 2.0 * radius
                params_h: dict[str, float] = {"diameter": _r(dia), "depth": _r(depth)}
                _tag_tap_drill(params_h, dia)
                loc_h = cx * u + cy * v + max(t) * ax
                ctx.add(RawFeature(FeatureKind.through_hole, sorted(group), params_h, ax.copy(), loc_h))
                continue
        a, b = max(pu) - min(pu), max(pv) - min(pv)
        length, width = max(a, b), min(a, b)
        perim = sum(_profile_length(r, ax) for r in recs)
        params = {"length": _r(length), "width": _r(width), "depth": _r(depth), "perimeter": _r(perim),
                  "through": 1.0}
        kind = FeatureKind.pocket
        if (len(planes) == 2 and len(cyls) == 2
                and float(np.dot(planes[0].normal, planes[1].normal)) < -1 + 1e-6
                and float(np.dot(planes[1].point - planes[0].point, planes[0].normal)) > LIN_TOL):
            gap = abs(float(np.dot(planes[1].point - planes[0].point, planes[0].normal)))
            if all(abs(c.radius - gap / 2) < LIN_TOL for c in cyls):
                kind = FeatureKind.slot
                params["width"] = _r(gap)
                # overall length over the round ends: the end centres apart plus the width
                # (the half-cylinders' vertices sit on their tangent lines, not the apex)
                d = cyls[1].axis.pv - cyls[0].axis.pv
                d = d - float(np.dot(d, ax)) * ax
                length = float(np.linalg.norm(d)) + gap
                params["length"] = _r(length)
        if cyls:
            params["radius"] = _r(min(c.radius for c in cyls))
        w = params["width"]
        if kind == FeatureKind.slot:
            params["area"] = _r((length - w) * w + math.pi * w * w / 4.0)
        else:
            params["area"] = _r(min(length * width, max(perim / 2.0 - width, 0.0) * width))
        center = np.mean(np.array([r.centroid for r in recs]), axis=0)
        loc = center + (max(t) - float(np.dot(center, ax))) * ax
        ctx.add(RawFeature(kind, sorted(group), params, ax.copy(), loc))


# ---------------------------------------------------------------- chamfers / fillets

def _normal_params(F: FaceRec) -> dict[str, float]:
    """Outward unit surface normal at a point inside the face in the model's right-handed
    STEP Cartesian frame (matching PartGeometry coordinates, mm): the side a tool reaches
    an edge break from (nx, ny, nz). `axis` of a fillet is its cylinder axis, not access."""
    n = unit(np.asarray(F.normal, dtype=float))
    if float(np.linalg.norm(n)) < 0.5:
        return {}
    return {"nx": _r(n[0]), "ny": _r(n[1]), "nz": _r(n[2])}


def find_chamfers(ctx: Ctx, planar: bool = True) -> None:
    for C in ctx.recs:
        if C.idx in ctx.used:
            continue
        if C.stype == "cone" and C.axis is not None:
            dt = C.t_range[1] - C.t_range[0]
            dr = C.r_range[1] - C.r_range[0]
            slant = math.hypot(dt, dr)
            if slant <= 0.15 * ctx.max_dim and dt <= max(C.r_range[1], LIN_TOL) and C.r_range[0] > 1e-3:
                tm = 0.5 * (C.t_range[0] + C.t_range[1])
                params = {
                    "width": _r(dt),  # chamfer size, axial leg
                    "radial": _r(dr),
                    "angle": _r(math.degrees(C.semi_angle)),
                    "length": _r(math.pi * (C.r_range[0] + C.r_range[1])),  # run length (mean circumference)
                    "diameter": _r(2 * C.r_range[1]),
                    "concave": 1.0 if C.concave else 0.0,  # 1: a countersink / bore chamfer, 0: an outside edge
                }
                params.update(_normal_params(C))
                ctx.add(RawFeature(FeatureKind.chamfer, [C.idx], params, C.axis.dv, C.axis.at(tm)))
            continue
        if not planar or C.stype != "plane":
            continue
        lines = sorted(
            (ctx.edges[k] for k in C.outer_edges if ctx.edges[k].kind == "line"),
            key=lambda e: (-e.length, e.idx),
        )
        if len(lines) < 2:
            continue
        e1, e2 = lines[0], lines[1]
        if not parallel(e1.direction, e2.direction, 1e-3):
            continue
        off = e2.mid - e1.mid
        w = float(np.linalg.norm(off - np.dot(off, e1.direction) * e1.direction))
        L = e1.length
        if w <= LIN_TOL or w > 0.5 * L or w > 0.1 * ctx.max_dim + 1.0:
            continue
        others = []
        for e in (e1, e2):
            nb = [j for j in e.faces if j != C.idx]
            if len(nb) != 1:
                break
            others.append(ctx.recs[nb[0]])
        if len(others) != 2 or any(o.stype != "plane" for o in others):
            continue
        A, B = others
        phi = angle_between(A.normal, B.normal)
        ta, tb = angle_between(A.normal, C.normal), angle_between(C.normal, B.normal)
        if not (math.radians(30) <= phi <= math.radians(150)):
            continue
        if abs(ta + tb - phi) > 1e-3 or ta < math.radians(5) or tb < math.radians(5):
            continue
        if not (math.radians(15) <= ta <= math.radians(75)) or not (math.radians(15) <= tb <= math.radians(75)):
            continue  # a face at 90 deg to a neighbour is a step, a wall or a land, not a chamfer
        if float(np.dot(A.centroid - C.point, C.normal)) >= 0 or float(np.dot(B.centroid - C.point, C.normal)) >= 0:
            continue
        s = math.sin(phi)
        params = {
            "width": _r(w * math.sin(tb) / s),  # chamfer size = leg on face A
            "length": _r(L),  # run length along the edge
            "angle": _r(math.degrees(ta)),
            "leg_a": _r(w * math.sin(tb) / s),
            "leg_b": _r(w * math.sin(ta) / s),
            "face_width": _r(w),
        }
        params.update(_normal_params(C))
        ctx.add(RawFeature(FeatureKind.chamfer, [C.idx], params, C.normal.copy(), C.centroid.copy()))


def find_fillets(ctx: Ctx) -> None:
    for F in ctx.recs:
        if F.idx in ctx.used:
            continue
        if F.stype == "cylinder":
            if _full_cylinder([F]) or F.radius > 0.2 * ctx.mid_dim or F.u_span > math.pi + 1e-3:
                continue
            params = {
                "radius": _r(F.radius),
                "angle": _r(math.degrees(F.u_span)),
                "length": _r(F.t_range[1] - F.t_range[0]),
                "concave": 1.0 if F.concave else 0.0,
            }
            params.update(_normal_params(F))
            ctx.add(RawFeature(FeatureKind.fillet, [F.idx], params, F.axis.dv, F.centroid.copy()))
        elif F.stype == "torus":
            params = {"radius": _r(F.minor_radius), "concave": 1.0 if F.concave else 0.0, **_normal_params(F)}
            ctx.add(RawFeature(FeatureKind.fillet, [F.idx], params, F.axis.dv, F.centroid.copy()))
        elif F.stype == "sphere" and F.radius <= 0.2 * ctx.mid_dim:
            ctx.add(RawFeature(FeatureKind.fillet, [F.idx], {"radius": _r(F.radius), **_normal_params(F)}, None,
                               F.centroid.copy()))


# ---------------------------------------------------------------- outer profile / planar faces

def _extent_along(rec: FaceRec, d: np.ndarray) -> float:
    if not rec.vertices:
        return 0.0
    p = [float(np.dot(v, d)) for v in rec.vertices]
    return max(p) - min(p)


def _profile_length(F: FaceRec, ax: np.ndarray) -> float:
    """Length of a side face measured around the outline (perpendicular to `ax`)."""
    if F.stype == "cylinder":
        return F.radius * F.u_span
    d = unit(np.cross(ax, F.normal))
    return _extent_along(F, d)


def find_outer_profile(ctx: Ctx) -> None:
    ax = ctx.primary_axis
    ids, perim = [], 0.0
    for F in ctx.recs:
        side = (F.stype == "plane" and perpendicular(F.normal, ax, 1e-3)) or (
            F.stype == "cylinder" and parallel(F.axis.dv, ax, 1e-3) and not F.concave
        )
        if not side or _extent_along(F, ax) <= LIN_TOL:
            continue
        if F.idx in ctx.used:
            if F.stype == "cylinder" and any(f.kind == FeatureKind.fillet and F.idx in f.face_ids for f in ctx.feats):
                perim += _profile_length(F, ax)  # rounded corners still count toward the cut length
            continue
        if ctx.ray_blocked(F.point, F.normal):
            continue
        ids.append(F.idx)
        perim += _profile_length(F, ax)
    if not ids:
        return
    other = [k for k in range(3) if ax[k] == 0]
    s = ctx.size
    a, b = sorted((float(s[other[0]]), float(s[other[1]])), reverse=True)
    params = {"length": _r(a), "width": _r(b), "height": _r(float(np.dot(s, ax))), "perimeter": _r(perim)}
    params["clamp_flats"] = 1.0 if _clamp_flats(ctx, ids, ax) else 0.0
    params.update(_body_flats(ctx, ids, ax))
    params.update(_round_ends(ctx, ax))
    center = 0.5 * (ctx.bb_min + ctx.bb_max)
    ctx.add(RawFeature(FeatureKind.outer_profile, ids, params, ax.copy(), center))


def _body_flats(ctx: Ctx, ids: list[int], ax: np.ndarray) -> dict[str, float]:
    """The main flat side of the body facing each in-plane direction (-X, +X, -Y, ...):
    the coplanar outward faces with the most area together (fin ends and the base end are
    one body face), its position along that axis and that area. Datums and ordinates start
    from these body faces, not from a lug tip at the envelope extreme. Faces that look into
    the part (pocket walls) are left out."""
    out: dict[str, float] = {}
    tot: dict[tuple[str, float], float] = {}
    inner: set[tuple[str, float]] = set()
    skip_faces = (ctx.weld_faces | ctx.l_inner_faces
                  | {i for ft in ctx.feats if ft.kind in (FeatureKind.gusset, FeatureKind.weld) for i in ft.face_ids})
    pocket_faces = {i for ft in ctx.feats if ft.kind == FeatureKind.pocket for i in ft.face_ids}
    pocket_floors = {
        i for ft in ctx.feats
        if ft.kind == FeatureKind.pocket and ft.axis is not None
        for i in ft.face_ids
        if float(np.dot(unit(ctx.recs[i].normal), unit(ft.axis))) > 0.5
    }
    for F in ctx.recs:
        if F.stype != "plane" or F.idx in skip_faces or F.idx in pocket_floors:
            continue
        n = unit(F.normal)
        k = int(np.argmax(np.abs(n)))
        if abs(n[k]) < 1 - 1e-6 or abs(ax[k]) > 0.5:
            continue
        if ctx.ray_blocked(F.point, n):
            continue  # an inside wall
        key = ("min" if n[k] < 0 else "max") + "xyz"[k]
        pk = (key, round(float(F.point[k]), 3))
        tot[pk] = tot.get(pk, 0.0) + float(F.area)
        pts = interior_points(F.face)
        if F.idx in pocket_faces or (pts and 2 * sum(ctx.ray_blocked(p, n) for p in pts) > len(pts)):
            # most of the face looks into the part (or belongs to a pocket wall whose ray
            # left through a bore): kept as wall thickness, never a body size.
            inner.add(pk)
    h_ax = max(float(np.dot(ctx.size, np.abs(ax))), 0.5)
    min_flat_area = 2.0 * h_ax  # reject < 2 mm polygonized arc chord facets on circular disks
    best: dict[str, tuple[float, float]] = {}
    for (key, pos), area in tot.items():
        if area < min_flat_area:
            continue
        if key not in best or area > best[key][1] + 1e-9:
            best[key] = (pos, area)
    for key, (pos, area) in best.items():
        out[f"flat_{key}"] = _r(pos)
        out[f"flat_{key}_area"] = _r(area)
        if (key, pos) in inner:
            out[f"flat_{key}_inner"] = 1.0  # the plan names the span a wall thickness, not a body size
    return out


TIP_TOL = 1e-2  # mm: the envelope extreme against a boss's tangent line


def _round_ends(ctx: Ctx, ax: np.ndarray) -> dict[str, float]:
    """An in-plane envelope extreme with no flat face on it, only the tangent line of an
    outside boss (a round end): tip_minx = the boss radius. Locations from that end are
    measured from the boss tip, not from an end face."""
    out: dict[str, float] = {}
    for k in range(3):
        if abs(ax[k]) > 0.5:
            continue
        for side, ext in (("min", float(ctx.bb_min[k])), ("max", float(ctx.bb_max[k]))):
            sgn = -1.0 if side == "min" else 1.0
            flat = any(F.stype == "plane" and sgn * float(unit(F.normal)[k]) > 1 - 1e-6
                       and abs(float(F.point[k]) - ext) < TIP_TOL for F in ctx.recs)
            if flat:
                continue
            tips = [F.radius for F in ctx.recs
                    if F.stype == "cylinder" and not F.concave and F.axis is not None
                    and parallel(np.array(F.axis.d), ax, 1e-3)
                    and abs(float(F.axis.p0[k]) + sgn * F.radius - ext) < TIP_TOL]
            if tips:
                out[f"tip_{side}{'xyz'[k]}"] = _r(max(tips))
    return out


def _clamp_flats(ctx: Ctx, ids: list[int], ax: np.ndarray) -> bool:
    """Two opposed flat profile faces on the outside of the envelope that a vise can grip
    in op 2 (each at least half the part height along the plate axis)."""
    h = float(np.dot(ctx.size, ax))
    flats = [ctx.recs[i] for i in ids if ctx.recs[i].stype == "plane" and _extent_along(ctx.recs[i], ax) >= 0.5 * h]
    for i, A in enumerate(flats):
        for B in flats[i + 1:]:
            if float(np.dot(A.normal, B.normal)) > -1 + 1e-6:
                continue
            n = unit(A.normal)
            lo, hi = sorted((float(np.dot(ctx.bb_min, n)), float(np.dot(ctx.bb_max, n))))
            ta, tb = float(np.dot(A.point, n)), float(np.dot(B.point, n))
            if abs(ta - hi) < LIN_TOL and abs(tb - lo) < LIN_TOL:
                return True
    return False


def find_planar_extremes(ctx: Ctx, axis: np.ndarray) -> None:
    lo = float(np.dot(ctx.bb_min, axis))
    hi = float(np.dot(ctx.bb_max, axis))
    if lo > hi:
        lo, hi = hi, lo
    for F in ctx.recs:
        if F.idx in ctx.used or F.stype != "plane" or not parallel(F.normal, axis, 1e-3):
            continue
        t = float(np.dot(F.point, unit(axis)))
        if abs(t - lo) < LIN_TOL or abs(t - hi) < LIN_TOL:
            params = {"area": _r(F.area)}
            rim = _rim_thickness(ctx, F, hi - lo)
            if rim is not None:
                params["rim_thickness"] = _r(rim)
            ctx.add(RawFeature(FeatureKind.planar_face, [F.idx], params, F.normal.copy(), F.centroid.copy()))


def _rim_thickness(ctx: Ctx, F: FaceRec, height: float) -> float | None:
    """The material under an end face at its rim (a flange's thickness below its face):
    straight in from a point just inside the face's outermost corner to the first plane
    face square to it, with centroid fallback on narrow flanges. None when not planar or
    not thin against the part."""
    if not F.vertices:
        return None
    c = np.array(F.centroid, dtype=float)
    n = unit(F.normal)
    far = max((np.array(p, dtype=float) for p in F.vertices), key=lambda p: float(np.linalg.norm((p - c) - np.dot(p - c, n) * n)))
    d = (c - far) - np.dot(c - far, n) * n
    d_norm = float(np.linalg.norm(d))
    if d_norm < 0.5:
        return None
    step = min(1.0, 0.25 * d_norm)
    t = ray_backing_plane(ctx.shape, far + (d / d_norm) * step, -n)
    if t is None:
        t = ray_backing_plane(ctx.shape, c, -n)
    return t if t is not None and LIN_TOL < t < 0.5 * height else None


# ---------------------------------------------------------------- rotational


def _outer_angular_coverage(recs: list[FaceRec], line: AxisLine) -> float:
    """Angular span (radians, in [0, 2*pi]) of outer coaxial cylindrical faces around ``line``."""
    outer = [r for r in recs if r.stype == "cylinder" and not r.concave and r.axis is not None and r.axis.same(line)]
    if not outer:
        return 0.0
    max_u = max(abs(r.u_span) for r in outer)
    if max_u >= math.pi - 1e-3:
        return min(2.0 * math.pi, max_u)
    d = line.dv
    ref = np.array([1.0, 0.0, 0.0]) if abs(d[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = unit(ref - np.dot(ref, d) * d)
    e2 = np.cross(d, e1)
    angles: list[float] = []
    for r in outer:
        for pt in r.vertices:
            rad = line.radial(pt)
            if float(np.linalg.norm(rad)) > LIN_TOL:
                angles.append(math.atan2(float(np.dot(rad, e2)), float(np.dot(rad, e1))) % (2.0 * math.pi))
        rad_p = line.radial(r.point)
        if float(np.linalg.norm(rad_p)) > LIN_TOL:
            angles.append(math.atan2(float(np.dot(rad_p, e2)), float(np.dot(rad_p, e1))) % (2.0 * math.pi))
    if len(angles) < 2:
        return max_u
    angles.sort()
    gaps = [angles[i + 1] - angles[i] for i in range(len(angles) - 1)]
    gaps.append(2.0 * math.pi - (angles[-1] - angles[0]))
    return max(max_u, 2.0 * math.pi - max(gaps))


def rotational_axis(ctx: Ctx) -> AxisLine | None:
    total = sum(r.area for r in ctx.recs) or 1.0
    lines: list[AxisLine] = []
    for r in ctx.recs:
        if r.axis is not None and not any(r.axis.same(L) for L in lines):
            lines.append(r.axis)
    best, best_frac = None, 0.0
    for L in lines:
        has_outer = False
        ok = 0.0
        for r in ctx.recs:
            if r.stype in ("cylinder", "cone", "torus") and r.axis.same(L):
                ok += r.area
                has_outer |= r.stype == "cylinder" and not r.concave
            elif r.stype == "sphere" and r.center is not None and np.linalg.norm(L.radial(r.center)) < LIN_TOL:
                ok += r.area
            elif r.stype == "plane" and parallel(r.normal, L.dv) and _plane_mostly_on(r, L, ctx.edges):
                ok += r.area  # a turned face, even with bolt holes or a keyway through it
        frac = ok / total
        # Partial-arc cylindrical shells (< 180 deg outer sweep, e.g. curved hatches) are NOT turned solids
        if has_outer and _outer_angular_coverage(ctx.recs, L) >= math.pi - 1e-3 and frac > best_frac + 1e-9:
            best, best_frac = L, frac
    return best if best_frac >= 0.85 else None


def find_turned(ctx: Ctx, line: AxisLine) -> None:
    """Group coaxial outer cylindrical runs into turned_diameter RawFeatures.

    Emits numeric geometry dimensions (``diameter``, ``length``); surface-finish and
    ISO tolerance-class metadata remain on ``PartGeometry.pmi`` and
    ``PartInput.requirements`` and are joined downstream by ``face_ids`` in
    ``mfgr.inspection.plan``.
    """
    outer = [
        r for r in ctx.recs
        if r.stype == "cylinder" and not r.concave and r.axis.same(line) and r.idx not in ctx.used
    ]
    for run in _group_coaxial(outer):
        t0, t1 = _t_span(run)
        params = {"diameter": _r(2 * run[0].radius), "length": _r(t1 - t0)}
        ctx.add(RawFeature(FeatureKind.turned_diameter, sorted(f.idx for f in run), params, line.dv, line.at(0.5 * (t0 + t1))))


# ---------------------------------------------------------------- sheet metal

def sheet_analysis(ctx: Ctx) -> SheetInfo | None:
    planes = [r for r in ctx.recs if r.stype == "plane"]
    # Bucket planes by canonical normal direction and split by sign/projection so
    # opposing-plane lookup runs in O(k log k) sweep-line/bisect per bucket.
    buckets: dict[tuple[int, int, int], tuple[np.ndarray, list[FaceRec]]] = {}
    for P in planes:
        n = unit(P.normal)
        j_dom = int(np.argmax(np.abs(n)))
        cn = n if n[j_dom] >= 0.0 else -n
        key = (int(round(float(cn[0]) * 25.0)), int(round(float(cn[1]) * 25.0)), int(round(float(cn[2]) * 25.0)))
        if key not in buckets:
            buckets[key] = (cn, [P])
        else:
            buckets[key][1].append(P)
    best_pair: dict[int, tuple[float, int]] = {}
    tilt_slack = 0.02 * ctx.max_dim + 1.0
    for cn, grp in buckets.values():
        if len(grp) < 2:
            continue
        pos = sorted(((float(np.dot(P.point, cn)), P) for P in grp if float(np.dot(P.normal, cn)) > 0.0), key=lambda x: x[0])
        neg = sorted(((float(np.dot(P.point, cn)), P) for P in grp if float(np.dot(P.normal, cn)) < 0.0), key=lambda x: x[0])
        if not pos or not neg:
            continue
        neg_p = [x[0] for x in neg]
        pos_p = [x[0] for x in pos]
        for pa, A in pos:
            hi = bisect_left(neg_p, pa + tilt_slack)
            for idx in range(min(hi, len(neg) - 1), -1, -1):
                pb, B = neg[idx]
                if A.idx in best_pair and (pa - pb) > best_pair[A.idx][0] + tilt_slack:
                    break
                if float(np.dot(A.normal, B.normal)) > -1.0 + _SHEET_OPPOSE_COS_TOL:
                    continue
                d = float(np.dot(A.point - B.point, A.normal))
                if d <= LIN_TOL:
                    continue
                q = B.point + d * A.normal  # B's interior point projected onto A
                if classify_point(A.face, q) == "out":
                    continue
                if A.idx not in best_pair or d < best_pair[A.idx][0] - 1e-9:
                    best_pair[A.idx] = (d, B.idx)
        for pb, B in neg:
            lo = bisect_left(pos_p, pb - tilt_slack)
            for idx in range(max(0, lo), len(pos)):
                pa, A = pos[idx]
                if B.idx in best_pair and (pa - pb) > best_pair[B.idx][0] + tilt_slack:
                    break
                if float(np.dot(B.normal, A.normal)) > -1.0 + _SHEET_OPPOSE_COS_TOL:
                    continue
                d = float(np.dot(B.point - A.point, B.normal))
                if d <= LIN_TOL:
                    continue
                q = A.point + d * B.normal
                if classify_point(B.face, q) == "out":
                    continue
                if B.idx not in best_pair or d < best_pair[B.idx][0] - 1e-9:
                    best_pair[B.idx] = (d, A.idx)
    by_t: dict[float, set[int]] = {}
    for a, (d, b) in best_pair.items():
        if best_pair.get(b, (None, None))[1] != a:
            continue  # mutual pairs only
        key = round(d, 3)
        by_t.setdefault(key, set()).update((a, b))
    if not by_t:
        return None
    t = max(by_t, key=lambda k: (sum(ctx.recs[i].area for i in by_t[k]), -k))
    paired = by_t[t]
    pairs = sorted({tuple(sorted((a, best_pair[a][1]))) for a in paired})
    inner = [r for r in ctx.recs if r.stype == "cylinder" and r.concave and not _full_cylinder([r])]
    outer = [r for r in ctx.recs if r.stype == "cylinder" and not r.concave and not _full_cylinder([r])]
    bends = []
    for i in inner:
        for o in outer:
            if (
                o.axis.same(i.axis)
                and abs(o.radius - i.radius - t) < 2 * LIN_TOL
                and abs(o.u_span - i.u_span) < 1e-3
                and min(i.t_range[1], o.t_range[1]) - max(i.t_range[0], o.t_range[0]) > LIN_TOL
            ):
                bends.append((i.idx, o.idx))
                break
    total = sum(r.area for r in ctx.recs) or 1.0
    area = sum(ctx.recs[i].area for i in paired) + sum(ctx.recs[i].area + ctx.recs[o].area for i, o in bends)
    return SheetInfo(thickness=float(t), paired_fraction=area / total, pairs=pairs, bends=bends)


def is_sheet(info: SheetInfo | None, ctx: Ctx) -> bool:
    if info is None:
        return False
    if info.thickness > 0.1 * ctx.mid_dim:
        return False
    if info.bends:
        return info.paired_fraction >= 0.75
    return info.thickness <= 3.0 and info.paired_fraction >= 0.85


def _free_flange(ctx: Ctx, i: int, o: int, all_bends: set[int]) -> float | None:
    """The outside length of a bend's free leg (a return lip or a flange that ends in a
    free edge, no other bend on it): from the outside of the other leg (the outer mold
    line) to the free edge, = the flat's run across the bend + the outside bend radius.
    None when both legs run on to other bends (the base and the walls)."""
    O = ctx.recs[o]
    if O.axis is None:
        return None
    legs = [ctx.recs[j] for j in ctx.nb[o] if ctx.recs[j].stype == "plane"]
    # Check both inner and outer bend cylinders of other bends so S/Z bends (opposite turns)
    # do not mistake an internal web between two bends for a free flange.
    other_bends = all_bends - {i, o}
    free = [P for P in legs if not (ctx.nb[P.idx] & other_bends)]
    if len(free) != 1 or len(legs) < 2 or not free[0].vertices:
        return None
    P = free[0]
    d = unit(np.cross(np.array(O.axis.d), P.normal))
    return _extent_along(P, d) + O.radius


def find_bends(ctx: Ctx, info: SheetInfo) -> None:
    all_bends = {x for pair in info.bends for x in pair}
    for i, o in info.bends:
        I = ctx.recs[i]
        O = ctx.recs[o]
        if I.axis is None or O.axis is None:
            continue
        t0 = max(I.t_range[0], O.t_range[0])
        t1 = min(I.t_range[1], O.t_range[1])
        params = {
            "radius": _r(I.radius),  # inside bend radius
            "thickness": _r(info.thickness),
            "angle": _r(math.degrees(I.u_span)),
            "length": _r(t1 - t0),
        }
        fl = _free_flange(ctx, i, o, all_bends)
        if fl is not None:
            params["flange"] = _r(fl)
        ctx.add(RawFeature(FeatureKind.bend, [i, o], params, I.axis.dv, I.axis.at(0.5 * (t0 + t1))))


def _in_plane_axes(n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Two in-plane directions, global axes when the plane is square to one."""
    k = int(np.argmax(np.abs(n)))
    if abs(n[k]) > 1 - 1e-6:
        a, b = [i for i in range(3) if i != k]
        u, v = np.zeros(3), np.zeros(3)
        u[a], v[b] = 1.0, 1.0
        return u, v
    u = unit(np.cross(n, [0.0, 0.0, 1.0]) if abs(n[2]) < 0.9 else np.cross(n, [1.0, 0.0, 0.0]))
    return u, unit(np.cross(n, u))


def find_sheet_openings(ctx: Ctx, info: SheetInfo) -> None:
    """Through openings in a sheet wall that are not round holes: every inner loop of a
    wall face is an opening. Obround (2 parallel lines + 2 arcs of half the width) is a
    slot; 4 lines square to each other (corner radii allowed) is a rectangular cutout;
    any other loop is still emitted, marked unrecognised, so routing and the plan flag
    it instead of dropping it."""
    bends = {i for b in info.bends for i in b}
    done: set[int] = set()
    for a, b in info.pairs:
        A = ctx.recs[a]
        if A.stype != "plane":
            continue
        outer = set(A.outer_edges)
        inner = [e for e in A.edges if e not in outer and e in ctx.edges]
        cut_of: dict[int, set[int]] = {}
        for e in inner:
            for f in ctx.edges[e].faces:
                if f not in (a, b) and f not in bends:
                    cut_of.setdefault(f, set()).add(e)
        seen: set[int] = set()
        for start in sorted(cut_of):
            if start in seen:
                continue
            comp, todo = [], [start]
            seen.add(start)
            while todo:
                i = todo.pop()
                comp.append(i)
                for j in ctx.nb[i]:
                    if j in cut_of and j not in seen:
                        seen.add(j)
                        todo.append(j)
            if all(i in ctx.used for i in comp) or any(i in done for i in comp):
                continue  # a round hole (already a feature) or seen from the other side
            done.update(comp)
            es = [ctx.edges[e] for i in comp for e in cut_of[i] if ctx.edges[e].kind != "degenerate"]
            es = list({id(e): e for e in es}.values())
            pts = [p for e in es for p in (e.samples or ([e.mid] if e.mid is not None else []))]
            if not pts:
                continue
            u, v = _in_plane_axes(A.normal)
            pu, pv = [float(np.dot(p, u)) for p in pts], [float(np.dot(p, v)) for p in pts]
            du, dv = max(pu) - min(pu), max(pv) - min(pv)
            lines = [e for e in es if e.kind == "line"]
            arcs = [e for e in es if e.kind == "circle" and e.circle_radius]
            other = [e for e in es if e.kind not in ("line", "circle")]
            length, width = max(du, dv), min(du, dv)
            if (len(lines) >= POLY_CIRCLE_MIN_EDGES and not arcs and not other):
                fit = _fit_polygonal_circle(list(zip(pu, pv)))
                if fit is not None:
                    cx, cy, radius = fit
                    dia = 2.0 * radius
                    params_h: dict[str, float] = {"diameter": _r(dia), "depth": _r(info.thickness)}
                    _tag_tap_drill(params_h, dia)
                    t_vals = [float(np.dot(p, A.normal)) for p in pts]
                    loc_h = cx * u + cy * v + (sum(t_vals) / len(t_vals)) * unit(A.normal)
                    ctx.add(RawFeature(FeatureKind.through_hole, sorted(comp), params_h, A.normal.copy(), loc_h))
                    continue
            params = {"length": _r(length), "width": _r(width), "depth": _r(info.thickness), "through": 1.0}
            kind = FeatureKind.pocket
            if (len(lines) == 2 and len(arcs) == 2 and not other
                    and parallel(lines[0].direction, lines[1].direction, 1e-3)
                    and all(abs(c.circle_radius - width / 2) < 2 * LIN_TOL for c in arcs)):
                kind = FeatureKind.slot
                params["radius"] = _r(width / 2)
                params["area"] = _r((length - width) * width + math.pi * width * width / 4.0)
            elif (len(lines) == 4 and not other and len(arcs) <= 4
                  and all(perpendicular(x.direction, u, 1e-3) or perpendicular(x.direction, v, 1e-3) for x in lines)
                  and all(c.circle_radius < 0.5 * width for c in arcs)):
                params["cutout"] = 1.0
                if arcs:
                    params["radius"] = _r(min(c.circle_radius for c in arcs))
                params["area"] = _r(du * dv)
            else:
                params["unrecognised"] = 1.0
                params["area"] = _r(du * dv)
            params["perimeter"] = _r(sum(e.length for e in es))
            c = np.mean(np.array(pts), axis=0)
            ctx.add(RawFeature(kind, sorted(comp), params, A.normal.copy(), c))


def find_sheet_profile(ctx: Ctx, info: SheetInfo) -> None:
    """Cut edges: faces that are neither sheet surfaces nor bends nor holes."""
    skip = {i for p in info.pairs for i in p} | {i for b in info.bends for i in b}
    ids = [r.idx for r in ctx.recs if r.idx not in skip and r.idx not in ctx.used]
    if not ids:
        return
    perim = sum(ctx.recs[i].area for i in ids) / info.thickness
    sheet_faces = skip | set(ids)
    by_loc: dict[tuple[float, float, float], float] = {}
    holes = 0.0
    for f in ctx.feats:
        if f.kind not in (FeatureKind.through_hole, FeatureKind.counterbore):
            continue
        # Only count holes whose faces lie in or adjoin the sheet surfaces/cut edges.
        if f.face_ids and not any((fid in sheet_faces) or (ctx.nb.get(fid, set()) & sheet_faces) for fid in f.face_ids):
            continue
        dia = float(f.params.get("diameter", 0.0))
        if f.location is None:
            holes += math.pi * dia
        else:
            lk = (round(float(f.location[0]), 2), round(float(f.location[1]), 2), round(float(f.location[2]), 2))
            if dia > by_loc.get(lk, 0.0):
                by_loc[lk] = dia
    holes += sum(math.pi * dia for dia in by_loc.values())
    params = {"perimeter": _r(perim), "hole_perimeter": _r(holes), "thickness": _r(info.thickness)}
    ctx.add(RawFeature(FeatureKind.outer_profile, ids, params, None, 0.5 * (ctx.bb_min + ctx.bb_max)))


def flat_pattern(ctx: Ctx, info: SheetInfo) -> tuple[float, float]:
    """Flat blank (length, width) estimate using the neutral-axis K factor."""
    side = 0.0
    for a, b in info.pairs:
        side += 0.5 * (outer_wire_area(ctx.recs[a].face) + outer_wire_area(ctx.recs[b].face))
    for i, o in info.bends:
        I = ctx.recs[i]
        side += I.u_span * (I.radius + K_FACTOR * info.thickness) * (I.t_range[1] - I.t_range[0])
    axes = [ctx.recs[i].axis.dv for i, _ in info.bends if ctx.recs[i].axis is not None]
    if axes and all(parallel(a, axes[0], 1e-3) for a in axes):
        d = axes[0]
        p = [float(np.dot(v, d)) for r in ctx.recs for v in r.vertices]
        if p:
            width = max(p) - min(p)
            if width > LIN_TOL:
                return side / width, width
    if side > LIN_TOL and info.pairs:
        # Multi-axis bends (or zero parallel bends): estimate flat blank dimensions from
        # developed flat area `side` and primary sheet plane aspect ratio rather than raw folded bbox.
        pair_ids = sorted({i for p in info.pairs for i in p})
        dom_idx = max(pair_ids, key=lambda idx: ctx.recs[idx].area)
        u_dom, v_dom = _in_plane_axes(ctx.recs[dom_idx].normal)
        pts = [pt for idx in pair_ids for pt in ctx.recs[idx].vertices]
        if pts:
            pu = [float(np.dot(pt, u_dom)) for pt in pts]
            pv = [float(np.dot(pt, v_dom)) for pt in pts]
            du, dv = max(pu) - min(pu), max(pv) - min(pv)
            if du > LIN_TOL and dv > LIN_TOL:
                span_hi, span_lo = max(du, dv), min(du, dv)
                ratio = span_hi / span_lo
                w_est = math.sqrt(side / ratio)
                return side / w_est, w_est
    log.warning("flat_pattern falling back to folded bounding box extents")
    s = sorted(ctx.size, reverse=True)
    return float(s[0]), float(s[1])
