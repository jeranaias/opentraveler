"""Shop-level facts come from the shop file, not a question per part: outside terms
(supplier, lead time) from the Finishes table, workholding from the shop's fixture rules,
the heat-treat process from its finishes. A part asks only when the shop has no answer."""

from __future__ import annotations

from test_routing_parts import bracket, shaft, v

from mfgr.model import Feature, FeatureKind, Finish, WorkholdingRule
from mfgr.routing import draft_routing
from mfgr.routing.shop import demo_shop
from mfgr.shopconf.links import fix_for


def _with(shop, **kw):
    return shop.model_copy(update=kw)


def _osp(r):
    return [o for o in r.operations if o.work_center_id.startswith("OSP-")]


# ---------------------------------------------------------------- outside terms

def test_outside_op_with_shop_supplier_and_lead_time_is_ready():
    shop = _with(demo_shop(), finishes=[Finish(id="anodize", name="Anodize", keywords=["anodize"],
                                               work_center_id="OSP-ANOD", supplier="Acme Plating",
                                               lead_days=5, unit_cost=4.5)])
    r = draft_routing(*bracket(finish="anodize type II black"), shop)
    (an,) = [o for o in _osp(r) if o.work_center_id == "OSP-ANOD"]
    assert an.confidence.ready and not an.confidence.reasons
    assert an.confidence.estimates["lead_days"] == 5 and an.confidence.estimates["unit_cost"] == 4.5


def test_outside_op_with_a_shop_finish_missing_terms_is_one_decision_naming_the_gap():
    shop = _with(demo_shop(), finishes=[Finish(id="anodize", name="Anodize", keywords=["anodize"],
                                               work_center_id="OSP-ANOD", supplier="Acme Plating")])
    r = draft_routing(*bracket(finish="anodize type II black"), shop)
    (an,) = [o for o in _osp(r) if o.work_center_id == "OSP-ANOD"]
    assert not an.confidence.ready
    assert an.confidence.reasons == ["purchasing: the shop's Anodize finish has no lead time: set it on the "
                                     "Shop page (finishes)"]
    fx = fix_for(an.confidence.reasons[0], shop, an.work_center_id)
    assert fx and fx["section"] == "finishes" and fx["row"] == "anodize"


def test_outside_op_with_no_shop_terms_asks_for_the_supplier():
    r = draft_routing(*bracket(finish="anodize type II black"), demo_shop())
    (an,) = [o for o in _osp(r) if o.work_center_id == "OSP-ANOD"]
    assert not an.confidence.ready and len(an.confidence.reasons) == 1
    assert an.confidence.reasons[0].startswith("purchasing: choose the supplier for")
    assert fix_for(an.confidence.reasons[0], demo_shop(), an.work_center_id) is not None


def test_two_finishes_on_one_outside_center_fall_back_to_the_centers_own_finish():
    """Stress relief names no finish keyword; on a heat-treat center that also carries a
    Q&T finish, the center's own finish (named as the center is) gives the terms."""
    from mfgr.routing.rules import PlannedOp, outside_terms

    shop = demo_shop()
    ht = next(w for w in shop.work_centers if w.id == "OSP-HT")
    fins = [Finish(id="heat_treat", name="Heat treat", keywords=["heat treat"], work_center_id="OSP-HT",
                   supplier="Heat Co", lead_days=5),
            Finish(id="qt", name="Quench and temper", keywords=["quench and temper"], work_center_id="OSP-HT",
                   supplier="Heat Co", lead_days=7)]
    shop = _with(shop, finishes=fins)
    op = PlannedOp("outside", ht, "Outside processing: stress relieve after welding, before machining")
    assert outside_terms(shop, op).id == "heat_treat"
    op = PlannedOp("outside", ht, "Outside processing: Quench and temper, quench and temper to 28-32HRC")
    assert outside_terms(shop, op).id == "qt"


# ---------------------------------------------------------------- workholding

def _flip_part():
    """The bracket with a profile that has no parallel flats: op 2 holds the machined profile."""
    part, geo = bracket()
    prof = Feature(id="F099", kind=FeatureKind.outer_profile, axis=v(0, 0, 1), location=v(50, 30, 10),
                   params={"length": 320.0, "depth": 20.0, "clamp_flats": 0.0})
    return part, geo.model_copy(update={"features": [*geo.features, prof]})


def _three_axis_shop(**kw):
    shop = demo_shop()
    return _with(shop, work_centers=[w for w in shop.work_centers if w.kind != "mill_5ax"], **kw)


def _flip(r):
    return next(o for o in r.operations if "(flip)" in o.description)


def test_flip_on_the_profile_without_a_shop_rule_asks_for_the_workholding():
    op2 = _flip(draft_routing(*_flip_part(), _three_axis_shop()))
    assert not op2.confidence.ready and any("confirm workholding" in x for x in op2.confidence.reasons)


def test_flip_on_the_profile_uses_the_shop_fixture_rule():
    rule = WorkholdingRule(setup="flip", fixture="soft jaws", max_part_mm=150)
    op2 = _flip(draft_routing(*_flip_part(), _three_axis_shop(workholding=[rule])))
    assert "soft jaws" in op2.description
    assert not any("workholding" in x for x in op2.confidence.reasons), op2.confidence.reasons
    # a rule for smaller parts does not answer for this one
    small = WorkholdingRule(setup="flip", fixture="soft jaws", max_part_mm=50)
    op2 = _flip(draft_routing(*_flip_part(), _three_axis_shop(workholding=[small])))
    assert any("confirm workholding" in x for x in op2.confidence.reasons)


def test_five_axis_setup_uses_the_shop_fixture_rule():
    shop = demo_shop()
    shop = _with(shop, rules=[x for x in shop.rules if x != "price_setup_plans"])
    five = next(o for o in draft_routing(*bracket(), shop).operations if o.work_center_id.startswith("5AX"))
    assert any("confirm the fixture" in x for x in five.confidence.reasons)
    rule = WorkholdingRule(setup="five_axis", fixture="dovetail fixture plate")
    five = next(o for o in draft_routing(*bracket(), _with(shop, workholding=[rule])).operations
                if o.work_center_id.startswith("5AX"))
    assert "dovetail fixture plate" in five.description
    assert not any("fixture" in x for x in five.confidence.reasons), five.confidence.reasons


# ---------------------------------------------------------------- heat treat

def test_quench_and_temper_with_a_shop_heat_treat_process_is_ready():
    shop = _with(demo_shop(), finishes=[Finish(id="qt", name="Quench and temper", keywords=["quench and temper"],
                                               work_center_id="OSP-HT", supplier="Heat Co", lead_days=7)])
    r = draft_routing(*shaft(material="42CrMo4 Q&T 28-32 HRC"), shop)
    (ht,) = [o for o in _osp(r) if o.work_center_id == "OSP-HT"]
    assert "Quench and temper" in ht.description and "28-32HRC" in ht.description
    assert ht.confidence.ready and not ht.confidence.reasons


def test_quench_and_temper_without_a_shop_process_is_one_decision():
    r = draft_routing(*shaft(material="42CrMo4 Q&T 28-32 HRC"), demo_shop())
    (ht,) = [o for o in _osp(r) if o.work_center_id == "OSP-HT"]
    assert not ht.confidence.ready
    assert any("pre-hardened" in x for x in ht.confidence.reasons)
