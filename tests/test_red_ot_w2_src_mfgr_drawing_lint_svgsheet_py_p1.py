"""Regression tests for OT-W2-DRAWING-LINT-SVGSHEET-PY-P1.

Covers REM-OT-1057, REM-OT-1058, REM-OT-1059, REM-OT-1060, REM-OT-1061,
REM-OT-1063, REM-OT-1064, and REM-OT-1067.
"""

from __future__ import annotations

import pytest

from mfgr.drawing_lint import svgsheet as sv


def test_ray_hit_forward_only_and_mm_px_parity_and_transform_empty_args() -> None:
    """REM-OT-1057, 1059, 1060: forward-only ray_hit, px==unitless mm, empty transforms."""
    seg = sv.Seg(x1=0.0, y1=-10.0, x2=0.0, y2=10.0, cls="visible", idx=1)
    # Ray pointing away (+x) from x=5 must NOT hit seg at x=0 behind origin
    assert sv.ray_hit(5.0, 0.0, 1.0, 0.0, seg) is None
    assert sv.ray_hit(-5.0, 0.0, 1.0, 0.0, seg) == pytest.approx(5.0)

    # Unitless vs px stroke-width map identically to mm
    assert sv._mm("1.5px", 0.5) == pytest.approx(sv._mm("1.5", 0.5))

    # Empty transform arg lists must not raise IndexError
    assert len(sv._parse_transform("translate() scale() rotate() matrix()")) == 6


def test_path_points_truncation_warning_and_use_and_display_none() -> None:
    """REM-OT-1058, 1063, 1064: truncated path logs warning; <use> resolved and hidden skipped."""
    warns: list[str] = []
    pts = sv._path_points("M 0 0 L 10", warnings=warns)
    assert isinstance(pts, list)
    assert len(warns) >= 1

    # Consistent text width
    assert sv._text_width("HELLO WORLD", 3.5, False) > 0.0

    svg = """<svg xmlns="http://www.w3.org/2000/svg" width="200mm" height="100mm" viewBox="0 0 200 100">
      <defs>
        <rect id="box1" x="10" y="10" width="40" height="20" stroke="#000" stroke-width="0.5" fill="none"/>
      </defs>
      <use href="#box1" x="20" y="5"/>
      <g display="none"><line x1="0" y1="0" x2="100" y2="100" stroke="#000" stroke-width="0.5"/></g>
      <line x1="1" y1="1" x2="50" y2="1" stroke="#000" stroke-width="0.5" visibility="hidden"/>
    </svg>"""
    sm = sv.read_svg(svg)
    # 4 segments from expanded <use> rectangle; hidden elements ignored
    assert len(sm.segs) == 4


def test_is_dark_fill_strict_and_arrow_tip_on_wide_head() -> None:
    """REM-OT-1061 & 1067: none/url/currentColor not treated dark; wide arrow tip points to apex."""
    assert sv._is_dark_fill("none") is False
    assert sv._is_dark_fill("transparent") is False
    assert sv._is_dark_fill("url(#grad1)") is False
    assert sv._is_dark_fill("currentColor") is False
    assert sv._is_dark_fill("#000000") is True

    # Wide equilateral-ish arrowhead with short base-side vs symmetric legs
    wide_arrow = sv._arrow([(0.0, 0.0), (-2.0, 2.5), (-2.0, -2.5)])
    assert wide_arrow is not None
    assert wide_arrow.tip == pytest.approx((0.0, 0.0))
    assert wide_arrow.dir[0] > 0.8
