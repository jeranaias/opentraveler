"""Tests and golden snapshot for the view-scale rule (>= 40% sheet width), automatic ISO
sheet/scale selection, broken views for long slender parts, and watermark lint exclusion.

Refresh the broken-view golden after an intended change with:
    MFGR_UPDATE_GOLDEN=1 pytest tests/test_view_scale_and_broken.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from mfgr.drawing.export import read_dxf_texts, watermark_svg
from mfgr.drawing.scale import (
    MIN_VIEW_WIDTH_SHARE,
    STANDARD_SCALES,
    BrokenPartSpec,
    apply_broken_view,
    choose_sheet_and_scale,
    detect_break_spans,
    example_long_tiebar,
    write_broken_part_sheet,
)
from mfgr.drawing.views import View, ViewCircle
from mfgr.drawing_lint import Config, lint, lint_text, read_svg
from mfgr.drawing_lint.rules import largest_view_width_share
from mfgr.routing.shop import demo_shop

GOLDEN = Path(__file__).parent / "golden" / "drawing" / "broken_view_tiebar.json"
UPDATE = os.environ.get("MFGR_UPDATE_GOLDEN") == "1"


def test_auto_sheet_and_scale_enforces_40_percent_rule():
    # Small 140 x 80 plate requested on A3: drops to A4 (297 mm) at 1:1 (47.1%) or scales 2:1 on A3 (66.7%)
    c_small = choose_sheet_and_scale({"front": (140.0, 80.0)}, layout="single", requested_sheet="A3")
    assert c_small.meets_width_rule and c_small.width_share >= MIN_VIEW_WIDTH_SHARE
    assert c_small.scale in STANDARD_SCALES

    # Medium 1200 x 600 panel on A3 -> 1:5 gives 240 mm = 57.1% of A3 width
    c_med = choose_sheet_and_scale({"nest": (1200.0, 600.0)}, layout="single", requested_sheet="A3",
                                   reserve_bottom=90.0)
    assert c_med.sheet_size == "A3" and c_med.scale_text == "1:5"
    assert c_med.meets_width_rule and c_med.width_share == pytest.approx(240.0 / 420.0, abs=1e-3)

    # Large 3-view assembly (1400 x 620 x 360) requested on A3 -> upgrades automatically to A2 at 1:5 (47.1%)
    c_ga = choose_sheet_and_scale(
        {"front": (1400.0, 360.0), "top": (1400.0, 620.0), "right": (620.0, 360.0)},
        layout="three_view", requested_sheet="A3", title_block_h=100.0, band_x=52.0, band_y=48.0, view_gap=26.0,
    )
    assert c_ga.sheet_size == "A2" and c_ga.scale_text == "1:5"
    assert c_ga.meets_width_rule and c_ga.width_share >= 0.40


def test_long_slender_part_triggers_broken_view_choice():
    # 1500 x 32 mm tie bar: unbroken at 1:5 is only 6.4 mm high -> auto-selects broken view at 1:1 on A3
    c = choose_sheet_and_scale(
        {"front": (1500.0, 32.0), "right": (24.0, 32.0)},
        layout="three_view", requested_sheet="A3", allow_break=True, break_style="zigzag",
    )
    assert c.broken is not None and c.broken.spans
    assert c.broken.full_length == 1500.0
    assert c.broken.removed_length > 1000.0
    assert c.scale >= 0.5
    assert c.meets_width_rule and c.width_share >= 0.40


def test_detect_and_apply_broken_view_preserves_end_features():
    L, H = 1200.0, 30.0
    vis = [[(0.0, 0.0), (L, 0.0), (L, H), (0.0, H), (0.0, 0.0)]]
    circs = [ViewCircle(25.0, 15.0, 5.0, True), ViewCircle(1175.0, 15.0, 5.0, True)]
    v = View("front", np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0]), np.array([0.0, -1.0, 0.0]),
             visible=vis, circles=circs, bbox=(0.0, 0.0, L, H))
    spec = detect_break_spans(v, axis="x", scale=1.0, target_drawn_length=220.0, keep_margin=20.0)
    assert spec is not None and len(spec.spans) == 1
    assert spec.spans[0].start >= 40.0 and spec.spans[0].end <= 1160.0
    bv = apply_broken_view(v, spec, scale=1.0)
    # Both end circles survive and the right circle shifted inward cleanly
    assert len(bv.view.circles) == 2
    assert bv.view.circles[0].cx == pytest.approx(25.0)
    assert bv.view.circles[1].cx < 250.0
    assert bv.view.size[0] == pytest.approx(220.0, abs=2.0)
    assert bv.spec.full_length == 1200.0


def test_scurve_cylindrical_broken_part_sheet(tmp_path):
    shaft = BrokenPartSpec(
        part_number="EX-SHF-702", revision="A", description="Long drive rod",
        material="4140 ALLOY STEEL", finish="BLACK OXIDE",
        length_mm=1600.0, width_mm=28.0, height_mm=28.0, profile="round",
    )
    res, paths = write_broken_part_sheet(shaft, tmp_path, shop=demo_shop())
    assert res.choice.broken is not None and res.choice.broken.style == "scurve"
    assert res.summary["meets_width_rule"] and res.summary["width_share"] >= 0.40
    assert "1600" in res.summary["texts"] and "Ø28" in res.summary["texts"]
    assert paths["svg"].is_file() and paths["pdf"].is_file() and paths["dxf"].is_file()


def test_broken_tiebar_outputs_lint_and_golden(tmp_path):
    spec = example_long_tiebar()
    res, paths = write_broken_part_sheet(spec, tmp_path, shop=demo_shop())
    assert res.summary["broken"] is True
    assert res.summary["meets_width_rule"] is True
    assert res.summary["width_share"] >= 0.40
    assert "1500" in res.summary["texts"]

    # Round-trip PDF & DXF
    pdf_bytes = paths["pdf"].read_bytes()
    assert pdf_bytes.startswith(b"%PDF")
    dxf_texts = {t[1] for t in read_dxf_texts(str(paths["dxf"]))}
    assert "1500" in dxf_texts and "EX-TIE-701" in dxf_texts

    # Linter with 40% view-scale rule enabled (LAY-13)
    sm = read_svg(str(paths["svg"]))
    assert largest_view_width_share(sm) >= 0.40
    found = lint(str(paths["svg"]), config=Config(view_width_share_min=0.40))
    bad = {v.rule for v in found if v.severity.value in ("critical", "major")}
    assert not bad & {"LAY-13", "LAY-02", "LAY-03", "LAY-10", "CON-02", "TOL-08", "TBN-01", "TBN-02"}, found

    # Golden comparison
    got = res.summary
    text = json.dumps(got, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if UPDATE or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(text, encoding="utf-8")
        if not UPDATE:
            pytest.skip(f"wrote new golden {GOLDEN.name}")
        return
    assert json.loads(text) == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_lay13_fires_when_largest_view_under_40_percent():
    from drawing_lint_svg import Sheet as SvgSheet

    # 100 mm wide plate on 420 mm A3 sheet = 23.8% < 40%
    small_svg = SvgSheet().plate(40, 40, 140, 140).svg()
    found_on = lint_text(small_svg, config=Config(view_width_share_min=0.40))
    assert any(v.rule == "LAY-13" and v.severity.value == "major" for v in found_on)
    # Default config keeps legacy published sheets unaffected
    found_off = lint_text(small_svg)
    assert not any(v.rule == "LAY-13" for v in found_off)
    # Standard 260 mm plate on 420 mm A3 = 61.9% >= 40% -> passes LAY-13
    big_svg = SvgSheet().plate(40, 40, 300, 200).svg()
    assert not any(v.rule == "LAY-13" for v in lint_text(big_svg, config=Config(view_width_share_min=0.40)))


def test_watermark_excluded_from_lay02_and_lay03():
    from drawing_lint_svg import Sheet as SvgSheet

    clean = SvgSheet().plate().svg()
    stamped = watermark_svg(clean, 420.0, 297.0, "DRAFT")
    found_clean = {(v.rule, v.message) for v in lint_text(clean)}
    found_stamped = {(v.rule, v.message) for v in lint_text(stamped)}
    assert found_stamped == found_clean
    assert not any("DRAFT" in m for _, m in found_stamped)


def test_choose_view_width_share_constraint():
    from types import SimpleNamespace

    from mfgr.drawing.choose import choose

    def render(size, s, iso_max, iso_top):
        at = SimpleNamespace(iso_scale=None, problems=[], fits=[], fill=0.55, view_share=0.25,
                             view_width_share=0.25 if size == "A3" else 0.50)
        at.size, at.scale = size, s
        return at

    best, log = choose(["A3", "A4"], [1.0, 0.5], lambda sz, s: True, render, lambda at, sz: [], lambda at, sz: [])
    assert best is not None and best.size == "A4"
    assert any("largest view spans" in h for e in log for h in e["hard"])
