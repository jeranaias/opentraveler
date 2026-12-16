"""Wave 2 regression tests for src/mfgr/assembly/propose.py Part 2 (OT-W2-ASSEMBLY-PROPOSE-PY-P2)."""

from __future__ import annotations

import math

import pytest

from mfgr.assembly import mesh as M
from mfgr.assembly import propose, support
from mfgr.assembly.model import AssemblyDraft, AsmItem, Bom, BomLine, mat4_translate


def test_search_asm_empty_base_options_and_bucket4_without_closure_rem_ot_0394_0400_0405() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "SUB": AsmItem(part_number="SUB", kind="assembly"),  # subassembly with no classified children
            "WIRE": AsmItem(part_number="WIRE", kind="buy", description="Sensor harness", tags=["electrical"]),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="SUB", find=1),
            BomLine(id="L002", parent="TOP", child="WIRE", find=2),
        ],
    )
    d = AssemblyDraft(id="p2", root="TOP", ebom=bom, mbom=bom, declared_mass_kg=1.0)
    ops, _sugs, _acc, _gs = propose.propose_assembly(d, {}, None)
    # SUB fallback op avoids own_ops[0] IndexError; bucket-4 WIRE emits function test even without bucket-5 closure
    assert any(o.kind == "test" for o in ops)
    assert any("SUB" in o.title for o in ops)

    # Empty base_options does not dereference best_init=None
    g = support._Graph(inst_of={}, adj={}, boxes={}, normals={})
    orient, fx, segs, lost = propose._search_asm_sequence(
        "TOP", ["L002"], {"L002": (4, 0.5, 2)}, {"L002": 4}, g, [], {}, {}, {}, d, 0.2, 5.0, {}
    )
    assert orient == "upright" and fx == [] and lost == {"L002"} and segs

    # Non-finite tolerance raises ValueError in propose_assembly
    d_bad = AssemblyDraft(
        id="pbad", root="TOP", ebom=bom, mbom=bom,
        tolerances={"path_step_mm": 5.0},
    )
    d_bad.tolerances["path_step_mm"] = math.nan
    with pytest.raises(ValueError, match="finite"):
        propose.propose_assembly(d_bad, {})

    # Regular mesh-backed run works cleanly
    m = M.box(20, 20, 10, (0, 0, 5))
    bom2 = Bom(
        root="TOP",
        items={"TOP": AsmItem(part_number="TOP", kind="assembly"), "P1": AsmItem(part_number="P1", mesh="p1.glb")},
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, placement=mat4_translate(0, 0, 0))],
    )
    ops2, _, _, _ = propose.propose_assembly(AssemblyDraft(id="p3", root="TOP", ebom=bom2, mbom=bom2), {"P1": m})
    assert len(ops2) >= 2
