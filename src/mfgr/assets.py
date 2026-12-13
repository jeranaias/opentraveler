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
MAX_GLB_BYTES = 128 * 1024 * 1024
MAX_GLB_JSON_BYTES = 16 * 1024 * 1024
MAX_GLB_NODE_DEPTH = 64
ALLOWED_ASSET_EXTS = frozenset({".glb", ".svg", ".pdf", ".dxf", ".webp", ".png"})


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
    p_in = Path(path)
    st = p_in.stat()
    if st.st_size > MAX_GLB_BYTES:
        raise ValueError(f"GLB exceeds max size ({st.st_size} > {MAX_GLB_BYTES} bytes)")
    data = p_in.read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        raise ValueError("not a GLB file")
    jlen, jtype = struct.unpack_from("<II", data, 12)
    if jtype != 0x4E4F534A or jlen > MAX_GLB_JSON_BYTES or 20 + jlen > len(data):
        raise ValueError("invalid GLB JSON chunk")
    doc = json.loads(data[20:20 + jlen])
    if not isinstance(doc, dict):
        raise ValueError("invalid GLB JSON root")
    off = 20 + jlen
    blob = b""
    if off + 8 <= len(data):
        blen, _ = struct.unpack_from("<II", data, off)
        if off + 8 + blen > len(data):
            raise ValueError("GLB BIN chunk truncated")
        blob = data[off + 8:off + 8 + blen]

    accessors = doc.get("accessors") or []
    buffer_views = doc.get("bufferViews") or []
    meshes = doc.get("meshes") or []

    def acc(i: int) -> np.ndarray:
        if not isinstance(i, int) or not 0 <= i < len(accessors):
            raise ValueError(f"invalid GLB accessor index {i!r}")
        a = accessors[i]
        bv_idx = a.get("bufferView")
        if not isinstance(bv_idx, int) or not 0 <= bv_idx < len(buffer_views):
            raise ValueError(f"invalid GLB bufferView index {bv_idx!r}")
        v = buffer_views[bv_idx]
        comp = a.get("componentType")
        if comp not in _COMP:
            raise ValueError(f"unsupported GLB componentType {comp!r}")
        dt = _COMP[comp]
        atype = a.get("type")
        if atype not in _NCOMP:
            raise ValueError(f"unsupported GLB accessor type {atype!r}")
        n = _NCOMP[atype]
        count = int(a.get("count", 0))
        start = int(v.get("byteOffset", 0)) + int(a.get("byteOffset", 0))
        nbytes = np.dtype(dt).itemsize * count * n
        if count < 0 or start < 0 or start + nbytes > len(blob):
            raise ValueError("GLB accessor out of BIN buffer bounds")
        arr = np.frombuffer(blob, dtype=dt, count=count * n, offset=start)
        return arr.reshape(count, n) if n > 1 else arr

    pos_all, idx_all, base = [], [], 0
    nodes = doc.get("nodes") or []

    def visit(i: int, parent: np.ndarray, depth: int, ancestors: set[int]) -> None:
        nonlocal base
        if not isinstance(i, int) or not 0 <= i < len(nodes):
            raise ValueError(f"invalid GLB node index {i!r}")
        if depth > MAX_GLB_NODE_DEPTH:
            raise ValueError(f"GLB node hierarchy exceeds max depth ({MAX_GLB_NODE_DEPTH})")
        if i in ancestors:
            raise ValueError(f"cycle detected in GLB node hierarchy at node {i}")
        ancestors.add(i)
        try:
            n = nodes[i]
            m = parent @ _node_mat(n)
            if "mesh" in n:
                mesh_idx = n["mesh"]
                if not isinstance(mesh_idx, int) or not 0 <= mesh_idx < len(meshes):
                    raise ValueError(f"invalid GLB mesh index {mesh_idx!r}")
                for prim in meshes[mesh_idx].get("primitives", []):
                    if prim.get("mode", 4) != 4 or "POSITION" not in prim.get("attributes", {}):
                        continue
                    p = acc(prim["attributes"]["POSITION"]).astype(np.float64)
                    if len(p) == 0:
                        continue
                    p = p @ m[:3, :3].T + m[:3, 3]
                    ix = acc(prim["indices"]).astype(np.int64) if "indices" in prim else np.arange(len(p))
                    if ix.size:
                        if ix.size % 3 != 0 or int(ix.min()) < 0 or int(ix.max()) >= len(p):
                            raise ValueError("GLB primitive triangle indices out of bounds")
                        pos_all.append(p)
                        idx_all.append(ix.reshape(-1, 3) + base)
                        base += len(p)
            for c in n.get("children", []):
                visit(c, m, depth + 1, ancestors)
        finally:
            ancestors.remove(i)

    scenes = doc.get("scenes")
    if scenes is None:
        scene = {"nodes": list(range(len(nodes)))}
    else:
        scene_idx = doc.get("scene", 0)
        if not isinstance(scene_idx, int) or not 0 <= scene_idx < len(scenes):
            raise ValueError(f"invalid GLB scene index {scene_idx!r}")
        scene = scenes[scene_idx]
    for r in scene.get("nodes", []):
        visit(r, np.eye(4), 0, set())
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
    zero = ln[:, 0] == 0
    if np.any(zero):
        if len(pos):
            outward = pos[zero] - pos.mean(axis=0)
            on = np.linalg.norm(outward, axis=1, keepdims=True)
            valid = on[:, 0] > 0
            outward[valid] /= on[valid]
            outward[~valid] = np.array([0.0, 0.0, 1.0])
            n[zero] = outward
        else:
            n[zero] = np.array([0.0, 0.0, 1.0])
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
    if len(idx) > THUMB_TRIANGLES:
        pos, idx = decimate(pos, idx, THUMB_TRIANGLES)
    if len(idx) and len(pos):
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
        tx = px[idx]
        ty = py[idx]
        subpixel_ok = ((tx.max(axis=1) - tx.min(axis=1)) >= 0.2) | ((ty.max(axis=1) - ty.min(axis=1)) >= 0.2)
        keep = (ln > 0) & subpixel_ok
        if np.any(keep):
            idx_k = idx[keep]
            fn_k = fn[keep] / ln[keep][:, None]
            # two-sided: a face turned away is lit as if it faced the camera
            facing = fn_k @ d
            fn_k[facing < 0] *= -1
            key = np.array([0.45, 0.85, 0.55])
            key /= np.linalg.norm(key)
            lam = np.clip(fn_k @ key, 0, 1)
            hemi = 0.5 + 0.5 * fn_k[:, 1]
            if dark:
                # the dark card (the web theme's --panel): the least-lit face stays at 3:1 or more
                # against it (WCAG non-text contrast), so a thin part never reads as a black shape
                base = np.array(DARK_THUMB_BASE)
                shade = DARK_SHADE_FLOOR + 0.30 * lam + 0.17 * hemi
            else:
                base = np.array([196, 204, 214])
                shade = 0.38 + 0.42 * lam + 0.22 * hemi
            col = np.clip(base[None, :] * shade[:, None], 0, 255).astype(int)
            depth = z[idx_k].mean(axis=1)
            order = np.argsort(-depth)  # far first (z grows toward the camera)
            ordered_idx = idx_k[order]
            poly_coords = np.stack(
                [
                    px[ordered_idx[:, 0]], py[ordered_idx[:, 0]],
                    px[ordered_idx[:, 1]], py[ordered_idx[:, 1]],
                    px[ordered_idx[:, 2]], py[ordered_idx[:, 2]],
                ],
                axis=1,
            ).tolist()
            fills = col[order].tolist()
            draw = ImageDraw.Draw(img)
            polygon = draw.polygon
            for pts, rgb in zip(poly_coords, fills):
                polygon(pts, fill=(rgb[0], rgb[1], rgb[2], 255))
    img = img.resize((w, h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=82, method=4)
    return buf.getvalue()


# ---------- content-addressed store ----------

def _validate_ext(ext: str) -> str:
    cleaned = (ext or "").strip().lower()
    if cleaned not in ALLOWED_ASSET_EXTS:
        raise ValueError(f"unsupported CAS asset extension {ext!r}")
    return cleaned


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cas_path(assets_dir: str | Path, name: str) -> Path:
    """Where ``<sha256>.<ext>`` lives under the store."""
    if not name or "/" in name or "\\" in name or ".." in name:
        raise ValueError(f"invalid CAS asset name {name!r}")
    base = Path(assets_dir).resolve()
    dest = (base / name[:2] / name).resolve()
    if not dest.is_relative_to(base):
        raise ValueError(f"CAS asset escapes root: {name!r}")
    return dest


def publish(src: str | Path, assets_dir: str | Path) -> str:
    """Put a copy of a file in the content-addressed store and return its name
    ``<sha256>.<ext>``. A copy, not a hard link: the drafting code rewrites its files in
    place, and a stored name must keep its bytes."""
    src = Path(src)
    ext = _validate_ext(src.suffix)
    digest = sha256_file(src)
    name = f"{digest}{ext}"
    dest = cas_path(assets_dir, name)
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = _tmp_for(dest)
        shutil.copyfile(src, tmp)
        try:
            os.replace(tmp, dest)
        except OSError:
            tmp.unlink(missing_ok=True)
            if not dest.is_file() or sha256_file(dest) != digest:
                raise
    return name


def publish_bytes(data: bytes, ext: str, assets_dir: str | Path) -> str:
    clean_ext = _validate_ext(ext)
    digest = hashlib.sha256(data).hexdigest()
    name = f"{digest}{clean_ext}"
    dest = cas_path(assets_dir, name)
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = _tmp_for(dest)
        tmp.write_bytes(data)
        try:
            os.replace(tmp, dest)
        except OSError:  # another worker published the same bytes at the same moment (Windows: access denied)
            tmp.unlink(missing_ok=True)
            if not dest.is_file() or sha256_file(dest) != digest:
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


def _box_mesh(cx: float, cy: float, cz: float, sx: float, sy: float, sz: float) -> tuple[np.ndarray, np.ndarray]:
    """Axis-aligned box centered at (cx, cy, cz) with size (sx, sy, sz) in scene Y-up coords."""
    hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
    v = np.array([
        [cx - hx, cy - hy, cz - hz], [cx + hx, cy - hy, cz - hz],
        [cx + hx, cy + hy, cz - hz], [cx - hx, cy + hy, cz - hz],
        [cx - hx, cy - hy, cz + hz], [cx + hx, cy - hy, cz + hz],
        [cx + hx, cy + hy, cz + hz], [cx - hx, cy + hy, cz + hz],
    ], dtype=np.float64)
    f = np.array([
        [0, 2, 1], [0, 3, 2],  # -Z
        [4, 5, 6], [4, 6, 7],  # +Z
        [0, 1, 5], [0, 5, 4],  # -Y
        [3, 6, 2], [3, 7, 6],  # +Y
        [0, 4, 7], [0, 7, 3],  # -X
        [1, 2, 6], [1, 6, 5],  # +X
    ], dtype=np.int64)
    return v, f


def _cyl_mesh(cx: float, cy: float, cz: float, r: float, h: float, axis: str = "y",
              n: int = 24) -> tuple[np.ndarray, np.ndarray]:
    """Closed cylinder centered at (cx, cy, cz) with radius r and length h along axis ('x'|'y'|'z')."""
    ang = np.linspace(0.0, 2.0 * np.pi, n, endpoint=False)
    ca, sa = np.cos(ang) * r, np.sin(ang) * r
    hl = h * 0.5
    if axis == "y":
        bot = np.column_stack([cx + ca, np.full(n, cy - hl), cz + sa])
        top = np.column_stack([cx + ca, np.full(n, cy + hl), cz + sa])
        c_bot, c_top = np.array([[cx, cy - hl, cz]]), np.array([[cx, cy + hl, cz]])
    elif axis == "x":
        bot = np.column_stack([np.full(n, cx - hl), cy + ca, cz + sa])
        top = np.column_stack([np.full(n, cx + hl), cy + ca, cz + sa])
        c_bot, c_top = np.array([[cx - hl, cy, cz]]), np.array([[cx + hl, cy, cz]])
    else:
        bot = np.column_stack([cx + ca, cy + sa, np.full(n, cz - hl)])
        top = np.column_stack([cx + ca, cy + sa, np.full(n, cz + hl)])
        c_bot, c_top = np.array([[cx, cy, cz - hl]]), np.array([[cx, cy, cz + hl]])
    v = np.vstack([bot, top, c_bot, c_top])
    ib, it = 2 * n, 2 * n + 1
    tris = []
    for i in range(n):
        j = (i + 1) % n
        tris.append([i, n + i, n + j])
        tris.append([i, n + j, j])
        tris.append([ib, j, i])
        tris.append([it, n + i, n + j])
    return v, np.array(tris, dtype=np.int64)


def _concat_meshes(parts: list[tuple[np.ndarray, np.ndarray]]) -> tuple[np.ndarray, np.ndarray]:
    vs, fs, off = [], [], 0
    for v, f in parts:
        vs.append(v)
        fs.append(f + off)
        off += len(v)
    return np.vstack(vs), np.vstack(fs)


def _schematic_mesh(d) -> tuple[np.ndarray, np.ndarray]:
    """Clean procedural 3D schematic envelope mesh (Y-up mm) for metadata-only bought or
    consumable items submitted without a 3D CAD file, so every catalog card renders a crisp
    shaded 3D thumbnail and interactive model preview."""
    part = getattr(d, "part", None)
    mb = str(getattr(part, "make_buy", "") or "").lower()
    if "." in mb:
        mb = mb.split(".")[-1]
    desc = f"{getattr(part, 'part_number', '')} {getattr(part, 'description', '')}".lower()

    if any(k in desc for k in ("epoxy", "adhesive", "paste", "resin")):
        # Twin-barrel dispensing cartridge with manifold collar & nozzle
        return _concat_meshes([
            _cyl_mesh(-12.0, 0.0, 0.0, 10.0, 68.0, "y"),
            _cyl_mesh(12.0, 0.0, 0.0, 10.0, 68.0, "y"),
            _box_mesh(0.0, -32.0, 0.0, 48.0, 5.0, 24.0),
            _box_mesh(0.0, 35.0, 0.0, 44.0, 6.0, 22.0),
            _cyl_mesh(0.0, 44.0, 0.0, 6.5, 14.0, "y"),
            _cyl_mesh(0.0, 53.0, 0.0, 3.5, 8.0, "y"),
        ])
    if any(k in desc for k in ("primer", "topcoat", "paint", "beads", "spacer")) or mb == "consumable":
        # Industrial lidded chemical / consumable canister
        return _concat_meshes([
            _cyl_mesh(0.0, 0.0, 0.0, 24.0, 56.0, "y"),
            _cyl_mesh(0.0, 28.5, 0.0, 25.5, 4.0, "y"),
            _cyl_mesh(0.0, 33.0, 0.0, 14.0, 6.0, "y"),
            _cyl_mesh(0.0, 37.5, 0.0, 15.0, 5.0, "y"),
        ])
    if any(k in desc for k in ("fastener", "hardware", "hinge", "kit")):
        # Compartmentalized hardware kit tray with representative pins/bosses
        return _concat_meshes([
            _box_mesh(0.0, -8.0, 0.0, 84.0, 6.0, 56.0),
            _box_mesh(0.0, 2.0, -25.5, 84.0, 16.0, 5.0),
            _box_mesh(0.0, 2.0, 25.5, 84.0, 16.0, 5.0),
            _box_mesh(-39.5, 2.0, 0.0, 5.0, 16.0, 46.0),
            _box_mesh(39.5, 2.0, 0.0, 5.0, 16.0, 46.0),
            _box_mesh(0.0, 0.0, 0.0, 4.0, 12.0, 46.0),
            _cyl_mesh(-20.0, 0.0, -10.0, 5.0, 14.0, "y"),
            _cyl_mesh(-20.0, 0.0, 10.0, 5.0, 14.0, "y"),
            _cyl_mesh(20.0, 0.0, -10.0, 5.0, 14.0, "y"),
            _cyl_mesh(20.0, 0.0, 10.0, 5.0, 14.0, "y"),
        ])
    if any(k in desc for k in ("antenna",)):
        # Diversity antenna pair on ground plane base
        return _concat_meshes([
            _box_mesh(0.0, -24.0, 0.0, 64.0, 5.0, 28.0),
            _cyl_mesh(-18.0, -18.0, 0.0, 5.5, 8.0, "y"),
            _cyl_mesh(18.0, -18.0, 0.0, 5.5, 8.0, "y"),
            _cyl_mesh(-18.0, 10.0, 0.0, 2.8, 52.0, "y"),
            _cyl_mesh(18.0, 10.0, 0.0, 2.8, 52.0, "y"),
            _cyl_mesh(-18.0, 38.0, 0.0, 4.2, 6.0, "y"),
            _cyl_mesh(18.0, 38.0, 0.0, 4.2, 6.0, "y"),
        ])
    if any(k in desc for k in ("valve", "plumbing", "fuel")):
        # Inline fuel valve / plumbing manifold with inlet/outlet ports & actuator tower
        return _concat_meshes([
            _box_mesh(0.0, -4.0, 0.0, 34.0, 24.0, 26.0),
            _cyl_mesh(-26.0, -4.0, 0.0, 5.0, 20.0, "x"),
            _cyl_mesh(26.0, -4.0, 0.0, 5.0, 20.0, "x"),
            _cyl_mesh(0.0, 18.0, 0.0, 11.0, 22.0, "y"),
            _cyl_mesh(0.0, 31.0, 0.0, 7.0, 6.0, "y"),
        ])
    if any(k in desc for k in ("harness", "wiring", "cable")):
        # Multi-way aerospace harness hub & twin connector shells
        return _concat_meshes([
            _box_mesh(0.0, 0.0, 0.0, 52.0, 18.0, 32.0),
            _cyl_mesh(-34.0, 0.0, -8.0, 5.0, 18.0, "x"),
            _cyl_mesh(-34.0, 0.0, 8.0, 5.0, 18.0, "x"),
            _cyl_mesh(34.0, 0.0, 0.0, 6.5, 22.0, "x"),
            _box_mesh(0.0, 11.5, 0.0, 38.0, 5.0, 22.0),
        ])
    if any(k in desc for k in ("battery", "pack", "life")):
        # LiFe battery pack with recessed top header & twin lead bosses
        return _concat_meshes([
            _box_mesh(0.0, 0.0, 0.0, 66.0, 22.0, 36.0),
            _box_mesh(0.0, 12.5, 0.0, 58.0, 4.0, 28.0),
            _cyl_mesh(-18.0, 16.5, 0.0, 3.5, 8.0, "y"),
            _cyl_mesh(18.0, 16.5, 0.0, 3.5, 8.0, "y"),
        ])
    if any(k in desc for k in ("servo",)):
        # Dual servo housing with mounting ears and output splines
        return _concat_meshes([
            _box_mesh(-16.0, 0.0, 0.0, 24.0, 32.0, 14.0),
            _box_mesh(-16.0, 8.0, 0.0, 34.0, 4.0, 14.0),
            _cyl_mesh(-21.0, 19.0, 0.0, 4.0, 7.0, "y"),
            _box_mesh(16.0, 0.0, 0.0, 24.0, 32.0, 14.0),
            _box_mesh(16.0, 8.0, 0.0, 34.0, 4.0, 14.0),
            _cyl_mesh(11.0, 19.0, 0.0, 4.0, 7.0, "y"),
        ])
    # Default bought avionics / electrical / switch enclosure with mounting flanges & connector boss
    return _concat_meshes([
        _box_mesh(0.0, 0.0, 0.0, 62.0, 18.0, 42.0),
        _box_mesh(-36.0, -7.0, 0.0, 12.0, 4.0, 34.0),
        _box_mesh(36.0, -7.0, 0.0, 12.0, 4.0, 34.0),
        _cyl_mesh(-36.0, -4.5, -10.0, 2.2, 2.5, "y"),
        _cyl_mesh(-36.0, -4.5, 10.0, 2.2, 2.5, "y"),
        _cyl_mesh(36.0, -4.5, -10.0, 2.2, 2.5, "y"),
        _cyl_mesh(36.0, -4.5, 10.0, 2.2, 2.5, "y"),
        _cyl_mesh(0.0, 2.0, 25.0, 4.5, 10.0, "z"),
    ])


def build_assets(d, out_dir: str | Path, assets_dir: str | Path) -> dict[str, str]:
    """The manifest of a draft's view assets (see the module doc). A part with no model or a
    model that cannot be read still gets its sheet files; metadata-only bought/consumable items
    receive a clean schematic 3D envelope mesh and thumbnail so every catalog card renders."""
    out_dir = Path(out_dir)
    manifest: dict[str, str] = {}
    glb = Path(d.geometry.glb_path) if d.geometry.glb_path else out_dir / "model.glb"
    if not glb.is_file():
        mb = str(getattr(getattr(d, "part", None), "make_buy", "") or "").lower()
        if "." in mb:
            mb = mb.split(".")[-1]
        if mb in ("buy", "consumable"):
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
                sp, si = _schematic_mesh(d)
                glb = out_dir / "model.glb"
                write_glb(glb, sp, si)
            except Exception as exc:  # noqa: BLE001
                log.warning("assets for %s: schematic mesh failed (%s: %s)", d.id, type(exc).__name__, exc)
    if glb.is_file():
        try:
            manifest["glb"] = publish(glb, assets_dir)
            pos, idx = read_glb(glb)
            if len(idx):
                lp, li = decimate(pos, idx, LOD_TRIANGLES)
                if len(li):
                    lod = out_dir / "model.lod.glb"
                    write_glb(lod, lp, li)
                    manifest["glb_lod"] = publish(lod, assets_dir)
                tp, ti = decimate(pos, idx, THUMB_TRIANGLES)
                if len(ti):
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
