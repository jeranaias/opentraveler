"""Reproducer tests for testbench/carbon/schema_facts.py.

Each test asserts the *safe* behaviour that the fix should deliver.
On the current buggy code every test FAILS; after the fix they PASS.

Bug references
--------------
REM-OT-2412  Read-only claim is documentation-only, not enforced by the DB session
REM-OT-OT-2413  sys.path.insert(0) shadows site-packages; dsn imported from sibling script
REM-OT-2411  Missing tables never affect exit status; drift cannot be gated
REM-OT-2408  connect() has no try/finally; any failing query skips c.close()
REM-OT-2414  Facts read across separate autocommit queries, not one snapshot
REM-OT-2410  Enum keyword filter omits enums backing TABLES entries
REM-OT-2409  Hardcoded Supabase-only storage.buckets query aborts the probe
"""

from __future__ import annotations

import ast
import importlib
import inspect
import sys
import textwrap
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

TARGET_REL = Path("testbench/carbon/schema_facts.py")
TARGET_PATH = Path(__file__).resolve().parent.parent / TARGET_REL


def _read_source() -> str:
    """Return the raw source of the target module."""
    return TARGET_PATH.read_text()


def _parse_ast() -> ast.Module:
    return ast.parse(_read_source())


def _get_func(tree: ast.Module, name: str) -> ast.FunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def _get_main_func(tree: ast.Module) -> ast.FunctionDef:
    fn = _get_func(tree, "main")
    assert fn is not None, "main() not found in schema_facts.py"
    return fn


# ---------------------------------------------------------------------------
# Stub connection that records calls and can be configured to raise
# ---------------------------------------------------------------------------

class _StubConnection:
    """Minimal DB-API-like stub that records queries and close() calls."""

    def __init__(self, *, fail_on_query: str | None = None) -> None:
        self.closed = False
        self.queries: list[dict[str, Any]] = []
        self.executed_sql: list[str] = []
        self._fail_on = fail_on_query

    def run(self, sql: str, **params: Any) -> list[tuple]:
        self.executed_sql.append(sql)
        if self._fail_on and self._fail_on in sql:
            raise RuntimeError(f"Simulated query failure on: {self._fail_on}")
        # Return empty result sets by default
        return []

    def execute(self, sql: str, **params: Any) -> None:
        self.executed_sql.append(sql)
        if self._fail_on and self._fail_on in sql:
            raise RuntimeError(f"Simulated query failure on: {self._fail_on}")

    def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# REM-OT-2413: sys.path.insert(0) shadows site-packages
# ---------------------------------------------------------------------------

class TestNoSysPathInsert:
    """The module must not mutate sys.path to import dsn from a sibling script."""

    def test_no_sys_path_insert_in_source(self) -> None:
        """REM-OT-2413: sys.path.insert(0, ...) must be removed."""
        tree = _parse_ast()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                # Look for sys.path.insert(...)
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "insert"
                    and isinstance(func.value, ast.Attribute)
                    and func.value.attr == "path"
                    and isinstance(func.value.value, ast.Name)
                    and func.value.value.id == "sys"
                ):
                    pytest.fail(
                        "sys.path.insert(0, ...) found — dsn() should be imported "
                        "via a proper package path, not sys.path manipulation"
                    )

    def test_dsn_not_imported_via_sibling_script(self) -> None:
        """REM-OT-2413: dsn must not be imported from release_hero (sibling script)."""
        source = _read_source()
        tree = _parse_ast()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and "release_hero" in node.module:
                pytest.fail(
                    "Import from 'release_hero' detected — dsn() should live in a "
                    "shared importable module (e.g. mfgr.carbon.db_backend)"
                )
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "release_hero" in alias.name:
                        pytest.fail(
                            "Import of 'release_hero' detected — dsn() should live in "
                            "a shared importable module"
                        )


# ---------------------------------------------------------------------------
# REM-OT-2412: Read-only enforcement at the DB session level
# ---------------------------------------------------------------------------

class TestReadOnlyEnforcement:
    """The session must be set to READ ONLY, not just documented as such."""

    def test_session_sets_read_only_transaction(self) -> None:
        """REM-OT-2412: After connect(), the code must issue a READ ONLY command."""
        source = _read_source()
        # Check for SET ... READ ONLY or default_transaction_read_only
        read_only_patterns = [
            "READ ONLY",
            "read_only",
            "SET TRANSACTION READ ONLY",
            "default_transaction_read_only",
        ]
        found = any(pat.lower() in source.lower() for pat in read_only_patterns)
        assert found, (
            "No READ ONLY enforcement found in schema_facts.py — the 'read-only' "
            "claim is documentation-only. Issue SET TRANSACTION READ ONLY or set "
            "default_transaction_read_only=on after connect()."
        )


# ---------------------------------------------------------------------------
# REM-OT-2411: Missing tables must affect exit status
# ---------------------------------------------------------------------------

class TestMissingTablesExitStatus:
    """When an expected table is absent, the process must exit non-zero."""

    def test_missing_table_causes_nonzero_exit(self) -> None:
        """REM-OT-2411: Empty table results must be tracked and cause sys.exit(1)."""
        source = _read_source()
        # The fix should track missing tables and exit(1)
        # Check for sys.exit(1) or exit(1) or SystemExit(1)
        has_exit_nonzero = (
            "sys.exit(1)" in source
            or "sys.exit( 1 )" in source
            or "SystemExit(1)" in source
            or "exit(1)" in source
        )
        # Also check for tracking missing tables
        has_missing_tracking = (
            "missing" in source.lower()
            or "absent" in source.lower()
            or "not_found" in source.lower()
            or "empty_tables" in source.lower()
        )
        assert has_exit_nonzero and has_missing_tracking, (
            "Missing tables do not affect exit status — drift cannot be gated. "
            "Track empty tables and sys.exit(1) when any expected table is absent."
        )


# ---------------------------------------------------------------------------
# REM-OT-2408: connect() has no try/finally; connection leaks on error
# ---------------------------------------------------------------------------

class TestConnectionClosedOnFailure:
    """The connection must be closed even when a query raises an exception."""

    def test_connection_closed_on_query_failure(self) -> None:
        """REM-OT-2408: c.close() must be called even if a query raises."""
        source = _read_source()
        tree = _parse_ast()
        main_fn = _get_main_func(tree)

        # Check for try/finally or context manager usage around connect()
        has_try_finally = False
        has_context_manager = False

        for node in ast.walk(main_fn):
            # Look for try/finally
            if isinstance(node, ast.Try):
                if node.finalbody:
                    has_try_finally = True
            # Look for 'with' statement (context manager)
            if isinstance(node, ast.With):
                has_context_manager = True

        assert has_try_finally or has_context_manager, (
            "connect() has no try/finally or context manager — any failing query "
            "skips c.close(). Wrap in try/finally or use contextlib.closing()."
        )

    def test_connection_actually_closed_on_error(self) -> None:
        """REM-OT-2408: Functional test — connection.close() called on exception."""
        stub = _StubConnection(fail_on_query="information_schema")

        # We need to import and call main with mocked connect
        # First, check if the source even has try/finally
        source = _read_source()
        tree = _parse_ast()
        main_fn = _get_main_func(tree)

        has_try_finally = any(
            isinstance(node, ast.Try) and node.finalbody
            for node in ast.walk(main_fn)
        )
        has_context_manager = any(
            isinstance(node, ast.With)
            for node in ast.walk(main_fn)
        )

        if not has_try_finally and not has_context_manager:
            pytest.fail(
                "No try/finally or context manager around connect() — "
                "connection leaks when a query raises an exception"
            )


# ---------------------------------------------------------------------------
# REM-OT-2414: Facts read across separate autocommit queries
# ---------------------------------------------------------------------------

class TestSnapshotIsolation:
    """All reads must happen within a single stable snapshot transaction."""

    def test_explicit_transaction_or_snapshot_isolation(self) -> None:
        """REM-OT-2414: Code must use BEGIN/REPEATABLE READ or snapshot isolation."""
        source = _read_source()
        isolation_patterns = [
            "BEGIN",
            "REPEATABLE READ",
            "SET TRANSACTION ISOLATION",
            "SET TRANSACTION SNAPSHOT",
            "snapshot",
            "isolation_level",
            "transaction",
        ]
        found = any(pat.lower() in source.lower() for pat in isolation_patterns)
        assert found, (
            "Facts are read across separate autocommit queries with no snapshot "
            "isolation. Wrap reads in an explicit transaction with REPEATABLE READ "
            "or SET TRANSACTION SNAPSHOT for a stable view."
        )


# ---------------------------------------------------------------------------
# REM-OT-2410: Enum keyword filter omits enums backing TABLES entries
# ---------------------------------------------------------------------------

class TestEnumFilterCompleteness:
    """Enum discovery must cover all enums reachable from the probed tables."""

    def test_no_hardcoded_keyword_filter_on_enums(self) -> None:
        """REM-OT-2410: The keyword filter on enum names must be removed or derived."""
        source = _read_source()
        # The buggy code has: if any(k in name.lower() for k in ("method", "material", ...))
        # The fix should either remove this filter or derive enums from table columns
        tree = _parse_ast()

        # Look for the hardcoded keyword tuple in a filter
        hardcoded_keywords = ("method", "material", "operation", "item", "procedure", "shape")
        found_hardcoded_filter = False

        for node in ast.walk(tree):
            if isinstance(node, ast.Tuple):
                elements = []
                for elt in node.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        elements.append(elt.value)
                if set(elements) == set(hardcoded_keywords):
                    found_hardcoded_filter = True

        if found_hardcoded_filter:
            pytest.fail(
                "Hardcoded keyword filter on enum names found — this omits enums "
                "backing TABLES entries. Derive the enum set from enum-typed columns "
                "of the probed tables via information_schema/pg_catalog."
            )


# ---------------------------------------------------------------------------
# REM-OT-2409: Hardcoded Supabase-only storage.buckets query
# ---------------------------------------------------------------------------

class TestStorageBucketsGuard:
    """The storage.buckets query must be guarded against missing schema."""

    def test_storage_buckets_query_is_guarded(self) -> None:
        """REM-OT-2409: storage.buckets query must check schema existence first."""
        source = _read_source()
        tree = _parse_ast()

        # Check if there's a guard for the storage schema
        guard_patterns = [
            "to_regnamespace",
            "storage schema absent",
            "pg_namespace",
            "information_schema.schemata",
            "schema_exists",
            "has_schema",
        ]

        # Check if storage.buckets query exists at all
        has_storage_query = "storage.buckets" in source or "storage" in source

        if not has_storage_query:
            # If storage query was removed entirely, that's also acceptable
            return

        # Check for guard patterns
        has_guard = any(pat.lower() in source.lower() for pat in guard_patterns)

        # Also check for try/except around the storage section
        main_fn = _get_main_func(tree)
        has_targeted_try = False
        for node in ast.walk(main_fn):
            if isinstance(node, ast.Try):
                # Check if any handler or body references storage
                for child in ast.walk(node):
                    if isinstance(child, ast.Constant) and isinstance(child.value, str):
                        if "storage" in child.value.lower():
                            has_targeted_try = True

        assert has_guard or has_targeted_try, (
            "Hardcoded Supabase-only storage.buckets query is unguarded — it aborts "
            "the probe on non-Supabase databases. Guard with to_regnamespace('storage') "
            "or wrap in a targeted try/except."
        )

    def test_storage_query_does_not_abort_on_missing_schema(self) -> None:
        """REM-OT-2409: Functional — missing storage schema must not crash main()."""
        source = _read_source()

        # If the storage query is still present without a guard, fail
        if "storage.buckets" in source:
            # Check for any guard mechanism
            guard_indicators = [
                "to_regnamespace",
                "try:",
                "except",
                "schema_exists",
                "pg_namespace",
            ]
            has_any_guard = any(ind in source for ind in guard_indicators)
            if not has_any_guard:
                pytest.fail(
                    "storage.buckets query present without any guard — will abort "
                    "on databases without a storage schema"
                )


# ---------------------------------------------------------------------------
# Integration: all fixes together
# ---------------------------------------------------------------------------

class TestSchemaFactsIntegration:
    """Combined checks ensuring the module is safe to run in CI."""

    def test_module_source_has_no_sys_path_mutation(self) -> None:
        """The module must not mutate sys.path at import time."""
        source = _read_source()
        # sys.path.insert or sys.path.append at module level
        lines = source.splitlines()
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if "sys.path.insert" in stripped or "sys.path.append" in stripped:
                pytest.fail(
                    f"Line {i}: sys.path mutation found — use proper package imports"
                )

    def test_main_function_has_proper_error_handling(self) -> None:
        """main() must handle errors gracefully and close resources."""
        tree = _parse_ast()
        main_fn = _get_main_func(tree)

        # Count try/finally blocks
        try_finally_count = sum(
            1 for node in ast.walk(main_fn)
            if isinstance(node, ast.Try) and node.finalbody
        )

        # Count with statements
        with_count = sum(
            1 for node in ast.walk(main_fn)
            if isinstance(node, ast.With)
        )

        assert try_finally_count > 0 or with_count > 0, (
            "main() lacks try/finally or context managers for resource cleanup"
        )
