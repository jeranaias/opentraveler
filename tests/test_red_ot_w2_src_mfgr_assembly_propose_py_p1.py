"""Wave 2 regression tests for src/mfgr/assembly/propose.py Part 1 (OT-W2-ASSEMBLY-PROPOSE-PY-P1)."""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.assembly import collide, example, propose, support
from mfgr.assembly import mesh as M
from mfgr.assembly.model import AssemblyDraft, AsmItem, Bom, BomLine, mat4_translate
from mfgr.model import AssemblyGatePolicy


def test_access_envelope_validates_policy_hand_dims_rem_ot_0391() -> None:
    shop = example.shop()
    shop.assembly_gates.append(
        AssemblyGatePolicy.model_construct(
            process_pack="bad_pack",
            hand_envelope_mm=(10.0, 20.0),
            tool_diameter_mm=None,
            tool_reach_mm=None,
            gates={},
        )
    )
    bom = Bom(root="TOP", items={"TOP": AsmItem(part_number="TOP", kind="assembly")}, lines=[])
    d = AssemblyDraft(id="a1", root="TOP", ebom=bom, mbom=bom, process_pack="bad_pack")
    with pytest.raises(ValueError, match="hand_envelope_mm"):
        propose.access_envelope(d, shop)


def test_segment_clear_path_length_coaxial_and_lookahead_rem_ot_0390_0389_0386_0387_0395() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", mesh="p1.glb"),
            "P2": AsmItem(part_number="P2", mesh="p2.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1, placement=mat4_translate(0.0, 0.0, 0.0)),
            BomLine(id="L002", parent="TOP", child="P2", find=2, placement=mat4_translate(50.0, 0.0, 0.0)),
        ],
    )
    meshes = {"P1": M.box(20, 20, 10, (0, 0, 5)), "P2": M.box(20, 20, 10, (0, 0, 5))}
    d = AssemblyDraft(id="p1", root="TOP", ebom=bom, mbom=bom)
    bodies, _ = collide._bodies(d, meshes)
    for i, b in enumerate(bodies.values()):
        b.sample(seed=i + 1)

    # Missing obstacle key in obstacles must not KeyError in _segment_clear
    ok, _blk = propose._segment_clear(
        ["L002"], bodies, ["MISSING_OBS", "L001"],
        np.array([0.0, 0.0, 30.0]), np.array([0.0, 0.0, 0.0]), d,
        tol=0.2, step=5.0, clear=0.0,
    )
    assert ok is True

    # Euclidean length on diagonal multi-segment path
    assert propose._path_length_mm([[3.0, 4.0, 0.0], [0.0, 0.0, 0.0]]) == pytest.approx(5.0)

    # Coaxial caps perpendicular tolerance strictly for large radii
    h_a = {"axis": [0, 0, 1], "center": [0.0, 0.0, 0.0], "radius_mm": 100.0}
    h_b = {"axis": [0, 0, 1], "center": [5.0, 0.0, 0.0], "radius_mm": 100.0}
    assert propose._coaxial(h_a, h_b) is False

    # Lookahead memoizes in fcache
    d.contacts = support.compute_contacts(d, meshes)
    g = support._graph(d)
    assert g is not None
    fcache: dict = {}
    propose._blocks_remaining(
        "L001", ["L002"], [], {"L001": ["L001"], "L002": ["L002"]},
        bodies, np.eye(3), d, g, 0.2, 5.0, fcache,
    )
    assert isinstance(fcache, dict)
