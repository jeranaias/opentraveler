"""Orthographic views by OCCT exact hidden-line removal (HLRBRep through OCP).

A view is defined by a right-handed frame (xdir, ydir, zdir) with zdir pointing
toward the viewer. Projected coordinates are (P.xdir, P.ydir), which is also how
feature locations are projected, so dimensions and geometry share one mapping.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

V3 = tuple[float, float, float]


def _n(v) -> np.ndarray:
    a = np.asarray(v, dtype=float)
    return a / (np.linalg.norm(a) or 1.0)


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
        z = _n(F + A + V)  # viewer front-right-top
        x = _n(np.cross(V, z))
        y = np.cross(z, x)
        return x, y, z
    else:
        raise ValueError(name)
    return x, y, np.cross(x, y)


def _discretize(edge) -> tuple[list[tuple[float, float]], tuple[float, float, float] | None, bool]:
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


def project_view(shape, name: str, A, V, hidden: bool = True) -> View:
    """Run exact HLR for one view. `shape` is an OCP TopoDS_Shape."""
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
    for comp, vis in ((out.VCompound(), True), (out.OutLineVCompound(), True),
                      (out.HCompound(), False), (out.OutLineHCompound(), False)):
        if not vis and not hidden:
            continue
        for e in _edges(comp):
            pts, circ, straight = _discretize(e)
            if len(pts) < 2:
                continue
            (view.visible if vis else view.hidden).append(pts)
            if circ:
                view.circles.append(ViewCircle(circ[0], circ[1], circ[2], vis))
            if vis and straight:
                view.lines_v.append((pts[0][0], pts[0][1], pts[1][0], pts[1][1]))
    allpts = [p for pl in view.visible + view.hidden for p in pl]
    if allpts:
        xs = [p[0] for p in allpts]
        ys = [p[1] for p in allpts]
        view.bbox = (min(xs), min(ys), max(xs), max(ys))
    if name != "iso":
        # exact extents: discretized arcs fall short of the true silhouette
        ex = exact_bbox(shape)
        if ex is not None:
            corners = [(a, b, c) for a in (ex[0], ex[3]) for b in (ex[1], ex[4]) for c in (ex[2], ex[5])]
            pr = [view.project(q) for q in corners]
            view.bbox = (min(p[0] for p in pr), min(p[1] for p in pr), max(p[0] for p in pr), max(p[1] for p in pr))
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
    except Exception:
        return None


def find_circle(view: View, cx: float, cy: float, r: float, tol: float = 0.05) -> ViewCircle | None:
    best = None
    for c in view.circles:
        if abs(c.r - r) <= tol and math.hypot(c.cx - cx, c.cy - cy) <= tol + 1e-6:
            if best is None or (c.visible and not best.visible):
                best = c
    return best
