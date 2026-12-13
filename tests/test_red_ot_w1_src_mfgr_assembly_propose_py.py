"""Regression tests for src/mfgr/assembly/propose.py (REM-OT-0384, 0385, 0392, 0399)."""

from __future__ import annotations

import numpy as np

from mfgr.assembly import collide, mesh as M, propose, support
from mfgr.assembly.model import AssemblyDraft, AsmItem, Bom, BomLine
from mfgr.assembly.propose import AccessEnvelope


def test_sub_step_segment_with_include_end_false_still_checks_overlap_rem_ot_0384() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "OBS": AsmItem(part_number="OBS", kind="part", description="Obstacle", mesh="O.glb"),
            "MOV": AsmItem(part_number="MOV", kind="part", description="Mover", mesh="M.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="OBS", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="MOV", find=2, qty=1),
        ],
    )
    meshes = {
        "OBS": M.box(2.0, 20.0, 20.0, (0.0, 0.0, 0.0)),
        "MOV": M.box(2.0, 10.0, 10.0, (0.0, 0.0, 0.0)),
    }
    d = AssemblyDraft(id="asm_seg", root="TOP", ebom=bom, mbom=bom)
    bodies, _ = collide._bodies(d, meshes)
    for i, b in enumerate(bodies.values()):
        b.sample(None, seed=i + 1)

    # Start at -4 (clear), end at +4 (overlap at midpoint 0); L=8 <= step=20 => n=1, ks_all empty
    ok, blk = propose._segment_clear(
        ["L002"],
        bodies,
        ["L001"],
        np.array([-4.0, 0.0, 0.0]),
        np.array([4.0, 0.0, 0.0]),
        d,
        tol=0.2,
        step=20.0,
        clear=0.0,
        include_end=False,
    )
    assert ok is False
    assert blk == "L001"


def test_missing_mesh_returns_unverified_clear_false_rem_ot_0385() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "P1": AsmItem(part_number="P1", kind="part", description="Missing mesh"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1)],
    )
    d = AssemblyDraft(id="asm_miss", root="TOP", ebom=bom, mbom=bom)
    res = propose.find_insertion_path(["L001"], {}, [], support.orientation_matrix("upright"), d)
    assert res["clear"] is False
    assert res["kind"] == "unverified"
    assert res["blocked_by"] == "missing_mesh"
    assert res["unverified"] is True


def test_access_hand_envelope_requires_both_wrist_orientations_clear_rem_ot_0392() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "WALL": AsmItem(part_number="WALL", kind="part", description="Wall", mesh="W.glb"),
            "TGT": AsmItem(part_number="TGT", kind="part", description="Target", mesh="T.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="WALL", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="TGT", find=2, qty=1),
        ],
    )
    # u=(0,0,1): e1 is Y/X, test hand_mm=(40, 160, 120) so 1st wrist orientation (40 along blocked axis)
    # clears while 2nd wrist orientation (160 along blocked axis, +-67.2 mm) hits WALL (span 25..75 along +/-X).
    meshes = {
        "WALL": M.box(50.0, 20.0, 80.0, (50.0, 0.0, 80.0)),
        "TGT": M.box(10.0, 10.0, 10.0, (0.0, 0.0, 5.0)),
    }
    d = AssemblyDraft(id="asm_acc", root="TOP", ebom=bom, mbom=bom)
    bodies, _ = collide._bodies(d, meshes)
    env = AccessEnvelope(tool_diameter_mm=16.0, tool_reach_mm=30.0, hand_mm=(40.0, 160.0, 120.0))
    blk, _dist = propose._access_dir_blocker(
        np.array([0.0, 0.0, 5.0]),
        np.array([10.0, 10.0, 10.0]),
        np.array([-5.0, -5.0, 0.0]),
        np.array([5.0, 5.0, 10.0]),
        "bond",
        np.array([0.0, 0.0, 1.0]),
        env,
        ["L001"],
        bodies,
    )
    assert blk == "L001"


def test_search_asm_sequence_empty_bom_handles_empty_pool_rem_ot_0399() -> None:
    bom = Bom(root="TOP", items={"TOP": AsmItem(part_number="TOP", kind="assembly", description="Empty")}, lines=[])
    d = AssemblyDraft(id="asm_emp", root="TOP", ebom=bom, mbom=bom)
    g = support._Graph({}, {}, {})
    orient, base, segs, lost = propose._search_asm_sequence(
        "TOP", [], {}, {}, g, [[]], {}, {}, {}, d, 0.2, 5.0, {}
    )
    assert orient == "upright"
    assert base == []
    assert segs == []
    assert lost == set()
