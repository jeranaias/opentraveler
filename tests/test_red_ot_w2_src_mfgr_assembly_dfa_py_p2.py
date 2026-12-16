"""Wave 2 regression tests for src/mfgr/assembly/dfa.py Part 2 (OT-W2-ASSEMBLY-DFA-PY-P2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mfgr.assembly import dfa, example
from mfgr.assembly.model import AssemblyDraft, AsmItem, Bom


def _rep_with_unicode_and_5_fixes() -> tuple[AssemblyDraft, dfa.DfaReport]:
    bom = Bom(
        root="TOP",
        items={"TOP": AsmItem(part_number="TOP", kind="assembly", description="Aero Frame \u2014 Unit \u03a9 \u00b10.1 mm")},
        lines=[],
    )
    d = AssemblyDraft(id="dfa_p2", root="TOP", revision="A", ebom=bom, mbom=bom)
    fixes = [
        dfa.DfaFix(kind="notch", label=f"Fix #{i}", action=f"Unique action marker FIXTAG_{i} \u2014 detail")
        for i in range(1, 6)
    ]
    finding = dfa.DfaFinding(
        id="DFA-001",
        category="overlap",
        severity="critical",
        gate="ASM-09",
        op=10,
        title="Overlap \u2264 0.5 mm \u2192 trim edge",
        detail="Component \u03a9 interference \u00b10.25 mm across pocket",
        suggested_fixes=fixes,
    )
    rep = dfa.DfaReport(
        assembly_id=d.id,
        root=d.root,
        revision=d.revision,
        process_pack="default",
        counts={"overlap": 1, "total": 1},
        findings=[finding],
    )
    return d, rep


def test_dfa_html_uses_shop_and_guards_missing_root_rem_ot_0233_0230(tmp_path: Path) -> None:
    d, rep = _rep_with_unicode_and_5_fixes()
    shop = example.shop()
    html_out = dfa.dfa_html(d, rep, shop)
    assert shop.name in html_out

    bad_bom = Bom.model_construct(root="MISSING_ROOT", items={}, lines=[])
    bad_d = AssemblyDraft.model_construct(id="bad_id", root="MISSING_ROOT", revision="A", ebom=bad_bom, mbom=bad_bom)
    with pytest.raises(dfa.DfaError, match="MISSING_ROOT"):
        dfa.dfa_html(bad_d, rep, shop)
    with pytest.raises(dfa.DfaError, match="MISSING_ROOT"):
        dfa.dfa_pdf(bad_d, rep, tmp_path / "x.pdf", shop)


def test_dfa_pdf_containment_winansi_and_all_fixes_rendered_rem_ot_0232_0231_0227(tmp_path: Path) -> None:
    d, rep = _rep_with_unicode_and_5_fixes()
    shop = example.shop()

    # Path traversal / output_root escape blocked before mkdir
    out_root = tmp_path / "safe_out"
    out_root.mkdir()
    with pytest.raises(ValueError, match="traversal|output_root"):
        dfa.dfa_pdf(d, rep, "../escape/dfa.pdf", shop)
    with pytest.raises(ValueError, match="output_root"):
        dfa.dfa_pdf(d, rep, str(tmp_path / "outside.pdf"), shop, output_root=out_root)

    # All 5 suggested fixes + Unicode punctuation sanitized cleanly into WinAnsi PDF
    out_pdf = dfa.dfa_pdf(d, rep, "dfa_all5.pdf", shop, output_root=out_root)
    assert out_pdf.is_file() and out_pdf.read_bytes()[:4] == b"%PDF"

    import base64
    import re
    import zlib

    raw = out_pdf.read_bytes()
    chunks = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.DOTALL):
        chunk = m.group(1).strip()
        try:
            if chunk.endswith(b"~>"):
                chunk = base64.a85decode(chunk[:-2], adobe=False)
            chunks.append(zlib.decompress(chunk))
        except (ValueError, zlib.error):
            chunks.append(chunk)
    streams = b"\n".join(chunks)
    assert b"FIXTAG_4" in streams
    assert b"FIXTAG_5" in streams
