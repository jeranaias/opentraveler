"""Regression tests for src/mfgr/geometry/_sources.py Part 1."""

from __future__ import annotations

import json
import os
import struct
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.geometry import _sources as src  # noqa: E402
from mfgr.model import BBox, PartGeometry, StockKind, Vec3  # noqa: E402


def _make_glb(path: Path, verts: np.ndarray, *, generator: str, node_name: str, rotation: list[float] | None) -> None:
    n = len(verts)
    pos = verts.astype(np.float32).tobytes()
    nrm = np.tile(np.array([0.0, 0.0, 1.0], dtype=np.float32), (n, 1)).tobytes()
    idx = np.arange(3, dtype=np.uint32).tobytes()
    bin_blob = pos + nrm + idx
    bin_blob += b"\0" * ((4 - len(bin_blob) % 4) % 4)
    node = {"name": node_name, "children": [1]}
    if rotation is not None:
        node["rotation"] = rotation
    doc = {
        "asset": {"version": "2.0", "generator": generator},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [node, {"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2, "mode": 4}]}],
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos)},
            {"buffer": 0, "byteOffset": len(pos), "byteLength": len(nrm)},
            {"buffer": 0, "byteOffset": len(pos) + len(nrm), "byteLength": len(idx)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": n, "type": "VEC3",
             "min": verts.min(axis=0).tolist(), "max": verts.max(axis=0).tolist()},
            {"bufferView": 1, "componentType": 5126, "count": n, "type": "VEC3"},
            {"bufferView": 2, "componentType": 5125, "count": 3, "type": "SCALAR"},
        ],
    }
    j_b = json.dumps(doc).encode("utf-8")
    j_b += b" " * ((4 - len(j_b) % 4) % 4)
    total = 12 + 8 + len(j_b) + 8 + len(bin_blob)
    hdr = struct.pack("<III", 0x46546C67, 2, total)
    c0 = struct.pack("<II", len(j_b), 0x4E4F534A) + j_b
    c1 = struct.pack("<II", len(bin_blob), 0x004E4942) + bin_blob
    path.write_bytes(hdr + c0 + c1)


def _cube_mesh(*, invert: bool = False) -> src.Mesh:
    v = np.array([
        [0, 0, 0], [40, 0, 0], [40, 20, 0], [0, 20, 0],
        [0, 0, 2], [40, 0, 2], [40, 20, 2], [0, 20, 2],
    ], dtype=float)
    f = np.array([
        [0, 3, 2], [0, 2, 1],
        [4, 5, 6], [4, 6, 7],
        [0, 1, 5], [0, 5, 4],
        [2, 3, 7], [2, 7, 6],
        [1, 2, 6], [1, 6, 5],
        [3, 0, 4], [3, 4, 7],
    ], dtype=np.int32)
    if invert:
        f = f[:, [0, 2, 1]]
    return src.Mesh(v=v, f=f)


def test_read_cad_glb_undoes_rotation_only_for_exact_rx_neg90(tmp_path):
    """REM-OT-1261: inverse R_x(-90) applies only to matching mfgr.geometry node[0] rotation."""
    pts = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0], [7.0, 8.0, 9.0]], dtype=float)
    p_rot = tmp_path / "rot.glb"
    _make_glb(p_rot, pts, generator=src._CAD_GLB_GENERATOR, node_name="part", rotation=list(src._CAD_RX_NEG90_QUAT))
    # read_glb applies the node's R_x(-90) display rotation into viewer Y-up (+y -> +z, +z -> -y)
    m_view = src.read_glb(p_rot)
    assert np.allclose(m_view.v[0], [1.0, 3.0, -2.0])
    # read_cad_glb recognizes _CAD_RX_NEG90_QUAT and un-rotates back to CAD Z-up
    m_rot = src.read_cad_glb(p_rot)
    assert np.allclose(m_rot.v[0], [1.0, 2.0, 3.0])

    # Non-Rx(-90) rotation (e.g. R_y(90)) is NOT treated as an export_glb R_x(-90) transform
    p_ry = tmp_path / "ry90.glb"
    _make_glb(p_ry, pts, generator=src._CAD_GLB_GENERATOR, node_name="part",
              rotation=[0.0, 0.7071067811865476, 0.0, 0.7071067811865476])
    assert np.allclose(src.read_cad_glb(p_ry).v[0], src.read_glb(p_ry).v[0])


def test_read_obj_validates_indices_and_supports_negative_relative(tmp_path):
    """REM-OT-1262: rejects index 0 and out-of-range indices with line numbers; allows negative indices."""
    ok = tmp_path / "ok.obj"
    ok.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf -3 -2 -1\n", encoding="utf-8")
    m = src.read_obj(ok)
    assert len(m.f) == 1 and tuple(m.f[0]) == (0, 1, 2)

    zero = tmp_path / "zero.obj"
    zero.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 0 1 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match=":4: OBJ vertex index 0"):
        src.read_obj(zero)

    oob = tmp_path / "oob.obj"
    oob.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 99\n", encoding="utf-8")
    with pytest.raises(ValueError, match=":4: OBJ vertex index 99 out of range"):
        src.read_obj(oob)


def test_read_3mf_rejects_doctype_and_oversized_member(tmp_path, monkeypatch):
    """REM-OT-1263: 3MF loader rejects DTD/ENTITY XML and oversized decompressed members."""
    dtd = tmp_path / "dtd.3mf"
    with zipfile.ZipFile(dtd, "w") as zf:
        zf.writestr("3D/3dmodel.model", '<!DOCTYPE model [<!ENTITY xxe "boom">]><model/>')
    with pytest.raises(ValueError, match="DTD/ENTITY"):
        src.read_3mf(dtd)

    monkeypatch.setattr(src, "_MAX_3MF_MEMBER_BYTES", 32)
    big = tmp_path / "big.3mf"
    with zipfile.ZipFile(big, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/3dmodel.model", "<model>" + ("a" * 200) + "</model>")
    with pytest.raises(ValueError, match="exceeds max size"):
        src.read_3mf(big)


def test_mesh_from_geo_detects_stale_glb_sidecar_hash_and_retessellates(tmp_path):
    """REM-OT-1264: stale GLB with older/different source hash triggers source re-read."""
    step_obj = tmp_path / "part.obj"
    step_obj.write_text("v 0 0 0\nv 10 0 0\nv 0 10 0\nf 1 2 3\n", encoding="utf-8")
    cached_glb = tmp_path / "model.glb"
    stale_mesh = src.Mesh(v=np.array([[0, 0, 0], [99, 0, 0], [0, 99, 0]], dtype=float), f=np.array([[0, 1, 2]]))
    src.write_cad_glb(stale_mesh, cached_glb)
    src.write_glb_meta(cached_glb, step_obj)

    geo = PartGeometry(
        source_file="part.obj",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=10, y=10, z=0)),
        volume_mm3=0.0, surface_area_mm2=50.0, face_count=1,
        is_rotational=False, is_sheet_metal=False, stock=StockKind.plate,
        stock_size_mm=(16.0, 16.0, 2.0), removed_volume_mm3=0.0, features=[], glb_path=str(cached_glb),
    )
    assert float(src.mesh_from_geo(str(step_obj), geo).v[:, 0].max()) == pytest.approx(99.0, abs=1e-4)

    # Modify source bytes and backdate mtime before glb so ONLY sha256 sidecar catches staleness
    glb_st = cached_glb.stat()
    step_obj.write_text("v 0 0 0\nv 20 0 0\nv 0 20 0\nf 1 2 3\n", encoding="utf-8")
    os.utime(step_obj, ns=(glb_st.st_atime_ns, glb_st.st_mtime_ns - 10_000_000))
    refreshed = src.mesh_from_geo(str(step_obj), geo)
    assert float(refreshed.v[:, 0].max()) == pytest.approx(20.0, abs=1e-4)


def test_extract_mesh_holes_warns_and_analyze_mesh_checks_watertight_and_sheet_flag(tmp_path, monkeypatch):
    """REM-OT-1265, REM-OT-1267, REM-OT-1260: hole warnings, inward/open mesh handling, is_sheet_metal agreement."""
    big_f = np.tile(np.array([[0, 1, 2]], dtype=np.int32), (35001, 1))
    big_v = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=float)
    warns: list[str] = []
    assert src.extract_mesh_holes(src.Mesh(v=big_v, f=big_f), warnings=warns) == []
    assert any("hole detection skipped" in w for w in warns)

    # Inverted closed sheet cube -> flipped outward, is_sheet_metal=True, bbox thickness warning
    sheet_obj = tmp_path / "sheet.obj"
    sheet_obj.write_text("placeholder", encoding="utf-8")
    monkeypatch.setattr(src, "load_mesh_file", lambda p: _cube_mesh(invert=True))
    geo_sheet = src.analyze_mesh(str(sheet_obj), str(tmp_path), write_glb=False)
    assert geo_sheet.stock == StockKind.sheet
    assert geo_sheet.is_sheet_metal is True
    assert geo_sheet.sheet_thickness_mm == 2.0
    assert any("inverted inward winding" in w for w in geo_sheet.warnings)
    assert any("bbox-derived" in w for w in geo_sheet.warnings)

    # Open/non-watertight mesh -> volume set to 0.0 + warning
    open_m = src.Mesh(v=big_v, f=np.array([[0, 1, 2]], dtype=np.int32))
    monkeypatch.setattr(src, "load_mesh_file", lambda p: open_m)
    geo_open = src.analyze_mesh(str(sheet_obj), str(tmp_path), write_glb=False)
    assert geo_open.volume_mm3 == 0.0
    assert any("open/non-watertight" in w for w in geo_open.warnings)


def test_chain_segments_stitches_many_segments_cleanly():
    """REM-OT-1266: spatial bucket stitching closes scrambled/reversed loops in linear time."""
    n = 200
    pts = [(10.0 * np.cos(2 * np.pi * i / n), 10.0 * np.sin(2 * np.pi * i / n)) for i in range(n)]
    segs = [[pts[(i + 1) % n], pts[i]] if i % 2 else [pts[i], pts[(i + 1) % n]] for i in range(n)]
    segs = segs[1::2] + segs[0::2]
    closed, left = src._chain_segments(segs)
    assert len(closed) == 1 and len(left) == 0 and len(closed[0]) == n
