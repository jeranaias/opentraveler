"""Wave 2 regression tests for src/mfgr/assembly/feasibility.py (OT-W2-ASSEMBLY-FEASIBILITY-PY)."""

from __future__ import annotations

import numpy as np

from mfgr.assembly import feasibility
from mfgr.assembly import mesh as M
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume, mat4_translate


def _ring_and_post() -> tuple[AssemblyDraft, dict[str, M.Mesh]]:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "WALL": AsmItem(part_number="WALL", mesh="wall.glb"),
            "PIN": AsmItem(part_number="PIN", mesh="pin.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="WALL", find=1, placement=mat4_translate(0.0, 0.0, 0.0)),
            BomLine(id="L002", parent="TOP", child="PIN", find=2, placement=mat4_translate(0.0, 0.0, 0.0)),
        ],
    )
    op1 = AsmOp(seq=10, title="Wall", consumes=[Consume(line="L001", qty=1)], paths={"L001": [[0.0, 0.0, 50.0], [0.0, 0.0, 0.0]]})
    op2 = AsmOp(seq=20, title="Pin", consumes=[Consume(line="L002", qty=1)], paths={"L002": [[0.0, 0.0, 50.0], [0.0, 0.0, 0.0]]})
    d = AssemblyDraft(id="f1", root="TOP", ebom=bom, mbom=bom, operations=[op1, op2])
    meshes = {
        "WALL": M.box(40.0, 40.0, 10.0, center=(0.0, 0.0, 5.0)),
        "PIN": M.box(6.0, 6.0, 30.0, center=(80.0, 0.0, 15.0)),
    }
    return d, meshes


def test_feasibility_key_reflects_mesh_content_and_deterministic_report_rem_ot_0301_0309_0310() -> None:
    d, meshes = _ring_and_post()
    meshes2 = {**meshes, "PIN": M.box(8.0, 8.0, 30.0, center=(80.0, 0.0, 15.0))}
    assert feasibility.feasibility_key(d, "ck", meshes=meshes) != feasibility.feasibility_key(d, "ck", meshes=meshes2)

    rep1 = feasibility.analyse(d, meshes, "ck", workers=1)
    rep2 = feasibility.analyse(d, meshes, "ck", workers=2)
    assert rep1.findings == rep2.findings


def test_point_in_2d_slice_det_floor_and_t_sanity_rem_ot_0297() -> None:
    seg_a = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]], dtype=np.float64)
    seg_b = np.array([[10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]], dtype=np.float64)
    assert feasibility._point_in_2d_slice(np.array([5.0, 5.0]), seg_a, seg_b) is True
    assert feasibility._point_in_2d_slice(np.array([25.0, 5.0]), seg_a, seg_b) is False


def test_directional_slab_sweep_and_small_part_escape_step_rem_ot_0299_0302() -> None:
    d, meshes = _ring_and_post()
    # Long diagonal move far from obstacle exercises directional slab query without false hit
    d.operations[1].paths["L002"] = [[200.0, 200.0, 200.0], [0.0, 0.0, 0.0]]
    rep = feasibility.analyse(d, meshes, "ck", workers=1)
    assert [f for f in rep.findings if f.kind == "path_through_solid"] == []
