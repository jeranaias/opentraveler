"""Headless isometric thumbnails: STEP -> OCCT tessellation -> numpy z-buffer -> PNG.

No GPU, no display, no extra dependency (PNG is written with zlib). Faces are
flat-shaded; B-rep face boundaries with a crease and silhouettes are drawn as
dark lines so holes and pockets read clearly at thumbnail size.
"""

from __future__ import annotations

import logging
import math
import struct
import zlib

import numpy as np

log = logging.getLogger(__name__)
LAST_TESSELLATE_WARNINGS: list[tuple[int, str]] = []

VIEW = np.array([1.0, -1.0, 0.85])  # camera direction (towards the viewer): front-right-top iso
LIGHT = np.array([0.35, -0.55, 1.0])
BASE = np.array([150.0, 170.0, 192.0])  # steel blue-grey
EDGE = np.array([38.0, 44.0, 54.0])


def _basis():
    d = VIEW / np.linalg.norm(VIEW)
    right = np.cross(np.array([0.0, 0.0, 1.0]), d)
    right /= np.linalg.norm(right)
    up = np.cross(d, right)
    return right, up, d


def tessellate_with_warnings(shape, tol: float | None = None):
    """Return ((vertices (n,3), triangles (m,3), face id (m,)), skipped_face_warnings)."""
    bb = shape.bounding_box()
    diag = math.dist((bb.min.X, bb.min.Y, bb.min.Z), (bb.max.X, bb.max.Y, bb.max.Z)) or 1.0
    if tol is None:
        tol = diag / 400.0
    elif not math.isfinite(tol) or tol <= 0:
        raise ValueError(f"tessellation tolerance must be positive and finite, got {tol!r}")
    vs, ts, fid = [], [], []
    warnings_out: list[tuple[int, str]] = []
    n = 0
    for i, f in enumerate(shape.faces()):
        try:
            v, t = f.tessellate(tol, 0.3)
        except Exception as exc:  # noqa: BLE001 - surface skipped faces rather than silently dropping
            msg = f"{type(exc).__name__}: {exc}"
            warnings_out.append((i, msg))
            log.warning("face %d tessellation skipped: %s", i, msg)
            continue
        if not t:
            continue
        vs.extend((p.X, p.Y, p.Z) for p in v)
        ts.extend((a + n, b + n, c + n) for a, b, c in t)
        fid.extend([i] * len(t))
        n += len(v)
    LAST_TESSELLATE_WARNINGS[:] = warnings_out
    if not vs or not ts:
        return (
            np.empty((0, 3), dtype=float),
            np.empty((0, 3), dtype=int),
            np.empty((0,), dtype=int),
        ), warnings_out
    return (np.asarray(vs, float), np.asarray(ts, int), np.asarray(fid, int)), warnings_out


def tessellate(shape, tol: float | None = None):
    """(vertices (n,3), triangles (m,3), face id per triangle (m,))"""
    mesh, _warnings = tessellate_with_warnings(shape, tol=tol)
    return mesh


def rasterize(V, T, F, w: int = 320, h: int = 240, ss: int = 2) -> np.ndarray:
    """RGBA uint8 image (h, w, 4), transparent background."""
    if len(T) == 0 or len(V) == 0:
        return np.zeros((h, w, 4), dtype=np.uint8)
    W, H = w * ss, h * ss
    right, up, d = _basis()
    sx, sy, sz = V @ right, V @ up, V @ d
    pad = 0.08
    span = max((sx.max() - sx.min()) / (1 - 2 * pad) / W, (sy.max() - sy.min()) / (1 - 2 * pad) / H, 1e-9)
    cx, cy = (sx.max() + sx.min()) / 2, (sy.max() + sy.min()) / 2
    px = (sx - cx) / span + W / 2
    py = H / 2 - (sy - cy) / span
    zbuf = np.full((H, W), -np.inf)
    shade = np.zeros((H, W))
    fbuf = np.full((H, W), -1, int)
    nbuf = np.zeros((H, W, 3))
    L = LIGHT / np.linalg.norm(LIGHT)
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    nrm = np.cross(b - a, c - a)
    ln = np.linalg.norm(nrm, axis=1, keepdims=True)
    nrm = np.divide(nrm, ln, out=np.zeros_like(nrm), where=ln > 0)
    facing = nrm @ d
    nrm[facing < 0] *= -1  # robust to winding; the z-buffer hides back faces anyway
    inten = 0.38 + 0.62 * np.clip(nrm @ L, 0, 1)

    t0, t1, t2 = T[:, 0], T[:, 1], T[:, 2]
    tx0 = px[t0]; tx1 = px[t1]; tx2 = px[t2]
    ty0 = py[t0]; ty1 = py[t1]; ty2 = py[t2]
    tz0 = sz[t0]; tz1 = sz[t1]; tz2 = sz[t2]
    bx0 = np.maximum(np.floor(np.minimum(tx0, np.minimum(tx1, tx2))).astype(int), 0)
    bx1 = np.minimum(np.ceil(np.maximum(tx0, np.maximum(tx1, tx2))).astype(int), W - 1)
    by0 = np.maximum(np.floor(np.minimum(ty0, np.minimum(ty1, ty2))).astype(int), 0)
    by1 = np.minimum(np.ceil(np.maximum(ty0, np.maximum(ty1, ty2))).astype(int), H - 1)
    dens = (ty1 - ty2) * (tx0 - tx2) + (tx2 - tx1) * (ty0 - ty2)
    valid = (bx1 >= bx0) & (by1 >= by0) & (np.abs(dens) >= 1e-12)
    xs_centers = np.arange(W, dtype=float) + 0.5
    ys_centers = np.arange(H, dtype=float) + 0.5

    for k in np.flatnonzero(valid):
        x0, x1 = int(bx0[k]), int(bx1[k])
        y0, y1 = int(by0[k]), int(by1[k])
        den = float(dens[k])
        x_row = xs_centers[x0:x1 + 1][None, :]
        y_col = ys_centers[y0:y1 + 1][:, None]
        w0 = ((ty1[k] - ty2[k]) * (x_row - tx2[k]) + (tx2[k] - tx1[k]) * (y_col - ty2[k])) / den
        w1 = ((ty2[k] - ty0[k]) * (x_row - tx2[k]) + (tx0[k] - tx2[k]) * (y_col - ty2[k])) / den
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        if not inside.any():
            continue
        zz = w0 * tz0[k] + w1 * tz1[k] + w2 * tz2[k]
        sub = zbuf[y0:y1 + 1, x0:x1 + 1]
        upd = inside & (zz > sub)
        if not upd.any():
            continue
        sub[upd] = zz[upd]
        shade[y0:y1 + 1, x0:x1 + 1][upd] = inten[k]
        fbuf[y0:y1 + 1, x0:x1 + 1][upd] = F[k]
        nbuf[y0:y1 + 1, x0:x1 + 1][upd] = nrm[k]
    filled = fbuf >= 0
    # edges: face-id change with a crease, or silhouette against background
    edge = np.zeros((H, W), bool)
    for dy, dx in ((0, 1), (1, 0)):
        fa, fb = fbuf[: H - dy, : W - dx], fbuf[dy:, dx:]
        na, nb = nbuf[: H - dy, : W - dx], nbuf[dy:, dx:]
        crease = (na * nb).sum(-1) < 0.985
        e = (fa != fb) & (((fa >= 0) & (fb >= 0) & crease) | ((fa >= 0) ^ (fb >= 0)))
        edge[: H - dy, : W - dx] |= e
    rgb = shade[..., None] * BASE[None, None, :]
    rgb[edge] = EDGE
    alpha = np.where(filled | edge, 255.0, 0.0)
    img = np.concatenate([rgb, alpha[..., None]], -1)
    img = img.reshape(h, ss, w, ss, 4).mean(axis=(1, 3))
    return np.clip(img, 0, 255).astype(np.uint8)


def write_png(path: str, img: np.ndarray) -> None:
    arr = np.asarray(img)
    if arr.ndim != 3 or arr.shape[2] != 4 or arr.dtype != np.uint8:
        raise ValueError(f"write_png requires (h, w, 4) uint8 RGBA array, got shape={arr.shape} dtype={arr.dtype}")
    h, w, _c = arr.shape
    if h <= 0 or w <= 0:
        raise ValueError(f"write_png requires positive image dimensions, got {w}x{h}")
    raw = b"".join(b"\x00" + arr[y].tobytes() for y in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)


def render_step(step_path: str, png_path: str, w: int = 320, h: int = 240) -> None:
    from build123d import import_step

    shape = import_step(step_path)
    V, T, F = tessellate(shape)
    write_png(png_path, rasterize(V, T, F, w, h))
