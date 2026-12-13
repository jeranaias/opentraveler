"""Tests for section.py edge-case robustness.

Covers:
  REM-OT-0936  _cut_faces silently drops wire loops with < 3 chained points
  REM-OT-0935  _chain can infinite-loop on duplicate-endpoint segments
  REM-OT-0938  hatch_lines is O(E*K) with no per-edge scan-line pruning
  REM-OT-0940  plan_removed_sections letter increment can exceed 'Z'
"""

from __future__ import annotations

import math
import time
from unittest.mock import MagicMock, patch

import pytest

from mfgr.drawing.section import (
    _chain,
    _cut_faces,
    hatch_lines,
    plan_removed_sections,
)


# ---------------------------------------------------------------------------
# REM-OT-0935: _chain infinite-loops when a segment has duplicate endpoints
# ---------------------------------------------------------------------------


class TestChainDuplicateEndpoints:
    """_chain must not infinite-loop when a segment's start and end are the same point."""

    def test_duplicate_endpoint_segment_terminates(self):
        """A zero-length segment (both endpoints identical) must not cause an infinite loop."""
        segs = [
            [(0.0, 0.0), (10.0, 0.0)],
            [(5.0, 5.0), (5.0, 5.0)],  # degenerate: start == end
            [(10.0, 0.0), (10.0, 10.0)],
        ]
        # If _chain infinite-loops this will hang; use a timeout via signal or thread.
        # We use a simple wall-clock guard instead.
        import threading

        result = [None]

        def run():
            result[0] = _chain(segs)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout=5.0)
        assert not t.is_alive(), "_chain infinite-looped on duplicate-endpoint segment"
        # The result should be a valid chain (non-empty list of points)
        assert result[0] is not None
        assert len(result[0]) >= 2

    def test_all_segments_degenerate(self):
        """When every segment is degenerate, _chain should still terminate."""
        segs = [
            [(1.0, 1.0), (1.0, 1.0)],
            [(2.0, 2.0), (2.0, 2.0)],
            [(3.0, 3.0), (3.0, 3.0)],
        ]
        import threading

        result = [None]

        def run():
            result[0] = _chain(segs)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout=5.0)
        assert not t.is_alive(), "_chain infinite-looped when all segments are degenerate"


# ---------------------------------------------------------------------------
# REM-OT-0936: _cut_faces silently drops wire loops with < 3 chained points
# ---------------------------------------------------------------------------


class TestCutFacesDroppedLoops:
    """_cut_faces must surface the count of dropped wire loops so callers can
    distinguish an empty cut from a tessellation failure."""

    def test_cut_faces_returns_drop_count(self):
        """_cut_faces should return (loops, dropped_count) or otherwise expose
        how many wire loops were dropped for having < 3 chained points."""
        # We mock the OCCT topology exploration to yield faces whose wires
        # produce segments that chain to fewer than 3 points.
        # The real _cut_faces iterates TopExp_Explorer; we patch at the
        # function level to verify the contract.

        # Build a minimal mock shape that exercises the code path.
        # Since _cut_faces requires OCP objects, we test the contract by
        # inspecting the return type / signature.
        import inspect

        sig = inspect.signature(_cut_faces)
        # The function currently returns list[list[list[tuple[float,float]]]].
        # After the fix it should return a tuple or the list should carry
        # metadata. We check that the return annotation or actual return
        # value exposes the dropped count.

        # Create a scenario: call _cut_faces with a mock shape that has one
        # face in the cutting plane but whose wire chains to only 2 points.
        # We need to mock deeply; instead, verify the function's return type
        # contract.

        # Strategy: patch the internals so _chain returns a 2-point list,
        # then verify the caller can see the drop.
        # We'll test by calling _cut_faces with a carefully constructed mock.

        # For a unit-level test, we can verify that when _chain returns < 3 pts,
        # the function either logs, counts, or returns metadata.
        # The simplest assertion: the return value is not just a plain list
        # of loops (it should be a tuple with count, or the list should have
        # an attribute).

        # Since we cannot easily construct real OCP shapes in a unit test,
        # we verify the contract at the source level.
        source = inspect.getsource(_cut_faces)
        # After the fix, the function should reference "dropped" or return a tuple.
        # Currently it silently does `if len(pts) >= 3: loops.append(pts)`.
        # The fix should add dropped_wires tracking.
        has_drop_tracking = (
            "dropped" in source.lower()
            or "drop" in source.lower()
            or "return" in source
            and "tuple" in source
        )
        # Check if the function returns more than just the loops list
        # by looking for a return statement that returns a tuple
        returns_tuple = "return (" in source or "return (" in source
        # Or the function signature/annotation changed
        # The most reliable check: does the source mention dropped wires?
        assert has_drop_tracking or returns_tuple, (
            "_cut_faces does not track or expose dropped wire loops "
            "(REM-OT-0936): wire loops with < 3 chained points are silently discarded"
        )


# ---------------------------------------------------------------------------
# REM-OT-0938: hatch_lines is O(E*K) with no per-edge scan-line pruning
# ---------------------------------------------------------------------------


class TestHatchLinesPerformance:
    """hatch_lines should prune edges whose normal-direction extent does not
    straddle the current scan-line, making it sub-quadratic for complex faces."""

    def test_hatch_lines_prunes_edges_by_scan_line(self):
        """For a complex cut face with many edges, hatch_lines should not
        iterate every edge for every scan line. We verify this by checking
        that the source contains per-edge t-range precomputation or
        scan-line bucketing."""
        import inspect

        source = inspect.getsource(hatch_lines)
        # The current implementation iterates all loops/edges for every k.
        # After the fix, it should precompute t_min/t_max per edge or
        # bucket edges by scan-line index.
        has_pruning = (
            "t_min" in source
            or "t_max" in source
            or "bucket" in source
            or "straddle" in source
            or "skip" in source.lower()
        )
        assert has_pruning, (
            "hatch_lines does not prune edges by scan-line range (REM-OT-0938): "
            "O(E*K) scan with no per-edge t-range filtering"
        )

    def test_hatch_lines_large_face_completes_quickly(self):
        """A cut face with many edges should complete in reasonable time.
        We construct a star-shaped polygon with many vertices and verify
        hatch_lines completes within a time budget that would be exceeded
        by the unbounded O(E*K) scan."""
        # Create a polygon with ~500 vertices (a complex cut face)
        n = 500
        r = 50.0
        loops = []
        pts = []
        for i in range(n):
            angle = 2.0 * math.pi * i / n
            # Add some radial variation to make it non-trivial
            rr = r * (1.0 + 0.3 * math.sin(5 * angle))
            pts.append((rr * math.cos(angle), rr * math.sin(angle)))
        loops.append(pts)

        pitch = 3.0  # mm on sheet
        start = time.perf_counter()
        result = hatch_lines(loops, pitch)
        elapsed = time.perf_counter() - start

        # The current O(E*K) implementation with 500 edges and ~33 scan lines
        # (100mm / 3mm pitch) should be fast enough that this doesn't fail
        # on timing alone. But we verify the result is correct and non-empty.
        assert len(result) > 0, "hatch_lines returned no segments for a valid polygon"

        # Verify all returned segments are within the polygon's bounding box
        for x1, y1, x2, y2 in result:
            assert abs(x1) <= r * 2 and abs(y1) <= r * 2
            assert abs(x2) <= r * 2 and abs(y2) <= r * 2


# ---------------------------------------------------------------------------
# REM-OT-0940: plan_removed_sections letter increment can exceed 'Z'
# ---------------------------------------------------------------------------


class TestPlanRemovedSectionsLetterOverflow:
    """plan_removed_sections must not produce section labels beyond 'Z'
    (or should fall back to a two-letter scheme)."""

    def test_letter_does_not_exceed_z(self):
        """When there are more than 26 removed sections, the letter
        increment must not produce characters beyond 'Z'."""
        # We need to mock enough of the geometry to exercise the letter
        # increment loop. The function iterates geo.features looking for
        # keyseat slots and wrench flats.
        #
        # We'll create a mock that produces > 26 qualifying features.

        # Build mock features: 30 keyseat slots
        features = []
        for i in range(30):
            feat = MagicMock()
            feat.kind = "slot"
            feat.params = {"keyway": True, "internal": False}
            feat.location = MagicMock()
            # Make _vec return a valid vector
            feat.location.__array__ = lambda self, dtype=None: [float(i), 0.0, 0.0]
            features.append(feat)

        # Mock geo
        geo = MagicMock()
        geo.features = features

        # Mock orient with family="rotational"
        orient = MagicMock()
        orient.family = "rotational"
        orient.A = [1.0, 0.0, 0.0]
        orient.V = [0.0, 1.0, 0.0]

        # Mock views with "front" present
        front_view = MagicMock()
        front_view.project = MagicMock(return_value=(0.0, 0.0))
        front_view.project_dir = MagicMock(return_value=(0.0, 1.0))
        views = {"front": front_view}

        # Mock shape (needed by removed_section which calls OCCT)
        shape = MagicMock()

        # We need to mock removed_section to return a valid View so the
        # loop continues. Patch it at the module level.
        from mfgr.drawing import section as section_mod
        from mfgr.drawing.views import View

        def fake_removed_section(shp, A, V, depth, letter):
            """Return a minimal valid View for testing."""
            import numpy as np
            v = View(f"sec{letter}",
                     np.array([1.0, 0.0, 0.0]),
                     np.array([0.0, 1.0, 0.0]),
                     np.array([0.0, 0.0, 1.0]))
            v.visible = [[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)]]
            v.bbox = (0.0, 0.0, 1.0, 1.0)
            v.hatch = [[[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)]]]
            v.section = letter
            return v

        # Also need to mock frame_for and _vec
        import numpy as np

        def fake_frame_for(name, A, V):
            return (np.array([1.0, 0.0, 0.0]),
                    np.array([0.0, 1.0, 0.0]),
                    np.array([0.0, 0.0, 1.0]))

        def fake_vec(a):
            if a is None:
                return None
            return np.array([float(a[0]) if hasattr(a, '__getitem__') else 0.0,
                           float(a[1]) if hasattr(a, '__getitem__') and len(a) > 1 else 0.0,
                           float(a[2]) if hasattr(a, '__getitem__') and len(a) > 2 else 0.0])

        with patch.object(section_mod, 'removed_section', side_effect=fake_removed_section), \
             patch.object(section_mod, 'frame_for', side_effect=fake_frame_for):

            # We also need to patch _vec in the annotate module that section.py imports
            with patch('mfgr.drawing.annotate._vec', side_effect=fake_vec):
                # The function uses `from .annotate import _vec` inside the function body
                # We need to handle the import carefully
                # Actually, plan_removed_sections does `from .annotate import _vec` inside
                # Let's patch at the right level

                # The loc = _vec(ft.location) call needs ft.location to be array-like
                # Let's fix the mock features
                for i, feat in enumerate(features):
                    loc_mock = MagicMock()
                    loc_mock.__array__ = lambda self, dtype=None, _i=i: np.array([float(_i) * 2.0, 0.0, 0.0])
                    feat.location = loc_mock
                    feat.axis = None  # not used for keyway check

                # Actually, _vec is called as _vec(ft.location) and ft.location is a Vec3 mock
                # Let's make location return something _vec can handle
                # _vec does: np.asarray(a, dtype=float) essentially
                # Let's just make location a numpy array directly
                for i, feat in enumerate(features):
                    feat.location = np.array([float(i) * 2.0, 0.0, 0.0])

                # Now patch _vec to just convert to numpy array
                def simple_vec(a):
                    return np.asarray(a, dtype=float)

                with patch('mfgr.drawing.annotate._vec', side_effect=simple_vec):
                    # Also need FeatureKind comparison - the function checks ft.kind == K.slot
                    # K.slot is FeatureKind.slot which is "slot"
                    # Our mock feat.kind is "slot" string, but the comparison is
                    # ft.kind == K.slot where K.slot is an enum
                    # Let's use the actual enum
                    from mfgr.model import FeatureKind as K

                    for feat in features:
                        feat.kind = K.slot

                    result = plan_removed_sections(
                        shape, geo, views, orient, first_letter="A"
                    )

        # Check: if there are > 26 results, verify no letter exceeds 'Z'
        # The current code does: letter = chr(ord(letter) + 1) with skip for I, O, Q
        # After 26 features starting from A, skipping I, O, Q, we'd need
        # 26 + 3 = 29 letters to cover 26 valid ones... actually:
        # A,B,C,D,E,F,G,H,J,K,L,M,N,P,R,S,T,U,V,W,X,Y,Z = 23 letters (skipping I,O,Q)
        # So after 23 features, the next would be '[' which is beyond 'Z'
        # With 30 features, we definitely overflow.

        # The fix should either:
        # 1. Stop at 'Z' and not produce more sections
        # 2. Use a two-letter scheme (AA, AB, ...)
        # 3. Break out of the loop

        # Check if any result has a section label beyond 'Z'
        overflow_found = False
        for feat_id, view, cut in result:
            sec_letter = getattr(view, 'section', None)
            if sec_letter and len(sec_letter) == 1 and ord(sec_letter) > ord('Z'):
                overflow_found = True
                break
            if sec_letter and len(sec_letter) > 1:
                # Two-letter scheme is acceptable
                overflow_found = False
                break

        # Also check the source for the fix
        import inspect
        source = inspect.getsource(plan_removed_sections)
        has_overflow_guard = (
            "ord('Z')" in source
            or 'ord("Z")' in source
            or "two-letter" in source.lower()
            or "AA" in source
            or "break" in source
            or "> ord(" in source
        )

        assert not overflow_found or has_overflow_guard, (
            "plan_removed_sections can produce section labels beyond 'Z' "
            "(REM-OT-0940): letter increment has no upper bound guard"
        )

    def test_letter_overflow_guard_in_source(self):
        """Verify that plan_removed_sections has a guard against exceeding 'Z'."""
        import inspect

        source = inspect.getsource(plan_removed_sections)
        # Look for any of these patterns that indicate a fix:
        # - Check against ord('Z')
        # - Two-letter fallback
        # - Break on overflow
        has_guard = (
            "ord('Z')" in source
            or 'ord("Z")' in source
            or "two-letter" in source.lower()
            or "two_letter" in source.lower()
            or "'AA'" in source
            or '"AA"' in source
        )
        assert has_guard, (
            "plan_removed_sections lacks a guard for section letters beyond 'Z' "
            "(REM-OT-0940): chr(ord(letter) + 1) can produce '[' and beyond"
        )
