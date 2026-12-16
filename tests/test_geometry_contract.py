"""Sandbox, error handling, GLB face mapping and determinism."""

import json
import struct

import pytest
from build123d import Align, Box, Cylinder, Pos, export_step

from mfgr.geometry import GeometryError, analyze, face_list, load_shape


@pytest.fixture(scope="module")
def step(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("contract")
    p = Box(40, 30, 10, align=(Align.MIN,) * 3) - Pos(20, 15, 5) * Cylinder(3, 20)
    path = tmp / "part.step"
    export_step(p, str(path))
    return path


def _read_glb(path):
    data = path.read_bytes()
    magic, version, length = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67 and version == 2 and length == len(data)
    jlen, jtype = struct.unpack_from("<II", data, 12)
    assert jtype == 0x4E4F534A
    return json.loads(data[20 : 20 + jlen])


def test_glb_has_one_node_per_face(step, tmp_path):
    geo = analyze(str(step), str(tmp_path))
    assert geo.glb_path and (tmp_path / "model.glb").exists()
    doc = _read_glb(tmp_path / "model.glb")
    names = [n["name"] for n in doc["nodes"][1:]]
    assert names == [f"face_{i}" for i in range(geo.face_count)]
    assert all(n["extras"]["face_id"] == i for i, n in enumerate(doc["nodes"][1:]))
    assert all("mesh" in n for n in doc["nodes"][1:])
    assert geo.face_count == len(face_list(load_shape(str(step)))) == 7
    assert not geo.has_pmi
    # no stray result files left in out_dir (GLB + expected staleness sidecar only)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["model.glb", "model.glb.meta.json"]


def test_deterministic(step, tmp_path):
    a = analyze(str(step), str(tmp_path / "a"))
    b = analyze(str(step), str(tmp_path / "b"))
    assert [f.model_dump() for f in a.features] == [f.model_dump() for f in b.features]


def test_missing_file(tmp_path):
    with pytest.raises(GeometryError, match="not found"):
        analyze(str(tmp_path / "nope.step"), str(tmp_path))


def test_not_step(tmp_path):
    bad = tmp_path / "x.step"
    bad.write_text("solid ascii stl\n")
    with pytest.raises(GeometryError, match="ISO-10303-21"):
        analyze(str(bad), str(tmp_path))


def test_garbage_step(tmp_path):
    bad = tmp_path / "x.step"
    bad.write_text("ISO-10303-21;\nHEADER;\nthis is not step\nENDSEC;\n")
    with pytest.raises(GeometryError, match="STEP analysis failed|crashed"):
        analyze(str(bad), str(tmp_path))


def test_pmi_path_runs_clean(step):
    """No PMI in a build123d export, but the XCAF + GD&T reader must run without errors."""
    from mfgr.geometry._step import load_step

    loaded = load_step(str(step))
    assert loaded.pmi_error is None
    assert loaded.pmi == []


def test_timeout(step, tmp_path):
    with pytest.raises(GeometryError, match="timed out"):
        analyze(str(step), str(tmp_path), timeout_s=0.01)
