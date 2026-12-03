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
        v = self.v @ M[:3, :3].T + M[:3, 3]
        return Mesh(v, self.f.copy())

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
    data = Path(path).read_bytes()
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
    data = Path(path).read_bytes()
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
        a = gltf["accessors"][i]
        bv = gltf["bufferViews"][a["bufferView"]]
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

    def walk(ni: int, parent: np.ndarray) -> None:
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
            walk(c, M)

    scene = gltf.get("scenes", [{"nodes": list(range(len(gltf.get("nodes", []))))}])[gltf.get("scene", 0)]
    for ni in scene.get("nodes", []):
        walk(ni, np.eye(4))
    m = merge(out)
    # GLBs with flat normals repeat each corner per face: weld them so edges are shared
    return _weld(m.v[m.f].reshape(-1, 3)) if len(m.f) else m


def read_mesh(path: str | Path) -> Mesh:
    p = Path(path)
    suf = p.suffix.lower()
    if suf == ".stl":
        return read_stl(p)
    if suf in (".glb",):
        return read_glb(p)
    raise ValueError(f"{p.name}: meshes are .stl or .glb")


# ---------------------------------------------------------------- simplification

def decimate(mesh: Mesh, max_faces: int) -> Mesh:
    """Vertex clustering on a grid sized so roughly ``max_faces`` faces survive; degenerate
    faces are dropped. Good enough for drawings and step images, never for analysis."""
    if len(mesh.f) <= max_faces or len(mesh.v) == 0:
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
        if len(faces) <= max_faces * 1.3 or cells <= 4:
            return Mesh(nv, faces)
        cells = max(4, int(cells * 0.7))
    return Mesh(nv, faces)
