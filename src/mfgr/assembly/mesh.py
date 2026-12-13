"""Triangle meshes for assemblies (numpy only): primitives for synthetic examples, STL and
GLB read / write, transforms, bounds, mass properties and a vertex-clustering decimation for
drawings. The review UI loads the GLB files; the drawings and booklets use the same meshes.
"""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass
class Mesh:
    v: np.ndarray  # (n, 3) float, mm
    f: np.ndarray  # (m, 3) int

    @property
    def bounds(self) -> tuple[np.ndarray, np.ndarray]:
        if len(self.v) == 0:
            z = np.zeros(3)
            return z, z
        return self.v.min(axis=0), self.v.max(axis=0)

    def transformed(self, m: list[float] | np.ndarray | None) -> "Mesh":
        if m is None:
            return Mesh(self.v.copy(), self.f.copy())
        M = np.asarray(m, dtype=float).reshape(4, 4)
        rot = M[:3, :3]
        tr = M[:3, 3]
        is_eye_rot = bool(
            abs(rot[0, 0] - 1.0) < 1e-9 and abs(rot[1, 1] - 1.0) < 1e-9 and abs(rot[2, 2] - 1.0) < 1e-9
            and abs(rot[0, 1]) < 1e-9 and abs(rot[0, 2]) < 1e-9
            and abs(rot[1, 0]) < 1e-9 and abs(rot[1, 2]) < 1e-9
            and abs(rot[2, 0]) < 1e-9 and abs(rot[2, 1]) < 1e-9
        )
        if is_eye_rot and float(np.max(np.abs(tr))) < 1e-9:
            return self
        v = (self.v + tr) if is_eye_rot else (self.v @ rot.T + tr)
        out = Mesh(v, self.f if is_eye_rot else self.f.copy())
        if is_eye_rot and hasattr(self, "_render_topo"):
            out._render_topo = self._render_topo
        return out

    def volume_centroid(self) -> tuple[float, np.ndarray]:
        """Signed volume (mm3) and centroid of a closed mesh; the bounding-box centre when open."""
        if len(self.f) == 0:
            return 0.0, np.zeros(3)
        a, b, c = self.v[self.f[:, 0]], self.v[self.f[:, 1]], self.v[self.f[:, 2]]
        vol6 = np.einsum("ij,ij->i", a, np.cross(b, c))
        vol = vol6.sum() / 6.0
        if abs(vol) < 1e-9:
            lo, hi = self.bounds
            return 0.0, (lo + hi) / 2
        cen = ((a + b + c) * vol6[:, None]).sum(axis=0) / (24.0 * vol)
        return float(abs(vol)), cen


def merge(meshes: list[Mesh]) -> Mesh:
    vs, fs, off = [], [], 0
    for m in meshes:
        vs.append(m.v)
        fs.append(m.f + off)
        off += len(m.v)
    if not vs:
        return Mesh(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
    return Mesh(np.vstack(vs), np.vstack(fs))


def orient_outward(mesh: Mesh) -> Mesh:
    """Repair inconsistent triangle seam winding and inverted-normal closed components.

    For each edge-connected component:
    1. Drops degenerate triangles (repeated vertices).
    2. Runs BFS across manifold edges (shared by exactly 2 faces) so adjacent triangles
       agree on half-edge orientation, repairing opposite-winding CAD export seams.
    3. Flips any closed/net-negative-volume component so normals point outward (positive
       signed volume), ensuring consistent rendering (FrontSide) and solid-inside checks.
    """
    if len(mesh.v) == 0 or len(mesh.f) == 0:
        return mesh
    from collections import deque

    v = np.asarray(mesh.v, dtype=float)
    f = np.asarray(mesh.f, dtype=np.int64).copy()
    valid = (f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])
    if not np.all(valid):
        f = f[valid]
    nf = len(f)
    if nf == 0:
        return Mesh(v, f)

    # Vectorized edge extraction: build all directed half-edges, normalize to (min, max)
    e01 = f[:, [0, 1]]  # (nf, 2)
    e12 = f[:, [1, 2]]
    e20 = f[:, [2, 0]]
    all_edges = np.concatenate([e01, e12, e20], axis=0)  # (3*nf, 2)
    all_face_idx = np.tile(np.arange(nf, dtype=np.int64), 3)  # (3*nf,)
    # Direction: +1 if u < w (first col < second col), -1 otherwise
    u_col = all_edges[:, 0]
    w_col = all_edges[:, 1]
    dirs = np.where(u_col < w_col, 1, -1).astype(np.int64)
    # Normalize to (min, max)
    edge_min = np.minimum(u_col, w_col)
    edge_max = np.maximum(u_col, w_col)
    # Unique undirected edges
    edge_keys = edge_min.astype(np.int64) * (int(v.shape[0]) + 1) + edge_max.astype(np.int64)
    uniq_keys, inverse, counts = np.unique(edge_keys, return_inverse=True, return_counts=True)
    # For manifold edges (count == 2), build adjacency
    manifold_mask = counts == 2
    manifold_uniq = uniq_keys[manifold_mask]
    # Find which half-edges belong to manifold edges
    is_manifold = manifold_mask[inverse]
    mf_edge_ids = inverse[is_manifold]  # index into manifold_uniq
    mf_face_idx = all_face_idx[is_manifold]
    mf_dirs = dirs[is_manifold]
    # Sort by edge_id so pairs are adjacent
    sort_order = np.argsort(mf_edge_ids, kind="stable")
    mf_edge_ids = mf_edge_ids[sort_order]
    mf_face_idx = mf_face_idx[sort_order]
    mf_dirs = mf_dirs[sort_order]
    # Pairs: consecutive entries with same edge_id
    pair_mask = np.zeros(len(mf_edge_ids), dtype=bool)
    pair_mask[:-1] = mf_edge_ids[:-1] == mf_edge_ids[1:]
    pair_starts = np.where(pair_mask)[0]
    if len(pair_starts) > 0:
        f1_arr = mf_face_idx[pair_starts]
        f2_arr = mf_face_idx[pair_starts + 1]
        d1_arr = mf_dirs[pair_starts]
        d2_arr = mf_dirs[pair_starts + 1]
        same_dir = d1_arr == d2_arr
        # Build adjacency lists
        adj: list[list[tuple[int, bool]]] = [[] for _ in range(nf)]
        for i in range(len(f1_arr)):
            adj[int(f1_arr[i])].append((int(f2_arr[i]), bool(same_dir[i])))
            adj[int(f2_arr[i])].append((int(f1_arr[i]), bool(same_dir[i])))
    else:
        adj = [[] for _ in range(nf)]

    visited = np.zeros(nf, dtype=bool)
    flip = np.zeros(nf, dtype=bool)
    changed = False

    for start in range(nf):
        if visited[start]:
            continue
        comp: list[int] = [start]
        visited[start] = True
        q = deque([start])
        while q:
            cur = q.popleft()
            cur_flip = bool(flip[cur])
            for nb, same_dir in adj[cur]:
                if not visited[nb]:
                    visited[nb] = True
                    nb_flip = (not cur_flip) if same_dir else cur_flip
                    flip[nb] = nb_flip
                    if nb_flip:
                        changed = True
                    q.append(nb)
                    comp.append(nb)

        cidx = np.asarray(comp, dtype=np.int64)
        cf = f[cidx].copy()
        cflip = flip[cidx]
        if np.any(cflip):
            cf[cflip] = cf[cflip][:, [0, 2, 1]]
        a = v[cf[:, 0]]
        b = v[cf[:, 1]]
        c = v[cf[:, 2]]
        svol = float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0
        if svol < -1e-6:
            cf = cf[:, [0, 2, 1]]
            changed = True
        f[cidx] = cf

    if not changed and len(f) == len(mesh.f):
        return mesh
    return Mesh(v, f)


# ---------------------------------------------------------------- primitives

def box(sx: float, sy: float, sz: float, center: tuple[float, float, float] = (0, 0, 0)) -> Mesh:
    cx, cy, cz = center
    x, y, z = sx / 2, sy / 2, sz / 2
    v = np.array([[-x, -y, -z], [x, -y, -z], [x, y, -z], [-x, y, -z],
                  [-x, -y, z], [x, -y, z], [x, y, z], [-x, y, z]], dtype=float) + [cx, cy, cz]
    f = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                  [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]], dtype=np.int64)
    return Mesh(v, f)


def cylinder(r: float, h: float, axis: str = "z", center: tuple[float, float, float] = (0, 0, 0),
             n: int = 24) -> Mesh:
    ang = np.linspace(0, 2 * math.pi, n, endpoint=False)
    ring = np.stack([r * np.cos(ang), r * np.sin(ang)], axis=1)
    bot = np.column_stack([ring, np.full(n, -h / 2)])
    top = np.column_stack([ring, np.full(n, h / 2)])
    v = np.vstack([bot, top, [[0, 0, -h / 2], [0, 0, h / 2]]])
    f = []
    cb, ct = 2 * n, 2 * n + 1
    for i in range(n):
        j = (i + 1) % n
        f += [[i, j, n + j], [i, n + j, n + i], [cb, j, i], [ct, n + i, n + j]]
    v = v[:, {"z": [0, 1, 2], "x": [2, 0, 1], "y": [1, 2, 0]}[axis]]
    return Mesh(v + np.asarray(center, dtype=float), np.asarray(f, dtype=np.int64))



def tube(r_out: float, r_in: float, h: float, axis: str = "z", center: tuple[float, float, float] = (0, 0, 0),
         n: int = 24) -> Mesh:
    """A closed tube (a wheel with a bore, a nut, a bush): outer and inner walls and two annular ends."""
    ang = np.linspace(0, 2 * math.pi, n, endpoint=False)
    c, s_ = np.cos(ang), np.sin(ang)
    rings = [np.column_stack([r * c, r * s_, np.full(n, z)]) for r, z in
             ((r_out, -h / 2), (r_out, h / 2), (r_in, -h / 2), (r_in, h / 2))]
    v = np.vstack(rings)
    ob, ot, ib, it = 0, n, 2 * n, 3 * n
    f = []
    for i in range(n):
        j = (i + 1) % n
        f += [[ob + i, ob + j, ot + j], [ob + i, ot + j, ot + i],      # outer wall, facing out
              [ib + i, it + j, ib + j], [ib + i, it + i, it + j],      # inner wall, facing the bore
              [ob + i, ib + j, ob + j], [ob + i, ib + i, ib + j],      # bottom end
              [ot + i, ot + j, it + j], [ot + i, it + j, it + i]]      # top end
    v = v[:, {"z": [0, 1, 2], "x": [2, 0, 1], "y": [1, 2, 0]}[axis]]
    return Mesh(v + np.asarray(center, dtype=float), np.asarray(f, dtype=np.int64))

# ---------------------------------------------------------------- STL

def read_stl(path: str | Path) -> Mesh:
    p = Path(path)
    _MAX_STL_BYTES = 500 * 1024 * 1024  # 500 MB
    if p.stat().st_size > _MAX_STL_BYTES:
        raise ValueError(f"{path}: file exceeds maximum allowed size of {_MAX_STL_BYTES} bytes")
    data = p.read_bytes()
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if 84 + 50 * n == len(data):
            rec = np.frombuffer(data, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]),
                                count=n, offset=84)
            tri = rec["v"].astype(float).reshape(-1, 3)
            return _weld(tri)
    pts = []
    for line in data.decode("utf-8", "replace").splitlines():
        s = line.strip().split()
        if s[:1] == ["vertex"] and len(s) >= 4:
            pts.append([float(s[1]), float(s[2]), float(s[3])])
    if not pts:
        raise ValueError(f"{path}: no vertex lines found in ASCII STL")
    return _weld(np.asarray(pts, dtype=float).reshape(-1, 3))


def _weld(tri_pts: np.ndarray, dp: int = 5) -> Mesh:
    if len(tri_pts) == 0:
        return Mesh(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
    key = np.round(tri_pts, dp)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    return Mesh(uniq.astype(float), inv.reshape(-1, 3).astype(np.int64))


def write_stl(mesh: Mesh, path: str | Path) -> None:
    tri = mesh.v[mesh.f].astype("<f4")
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = (n / np.where(ln == 0, 1, ln)).astype("<f4")
    rec = np.zeros(len(tri), dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    rec["n"], rec["v"] = n, tri
    Path(path).write_bytes(b"mfgr assembly mesh".ljust(80, b" ") + struct.pack("<I", len(tri)) + rec.tobytes())


# ---------------------------------------------------------------- GLB

def write_glb(mesh: Mesh, path: str | Path) -> None:
    """One mesh, one primitive, positions + normals (flat, per face) + indices, in mm."""
    tri = mesh.v[mesh.f].reshape(-1, 3).astype("<f4")
    n = np.cross(mesh.v[mesh.f[:, 1]] - mesh.v[mesh.f[:, 0]], mesh.v[mesh.f[:, 2]] - mesh.v[mesh.f[:, 0]])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.repeat(n / np.where(ln == 0, 1, ln), 3, axis=0).astype("<f4")
    idx = np.arange(len(tri), dtype="<u4")
    pos_b, nrm_b, idx_b = tri.tobytes(), n.tobytes(), idx.tobytes()
    lo = tri.min(axis=0).tolist() if len(tri) else [0, 0, 0]
    hi = tri.max(axis=0).tolist() if len(tri) else [0, 0, 0]
    gltf = {
        "asset": {"version": "2.0", "generator": "mfgr.assembly"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2}]}],
        "buffers": [{"byteLength": len(pos_b) + len(nrm_b) + len(idx_b)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_b), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_b), "byteLength": len(nrm_b), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_b) + len(nrm_b), "byteLength": len(idx_b), "target": 34963}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(tri), "type": "VEC3", "min": lo, "max": hi},
            {"bufferView": 1, "componentType": 5126, "count": len(tri), "type": "VEC3"},
            {"bufferView": 2, "componentType": 5125, "count": len(idx), "type": "SCALAR"}],
    }
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    binb = pos_b + nrm_b + idx_b
    binb += b"\0" * (-len(binb) % 4)
    total = 12 + 8 + len(js) + 8 + len(binb)
    Path(path).write_bytes(struct.pack("<III", 0x46546C67, 2, total) + struct.pack("<II", len(js), 0x4E4F534A) + js
                           + struct.pack("<II", len(binb), 0x004E4942) + binb)


_CT = {5126: "<f4", 5125: "<u4", 5123: "<u2", 5121: "<u1"}
_NC = {"SCALAR": 1, "VEC3": 3, "VEC4": 4, "VEC2": 2, "MAT4": 16}


def read_glb(path: str | Path) -> Mesh:
    """Every triangle primitive of every node, with the node transforms applied."""
    p = Path(path)
    _MAX_GLB_BYTES = 500 * 1024 * 1024  # 500 MB
    if p.stat().st_size > _MAX_GLB_BYTES:
        raise ValueError(f"{path}: file exceeds maximum allowed size of {_MAX_GLB_BYTES} bytes")
    data = p.read_bytes()
    magic, _ver, _len = struct.unpack("<III", data[:12])
    if magic != 0x46546C67:
        raise ValueError(f"{path}: not a GLB file")
    off, gltf, binb = 12, None, b""
    while off < len(data):
        clen, ctype = struct.unpack("<II", data[off:off + 8])
        chunk = data[off + 8:off + 8 + clen]
        if ctype == 0x4E4F534A:
            gltf = json.loads(chunk)
        elif ctype == 0x004E4942:
            binb = chunk
        off += 8 + clen
    if gltf is None:
        raise ValueError(f"{path}: GLB has no JSON chunk")

    def acc(i: int) -> np.ndarray:
        if i < 0 or i >= len(gltf["accessors"]):
            raise ValueError(f"GLB accessor index {i} out of range (have {len(gltf['accessors'])})")
        a = gltf["accessors"][i]
        for key in ("bufferView", "componentType", "count", "type"):
            if key not in a:
                raise ValueError(f"GLB accessor {i} missing required key '{key}'")
        if a["componentType"] not in _CT:
            raise ValueError(f"GLB accessor {i} has unknown componentType {a['componentType']}")
        if a["type"] not in _NC:
            raise ValueError(f"GLB accessor {i} has unknown type '{a['type']}'")
        bv_idx = a["bufferView"]
        if bv_idx < 0 or bv_idx >= len(gltf["bufferViews"]):
            raise ValueError(f"GLB accessor {i} references bufferView {bv_idx} out of range")
        bv = gltf["bufferViews"][bv_idx]
        dt = np.dtype(_CT[a["componentType"]])
        nc = _NC[a["type"]]
        start = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        stride = bv.get("byteStride")
        if stride and stride != dt.itemsize * nc:
            rows = [np.frombuffer(binb, dtype=dt, count=nc, offset=start + k * stride) for k in range(a["count"])]
            return np.asarray(rows)
        return np.frombuffer(binb, dtype=dt, count=a["count"] * nc, offset=start).reshape(a["count"], nc) \
            if nc > 1 else np.frombuffer(binb, dtype=dt, count=a["count"], offset=start)

    def node_mat(nd: dict) -> np.ndarray:
        if "matrix" in nd:
            return np.asarray(nd["matrix"], dtype=float).reshape(4, 4).T
        M = np.eye(4)
        if "scale" in nd:
            M = np.diag([*nd["scale"], 1.0]) @ M
        if "rotation" in nd:
            x, y, z, w = nd["rotation"]
            n = math.sqrt(x * x + y * y + z * z + w * w)
            if n < 1e-12:
                raise ValueError("GLB node has zero-magnitude quaternion rotation")
            x, y, z, w = x / n, y / n, z / n, w / n
            R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                          [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                          [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
            RM = np.eye(4)
            RM[:3, :3] = R
            M = RM @ M
        if "translation" in nd:
            T = np.eye(4)
            T[:3, 3] = nd["translation"]
            M = T @ M
        return M

    out: list[Mesh] = []

    def walk(ni: int, parent: np.ndarray, depth: int = 0, path: set[int] | None = None) -> None:
        if path is None:
            path = set()
        if ni in path:
            raise ValueError(f"GLB node graph contains a cycle at node {ni}")
        if depth > 256:
            raise ValueError(f"GLB node graph exceeds maximum depth of 256")
        path.add(ni)
        nd = gltf["nodes"][ni]
        M = parent @ node_mat(nd)
        if "mesh" in nd:
            for prim in gltf["meshes"][nd["mesh"]]["primitives"]:
                if prim.get("mode", 4) != 4:
                    continue
                v = acc(prim["attributes"]["POSITION"]).astype(float)
                f = acc(prim["indices"]).astype(np.int64).reshape(-1, 3) if "indices" in prim \
                    else np.arange(len(v)).reshape(-1, 3)
                out.append(Mesh(v @ M[:3, :3].T + M[:3, 3], f))
        for c in nd.get("children", []):
            walk(c, M, depth + 1, path)
        path.remove(ni)

    scene = gltf.get("scenes", [{"nodes": list(range(len(gltf.get("nodes", []))))}])[gltf.get("scene", 0)]
    for ni in scene.get("nodes", []):
        walk(ni, np.eye(4))
    m = merge(out)
    # GLBs with flat normals repeat each corner per face: weld them so edges are shared
    return _weld(m.v[m.f].reshape(-1, 3)) if len(m.f) else m


def read_step_solids(path: str | Path, deflection: float = 0.5) -> list[Mesh]:
    """Tessellate each solid body in a multi-body STEP file directly into a Mesh via OCCT."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    to_face = getattr(TopoDS, "Face_s", None) or TopoDS.Face
    rdr = STEPControl_Reader()
    if rdr.ReadFile(str(path)) != IFSelect_RetDone:
        raise ValueError(f"{path}: failed to read STEP file")
    rdr.TransferRoots()
    shape = rdr.OneShape()
    BRepMesh_IncrementalMesh(shape, deflection)

    solids: list[Mesh] = []
    ex_s = TopExp_Explorer(shape, TopAbs_SOLID)
    while ex_s.More():
        solid = ex_s.Current()
        tris: list[list[float]] = []
        ex_f = TopExp_Explorer(solid, TopAbs_FACE)
        while ex_f.More():
            face = to_face(ex_f.Current())
            loc = TopLoc_Location()
            tri = BRep_Tool.Triangulation_s(face, loc)
            if tri is not None:
                trsf = loc.Transformation()
                rev = face.Orientation() == TopAbs_REVERSED
                for i in range(1, tri.NbTriangles() + 1):
                    n1, n2, n3 = tri.Triangle(i).Get()
                    if rev:
                        n2, n3 = n3, n2
                    for ni in (n1, n2, n3):
                        p = tri.Node(ni).Transformed(trsf)
                        tris.append([p.X(), p.Y(), p.Z()])
            ex_f.Next()
        if tris:
            solids.append(_weld(np.asarray(tris, dtype=float)))
        ex_s.Next()
    if not solids:
        raise ValueError(f"{path}: STEP file contains no solid bodies (or no tessellatable faces)")
    return solids


def meshes_from_step_compound(
    step_path: str | Path,
    manifest: list[dict],
    deflection: float = 0.5,
) -> dict[str, Mesh]:
    """Match tessellated solids from a multi-body STEP file to manifest entries by bounding box.

    Each manifest dict carries ``part_number`` and optional ``bbox_size_mm`` (sx, sy, sz) and/or
    ``center_mm`` (cx, cy, cz). When no hints are given, solids are paired in order.
    """
    solids = read_step_solids(step_path, deflection=deflection)
    used: set[int] = set()
    out: dict[str, Mesh] = {}
    for entry in manifest:
        pn = entry["part_number"]
        want_size = entry.get("bbox_size_mm")
        want_ctr = entry.get("center_mm")
        best_i, best_err = None, math.inf
        for i, m in enumerate(solids):
            if i in used:
                continue
            lo, hi = m.bounds
            sz = np.sort(hi - lo)
            ctr = (lo + hi) / 2.0
            err = 0.0
            if want_size is not None:
                err += float(np.linalg.norm(sz - np.sort(np.asarray(want_size, dtype=float))))
            if want_ctr is not None:
                err += float(np.linalg.norm(ctr - np.asarray(want_ctr, dtype=float)))
            if err < best_err:
                best_err, best_i = err, i
        if best_i is not None:
            used.add(best_i)
            out[pn] = solids[best_i]
    return out


def read_mesh(path: str | Path) -> Mesh:
    p = Path(path)
    suf = p.suffix.lower()
    if suf == ".stl":
        return read_stl(p)
    if suf in (".glb",):
        return read_glb(p)
    if suf in (".step", ".stp"):
        return merge(read_step_solids(p))
    raise ValueError(f"{p.name}: meshes are .stl, .glb or .step")


# ---------------------------------------------------------------- simplification

@dataclass
class DecimatedEnvelope:
    """A simplified mesh with a guaranteed two-sided Hausdorff error bound (mm).

    Every point on the original surface lies within ``error_mm`` of ``mesh``, and every point on
    ``mesh`` lies within ``error_mm`` of the original surface. Inflating ``mesh`` (or each of its
    triangle AABBs) by ``error_mm`` therefore produces a strictly conservative outer envelope.
    """

    mesh: Mesh
    error_mm: float
    orig_faces: int
    dec_faces: int
    cell_mm: float = 0.0


#: tight Hausdorff error budget (mm) for exact-surface-class conservative envelopes
EXACT_DECIMATE_ERROR_MM = 0.02


def _cluster_conservative(mesh: Mesh, lo: np.ndarray, size: float) -> tuple[Mesh, float] | None:
    """One grid vertex-clustering pass returning ``(decimated_mesh, exact_hausdorff_bound_mm)``
    or ``None`` if clustering collapses any vertex cluster out of all surviving faces."""
    if size <= 0.0:
        return None
    key = np.floor((mesh.v - lo) / size).astype(np.int64)
    kmax = key.max(axis=0)
    nx, ny, nz = int(kmax[0]) + 1, int(kmax[1]) + 1, int(kmax[2]) + 1
    if nx > 0 and ny > 0 and nz > 0 and nx * ny * nz < (1 << 62):
        flat = (key[:, 0] * ny + key[:, 1]) * nz + key[:, 2]
        uniq, inv = np.unique(flat, return_inverse=True)
    else:
        uniq, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    nc = len(uniq)
    if nc < 3:
        return None
    if nc >= len(mesh.v):
        # Cell size is finer than every vertex pair: no simplification occurs, exact mesh has 0 error
        return mesh, 0.0
    # Bounding-box midpoint per cluster minimizes the worst-case L2 displacement inside the cell
    c_min = np.full((nc, 3), np.inf, dtype=float)
    c_max = np.full((nc, 3), -np.inf, dtype=float)
    np.minimum.at(c_min, inv, mesh.v)
    np.maximum.at(c_max, inv, mesh.v)
    nv = 0.5 * (c_min + c_max)

    nf = inv[mesh.f]
    keep = (nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])
    if not keep.any():
        return None
    nf_k = nf[keep]
    s_nf = np.sort(nf_k, axis=1)
    if nc < 1_500_000:
        fkey = (s_nf[:, 0].astype(np.int64) * nc + s_nf[:, 1].astype(np.int64)) * nc + s_nf[:, 2].astype(np.int64)
        _, first_idx = np.unique(fkey, return_index=True)
    else:
        _, first_idx = np.unique(s_nf, axis=0, return_index=True)
    faces = nf_k[np.sort(first_idx)]

    # Every cluster vertex must lie on at least one surviving face so point-collapsed triangles
    # stay within eps_v of the decimated surface
    used = np.zeros(nc, dtype=bool)
    used[faces.ravel()] = True
    if not used.all():
        return None

    eps_v = float(np.linalg.norm(mesh.v - nv[inv], axis=1).max())

    # Triangles that collapsed to an edge (2 distinct clusters) are within eps_v of that edge;
    # if the edge is not part of a surviving face, add half the orphan edge length so every point
    # on the collapsed triangle is within eps_v + orphan_err of its surviving endpoint vertices.
    orphan_err = 0.0
    dropped = nf[~keep]
    if len(dropped) > 0:
        same_all = (dropped[:, 0] == dropped[:, 1]) & (dropped[:, 1] == dropped[:, 2])
        edge_drop = dropped[~same_all]
        if len(edge_drop) > 0:
            du = edge_drop.min(axis=1).astype(np.int64)
            dw = edge_drop.max(axis=1).astype(np.int64)
            d_keys = np.unique(du * nc + dw)
            se = np.vstack([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
            su = np.minimum(se[:, 0], se[:, 1]).astype(np.int64)
            sw = np.maximum(se[:, 0], se[:, 1]).astype(np.int64)
            s_keys = np.unique(su * nc + sw)
            in_surv = np.isin(d_keys, s_keys, assume_unique=True)
            if not in_surv.all():
                miss = d_keys[~in_surv]
                mu = miss // nc
                mw = miss % nc
                orphan_err = 0.5 * float(np.linalg.norm(nv[mu] - nv[mw], axis=1).max())

    return Mesh(nv, faces.astype(np.int64, copy=False)), eps_v + orphan_err


def conservative_decimate(
    mesh: Mesh,
    max_faces: int = 2000,
    max_error_mm: float | None = None,
) -> DecimatedEnvelope:
    """Decimate ``mesh`` for collision broad/mid-phase with a certified two-sided Hausdorff
    error bound (``error_mm``). Never drops isolated clusters; falls back to the exact mesh
    (``error_mm = 0.0``) if no valid simplification meets ``max_error_mm``.

    Used strictly for conservative broad-phase AABB/BVH culling; exact penetration and clearance
    confirmation in ``mfgr.assembly.collide`` always operates on the un-decimated full-resolution
    mesh via ``TriBVH.nearest_distance()``.
    """
    n_orig = len(mesh.f)
    if n_orig <= max_faces or len(mesh.v) == 0 or max_faces <= 0:
        return DecimatedEnvelope(mesh=mesh, error_mm=0.0, orig_faces=n_orig, dec_faces=n_orig, cell_mm=0.0)
    if max_error_mm is not None and max_error_mm <= 0.0:
        return DecimatedEnvelope(mesh=mesh, error_mm=0.0, orig_faces=n_orig, dec_faces=n_orig, cell_mm=0.0)

    lo, hi = mesh.bounds
    ext = np.maximum(hi - lo, 1e-6)
    diag = float(np.linalg.norm(ext))
    cells = max(4, int(math.sqrt(max_faces / 2.0)))
    # Upper cap on cell size so envelopes stay tight even on large shells
    max_cell = (max_error_mm / 0.8660254037844386) if max_error_mm is not None else (0.05 * diag)
    size = min(float(ext.max()) / cells, max_cell)

    best: DecimatedEnvelope | None = None
    for _ in range(8):
        res = _cluster_conservative(mesh, lo, size)
        if res is None:
            size *= 0.55
            continue
        dm, err = res
        if max_error_mm is not None and err > max_error_mm:
            size *= max(0.3, 0.85 * (max_error_mm / max(err, 1e-9)))
            continue
        cand = DecimatedEnvelope(mesh=dm, error_mm=err, orig_faces=n_orig, dec_faces=len(dm.f), cell_mm=size)
        if best is None or cand.dec_faces < best.dec_faces:
            best = cand
        if len(dm.f) <= max_faces * 1.3:
            return cand
        next_size = min(size * 1.45, max_cell)
        if next_size <= size * 1.02:
            break
        size = next_size

    if best is not None and best.dec_faces < n_orig:
        return best
    return DecimatedEnvelope(mesh=mesh, error_mm=0.0, orig_faces=n_orig, dec_faces=n_orig, cell_mm=0.0)


def decimate(mesh: Mesh, max_faces: int | None) -> Mesh:
    """Vertex clustering on a grid sized so roughly ``max_faces`` faces survive; degenerate
    faces are dropped. Passing ``max_faces=None`` (or ``<= 0``) disables decimation cleanly.
    Good enough for coarse preview thumbnails, never for scaled orthographic CAD views."""
    if max_faces is None or max_faces <= 0 or len(mesh.f) <= max_faces or len(mesh.v) == 0:
        return mesh
    lo, hi = mesh.bounds
    ext = np.maximum(hi - lo, 1e-6)
    cells = max(4, int(math.sqrt(max_faces / 2.0)))
    for _ in range(8):
        size = ext.max() / cells
        key = np.floor((mesh.v - lo) / size).astype(np.int64)
        uniq, inv = np.unique(key, axis=0, return_inverse=True)
        inv = inv.reshape(-1)
        sums = np.zeros((len(uniq), 3))
        np.add.at(sums, inv, mesh.v)
        cnt = np.bincount(inv, minlength=len(uniq))[:, None]
        nv = sums / cnt
        nf = inv[mesh.f]
        keep = (nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])
        nf = np.unique(np.sort(nf[keep], axis=1), axis=0, return_index=True)[1]
        faces = inv[mesh.f][keep][np.sort(nf)]
        if len(faces) == 0:
            return mesh
        if len(faces) <= max_faces * 1.3 or cells <= 4:
            return Mesh(nv, faces)
        cells = max(4, int(cells * 0.7))
    return Mesh(nv, faces) if len(faces) > 0 else mesh
