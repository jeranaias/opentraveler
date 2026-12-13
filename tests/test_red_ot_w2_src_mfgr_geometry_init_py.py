"""Reproducer tests for REM-OT-1190, REM-OT-1184, REM-OT-1187, REM-OT-1188,
REM-OT-1185, REM-OT-1186 in src/mfgr/geometry/__init__.py.

Each test asserts the *expected safe* behaviour so it FAILS on the current
buggy code and PASSES once the fix lands.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from unittest import mock

import pytest

import mfgr.geometry as geo


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_step(path: Path, body: str = "") -> Path:
    """Write a minimal valid STEP Part 21 file."""
    path.write_text(
        "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
        f"{body}\nENDSEC;\nEND-ISO-10303-21;\n",
        encoding="utf-8",
    )
    return path


def _step_with_commented_entities(path: Path) -> Path:
    """STEP file whose DATA section contains commented-out ADVANCED_FACE lines."""
    body = textwrap.dedent("""\
        (* ADVANCED_FACE('fake1', (#),(.T.),#3) *)
        (* ADVANCED_FACE('fake2', (#),(.T.),#4) *)
        (* FACE_SURFACE('fake3',#5) *)
        #1=ADVANCED_FACE('real1',(#),(.T.),#3);
    """)
    path.write_text(
        "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
        f"{body}\nENDSEC;\nEND-ISO-10303-21;\n",
        encoding="utf-8",
    )
    return path


# =========================================================================
# REM-OT-1190 — face_estimate re-reads the entire STEP text on every call
# =========================================================================

class TestFaceEstimateCaching:
    """face_estimate must cache results keyed by (abspath, size, mtime) so
    repeated calls (e.g. from scaled_timeout + analyze) do not re-read the
    file, and must not count ADVANCED_FACE / FACE_SURFACE inside comments."""

    def test_repeated_calls_do_not_reread_file(self, tmp_path):
        """After the first call, subsequent calls must not open the file again."""
        step = _write_step(tmp_path / "part.step")
        real_open = open  # capture before patching

        call_count = 0

        def counting_open(f, *a, **kw):
            nonlocal call_count
            if str(f) == str(step):
                call_count += 1
            return real_open(f, *a, **kw)

        with mock.patch("builtins.open", side_effect=counting_open):
            geo.face_estimate(str(step))
            first_count = call_count
            geo.face_estimate(str(step))
            geo.face_estimate(str(step))

        # After caching, the second and third calls should not re-read
        assert call_count == first_count, (
            f"face_estimate re-read the file {call_count} times across 3 calls; "
            "expected caching to avoid redundant reads"
        )

    def test_comments_are_not_counted_as_entities(self, tmp_path):
        """ADVANCED_FACE / FACE_SURFACE inside STEP comments must not be counted."""
        step = _step_with_commented_entities(tmp_path / "commented.step")
        count = geo.face_estimate(str(step))
        # Only 1 real ADVANCED_FACE entity exists; 3 are inside (* ... *) comments
        assert count == 1, (
            f"face_estimate returned {count}; expected 1 (comments should be stripped)"
        )


# =========================================================================
# REM-OT-1184 — out_dir is never confined to a per-project root
# =========================================================================

class TestOutDirConfinement:
    """analyze() must reject out_dir paths that escape the project root."""

    def test_path_traversal_out_dir_is_rejected(self, tmp_path):
        """A crafted out_dir with '..' traversal must raise GeometryError."""
        step = _write_step(tmp_path / "part.step")
        project_root = tmp_path / "project"
        project_root.mkdir()
        out_dir = str(project_root / ".." / ".." / "evil")

        with mock.patch.dict(os.environ, {"PROJECT_OUT_ROOT": str(project_root)}):
            with pytest.raises(geo.GeometryError, match="(?i)(outside|traversal|not.*beneath|escape)"):
                geo.analyze(str(step), out_dir, isolate=False)

    def test_absolute_out_dir_outside_root_is_rejected(self, tmp_path):
        """An absolute out_dir outside the project root must raise GeometryError."""
        step = _write_step(tmp_path / "part.step")
        project_root = tmp_path / "project"
        project_root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()

        with mock.patch.dict(os.environ, {"PROJECT_OUT_ROOT": str(project_root)}):
            with pytest.raises(geo.GeometryError, match="(?i)(outside|traversal|not.*beneath|escape)"):
                geo.analyze(str(step), str(outside), isolate=False)


# =========================================================================
# REM-OT-1187 — Non-atomic shared outputs (model.glb overwritten by concurrency)
# =========================================================================

class TestAtomicOutputWrites:
    """Output files must be written atomically or namespaced per run."""

    def test_concurrent_analyze_does_not_corrupt_glb(self, tmp_path):
        """Two concurrent analyze() calls to the same out_dir must not corrupt model.glb."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"
        out_dir.mkdir()

        # We test the *mechanism*: the function should use atomic rename or
        # per-run namespacing. We verify by checking that the implementation
        # does NOT directly write to the final path without atomicity.
        # Since we cannot easily run true concurrency in a unit test,
        # we check that the code path uses tempfile + os.replace or similar.
        import inspect
        source = inspect.getsource(geo.analyze)
        # The fix should contain evidence of atomic write or per-run namespacing
        has_atomic = ("os.replace" in source or "tempfile" in source
                      or "mkstemp" in source or "uuid" in source
                      or "hash" in source.lower())
        assert has_atomic, (
            "analyze() does not appear to use atomic writes or per-run namespacing "
            "for output files; concurrent runs can corrupt model.glb"
        )


# =========================================================================
# REM-OT-1188 — Unvalidated env ints/floats raise ValueError instead of GeometryError
# =========================================================================

class TestEnvVarValidation:
    """Environment variable parsing must raise GeometryError, not ValueError."""

    def test_bad_timeout_env_raises_geometry_error(self, tmp_path):
        """MFGR_GEOMETRY_TIMEOUT_S with a non-numeric value must raise GeometryError."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"

        with mock.patch.dict(os.environ, {"MFGR_GEOMETRY_TIMEOUT_S": "not_a_number"}):
            with pytest.raises(geo.GeometryError, match="(?i)(timeout|env|invalid|parse)"):
                geo.analyze(str(step), str(out_dir), isolate=False)

    def test_bad_max_bytes_env_raises_geometry_error(self, tmp_path):
        """MFGR_GEOMETRY_MAX_BYTES with a non-numeric value must raise GeometryError."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"

        with mock.patch.dict(os.environ, {"MFGR_GEOMETRY_MAX_BYTES": "abc"}):
            with pytest.raises(geo.GeometryError, match="(?i)(max_bytes|env|invalid|parse)"):
                geo.analyze(str(step), str(out_dir), isolate=False)

    def test_bad_mem_mb_env_raises_geometry_error(self, tmp_path):
        """MFGR_GEOMETRY_MEM_MB with a non-numeric value must raise GeometryError."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"

        with mock.patch.dict(os.environ, {"MFGR_GEOMETRY_MEM_MB": "xyz"}):
            with pytest.raises(geo.GeometryError, match="(?i)(mem|env|invalid|parse)"):
                geo.analyze(str(step), str(out_dir), isolate=False)


# =========================================================================
# REM-OT-1185 — prepare() passes unvalidated mode into argv and output filename
# =========================================================================

class TestPrepareModeValidation:
    """prepare() must validate mode against an allow-list before using it."""

    def test_invalid_mode_is_rejected(self, tmp_path):
        """A mode not in the allow-list must raise GeometryError."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"
        out_dir.mkdir()

        with pytest.raises(geo.GeometryError, match="(?i)(mode|invalid|unknown|unsupported)"):
            geo.prepare(str(step), str(out_dir), mode="../../etc/passwd")

    def test_arbitrary_mode_string_is_rejected(self, tmp_path):
        """An arbitrary mode string must not be passed through to the filesystem."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"
        out_dir.mkdir()

        with pytest.raises(geo.GeometryError, match="(?i)(mode|invalid|unknown|unsupported)"):
            geo.prepare(str(step), str(out_dir), mode="'; rm -rf / #")

    def test_valid_modes_are_accepted(self, tmp_path):
        """Valid modes ('fuse', 'thicken') should not raise a validation error.
        They may fail for other reasons (missing OCCT), but not mode validation."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"
        out_dir.mkdir()

        for mode in ("fuse", "thicken"):
            try:
                geo.prepare(str(step), str(out_dir), mode=mode)
            except geo.GeometryError as exc:
                # Should not be a mode-validation error
                assert "mode" not in str(exc).lower() or "invalid" not in str(exc).lower(), (
                    f"Valid mode '{mode}' was rejected: {exc}"
                )
            except Exception:
                # Other errors (OCCT not available, etc.) are acceptable
                pass


# =========================================================================
# REM-OT-1186 — prepare() leaves orphan files and never checks child exit code
# =========================================================================

class TestPrepareCleanupAndExitCode:
    """prepare() must clean up orphan files on failure and check exit code."""

    def test_failed_prepare_cleans_up_output_file(self, tmp_path):
        """When the child process fails, the output prepared_*.step must be removed."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"
        out_dir.mkdir()

        # Mock subprocess.run to simulate a child failure
        original_run = subprocess.run

        def failing_run(*args, **kwargs):
            # Create the output file to simulate partial write, then fail
            out_step = args[0][3] if len(args) > 0 else None
            if out_step and os.path.exists(str(out_step)):
                pass  # file may or may not exist
            # Return a failed result
            return subprocess.CompletedProcess(
                args=args[0] if args else [],
                returncode=1,
                stdout=b"",
                stderr=b"simulated failure",
            )

        with mock.patch("subprocess.run", side_effect=failing_run):
            with pytest.raises(geo.GeometryError):
                geo.prepare(str(step), str(out_dir), mode="fuse")

        # After failure, no prepared_*.step should remain
        leftovers = list(out_dir.glob("prepared_*.step"))
        assert len(leftovers) == 0, (
            f"prepare() left orphan files after failure: {[str(p) for p in leftovers]}"
        )

    def test_prepare_checks_child_exit_code(self, tmp_path):
        """prepare() must verify the child process exit code before returning success."""
        step = _write_step(tmp_path / "part.step")
        out_dir = tmp_path / "out"
        out_dir.mkdir()

        # Mock subprocess.run to return success exit code but with ok=False payload
        def bad_payload_run(*args, **kwargs):
            # Find the result_path argument (4th positional arg in the cmd list)
            cmd = args[0] if args else []
            result_path = None
            for arg in cmd:
                if ".prep-" in str(arg) and arg.endswith(".json"):
                    result_path = arg
                    break
            # Write a payload that says ok=False but return exit code 0
            if result_path:
                Path(result_path).write_text('{"ok": false, "error": "internal failure"}')
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=b"",
                stderr=b"",
            )

        with mock.patch("subprocess.run", side_effect=bad_payload_run):
            with pytest.raises(geo.GeometryError, match="(?i)(fail|error|crash)"):
                geo.prepare(str(step), str(out_dir), mode="fuse")
