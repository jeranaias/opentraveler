"""
tests/test_red_ot_w2_src_mfgr_jobs_precheck_py.py

Reproducer tests for precheck.py defects:
  REM-OT-1428  kind returns undocumented 'none'/'profile' values
  REM-OT-1426  Mesh branch hardcodes faces=0, starving job_timeout budget
  REM-OT-1425  Truncated scan silently reported as complete census
  REM-OT-1431  Unconditional lstrip() + three substring scans on hot path
  REM-OT-1427  Complex-entity solid counting over-counts / matches in strings
  REM-OT-1429  job_timeout does not validate base_s (negative/NaN propagate)
"""

import math
import os
import tempfile

import pytest

from mfgr.jobs.precheck import (
    MAX_TIMEOUT_S,
    Precheck,
    job_timeout,
    precheck,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_step(tmp_path, content: str, name: str = "test.step") -> str:
    """Write STEP content to a temp file and return its path."""
    p = os.path.join(tmp_path, name)
    with open(p, "w") as f:
        f.write(content)
    return p


def _write_binary(tmp_path, content: bytes, name: str = "test.stl") -> str:
    p = os.path.join(tmp_path, name)
    with open(p, "wb") as f:
        f.write(content)
    return p


# ---------------------------------------------------------------------------
# REM-OT-1428: kind must not return undocumented 'none' or 'profile'
# ---------------------------------------------------------------------------

class TestKindEnumCompleteness:
    """kind must only return values from the documented enum:
    brep | faceted | mesh | surface | unknown
    """

    DOCUMENTED_KINDS = {"brep", "faceted", "mesh", "surface", "unknown"}

    def test_missing_file_does_not_return_none(self, tmp_path):
        """A non-existent path should yield 'unknown', not 'none'."""
        result = precheck("/nonexistent/path/file.step")
        assert result.kind in self.DOCUMENTED_KINDS, (
            f"kind={result.kind!r} is not in documented enum {self.DOCUMENTED_KINDS}"
        )

    def test_empty_string_path_does_not_return_none(self):
        """Empty path should yield 'unknown', not 'none'."""
        result = precheck("")
        assert result.kind in self.DOCUMENTED_KINDS, (
            f"kind={result.kind!r} is not in documented enum {self.DOCUMENTED_KINDS}"
        )

    def test_dxf_file_does_not_return_profile(self, tmp_path):
        """A .dxf file should yield 'unknown' (or a documented kind), not 'profile'."""
        path = os.path.join(str(tmp_path), "drawing.dxf")
        with open(path, "w") as f:
            f.write("0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n")
        result = precheck(path)
        assert result.kind in self.DOCUMENTED_KINDS, (
            f"kind={result.kind!r} is not in documented enum {self.DOCUMENTED_KINDS}"
        )

    def test_svg_file_does_not_return_profile(self, tmp_path):
        """A .svg file should yield 'unknown' (or a documented kind), not 'profile'."""
        path = os.path.join(str(tmp_path), "drawing.svg")
        with open(path, "w") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
        result = precheck(path)
        assert result.kind in self.DOCUMENTED_KINDS, (
            f"kind={result.kind!r} is not in documented enum {self.DOCUMENTED_KINDS}"
        )


# ---------------------------------------------------------------------------
# REM-OT-1426: Mesh branch must provide a usable face estimate for job_timeout
# ---------------------------------------------------------------------------

class TestMeshBudget:
    """job_timeout must grant extra budget for large meshes, not just faces."""

    def test_large_mesh_gets_extra_timeout(self, tmp_path):
        """A large .stl mesh (heavy=True) must receive more timeout than a small one."""
        # Create a large mesh file (>10 MB triggers heavy=True)
        large_path = os.path.join(str(tmp_path), "big.stl")
        with open(large_path, "wb") as f:
            f.write(b"\x00" * (11 * 1024 * 1024))  # 11 MB

        small_path = os.path.join(str(tmp_path), "small.stl")
        with open(small_path, "wb") as f:
            f.write(b"\x00" * 1024)  # 1 KB

        pc_large = precheck(large_path)
        pc_small = precheck(small_path)

        assert pc_large.heavy is True, "11 MB mesh should be heavy"

        base = 60.0
        timeout_large = job_timeout(pc_large, base)
        timeout_small = job_timeout(pc_small, base)

        # The large mesh must get strictly more budget than the small one
        assert timeout_large > timeout_small, (
            f"Large mesh timeout ({timeout_large}) should exceed small mesh timeout "
            f"({timeout_small}); mesh branch provides no face/size estimate"
        )

    def test_mesh_faces_nonzero_for_large_file(self, tmp_path):
        """A large mesh should have faces > 0 so job_timeout can derive budget."""
        large_path = os.path.join(str(tmp_path), "big.stl")
        with open(large_path, "wb") as f:
            f.write(b"\x00" * (11 * 1024 * 1024))

        pc = precheck(large_path)
        assert pc.kind == "mesh"
        assert pc.heavy is True
        # faces must be > 0 for job_timeout to grant extra budget
        assert pc.faces > 0, (
            "Mesh branch hardcodes faces=0; job_timeout cannot grant extra budget"
        )


# ---------------------------------------------------------------------------
# REM-OT-1425: Truncated scan must be visible to callers
# ---------------------------------------------------------------------------

class TestTruncatedScanVisibility:
    """When a scan is truncated, callers must be able to detect it."""

    def test_truncated_flag_set_on_large_file(self, tmp_path):
        """A file larger than max_scan_bytes must set truncated=True."""
        path = os.path.join(str(tmp_path), "huge.step")
        # Write a minimal STEP header then pad to exceed max_scan_bytes
        header = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
        with open(path, "wb") as f:
            f.write(header)
            # Write enough data to exceed a small max_scan_bytes
            f.write(b"#" * (2048))

        # Use a very small max_scan_bytes to force truncation
        pc = precheck(path, max_scan_bytes=512)
        assert pc.truncated is True, (
            "File exceeds max_scan_bytes but truncated flag is not set"
        )

    def test_truncated_implies_heavy(self, tmp_path):
        """A truncated scan must force heavy=True for conservative budgeting."""
        path = os.path.join(str(tmp_path), "huge.step")
        header = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
        with open(path, "wb") as f:
            f.write(header)
            f.write(b"#" * (2048))

        pc = precheck(path, max_scan_bytes=512)
        if pc.truncated:
            assert pc.heavy is True, (
                "Truncated scan must force heavy=True for conservative budgeting"
            )

    def test_scanned_bytes_field_exists(self, tmp_path):
        """Precheck should expose scanned_bytes so callers know how much was read."""
        path = os.path.join(str(tmp_path), "test.step")
        with open(path, "w") as f:
            f.write("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")

        pc = precheck(path)
        # The field must exist on the dataclass
        assert hasattr(pc, "scanned_bytes"), (
            "Precheck lacks scanned_bytes field; callers cannot verify scan completeness"
        )


# ---------------------------------------------------------------------------
# REM-OT-1431: Hot-path performance — avoid unconditional lstrip + 3 substring scans
# ---------------------------------------------------------------------------

class TestHotPathEfficiency:
    """The complex-entity scan block should be gated behind a cheap pre-check."""

    def test_complex_entity_block_gated(self, tmp_path):
        """Lines without BREP-related tokens should not trigger lstrip/substring scans.

        We verify this indirectly: a file with many lines that have no BREP tokens
        should not be slowed by the complex-entity block. We test correctness:
        a line containing 'MANIFOLD_SOLID_BREP' inside a quoted string or comment
        should NOT be counted (see REM-OT-1427), which requires gating.
        """
        # A STEP file where MANIFOLD_SOLID_BREP appears only in a comment
        step_content = (
            "ISO-10303-21;\n"
            "HEADER;\n"
            "  (* MANIFOLD_SOLID_BREP( is just a comment *)\n"
            "ENDSEC;\n"
            "DATA;\n"
            "ENDSEC;\n"
            "END-ISO-10303-21;\n"
        )
        path = _write_step(str(tmp_path), step_content)
        pc = precheck(path)
        # The comment should not inflate solid count
        assert pc.solids == 0, (
            f"Solid count={pc.solids}; MANIFOLD_SOLID_BREP in comment was counted"
        )


# ---------------------------------------------------------------------------
# REM-OT-1427: Complex-entity counting must not match inside strings/comments
# ---------------------------------------------------------------------------

class TestComplexEntityCounting:
    """Solid entity names in comments or quoted strings must not be counted."""

    def test_solid_in_comment_not_counted(self, tmp_path):
        """MANIFOLD_SOLID_BREP inside a STEP comment must not inflate solids."""
        step_content = (
            "ISO-10303-21;\n"
            "HEADER;\n"
            "ENDSEC;\n"
            "DATA;\n"
            "#1 = (* MANIFOLD_SOLID_BREP( inside comment *)\n"
            "ENDSEC;\n"
            "END-ISO-10303-21;\n"
        )
        path = _write_step(str(tmp_path), step_content)
        pc = precheck(path)
        assert pc.solids == 0, (
            f"Solid count={pc.solids}; entity name in comment was counted"
        )

    def test_solid_in_quoted_string_not_counted(self, tmp_path):
        """Entity name inside a quoted string must not be counted."""
        step_content = (
            "ISO-10303-21;\n"
            "HEADER;\n"
            "ENDSEC;\n"
            "DATA;\n"
            "#1 = DESCRIPTION('MANIFOLD_SOLID_BREP(');\n"
            "ENDSEC;\n"
            "END-ISO-10303-21;\n"
        )
        path = _write_step(str(tmp_path), step_content)
        pc = precheck(path)
        assert pc.solids == 0, (
            f"Solid count={pc.solids}; entity name in quoted string was counted"
        )

    def test_real_solid_still_counted(self, tmp_path):
        """A genuine MANIFOLD_SOLID_BREP entity must still be counted."""
        step_content = (
            "ISO-10303-21;\n"
            "HEADER;\n"
            "ENDSEC;\n"
            "DATA;\n"
            "#1 = MANIFOLD_SOLID_BREP('solid',#2);\n"
            "ENDSEC;\n"
            "END-ISO-10303-21;\n"
        )
        path = _write_step(str(tmp_path), step_content)
        pc = precheck(path)
        assert pc.solids >= 1, (
            f"Solid count={pc.solids}; genuine MANIFOLD_SOLID_BREP was missed"
        )


# ---------------------------------------------------------------------------
# REM-OT-1429: job_timeout must validate base_s
# ---------------------------------------------------------------------------

class TestJobTimeoutValidation:
    """job_timeout must reject or clamp invalid base_s values."""

    def test_negative_base_s_does_not_propagate(self):
        """A negative base_s must not produce a negative timeout."""
        pc = Precheck(
            size_bytes=1000, faces=100, planes=50, edges_per_face=3.0,
            solids=1, surface_shells=0, tessellated=0, kind="brep", heavy=False,
        )
        result = job_timeout(pc, base_s=-10.0)
        assert result > 0, (
            f"job_timeout returned {result} for base_s=-10; negative budget propagated"
        )

    def test_zero_base_s_does_not_produce_zero(self):
        """A zero base_s should be clamped to a safe minimum."""
        pc = Precheck(
            size_bytes=1000, faces=100, planes=50, edges_per_face=3.0,
            solids=1, surface_shells=0, tessellated=0, kind="brep", heavy=False,
        )
        result = job_timeout(pc, base_s=0.0)
        assert result > 0, (
            f"job_timeout returned {result} for base_s=0; zero budget is unsafe"
        )

    def test_nan_base_s_does_not_propagate(self):
        """NaN base_s must not produce a NaN timeout."""
        pc = Precheck(
            size_bytes=1000, faces=100, planes=50, edges_per_face=3.0,
            solids=1, surface_shells=0, tessellated=0, kind="brep", heavy=False,
        )
        result = job_timeout(pc, base_s=float("nan"))
        assert not math.isnan(result), (
            "job_timeout returned NaN for base_s=NaN; NaN propagates to subprocess"
        )

    def test_inf_base_s_does_not_propagate(self):
        """Infinite base_s must be clamped to MAX_TIMEOUT_S."""
        pc = Precheck(
            size_bytes=1000, faces=100, planes=50, edges_per_face=3.0,
            solids=1, surface_shells=0, tessellated=0, kind="brep", heavy=False,
        )
        result = job_timeout(pc, base_s=float("inf"))
        assert math.isfinite(result), (
            f"job_timeout returned {result} for base_s=inf; must clamp to MAX_TIMEOUT_S"
        )
        assert result <= MAX_TIMEOUT_S, (
            f"job_timeout returned {result} > MAX_TIMEOUT_S={MAX_TIMEOUT_S}"
        )

    def test_none_base_s_does_not_crash(self):
        """None base_s should be handled gracefully (not raise TypeError)."""
        pc = Precheck(
            size_bytes=1000, faces=100, planes=50, edges_per_face=3.0,
            solids=1, surface_shells=0, tessellated=0, kind="brep", heavy=False,
        )
        try:
            result = job_timeout(pc, base_s=None)  # type: ignore[arg-type]
            # If it doesn't crash, result must be a positive finite number
            assert isinstance(result, (int, float)) and result > 0 and math.isfinite(result)
        except TypeError:
            # Acceptable: explicit rejection of None
            pass

    def test_valid_base_s_still_works(self):
        """A valid base_s must still produce the expected timeout."""
        pc = Precheck(
            size_bytes=1000, faces=100, planes=50, edges_per_face=3.0,
            solids=1, surface_shells=0, tessellated=0, kind="brep", heavy=False,
        )
        result = job_timeout(pc, base_s=120.0)
        # faces=100 < TIMEOUT_FREE_FACES=2000, so no extra budget
        assert result == 120.0, (
            f"Expected 120.0 for valid base_s with few faces, got {result}"
        )
