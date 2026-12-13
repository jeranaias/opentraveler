"""Regression tests for examples/hero/site_assets.py (OT-W3-EXAMPLES-HERO-SITE-ASSETS-PY)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "examples" / "hero" / "site_assets.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("hero_site_assets", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hero_site_assets"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_outline_handles_empty_projection_and_includes_hidden_edges(tmp_path, monkeypatch):
    from build123d import Box, export_step

    sa = _load_mod()
    step = tmp_path / "box.step"
    export_step(Box(20.0, 10.0, 4.0), str(step))
    out = sa.outline(step)
    assert out["width_mm"] > 0 and out["height_mm"] > 0

    # When visible is empty and hidden has a larger polyline, bbox must cover hidden
    class _FakeEdge:
        def __init__(self, pts):
            self._pts = pts
            self.geom_type = None

        @property
        def length(self):
            return 10.0

        def position_at(self, t):
            x, y = self._pts[0 if t < 0.5 else 1]
            return SimpleNamespace(X=x, Y=y)

    class _FakeBBox:
        size = SimpleNamespace(X=10.0, Y=10.0, Z=2.0)

        @staticmethod
        def center():
            from build123d import Vector

            return Vector(0, 0, 0)

    class _FakeShape:
        def __init__(self, vis, hid):
            self._vis = vis
            self._hid = hid

        def bounding_box(self):
            return _FakeBBox()

        def project_to_viewport(self, *args, **kwargs):
            return self._vis, self._hid

    import build123d

    monkeypatch.setattr(build123d, "import_step", lambda _: _FakeShape([], [_FakeEdge([(0, 0), (50, 25)])]))
    monkeypatch.setattr(sa, "_poly", lambda e, tol=0.15: [e._pts[0][0], e._pts[0][1], e._pts[1][0], e._pts[1][1]])
    res_hid = sa.outline(step)
    assert res_hid["bbox"] == [0, 0, 50, 25]
    assert res_hid["width_mm"] == 50.0 and res_hid["height_mm"] == 25.0

    # Completely empty visible + hidden returns degraded dict without ValueError
    monkeypatch.setattr(build123d, "import_step", lambda _: _FakeShape([], []))
    res_empty = sa.outline(step)
    assert res_empty["degraded"] is True
    assert res_empty["bbox"] == [0.0, 0.0, 0.0, 0.0]


def test_pipeline_summary_ignores_history_and_handles_missing_meta(tmp_path, monkeypatch, capsys):
    from build123d import Box, export_step
    from mfgr.geometry import analyze

    sa = _load_mod()
    hist_file = tmp_path / "hist.jsonl"
    hist_file.write_text('{"part_number":"X","work_center":"VMC-01","setup_min":5,"run_min":1}\n', encoding="utf-8")
    monkeypatch.setenv("MFGR_HISTORY_FILE", str(hist_file))

    step = tmp_path / "unlisted_part.step"
    export_step(Box(40.0, 20.0, 10.0), str(step))
    geo = analyze(str(step), str(tmp_path / "geo"))
    ps = sa.pipeline_summary("unlisted_part", step, geo)
    assert ps["history_rows"] == 0
    assert ps["meta_missing"] is True
    err = capsys.readouterr().err
    assert "missing meta file" in err


def test_test_counts_handles_nested_paths_and_failures(monkeypatch):
    sa = _load_mod()

    def _fake_ok(*args, **kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout="tests/test_geometry_a.py::test_1\ntests/sub/test_drawing_nested.py::test_2\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_ok)
    tc = sa.test_counts()
    assert tc["status"] == "ok"
    assert tc["total"] == 2
    assert tc["stages"]["geometry"]["tests"] == 1
    assert tc["stages"]["drawing"]["tests"] == 1

    def _fake_fail(*args, **kwargs):
        return SimpleNamespace(returncode=2, stdout="", stderr="collection error")

    monkeypatch.setattr(subprocess, "run", _fake_fail)
    tc_fail = sa.test_counts()
    assert tc_fail["status"] == "unavailable"
    assert tc_fail["total"] is None

    def _fake_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="pytest", timeout=900)

    monkeypatch.setattr(subprocess, "run", _fake_timeout)
    tc_to = sa.test_counts()
    assert tc_to["status"] == "unavailable"
    assert tc_to["total"] is None


def test_main_prunes_stale_isolates_failures_and_writes_site_json(tmp_path, monkeypatch):
    sa = _load_mod()
    out = tmp_path / "out"
    out.mkdir()
    (out / "stale_part").mkdir()
    (out / "stale_part" / "old.json").write_text("{}", encoding="utf-8")
    (out / "good_part.step").write_text("ISO-10303-21;", encoding="utf-8")
    (out / "bad_part.step").write_text("ISO-10303-21;", encoding="utf-8")

    monkeypatch.setattr(sa, "OUT", out)
    monkeypatch.setattr(sa, "test_counts", lambda: {"status": "ok", "total": 10, "stages": {}, "files": {}})

    from mfgr import geometry

    def _fake_analyze(step_path, out_dir):
        if Path(step_path).stem == "bad_part":
            raise RuntimeError("broken step")
        from mfgr.model import BBox, PartGeometry, StockKind, Vec3

        return PartGeometry(
            source_file="good_part.step",
            bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=10, y=10, z=5)),
            volume_mm3=500.0,
            surface_area_mm2=400.0,
            face_count=6,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(10.0, 10.0, 5.0),
            removed_volume_mm3=0.0,
            features=[],
        )

    monkeypatch.setattr(geometry, "analyze", _fake_analyze)
    monkeypatch.setattr(sa, "outline", lambda _step: {"view": "along Z", "bbox": [0, 0, 10, 10], "width_mm": 10.0, "height_mm": 10.0, "visible": [], "hidden": []})
    monkeypatch.setattr(sa, "pipeline_summary", lambda _n, _s, _g: {"operations": [], "ops_flagged": 0, "setups": 1, "characteristics": 0, "setup_min_total": 0, "machine_min_total": 0, "questions": []})

    rc = sa.main([])
    assert rc == 1
    assert not (out / "stale_part").exists()
    assert (out / "good_part" / "geometry.json").is_file()
    site = json.loads((out / "site.json").read_text(encoding="utf-8"))
    assert site["failures"] == ["bad_part"]
    assert site["parts"]["good_part"]["status"] == "ok"
    assert site["parts"]["bad_part"]["status"] == "failed"
