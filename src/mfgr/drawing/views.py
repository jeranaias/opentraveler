"""Orthographic views by OCCT exact hidden-line removal (HLRBRep through OCP).

A view is defined by a right-handed frame (xdir, ydir, zdir) with zdir pointing
toward the viewer. Projected coordinates are (P.xdir, P.ydir), which is also how
feature locations are projected, so dimensions and geometry share one mapping.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger(__name__)

V3 = tuple[float, float, float]


def _n(v) -> np.ndarray:
    a = np.asarray(v, dtype=float)
    if not np.all(np.isfinite(a)):
        raise ValueError("input vector contains non-finite values")
    norm = float(np.linalg.norm(a))
    if norm < 1e-12:
        raise ValueError(f"input vector norm too small ({norm:.3e})")
    return a / norm


@dataclass
class ViewCircle:
    cx: float
    cy: float
    r: float
    visible: bool


@dataclass
class View:
    name: str
    xdir: np.ndarray
    ydir: np.ndarray
    zdir: np.ndarray
    visible: list[list[tuple[float, float]]] = field(default_factory=list)  # polylines
    hidden: list[list[tuple[float, float]]] = field(default_factory=list)
    circles: list[ViewCircle] = field(default_factory=list)  # full circles (also in polylines)
    lines_v: list[tuple[float, float, float, float]] = field(default_factory=list)  # visible straight lines
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # view coords, model mm
    # placement on the sheet
    scale: float = 1.0
    ox: float = 0.0
    oy: float = 0.0
    # section views: cut faces as lists of closed loops (view coords) and the label letter
    hatch: list = field(default_factory=list)
    section: str | None = None
    cut_plane: tuple | None = None  # ((x, y) on the plane, look direction (dx, dy), letter)

    def project(self, p) -> tuple[float, float]:
        a = np.asarray(p, dtype=float)
        return (float(a @ self.xdir), float(a @ self.ydir))

    def project_dir(self, d) -> tuple[float, float]:
        a = np.asarray(d, dtype=float)
        return (float(a @ self.xdir), float(a @ self.ydir))

    def looks_along(self, axis, tol: float = 1e-3) -> bool:
        return abs(abs(float(_n(axis) @ self.zdir)) - 1.0) < tol

    # model-view coords -> sheet coords
    def s(self, x: float, y: float) -> tuple[float, float]:
        return (self.ox + (x - self.bbox[0]) * self.scale, self.oy + (y - self.bbox[1]) * self.scale)

    @property
    def size(self) -> tuple[float, float]:
        return (self.bbox[2] - self.bbox[0], self.bbox[3] - self.bbox[1])

    def sheet_rect(self) -> tuple[float, float, float, float]:
        w, h = self.size
        return (self.ox, self.oy, self.ox + w * self.scale, self.oy + h * self.scale)


def frame_for(name: str, A, V) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Third-angle frames from the part's horizontal axis A and vertical axis V
    (as seen in the front view)."""
    A, V = _n(A), _n(V)
    F = np.cross(A, V)  # toward the front viewer
    if float(np.linalg.norm(F)) < 1e-9:
        raise ValueError(f"{name}: A parallel to V (cross product is degenerate)")
    if name == "front":
        x, y = A, V
    elif name == "top":
        x, y = A, -F
    elif name == "right":
        x, y = -F, V
    elif name == "bottom":  # below the front view, front face up
        x, y = A, F
    elif name == "left":  # left of the front view, front face to the right
        x, y = F, V
    elif name == "rear":  # right of the right view
        x, y = -A, V
    elif name == "iso":
        iso_dir = F + A + V
        if float(np.linalg.norm(iso_dir)) < 1e-9:
            raise ValueError(f"{name}: iso view direction F + A + V is zero")
        z = _n(iso_dir)  # viewer front-right-top
        vx = np.cross(V, z)
        if float(np.linalg.norm(vx)) < 1e-9:
            raise ValueError(f"{name}: iso horizontal axis cross(V, z) is degenerate")
        x = _n(vx)
        y = np.cross(z, x)
        return x, y, z
    else:
        raise ValueError(name)
    return x, y, np.cross(x, y)


def is_diameter_sweep(sweep_deg: float) -> bool:
    """True when an arc spans >= 270 deg (verified cylindrical surface eligible for Ø)."""
    return float(sweep_deg) >= 270.0 - 1e-6


def arc_prefix(sweep_deg: float) -> str:
    """Return 'Ø' for circular/cylindrical sweeps >= 270 deg, else 'R' for open arcs."""
    return "Ø" if is_diameter_sweep(sweep_deg) else "R"


def _ocp_catch_types() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = [ImportError, AttributeError, ValueError, TypeError, RuntimeError]
    try:
        from OCP.Standard import Standard_Failure
        types.append(Standard_Failure)
    except ImportError:
        return tuple(types)
    return tuple(types)


def obb_axes(shape) -> tuple[np.ndarray, np.ndarray, np.ndarray, tuple[float, float, float]] | None:
    """Compute oriented bounding box principal axes (e0, e1, e2) ordered by descending span
    (s0 >= s1 >= s2) with deterministic positive-dominant sign and right-handed frame."""
    try:
        from OCP.Bnd import Bnd_OBB
        from OCP.BRepBndLib import BRepBndLib

        obb = Bnd_OBB()
        fn = getattr(BRepBndLib, "AddOBB_s", None) or BRepBndLib.AddOBB
        fn(shape, obb, True, True, True)
        if obb.IsVoid():
            return None
        dirs = [obb.XDirection(), obb.YDirection(), obb.ZDirection()]
        spans = [2.0 * obb.XHSize(), 2.0 * obb.YHSize(), 2.0 * obb.ZHSize()]
        pairs = sorted(
            [(spans[i], np.array([dirs[i].X(), dirs[i].Y(), dirs[i].Z()], dtype=float)) for i in range(3)],
            key=lambda x: -x[0],
        )
        e0 = _n(pairs[0][1])
        e1 = _n(pairs[1][1])
        # Canonical deterministic sign: largest-magnitude coordinate positive
        if e0[int(np.argmax(np.abs(e0)))] < 0:
            e0 = -e0
        if e1[int(np.argmax(np.abs(e1)))] < 0:
            e1 = -e1
        e2 = _n(np.cross(e0, e1))
        e1 = _n(np.cross(e2, e0))
        return e0, e1, e2, (float(pairs[0][0]), float(pairs[1][0]), float(pairs[2][0]))
    except _ocp_catch_types() as exc:
        log.warning("obb_axes degraded (%s: %s); falling back to AABB axes", type(exc).__name__, exc)
        return None


def planar_face_alignment(shape, frame_axes: tuple[np.ndarray, ...]) -> tuple[float | None, float]:
    """Return ``(aligned_planar_fraction, planar_share_of_total_area)`` measuring how much of
    ``shape``'s planar face area aligns with ``frame_axes`` (|n . ax| >= 0.985)."""
    try:
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.BRepGProp import BRepGProp
        from OCP.GeomAbs import GeomAbs_Plane
        from OCP.GProp import GProp_GProps
        from OCP.TopAbs import TopAbs_FACE
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopoDS import TopoDS

        total_area = 0.0
        planar_area = 0.0
        aligned_area = 0.0
        face_fn = getattr(TopoDS, "Face_s", None) or TopoDS.Face
        surf_fn = getattr(BRepGProp, "SurfaceProperties_s", None) or BRepGProp.SurfaceProperties
        exp = TopExp_Explorer(shape, TopAbs_FACE)
        while exp.More():
            f = face_fn(exp.Current())
            props = GProp_GProps()
            surf_fn(f, props)
            area = max(float(props.Mass()), 0.0)
            total_area += area
            if area > 1e-6:
                surf = BRepAdaptor_Surface(f, False)
                if surf.GetType() == GeomAbs_Plane:
                    d = surf.Plane().Axis().Direction()
                    n = np.array([d.X(), d.Y(), d.Z()], dtype=float)
                    planar_area += area
                    if max(abs(float(n @ ax)) for ax in frame_axes) >= 0.985:
                        aligned_area += area
            exp.Next()
        if planar_area <= 1e-6:
            return None, 0.0
        return aligned_area / planar_area, (planar_area / total_area if total_area > 1e-6 else 0.0)
    except _ocp_catch_types() as exc:
        log.warning("planar_face_alignment degraded (%s: %s)", type(exc).__name__, exc)
        return None, 0.0


def _filter_iso_clutter(polylines: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    """Suppress tiny faceted micro-fragments and exact duplicate strokes on smooth isometric views."""
    if not polylines:
        return polylines
    all_pts = [p for pl in polylines for p in pl]
    if not all_pts:
        return polylines
    xs = [p[0] for p in all_pts]
    ys = [p[1] for p in all_pts]
    diag = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
    min_len = min(0.25, max(0.05, 0.0015 * diag))
    kept: list[list[tuple[float, float]]] = []
    seen_segs: set[tuple[int, int, int, int]] = set()
    for pl in polylines:
        total = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pl, pl[1:]))
        if total < min_len:
            continue
        if len(pl) == 2:
            a, b = pl[0], pl[1]
            ka = (round(a[0] * 20), round(a[1] * 20))
            kb = (round(b[0] * 20), round(b[1] * 20))
            key = (ka[0], ka[1], kb[0], kb[1]) if ka <= kb else (kb[0], kb[1], ka[0], ka[1])
            if key in seen_segs:
                continue
            seen_segs.add(key)
        kept.append(pl)
    return kept or polylines


def _discretize(edge, view: View | None = None) -> tuple[list[tuple[float, float]], tuple[float, float, float] | None, bool]:
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line

    c = BRepAdaptor_Curve(edge)
    t0, t1 = c.FirstParameter(), c.LastParameter()
    typ = c.GetType()
    if typ == GeomAbs_Line:
        p0, p1 = c.Value(t0), c.Value(t1)
        return [(p0.X(), p0.Y()), (p1.X(), p1.Y())], None, True
    circle = None
    if typ == GeomAbs_Circle and abs((t1 - t0) - 2 * math.pi) < 1e-6:
        circ = c.Circle()
        loc = circ.Location()
        # HLRBRep_HLRToShape outputs 2D shapes already in projected view coordinates (z=0).
        circle = (loc.X(), loc.Y(), circ.Radius())
    pts: list[tuple[float, float]] = []
    disc = GCPnts_QuasiUniformDeflection(c, 0.01)
    if disc.IsDone() and disc.NbPoints() >= 2:
        for i in range(1, disc.NbPoints() + 1):
            p = disc.Value(i)
            pts.append((p.X(), p.Y()))
    else:
        for i in range(33):
            p = c.Value(t0 + (t1 - t0) * i / 32)
            pts.append((p.X(), p.Y()))
    # outlines of cylinders can come back as splines: treat collinear ones as lines
    if len(pts) >= 2 and circle is None:
        (ax, ay), (bx, by) = pts[0], pts[-1]
        L = math.hypot(bx - ax, by - ay)
        if L > 1e-6 and all(abs((bx - ax) * (py - ay) - (by - ay) * (px - ax)) / L < 1e-4 for px, py in pts):
            return [pts[0], pts[-1]], None, True
    return pts, circle, False


def _to_edge(s):
    from OCP.TopoDS import TopoDS

    f = getattr(TopoDS, "Edge_s", None) or TopoDS.Edge  # OCP 7.7 vs 7.8
    return f(s)


def _edges(shape):
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer

    if shape is None or shape.IsNull():
        return
    ex = TopExp_Explorer(shape, TopAbs_EDGE)
    while ex.More():
        yield _to_edge(ex.Current())
        ex.Next()


MAX_SMOOTH_FACET_FACES = 20000
MAX_SMOOTH_FACET_EDGES = 60000
_FACET_TOPOLOGY_CACHE: dict[int, tuple[object, dict[int, list[tuple[bool, np.ndarray | None]]], dict[int, tuple[tuple[float, float, float], tuple[float, float, float]]]]] = {}


def _extract_facet_topology(shape, max_faces: int, max_edges: int):
    """Extract and cache per-shape face-adjacency normals and straight 3D edge endpoints."""
    cached = _FACET_TOPOLOGY_CACHE.get(id(shape))
    if cached is not None and cached[0] is shape:
        return cached[1], cached[2]

    from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Line, GeomAbs_Plane
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    try:
        from OCP.TopTools import TopTools_IndexedMapOfShape
    except ImportError:  # OCP 7.8+
        from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as TopTools_IndexedMapOfShape

    to_face = getattr(TopoDS, "Face_s", None) or TopoDS.Face
    emap = TopTools_IndexedMapOfShape()
    edge_obj: dict[int, object] = {}
    edge_faces: dict[int, list[tuple[bool, np.ndarray | None]]] = {}
    face_count = 0

    fex = TopExp_Explorer(shape, TopAbs_FACE)
    while fex.More():
        face_count += 1
        if face_count > max_faces:
            log.warning("_smooth_facet_segments aborted: face count %d exceeds cap %d", face_count, max_faces)
            return None, None
        face = to_face(fex.Current())
        surf = BRepAdaptor_Surface(face, True)
        is_plane = surf.GetType() == GeomAbs_Plane
        nrm: np.ndarray | None = None
        if is_plane:
            d = surf.Plane().Axis().Direction()
            nrm = np.array([d.X(), d.Y(), d.Z()], dtype=float)
            if face.Orientation() == TopAbs_REVERSED:
                nrm = -nrm
            nrm = _n(nrm)
        eex = TopExp_Explorer(face, TopAbs_EDGE)
        seen_e: set[int] = set()
        while eex.More():
            ed = _to_edge(eex.Current())
            eid = emap.Add(ed)
            if eid not in seen_e:
                seen_e.add(eid)
                if eid not in edge_obj:
                    if len(edge_obj) >= max_edges:
                        log.warning("_smooth_facet_segments aborted: edge count exceeds cap %d", max_edges)
                        return None, None
                    edge_obj[eid] = ed
                edge_faces.setdefault(eid, []).append((is_plane, nrm))
            eex.Next()
        fex.Next()

    line_pts: dict[int, tuple[tuple[float, float, float], tuple[float, float, float]]] = {}
    ocp_errs = _ocp_catch_types()
    for eid, ed in edge_obj.items():
        if len(edge_faces.get(eid, ())) < 2:
            continue  # curved-surface seam edges are never suppressed or kept-faceted lines
        try:
            c = BRepAdaptor_Curve(ed)
            if c.GetType() != GeomAbs_Line:
                continue
            p0 = c.Value(c.FirstParameter())
            p1 = c.Value(c.LastParameter())
            line_pts[eid] = ((p0.X(), p0.Y(), p0.Z()), (p1.X(), p1.Y(), p1.Z()))
        except ocp_errs:
            continue

    if len(_FACET_TOPOLOGY_CACHE) >= 16:
        _FACET_TOPOLOGY_CACHE.clear()
    _FACET_TOPOLOGY_CACHE[id(shape)] = (shape, edge_faces, line_pts)
    return edge_faces, line_pts


def _smooth_facet_segments(
    shape,
    view: View,
    angle_deg: float = 15.0,
    *,
    max_faces: int = MAX_SMOOTH_FACET_FACES,
    max_edges: int = MAX_SMOOTH_FACET_EDGES,
):
    """Identify projected 2D segments of smooth planar-to-planar facet creases (dihedral angle
    < ``angle_deg``) that are not view silhouettes, plus kept sharp/silhouette edges.

    Returns ``(suppressed, kept_front, kept_all)``. Returns empty tuples immediately when the
    budget is exceeded or for true analytic B-rep models that have no smooth planar facet edges.
    """
    edge_faces, line_pts = _extract_facet_topology(shape, max_faces, max_edges)
    if edge_faces is None or line_pts is None:
        return (), (), ()

    cos_thr = math.cos(math.radians(angle_deg))
    z = view.zdir
    suppressed_ids: set[int] = set()
    for eid, flist in edge_faces.items():
        if len(flist) != 2:
            continue
        (p1, n1), (p2, n2) = flist
        if not (p1 and p2 and n1 is not None and n2 is not None):
            continue
        if float(np.dot(n1, n2)) <= cos_thr:
            continue
        # Preserve silhouette edges where adjacent faces straddle the view horizon
        d1, d2 = float(np.dot(n1, z)), float(np.dot(n2, z))
        if (d1 > 1e-4 and d2 > 1e-4) or (d1 < -1e-4 and d2 < -1e-4):
            suppressed_ids.add(eid)

    if not suppressed_ids:
        return (), (), ()

    suppressed: list[tuple[float, float, float, float]] = []
    kept_front: list[tuple[float, float, float, float]] = []
    kept_all: list[tuple[float, float, float, float]] = []

    for eid, (p0_3d, p1_3d) in line_pts.items():
        flist = edge_faces.get(eid, ())
        # Seam edges on curved surfaces (len(flist) < 2) are intentionally skipped;
        # suppressed_ids only holds len(flist) == 2 edges.
        if len(flist) < 2:
            continue
        q0 = view.project(p0_3d)
        q1 = view.project(p1_3d)
        if math.hypot(q1[0] - q0[0], q1[1] - q0[1]) < 1e-4:
            continue
        seg = (q0[0], q0[1], q1[0], q1[1])
        if eid in suppressed_ids:
            suppressed.append(seg)
        else:
            kept_all.append(seg)
            if any((not is_p) or (n is not None and float(np.dot(n, z)) > -1e-4) for is_p, n in flist):
                kept_front.append(seg)
    return suppressed, kept_front, kept_all


class _SegGrid:
    """2D AABB spatial hash grid for fast collinear segment-coverage queries."""

    def __init__(self, segs=(), cell: float = 10.0) -> None:
        self.cell = cell
        self.cells: dict[tuple[int, int], list[tuple[float, float, float, float]]] = {}
        self.overflow: list[tuple[float, float, float, float]] = []
        for s in segs:
            self.add(s)

    def add(self, seg: tuple[float, float, float, float]) -> None:
        x1, y1, x2, y2 = seg
        ix0 = int(math.floor(min(x1, x2) / self.cell))
        ix1 = int(math.floor(max(x1, x2) / self.cell))
        iy0 = int(math.floor(min(y1, y2) / self.cell))
        iy1 = int(math.floor(max(y1, y2) / self.cell))
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 16:
            self.overflow.append(seg)
            return
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                self.cells.setdefault((ix, iy), []).append(seg)

    def query(self, lo_x: float, lo_y: float, hi_x: float, hi_y: float):
        ix0 = int(math.floor(lo_x / self.cell))
        ix1 = int(math.floor(hi_x / self.cell))
        iy0 = int(math.floor(lo_y / self.cell))
        iy1 = int(math.floor(hi_y / self.cell))
        seen: set[int] = set()
        for s in self.overflow:
            sid = id(s)
            if sid not in seen:
                seen.add(sid)
                yield s
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                for s in self.cells.get((ix, iy), ()):
                    sid = id(s)
                    if sid not in seen:
                        seen.add(sid)
                        yield s


def _seg_covered_by(p0: tuple[float, float], p1: tuple[float, float],
                    segs, tol: float = 5e-3) -> bool:
    """True when straight 2D segment ``p0->p1`` lies collinearly inside the union of ``segs``."""
    ax, ay = p0
    bx, by = p1
    dx, dy = bx - ax, by - ay
    L = math.hypot(dx, dy)
    if L < 1e-6:
        return False
    ux, uy = dx / L, dy / L
    lo_x, hi_x = min(ax, bx) - tol, max(ax, bx) + tol
    lo_y, hi_y = min(ay, by) - tol, max(ay, by) + tol
    cand_segs = segs.query(lo_x, lo_y, hi_x, hi_y) if isinstance(segs, _SegGrid) else segs
    intervals: list[tuple[float, float]] = []
    for x1, y1, x2, y2 in cand_segs:
        if max(x1, x2) < lo_x or min(x1, x2) > hi_x:
            continue
        if max(y1, y2) < lo_y or min(y1, y2) > hi_y:
            continue
        if abs((x1 - ax) * uy - (y1 - ay) * ux) > tol:
            continue
        if abs((x2 - ax) * uy - (y2 - ay) * ux) > tol:
            continue
        t1 = (x1 - ax) * ux + (y1 - ay) * uy
        t2 = (x2 - ax) * ux + (y2 - ay) * uy
        s_lo, s_hi = (t1, t2) if t1 <= t2 else (t2, t1)
        if s_hi < -tol or s_lo > L + tol:
            continue
        if s_lo <= tol and s_hi >= L - tol:
            return True
        intervals.append((s_lo, s_hi))
    if not intervals:
        return False
    intervals.sort()
    cur_lo, cur_hi = intervals[0]
    if cur_lo > tol:
        return False
    for s_lo, s_hi in intervals[1:]:
        if s_lo > cur_hi + 2.0 * tol:
            return False
        if s_hi > cur_hi:
            cur_hi = s_hi
        if cur_hi >= L - tol:
            return True
    return cur_hi >= L - tol


def project_view(shape, name: str, A, V, hidden: bool = True, smooth_angle_deg: float = 15.0) -> View:
    """Run exact HLR for one view. `shape` is an OCP TopoDS_Shape.

    Planar-to-planar facet creases with dihedral angle below ``smooth_angle_deg`` (e.g.
    polygonized circular arcs in extruded STEP solids) are suppressed unless they form a
    view silhouette, keeping true sharp corners and cylindrical outlines intact.
    """
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.HLRAlgo import HLRAlgo_Projector
    from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape

    x, y, z = frame_for(name, A, V)
    algo = HLRBRep_Algo()
    algo.Add(shape)
    algo.Projector(HLRAlgo_Projector(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(*z), gp_Dir(*x))))
    algo.Update()
    algo.Hide()
    out = HLRBRep_HLRToShape(algo)
    view = View(name=name, xdir=x, ydir=y, zdir=z)
    suppressed, kept_front, kept_all = (
        _smooth_facet_segments(shape, view, smooth_angle_deg) if smooth_angle_deg > 0.0 else ((), (), ())
    )
    sup_grid = _SegGrid(suppressed) if suppressed else None
    kept_front_grid = _SegGrid(kept_front) if kept_front else ()
    kept_all_grid = _SegGrid(kept_all) if kept_all else ()
    vis_line_grid = _SegGrid()
    for comp, vis, is_outline in ((out.VCompound(), True, False), (out.OutLineVCompound(), True, True),
                                  (out.HCompound(), False, False), (out.OutLineHCompound(), False, True)):
        if not vis and not hidden:
            continue
        for e in _edges(comp):
            pts, circ, straight = _discretize(e, view)
            if len(pts) < 2:
                continue
            if not is_outline and straight and sup_grid is not None:
                kept = kept_front_grid if vis else kept_all_grid
                if _seg_covered_by(pts[0], pts[-1], sup_grid) and not _seg_covered_by(pts[0], pts[-1], kept):
                    continue
                if not vis and view.lines_v and _seg_covered_by(pts[0], pts[-1], vis_line_grid):
                    continue
            (view.visible if vis else view.hidden).append(pts)
            if circ:
                view.circles.append(ViewCircle(circ[0], circ[1], circ[2], vis))
            if vis and straight:
                seg = (pts[0][0], pts[0][1], pts[1][0], pts[1][1])
                view.lines_v.append(seg)
                vis_line_grid.add(seg)
    if name == "iso":
        view.visible = _filter_iso_clutter(view.visible)
    hull_pts = [p for pl in view.visible + view.hidden for p in pl]
    for c in view.circles:
        hull_pts.append((c.cx - c.r, c.cy - c.r))
        hull_pts.append((c.cx + c.r, c.cy + c.r))
    if hull_pts:
        xs = [p[0] for p in hull_pts]
        ys = [p[1] for p in hull_pts]
        view.bbox = (min(xs), min(ys), max(xs), max(ys))
    return view


def exact_bbox(shape):
    try:
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib

        box = Bnd_Box()
        f = getattr(BRepBndLib, "AddOptimal_s", None) or BRepBndLib.AddOptimal
        f(shape, box, False, False)
        a, b = box.CornerMin(), box.CornerMax()
        return (a.X(), a.Y(), a.Z(), b.X(), b.Y(), b.Z())
    except _ocp_catch_types() as exc:
        log.warning("exact_bbox unavailable (%s: %s)", type(exc).__name__, exc)
        return None


def find_circle(view: View, cx: float, cy: float, r: float, tol: float = 0.05) -> ViewCircle | None:
    best = None
    for c in view.circles:
        if abs(c.r - r) <= tol and math.hypot(c.cx - cx, c.cy - cy) <= tol + 1e-6:
            if best is None or (c.visible and not best.visible):
                best = c
    return best
