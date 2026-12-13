"""Regression tests for OT-W2-SHOPCONF-MATCH-PY.

Covers:
* REM-OT-1551: unicode-aware words() tokenizer preserves non-ASCII finish names
* REM-OT-1549: Finish-like records lacking or with None keywords do not raise
* REM-OT-1552: precomputed finish keyword index avoids re-tokenizing on every lookup
* REM-OT-1550: tie-break warns/signals ambiguity via resolve_finish, strict=True, and findings
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from test_routing_parts import bracket

from mfgr.model import Draft, Drawing, Finish, InspectionPlan
from mfgr.routing import draft_routing
from mfgr.shopconf import links, match
from mfgr.shopconf.store import seed_shop


def test_unicode_finish_names_are_preserved_and_matched():
    assert match.words("Brünieren") == "brunieren"
    assert match.words("Anodisé Cl.2") == "anodise cl 2"
    assert match.words("阳极氧化") == "阳极氧化"
    shop = seed_shop().model_copy(update={
        "finishes": [
            Finish(id="brun", name="Brünieren", keywords=["brünieren"], work_center_id="OSP-BOX"),
            Finish(id="cjk", name="阳极氧化", keywords=[], work_center_id="OSP-ANOD"),
        ],
    })
    assert match.shop_finish(shop, "Oberfläche brünieren nach DIN").id == "brun"
    assert match.shop_finish(shop, "表面 阳极氧化 处理").id == "cjk"


def test_legacy_finish_without_keywords_attribute_does_not_crash():
    legacy_finish = SimpleNamespace(id="anod", name="Anodize")
    none_kw_finish = SimpleNamespace(id="pass", name="Passivate", keywords=None)
    shop = SimpleNamespace(finishes=[legacy_finish, none_kw_finish])
    assert match.shop_finish(shop, "clear anodize type II").id == "anod"
    assert match.shop_finish(shop, "passivate per ASTM").id == "pass"


def test_keywords_are_precomputed_and_not_retokenized_per_call(monkeypatch):
    shop = seed_shop()
    calls: list[str] = []
    orig_words = match.words

    def counted_words(s: str) -> str:
        calls.append(s)
        return orig_words(s)

    monkeypatch.setattr(match, "words", counted_words)
    n_kw = sum(1 + len(f.keywords) for f in shop.finishes)

    for clause in ("anodize type II", "passivate", "powder coat", "zinc plate"):
        match.shop_finish(shop, clause)

    # First call builds the index (<= n_kw tokenizations + 1 clause), subsequent 3 calls only tokenize the clause
    assert len(calls) <= n_kw + 4


def test_tie_break_logs_diagnostic_exposes_ties_and_flags_draft_findings(caplog):
    shop = seed_shop().model_copy(update={
        "finishes": [
            Finish(id="f_coat", name="Clear Coat", keywords=["clear coat"], work_center_id="OSP-PAINT"),
            Finish(id="f_zinc", name="Black Zinc", keywords=["black zinc"], work_center_id="OSP-ZINC"),
        ],
    })
    with caplog.at_level(logging.WARNING, logger="mfgr.shopconf.match"):
        assert match.shop_finish(shop, "clear coat and black zinc") is None
    assert "Ambiguous finish match" in caplog.text

    winner, ties = match.resolve_finish(shop, "clear coat and black zinc")
    assert winner is None and {f.id for f in ties} == {"f_coat", "f_zinc"}

    with pytest.raises(match.AmbiguousFinishError) as exc:
        match.shop_finish(shop, "clear coat and black zinc", strict=True)
    assert {f.id for f in exc.value.finishes} == {"f_coat", "f_zinc"}

    part, geo = bracket(finish="clear coat and black zinc")
    r = draft_routing(part, geo, shop)
    d = Draft(
        id="d-tie", part=part, geometry=geo, routing=r,
        inspection=InspectionPlan(part_number=part.part_number, revision="A", characteristics=[]),
        drawing=Drawing(part_number=part.part_number, revision="A", views=[], dimensions=[],
                        svg_path="", pdf_path="", dxf_path="", confidence=r.operations[0].confidence),
    )
    fnds = links.findings(d, shop, carbon=False)
    assert any("multiple shop finishes" in item["message"] and item["fix"]["section"] == "finishes" for item in fnds)
