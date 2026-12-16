"""Low-level OCCT helpers (via OCP). Everything that touches OCP directly lives here
or in the recognizers, so the rest of the module works on plain numpy data.

Face numbering: face id ``i`` is index ``i + 1`` of ``TopExp.MapShapes(shape, FACE)``
on the shape returned by :func:`load_step`. That order is the B-rep traversal order
and is deterministic for a given file. The viewer (GLB node ``face_<i>``) and the
drawing module use the same numbering through :func:`face_list`.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepGProp import BRepGProp
from OCP.BRepLProp import BRepLProp_SLProps
from OCP.BRepTools import BRepTools
from OCP.Bnd import Bnd_Box
from OCP.GCPnts import GCPnts_AbscissaPoint, GCPnts_UniformAbscissa
from OCP.GeomAbs import (
    GeomAbs_Circle,
    GeomAbs_Cone,
    GeomAbs_Cylinder,
    GeomAbs_Line,
    GeomAbs_Plane,
    GeomAbs_Sphere,
    GeomAbs_Torus,
)
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt, gp_Pnt2d
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.TopAbs import (
    TopAbs_EDGE,
    TopAbs_FACE,
    TopAbs_IN,
    TopAbs_ON,
    TopAbs_REVERSED,
    TopAbs_SOLID,
    TopAbs_VERTEX,
)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS

log = logging.getLogger(__name__)

try:  # OCP < 7.8
    from OCP.TopTools import TopTools_IndexedMapOfShape
except ImportError:  # OCP 7.8+: NCollection templates live in OCP.collections
    from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as TopTools_IndexedMapOfShape

# TopoDS downcasts: static `_s` methods before OCP 7.8, namespace functions after
def _resolve_downcast(name: str):
    for attr in (f"{name}_s", name):
        fn = getattr(TopoDS, attr, None)
        if fn is not None and callable(fn):
            return fn
    raise ImportError(f"OCP TopoDS has no callable downcast {name}_s or {name}")


_FACE = _resolve_downcast("Face")
_EDGE = _resolve_downcast("Edge")
_VERTEX = _resolve_downcast("Vertex")
_WIRE = _resolve_downcast("Wire")

try:
    from OCP.Standard import Standard_Failure as _OcctFailure

    if not (isinstance(_OcctFailure, type) and issubclass(_OcctFailure, BaseException)):
        raise ImportError
except ImportError:
    _OcctFailure = RuntimeError

_OCC_WIRE_ERRORS: tuple[type[BaseException], ...] = (AttributeError, TypeError, ValueError, RuntimeError, _OcctFailure)

ANG_TOL = 1e-4  # rad, for parallel / perpendicular tests
LIN_TOL = 1e-3  # mm


# ---------------------------------------------------------------- vectors

def vec(p) -> np.ndarray:
    return np.array([p.X(), p.Y(), p.Z()], dtype=float)


def unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def canon_dir(d: np.ndarray) -> np.ndarray:
    """Direction with a fixed sign: first significant component positive."""
    d = unit(np.asarray(d, dtype=float))
    for c in d:
        if abs(c) > 1e-6:
            return d if c > 0 else -d
    return d


def _valid_vec(v: np.ndarray | None) -> bool:
    return v is not None and bool(np.all(np.isfinite(v))) and float(np.linalg.norm(v)) > 1e-12


def parallel(a: np.ndarray | None, b: np.ndarray | None, tol: float = ANG_TOL) -> bool:
    if not _valid_vec(a) or not _valid_vec(b):
        return False
    return float(np.linalg.norm(np.cross(unit(a), unit(b)))) < tol


def perpendicular(a: np.ndarray | None, b: np.ndarray | None, tol: float = ANG_TOL) -> bool:
    if not _valid_vec(a) or not _valid_vec(b):
        return False
    return abs(float(np.dot(unit(a), unit(b)))) < tol


def angle_between(a: np.ndarray | None, b: np.ndarray | None) -> float:
    if not _valid_vec(a) or not _valid_vec(b):
        raise ValueError("angle_between requires non-zero finite vectors")
    c = float(np.clip(np.dot(unit(a), unit(b)), -1.0, 1.0))
    return math.acos(c)


@dataclass(frozen=True)
class AxisLine:
    """An infinite line with canonical direction and the point closest to the origin."""

    d: tuple[float, float, float]
    p0: tuple[float, float, float]

    @staticmethod
    def make(direction: np.ndarray, point: np.ndarray) -> "AxisLine":
        d = canon_dir(direction)
        p = np.asarray(point, dtype=float)
        p0 = p - np.dot(p, d) * d
        return AxisLine(tuple(float(x) for x in d), tuple(float(x) for x in p0))

    @property
    def dv(self) -> np.ndarray:
        return np.array(self.d)

    @property
    def pv(self) -> np.ndarray:
        return np.array(self.p0)

    def same(self, other: "AxisLine", tol: float = LIN_TOL) -> bool:
        return parallel(self.dv, other.dv) and float(np.linalg.norm(self.pv - other.pv)) < tol

    def t(self, p: np.ndarray) -> float:
        return float(np.dot(np.asarray(p) - self.pv, self.dv))

    def at(self, t: float) -> np.ndarray:
        return self.pv + t * self.dv

    def radial(self, p: np.ndarray) -> np.ndarray:
        q = np.asarray(p) - self.pv
        return q - np.dot(q, self.dv) * self.dv


# ---------------------------------------------------------------- shape queries

def _uncovered_triangulation_faces(shape) -> int:
    from OCP.TopLoc import TopLoc_Location

    uncovered = 0
    for f in face_list(shape):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        if tri is not None and tri.NbNodes() > 0:
            continue
        has_surf = False
        try:
            has_surf = BRep_Tool.Surface_s(f) is not None
        except _OCC_WIRE_ERRORS as exc:
            log.debug("Surface lookup failed while checking triangulation coverage: %s", exc)
        if not has_surf:
            uncovered += 1
    return uncovered


def bbox(shape) -> tuple[np.ndarray, np.ndarray]:
    box = Bnd_Box()
    try:
        BRepBndLib.AddOptimal_s(shape, box, False, False)
    except Exception:  # older OCP
        BRepBndLib.Add_s(shape, box)
    if box.IsVoid():  # mesh-only faces have no surface: bound the triangulation instead
        box = Bnd_Box()
        BRepBndLib.Add_s(shape, box, True)
        if not box.IsVoid():
            uncovered = _uncovered_triangulation_faces(shape)
            if uncovered:
                raise ValueError(f"triangulation-only bounding box leaves {uncovered} face(s) unmeshed")
    if box.IsVoid():
        raise ValueError("the model has no measurable geometry (empty bounding box)")
    lo, hi = vec(box.CornerMin()), vec(box.CornerMax())
    if not (bool(np.all(np.isfinite(lo))) and bool(np.all(np.isfinite(hi)))):
        raise ValueError("the model bounding box has non-finite coordinates")
    return lo, hi


def mesh_only_share(shape) -> float:
    """Share of faces that carry only a triangulation (no exact surface), as in the
    tessellated ('-tg') AP242 variants."""
    faces = face_list(shape)
    if not faces:
        return 0.0
    bare = 0
    for f in faces:
        try:
            if BRep_Tool.Surface_s(f) is None:
                bare += 1
        except Exception:
            bare += 1
    return bare / len(faces)


def mesh_volume(shape) -> float:
    """Enclosed volume from the triangulation (divergence theorem); 0 if there is none."""
    from OCP.TopLoc import TopLoc_Location

    total = 0.0
    for f in face_list(shape):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        pts = [vec(tri.Node(i).Transformed(trsf)) for i in range(1, tri.NbNodes() + 1)]
        rev = f.Orientation() == TopAbs_REVERSED
        for k in range(1, tri.NbTriangles() + 1):
            t = tri.Triangle(k)
            a, b, c = t.Value(1), t.Value(2), t.Value(3)
            p, q, r = pts[a - 1], pts[b - 1], pts[c - 1]
            v = float(np.dot(p, np.cross(q, r))) / 6.0
            total += -v if rev else v
    return abs(total)


def volume(shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return float(props.Mass())


def area_and_centroid(shape) -> tuple[float, np.ndarray]:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return float(props.Mass()), vec(props.CentreOfMass())


def edge_length(edge) -> float:
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    return float(props.Mass())


def count_solids(shape) -> int:
    n = 0
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        n += 1
        exp.Next()
    return n


def face_list(shape) -> list:
    """All faces in the canonical order. ``face_list(s)[i]`` is face id ``i``."""
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    return [_FACE(fmap.FindKey(i)) for i in range(1, fmap.Extent() + 1)]


def sub_shapes(shape, kind) -> list:
    out = []
    exp = TopExp_Explorer(shape, kind)
    while exp.More():
        out.append(exp.Current())
        exp.Next()
    return out


def vertices_of(shape) -> list[np.ndarray]:
    return [vec(BRep_Tool.Pnt_s(_VERTEX(v))) for v in sub_shapes(shape, TopAbs_VERTEX)]


def _arc_length_midpoint(c: BRepAdaptor_Curve, length: float) -> np.ndarray:
    a, b = c.FirstParameter(), c.LastParameter()
    if length <= 1e-12:
        return vec(c.Value(0.5 * (a + b)))
    try:
        ab = GCPnts_AbscissaPoint(c, 0.5 * length, a)
        if ab.IsDone():
            return vec(c.Value(ab.Parameter()))
        log.warning("GCPnts_AbscissaPoint midpoint did not converge; falling back to parameter midpoint")
    except Exception as exc:
        log.warning("GCPnts_AbscissaPoint midpoint failed (%s); falling back to parameter midpoint", exc)
    return vec(c.Value(0.5 * (a + b)))


def _curve_samples(c: BRepAdaptor_Curve, length: float, n: int) -> list[np.ndarray]:
    n = int(n)
    if n <= 0:
        return []
    a, b = c.FirstParameter(), c.LastParameter()
    if n == 1:
        return [_arc_length_midpoint(c, length)]
    denom = max(1, n - 1)
    if length <= 1e-12:
        return [vec(c.Value(a + (b - a) * j / denom)) for j in range(n)]
    try:
        ua = GCPnts_UniformAbscissa(c, n)
        if ua.IsDone() and ua.NbPoints() == n:
            return [vec(c.Value(ua.Parameter(j))) for j in range(1, n + 1)]
        pts: list[np.ndarray] = []
        for j in range(n):
            ab = GCPnts_AbscissaPoint(c, length * j / denom, a)
            if not ab.IsDone():
                raise RuntimeError("GCPnts_AbscissaPoint did not converge")
            pts.append(vec(c.Value(ab.Parameter())))
        return pts
    except Exception as exc:
        log.warning("arc-length curve resampling failed (%s); falling back to uniform parameter spacing", exc)
    return [vec(c.Value(a + (b - a) * j / denom)) for j in range(n)]


def edge_samples(edge, n: int = 9) -> list[np.ndarray]:
    e = _EDGE(edge)
    n = int(n)
    if BRep_Tool.Degenerated_s(e) or n <= 0:
        return []
    c = BRepAdaptor_Curve(e)
    return _curve_samples(c, edge_length(e), n)


def classify_point(face, p: np.ndarray, tol: float = 1e-4) -> str:
    st = BRepClass_FaceClassifier(face, gp_Pnt(*map(float, p)), tol).State()
    if st == TopAbs_IN:
        return "in"
    if st == TopAbs_ON:
        return "on"
    return "out"


def ray_blocked(shape, origin: np.ndarray, direction: np.ndarray | None, start: float = 1e-2) -> bool:
    """True if the ray origin + s*direction (s > start) hits the shape."""
    if not _valid_vec(direction):
        return False
    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(shape, 1e-6)
    d = unit(direction)
    inter.Perform(gp_Lin(gp_Pnt(*map(float, origin)), gp_Dir(*map(float, d))), start, 1e9)
    return inter.NbPnt() > 0


def ray_backing_plane(shape, origin: np.ndarray, direction: np.ndarray | None, start: float = 1e-2) -> float | None:
    """Distance along the ray to the first face it meets when that face is a plane
    square to the ray (the face behind a pocket floor); None when the first face is
    curved or slanted, or nothing is hit."""
    if not _valid_vec(direction):
        return None
    inter = IntCurvesFace_ShapeIntersector()
    inter.Load(shape, 1e-6)
    d = unit(direction)
    inter.Perform(gp_Lin(gp_Pnt(*map(float, origin)), gp_Dir(*map(float, d))), start, 1e9)
    if inter.NbPnt() == 0:
        return None
    i = min(range(1, inter.NbPnt() + 1), key=lambda k: inter.WParameter(k))
    ad = BRepAdaptor_Surface(inter.Face(i))
    if ad.GetType() != GeomAbs_Plane:
        return None
    ax = ad.Plane().Axis().Direction()
    if abs(abs(ax.X() * d[0] + ax.Y() * d[1] + ax.Z() * d[2]) - 1.0) > 1e-6:
        return None
    return float(inter.WParameter(i))


# ---------------------------------------------------------------- face records

@dataclass
class EdgeRec:
    idx: int
    length: float
    kind: str  # line / circle / other / degenerate
    mid: np.ndarray | None
    circle_axis: AxisLine | None = None
    circle_radius: float | None = None
    direction: np.ndarray | None = None  # unit direction for lines
    samples: list[np.ndarray] = field(default_factory=list)
    faces: list[int] = field(default_factory=list)


@dataclass
class FaceRec:
    idx: int
    face: object
    stype: str  # plane / cylinder / cone / torus / sphere / other
    area: float
    centroid: np.ndarray
    normal: np.ndarray | None  # outward normal at the interior point (None when undefined)
    point: np.ndarray  # a point inside the face
    edges: list[int] = field(default_factory=list)
    outer_edges: list[int] = field(default_factory=list)
    vertices: list[np.ndarray] = field(default_factory=list)
    # analytic parameters
    axis: AxisLine | None = None  # cylinder / cone / torus / sphere(center on axis None)
    radius: float = 0.0  # cylinder radius, cone ref radius, torus major radius, sphere radius
    minor_radius: float = 0.0
    semi_angle: float = 0.0
    concave: bool | None = False  # material outside the surface (holes, inner fillets); None if normal undefined
    t_range: tuple[float, float] = (0.0, 0.0)  # axial extent along `axis`
    r_range: tuple[float, float] = (0.0, 0.0)  # cone radius range
    u_span: float = 0.0
    center: np.ndarray | None = None  # sphere center
    plane_d: float | None = None  # plane: dot(normal, point) when normal is defined
    normal_undefined: bool = False
    interior_unknown: bool = False
    outer_wire_error: str | None = None


def _normal(ad: BRepAdaptor_Surface, face, u: float, v: float) -> np.ndarray | None:
    props = BRepLProp_SLProps(ad, u, v, 1, 1e-6)
    if not props.IsNormalDefined():
        return None
    n = vec(props.Normal())
    if face.Orientation() == TopAbs_REVERSED:
        n = -n
    return unit(n)


def _interior_uv(face, ad) -> tuple[float, float] | None:
    u0, u1 = ad.FirstUParameter(), ad.LastUParameter()
    v0, v1 = ad.FirstVParameter(), ad.LastVParameter()
    um, vm = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
    candidates = [(um, vm)]
    n = 7
    for i in range(1, n + 1):
        for j in range(1, n + 1):
            candidates.append((u0 + (u1 - u0) * i / (n + 1), v0 + (v1 - v0) * j / (n + 1)))
    for u, v in candidates:
        st = BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-7).State()
        if st == TopAbs_IN:
            return u, v
    return None


def interior_points(face, n: int = 5) -> list[np.ndarray]:
    """Points inside a face on an n x n grid of its parameter box (for tests that one
    point can get wrong: a ray that happens to leave through a bore)."""
    ad = BRepAdaptor_Surface(face, True)
    u0, u1 = ad.FirstUParameter(), ad.LastUParameter()
    v0, v1 = ad.FirstVParameter(), ad.LastVParameter()
    out = []
    for i in range(1, n + 1):
        for j in range(1, n + 1):
            u, v = u0 + (u1 - u0) * i / (n + 1), v0 + (v1 - v0) * j / (n + 1)
            if BRepClass_FaceClassifier(face, gp_Pnt2d(u, v), 1e-7).State() == TopAbs_IN:
                out.append(vec(ad.Value(u, v)))
    return out


def build_records(shape) -> tuple[list[FaceRec], dict[int, EdgeRec]]:
    faces = face_list(shape)
    emap = TopTools_IndexedMapOfShape()
    vmap = TopTools_IndexedMapOfShape()
    vcache: dict[int, np.ndarray] = {}
    edges: dict[int, EdgeRec] = {}
    edge_faces_seen: dict[int, set[int]] = {}
    recs: list[FaceRec] = []
    for i, f in enumerate(faces):
        ad = BRepAdaptor_Surface(f, True)
        st = ad.GetType()
        area, cen = area_and_centroid(f)
        uv = _interior_uv(f, ad)
        interior_unknown = uv is None
        u0, u1 = ad.FirstUParameter(), ad.LastUParameter()
        v0, v1 = ad.FirstVParameter(), ad.LastVParameter()
        if uv is None:
            log.warning("face %d: no TopAbs_IN interior UV sample found; marking interior_unknown", i)
            p = cen
            # A plane's normal is constant over the surface even without an in-face UV sample;
            # curved surfaces must leave normal undefined because normal varies with (u, v).
            if st == GeomAbs_Plane:
                n = unit(vec(ad.Plane().Axis().Direction()))
                if f.Orientation() == TopAbs_REVERSED:
                    n = -n
            else:
                n = None
        else:
            u, v = uv
            p = vec(ad.Value(u, v))
            n = _normal(ad, f, u, v)
        normal_undef = n is None
        rec = FaceRec(
            idx=i,
            face=f,
            stype="other",
            area=area,
            centroid=cen,
            normal=n,
            point=p,
            concave=None if (normal_undef or interior_unknown) else False,
            plane_d=None,
            normal_undefined=normal_undef,
            interior_unknown=interior_unknown,
        )
        rec.u_span = u1 - u0
        if st == GeomAbs_Plane:
            rec.stype = "plane"
            if n is not None and not interior_unknown:
                rec.plane_d = float(np.dot(n, p))
        elif st == GeomAbs_Cylinder:
            cyl = ad.Cylinder()
            ax = cyl.Axis()
            rec.stype = "cylinder"
            rec.axis = AxisLine.make(vec(ax.Direction()), vec(ax.Location()))
            rec.radius = float(cyl.Radius())
        elif st == GeomAbs_Cone:
            cone = ad.Cone()
            ax = cone.Axis()
            rec.stype = "cone"
            rec.axis = AxisLine.make(vec(ax.Direction()), vec(ax.Location()))
            rec.radius = float(cone.RefRadius())
            rec.semi_angle = abs(float(cone.SemiAngle()))
        elif st == GeomAbs_Torus:
            tor = ad.Torus()
            ax = tor.Axis()
            rec.stype = "torus"
            rec.axis = AxisLine.make(vec(ax.Direction()), vec(ax.Location()))
            rec.radius = float(tor.MajorRadius())
            rec.minor_radius = float(tor.MinorRadius())
        elif st == GeomAbs_Sphere:
            sph = ad.Sphere()
            rec.stype = "sphere"
            rec.radius = float(sph.Radius())
            rec.center = vec(sph.Location())
        if rec.axis is not None:
            um = 0.5 * (u0 + u1)
            ts = [rec.axis.t(vec(ad.Value(um, vv))) for vv in (v0, v1)]
            rec.t_range = (min(ts), max(ts))
            rs = [float(np.linalg.norm(rec.axis.radial(vec(ad.Value(um, vv))))) for vv in (v0, v1)]
            rec.r_range = (min(rs), max(rs))
            if n is not None and not interior_unknown:
                radial = rec.axis.radial(p)
                if rec.stype == "torus":
                    # concave if the normal points toward the tube's center circle
                    rn = unit(radial)
                    tube_c = rec.axis.at(rec.axis.t(p)) + rn * rec.radius
                    rec.concave = float(np.dot(n, p - tube_c)) < 0
                else:
                    rec.concave = float(np.dot(n, radial)) < 0
        elif rec.stype == "sphere" and rec.center is not None and n is not None and not interior_unknown:
            rec.concave = float(np.dot(n, p - rec.center)) < 0
        # edges
        rec_edges_seen: set[int] = set()
        for e in sub_shapes(f, TopAbs_EDGE):
            k = emap.Add(e)
            if k not in edges:
                edges[k] = _edge_rec(k, e)
                edge_faces_seen[k] = set()
            er = edges[k]
            fseen = edge_faces_seen[k]
            if i not in fseen:
                fseen.add(i)
                er.faces.append(i)
            if k not in rec_edges_seen:
                rec_edges_seen.add(k)
                rec.edges.append(k)
        try:
            ow = BRepTools.OuterWire_s(f)
            rec_outer_seen: set[int] = set()
            for e in sub_shapes(ow, TopAbs_EDGE):
                k = emap.FindIndex(e)
                if k and k not in rec_outer_seen:
                    rec_outer_seen.add(k)
                    rec.outer_edges.append(k)
        except _OCC_WIRE_ERRORS as exc:
            rec.outer_edges = []
            rec.outer_wire_error = f"{type(exc).__name__}: {exc}"
            log.warning("face %d: outer wire extraction failed (%s); leaving outer_edges empty", i, rec.outer_wire_error)
        v_seen: set[int] = set()
        verts: list[np.ndarray] = []
        for v in sub_shapes(f, TopAbs_VERTEX):
            vk = vmap.Add(v)
            if vk not in vcache:
                vcache[vk] = vec(BRep_Tool.Pnt_s(_VERTEX(v)))
            if vk not in v_seen:
                v_seen.add(vk)
                verts.append(vcache[vk])
        rec.vertices = verts
        recs.append(rec)
    return recs, edges


def _edge_rec(k: int, e) -> EdgeRec:
    edge = _EDGE(e)
    if BRep_Tool.Degenerated_s(edge):
        return EdgeRec(idx=k, length=0.0, kind="degenerate", mid=None)
    c = BRepAdaptor_Curve(edge)
    length = edge_length(edge)
    mid = _arc_length_midpoint(c, length)
    t = c.GetType()
    rec = EdgeRec(idx=k, length=length, kind="other", mid=mid)
    rec.samples = _curve_samples(c, length, 9)
    if t == GeomAbs_Line:
        rec.kind = "line"
        rec.direction = unit(rec.samples[-1] - rec.samples[0])
    elif t == GeomAbs_Circle:
        circ = c.Circle()
        ax = circ.Axis()
        rec.kind = "circle"
        rec.circle_axis = AxisLine.make(vec(ax.Direction()), vec(ax.Location()))
        rec.circle_radius = float(circ.Radius())
    return rec


def outer_wire_area(face) -> float:
    """Area enclosed by the outer wire of a planar face (holes filled in)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace

    ow = BRepTools.OuterWire_s(face)
    mk = BRepBuilderAPI_MakeFace(ow, True)
    if not mk.IsDone():
        return area_and_centroid(face)[0]
    return area_and_centroid(mk.Face())[0]


def neighbors(rec: FaceRec, edges: dict[int, EdgeRec]) -> set[int]:
    out: set[int] = set()
    for k in rec.edges:
        for j in edges[k].faces:
            if j != rec.idx:
                out.add(j)
    return out
