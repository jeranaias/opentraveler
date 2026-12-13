"""Wave 2 regression tests for src/mfgr/assembly/draft.py Part 2 (OT-W2-ASSEMBLY-DRAFT-PY-P2)."""

from __future__ import annotations

from mfgr.assembly import draft
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume


def test_path_rejects_non_3d_approach_dir_rem_ot_0269() -> None:
    pts_bad2, why2 = draft._path({"approach": {"dir": [0.0, -1.0], "distance_mm": 50.0}}, None)
    assert pts_bad2 == [] and why2 is not None
    pts_bad4, why4 = draft._path({"approach": {"dir": [0.0, 0.0, -1.0, 1.0], "distance_mm": 50.0}}, None)
    assert pts_bad4 == [] and why4 is not None
    pts_ok, why_ok = draft._path({"approach": {"dir": [0.0, 0.0, -1.0], "distance_mm": 50.0}}, None)
    assert why_ok is None and pts_ok == [[0.0, 0.0, 50.0], [0.0, 0.0, 0.0]]


def test_kits_serializes_carried_fixtures_consistently_rem_ot_0270() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", kind="part"),
            "P2": AsmItem(part_number="P2", kind="part"),
            "JIG": AsmItem(part_number="JIG", kind="fixture", description="Build jig", tags=["surface"]),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1),
            BomLine(id="L002", parent="TOP", child="P2", find=2),
        ],
    )
    ops = [
        AsmOp(seq=10, title="Stage", consumes=[Consume(line="L001", qty=1)], fixtures=["JIG"]),
        AsmOp(seq=20, title="Carry", consumes=[Consume(line="L002", qty=1)], fixtures=[]),
    ]
    d = AssemblyDraft(id="k1", root="TOP", ebom=bom, mbom=bom, operations=ops)
    rows = draft.kits(d)
    assert rows[1]["fixtures_inherited"] is True
    assert [f["part_number"] for f in rows[1]["fixtures"]] == ["JIG"]
    assert [f["part_number"] for f in rows[1]["fixtures_carried"]] == ["JIG"]
