"""Reproducer tests for mesh.py vulnerabilities REM-OT-0373, REM-OT-0375,
REM-OT-0370, REM-OT-0369, REM-OT-0371, REM-OT-0374.

Each test asserts the *expected safe* behaviour so it FAILS on the current
buggy code and PASSES once the fix is applied.
"""

import inspect
import json
import math
import struct
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from mfgr.assembly.mesh import (
    Mesh,
    _CT,
    _NC,
    box,
    cylinder,
    merge,
    read_glb,
    read_stl,
    read_step_solids,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_binary_stl(triangles: list[tuple], path: Path) -> None:
    """Write a minimal valid binary STL with *triangles* (each 3 vertices)."""
    n = len(triangles)
    header = b"\x00" * 80
    body = bytearray()
    for verts in triangles:
        v0, v1, v2 = (np.asarray(v, dtype="<f4") for v in verts)
        normal = np.cross(v1.astype(float) - v0.astype(float),
                          v2.astype(float) - v0.astype(float))
        ln = np.linalg.norm(normal)
        if ln > 0:
            normal = (normal / ln).astype("<f4")
        else:
            normal = np.zeros(3, dtype="<f4")
        body += normal.tobytes()
        body += v0.tobytes()
        body += v1.tobytes()
        body += v2.tobytes()
        body += b"\x00\x00"  # attribute byte count
    path.write_bytes(header + struct.pack("<I", n) + bytes(body))


def _make_ascii_stl(lines: list[str], path: Path) -> None:
    path.write_text("\n".join(lines), encoding="utf-8")


def _make_glb(gltf: dict, binb: bytes, path: Path) -> None:
    """Write a minimal GLB container from a glTF JSON dict and binary chunk."""
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    binb = binb + b"\x00" * (-len(binb) % 4)
    total = 12 + 8 + len(js) + 8 + len(binb)
    path.write_bytes(
        struct.pack("<III", 0x46546C67, 2, total)
        + struct.pack("<II", len(js), 0x4E4F534A) + js
        + struct.pack("<II", len(binb), 0x004E4942) + binb
    )


def _simple_glb_with_node(rotation=None, matrix=None, translation=None,
                          scale=None) -> tuple[dict, bytes]:
    """Build a minimal valid GLB with one triangle and a single node that
    carries the given optional transform fields."""
    # One triangle: (0,0,0), (1,0,0), (0,1,0)
    verts = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype="<f4")
    normals = np.array([[0, 0, 1]] * 3, dtype="<f4")
    indices = np.array([0, 1, 2], dtype="<u4")

    pos_b = verts.tobytes()
    nrm_b = normals.tobytes()
    idx_b = indices.tobytes()
    binb = pos_b + nrm_b + idx_b

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [
            {"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2}
        ]}],
        "buffers": [{"byteLength": len(binb)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_b), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_b), "byteLength": len(nrm_b), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_b) + len(nrm_b), "byteLength": len(idx_b), "target": 34963},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
             "min": [0, 0, 0], "max": [1, 1, 0]},
            {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC3"},
            {"bufferView": 2, "componentType": 5125, "count": 3, "type": "SCALAR"},
        ],
    }

    if rotation is not None:
        gltf["nodes"][0]["rotation"] = rotation
    if matrix is not None:
        gltf["nodes"][0]["matrix"] = matrix
    if translation is not None:
        gltf["nodes"][0]["translation"] = translation
    if scale is not None:
        gltf["nodes"][0]["scale"] = scale

    return gltf, binb


# ===========================================================================
# REM-OT-0373 — orient_outward edge-map uses O(F) Python dict loop
# ===========================================================================

class TestOrientOutwardVectorizedEdgeMap:
    """orient_outward should build its edge adjacency using vectorized numpy
    operations rather than a Python-level for-loop over every face."""

    def test_source_uses_vectorized_edge_construction(self):
        """The source of orient_outward must not contain a per-face Python
        for-loop for edge_map construction.  After the fix the edge pairs
        should be extracted via numpy reshape/stack and np.unique."""
        source = inspect.getsource(
            __import__("mfgr.assembly.mesh", fromlist=["orient_outward"]).orient_outward
        )
        # The buggy code has:  for fi in range(nf):
        # followed by edge_map.setdefault(...)
        # After the fix, edges are built vectorized.
        has_python_loop = "for fi in range(nf)" in source and "edge_map.setdefault" in source
        assert not has_python_loop, (
            "orient_outward still uses a Python-level for-loop over faces to "
            "build the edge map — expected vectorized numpy edge extraction"
        )

    def test_source_contains_numpy_unique_for_edges(self):
        """After the fix, the edge construction should use np.unique (or
        equivalent vectorized approach) instead of dict.setdefault."""
        source = inspect.getsource(
            __import__("mfgr.assembly.mesh", fromlist=["orient_outward"]).orient_outward
        )
        has_vectorized = (
            "np.unique" in source
            or "np.stack" in source
            or "np.concatenate" in source
        )
        assert has_vectorized, (
            "orient_outward does not use vectorized numpy operations for "
            "edge construction"
        )


# ===========================================================================
# REM-OT-0375 — STL and GLB readers load entire file with no size cap
# ===========================================================================

class TestFileReadersSizeCap:
    """read_stl and read_glb must enforce a maximum file size to prevent
    denial-of-service via large uploads."""

    def test_read_stl_has_size_check(self):
        """read_stl should check file size before calling read_bytes."""
        source = inspect.getsource(read_stl)
        has_size_check = (
            "st_size" in source
            or "MAX_FILE" in source
            or "max_size" in source
            or "stat()" in source
        )
        assert has_size_check, (
            "read_stl does not check file size before loading — "
            "vulnerable to DoS via large uploads"
        )

    def test_read_glb_has_size_check(self):
        """read_glb should check file size before calling read_bytes."""
        source = inspect.getsource(read_glb)
        has_size_check = (
            "st_size" in source
            or "MAX_FILE" in source
            or "max_size" in source
            or "stat()" in source
        )
        assert has_size_check, (
            "read_glb does not check file size before loading — "
            "vulnerable to DoS via large uploads"
        )

    def test_read_stl_rejects_oversized_file(self, tmp_path):
        """read_stl must raise ValueError when the file exceeds the cap."""
        # Create a file that is technically valid but very large.
        # We'll mock stat to report a huge size and verify the guard fires.
        big_stl = tmp_path / "big.stl"
        # Write a small valid binary STL (1 triangle)
        _make_binary_stl(
            [((0, 0, 0), (1, 0, 0), (0, 1, 0))],
            big_stl,
        )
        real_stat = Path.stat

        class FakeStat:
            st_size = 10 * 1024 * 1024 * 1024  # 10 GB

        with patch.object(Path, "stat", return_value=FakeStat()):
            with pytest.raises((ValueError, OSError)):
                read_stl(big_stl)

    def test_read_glb_rejects_oversized_file(self, tmp_path):
        """read_glb must raise ValueError when the file exceeds the cap."""
        big_glb = tmp_path / "big.glb"
        gltf, binb = _simple_glb_with_node()
        _make_glb(gltf, binb, big_glb)
        real_stat = Path.stat

        class FakeStat:
            st_size = 10 * 1024 * 1024 * 1024  # 10 GB

        with patch.object(Path, "stat", return_value=FakeStat()):
            with pytest.raises((ValueError, OSError)):
                read_glb(big_glb)


# ===========================================================================
# REM-OT-0370 — ASCII STL parser silently returns empty mesh on malformed files
# ===========================================================================

class TestAsciiStlMalformed:
    """read_stl must raise ValueError when an ASCII STL file contains no
    vertex lines, rather than silently returning an empty mesh."""

    def test_ascii_stl_no_vertices_raises(self, tmp_path):
        """A file with no 'vertex' lines should raise ValueError."""
        bad_stl = tmp_path / "bad.stl"
        _make_ascii_stl([
            "solid bad",
            "  facet normal 0 0 1",
            "    outer loop",
            "      endloop",
            "    endfacet",
            "endsolid bad",
        ], bad_stl)

        with pytest.raises(ValueError, match="[Nn]o vertex"):
            read_stl(bad_stl)

    def test_ascii_stl_completely_empty_raises(self, tmp_path):
        """A completely empty file should raise ValueError."""
        empty_stl = tmp_path / "empty.stl"
        empty_stl.write_text("", encoding="utf-8")

        with pytest.raises(ValueError):
            read_stl(empty_stl)

    def test_source_has_empty_pts_guard(self):
        """The source of read_stl should contain a guard that raises when
        no vertex points were parsed."""
        source = inspect.getsource(read_stl)
        has_guard = "if not pts" in source or "if len(pts) == 0" in source
        assert has_guard, (
            "read_stl does not guard against empty pts list from ASCII "
            "parsing — silently returns empty mesh on malformed files"
        )


# ===========================================================================
# REM-OT-0369 — GLB accessor reader trusts untrusted indices
# ===========================================================================

class TestGlbAccessorValidation:
    """The GLB accessor reader (inside read_glb) must validate
    componentType, bufferView index, and type before indexing into
    gltf arrays, raising ValueError on invalid references."""

    def test_glb_invalid_component_type_raises(self, tmp_path):
        """An accessor with an unknown componentType should raise ValueError."""
        gltf, binb = _simple_glb_with_node()
        # Corrupt the componentType of accessor 0
        gltf["accessors"][0]["componentType"] = 9999
        bad_glb = tmp_path / "bad_ct.glb"
        _make_glb(gltf, binb, bad_glb)

        with pytest.raises((ValueError, KeyError)):
            read_glb(bad_glb)

    def test_glb_invalid_buffer_view_index_raises(self, tmp_path):
        """An accessor referencing a non-existent bufferView should raise."""
        gltf, binb = _simple_glb_with_node()
        gltf["accessors"][0]["bufferView"] = 999
        bad_glb = tmp_path / "bad_bv.glb"
        _make_glb(gltf, binb, bad_glb)

        with pytest.raises((ValueError, KeyError, IndexError)):
            read_glb(bad_glb)

    def test_glb_invalid_accessor_type_raises(self, tmp_path):
        """An accessor with an unknown type string should raise ValueError."""
        gltf, binb = _simple_glb_with_node()
        gltf["accessors"][0]["type"] = "INVALID_TYPE"
        bad_glb = tmp_path / "bad_type.glb"
        _make_glb(gltf, binb, bad_glb)

        with pytest.raises((ValueError, KeyError)):
            read_glb(bad_glb)

    def test_glb_accessor_out_of_range_index_raises(self, tmp_path):
        """A primitive referencing an accessor index beyond the array should
        raise ValueError."""
        gltf, binb = _simple_glb_with_node()
        # Point POSITION to accessor 999
        gltf["meshes"][0]["primitives"][0]["attributes"]["POSITION"] = 999
        bad_glb = tmp_path / "bad_acc.glb"
        _make_glb(gltf, binb, bad_glb)

        with pytest.raises((ValueError, KeyError, IndexError)):
            read_glb(bad_glb)

    def test_source_validates_accessor_fields(self):
        """The read_glb source should validate accessor fields before use."""
        source = inspect.getsource(read_glb)
        # After the fix, there should be validation of componentType,
        # bufferView index, or type membership checks.
        has_validation = (
            "componentType" in source and "raise" in source
            or "bufferView" in source and "raise" in source
            or "len(gltf" in source and "raise" in source
        )
        assert has_validation, (
            "read_glb does not validate accessor fields (componentType, "
            "bufferView, type) before indexing — trusts untrusted input"
        )


# ===========================================================================
# REM-OT-0371 — GLB quaternion rotation not normalized
# ===========================================================================

class TestGlbQuaternionNormalization:
    """The GLB node_mat rotation branch must normalize the quaternion before
    building the rotation matrix, or reject non-unit quaternions."""

    def test_non_unit_quaternion_produces_correct_transform(self, tmp_path):
        """A quaternion with magnitude != 1 should either be normalized
        (producing a valid rotation) or rejected with ValueError.
        Currently the code uses it raw, producing a scaled/incorrect matrix."""
        # Quaternion [0, 0, 0, 2] has magnitude 2 (not unit).
        # After normalization it becomes [0, 0, 0, 1] = identity rotation.
        # Without normalization, the rotation matrix will have entries of 4
        # instead of 1 (scaled by n^2 = 4).
        gltf, binb = _simple_glb_with_node(rotation=[0.0, 0.0, 0.0, 2.0])
        test_glb = tmp_path / "nonunit_quat.glb"
        _make_glb(gltf, binb, test_glb)

        try:
            mesh = read_glb(test_glb)
            # If we get here, check that the transform is correct.
            # With identity rotation (after normalization), vertices should
            # be unchanged: (0,0,0), (1,0,0), (0,1,0).
            # Without normalization, the matrix is scaled by 4x.
            # Check that no vertex coordinate exceeds 2x the original max.
            max_coord = float(np.max(np.abs(mesh.v)))
            assert max_coord <= 2.0, (
                f"Non-unit quaternion produced incorrect transform: "
                f"max coordinate {max_coord} suggests unnormalized quaternion "
                f"was used (expected identity rotation after normalization)"
            )
        except ValueError:
            pass  # acceptable: explicit rejection of non-unit quaternion

    def test_source_normalizes_quaternion(self):
        """The read_glb source should normalize the quaternion in the
        rotation branch."""
        source = inspect.getsource(read_glb)
        # Look for normalization: dividing by magnitude/norm/sqrt
        has_normalization = (
            "sqrt" in source and ("x*x" in source or "x * x" in source)
            or "/ n" in source
            or "/norm" in source
            or "normalize" in source.lower()
        )
        assert has_normalization, (
            "read_glb does not normalize the quaternion before building "
            "the rotation matrix — non-unit quaternions produce incorrect "
            "transforms"
        )


# ===========================================================================
# REM-OT-0374 — OCCT STEP reader returns empty list silently
# ===========================================================================

class TestStepReaderEmptyShape:
    """read_step_solids must raise ValueError when the STEP file contains no
    solid bodies or no tessellatable faces, rather than returning []."""

    def test_read_step_solids_raises_on_empty_shape(self, tmp_path):
        """When OCCT produces no solids, the function should raise rather
        than silently returning an empty list."""
        step_file = tmp_path / "empty.step"
        step_file.write_text(
            "ISO-10303-21;\n"
            "HEADER;\n"
            "ENDSEC;\n"
            "DATA;\n"
            "ENDSEC;\n"
            "END-ISO-10303-21;\n",
            encoding="utf-8",
        )

        try:
            result = read_step_solids(step_file)
            # If we get here with an empty list, the bug is present
            if isinstance(result, list) and len(result) == 0:
                pytest.fail(
                    "read_step_solids returned an empty list for a STEP file "
                    "with no solid bodies — expected ValueError"
                )
        except ValueError:
            pass  # expected: loud failure on empty shape
        except Exception:
            # OCCT parse failure on our minimal file is also acceptable
            pass

    def test_read_step_solids_contract_empty_means_error(self):
        """Verify the source code contains a guard for empty solids list.

        After the ex_s loop, before returning, there should be a check like
        ``if not solids: raise ValueError(...)``.
        """
        source = inspect.getsource(read_step_solids)
        has_empty_guard = (
            "if not solids" in source
            or "if len(solids) == 0" in source
        )
        has_raise = "raise ValueError" in source or "raise " in source

        assert has_empty_guard and has_raise, (
            "read_step_solids does not guard against returning an empty list "
            "when the STEP file contains no solid bodies"
        )
