"""Regression tests for src/mfgr/carbon/setup_image.py (REM-OT-0581, REM-OT-0582, REM-OT-0583)."""

from __future__ import annotations

import json
import math
import struct

import numpy as np
import pytest

from mfgr.carbon.setup_image import _basis, read_glb_faces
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


def test_read_glb_faces_decodes_strided_interleaved_bufferview(tmp_path):
    """REM-OT-0582: bufferView byteStride is honored when decoding interleaved vertex attributes."""
    verts = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]], dtype="<f4")
    normals = np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0], [0.0, 0.0, 1.0]], dtype="<f4")
    # Interleave 12-byte position + 12-byte normal => 24-byte byteStride
    interleaved = bytearray()
    for p, n in zip(verts, normals):
        interleaved.extend(p.tobytes())
        interleaved.extend(n.tobytes())
    idx_bytes = np.array([0, 1, 2], dtype="<u4").tobytes()
    blob = bytes(interleaved) + idx_bytes
    doc = {
        "asset": {"version": "2.0"},
        "nodes": [{"mesh": 0, "extras": {"face_id": 7}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(interleaved), "byteStride": 24},
            {"buffer": 0, "byteOffset": len(interleaved), "byteLength": len(idx_bytes)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5125, "count": 3, "type": "SCALAR"},
        ],
    }
    p = tmp_path / "strided.glb"
    p.write_bytes(_build_glb(doc, blob))
    faces = read_glb_faces(p)
    assert len(faces) == 1
    fid, pts, idx = faces[0]
    assert fid == 7
    np.testing.assert_allclose(pts, verts.astype(np.float64))
    np.testing.assert_array_equal(idx, np.array([[0, 1, 2]]))


@pytest.mark.parametrize("comp_type,np_dt", [(5121, "<u1"), (5123, "<u2"), (5125, "<u4")])
def test_read_glb_faces_respects_index_component_types(tmp_path, comp_type, np_dt):
    """REM-OT-0581: uint8 (5121), uint16 (5123), and uint32 (5125) index accessors decode accurately."""
    verts = np.array([[0.0, 0.0, 0.0], [5.0, 0.0, 0.0], [0.0, 5.0, 0.0]], dtype="<f4").tobytes()
    indices = np.array([0, 1, 2], dtype=np_dt).tobytes()
    doc = {
        "asset": {"version": "2.0"},
        "nodes": [{"mesh": 0, "extras": {"face_id": 3}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(verts)},
            {"buffer": 0, "byteOffset": len(verts), "byteLength": len(indices)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
            {"bufferView": 1, "componentType": comp_type, "count": 3, "type": "SCALAR"},
        ],
    }
    p = tmp_path / f"idx_{comp_type}.glb"
    p.write_bytes(_build_glb(doc, verts + indices))
    [(fid, _pts, idx)] = read_glb_faces(p)
    assert fid == 3
    np.testing.assert_array_equal(idx, np.array([[0, 1, 2]]))


def test_read_glb_faces_rejects_unknown_component_type(tmp_path):
    """REM-OT-0581: unknown index or position componentType raises ValueError."""
    verts = np.zeros((3, 3), dtype="<f4").tobytes()
    indices = np.array([0, 1, 2], dtype="<u4").tobytes()
    doc = {
        "asset": {"version": "2.0"},
        "nodes": [{"mesh": 0, "extras": {"face_id": 1}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(verts)},
            {"buffer": 0, "byteOffset": len(verts), "byteLength": len(indices)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5126, "count": 3, "type": "SCALAR"},
        ],
    }
    p = tmp_path / "bad_ct.glb"
    p.write_bytes(_build_glb(doc, verts + indices))
    with pytest.raises(ValueError, match="componentType"):
        read_glb_faces(p)


@pytest.mark.parametrize("bad_vec", [Vec3(x=0.0, y=0.0, z=0.0), Vec3(x=math.nan, y=0.0, z=1.0)])
def test_basis_rejects_zero_or_non_finite_axis(bad_vec):
    """REM-OT-0583: zero-length or non-finite axis raises ValueError instead of returning NaN."""
    with pytest.raises(ValueError):
        _basis(bad_vec)
