from __future__ import annotations

import json
import os
import subprocess

import pytest
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

import mfgr.geometry as geom
from mfgr.geometry import GeometryError


def _write_box_step(path, x: float = 20.0, y: float = 12.0, z: float = 6.0) -> None:
    shape = BRepPrimAPI_MakeBox(x, y, z).Shape()
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    assert writer.Write(str(path)) == 1


def _write_ascii_stl(path) -> None:
    # Minimal watertight unit cube (12 triangles)
    v = [
        (0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0),
        (0, 0, 5), (10, 0, 5), (10, 10, 5), (0, 10, 5),
    ]
    tris = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
        (1, 2, 6), (1, 6, 5), (3, 0, 4), (3, 4, 7),
    ]
    lines = ["solid box"]
    for a, b, c in tris:
        lines.append("  facet normal 0 0 1")
        lines.append("    outer loop")
        for idx in (a, b, c):
            x, y, z = v[idx]
            lines.append(f"      vertex {x} {y} {z}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append("endsolid box\n")
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_rect_dxf(path) -> None:
    import ezdxf

    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    doc.modelspace().add_lwpolyline([(0.0, 0.0), (30.0, 0.0), (30.0, 15.0), (0.0, 15.0)], close=True)
    doc.saveas(str(path))


def test_analyze_isolates_stl_and_dxf_in_worker_subprocess(tmp_path, monkeypatch):
    stl_path = tmp_path / "part.stl"
    dxf_path = tmp_path / "part.dxf"
    _write_ascii_stl(stl_path)
    _write_rect_dxf(dxf_path)

    real_run = subprocess.run
    seen_calls: list[tuple[list[str], dict]] = []

    def _spy_run(cmd, *args, **kwargs):
        seen_calls.append((list(cmd), dict(kwargs)))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(geom.subprocess, "run", _spy_run)

    stl_geo = geom.analyze(str(stl_path), str(tmp_path / "out_stl"))
    dxf_geo = geom.analyze(str(dxf_path), str(tmp_path / "out_dxf"), thickness_mm=3.0, material="steel")

    assert len(seen_calls) == 2
    assert any(c[0] and "mfgr.geometry._worker" in c[0] for c in seen_calls)
    if os.name == "posix":
        assert all("preexec_fn" in kw for _, kw in seen_calls)
    assert any("--thickness-mm=3.0" in arg for arg in seen_calls[1][0])
    assert any("--material=steel" in arg for arg in seen_calls[1][0])
    assert sorted(stl_geo.obb_size_mm) == pytest.approx([5.0, 10.0, 10.0], rel=1e-3)
    assert sorted(dxf_geo.obb_size_mm) == pytest.approx([3.0, 15.0, 30.0], rel=1e-3)


def test_analyze_rejects_mismatched_job_id_and_nonzero_exit_code(tmp_path, monkeypatch):
    step_path = tmp_path / "box.step"
    _write_box_step(step_path)
    out_dir = tmp_path / "out"

    def _fake_run_wrong_job(cmd, *args, **kwargs):
        res_path = cmd[5]
        payload = {"ok": True, "job_id": "wrong-job", "step_sha256": "bad", "geometry": {}}
        with open(res_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(geom.subprocess, "run", _fake_run_wrong_job)
    with pytest.raises(GeometryError, match="stale or mismatched"):
        geom.analyze(str(step_path), str(out_dir))
    assert list(out_dir.glob(".geometry-*")) == []

    def _fake_run_sigkill(cmd, *args, **kwargs):
        res_path = cmd[5]
        # Even if an old/forged JSON sits at res_path, signal exit code must be treated as a crash.
        with open(res_path, "w", encoding="utf-8") as fh:
            json.dump({"ok": True, "job_id": "stale", "step_sha256": "stale", "geometry": {}}, fh)
        return subprocess.CompletedProcess(cmd, -9, b"", b"killed")

    monkeypatch.setattr(geom.subprocess, "run", _fake_run_sigkill)
    with pytest.raises(GeometryError, match="crashed"):
        geom.analyze(str(step_path), str(out_dir))
    assert list(out_dir.glob(".geometry-*")) == []


def test_analyze_enforces_explicit_timeout_even_with_isolate_false(tmp_path, monkeypatch):
    stl_path = tmp_path / "part.stl"
    _write_ascii_stl(stl_path)

    def _timeout_run(cmd, *args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 0.01))

    monkeypatch.setattr(geom.subprocess, "run", _timeout_run)
    with pytest.raises(GeometryError, match="timed out"):
        geom.analyze(str(stl_path), str(tmp_path / "out"), isolate=False, timeout_s=0.05)


def test_prepare_attaches_posix_rlimit(tmp_path, monkeypatch):
    step_path = tmp_path / "box.step"
    _write_box_step(step_path)
    seen_kwargs: list[dict] = []

    def _fake_prep_run(cmd, *args, **kwargs):
        seen_kwargs.append(dict(kwargs))
        res_path = cmd[6]
        with open(res_path, "w", encoding="utf-8") as fh:
            json.dump({"ok": False, "error": "ValueError: stop early"}, fh)
        return subprocess.CompletedProcess(cmd, 3, b"", b"")

    monkeypatch.setattr(geom.subprocess, "run", _fake_prep_run)
    with pytest.raises(GeometryError, match="stop early"):
        geom.prepare(str(step_path), str(tmp_path / "out"), "fuse")

    assert len(seen_kwargs) == 1
    if os.name == "posix":
        assert "preexec_fn" in seen_kwargs[0]
