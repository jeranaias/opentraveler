"""Regression tests for docs.py W1 straggler fixes (REM-OT-0234, REM-OT-0243)."""

from __future__ import annotations

import base64
import re
import zlib
from unittest.mock import patch

from mfgr.assembly import docs
from mfgr.assembly.model import (
    AsmItem,
    AsmOp,
    AssemblyDraft,
    Bom,
    BomLine,
    Consume,
    OpSignoff,
    SerialUnit,
    approval_hash,
)


def _decode_pdf_streams(raw: bytes) -> bytes:
    out: list[bytes] = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.DOTALL):
        chunk = m.group(1).strip()
        try:
            if chunk.endswith(b"~>"):
                chunk = base64.a85decode(chunk[:-2], adobe=False)
            out.append(zlib.decompress(chunk))
        except (ValueError, zlib.error):
            out.append(chunk)
    return b"\n".join(out)


def _sample_draft(find: int = 10) -> AssemblyDraft:
    bom = Bom(
        root="ASM-ROOT",
        items={
            "ASM-ROOT": AsmItem(part_number="ASM-ROOT", description="Test Assembly", kind="assembly"),
            "PART-1": AsmItem(part_number="PART-1", description="Bracket", kind="part", unit="ea"),
        },
        lines=[
            BomLine(id="L1", parent="ASM-ROOT", child="PART-1", qty=2.0, find=find, unit="ea"),
        ],
    )
    op = AsmOp(
        seq=10,
        title="Install bracket",
        kind="bench",
        consumes=[Consume(line="L1", qty=2.0)],
    )
    return AssemblyDraft(
        id="asm_deadbeef01",
        root="ASM-ROOT",
        revision="A",
        ebom=bom,
        mbom=bom,
        operations=[op],
    )


def test_stale_approval_detected_across_html_and_pdf_docs_rem_ot_0234(tmp_path):
    d = _sample_draft()
    d.status = "approved"
    d.approved_by = "alice"
    d.approved_at = "2026-01-15T12:00:00+00:00"
    d.approval_sha256 = approval_hash(d)
    assert docs.is_approval_valid(d) is True
    assert "Approved by alice" in docs._status(d)

    # Mutate content without clearing status/hash -> stale approval must be surfaced
    d.operations[0].title = "Modified step after approval"
    assert docs.is_approval_valid(d) is False
    assert "APPROVAL STALE" in docs._status(d)

    unit = SerialUnit(
        serial="SN-001",
        mbom_sha256=d.approval_sha256,
        created_at="2026-01-15T12:05:00+00:00",
        created_by="alice",
        ops={"10": OpSignoff()},
    )
    assert "APPROVAL STALE" in docs.booklet_html(d, {}, None)
    assert "APPROVAL STALE" in docs.kits_html(d, None)
    t_html = docs.traveler_html(d, unit, None)
    assert "DRAFT" in t_html and "NOT FOR PRODUCTION" in t_html

    b_pdf = docs.booklet_pdf(d, {}, tmp_path / "b.pdf")
    b_streams = _decode_pdf_streams(b_pdf.read_bytes())
    assert b"NOT APPROVED" in b_streams
    assert b"APPROVAL STALE" in b_streams

    k_pdf = docs.kits_pdf(d, tmp_path / "kits.pdf")
    k_streams = _decode_pdf_streams(k_pdf.read_bytes())
    assert b"APPROVAL STALE" in k_streams

    t_pdf = docs.traveler_pdf(d, unit, tmp_path / "traveler.pdf")
    t_streams = _decode_pdf_streams(t_pdf.read_bytes())
    assert b"DRAFT" in t_streams and b"NOT FOR PRODUCTION" in t_streams


def test_kits_html_and_booklet_html_escape_find_xss_rem_ot_0243():
    payload = "<img src=x onerror=alert(1)>"
    basis_xss = "<svg onload=alert(2)>"
    seq_xss = "<script>alert(3)</script>"
    d = _sample_draft(find=1)

    malicious_rows = [
        {
            "find": payload,
            "part_number": "PART-1",
            "description": "Bracket",
            "qty": 2.0,
            "unit": "ea",
            "basis": basis_xss,
            "location": "Bin A1",
            "located": "Datum A",
        }
    ]
    malicious_kits = [
        {
            "seq": seq_xss,
            "title": "Install bracket",
            "work_center_id": "",
            "partner": "Cell-1",
            "rows": malicious_rows,
            "fixtures_stage": [],
            "fixtures_return": [],
            "fixtures_carried": [],
        }
    ]
    with (
        patch.object(docs, "kits_of", return_value=malicious_kits),
        patch.object(docs, "op_rows", return_value=malicious_rows),
    ):
        k_html = docs.kits_html(d, None)
        b_html = docs.booklet_html(d, {}, None)

    assert payload not in k_html
    assert "&lt;img src=x onerror=alert(1)&gt;" in k_html
    assert basis_xss not in k_html
    assert seq_xss not in k_html
    assert payload not in b_html
    assert "&lt;img src=x onerror=alert(1)&gt;" in b_html
