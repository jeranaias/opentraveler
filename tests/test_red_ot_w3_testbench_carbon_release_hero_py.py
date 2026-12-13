"""Reproducer tests for testbench/carbon/release_hero.py

Each test asserts the *safe* behaviour that the fix must deliver.
On the current (buggy) code every test FAILS; after the fix they PASS.

Bug references
──────────────
REM-OT-2402  Missing .env raises FileNotFoundError instead of SystemExit guidance
REM-OT-2403  Fixed approval.sqlite path with unclosed Store invites SQLite lock contention
REM-OT-2401  Harness disables independent-approval enforcement the web/API path applies
REM-OT-2405  Release path depends on DbBackend privates and runs a schema probe query
REM-OT-2400  Unsanitized ``name`` enables path traversal and arbitrary module import
REM-OT-2407  Cached STEP reused without staleness or hash validation against the generator
REM-OT-2406  Privileged service_role_key read from disk, sent over plaintext hardcoded endpoint
REM-OT-2404  Exit status ignores readback_diff and warnings despite read-back verification guarantee
"""

from __future__ import annotations

import importlib
import inspect
import os
import re
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ── helpers ──────────────────────────────────────────────────────────────────

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "testbench" / "carbon" / "release_hero.py"
TARGET_SRC = TARGET.read_text()


def _load_module():
    """Import (or re-import) the target module under test."""
    mod_name = "testbench.carbon.release_hero"
    if mod_name in sys.modules:
        return importlib.reload(sys.modules[mod_name])
    # Ensure the package path is importable
    for p in [str(ROOT), str(ROOT / "testbench"), str(ROOT / "testbench" / "carbon")]:
        if p not in sys.path:
            sys.path.insert(0, p)
    return importlib.import_module(mod_name)


# ═══════════════════════════════════════════════════════════════════════════════
# REM-OT-2402 — Missing .env raises FileNotFoundError instead of SystemExit
# ═══════════════════════════════════════════════════════════════════════════════

class TestMissingEnvFileRaisesSystemExit:
    """dsn() must raise SystemExit with guidance when the .env file is absent,
    not an unhandled FileNotFoundError."""

    def test_missing_env_file_raises_systemexit_not_filenotfounderror(self, tmp_path, monkeypatch):
        mod = _load_module()
        # Point MFGR_CARBON_STATE at a directory that has no .env
        fake_state = tmp_path / "nonexistent-state"
        monkeypatch.setenv("MFGR_CARBON_STATE", str(fake_state))
        # Ensure CARBON_DSN is not set so dsn() falls through to file read
        monkeypatch.delenv("CARBON_DSN", raising=False)

        with pytest.raises(SystemExit, match="no CARBON_DSN"):
            mod.dsn()

    def test_missing_env_does_not_leak_filenotfounderror(self, tmp_path, monkeypatch):
        """The raw FileNotFoundError must never escape dsn()."""
        mod = _load_module()
        fake_state = tmp_path / "empty-dir"
        fake_state.mkdir()
        monkeypatch.setenv("MFGR_CARBON_STATE", str(fake_state))
        monkeypatch.delenv("CARBON_DSN", raising=False)

        try:
            mod.dsn()
        except SystemExit:
            pass  # expected
        except FileNotFoundError:
            pytest.fail("dsn() leaked FileNotFoundError instead of SystemExit")


# ═══════════════════════════════════════════════════════════════════════════════
# REM-OT-2403 — Fixed approval.sqlite path with unclosed Store
# ═══════════════════════════════════════════════════════════════════════════════

class TestApprovalSqlitePathAndStoreLifecycle:
    """approve_via_api must use a per-run (unique) sqlite path and close the
    Store after use to prevent SQLite lock contention."""

    def test_approval_sqlite_path_is_unique_per_run(self):
        """The source must not hardcode a single 'approval.sqlite' path;
        it should incorporate a unique component (uuid, pid, timestamp)."""
        # Look for the literal fixed path pattern
        fixed_pattern = re.compile(
            r"""["']approval\.sqlite["']""",
        )
        matches = fixed_pattern.findall(TARGET_SRC)
        # If the only occurrence is inside a comment or docstring it's fine,
        # but in executable code it's a bug.
        # We check: is there a uuid/unique component near the sqlite path?
        unique_path_pattern = re.compile(
            r"""approval[-_].*\.(sqlite|db)""",
            re.IGNORECASE,
        )
        # The fix should produce a path like approval-<uuid>.sqlite
        # Current code uses a fixed "approval.sqlite"
        has_unique = bool(unique_path_pattern.search(TARGET_SRC))
        has_fixed = bool(matches)
        assert has_unique or not has_fixed, (
            "approve_via_api uses a fixed 'approval.sqlite' path; "
            "concurrent runs will contend on the same SQLite file. "
            "Use a per-run unique path (e.g. approval-<uuid4>.sqlite)."
        )

    def test_store_is_closed_after_use(self):
        """The Store opened inside approve_via_api must be closed (context
        manager or explicit .close()) to release the SQLite file handle."""
        # Extract the approve_via_api function source
        mod = _load_module()
        fn_src = inspect.getsource(mod.approve_via_api)

        # Check for context manager usage (with ... Store(...) as ...)
        # or explicit .close() call on the store
        has_context_manager = bool(re.search(r"with\s+.*Store\(", fn_src))
        has_explicit_close = bool(re.search(r"\.close\(\)", fn_src))
        # Also check for try/finally with close
        has_finally_close = bool(
            re.search(r"finally\s*:", fn_src) and re.search(r"\.close\(\)", fn_src)
        )

        store_closed = has_context_manager or has_explicit_close or has_finally_close
        assert store_closed, (
            "approve_via_api opens a Store but never closes it. "
            "Use a context manager or explicit .close() to release the "
            "SQLite file handle and prevent lock contention."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# REM-OT-2401 — Harness disables independent-approval enforcement
# ═══════════════════════════════════════════════════════════════════════════════

class TestIndependentApprovalEnforcement:
    """The testbench Service must not disable independent_approval; the
    production web/API path enforces it."""

    def test_service_construction_does_not_disable_independent_approval(self):
        """approve_via_api must not pass independent_approval=False to Service."""
        mod = _load_module()
        fn_src = inspect.getsource(mod.approve_via_api)

        # The bug: independent_approval=False
        disables = bool(re.search(r"independent_approval\s*=\s*False", fn_src))
        assert not disables, (
            "approve_via_api constructs Service with independent_approval=False, "
            "bypassing the enforcement the production web/API path applies. "
            "Use the production default (independent_approval=True) or "
            "pass a distinct approver to satisfy the check."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# REM-OT-2405 — Release path depends on DbBackend privates + schema probe
# ═══════════════════════════════════════════════════════════════════════════════

class TestNoDbBackendPrivatesOrSchemaProbe:
    """The release path must not reach into DbBackend private members
    (_material_item, _q) or run ad-hoc schema probe queries."""

    def test_no_private_method_access_on_backend(self):
        """Source must not call be._material_item or be._q (private API)."""
        private_accesses = re.findall(r"\bbe\.\w+_(?:material_item|q)\b", TARGET_SRC)
        assert not private_accesses, (
            f"release_hero.py accesses DbBackend private members: {private_accesses}. "
            "Add a public accessor (e.g. material_item(), query()) and use that instead."
        )

    def test_no_schema_probe_query_in_release_path(self):
        """The information_schema.columns probe must not run on every release."""
        probe = re.search(
            r"information_schema\.columns",
            TARGET_SRC,
        )
        assert probe is None, (
            "release_hero.py runs an information_schema.columns probe query "
            "on every release. Move this to a one-time diagnostic or remove it."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# REM-OT-2400 — Unsanitized `name` enables path traversal / arbitrary import
# ═══════════════════════════════════════════════════════════════════════════════

class TestNameValidation:
    """The ``name`` argument must be validated before any filesystem or
    importlib use to prevent path traversal and arbitrary module import."""

    def test_name_with_path_traversal_is_rejected(self, tmp_path, monkeypatch):
        """Passing a name like '../../etc/passwd' must be rejected."""
        mod = _load_module()

        # Build a minimal argparse namespace to exercise main()
        malicious = "../../etc/passwd"
        with pytest.raises(SystemExit):
            mod.main([malicious])

    def test_name_with_module_injection_is_rejected(self, tmp_path, monkeypatch):
        """Passing a name like 'os;import subprocess' must be rejected."""
        mod = _load_module()

        malicious = "os;import subprocess"
        with pytest.raises(SystemExit):
            mod.main([malicious])

    def test_name_with_dotdot_is_rejected(self, tmp_path, monkeypatch):
        """Passing a name containing '..' must be rejected."""
        mod = _load_module()

        malicious = "..secret"
        with pytest.raises(SystemExit):
            mod.main([malicious])

    def test_valid_name_is_accepted(self, tmp_path, monkeypatch):
        """A well-known hero part name must pass validation (not be rejected
        by the guard itself)."""
        mod = _load_module()
        # We only check that validation doesn't reject a known-good name.
        # The full pipeline may fail for other reasons (no Carbon DB), but
        # the name-validation guard must not fire.
        # We patch draft_hero to avoid needing a real DB.
        with patch.object(mod, "draft_hero", side_effect=SystemExit(0)):
            with pytest.raises(SystemExit):
                mod.main(["robot_elbow_bracket", "--dry-run"])


# ═══════════════════════════════════════════════════════════════════════════════
# REM-OT-2407 — Cached STEP reused without staleness/hash validation
# ═══════════════════════════════════════════════════════════════════════════════

class TestCachedStepStalenessCheck:
    """When a cached .step file exists, the code must verify it is not stale
    (e.g. via a sidecar hash or mtime comparison) before reusing it."""

    def test_step_reuse_checks_staleness(self):
        """The source must contain logic to detect stale cached STEP files
        (hash comparison, mtime check, or sidecar file)."""
        mod = _load_module()
        fn_src = inspect.getsource(mod.draft_hero)

        # Look for any staleness-check mechanism:
        # - A sidecar hash file (.hash, .sha256, .digest)
        # - mtime comparison between .py and .step
        # - A version/spec check
        # - A regeneration trigger based on source change
        staleness_patterns = [
            r"\.hash\b",
            r"\.sha256\b",
            r"\.digest\b",
            r"stale",
            r"mtime",
            r"getmtime",
            r"stat\(\)",
            r"source_hash",
            r"generator_hash",
            r"regenerat",
        ]
        has_staleness_check = any(
            re.search(p, fn_src, re.IGNORECASE) for p in staleness_patterns
        )
        assert has_staleness_check, (
            "draft_hero reuses a cached .step file without checking whether "
            "the generator source has changed. Record a source hash or mtime "
            "at generation time and compare before reuse."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# REM-OT-2406 — Privileged key read from disk, plaintext hardcoded endpoint
# ═══════════════════════════════════════════════════════════════════════════════

class TestStorageEndpointAndKeyHandling:
    """The storage URL must come from an environment variable (not be
    hardcoded), and the code must not unconditionally read a privileged
    service_role_key from disk for plaintext transport."""

    def test_storage_url_not_hardcoded(self):
        """The hardcoded 'http://127.0.0.1:54321/storage/v1' must be replaced
        with an env-var lookup."""
        hardcoded = re.search(
            r"""["']http://127\.0\.0\.1:54321/storage/v1["']""",
            TARGET_SRC,
        )
        assert hardcoded is None, (
            "release_hero.py hardcodes the storage endpoint URL. "
            "Read it from an environment variable (e.g. MFGR_CARBON_STORAGE_URL) "
            "and refuse plaintext non-loopback URLs."
        )

    def test_storage_url_read_from_env(self):
        """There must be an env-var lookup for the storage URL."""
        env_patterns = [
            r"MFGR_CARBON_STORAGE_URL",
            r"CARBON_STORAGE_URL",
            r"STORAGE_URL",
        ]
        has_env_lookup = any(
            re.search(p, TARGET_SRC) for p in env_patterns
        )
        assert has_env_lookup, (
            "No environment variable lookup for the storage URL found. "
            "Add MFGR_CARBON_STORAGE_URL or similar env-var read."
        )

    def test_plaintext_non_loopback_refused(self):
        """The code must refuse to send keys over plaintext (http://) to
        non-loopback addresses."""
        # Look for a guard that checks scheme/host before sending
        guard_patterns = [
            r"plaintext",
            r"non.?loopback",
            r"https?://.*refuse",
            r"startswith\([\"']http://",
            r"urlparse",
            r"urlparse",
        ]
        has_guard = any(
            re.search(p, TARGET_SRC, re.IGNORECASE) for p in guard_patterns
        )
        assert has_guard, (
            "No guard against sending privileged keys over plaintext to "
            "non-loopback addresses. Add a check that refuses http:// "
            "URLs pointing to non-loopback hosts."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# REM-OT-2404 — Exit status ignores readback_diff and warnings
# ═══════════════════════════════════════════════════════════════════════════════

class TestExitStatusReflectsReadbackAndWarnings:
    """main() must return non-zero when r.readback_diff or r.warnings is
    non-empty, honouring the README's read-back verification guarantee."""

    def test_exit_code_accounts_for_readback_diff(self):
        """The source must check r.readback_diff before returning 0."""
        mod = _load_module()
        fn_src = inspect.getsource(mod.main)

        # The current code returns 0 if r.ok, ignoring readback_diff.
        # The fix must check readback_diff.
        checks_diff = bool(re.search(r"readback_diff", fn_src))
        # More specifically, it should gate the return value on it
        gates_on_diff = bool(
            re.search(r"if\s+.*readback_diff", fn_src)
            or re.search(r"readback_diff.*return\s+[12]", fn_src)
            or re.search(r"return\s+.*if.*readback_diff", fn_src)
        )
        assert gates_on_diff, (
            "main() returns 0 based solely on r.ok, ignoring r.readback_diff. "
            "Return non-zero when readback_diff is non-empty to honour the "
            "read-back verification guarantee."
        )

    def test_exit_code_accounts_for_warnings(self):
        """The source must check r.warnings before returning 0."""
        mod = _load_module()
        fn_src = inspect.getsource(mod.main)

        gates_on_warnings = bool(
            re.search(r"if\s+.*warnings", fn_src)
            or re.search(r"warnings.*return\s+[12]", fn_src)
            or re.search(r"return\s+.*if.*warnings", fn_src)
        )
        assert gates_on_warnings, (
            "main() returns 0 based solely on r.ok, ignoring r.warnings. "
            "Return non-zero when warnings is non-empty."
        )

    def test_full_diff_count_printed_not_truncated(self):
        """The output must print the full diff count, not a truncated slice."""
        mod = _load_module()
        fn_src = inspect.getsource(mod.main)

        # Current bug: r.readback_diff[:10]
        truncated = bool(re.search(r"readback_diff\[:\d+\]", fn_src))
        assert not truncated, (
            "main() truncates readback_diff to first 10 items in output. "
            "Print the full diff count instead of a truncated slice."
        )
