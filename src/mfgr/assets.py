"""View assets, made once by a worker and served as immutable files.

- ``thumb-light.webp`` / ``thumb-dark.webp``: a shaded render of the part for the parts grid,
  drawn in software (numpy + Pillow) from the model's mesh, so no browser has to download
  and render every model to show a card.
- ``model.lod.glb``: a decimated copy of the mesh (vertex clustering, about LOD_TRIANGLES
  triangles) that the viewer shows first, while the full model loads.
- content-addressed copies of the model, the drawing sheet (SVG, its DRAFT review copy) and
  the PDF under ``<assets_dir>/<sha[:2]>/<sha256>.<ext>`` (copies). A name is the hash of the bytes, so
  a URL never changes meaning: a new revision or a redraw gets new names, and the old ones
  can be cached forever.

``build_assets(draft, out_dir, assets_dir) -> {kind: "<sha256>.<ext>"}``, the manifest the
index keeps per draft. Nothing here needs the geometry kernel.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import struct
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

LOD_TRIANGLES = 12000
THUMB_TRIANGLES = 8000
THUMB_SIZE = (520, 390)
#: the camera direction of the web viewer's thumbnails (Y-up)
VIEW_DIR = np.array([1.0, 0.8, 1.2])


# ---------- GLB in and out ----------

_COMP = {5126: np.float32, 5125: np.uint32, 5123: np.uint16, 5121: np.uint8}
_NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def _quat_mat(q) -> np.ndarray:
    x, y, z, w = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def _node_mat(n: dict) -> np.ndarray:
    m = np.eye(4)
    if "matrix" in n:
        return np.array(n["matrix"], dtype=float).reshape(4, 4).T
    r = _quat_mat(n["rotation"]) if "rotation" in n else np.eye(3)
    s = np.diag(n.get("scale", [1, 1, 1]))
    m[:3, :3] = r @ s
    m[:3, 3] = n.get("translation", [0, 0, 0])
    return m


def read_glb(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """All triangles of a GLB in world (scene) space: (positions Nx3 float64, indices Mx3)."""
    data = Path(path).read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        raise ValueError("not a GLB file")
    jlen, _ = struct.unpack_from("<II", data, 12)
    doc = json.loads(data[20:20 + jlen])
    off = 20 + jlen
    blob = b""
    if off + 8 <= len(data):
        blen, _ = struct.unpack_from("<II", data, off)
        blob = data[off + 8:off + 8 + blen]

    def acc(i: int) -> np.ndarray:
        a = doc["accessors"][i]
        v = doc["bufferViews"][a["bufferView"]]
        dt = _COMP[a["componentType"]]
        n = _NCOMP[a["type"]]
        start = v.get("byteOffset", 0) + a.get("byteOffset", 0)
        arr = np.frombuffer(blob, dtype=dt, count=a["count"] * n, offset=start)
        return arr.reshape(a["count"], n) if n > 1 else arr

    pos_all, idx_all, base = [], [], 0
    nodes = doc.get("nodes", [])

    def visit(i: int, parent: np.ndarray) -> None:
        nonlocal base
        n = nodes[i]
        m = parent @ _node_mat(n)
        if "mesh" in n:
            for prim in doc["meshes"][n["mesh"]].get("primitives", []):
                if prim.get("mode", 4) != 4 or "POSITION" not in prim.get("attributes", {}):
                    continue
                p = acc(prim["attributes"]["POSITION"]).astype(np.float64)
                p = p @ m[:3, :3].T + m[:3, 3]
                ix = acc(prim["indices"]).astype(np.int64) if "indices" in prim else np.arange(len(p))
                pos_all.append(p)
                idx_all.append(ix.reshape(-1, 3) + base)
                base += len(p)
        for c in n.get("children", []):
            visit(c, m)

    scene = doc.get("scenes", [{"nodes": list(range(len(nodes)))}])[doc.get("scene", 0)]
    for r in scene.get("nodes", []):
        visit(r, np.eye(4))
    if not pos_all:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    return np.vstack(pos_all), np.vstack(idx_all)


def write_glb(path: str | Path, pos_yup: np.ndarray, idx: np.ndarray) -> None:
    """One-mesh GLB. Positions are given in scene (Y-up) space and written back in part space
    under the same -90 deg X root rotation the full model uses, so the two line up."""
    part = np.column_stack([pos_yup[:, 0], -pos_yup[:, 2], pos_yup[:, 1]]).astype(np.float32)
    nrm = _vertex_normals(part.astype(np.float64), idx).astype(np.float32)
    ix = idx.astype(np.uint32)
    blob = bytearray()
    views = []
    for arr, target in ((part, 34962), (nrm, 34962), (ix, 34963)):
        while len(blob) % 4:
            blob.append(0)
        b = arr.tobytes()
        views.append({"buffer": 0, "byteOffset": len(blob), "byteLength": len(b), "target": target})
        blob.extend(b)
    while len(blob) % 4:
        blob.append(0)
    acc = [{"bufferView": 0, "componentType": 5126, "count": len(part), "type": "VEC3",
            "min": [float(x) for x in part.min(axis=0)] if len(part) else [0, 0, 0],
            "max": [float(x) for x in part.max(axis=0)] if len(part) else [0, 0, 0]},
           {"bufferView": 1, "componentType": 5126, "count": len(part), "type": "VEC3"},
           {"bufferView": 2, "componentType": 5125, "count": int(ix.size), "type": "SCALAR"}]
    doc = {"asset": {"version": "2.0", "generator": "mfgr.assets", "extras": {"units": "mm", "lod": True}},
           "scene": 0, "scenes": [{"nodes": [0]}],
           "nodes": [{"name": "part", "rotation": [-0.7071067811865476, 0.0, 0.0, 0.7071067811865476],
                      "children": [1]}, {"name": "lod", "mesh": 0}],
           "meshes": [{"name": "lod", "primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2,
                                                       "mode": 4}]}],
           "accessors": acc, "bufferViews": views, "buffers": [{"byteLength": len(blob)}]}
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * ((4 - len(js) % 4) % 4)
    chunks = struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(blob), 0x004E4942) + bytes(blob)
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(struct.pack("<III", 0x46546C67, 2, 12 + len(chunks)))
        fh.write(chunks)
    os.replace(tmp, path)


def _vertex_normals(pos: np.ndarray, idx: np.ndarray) -> np.ndarray:
    n = np.zeros_like(pos)
    if len(idx):
        t = pos[idx]
        fn = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        for k in range(3):
            np.add.at(n, idx[:, k], fn)
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    ln[ln == 0] = 1.0
    return n / ln


# ---------- decimation ----------

def _cluster(pos: np.ndarray, idx: np.ndarray, cells: int) -> tuple[np.ndarray, np.ndarray]:
    lo, hi = pos.min(axis=0), pos.max(axis=0)
    size = float((hi - lo).max()) or 1.0
    q = np.floor((pos - lo) / (size / cells)).astype(np.int64)
    q = np.clip(q, 0, cells)
    key = (q[:, 0] * (cells + 1) + q[:, 1]) * (cells + 1) + q[:, 2]
    uniq, inv = np.unique(key, return_inverse=True)
    sums = np.zeros((len(uniq), 3))
    np.add.at(sums, inv, pos)
    cnt = np.bincount(inv, minlength=len(uniq)).astype(float)
    new_pos = sums / cnt[:, None]
    t = inv[idx]
    keep = (t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])
    t = t[keep]
    if len(t):
        s = np.sort(t, axis=1)
        _, first = np.unique(s, axis=0, return_index=True)
        t = t[np.sort(first)]
    return new_pos, t


def decimate(pos: np.ndarray, idx: np.ndarray, target: int) -> tuple[np.ndarray, np.ndarray]:
    """At most about ``target`` triangles by vertex clustering on a uniform grid (the grid is
    searched for the finest one under the target). Meshes already under it are returned as-is."""
    if len(idx) <= target or len(pos) == 0:
        return pos, idx
    lo_c, hi_c = 4, 1024
    best = _cluster(pos, idx, lo_c)
    while hi_c - lo_c > 4:
        mid = (lo_c + hi_c) // 2
        p, t = _cluster(pos, idx, mid)
        if len(t) <= target:
            best, lo_c = (p, t), mid
        else:
            hi_c = mid
    return best


# ---------- thumbnails ----------

#: dark-theme thumbnail colour (the dark viewer's model colour) and its least-lit share
DARK_THUMB_BASE = (201, 208, 216)
DARK_SHADE_FLOOR = 0.55
#: the dark card the thumbnail sits on (web/src/styles.css --panel, dark theme)
DARK_CARD = (16, 21, 28)


def render_thumb(pos: np.ndarray, idx: np.ndarray, dark: bool, size: tuple[int, int] = THUMB_SIZE) -> bytes:
    """A flat-shaded render (painter's algorithm, 2x supersampled), transparent background, WebP."""
    from PIL import Image, ImageDraw

    w, h = size
    ss = 2
    img = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    if len(idx):
        d = VIEW_DIR / np.linalg.norm(VIEW_DIR)
        up = np.array([0.0, 1.0, 0.0])
        right = np.cross(up, d)
        right /= np.linalg.norm(right)
        up2 = np.cross(d, right)
        c = (pos.min(axis=0) + pos.max(axis=0)) / 2
        rel = pos - c
        x, y, z = rel @ right, rel @ up2, rel @ d
        span = max(float(x.max() - x.min()) / w, float(y.max() - y.min()) / h) or 1.0
        k = 0.86 / span
        px = (w / 2 + x * k) * ss
        py = (h / 2 - y * k) * ss
        tri = pos[idx]
        fn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        ln = np.linalg.norm(fn, axis=1)
        ok = ln > 0
        fn[ok] /= ln[ok][:, None]
        # two-sided: a face turned away is lit as if it faced the camera
        facing = fn @ d
        fn[facing < 0] *= -1
        key = np.array([0.45, 0.85, 0.55])
        key /= np.linalg.norm(key)
        lam = np.clip(fn @ key, 0, 1)
        hemi = 0.5 + 0.5 * fn[:, 1]
        if dark:
            # the dark card (the web theme's --panel): the least-lit face stays at 3:1 or more
            # against it (WCAG non-text contrast), so a thin part never reads as a black shape
            base = np.array(DARK_THUMB_BASE)
            shade = DARK_SHADE_FLOOR + 0.30 * lam + 0.17 * hemi
        else:
            base = np.array([196, 204, 214])
            shade = 0.38 + 0.42 * lam + 0.22 * hemi
        col = np.clip(base[None, :] * shade[:, None], 0, 255).astype(int)
        depth = z[idx].mean(axis=1)
        order = np.argsort(-depth)  # far first (z grows toward the camera)
        draw = ImageDraw.Draw(img)
        for i in order:
            a, b, cc = idx[i]
            r, g, bl = col[i]
            draw.polygon([(px[a], py[a]), (px[b], py[b]), (px[cc], py[cc])], fill=(r, g, bl, 255))
    img = img.resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=82, method=4)
    return buf.getvalue()


# ---------- content-addressed store ----------

def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cas_path(assets_dir: str | Path, name: str) -> Path:
    """Where ``<sha256>.<ext>`` lives under the store."""
    return Path(assets_dir) / name[:2] / name


def publish(src: str | Path, assets_dir: str | Path) -> str:
    """Put a copy of a file in the content-addressed store and return its name
    ``<sha256>.<ext>``. A copy, not a hard link: the drafting code rewrites its files in
    place, and a stored name must keep its bytes."""
    src = Path(src)
    name = f"{sha256_file(src)}{src.suffix.lower()}"
    dest = cas_path(assets_dir, name)
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = _tmp_for(dest)
        shutil.copyfile(src, tmp)
        try:
            os.replace(tmp, dest)
        except OSError:
            tmp.unlink(missing_ok=True)
    return name


def publish_bytes(data: bytes, ext: str, assets_dir: str | Path) -> str:
    name = f"{hashlib.sha256(data).hexdigest()}{ext}"
    dest = cas_path(assets_dir, name)
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = _tmp_for(dest)
        tmp.write_bytes(data)
        try:
            os.replace(tmp, dest)
        except OSError:  # another worker published the same bytes at the same moment (Windows: access denied)
            tmp.unlink(missing_ok=True)
            if not dest.is_file():
                raise
    return name


def _tmp_for(dest: Path) -> Path:
    """A temporary name no other writer uses: two threads of one process publishing the same
    bytes (mirrored twin parts render identical thumbnails) must not share a file."""
    import threading

    return dest.with_name(dest.name + f".{os.getpid()}.{threading.get_ident()}.tmp")


#: manifest key set when a thumbnail could not be rendered: the derive pass tries it again
THUMB_ERROR = "thumb_error"


def thumbs_missing(manifest: dict | None) -> bool:
    """A draft whose thumbnails failed, or whose model was published without them."""
    m = manifest or {}
    return THUMB_ERROR in m or ("glb" in m and not ("thumb_light" in m and "thumb_dark" in m))


def _sheet_files(d) -> dict[str, Path]:
    out: dict[str, Path] = {}
    for kind, p in (("svg", d.drawing.svg_path), ("pdf", d.drawing.pdf_path), ("dxf", d.drawing.dxf_path)):
        if not p:
            continue
        p = Path(p)
        if p.is_file():
            out[kind] = p
        draft = p.with_name(p.stem + ".draft" + p.suffix)
        if draft.is_file():
            out[kind + "_draft"] = draft
    return out


def build_assets(d, out_dir: str | Path, assets_dir: str | Path) -> dict[str, str]:
    """The manifest of a draft's view assets (see the module doc). A part with no model or a
    model that cannot be read still gets its sheet files; failures are logged, never raised."""
    out_dir = Path(out_dir)
    manifest: dict[str, str] = {}
    glb = Path(d.geometry.glb_path) if d.geometry.glb_path else out_dir / "model.glb"
    if glb.is_file():
        try:
            manifest["glb"] = publish(glb, assets_dir)
            pos, idx = read_glb(glb)
            if len(idx):
                lp, li = decimate(pos, idx, LOD_TRIANGLES)
                lod = out_dir / "model.lod.glb"
                write_glb(lod, lp, li)
                manifest["glb_lod"] = publish(lod, assets_dir)
                tp, ti = decimate(pos, idx, THUMB_TRIANGLES)
                for dark in (False, True):
                    data = render_thumb(tp, ti, dark)
                    (out_dir / f"thumb-{'dark' if dark else 'light'}.webp").write_bytes(data)
                    manifest["thumb_dark" if dark else "thumb_light"] = publish_bytes(data, ".webp", assets_dir)
        except Exception as exc:  # noqa: BLE001 - a part without a thumbnail still shows; retried later
            log.warning("assets for %s: model not rendered (%s: %s)", d.id, type(exc).__name__, exc)
            manifest[THUMB_ERROR] = type(exc).__name__
    for kind, p in _sheet_files(d).items():
        try:
            manifest[kind] = publish(p, assets_dir)
        except OSError as exc:
            log.warning("assets for %s: %s not published (%s)", d.id, kind, exc)
    return manifest
