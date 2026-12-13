"""Headless shaded isometric renderer for build123d shapes.

Pure numpy: tessellates each B-rep face, rasterizes with a z-buffer, shades with
two lights, and draws outlines where the visible face changes or depth jumps.
Writes an RGBA PNG with a transparent background. No GPU, no display needed.
"""

from __future__ import annotations

import os
import struct
import tempfile
import zlib
from pathlib import Path

import numpy as np

LINE_DARK = np.array([0.16, 0.18, 0.21])
SIL_LIGHT = np.array([0.62, 0.66, 0.71])


def _unit(v):
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v)
    if n < 1e-12:
        raise ValueError("cannot normalize near-zero vector")
    return v / n


def _box_blur(a, r, axis):
    c = np.cumsum(np.pad(a, [(r + 1, r) if i == axis else (0, 0) for i in range(a.ndim)], mode="edge"), axis=axis)
    hi = np.take(c, np.arange(2 * r + 1, c.shape[axis]), axis=axis)
    lo = np.take(c, np.arange(0, c.shape[axis] - 2 * r - 1), axis=axis)
    return (hi - lo) / (2 * r + 1)


def write_png(path: str | Path, rgba: np.ndarray) -> None:
    if rgba.ndim != 3:
        raise ValueError(f"rgba must be 3-D, got ndim={rgba.ndim}")
    if rgba.shape[2] != 4:
        raise ValueError(f"rgba must have 4 channels, got {rgba.shape[2]}")
    if rgba.dtype != np.uint8:
        raise TypeError(f"rgba must be uint8, got {rgba.dtype}")
    rgba = np.ascontiguousarray(rgba)
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    fd_open = True
    try:
        view = memoryview(png)
        written = 0
        while written < len(view):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError(f"short write to {tmp}")
            written += n
        os.close(fd)
        fd_open = False
        os.replace(tmp, str(path))
    except BaseException:
        if fd_open:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _mesh(shape, tol):
    verts, norms, tris, fids = [], [], [], []
    base = 0
    for fid, face in enumerate(shape.faces()):
        vs, ts = face.tessellate(tol, 0.15)
        if not ts:
            continue
        v = np.array([[p.X, p.Y, p.Z] for p in vs], dtype=float)
        t = np.array(ts, dtype=int)
        tn = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
        vn = np.zeros_like(v)
        for k in range(3):
            np.add.at(vn, t[:, k], tn)
        vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)
        verts.append(v)
        norms.append(vn)
        tris.append(t + base)
        fids.append(np.full(len(t), fid))
        base += len(v)
    if not verts:
        raise ValueError("no tessellated faces for mesh")
    return np.vstack(verts), np.vstack(norms), np.vstack(tris), np.concatenate(fids)


def render(shape, path: str | Path, view=(1.0, -1.3, 1.0), size=(1200, 900), ss=3,
           color=(0.74, 0.77, 0.81), dark_variant: str | Path | None = None, tol=None,
           out_dir: str | Path | None = None) -> None:
    if out_dir is not None:
        out_dir = Path(out_dir).resolve()
        resolved = Path(path).resolve()
        if not resolved.is_relative_to(out_dir):
            raise ValueError(f"output path {resolved} is outside out_dir {out_dir}")
        if dark_variant is not None:
            resolved_dv = Path(dark_variant).resolve()
            if not resolved_dv.is_relative_to(out_dir):
                raise ValueError(f"dark_variant path {resolved_dv} is outside out_dir {out_dir}")
    bb = shape.bounding_box()
    diag = float(np.linalg.norm([bb.size.X, bb.size.Y, bb.size.Z]))
    V, N, T, F = _mesh(shape, tol or max(diag / 1500.0, 0.02))

    d = _unit(view)                     # toward the camera
    up = np.array([0.0, 0.0, 1.0])
    if abs(np.dot(d, up)) > 0.99:
        up = np.array([1.0, 0.0, 0.0])
    right = _unit(np.cross(-d, up))
    cup = np.cross(right, -d)

    sx, sy, dz = V @ right, V @ cup, V @ d
    W, H = size[0] * ss, size[1] * ss
    margin = 0.035
    span = max((sx.max() - sx.min()) / (W * (1 - 2 * margin)), (sy.max() - sy.min()) / (H * (1 - 2 * margin)), 1e-9)
    px = (sx - (sx.max() + sx.min()) / 2) / span + W / 2
    py = H / 2 - (sy - (sy.max() + sy.min()) / 2) / span

    zbuf = np.full((H, W), -np.inf, dtype=np.float32)
    nbuf = np.zeros((H, W, 3), dtype=np.float32)
    ibuf = np.full((H, W), -1, dtype=np.int32)

    for tri, fid in zip(T, F):
        x, y, z = px[tri], py[tri], dz[tri]
        x0, x1 = int(max(np.floor(x.min()), 0)), int(min(np.ceil(x.max()), W - 1))
        y0, y1 = int(max(np.floor(y.min()), 0)), int(min(np.ceil(y.max()), H - 1))
        if x1 < x0 or y1 < y0:
            continue
        area = (x[1] - x[0]) * (y[2] - y[0]) - (x[2] - x[0]) * (y[1] - y[0])
        if abs(area) < 1e-12:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        w0 = ((x[1] - gx) * (y[2] - gy) - (x[2] - gx) * (y[1] - gy)) / area
        w1 = ((x[2] - gx) * (y[0] - gy) - (x[0] - gx) * (y[2] - gy)) / area
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-9) & (w1 >= -1e-9) & (w2 >= -1e-9)
        if not inside.any():
            continue
        zz = w0 * z[0] + w1 * z[1] + w2 * z[2]
        sub = zbuf[y0:y1 + 1, x0:x1 + 1]
        upd = inside & (zz > sub)
        if not upd.any():
            continue
        sub[upd] = zz[upd]
        n = N[tri]
        nn = w0[..., None] * n[0] + w1[..., None] * n[1] + w2[..., None] * n[2]
        nbuf[y0:y1 + 1, x0:x1 + 1][upd] = nn[upd]
        ibuf[y0:y1 + 1, x0:x1 + 1][upd] = fid

    fg = ibuf >= 0
    n = nbuf / np.maximum(np.linalg.norm(nbuf, axis=2, keepdims=True), 1e-12)
    flip = (n @ d) < 0
    n[flip] *= -1

    key = _unit(0.55 * d + 0.75 * cup - 0.45 * right)
    fill = _unit(0.75 * d + 0.55 * right - 0.15 * cup)
    half = _unit(key + d)
    diff = 0.50 * np.clip(n @ key, 0, 1) + 0.30 * np.clip(n @ fill, 0, 1)
    sky = 0.10 * (n @ up)
    spec = 0.22 * np.clip(n @ half, 0, 1) ** 36
    # screen-space ambient occlusion from the depth buffer: darken pixels that sit
    # below their surroundings (pocket floors, bores, fin roots, inside corners)
    zfill = np.where(fg, zbuf, zbuf[fg].min() if fg.any() else 0.0)
    occ = np.zeros((H, W))
    denom = max(0.02 * diag, 1e-12)
    for rad in (max(2, W // 160), max(4, W // 60)):
        blur = _box_blur(_box_blur(zfill, rad, 0), rad, 1)
        occ += np.clip((blur - zfill) / denom, 0, 1)
    ao = 1.0 - 0.32 * np.clip(occ / 2, 0, 1)
    shade = (0.36 + diff + sky) * ao
    rgb = np.clip(np.asarray(color) * shade[..., None] + spec[..., None], 0, 1)

    # outlines: face changes, depth jumps, silhouette against the background
    edge = np.zeros((H, W), dtype=bool)
    jump = 0.012 * diag
    for axis in (0, 1):
        a = ibuf
        b = np.empty_like(ibuf)
        za, zb = zbuf, np.empty_like(zbuf)
        fg_shift = np.empty_like(fg)
        if axis == 0:
            b[:-1] = ibuf[1:]
            b[-1] = ibuf[0]
            zb[:-1] = zbuf[1:]
            zb[-1] = zbuf[0]
            fg_shift[:-1] = fg[1:]
            fg_shift[-1] = fg[0]
        else:
            b[:, :-1] = ibuf[:, 1:]
            b[:, -1] = ibuf[:, 0]
            zb[:, :-1] = zbuf[:, 1:]
            zb[:, -1] = zbuf[:, 0]
            fg_shift[:, :-1] = fg[:, 1:]
            fg_shift[:, -1] = fg[:, 0]
        e = (a != b) & (fg | fg_shift)
        both = fg & fg_shift
        with np.errstate(invalid="ignore"):
            e |= both & (np.abs(za - zb) > jump)
        edge |= e
        e_back = np.empty_like(e)
        if axis == 0:
            e_back[1:] = e[:-1]
            e_back[0] = e[-1]
        else:
            e_back[:, 1:] = e[:, :-1]
            e_back[:, 0] = e[:, -1]
        edge |= e_back
    if ss >= 3:
        e0 = np.empty_like(edge)
        e0[1:] = edge[:-1]
        e0[0] = edge[-1]
        e1 = np.empty_like(edge)
        e1[:, 1:] = edge[:, :-1]
        e1[:, 0] = edge[:, -1]
        edge = edge | e0 | e1
    sil = edge & ~fg

    def compose(sil_color):
        out = rgb.copy()
        out[edge & fg] = LINE_DARK
        out[sil] = sil_color
        alpha = (fg | sil).astype(float)
        prem = out * alpha[..., None]
        prem = prem.reshape(size[1], ss, size[0], ss, 3).mean(axis=(1, 3))
        a = alpha.reshape(size[1], ss, size[0], ss).mean(axis=(1, 3))
        col = prem / np.maximum(a[..., None], 1e-6)
        img = np.dstack([col, a])
        return (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)

    write_png(path, compose(LINE_DARK))
    if dark_variant:
        write_png(dark_variant, compose(SIL_LIGHT))
