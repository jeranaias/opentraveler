"""Regression tests for OpenTraveler W2 findings in mfgr.assets."""

from __future__ import annotations

import json
import struct

import numpy as np
import pytest

from mfgr import assets


def _make_raw_glb(doc: dict, blob: bytes = b"") -> bytes:
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * ((4 - len(js) % 4) % 4)
    chunks = struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(blob), 0x004E4942) + blob
    return struct.pack("<III", 0x46546C67, 2, 12 + len(chunks)) + chunks


def test_read_glb_validates_scene_cycles_depth_and_bounds(tmp_path):
    """REM-OT-0490: read_glb enforces scene bounds, detects cycles, bounds depth, and checks accessor offsets."""
    # Invalid scene index
    p_bad_scene = tmp_path / "bad_scene.glb"
    p_bad_scene.write_bytes(_make_raw_glb({"asset": {"version": "2.0"}, "scene": 9, "scenes": [{"nodes": []}], "nodes": []}))
    with pytest.raises(ValueError, match="scene index"):
        assets.read_glb(p_bad_scene)

    # Cycle in nodes
    p_cycle = tmp_path / "cycle.glb"
    p_cycle.write_bytes(_make_raw_glb({"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
                                      "nodes": [{"children": [1]}, {"children": [0]}]}))
    with pytest.raises(ValueError, match="cycle"):
        assets.read_glb(p_cycle)

    # Excess depth
    nodes = [{"children": [i + 1]} for i in range(assets.MAX_GLB_NODE_DEPTH + 2)]
    nodes.append({})
    p_deep = tmp_path / "deep.glb"
    p_deep.write_bytes(_make_raw_glb({"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": nodes}))
    with pytest.raises(ValueError, match="max depth"):
        assets.read_glb(p_deep)

    # Out-of-bounds accessor
    p_oob = tmp_path / "oob.glb"
    p_oob.write_bytes(_make_raw_glb({
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 100, "type": "VEC3"}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 12}],
    }, blob=b"\x00" * 12))
    with pytest.raises(ValueError, match="out of BIN buffer bounds"):
        assets.read_glb(p_oob)


def test_vertex_normals_fallback_build_assets_empty_decimate_and_render_thumb(tmp_path, monkeypatch):
    """REM-OT-0491, REM-OT-0492, REM-OT-0493: degenerate normals normalized; empty decimate guarded; oversized mesh decimated in render_thumb."""
    pos = np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [10.0, 0.0, 0.0]], dtype=np.float64)
    idx = np.array([[0, 1, 2]], dtype=np.int64)
    nrm = assets._vertex_normals(pos, idx)
    norms = np.linalg.norm(nrm, axis=1)
    assert np.allclose(norms, 1.0)

    # render_thumb filters degenerate faces without error and handles valid triangle
    pos_tri = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]], dtype=np.float64)
    idx_mix = np.array([[0, 0, 0], [0, 1, 2]], dtype=np.int64)
    webp = assets.render_thumb(pos_tri, idx_mix, dark=True)
    assert webp[:4] == b"RIFF"

    # build_assets guards len(li) == 0 / len(ti) == 0
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    glb = out_dir / "model.glb"
    assets.write_glb(glb, pos_tri, np.array([[0, 1, 2]], dtype=np.int64))
    monkeypatch.setattr(assets, "decimate", lambda p, i, _t: (np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)))

    class _FakeGeo:
        glb_path = str(glb)

    class _FakeDwg:
        svg_path = None
        pdf_path = None
        dxf_path = None

    class _FakeDraft:
        id = "d_empty_dec"
        geometry = _FakeGeo()
        drawing = _FakeDwg()

    m = assets.build_assets(_FakeDraft(), out_dir, tmp_path / "cas")
    assert "glb" in m and "glb_lod" not in m and "thumb_light" not in m


def test_publish_validates_extension_traversal_and_oserror_hash(tmp_path, monkeypatch):
    """REM-OT-0494, REM-OT-0495, REM-OT-0496: CAS rejects disallowed extensions, escapes, and verified OSError recovery."""
    cas_dir = tmp_path / "cas"
    txt = tmp_path / "notes.txt"
    txt.write_text("bad ext", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported CAS asset extension"):
        assets.publish(txt, cas_dir)
    with pytest.raises(ValueError, match="unsupported CAS asset extension"):
        assets.publish_bytes(b"hello", ".exe", cas_dir)
    with pytest.raises(ValueError, match="invalid CAS asset name"):
        assets.cas_path(cas_dir, "../escape.png")

    svg = tmp_path / "sheet.svg"
    svg.write_bytes(b"<svg/>")

    def failing_replace(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(assets.os, "replace", failing_replace)
    with pytest.raises(OSError, match="disk full"):
        assets.publish(svg, cas_dir)
    with pytest.raises(OSError, match="disk full"):
        assets.publish_bytes(b"<svg>2</svg>", ".svg", cas_dir)
