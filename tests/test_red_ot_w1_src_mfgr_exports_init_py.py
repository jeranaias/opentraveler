"""Regression tests for REM-OT-1073: sanitize part_number/revision and contain paths in export_all."""

from __future__ import annotations

from pathlib import Path

import pytest

from mfgr.exports import EXTRA_KINDS, KINDS, export_all
from mfgr.model import (
    BBox,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    Material,
    Operation,
    PartGeometry,
    PartInput,
    PrintSpec,
    Routing,
    ShopConfig,
    StockKind,
    Vec3,
    WorkCenter,
)


def _shop() -> ShopConfig:
    return ShopConfig(
        name="safe-export-shop",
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
        materials=[Material(code="AL6061", name="6061-T6", density_g_cm3=2.7, machinability=1.0)],
    )


def _draft(part_number: str, revision: str = "A", *, with_print: bool = False) -> Draft:
    conf = Confidence(score=0.95, ready=True)
    geo = PartGeometry(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=50.0, y=30.0, z=10.0)),
        volume_mm3=15000.0,
        surface_area_mm2=4600.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(55.0, 35.0, 15.0),
        removed_volume_mm3=1500.0,
        features=[],
    )
    sp = PrintSpec(process="FDM", material="PETG", layer_mm=0.2) if with_print else None
    part = PartInput(
        part_number=part_number,
        revision=revision,
        description="Safe bracket",
        material="AL6061",
        quantity=5,
        step_path="part.step",
        print_spec=sp,
    )
    return Draft(
        id="d-safe-1",
        part=part,
        geometry=geo,
        routing=Routing(
            part_number=part_number,
            revision=revision,
            family="printed" if with_print else "machined",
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
            print_spec=sp,
        ),
        inspection=InspectionPlan(part_number=part_number, revision=revision, characteristics=[]),
        drawing=Drawing(
            part_number=part_number,
            revision=revision,
            views=["front"],
            dimensions=[],
            svg_path="d.svg",
            pdf_path="d.pdf",
            dxf_path="d.dxf",
            confidence=conf,
        ),
        status=DraftStatus.approved,
        approved_by="j.engineer",
        approved_at="2026-12-01T10:00:00Z",
    )


@pytest.mark.parametrize(
    ("part_number", "revision"),
    [
        ("../../evil", "A"),
        ("..\\..\\evil", "A"),
        ("/etc/passwd", "A"),
        ("P-1", "../../escaped_rev"),
        ("..", ".."),
        ("P/N 100", "A/1"),
    ],
)
def test_export_all_sanitizes_part_number_and_stays_contained(tmp_path: Path, part_number: str, revision: str) -> None:
    out_dir = tmp_path / "nested" / "exports"
    d = _draft(part_number, revision)

    res = export_all(d, out_dir, _shop(), units="mm", kinds=KINDS)

    assert set(res) == set(KINDS)
    out_resolved = out_dir.resolve()
    for paths in res.values():
        assert paths
        for p in paths:
            assert p.exists()
            assert p.resolve().is_relative_to(out_resolved)
            assert ".." not in p.relative_to(out_dir).parts

    assert not (tmp_path / "nested" / "evil_revA.qif").exists()
    assert not (tmp_path / "evil_revA.qif").exists()


def test_export_all_print_kind_also_sanitizes_and_contains(tmp_path: Path, monkeypatch) -> None:
    out_dir = tmp_path / "exports"
    d = _draft("../../evil_print", "../B", with_print=True)

    def _fake_write_print(drafts, print_dir, shop=None):
        pdir = Path(print_dir)
        pdir.mkdir(parents=True, exist_ok=True)
        stl = pdir / f"{drafts[0].part.part_number}_rev{drafts[0].part.revision}.stl"
        stl.write_bytes(b"STL")
        return {"stl": [stl], "3mf": [], "plates": []}

    import mfgr.exports.printfiles as pf

    monkeypatch.setattr(pf, "write_print_files", _fake_write_print)
    res = export_all(d, out_dir, _shop(), kinds=EXTRA_KINDS)

    zp = res["print"][0]
    assert zp.exists()
    assert zp.resolve().is_relative_to(out_dir.resolve())
    assert zp.parent.resolve() == out_dir.resolve()
    assert not (tmp_path / "evil_print_revB_print.zip").exists()


def test_export_all_preserves_normal_base_name(tmp_path: Path) -> None:
    out_dir = tmp_path / "exports"
    d = _draft("OT-100.2", "C")
    res = export_all(d, out_dir, _shop(), kinds=("qif", "quote"))
    assert res["qif"][0].name == "OT-100.2_revC.qif"
    assert res["quote"][0].name == "OT-100.2_revC_quote.csv"
