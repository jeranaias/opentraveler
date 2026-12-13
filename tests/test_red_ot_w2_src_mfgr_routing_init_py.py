"""Reproducer tests for REM-OT-1470, REM-OT-1471, REM-OT-1472, REM-OT-1473.

These tests assert the *expected* safe behavior at the ``mfgr.routing``
public surface.  They must FAIL on the current buggy code and PASS once
the module docstring, re-exports, lazy imports, and schema helpers are
fixed.
"""

from __future__ import annotations

import importlib
import inspect
import sys
import textwrap
from unittest.mock import patch

import pytest

import mfgr.routing as routing_pkg


# ---------------------------------------------------------------------------
# REM-OT-1470: Docstring advertises entry points not re-exported
# ---------------------------------------------------------------------------

class TestAdvertisedEntryPointsReExported:
    """The module docstring promises ``shop.demo_shop`` and
    ``synthetic.synthetic_history`` as entry points.  They must either be
    re-exported at the package level or the docstring must give fully
    qualified submodule paths."""

    def test_demo_shop_accessible_from_package(self):
        """``mfgr.routing.demo_shop`` must be reachable (re-exported)."""
        assert hasattr(routing_pkg, "demo_shop"), (
            "docstring advertises shop.demo_shop() as an entry point but "
            "mfgr.routing does not re-export demo_shop"
        )

    def test_synthetic_history_accessible_from_package(self):
        """``mfgr.routing.synthetic_history`` must be reachable (re-exported)."""
        assert hasattr(routing_pkg, "synthetic_history"), (
            "docstring advertises synthetic.synthetic_history as an entry "
            "point but mfgr.routing does not re-export synthetic_history"
        )

    def test_all_includes_demo_shop(self):
        """``demo_shop`` must appear in ``__all__``."""
        assert "demo_shop" in routing_pkg.__all__, (
            "demo_shop is advertised in the docstring but missing from __all__"
        )

    def test_all_includes_synthetic_history(self):
        """``synthetic_history`` must appear in ``__all__``."""
        assert "synthetic_history" in routing_pkg.__all__, (
            "synthetic_history is advertised in the docstring but missing "
            "from __all__"
        )


# ---------------------------------------------------------------------------
# REM-OT-1471: Public surface omits argument/return types
# ---------------------------------------------------------------------------

class TestPublicSurfaceIncludesTypes:
    """``draft_routing`` accepts ``PartInput``, ``PartGeometry``, and
    ``ShopConfig`` and returns ``Routing``.  These types should be
    re-exported so consumers can type-annotate without reaching into
    internal submodules."""

    @pytest.mark.parametrize(
        "type_name",
        ["PartInput", "PartGeometry", "ShopConfig", "Routing"],
    )
    def test_type_reexported(self, type_name: str):
        """Each signature type must be importable from ``mfgr.routing``."""
        assert hasattr(routing_pkg, type_name), (
            f"mfgr.routing does not re-export {type_name}; consumers of "
            "draft_routing cannot annotate their code without importing "
            "from mfgr.model directly"
        )

    @pytest.mark.parametrize(
        "type_name",
        ["PartInput", "PartGeometry", "ShopConfig", "Routing"],
    )
    def test_type_in_all(self, type_name: str):
        """Each signature type must be listed in ``__all__``."""
        assert type_name in routing_pkg.__all__, (
            f"{type_name} is not in mfgr.routing.__all__"
        )


# ---------------------------------------------------------------------------
# REM-OT-1472: Eager calibration import forces numpy load
# ---------------------------------------------------------------------------

class TestLazyCalibrationImport:
    """Importing ``mfgr.routing`` should NOT eagerly pull in the full
    calibration stack (numpy, sklearn) when only ``draft_routing`` or
    ``operation_features`` are needed.  The ``Calibrator`` import should
    be deferred (e.g. via ``__getattr__`` or lazy inside functions)."""

    def test_numpy_not_loaded_on_routing_import(self):
        """After a fresh import of ``mfgr.routing``, numpy must not be
        present in ``sys.modules`` unless it was already loaded by the
        test environment.  We check that the routing package itself does
        not trigger the import."""
        # We cannot fully unload numpy if it was already imported by other
        # test modules, but we CAN check that the routing module does not
        # hold a direct module-level reference that forces the import.
        # Strategy: inspect the source of __init__.py for an eager
        # top-level import of .calibration.
        import mfgr.routing as pkg

        source_path = inspect.getfile(pkg)
        with open(source_path) as f:
            source = f.read()

        # An eager import looks like:
        #   from .calibration import Calibrator
        # at module scope (not inside a function or __getattr__).
        # We parse for a top-level (non-indented) import of .calibration.
        eager_calibration_import = False
        for line in source.splitlines():
            stripped = line.lstrip()
            # Skip comments, blank lines, indented lines (inside functions)
            if not stripped or stripped.startswith("#"):
                continue
            if line[0] in (" ", "\t"):
                continue  # indented -> inside a function or block
            if "from .calibration import" in stripped or "from mfgr.routing.calibration import" in stripped:
                eager_calibration_import = True
                break

        assert not eager_calibration_import, (
            "mfgr.routing eagerly imports from .calibration at module level, "
            "which forces numpy/sklearn to load even for routing-only "
            "pipelines.  Use a lazy __getattr__ or defer the import."
        )

    def test_calibrator_accessible_via_lazy_getattr(self):
        """``mfgr.routing.Calibrator`` must still be reachable (just lazily)."""
        # Even with lazy loading, accessing the attribute should work.
        cal = routing_pkg.Calibrator
        assert cal is not None


# ---------------------------------------------------------------------------
# REM-OT-1473: History row schema undocumented / unvalidated
# ---------------------------------------------------------------------------

class TestHistoryRowSchema:
    """The calibration module documents history rows in a comment but does
    not export a machine-readable schema or validator.  The package should
    expose a ``HistoryRow`` type or a ``validate_history_row`` helper so
    that callers can check their data before passing it to
    ``draft_routing``."""

    def test_validate_history_row_exported(self):
        """``mfgr.routing`` must export a ``validate_history_row`` callable."""
        assert hasattr(routing_pkg, "validate_history_row"), (
            "mfgr.routing does not export validate_history_row; callers "
            "have no way to check history row schema before calling "
            "draft_routing"
        )
        assert callable(routing_pkg.validate_history_row)

    def test_validate_history_row_accepts_valid_row(self):
        """A well-formed history row must pass validation."""
        validator = routing_pkg.validate_history_row
        row = {
            "part_number": "P-1001",
            "work_center_id": "VMC-01",
            "date": "2026-03-04",
            "features": {
                "physics_setup_min": 12.0,
                "physics_run_min": 3.5,
            },
            "actual_setup_min": 14.0,
            "actual_run_min": 4.1,
        }
        errors = validator(row)
        assert errors == [], f"valid row produced errors: {errors}"

    def test_validate_history_row_rejects_missing_keys(self):
        """A row missing required keys must produce descriptive errors."""
        validator = routing_pkg.validate_history_row
        row = {"part_number": "P-1002"}  # missing work_center_id, features, actuals
        errors = validator(row)
        assert len(errors) > 0, "validator accepted a row with missing required keys"
        # Each error should name the missing key
        error_text = " ".join(errors).lower()
        assert "work_center_id" in error_text or "features" in error_text

    def test_validate_history_row_rejects_non_dict(self):
        """A non-dict input must produce an error, not raise."""
        validator = routing_pkg.validate_history_row
        errors = validator("not a dict")  # type: ignore[arg-type]
        assert len(errors) > 0, "validator did not reject non-dict input"

    def test_validate_history_row_rejects_non_numeric_times(self):
        """Non-numeric actual_setup_min / actual_run_min must be caught."""
        validator = routing_pkg.validate_history_row
        row = {
            "work_center_id": "VMC-01",
            "features": {"physics_setup_min": 10.0, "physics_run_min": 2.0},
            "actual_setup_min": "fast",
            "actual_run_min": None,
        }
        errors = validator(row)
        assert len(errors) > 0, "validator accepted non-numeric time values"
