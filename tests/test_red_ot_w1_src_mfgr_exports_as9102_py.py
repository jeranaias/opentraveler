"""Regression tests for REM-OT-1093 and REM-OT-1094 in mfgr.exports.as9102."""

from __future__ import annotations

import math

from openpyxl import load_workbook

from mfgr.exports import as9102
from mfgr.exports import units as U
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
        name="as9102-shop",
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


def _draft() -> Draft:
    ok_conf = Confidence(score=0.95, ready=True)
    flagged_conf = Confidence(score=0.4, ready=False, reasons=["default general tolerance; confirm"])
    chars = [
        Characteristic(
            id="C001",
            feature_id="F001",
            description="Bore dia 20.00",
            nominal=20.0,
            plus=0.05,
            minus=0.05,
            unit="mm",
            gauge="bore gauge",
            sampling=SamplingRule(kind="first_last"),
            operation_seq=10,
            critical=True,
            confidence=flagged_conf,
        ),
        Characteristic(
            id="C002",
            feature_id="F002",
            description="Slot width 10.00",
            nominal=10.0,
            plus=0.1,
            minus=0.1,
            unit="mm",
            gauge="caliper",
            sampling=SamplingRule(kind="first_last"),
            operation_seq=10,
            critical=False,
            confidence=ok_conf,
        ),
    ]
    return Draft(
        id="d-as9102-1",
        part=PartInput(part_number="FAI-1", revision="A", description="Bracket", material="6061-T6", quantity=10),
        geometry=PartGeometry(
            source_file="p.step",
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=80.0, y=40.0, z=15.0)),
            volume_mm3=40000.0,
            surface_area_mm2=12000.0,
            face_count=8,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(85.0, 45.0, 20.0),
            removed_volume_mm3=5000.0,
            features=[],
        ),
        routing=Routing(
            part_number="FAI-1",
            revision="A",
            operations=[
                Operation(
                    seq=10,
                    work_center_id="VMC-01",
                    process_id="P-MILL",
                    description="Mill",
                    setup_min=15.0,
                    run_min_per_part=2.0,
                    machine_min_per_part=5.0,
                    confidence=ok_conf,
                )
            ],
        ),
        inspection=InspectionPlan(part_number="FAI-1", revision="A", characteristics=chars),
        drawing=Drawing(
            part_number="FAI-1",
            revision="A",
            views=["front"],
            dimensions=[
                DrawingDimension(characteristic_id="C001", view="front", text="20.00", balloon=1),
                DrawingDimension(characteristic_id="C002", view="front", text="10.00", balloon=2),
            ],
            svg_path="d.svg",
            pdf_path="d.pdf",
            dxf_path="d.dxf",
            confidence=ok_conf,
        ),
        status=DraftStatus.approved,
        approved_by="j.engineer",
        approved_at="2026-12-01T10:00:00Z",
    )


# ---------- REM-OT-1093: safe numeric judgment and decimals guard ----------


def test_judge_handles_non_numeric_non_finite_and_none_decimals() -> None:
    req_none_dec = U.Requirement(unit="mm", nominal=20.0, upper=20.05, lower=19.95, plus=0.05, minus=0.05, decimals=None)  # type: ignore[arg-type]
    assert as9102._judge(req_none_dec, 20.01) == "accept"
    assert as9102._judge(req_none_dec, 20.20) == "REJECT"
    assert as9102._judge(req_none_dec, "N/A") == "INVALID"
    assert as9102._judge(req_none_dec, object()) == "INVALID"
    assert as9102._judge(req_none_dec, True) == "INVALID"
    assert as9102._judge(req_none_dec, math.nan) == "INVALID"
    assert as9102._judge(req_none_dec, "inf") == "INVALID"
    assert as9102._judge(req_none_dec, "   ") == ""


def test_build_forms_does_not_crash_on_invalid_measured_results() -> None:
    d = _draft()
    forms = as9102.build_forms(d, _shop(), results={"C001": "N/A", "C002": float("nan")})
    by_id = {r[14]: r for r in forms.form3}
    assert by_id["C001"][15] == "INVALID"
    assert by_id["C002"][15] == "INVALID"
    assert any("C001: invalid measured result" in w for w in forms.warnings)
    assert any("C002: invalid measured result" in w for w in forms.warnings)


# ---------- REM-OT-1094: flagged confidence never masked by measured result ----------


def test_flagged_confidence_preserved_alongside_judged_status(tmp_path) -> None:
    d = _draft()
    forms = as9102.build_forms(d, _shop(), results={"C001": 20.01, "C002": 10.0})
    assert as9102.FORM3_COLUMNS[-1] == "Confidence"

    by_id = {r[14]: r for r in forms.form3}
    assert by_id["C001"][15] == "accept"
    assert by_id["C001"][16] == "flagged: default general tolerance; confirm"
    assert by_id["C002"][15] == "accept"
    assert by_id["C002"][16] == "ready"
    assert any("C001: measured result judged while characteristic is flagged:" in w for w in forms.warnings)

    xlsx_path = as9102.write_xlsx(forms, tmp_path / "fai.xlsx")
    wb = load_workbook(xlsx_path)
    ws = wb["Form 3"]
    headers = [ws.cell(row=3, column=i).value for i in range(1, len(as9102.FORM3_COLUMNS) + 1)]
    assert headers[-1] == "Confidence"
    assert ws.cell(row=4, column=len(as9102.FORM3_COLUMNS)).value == "flagged: default general tolerance; confirm"
