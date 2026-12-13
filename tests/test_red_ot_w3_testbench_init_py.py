"""Reproducer tests for REM-OT-2382 / REM-OT-2383.

REM-OT-2382: Schema-version constants TRUTH_SCHEMA and RESULT_SCHEMA are
             declared in testbench/__init__.py but no validate_truth /
             validate_result helpers exist to enforce them at load time.

REM-OT-2383: Writers and entry points (synth, golden, harness) may embed
             the schema strings as literals instead of routing through the
             canonical constants, allowing silent version drift.
"""

import importlib
import json
import pathlib
import sys
import textwrap

import pytest

import testbench


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _has_validate_truth() -> bool:
    """Return True if testbench exposes a callable validate_truth."""
    return callable(getattr(testbench, "validate_truth", None))


def _has_validate_result() -> bool:
    """Return True if testbench exposes a callable validate_result."""
    return callable(getattr(testbench, "validate_result", None))


def _call_validate_truth(doc):
    """Invoke testbench.validate_truth(doc) if it exists."""
    fn = getattr(testbench, "validate_truth", None)
    if fn is None:
        raise AttributeError("testbench.validate_truth does not exist")
    return fn(doc)


def _call_validate_result(doc):
    """Invoke testbench.validate_result(doc) if it exists."""
    fn = getattr(testbench, "validate_result", None)
    if fn is None:
        raise AttributeError("testbench.validate_result does not exist")
    return fn(doc)


def _grep_literal_schema_strings(directory: pathlib.Path, constant_value: str):
    """Yield (file, line_number, line_text) for every .py file under *directory*
    that contains the raw *constant_value* string literal (excluding the
    canonical declaration site in testbench/__init__.py)."""
    init_path = (directory / "__init__.py").resolve()
    for py_file in directory.rglob("*.py"):
        if py_file.resolve() == init_path:
            continue
        try:
            text = py_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if constant_value in line:
                yield py_file, lineno, line


# ===================================================================
# REM-OT-2382 — validate_truth / validate_result must exist and work
# ===================================================================

class TestValidateTruthExists:
    """testbench must expose validate_truth(doc) that enforces TRUTH_SCHEMA."""

    def test_validate_truth_is_callable(self):
        """validate_truth must be a callable attribute on the testbench package."""
        assert _has_validate_truth(), (
            "REM-OT-2382: testbench.validate_truth is missing — "
            "schema-version constants are declared but never enforced on load"
        )

    def test_validate_truth_accepts_correct_schema(self):
        """validate_truth must not raise for a document carrying the right schema."""
        if not _has_validate_truth():
            pytest.skip("validate_truth not yet implemented")
        doc = {"schema": testbench.TRUTH_SCHEMA, "part": "OT-1001"}
        # Should return without error
        _call_validate_truth(doc)

    def test_validate_truth_rejects_wrong_schema(self):
        """validate_truth must raise on a document with an incorrect schema value."""
        if not _has_validate_truth():
            pytest.skip("validate_truth not yet implemented")
        doc = {"schema": "mfgr-testbench-truth/999", "part": "OT-1001"}
        with pytest.raises((ValueError, KeyError, AssertionError)):
            _call_validate_truth(doc)

    def test_validate_truth_rejects_missing_schema_key(self):
        """validate_truth must raise when the 'schema' key is absent."""
        if not _has_validate_truth():
            pytest.skip("validate_truth not yet implemented")
        doc = {"part": "OT-1001"}
        with pytest.raises((ValueError, KeyError, AssertionError)):
            _call_validate_truth(doc)


class TestValidateResultExists:
    """testbench must expose validate_result(doc) that enforces RESULT_SCHEMA."""

    def test_validate_result_is_callable(self):
        """validate_result must be a callable attribute on the testbench package."""
        assert _has_validate_result(), (
            "REM-OT-2382: testbench.validate_result is missing — "
            "schema-version constants are declared but never enforced on load"
        )

    def test_validate_result_accepts_correct_schema(self):
        """validate_result must not raise for a document carrying the right schema."""
        if not _has_validate_result():
            pytest.skip("validate_result not yet implemented")
        doc = {"schema": testbench.RESULT_SCHEMA, "score": 0.95}
        _call_validate_result(doc)

    def test_validate_result_rejects_wrong_schema(self):
        """validate_result must raise on a document with an incorrect schema value."""
        if not _has_validate_result():
            pytest.skip("validate_result not yet implemented")
        doc = {"schema": "mfgr-testbench-result/0", "score": 0.5}
        with pytest.raises((ValueError, KeyError, AssertionError)):
            _call_validate_result(doc)

    def test_validate_result_rejects_missing_schema_key(self):
        """validate_result must raise when the 'schema' key is absent."""
        if not _has_validate_result():
            pytest.skip("validate_result not yet implemented")
        doc = {"score": 0.5}
        with pytest.raises((ValueError, KeyError, AssertionError)):
            _call_validate_result(doc)


# ===================================================================
# REM-OT-2383 — No hardcoded schema literals outside __init__.py
# ===================================================================

class TestNoHardcodedTruthSchemaLiterals:
    """Writers must reference TRUTH_SCHEMA, not the raw string."""

    def test_no_literal_truth_schema_in_testbench_sources(self):
        """No .py file under testbench/ (except __init__.py) may contain
        the literal 'mfgr-testbench-truth/1' — they must import TRUTH_SCHEMA."""
        tb_dir = pathlib.Path(testbench.__file__).parent
        violations = list(
            _grep_literal_schema_strings(tb_dir, testbench.TRUTH_SCHEMA)
        )
        if violations:
            details = "\n".join(
                f"  {f.relative_to(tb_dir.parent)}:{ln}: {txt.strip()}"
                for f, ln, txt in violations
            )
            pytest.fail(
                f"REM-OT-2383: Found {len(violations)} hardcoded TRUTH_SCHEMA "
                f"literal(s) outside __init__.py — route through the constant:\n"
                f"{details}"
            )


class TestNoHardcodedResultSchemaLiterals:
    """Writers must reference RESULT_SCHEMA, not the raw string."""

    def test_no_literal_result_schema_in_testbench_sources(self):
        """No .py file under testbench/ (except __init__.py) may contain
        the literal 'mfgr-testbench-result/1' — they must import RESULT_SCHEMA."""
        tb_dir = pathlib.Path(testbench.__file__).parent
        violations = list(
            _grep_literal_schema_strings(tb_dir, testbench.RESULT_SCHEMA)
        )
        if violations:
            details = "\n".join(
                f"  {f.relative_to(tb_dir.parent)}:{ln}: {txt.strip()}"
                for f, ln, txt in violations
            )
            pytest.fail(
                f"REM-OT-2383: Found {len(violations)} hardcoded RESULT_SCHEMA "
                f"literal(s) outside __init__.py — route through the constant:\n"
                f"{details}"
            )


# ===================================================================
# Integration: emitted JSON must carry the canonical schema key
# ===================================================================

class TestEmittedDocumentsCarrySchemaKey:
    """Any truth or result JSON produced by the testbench pipeline must
    include a 'schema' key whose value matches the canonical constant."""

    def test_truth_schema_constant_is_non_empty_string(self):
        """TRUTH_SCHEMA must be a non-empty string (sanity)."""
        assert isinstance(testbench.TRUTH_SCHEMA, str)
        assert len(testbench.TRUTH_SCHEMA) > 0

    def test_result_schema_constant_is_non_empty_string(self):
        """RESULT_SCHEMA must be a non-empty string (sanity)."""
        assert isinstance(testbench.RESULT_SCHEMA, str)
        assert len(testbench.RESULT_SCHEMA) > 0

    def test_validate_truth_round_trips_with_json(self):
        """A truth document serialised to JSON and reloaded must pass
        validate_truth without error."""
        if not _has_validate_truth():
            pytest.skip("validate_truth not yet implemented")
        doc = {"schema": testbench.TRUTH_SCHEMA, "part_id": "OT-1001", "dims": [1, 2, 3]}
        raw = json.dumps(doc)
        reloaded = json.loads(raw)
        _call_validate_truth(reloaded)

    def test_validate_result_round_trips_with_json(self):
        """A result document serialised to JSON and reloaded must pass
        validate_result without error."""
        if not _has_validate_result():
            pytest.skip("validate_result not yet implemented")
        doc = {"schema": testbench.RESULT_SCHEMA, "score": 0.88}
        raw = json.dumps(doc)
        reloaded = json.loads(raw)
        _call_validate_result(reloaded)
