"""Regression tests for testbench/report/render.py (REM-OT-2533..2537)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.report import render  # noqa: E402


class _FakeFaceFail:
    def tessellate(self, tol, ang):
        raise RuntimeError("broken b-rep face")


class _FakeShape:
    def bounding_box(self):
        return SimpleNamespace(min=SimpleNamespace(X=0, Y=0, Z=0), max=SimpleNamespace(X=10, Y=10, Z=10))

    def faces(self):
        return [_FakeFaceFail()]


def test_tessellate_rejects_non_positive_tol_and_surfaces_face_warnings():
    """REM-OT-2537, 2534, 2533: zero/negative tol fails; skipped faces tracked; empty mesh has 2D shape."""
    with pytest.raises(ValueError, match="positive and finite"):
        render.tessellate(_FakeShape(), tol=0.0)
    with pytest.raises(ValueError, match="positive and finite"):
        render.tessellate(_FakeShape(), tol=-1.0)

    (V, T, F), warns = render.tessellate_with_warnings(_FakeShape())
    assert len(warns) == 1 and "broken b-rep face" in warns[0][1]
    assert V.shape == (0, 3) and T.shape == (0, 3) and F.shape == (0,)
    assert render.LAST_TESSELLATE_WARNINGS == warns


def test_rasterize_empty_mesh_and_vectorized_triangle_and_write_png_validation(tmp_path):
    """REM-OT-2533, 2536, 2535: empty rasterize returns zero RGBA; bad img dtype/channels fail write_png."""
    empty_img = render.rasterize(np.empty((0, 3)), np.empty((0, 3), int), np.empty((0,), int), 40, 30)
    assert empty_img.shape == (30, 40, 4) and empty_img.dtype == np.uint8 and empty_img.sum() == 0

    V = np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0], [0.0, 10.0, 0.0]], dtype=float)
    T = np.array([[0, 1, 2]], dtype=int)
    F = np.array([0], dtype=int)
    img = render.rasterize(V, T, F, 60, 40, ss=1)
    assert img.shape == (40, 60, 4) and (img[..., 3] > 0).any()

    with pytest.raises(ValueError, match="RGBA"):
        render.write_png(str(tmp_path / "bad_dtype.png"), img.astype(np.float32))
    with pytest.raises(ValueError, match="RGBA"):
        render.write_png(str(tmp_path / "bad_chan.png"), img[..., :3])

    ok_png = tmp_path / "ok.png"
    render.write_png(str(ok_png), img)
    assert ok_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
