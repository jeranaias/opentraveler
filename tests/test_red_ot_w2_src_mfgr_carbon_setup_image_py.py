"""Regression tests for src/mfgr/carbon/setup_image.py (Wave 2: REM-OT-0584..REM-OT-0588)."""

from __future__ import annotations

import json
import struct

import numpy as np
import pytest

from mfgr.carbon import setup_image as si
from mfgr.carbon.setup_image import _hex, png_bytes, read_glb_faces, render_setup
from mfgr.model import Vec3


def _build_glb(doc: dict, bin_blob: bytes) -> bytes:
    js = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    blob = bytearray(bin_blob)
    while len(blob) % 4:
        blob.append(0)
    total = 12 + 8 + len(js) + 8 + len(blob)
    return (
        struct.pack("<III", 0x46546C67, 2, total)
        + struct.pack("<II", len(js), 0x4E4F534A)
        + js
        + struct.pack("<II", len(blob), 0x004E4942)
        + bytes(blob)
    )


def test_hex_validates_six_digit_rgb_colours():
    """REM-OT-0588: _hex rejects malformed, alpha, short, and non-string colours."""
    np.testing.assert_array_equal(_hex("#1a2b3c"), np.array([26.0, 43.0, 60.0]))
    for bad in ("", "red", "#123", "#12345678", "#zzzzzz", None):
        with pytest.raises(ValueError, match="bad setup colour"):
            _hex(bad)  # type: ignore[arg-type]


def test_read_glb_faces_rejects_truncated_and_oversized_chunks(tmp_path, monkeypatch):
    """REM-OT-0584: Hostile/truncated GLB headers and chunks raise ValueError, not struct.error."""
    short = tmp_path / "short.glb"
    short.write_bytes(b"glTF\x02\x00")
    with pytest.raises(ValueError):
        read_glb_faces(short)

    bad_chunk = tmp_path / "bad_chunk.glb"
    bad_chunk.write_bytes(struct.pack("<III", 0x46546C67, 2, 24) + struct.pack("<II", 9999, 0x4E4F534A) + b"{}  ")
    with pytest.raises(ValueError):
        read_glb_faces(bad_chunk)

    monkeypatch.setattr(si, "MAX_GLB_BYTES", 32)
    big = tmp_path / "big.glb"
    big.write_bytes(b"\x00" * 64)
    with pytest.raises(ValueError, match="exceeds max size"):
        read_glb_faces(big)


def test_read_glb_faces_guards_mesh_bounds_and_missing_indices(tmp_path):
    """REM-OT-0585: Out-of-bounds mesh/accessor indices raise ValueError; non-indexed triangles decode cleanly."""
    verts = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]], dtype="<f4").tobytes()
    bad_mesh_doc = {
        "asset": {"version": "2.0"},
        "nodes": [{"mesh": 5, "extras": {"face_id": 1}}],
        "meshes": [],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(verts)}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"}],
    }
    p_bad = tmp_path / "bad_mesh.glb"
    p_bad.write_bytes(_build_glb(bad_mesh_doc, verts))
    with pytest.raises(ValueError, match="mesh index"):
        read_glb_faces(p_bad)

    non_indexed_doc = {
        "asset": {"version": "2.0"},
        "nodes": [{"mesh": 0, "extras": {"face_id": 4}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(verts)}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"}],
    }
    p_nonidx = tmp_path / "non_idx.glb"
    p_nonidx.write_bytes(_build_glb(non_indexed_doc, verts))
    [(fid, pts, idx)] = read_glb_faces(p_nonidx)
    assert fid == 4 and pts.shape == (3, 3)
    np.testing.assert_array_equal(idx, np.array([[0, 1, 2]]))


def test_render_setup_and_png_bytes_validation(tmp_path):
    """REM-OT-0586 & REM-OT-0587: render_setup produces valid highlighted PNG and png_bytes validates layout."""
    verts = np.array(
        [[0.0, 0.0, 0.0], [20.0, 0.0, 0.0], [20.0, 20.0, 0.0], [0.0, 20.0, 0.0]],
        dtype="<f4",
    ).tobytes()
    idx = np.array([0, 1, 2, 0, 2, 3], dtype="<u4").tobytes()
    doc = {
        "asset": {"version": "2.0"},
        "nodes": [{"mesh": 0, "extras": {"face_id": 2}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(verts)},
            {"buffer": 0, "byteOffset": len(verts), "byteLength": len(idx)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5125, "count": 6, "type": "SCALAR"},
        ],
    }
    glb = tmp_path / "quad.glb"
    glb.write_bytes(_build_glb(doc, verts + idx))
    img = render_setup(glb, Vec3(x=0, y=0, z=1), {2}, "#ff5500")
    assert img.shape == (si.H, si.W, 3) and img.dtype == np.uint8
    raw_png = png_bytes(img)
    assert raw_png.startswith(b"\x89PNG\r\n\x1a\n")

    # Non-contiguous uint8 slice works; float64 or wrong shape raises ValueError
    strided = img[::2, ::2, :]
    assert png_bytes(strided).startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        png_bytes(img.astype(np.float64))
    with pytest.raises(ValueError):
        png_bytes(np.zeros((10, 10, 4), dtype=np.uint8))
