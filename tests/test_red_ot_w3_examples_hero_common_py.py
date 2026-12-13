"""Regression tests for examples/hero/_common.py (OT-W3-EXAMPLES-HERO-COMMON-PY)."""

from __future__ import annotations

import importlib.util
import json
import logging
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMMON_PATH = ROOT / "examples" / "hero" / "_common.py"


def _load_common():
    spec = importlib.util.spec_from_file_location("hero_common_mod", COMMON_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hero_common_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_tangent_hull_guards_coincident_contained_and_float_jitter():
    c = _load_common()
    with pytest.raises(ValueError, match="coincident"):
        c.tangent_hull((0.0, 0.0), 10.0, (0.0, 0.0), 5.0)
    with pytest.raises(ValueError, match="contains"):
        c.tangent_hull((0.0, 0.0), 20.0, (2.0, 0.0), 5.0)
    with pytest.raises(ValueError, match="positive"):
        c.tangent_hull((0.0, 0.0), -1.0, (10.0, 0.0), 5.0)

    # Exact tangent limit with slight floating-point overshoot must clamp cleanly
    pts = c.tangent_hull((0.0, 0.0), 10.0, (5.0 - 1e-12, 0.0), 5.0)
    assert len(pts) == 4 and all(math.isfinite(x) and math.isfinite(y) for x, y in pts)


def test_prism_rejects_zero_direction_collinear_and_nonplanar_polygons():
    c = _load_common()
    tri = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0)]
    with pytest.raises(ValueError, match="zero-length"):
        c.prism(tri, (0.0, 0.0, 0.0))

    collinear = [(0.0, 0.0, 0.0), (5.0, 0.0, 0.0), (10.0, 0.0, 0.0)]
    with pytest.raises(ValueError, match="collinear|zero area"):
        c.prism(collinear, (0.0, 0.0, 5.0))

    nonplanar = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 10.0, 0.0), (0.0, 10.0, 2.5)]
    with pytest.raises(ValueError, match="non-planar"):
        c.prism(nonplanar, (0.0, 0.0, 5.0))

    solid = c.prism(tri, (0.0, 0.0, 4.0))
    assert c.valid(solid) and solid.volume == pytest.approx(200.0, rel=1e-3)


def test_try_op_records_skipped_ops_and_save_persists_warnings(tmp_path, caplog, monkeypatch):
    from build123d import Box

    c = _load_common()
    c.clear_skipped_ops()
    box = Box(10.0, 10.0, 10.0)

    def broken(_shape):
        raise RuntimeError("OCCT refused fillet")

    with caplog.at_level(logging.WARNING):
        res = c.try_op(broken, box, "test fillet")
    assert res is box
    assert c.skipped_ops() == [{"label": "test fillet", "reason": "RuntimeError: OCCT refused fillet"}]
    assert "test fillet" in caplog.text

    step_path = c.save(box, "unit_box", tmp_path)
    assert step_path.is_file() and step_path.stat().st_size > 0
    warn_file = tmp_path / "unit_box.warnings.json"
    assert warn_file.is_file()
    data = json.loads(warn_file.read_text(encoding="utf-8"))
    assert data["part"] == "unit_box"
    assert data["skipped_ops"][0]["label"] == "test fillet"

    monkeypatch.setenv("MFGR_HERO_STRICT", "1")
    with pytest.raises(RuntimeError, match="test fillet"):
        c.try_op(broken, box, "test fillet")
    c.clear_skipped_ops()


def test_save_rejects_traversal_and_unsafe_names(tmp_path):
    from build123d import Box

    c = _load_common()
    c.clear_skipped_ops()
    box = Box(5.0, 5.0, 5.0)
    for bad in ("", ".", "..", "../escape", "sub/file", "sub\\file", "bad\x00name", "a..b"):
        with pytest.raises(ValueError):
            c.save(box, bad, tmp_path)


def test_inset_polygon_handles_zero_edges_parallel_edges_and_inversion():
    c = _load_common()
    # Square with duplicate vertex and collinear midpoint along bottom edge
    poly = [(0.0, 0.0), (0.0, 0.0), (5.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    inset = c.inset_polygon(poly, 1.0)
    assert len(inset) == 5
    # All inset points lie strictly inside [1..9] x [1..9]
    assert all(0.99 <= x <= 9.01 and 0.99 <= y <= 9.01 for x, y in inset)

    # Opposite (CW) winding gives same inset square
    cw_square = [(0.0, 0.0), (0.0, 10.0), (10.0, 10.0), (10.0, 0.0)]
    inset_cw = c.inset_polygon(cw_square, 1.0)
    assert sorted((round(x, 4), round(y, 4)) for x, y in inset_cw) == [
        (1.0, 1.0), (1.0, 9.0), (9.0, 1.0), (9.0, 9.0)
    ]

    # Over-insetting collapses / flips polygon
    with pytest.raises(ValueError, match="collapses|inverts|inversion"):
        c.inset_polygon(cw_square, 6.0)

    # Degenerate polygon rejected
    with pytest.raises(ValueError, match="zero area|fewer than 3"):
        c.inset_polygon([(0.0, 0.0), (5.0, 0.0), (10.0, 0.0)], 1.0)
