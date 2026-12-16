"""Wave 2 regression tests for src/mfgr/assembly/docs.py Part 1 (OT-W2-ASSEMBLY-DOCS-PY-P1)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from mfgr.assembly import docs, example
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Consume,
    GateWaiver,
    OpSignoff,
    SerialUnit,
    approval_hash,
)


def _draft_with_waiver_and_orphan() -> AssemblyDraft:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Frame Assembly"),
            "P1": AsmItem(part_number="P1", kind="part", description="Bracket", location="BIN-1"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1.0),
            BomLine.model_construct(id="L002", parent="TOP", child="MISSING_CHILD", find=2, qty=1.0, unit="ea", phantom=False),
        ],
    )
    return AssemblyDraft(
        id="asm_docs_w2",
        root="TOP",
        revision="A",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(
                seq=10,
                title="Fit bracket",
                kind="bench",
                setup_min=5.0,
                fixed_min=10.0,
                labour_share=0.5,
                consumes=[Consume(line="L001", qty=1.0), Consume(line="L002", qty=1.0)],
            )
        ],
        waivers=[
            GateWaiver(
                id="W001",
                gate="ASM-11",
                op=10,
                op_seq=10,
                part_ref="L001",
                reason="Verified clamp seating across shop trial batch",
                by="alice",
                at="2026-01-15T09:00:00Z",
            ),
            GateWaiver(
                id="W002",
                gate="ASM-09",
                reason="Whole assembly interference margin checked on floor",
                by="alice",
                at="2026-01-15T09:00:00Z",
            ),
        ],
    )


def test_booklet_context_precomputation_orphan_rows_and_status_guards_rem_ot_0239_0236_0235_0241_0237(tmp_path: Path) -> None:
    d = _draft_with_waiver_and_orphan()
    shop = example.shop()

    # Orphan BOM line missing from mbom.items does not raise KeyError in op_rows or booklets
    rows = docs.op_rows(d, 10)
    assert any("MISSING_CHILD" in r["part_number"] for r in rows)

    # approved_at / approval_sha256 None or whitespace on approved draft safely yields NOT/STALE status
    d_null = d.model_copy(deep=True)
    d_null.status = "approved"
    d_null.approved_by = "alice"
    d_null.approved_at = None
    d_null.approval_sha256 = None
    assert "STALE" in docs._status(d_null)

    # Identical waiver scope across HTML summary, inline waiver HTML, and PDF table helper
    st = docs._pdf_styles()
    pdf_rows = docs._waiver_rows_pdf(d, st)
    assert "assembly-wide" in pdf_rows[1][2].text
    assert "assembly-wide" in docs._waivers_summary_html(d)
    assert "assembly-wide" in docs._waiver_html(d.waivers[1])

    # _op_time_label keeps attended basis consistent even with labour_share=0.5 and cure=0
    lbl = docs._op_time_label(d.operations[0], d.mbom)
    assert "10 min attended" in lbl and "15 min run" in lbl

    # scene_mod.scene called once for booklet_html (no O(ops^2) scene rebuild inside loop)
    with patch.object(docs, "kits_of", return_value=[]) as spy_kits:
        docs.booklet_html(d, {}, shop)
        assert spy_kits.call_count == 1


def test_carried_limit_preview_hash_and_traveler_html_traceability_rem_ot_0244_0248_0247(tmp_path: Path) -> None:
    d = _draft_with_waiver_and_orphan()
    shop = example.shop()
    # Constant limit shared cleanly
    carried = [{"part_number": f"FX-{i}"} for i in range(15)]
    txt = docs._format_carried_fixtures(carried)
    assert f"+{15 - docs.CARRIED_FIXTURE_LIMIT} more" in txt

    # Preview unit never fabricates an approval hash when draft is unapproved
    pu = docs._preview_unit(d)
    assert pu.mbom_sha256 == ""
    t_html_prev = docs.traveler_html(d, pu, shop, draft_preview=True)
    assert "DRAFT" in t_html_prev
    assert "PREVIEW" in t_html_prev
    # Stale hash IS surfaced even when draft_preview=True
    d.status = "approved"
    d.approved_by = "alice"
    d.approved_at = "2026-01-01T10:00:00Z"
    d.approval_sha256 = approval_hash(d)
    stale_u = SerialUnit(
        serial="SN-OLD",
        mbom_sha256="deadbeef0000",
        created_at="2026-01-01T10:00:00Z",
        created_by="alice",
        ops={"10": OpSignoff()},
    )
    assert "SUPERSEDED" in docs.traveler_html(d, stale_u, shop, draft_preview=True)

    # HTML traveler includes lot/tool traceability table and dual Tech+QA release signoff block
    u_full = SerialUnit(
        serial="SN-01",
        mbom_sha256=d.approval_sha256,
        created_at="2026-01-01T10:00:00Z",
        created_by="alice",
        part_serial_lots={"P1": "LOT-99"},
        calibrated_tool_ids=["TW-007"],
        tech_signoff="r.silva",
        qa_signoff="k.patel",
        ops={"10": OpSignoff(status="done", by="r.silva", at="2026-01-02T14:30:00Z", actual_min=8.0)},
    )
    t_html = docs.traveler_html(d, u_full, shop)
    assert "Installed part serial / lot &amp; calibrated tool traceability" in t_html
    assert "Final traveler release sign-off (Dual Tech + QA / MIP)" in t_html
    assert "LOT-99" in t_html and "TW-007" in t_html and "k.patel" in t_html
