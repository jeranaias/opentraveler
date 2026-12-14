"""Regression tests for scripts/review_drawings.py (OT-W3-SCRIPTS-REVIEW-DRAWINGS-PY)."""

from __future__ import annotations

import builtins
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "scripts" / "review_drawings.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scripts_review_drawings", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scripts_review_drawings"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_golden_none_fields_and_baseline_compare():
    rd = _load_mod()
    plan = SimpleNamespace(characteristics=[SimpleNamespace(id="C001", description="Dia")])
    dwg = SimpleNamespace(
        part_number="X-1",
        revision="A",
        sheet="A3",
        views=["front"],
        dimensions=[
            SimpleNamespace(characteristic_id=None, balloon=1, view=None, text=None),
            SimpleNamespace(characteristic_id="C001", balloon=2, view="front", text="10"),
        ],
    )
    g = rd.golden(plan, dwg)
    assert len(g["dimensions"]) == 2
    # Existing golden baseline comparison reports match / drift
    pump_gold = json.loads((ROOT / "tests" / "golden" / "drawing" / "pump_hub.json").read_text(encoding="utf-8"))
    assert rd._compare_golden("pump_hub", pump_gold) == {"status": "match"}
    drifted = {**pump_gold, "dimensions": []}
    assert rd._compare_golden("pump_hub", drifted)["status"] == "drift"


def test_render_closes_pdfium_and_warns_when_no_backend(tmp_path, monkeypatch, capsys):
    rd = _load_mod()
    closed = []

    class _FakeImg:
        def save(self, p):
            Path(p).write_bytes(b"png")

    class _FakeBitmap:
        def to_pil(self):
            return _FakeImg()

    class _FakePage:
        def render(self, **kw):
            return _FakeBitmap()

        def get_width(self):
            return 100.0

        def get_height(self):
            return 100.0

        def close(self):
            closed.append("page")

    # models pypdfium2 4.x (CI pins 4.30.1): close(), but no context-manager protocol
    class _FakeDoc:
        def __init__(self, _pdf):
            pass

        def close(self):
            closed.append("doc")

        def __getitem__(self, idx):
            return _FakePage()

    fake_pdfium = SimpleNamespace(PdfDocument=_FakeDoc)
    monkeypatch.setitem(sys.modules, "pypdfium2", fake_pdfium)
    assert rd.render("fake.pdf", tmp_path, 150) == "ok"
    assert "doc" in closed and "page" in closed

    # Simulate neither pypdfium2 nor fitz installed
    real_import = builtins.__import__

    def _no_pdf_import(name, *args, **kwargs):
        if name in ("pypdfium2", "fitz"):
            raise ModuleNotFoundError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "pypdfium2", raising=False)
    monkeypatch.delitem(sys.modules, "fitz", raising=False)
    monkeypatch.setattr(builtins, "__import__", _no_pdf_import)
    status = rd.render("fake.pdf", tmp_path, 150)
    assert status == "skipped:no-backend"
    assert "skipping PNG render" in capsys.readouterr().err


def test_main_preserves_lint_verdict_on_post_lint_failure_and_validates_step_cache(tmp_path, monkeypatch):
    rd = _load_mod()
    cache = tmp_path / "cache"
    cache.mkdir()
    # Stale cache entry with wrong inputs hash should be bypassed and rebuilt
    (cache / "pump_hub.step").write_text("STALE_STEP", encoding="utf-8")
    (cache / "pump_hub.step.sha256").write_text(
        json.dumps({"inputs_sha256": "deadbeef", "step_sha256": "bad"}),
        encoding="utf-8",
    )

    # Stub chain, lint, verdict, and force audit() to fail
    fake_geo = SimpleNamespace()
    fake_plan = SimpleNamespace(characteristics=[])
    fake_dwg = SimpleNamespace(
        part_number="OT-1007",
        revision="A",
        sheet="A3",
        views=["front"],
        dimensions=[],
        svg_path=str(tmp_path / "x.svg"),
        pdf_path=str(tmp_path / "x.pdf"),
        confidence=SimpleNamespace(ready=True, reasons=[]),
    )

    import mfgr.drawing_lint as dl
    import mfgr.pipeline as pl

    monkeypatch.setattr(rd, "chain", lambda part, step, out, meta: (fake_geo, fake_plan, fake_dwg))
    monkeypatch.setattr(dl, "lint", lambda *a, **k: [])
    monkeypatch.setattr(dl, "verdict", lambda f: (True, {"critical": 0, "major": 0, "minor": 0}))
    monkeypatch.setattr(pl, "part_from_meta", lambda meta, step: SimpleNamespace(part_number="OT-1007"))
    monkeypatch.setattr(rd, "audit", lambda p, d: (_ for _ in ()).throw(RuntimeError("audit boom")))
    monkeypatch.setattr(rd, "render", lambda pdf, out, dpi: "skipped:no-backend")

    out = tmp_path / "out"
    rc = rd.main(["--out", str(out), "--only", "pump_hub", "--step-cache", str(cache)])
    assert rc == 2

    summ = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    ph = summ["pump_hub"]
    # Lint verdict preserved despite audit post-lint failure
    assert ph["pass"] is True
    assert ph["counts"] == {"critical": 0, "major": 0, "minor": 0}
    assert ph["stage_errors"] == [{"stage": "audit", "error": "RuntimeError: audit boom"}]
    assert ph["render"] == "skipped:no-backend"
    assert ph["render_ok"] is False

    # Stale STEP cache was replaced atomically with valid built STEP + matching sha256 sidecar
    rebuilt_bytes = (cache / "pump_hub.step").read_bytes()
    assert rebuilt_bytes != b"STALE_STEP"
    sidecar = json.loads((cache / "pump_hub.step.sha256").read_text(encoding="utf-8"))
    assert sidecar["step_sha256"] == hashlib.sha256(rebuilt_bytes).hexdigest()
    assert sidecar["inputs_sha256"] == rd._hero_inputs_sha256("pump_hub")
