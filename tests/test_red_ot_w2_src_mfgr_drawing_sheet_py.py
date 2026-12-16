"""Regression tests for OT-W2-DRAWING-SHEET-PY.

Covers:
  - REM-OT-0947: Non-frame symbol glyphs fit inside [0, SYMBOL_ADVANCE * size] horizontally
  - REM-OT-0944: Text.rot validates rot in (0, 90)
  - REM-OT-0942: Cached _char_width speeds up text_width/wrap_text without O(L^2) rescanning
  - REM-OT-0943: segments() handles Text explicitly and raises TypeError on unknown primitive types
  - REM-OT-0945: wrap_text raises ValueError when max_w <= 0
"""

from __future__ import annotations

import pytest

from mfgr.drawing.sheet import (
    SYMBOL_ADVANCE,
    SYMBOLS,
    Text,
    _char_width,
    prim_bbox,
    segments,
    symbol_strokes,
    text_width,
    wrap_text,
)


def test_non_frame_symbol_strokes_fit_advance_box():
    size = 4.0
    for glyph, kind in SYMBOLS.items():
        if kind == "frame":
            continue
        strokes = symbol_strokes(kind, size)
        assert strokes, kind
        xs = [x for stroke in strokes for x, _ in stroke]
        assert min(xs) >= -1e-6, kind
        assert max(xs) <= SYMBOL_ADVANCE * size + 1e-6, f"{kind} exceeded SYMBOL_ADVANCE box"


def test_text_rot_validation():
    assert Text(0.0, 0.0, "OK", rot=0).rot == 0
    assert Text(0.0, 0.0, "OK", rot=90).rot == 90
    with pytest.raises(ValueError, match="Text.rot must be 0 or 90"):
        Text(0.0, 0.0, "BAD", rot=180)
    with pytest.raises(ValueError, match="Text.rot must be 0 or 90"):
        Text(0.0, 0.0, "BAD", rot=45)


def test_cached_char_width_segments_type_error_and_wrap_max_w():
    _char_width.cache_clear()
    _ = text_width("AAAAABBBBB", 3.5)
    info = _char_width.cache_info()
    assert info.hits >= 8

    t = Text(10.0, 10.0, "NOTE", 3.5)
    assert segments(t) == []
    with pytest.raises(TypeError):
        prim_bbox(object())
    with pytest.raises(TypeError):
        segments(object())

    with pytest.raises(ValueError, match="max_w must be positive"):
        wrap_text("Hello world", 3.0, 0.0)
    with pytest.raises(ValueError, match="max_w must be positive"):
        wrap_text("Hello world", 3.0, -5.0)
