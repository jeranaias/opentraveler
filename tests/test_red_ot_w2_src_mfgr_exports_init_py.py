"""Regression tests for ``src/mfgr/exports/__init__.py`` (Wave 2)."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest

from mfgr.exports import EXTRA_KINDS, KINDS, export_all, file_sha256, main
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
        name="exp-shop",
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


def _draft(*, with_print: bool = False) -> Draft:
    conf = Confidence(score=0.95, ready=True)
    sp = PrintSpec(process="FDM", material="PETG", layer_mm=0.2) if with_print else None
    return Draft(
        id="d-init-1",
        part=PartInput(
            part_number="EXP-100",
            revision="A",
            description="Test bracket",
            material="AL6061",
            quantity=4,
            step_path="part.step",
            print_spec=sp,
        ),
        geometry=PartGeometry(
            source_file="part.step",
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=50.0, y=30.0, z=10.0)),
            volume_mm3=15000.0,
            surface_area_mm2=4600.0,
            face_count=6,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(55.0, 35.0, 15.0),
            removed_volume_mm3=1000.0,
            features=[],
        ),
        routing=Routing(
            part_number="EXP-100",
            revision="A",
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
        inspection=InspectionPlan(part_number="EXP-100", revision="A", characteristics=[]),
        drawing=Drawing(
            part_number="EXP-100",
            revision="A",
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


def test_export_all_rejects_missing_shop_or_print_spec_for_requested_kinds(tmp_path: Path) -> None:
    d = _draft(with_print=False)
    with pytest.raises(ValueError, match="shop config"):
        export_all(d, tmp_path / "q", shop=None, kinds=("quote",))
    with pytest.raises(ValueError, match="print_spec"):
        export_all(d, tmp_path / "p", shop=_shop(), kinds=EXTRA_KINDS)


def test_export_all_print_cleans_intermediate_dir_and_builds_reproducible_zip(tmp_path: Path, monkeypatch) -> None:
    d = _draft(with_print=True)
    import mfgr.exports.printfiles as pf

    def _fake_write_print(drafts, print_dir, shop=None):
        pdir = Path(print_dir)
        sub = pdir / "sub"
        sub.mkdir(parents=True, exist_ok=True)
        a = pdir / "part.stl"
        b = sub / "plates.json"
        a.write_bytes(b"STL-DATA")
        b.write_text("{}", encoding="utf-8")
        return {"stl": [a], "3mf": [], "plates": [b]}

    monkeypatch.setattr(pf, "write_print_files", _fake_write_print)
    out1 = tmp_path / "o1"
    out2 = tmp_path / "o2"
    r1 = export_all(d, out1, _shop(), kinds=("print",))
    r2 = export_all(d, out2, _shop(), kinds=("print",))

    assert [p.name for p in out1.iterdir()] == ["EXP-100_revA_print.zip"]
    assert r1["print"][0].read_bytes() == r2["print"][0].read_bytes()
    with zipfile.ZipFile(r1["print"][0]) as z:
        assert set(z.namelist()) == {"part.stl", "sub/plates.json"}


def test_export_all_atomic_preserves_existing_artifacts_on_failure(tmp_path: Path, monkeypatch) -> None:
    d = _draft()
    out = tmp_path / "out"
    export_all(d, out, _shop(), kinds=("qif", "quote"))
    qif_before = (out / "EXP-100_revA.qif").read_bytes()
    quote_before = (out / "EXP-100_revA_quote.csv").read_bytes()

    import mfgr.exports.quote as quote_mod

    monkeypatch.setattr(quote_mod, "write_quote_csv", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        export_all(d, out, _shop(), kinds=("traveler", "quote"))

    assert (out / "EXP-100_revA.qif").read_bytes() == qif_before
    assert (out / "EXP-100_revA_quote.csv").read_bytes() == quote_before
    assert not list(out.glob(".*.tmp"))


def test_file_sha256_streams_and_cli_binds_sha_and_omits_printinfo_for_non_printed(
    tmp_path: Path, capsys
) -> None:
    d = _draft(with_print=False)
    draft_path = tmp_path / "draft.json"
    shop_path = tmp_path / "shop.json"
    out_dir = tmp_path / "cli_out"
    draft_path.write_text(d.model_dump_json(), encoding="utf-8")
    shop_path.write_text(_shop().model_dump_json(), encoding="utf-8")

    expected_sha = hashlib.sha256(draft_path.read_bytes()).hexdigest()
    assert file_sha256(draft_path) == expected_sha

    rc = main([str(draft_path), "--out", str(out_dir), "--shop", str(shop_path), "--kinds", "fai_xlsx"])
    assert rc == 0
    from openpyxl import load_workbook

    wb = load_workbook(out_dir / "EXP-100_revA_AS9102.xlsx")
    f1 = dict((wb["Form 1"].cell(row=r, column=1).value, wb["Form 1"].cell(row=r, column=2).value)
              for r in range(4, wb["Form 1"].max_row + 1))
    assert expected_sha in f1["9. Manufacturing Process Reference"]
    assert f1["Exported"] == "printed UNTIMED by UNKNOWN"

    # Printed draft gets PrintInfo timestamp stamped
    d_print = _draft(with_print=True)
    draft_p = tmp_path / "draft_p.json"
    draft_p.write_text(d_print.model_dump_json(), encoding="utf-8")
    out_p = tmp_path / "cli_out_p"
    rc_p = main([str(draft_p), "--out", str(out_p), "--shop", str(shop_path), "--kinds", "fai_xlsx"])
    assert rc_p == 0
    wb_p = load_workbook(out_p / "EXP-100_revA_AS9102.xlsx")
    f1_p = dict((wb_p["Form 1"].cell(row=r, column=1).value, wb_p["Form 1"].cell(row=r, column=2).value)
                for r in range(4, wb_p["Form 1"].max_row + 1))
    assert "UNTIMED" not in f1_p["Exported"]
    assert set(KINDS)  # ensure exported symbol remains intact
