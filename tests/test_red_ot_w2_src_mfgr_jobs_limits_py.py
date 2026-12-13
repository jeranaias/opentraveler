"""
Reproducer tests for resource-limit bugs in src/mfgr/jobs/limits.py.

Each test asserts the *expected safe* behaviour so that it FAILS on the
current buggy code and PASSES once the fix lands.

Covers:
  REM-OT-1408  Job handle leaked on post-CreateJobObject failure paths
  REM-OT-1409  Overly broad PROCESS_ALL_ACCESS in OpenProcess
  REM-OT-1410  PID-reuse TOCTOU before AssignProcessToJobObject
  REM-OT-1411  RLIMIT_AS caps address space, not resident memory
  REM-OT-1412  Peak metric mixes commit-charge with working-set semantics
  REM-OT-1413  psapi DLL reloaded on every rss_mb() call
  REM-OT-1414  PR_SET_PDEATHSIG return value ignored
  REM-OT-1415  VmRSS parse can raise IndexError/ValueError
"""

from __future__ import annotations

import ctypes
import inspect
import os
import signal
import sys
import textwrap
from pathlib import Path
from unittest import mock

import pytest

# ---------------------------------------------------------------------------
# Import the real module under test
# ---------------------------------------------------------------------------
import mfgr.jobs.limits as limits_mod
from mfgr.jobs.limits import PRIORITIES, rss_mb, WorkerJob

# Read the real source once for static-analysis tests
_SRC = Path(inspect.getfile(limits_mod)).read_text(encoding="utf-8")


# ===================================================================
# REM-OT-1408 — Job handle leaked on post-CreateJobObject failure
# ===================================================================
@pytest.mark.skipif(os.name != "nt", reason="Windows job-object path only")
class TestJobHandleLeak:
    """After CreateJobObjectW succeeds, every subsequent failure must close
    the job handle so it is not leaked."""

    def test_source_closes_job_on_failure_path(self):
        """The WorkerJob.__init__ body must contain cleanup that closes the
        local ``job`` handle when ``self.handle`` was never assigned."""
        # Extract the __init__ body of WorkerJob
        src = _SRC
        # Look for a pattern where the local 'job' variable is closed in an
        # except or finally block when self.handle is still None.
        # The fix should have something like:
        #   if job is not None and self.handle is None: _k32.CloseHandle(job)
        # or a try/finally that closes job on failure.
        has_cleanup = (
            "self.handle is None" in src and "CloseHandle" in src
        ) or (
            # Alternative: job is closed in a finally block
            "finally" in src
            and "CloseHandle" in src
            and "job" in src
        )
        assert has_cleanup, (
            "WorkerJob.__init__ does not close the job handle on failure "
            "paths after CreateJobObjectW succeeds (REM-OT-1408)"
        )

    def test_kill_closes_handle_after_terminate(self):
        """kill() should close the handle after TerminateJobObject to avoid
        leaking the kernel handle."""
        source = inspect.getsource(WorkerJob.kill)
        # After the fix, kill() should call CloseHandle after TerminateJobObject
        assert "CloseHandle" in source, (
            "WorkerJob.kill() does not close the job handle after "
            "TerminateJobObject (REM-OT-1408)"
        )


# ===================================================================
# REM-OT-1409 — PROCESS_ALL_ACCESS requested; only two rights needed
# ===================================================================
@pytest.mark.skipif(os.name != "nt", reason="Windows job-object path only")
class TestOpenProcessRights:
    """OpenProcess should request only PROCESS_SET_QUOTA | PROCESS_TERMINATE
    (0x0001 | 0x0100 = 0x0101), not PROCESS_ALL_ACCESS (0x1F0FFF)."""

    def test_source_does_not_use_process_all_access(self):
        """The OpenProcess call in WorkerJob.__init__ must not use
        PROCESS_ALL_ACCESS (0x1F0FFF)."""
        # Find the OpenProcess call site
        assert "0x1F0FFF" not in _SRC or "_PROCESS_ALL" not in _SRC.split(
            "OpenProcess"
        )[1].split("\n")[0], (
            "OpenProcess still requests PROCESS_ALL_ACCESS (0x1F0FFF); "
            "should request only PROCESS_SET_QUOTA|PROCESS_TERMINATE "
            "(REM-OT-1409)"
        )

    def test_source_uses_minimal_rights(self):
        """The source should reference the minimal access rights for job
        assignment."""
        # After fix, should see something like 0x0101 or named constants
        # PROCESS_SET_QUOTA (0x0001) | PROCESS_TERMINATE (0x0100)
        has_minimal = (
            "0x0101" in _SRC
            or "PROCESS_SET_QUOTA" in _SRC
            or "PROCESS_TERMINATE" in _SRC
        )
        assert has_minimal, (
            "OpenProcess does not use minimal rights for job assignment "
            "(REM-OT-1409)"
        )


# ===================================================================
# REM-OT-1410 — PID-reuse TOCTOU
# ===================================================================
@pytest.mark.skipif(os.name != "nt", reason="Windows job-object path only")
class TestPIDReuseTOCTOU:
    """Between process creation and OpenProcess, the PID could be reused by
    an unrelated process. The fix should verify process identity or create
    the child suspended."""

    def test_source_verifies_process_identity_or_uses_suspended(self):
        """WorkerJob.__init__ should either:
        - create the child with CREATE_SUSPENDED and assign before resume, or
        - verify process identity (e.g. via GetProcessTimes / creation time)
        before calling AssignProcessToJobObject."""
        src = _SRC
        # Look for evidence of TOCTOU mitigation
        has_mitigation = (
            "CREATE_SUSPENDED" in src
            or "GetProcessTimes" in src
            or "creation_time" in src.lower()
            or "suspended" in src.lower()
        )
        assert has_mitigation, (
            "No PID-reuse TOCTOU mitigation found; the code opens a process "
            "by PID without verifying identity (REM-OT-1410)"
        )


# ===================================================================
# REM-OT-1411 — RLIMIT_AS caps address space, not resident memory
# ===================================================================
class TestRLIMITSemantics:
    """RLIMIT_AS limits virtual address space, not RSS. The code should
    document this or use a more appropriate limit."""

    def test_source_documents_rlimit_as_semantics(self):
        """The limit_self function should document that RLIMIT_AS is
        address-space, not resident memory, or use RLIMIT_DATA / cgroup."""
        src = _SRC
        # After fix, there should be documentation about the semantic
        # difference, or the code should use RLIMIT_DATA or cgroup
        has_documentation = (
            "address space" in src.lower()
            or "virtual" in src.lower()
            or "RLIMIT_DATA" in src
            or "cgroup" in src.lower()
            or "memory.max" in src
        )
        assert has_documentation, (
            "limit_self uses RLIMIT_AS without documenting that it caps "
            "address space, not resident memory (REM-OT-1411)"
        )


# ===================================================================
# REM-OT-1412 — Peak metric mixes commit-charge with working-set
# ===================================================================
class TestPeakMetricSemantics:
    """peak_mb() returns commit-charge on Windows but rss_mb() returns
    working-set on POSIX. They should be labelled or unified."""

    def test_peak_mb_is_labelled_with_semantics(self):
        """The peak_mb method or its docstring should distinguish
        commit-charge from working-set semantics."""
        source = inspect.getsource(WorkerJob.peak_mb)
        # After fix, should mention commit or distinguish semantics
        has_label = (
            "commit" in source.lower()
            or "working set" in source.lower()
            or "working-set" in source.lower()
            or "resident" in source.lower()
        )
        assert has_label, (
            "peak_mb() does not label its metric semantics; Windows returns "
            "commit-charge while POSIX rss_mb returns working-set (REM-OT-1412)"
        )


# ===================================================================
# REM-OT-1413 — psapi DLL reloaded on every rss_mb call
# ===================================================================
@pytest.mark.skipif(os.name != "nt", reason="Windows psapi path only")
class TestPsapiReloadedEveryCall:
    """rss_mb() should not reload psapi and re-declare argtypes on every
    invocation; these should be hoisted to module level."""

    def test_psapi_not_loaded_inside_rss_mb(self):
        """The rss_mb function body should not contain WinDLL('psapi') or
        GetProcessMemoryInfo.argtypes — those belong at module level."""
        source = inspect.getsource(rss_mb)
        # After fix, psapi should be a module-level variable (e.g. _psapi)
        # and rss_mb should reference it without loading
        has_inline_load = (
            "WinDLL" in source
            or "ctypes.WinDLL" in source
            or "argtypes" in source
        )
        assert not has_inline_load, (
            "rss_mb() reloads psapi DLL and re-declares argtypes on every "
            "call; should be hoisted to module level (REM-OT-1413)"
        )

    def test_module_level_psapi_exists(self):
        """A module-level psapi handle should exist for reuse."""
        has_module_psapi = (
            hasattr(limits_mod, "_psapi")
            or hasattr(limits_mod, "psapi")
            or "_psapi" in dir(limits_mod)
        )
        # On non-Windows this won't exist, so we only check on Windows
        if os.name == "nt":
            assert has_module_psapi, (
                "No module-level psapi handle found; DLL is reloaded per "
                "call (REM-OT-1413)"
            )


# ===================================================================
# REM-OT-1414 — PR_SET_PDEATHSIG return value ignored
# ===================================================================
@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="Linux prctl path only",
)
class TestPdeathsigReturnIgnored:
    """limit_self() calls prctl(PR_SET_PDEATHSIG, SIGKILL) but ignores the
    return value and does not handle the parent-death race."""

    def test_source_checks_prctl_return_value(self):
        """The prctl call should check its return value and handle errors."""
        # Extract the limit_self function source
        source = inspect.getsource(limits_mod.limit_self)
        # After fix, should check rc != 0 or capture the return value
        checks_return = (
            "rc" in source
            or "!= 0" in source
            or "= ctypes" in source
            or "get_errno" in source
        )
        # More specifically, the prctl call should be assigned to a variable
        # and checked
        has_prctl_check = (
            "rc = " in source
            or "ret = " in source
            or "result = " in source
        ) and ("get_errno" in source or "!= 0" in source or "< 0" in source)
        assert has_prctl_check, (
            "prctl(PR_SET_PDEATHSIG) return value is not checked; failures "
            "are silently ignored (REM-OT-1414)"
        )

    def test_source_handles_parent_death_race(self):
        """After setting PR_SET_PDEATHSIG, the code should re-check
        os.getppid() to handle the race where the parent already died."""
        source = inspect.getsource(limits_mod.limit_self)
        has_race_check = (
            "getppid" in source
            and ("== 1" in source or "!= " in source or "recorded" in source.lower())
        )
        assert has_race_check, (
            "No parent-death race mitigation after PR_SET_PDEATHSIG; "
            "should re-check getppid() (REM-OT-1414)"
        )


# ===================================================================
# REM-OT-1415 — VmRSS parse can raise IndexError/ValueError
# ===================================================================
class TestVmRSSParseException:
    """rss_mb() on POSIX reads /proc/<pid>/status and parses VmRSS.
    A malformed line can raise IndexError or ValueError which are not
    caught by the existing `except OSError`."""

    def test_rss_mb_catches_value_error_on_malformed_proc(self, tmp_path):
        """rss_mb should return None (not raise) when /proc/<pid>/status
        contains a malformed VmRSS line."""
        if os.name == "nt":
            pytest.skip("POSIX /proc path only")

        # Create a fake /proc-like structure
        fake_pid = 99999
        fake_proc_dir = tmp_path / "proc" / str(fake_pid)
        fake_proc_dir.mkdir(parents=True)
        status_file = fake_proc_dir / "status"
        # Write a malformed VmRSS line (missing the numeric value)
        status_file.write_text(
            "Name:\ttest\n"
            "State:\tS (sleeping)\n"
            "VmRSS:\t\n"          # <-- no value, will cause ValueError
            "VmSize:\t12345 kB\n",
            encoding="ascii",
        )

        # Monkey-patch the /proc path to use our fake
        original_open = open

        def patched_open(path, **kwargs):
            if f"/proc/{fake_pid}/status" in str(path):
                return original_open(str(status_file), **kwargs)
            return original_open(path, **kwargs)

        with mock.patch("builtins.open", side_effect=patched_open):
            # This should return None, not raise
            result = rss_mb(fake_pid)

        assert result is None, (
            f"rss_mb({fake_pid}) returned {result!r} instead of None "
            "when VmRSS line is malformed (REM-OT-1415)"
        )

    def test_rss_mb_catches_index_error_on_empty_field(self, tmp_path):
        """rss_mb should return None when VmRSS has an unexpected format
        that causes IndexError."""
        if os.name == "nt":
            pytest.skip("POSIX /proc path only")

        fake_pid = 99998
        fake_proc_dir = tmp_path / "proc" / str(fake_pid)
        fake_proc_dir.mkdir(parents=True)
        status_file = fake_proc_dir / "status"
        # VmRSS line with only whitespace after the label — split() gives
        # a single-element list, so [1] raises IndexError
        status_file.write_text(
            "Name:\ttest\n"
            "VmRSS:\n"            # <-- no tab-separated value
            "VmSize:\t12345 kB\n",
            encoding="ascii",
        )

        original_open = open

        def patched_open(path, **kwargs):
            if f"/proc/{fake_pid}/status" in str(path):
                return original_open(str(status_file), **kwargs)
            return original_open(path, **kwargs)

        with mock.patch("builtins.open", side_effect=patched_open):
            result = rss_mb(fake_pid)

        assert result is None, (
            f"rss_mb({fake_pid}) returned {result!r} instead of None "
            "when VmRSS line causes IndexError (REM-OT-1415)"
        )

    def test_source_except_covers_value_and_index_error(self):
        """The except clause in rss_mb's POSIX branch should catch
        (OSError, ValueError, IndexError) or equivalent."""
        source = inspect.getsource(rss_mb)
        # After fix, should catch ValueError and IndexError too
        catches_all = (
            "ValueError" in source
            and "IndexError" in source
        ) or (
            # Or a broader except that covers them
            "except Exception" in source
            or "except (OSError, ValueError, IndexError)" in source
        )
        assert catches_all, (
            "rss_mb POSIX branch only catches OSError; malformed /proc "
            "content can raise ValueError or IndexError (REM-OT-1415)"
        )


# ===================================================================
# Integration: verify PRIORITIES table is intact (backwards compat)
# ===================================================================
class TestPrioritiesTableUnchanged:
    """The PRIORITIES dict must keep its existing shape."""

    def test_has_expected_keys(self):
        assert set(PRIORITIES.keys()) == {"idle", "below_normal", "normal"}

    def test_values_are_tuples_of_two_ints(self):
        for key, val in PRIORITIES.items():
            assert isinstance(val, tuple) and len(val) == 2, (
                f"PRIORITIES[{key!r}] should be a 2-tuple"
            )
            assert all(isinstance(v, int) for v in val), (
                f"PRIORITIES[{key!r}] values should be ints"
            )
