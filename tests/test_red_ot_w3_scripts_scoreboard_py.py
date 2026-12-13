"""Regression tests for scripts/scoreboard.py (OT-W3-SCRIPTS-SCOREBOARD-PY)."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "scripts" / "scoreboard.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("scripts_scoreboard", MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["scripts_scoreboard"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_collect_and_golden_reject_path_traversal(tmp_path):
    sb = _load_mod()
    art = tmp_path / "art"
    art.mkdir()
    (art / "summary.json").write_text(json.dumps({"../escape": {"counts": {"critical": 0, "major": 0, "minor": 0}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="unsafe"):
        sb.collect(art)


def test_aggregate_hard_fails_corrupt_status_escapes_md_and_handles_nondict(tmp_path):
    sb = _load_mod()
    art = tmp_path / "art"
    part_dir = art / "pump_hub"
    part_dir.mkdir(parents=True)
    (part_dir / "lint.json").write_text(json.dumps({"findings": []}), encoding="utf-8")
    (part_dir / "audit.md").write_text("row </details> <script>alert(1)</script> ```\n", encoding="utf-8")
    (art / "summary.json").write_text(
        json.dumps({
            "pump_hub": {
                "part": "OT|1007<br>",
                "counts": {"critical": 0, "major": 0, "minor": 1},
                "audit_flagged": 0,
                "pixdiff": "not-a-dict",
                "seconds": "not-a-dict",
            }
        }),
        encoding="utf-8",
    )

    corrupt_status = tmp_path / "status.json"
    corrupt_status.write_text("{corrupt", encoding="utf-8")
    board = tmp_path / "board.json"
    board.write_text(json.dumps({"sheets": {}}), encoding="utf-8")
    assert sb.aggregate(art, board, corrupt_status, None) == 2

    # Valid status passes and escapes artifact strings + fences audit.md
    valid_status = tmp_path / "status_ok.json"
    valid_status.write_text(json.dumps({"passed": [{"sheet": "pump_hub"}]}), encoding="utf-8")
    assert sb.aggregate(art, board, valid_status, None) == 0
    md = (art / "aggregate.md").read_text(encoding="utf-8")
    assert "OT\\|1007&lt;br&gt;" in md
    assert "&lt;/details&gt;" in md
    assert "````" in md


def test_publish_validation_cleanup_svg_selection_and_external_status(tmp_path, monkeypatch):
    sb = _load_mod()

    # Temp dir created inside try is cleaned up when gh fails
    created: list[Path] = []
    import tempfile

    real_mkdtemp = tempfile.mkdtemp

    def _spy_mkdtemp(**kw):
        p = Path(real_mkdtemp(**kw))
        created.append(p)
        return str(p)

    monkeypatch.setattr(tempfile, "mkdtemp", _spy_mkdtemp)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "gh")))
    with pytest.raises(subprocess.CalledProcessError):
        sb.publish("pump_hub", "123", 1, "r1", None, tmp_path / "status.json")
    assert created and not created[0].exists()

    # Ambiguous multiple SVGs rejected
    from_dir = tmp_path / "dl"
    pdir = from_dir / "pump_hub"
    pdir.mkdir(parents=True)
    (pdir / "lint.json").write_text(json.dumps({"counts": {"critical": 0, "major": 0, "minor": 0}}), encoding="utf-8")
    (pdir / "sheet.png").write_bytes(b"png")
    (pdir / "golden.json").write_text("{}", encoding="utf-8")
    (pdir / "A_1.svg").write_text("<svg/>", encoding="utf-8")
    (pdir / "B_1.svg").write_text("<svg/>", encoding="utf-8")
    assert sb.publish("pump_hub", "123", 1, "r1", from_dir, tmp_path / "status.json") == 2

    # Missing part_number rejected BEFORE mutating checked samples
    (pdir / "B_1.svg").unlink()
    status_ext = tmp_path / "external_status.json"
    status_ext.write_text(json.dumps({"passed": [], "sheets": []}), encoding="utf-8")
    assert sb.publish("pump_hub", "123", 1, "r1", from_dir, status_ext) == 2

    # Zero-dimension image in pixdiff raises ValueError cleanly (works with or without Pillow installed)
    from types import SimpleNamespace

    class _FakeImg:
        size = (0, 10)

        def convert(self, _mode):
            return self

    fake_pil = SimpleNamespace(
        Image=SimpleNamespace(open=lambda _p: _FakeImg()),
        ImageChops=SimpleNamespace(),
    )
    monkeypatch.setitem(sys.modules, "PIL", fake_pil)
    monkeypatch.setitem(sys.modules, "PIL.Image", fake_pil.Image)
    monkeypatch.setitem(sys.modules, "PIL.ImageChops", fake_pil.ImageChops)
    empty_png = tmp_path / "empty.png"
    with pytest.raises(ValueError, match="empty image"):
        sb.pixdiff(empty_png, empty_png, tmp_path / "diff.png")
