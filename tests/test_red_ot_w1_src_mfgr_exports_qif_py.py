"""Regression tests for REM-OT-1111, REM-OT-1110, and REM-OT-1109 in mfgr.exports.qif."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from mfgr.exports import export_all, qif
from mfgr.exports.units import UnitsError
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    Draft,
    DraftStatus,
    DraftingProfile,
    Drawing,
    DrawingDimension,
    InspectionPlan,
    PartGeometry,
    PartInput,
    Routing,
    SamplingRule,
    ShopConfig,
    StockKind,
    Vec3,
    WorkCenter,
)


def _draft(chars: list[Characteristic] | None = None) -> Draft:
    conf = Confidence(score=0.95, ready=True)
    default_chars = [
        Characteristic(
            id="C001",
            feature_id="F001",
            description="Bore dia 30.00",
            nominal=30.0,
            plus=0.021,
            minus=0.0,
            unit="mm",
            gauge="bore gauge",
            sampling=SamplingRule(kind="first_last"),
            operation_seq=10,
            critical=True,
            confidence=conf,
        ),
        Characteristic(
            id="C002",
            feature_id="F002",
            description="Bend angle 90 deg",
            nominal=90.0,
            plus=1.0,
            minus=1.0,
            unit="deg",
            gauge="protractor",
            sampling=SamplingRule(kind="first_last"),
            operation_seq=10,
            critical=False,
            confidence=conf,
        ),
    ]
    return Draft(
        id="d-qif-1",
        part=PartInput(part_number="QIF-1", revision="A", description="Bracket", material="6061-T6", quantity=10),
        geometry=PartGeometry(
            source_file="p.step",
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=60.0, y=40.0, z=15.0)),
            volume_mm3=36000.0,
            surface_area_mm2=10000.0,
            face_count=6,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(65.0, 45.0, 20.0),
            removed_volume_mm3=2000.0,
            features=[],
        ),
        routing=Routing(part_number="QIF-1", revision="A", operations=[]),
        inspection=InspectionPlan(part_number="QIF-1", revision="A", characteristics=chars or default_chars),
        drawing=Drawing(
            part_number="QIF-1",
            revision="A",
            views=["front"],
            dimensions=[DrawingDimension(characteristic_id="C001", view="front", text="30.00", balloon=1)],
            svg_path="d.svg",
            pdf_path="d.pdf",
            dxf_path="d.dxf",
            confidence=conf,
        ),
        status=DraftStatus.approved,
        approved_by="j.engineer",
        approved_at="2026-12-01T10:00:00Z",
    )


def _inch_shop() -> ShopConfig:
    return ShopConfig(
        name="inch-shop",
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
            )
        ],
        materials=[],
        drafting=DraftingProfile(units="in"),
    )


# ---------- REM-OT-1111: namespace symmetry ----------


def test_build_qif_in_memory_matches_reparsed_disk_tree(tmp_path: Path) -> None:
    d = _draft()
    ns = {"q": qif.NS}
    in_mem = qif.build_qif(d)
    assert in_mem.tag == f"{{{qif.NS}}}QIFDocument"
    assert "xmlns" not in in_mem.attrib
    mem_items = in_mem.find("q:Characteristics/q:CharacteristicItems", ns)
    assert mem_items is not None and mem_items.get("n") == "2"

    out_path = qif.write_qif(d, tmp_path / "part.qif", out_root=tmp_path)
    raw = out_path.read_text(encoding="utf-8")
    assert f'xmlns="{qif.NS}"' in raw
    assert "ns0:" not in raw

    on_disk = ET.parse(out_path).getroot()
    assert on_disk.tag == in_mem.tag
    assert [e.tag for e in on_disk.iter()] == [e.tag for e in in_mem.iter()]
    disk_items = on_disk.find("q:Characteristics/q:CharacteristicItems", ns)
    assert disk_items is not None and len(disk_items) == len(mem_items)


# ---------- REM-OT-1110: units contract in FileUnits and characteristics ----------


def test_qif_respects_inch_units_and_shop_units(tmp_path: Path) -> None:
    d = _draft()
    ns = {"q": qif.NS}

    root_in = qif.build_qif(d, shop=_inch_shop())
    lin = root_in.find("q:FileUnits/q:PrimaryUnits/q:LinearUnit", ns)
    assert lin is not None
    assert lin.findtext("q:UnitName", namespaces=ns) == "in"
    assert lin.findtext("q:UnitConversion/q:Factor", namespaces=ns) == "0.0254"

    # 30.000 +0.021/-0.000 mm -> 1.1812 +0.0007/-0.0000 in (inward rounded)
    dia_tol = root_in.find("q:Characteristics/q:CharacteristicDefinitions/q:DiameterCharacteristicDefinition/q:Tolerance", ns)
    dia_nom = root_in.find("q:Characteristics/q:CharacteristicNominals/q:DiameterCharacteristicNominal", ns)
    assert dia_tol is not None and dia_nom is not None
    assert dia_nom.findtext("q:TargetValue", namespaces=ns) == "1.1812"
    assert dia_tol.findtext("q:MaxValue", namespaces=ns) == "0.0007"
    assert dia_tol.findtext("q:MinValue", namespaces=ns) == "0"

    # Angles remain in degrees
    ang_nom = root_in.find("q:Characteristics/q:CharacteristicNominals/q:AngleCharacteristicNominal", ns)
    assert ang_nom is not None and ang_nom.findtext("q:TargetValue", namespaces=ns) == "90"

    # export_all propagates units="in" to QIF
    res = export_all(d, tmp_path / "exp", _inch_shop(), units="in", kinds=("qif",))
    parsed = ET.parse(res["qif"][0]).getroot()
    assert parsed.findtext("q:FileUnits/q:PrimaryUnits/q:LinearUnit/q:UnitName", namespaces=ns) == "in"


def test_qif_inch_raises_units_error_when_zone_closes() -> None:
    tiny = Characteristic(
        id="C099",
        feature_id="F001",
        description="Tight bore",
        nominal=10.0,
        plus=0.001,
        minus=0.0,
        unit="mm",
        gauge="bore gauge",
        sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=0.95, ready=True),
    )
    with pytest.raises(UnitsError):
        qif.build_qif(_draft([tiny]), units="in")


# ---------- REM-OT-1109: path containment in write_qif ----------


def test_write_qif_rejects_traversal_and_outside_out_root(tmp_path: Path) -> None:
    d = _draft()
    out_root = tmp_path / "out"
    out_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    with pytest.raises(ValueError, match="must not contain '\\.\\.'"):
        qif.write_qif(d, out_root / ".." / "outside" / "escape.qif")

    with pytest.raises(ValueError, match="escapes output root"):
        qif.write_qif(d, outside_dir / "escape.qif", out_root=out_root)

    with pytest.raises(ValueError, match="must not contain '\\.\\.'"):
        qif.write_qif(d, "../escape.qif")

    assert not (outside_dir / "escape.qif").exists()
