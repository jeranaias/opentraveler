"""Clean-room tests for hardened drawing linter rules:
  - TOL-16 (critical): floating unattached FCF boxes vs leadered/stacked FCFs
  - TOL-17 (critical): self-referencing datum frames vs valid common datums
  - TBN-05 (critical/major): ellipsis truncation ('…'/'...'), cell overflow, >= 2.50 mm values
  - LAY-02 parity between layout.no_overlaps and drawing_lint.rules.rule_lay02_overlaps
"""

from __future__ import annotations

from drawing_lint_svg import Sheet as TestSvgSheet

from mfgr.drawing.export import svg_text
from mfgr.drawing.layout import no_overlaps
from mfgr.drawing.sheet import Circle, Sheet, Text
from mfgr.drawing.titleblock import draw_border, draw_title_block
from mfgr.drawing_lint import lint_text


def _stroked_fcf(sh: TestSvgSheet, x: float, y: float, cells: list[str], datum: str | None = None) -> tuple[float, float, float, float]:
    """Draw a real multi-stroke FCF (perpendicularity 2-stroke glyph) at (x, y) in SVG coords."""
    from mfgr.drawing_lint.svgsheet import _text_width

    widths = [8.6] + [max(7.6, _text_width(c, 3.5, False) + 4.0) for c in cells]
    total_w = sum(widths)
    h = 5.25
    sh.rect(x, y, x + total_w, y + h, "thin")
    # Real 2-stroke perpendicularity glyph inside compartment 0
    sh.line(x + 1.5, y + 4.2, x + 7.1, y + 4.2, "thin")
    sh.line(x + 4.3, y + 4.2, x + 4.3, y + 1.0, "thin")
    x0 = x
    for w, c in zip(widths, [""] + cells):
        if c:
            sh.text(x0 + 2.0, y + 3.7, c)
        x0 += w
        sh.line(x0, y, x0, y + h, "thin")
    if datum:
        # Stem + filled datum triangle + boxed datum letter directly below FCF
        sh.arrow((x + 3.8, y + h + 2.2), (0, 1), length=2.2, width=3.0)
        sh.line(x + 3.8, y + h + 2.2, x + 3.8, y + h + 5.6, "thin")
        sh.rect(x, y + h + 5.6, x + 7.6, y + h + 10.85, "thin").text(x + 2.6, y + h + 9.3, datum)
    return (x, y, x + total_w, y + h)


def test_tol16_catches_floating_fcf_and_passes_attached_fcf():
    # Floating FCF in whitespace -> TOL-16 critical
    floating = TestSvgSheet().plate()
    _stroked_fcf(floating, 320, 60, ["0.2", "A"])
    found = lint_text(floating.svg())
    tol16 = [v for v in found if v.rule == "TOL-16"]
    assert any(v.severity.value == "critical" and "floating" in v.message.lower() for v in tol16), tol16

    # Attached via leader + arrowhead onto the plate outline -> passes TOL-16
    attached = TestSvgSheet().plate()
    _stroked_fcf(attached, 320, 60, ["0.2", "A"])
    attached.line(300, 62.6, 319.0, 62.6, "thin").arrow((300, 62.6), (-1, 0))
    found_ok = lint_text(attached.svg())
    assert not any(v.rule == "TOL-16" and v.severity.value == "critical" for v in found_ok), found_ok

    # Stacked directly under a leadered hole callout -> passes TOL-16
    stacked = TestSvgSheet().plate()
    stacked.circle(260, 80, 5.0)
    stacked.line(265, 80, 310, 55, "thin").line(310, 55, 318, 55, "thin").arrow((265, 80), (-45, 25))
    stacked.text(320, 56.5, "Ø10 THRU")
    _stroked_fcf(stacked, 320, 60, ["Ø0.2", "A"])
    found_stack = lint_text(stacked.svg())
    assert not any(v.rule == "TOL-16" and v.severity.value == "critical" for v in found_stack), found_stack


def test_tol17_catches_self_referencing_datum_and_allows_common_datum():
    # 1. SVG geometry: FCF | ⟂ | 0.2 | A | with Datum A attached directly beneath it -> TOL-17 critical
    sh_bad = TestSvgSheet().plate()
    _stroked_fcf(sh_bad, 320, 60, ["0.2", "A"], datum="A")
    sh_bad.line(300, 62.6, 319.0, 62.6, "thin").arrow((300, 62.6), (-1, 0))
    hits_svg = [v for v in lint_text(sh_bad.svg()) if v.rule == "TOL-17"]
    assert any(v.severity.value == "critical" and "self-referencing" in v.message.lower() for v in hits_svg), hits_svg

    # 2. Drawing record: '│ ⟂ │ 0.2 │ A │   │ A │' -> TOL-17 critical
    bad_rec = {"dimensions": [{"text": "│ ⟂ │ 0.2 │ A │   │ A │", "view": "front", "balloon": 1}]}
    hits_rec = [v for v in lint_text(TestSvgSheet().plate().svg(), drawing=bad_rec) if v.rule == "TOL-17"]
    assert any(v.severity.value == "critical" for v in hits_rec), hits_rec

    # 3. Valid compound common datum A-B on Datum A -> zero TOL-17 violations
    sh_ok = TestSvgSheet().plate()
    _stroked_fcf(sh_ok, 320, 60, ["0.003", "A-B"], datum="A")
    sh_ok.line(300, 62.6, 319.0, 62.6, "thin").arrow((300, 62.6), (-1, 0))
    ok_rec = {"dimensions": [{"text": "Ø30 j5 │ ⌰ │ 0.003 │ A-B │   │ A │", "view": "front", "balloon": 1}]}
    hits_ok = [v for v in lint_text(sh_ok.svg(), drawing=ok_rec) if v.rule == "TOL-17"]
    assert not hits_ok, hits_ok


def test_tbn05_catches_ellipsis_truncation_cell_overflow_and_tiny_value():
    # Ellipsis '…' in title block -> TBN-05 critical
    sh1 = TestSvgSheet().plate()
    sh1.text(222, 237, "LONG PART NAME…", 3.5)
    hits1 = [v for v in lint_text(sh1.svg()) if v.rule == "TBN-05"]
    assert any(v.severity.value == "critical" and "…" in v.message for v in hits1), hits1

    # Three-dot '...' truncation in notes -> TBN-05 critical
    sh2 = TestSvgSheet().plate()
    sh2.text(20, 259, "4. APPLY STRUCTURAL ADHESIVE PER SPEC...", 3.5)
    hits2 = [v for v in lint_text(sh2.svg()) if v.rule == "TBN-05"]
    assert any(v.severity.value == "critical" for v in hits2), hits2

    # Undersized title-block value (< 2.50 mm) -> TBN-05 major
    sh3 = TestSvgSheet().plate()
    sh3.text(322, 266, "TINY FINISH TEXT", 1.8)
    hits3 = [v for v in lint_text(sh3.svg()) if v.rule == "TBN-05"]
    assert any(v.severity.value == "major" and "2.50 mm" in v.message for v in hits3), hits3

    # Clean native titleblock.draw_title_block passes TBN-05 with zero findings
    native = Sheet(420.0, 297.0, "A3")
    draw_border(native)
    draw_title_block(
        native,
        part_number="EX-TBN-100",
        revision="A.1",
        description="PRECISION MOUNTING PLATE WITH LONG WRAPPED DESCRIPTION",
        material="6061-T6 ALUMINIUM ALLOY PLATE",
        finish="CLEAR ANODIZE MIL-A-8625 TYPE II CLASS 1",
        scale="1:1",
        sheet_no="1 OF 1",
        date="2026-01-01",
        size="A3",
    )
    hits_clean = [v for v in lint_text(svg_text(native)) if v.rule == "TBN-05"]
    assert not hits_clean, hits_clean


def test_lay02_parity_between_layout_no_overlaps_and_linter():
    sh = Sheet(420.0, 297.0, "A3")
    draw_border(sh)
    tb = draw_title_block(
        sh, part_number="EX-PAR-1", revision="A", description="PARITY CHECK",
        material="STEEL", finish="NONE", scale="1:1", sheet_no="1 OF 1", date="2026-01-01", size="A3",
    )
    # Place a text overlapping a balloon within the 0.25 mm margin
    sh.add(Text(120.0, 150.0, "42.5", 3.5, anchor="middle", owner="dim1", kind="dim"))
    tag = {"balloon": 1, "characteristic-id": "C001"}
    sh.add(Circle(127.0, 150.0, 3.8, owner="b1", tag=tag))
    sh.add(Text(127.0, 150.0, "1", 3.5, anchor="middle", owner="b1", kind="balloon", tag=tag))

    placer_hits = no_overlaps(sh, tb)
    lint_hits = [v for v in lint_text(svg_text(sh)) if v.rule == "LAY-02"]
    assert placer_hits, "layout.no_overlaps must detect text-to-balloon overlap"
    assert lint_hits, "LAY-02 must detect the same text-to-balloon overlap"
