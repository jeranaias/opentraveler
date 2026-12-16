"""Regression tests for OT-W2-GEOMETRY-GLB-PY (src/mfgr/geometry/_glb.py)."""

from __future__ import annotations

import json
import os
import struct
from unittest.mock import MagicMock

import numpy as np
import pytest
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

from mfgr.geometry import GeometryError, _glb


def _read_glb(path) -> tuple[dict, bytes]:
    data = path.read_bytes()
    magic, version, total_len = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67
    assert version == 2
    assert total_len == len(data)
    jlen, jtype = struct.unpack_from("<II", data, 12)
    assert jtype == 0x4E4F534A
    doc = json.loads(data[20 : 20 + jlen].decode("utf-8"))
    bin_off = 20 + jlen
    blen, btype = struct.unpack_from("<II", data, bin_off)
    assert btype == 0x004E4942
    return doc, data[bin_off + 8 : bin_off + 8 + blen]


def test_face_mesh_rejects_empty_node_triangulation(monkeypatch):
    """REM-OT-1233: NbNodes == 0 must return None even when NbTriangles > 0."""
    fake_tri = MagicMock()
    fake_tri.NbTriangles.return_value = 4
    fake_tri.NbNodes.return_value = 0
    monkeypatch.setattr(_glb.BRep_Tool, "Triangulation_s", staticmethod(lambda face, loc: fake_tri))
    assert _glb._face_mesh(object()) is None


def test_normals_bincount_matches_analytical_and_handles_zero_area():
    """REM-OT-1234: vectorized bincount normals stay normalized and guard zero-norm vertices."""
    pts = np.array(
        [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [1.0, 1.0, 0.0],
            [2.0, 2.0, 2.0],
        ],
        dtype=np.float64,
    )
    idx = np.array([[0, 1, 2], [1, 3, 2], [4, 4, 4]], dtype=np.uint32)
    n = _glb._normals(pts, idx)
    assert n.shape == pts.shape
    np.testing.assert_allclose(n[:4], [[0.0, 0.0, 1.0]] * 4, atol=1e-12)
    np.testing.assert_allclose(n[4], [0.0, 0.0, 0.0], atol=1e-12)


def test_nonfinite_bbox_diag_clamped_before_mesher(monkeypatch, tmp_path):
    """REM-OT-1232: NaN bbox diagonal clamps to 1.0 instead of propagating NaN to mesher."""
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    seen_deflections: list[float] = []
    real_mesher = _glb.BRepMesh_IncrementalMesh

    def _spy_mesher(shape, deflection, is_rel, angle, parallel):
        seen_deflections.append(deflection)
        return real_mesher(shape, deflection, is_rel, angle, parallel)

    monkeypatch.setattr(_glb, "bbox", lambda _s: (np.array([0.0, 0.0, 0.0]), np.array([np.nan, 10.0, 10.0])))
    monkeypatch.setattr(_glb, "BRepMesh_IncrementalMesh", _spy_mesher)

    out = tmp_path / "model.glb"
    count = _glb.export_glb(box, str(out))
    assert count == 6
    assert len(seen_deflections) == 1
    assert np.isfinite(seen_deflections[0]) and seen_deflections[0] == pytest.approx(0.01)


def test_failed_mesher_or_zero_meshes_raises_and_writes_no_file(monkeypatch, tmp_path):
    """REM-OT-1229 & REM-OT-1230: failed tessellation raises GeometryError and leaves no partial file."""
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    fake_mesher = MagicMock()
    fake_mesher.IsDone.return_value = False
    monkeypatch.setattr(_glb, "BRepMesh_IncrementalMesh", lambda *args, **kwargs: fake_mesher)

    out = tmp_path / "model.glb"
    with pytest.raises(GeometryError, match="tessellation failed"):
        _glb.export_glb(box, str(out))
    assert not out.exists()

    # Zero-meshed faces path
    monkeypatch.undo()
    monkeypatch.setattr(_glb, "_face_mesh", lambda _f: None)
    with pytest.raises(GeometryError, match="zero meshed faces"):
        _glb.export_glb(box, str(out))
    assert not out.exists()


def test_partial_unmeshed_face_flagged_and_returns_meshed_count(monkeypatch, tmp_path, caplog):
    """REM-OT-1231: unmeshed face keeps index alignment and logs explicit warning."""
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    real_face_mesh = _glb._face_mesh
    calls = 0

    def _skip_first(f):
        nonlocal calls
        calls += 1
        return None if calls == 1 else real_face_mesh(f)

    monkeypatch.setattr(_glb, "_face_mesh", _skip_first)
    out = tmp_path / "partial.glb"
    with caplog.at_level("WARNING"):
        meshed = _glb.export_glb(box, str(out))
    assert meshed == 5
    doc, _ = _read_glb(out)
    assert doc["nodes"][1]["extras"]["face_id"] == 0
    assert doc["nodes"][1]["extras"].get("mesh_skipped") is True
    assert "mesh" not in doc["nodes"][1]
    assert "skipped 1 unmeshed" in caplog.text


def test_atomic_write_cleans_temp_on_replace_failure(monkeypatch, tmp_path):
    """REM-OT-1230 & REM-OT-1235: failed os.replace leaves target absent and cleans temp file."""
    box = BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape()
    out = tmp_path / "atomic.glb"

    def _fail_replace(_src, _dst):
        raise OSError("simulated disk error")

    monkeypatch.setattr(os, "replace", _fail_replace)
    with pytest.raises(OSError, match="simulated disk error"):
        _glb.export_glb(box, str(out))
    assert not out.exists()
    assert list(tmp_path.iterdir()) == []
