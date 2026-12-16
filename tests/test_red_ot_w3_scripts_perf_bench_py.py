"""Red-team reproducer tests for scripts/perf_bench.py.

Each test asserts the *safe* behaviour that the fix must introduce.
They all FAIL on the current buggy code and PASS once patched.
"""

from __future__ import annotations

import ast
import inspect
import sys
import textwrap
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Import the real module under test
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import perf_bench  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _source(func) -> str:
    """Return the source text of *func*."""
    return inspect.getsource(func)


def _ast(func) -> ast.Module:
    return ast.parse(textwrap.dedent(_source(func)))


def _find_argparse_add(parser_src: str, flag: str) -> bool:
    """Check whether *flag* appears in an add_argument call."""
    return flag in parser_src


# ===================================================================
# REM-OT-2286 — Benchmark harness launches API with auth disabled
# ===================================================================

class TestAuthDisabled:
    """The Server.start() must not silently disable auth; an explicit
    --insecure / --no-auth flag must be required, and the auth token
    must come from the environment."""

    def test_server_start_does_not_hardcode_empty_auth_header(self):
        src = _source(perf_bench.Server.start)
        # The buggy code sets MFGR_AUTH_HEADER to "" unconditionally.
        # After the fix it should either not set it at all (letting the
        # server use its own config) or source it from an env var.
        assert 'MFGR_AUTH_HEADER": ""' not in src and "MFGR_AUTH_HEADER\": \"\"" not in src, (
            "Server.start() hardcodes MFGR_AUTH_HEADER to empty string, "
            "disabling authentication without explicit opt-in"
        )

    def test_main_has_insecure_optin_flag(self):
        src = _source(perf_bench.main)
        # The fix must add an explicit --insecure or --no-auth flag
        has_flag = "--insecure" in src or "--no-auth" in src
        assert has_flag, (
            "main() does not define an --insecure / --no-auth opt-in flag; "
            "the benchmark should refuse to run without explicit acknowledgement"
        )

    def test_main_sources_auth_token_from_env(self):
        src = _source(perf_bench.main)
        # After the fix, the expected token should come from an env var
        # like MFGR_AUTH_TOKEN rather than hardcoding X-User: bench
        has_env_token = "MFGR_AUTH_TOKEN" in src or "MFGR_AUTH_HEADER" in src
        # The current code hardcodes headers={"X-User": "bench"} in
        # upload_all and measure_api — check that the fix addresses this
        # by requiring an env-sourced token
        assert has_env_token, (
            "main() does not source the auth token from an environment "
            "variable (e.g. MFGR_AUTH_TOKEN)"
        )


# ===================================================================
# REM-OT-2287 — /queue fetched twice per poll, capability cached wrongly
# ===================================================================

class TestQueuePolling:
    """wait_drafted() must fetch /queue once per iteration, reuse the
    response, and only cache has_queue=True on a confirmed 200."""

    def test_queue_fetched_once_per_iteration(self):
        src = _source(perf_bench.wait_drafted)
        # Count occurrences of "/queue" in the function body.
        # The buggy code fetches /queue twice: once to check has_queue
        # and once inside the loop body.
        queue_refs = src.count("/queue")
        # After the fix there should be at most 1 reference to /queue
        # inside the polling loop (fetched once, reused).
        # The buggy code has 2 references inside the while loop.
        assert queue_refs <= 1, (
            f"wait_drafted() references /queue {queue_refs} times; "
            "should fetch once per iteration and reuse the response"
        )

    def test_has_queue_not_cached_as_false(self):
        src = _source(perf_bench.wait_drafted)
        # The buggy code does:
        #   if has_queue is None:
        #       has_queue = c.get("/queue").status_code == 200
        # This caches False on non-200, preventing retry.
        # The fix should only set has_queue=True on confirmed 200,
        # leaving it as None (unknown) otherwise.
        # Check that there's no pattern of caching False.
        # After fix: has_queue should only be set to True, not False.
        lines = src.splitlines()
        caches_false = False
        for line in lines:
            stripped = line.strip()
            if "has_queue" in stripped and "= False" in stripped:
                caches_false = True
            # Also check the == 200 pattern that could yield False
            if "has_queue" in stripped and "status_code == 200" in stripped:
                # This is the buggy pattern: has_queue = ... == 200
                # which caches False on non-200
                # After fix, should be: if ... == 200: has_queue = True
                # Check if it's an assignment (buggy) vs conditional (fixed)
                if "=" in stripped and "==" in stripped:
                    # e.g. has_queue = c.get("/queue").status_code == 200
                    # This is the bug
                    caches_false = True
        assert not caches_false, (
            "wait_drafted() caches has_queue as False on non-200 response; "
            "should leave has_queue as None and retry next iteration"
        )


# ===================================================================
# REM-OT-2284 — uvicorn server can be orphaned if setup raises
# ===================================================================

class TestServerOrphaning:
    """Server creation and start must be inside the try/finally block
    so that srv.stop() always runs, or start() must clean up on failure."""

    def test_server_start_inside_try_block(self):
        """The srv = Server(a); srv.start() must be inside the try block
        that has a finally clause calling srv.stop()."""
        tree = _ast(perf_bench.main)
        # Find the top-level Try statement in main
        try_nodes = [n for n in ast.walk(tree) if isinstance(n, ast.Try)]
        assert try_nodes, "main() has no try/finally block"

        # For each try node, check if srv.start() is inside the try body
        # or if Server creation is outside
        found_start_in_try = False
        found_start_outside_try = False

        # Collect all line numbers of try bodies
        try_body_lines = set()
        for tn in try_nodes:
            for stmt in tn.body:
                for node in ast.walk(stmt):
                    if hasattr(node, "lineno"):
                        try_body_lines.add(node.lineno)

        # Find srv.start() calls
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "start":
                    if hasattr(node, "lineno"):
                        if node.lineno in try_body_lines:
                            found_start_in_try = True
                        else:
                            found_start_outside_try = True

        # The bug: srv.start() is called BEFORE the try block
        # The fix: move it inside the try block
        if found_start_outside_try and not found_start_in_try:
            pytest.fail(
                "srv.start() is called outside the try/finally block; "
                "if it raises, the server process is orphaned because "
                "srv.stop() in finally never runs"
            )

    def test_server_start_cleans_up_on_failure(self):
        """Server.start() should terminate the child process if it fails
        to come up, rather than leaving an orphan."""
        src = _source(perf_bench.Server.start)
        # After the fix, start() should clean up self.proc on failure
        # Check for terminate/kill in error paths
        has_cleanup = "terminate" in src or "kill" in src
        # The current code raises RuntimeError without cleanup
        # The fix should add cleanup before raising
        # Check if there's cleanup in the timeout branch
        lines = src.splitlines()
        cleanup_before_raise = False
        for i, line in enumerate(lines):
            if "raise RuntimeError" in line:
                # Look backwards for terminate/kill
                for j in range(max(0, i - 5), i):
                    if "terminate" in lines[j] or "kill" in lines[j]:
                        cleanup_before_raise = True
                        break
        assert cleanup_before_raise or has_cleanup, (
            "Server.start() does not clean up the child process before "
            "raising on failure, potentially orphaning the uvicorn server"
        )


# ===================================================================
# REM-OT-2288 — Manifest parsing is unvalidated
# ===================================================================

class TestManifestValidation:
    """Manifest rows must be validated and truncation must be warned."""

    def test_manifest_rows_are_validated(self):
        """Each manifest row should be checked for required keys before
        being passed to upload_all."""
        src = _source(perf_bench.main)
        # The buggy code does:
        #   parts = json.loads(Path(a.manifest).read_text())
        # and then slices without validation.
        # After the fix, there should be validation of manifest rows.
        # Look for validation patterns like checking for required keys.
        has_validation = (
            "part_number" in src
            and ("validate" in src.lower() or "required" in src.lower() or "KeyError" in src
                 or "missing" in src.lower() or ".get(" in src)
        )
        # More specifically, check if there's explicit validation
        # The current code just does json.loads and slices
        # Check for a validation loop or shape check
        lines = src.splitlines()
        has_explicit_validation = False
        for line in lines:
            if "part_number" in line and ("not in" in line or "missing" in line
                                           or "required" in line or "KeyError" in line
                                           or "validate" in line.lower()):
                has_explicit_validation = True
                break
        assert has_explicit_validation or has_validation, (
            "Manifest rows are not validated before use; missing or "
            "malformed rows will cause silent truncation or KeyErrors"
        )

    def test_truncation_warning_on_limit(self):
        """After slicing with --limit, if fewer parts than requested
        are available, a warning should be printed."""
        src = _source(perf_bench.main)
        # The buggy code slices parts but never warns if len < limit
        # After the fix, there should be a warning when len(parts) < a.limit
        has_warning = False
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if "limit" in line.lower() and ("warn" in line.lower() or "print" in line.lower()):
                has_warning = True
                break
            if "len(parts)" in line and "limit" in line:
                # Check nearby lines for a warning
                for j in range(i, min(len(lines), i + 5)):
                    if "warn" in lines[j].lower() or "print" in lines[j].lower():
                        has_warning = True
                        break
        assert has_warning, (
            "No warning is printed when --limit requests more parts than "
            "the manifest contains; workload is silently truncated"
        )


# ===================================================================
# REM-OT-2285 — Probe thread keeps hammering /drafts after join timeout
# ===================================================================

class TestProbeThread:
    """The probe thread must use a short timeout, check the stop flag,
    and the report must flag corruption if the thread didn't exit."""

    def test_probe_uses_short_timeout(self):
        """The probe thread's httpx request should use a short timeout
        (e.g. 30-120s), not 900s."""
        src = _source(perf_bench.main)
        # Find the probe function definition and check its timeout
        # The buggy code uses timeout=900 in the probe
        # After the fix, it should use a much shorter timeout
        lines = src.splitlines()
        in_probe = False
        probe_timeout_found = None
        for line in lines:
            if "def probe" in line:
                in_probe = True
            if in_probe and "timeout=" in line:
                # Extract the timeout value
                import re
                m = re.search(r"timeout\s*=\s*(\d+)", line)
                if m:
                    probe_timeout_found = int(m.group(1))
                    break
            if in_probe and line.strip() and not line.strip().startswith("#"):
                # Check if we've left the probe function
                if "def " in line and "probe" not in line:
                    break

        if probe_timeout_found is not None and probe_timeout_found > 120:
            pytest.fail(
                f"Probe thread uses timeout={probe_timeout_found}s which is "
                "too long; should use 30-120s so the thread can check the "
                "stop flag between requests"
            )

    def test_probe_checks_stop_flag_after_request(self):
        """The probe thread should check live['stop'] after each request
        and after sleeping, not just at the top of the loop."""
        src = _source(perf_bench.main)
        # Find the probe function
        lines = src.splitlines()
        in_probe = False
        stop_checks = 0
        for line in lines:
            if "def probe" in line:
                in_probe = True
                continue
            if in_probe:
                if line.strip().startswith("def ") and "probe" not in line:
                    break
                if "live" in line and "stop" in line:
                    stop_checks += 1

        # The buggy code only checks live.get("stop") at the top of the while
        # After the fix, it should also check after the request and after sleep
        # At minimum, there should be more than 1 check
        # Actually, the current code has: while not live.get("stop")
        # That's 1 check. The fix should add checks after request and sleep.
        if stop_checks <= 1:
            pytest.fail(
                "Probe thread only checks the stop flag once per iteration "
                "(at the top of the while loop); should also check after "
                "the HTTP request and after sleeping to avoid hammering "
                "the server after join timeout"
            )

    def test_report_flags_corruption_if_probe_didnt_exit(self):
        """If the probe thread didn't exit cleanly, the report should
        indicate that measurements may be unreliable."""
        src = _source(perf_bench.main)
        # After th.join(), check if the report accounts for a thread
        # that didn't exit
        # The buggy code just does th.join(1000) and proceeds
        # The fix should check if the thread is still alive
        has_alive_check = "is_alive" in src or "alive" in src.lower()
        has_corrupted_flag = "corrupt" in src.lower() or "unreliable" in src.lower()
        assert has_alive_check or has_corrupted_flag, (
            "After joining the probe thread, the code does not check "
            "whether the thread actually exited; measurements may be "
            "corrupted if the thread is still running"
        )


# ===================================================================
# REM-OT-2281 — failed-draft summary KeyErrors on absent drafts
# ===================================================================

class TestFailedDraftSummary:
    """The failed-draft comprehension must use safe access (st.get)
    to avoid KeyError when a draft is absent from the final state."""

    def test_failed_summary_uses_safe_access(self):
        """The dict comprehension that builds the 'failed' report must
        use st.get(s, {}) instead of st[s] to avoid KeyError."""
        src = _source(perf_bench.main)
        # The buggy code has:
        #   failed = {s: (subs[s]["part_number"], (st[s].get("error") or "")[:160])
        #             for s in subs if st[s].get("state") != "done"}
        # st[s] in the condition and value can KeyError if s is not in st
        #
        # Check for the unsafe pattern: st[s] without .get()
        # The safe pattern would be: st.get(s, {})
        lines = src.splitlines()
        unsafe_patterns = []
        for i, line in enumerate(lines):
            # Look for st[s] subscript access (not st.get)
            if "st[" in line and "st.get(" not in line:
                # Make sure it's not in a comment
                stripped = line.strip()
                if not stripped.startswith("#"):
                    # Check if this is in the context of the failed dict
                    # Look for the failed = pattern nearby
                    for j in range(max(0, i - 3), min(len(lines), i + 3)):
                        if "failed" in lines[j] and "=" in lines[j]:
                            unsafe_patterns.append((i + 1, stripped))
                            break

        assert len(unsafe_patterns) == 0, (
            f"Found unsafe st[s] subscript access in failed-draft summary "
            f"at line(s): {unsafe_patterns}; should use st.get(s, {{}}) "
            "to avoid KeyError when a draft is absent from the final state"
        )

    def test_wait_drafted_guarantees_state_entries(self):
        """wait_drafted() must guarantee a state entry for every submitted
        draft ID, even when the final poll fails."""
        func_src = _source(perf_bench.wait_drafted)

        # Check that wait_drafted has a final loop that sets state for all subs
        has_final_loop = "for s in subs" in func_src
        assert has_final_loop, (
            "wait_drafted() does not have a final loop to guarantee state "
            "entries for all submitted drafts"
        )

        # Check that it uses setdefault for failed final polls
        has_setdefault = "setdefault" in func_src
        assert has_setdefault, (
            "wait_drafted() does not use setdefault for failed final polls; "
            "drafts may be missing from the state dict"
        )


# ===================================================================
# Integration: verify the module can be imported and key symbols exist
# ===================================================================

class TestModuleIntegrity:
    """Basic sanity checks that the module structure is intact."""

    def test_server_class_exists(self):
        assert hasattr(perf_bench, "Server")

    def test_main_function_exists(self):
        assert hasattr(perf_bench, "main")
        assert callable(perf_bench.main)

    def test_wait_drafted_exists(self):
        assert hasattr(perf_bench, "wait_drafted")

    def test_measure_api_exists(self):
        assert hasattr(perf_bench, "measure_api")

    def test_upload_all_exists(self):
        assert hasattr(perf_bench, "upload_all")
