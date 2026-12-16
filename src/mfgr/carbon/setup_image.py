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
import re
import struct
import zlib
from pathlib import Path

import numpy as np

from mfgr.model import Vec3

W, H = 960, 720  # output size
SS = 2  # supersampling
BG = (255, 255, 255)
EDGE = (42, 50, 60)  # the viewer's --edge token

MAX_GLB_BYTES = 100 * 1024 * 1024
MAX_GLB_CHUNKS = 1024
MAX_GLB_COUNT = 10_000_000
_HEX_RE = re.compile(r"#?[0-9a-fA-F]{6}")


def _hex(c: str) -> np.ndarray:
    if not isinstance(c, str) or _HEX_RE.fullmatch(c) is None:
        raise ValueError(f"bad setup colour {c!r}")
    c = c.lstrip("#")
    return np.array([int(c[i:i + 2], 16) for i in (0, 2, 4)], dtype=np.float64)


def read_glb_faces(path: str | Path) -> list[tuple[int, np.ndarray, np.ndarray]]:
    """[(face id, points (n,3) float64, triangles (m,3) int)] from a GLB written by mfgr.geometry."""
    p = Path(path)
    st = p.stat()
    if st.st_size > MAX_GLB_BYTES:
        raise ValueError(f"{path}: GLB exceeds max size {MAX_GLB_BYTES} bytes")
    with p.open("rb") as fh:
        data = fh.read(MAX_GLB_BYTES + 1)
    if len(data) > MAX_GLB_BYTES:
        raise ValueError(f"{path}: GLB exceeds max size {MAX_GLB_BYTES} bytes")
    if len(data) < 12:
        raise ValueError(f"{path}: truncated GLB header")
    magic, version, total_len = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:
        raise ValueError(f"{path}: not a GLB file")
    if version != 2 or total_len < 12 or total_len > len(data):
        raise ValueError(f"{path}: invalid GLB header (version={version}, length={total_len})")
    off = 12
    js, blob = None, b""
    chunks = 0
    while off < total_len:
        chunks += 1
        if chunks > MAX_GLB_CHUNKS:
            raise ValueError(f"{path}: too many GLB chunks")
        if off + 8 > total_len:
            raise ValueError(f"{path}: truncated GLB chunk header at offset {off}")
        n, kind = struct.unpack_from("<II", data, off)
        if n > total_len - (off + 8):
            raise ValueError(f"{path}: GLB chunk length {n} exceeds remaining file size")
        chunk = data[off + 8: off + 8 + n]
        if kind == 0x4E4F534A:
            try:
                js = json.loads(chunk)
            except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
                raise ValueError(f"{path}: invalid GLB JSON chunk: {exc}") from exc
        elif kind == 0x004E4942:
            blob = chunk
        off += 8 + n
    if not isinstance(js, dict):
        raise ValueError(f"{path}: no valid JSON chunk")
    acc = js.get("accessors", [])
    views = js.get("bufferViews", [])
    meshes = js.get("meshes", [])
    nodes = js.get("nodes", [])
    if not (isinstance(acc, list) and isinstance(views, list) and isinstance(meshes, list) and isinstance(nodes, list)):
        raise ValueError(f"{path}: invalid glTF top-level structure")
    _index_dtypes = {5121: np.uint8, 5123: np.uint16, 5125: np.uint32}
    _pos_dtypes = {5126: np.float32}

    def _req_int(val: object, label: str) -> int:
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            raise ValueError(f"{path}: invalid {label} {val!r}")
        return val

    def arr(i: int, dtype, width: int) -> np.ndarray:
        if not isinstance(i, int) or isinstance(i, bool) or i < 0 or i >= len(acc):
            raise ValueError(f"{path}: accessor index {i!r} out of range")
        a = acc[i]
        if not isinstance(a, dict):
            raise ValueError(f"{path}: accessor {i} is not an object")
        bv_idx = a.get("bufferView")
        if not isinstance(bv_idx, int) or isinstance(bv_idx, bool) or bv_idx < 0 or bv_idx >= len(views):
            raise ValueError(f"{path}: accessor {i} bufferView {bv_idx!r} out of range")
        v = views[bv_idx]
        if not isinstance(v, dict):
            raise ValueError(f"{path}: bufferView {bv_idx} is not an object")
        start = _req_int(v.get("byteOffset", 0), "bufferView.byteOffset") + _req_int(
            a.get("byteOffset", 0), "accessor.byteOffset"
        )
        dt = np.dtype(dtype).newbyteorder("<")
        n = _req_int(a.get("count"), "accessor.count")
        if n > MAX_GLB_COUNT:
            raise ValueError(f"{path}: accessor {i} count {n} exceeds limit {MAX_GLB_COUNT}")
        if n == 0:
            return np.empty((0, width), dtype=dt) if width > 1 else np.empty((0,), dtype=dt)
        elem_bytes = width * dt.itemsize
        stride = v.get("byteStride")
        if stride not in (None, 0, elem_bytes):
            stride = _req_int(stride, "bufferView.byteStride")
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
    for node_idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise ValueError(f"{path}: node {node_idx} is not an object")
        if "mesh" not in node or "face_id" not in (node.get("extras") or {}):
            continue
        mesh_idx = node["mesh"]
        if not isinstance(mesh_idx, int) or isinstance(mesh_idx, bool) or mesh_idx < 0 or mesh_idx >= len(meshes):
            raise ValueError(f"{path}: node {node_idx} mesh index {mesh_idx!r} out of range")
        mesh = meshes[mesh_idx]
        prims = mesh.get("primitives") if isinstance(mesh, dict) else None
        if not isinstance(prims, list):
            raise ValueError(f"{path}: mesh {mesh_idx} has invalid primitives")
        face_id = int(node["extras"]["face_id"])
        for prim_idx, prim in enumerate(prims):
            if not isinstance(prim, dict):
                raise ValueError(f"{path}: mesh {mesh_idx} primitive {prim_idx} is not an object")
            attrs = prim.get("attributes")
            if not isinstance(attrs, dict) or "POSITION" not in attrs:
                raise ValueError(f"{path}: node {node_idx} primitive {prim_idx} missing POSITION attribute")
            pos_idx = attrs["POSITION"]
            if not isinstance(pos_idx, int) or isinstance(pos_idx, bool) or pos_idx < 0 or pos_idx >= len(acc):
                raise ValueError(f"{path}: node {node_idx} POSITION accessor {pos_idx!r} out of range")
            pos_ct = acc[pos_idx].get("componentType")
            if pos_ct not in _pos_dtypes:
                raise ValueError(f"{path}: unsupported POSITION componentType {pos_ct!r}")
            pts = arr(pos_idx, _pos_dtypes[pos_ct], 3).astype(np.float64)
            idx_idx = prim.get("indices")
            if idx_idx is None:
                # Non-indexed glTF primitive: accept triangle list (mode 4) or skip cleanly.
                if prim.get("mode", 4) != 4 or len(pts) < 3 or len(pts) % 3 != 0:
                    continue
                idx = np.arange(len(pts), dtype=np.int64).reshape(-1, 3)
            else:
                if not isinstance(idx_idx, int) or isinstance(idx_idx, bool) or idx_idx < 0 or idx_idx >= len(acc):
                    raise ValueError(f"{path}: node {node_idx} indices accessor {idx_idx!r} out of range")
                idx_ct = acc[idx_idx].get("componentType")
                if idx_ct not in _index_dtypes:
                    raise ValueError(f"{path}: unsupported indices componentType {idx_ct!r}")
                raw_idx = arr(idx_idx, _index_dtypes[idx_ct], 1).astype(np.int64)
                if len(raw_idx) % 3 != 0:
                    raise ValueError(f"{path}: node {node_idx} triangle index count {len(raw_idx)} not divisible by 3")
                idx = raw_idx.reshape(-1, 3)
            if len(idx) and ((idx < 0).any() or (idx >= len(pts)).any()):
                raise ValueError(f"{path}: node {node_idx} triangle index out of range")
            out.append((face_id, pts, idx))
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
    # Project every face once for both bounds and screen rasterisation.
    projected = [
        (face_id, pts, idx, pts @ right, pts @ up, pts @ eye)
        for face_id, pts, idx in faces
        if len(pts) and len(idx)
    ]
    if not projected:
        raise ValueError(f"{glb}: no triangles")
    lo_x = min(float(pr.min()) for _, _, _, pr, _, _ in projected)
    hi_x = max(float(pr.max()) for _, _, _, pr, _, _ in projected)
    lo_y = min(float(pu.min()) for _, _, _, _, pu, _ in projected)
    hi_y = max(float(pu.max()) for _, _, _, _, pu, _ in projected)
    w, h = W * SS, H * SS
    span_x = max(hi_x - lo_x, 1e-9)
    span_y = max(hi_y - lo_y, 1e-9)
    scale = 0.86 * min(w / span_x, h / span_y)
    cx, cy = (lo_x + hi_x) / 2.0, (lo_y + hi_y) / 2.0
    zbuf = np.full((h, w), -np.inf)
    fid = np.full((h, w), -1, dtype=np.int64)
    shade = np.zeros((h, w), dtype=np.float64)
    light = eye * 0.8 + up * 0.45 + right * 0.2
    light /= np.linalg.norm(light)
    xs = np.arange(w, dtype=np.float64) + 0.5
    ys = np.arange(h, dtype=np.float64) + 0.5
    for face_id, pts, idx, pr, pu, sz in projected:
        sx = (pr - cx) * scale + w / 2.0
        sy = h / 2.0 - (pu - cy) * scale
        tri = pts[idx]
        nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        ln = np.linalg.norm(nrm, axis=1)
        ok = ln > 0
        nrm[ok] /= ln[ok, None]
        lam = 0.35 + 0.65 * np.abs(nrm @ light)
        x_tri = sx[idx]
        y_tri = sy[idx]
        z_tri = sz[idx]
        x0s, x1s, x2s = x_tri[:, 0], x_tri[:, 1], x_tri[:, 2]
        y0s, y1s, y2s = y_tri[:, 0], y_tri[:, 1], y_tri[:, 2]
        dens = (y1s - y2s) * (x0s - x2s) + (x2s - x1s) * (y0s - y2s)
        valid = ok & (np.abs(dens) >= 1e-12)
        xmins = np.maximum(np.floor(np.minimum(np.minimum(x0s, x1s), x2s)).astype(np.int64), 0)
        xmaxs = np.minimum(np.ceil(np.maximum(np.maximum(x0s, x1s), x2s)).astype(np.int64), w - 1)
        ymins = np.maximum(np.floor(np.minimum(np.minimum(y0s, y1s), y2s)).astype(np.int64), 0)
        ymaxs = np.minimum(np.ceil(np.maximum(np.maximum(y0s, y1s), y2s)).astype(np.int64), h - 1)
        valid &= (xmins <= xmaxs) & (ymins <= ymaxs)
        for t in np.nonzero(valid)[0]:
            xmin, xmax = int(xmins[t]), int(xmaxs[t])
            ymin, ymax = int(ymins[t]), int(ymaxs[t])
            gx = xs[xmin:xmax + 1][None, :]
            gy = ys[ymin:ymax + 1][:, None]
            x0, x1, x2 = float(x0s[t]), float(x1s[t]), float(x2s[t])
            y0, y1, y2 = float(y0s[t]), float(y1s[t]), float(y2s[t])
            den = float(dens[t])
            inv_den = 1.0 / den
            b0 = ((y1 - y2) * (gx - x2) + (x2 - x1) * (gy - y2)) * inv_den
            b1 = ((y2 - y0) * (gx - x2) + (x0 - x2) * (gy - y2)) * inv_den
            b2 = 1.0 - b0 - b1
            inside = (b0 >= -1e-9) & (b1 >= -1e-9) & (b2 >= -1e-9)
            if not inside.any():
                continue
            z = b0 * float(z_tri[t, 0]) + b1 * float(z_tri[t, 1]) + b2 * float(z_tri[t, 2])
            win = zbuf[ymin:ymax + 1, xmin:xmax + 1]
            take = inside & (z > win)
            if not take.any():
                continue
            win[take] = z[take]
            fid[ymin:ymax + 1, xmin:xmax + 1][take] = face_id
            shade[ymin:ymax + 1, xmin:xmax + 1][take] = float(lam[t])
    base, hl = _hex("#c3cad2"), _hex(color)
    soft = base + (hl - base) * 0.45  # the setup's other ops: a lighter tint
    img = np.empty((h, w, 3), dtype=np.float64)
    img[:] = BG
    hit = fid >= 0
    face_ids = [f_id for f_id, _, _, _, _, _ in projected]
    min_fid, max_fid = min(face_ids), max(face_ids)
    if min_fid >= 0 and max_fid <= 65536:
        # 0 = miss, 1 = base model, 2 = setup highlight, 3 = op highlight
        lut = np.ones(max_fid + 2, dtype=np.uint8)
        lut[0] = 0
        for f_id in highlight:
            if 0 <= f_id <= max_fid:
                lut[f_id + 1] = 2
        for f_id in op_faces:
            if 0 <= f_id <= max_fid:
                lut[f_id + 1] = 3
        palette = np.array([BG, base, soft, hl], dtype=np.float64)
        state = lut[fid + 1]
        img[hit] = palette[state[hit]] * shade[hit, None]
    else:
        col = np.zeros((h, w, 3), dtype=np.float64)
        col[hit] = base
        if highlight:
            col[np.isin(fid, list(highlight)) & hit] = soft
        if op_faces:
            col[np.isin(fid, list(op_faces)) & hit] = hl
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
    if not isinstance(img, np.ndarray) or img.ndim != 3 or img.shape[2] != 3:
        raise ValueError(f"expected (H, W, 3) image array, got {getattr(img, 'shape', type(img))!r}")
    h, w, _ = img.shape
    if h <= 0 or w <= 0:
        raise ValueError(f"image dimensions must be positive, got {(h, w)!r}")
    if img.dtype != np.uint8:
        raise ValueError(f"expected uint8 image dtype, got {img.dtype}")
    arr = np.ascontiguousarray(img, dtype=np.uint8)
    raw = np.concatenate([np.zeros((h, 1), dtype=np.uint8), arr.reshape(h, w * 3)], axis=1).tobytes()

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def render_setup_png(glb: str | Path, axis: Vec3, highlight: set[int], color: str,
                     op_faces: set[int] | None = None) -> bytes:
    return png_bytes(render_setup(glb, axis, highlight, color, op_faces))
