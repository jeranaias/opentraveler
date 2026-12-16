"""Regression tests for OT-W2-GEOMETRY-WORKER-PY (src/mfgr/geometry/_worker.py)."""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from mfgr.geometry import _worker


def _write_box_step(path) -> None:
    w = STEPControl_Writer()
    w.Transfer(BRepPrimAPI_MakeBox(15.0, 10.0, 5.0).Shape(), STEPControl_AsIs)
    assert w.Write(str(path)) == 1


def test_worker_bad_argv_returns_2_and_best_effort_result(tmp_path, capsys):
    """REM-OT-1286: malformed/short argv never raises IndexError or SystemExit."""
    assert _worker.main(["_worker.py", "only.step"]) == 2
    err = json.loads(capsys.readouterr().err.strip())
    assert err["ok"] is False
    assert "usage:" in err["error"]

    res_path = tmp_path / "arg_err.json"
    rc = _worker.main(["_worker.py", "in.step", str(tmp_path), str(res_path), "--thickness-mm=notanumber"])
    assert rc == 2
    payload = json.loads(res_path.read_text(encoding="utf-8"))
    assert payload["ok"] is False
    assert "usage:" in payload["error"]


def test_worker_running_marker_sanitizes_paths_and_prunes_new_outputs(tmp_path, monkeypatch):
    """REM-OT-1289, REM-OT-1288 & REM-OT-1291: marker in .tmp, path-free error, cleanup new out_dir artifacts."""
    step_path = tmp_path / "box.step"
    _write_box_step(step_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    preexisting = out_dir / "keep.txt"
    preexisting.write_text("keep", encoding="utf-8")
    res_path = out_dir / "result.json"

    observed_during_run: dict[str, bool] = {}

    def _boom_with_paths(_step, out, **_kw):
        observed_during_run["result_exists"] = res_path.exists()
        observed_during_run["tmp_exists"] = (out_dir / "result.json.tmp").exists()
        (out_dir / "partial.glb").write_bytes(b"glTFpartial")
        raise RuntimeError(r"failed opening /var/app/secrets/tenant_42/model.step and C:\Users\Admin\key.pem")

    monkeypatch.setattr("mfgr.geometry._analyze.analyze_in_process", _boom_with_paths)
    rc = _worker.main(["_worker.py", str(step_path), str(out_dir), str(res_path), "--job-id=j1"])
    assert rc == 3
    assert observed_during_run == {"result_exists": False, "tmp_exists": True}
    assert preexisting.exists()
    assert not (out_dir / "partial.glb").exists()
    assert not (out_dir / "result.json.tmp").exists()

    payload = json.loads(res_path.read_text(encoding="utf-8"))
    assert payload["ok"] is False
    assert "trace" not in payload
    assert "/var/app/secrets" not in payload["error"]
    assert r"C:\Users\Admin" not in payload["error"]
    assert "model.step" in payload["error"]
    assert "key.pem" in payload["error"]


def test_worker_enforces_payload_max_bytes(tmp_path, monkeypatch):
    """REM-OT-1291: oversized geometry payload returns rc=3 and clean error."""
    step_path = tmp_path / "box.step"
    _write_box_step(step_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    res_path = tmp_path / "res.json"

    fake_geo = MagicMock()
    fake_geo.model_dump.return_value = {"blob": "x" * 2048}
    monkeypatch.setattr("mfgr.geometry._analyze.analyze_in_process", lambda *a, **k: fake_geo)
    monkeypatch.setenv("MFGR_WORKER_MAX_BYTES", "512")

    rc = _worker.main(["_worker.py", str(step_path), str(out_dir), str(res_path)])
    assert rc == 3
    payload = json.loads(res_path.read_text(encoding="utf-8"))
    assert payload["ok"] is False
    assert "exceeds max bytes" in payload["error"]


def test_worker_write_oserror_returns_4_and_never_raises(tmp_path, monkeypatch, capsys):
    """REM-OT-1287: atomic write OSError returns 4 cleanly and emits JSON to stderr."""
    step_path = tmp_path / "box.step"
    _write_box_step(step_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    res_path = tmp_path / "res.json"

    monkeypatch.setattr(os, "replace", lambda _s, _d: (_ for _ in ()).throw(OSError("permission denied")))
    rc = _worker.main(["_worker.py", str(step_path), str(out_dir), str(res_path)])
    assert rc == 4
    assert not (tmp_path / "res.json.tmp").exists()
    err = json.loads(capsys.readouterr().err.strip())
    assert err["ok"] is False
    assert "permission denied" in err["error"]
