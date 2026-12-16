"""Regression tests for OT-W1-SHOPCONF-LINKS-PY (REM-OT-1542).

Ensures ``mfgr.shopconf.links.findings`` never raises ``IndexError`` when
``geometry.stock_size_mm`` has fewer than 2 elements or is empty, flags
incomplete/unsupported stock dimensions, and preserves carbon findings.
"""

from __future__ import annotations

from types import SimpleNamespace

from test_routing_parts import bracket

from mfgr.model import Draft, Drawing, InspectionPlan, StockForm, StockKind
from mfgr.routing import draft_routing
from mfgr.shopconf import links
from mfgr.shopconf.store import seed_shop


def _draft_with_stock(stock: StockKind, stock_size_mm):
    s = seed_shop()
    part, geo = bracket()
    r = draft_routing(part, geo, s)
    d = Draft(
        id="d-links-1",
        part=part,
        geometry=geo,
        routing=r,
        inspection=InspectionPlan(part_number=part.part_number, revision="A", characteristics=[]),
        drawing=Drawing(
            part_number=part.part_number,
            revision="A",
            views=[],
            dimensions=[],
            svg_path="",
            pdf_path="",
            dxf_path="",
            confidence=r.operations[0].confidence,
        ),
    )
    # Use a lightweight geometry wrapper so we can exercise malformed/short tuples
    geo_proxy = SimpleNamespace(**{**geo.model_dump(), "stock": stock, "stock_size_mm": stock_size_mm})
    return SimpleNamespace(part=d.part, geometry=geo_proxy, routing=d.routing), s


def test_findings_handles_single_dim_and_empty_bar_round_without_index_error():
    d1, s = _draft_with_stock(StockKind.bar_round, (25.0,))
    mats = [s.materials[0].model_copy(update={"forms": [StockForm(form=StockKind.bar_round, sizes_mm=[20.0])]}),
            *s.materials[1:]]
    shop = s.model_copy(update={"materials": mats})

    f1 = links.findings(d1, shop, carbon=True)
    assert len(f1) >= 2  # stock dimension finding + carbon_item finding still emitted
    assert any("incomplete" in item["message"].lower() for item in f1)
    assert any(item["fix"]["field"] == "carbon_item" for item in f1)
    assert all(links.touches(item["fix"], "materials", {"AL6061-T6"}) for item in f1)

    d0, _ = _draft_with_stock(StockKind.bar_round, ())
    f0 = links.findings(d0, shop, carbon=False)
    assert len(f0) == 1
    assert "missing" in f0[0]["message"].lower()


def test_findings_handles_tube_and_unknown_stock_form_safely():
    d_tube_short, s = _draft_with_stock(StockKind.tube, (30.0,))
    mats = [s.materials[0].model_copy(update={"forms": [StockForm(form=StockKind.tube, sizes_mm=[25.0])]}),
            *s.materials[1:]]
    shop = s.model_copy(update={"materials": mats})

    f_short = links.findings(d_tube_short, shop, carbon=False)
    assert len(f_short) == 1 and "incomplete" in f_short[0]["message"].lower()

    d_tube_ok, _ = _draft_with_stock(StockKind.tube, (305.0, 30.0, 30.0))
    f_ok = links.findings(d_tube_ok, shop, carbon=False)
    assert len(f_ok) == 1 and "30 mm" in f_ok[0]["message"]

    # Unknown stock form with 1-tuple must emit a finding rather than crashing on dims[1]
    unknown_form = SimpleNamespace(form=SimpleNamespace(value="extrusion"), sizes_mm=[10.0])
    d_unk, _ = _draft_with_stock(SimpleNamespace(value="extrusion"), (15.0,))
    mat_proxy = SimpleNamespace(
        code="AL6061-T6",
        name="Aluminum 6061-T6",
        aliases=[],
        forms=[unknown_form],
        carbon_item=None,
    )
    shop_unk = SimpleNamespace(work_centers=s.work_centers, materials=[mat_proxy])
    f_unk = links.findings(d_unk, shop_unk, carbon=False)
    assert len(f_unk) == 1 and "unsupported stock form" in f_unk[0]["message"].lower()


def test_findings_plate_and_bar_round_backwards_compatibility():
    d_plate, s = _draft_with_stock(StockKind.plate, (100.0, 50.0, 20.0))
    mats = [s.materials[0].model_copy(update={"forms": [StockForm(form=StockKind.plate, sizes_mm=[10.0])]}),
            *s.materials[1:]]
    f_plate = links.findings(d_plate, s.model_copy(update={"materials": mats}), carbon=False)
    assert len(f_plate) == 1 and "20 mm" in f_plate[0]["message"]

    d_round, _ = _draft_with_stock(StockKind.bar_round, (300.0, 40.0, 40.0))
    mats_r = [s.materials[0].model_copy(update={"forms": [StockForm(form=StockKind.bar_round, sizes_mm=[25.0])]}),
              *s.materials[1:]]
    f_round = links.findings(d_round, s.model_copy(update={"materials": mats_r}), carbon=False)
    assert len(f_round) == 1 and "40 mm" in f_round[0]["message"]
