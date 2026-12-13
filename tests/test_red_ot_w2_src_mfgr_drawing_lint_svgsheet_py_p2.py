"""Regression tests for OT-W2-DRAWING-LINT-SVGSHEET-PY-P2.

Covers REM-OT-1068, REM-OT-1069, REM-OT-1070, REM-OT-1071, and REM-OT-1072.
"""

from __future__ import annotations

import pytest

from mfgr.drawing_lint import svgsheet as sv


def test_merge_texts_anchor_aware_and_untagged_balloons_claim_all() -> None:
    """REM-OT-1069 & 1072: anchor-aware merge width and multi-text balloon claiming."""
    # Right-anchored texts at different positions shouldn't erroneously glue far apart
    ident = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    rec_left = {"s": "ABC", "x": 20.0, "y": 50.0, "size": 3.0, "rot": 0.0,
                "bold": False, "anchor": "end", "m": ident, "balloon": False, "idx": 1}
    rec_right = {"s": "DEF", "x": 80.0, "y": 50.0, "size": 3.0, "rot": 0.0,
                 "bold": False, "anchor": "end", "m": ident, "balloon": False, "idx": 2}
    merged = sv._merge_texts([("text", rec_left), ("text", rec_right)])
    assert len(merged) == 2

    # Two separate numeral texts inside one circle should all be claimed in untagged balloon
    c = sv.Circ(cx=50.0, cy=50.0, r=5.0, cls="thin", idx=1)
    t1 = sv.Txt(s="1", x=49.0, y=50.0, size=2.5, rot=0.0, box=(48.0, 48.5, 50.0, 51.5), idx=2)
    t2 = sv.Txt(s="2", x=51.0, y=50.0, size=2.5, rot=0.0, box=(50.0, 48.5, 52.0, 51.5), idx=3)
    sm = sv.SheetModel(width=200.0, height=100.0, segs=[], circles=[c], texts=[t1, t2], balloons=[], arrows=[])
    sv._untagged_balloons(sm)
    assert t1.in_balloon is True and t2.in_balloon is True


def test_pictorial_multi_label_and_find_views_index_delete() -> None:
    """REM-OT-1068 & 1070: _pictorial_by_label accumulates all labels; _find_views skips equality bug."""
    views = [
        sv.View(box=(10.0, 10.0, 90.0, 80.0), segs=[], circles=[], pictorial=False),
        sv.View(box=(110.0, 10.0, 190.0, 80.0), segs=[], circles=[], pictorial=False),
    ]
    lbl1 = sv.Txt(s="ISOMETRIC VIEW", x=50.0, y=85.0, size=3.0, rot=0.0, box=(40.0, 83.0, 60.0, 87.0))
    lbl2 = sv.Txt(s="SECTION A-A", x=150.0, y=85.0, size=3.0, rot=0.0, box=(140.0, 83.0, 160.0, 87.0))
    sm = sv.SheetModel(
        width=297.0, height=210.0, frame=(5.0, 5.0, 292.0, 205.0),
        segs=[], circles=[], texts=[lbl1, lbl2], balloons=[], arrows=[], views=list(views),
    )
    sv._pictorial_by_label(sm, sm.views)
    assert sm.views[0].pictorial is True

    # Two identical Seg views at distinct boxes should drop the inset view cleanly without ValueError
    seg = sv.Seg(x1=12.0, y1=12.0, x2=20.0, y2=20.0, cls="visible", idx=1)
    sm2 = sv.SheetModel(
        width=297.0,
        height=210.0,
        frame=(5.0, 5.0, 292.0, 205.0),
        segs=[seg, sv.Seg(x1=200.0, y1=12.0, x2=250.0, y2=80.0, cls="visible", idx=2)],
        circles=[],
        texts=[],
        balloons=[],
        arrows=[],
    )
    found = sv._find_views(sm2)
    assert isinstance(found, list)


def test_read_svg_security_guards_dtd_size_and_root_containment(tmp_path) -> None:
    """REM-OT-1071: read_svg rejects DTD entities, oversized SVGs, and path traversal."""
    xxe = '<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x "boom">]><svg width="10" height="10"></svg>'
    with pytest.raises(sv.SvgSecurityError):
        sv.read_svg(xxe)

    outside = tmp_path / "outside.svg"
    outside.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>', encoding="utf-8")
    root = tmp_path / "safe"
    root.mkdir()
    with pytest.raises(sv.SvgSecurityError):
        sv.read_svg(outside, upload_root=root)

    # Large byte payload over 16 MB limit raises SvgSecurityError
    oversized = "<svg>" + (" " * (sv.MAX_SVG_BYTES + 16)) + "</svg>"
    with pytest.raises(sv.SvgSecurityError):
        sv.read_svg(oversized)
