"""
Reproducer tests for src/mfgr/drawing/overlays.py

Covers:
  [REM-OT-0917] Grid-scan fallback O(W×H/step²) — no early-exit heuristic
  [REM-OT-0914] Column-width measurement vs render fallback inconsistency
  [REM-OT-0916] _parse_world_axis silently defaults to +X for unknown labels
  [REM-OT-0915] Build-orientation label from unvalidated free-form string
  [REM-OT-0918] Fallback iso rect uses hardcoded 80 mm offset, may exit frame
"""

import math
import time
from unittest.mock import MagicMock

import pytest

from mfgr.drawing.overlays import (
    OVERLAY_FONT_MM,
    _find_free_spot,
    _parse_world_axis,
    draw_build_orientation_triads,
    draw_ply_schedule_table,
    draw_warp_arrow,
)
from mfgr.drawing.sheet import (
    BORDER,
    DIMS,
    TEXT,
    VISIBLE,
    Line,
    Poly,
    Rect,
    Sheet,
    Text,
    rect_inflate,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeLayout:
    """Minimal stand-in for the Layout object used by overlay functions.

    ``free()`` returns True only when the candidate rect does not overlap
    any registered obstacle.  ``rects`` is the mutable list of
    ``(Rect, str)`` keepout entries.
    """

    def __init__(self, obstacles: list[Rect] | None = None):
        self.rects: list[tuple[Rect, str]] = [
            (r, "keepout") for r in (obstacles or [])
        ]

    def free(self, candidate: Rect, pad: float = 0.0) -> bool:
        cx0, cy0, cx1, cy1 = (
            candidate[0] - pad,
            candidate[1] - pad,
            candidate[2] + pad,
            candidate[3] + pad,
        )
        for obs, _ in self.rects:
            if cx0 < obs[2] and obs[0] < cx1 and cy0 < obs[3] and obs[1] < cy1:
                return False
        return True


def _make_print_spec(orientation: str = "+z", orientation_note: str = ""):
    """Return a lightweight mock with the attributes draw_build_orientation_triads reads."""
    spec = MagicMock()
    spec.orientation = orientation
    spec.orientation_note = orientation_note
    return spec


def _make_view(xdir=(1, 0, 0), ydir=(0, 1, 0), rect=(10, 10, 100, 100)):
    """Return a mock View with xdir, ydir, and sheet_rect()."""
    import numpy as np
    v = MagicMock()
    v.xdir = np.array(xdir, dtype=float)
    v.ydir = np.array(ydir, dtype=float)
    v.sheet_rect.return_value = rect
    return v


# ===================================================================
# [REM-OT-0914] Column-width measurement vs render fallback
# ===================================================================

class TestPlyScheduleColumnWidthConsistency:
    """The measurement loop must use the same fallback ('-') as the render
    loop so that column widths reflect the dash actually drawn for
    missing or falsy keys."""

    def test_missing_key_column_width_matches_dash(self):
        """A row with a missing key should be measured at the width of '-'
        (the render fallback), not '' (the current measurement fallback)."""
        sheet = Sheet(width=420, height=297)
        frame: Rect = (10.0, 10.0, 410.0, 287.0)
        tb: Rect = (250.0, 10.0, 410.0, 50.0)

        # Row with 'material' key present but 'resin' key missing entirely
        rows = [
            {"ply": "1", "material": "CFRP", "angle": "0", "thickness": "0.125"},
            # 'resin' key is absent → r.get("resin", "") returns ""
        ]

        lay = FakeLayout()
        result = draw_ply_schedule_table(sheet, lay, frame, tb, rows)

        # Collect all Text primitives belonging to the ply table
        table_texts = [p for p in sheet.prims if isinstance(p, Text)
                       and getattr(p, "owner", None) == "ply_table"]

        # The render loop uses `or '-'` so the missing 'resin' cell renders as '-'
        dash_texts = [t for t in table_texts if t.s == "-"]
        assert len(dash_texts) >= 1, (
            "Expected at least one '-' dash rendered for the missing 'resin' key"
        )

        # Now verify that the measurement loop also used '-' for width.
        # If measurement used '' (width 0), the column would be narrower than
        # needed.  We check that the 'RESIN' column header is centred within
        # a column wide enough for '-' (i.e. column width >= text_width('-') + 5).
        from mfgr.drawing.sheet import text_width
        dash_w = text_width("-", OVERLAY_FONT_MM)
        min_col_w = dash_w + 5.0  # same padding as measurement loop

        # Find the vertical divider lines to infer column widths
        dividers = sorted(
            [p for p in sheet.prims
             if isinstance(p, Line) and getattr(p, "owner", None) == "ply_table"
             and abs(p.x1 - p.x2) < 0.01],  # vertical lines
            key=lambda p: p.x1,
        )
        # There should be 4 internal dividers (between 5 columns)
        # plus the left and right borders
        assert len(dividers) >= 4, (
            f"Expected at least 4 vertical dividers, got {len(dividers)}"
        )

        # The 4th column (RESIN) is between divider[3] and divider[4]
        # (0-indexed: left border, div1, div2, div3, div4, right border)
        # Actually let's just check that the RESIN column is wide enough
        # by looking at the x-positions of the header texts
        headers = [t for t in table_texts if t.s in ("PLY", "MATERIAL / FABRIC",
                                                      "ANGLE", "RESIN", "THK (mm)")]
        resin_hdr = [t for t in headers if t.s == "RESIN"]
        assert len(resin_hdr) == 1
        # The column must be at least min_col_w wide — we verify indirectly
        # by checking that the dash text fits within the column boundaries
        # (i.e. the dash is not clipped or overlapping adjacent columns)
        # If measurement used '' the column could be too narrow.
        # We check that the RESIN column width (distance to next divider) >= min_col_w
        resin_x = resin_hdr[0].x
        # Find dividers to the right of the RESIN header
        right_divs = [d for d in dividers if d.x1 > resin_x + 1.0]
        if right_divs:
            col_right = min(d.x1 for d in right_divs)
            # Find dividers to the left
            left_divs = [d for d in dividers if d.x1 < resin_x - 1.0]
            if left_divs:
                col_left = max(d.x1 for d in left_divs)
                col_width = col_right - col_left
                assert col_width >= min_col_w, (
                    f"RESIN column width {col_width:.1f} mm is narrower than "
                    f"minimum {min_col_w:.1f} mm needed for dash '-'. "
                    f"Measurement loop likely uses '' instead of '-' fallback."
                )


# ===================================================================
# [REM-OT-0916] _parse_world_axis silently defaults to +X
# ===================================================================

class TestParseWorldAxisRejectsUnknown:
    """_parse_world_axis must return None for unrecognised labels instead of
    silently defaulting to +X, so upstream data errors are not masked."""

    def test_valid_axis_labels_return_correct_vectors(self):
        """Sanity: known axis labels still parse correctly."""
        import numpy as np
        assert _parse_world_axis("+X") is not None
        assert np.allclose(_parse_world_axis("+X"), [1, 0, 0])
        assert np.allclose(_parse_world_axis("-Z"), [0, 0, -1])
        assert np.allclose(_parse_world_axis("+Y (FUSELAGE AXIS)"), [0, 1, 0])

    def test_unrecognised_label_returns_none(self):
        """An unrecognised label like 'DIAGONAL' or '???' must return None."""
        result = _parse_world_axis("DIAGONAL")
        assert result is None, (
            f"_parse_world_axis('DIAGONAL') returned {result!r} instead of None; "
            "unrecognised labels must not silently default to +X"
        )

    def test_empty_label_returns_none(self):
        """An empty or whitespace-only label must return None."""
        assert _parse_world_axis("") is None
        assert _parse_world_axis("   ") is None

    def test_draw_warp_arrow_skips_on_unrecognised_label(self):
        """draw_warp_arrow must return None (skip the arrow) when the warp
        label is unrecognised, rather than drawing a misleading +X arrow."""
        sheet = Sheet(width=420, height=297)
        frame: Rect = (10.0, 10.0, 410.0, 287.0)
        views = {"front": _make_view(), "top": _make_view()}
        names = ["front", "top"]
        lay = FakeLayout()

        result = draw_warp_arrow(
            sheet, lay, frame, views, names,
            warp_label="TOTALLY_UNRECOGNISED_DIRECTION",
        )
        assert result is None, (
            "draw_warp_arrow should return None for unrecognised warp labels "
            "instead of silently drawing a +X arrow"
        )
        # No warp-related primitives should have been added
        warp_prims = [p for p in sheet.prims
                      if getattr(p, "owner", None) == "warp_dir"]
        assert len(warp_prims) == 0, (
            "No warp_dir primitives should be drawn for unrecognised labels"
        )


# ===================================================================
# [REM-OT-0915] Build-orientation label from unvalidated free-form string
# ===================================================================

class TestBuildOrientationLabelValidation:
    """The build-orientation label must be validated against a whitelist of
    principal axes.  Unrecognised orientation strings must not be rendered
    verbatim — they should produce a safe generic label or be skipped."""

    def test_valid_orientation_renders_axis_label(self):
        """A valid orientation like '+z' should produce a label containing '+Z'."""
        sheet = Sheet(width=420, height=297)
        frame: Rect = (10.0, 10.0, 410.0, 287.0)
        tb: Rect = (250.0, 10.0, 410.0, 50.0)
        views = {
            "top": _make_view(rect=(20, 150, 120, 250)),
            "front": _make_view(rect=(20, 40, 120, 140)),
            "iso": _make_view(rect=(200, 150, 350, 280)),
        }
        names = ["top", "front", "iso"]
        lay = FakeLayout()
        spec = _make_print_spec(orientation="+z", orientation_note="")

        draw_build_orientation_triads(
            sheet, lay, frame, tb, views, names, spec,
        )

        # Should have rendered something with a valid axis label
        build_prims = [p for p in sheet.prims
                       if getattr(p, "owner", None) == "build_dir"]
        assert len(build_prims) > 0, "Build triad should be drawn for valid orientation"

    def test_invalid_orientation_does_not_render_raw_string(self):
        """An invalid orientation string like 'sideways' must NOT appear
        verbatim in any rendered text.  The code should either skip the
        triad or render a safe generic label."""
        sheet = Sheet(width=420, height=297)
        frame: Rect = (10.0, 10.0, 410.0, 287.0)
        tb: Rect = (250.0, 10.0, 410.0, 50.0)
        views = {
            "top": _make_view(rect=(20, 150, 120, 250)),
            "front": _make_view(rect=(20, 40, 120, 140)),
            "iso": _make_view(rect=(200, 150, 350, 280)),
        }
        names = ["top", "front", "iso"]
        lay = FakeLayout()
        spec = _make_print_spec(orientation="sideways", orientation_note="")

        draw_build_orientation_triads(
            sheet, lay, frame, tb, views, names, spec,
        )

        # Collect all text rendered by the build triad
        build_texts = [p for p in sheet.prims
                       if isinstance(p, Text)
                       and getattr(p, "owner", None) == "build_dir"]

        # The raw string 'SIDEWAYS' must not appear in any rendered text
        for t in build_texts:
            assert "SIDEWAYS" not in t.s.upper(), (
                f"Invalid orientation 'sideways' was rendered verbatim as {t.s!r}. "
                "Unvalidated free-form orientation strings must be rejected or "
                "replaced with a safe generic label."
            )


# ===================================================================
# [REM-OT-0918] Fallback iso rect uses hardcoded 80 mm offset
# ===================================================================

class TestBuildTriadFallbackIsoRectClamped:
    """When 'iso' is not in views, the fallback rect must be clamped to
    the frame bounds.  On small sheets (e.g. A4) the hardcoded 80 mm
    offset can place the build triad outside the drawable area."""

    def test_fallback_iso_rect_within_frame_on_small_sheet(self):
        """On an A4 sheet (297×210 mm), the fallback iso rect must not
        extend beyond the frame boundaries."""
        sheet = Sheet(width=297, height=210, size_name="A4")
        # Tight frame with 10 mm margins
        frame: Rect = (10.0, 10.0, 287.0, 200.0)
        tb: Rect = (180.0, 10.0, 287.0, 40.0)

        # Only top and front views — no 'iso'
        views = {
            "top": _make_view(rect=(20, 100, 100, 180)),
            "front": _make_view(rect=(20, 20, 100, 90)),
        }
        names = ["top", "front"]
        lay = FakeLayout()
        spec = _make_print_spec(orientation="+z")

        draw_build_orientation_triads(
            sheet, lay, frame, tb, views, names, spec,
        )

        # Check all build_dir primitives are within the frame
        build_prims = [p for p in sheet.prims
                       if getattr(p, "owner", None) == "build_dir"]

        for p in build_prims:
            from mfgr.drawing.sheet import prim_bbox
            bbox = prim_bbox(p)
            assert bbox[0] >= frame[0] - 1.0, (
                f"Build triad primitive extends left of frame: "
                f"x0={bbox[0]:.1f} < frame[0]={frame[0]:.1f}"
            )
            assert bbox[1] >= frame[1] - 1.0, (
                f"Build triad primitive extends below frame: "
                f"y0={bbox[1]:.1f} < frame[1]={frame[1]:.1f}"
            )
            assert bbox[2] <= frame[2] + 1.0, (
                f"Build triad primitive extends right of frame: "
                f"x1={bbox[2]:.1f} > frame[2]={frame[2]:.1f}"
            )
            assert bbox[3] <= frame[3] + 1.0, (
                f"Build triad primitive extends above frame: "
                f"y1={bbox[3]:.1f} > frame[3]={frame[3]:.1f}"
            )

    def test_fallback_iso_rect_does_not_overlap_title_block(self):
        """The fallback iso rect must not overlap the title block."""
        sheet = Sheet(width=297, height=210, size_name="A4")
        frame: Rect = (10.0, 10.0, 287.0, 200.0)
        tb: Rect = (180.0, 10.0, 287.0, 40.0)

        views = {
            "top": _make_view(rect=(20, 100, 100, 180)),
            "front": _make_view(rect=(20, 20, 100, 90)),
        }
        names = ["top", "front"]
        lay = FakeLayout()
        spec = _make_print_spec(orientation="+z")

        draw_build_orientation_triads(
            sheet, lay, frame, tb, views, names, spec,
        )

        # Check that no build_dir primitive overlaps the title block
        from mfgr.drawing.sheet import rects_overlap
        build_prims = [p for p in sheet.prims
                       if getattr(p, "owner", None) == "build_dir"]

        for p in build_prims:
            from mfgr.drawing.sheet import prim_bbox
            bbox = prim_bbox(p)
            assert not rects_overlap(bbox, tb), (
                f"Build triad primitive {bbox} overlaps title block {tb}"
            )


# ===================================================================
# [REM-OT-0917] Grid-scan fallback performance
# ===================================================================

class TestFindFreeSpotPerformance:
    """The grid-scan fallback in _find_free_spot must not degrade to
    O(W×H/step²) without an early-exit heuristic.  With a large number
    of obstacles, the scan should complete in bounded time."""

    def test_scan_completes_in_bounded_time_with_many_obstacles(self):
        """With 500 obstacles densely covering a large frame, the grid scan
        should still complete within a reasonable time limit.  The current
        implementation scans every cell; a fixed implementation should use
        a spatial index or early-exit cap."""
        # Large frame: 800×600 mm (bigger than any real sheet, stress test)
        frame: Rect = (0.0, 0.0, 800.0, 600.0)
        # No preferred spots — forces grid scan fallback
        preferred: list[tuple[float, float]] = []

        # Create 500 obstacles spread across the frame, each 30×30 mm
        obstacles = []
        for i in range(500):
            ox = (i % 25) * 32.0
            oy = (i // 25) * 30.0
            obstacles.append((ox, oy, ox + 30.0, oy + 30.0))

        lay = FakeLayout(obstacles)

        # Time the scan — with step=6.0 on an 800×600 frame,
        # that's ~133 * 100 = 13,300 cells, each checking 500 obstacles
        # = 6.65 million overlap checks.  A spatial index would be O(n log n).
        start = time.monotonic()
        result = _find_free_spot(lay, frame, 20.0, 20.0, preferred, pad=1.0, step=6.0)
        elapsed = time.monotonic() - start

        # The current implementation should be slow (>0.5s for this stress case).
        # After the fix (spatial index or early-exit cap), it should be fast.
        # We set a generous 2-second limit; the fix should bring it well under.
        assert elapsed < 2.0, (
            f"_find_free_spot took {elapsed:.2f}s with 500 obstacles on an "
            f"800×600 frame. The grid-scan fallback lacks an early-exit "
            f"heuristic or spatial index and is O(W×H/step² × N_obstacles)."
        )

    def test_scan_has_early_exit_cap(self):
        """The grid scan should have a maximum number of candidate checks
        or scan depth to prevent unbounded work.  We verify by checking
        that the function accepts or respects a max_candidates or similar
        parameter, or that it completes quickly even with a very large
        obstacle set."""
        # Extremely dense obstacles on a large frame
        frame: Rect = (0.0, 0.0, 1000.0, 800.0)
        preferred: list[tuple[float, float]] = []

        # 2000 obstacles — each 20×20 mm, packed tightly
        obstacles = []
        for i in range(2000):
            ox = (i % 50) * 20.0
            oy = (i // 50) * 20.0
            obstacles.append((ox, oy, ox + 20.0, oy + 20.0))

        lay = FakeLayout(obstacles)

        start = time.monotonic()
        result = _find_free_spot(lay, frame, 15.0, 15.0, preferred, pad=1.0, step=6.0)
        elapsed = time.monotonic() - start

        # With 2000 obstacles and ~167*133 = 22,211 cells, that's 44 million
        # overlap checks.  A spatial index or early cap should bring this
        # well under 1 second.
        assert elapsed < 1.0, (
            f"_find_free_spot took {elapsed:.2f}s with 2000 obstacles. "
            f"Without an early-exit cap or spatial index, the scan is "
            f"prohibitively slow for production use."
        )
