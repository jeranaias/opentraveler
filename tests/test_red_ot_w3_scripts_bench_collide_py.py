"""Regression tests for scripts/bench_collide.py (OT-W3-SCRIPTS-BENCH-COLLIDE-PY)."""

from __future__ import annotations

import ctypes
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "scripts" / "bench_collide.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scripts_bench_collide", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scripts_bench_collide"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_mesh_registry_prunes_unused_template_aliases():
    bc = _load_mod()
    d, meshes, stats = bc.build_synthetic_assembly(n_ops=5, scale_tris=0.05)
    used_pns = {ln.child for ln in d.mbom.lines} | {pn for pn, it in d.mbom.items.items() if it.kind == "fixture"}
    assert set(meshes) == used_pns
    assert "SKIN-LO" not in meshes and "BRKT" not in meshes

    d150, meshes150, _ = bc.build_150_part_60_op_assembly(scale_tris=0.05)
    used_150 = {ln.child for ln in d150.mbom.lines} | {pn for pn, it in d150.mbom.items.items() if it.kind == "fixture"}
    assert set(meshes150) == used_150


def test_verdict_signature_includes_quantized_depth_fraction_and_handles_none():
    bc = _load_mod()
    c1 = SimpleNamespace(
        clashes=[
            SimpleNamespace(kind="interference", op=10, a="L001", b="L002", allowed=None, depth_mm=1.24, fraction=None),
            SimpleNamespace(kind="path", op=20, a="L003", b="L001", allowed="ok", depth_mm=2.56, fraction=0.344),
        ]
    )
    c2 = SimpleNamespace(
        clashes=[
            SimpleNamespace(kind="interference", op=10, a="L001", b="L002", allowed=None, depth_mm=1.84, fraction=None),
            SimpleNamespace(kind="path", op=20, a="L003", b="L001", allowed="ok", depth_mm=2.56, fraction=0.344),
        ]
    )
    s1 = bc.verdict_signature(c1)
    s2 = bc.verdict_signature(c2)
    assert s1 != s2  # depth difference (1.2 vs 1.8) is detected


def test_planted_clash_assertion_atomic_report_and_worker_cap(tmp_path, monkeypatch):
    bc = _load_mod()
    res_missing = SimpleNamespace(clashes=[])
    assert bc._assert_expected_clashes(res_missing, {"expected_path_hits": [120], "expected_interferences": []}) is False
    res_ok = SimpleNamespace(clashes=[SimpleNamespace(kind="path", op=120)])
    assert bc._assert_expected_clashes(res_ok, {"expected_path_hits": [120], "expected_interferences": []}) is True

    # Atomic report write handles nested missing dir and numpy scalars
    report_path = tmp_path / "nested" / "dir" / "report.json"
    bc._write_report(report_path, {"val": np.float64(1.25), "count": np.int64(4)})
    loaded = json.loads(report_path.read_text(encoding="utf-8"))
    assert loaded == {"val": 1.25, "count": 4}

    # _analyse uses inspect.signature and caps workers <= 6
    seen = {}

    def _fake_analyse(d, meshes, *, workers=None):
        seen["workers"] = workers
        return SimpleNamespace(clashes=[])

    monkeypatch.setattr(bc.collide, "analyse", _fake_analyse)
    bc._analyse(None, {}, 32)
    assert seen["workers"] == 6


def test_windows_set_idle_priority_sets_argtypes_and_warns_on_failure(monkeypatch, capsys):
    bc = _load_mod()

    class _ProcFn:
        argtypes = None
        restype = None

        def __call__(self):
            return 42

    class _SetPrioFn:
        argtypes = None
        restype = None

        def __call__(self, h, cls):
            return 0  # simulate failure

    class _FakeK32:
        GetCurrentProcess = _ProcFn()
        SetPriorityClass = _SetPrioFn()

    fake_k32 = _FakeK32()
    fake_wintypes = SimpleNamespace(HANDLE=object(), DWORD=object(), BOOL=object())
    monkeypatch.setattr(bc.os, "name", "nt")
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: fake_k32, raising=False)
    monkeypatch.setattr(ctypes, "wintypes", fake_wintypes, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)

    bc.set_idle_priority()
    assert fake_k32.GetCurrentProcess.restype is fake_wintypes.HANDLE
    assert fake_k32.SetPriorityClass.argtypes == [fake_wintypes.HANDLE, fake_wintypes.DWORD]
    assert "SetPriorityClass failed" in capsys.readouterr().err
