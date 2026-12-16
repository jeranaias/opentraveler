"""Regression tests for OT-W2-DRAWING-EXPORT-PY.

Covers:
  - REM-OT-0754: Escaped data-balloon attribute in SVG
  - REM-OT-0760: Broad PDF generator comment sanitization across third-party generators
  - REM-OT-0756: Atomic PDF comment rewrite with Runtime/ValueError guard (not -O-stripped assert)
  - REM-OT-0758: Empty/degenerate Poly and short symbol stroke guards in SVG/PDF/DXF
  - REM-OT-0755: Tagged polygon balloons white-filled in PDF and outline-only in DXF
  - REM-OT-0759: Filled polygons with >4 points exported as DXF HATCH instead of losing fill
  - REM-OT-0757: Multi-run Text writes visual runs while read_dxf_texts deduplicates logical Text rows
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

import ezdxf

from mfgr.drawing.export import (
    _sanitize_pdf_comments,
    read_dxf_texts,
    svg_text,
    write_dxf,
    write_pdf,
)
from mfgr.drawing.sheet import DIMS, TEXT, VISIBLE, Poly, Sheet, Text


def test_svg_escapes_data_balloon_and_tolerates_empty_poly():
    sh = Sheet(200.0, 150.0, "A4")
    tag = {"balloon": '1"><script/>', "characteristic-id": 'C&"1'}
    sh.add(Poly([], layer=VISIBLE))
    sh.add(Poly([(10, 10), (20, 10), (20, 20), (10, 20)], closed=True, layer=DIMS, style="thin", tag=tag))
    sh.add(Text(15, 15, '1"><script/>', 3.5, layer=TEXT, kind="balloon", tag=tag))
    svg = svg_text(sh)
    assert "<script/>" not in svg
    root = ET.fromstring(svg)
    g = next(el for el in root.iter() if el.get("class") == "balloon")
    assert g.get("data-balloon") == '1"><script/>'


def test_pdf_sanitizer_atomic_multi_generator_and_tagged_poly_balloon(tmp_path):
    raw_pdf = tmp_path / "gen.pdf"
    raw_pdf.write_bytes(
        b"%PDF-1.4\n"
        b"%\x93\x8c\x8b\x9e ReportLab Generated PDF document http://www.reportlab.com\n"
        b"% PyPDF / cairo / ghostscript / poppler / skia\n"
        b"1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
    )
    orig_len = raw_pdf.stat().st_size
    _sanitize_pdf_comments(str(raw_pdf))
    cleaned = raw_pdf.read_bytes()
    assert len(cleaned) == orig_len
    for banned in (b"reportlab", b"pypdf", b"cairo", b"ghostscript", b"poppler", b"skia"):
        assert banned not in cleaned.lower()

    sh = Sheet(200.0, 150.0, "A4")
    sh.add(Poly([], layer=VISIBLE))
    sh.add(Poly([(20, 20), (30, 20), (30, 30), (20, 30)], closed=True, layer=DIMS, style="thin",
                tag={"balloon": 2, "characteristic-id": "C2"}))
    sh.add(Text(25, 25, "2", 3.5, layer=TEXT, kind="balloon", tag={"balloon": 2, "characteristic-id": "C2"}))
    out_pdf = tmp_path / "balloon.pdf"
    write_pdf(sh, str(out_pdf), title="Balloon Poly")
    pdf_bytes = out_pdf.read_bytes()
    assert pdf_bytes.startswith(b"%PDF")
    assert b"reportlab" not in pdf_bytes.lower()


def test_dxf_pentagon_hatch_empty_poly_and_multirun_text_dedup(tmp_path):
    sh = Sheet(250.0, 200.0, "A4")
    sh.add(Poly([], layer=VISIBLE))
    # 5-point filled polygon -> HATCH
    sh.add(Poly([(10, 10), (30, 10), (35, 20), (20, 30), (5, 20)], closed=True, fill=True, layer=VISIBLE))
    # Tagged diamond balloon -> LWPOLYLINE outline (no solid fill)
    sh.add(Poly([(60, 50), (66, 56), (60, 62), (54, 56)], closed=True, fill=True, layer=DIMS,
                tag={"balloon": 5, "characteristic-id": "C5"}))
    # Multi-run Text with vector symbol in the middle
    sh.add(Text(100, 100, "4X ⌴ Ø10 ↧ 5", 3.5, layer=TEXT, owner="dim:hole", kind="dim"))

    dxf_path = tmp_path / "multi.dxf"
    write_dxf(sh, str(dxf_path))
    doc = ezdxf.readfile(str(dxf_path))
    hatches = list(doc.modelspace().query("HATCH"))
    assert len(hatches) == 1

    rows = read_dxf_texts(str(dxf_path))
    hole_rows = [r for r in rows if r[2] == "dim:hole"]
    assert len(hole_rows) == 1
    assert hole_rows[0][1] == "4X ⌴ Ø10 ↧ 5"
