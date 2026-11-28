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


def test_fully_burdened_rates_count_as_mapped():
    s = shop()
    assert not m.rates_include_overhead(s)  # a config that says nothing keeps the warning
    burdened = s.model_copy(update={"rates_include_overhead": True})
    assert m.rates_include_overhead(burdened)
    assert m.overhead_warning(_wc(), 0, burdened=True) is None
    assert m.overhead_warning(_wc(), None, burdened=True) is None
    w = m.overhead_warning(_wc(), 12.0, burdened=True)  # Carbon would add overhead twice
    assert w and "already include overhead" in w
    assert m.overhead_warning(_wc({"overhead_rate_per_hr": 20.0}), 0, burdened=True)  # explicit rate still compared


def test_release_warnings_follow_the_shop_config(tmp_path):
    """End to end over the API mock: the work centers a release creates get overheadRate 0 and
    no warning when the shop says its rates are burdened; the warning stays otherwise."""
    from mfgr.carbon.mapping import CarbonMapping
    from mfgr.carbon.queue import ReleaseQueue, release_via_queue
    from testbench.carbon_mock.app import MockConfig
    from testbench.carbon_mock.harness import fast_backend
    from testbench.carbon_mock.server import serve

    for burdened in (False, True):
        s = shop().model_copy(update={"rates_include_overhead": burdened})
        with serve(MockConfig(window_s=1.0)) as srv:
            q = ReleaseQueue(str(tmp_path / f"q{burdened}.sqlite"))
            with fast_backend(srv, mapping=CarbonMapping()) as be:
                r = release_via_queue(q, be, draft("TP-7100"), s)
        assert r.ok, (r.error, r.readback_diff)
        notes = [w for w in r.warnings if "overhead" in w]
        if burdened:
            assert notes == [], notes
        else:
            assert notes and all("overhead unmapped" in w for w in notes)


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


def test_release_without_drawing_withholds_the_sheet_and_keeps_the_signature(tmp_path, monkeypatch):
    from mfgr.model import approval_hash, approval_problems

    (tmp_path / "d.pdf").write_bytes(b"%PDF")
    (tmp_path / "p.step").write_bytes(b"ISO-10303-21;")
    d = draft("TP-7004")
    d = d.model_copy(update={"drawing": d.drawing.model_copy(update={"pdf_path": str(tmp_path / "d.pdf")}),
                             "part": d.part.model_copy(update={"step_path": str(tmp_path / "p.step")})})
    d = d.model_copy(update={"approved_by": "J. Engineer", "approved_at": "2026-11-28T12:00:00Z"})
    d = d.model_copy(update={"approval_sha256": approval_hash(d)})
    monkeypatch.setattr(m, "_REVIEWS", {})
    with m.drawing_withheld():
        ok, why = m.drawing_review(d)
        assert not ok and "release without drawing" in why
        assert list(m.document_names(d)) == ["TP-7004_revA_model.step"]
        assert m.drawing_flags(d)[0].startswith(m.DRAWING_FLAG)
        assert approval_problems(d) == []  # the signed draft is released as it is
    assert "release without drawing" not in m.drawing_review(d)[1]  # only for that release
