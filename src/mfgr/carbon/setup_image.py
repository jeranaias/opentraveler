"""Setup picture for a machining operation: the part as the operator sees it in that setup.

Read from the draft's GLB (one mesh node per B-rep face, ``extras.face_id``, model
coordinates in mm; :mod:`mfgr.geometry._glb`), drawn with a small z-buffer rasteriser in
numpy and written as PNG with zlib: no image library, and the same bytes for the same model.

The camera looks down the setup's access direction (``Feature.axis`` of the setup's
features, as the review page's viewer flips the part) with a tilt so walls read. The
operation's faces are drawn in the setup's colour from the viewer's palette, the rest in the
viewer's model grey, with face outlines.
"""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import numpy as np

from mfgr.model import Vec3

W, H = 960, 720  # output size
SS = 2  # supersampling
BG = (255, 255, 255)
EDGE = (42, 50, 60)  # the viewer's --edge token


def _hex(c: str) -> np.ndarray:
    c = c.lstrip("#")
    return np.array([int(c[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float64)


def read_glb_faces(path: str | Path) -> list[tuple[int, np.ndarray, np.ndarray]]:
    """[(face id, points (n,3) float64, triangles (m,3) int)] from a GLB written by mfgr.geometry."""
    data = Path(path).read_bytes()
    magic, _, _ = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:
        raise ValueError(f"{path}: not a GLB file")
    off = 12
    js, blob = None, b""
    while off < len(data):
        n, kind = struct.unpack_from("<II", data, off)
        chunk = data[off + 8: off + 8 + n]
        if kind == 0x4E4F534A:
            js = json.loads(chunk)
        elif kind == 0x004E4942:
            blob = chunk
        off += 8 + n
    if js is None:
        raise ValueError(f"{path}: no JSON chunk")
    acc, views = js.get("accessors", []), js.get("bufferViews", [])
    _index_dtypes = {5121: np.uint8, 5123: np.uint16, 5125: np.uint32}
    _pos_dtypes = {5126: np.float32}

    def arr(i: int, dtype, width: int) -> np.ndarray:
        a = acc[i]
        v = views[a["bufferView"]]
        start = v.get("byteOffset", 0) + a.get("byteOffset", 0)
        dt = np.dtype(dtype).newbyteorder("<")
        n = int(a["count"])
        if n == 0:
            return np.empty((0, width), dtype=dt) if width > 1 else np.empty((0,), dtype=dt)
        elem_bytes = width * dt.itemsize
        stride = v.get("byteStride")
        if stride not in (None, 0, elem_bytes):
            if stride < elem_bytes:
                raise ValueError(f"{path}: invalid GLB byteStride {stride} < {elem_bytes}")
            end = start + (n - 1) * stride + elem_bytes
            if start < 0 or end > len(blob):
                raise ValueError(f"{path}: GLB buffer truncated")
            raw = np.frombuffer(blob, dtype=np.uint8, count=(n - 1) * stride + elem_bytes, offset=start)
            strided = np.lib.stride_tricks.as_strided(raw, shape=(n, elem_bytes), strides=(stride, 1))
            out_arr = np.ascontiguousarray(strided).view(dt)
            return out_arr.reshape(n, width) if width > 1 else out_arr.reshape(n)
        if start < 0 or start + n * elem_bytes > len(blob):
            raise ValueError(f"{path}: GLB buffer truncated")
        count = n * width
        return np.frombuffer(blob, dtype=dt, count=count, offset=start).reshape(-1, width) if width > 1 \
            else np.frombuffer(blob, dtype=dt, count=count, offset=start)

    out = []
    for node in js.get("nodes", []):
        if "mesh" not in node or "face_id" not in (node.get("extras") or {}):
            continue
        for prim in js["meshes"][node["mesh"]]["primitives"]:
            pos_idx = prim["attributes"]["POSITION"]
            pos_ct = acc[pos_idx].get("componentType")
            if pos_ct not in _pos_dtypes:
                raise ValueError(f"{path}: unsupported POSITION componentType {pos_ct!r}")
            idx_idx = prim["indices"]
            idx_ct = acc[idx_idx].get("componentType")
            if idx_ct not in _index_dtypes:
                raise ValueError(f"{path}: unsupported indices componentType {idx_ct!r}")
            pts = arr(pos_idx, _pos_dtypes[pos_ct], 3).astype(np.float64)
            idx = arr(idx_idx, _index_dtypes[idx_ct], 1).astype(np.int64).reshape(-1, 3)
            out.append((int(node["extras"]["face_id"]), pts, idx))
    return out


def _basis(axis: Vec3) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(eye direction, screen right, screen up) for a view down ``axis`` with a tilt."""
    a = np.array([axis.x, axis.y, axis.z], dtype=np.float64)
    if not np.all(np.isfinite(a)):
        raise ValueError("non-finite axis")
    n = float(np.linalg.norm(a))
    if n < 1e-12:
        raise ValueError("degenerate axis")
    a /= n
    ref = np.array([0.0, 0.0, 1.0]) if abs(a[2]) < 0.9 else np.array([0.0, 1.0, 0.0])
    side = np.cross(ref, a)
    sn = float(np.linalg.norm(side))
    if sn < 1e-12:
        raise ValueError("axis parallel to ref")
    side /= sn
    up0 = np.cross(a, side)
    eye = a * 1.0 + side * 0.38 - up0 * 0.55  # from the access side, off-axis so walls show
    en = float(np.linalg.norm(eye))
    if en < 1e-12:
        raise ValueError("degenerate eye direction")
    eye /= en
    right = np.cross(up0, eye)
    rn = float(np.linalg.norm(right))
    if rn < 1e-12:
        raise ValueError("degenerate camera right vector")
    right /= rn
    up = np.cross(eye, right)
    return eye, right, up


def render_setup(glb: str | Path, axis: Vec3, highlight: set[int], color: str,
                 op_faces: set[int] | None = None) -> np.ndarray:
    """RGB image (H, W, 3) uint8. ``highlight``: the setup's faces; ``op_faces``: this op's
    (drawn strongest; defaults to ``highlight``)."""
    faces = read_glb_faces(glb)
    if not faces:
        raise ValueError(f"{glb}: no faces")
    op_faces = highlight if op_faces is None else op_faces
    eye, right, up = _basis(axis)
    pts_all = np.concatenate([p for _, p, _ in faces])
    lo2 = np.array([pts_all @ right, pts_all @ up]).min(axis=1)
    hi2 = np.array([pts_all @ right, pts_all @ up]).max(axis=1)
    w, h = W * SS, H * SS
    span = np.maximum(hi2 - lo2, 1e-9)
    scale = 0.86 * min(w / span[0], h / span[1])
    centre = (lo2 + hi2) / 2
    zbuf = np.full((h, w), -np.inf)
    fid = np.full((h, w), -1, dtype=np.int64)
    shade = np.zeros((h, w), dtype=np.float64)
    light = eye * 0.8 + up * 0.45 + right * 0.2
    light /= np.linalg.norm(light)
    for face_id, pts, idx in faces:
        sx = (pts @ right - centre[0]) * scale + w / 2
        sy = h / 2 - (pts @ up - centre[1]) * scale
        sz = pts @ eye
        tri = pts[idx]
        nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        ln = np.linalg.norm(nrm, axis=1)
        ok = ln > 0
        nrm[ok] /= ln[ok, None]
        lam = 0.35 + 0.65 * np.abs(nrm @ light)
        for t in np.nonzero(ok)[0]:
            i0, i1, i2 = idx[t]
            x0, x1, x2 = sx[i0], sx[i1], sx[i2]
            y0, y1, y2 = sy[i0], sy[i1], sy[i2]
            xmin, xmax = int(max(np.floor(min(x0, x1, x2)), 0)), int(min(np.ceil(max(x0, x1, x2)), w - 1))
            ymin, ymax = int(max(np.floor(min(y0, y1, y2)), 0)), int(min(np.ceil(max(y0, y1, y2)), h - 1))
            if xmin > xmax or ymin > ymax:
                continue
            den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
            if abs(den) < 1e-12:
                continue
            gx, gy = np.meshgrid(np.arange(xmin, xmax + 1) + 0.5, np.arange(ymin, ymax + 1) + 0.5)
            b0 = ((y1 - y2) * (gx - x2) + (x2 - x1) * (gy - y2)) / den
            b1 = ((y2 - y0) * (gx - x2) + (x0 - x2) * (gy - y2)) / den
            b2 = 1.0 - b0 - b1
            inside = (b0 >= -1e-9) & (b1 >= -1e-9) & (b2 >= -1e-9)
            if not inside.any():
                continue
            z = b0 * sz[i0] + b1 * sz[i1] + b2 * sz[i2]
            win = zbuf[ymin:ymax + 1, xmin:xmax + 1]
            take = inside & (z > win)
            win[take] = z[take]
            fid[ymin:ymax + 1, xmin:xmax + 1][take] = face_id
            shade[ymin:ymax + 1, xmin:xmax + 1][take] = lam[t]
    base, hl = _hex("#c3cad2"), _hex(color)
    soft = base + (hl - base) * 0.45  # the setup's other ops: a lighter tint
    img = np.empty((h, w, 3), dtype=np.float64)
    img[:] = BG
    hit = fid >= 0
    col = np.zeros((h, w, 3))
    col[hit] = base
    in_setup = np.isin(fid, list(highlight)) if highlight else np.zeros_like(hit)
    in_op = np.isin(fid, list(op_faces)) if op_faces else np.zeros_like(hit)
    col[in_setup & hit] = soft
    col[in_op & hit] = hl
    img[hit] = col[hit] * shade[hit, None]
    # outlines where the face changes
    edge = np.zeros((h, w), dtype=bool)
    edge[:, 1:] |= fid[:, 1:] != fid[:, :-1]
    edge[1:, :] |= fid[1:, :] != fid[:-1, :]
    edge &= hit | np.roll(hit, 1, axis=0) | np.roll(hit, 1, axis=1)
    img[edge] = EDGE
    img = img.reshape(H, SS, W, SS, 3).mean(axis=(1, 3))
    return np.clip(np.rint(img), 0, 255).astype(np.uint8)


def png_bytes(img: np.ndarray) -> bytes:
    h, w, _ = img.shape
    raw = b"".join(b"\x00" + img[y].tobytes() for y in range(h))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def render_setup_png(glb: str | Path, axis: Vec3, highlight: set[int], color: str,
                     op_faces: set[int] | None = None) -> bytes:
    return png_bytes(render_setup(glb, axis, highlight, color, op_faces))
