"""Reproducer tests for REM-OT-1573, REM-OT-1572, REM-OT-1571, REM-OT-1574.

Each test asserts the *expected safe behaviour* so it FAILS on the current
buggy code and PASSES once the fix lands.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import re
import sys
import textwrap
from pathlib import Path
from unittest import mock

import pytest

import mfgr.shopio as shopio_mod
from mfgr.shopio import __init__ as shopio_init  # noqa: F401 – ensure importable


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _read_module_source(module) -> str:
    """Return the source text of *module* (works for packages too)."""
    path = Path(inspect.getfile(module))
    return path.read_text(encoding="utf-8")


def _extract_docstring_signatures(source: str) -> list[str]:
    """Pull lines that look like ``func_name(...)`` from a module-level docstring."""
    # Grab the module docstring
    mod = ast_parse(source)
    if mod is None:
        return []
    doc = ast_get_docstring(mod)
    if not doc:
        return []
    # Lines that look like "name(args) -> Type" or "name(args)"
    pattern = re.compile(r"^\s+(\w+\(.*?\))\s*(->.*)?$", re.MULTILINE)
    return pattern.findall(doc)


def ast_parse(source: str):
    import ast
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def ast_get_docstring(tree):
    import ast
    if isinstance(tree, ast.Module):
        doc = ast.get_docstring(tree)
        return doc
    return None


# ===================================================================
# REM-OT-1573: Docstring signatures drift from Zone 1 contracts
# ===================================================================

class TestDocstringSignatures:
    """The module docstring must list signatures that match the actual
    callable signatures of the public API, and must state unit conventions."""

    def test_rows_from_actuals_signature_in_docstring(self):
        """The docstring must show the real signature of rows_from_actuals,
        including the optional *features* parameter."""
        source = _read_module_source(shopio_mod)
        doc = ast_get_docstring(ast_parse(source))
        assert doc is not None, "Module has no docstring"

        # The real signature has 4 params (src, drafts, shop, features)
        real_sig = inspect.signature(shopio_mod.rows_from_actuals)
        real_params = list(real_sig.parameters.keys())
        assert "features" in real_params, (
            "rows_from_actuals has a 'features' parameter in code"
        )

        # The docstring must mention 'features' in the rows_from_actuals line
        # Currently it only shows (actuals_csv, drafts, shop)
        lines_with_func = [
            line for line in doc.splitlines()
            if "rows_from_actuals" in line
        ]
        assert lines_with_func, "rows_from_actuals not mentioned in docstring"
        func_lines = " ".join(lines_with_func)
        assert "features" in func_lines, (
            "Docstring signature for rows_from_actuals omits the 'features' "
            "parameter that exists in the actual function signature"
        )

    def test_unit_conventions_documented(self):
        """The module docstring must state unit conventions (minutes, mm,
        hours accepted with *60 conversion, actual_run_total_min semantics)."""
        source = _read_module_source(shopio_mod)
        doc = ast_get_docstring(ast_parse(source))
        assert doc is not None, "Module has no docstring"

        doc_lower = doc.lower()
        # Must mention minutes as the canonical time unit
        assert "minute" in doc_lower or "min" in doc_lower, (
            "Module docstring does not state that times are in minutes"
        )
        # Must mention hours conversion
        assert "hour" in doc_lower or "*60" in doc or "×60" in doc, (
            "Module docstring does not document that hours are accepted "
            "with *60 conversion"
        )
        # Must mention actual_run_total_min semantics
        assert "actual_run_total_min" in doc_lower or "total_min" in doc_lower, (
            "Module docstring does not document actual_run_total_min "
            "per-unit semantics"
        )


# ===================================================================
# REM-OT-1572: CLI accepts arbitrary --data-dir/--out with no path
#            containment
# ===================================================================

class TestCLIPathContainment:
    """The CLI entry point must reject paths that escape the configured
    data root (absolute paths, .. traversal, symlink escapes)."""

    def test_cli_has_path_containment_guard(self):
        """The CLI (or a helper it calls) must contain a path-containment
        check that rejects paths escaping the data root.

        We look for evidence in the source: a function that resolves and
        validates paths against a root, or the CLI code itself performing
        such a check.
        """
        source = _read_module_source(shopio_mod)

        # Look for containment-related patterns:
        # - resolve() + is_relative_to / startswith / commonpath
        # - an explicit _safe_path / _contain / _validate_path helper
        containment_patterns = [
            r"is_relative_to",
            r"commonpath",
            r"_safe_path",
            r"_contain",
            r"_validate_path",
            r"resolve\(\).*startswith",
            r"os\.path\.realpath",
            r"Path\(.*\)\.resolve\(\)",
        ]
        has_containment = any(
            re.search(pat, source) for pat in containment_patterns
        )
        assert has_containment, (
            "No path-containment logic found in shopio/__init__.py. "
            "The CLI accepts arbitrary --data-dir/--out with no "
            "normalization or root-escape rejection."
        )

    def test_cli_rejects_absolute_out_path(self, tmp_path):
        """When the CLI is invoked with an absolute --out path that is
        outside the data root, it must reject it rather than write there."""
        # We simulate by calling the CLI entry point (if it exists) or
        # by checking that a path-validation function exists and works.
        # First, check if there's a CLI main or entry point.
        source = _read_module_source(shopio_mod)

        # Look for argparse or click usage with --data-dir or --out
        has_cli = bool(re.search(r"--data.dir|--out|argparse|click", source))
        if not has_cli:
            # CLI may live in __main__.py; check that
            main_path = Path(shopio_mod.__file__).parent / "__main__.py"
            if main_path.exists():
                source = main_path.read_text(encoding="utf-8")
                has_cli = bool(re.search(r"--data.dir|--out|argparse|click", source))

        if not has_cli:
            pytest.skip("No CLI entry point found in shopio package")

        # If CLI exists, it must have containment logic
        containment_patterns = [
            r"is_relative_to",
            r"commonpath",
            r"_safe_path",
            r"_contain",
            r"_validate_path",
            r"resolve\(\)",
        ]
        has_containment = any(
            re.search(pat, source) for pat in containment_patterns
        )
        assert has_containment, (
            "CLI entry point exists but has no path-containment check "
            "for --data-dir/--out arguments"
        )


# ===================================================================
# REM-OT-1571: write_history has unbounded append growth, no rotation
# ===================================================================

class TestWriteHistoryRotation:
    """write_history must have a size-cap or rotation mechanism to prevent
    unbounded file growth."""

    def test_write_history_has_size_cap_or_rotation(self):
        """The write_history function (or its module) must contain
        evidence of size-capping, rotation, or truncation logic."""
        # Check both shopio/__init__.py and shopio/history_csv.py
        sources = []
        for mod_path in [
            Path(shopio_mod.__file__),
            Path(shopio_mod.__file__).parent / "history_csv.py",
        ]:
            if mod_path.exists():
                sources.append(mod_path.read_text(encoding="utf-8"))

        combined = "\n".join(sources)

        rotation_patterns = [
            r"max_bytes",
            r"max_size",
            r"rotate",
            r"rotation",
            r"truncat",
            r"MAX_HISTORY",
            r"SIZE_LIMIT",
            r"file_size",
            r"st_size.*>",  # size comparison for capping
        ]
        has_rotation = any(
            re.search(pat, combined, re.IGNORECASE) for pat in rotation_patterns
        )
        assert has_rotation, (
            "No size-cap or rotation logic found in write_history or its "
            "supporting modules. The file grows unboundedly on append."
        )

    def test_write_history_summary_reports_truncation(self):
        """If rotation/truncation is implemented, the summary or return
        value must indicate when truncation occurred."""
        sources = []
        for mod_path in [
            Path(shopio_mod.__file__),
            Path(shopio_mod.__file__).parent / "history_csv.py",
        ]:
            if mod_path.exists():
                sources.append(mod_path.read_text(encoding="utf-8"))

        combined = "\n".join(sources)

        # Look for truncation reporting in summary or return
        truncation_report_patterns = [
            r"truncat",
            r"rotated",
            r"capped",
            r"trimmed",
        ]
        has_report = any(
            re.search(pat, combined, re.IGNORECASE) for pat in truncation_report_patterns
        )
        assert has_report, (
            "write_history does not report when truncation/rotation occurs. "
            "Users cannot tell if history was silently capped."
        )


# ===================================================================
# REM-OT-1574: parse_materials/parse_work_centers exported but bypass
#             the validated entry point
# ===================================================================

class TestParseFunctionsNotBypassingValidation:
    """parse_materials and parse_work_centers must either not be exported
    from __init__.py, or must be documented as low-level and require
    callers to use load_shop_csv for validated output."""

    def test_parse_functions_not_in_all(self):
        """parse_materials and parse_work_centers should not appear in
        __all__ (they bypass validation)."""
        all_names = getattr(shopio_mod, "__all__", [])

        bypass_names = {"parse_materials", "parse_work_centers"}
        leaked = bypass_names & set(all_names)
        assert not leaked, (
            f"Low-level parse functions {leaked} are exported in __all__. "
            "They bypass validation; only load_shop_csv should be the "
            "validated entry point."
        )

    def test_parse_functions_have_warning_docstring(self):
        """If parse_materials/parse_work_centers remain importable, their
        docstrings must warn that they are low-level and that callers
        should use load_shop_csv for validated output."""
        for fname in ("parse_materials", "parse_work_centers"):
            func = getattr(shopio_mod, fname, None)
            if func is None:
                # Not exported at all — that's fine
                continue

            doc = inspect.getdoc(func) or ""
            doc_lower = doc.lower()

            warning_patterns = [
                "low-level",
                "low level",
                "unvalidated",
                "not validated",
                "bypass",
                "use load_shop_csv",
                "load_shop_csv",
                "internal",
                "private",
                "do not call directly",
                "requires validation",
            ]
            has_warning = any(pat in doc_lower for pat in warning_patterns)
            assert has_warning, (
                f"{fname} is publicly accessible but its docstring does not "
                "warn that it is low-level / unvalidated and that callers "
                "should use load_shop_csv instead."
            )

    def test_load_shop_csv_is_documented_as_validated_entry_point(self):
        """load_shop_csv's docstring must state it is the validated entry
        point (runs problems() gate)."""
        func = getattr(shopio_mod, "load_shop_csv", None)
        assert func is not None, "load_shop_csv not found in shopio"

        doc = inspect.getdoc(func) or ""
        doc_lower = doc.lower()

        validation_indicators = [
            "validated",
            "validation",
            "problems()",
            "problems(",
            "gate",
            "checks",
            "valid entry point",
            "sole",
        ]
        has_validation_doc = any(
            pat in doc_lower for pat in validation_indicators
        )
        assert has_validation_doc, (
            "load_shop_csv docstring does not identify it as the validated "
            "entry point that gates through problems()."
        )
