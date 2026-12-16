"""Binary glTF (GLB) export with one mesh node per B-rep face.

Node ``face_<i>`` (with ``extras.face_id == i``) holds the triangles of face id ``i``,
so the viewer can map a picked triangle straight back to a feature's ``face_ids``.
Coordinates stay in millimetres in part space; the root node ``part`` carries a
-90 deg X rotation so Z-up CAD data shows upright in Y-up glTF viewers.
"""

from __future__ import annotations

import json
import logging
import os
import struct
import tempfile
from pathlib import Path

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location

from ._occ import TopTools_IndexedMapOfShape, bbox, face_list

log = logging.getLogger(__name__)

FLOAT, UINT = 5126, 5125
ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963


def _glb_error(msg: str) -> ValueError:
    """Return a GeometryError when the package is initialized, avoiding import cycles."""
    try:
        from . import GeometryError

        return GeometryError(msg)
    except ImportError:
        return ValueError(msg)


def _face_mesh(face) -> tuple[np.ndarray, np.ndarray] | None:
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None or tri.NbNodes() == 0 or tri.NbTriangles() == 0:
        return None
    trsf = loc.Transformation()
    n_nodes = tri.NbNodes()
    pts = np.empty((n_nodes, 3), dtype=np.float64)
    for i in range(1, n_nodes + 1):
        p = tri.Node(i).Transformed(trsf)
        pts[i - 1] = (p.X(), p.Y(), p.Z())
    rev = face.Orientation() == TopAbs_REVERSED
    idx = np.empty((tri.NbTriangles(), 3), dtype=np.uint32)
    for i in range(1, tri.NbTriangles() + 1):
        t = tri.Triangle(i)
        a, b, c = t.Value(1) - 1, t.Value(2) - 1, t.Value(3) - 1
        idx[i - 1] = (a, c, b) if rev else (a, b, c)
    return pts, idx


def _normals(pts: np.ndarray, idx: np.ndarray) -> np.ndarray:
    n_pts = pts.shape[0]
    if n_pts == 0 or idx.shape[0] == 0:
        return np.zeros((n_pts, 3), dtype=np.float64)
    tri = pts[idx]
    fn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    flat_idx = idx.ravel()
    fn_rep = np.repeat(fn, 3, axis=0)
    n = np.column_stack([
        np.bincount(flat_idx, weights=fn_rep[:, k], minlength=n_pts)
        for k in range(3)
    ])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    ln[ln == 0] = 1.0
    return n / ln


def export_glb(shape, path: str) -> int:
    """Tessellate and atomically write ``path``. Returns the number of meshed face nodes written."""
    lo, hi = bbox(shape)
    diag = float(np.linalg.norm(hi - lo))
    if not np.isfinite(diag) or diag <= 0.0:
        diag = 1.0
    mesher = BRepMesh_IncrementalMesh(shape, max(0.01, diag * 1e-3), False, 0.35, True)
    if hasattr(mesher, "IsDone") and not mesher.IsDone():
        raise _glb_error("GLB tessellation failed (mesher did not finish)")

    faces = face_list(shape)
    if not faces:
        raise _glb_error("GLB export failed: shape has no faces to tessellate")
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    if fmap.Extent() != len(faces):
        raise _glb_error(f"GLB face index mismatch: face_list={len(faces)} vs fmap={fmap.Extent()}")

    blob = bytearray()
    views, accessors, meshes, nodes = [], [], [], []
    meshed_count = 0
    skipped_faces: list[int] = []

    def add_view(data: bytes, target: int) -> int:
        while len(blob) % 4:
            blob.append(0)
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(data), "target": target})
        blob.extend(data)
        return len(views) - 1

    for i, f in enumerate(faces):
        mapped = fmap.FindIndex(f) - 1
        face_id = mapped if mapped >= 0 else i
        if face_id != i:
            raise _glb_error(f"GLB canonical face order mismatch at {i}: TopExp mapped {face_id}")
        node: dict = {"name": f"face_{face_id}", "extras": {"face_id": face_id}}
        m = _face_mesh(f)
        if m is None or m[0].shape[0] == 0 or m[1].shape[0] == 0:
            skipped_faces.append(face_id)
            node["extras"]["mesh_skipped"] = True
            nodes.append(node)
            continue
        pts, idx = m
        if not np.all(np.isfinite(pts)):
            raise _glb_error(f"GLB face {face_id} contains non-finite vertex coordinates")
        nrm = _normals(pts, idx)
        p32 = pts.astype(np.float32)
        vp = add_view(p32.tobytes(), ARRAY_BUFFER)
        vn = add_view(nrm.astype(np.float32).tobytes(), ARRAY_BUFFER)
        vi = add_view(idx.astype(np.uint32).tobytes(), ELEMENT_ARRAY_BUFFER)
        accessors.append({
            "bufferView": vp, "componentType": FLOAT, "count": len(p32), "type": "VEC3",
            "min": [float(x) for x in p32.min(axis=0)], "max": [float(x) for x in p32.max(axis=0)],
        })
        ap = len(accessors) - 1
        accessors.append({"bufferView": vn, "componentType": FLOAT, "count": len(p32), "type": "VEC3"})
        an = len(accessors) - 1
        accessors.append({"bufferView": vi, "componentType": UINT, "count": int(idx.size), "type": "SCALAR"})
        ai = len(accessors) - 1
        meshes.append({
            "name": f"face_{face_id}",
            "primitives": [{"attributes": {"POSITION": ap, "NORMAL": an}, "indices": ai, "mode": 4}],
        })
        node["mesh"] = len(meshes) - 1
        meshed_count += 1
        nodes.append(node)

    if skipped_faces:
        log.warning("GLB export skipped %d unmeshed face(s): %s", len(skipped_faces), skipped_faces)
    if meshed_count == 0 or not meshes:
        raise _glb_error(f"GLB tessellation produced zero meshed faces out of {len(faces)} faces")

    root = {"name": "part", "rotation": [-0.7071067811865476, 0.0, 0.0, 0.7071067811865476],
            "children": list(range(1, len(nodes) + 1))}
    while len(blob) % 4:
        blob.append(0)
    doc = {
        "asset": {"version": "2.0", "generator": "mfgr.geometry", "extras": {"units": "mm"}},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [root] + nodes,
        "meshes": meshes,
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}],
    }
    js = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    bin_chunk_bytes = 8 + len(blob)
    total_bytes = 12 + 8 + len(js) + bin_chunk_bytes

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=out.parent, prefix=f".{out.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = fh.name
            fh.write(struct.pack("<III", 0x46546C67, 2, total_bytes))
            fh.write(struct.pack("<II", len(js), 0x4E4F534A))
            fh.write(js)
            fh.write(struct.pack("<II", len(blob), 0x004E4942))
            fh.write(memoryview(blob))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, out)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError as exc:
                log.debug("Failed to unlink temporary GLB %s: %s", tmp_path, exc)
    return meshed_count
