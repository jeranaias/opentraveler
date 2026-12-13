"""Regression tests for OT-W1-DRAWING-INIT-PY (REM-OT-0597)."""

from __future__ import annotations

import inspect

import mfgr.drawing as drawing_pkg


def test_draft_drawing_full_exported_and_in_all():
    assert "draft_drawing_full" in drawing_pkg.__all__
    assert "draft_drawing" in drawing_pkg.__all__
    assert hasattr(drawing_pkg, "draft_drawing_full")


def test_draft_drawing_exposes_and_forwards_explicit_kwargs(monkeypatch, tmp_path):
    sig = inspect.signature(drawing_pkg.draft_drawing)
    for param in ("metadata", "watermark", "family", "keep_end_view"):
        assert param in sig.parameters

    captured: dict = {}

    def _fake_compat(part, step_path, geo, plan, out_dir, sheet_size="A3", notes=None, options=None):
        captured["args"] = (part, step_path, geo, plan, out_dir)
        captured["sheet_size"] = sheet_size
        captured["notes"] = notes
        captured["options"] = options
        return "OK"

    monkeypatch.setattr(drawing_pkg, "_draft_drawing_compat", _fake_compat)

    res = drawing_pkg.draft_drawing(
        "PART",
        "part.step",
        "GEO",
        "PLAN",
        str(tmp_path),
        sheet_size="A2",
        notes=["N1"],
        options={"existing": 123},
        metadata={"author": "QA"},
        watermark="CHECK PRINT",
        family="machined",
        keep_end_view=True,
    )
    assert res == "OK"
    assert captured["sheet_size"] == "A2"
    assert captured["notes"] == ["N1"]
    assert captured["options"] == {
        "existing": 123,
        "metadata": {"author": "QA"},
        "watermark": "CHECK PRINT",
        "family": "machined",
        "keep_end_view": True,
    }
