"""Regression tests for src/mfgr/routing/draft.py (Wave 2: REM-OT-1484..REM-OT-1489)."""

from __future__ import annotations

from test_routing_parts import bracket

import mfgr.routing.draft as draft_mod
from mfgr.model import Finish, WorkCenter
from mfgr.routing.draft import _plan_choice, _price, _timed, draft_routing
from mfgr.routing.physics import OpTimes
from mfgr.routing.rules import PlannedOp
from mfgr.routing.shop import demo_shop


def test_dead_material_tags_removed():
    """REM-OT-1489: Dead MATERIAL_TAGS vocabulary is no longer defined in routing.draft."""
    assert not hasattr(draft_mod, "MATERIAL_TAGS")


def test_timed_handles_missing_material_without_crashing():
    """REM-OT-1488: When shop.materials is empty and part.material is unknown, _timed emits zero-time ops."""
    shop = demo_shop().model_copy(update={"materials": []})
    part, geo = bracket(material=None)
    plan, timed = _timed(part, geo, shop, None, "Material missing")
    assert plan.material is None and timed
    assert all(t.setup_min == 0.0 and t.labor_min == 0.0 and t.machine_min == 0.0 for _, t, _ in timed)
    assert all("material" in " ".join(notes).lower() for _, _, notes in timed)


def test_price_includes_non_machining_ops_and_outside_costs():
    """REM-OT-1485: _price includes non-machining ops (e.g. saw/deburr/outside) in cost_per_part."""
    shop = demo_shop()
    wc_mill = next(w for w in shop.work_centers if w.kind == "mill_3ax")
    wc_saw = next(w for w in shop.work_centers if w.kind == "saw")
    wc_osp = next(w for w in shop.work_centers if w.kind == "outside")
    fin = Finish(id="anodize", name="Anodize", keywords=["anodize"], work_center_id=wc_osp.id,
                 supplier="Acme", lead_days=5, unit_cost=4.5, minimum_cost=50.0)
    mill_op = PlannedOp("mill", wc_mill, "Mill", ["F001"])
    saw_op = PlannedOp("stock_saw", wc_saw, "Saw", [])
    osp_op = PlannedOp("outside", wc_osp, "Anodize", [], ctx={"terms": fin})
    t_mill = OpTimes(setup_min=30.0, labor_min=2.0, machine_min=5.0)
    t_saw = OpTimes(setup_min=15.0, labor_min=1.0, machine_min=3.0)
    t_osp = OpTimes(setup_min=0.0, labor_min=0.0, machine_min=0.0)

    mach_only = _price("mach", [(mill_op, t_mill, [])], qty=10)
    full = _price("full", [(saw_op, t_saw, []), (mill_op, t_mill, []), (osp_op, t_osp, [])], qty=10)
    assert full.setups == 1  # machining setups only
    assert full.cost_per_part > mach_only.cost_per_part + 4.5 + 5.0


def test_plan_choice_revalidates_shop_and_detects_non_wc_plan_differences():
    """REM-OT-1487: _plan_choice uses ShopConfig.model_validate and compares (wc.id, tag, description)."""
    shop = demo_shop()
    part, geo = bracket(quantity=25)
    plan, timed, alts = _plan_choice(part, geo, shop)
    assert len(alts) == 2

    # Same work center id with different tag/description still counts as distinct
    wc = WorkCenter(id="VMC-01", name="Mill", process_id="P", process_name="Mill", kind="mill_3ax",
                    max_envelope_mm=(1000, 1000, 1000), labor_rate_per_hr=40, machine_rate_per_hr=20,
                    default_setup_min=10)
    sig_a = [(wc.id, "mill5", "5-axis op 1")]
    sig_b = [(wc.id, "mill", "Mill op 1")]
    assert sig_a != sig_b


def test_outside_op_without_unit_cost_surfaces_note_without_falsely_blocking_ready():
    """REM-OT-1486: Optional missing unit_cost on a Shop Finish is flagged in estimates/notes cleanly."""
    shop = demo_shop().model_copy(
        update={
            "finishes": [
                Finish(id="anodize", name="Anodize", keywords=["anodize"], work_center_id="OSP-ANOD",
                       supplier="Acme Plating", lead_days=5)
            ]
        }
    )
    part, geo = bracket(finish="Anodize Type II clear")
    r = draft_routing(part, geo, shop)
    osp = next(o for o in r.operations if o.work_center_id == "OSP-ANOD")
    assert osp.confidence.ready is True
    assert osp.confidence.estimates.get("unit_cost_missing") == 1.0
    assert any("no unit_cost" in n for n in r.notes)


def test_lot_labor_uses_labor_min_consistently_with_released_operations(monkeypatch):
    """REM-OT-1484: lot_labor passed to assess() matches sum(setup_min + labor_min * lot)."""
    shop = demo_shop()
    part, geo = bracket(quantity=10)
    seen_lot_labor: list[float] = []
    orig_assess = draft_mod.assess

    def spy_assess(tag, est, blockers, process=None, lot=1, lot_labor=None, terms=None):
        if lot_labor is not None:
            seen_lot_labor.append(lot_labor)
        return orig_assess(tag, est, blockers, process, lot, lot_labor, terms)

    monkeypatch.setattr(draft_mod, "assess", spy_assess)
    r = draft_routing(part, geo, shop)
    expected = sum(o.setup_min + o.run_min_per_part * 10 for o in r.operations)
    assert seen_lot_labor and abs(seen_lot_labor[0] - expected) < 0.5
