"""REM-OT-0368: Unbounded recursion in GLB node walk causes stack overflow.

The ``walk`` inner function inside ``read_glb`` recurses without a depth limit
and without tracking visited node indices.  A malformed GLB with a cycle in the
node graph (e.g. node 0 lists node 1 as a child and node 1 lists node 0) or an
extremely deep chain will exhaust the Python call stack instead of raising a
controlled ``ValueError``.

These tests build minimal in-memory GLB byte payloads that exercise both
scenarios and assert that ``read_glb`` raises ``ValueError`` rather than
crashing with ``RecursionError`` or hanging.
"""

from __future__ import annotations

import json
import struct
import textwrap
from pathlib import Path

import pytest

from mfgr.assembly.mesh import read_glb


# ---------------------------------------------------------------------------
# Helpers: build minimal GLB byte blobs with controlled node graphs
# ---------------------------------------------------------------------------

def _build_glb(gltf: dict, binb: bytes = b"") -> bytes:
    """Pack a glTF JSON dict and optional binary chunk into a valid GLB container."""
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    binb += b"\0" * (-len(binb) % 4)
    total = 12 + 8 + len(js) + 8 + len(binb)
    return (
        struct.pack("<III", 0x46546C67, 2, total)
        + struct.pack("<II", len(js), 0x4E4F534A) + js
        + struct.pack("<II", len(binb), 0x004E4942) + binb
    )


def _minimal_glb_with_node_cycle() -> bytes:
    """GLB where node 0 and node 1 form a cycle (0 -> 1 -> 0).

    Neither node carries a mesh, so no geometry is needed — only the node
    graph matters.  The current code will recurse infinitely.
    """
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [
            {"children": [1]},   # node 0
            {"children": [0]},   # node 1  (cycle back to 0)
        ],
    }
    return _build_glb(gltf)


def _minimal_glb_with_self_cycle() -> bytes:
    """GLB where node 0 is its own child (self-referencing cycle)."""
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [
            {"children": [0]},   # node 0 references itself
        ],
    }
    return _build_glb(gltf)


def _minimal_glb_with_deep_chain(depth: int) -> bytes:
    """GLB with a linear node chain of *depth* levels (0 -> 1 -> ... -> depth-1).

    The last node is a leaf.  A depth exceeding the recursion limit will
    trigger ``RecursionError`` in the current implementation.
    """
    nodes = []
    for i in range(depth):
        if i < depth - 1:
            nodes.append({"children": [i + 1]})
        else:
            nodes.append({})  # leaf
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": nodes,
    }
    return _build_glb(gltf)


# ---------------------------------------------------------------------------
# Fixtures: write GLB bytes to temporary files for read_glb to consume
# ---------------------------------------------------------------------------

@pytest.fixture()
def cycle_glb(tmp_path: Path) -> Path:
    p = tmp_path / "cycle.glb"
    p.write_bytes(_minimal_glb_with_node_cycle())
    return p


@pytest.fixture()
def self_cycle_glb(tmp_path: Path) -> Path:
    p = tmp_path / "self_cycle.glb"
    p.write_bytes(_minimal_glb_with_self_cycle())
    return p


@pytest.fixture()
def deep_chain_glb(tmp_path: Path) -> Path:
    """A chain deeper than any reasonable recursion cap (512 levels)."""
    p = tmp_path / "deep_chain.glb"
    p.write_bytes(_minimal_glb_with_deep_chain(512))
    return p


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestGLBNodeWalkCycleDetection:
    """read_glb must detect cycles in the node graph and raise ValueError."""

    def test_two_node_cycle_raises_value_error(self, cycle_glb: Path) -> None:
        """A GLB with nodes 0 <-> 1 forming a cycle must raise ValueError,
        not RecursionError or a hang."""
        with pytest.raises(ValueError, match=r"(?i)(cycle|circular|loop)"):
            read_glb(cycle_glb)

    def test_self_referencing_node_raises_value_error(self, self_cycle_glb: Path) -> None:
        """A GLB where a node is its own child must raise ValueError."""
        with pytest.raises(ValueError, match=r"(?i)(cycle|circular|loop)"):
            read_glb(self_cycle_glb)


class TestGLBNodeWalkDepthLimit:
    """read_glb must enforce a maximum recursion depth and raise ValueError."""

    def test_deep_chain_exceeding_limit_raises_value_error(self, deep_chain_glb: Path) -> None:
        """A GLB with a 512-level node chain must raise ValueError (depth cap
        exceeded), not RecursionError."""
        with pytest.raises(ValueError, match=r"(?i)(depth|too deep|exceed)"):
            read_glb(deep_chain_glb)

    def test_deep_chain_does_not_raise_recursion_error(self, deep_chain_glb: Path) -> None:
        """Regression guard: the error must be ValueError, never RecursionError."""
        with pytest.raises(ValueError):
            read_glb(deep_chain_glb)
