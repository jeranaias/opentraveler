"""Wave 2 regression tests for src/mfgr/assembly/dfa.py Part 1 (OT-W2-ASSEMBLY-DFA-PY-P1)."""

from __future__ import annotations

from unittest.mock import patch

import numpy as np
import pytest

from mfgr.assembly import dfa, example, mesh as M
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Clash,
    Collisions,
    Consume,
    Contact,
    Contacts,
    Locate,
)


def test_open_mesh_thickness_fallback_and_routed_family_case_rem_ot_0222_0223() -> None:
    # Open triangle strip (not closed manifold): 2V/S must NOT run; thickness must fall back to AABB min extent (12 mm)
    open_panel = M.Mesh(
        v=np.array([[0.0, 0.0, 0.0], [100.0, 0.0, 0.0], [100.0, 80.0, 0.0], [0.0, 80.0, 12.0]], dtype=float),
        f=np.array([[0, 1, 2], [0, 2, 3]], dtype=np.int64),
    )
    bom = Bom(root="TOP", items={"TOP": AsmItem(part_number="TOP", kind="assembly")}, lines=[])
    d = AssemblyDraft(id="dfa1", root="TOP", ebom=bom, mbom=bom)
    t_val = dfa._mesh_thickness_mm(d, "OPEN", "L001", {"OPEN": open_panel})
    assert t_val == pytest.approx(12.0, abs=1e-6)

    # Uppercase composite/routed families normalized consistently
    comp_it = AsmItem(part_number="SK", family="MOULDED_SHELL", description="Shell")
    sheet_it = AsmItem(part_number="SH", family="Routed_Panel", description="Frame")
    assert dfa._is_routed_or_sheet(comp_it, "default") is False
    assert dfa._is_routed_or_sheet(sheet_it, "default") is True


def test_blocked_path_self_op_no_access_warning_and_cr_provenance_rem_ot_0224_0220_0225_0221_0228_0229() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", kind="part", description="Rib", mesh="P1.glb"),
            "P2": AsmItem(part_number="P2", kind="part", description="Clip", mesh="P2.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1),
            BomLine(id="L002", parent="TOP", child="P2", find=2),
        ],
    )
    d = AssemblyDraft(
        id="dfa_prov",
        root="TOP",
        revision="B",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(
                seq=10,
                title="Bond pair",
                kind="bond",
                consumes=[Consume(line="L001", qty=1), Consume(line="L002", qty=1)],
                locate={"L001": Locate(method="slot"), "L002": Locate(method="pin")},
            )
        ],
        collisions=Collisions(
            key="k1",
            tol_mm=0.2,
            step_mm=5.0,
            clashes=[Clash(kind="path", op=10, a="L001", b="L002", depth_mm=1.0)],
        ),
        contacts=Contacts(
            key="ck",
            tol_mm=0.2,
            boxes={"L001": ((0.0, 0.0, 0.0), (10.0, 10.0, 10.0)), "L002": ((0.0, 0.0, 0.0), (10.0, 10.0, 10.0))},
            pairs=[Contact(a="L001", b="L002", gap_mm=0.0, patch=((0.0, 0.0, 0.0), (10.0, 10.0, 10.0)))],
        ),
    )

    # Blocked path in same op 10 must NOT cite "(currently op 10)" self-referentially
    fixes = dfa._fixes_for_blocked_path(d, "Rib", "P2", "Clip", op_seq=10, b_key="L002")
    assert "currently op 10" not in fixes[0].action

    # Empty access_checks + meshes=None marks access_evaluated=False and records warning
    # Also support-derived fixture checks agree via shared active_fx
    with patch.object(dfa.sup, "analyse", return_value=None):
        rep = dfa.analyse_dfa(d, meshes=None, shop=example.shop())
    assert rep.access_evaluated is False
    assert any("not evaluated" in w for w in rep.warnings)
    assert rep.findings
    bundle = dfa.change_requests(rep)
    assert bundle["access_evaluated"] is False
    assert bundle["generated_from_revision"] == "B"
    assert "content_hash" in bundle and len(bundle["content_hash"]) == 16
    first_cr = bundle["change_requests"][0]
    assert first_cr["global_id"] == f"CR-{d.id}-B-{rep.findings[0].id}"
    assert "content_hash" in first_cr

    # DfaFinding validator rejects invalid category or blank gate
    with pytest.raises(ValueError, match="category"):
        dfa.DfaFinding(id="DFA-001", category="bogus", gate="ASM-09", op=10, title="t", detail="d")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="gate"):
        dfa.DfaFinding(id="DFA-001", category="overlap", gate="  ", op=10, title="t", detail="d")
