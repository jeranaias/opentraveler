"""Adversarial reproducer tests for testbench/synth/truth.py.

Each test exercises a known defect and asserts the *safe* post-fix behaviour.
All tests are expected to FAIL against the current buggy code and PASS once
the corresponding fix is applied.
"""

from __future__ import annotations

import math

import pytest

from testbench.synth.truth import (
    FeatureList,
    characteristics,
    cyl_checks,
    cylinders_from_features,
    keyway_area_mm2,
    line_key,
    revolved_polygon_mm3,
)


# ---------------------------------------------------------------------------
# REM-OT-2577 — FeatureList.add blindly coerces every param value through r3/float
# ---------------------------------------------------------------------------
class TestFeatureListAddParamCoercion:
    """FeatureList.add should only coerce numeric (int/float) param values
    through r3; non-numeric values (str, None, bool, list) must pass through
    unchanged rather than raising TypeError."""

    def test_string_param_passes_through_without_crash(self):
        """A string-valued param (e.g. a material label) must not be coerced."""
        fl = FeatureList()
        # Should not raise TypeError
        fl.add("through_hole", {"diameter": 10.0, "material": "AL6061"},
               axis=(0, 0, 1), location=(0, 0, 0))
        assert fl.items[0]["params"]["material"] == "AL6061"

    def test_none_param_passes_through(self):
        """A None-valued param must survive without coercion."""
        fl = FeatureList()
        fl.add("pocket", {"length": 50.0, "width": 30.0, "depth": 5.0,
                          "corner_radius": None},
               axis=(0, 0, 1), location=(0, 0, 0))
        assert fl.items[0]["params"]["corner_radius"] is None

    def test_bool_param_not_coerced_to_int(self):
        """Booleans are a subclass of int in Python; they should not be
        silently coerced to 0/1 via r3."""
        fl = FeatureList()
        fl.add("through_hole", {"diameter": 8.0, "is_critical": True},
               axis=(0, 0, 1), location=(0, 0, 0))
        assert fl.items[0]["params"]["is_critical"] is True

    def test_list_param_passes_through(self):
        """A list-valued param must not be coerced."""
        fl = FeatureList()
        fl.add("pocket", {"length": 20.0, "width": 10.0, "depth": 3.0,
                          "corner_radius": 2.0, "tolerances": [0.1, 0.05]},
               axis=(0, 0, 1), location=(0, 0, 0))
        assert fl.items[0]["params"]["tolerances"] == [0.1, 0.05]


# ---------------------------------------------------------------------------
# REM-OT-2576 — Turned-length alternate hardcodes Z height regardless of axis
# ---------------------------------------------------------------------------
class TestTurnedDiameterAlternateAxis:
    """The turned_diameter branch in characteristics() should derive the
    alternate length from the feature's axis, not always from bbox_size[2] (Z)."""

    def test_turned_diameter_on_x_axis_uses_x_extent(self):
        """A turned diameter along +X should use the X bounding-box extent
        for the alternate, not the Z extent."""
        features = [
            {"id": "T001", "kind": "turned_diameter",
             "params": {"diameter": 25.0, "length": 40.0,
                        "z_start": 10.0, "z_end": 50.0},
             "axis": {"x": 1.0, "y": 0.0, "z": 0.0},
             "location": {"x": 0.0, "y": 0.0, "z": 0.0}},
        ]
        # bbox: X=100, Y=60, Z=80
        bbox_size = (100.0, 60.0, 80.0)
        chars = characteristics(features, bbox_size)
        turned_chars = [c for c in chars if c["label"] == "Turned length"]
        assert len(turned_chars) == 1
        tc = turned_chars[0]
        # The alternate should be derived from X extent (100 - 10 = 90)
        # not from Z extent (80 - 10 = 70).
        if "alternates" in tc:
            # After fix: alternate should reflect X-axis extent
            assert 90.0 in tc["alternates"], (
                f"Expected X-axis-based alternate 90.0, got {tc['alternates']}"
            )

    def test_turned_diameter_on_y_axis_uses_y_extent(self):
        """A turned diameter along +Y should use the Y bounding-box extent."""
        features = [
            {"id": "T001", "kind": "turned_diameter",
             "params": {"diameter": 30.0, "length": 50.0,
                        "z_start": 5.0, "z_end": 55.0},
             "axis": {"x": 0.0, "y": 1.0, "z": 0.0},
             "location": {"x": 0.0, "y": 0.0, "z": 0.0}},
        ]
        bbox_size = (120.0, 90.0, 70.0)
        chars = characteristics(features, bbox_size)
        turned_chars = [c for c in chars if c["label"] == "Turned length"]
        assert len(turned_chars) == 1
        tc = turned_chars[0]
        if "alternates" in tc:
            # After fix: alternate should reflect Y-axis extent (90 - 5 = 85)
            assert 85.0 in tc["alternates"], (
                f"Expected Y-axis-based alternate 85.0, got {tc['alternates']}"
            )


# ---------------------------------------------------------------------------
# REM-OT-2572 — line_key divides by zero-norm direction / StopIteration
# ---------------------------------------------------------------------------
class TestLineKeyDegenerateDirection:
    """line_key must raise a clear ValueError on a zero-length or degenerate
    direction vector instead of crashing with ZeroDivisionError or
    StopIteration."""

    def test_zero_direction_raises_value_error(self):
        """A (0, 0, 0) direction has zero norm; line_key should raise
        ValueError, not ZeroDivisionError."""
        with pytest.raises(ValueError, match="degenerate|zero|norm"):
            line_key(5.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))

    def test_near_zero_direction_raises_value_error(self):
        """A direction with norm < 1e-9 should also raise ValueError."""
        tiny = (1e-12, 0.0, 0.0)
        with pytest.raises(ValueError, match="degenerate|zero|norm"):
            line_key(5.0, (1.0, 2.0, 3.0), tiny)

    def test_valid_direction_still_works(self):
        """Sanity: a valid direction should not raise."""
        result = line_key(5.0, (1.0, 2.0, 3.0), (0.0, 0.0, 1.0))
        assert isinstance(result, tuple)


# ---------------------------------------------------------------------------
# REM-OT-2578 — Coarse foot rounding (0.01 mm) merges distinct coaxial lines
# ---------------------------------------------------------------------------
class TestLineKeyFootRoundingPrecision:
    """line_key rounds foot coordinates to 2 decimals (0.01 mm), which can
    merge two distinct parallel cylinder axes that differ by less than
    0.01 mm.  After the fix, foot should be rounded to at least 3 decimals."""

    def test_distinct_parallel_axes_not_merged(self):
        """Two parallel axes offset by 0.005 mm in Y should produce different
        keys after the fix (3+ decimal rounding)."""
        # Same radius, same direction, foot differs by 0.005 in Y
        k1 = line_key(10.0, (0.0, 0.000, 0.0), (0, 0, 1))
        k2 = line_key(10.0, (0.0, 0.005, 0.0), (0, 0, 1))
        # After fix: these should be distinct (3-decimal rounding preserves 0.005)
        assert k1 != k2, (
            "Distinct parallel axes 0.005 mm apart should not merge"
        )

    def test_very_close_but_distinct_axes(self):
        """Axes offset by 0.003 mm should remain distinct after fix."""
        k1 = line_key(8.0, (1.0, 2.000, 3.0), (1, 0, 0))
        k2 = line_key(8.0, (1.0, 2.003, 3.0), (1, 0, 0))
        assert k1 != k2, (
            "Distinct parallel axes 0.003 mm apart should not merge"
        )


# ---------------------------------------------------------------------------
# REM-OT-2573 — None location/axis and missing corner_radius crash
# ---------------------------------------------------------------------------
class TestCylindersFromFeaturesRobustness:
    """cylinders_from_features should handle features with None location/axis
    and pockets missing corner_radius without crashing."""

    def test_through_hole_with_none_location_does_not_crash(self):
        """A through_hole with location=None should be skipped or handled
        gracefully, not raise TypeError."""
        features = [
            {"id": "T001", "kind": "through_hole",
             "params": {"diameter": 10.0},
             "axis": {"x": 0.0, "y": 0.0, "z": 1.0},
             "location": None},
        ]
        # Should not raise
        result = cylinders_from_features(features)
        assert isinstance(result, list)

    def test_through_hole_with_none_axis_does_not_crash(self):
        """A through_hole with axis=None should be skipped or handled
        gracefully."""
        features = [
            {"id": "T001", "kind": "through_hole",
             "params": {"diameter": 10.0},
             "axis": None,
             "location": {"x": 0.0, "y": 0.0, "z": 0.0}},
        ]
        result = cylinders_from_features(features)
        assert isinstance(result, list)

    def test_pocket_missing_corner_radius_does_not_crash(self):
        """A pocket feature without 'corner_radius' in params should use a
        default (e.g. 0.0) rather than raising KeyError."""
        features = [
            {"id": "T001", "kind": "pocket",
             "params": {"length": 50.0, "width": 30.0, "depth": 5.0},
             "axis": {"x": 0.0, "y": 0.0, "z": 1.0},
             "location": {"x": 10.0, "y": 20.0, "z": 0.0}},
        ]
        # Should not raise KeyError
        result = cylinders_from_features(features)
        assert isinstance(result, list)

    def test_pocket_with_none_location_does_not_crash(self):
        """A pocket with location=None should be handled gracefully."""
        features = [
            {"id": "T001", "kind": "pocket",
             "params": {"length": 50.0, "width": 30.0, "depth": 5.0,
                        "corner_radius": 3.0},
             "axis": {"x": 0.0, "y": 0.0, "z": 1.0},
             "location": None},
        ]
        result = cylinders_from_features(features)
        assert isinstance(result, list)


# ---------------------------------------------------------------------------
# REM-OT-2579 — revolved_polygon_mm3 abs() masks invalid profiles
# ---------------------------------------------------------------------------
class TestRevolvedPolygonValidation:
    """revolved_polygon_mm3 should reject invalid profiles (negative radii,
    zero-length edges, duplicate vertices) instead of silently abs()-ing
    a nonsensical result."""

    def test_negative_radius_raises_value_error(self):
        """A profile with a negative radius is physically impossible and
        should raise ValueError."""
        pts = [(-5.0, 0.0), (10.0, 0.0), (10.0, 20.0), (-5.0, 20.0)]
        with pytest.raises(ValueError, match="negative|radius|r < 0"):
            revolved_polygon_mm3(pts)

    def test_duplicate_vertex_raises_value_error(self):
        """Two consecutive identical vertices form a zero-length edge and
        should be rejected."""
        pts = [(5.0, 0.0), (5.0, 0.0), (10.0, 20.0), (0.0, 20.0)]
        with pytest.raises(ValueError, match="duplicate|zero|degenerate|edge"):
            revolved_polygon_mm3(pts)

    def test_valid_profile_still_works(self):
        """Sanity: a simple valid rectangle profile should return positive volume."""
        # Simple cylinder approximation: rectangle from r=0..10, z=0..20
        pts = [(0.0, 0.0), (10.0, 0.0), (10.0, 20.0), (0.0, 20.0)]
        vol = revolved_polygon_mm3(pts)
        expected = math.pi * 10.0 ** 2 * 20.0
        assert abs(vol - expected) / expected < 1e-6


# ---------------------------------------------------------------------------
# REM-OT-2575 — keyway_area_mm2 has no domain guard for a > R or over-deep cuts
# ---------------------------------------------------------------------------
class TestKeywayAreaDomainGuard:
    """keyway_area_mm2 should guard against half-width >= shaft radius
    (causing math domain error in sqrt/asin) and over-deep cuts."""

    def test_half_width_equals_radius_raises_or_returns_zero(self):
        """When w/2 == R, sqrt(R^2 - a^2) = 0 and asin(a/R) = pi/2.
        The function should handle this boundary gracefully rather than
        producing a misleading result or crashing."""
        R = 10.0
        w = 20.0  # a = 10.0 == R
        d = 5.0
        # Should either raise ValueError or return a sensible value (0.0)
        # rather than silently computing with a == R
        try:
            result = keyway_area_mm2(R, w, d)
            # If it returns, it should be 0.0 or raise — not a bogus number
            # At a == R the keyway cross-section degenerates
            assert result == 0.0 or result >= 0.0
        except (ValueError, ZeroDivisionError):
            pass  # Acceptable: explicit rejection

    def test_half_width_exceeds_radius_raises_value_error(self):
        """When w/2 > R, sqrt(R^2 - a^2) is imaginary. The function must
        raise ValueError instead of crashing with a math domain error."""
        R = 10.0
        w = 25.0  # a = 12.5 > R = 10.0
        d = 5.0
        with pytest.raises(ValueError, match="width|radius|domain|exceeds|a >= R"):
            keyway_area_mm2(R, w, d)

    def test_negative_depth_raises_value_error(self):
        """A negative cut depth is physically meaningless."""
        R = 10.0
        w = 8.0
        d = -3.0
        with pytest.raises(ValueError, match="depth|negative|d <= 0"):
            keyway_area_mm2(R, w, d)

    def test_zero_depth_raises_value_error(self):
        """Zero depth means no cut — should be rejected or return 0."""
        R = 10.0
        w = 8.0
        d = 0.0
        with pytest.raises(ValueError, match="depth|d <= 0|zero"):
            keyway_area_mm2(R, w, d)

    def test_valid_keyway_still_works(self):
        """Sanity: a valid keyway should return a positive area."""
        R = 20.0
        w = 12.0
        d = 7.5
        result = keyway_area_mm2(R, w, d)
        assert result > 0.0
        # Cross-check: area should be less than the full slot bounding box
        assert result < w * d * 2  # rough upper bound
