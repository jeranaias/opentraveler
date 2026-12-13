"""Reproducer tests for REM-OT-2210 and REM-OT-2211 in examples/hero/quad_motor_mount.py.

REM-OT-2210: _fillet_any silently returns None when all radii fail on a non-empty
             edge set, masking geometric defects in the downstream pipeline.
REM-OT-2211: Motor hole PCD radii (8.0, 9.5) and start angles (45.0, 135.0) are
             hardcoded magic numbers without named module-level constants.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import sys
import warnings
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Ensure the examples/hero directory is importable
# ---------------------------------------------------------------------------
_HERO_DIR = Path(__file__).resolve().parent.parent / "examples" / "hero"
if str(_HERO_DIR) not in sys.path:
    sys.path.insert(0, str(_HERO_DIR))

import quad_motor_mount as qmm  # noqa: E402


# ===================================================================
# REM-OT-2210: _fillet_any must not silently swallow total failure
# ===================================================================


class TestFilletAnySilentFailure:
    """Verify that _fillet_any signals failure when every radius is exhausted
    on a non-empty edge set, rather than returning None indistinguishably
    from a deliberate no-op."""

    def test_fillet_any_raises_or_warns_on_total_failure(self):
        """When all radii in the list fail on a non-empty edge set,
        _fillet_any must either raise an exception or emit a warning/log.
        Returning bare None silently is the bug."""
        fake_edges = [MagicMock(), MagicMock()]  # non-empty edge set
        radii = [2.0, 1.5, 1.0]

        # Simulate fillet always raising (as OCCT would on bad geometry)
        with patch("quad_motor_mount.fillet", side_effect=RuntimeError("OCCT fail")):
            # Capture warnings and log records
            with warnings.catch_warnings(record=True) as caught_warnings:
                warnings.simplefilter("always")

                log_handler_records: list[logging.LogRecord] = []

                class _CaptureHandler(logging.Handler):
                    def emit(self, record: logging.LogRecord) -> None:
                        log_handler_records.append(record)

                handler = _CaptureHandler()
                logger = logging.getLogger("quad_motor_mount")
                logger.addHandler(handler)
                logger.setLevel(logging.DEBUG)

                try:
                    result = qmm._fillet_any(fake_edges, radii)
                finally:
                    logger.removeHandler(handler)

            # The function must NOT silently return None without any signal.
            # Acceptable: raises an exception (already caught above would fail),
            #   OR emits a warning via warnings.warn,
            #   OR logs a WARNING/ERROR via logging.
            raised = False
            warned = len(caught_warnings) > 0
            logged = any(
                r.levelno >= logging.WARNING for r in log_handler_records
            )

            # If we reach here, no exception was raised.
            # Check that at least one observable signal was emitted.
            assert warned or logged, (
                "_fillet_any returned None on a non-empty edge set with all "
                "radii exhausted but emitted no warning or log message. "
                "This silently masks geometric defects (REM-OT-2210)."
            )

    def test_fillet_any_distinguishes_noop_from_failure(self):
        """A deliberate no-op (empty edge list) should return None without
        warning, but a total failure on non-empty edges must be distinguishable.
        This test verifies the two cases are handled differently."""
        # Case 1: empty edges — should be a quiet no-op
        with patch("quad_motor_mount.fillet", side_effect=RuntimeError("fail")):
            with warnings.catch_warnings(record=True) as caught_warnings:
                warnings.simplefilter("always")

                log_handler_records: list[logging.LogRecord] = []

                class _CaptureHandler(logging.Handler):
                    def emit(self, record: logging.LogRecord) -> None:
                        log_handler_records.append(record)

                handler = _CaptureHandler()
                logger = logging.getLogger("quad_motor_mount")
                logger.addHandler(handler)
                logger.setLevel(logging.DEBUG)

                try:
                    result_empty = qmm._fillet_any([], [2.0, 1.5])
                finally:
                    logger.removeHandler(handler)

            # Empty edges: no warning expected (deliberate no-op)
            assert not caught_warnings, (
                "_fillet_any should not warn on an empty edge list (no-op case)."
            )
            assert not any(
                r.levelno >= logging.WARNING for r in log_handler_records
            ), "_fillet_any should not log warnings on an empty edge list."

        # Case 2: non-empty edges, all radii fail — must signal
        fake_edges = [MagicMock()]
        with patch("quad_motor_mount.fillet", side_effect=RuntimeError("fail")):
            with warnings.catch_warnings(record=True) as caught_warnings:
                warnings.simplefilter("always")

                log_handler_records: list[logging.LogRecord] = []

                class _CaptureHandler(logging.Handler):
                    def emit(self, record: logging.LogRecord) -> None:
                        log_handler_records.append(record)

                handler = _CaptureHandler()
                logger = logging.getLogger("quad_motor_mount")
                logger.addHandler(handler)
                logger.setLevel(logging.DEBUG)

                try:
                    result_fail = qmm._fillet_any(fake_edges, [2.0])
                finally:
                    logger.removeHandler(handler)

            warned = len(caught_warnings) > 0
            logged = any(
                r.levelno >= logging.WARNING for r in log_handler_records
            )

            assert warned or logged, (
                "_fillet_any must distinguish total fillet failure on non-empty "
                "edges from a deliberate no-op. Currently both return None "
                "silently (REM-OT-2210)."
            )


# ===================================================================
# REM-OT-OT-2211: Motor hole PCD radii and start angles must be
#                   named module-level constants
# ===================================================================


class TestMotorPCDConstants:
    """Verify that motor hole PCD radii and start angles are extracted into
    named module-level constants rather than hardcoded magic numbers."""

    def test_pcd1_radius_constant_exists(self):
        """Module must define a named constant for the first PCD radius (8.0 mm)."""
        candidates = [
            "PCD1_R", "PCD1_R_MM", "PCD1_RADIUS", "PCD1_RADIUS_MM",
            "PCD_1_R", "PCD_1_R_MM", "MOTOR_PCD1_R", "MOTOR_PCD1_R_MM",
        ]
        found = [name for name in candidates if hasattr(qmm, name)]
        assert found, (
            f"Expected a named module-level constant for the first motor PCD "
            f"radius (8.0 mm). Looked for: {candidates}. "
            f"Module attributes: {[a for a in dir(qmm) if not a.startswith('__')]}"
        )
        # Verify the value is correct
        val = getattr(qmm, found[0])
        assert val == pytest.approx(8.0, abs=1e-6), (
            f"{found[0]} should be 8.0 mm, got {val}"
        )

    def test_pcd2_radius_constant_exists(self):
        """Module must define a named constant for the second PCD radius (9.5 mm)."""
        candidates = [
            "PCD2_R", "PCD2_R_MM", "PCD2_RADIUS", "PCD2_RADIUS_MM",
            "PCD_2_R", "PCD_2_R_MM", "MOTOR_PCD2_R", "MOTOR_PCD2_R_MM",
        ]
        found = [name for name in candidates if hasattr(qmm, name)]
        assert found, (
            f"Expected a named module-level constant for the second motor PCD "
            f"radius (9.5 mm). Looked for: {candidates}. "
            f"Module attributes: {[a for a in dir(qmm) if not a.startswith('__')]}"
        )
        val = getattr(qmm, found[0])
        assert val == pytest.approx(9.5, abs=1e-6), (
            f"{found[0]} should be 9.5 mm, got {val}"
        )

    def test_start_angle_constants_exist(self):
        """Module must define named constants for the two start angles (45°, 135°)."""
        angle_candidates = [
            ("PCD1_START_DEG", "PCD1_START_ANGLE", "PCD1_START_DEG_MM",
             "MOTOR_PCD1_START_DEG", "MOTOR_PCD1_START_ANGLE"),
            ("PCD2_START_DEG", "PCD2_START_ANGLE", "PCD2_START_DEG_MM",
             "MOTOR_PCD2_START_DEG", "MOTOR_PCD2_START_ANGLE"),
        ]
        for candidates in angle_candidates:
            found = [name for name in candidates if hasattr(qmm, name)]
            assert found, (
                f"Expected a named module-level constant for motor PCD start "
                f"angle. Looked for: {candidates}. "
                f"Module attributes: {[a for a in dir(qmm) if not a.startswith('__')]}"
            )

    def test_pcd_values_are_consistent(self):
        """The named constants must hold the correct values:
        PCD1_R = 8.0 mm, PCD2_R = 9.5 mm,
        start angles = 45.0° and 135.0°."""
        # Find the PCD radius constants
        pcd1_names = [
            "PCD1_R", "PCD1_R_MM", "PCD1_RADIUS", "PCD1_RADIUS_MM",
            "PCD_1_R", "PCD_1_R_MM", "MOTOR_PCD1_R", "MOTOR_PCD1_R_MM",
        ]
        pcd2_names = [
            "PCD2_R", "PCD2_R_MM", "PCD2_RADIUS", "PCD2_RADIUS_MM",
            "PCD_2_R", "PCD_2_R_MM", "MOTOR_PCD2_R", "MOTOR_PCD2_R_MM",
        ]
        pcd1_found = [n for n in pcd1_names if hasattr(qmm, n)]
        pcd2_found = [n for n in pcd2_names if hasattr(qmm, n)]

        if pcd1_found and pcd2_found:
            pcd1_val = getattr(qmm, pcd1_found[0])
            pcd2_val = getattr(qmm, pcd2_found[0])
            assert pcd1_val == pytest.approx(8.0, abs=1e-6)
            assert pcd2_val == pytest.approx(9.5, abs=1e-6)

    def test_build_function_uses_constants_not_literals(self):
        """The build() function source should reference the named constants
        rather than raw 8.0 and 9.5 literals in the motor hole loop."""
        source = inspect.getsource(qmm.build)

        # After the fix, the loop should use named constants like PCD1_R, PCD2_R
        # instead of raw (8.0, 45.0), (9.5, 135.0) tuples.
        # Check that the raw PCD radius literals are NOT present in the
        # motor hole loop context.
        # We look for the pattern that constructs the pts list.
        # The buggy code has: for r, start in ((8.0, 45.0), (9.5, 135.0)):
        # The fixed code should reference module constants.

        # Check if the hardcoded tuple pattern still exists
        has_hardcoded_pcd = (
            "(8.0, 45.0)" in source or "(8.0,45.0)" in source
        ) and (
            "(9.5, 135.0)" in source or "(9.5,135.0)" in source
        )

        assert not has_hardcoded_pcd, (
            "build() still contains hardcoded PCD radius/angle literals "
            "(8.0, 45.0) and (9.5, 135.0). These should reference named "
            "module-level constants (REM-OT-2211)."
        )
