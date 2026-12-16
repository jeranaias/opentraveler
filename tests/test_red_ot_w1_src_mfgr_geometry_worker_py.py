from __future__ import annotations

import hashlib
import json
import subprocess
import sys

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from mfgr.geometry import _worker
from mfgr.model import PartGeometry


def _write_box_step(path, x: float = 20.0, y: float = 12.0, z: float = 6.0) -> None:
    shape = BRepPrimAPI_MakeBox(x, y, z).Shape()
    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    status = writer.Write(str(path))
    assert status == 1


def _write_rect_dxf(path, width: float = 40.0, height: float = 20.0) -> None:
    import ezdxf

    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    msp = doc.modelspace()
    msp.add_lwpolyline([(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)], close=True)
    doc.saveas(str(path))


def test_worker_unlinks_stale_result_before_analysis(tmp_path, monkeypatch):
    step_path = tmp_path / "box.step"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    _write_box_step(step_path)

    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps({"ok": True, "job_id": "stale", "step_sha256": "dead", "geometry": {}}))

    seen_exists_during_work: list[bool] = []

    def _boom(*args, **kwargs):
        seen_exists_during_work.append(result_path.exists())
        raise RuntimeError("simulated worker crash")

    monkeypatch.setattr("mfgr.geometry._analyze.analyze_in_process", _boom)

    rc = _worker.main(
        ["_worker.py", str(step_path), str(out_dir), str(result_path), "--job-id=job-crash"]
    )
    assert rc == 3
    assert seen_exists_during_work == [False]
    assert not (tmp_path / "result.json.tmp").exists()

    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["ok"] is False
    assert payload["job_id"] == "job-crash"
    assert payload["step_sha256"] == hashlib.sha256(step_path.read_bytes()).hexdigest()
    assert "simulated worker crash" in payload["error"]


def test_worker_stamps_provenance_and_forwards_profile_flags(tmp_path):
    dxf_path = tmp_path / "bracket.dxf"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    _write_rect_dxf(dxf_path, width=50.0, height=25.0)
    expected_sha = hashlib.sha256(dxf_path.read_bytes()).hexdigest()

    result_path = tmp_path / "result.json"
    result_path.write_text("CORRUPT STALE BYTES", encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "mfgr.geometry._worker",
            str(dxf_path),
            str(out_dir),
            str(result_path),
            "--thickness-mm=4.5",
            "--material=6061-T6",
            "--job-id=job-dxf-1",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "result.json.tmp").exists()

    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["job_id"] == "job-dxf-1"
    assert payload["step_sha256"] == expected_sha

    geo = PartGeometry.model_validate(payload["geometry"])
    assert sorted(geo.obb_size_mm) == [4.5, 25.0, 50.0]
