"""Synthetic tests for Quote CSV material pricing, bought-item pricing, currency,
batch cure amortization, and NaN/negative guards.

All fixtures use 100% synthetic round-number parts (Apache-2.0 clean-room).
"""

from __future__ import annotations

import csv
import math

import pytest

from mfgr.exports import quote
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
    Routing,
    ShopConfig,
    StockKind,
    Vec3,
    WorkCenter,
)


def _conf(ready: bool = True) -> Confidence:
    return Confidence(score=0.95 if ready else 0.4, ready=ready)


def _wc(wid: str, kind: str, proc: str, lab: float = 60.0, mach: float = 40.0) -> WorkCenter:
    return WorkCenter(
        id=wid,
        name=f"{wid} Station",
        process_id=proc,
        process_name=proc,
        kind=kind,
        max_envelope_mm=(2000.0, 1000.0, 500.0),
        labor_rate_per_hr=lab,
        machine_rate_per_hr=mach,
        default_setup_min=15.0,
    )


def _shop(*, currency: str = "AUD", mat_per_kg: float | None = None, mat_per_m2: float | None = None) -> ShopConfig:
    al = Material(code="AL6061", name="Aluminium 6061 plate", density_g_cm3=2.70, machinability=1.0)
    if mat_per_kg is not None:
        object.__setattr__(al, "stock_price_per_kg", mat_per_kg)

    sheet = Material(code="G10-635", name="G10 sheet 6.35 mm", density_g_cm3=1.85, machinability=0.7)
    if mat_per_m2 is not None:
        object.__setattr__(sheet, "stock_price_per_m2", mat_per_m2)

    shell_mat = Material(code="COMP-1", name="E-glass shell laminate", density_g_cm3=1.80, machinability=0.9)
    if mat_per_kg is not None:
        object.__setattr__(shell_mat, "stock_price_per_kg", mat_per_kg)

    s = ShopConfig(
        name="Synthetic Quote Shop",
        work_centers=[
            _wc("MILL-01", "mill_3ax", "P-MILL", 60.0, 40.0),
            _wc("RTR-01", "router", "P-RTR", 50.0, 20.0),
            _wc("OVEN-01", "cure", "P-CURE", 60.0, 12.0),
            _wc("RECV-01", "receiving", "P-RECV", 40.0, 0.0),
        ],
        materials=[al, sheet, shell_mat],
    )
    object.__setattr__(s, "currency", currency)
    return s


def _make_draft(
    *,
    pn: str = "SYN-LINK-202",
    make_buy: str = "make",
    family: str = "machined",
    material: str | None = "AL6061",
    qty: int | None = 10,
    stock: StockKind = StockKind.plate,
    stock_size_mm: tuple[float, float, float] = (100.0, 100.0, 20.0),
    volume_mm3: float = 100000.0,
    ops: list[Operation] | None = None,
    unit_cost: float | None = None,
    part_currency: str | None = None,
    supplier: str | None = None,
    mpn: str | None = None,
    mass_kg: float | None = None,
) -> Draft:
    geo = PartGeometry(
        source_file=f"{pn}.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=stock_size_mm[0], y=stock_size_mm[1], z=stock_size_mm[2])),
        volume_mm3=volume_mm3,
        surface_area_mm2=2.0 * (
            stock_size_mm[0] * stock_size_mm[1]
            + stock_size_mm[0] * stock_size_mm[2]
            + stock_size_mm[1] * stock_size_mm[2]
        ),
        face_count=6,
        is_rotational=False,
        is_sheet_metal=(family == "sheet_metal"),
        stock=stock,
        stock_size_mm=stock_size_mm,
        removed_volume_mm3=0.0,
        features=[],
    )
    part = PartInput(
        part_number=pn,
        revision="A",
        description=f"Synthetic {pn}",
        material=material,
        quantity=qty,
        make_buy=make_buy,  # type: ignore[arg-type]
        supplier=supplier,
        mpn=mpn,
        mass_kg=mass_kg,
        step_path=f"{pn}.step",
        process_family=family if make_buy == "make" else None,
    )
    if unit_cost is not None:
        object.__setattr__(part, "unit_cost", unit_cost)
    if part_currency is not None:
        object.__setattr__(part, "currency", part_currency)

    default_ops = [
        Operation(seq=10, work_center_id="MILL-01", process_id="P-MILL", description="CNC mill",
                  setup_min=30.0, run_min_per_part=3.0, machine_min_per_part=6.0, confidence=_conf()),
    ]
    return Draft(
        id=f"d-{pn}",
        part=part,
        geometry=geo,
        routing=Routing(part_number=pn, revision="A", family=family, operations=default_ops if ops is None else ops),
        inspection=InspectionPlan(part_number=pn, revision="A", characteristics=[]),
        drawing=Drawing(part_number=pn, revision="A", views=[], dimensions=[], svg_path="", pdf_path="", dxf_path="",
                        confidence=_conf(), required=(make_buy == "make")),
        status=DraftStatus.approved,
        approved_by="a.reviewer",
        approved_at="2026-12-01T08:00:00Z",
    )


def test_buy_item_with_unit_cost_emits_unit_and_extended_price(tmp_path):
    shop = _shop(currency="AUD")
    d = _make_draft(
        pn="SYN-SERVO-501",
        make_buy="buy",
        family="buy",
        material=None,
        qty=10,
        ops=[],
        unit_cost=42.50,
        supplier="Acme Motion",
        mpn="AMS-501",
    )
    rows = quote.quote_rows(d, shop, quantities=(1, 10, 50))
    buy_row = next(r for r in rows if r["seq"] == "BUY")
    total = rows[-1]

    assert buy_row["currency"] == "AUD"
    assert buy_row["material_cost_per_part"] == 42.5
    assert buy_row["per_part_10"] == 42.5
    assert buy_row["extended_cost"] == 425.0
    assert buy_row["pricing_basis"] == "buy unit price"

    assert total["currency"] == "AUD"
    assert total["per_part_10"] == 42.5
    assert total["extended_cost"] == 425.0
    assert total["pricing_basis"] == "buy unit price"
    assert "material not priced" not in total["note"]

    csv_path = quote.write_quote_csv(d, shop, tmp_path / "buy_quote.csv", quantities=(1, 10, 50))
    text = csv_path.read_text(encoding="utf-8")
    assert "42.50" in text
    assert "425.00" in text
    assert "AUD" in text
    assert "material not priced" not in text

    parsed = list(csv.DictReader(text.splitlines()))
    assert parsed[0]["material_cost_per_part"] == "42.50"
    assert parsed[0]["extended_cost"] == "425.00"
    assert parsed[-1]["extended_cost"] == "425.00"


def test_buy_item_without_unit_cost_emits_unit_price_tbd():
    shop = _shop(currency="EUR")
    d = _make_draft(
        pn="SYN-SERVO-502",
        make_buy="buy",
        family="buy",
        material=None,
        qty=10,
        ops=[Operation(seq=10, work_center_id="RECV-01", process_id="P-RECV", description="Receive",
                       setup_min=0.0, run_min_per_part=3.0, machine_min_per_part=0.0, confidence=_conf())],
        unit_cost=None,
    )
    rows = quote.quote_rows(d, shop, quantities=(1, 10))
    buy_row = next(r for r in rows if r["seq"] == "BUY")
    total = rows[-1]
    assert buy_row["pricing_basis"] == "unit price TBD"
    assert "unit price TBD" in buy_row["note"]
    assert total["pricing_basis"] == "unit price TBD"
    assert total["currency"] == "EUR"
    assert "material not priced" not in total["note"]


def test_make_item_with_stock_price_per_kg_adds_material_to_total(tmp_path):
    # Stock: 100 x 100 x 20 mm = 200 cm3 @ 2.70 g/cm3 = 0.54 kg -> 0.54 * 18.00 = 9.72
    shop = _shop(currency="USD", mat_per_kg=18.00)
    d = _make_draft(
        pn="SYN-LINK-202",
        make_buy="make",
        family="machined",
        material="AL6061",
        qty=10,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 100.0, 20.0),
    )
    rows = quote.quote_rows(d, shop, quantities=(1, 10))
    mill = next(r for r in rows if r["seq"] == 10)
    mat_row = next(r for r in rows if r["seq"] == "MAT")
    total = rows[-1]

    # Setup 30 min * (60+40)/60 = 50.00; run = 3/60*60 + 6/60*40 = 3 + 4 = 7.00
    assert mill["per_part_1"] == 57.0
    assert mill["per_part_10"] == 12.0
    assert mat_row["material_cost_per_part"] == pytest.approx(9.72, abs=0.01)
    assert mat_row["pricing_basis"] == "material priced"
    assert total["per_part_1"] == pytest.approx(57.0 + 9.72, abs=0.01)
    assert total["per_part_10"] == pytest.approx(12.0 + 9.72, abs=0.01)
    assert total["material_cost_per_part"] == pytest.approx(9.72, abs=0.01)
    assert total["pricing_basis"] == "material priced"
    assert total["currency"] == "USD"
    assert "material not priced" not in total["note"]

    csv_path = quote.write_quote_csv(d, shop, tmp_path / "make_kg.csv", quantities=(1, 10))
    txt = csv_path.read_text(encoding="utf-8")
    assert "9.72" in txt
    assert "material priced" in txt
    assert "material not priced" not in txt


def test_make_item_with_stock_price_per_m2_prices_sheet_area(tmp_path):
    # Sheet: 300 x 200 x 6.35 mm -> blank area = 0.06 m2 @ 95.00/m2 = 5.70
    shop = _shop(currency="AUD", mat_per_m2=95.00)
    d = _make_draft(
        pn="SYN-PANEL-101",
        make_buy="make",
        family="routed_panel",
        material="G10-635",
        qty=20,
        stock=StockKind.sheet,
        stock_size_mm=(300.0, 200.0, 6.35),
        ops=[Operation(seq=10, work_center_id="RTR-01", process_id="P-RTR", description="Route panel",
                       setup_min=15.0, run_min_per_part=1.5, machine_min_per_part=3.0, confidence=_conf())],
    )
    rows = quote.quote_rows(d, shop, quantities=(1, 20))
    rtr = next(r for r in rows if r["seq"] == 10)
    mat_row = next(r for r in rows if r["seq"] == "MAT")
    total = rows[-1]

    assert mat_row["material_cost_per_part"] == 5.7
    assert mat_row["extended_cost"] == 114.0
    assert total["per_part_20"] == pytest.approx(rtr["per_part_20"] + 5.7, abs=0.01)
    assert total["pricing_basis"] == "material priced"
    assert total["currency"] == "AUD"

    csv_path = quote.write_quote_csv(d, shop, tmp_path / "make_m2.csv", quantities=(1, 20))
    txt = csv_path.read_text(encoding="utf-8")
    assert "5.70" in txt
    assert "material not priced" not in txt


def test_unpriced_make_item_falls_back_gracefully_with_zero_nan_or_negative():
    shop = _shop(currency="USD")
    d = _make_draft(pn="SYN-LINK-203", make_buy="make", family="machined", material="AL6061", qty=5)
    rows = quote.quote_rows(d, shop, quantities=(1, 5, 25))
    total = rows[-1]

    assert total["pricing_basis"] == "material not priced"
    assert "material not priced" in total["note"]
    assert total["currency"] == "USD"
    for q in (1, 5, 25):
        v = total[f"per_part_{q}"]
        assert isinstance(v, float) and math.isfinite(v) and v >= 0.0


def test_negative_or_nan_prices_rejected_safely_and_batch_cure_amortizes():
    shop = _shop(currency="AUD")
    d_bad = _make_draft(pn="SYN-BAD-1", make_buy="buy", family="buy", material=None, qty=10, ops=[], unit_cost=-12.0)
    rows_bad = quote.quote_rows(d_bad, shop, quantities=(1, 10))
    assert rows_bad[-1]["pricing_basis"] == "unit price TBD"
    assert rows_bad[-1]["per_part_10"] >= 0.0 and math.isfinite(rows_bad[-1]["per_part_10"])

    d_nan = _make_draft(pn="SYN-BAD-2", make_buy="buy", family="buy", material=None, qty=10, ops=[],
                        unit_cost=float("nan"))
    rows_nan = quote.quote_rows(d_nan, shop, quantities=(1, 10))
    assert rows_nan[-1]["pricing_basis"] == "unit price TBD"
    assert rows_nan[-1]["per_part_10"] >= 0.0 and math.isfinite(rows_nan[-1]["per_part_10"])

    # Batch cure oven op (setup 10 min @ 72/h = $12; oven cycle 240 min @ 12/h = $48 -> amortized over 20 parts = $3/pt)
    d_cure = _make_draft(
        pn="SYN-SHELL-105",
        make_buy="make",
        family="moulded_shell",
        material="COMP-1",
        qty=20,
        mass_kg=0.10,
        ops=[Operation(seq=20, work_center_id="OVEN-01", process_id="P-CURE", description="Batch oven cure",
                       setup_min=10.0, run_min_per_part=0.0, machine_min_per_part=240.0, confidence=_conf())],
    )
    rows_cure = quote.quote_rows(d_cure, shop, quantities=(1, 20))
    oven_row = next(r for r in rows_cure if r["seq"] == 20)
    # At qty=20, (12 + 48) / 20 = 3.00 per part (NOT 48.60 per part!)
    assert oven_row["per_part_20"] == 3.0


def test_shell_per_kg_uses_part_mass_not_air_bbox_and_buy_plus_receiving():
    # Hollow shell with huge 3D bbox (500 x 300 x 200 mm = 30 L) but part mass 0.20 kg
    shop = _shop(currency="AUD", mat_per_kg=50.00)
    d_shell = _make_draft(
        pn="SYN-SHELL-106",
        make_buy="make",
        family="moulded_shell",
        material="COMP-1",
        qty=10,
        stock=StockKind.plate,
        stock_size_mm=(500.0, 300.0, 200.0),
        volume_mm3=111111.0,
        mass_kg=0.20,
        ops=[],
    )
    rows_sh = quote.quote_rows(d_shell, shop, quantities=(1, 10))
    mat_row = next(r for r in rows_sh if r["seq"] == "MAT")
    # 0.20 kg * 1.15 scrap * 50.00/kg = 11.50 (NOT 30 L * 1.8 * 50 = 2,700!)
    assert mat_row["material_cost_per_part"] == pytest.approx(11.50, abs=0.01)

    # Buy item with receiving inspection adds receiving + buy unit price
    d_buy = _make_draft(
        pn="SYN-SERVO-503",
        make_buy="buy",
        family="buy",
        material=None,
        qty=10,
        unit_cost=42.50,
        ops=[Operation(seq=10, work_center_id="RECV-01", process_id="P-RECV", description="Receive",
                       setup_min=0.0, run_min_per_part=3.0, machine_min_per_part=0.0, confidence=_conf())],
    )
    rows_buy = quote.quote_rows(d_buy, shop, quantities=(1, 10))
    buy_row = next(r for r in rows_buy if r["seq"] == "BUY")
    total = rows_buy[-1]
    # Receiving: 3 min / 60 * 40/h = 2.00/ea -> total = 44.50/ea, extended = 445.00
    assert buy_row["material_cost_per_part"] == 42.5
    assert buy_row["extended_cost"] == 425.0
    assert total["per_part_10"] == 44.5
    assert total["extended_cost"] == 445.0

