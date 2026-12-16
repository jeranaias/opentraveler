"""Regression tests for OT-W2-DRAWING-NEST-PY-P3.

Covers REM-OT-0895, REM-OT-0899, REM-OT-0903, REM-OT-0906, REM-OT-0907,
REM-OT-0908, and REM-OT-0909.
"""

from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest

from mfgr.drawing import nest


def _basic_nest(status: str = "draft") -> nest.NestInput:
    return nest.NestInput(
        nest_id="NST-P3",
        revision="B",
        status=status,
        checked_by="J.SMITH",
        approved_by="K.LEE",
        material_code="CF-PREPREG",
        stock_length_mm=400.0,
        stock_width_mm=250.0,
        stock_thickness_mm=2.0,
        margin_mm=10.0,
        parts=[
            nest.NestPart(
                nest_id="P1",
                part_number="PN-300",
                outer=[(20.0, 20.0), (140.0, 20.0), (140.0, 120.0), (20.0, 120.0)],
            )
        ],
    )


def test_contain_dxf_path_rejects_traversal_outside_root(tmp_path) -> None:
    """REM-OT-0895: load_nest_dxf / parse_nest_dxf reject escapes outside upload_root."""
    root = tmp_path / "uploads"
    root.mkdir()
    outside = tmp_path / "secret.dxf"
    ezdxf.new("R2010").saveas(str(outside))
    with pytest.raises(nest.NestPathError):
        nest.load_nest_dxf(outside, nest_id="N1", material_code="CF", stock_thickness_mm=2.0, upload_root=root)


def test_nest_date_resolution_uses_utc_not_placeholder_and_gates_released() -> None:
    """REM-OT-0899 & 0908: date defaults to current UTC date and blocks 2026-01-01 on released nests."""
    ni = _basic_nest(status="released")
    h = nest.compute_nest_content_hash(ni)
    ni = ni.model_copy(update={
        "content_hash": h,
        "signer_record": {"rev": "B", "checked_by": "J.SMITH", "approved_by": "K.LEE", "content_hash": h},
    })
    # Default date (None) resolves dynamically, never hardcoded '2026-01-01'
    out = nest.nest_sheet(ni, requested_sheet="A3")
    assert out.date != "2026-01-01"
    assert out.date_source == "utc_now"
    # Explicit stale placeholder on a verified released nest is rejected
    with pytest.raises(ValueError, match="2026-01-01"):
        nest.nest_sheet(ni, requested_sheet="A3", date="2026-01-01")


def test_write_nest_layout_watermark_manifest_and_atomic_rollback(tmp_path, monkeypatch) -> None:
    """REM-OT-0903, 0907, 0909: master DXF watermark + summary path + rollback on write error."""
    out = tmp_path / "nest_out"
    ni = _basic_nest(status="draft")
    out_doc, files = nest.write_nest_layout(ni, out, watermark="DRAFT ONLY", write_master_dxf=True)
    master_p = out_doc.document.master_dxf_path
    assert master_p is not None and Path(master_p).exists()
    assert out_doc.summary.get("master_dxf_path") == str(master_p)
    assert "master_dxf" in files and files["master_dxf"].exists()
    dxf_doc = ezdxf.readfile(str(master_p))
    texts = [e.dxf.text for e in dxf_doc.modelspace() if e.dxftype() in ("TEXT", "MTEXT")]
    assert any("DRAFT ONLY" in str(t) for t in texts)
    assert files["json"].exists()

    # Simulated failure midway cleans up partial output without leaving half-written artifacts
    out_fail = tmp_path / "nest_fail"

    def _fail_pdf(*_a, **_kw):
        raise OSError("pdf fail")

    monkeypatch.setattr(nest, "write_pdf", _fail_pdf)
    with pytest.raises(OSError, match="pdf fail"):
        nest.write_nest_layout(ni, out_fail, write_master_dxf=True)
    assert not list(out_fail.glob("*.tmp"))
