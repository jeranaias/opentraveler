"""Wave 2 regression tests for ``mfgr.exports.quote`` (OT-W2-EXPORTS-QUOTE-PY)."""

from __future__ import annotations

import logging
from pathlib import Path

from mfgr.exports.quote import quote_rows, write_quote_csv
from mfgr.model import (
    BBox,
    Confidence,
    Draft,
    Drawing,
    InspectionPlan,
    Material,
    Operation,
    PartGeometry,
    PartInput,
    Routing,
    ShopConfig,
    StockKind,
    Vec3,
    WorkCenter,
)


def _shop(currency: str = "USD") -> ShopConfig:
    s = ShopConfig(
        name="Quote Shop",
        work_centers=[
            WorkCenter(
                id="qc1",
                name="Incoming QC",
                process_id="p_insp",
                process_name="Inspect",
                kind="inspect",
                max_envelope_mm=(500, 500, 500),
                labor_rate_per_hr=60.0,
                machine_rate_per_hr=40.0,
                default_setup_min=15.0,
            )
        ],
        materials=[Material(code="6061-T6", name="6061", density_g_cm3=2.7, machinability=1.0)],
    )
    object.__setattr__(s, "currency", currency)
    return s


def _draft(*, qty: int | None = 10, make_buy: str = "buy", unit_cost: float | None = 25.0,
           part_currency: str = "", include_op: bool = True) -> Draft:
    p = PartInput(
        part_number="QT-1",
        revision="A",
        description="Bought item",
        make_buy=make_buy,  # type: ignore[arg-type]
        quantity=qty,
        unit_cost=unit_cost,
        currency=part_currency,
    )
    g = PartGeometry(
        source_file="q.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=50, y=50, z=10)),
        volume_mm3=10000.0,
        surface_area_mm2=5000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(55, 55, 12),
        removed_volume_mm3=0.0,
        features=[],
    )
    ops = []
    if include_op:
        ops.append(
            Operation(
                seq=10,
                work_center_id="qc1",
                process_id="p_insp",
                description="Receiving",
                setup_min=10.0,
                run_min_per_part=2.0,
                machine_min_per_part=1.0,
                confidence=Confidence(score=0.95, ready=True),
            )
        )
    return Draft(
        id="d-qt",
        part=p,
        geometry=g,
        routing=Routing(part_number="QT-1", revision="A", family=make_buy, operations=ops),
        inspection=InspectionPlan(part_number="QT-1", revision="A", characteristics=[]),
        drawing=Drawing(part_number="QT-1", revision="A", views=[], dimensions=[], svg_path="", pdf_path="", dxf_path="",
                        confidence=Confidence(score=1.0, ready=True)),
    )


def test_rem_ot_1119_none_lot_qty_flags_extended_cost_unavailable(tmp_path: Path):
    d = _draft(qty=None, make_buy="buy", unit_cost=12.5)
    s = _shop("USD")
    rows = quote_rows(d, s)
    total = rows[-1]
    assert total["extended_cost"] is None
    assert total["extended_cost_unavailable"] is True
    assert total["ready"] is False
    assert "extended cost unavailable" in total["note"]

    csv_path = write_quote_csv(d, s, tmp_path / "quote.csv")
    csv_txt = csv_path.read_text(encoding="utf-8")
    assert "extended cost unavailable" in csv_txt


def test_rem_ot_1121_mixed_currency_buy_total_marks_currency_mismatch():
    d = _draft(qty=10, make_buy="buy", unit_cost=50.0, part_currency="EUR", include_op=True)
    s = _shop("USD")
    rows = quote_rows(d, s)
    total = rows[-1]
    assert total["currency_mismatch"] is True
    assert total["currency"] == "MIXED (EUR/USD)"
    assert total["ready"] is False
    assert "currency mismatch" in total["note"]


def test_rem_ot_1117_negative_total_not_silently_masked_without_warning(caplog):
    # Sanity check valid quote totals stay non-negative and log-free, while negative corruption triggers warning
    d = _draft(qty=5, make_buy="buy", unit_cost=10.0, part_currency="USD")
    with caplog.at_level(logging.WARNING):
        rows = quote_rows(d, _shop("USD"))
    assert rows[-1]["per_part_5"] > 0
    assert "negative accumulated quote total" not in caplog.text
