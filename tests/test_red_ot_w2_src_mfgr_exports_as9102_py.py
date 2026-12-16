"""Regression tests for ``src/mfgr/exports/as9102.py`` (Wave 2)."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from mfgr.exports import as9102
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    DrawingDimension,
    InspectionPlan,
    Operation,
    PartGeometry,
    PartInput,
    Routing,
    SamplingRule,
    ShopConfig,
    StockKind,
    Vec3,
    WorkCenter,
)


def _shop() -> ShopConfig:
    return ShopConfig(
        name="as9102-w2-shop",
        work_centers=[
            WorkCenter(
                id="VMC-01",
                name="Mill",
                process_id="P-MILL",
                process_name="Mill",
                kind="mill_3ax",
                max_envelope_mm=(500.0, 500.0, 500.0),
                labor_rate_per_hr=60.0,
                machine_rate_per_hr=40.0,
                default_setup_min=15.0,
            ),
        ],
        materials=[],
    )


def _draft(status: DraftStatus = DraftStatus.in_review) -> Draft:
    conf = Confidence(score=0.95, ready=True)
    return Draft(
        id="d-as9102-w2",
        part=PartInput(part_number="FAI-W2", revision="A", description="Plate", material="6061-T6", quantity=5),
        geometry=PartGeometry(
            source_file="p.step",
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=50.0, y=50.0, z=10.0)),
            volume_mm3=25000.0,
            surface_area_mm2=7000.0,
            face_count=6,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(55.0, 55.0, 15.0),
            removed_volume_mm3=0.0,
            features=[],
        ),
        routing=Routing(
            part_number="FAI-W2",
            revision="A",
            operations=[
                Operation(
                    seq=10,
                    work_center_id="VMC-01",
                    process_id="P-MILL",
                    description="Mill",
                    setup_min=15.0,
                    run_min_per_part=2.0,
                    machine_min_per_part=4.0,
                    confidence=conf,
                )
            ],
        ),
        inspection=InspectionPlan(
            part_number="FAI-W2",
            revision="A",
            characteristics=[
                Characteristic(
                    id="C001",
                    feature_id="F001",
                    description="Width",
                    nominal=50.0,
                    plus=0.1,
                    minus=0.1,
                    unit="mm",
                    gauge="caliper",
                    sampling=SamplingRule(kind="all"),
                    operation_seq=10,
                    confidence=conf,
                )
            ],
        ),
        drawing=Drawing(
            part_number="FAI-W2",
            revision="A",
            views=["front"],
            dimensions=[DrawingDimension(characteristic_id="C001", view="front", text="50.0", balloon=1)],
            svg_path="d.svg",
            pdf_path="d.pdf",
            dxf_path="d.dxf",
            confidence=conf,
        ),
        status=status,
        approved_by="j.engineer" if status == DraftStatus.approved else None,
        approved_at="2026-12-01T10:00:00Z" if status == DraftStatus.approved else None,
    )


def test_build_forms_emits_full_sha256_and_warns_unmatched_results_and_missing_char_number(monkeypatch) -> None:
    d = _draft(DraftStatus.approved)
    sha = "0123456789abcdef" * 4
    monkeypatch.setattr(as9102, "char_number", lambda _d: {})  # omit C001 -> must not KeyError

    forms = as9102.build_forms(
        d,
        _shop(),
        results={"c001": 50.02, "C999": 12.34},
        content_sha256=sha,
    )
    f1 = dict(forms.form1)
    assert sha in f1["9. Manufacturing Process Reference"]
    assert forms.form3[0][0] == "C001"
    assert forms.form3[0][4] == "50.02"
    assert forms.form3[0][15] == "accept"
    assert any("C999" in w and "unmatched" in w for w in forms.warnings)


def test_write_csv_includes_verdict_and_warnings_and_contains_paths(tmp_path: Path) -> None:
    forms = as9102.build_forms(_draft(DraftStatus.in_review), _shop())
    out_root = tmp_path / "root"
    out_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    paths = as9102.write_csv(forms, out_root / "fai", out_root=out_root)
    f1_rows = list(csv.reader(paths[0].open(encoding="utf-8")))
    f1_map = {r[0]: r[1] for r in f1_rows if len(r) >= 2}
    assert f1_map["Approval Verdict"] == "NOT-APPROVED"
    assert "NOT APPROVED" in f1_map["Approval Stamp"]
    assert any(r[0].startswith("Warning ") for r in f1_rows)

    with pytest.raises(ValueError, match="must not contain '\\.\\.'"):
        as9102.write_csv(forms, out_root / ".." / "escape")
    with pytest.raises(ValueError, match="escapes output root"):
        as9102.write_csv(forms, outside / "escape", out_root=out_root)
    with pytest.raises(ValueError, match="escapes output root"):
        as9102.write_xlsx(forms, outside / "escape.xlsx", out_root=out_root)


def test_write_xlsx_atomic_preserves_existing_workbook_on_save_error(tmp_path: Path, monkeypatch) -> None:
    forms = as9102.build_forms(_draft(DraftStatus.approved), _shop())
    target = tmp_path / "fai.xlsx"
    as9102.write_xlsx(forms, target)
    orig = target.read_bytes()

    from openpyxl import Workbook

    def _boom(self, filename):
        Path(filename).write_bytes(b"corrupted-partial")
        raise OSError("disk full")

    monkeypatch.setattr(Workbook, "save", _boom)
    with pytest.raises(OSError, match="disk full"):
        as9102.write_xlsx(forms, target)

    assert target.read_bytes() == orig
    assert not list(tmp_path.glob(".*.xlsx"))
