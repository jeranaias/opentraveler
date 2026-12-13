"""Tests for examples/hero/render.py — adversarial reproducer.

Each test targets a specific defect in the current implementation and
asserts the *safe* behaviour that must hold after the fix.  All tests
are expected to FAIL against the unfixed code and PASS once patched.
"""

from __future__ import annotations

import os
import struct
import tempfile
import zlib
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

# ---------------------------------------------------------------------------
# Import the real module under test
# ---------------------------------------------------------------------------
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples" / "hero"))
import render as mod  # noqa: E402


# ===================================================================
# Helpers
# ===================================================================

def _valid_uint8_rgba(h: int = 4, w: int = 4) -> np.ndarray:
    """Return a well-formed RGBA uint8 array."""
    return np.zeros((h, w, 4), dtype=np.uint8)


def _make_mock_shape(face_count: int = 1, tess_ok: bool = True):
    """Build a minimal mock shape whose .faces() yields *face_count* faces.

    Each face.tessellate() returns (vertices, triangles) when *tess_ok*
    is True, or ([], []) when False.
    """
    shape = MagicMock()

    # Bounding box
    bb = MagicMock()
    bb.size.X = 10.0
    bb.size.Y = 10.0
    bb.size.Z = 10.0
    shape.bounding_box.return_value = bb

    faces = []
    for _ in range(face_count):
        face = MagicMock()
        if tess_ok:
            # Two triangles forming a simple quad
            v1 = MagicMock(X=0.0, Y=0.0, Z=0.0)
            v2 = MagicMock(X=1.0, Y=0.0, Z=0.0)
            v3 = MagicMock(X=1.0, Y=1.0, Z=0.0)
            v4 = MagicMock(X=0.0, Y=1.0, Z=0.0)
            face.tessellate.return_value = (
                [v1, v2, v3, v4],
                [(0, 1, 2), (0, 2, 3)],
            )
        else:
            face.tessellate.return_value = ([], [])
        faces.append(face)

    shape.faces.return_value = faces
    return shape


# ===================================================================
# REM-OT-2217 — write_png must validate dtype/shape/contiguity
#              and publish atomically
# ===================================================================

class TestWritePngValidation:
    """write_png must reject malformed arrays and write atomically."""

    def test_rejects_wrong_ndim(self, tmp_path):
        """A 2-D array (ndim != 3) must raise ValueError."""
        bad = np.zeros((4, 4), dtype=np.uint8)
        with pytest.raises((ValueError, TypeError)):
            mod.write_png(tmp_path / "bad.ndim.png", bad)

    def test_rejects_wrong_channels(self, tmp_path):
        """An array with shape[2] != 4 must raise ValueError."""
        bad = np.zeros((4, 4, 3), dtype=np.uint8)
        with pytest.raises((ValueError, TypeError)):
            mod.write_png(tmp_path / "bad.channels.png", bad)

    def test_rejects_wrong_dtype(self, tmp_path):
        """A float64 array must raise TypeError (or ValueError)."""
        bad = np.zeros((4, 4, 4), dtype=np.float64)
        with pytest.raises((ValueError, TypeError)):
            mod.write_png(tmp_path / "bad.dtype.png", bad)

    def test_accepts_valid_array(self, tmp_path):
        """A well-formed uint8 RGBA array must succeed."""
        good = _valid_uint8_rgba()
        out = tmp_path / "good.png"
        mod.write_png(out, good)
        assert out.exists()
        # Verify it's a valid PNG (magic bytes)
        raw = out.read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"

    def test_atomic_write_no_partial_on_disk(self, tmp_path):
        """After write_png, no temporary files should remain in the directory."""
        good = _valid_uint8_rgba()
        out = tmp_path / "atomic.png"
        mod.write_png(out, good)
        # The target must exist
        assert out.exists()
        # No stray temp files (e.g. *.tmp, *.partial) should linger
        strays = [
            p for p in tmp_path.iterdir()
            if p.name != "atomic.png" and p.suffix in (".tmp", ".partial", ".swp")
        ]
        assert strays == [], f"Temporary files left behind: {strays}"

    def test_atomic_write_uses_replace(self, tmp_path, monkeypatch):
        """write_png must use an atomic rename (os.replace or Path.replace)."""
        good = _valid_uint8_rgba()
        out = tmp_path / "atomic_check.png"

        replace_calls = []
        original_replace = os.replace

        def tracking_replace(src, dst, **kw):
            replace_calls.append((src, dst))
            return original_replace(src, dst, **kw)

        monkeypatch.setattr(os, "replace", tracking_replace)
        mod.write_png(out, good)

        assert len(replace_calls) >= 1, (
            "write_png did not call os.replace — write is not atomic"
        )
        # The destination of the last replace should be the target path
        assert Path(replace_calls[-1][1]) == out


# ===================================================================
# REM-OT-2215 — _mesh must raise on empty tessellation
# ===================================================================

class TestMeshEmptyFaces:
    """_mesh must raise ValueError when no face produces triangles."""

    def test_raises_on_all_empty_faces(self):
        """When every face returns ([], []), _mesh must raise ValueError."""
        shape = _make_mock_shape(face_count=3, tess_ok=False)
        with pytest.raises(ValueError, match="tessellat|face|mesh"):
            mod._mesh(shape, tol=0.1)

    def test_raises_on_zero_faces(self):
        """When shape has zero faces, _mesh must raise ValueError."""
        shape = _make_mock_shape(face_count=0, tess_ok=True)
        with pytest.raises(ValueError, match="tessellat|face|mesh"):
            mod._mesh(shape, tol=0.1)

    def test_succeeds_with_valid_faces(self):
        """Normal tessellation must succeed and return 4 arrays."""
        shape = _make_mock_shape(face_count=2, tess_ok=True)
        verts, norms, tris, fids = mod._mesh(shape, tol=0.1)
        assert verts.shape[0] > 0
        assert norms.shape[0] == verts.shape[0]
        assert tris.shape[0] > 0
        assert fids.shape[0] == tris.shape[0]


# ===================================================================
# REM-OT-2218 — render() must confine output paths to out_dir
# ===================================================================

class TestRenderPathConfinement:
    """render() must reject paths that escape the designated output directory."""

    def test_rejects_absolute_path_outside_out_dir(self, tmp_path):
        """A path outside out_dir must be rejected."""
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        outside = tmp_path / "evil.png"

        shape = _make_mock_shape(face_count=1, tess_ok=True)

        with pytest.raises((ValueError, OSError, PermissionError)):
            mod.render(
                shape,
                outside,
                size=(64, 48),
                ss=1,
                out_dir=out_dir,
            )

    def test_rejects_traversal_path(self, tmp_path):
        """A relative path with '..' escaping out_dir must be rejected."""
        out_dir = tmp_path / "output"
        out_dir.mkdir()

        shape = _make_mock_shape(face_count=1, tess_ok=True)

        with pytest.raises((ValueError, OSError, PermissionError)):
            mod.render(
                shape,
                Path("../escape.png"),
                size=(64, 48),
                ss=1,
                out_dir=out_dir,
            )

    def test_accepts_path_inside_out_dir(self, tmp_path):
        """A path inside out_dir must succeed."""
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        target = out_dir / "part.png"

        shape = _make_mock_shape(face_count=1, tess_ok=True)

        mod.render(
            shape,
            target,
            size=(64, 48),
            ss=1,
            out_dir=out_dir,
        )
        assert target.exists()

    def test_rejects_dark_variant_outside_out_dir(self, tmp_path):
        """dark_variant path outside out_dir must also be rejected."""
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        target = out_dir / "part.png"
        evil_dark = tmp_path / "evil_dark.png"

        shape = _make_mock_shape(face_count=1, tess_ok=True)

        with pytest.raises((ValueError, OSError, PermissionError)):
            mod.render(
                shape,
                target,
                size=(64, 48),
                ss=1,
                dark_variant=evil_dark,
                out_dir=out_dir,
            )


# ===================================================================
# REM-OT-2213 — View parallel to +Z must not produce NaN camera basis
# ===================================================================

class TestViewParallelToZ:
    """A view direction parallel to the world up axis must not crash."""

    def test_view_along_positive_z(self, tmp_path):
        """view=(0, 0, 1) is parallel to up=(0,0,1); must not produce NaN."""
        shape = _make_mock_shape(face_count=1, tess_ok=True)
        out = tmp_path / "zview.png"

        # Should either succeed (with fallback up vector) or raise a clear
        # ValueError — but must NOT crash with a NaN-related error.
        try:
            mod.render(shape, out, view=(0.0, 0.0, 1.0), size=(64, 48), ss=1)
        except ValueError:
            pass  # acceptable: explicit rejection
        else:
            # If it succeeded, the output must be a valid PNG (no NaN pixels)
            assert out.exists()
            raw = out.read_bytes()
            assert raw[:8] == b"\x89PNG\r\n\x1a\n"

    def test_view_along_negative_z(self, tmp_path):
        """view=(0, 0, -1) is anti-parallel to up; must not produce NaN."""
        shape = _make_mock_shape(face_count=1, tess_ok=True)
        out = tmp_path / "negz.png"

        try:
            mod.render(shape, out, view=(0.0, 0.0, -1.0), size=(64, 48), ss=1)
        except ValueError:
            pass
        else:
            assert out.exists()

    def test_unit_rejects_zero_vector(self):
        """_unit([0, 0, 0]) must raise ValueError, not return NaN."""
        with pytest.raises(ValueError):
            mod._unit([0.0, 0.0, 0.0])

    def test_unit_rejects_near_zero_vector(self):
        """_unit of a near-zero vector must raise ValueError."""
        with pytest.raises(ValueError):
            mod._unit([1e-15, 0.0, 0.0])


# ===================================================================
# REM-OT-2214 — Degenerate geometry (span == 0) must not produce inf/NaN
# ===================================================================

class TestDegenerateSpan:
    """A shape with zero extent in a projection axis must not crash."""

    def test_flat_shape_no_crash(self, tmp_path):
        """A shape that projects to a line (zero span in one axis) must
        either render or raise a descriptive error — not crash with NaN."""
        shape = MagicMock()
        bb = MagicMock()
        bb.size.X = 10.0
        bb.size.Y = 0.0   # zero extent
        bb.size.Z = 10.0
        shape.bounding_box.return_value = bb

        face = MagicMock()
        v1 = MagicMock(X=0.0, Y=0.0, Z=0.0)
        v2 = MagicMock(X=1.0, Y=0.0, Z=0.0)
        v3 = MagicMock(X=1.0, Y=0.0, Z=1.0)
        v4 = MagicMock(X=0.0, Y=0.0, Z=1.0)
        face.tessellate.return_value = (
            [v1, v2, v3, v4],
            [(0, 1, 2), (0, 2, 3)],
        )
        shape.faces.return_value = [face]

        out = tmp_path / "flat.png"
        try:
            mod.render(shape, out, size=(64, 48), ss=1)
        except (ValueError, OverflowError):
            pass  # acceptable: explicit rejection
        else:
            # If it rendered, the PNG must be valid
            assert out.exists()

    def test_all_vertices_coincident(self, tmp_path):
        """All vertices at the same point → zero span → must not crash."""
        shape = MagicMock()
        bb = MagicMock()
        bb.size.X = 0.0
        bb.size.Y = 0.0
        bb.size.Z = 0.0
        shape.bounding_box.return_value = bb

        face = MagicMock()
        v = MagicMock(X=1.0, Y=2.0, Z=3.0)
        face.tessellate.return_value = (
            [v, v, v],
            [(0, 1, 2)],
        )
        shape.faces.return_value = [face]

        out = tmp_path / "point.png"
        try:
            mod.render(shape, out, size=(64, 48), ss=1)
        except (ValueError, OverflowError):
            pass
        else:
            assert out.exists()


# ===================================================================
# REM-OT-2216 — Buffer dtype efficiency (float32/int32 instead of
#               float64/int64) and no repeated np.roll copies
# ===================================================================

class TestBufferEfficiency:
    """Internal buffers should use float32/int32 and avoid np.roll."""

    def test_uses_float32_buffers(self, tmp_path, monkeypatch):
        """zbuf and nbuf must be allocated as float32, not float64."""
        allocated_dtypes: list[str] = []
        original_full = np.full
        original_zeros = np.zeros

        def tracking_full(shape, fill_value, dtype=None, **kw):
            if dtype is not None:
                allocated_dtypes.append(np.dtype(dtype).name)
            return original_full(shape, fill_value, dtype=dtype, **kw)

        def tracking_zeros(shape, dtype=None, **kw):
            if dtype is not None:
                allocated_dtypes.append(np.dtype(dtype).name)
            return original_zeros(shape, dtype=dtype, **kw)

        monkeypatch.setattr(np, "full", tracking_full)
        monkeypatch.setattr(np, "zeros", tracking_zeros)

        shape = _make_mock_shape(face_count=1, tess_ok=True)
        out = tmp_path / "dtype_test.png"
        mod.render(shape, out, size=(64, 48), ss=1)

        # Check that float64 was NOT used for the main raster buffers.
        # The render function should use float32 for zbuf/nbuf.
        float64_count = sum(1 for d in allocated_dtypes if d == "float64")
        float32_count = sum(1 for d in allocated_dtypes if d == "float32")

        # At minimum, the z-buffer and normal buffer should be float32.
        # If we see zero float32 allocations and positive float64, the
        # code is still using the old dtype.
        assert float32_count > 0 or float64_count == 0, (
            f"Expected float32 buffers; got dtypes: {allocated_dtypes}"
        )

    def test_no_np_roll_in_raster_loop(self, tmp_path, monkeypatch):
        """The outline pass should not use np.roll (O(n) copy per call).

        We monkey-patch np.roll to count invocations during render().
        After the fix, edge detection should use padded slices instead.
        """
        roll_count = 0
        original_roll = np.roll

        def counting_roll(*args, **kwargs):
            nonlocal roll_count
            roll_count += 1
            return original_roll(*args, **kwargs)

        monkeypatch.setattr(np, "roll", counting_roll)

        shape = _make_mock_shape(face_count=1, tess_ok=True)
        out = tmp_path / "roll_test.png"
        mod.render(shape, out, size=(64, 48), ss=1)

        # The current code calls np.roll at least 6 times in the outline
        # pass.  After the fix, this should be 0 (replaced by padded slices).
        assert roll_count == 0, (
            f"np.roll called {roll_count} times — expected 0 after "
            "replacing with padded-slice edge detection"
        )

    def test_uses_int32_for_index_buffers(self, tmp_path, monkeypatch):
        """ibuf (face-index buffer) should use int32, not int64."""
        allocated_dtypes: list[str] = []
        original_full = np.full

        def tracking_full(shape, fill_value, dtype=None, **kw):
            if dtype is not None:
                allocated_dtypes.append(np.dtype(dtype).name)
            return original_full(shape, fill_value, dtype=dtype, **kw)

        monkeypatch.setattr(np, "full", tracking_full)

        shape = _make_mock_shape(face_count=1, tess_ok=True)
        out = tmp_path / "int_test.png"
        mod.render(shape, out, size=(64, 48), ss=1)

        int64_count = sum(1 for d in allocated_dtypes if d == "int64")
        int32_count = sum(1 for d in allocated_dtypes if d == "int32")

        # ibuf should be int32 after the fix
        assert int32_count > 0 or int64_count == 0, (
            f"Expected int32 index buffer; got dtypes: {allocated_dtypes}"
        )


# ===================================================================
# Integration smoke: the fixed render() should still produce valid PNGs
# for normal inputs
# ===================================================================

class TestRenderSmoke:
    """Basic integration: render() produces a valid PNG for a normal shape."""

    def test_normal_render_produces_png(self, tmp_path):
        shape = _make_mock_shape(face_count=2, tess_ok=True)
        out = tmp_path / "smoke.png"
        mod.render(shape, out, size=(128, 96), ss=1)
        assert out.exists()
        raw = out.read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"
        # Must contain IHDR and IEND chunks
        assert b"IHDR" in raw
        assert b"IEND" in raw

    def test_dark_variant_produces_two_pngs(self, tmp_path):
        shape = _make_mock_shape(face_count=1, tess_ok=True)
        light = tmp_path / "light.png"
        dark = tmp_path / "dark.png"
        mod.render(shape, light, size=(64, 48), ss=1, dark_variant=dark)
        assert light.exists()
        assert dark.exists()
        for p in (light, dark):
            raw = p.read_bytes()
            assert raw[:8] == b"\x89PNG\r\n\x1a\n"
