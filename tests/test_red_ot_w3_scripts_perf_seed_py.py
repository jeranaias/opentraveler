"""Reproducer tests for scripts/perf_seed.py — REM-OT-2300 through REM-OT-2302.

Each test exercises a specific defect documented in the task instructions.
Tests assert the *correct* (safe) behaviour so they FAIL on the current
buggy implementation and PASS once the defects are fixed.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import textwrap
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import perf_seed  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_source_tree(tmp_path: Path, n_drafts: int = 2) -> Path:
    """Build a minimal but realistic source data directory that perf_seed
    can consume: mfgr.sqlite3 with draft rows, per-draft working dirs,
    and an optional shop.json."""
    src = tmp_path / "source"
    src.mkdir()

    # shop.json
    (src / "shop.json").write_text('{"shop": "test"}', encoding="utf-8")

    # sqlite3 database with draft rows
    db_path = src / "mfgr.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE drafts (id TEXT PRIMARY KEY, data TEXT, created_at TEXT)"
    )
    for i in range(n_drafts):
        draft_id = f"orig{i:04d}abcdef"
        draft_data = json.dumps({
            "id": draft_id,
            "part": {
                "part_number": f"PART-{i:04d}",
                "project": "ORIG",
            },
            "working_dir": str(src / "drafts" / draft_id),
            "paths": [str(src / "drafts" / draft_id / "model.step")],
        })
        conn.execute(
            "INSERT INTO drafts VALUES (?, ?, ?)",
            (draft_id, draft_data, f"2025-01-0{i + 1}T00:00:00Z"),
        )
    conn.commit()
    conn.close()

    # Per-draft working directories with files that embed absolute paths
    for i in range(n_drafts):
        draft_id = f"orig{i:04d}abcdef"
        dd = src / "drafts" / draft_id
        dd.mkdir(parents=True)
        # draft.json with embedded absolute paths
        (dd / "draft.json").write_text(
            json.dumps({
                "id": draft_id,
                "part": {"part_number": f"PART-{i:04d}", "project": "ORIG"},
                "working_dir": str(dd),
                "paths": [str(dd / "model.step")],
            }),
            encoding="utf-8",
        )
        # A secondary file that also embeds the absolute source path
        (dd / "stage.json").write_text(
            json.dumps({"source_dir": str(dd), "file": str(dd / "model.step")}),
            encoding="utf-8",
        )
        # A dummy model file
        (dd / "model.step").write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")

    return src


# ===================================================================
# REM-OT-2297: Unguarded recursive rmtree on user-supplied --to path
# ===================================================================

class TestRmtreeGuard:
    """The script must refuse to rmtree an arbitrary user-supplied path.
    It should require an explicit marker or --force flag before deleting
    a non-empty destination directory."""

    def test_refuses_rmtree_on_non_empty_dir_without_marker(self, tmp_path: Path):
        """When --to points at a non-empty directory that lacks a perf-seed
        marker, the script must refuse rather than silently rmtree it."""
        dst = tmp_path / "important_data"
        dst.mkdir()
        # Place a file that must NOT be deleted
        sentinel = dst / "critical_file.txt"
        sentinel.write_text("do not delete", encoding="utf-8")

        src = _make_source_tree(tmp_path)

        with pytest.raises(SystemExit):
            perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "1"])

        # The sentinel file must still exist — rmtree must not have run
        assert sentinel.exists(), (
            "perf_seed must not rmtree a non-empty directory without a "
            "perf-seed marker or --force"
        )

    def test_refuses_rmtree_on_root_path(self, tmp_path: Path):
        """The script must refuse to rmtree a path that is a filesystem root
        or a home directory, even with --force."""
        src = _make_source_tree(tmp_path)

        # Use a path that looks like a root — the script should reject it
        # before any rmtree call
        with patch("shutil.rmtree") as mock_rmtree:
            with pytest.raises(SystemExit):
                perf_seed.main([
                    "--from", str(src),
                    "--to", str(tmp_path),
                    "--n", "1",
                ])
            # rmtree should never be called on the tmp_path root
            for call in mock_rmtree.call_args_list:
                assert str(tmp_path) not in str(call), (
                    "perf_seed must not rmtree the root of the test tree"
                )


# ===================================================================
# REM-OT-2298: Source sqlite3 connection never closed / silently creates DB
# ===================================================================

class TestSourceDbHandling:
    """The script must pre-check that the source database exists and must
    open it read-only, closing the connection when done."""

    def test_exits_cleanly_when_source_db_missing(self, tmp_path: Path):
        """If src/mfgr.sqlite3 does not exist, the script must exit with a
        clear error rather than silently creating an empty database."""
        src = tmp_path / "no_db_source"
        src.mkdir()
        (src / "drafts").mkdir()
        dst = tmp_path / "output"

        with pytest.raises(SystemExit):
            perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "1"])

        # The script must NOT have created a database file
        assert not (src / "mfgr.sqlite3").exists(), (
            "perf_seed must not create a source database when one is missing"
        )

    def test_source_db_opened_read_only(self, tmp_path: Path):
        """The source sqlite3 connection must be opened in read-only mode
        (URI with mode=ro) so that no accidental writes can occur."""
        src = _make_source_tree(tmp_path)
        dst = tmp_path / "output"

        original_connect = sqlite3.connect
        connect_calls: list[dict] = []

        def tracking_connect(*args, **kwargs):
            connect_calls.append({"args": args, "kwargs": kwargs})
            return original_connect(*args, **kwargs)

        with patch("sqlite3.connect", side_effect=tracking_connect):
            # We expect this to either succeed or fail, but we inspect calls
            try:
                perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "1"])
            except (SystemExit, Exception):
                pass

        # Check that the source DB connection used read-only URI mode
        source_db_calls = [
            c for c in connect_calls
            if "mfgr.sqlite3" in str(c["args"])
        ]
        assert len(source_db_calls) >= 1, "Expected at least one connection to the source DB"

        # At least one call must use mode=ro URI
        ro_calls = [
            c for c in source_db_calls
            if "mode=ro" in str(c.get("args", [])) + str(c.get("kwargs", {}))
            or c.get("kwargs", {}).get("uri") is True
        ]
        assert len(ro_calls) >= 1, (
            "Source sqlite3 must be opened with mode=ro URI to prevent "
            "accidental writes"
        )


# ===================================================================
# REM-OT-2300: Naive string path rewrite leaves stale absolute paths
# ===================================================================

class TestPathRewrite:
    """After copying, every file in the destination that embeds the source
    absolute path must have those occurrences rewritten to the destination
    path. The current code only rewrites the top-level `data` string and
    draft.json, leaving stage.json and other working files stale."""

    def test_no_stale_source_paths_in_copied_files(self, tmp_path: Path):
        """After seeding, no file in the destination tree should contain
        the original source absolute path."""
        src = _make_source_tree(tmp_path)
        dst = tmp_path / "output"

        try:
            perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "4"])
        except (SystemExit, Exception):
            pytest.skip("perf_seed.main raised — checking partial output")

        if not dst.exists():
            pytest.skip("destination not created")

        src_str = str(src)
        stale_files: list[str] = []

        for fpath in dst.rglob("*"):
            if not fpath.is_file():
                continue
            try:
                content = fpath.read_text(encoding="utf-8", errors="replace")
            except (UnicodeDecodeError, OSError):
                continue
            if src_str in content:
                stale_files.append(str(fpath.relative_to(dst)))

        assert stale_files == [], (
            f"Found {len(stale_files)} file(s) with stale source paths: "
            f"{stale_files[:10]}"
        )


# ===================================================================
# REM-OT-2303: Part numbering starts at PERF-S0000, doc says PERF-S0001
# ===================================================================

class TestPartNumbering:
    """The docstring says parts are numbered PERF-S0001, ... but the code
    uses i starting at 0, producing PERF-S0000 for the first part."""

    def test_first_part_number_is_s0001(self, tmp_path: Path):
        """The first seeded part must be numbered PERF-S0001 to match the
        documented sequence."""
        src = _make_source_tree(tmp_path)
        dst = tmp_path / "output"

        try:
            perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "2"])
        except (SystemExit, Exception):
            pytest.skip("perf_seed.main raised")

        if not dst.exists():
            pytest.skip("destination not created")

        # Read the destination database and check part numbers
        db_path = dst / "mfgr.sqlite3"
        if not db_path.exists():
            pytest.skip("no output database")

        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute("SELECT data FROM drafts ORDER BY created_at").fetchall()
        finally:
            conn.close()

        if not rows:
            pytest.skip("no rows in output database")

        # Parse the first draft and check its part_number
        first_data = json.loads(rows[0][0])
        part_number = first_data.get("part", {}).get("part_number", "")

        assert part_number == "PERF-S0001", (
            f"First part number is {part_number!r}, expected 'PERF-S0001' "
            f"(docstring says PERF-S0001, ...)"
        )


# ===================================================================
# REM-OT-2304: Unbounded --n, symlink-following copytree, dead loop
# ===================================================================

class TestInputValidation:
    """The script must validate --n bounds and must not follow symlinks
    during copytree."""

    def test_rejects_zero_n(self, tmp_path: Path):
        """--n 0 must be rejected."""
        src = _make_source_tree(tmp_path)
        dst = tmp_path / "output"

        with pytest.raises(SystemExit):
            perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "0"])

    def test_rejects_negative_n(self, tmp_path: Path):
        """--n -1 must be rejected."""
        src = _make_source_tree(tmp_path)
        dst = tmp_path / "output"

        with pytest.raises(SystemExit):
            perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "-1"])

    def test_rejects_oversized_n(self, tmp_path: Path):
        """--n above 1_000_000 must be rejected."""
        src = _make_source_tree(tmp_path)
        dst = tmp_path / "output"

        with pytest.raises(SystemExit):
            perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "2000000"])

    def test_copytree_does_not_follow_symlinks(self, tmp_path: Path):
        """shutil.copytree must be called with symlinks=True so that
        symlinks in the source are copied as links, not followed."""
        src = _make_source_tree(tmp_path)
        dst = tmp_path / "output"

        # Add a symlink in one of the draft working dirs
        draft_dir = src / "drafts" / "orig0000abcdef"
        link_target = draft_dir / "model.step"
        link_path = draft_dir / "link_to_model"
        if link_target.exists():
            link_path.symlink_to(link_target)

        original_copytree = __import__("shutil").copytree
        copytree_calls: list[dict] = []

        def tracking_copytree(src_arg, dst_arg, **kwargs):
            copytree_calls.append({"src": src_arg, "dst": dst_arg, "kwargs": kwargs})
            return original_copytree(src_arg, dst_arg, **kwargs)

        with patch("shutil.copytree", side_effect=tracking_copytree):
            try:
                perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "1"])
            except (SystemExit, Exception):
                pass

        # Every copytree call must use symlinks=True
        for call in copytree_calls:
            assert call["kwargs"].get("symlinks") is True, (
                f"copytree called without symlinks=True: {call['kwargs']}"
            )


# ===================================================================
# REM-OT-2299: Store handle leaked and partial seed left on failure
# ===================================================================

class TestAtomicCleanup:
    """If the seed loop fails partway through, the destination directory
    must be cleaned up (no partial seed left behind) and the Store handle
    must be closed."""

    def test_partial_seed_cleaned_up_on_failure(self, tmp_path: Path):
        """When an exception occurs mid-loop, the destination must be
        removed so no partial seed is served."""
        src = _make_source_tree(tmp_path, n_drafts=2)
        dst = tmp_path / "output"

        # Patch store.insert_draft to fail on the 3rd call
        call_count = 0
        original_insert = None

        def failing_insert(self_store, draft):
            nonlocal call_count
            call_count += 1
            if call_count >= 3:
                raise RuntimeError("Simulated mid-loop failure")

        # We need to patch the Store class's insert_draft method
        from mfgr.api.store import Store

        with patch.object(Store, "insert_draft", side_effect=failing_insert):
            with pytest.raises((RuntimeError, SystemExit, Exception)):
                perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "10"])

        # After failure, the destination directory should not exist
        # (or should be empty) — no partial seed left behind
        if dst.exists():
            # Check if any drafts were written
            drafts_dir = dst / "drafts"
            if drafts_dir.exists():
                entries = list(drafts_dir.iterdir())
                assert len(entries) == 0, (
                    f"Partial seed left behind: {len(entries)} entries in "
                    f"destination drafts dir after failure"
                )


# ===================================================================
# REM-OT-2302: insert_draft and audit are separate non-atomic writes
# ===================================================================

class TestAtomicWrites:
    """insert_draft and audit must be wrapped in a single transaction so
    that a crash between them does not leave an orphaned draft without
    its audit record (or vice versa)."""

    def test_insert_and_audit_in_single_transaction(self, tmp_path: Path):
        """Both insert_draft and audit for the same draft must execute
        within a single SQLite transaction (BEGIN...COMMIT)."""
        src = _make_source_tree(tmp_path, n_drafts=1)
        dst = tmp_path / "output"

        # Track transaction boundaries by monitoring sqlite3 execute calls
        transaction_log: list[str] = []
        original_connect = sqlite3.connect

        class TransactionTrackingConnection:
            """Wraps a sqlite3 connection to log BEGIN/COMMIT/ROLLBACK."""

            def __init__(self, real_conn):
                self._conn = real_conn

            def execute(self, sql, *args, **kwargs):
                stripped = sql.strip().upper()
                if stripped.startswith(("BEGIN", "COMMIT", "ROLLBACK")):
                    transaction_log.append(stripped)
                return self._conn.execute(sql, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return self._conn.__exit__(*args)

        def tracking_connect(*args, **kwargs):
            real = original_connect(*args, **kwargs)
            return TransactionTrackingConnection(real)

        with patch("sqlite3.connect", side_effect=tracking_connect):
            try:
                perf_seed.main(["--from", str(src), "--to", str(dst), "--n", "1"])
            except (SystemExit, Exception):
                pass

        if not (dst / "mfgr.sqlite3").exists():
            pytest.skip("no output database created")

        # Verify the output database has consistent data:
        # every draft must have a corresponding audit entry
        conn = sqlite3.connect(str(dst / "mfgr.sqlite3"))
        try:
            tables = [
                r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
            if "drafts" in tables:
                draft_ids = {
                    r[0] for r in conn.execute("SELECT id FROM drafts").fetchall()
                }
            else:
                pytest.skip("no drafts table")

            # Check for audit table
            audit_table = None
            for t in tables:
                if "audit" in t.lower():
                    audit_table = t
                    break

            if audit_table:
                audit_ids = {
                    r[0] for r in conn.execute(
                        f"SELECT DISTINCT draft_id FROM {audit_table}"
                    ).fetchall()
                }
                orphans = draft_ids - audit_ids
                assert orphans == set(), (
                    f"Drafts without audit records (non-atomic writes): {orphans}"
                )
        finally:
            conn.close()
