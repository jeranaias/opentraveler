"""Wave 2 regression tests for src/mfgr/assembly/docs.py Part 2 (OT-W2-ASSEMBLY-DOCS-PY-P2)."""

from __future__ import annotations

import base64
import re
import zlib
from pathlib import Path

from mfgr.assembly import docs, example
from mfgr.assembly.model import (
    AssemblyDraft,
    AsmItem,
    AsmOp,
    Bom,
    BomLine,
    Consume,
    InspectionPoint,
    OpSignoff,
    SerialUnit,
    approval_hash,
)


def _decode_streams(pdf_bytes: bytes) -> str:
    chunks: list[bytes] = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.DOTALL):
        chunk = m.group(1).strip()
        try:
            if chunk.endswith(b"~>"):
                chunk = base64.a85decode(chunk[:-2], adobe=False)
            chunks.append(zlib.decompress(chunk))
        except (ValueError, zlib.error):
            chunks.append(chunk)
    return b"\n".join(chunks).decode("latin-1", errors="ignore")


def test_zero_measured_value_orphan_ops_total_and_signoff_timestamp_parity_rem_ot_0245_0246_0249(tmp_path: Path) -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "P1": AsmItem(part_number="P1", kind="part", description="Flush tab"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1.0)],
    )
    d = AssemblyDraft(
        id="asm_trav_p2",
        root="TOP",
        revision="A",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(
                seq=10,
                title="Measure flush gap",
                kind="inspect",
                setup_min=5.0,
                fixed_min=5.0,
                consumes=[Consume(line="L001", qty=1.0)],
                inspection=[InspectionPoint(id="IP-ZERO", characteristic="Step offset", nominal=0.0, plus=0.2, minus=0.0, unit="mm")],
            )
        ],
    )
    d.status = "approved"
    d.approved_by = "alice"
    d.approved_at = "2026-01-10T08:00:00Z"
    d.approval_sha256 = approval_hash(d)

    # Zero value ("0" and numeric 0 via model_construct) AND orphan seq "999" excluded from actual time total
    so10 = OpSignoff.model_construct(
        op_seq=10,
        status="done",
        by="r.silva",
        at="2026-02-05T14:35:00Z",
        actual_min=12.0,
        values={"IP-ZERO": 0},
        out_of_limit=[],
        part_serial_lots={},
        calibrated_tool_ids=[],
        tech_signoff="r.silva",
        qa_signoff=None,
    )
    so_orphan = OpSignoff(op_seq=999, status="done", by="r.silva", at="2026-02-05T14:40:00Z", actual_min=50.0)
    unit = SerialUnit(
        serial="SN-Z1",
        mbom_sha256=d.approval_sha256,
        created_at="2026-01-10T08:10:00Z",
        created_by="alice",
        ops={"10": so10, "999": so_orphan},
    )
    shop = example.shop()

    # HTML preserves "0" (does not render blank sig line) and matching YYYY-MM-DD HH:MM timestamp
    t_html = docs.traveler_html(d, unit, shop)
    assert "= <b>0</b>" in t_html
    assert "2026-02-05 14:35" in t_html
    assert "actual 12 /" in t_html
    assert "999" in t_html  # surfaced as unaccounted orphan sequence note

    # PDF preserves "0", sums only ordered_ops actual_min (12, NOT 62), and uses identical 2026-02-05 14:35 timestamp
    pdf_path = docs.traveler_pdf(d, unit, tmp_path / "trav_z.pdf", shop)
    pdf_text = _decode_streams(pdf_path.read_bytes())
    assert "actual 12 /" in pdf_text
    assert "actual 62 /" not in pdf_text
    assert "2026-02-05 14:35" in pdf_text
    assert "________" not in pdf_text.split("IP-ZERO")[1].split("done")[0]
