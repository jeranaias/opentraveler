"""Regression tests for src/mfgr/assembly/dfa.py (REM-OT-0218, 0219, 0226)."""

from __future__ import annotations

from pathlib import Path

from mfgr.assembly import dfa, example
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Clash,
    Collisions,
    Consume,
    GateWaiver,
)
from mfgr.model import AssemblyGatePolicy


def _bond_draft() -> AssemblyDraft:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "P1": AsmItem(part_number="P1", kind="part", description="Panel", mesh="P1.glb"),
            "P2": AsmItem(part_number="P2", kind="part", description="Clip", mesh="P2.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="P2", find=2, qty=1),
        ],
    )
    return AssemblyDraft(
        id="asm_dfa_reg",
        root="TOP",
        process_pack="flat_cut_composite",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(
                seq=10,
                title="Bond clip",
                kind="bond",
                consumes=[Consume(line="L001", qty=1), Consume(line="L002", qty=1)],
                locate={},
                method=None,
            )
        ],
        collisions=Collisions(
            key="k1",
            tol_mm=0.2,
            step_mm=5.0,
            clashes=[Clash(kind="interference", op=10, a="L001", b="L002", depth_mm=2.5)],
        ),
    )


def test_dfa_never_emits_asm04_outside_gate_contract_rem_ot_0218() -> None:
    from mfgr.assembly.model import MethodStatement

    d = _bond_draft()
    # Provide hold method so bond_no_fx and not needs_hold_stmt branch is exercised
    d.operations[0].method = MethodStatement(hold="manual clamp")
    rep = dfa.analyse_dfa(d, shop=example.shop())
    gates = {f.gate for f in rep.findings}
    assert "ASM-04" not in gates
    assert gates <= {"ASM-08", "ASM-09", "ASM-10", "ASM-11", "ASM-12", "ASM-13", "ACCESS"}


def test_dfa_respects_warn_policy_and_named_waivers_rem_ot_0219() -> None:
    d = _bond_draft()
    d.waivers = [
        GateWaiver(
            id="W001",
            gate="ASM-09",
            ref="op:10:L001",
            op=10,
            op_seq=10,
            part_ref="L001",
            reason="Verified trim tolerance removes actual overlap on shop floor",
            by="j.engineer",
            at="2026-01-01T00:00:00Z",
        )
    ]
    shop = example.shop()
    shop.assembly_gates = [
        AssemblyGatePolicy(process_pack="flat_cut_composite", gates={"ASM-11": "warn", "ASM-12": "warn"})
    ]
    rep = dfa.analyse_dfa(d, shop=shop)
    assert rep.findings == []
    assert rep.counts["total"] == 0
    assert dfa.change_requests(rep)["change_requests"] == []


def test_dfa_pdf_paginates_oversized_finding_without_clipping_rem_ot_0226(tmp_path: Path) -> None:
    import base64
    import re
    import zlib

    from mfgr.assembly.dfa import DfaFinding, DfaFix, DfaReport

    d = _bond_draft()
    huge_detail = " ".join(f"Segment{i}: lengthy geometric clearance check detail line." for i in range(280))
    huge_fixes = [
        DfaFix(
            kind="notch",
            label=f"Fix {j}",
            action=" ".join(f"Trim step {k} around interfering flange." for k in range(40)),
        )
        for j in range(3)
    ]
    rep = DfaReport(
        assembly_id=d.id,
        root=d.root,
        revision=d.revision,
        process_pack=d.process_pack,
        counts={"overlap": 1, "total": 1},
        findings=[
            DfaFinding(
                id="DFA-001",
                category="overlap",
                severity="critical",
                gate="ASM-09",
                op=10,
                line="L001",
                part_number="P1",
                title="Oversized overlap finding",
                detail=huge_detail,
                suggested_fixes=huge_fixes,
            )
        ],
    )
    out = dfa.dfa_pdf(d, rep, tmp_path / "oversized_dfa.pdf", example.shop())
    assert out.is_file()
    raw = out.read_bytes()
    assert raw[:4] == b"%PDF"
    count_m = re.search(rb"/Count\s+(\d+)", raw)
    assert count_m is not None and int(count_m.group(1)) >= 2
    decoded: list[bytes] = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.DOTALL):
        chunk = m.group(1).strip()
        try:
            if chunk.endswith(b"~>"):
                chunk = base64.a85decode(chunk[:-2], adobe=False)
            decoded.append(zlib.decompress(chunk))
        except (ValueError, zlib.error):
            decoded.append(chunk)
    joined = b"\n".join(decoded)
    assert b"truncated" in joined
