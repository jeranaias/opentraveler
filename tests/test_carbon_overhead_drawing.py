"""Overhead mapping and the drawing-review gate on documents (pure helpers, no Carbon)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mfgr.carbon import mapping as m  # noqa: E402
from mfgr.model import Confidence  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop  # noqa: E402


def _wc(physics=None):
    wc = shop().work_centers[1]
    return wc.model_copy(update={"physics": physics})


def test_overhead_unmapped_is_said_plainly():
    w = m.overhead_warning(_wc(), 0)
    assert w and "overhead unmapped" in w and "no overhead" in w
    assert m.overhead_warning(_wc(), None) and m.shop_overhead(_wc()) is None
    assert m.overhead_warning(_wc(), 31.0) is None  # Carbon's admin set one; nothing of ours to compare


def test_overhead_from_shop_config():
    wc = _wc({"overhead_rate_per_hr": 28.5})
    assert m.shop_overhead(wc) == 28.5
    assert m.overhead_warning(wc, 28.5) is None
    w = m.overhead_warning(wc, 0)
    assert "0.0 in Carbon, 28.5 in our shop config; Carbon kept" in w


def test_drawing_not_ready_is_not_reviewed(tmp_path):
    d = draft("TP-7001")
    d = d.model_copy(update={"drawing": d.drawing.model_copy(update={
        "confidence": Confidence(score=0.2, ready=False, reasons=["views overlap"])})})
    ok, why = m.drawing_review(d)
    assert not ok and "views overlap" in why
    assert m.drawing_flags(d)[0].startswith(m.DRAWING_FLAG)


def test_missing_sheet_is_not_a_pass_and_only_step_is_attached(tmp_path):
    (tmp_path / "d.pdf").write_bytes(b"%PDF")
    (tmp_path / "p.step").write_bytes(b"ISO-10303-21;")
    d = draft("TP-7002")
    d = d.model_copy(update={"drawing": d.drawing.model_copy(update={"pdf_path": str(tmp_path / "d.pdf"),
                                                                     "svg_path": str(tmp_path / "none.svg")}),
                             "part": d.part.model_copy(update={"step_path": str(tmp_path / "p.step")})})
    ok, why = m.drawing_review(d)
    assert not ok and "no drawing SVG" in why
    assert list(m.document_names(d)) == ["TP-7002_revA_model.step"]
    assert sorted(m.document_names(d, drawing_ok=True)) == ["TP-7002_revA_drawing.pdf", "TP-7002_revA_model.step"]


def test_unreadable_sheet_fails_review(tmp_path):
    svg = tmp_path / "s.svg"
    svg.write_text("not an svg")
    d = draft("TP-7003")
    d = d.model_copy(update={"drawing": d.drawing.model_copy(update={"svg_path": str(svg)})})
    ok, why = m.drawing_review(d)
    assert not ok and "drawing checker" in why
