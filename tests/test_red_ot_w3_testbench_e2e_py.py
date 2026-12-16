"""Regression tests for testbench/e2e.py (REM-OT-2477, 2478, 2479, 2481, 2482, 2484)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench import e2e  # noqa: E402
from testbench.synth import generate_one  # noqa: E402


def test_probe_called_once_per_stage_and_zero_ref_minutes_safe(tmp_path, monkeypatch):
    """REM-OT-2482 & 2479: single probe per stage; zero reference_minutes avoids ZeroDivisionError."""
    truth = generate_one(0, 7, tmp_path / "synth")
    probe_calls: list[str] = []

    def fake_probe(name: str):
        probe_calls.append(name)
        if name == "pipeline":
            return (lambda p, out_dir, stages=None, draft_id="", shop=None: None), None
        return None, f"missing {name}"

    monkeypatch.setattr(e2e, "probe", fake_probe)
    monkeypatch.setattr("mfgr.pipeline.load_shop", lambda: SimpleNamespace(
        model_dump=lambda mode="json": {"work_centers": []},
    ))
    monkeypatch.setattr(e2e.M, "reference_minutes", lambda _t: {"per_part_min": 0.0, "quantity": 1})
    monkeypatch.setattr(e2e.M, "routing_rows", lambda *_a: [])
    monkeypatch.setattr(e2e.M, "score_routing", lambda *_a: {"sequence_match": True, "missing_questions": [], "escapes": []})

    run_dir = tmp_path / "run"
    pdir = run_dir / "parts" / truth["part_id"]
    pdir.mkdir(parents=True)
    (pdir / "routing.json").write_text(json.dumps({"operations": [], "questions": []}), encoding="utf-8")

    res = e2e.run_part(truth, str(tmp_path / "synth"), str(run_dir), {"backend": "none"})
    assert [probe_calls.count(s) for s in ("geometry", "routing", "inspection", "drawing")] == [1, 1, 1, 1]
    assert res["metrics"]["time"]["rel_error"] == 0.0


def test_fit_history_atomic_and_cleaned_up_on_pool_failure(tmp_path, monkeypatch):
    """REM-OT-2477, 2478, 2481: atomic calibrator pickle; ExitStack exits server + unlinks calibrator on crash."""
    cal_file = tmp_path / "run" / "calibrator.pkl"
    exited: list[bool] = []

    class _FakeSrvCM:
        def __enter__(self):
            return SimpleNamespace(url="http://127.0.0.1:9999", key="crbn_k", company="co_test",
                                   state=SimpleNamespace(counts=lambda *a: {}, problems=lambda *a: []))

        def __exit__(self, *exc):
            exited.append(True)

    synth_dir = tmp_path / "synth"
    generate_one(0, 8, synth_dir)

    def fake_fit(cfg, run_dir):
        Path(run_dir).mkdir(parents=True, exist_ok=True)
        cal_file.write_bytes(b"pickle-bytes")
        return str(cal_file)

    monkeypatch.setattr(e2e, "fit_history", fake_fit)
    monkeypatch.setattr(e2e, "probe", lambda name: (
        (lambda *_a, **_kw: _FakeSrvCM()) if name == "carbon_mock" else (lambda *_a: None),
        None,
    ))
    monkeypatch.setattr("mfgr.carbon.http_backend.HttpBackend.ensure_shop", lambda self, shop: (_ for _ in ()).throw(RuntimeError("shop fail")))

    with pytest.raises(RuntimeError, match="shop fail"):
        e2e.main(["--parts", str(synth_dir), "--out", str(tmp_path / "run"), "--history", "synthetic", "--workers", "1", "--no-report"])
    assert exited == [True]
    assert not cal_file.exists()


def test_readback_schema_checks_missing_characteristics(tmp_path, monkeypatch):
    """REM-OT-2484: readback missing 'characteristics'/'features' marks explicit diagnostic flag."""
    truth = generate_one(0, 9, tmp_path / "synth")
    monkeypatch.setattr(e2e, "probe", lambda name: (
        (lambda *_a, **_kw: SimpleNamespace(
            routing=SimpleNamespace(operations=[], questions=[]),
            inspection=SimpleNamespace(characteristics=[]),
            drawing=SimpleNamespace(confidence=SimpleNamespace(score=1.0, ready=True, reasons=[])),
            model_copy=lambda **kw: SimpleNamespace(),
        )) if name == "pipeline" else (lambda *_a: None, None)[0],
        None,
    ))
    monkeypatch.setattr("mfgr.pipeline.load_shop", lambda: SimpleNamespace(
        model_dump=lambda mode="json": {"work_centers": []},
    ))
    monkeypatch.setattr("testbench.review.approve", lambda d, **_kw: d)
    monkeypatch.setattr("testbench.review.flags", lambda _d: [])
    monkeypatch.setattr("testbench.review.line_count", lambda _d: 0)

    class _FakeBe:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def read_back(self, _item_id):
            return {"operations": []}

    monkeypatch.setattr(e2e, "_backend", lambda _cfg, **_kw: _FakeBe())
    monkeypatch.setattr(
        "mfgr.carbon.queue.release_via_queue",
        lambda *_a, **_kw: SimpleNamespace(
            ok=True, error=None, calls=1, readback_diff=[], carbon_item_id="it_1",
            carbon_make_method_id="mm_1", carbon_inspection_plan_id="doc_1", carbon_operation_ids=[],
        ),
    )
    res = e2e.run_part(truth, str(tmp_path / "synth"), str(tmp_path / "run"), {"backend": "mock"})
    assert res["release"]["readback_chars_missing"] is True

