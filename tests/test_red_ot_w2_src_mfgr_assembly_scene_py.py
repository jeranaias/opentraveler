"""Wave 2 regression tests for src/mfgr/assembly/scene.py (OT-W2-ASSEMBLY-SCENE-PY)."""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.assembly import scene
from mfgr.assembly.bom_io import BomError
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Consume,
    mat4_identity,
    mat4_translate,
)


def _sample_draft() -> tuple[AssemblyDraft, dict]:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", kind="part", description="Frame"),
            "FX1": AsmItem(part_number="FX1", kind="fixture", box_mm=(200.0, 100.0, 20.0), tags=["Surface"]),
        },
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1.0, placement=mat4_translate(10.0, 0.0, 0.0))],
    )
    d = AssemblyDraft(
        id="asm_s1",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Fit", consumes=[Consume(line="L001", qty=1.0)])],
    )
    bounds = {"P1": (np.array([0.0, 0.0, 0.0]), np.array([50.0, 20.0, 10.0]))}
    return d, bounds


def test_affine_matrix_validation_raises_bom_error_with_line_id_rem_ot_0430() -> None:
    d, bounds = _sample_draft()
    ln = d.mbom.lines[0]
    with pytest.raises(BomError, match="L001"):
        scene.Instance(id="L001", line=ln, item="P1", matrix=[1.0, 0.0, 0.0])

    # Non-affine bottom row must raise BomError naming the line id
    bad_bottom = mat4_identity()
    bad_bottom[12] = 2.0
    with pytest.raises(BomError, match="L001"):
        scene.Instance(id="L001", line=ln, item="P1", matrix=bad_bottom)

    inst = scene.Instance(id="L001", line=ln, item="P1", matrix=mat4_identity())
    inst.matrix[15] = 0.0
    with pytest.raises(BomError, match="L001"):
        scene.world_box(inst, bounds)


def test_instance_step_accepts_precomputed_op_map_rem_ot_0429() -> None:
    d, _ = _sample_draft()
    inst = scene.instances(d.mbom)[0]
    at = scene.op_of_line(d)
    assert scene.instance_step(d, inst) == 10
    assert scene.instance_step(d, inst, op_map=at) == 10


def test_scene_single_pass_bom_traversal_rem_ot_0433(monkeypatch) -> None:
    d, bounds = _sample_draft()
    calls = {"n": 0}
    orig_instances = scene.instances

    def counting_instances(bom, include_kinds=("part", "buy")):
        calls["n"] += 1
        return orig_instances(bom, include_kinds=include_kinds)

    monkeypatch.setattr(scene, "instances", counting_instances)
    sc = scene.scene(d, bounds)
    assert calls["n"] == 1
    assert sc["size_mm"] == pytest.approx(50.0)


def test_scene_flags_missing_product_box_without_fake_1000mm_rem_ot_0428() -> None:
    d, _ = _sample_draft()
    sc = scene.scene(d, {})
    assert sc["box"] is None
    assert sc["size_mm"] is None
    assert sc["box_unavailable"] is True
    assert sc["instances"][0]["approach"] == [0.0, 0.0, 0.0]


def test_scene_fixtures_expose_matrix_and_world_box_rem_ot_0431() -> None:
    d, bounds = _sample_draft()
    sc = scene.scene(d, bounds)
    fx = sc["fixtures"]["FX1"]
    assert fx["matrix"] == mat4_identity()
    assert fx["surface"] is True
    assert fx["world_box"] == [[-100.0, -50.0, 0.0], [100.0, 50.0, 20.0]]
