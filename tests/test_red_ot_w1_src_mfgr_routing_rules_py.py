"""Regression tests for src/mfgr/routing/rules.py (REM-OT-1504, REM-OT-1506, REM-OT-1507)."""

from __future__ import annotations

from test_routing_parts import v

from mfgr.model import BBox, Feature, FeatureKind, PartGeometry, PartInput, StockKind
from mfgr.routing import draft_routing
from mfgr.routing.shop import demo_shop

K = FeatureKind


def _fused_weldment(*, gusset_params: dict | None = None, finish: str = "none",
                    stock_size: tuple[float, float, float] = (200.0, 100.0, 120.0)):
    gus_p = {"thickness": 8.0} if gusset_params is None else gusset_params
    feats = [
        Feature(id="F001", kind=K.gusset, axis=v(0, 0, 1), params=gus_p, location=v(50, 50, 10)),
        Feature(id="F002", kind=K.through_hole, axis=v(0, 0, 1), params={"diameter": 10.0, "depth": 8.0},
                location=v(150, 50, 8)),
    ]
    geo = PartGeometry(
        source_file="fused_wld.step",
        bbox=BBox(min=v(0, 0, 0), max=v(*stock_size)),
        volume_mm3=250_000.0,
        surface_area_mm2=60_000.0,
        face_count=20,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=stock_size,
        removed_volume_mm3=100_000.0,
        features=feats,
        bodies=1,
    )
    part = PartInput(
        part_number="FW-100",
        material="A36",
        quantity=10,
        finish=finish,
        step_path="fused_wld.step",
    )
    return part, geo


def test_fused_weldment_gusset_without_leg_keys_does_not_crash():
    """REM-OT-1504: gusset missing leg_* keys uses default=0.0 instead of crashing max()."""
    shop = demo_shop()
    part, geo = _fused_weldment(gusset_params={"thickness": 8.0, "leg_1_end": 12.0})
    r = draft_routing(part, geo, shop)
    weld = next(o for o in r.operations if o.work_center_id.startswith("WELD"))
    assert weld.machine_min_per_part > 0
    assert any("weld length unknown" in reason for reason in weld.confidence.reasons)


def test_fused_weldment_unusable_cut_cells_adds_question_and_blocker():
    """REM-OT-1506: when neither laser nor saw fits/exists, route raises a question and global blocker."""
    base_shop = demo_shop()
    no_cut_shop = base_shop.model_copy(
        update={"work_centers": [w for w in base_shop.work_centers if w.kind not in ("laser", "saw")]}
    )
    part, geo = _fused_weldment(gusset_params={"thickness": 8.0, "leg_a": 40.0})
    r = draft_routing(part, geo, no_cut_shop)
    assert any("cutting the weldment plates" in q for q in r.questions)
    assert r.operations and all(not o.confidence.ready for o in r.operations)
    assert all(any("cutting the weldment plates" in reason for reason in o.confidence.reasons)
               for o in r.operations)

    # Also test oversize blank where both laser and saw exist but neither fits the part
    huge_part, huge_geo = _fused_weldment(
        gusset_params={"thickness": 8.0, "leg_a": 40.0},
        stock_size=(5000.0, 2500.0, 120.0),
    )
    r_huge = draft_routing(huge_part, huge_geo, base_shop)
    assert any("does not fit" in q and "cutting the weldment plates" in q for q in r_huge.questions)
    assert all(not o.confidence.ready for o in r_huge.operations)


def test_fused_weldment_stress_relief_without_fitting_ht_adds_question_and_blocker():
    """REM-OT-1507: missing or undersized heat-treat center blocks routing instead of dropping stress relief."""
    base_shop = demo_shop()
    no_ht_shop = base_shop.model_copy(
        update={"work_centers": [w for w in base_shop.work_centers if w.id != "OSP-HT"]}
    )
    part, geo = _fused_weldment(gusset_params={"thickness": 8.0, "leg_a": 40.0}, finish="stress relieve after weld")
    r = draft_routing(part, geo, no_ht_shop)
    assert any("Stress relief" in q for q in r.questions)
    assert r.operations and all(not o.confidence.ready for o in r.operations)
    assert all(any("post-weld stress relief" in reason for reason in o.confidence.reasons)
               for o in r.operations)
