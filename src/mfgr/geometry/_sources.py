"""Multi-source geometry ingestion: meshes (.stl, .obj, .glb, .3mf) and flat 2D
profiles (.dxf, .svg), plus CAD-space GLB helpers and circular-hole detection on meshes.

Every supported source produces a canonical ``PartGeometry`` (with ``model.glb`` for the
3D viewer) so downstream routing, inspection planning and drawing generation work uniformly
without denying drawings to mesh, faceted-STEP, DXF or SVG parts.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from mfgr.assembly.mesh import Mesh, read_glb, read_stl
from mfgr.model import BBox, Feature, FeatureKind, PartGeometry, StockKind, Vec3

log = logging.getLogger(__name__)

STEP_SUFFIXES = {".step", ".stp"}
MESH_SUFFIXES = {".stl", ".obj", ".glb", ".3mf"}
PROFILE_SUFFIXES = {".dxf", ".svg"}
SUPPORTED_SUFFIXES = STEP_SUFFIXES | MESH_SUFFIXES | PROFILE_SUFFIXES

PROFILE_JSON_NAME = "profile_2d.json"
DEFAULT_PROFILE_THICKNESS_MM = 3.0


def _v(a) -> Vec3:
    return Vec3(x=float(a[0]), y=float(a[1]), z=float(a[2]))


def _vr(a) -> Vec3:
    return Vec3(x=round(float(a[0]), 6) + 0.0, y=round(float(a[1]), 6) + 0.0, z=round(float(a[2]), 6) + 0.0)


def _up(x: float) -> float:
    return float(math.ceil(x - 1e-9))


# ---------------------------------------------------------------- CAD-space GLB I/O

def read_cad_glb(path: str | Path) -> Mesh:
    """Read a GLB into CAD part-space coordinates (mm).

    ``mfgr.geometry._glb.export_glb`` stores part-space Z-up coordinates in the vertex
    buffers and attaches a -90 deg X rotation on the root node ``part`` for Y-up viewers.
    When reading such a GLB back for CAD projection, undo that display transform so vertex
    coordinates match ``PartGeometry.bbox`` exactly.
    """
    p = Path(path)
    data = p.read_bytes()
    magic, _ver, _len = struct.unpack("<III", data[:12])
    if magic != 0x46546C67:
        raise ValueError(f"{path}: not a GLB file")
    off, gltf = 12, None
    while off < len(data):
        clen, ctype = struct.unpack("<II", data[off:off + 8])
        if ctype == 0x4E4F534A:
            gltf = json.loads(data[off + 8:off + 8 + clen])
            break
        off += 8 + clen
    m = read_glb(p)
    if gltf and (gltf.get("asset") or {}).get("generator") == "mfgr.geometry":
        nodes = gltf.get("nodes") or []
        if nodes and nodes[0].get("name") == "part" and nodes[0].get("rotation"):
            # export_glb applies R_x(-90 deg): (x, y, z) -> (x, z, -y); inverse is (x, -z, y)
            v = m.v
            m = Mesh(np.column_stack([v[:, 0], -v[:, 2], v[:, 1]]).astype(float), m.f)
    return m


def write_cad_glb(mesh: Mesh, path: str | Path) -> None:
    """Write a triangle mesh as a binary glTF (.glb) using the same Z-up part-space
    convention and -90 deg X root node as ``mfgr.geometry._glb.export_glb``."""
    v = np.asarray(mesh.v, dtype=np.float64)
    f = np.asarray(mesh.f, dtype=np.int64)
    if len(f) == 0 or len(v) == 0:
        tri = np.zeros((0, 3), dtype=np.float32)
        nrm = np.zeros((0, 3), dtype=np.float32)
        idx = np.zeros((0,), dtype=np.uint32)
        lo, hi = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    else:
        tri = v[f].reshape(-1, 3).astype(np.float32)
        fn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
        ln = np.linalg.norm(fn, axis=1, keepdims=True)
        fn = fn / np.where(ln == 0.0, 1.0, ln)
        nrm = np.repeat(fn, 3, axis=0).astype(np.float32)
        idx = np.arange(len(tri), dtype=np.uint32)
        lo = [float(x) for x in tri.min(axis=0)]
        hi = [float(x) for x in tri.max(axis=0)]
    pos_b, nrm_b, idx_b = tri.tobytes(), nrm.tobytes(), idx.tobytes()
    blob = pos_b + nrm_b + idx_b
    blob += b"\0" * ((4 - len(blob) % 4) % 4)
    doc = {
        "asset": {"version": "2.0", "generator": "mfgr.geometry", "extras": {"units": "mm"}},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [
            {"name": "part", "rotation": [-0.7071067811865476, 0.0, 0.0, 0.7071067811865476], "children": [1]},
            {"name": "face_0", "extras": {"face_id": 0}, "mesh": 0},
        ],
        "meshes": [{"name": "face_0", "primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2, "mode": 4}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(tri), "type": "VEC3", "min": lo, "max": hi},
            {"bufferView": 1, "componentType": 5126, "count": len(tri), "type": "VEC3"},
            {"bufferView": 2, "componentType": 5125, "count": len(idx), "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_b), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_b), "byteLength": len(nrm_b), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_b) + len(nrm_b), "byteLength": len(idx_b), "target": 34963},
        ],
        "buffers": [{"byteLength": len(blob)}],
    }
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * ((4 - len(js) % 4) % 4)
    chunks = struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(blob), 0x004E4942) + blob
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(struct.pack("<III", 0x46546C67, 2, 12 + len(chunks)) + chunks)


# ---------------------------------------------------------------- Mesh loaders

def read_obj(path: str | Path) -> Mesh:
    """Read a Wavefront OBJ file (polygon faces fan-triangulated)."""
    verts: list[tuple[float, float, float]] = []
    tris: list[tuple[int, int, int]] = []
    for raw in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if parts[0] == "v" and len(parts) >= 4:
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif parts[0] == "f" and len(parts) >= 4:
            idx: list[int] = []
            for tok in parts[1:]:
                vi = int(tok.split("/")[0])
                idx.append(vi - 1 if vi > 0 else len(verts) + vi)
            for k in range(1, len(idx) - 1):
                tris.append((idx[0], idx[k], idx[k + 1]))
    if not verts or not tris:
        return Mesh(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
    return Mesh(np.asarray(verts, dtype=float), np.asarray(tris, dtype=np.int64))


_3MF_UNIT_MM = {
    "micron": 1e-3,
    "millimeter": 1.0,
    "centimeter": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
}


def read_3mf(path: str | Path) -> Mesh:
    """Read a 3MF package (all mesh objects, scaled to millimetres)."""
    all_v: list[np.ndarray] = []
    all_f: list[np.ndarray] = []
    offset = 0
    with zipfile.ZipFile(path, "r") as zf:
        models = [n for n in zf.namelist() if n.lower().endswith(".model")]
        if not models:
            raise ValueError(f"{path}: 3MF archive has no .model XML")
        for mname in models:
            root = ET.fromstring(zf.read(mname))
            scale = _3MF_UNIT_MM.get((root.attrib.get("unit") or "millimeter").lower(), 1.0)
            for mesh_el in root.iter():
                if not mesh_el.tag.endswith("mesh"):
                    continue
                vs: list[tuple[float, float, float]] = []
                fs: list[tuple[int, int, int]] = []
                for child in mesh_el:
                    if child.tag.endswith("vertices"):
                        for vel in child:
                            if vel.tag.endswith("vertex"):
                                vs.append((
                                    float(vel.attrib["x"]) * scale,
                                    float(vel.attrib["y"]) * scale,
                                    float(vel.attrib["z"]) * scale,
                                ))
                    elif child.tag.endswith("triangles"):
                        for tel in child:
                            if tel.tag.endswith("triangle"):
                                fs.append((
                                    int(tel.attrib["v1"]) + offset,
                                    int(tel.attrib["v2"]) + offset,
                                    int(tel.attrib["v3"]) + offset,
                                ))
                if vs and fs:
                    all_v.append(np.asarray(vs, dtype=float))
                    all_f.append(np.asarray(fs, dtype=np.int64))
                    offset += len(vs)
    if not all_v:
        return Mesh(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
    return Mesh(np.vstack(all_v), np.vstack(all_f))


def load_mesh_file(path: str | Path) -> Mesh:
    """Load any supported mesh file (.stl, .obj, .glb, .3mf) into a CAD-space Mesh (mm)."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".stl":
        m = read_stl(p)
    elif ext == ".obj":
        m = read_obj(p)
    elif ext == ".glb":
        m = read_cad_glb(p)
    elif ext == ".3mf":
        m = read_3mf(p)
    else:
        raise ValueError(f"unsupported mesh format: {ext}")
    if len(m.v) == 0 or len(m.f) == 0:
        raise ValueError(f"mesh file {p.name} contains no triangles")
    return m


def shape_to_mesh(shape) -> Mesh:
    """Tessellate an OCCT TopoDS_Shape into a CAD-space triangle Mesh."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    from ._occ import bbox

    lo, hi = bbox(shape)
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    BRepMesh_IncrementalMesh(shape, max(0.05, diag * 2e-3), False, 0.4, True)
    to_face = getattr(TopoDS, "Face_s", None) or TopoDS.Face
    vs: list[np.ndarray] = []
    fs: list[np.ndarray] = []
    off = 0
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        face = to_face(ex.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is not None and tri.NbTriangles() > 0:
            trsf = loc.Transformation()
            nn, nt = tri.NbNodes(), tri.NbTriangles()
            pts = np.empty((nn, 3), dtype=float)
            for i in range(1, nn + 1):
                pt = tri.Node(i).Transformed(trsf)
                pts[i - 1] = (pt.X(), pt.Y(), pt.Z())
            rev = face.Orientation() == TopAbs_REVERSED
            idx = np.empty((nt, 3), dtype=np.int64)
            for i in range(1, nt + 1):
                t = tri.Triangle(i)
                a, b, c = t.Value(1) - 1, t.Value(2) - 1, t.Value(3) - 1
                idx[i - 1] = (off + a, off + c, off + b) if rev else (off + a, off + b, off + c)
            vs.append(pts)
            fs.append(idx)
            off += nn
        ex.Next()
    if not vs:
        return Mesh(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
    return Mesh(np.vstack(vs), np.vstack(fs))


def mesh_from_geo(step_path: str | None, geo: PartGeometry | None = None) -> Mesh:
    """Fastest CAD-space triangle Mesh for ``step_path`` / ``geo``.

    Prefers the already-tessellated ``geo.glb_path`` (0.05-0.5 s even for 50k-face
    faceted solids), falls back to direct mesh files or OCCT tessellation.
    """
    if geo is not None and geo.glb_path and os.path.isfile(geo.glb_path):
        try:
            m = read_cad_glb(geo.glb_path)
            if len(m.v) > 0 and len(m.f) > 0:
                return m
        except Exception as exc:
            log.debug("cached GLB read failed for %s (%s); falling back to source geometry", geo.glb_path, exc)
    if step_path and os.path.isfile(step_path):
        ext = Path(step_path).suffix.lower()
        if ext in MESH_SUFFIXES:
            return load_mesh_file(step_path)
        if ext in STEP_SUFFIXES:
            from ._step import load_shape

            return shape_to_mesh(load_shape(step_path))
    raise ValueError(f"could not obtain triangle mesh from {step_path or '(none)'}")


# ---------------------------------------------------------------- Fast mesh circular hole detection

def _weld_mesh(mesh: Mesh, decimals: int = 3) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Weld coincident vertices and compute unit face normals."""
    if len(mesh.v) == 0 or len(mesh.f) == 0:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), np.zeros((0, 3))
    key = np.round(mesh.v, decimals)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    # Keep true average coordinates for welded vertices
    V = np.zeros_like(uniq, dtype=float)
    cnt = np.bincount(inv)
    for k in range(3):
        V[:, k] = np.bincount(inv, weights=mesh.v[:, k]) / np.maximum(cnt, 1)
    F = inv[mesh.f]
    keep = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 2] != F[:, 0])
    F = F[keep]
    e1 = V[F[:, 1]] - V[F[:, 0]]
    e2 = V[F[:, 2]] - V[F[:, 0]]
    N = np.cross(e1, e2)
    nl = np.linalg.norm(N, axis=1, keepdims=True)
    good = nl[:, 0] > 1e-9
    return V, F[good], N[good] / nl[good]


def _fit_circle_2d(pts: np.ndarray) -> tuple[float, float, float, float] | None:
    """Algebraic least-squares circle fit on 2D points. Returns (cx, cy, r, max_radial_err)."""
    if len(pts) < 6:
        return None
    x, y = pts[:, 0], pts[:, 1]
    xm, ym = float(x.mean()), float(y.mean())
    u, v = x - xm, y - ym
    A = np.column_stack([2.0 * u, 2.0 * v, np.ones(len(u))])
    b = u * u + v * v
    try:
        sol, _, _, _ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    cx, cy = xm + float(sol[0]), ym + float(sol[1])
    r2 = float(sol[2] + sol[0] ** 2 + sol[1] ** 2)
    if r2 <= 0.25:
        return None
    r = math.sqrt(r2)
    ds = np.hypot(x - cx, y - cy)
    err = float(np.max(np.abs(ds - r)))
    # Check angular coverage >= 270 deg so partial arcs are not mistaken for full holes
    ang = np.sort(np.arctan2(y - cy, x - cx))
    gaps = np.diff(np.append(ang, ang[0] + 2.0 * math.pi))
    if float(gaps.max()) > math.radians(70.0):
        return None
    return cx, cy, r, err


def extract_mesh_holes(mesh: Mesh, max_holes: int = 40) -> list[Feature]:
    """Detect circular through/mounting hole loops on the principal planar faces of a mesh.

    Fast (< 0.1 s for 10k triangles) and works cleanly on faceted plates, routed panels and
    buy-part mounting flanges without running full B-rep feature recognition.
    """
    V, F, N = _weld_mesh(mesh, decimals=3)
    if len(F) == 0 or len(F) > 35000:
        return []
    lo, hi = V.min(axis=0), V.max(axis=0)
    span = hi - lo
    # Inspect the 3 principal axes for large coplanar slabs containing inner circular loops
    out: list[Feature] = []
    seen_centers: list[tuple[int, float, float, float]] = []

    for ax in range(3):
        if span[ax] < 0.2:
            continue
        other = [k for k in range(3) if k != ax]
        # Find triangles nearly perpendicular to axis `ax`
        aligned = np.abs(N[:, ax]) > 0.995
        if int(aligned.sum()) < 8:
            continue
        f_ax = F[aligned]
        z_vals = V[f_ax, ax].mean(axis=1)
        # Cluster planes by quantized coordinate along `ax`
        planes: dict[int, list[int]] = {}
        for idx_i, zv in enumerate(z_vals):
            planes.setdefault(int(round(zv * 10.0)), []).append(idx_i)
        # Keep top 4 largest planar levels
        top_planes = sorted(planes.items(), key=lambda kv: -len(kv[1]))[:4]
        for qz, tri_ids in top_planes:
            if len(tri_ids) < 6:
                continue
            sub_f = f_ax[tri_ids]
            # Boundary edges of this planar region = edges used by exactly 1 triangle in the slab
            edge_cnt: dict[tuple[int, int], int] = {}
            for a, b, c in sub_f.tolist():
                for u, v in ((a, b), (b, c), (c, a)):
                    ek = (u, v) if u < v else (v, u)
                    edge_cnt[ek] = edge_cnt.get(ek, 0) + 1
            bedges = [ek for ek, cnt in edge_cnt.items() if cnt == 1]
            if len(bedges) < 8:
                continue
            adj: dict[int, list[int]] = {}
            for u, v in bedges:
                adj.setdefault(u, []).append(v)
                adj.setdefault(v, []).append(u)
            visited: set[int] = set()
            loops: list[np.ndarray] = []
            for start in adj:
                if start in visited or len(adj[start]) != 2:
                    continue
                chain = [start]
                visited.add(start)
                prev, cur = start, adj[start][0]
                closed = False
                while len(chain) < 4000:
                    if cur == start:
                        closed = True
                        break
                    if cur in visited or len(adj.get(cur, [])) != 2:
                        break
                    chain.append(cur)
                    visited.add(cur)
                    n0, n1 = adj[cur]
                    nxt = n1 if n0 == prev else n0
                    prev, cur = cur, nxt
                if closed and len(chain) >= 6:
                    loops.append(V[chain][:, other])
            if len(loops) < 2:
                # Single loop is the outer perimeter, not an inner hole
                continue
            # Drop the outermost loop (largest bounding-box area)
            areas = [float((lp[:, 0].max() - lp[:, 0].min()) * (lp[:, 1].max() - lp[:, 1].min())) for lp in loops]
            outer_idx = int(np.argmax(areas))
            outer_max_dim = max(
                float(loops[outer_idx][:, 0].max() - loops[outer_idx][:, 0].min()),
                float(loops[outer_idx][:, 1].max() - loops[outer_idx][:, 1].min()),
            )
            for li, lp in enumerate(loops):
                if li == outer_idx:
                    continue
                fit = _fit_circle_2d(lp)
                if fit is None:
                    continue
                cx, cy, r, err = fit
                dia = 2.0 * r
                if dia < 1.2 or dia > 0.75 * outer_max_dim:
                    continue
                if err > max(0.08, 0.015 * r):
                    continue
                if any(s[0] == ax and math.hypot(s[1] - cx, s[2] - cy) < max(0.5, 0.1 * r) and abs(s[3] - dia) < 0.2
                       for s in seen_centers):
                    continue
                seen_centers.append((ax, cx, cy, dia))
                loc = [0.0, 0.0, 0.0]
                loc[other[0]], loc[other[1]], loc[ax] = cx, cy, float((lo[ax] + hi[ax]) / 2.0)
                axis_v = [0.0, 0.0, 0.0]
                axis_v[ax] = 1.0
                out.append(Feature(
                    id=f"F{len(out) + 1:03d}",
                    kind=FeatureKind.through_hole,
                    face_ids=[],
                    params={"diameter": round(dia, 3), "depth": round(float(span[ax]), 3), "through": 1.0},
                    axis=_vr(axis_v),
                    location=_vr(loc),
                ))
                if len(out) >= max_holes:
                    return out
    return out


def analyze_mesh(path: str, out_dir: str, write_glb: bool = True) -> PartGeometry:
    """Analyze a mesh file (.stl, .obj, .glb, .3mf) into a canonical ``PartGeometry``."""
    m = load_mesh_file(path)
    lo, hi = m.bounds
    vol, _ = m.volume_centroid()
    tri = m.v[m.f]
    area = float(0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum())
    a, b, c = sorted((float(x) for x in hi - lo), reverse=True)
    if c <= 0.15 * b and c <= 25.0:
        stock = StockKind.sheet
        stock_size = (_up(a + 10.0), _up(b + 10.0), round(c, 3))
    elif c <= 0.5 * b:
        stock = StockKind.plate
        stock_size = (_up(a + 6.0), _up(b + 6.0), _up(c + 2.0))
    else:
        stock = StockKind.bar_rect
        stock_size = (_up(a + 5.0), _up(b + 2.0), _up(c + 2.0))
    stock_vol = stock_size[0] * stock_size[1] * max(stock_size[2], 0.1)
    glb_path = None
    if write_glb:
        os.makedirs(out_dir, exist_ok=True)
        glb_path = os.path.join(out_dir, "model.glb")
        write_cad_glb(m, glb_path)
    holes = extract_mesh_holes(m)
    ext = Path(path).suffix.lower().lstrip(".")
    warnings = [f"mesh model ({ext}, {len(m.f)} triangles): orthographic views projected from crease and silhouette edges"]
    from ._analyze import compute_obb_from_points

    obb_size = compute_obb_from_points(m.v, (a, b, c)) if len(m.v) >= 4 else (round(a, 4), round(b, 4), round(c, 4))
    return PartGeometry(
        source_file=os.path.basename(path),
        bbox=BBox(min=_v(lo), max=_v(hi)),
        volume_mm3=round(vol, 3),
        surface_area_mm2=round(area, 3),
        face_count=len(m.f),
        is_rotational=False,
        is_sheet_metal=False,
        sheet_thickness_mm=round(c, 4) if stock == StockKind.sheet else None,
        stock=stock,
        stock_size_mm=tuple(float(x) for x in stock_size),
        removed_volume_mm3=max(0.0, stock_vol - vol),
        features=holes,
        has_pmi=False,
        glb_path=glb_path,
        bodies=1,
        members=[],
        warnings=warnings,
        obb_size_mm=obb_size,
        is_planar_constant_thickness=False,
    )


# ---------------------------------------------------------------- 2D flat profiles (DXF & SVG)

@dataclass
class Circle2D:
    cx: float
    cy: float
    r: float


@dataclass
class Profile2D:
    source_kind: str  # "dxf" | "svg"
    source_name: str
    thickness_mm: float
    thickness_assumed: bool
    outer_loops: list[list[tuple[float, float]]] = field(default_factory=list)
    inner_loops: list[list[tuple[float, float]]] = field(default_factory=list)
    open_polylines: list[list[tuple[float, float]]] = field(default_factory=list)
    circles: list[Circle2D] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Profile2D":
        return cls(
            source_kind=str(d.get("source_kind", "dxf")),
            source_name=str(d.get("source_name", "")),
            thickness_mm=float(d.get("thickness_mm", DEFAULT_PROFILE_THICKNESS_MM)),
            thickness_assumed=bool(d.get("thickness_assumed", False)),
            outer_loops=[[tuple(p) for p in lp] for lp in d.get("outer_loops", [])],
            inner_loops=[[tuple(p) for p in lp] for lp in d.get("inner_loops", [])],
            open_polylines=[[tuple(p) for p in lp] for lp in d.get("open_polylines", [])],
            circles=[Circle2D(float(c["cx"]), float(c["cy"]), float(c["r"])) for c in d.get("circles", [])],
        )

    def bbox_2d(self) -> tuple[float, float, float, float]:
        xs: list[float] = []
        ys: list[float] = []
        for lp in self.outer_loops + self.inner_loops + self.open_polylines:
            for x, y in lp:
                xs.append(x)
                ys.append(y)
        for c in self.circles:
            xs += [c.cx - c.r, c.cx + c.r]
            ys += [c.cy - c.r, c.cy + c.r]
        if not xs:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(xs), min(ys), max(xs), max(ys))


def _poly_area(pts: list[tuple[float, float]]) -> float:
    if len(pts) < 3:
        return 0.0
    s = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _point_in_poly(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if ((y1 > y) != (y2 > y)) and (x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1):
            inside = not inside
    return inside


def _chain_segments(segs: list[list[tuple[float, float]]], tol: float = 0.05
                    ) -> tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]]]:
    """Stitch open polylines end-to-end into closed loops and remaining open chains."""
    remaining = [list(s) for s in segs if len(s) >= 2]
    closed: list[list[tuple[float, float]]] = []
    open_out: list[list[tuple[float, float]]] = []
    while remaining:
        cur = remaining.pop(0)
        changed = True
        while changed:
            changed = False
            if len(cur) >= 3 and math.hypot(cur[0][0] - cur[-1][0], cur[0][1] - cur[-1][1]) <= tol:
                break
            for i, cand in enumerate(remaining):
                if math.hypot(cur[-1][0] - cand[0][0], cur[-1][1] - cand[0][1]) <= tol:
                    cur.extend(cand[1:])
                    remaining.pop(i)
                    changed = True
                    break
                if math.hypot(cur[-1][0] - cand[-1][0], cur[-1][1] - cand[-1][1]) <= tol:
                    cur.extend(list(reversed(cand))[1:])
                    remaining.pop(i)
                    changed = True
                    break
                if math.hypot(cur[0][0] - cand[-1][0], cur[0][1] - cand[-1][1]) <= tol:
                    cur = cand[:-1] + cur
                    remaining.pop(i)
                    changed = True
                    break
                if math.hypot(cur[0][0] - cand[0][0], cur[0][1] - cand[0][1]) <= tol:
                    cur = list(reversed(cand))[:-1] + cur
                    remaining.pop(i)
                    changed = True
                    break
        if len(cur) >= 3 and math.hypot(cur[0][0] - cur[-1][0], cur[0][1] - cur[-1][1]) <= tol:
            if math.hypot(cur[0][0] - cur[-1][0], cur[0][1] - cur[-1][1]) <= 1e-6:
                cur = cur[:-1]
            if len(cur) >= 3:
                closed.append(cur)
        else:
            open_out.append(cur)
    return closed, open_out


def _classify_loops(loops: list[list[tuple[float, float]]], circles: list[Circle2D]
                    ) -> tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]], list[Circle2D]]:
    """Split closed loops into outer boundaries, inner cutouts and detected circular holes."""
    if not loops and not circles:
        return [], [], []
    # Check if any large circle is the outer boundary itself (e.g. a circular disc)
    all_loops = list(loops)
    out_circles: list[Circle2D] = []
    if not all_loops and circles:
        # Largest circle becomes the outer boundary loop
        big = max(circles, key=lambda c: c.r)
        ang = np.linspace(0.0, 2.0 * math.pi, 64, endpoint=False)
        all_loops.append([(big.cx + big.r * math.cos(t), big.cy + big.r * math.sin(t)) for t in ang])
        out_circles = [c for c in circles if c is not big]
    else:
        # Sort loops by absolute area descending
        sorted_loops = sorted(all_loops, key=lambda lp: -abs(_poly_area(lp)))
        outer: list[list[tuple[float, float]]] = []
        inner: list[list[tuple[float, float]]] = []
        for lp in sorted_loops:
            # Test centroid / first vertex containment inside existing outer loops
            pt = lp[0]
            depth = sum(1 for o in outer if _point_in_poly(pt[0], pt[1], o))
            if depth % 2 == 0:
                outer.append(lp)
            else:
                # Check if an inner polygonized loop is actually a circle
                fit = _fit_circle_2d(np.asarray(lp, dtype=float)) if len(lp) >= 8 else None
                if fit is not None and fit[3] <= max(0.08, 0.015 * fit[2]):
                    out_circles.append(Circle2D(fit[0], fit[1], fit[2]))
                else:
                    inner.append(lp)
        # Keep circles inside outer loops as holes; circles outside become outer discs
        for c in circles:
            if any(_point_in_poly(c.cx, c.cy, o) for o in outer):
                if not any(math.hypot(c.cx - x.cx, c.cy - x.cy) < 0.1 and abs(c.r - x.r) < 0.1 for x in out_circles):
                    out_circles.append(c)
            else:
                ang = np.linspace(0.0, 2.0 * math.pi, 64, endpoint=False)
                outer.append([(c.cx + c.r * math.cos(t), c.cy + c.r * math.sin(t)) for t in ang])
        return outer, inner, out_circles
    return all_loops, [], out_circles


def _bulge_arc(p0: tuple[float, float], p1: tuple[float, float], bulge: float, n: int = 16) -> list[tuple[float, float]]:
    """Sample a DXF LWPOLYLINE bulge segment from p0 to p1."""
    if abs(bulge) < 1e-9:
        return [p0, p1]
    theta = 4.0 * math.atan(bulge)
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    chord = math.hypot(dx, dy)
    if chord < 1e-9:
        return [p0, p1]
    r = chord / (2.0 * abs(math.sin(theta / 2.0)))
    # Center via perpendicular offset from midpoint
    mx, my = (p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0
    d = r * math.cos(theta / 2.0) * (1.0 if bulge > 0 else -1.0)
    nx, ny = -dy / chord, dx / chord
    cx, cy = mx + nx * d, my + ny * d
    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    steps = max(4, int(math.ceil(abs(theta) / (math.pi / 16.0))))
    return [(cx + r * math.cos(a0 + theta * i / steps), cy + r * math.sin(a0 + theta * i / steps))
            for i in range(steps + 1)]


_DXF_UNIT_MM = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0}


def parse_dxf_profile(path: str | Path, thickness_mm: float | None = None) -> Profile2D:
    """Parse a 2D flat-cut DXF file into loops and circular holes (mm)."""
    import ezdxf

    p = Path(path)
    doc = ezdxf.readfile(str(p))
    scale = _DXF_UNIT_MM.get(int(doc.header.get("$INSUNITS", 4) or 4), 1.0)
    msp = doc.modelspace()

    closed_loops: list[list[tuple[float, float]]] = []
    open_segs: list[list[tuple[float, float]]] = []
    circles: list[Circle2D] = []

    for ent in msp:
        etype = ent.dxftype()
        if etype == "LINE":
            s, e = ent.dxf.start, ent.dxf.end
            open_segs.append([(s.x * scale, s.y * scale), (e.x * scale, e.y * scale)])
        elif etype == "CIRCLE":
            c = ent.dxf.center
            r = float(ent.dxf.radius) * scale
            if r > 1e-4:
                circles.append(Circle2D(c.x * scale, c.y * scale, r))
        elif etype == "ARC":
            c = ent.dxf.center
            r = float(ent.dxf.radius) * scale
            a0 = math.radians(float(ent.dxf.start_angle))
            a1 = math.radians(float(ent.dxf.end_angle))
            sweep = (a1 - a0) % (2.0 * math.pi)
            if abs(sweep) < 1e-6 or abs(sweep - 2.0 * math.pi) < 1e-4:
                circles.append(Circle2D(c.x * scale, c.y * scale, r))
            else:
                steps = max(6, int(math.ceil(sweep / (math.pi / 18.0))))
                pts = [(c.x * scale + r * math.cos(a0 + sweep * i / steps),
                        c.y * scale + r * math.sin(a0 + sweep * i / steps)) for i in range(steps + 1)]
                open_segs.append(pts)
        elif etype == "LWPOLYLINE":
            raw = list(ent.get_points("xyb"))
            if len(raw) < 2:
                continue
            pts: list[tuple[float, float]] = []
            n_seg = len(raw) if ent.closed else len(raw) - 1
            for i in range(n_seg):
                x0, y0, b = raw[i]
                x1, y1, _ = raw[(i + 1) % len(raw)]
                arc_pts = _bulge_arc((x0 * scale, y0 * scale), (x1 * scale, y1 * scale), float(b))
                pts.extend(arc_pts[:-1])
            if not ent.closed:
                pts.append((raw[-1][0] * scale, raw[-1][1] * scale))
                open_segs.append(pts)
            elif len(pts) >= 3:
                closed_loops.append(pts)
        elif etype == "POLYLINE":
            verts = [(v.dxf.location.x * scale, v.dxf.location.y * scale) for v in ent.vertices]
            if len(verts) >= 3 and ent.is_closed:
                closed_loops.append(verts)
            elif len(verts) >= 2:
                open_segs.append(verts)
        elif etype in ("SPLINE", "ELLIPSE"):
            try:
                pts = [(pt.x * scale, pt.y * scale) for pt in ent.flattening(0.05 / max(scale, 1e-6))]
            except Exception:
                continue
            if len(pts) >= 3 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 0.05:
                closed_loops.append(pts[:-1])
            elif len(pts) >= 2:
                open_segs.append(pts)

    stitched, open_left = _chain_segments(open_segs)
    outer, inner, holes = _classify_loops(closed_loops + stitched, circles)
    if not outer and not holes and not open_left:
        raise ValueError(f"DXF file {p.name} contains no 2D profile geometry")
    t = float(thickness_mm) if thickness_mm and thickness_mm > 0 else DEFAULT_PROFILE_THICKNESS_MM
    return Profile2D(
        source_kind="dxf",
        source_name=p.name,
        thickness_mm=t,
        thickness_assumed=not (thickness_mm and thickness_mm > 0),
        outer_loops=outer,
        inner_loops=inner,
        open_polylines=open_left,
        circles=holes,
    )


# ---- SVG parser (pure stdlib)

_SVG_UNIT_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72.0, "pc": 25.4 / 6.0, "px": 25.4 / 96.0, "": 1.0}
_SVG_LEN_RE = re.compile(r"^\s*([+-]?\d*\.?\d+(?:[eE][+-]?\d+)?)\s*([a-zA-Z%]*)\s*$")
_PATH_TOK_RE = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _parse_svg_len(val: str | None) -> tuple[float, str] | None:
    if not val:
        return None
    m = _SVG_LEN_RE.match(val)
    if not m or m.group(2) == "%":
        return None
    return float(m.group(1)), m.group(2).lower()


def _parse_transform(s: str | None) -> np.ndarray:
    M = np.eye(3, dtype=float)
    if not s:
        return M
    for name, arg_s in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", s):
        nums = [float(x) for x in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", arg_s)]
        T = np.eye(3, dtype=float)
        if name == "translate" and nums:
            T[0, 2] = nums[0]
            T[1, 2] = nums[1] if len(nums) > 1 else 0.0
        elif name == "scale" and nums:
            T[0, 0] = nums[0]
            T[1, 1] = nums[1] if len(nums) > 1 else nums[0]
        elif name == "rotate" and nums:
            a = math.radians(nums[0])
            c, sn = math.cos(a), math.sin(a)
            R = np.array([[c, -sn, 0.0], [sn, c, 0.0], [0.0, 0.0, 1.0]])
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                T = np.array([[1, 0, cx], [0, 1, cy], [0, 0, 1.0]]) @ R @ np.array([[1, 0, -cx], [0, 1, -cy], [0, 0, 1.0]])
            else:
                T = R
        elif name == "matrix" and len(nums) >= 6:
            T = np.array([[nums[0], nums[2], nums[4]], [nums[1], nums[3], nums[5]], [0.0, 0.0, 1.0]])
        M = M @ T
    return M


def _apply_mat(pts: list[tuple[float, float]], M: np.ndarray) -> list[tuple[float, float]]:
    if not pts:
        return []
    arr = np.asarray(pts, dtype=float)
    out = arr @ M[:2, :2].T + M[:2, 2]
    return [(float(x), float(y)) for x, y in out]


def _svg_arc_points(x0: float, y0: float, rx: float, ry: float, phi_deg: float, large_arc: int, sweep: int,
                    x1: float, y1: float) -> list[tuple[float, float]]:
    """Sample an SVG elliptical arc command (W3C SVG 1.1 F.6.5)."""
    if math.hypot(x1 - x0, y1 - y0) < 1e-9 or rx == 0 or ry == 0:
        return [(x1, y1)]
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(phi_deg % 360.0)
    cp, sp = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x0 - x1) / 2.0, (y0 - y1) / 2.0
    x1p = cp * dx2 + sp * dy2
    y1p = -sp * dx2 + cp * dy2
    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        s = math.sqrt(lam)
        rx *= s
        ry *= s
    num = max(0.0, rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p)
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(num / den) if den > 1e-12 else 0.0
    if large_arc == sweep:
        coef = -coef
    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)
    cx = cp * cxp - sp * cyp + (x0 + x1) / 2.0
    cy = sp * cxp + cp * cyp + (y0 + y1) / 2.0

    def ang(ux, uy, vx, vy):
        dot = (ux * vx + uy * vy) / (math.hypot(ux, uy) * math.hypot(vx, vy) or 1.0)
        a = math.acos(max(-1.0, min(1.0, dot)))
        return -a if (ux * vy - uy * vx) < 0 else a

    t1 = ang(1.0, 0.0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2.0 * math.pi
    elif sweep and dt < 0:
        dt += 2.0 * math.pi
    steps = max(4, int(math.ceil(abs(dt) / (math.pi / 16.0))))
    out = []
    for i in range(1, steps + 1):
        t = t1 + dt * i / steps
        px, py = rx * math.cos(t), ry * math.sin(t)
        out.append((cp * px - sp * py + cx, sp * px + cp * py + cy))
    return out


def _sample_svg_path(d: str) -> tuple[list[list[tuple[float, float]]], list[list[tuple[float, float]]]]:
    """Parse SVG path data `d` into closed loops and open polylines."""
    toks = _PATH_TOK_RE.findall(d or "")
    closed: list[list[tuple[float, float]]] = []
    opened: list[list[tuple[float, float]]] = []
    i, n = 0, len(toks)
    cmd = ""
    cx = cy = sx = sy = 0.0
    last_cp = (0.0, 0.0)
    cur: list[tuple[float, float]] = []

    def is_cmd(s: str) -> bool:
        return len(s) == 1 and s.isalpha()

    def flt() -> float:
        nonlocal i
        v = float(toks[i])
        i += 1
        return v

    def flush(is_closed: bool) -> None:
        nonlocal cur
        if len(cur) >= 3 and is_closed:
            if math.hypot(cur[0][0] - cur[-1][0], cur[0][1] - cur[-1][1]) < 1e-6:
                cur = cur[:-1]
            if len(cur) >= 3:
                closed.append(cur)
        elif len(cur) >= 2:
            opened.append(cur)
        cur = []

    while i < n:
        if is_cmd(toks[i]):
            cmd = toks[i]
            i += 1
        if cmd in ("Z", "z"):
            flush(True)
            cx, cy = sx, sy
            cmd = ""
            continue
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            flush(False)
            x, y = flt(), flt()
            if rel:
                x, y = cx + x, cy + y
            cx, cy = sx, sy = x, y
            cur = [(cx, cy)]
            cmd = "l" if rel else "L"
        elif c == "L":
            x, y = flt(), flt()
            if rel:
                x, y = cx + x, cy + y
            cx, cy = x, y
            cur.append((cx, cy))
        elif c == "H":
            x = flt()
            cx = cx + x if rel else x
            cur.append((cx, cy))
        elif c == "V":
            y = flt()
            cy = cy + y if rel else y
            cur.append((cx, cy))
        elif c == "C":
            x1, y1, x2, y2, x, y = flt(), flt(), flt(), flt(), flt(), flt()
            if rel:
                x1, y1, x2, y2, x, y = cx + x1, cy + y1, cx + x2, cy + y2, cx + x, cy + y
            for k in range(1, 13):
                t = k / 12.0
                mt = 1.0 - t
                cur.append((mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x,
                            mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y))
            last_cp = (x2, y2)
            cx, cy = x, y
        elif c == "S":
            x2, y2, x, y = flt(), flt(), flt(), flt()
            if rel:
                x2, y2, x, y = cx + x2, cy + y2, cx + x, cy + y
            x1, y1 = 2 * cx - last_cp[0], 2 * cy - last_cp[1]
            for k in range(1, 13):
                t = k / 12.0
                mt = 1.0 - t
                cur.append((mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x,
                            mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y))
            last_cp = (x2, y2)
            cx, cy = x, y
        elif c == "Q":
            x1, y1, x, y = flt(), flt(), flt(), flt()
            if rel:
                x1, y1, x, y = cx + x1, cy + y1, cx + x, cy + y
            for k in range(1, 11):
                t = k / 10.0
                mt = 1.0 - t
                cur.append((mt**2 * cx + 2 * mt * t * x1 + t**2 * x,
                            mt**2 * cy + 2 * mt * t * y1 + t**2 * y))
            last_cp = (x1, y1)
            cx, cy = x, y
        elif c == "T":
            x, y = flt(), flt()
            if rel:
                x, y = cx + x, cy + y
            x1, y1 = 2 * cx - last_cp[0], 2 * cy - last_cp[1]
            for k in range(1, 11):
                t = k / 10.0
                mt = 1.0 - t
                cur.append((mt**2 * cx + 2 * mt * t * x1 + t**2 * x,
                            mt**2 * cy + 2 * mt * t * y1 + t**2 * y))
            last_cp = (x1, y1)
            cx, cy = x, y
        elif c == "A":
            rx, ry, rot, la, sw, x, y = flt(), flt(), flt(), int(flt()), int(flt()), flt(), flt()
            if rel:
                x, y = cx + x, cy + y
            cur.extend(_svg_arc_points(cx, cy, rx, ry, rot, la, sw, x, y))
            cx, cy = x, y
        else:
            break
    flush(False)
    return closed, opened


def parse_svg_profile(path: str | Path, thickness_mm: float | None = None) -> Profile2D:
    """Parse a 2D flat-cut SVG profile into loops and circular holes (mm, Y-up)."""
    p = Path(path)
    root = ET.fromstring(p.read_text(encoding="utf-8", errors="replace"))
    # Determine user-unit -> mm scale from width/height + viewBox
    scale_x = scale_y = 1.0
    w_len = _parse_svg_len(root.attrib.get("width"))
    h_len = _parse_svg_len(root.attrib.get("height"))
    vb = root.attrib.get("viewBox")
    if vb:
        vb_nums = [float(x) for x in re.split(r"[\s,]+", vb.strip()) if x]
        if len(vb_nums) == 4 and vb_nums[2] > 0 and vb_nums[3] > 0:
            if w_len and w_len[1] in _SVG_UNIT_MM:
                scale_x = (w_len[0] * _SVG_UNIT_MM[w_len[1]]) / vb_nums[2]
            if h_len and h_len[1] in _SVG_UNIT_MM:
                scale_y = (h_len[0] * _SVG_UNIT_MM[h_len[1]]) / vb_nums[3]
            elif w_len:
                scale_y = scale_x
    elif w_len and w_len[1] in _SVG_UNIT_MM:
        scale_x = scale_y = _SVG_UNIT_MM[w_len[1]]

    root_mat = np.diag([scale_x, -scale_y, 1.0])  # flip SVG Y-down into CAD Y-up
    closed_loops: list[list[tuple[float, float]]] = []
    open_segs: list[list[tuple[float, float]]] = []
    circles: list[Circle2D] = []

    def walk(el: ET.Element, parent_m: np.ndarray) -> None:
        tag = el.tag.split("}")[-1].lower()
        if tag in ("defs", "clippath", "mask", "marker", "style", "metadata", "title", "desc"):
            return
        M = parent_m @ _parse_transform(el.attrib.get("transform"))
        if tag == "rect":
            x = float(el.attrib.get("x", 0))
            y = float(el.attrib.get("y", 0))
            w = float(el.attrib.get("width", 0))
            h = float(el.attrib.get("height", 0))
            if w > 0 and h > 0:
                closed_loops.append(_apply_mat([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], M))
        elif tag == "circle":
            cx = float(el.attrib.get("cx", 0))
            cy = float(el.attrib.get("cy", 0))
            r = float(el.attrib.get("r", 0))
            if r > 1e-4:
                c_pt = _apply_mat([(cx, cy)], M)[0]
                sx = math.hypot(M[0, 0], M[1, 0])
                sy = math.hypot(M[0, 1], M[1, 1])
                if abs(sx - sy) <= 1e-3 * max(sx, sy, 1.0):
                    circles.append(Circle2D(c_pt[0], c_pt[1], r * sx))
                else:
                    ang = np.linspace(0, 2 * math.pi, 48, endpoint=False)
                    closed_loops.append(_apply_mat([(cx + r * math.cos(t), cy + r * math.sin(t)) for t in ang], M))
        elif tag == "ellipse":
            cx = float(el.attrib.get("cx", 0))
            cy = float(el.attrib.get("cy", 0))
            rx = float(el.attrib.get("rx", 0))
            ry = float(el.attrib.get("ry", 0))
            if rx > 1e-4 and ry > 1e-4:
                ang = np.linspace(0, 2 * math.pi, 48, endpoint=False)
                closed_loops.append(_apply_mat([(cx + rx * math.cos(t), cy + ry * math.sin(t)) for t in ang], M))
        elif tag in ("polygon", "polyline"):
            nums = [float(x) for x in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", el.attrib.get("points", ""))]
            pts = [(nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
            if len(pts) >= 3 and tag == "polygon":
                closed_loops.append(_apply_mat(pts, M))
            elif len(pts) >= 2:
                open_segs.append(_apply_mat(pts, M))
        elif tag == "line":
            x1, y1 = float(el.attrib.get("x1", 0)), float(el.attrib.get("y1", 0))
            x2, y2 = float(el.attrib.get("x2", 0)), float(el.attrib.get("y2", 0))
            open_segs.append(_apply_mat([(x1, y1), (x2, y2)], M))
        elif tag == "path":
            cl, op = _sample_svg_path(el.attrib.get("d", ""))
            for lp in cl:
                closed_loops.append(_apply_mat(lp, M))
            for seg in op:
                open_segs.append(_apply_mat(seg, M))
        for ch in el:
            walk(ch, M)

    walk(root, root_mat)
    stitched, open_left = _chain_segments(open_segs)
    outer, inner, holes = _classify_loops(closed_loops + stitched, circles)
    if not outer and not holes and not open_left:
        raise ValueError(f"SVG file {p.name} contains no 2D profile geometry")
    # Shift coordinates so bounding box min is at (0, 0) in positive quadrant
    t = float(thickness_mm) if thickness_mm and thickness_mm > 0 else DEFAULT_PROFILE_THICKNESS_MM
    prof = Profile2D(
        source_kind="svg",
        source_name=p.name,
        thickness_mm=t,
        thickness_assumed=not (thickness_mm and thickness_mm > 0),
        outer_loops=outer,
        inner_loops=inner,
        open_polylines=open_left,
        circles=holes,
    )
    x0, y0, _, _ = prof.bbox_2d()
    if abs(x0) > 1e-6 or abs(y0) > 1e-6:
        prof.outer_loops = [[(x - x0, y - y0) for x, y in lp] for lp in prof.outer_loops]
        prof.inner_loops = [[(x - x0, y - y0) for x, y in lp] for lp in prof.inner_loops]
        prof.open_polylines = [[(x - x0, y - y0) for x, y in lp] for lp in prof.open_polylines]
        prof.circles = [Circle2D(c.cx - x0, c.cy - y0, c.r) for c in prof.circles]
    return prof


def _earclip_triangulate(poly: list[tuple[float, float]]) -> list[tuple[int, int, int]]:
    """Simple ear-clipping triangulation of a 2D simple polygon (CCW oriented)."""
    n = len(poly)
    if n < 3:
        return []
    pts = list(poly)
    ccw = _poly_area(pts) > 0
    idx = list(range(n)) if ccw else list(reversed(range(n)))
    tris: list[tuple[int, int, int]] = []
    guard = n * n + 10
    while len(idx) > 3 and guard > 0:
        guard -= 1
        clipped = False
        m = len(idx)
        for i in range(m):
            a, b, c = idx[(i - 1) % m], idx[i], idx[(i + 1) % m]
            ax, ay = pts[a]
            bx, by = pts[b]
            cx, cy = pts[c]
            cross = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
            if cross <= 1e-9:
                continue
            # Ensure no other vertex lies inside triangle (a, b, c)
            hit = False
            for j in idx:
                if j in (a, b, c):
                    continue
                px, py = pts[j]
                c1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
                c2 = (cx - bx) * (py - by) - (cy - by) * (px - bx)
                c3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx)
                if c1 >= -1e-9 and c2 >= -1e-9 and c3 >= -1e-9:
                    hit = True
                    break
            if not hit:
                tris.append((a, b, c))
                idx.pop(i)
                clipped = True
                break
        if not clipped:
            # Fallback fan for self-touching / degenerate loops
            for k in range(1, len(idx) - 1):
                tris.append((idx[0], idx[k], idx[k + 1]))
            return tris
    if len(idx) == 3:
        tris.append((idx[0], idx[1], idx[2]))
    return tris


def extrude_profile_mesh(profile: Profile2D) -> Mesh:
    """Extrude a 2D flat profile along Z=[0, thickness_mm] into a clean 3D preview Mesh."""
    t = max(0.1, profile.thickness_mm)
    verts: list[tuple[float, float, float]] = []
    tris: list[tuple[int, int, int]] = []

    def add_wall(loop: list[tuple[float, float]], reverse_normal: bool = False) -> None:
        if len(loop) < 3:
            return
        lp = list(loop)
        if (_poly_area(lp) < 0) != reverse_normal:
            lp = list(reversed(lp))
        base = len(verts)
        for x, y in lp:
            verts.append((x, y, 0.0))
        for x, y in lp:
            verts.append((x, y, t))
        n = len(lp)
        for i in range(n):
            j = (i + 1) % n
            b0, b1 = base + i, base + j
            t0, t1 = base + n + i, base + n + j
            tris.append((b0, b1, t1))
            tris.append((b0, t1, t0))

    for lp in profile.outer_loops:
        add_wall(lp, reverse_normal=False)
        # Top & bottom caps for the outer loop
        base = len(verts)
        for x, y in lp:
            verts.append((x, y, 0.0))
        for x, y in lp:
            verts.append((x, y, t))
        n = len(lp)
        for a, b, c in _earclip_triangulate(lp):
            tris.append((base + a, base + c, base + b))  # bottom (-Z)
            tris.append((base + n + a, base + n + b, base + n + c))  # top (+Z)

    for lp in profile.inner_loops:
        add_wall(lp, reverse_normal=True)

    for c in profile.circles:
        ang = np.linspace(0.0, 2.0 * math.pi, 32, endpoint=False)
        ring = [(c.cx + c.r * math.cos(a), c.cy + c.r * math.sin(a)) for a in ang]
        add_wall(ring, reverse_normal=True)

    if not verts or not tris:
        x0, y0, x1, y1 = profile.bbox_2d()
        from mfgr.assembly.mesh import box

        return box(max(1.0, x1 - x0), max(1.0, y1 - y0), t, ((x0 + x1) / 2, (y0 + y1) / 2, t / 2))
    return Mesh(np.asarray(verts, dtype=float), np.asarray(tris, dtype=np.int64))


def _infer_thickness_from_material(material: str | None) -> float | None:
    if not material:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*mm\b", material, re.I)
    if m:
        return float(m.group(1))
    m = re.search(r"-(\d+(?:\.\d+)?)\s*$", material.strip())
    if m and 0.2 <= float(m.group(1)) <= 50.0:
        return float(m.group(1))
    return None


def analyze_profile(path: str, out_dir: str, thickness_mm: float | None = None,
                    material: str | None = None, write_glb: bool = True) -> PartGeometry:
    """Analyze a DXF or SVG 2D profile into a canonical ``PartGeometry`` plus ``profile_2d.json``."""
    ext = Path(path).suffix.lower()
    t = thickness_mm or _infer_thickness_from_material(material)
    prof = parse_dxf_profile(path, t) if ext == ".dxf" else parse_svg_profile(path, t)

    os.makedirs(out_dir, exist_ok=True)
    Path(out_dir, PROFILE_JSON_NAME).write_text(json.dumps(prof.to_dict(), indent=2), encoding="utf-8")

    x0, y0, x1, y1 = prof.bbox_2d()
    W, H, T = max(0.1, x1 - x0), max(0.1, y1 - y0), prof.thickness_mm
    outer_area = sum(abs(_poly_area(lp)) for lp in prof.outer_loops) or (W * H)
    cut_area = sum(abs(_poly_area(lp)) for lp in prof.inner_loops) + sum(math.pi * c.r * c.r for c in prof.circles)
    net_area = max(0.01, outer_area - cut_area)
    vol = net_area * T

    def loop_perim(lp: list[tuple[float, float]]) -> float:
        return sum(math.hypot(lp[(i + 1) % len(lp)][0] - lp[i][0], lp[(i + 1) % len(lp)][1] - lp[i][1])
                   for i in range(len(lp)))

    perim = (sum(loop_perim(lp) for lp in prof.outer_loops)
             + sum(loop_perim(lp) for lp in prof.inner_loops)
             + sum(2.0 * math.pi * c.r for c in prof.circles))
    surf_area = 2.0 * net_area + perim * T

    feats: list[Feature] = []
    for c in prof.circles:
        feats.append(Feature(
            id=f"F{len(feats) + 1:03d}",
            kind=FeatureKind.through_hole,
            face_ids=[],
            params={"diameter": round(2.0 * c.r, 3), "depth": round(T, 3), "through": 1.0},
            axis=Vec3(x=0.0, y=0.0, z=1.0),
            location=_vr((c.cx, c.cy, T / 2.0)),
        ))
    feats.append(Feature(
        id=f"F{len(feats) + 1:03d}",
        kind=FeatureKind.outer_profile,
        face_ids=[],
        params={"length": round(max(W, H), 3), "width": round(min(W, H), 3), "height": round(T, 3),
                "perimeter": round(perim, 3)},
        axis=Vec3(x=0.0, y=0.0, z=1.0),
        location=_vr(((x0 + x1) / 2.0, (y0 + y1) / 2.0, T / 2.0)),
    ))

    mesh = extrude_profile_mesh(prof)
    glb_path = None
    if write_glb:
        glb_path = os.path.join(out_dir, "model.glb")
        write_cad_glb(mesh, glb_path)

    stock_size = (_up(max(W, H) + 10.0), _up(min(W, H) + 10.0), round(T, 3))
    stock_vol = stock_size[0] * stock_size[1] * T
    warnings: list[str] = []
    if prof.thickness_assumed:
        warnings.append(f"2D {prof.source_kind.upper()} profile has no thickness: assumed {T:g} mm stock thickness; "
                        "confirm sheet thickness on the print")

    obb_dims_2d = tuple(round(x, 4) for x in sorted((W, H, T), reverse=True))
    return PartGeometry(
        source_file=os.path.basename(path),
        bbox=BBox(min=Vec3(x=x0, y=y0, z=0.0), max=Vec3(x=x1, y=y1, z=T)),
        volume_mm3=round(vol, 3),
        surface_area_mm2=round(surf_area, 3),
        face_count=len(mesh.f),
        is_rotational=False,
        is_sheet_metal=False,
        sheet_thickness_mm=round(T, 4),
        stock=StockKind.sheet,
        stock_size_mm=tuple(float(x) for x in stock_size),
        removed_volume_mm3=max(0.0, stock_vol - vol),
        features=feats,
        has_pmi=False,
        glb_path=glb_path,
        bodies=1,
        members=[],
        warnings=warnings,
        obb_size_mm=obb_dims_2d,
        is_planar_constant_thickness=True,
    )
