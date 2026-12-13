"""Wave 2 regression tests for src/mfgr/assembly/installation.py Part 3 (OT-W2-ASSEMBLY-INSTALLATION-PY-P3)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import patch

import pytest

from mfgr.assembly import example, installation as inst
from mfgr.assembly.installation import InstallationSpec, PartsListRow
from mfgr.model import TitleBlockOptions


def _kit_spec() -> InstallationSpec:
    return InstallationSpec(
        part_number="KIT-100",
        revision="B",
        description="Fastener Kit",
        owner="Lead Engineer Fallback",
        project="PRJ",
        date="2026-01-01",
        mass_tb="0.5 kg",
        scale_text="N/A",
        parts_list=[PartsListRow(find=1, qty=2, unit="ea", part_number="MS-1", description="Bolt", mass_text="0.25 kg")],
    )


def test_write_installation_metadata_fallback_sha256_atomic_cleanup_and_gating_rem_ot_0353_0356_0357_0359(tmp_path: Path) -> None:
    spec = _kit_spec()
    shop = example.shop().model_copy(
        update={"title_block": TitleBlockOptions(pdf_creator="", pdf_producer=None, pdf_author="")}
    )

    captured_meta: dict = {}
    orig_write_pdf = inst.write_pdf_pages
    def _cap_pdf(sheets, path, title=None, metadata=None, watermark=None):
        captured_meta.update(metadata or {})
        return orig_write_pdf(sheets, path, title=title, metadata=metadata, watermark=watermark)

    out_ok = tmp_path / "ok_nosvg"
    with patch.object(inst, "write_pdf_pages", side_effect=_cap_pdf):
        res, files = inst.write_installation_drawings(
            spec, out_ok, shop=shop, write_svg_files=False, write_dxf_files=False,
        )
    # Blank/None shop title-block fields preserve spec.owner fallback
    assert captured_meta["creator"] == "Lead Engineer Fallback"
    assert captured_meta["producer"] == "Lead Engineer Fallback"
    assert captured_meta["author"] == "Lead Engineer Fallback"
    # Disabled svg/dxf keys omitted from manifest cleanly
    assert "pdf" in files
    assert "svg" not in files
    assert "dxf" not in files
    pdf_path = files["pdf"][0]
    assert pdf_path.is_file()
    expected_sha = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    assert res.artifact_sha256[str(pdf_path)] == expected_sha

    # Partial failure leaves ZERO committed artifacts in output dir
    out_fail = tmp_path / "fail_atomic"
    with patch.object(inst, "write_pdf_pages", side_effect=OSError("pdf disk error")):
        with pytest.raises(OSError, match="pdf disk error"):
            inst.write_installation_drawings(spec, out_fail, shop=shop, write_svg_files=True)
    assert list(out_fail.iterdir()) == []
