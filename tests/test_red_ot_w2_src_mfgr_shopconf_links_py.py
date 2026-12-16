"""Regression tests for OT-W2-SHOPCONF-LINKS-PY.

Covers:
* REM-OT-1548: href prefill URL fragment stays within MAX_HREF_PREFILL_BYTES
* REM-OT-1547: carbon-material regex strips quotes and trailing punctuation
* REM-OT-1543: outside-terms add fix validates that work center exists and is kind=='outside'
* REM-OT-1545: resolve_material and load_mapping are memoized across repeated findings calls
"""

from __future__ import annotations

import json
from urllib.parse import unquote

from test_routing_parts import bracket

from mfgr.carbon import mapping as carbon_mapping
from mfgr.model import Draft, Drawing, InspectionPlan
from mfgr.routing import draft_routing
from mfgr.routing import shop as routing_shop
from mfgr.shopconf import links
from mfgr.shopconf.store import seed_shop


def _sample_draft(material: str = "AL6061-T6"):
    shop = seed_shop()
    part, geo = bracket(material=material)
    routing = draft_routing(part, geo, shop)
    draft = Draft(
        id="d-links-w2",
        part=part,
        geometry=geo,
        routing=routing,
        inspection=InspectionPlan(part_number=part.part_number, revision="A", characteristics=[]),
        drawing=Drawing(
            part_number=part.part_number, revision="A", views=[], dimensions=[],
            svg_path="", pdf_path="", dxf_path="", confidence=routing.operations[0].confidence,
        ),
    )
    return draft, shop


def test_href_prefill_is_bounded_even_for_huge_material_inputs():
    long_name = "UltraLongAlloy " + ("X" * 5000)
    fx = links.fix_for(f"Material '{long_name}' is not in the shop material list", seed_shop())
    assert fx is not None and fx["section"] == "materials" and fx["action"] == "add"
    url = fx["href"]
    assert url.startswith("#/shop/materials")
    if "?add=" in url:
        encoded = url.split("?add=", 1)[1].split("&", 1)[0]
        assert len(encoded) <= links.MAX_HREF_PREFILL_BYTES
        parsed = json.loads(unquote(encoded))
        assert "code" in parsed


def test_carbon_material_regex_strips_quotes_and_trailing_punctuation():
    shop = seed_shop()
    for msg, expected in (
        ("stock line: material 'AL6061-T6', is not mapped to a Carbon Material item.", "AL6061-T6"),
        ('material "SS316"; is not mapped to a Carbon Material item', "SS316"),
        ("material SS17-4-H900. is not mapped to a Carbon Material item", "SS17-4-H900"),
    ):
        fx = links.fix_for(msg, shop)
        assert fx is not None
        assert fx["row"] == expected
        assert fx["label"] == f"Map {expected} to its Carbon item"


def test_outside_finish_add_prefill_rejects_missing_or_non_outside_work_centers():
    shop = seed_shop()
    # Unknown work center id (not in shop) -> must return None rather than broken add prefill
    assert links.fix_for("outside processing: supplier, price and lead time missing", shop, "OSP-GHOST") is None
    # Non-outside work center (mill_3ax) -> must return None rather than adding an outside finish on VMC-01
    assert links.fix_for("no supplier process mapped", shop, "VMC-01") is None
    # Valid outside work center with no finish row -> emits add prefill
    no_fin_shop = shop.model_copy(update={"finishes": []})
    fx = links.fix_for("purchasing: choose the supplier for anodize", no_fin_shop, "OSP-ANOD")
    assert fx is not None and fx["action"] == "add" and fx["prefill"]["work_center_id"] == "OSP-ANOD"


def test_findings_memoizes_resolve_material_and_load_mapping(monkeypatch):
    draft, shop = _sample_draft("6061-T6")
    # Clear carbon_item on AL6061-T6 so load_mapping() is consulted
    mats = [
        shop.materials[0].model_copy(update={"carbon_item": None}),
        *shop.materials[1:],
    ]
    shop2 = shop.model_copy(update={"materials": mats})

    mat_calls = 0
    map_calls = 0
    orig_resolve = routing_shop.resolve_material

    def counted_resolve(name, sh):
        nonlocal mat_calls
        mat_calls += 1
        return orig_resolve(name, sh)

    def counted_mapping():
        nonlocal map_calls
        map_calls += 1
        return carbon_mapping.CarbonMapping(materials={"AL6061-T6": "CB-6061"})

    monkeypatch.setattr(routing_shop, "resolve_material", counted_resolve)
    monkeypatch.setattr(carbon_mapping, "load_mapping", counted_mapping)

    for _ in range(10):
        res = links.findings(draft, shop2, carbon=True)
        assert res == []

    assert mat_calls == 1
    assert map_calls == 1

    # Updating shop invalidates caches cleanly
    mats_changed = [mats[0].model_copy(update={"aliases": [*mats[0].aliases, "EXTRA-6061"]}), *mats[1:]]
    shop3 = shop2.model_copy(update={"materials": mats_changed})
    links.findings(draft, shop3, carbon=True)
    assert mat_calls == 2
