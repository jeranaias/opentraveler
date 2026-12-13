"""Adversarial reproducer tests for testbench/synth/validate.py.

Each test targets a specific defect and asserts the *correct* post-fix
behaviour, so it FAILS on the current buggy code and PASSES after repair.

Defects covered
---------------
REM-OT-2585  Empty/faceless shape yields garbage bbox corners instead of error
REM-OT-2582  ``faces`` measured but never conformance-checked in compare()
REM-OT-2580  Radius-keyed dict comprehension collapses duplicate radii
REM-OT-2583  Cylinder dicts keep float keys in checks while measured is stringified
REM-OT-2586  Broad except Exception relabels validator faults as generator failures
"""

from __future__ import annotations

import math
from collections import Counter
from unittest.mock import MagicMock, patch

import pytest

from testbench.synth.validate import compare, measure, validate_part


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_truth(
    *,
    bodies: int = 1,
    bbox_min: tuple[float, float, float] = (0.0, 0.0, 0.0),
    bbox_max: tuple[float, float, float] = (10.0, 20.0, 30.0),
    volume_mm3: float = 6000.0,
    face_count: int = 12,
    cylinders: list[dict] | None = None,
) -> dict:
    """Build a truth dict that mirrors the shape expected by compare()."""
    if cylinders is None:
        cylinders = [{"radius": 5.0, "count": 2}]
    return {
        "part_id": "TEST-001",
        "bodies": bodies,
        "bbox": {"min": list(bbox_min), "max": list(bbox_max)},
        "volume_mm3": volume_mm3,
        "face_count": face_count,
        "measure_checks": {"cylinders": cylinders},
    }


def _make_measured(
    *,
    bodies: int = 1,
    bbox_min: tuple[float, float, float] = (0.0, 0.0, 0.0),
    bbox_max: tuple[float, float, float] = (10.0, 20.0, 30.0),
    volume_mm3: float = 6000.0,
    faces: int = 12,
    cylinders: dict | None = None,
) -> dict:
    """Build a measured dict that mirrors the shape returned by measure()."""
    if cylinders is None:
        cylinders = {5.0: 2}
    return {
        "bodies": bodies,
        "bbox_min": list(bbox_min),
        "bbox_max": list(bbox_max),
        "volume_mm3": volume_mm3,
        "faces": faces,
        "cylinders": cylinders,
    }


def _find_check(checks: list[dict], name: str) -> dict | None:
    """Return the first check whose 'name' matches, or None."""
    for c in checks:
        if c["name"] == name:
            return c
    return None


# ===================================================================
# REM-OT-2585: Empty / faceless shape must raise or produce an
#              explicit error — not garbage numeric bbox corners.
# ===================================================================

class TestEmptyShapeBBox:
    """_occ_bbox / measure must detect an empty shape and raise ValueError."""

    def test_empty_shape_raises_value_error(self):
        """An empty shape (no faces, void bounding box) must cause
        ValueError('empty shape') rather than returning garbage corners."""
        # Build a mock shape that reports zero faces and a void box.
        mock_shape = MagicMock()
        mock_shape.wrapped = MagicMock()
        mock_shape.faces.return_value = []
        mock_shape.solids.return_value = []

        # Patch import_step to return our empty mock shape.
        with patch("testbench.synth.validate.import_step", return_value=mock_shape, create=True):
            # Also patch at the build123d level in case the import is local.
            with patch("build123d.import_step", return_value=mock_shape, create=True):
                # We need to also patch _occ_bbox's internals.  The simplest
                # approach: patch the whole measure function's import_step.
                pass

        # More reliable: patch at the module level where import_step is called.
        # validate_part calls measure() which calls import_step inside.
        # We'll patch measure's dependency chain.
        empty_shape = MagicMock()
        empty_shape.faces.return_value = []
        empty_shape.solids.return_value = []
        empty_shape.wrapped = MagicMock()

        with patch("testbench.synth.validate.import_step", return_value=empty_shape, create=True):
            with pytest.raises(ValueError, match="empty shape"):
                measure("dummy.step")

    def test_validate_part_reports_error_on_empty_shape(self):
        """validate_part on an empty shape must return ok=False with an
        error message, not a misleading bbox mismatch."""
        empty_shape = MagicMock()
        empty_shape.faces.return_value = []
        empty_shape.solids.return_value = []
        empty_shape.wrapped = MagicMock()

        truth = _make_truth()

        with patch("testbench.synth.validate.import_step", return_value=empty_shape, create=True):
            result = validate_part("dummy.step", truth)

        assert result["ok"] is False
        # The error should indicate an empty shape, not a bbox mismatch.
        error_msg = result.get("error", "")
        assert "empty" in error_msg.lower() or "shape" in error_msg.lower(), (
            f"Expected error about empty shape, got: {error_msg!r}"
        )


# ===================================================================
# REM-OT-2582: ``faces`` is measured but no conformance check
#              consumes it in compare().
# ===================================================================

class TestFacesConformanceCheck:
    """compare() must include a faces check when truth provides face_count."""

    def test_compare_includes_faces_check(self):
        """When truth has 'face_count', compare() must emit a 'faces' check."""
        truth = _make_truth(face_count=12)
        measured = _make_measured(faces=12)

        checks = compare(truth, measured)
        faces_check = _find_check(checks, "faces")

        assert faces_check is not None, (
            "compare() must include a 'faces' conformance check when "
            "truth['face_count'] is present"
        )
        assert faces_check["ok"] is True
        assert faces_check["expected"] == 12
        assert faces_check["measured"] == 12

    def test_faces_check_detects_mismatch(self):
        """A face-count mismatch must be flagged as ok=False."""
        truth = _make_truth(face_count=12)
        measured = _make_measured(faces=8)

        checks = compare(truth, measured)
        faces_check = _find_check(checks, "faces")

        assert faces_check is not None, (
            "compare() must include a 'faces' check even on mismatch"
        )
        assert faces_check["ok"] is False
        assert faces_check["expected"] == 12
        assert faces_check["measured"] == 8

    def test_compare_skips_faces_when_truth_lacks_key(self):
        """When truth has no 'face_count', compare() must not emit a faces
        check (backwards compatibility)."""
        truth = _make_truth()
        del truth["face_count"]
        measured = _make_measured(faces=12)

        checks = compare(truth, measured)
        faces_check = _find_check(checks, "faces")

        assert faces_check is None, (
            "compare() must not emit a 'faces' check when truth lacks face_count"
        )


# ===================================================================
# REM-OT-2580: Radius-keyed dict comprehension silently collapses
#              duplicate radii (last-wins), losing counts.
# ===================================================================

class TestCylinderRadiusAggregation:
    """compare() must aggregate cylinder counts by radius, not collapse."""

    def test_duplicate_radii_are_aggregated(self):
        """When truth lists multiple cylinder entries with the same radius,
        compare() must sum their counts, not let last-wins overwrite."""
        truth = _make_truth(cylinders=[
            {"radius": 5.0, "count": 2},
            {"radius": 5.0, "count": 3},
            {"radius": 8.0, "count": 1},
        ])
        # Measured correctly aggregated: 5.0 -> 5, 8.0 -> 1
        measured = _make_measured(cylinders={5.0: 5, 8.0: 1})

        checks = compare(truth, measured)
        cyl_check = _find_check(checks, "cylinders")

        assert cyl_check is not None, "compare() must include a 'cylinders' check"
        assert cyl_check["ok"] is True, (
            f"Cylinder check should pass when counts are properly aggregated. "
            f"expected={cyl_check['expected']}, measured={cyl_check['measured']}"
        )

    def test_duplicate_radii_mismatch_detected(self):
        """Aggregated truth counts must be compared against measured counts."""
        truth = _make_truth(cylinders=[
            {"radius": 5.0, "count": 2},
            {"radius": 5.0, "count": 3},
        ])
        # Measured only has 3 (missing the first group of 2)
        measured = _make_measured(cylinders={5.0: 3})

        checks = compare(truth, measured)
        cyl_check = _find_check(checks, "cylinders")

        assert cyl_check is not None
        assert cyl_check["ok"] is False, (
            "Cylinder check must fail when aggregated counts don't match"
        )


# ===================================================================
# REM-OT-2583: Cylinder dicts inside checks keep float keys while
#              only measured is stringified.
# ===================================================================

class TestCylinderKeyNormalization:
    """The 'cylinders' check must use consistent key types (string) for
    both expected and measured sides."""

    def test_cylinder_check_keys_are_consistent(self):
        """Both expected and measured in the cylinders check must use the
        same key type (str) so they are comparable and serializable."""
        truth = _make_truth(cylinders=[{"radius": 5.0, "count": 2}])
        measured = _make_measured(cylinders={5.0: 2})

        checks = compare(truth, measured)
        cyl_check = _find_check(checks, "cylinders")

        assert cyl_check is not None

        exp = cyl_check["expected"]
        got = cyl_check["measured"]

        # Both must be dicts with string keys for consistency.
        assert isinstance(exp, dict), "expected cylinders must be a dict"
        assert isinstance(got, dict), "measured cylinders must be a dict"

        exp_keys = set(exp.keys())
        got_keys = set(got.keys())

        # Keys must be the same type on both sides.
        assert exp_keys == got_keys, (
            f"Key mismatch: expected keys {exp_keys} vs measured keys {got_keys}"
        )

        # All keys should be strings (normalized).
        for k in exp_keys:
            assert isinstance(k, str), (
                f"Expected cylinder key to be str, got {type(k).__name__}: {k!r}"
            )
        for k in got_keys:
            assert isinstance(k, str), (
                f"Measured cylinder key to be str, got {type(k).__name__}: {k!r}"
            )

    def test_measured_cylinders_field_uses_string_keys(self):
        """The 'measured' dict returned by validate_part must have string
        keys in its cylinders sub-dict."""
        truth = _make_truth(cylinders=[{"radius": 5.0, "count": 2}])

        # We need to mock measure() to return a known measured dict.
        measured = _make_measured(cylinders={5.0: 2})

        with patch("testbench.synth.validate.measure", return_value=measured):
            result = validate_part("dummy.step", truth)

        measured_out = result.get("measured", {})
        cyl_out = measured_out.get("cylinders", {})

        for k in cyl_out:
            assert isinstance(k, str), (
                f"measured.cylinders key must be str, got {type(k).__name__}: {k!r}"
            )


# ===================================================================
# REM-OT-2586: Broad except Exception relabels validator/KeyError
#              faults as generator failures.
# ===================================================================

class TestNarrowExceptionHandling:
    """validate_part must not catch validator-internal errors (KeyError,
    TypeError, etc.) and relabel them as generator failures."""

    def test_keyerror_in_compare_propagates(self):
        """A KeyError raised inside compare() (e.g. missing truth key)
        must propagate as a KeyError, not be caught and relabeled as a
        generator failure."""
        # Truth is missing 'measure_checks' which compare() needs.
        truth = {
            "part_id": "TEST-002",
            "bodies": 1,
            "bbox": {"min": [0, 0, 0], "max": [10, 20, 30]},
            "volume_mm3": 6000.0,
            "face_count": 12,
            # Deliberately missing 'measure_checks'
        }

        measured = _make_measured()

        with patch("testbench.synth.validate.measure", return_value=measured):
            # The fix should let KeyError propagate rather than catching it.
            # Current buggy code catches it and returns {"ok": False, "error": "KeyError: ..."}
            # which mislabels a validator bug as a generator failure.
            with pytest.raises(KeyError):
                validate_part("dummy.step", truth)

    def test_type_error_in_compare_propagates(self):
        """A TypeError from validator logic (e.g. wrong types in truth)
        must propagate, not be silently caught."""
        truth = _make_truth()
        # Corrupt the truth so compare() raises TypeError internally.
        truth["volume_mm3"] = "not_a_number"

        measured = _make_measured()

        with patch("testbench.synth.validate.measure", return_value=measured):
            with pytest.raises(TypeError):
                validate_part("dummy.step", truth)

    def test_step_import_error_is_caught(self):
        """A genuine STEP import failure (IO/parse error) should still be
        caught and reported as a generator failure."""
        truth = _make_truth()

        with patch(
            "testbench.synth.validate.import_step",
            side_effect=RuntimeError("OCCT parse failure"),
            create=True,
        ):
            result = validate_part("bad_file.step", truth)

        assert result["ok"] is False
        assert "error" in result
        assert "OCCT parse failure" in result["error"] or "RuntimeError" in result["error"]
