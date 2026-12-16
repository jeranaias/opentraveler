"""Regression tests for testbench/report/build.py (REM-OT-2525..2532)."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.report import build as rb  # noqa: E402
from testbench.synth import generate_one  # noqa: E402


def test_thumb_rerenders_corrupt_or_stale_png_and_build_isolates_bad_results(tmp_path, monkeypatch):
    """REM-OT-2531, 2527, 2526, 2525, 2530, 2528, 2532, 2529."""
    synth = tmp_path / "synth"
    t = generate_one(0, 12, synth)
    pid = t["part_id"]
    run_dir = tmp_path / "run"
    (run_dir / "results").mkdir(parents=True)
    # Minimal/partial truth-compatible result with non-http link and missing metrics subdicts
    (run_dir / "results" / f"{pid}.json").write_text(json.dumps({
        "part_id": pid,
        "verdict": {},
        "stages": {"geometry": {}},
        "metrics": {},
        "flags": [{"reasons": ["low conf"]}],
        "release": {"ok": True, "carbon_link": "javascript:alert(1)"},
    }), encoding="utf-8")
    (run_dir / "results" / "corrupt.json").write_text("{not-json", encoding="utf-8")
    # Valid summary missing S.config
    (run_dir / "e2e_summary.json").write_text(json.dumps({
        "n": 1, "release_ok": 0, "release_attempted": 0, "escaped_errors": 0,
        "pass": 1, "fail": 0, "incomplete": 0, "seconds": 0.1, "stages": {},
    }), encoding="utf-8")

    # Zero-byte stale thumbnail must be re-rendered
    thumbs_dir = run_dir / "gallery" / "assets" / "thumbs"
    thumbs_dir.mkdir(parents=True)
    stale_png = thumbs_dir / f"{pid}.png"
    stale_png.write_bytes(b"")
    step_p = synth / "parts" / t["step_file"]
    now = time.time()
    os.utime(step_p, (now + 5, now + 5))

    rendered = []
    monkeypatch.setattr("testbench.report.render.render_step", lambda s, p: rendered.append(p) or Path(p).write_bytes(rb._PNG_MAGIC + b"\x00" * 32))
    out_html = Path(rb.build(synth, run_dir, workers=1)).read_text(encoding="utf-8")
    assert rendered == [str(stale_png)] or len(rendered) == 1

    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', out_html, re.S)
    assert m
    data = json.loads(m.group(1).replace("<\\/", "</"))
    assert data["skipped_results"][0]["file"] == "corrupt.json"
    assert "thumb_errors" in data and isinstance(data["thumb_errors"], dict)
    assert "safeUrl(" in out_html
    assert "(S.config||{})" in out_html
    assert "const safeCls=" in out_html and "<b>${esc(val)}</b>" in out_html
