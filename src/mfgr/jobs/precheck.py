"""A cheap look at a STEP file before any geometry kernel touches it.

One streaming pass over the text counts the entities that decide how expensive and how
risky the model is: faces, planar surfaces, edges per face loop, solids, surface shells and
tessellated items. From that the job runner picks the path (a sewn triangle mesh goes the
faceted way: no feature recognition, no projected sheet) and the time budget, before the
expensive steps start. Nothing here imports OCCT, so a hostile file cannot crash it.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import asdict, dataclass

#: the same thresholds the kernel-side detection uses (mfgr.geometry._analyze)
FACETED_MIN_FACES = 1000
FACETED_SHARE = 0.9
#: a mesh-derived face has 3-4 edges; B-rep faces average well above that
FACETED_MAX_EDGES = 4.6

_ENTITY = re.compile(rb"=\s*([A-Z_][A-Z0-9_]*)\s*\(")
_COUNT = {b"ADVANCED_FACE", b"FACE_SURFACE", b"PLANE", b"ORIENTED_EDGE", b"EDGE_LOOP", b"POLY_LOOP",
          b"MANIFOLD_SOLID_BREP", b"BREP_WITH_VOIDS", b"FACETED_BREP", b"SHELL_BASED_SURFACE_MODEL",
          b"OPEN_SHELL", b"CLOSED_SHELL", b"TRIANGULATED_FACE", b"COMPLEX_TRIANGULATED_FACE",
          b"TESSELLATED_SHELL", b"TESSELLATED_SOLID", b"TRIANGULATED_SURFACE_SET"}


@dataclass
class Precheck:
    size_bytes: int
    faces: int
    planes: int
    edges_per_face: float
    solids: int
    surface_shells: int
    tessellated: int
    #: brep | faceted | mesh | surface | unknown
    kind: str
    #: the faceted path and a longer time budget apply
    heavy: bool
    truncated: bool = False
    scanned_bytes: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def precheck(step_path: str, max_scan_bytes: int = 512 * 1024 * 1024) -> Precheck:
    if not step_path or not os.path.isfile(step_path):
        return Precheck(size_bytes=0, faces=0, planes=0, edges_per_face=0.0, solids=0, surface_shells=0,
                        tessellated=0, kind="unknown", heavy=False)
    size = os.path.getsize(step_path)
    ext = os.path.splitext(step_path)[1].lower()
    if ext in (".dxf", ".svg"):
        return Precheck(size_bytes=size, faces=0, planes=0, edges_per_face=0.0, solids=0, surface_shells=0,
                        tessellated=0, kind="unknown", heavy=False)
    if ext in (".stl", ".obj", ".glb", ".3mf"):
        mesh_heavy = size > 10 * 1024 * 1024
        mesh_faces = max(1, size // 50) if mesh_heavy else 0
        return Precheck(size_bytes=size, faces=mesh_faces, planes=0, edges_per_face=0.0, solids=1, surface_shells=0,
                        tessellated=1, kind="mesh", heavy=mesh_heavy)
    counts = dict.fromkeys(_COUNT, 0)
    max_scan = max(0, int(max_scan_bytes))
    chunk_size = 1 << 20
    max_line_bytes = 1 << 20
    read = 0
    oversized_line = False

    def _scan_record(rec: bytes) -> None:
        for m in _ENTITY.finditer(rec):
            name = m.group(1)
            if name in counts:
                counts[name] += 1
        # complex entities: "#12 = ( ... MANIFOLD_SOLID_BREP ( ..." have no "= NAME(" prefix
        if b"BREP" in rec and (rec.lstrip()[:1] == b"(" or b"=(" in rec or b"= (" in rec):
            # Strip STEP comments (* ... *) and quoted strings to avoid false matches
            clean = re.sub(rb"\([^)]*\)", b"", rec)
            clean = re.sub(rb"'[^']*'", b"", clean)
            for name in (b"MANIFOLD_SOLID_BREP", b"BREP_WITH_VOIDS", b"FACETED_BREP"):
                if name + b"(" in clean or name + b" (" in clean:
                    counts[name] += 1

    buf = b""
    with open(step_path, "rb") as fh:
        while read < max_scan:
            to_read = min(chunk_size, max_scan - read)
            chunk = fh.read(to_read)
            if not chunk:
                break
            read += len(chunk)
            buf += chunk
            while True:
                nl = buf.find(b"\n")
                if nl != -1:
                    _scan_record(buf[:nl + 1])
                    buf = buf[nl + 1:]
                    continue
                if len(buf) > max_line_bytes:
                    oversized_line = True
                    semi = buf.rfind(b";")
                    if semi != -1 and len(buf) - semi <= 2048:
                        _scan_record(buf[:semi + 1])
                        buf = buf[semi + 1:]
                    else:
                        cut = buf.rfind(b"=", max(0, len(buf) - 256))
                        if cut == -1 or cut == 0:
                            cut = max(1, len(buf) - 256)
                        _scan_record(buf[:cut])
                        buf = buf[cut:]
                break
        if buf:
            if b"\n" not in buf and len(buf) > max_line_bytes:
                oversized_line = True
            _scan_record(buf)
    truncated = size > max_scan and read >= max_scan
    faces = counts[b"ADVANCED_FACE"] + counts[b"FACE_SURFACE"]
    loops = counts[b"EDGE_LOOP"] or 1
    epf = counts[b"ORIENTED_EDGE"] / loops if counts[b"EDGE_LOOP"] else 0.0
    solids = counts[b"MANIFOLD_SOLID_BREP"] + counts[b"BREP_WITH_VOIDS"] + counts[b"FACETED_BREP"]
    shells = counts[b"SHELL_BASED_SURFACE_MODEL"] + counts[b"OPEN_SHELL"]
    tess = sum(counts[k] for k in (b"TRIANGULATED_FACE", b"COMPLEX_TRIANGULATED_FACE", b"TESSELLATED_SHELL",
                                   b"TESSELLATED_SOLID", b"TRIANGULATED_SURFACE_SET"))
    if tess and not faces:
        kind = "mesh"
    elif counts[b"FACETED_BREP"] or counts[b"POLY_LOOP"] > FACETED_MIN_FACES:
        kind = "faceted"
    elif (faces >= FACETED_MIN_FACES and counts[b"PLANE"] >= FACETED_SHARE * faces
          and 0 < epf <= FACETED_MAX_EDGES):
        kind = "faceted"
    elif solids:
        kind = "brep"
    elif shells:
        kind = "surface"
    else:
        kind = "unknown"
    return Precheck(size_bytes=size, faces=faces, planes=counts[b"PLANE"], edges_per_face=round(epf, 2),
                    solids=solids, surface_shells=shells, tessellated=tess, kind=kind,
                    heavy=kind in ("faceted", "mesh") or faces > 5000 or truncated or oversized_line,
                    truncated=truncated, scanned_bytes=read)


#: the job's wall-clock budget: a base, plus time per face over the free allowance (a 15,000
#: facet mesh needs minutes, a bracket seconds), capped
TIMEOUT_FREE_FACES = 2000
TIMEOUT_S_PER_FACE = 0.03
MAX_TIMEOUT_S = 1800.0


def job_timeout(pc: Precheck | None, base_s: float) -> float:
    if not (isinstance(base_s, (int, float)) and math.isfinite(base_s) and base_s > 0):
        base_s = 60.0
    base_s = min(base_s, MAX_TIMEOUT_S)
    faces = pc.faces if pc else 0
    extra = max(0, faces - TIMEOUT_FREE_FACES) * TIMEOUT_S_PER_FACE
    return min(base_s + extra, max(base_s, MAX_TIMEOUT_S))
