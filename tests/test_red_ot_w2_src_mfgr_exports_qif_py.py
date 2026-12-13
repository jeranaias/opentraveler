"""Regression tests for ``src/mfgr/exports/qif.py`` (Wave 2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mfgr.exports import qif
from mfgr.model import (
    BBox,
    Characteristic,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    PartGeometry,
    PartInput,
    Routing,
    SamplingRule,
    StockKind,
    Vec3,
)


def _char(cid: str, desc: str, nom: float, plus: float, minus: float, gauge: str = "caliper") -> Characteristic:
    return Characteristic(
        id=cid,
        feature_id="F001",
        description=desc,
        nominal=nom,
        plus=plus,
        minus=minus,
        unit="mm",
        gauge=gauge,
        sampling=SamplingRule(kind="all"),
        confidence=Confidence(score=0.95, ready=True),
    )


def _draft(chars: list[Characteristic]) -> Draft:
    return Draft(
        id="d-qif-w2",
        part=PartInput(part_number="QIF-W2", revision="A", description="Part", material="6061-T6", quantity=5),
        geometry=PartGeometry(
            source_file="p.step",
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=50.0, y=30.0, z=10.0)),
            volume_mm3=15000.0,
            surface_area_mm2=4600.0,
            face_count=6,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(55.0, 35.0, 15.0),
            removed_volume_mm3=0.0,
            features=[],
        ),
        routing=Routing(part_number="QIF-W2", revision="A", operations=[]),
        inspection=InspectionPlan(part_number="QIF-W2", revision="A", characteristics=chars),
        drawing=Drawing(
            part_number="QIF-W2",
            revision="A",
            views=["front"],
            dimensions=[],
            svg_path="d.svg",
            pdf_path="d.pdf",
            dxf_path="d.dxf",
            confidence=Confidence(score=0.95, ready=True),
        ),
        status=DraftStatus.approved,
        approved_by="j.engineer",
        approved_at="2026-12-01T10:00:00Z",
    )


def test_qif_type_detects_diameter_symbol_and_kind() -> None:
    assert qif.qif_type(_char("C1", "Bore \u00d820.00 H7", 20.0, 0.021, 0.0)) == "Diameter"
    c_kind = _char("C2", "Main boss", 25.0, 0.1, 0.1).model_copy(update={"kind": "turned_diameter"})
    assert qif.qif_type(c_kind) == "Diameter"


def test_thread_with_tolerance_emits_tolerance_target_value_and_traceable_name() -> None:
    d = _draft([
        _char("C1", "M8x1.25 thread pitch", 8.0, 0.05, 0.02, gauge="thread gauge"),
        _char("C2", "M6x1 thread", 6.0, 0.0, 0.0, gauge="thread gauge"),
    ])
    root = qif.build_qif(d)
    ns = {"q": qif.NS}
    defs = root.find("q:Characteristics/q:CharacteristicDefinitions", ns)
    noms = root.find("q:Characteristics/q:CharacteristicNominals", ns)
    items = root.find("q:Characteristics/q:CharacteristicItems", ns)
    assert defs is not None and noms is not None and items is not None

    # C1 carries both Tolerance and TargetValue and traceable name
    t1_tol = defs[0].find("q:Tolerance", ns)
    assert t1_tol is not None
    assert t1_tol.findtext("q:MaxValue", namespaces=ns) == "0.05"
    assert t1_tol.findtext("q:MinValue", namespaces=ns) == "-0.02"
    assert noms[0].findtext("q:TargetValue", namespaces=ns) == "8"
    assert "tol +0.05/-0.02" in (items[0].findtext("q:Name", namespaces=ns) or "")

    # C2 go/no-go thread still emits TargetValue
    assert noms[1].findtext("q:TargetValue", namespaces=ns) == "6"


def test_qif_rejects_non_finite_and_negative_bounds_and_preserves_large_fixed_decimal() -> None:
    def _unsafe_char(cid: str, desc: str, nom: float, plus: float, minus: float) -> Characteristic:
        return Characteristic.model_construct(
            id=cid, feature_id="F001", description=desc, nominal=nom, plus=plus, minus=minus,
            unit="mm", gauge="caliper", sampling=SamplingRule(kind="all"), confidence=Confidence(score=0.95, ready=True),
        )

    with pytest.raises(ValueError, match="non-finite"):
        qif.build_qif(_draft([_unsafe_char("C1", "Hole", float("nan"), 0.1, 0.1)]))
    with pytest.raises(ValueError, match="negative tolerance"):
        qif.build_qif(_draft([_unsafe_char("C1", "Hole", 10.0, -0.1, 0.1)]))

    # Large nominal > 6 significant digits must not truncate or emit scientific notation
    root = qif.build_qif(_draft([_char("C1", "Long span", 1234.567, 0.05, 0.05)]))
    ns = {"q": qif.NS}
    tv = root.findtext("q:Characteristics/q:CharacteristicNominals/q:LengthCharacteristicNominal/q:TargetValue", namespaces=ns)
    assert tv == "1234.567"


def test_write_qif_atomic_preserves_existing_file_on_failure(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "part.qif"
    qif.write_qif(_draft([_char("C1", "Width", 10.0, 0.1, 0.1)]), target)
    orig = target.read_bytes()

    monkeypatch.setattr(qif, "build_qif", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("xml error")))
    with pytest.raises(RuntimeError, match="xml error"):
        qif.write_qif(_draft([_char("C1", "Width", 10.0, 0.1, 0.1)]), target)

    assert target.read_bytes() == orig
    assert not list(tmp_path.glob("*.tmp"))
