"""Regression tests for src/mfgr/routing/rules.py."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.model import (  # noqa: E402
    BBox,
    Feature,
    FeatureKind,
    Member,
    PartGeometry,
    PartInput,
    Requirement,
    StockKind,
    Vec3,
)
from mfgr.routing import rules as rl  # noqa: E402
from mfgr.routing.shop import demo_shop  # noqa: E402


def test_parse_finish_preserves_spec_process_attachment_across_slash():
    """REM-OT-1500: slash delimiter preserves spec-implied process in either order."""
    p1 = rl.parse_finish("MIL-A-8625 Type II / Anodize")
    p2 = rl.parse_finish("Anodize / MIL-A-8625 Type II")
    assert p1["anodize"] is True and p2["anodize"] is True


def test_single_body_doubts_skips_inferred_stock_and_axis_tie_is_deterministic():
    """REM-OT-1498 & REM-OT-1499: zero stock fallback skips removal doubt; equal part dims pair deterministically."""
    geo_no_stock = PartGeometry(
        source_file="blk.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=50, y=50, z=20)),
        volume_mm3=10000.0,
        surface_area_mm2=8000.0,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(0.0, 0.0, 0.0),
        removed_volume_mm3=999999.0,
        features=[],
    )
    part = PartInput(part_number="R1", revision="A", description="Bracket", material="AL6061-T6", quantity=1)
    assert not any("machining would remove" in d for d in rl.single_body_doubts(part, geo_no_stock))

    geo_sq = geo_no_stock.model_copy(update={"stock_size_mm": (56.0, 56.0, 22.0)})
    assert rl._stock_dim_for_axis(geo_sq, 0) == 56.0
    assert rl._stock_dim_for_axis(geo_sq, 1) == 56.0
    assert rl._stock_dim_for_axis(geo_sq, 2) == 22.0


def test_plan_setups_skips_empty_op1_when_no_primary_features_and_no_bulk():
    """REM-OT-1497: skips empty primary mill op when no features on op1 and need_bulk=False."""
    shop = demo_shop()
    back_hole = Feature(
        id="H_BACK", kind=FeatureKind.blind_hole, face_ids=[2],
        params={"diameter": 8.0, "depth": 10.0},
        axis=Vec3(x=0.0, y=0.0, z=-1.0),
    )
    geo = PartGeometry(
        source_file="back.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=20)),
        volume_mm3=99000.0,
        surface_area_mm2=16000.0,
        face_count=8,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(100.0, 50.0, 20.0),
        removed_volume_mm3=0.0,
        features=[back_hole],
    )
    setups, _ = rl.plan_setups(
        geo, shop, [back_hole], True,
        lambda r: r in shop.rules,
        lambda k, d, w: next(wc for wc in shop.work_centers if wc.kind == k),
        [], [], (100.0, 50.0, 20.0),
    )
    assert len(setups) == 1 and setups[0].feature_ids == ["H_BACK"]


def test_empty_material_and_missing_qt_and_multibody_rule_gating_and_postweld_rewrite():
    """REM-OT-1503, REM-OT-1511, REM-OT-1509, REM-OT-1508: material fallback, rule gating, QT blocker, safe post-weld rewrite."""
    shop = demo_shop()
    mat = next(m for m in shop.materials if m.code == "AL6061-T6")

    # 1. Empty material list + missing QT furnace blocker
    empty_shop = shop.model_copy(update={"materials": [], "finishes": [], "work_centers": [
        w for w in shop.work_centers if w.id != "OSP-HT" and "heat" not in w.name.lower()
    ]})
    part_qt = PartInput(
        part_number="QT-1", revision="A", description="Block", material="4140 Q&T 45 HRC", quantity=1,
        requirements=[Requirement(feature="Core", requirement="Heat treat 45 HRC", nominal=45.0, plus=2.0, minus=2.0)],
    )
    geo_blk = PartGeometry(
        source_file="blk.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=50, y=40, z=20)),
        volume_mm3=40000.0, surface_area_mm2=7600.0, face_count=6,
        is_rotational=False, is_sheet_metal=False, stock=StockKind.plate,
        stock_size_mm=(56.0, 46.0, 22.0), removed_volume_mm3=16000.0, features=[],
    )
    plan_empty = rl.plan_operations(part_qt, geo_blk, empty_shop, None, None)
    assert any("Shop material list is empty" in q for q in plan_empty.questions)
    assert any("routing incomplete: no work center for heat treat" in b for b in plan_empty.global_blockers)

    # 2. Multi-body rule gating when cutting/fab rules disabled vs enabled
    disabled_shop = shop.model_copy(update={"rules": ["final_inspect", "pack"]})
    members = [
        Member(index=0, kind="plate", bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=10)),
               volume_mm3=50000.0, thickness_mm=10.0),
        Member(index=1, kind="bar", bbox=BBox(min=Vec3(x=0, y=0, z=10), max=Vec3(x=20, y=20, z=60)),
               volume_mm3=20000.0, thickness_mm=20.0),
    ]
    geo_mb = PartGeometry(
        source_file="weld.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=50, z=60)),
        volume_mm3=70000.0, surface_area_mm2=25000.0, face_count=12,
        is_rotational=False, is_sheet_metal=False, stock=StockKind.bar_rect,
        stock_size_mm=(106.0, 56.0, 62.0), removed_volume_mm3=1000.0, features=[], bodies=2, members=members,
    )
    part_mb = PartInput(part_number="W-1", revision="A", description="Frame", material="AL6061-T6", quantity=1)
    plan_mb = rl.plan_operations(part_mb, geo_mb, disabled_shop, mat, None)
    tags = [o.tag for o in plan_mb.ops]
    assert "laser" not in tags and "stock_saw" not in tags and "weld" not in tags
    assert any("'sheet_laser_brake' is disabled" in b for b in plan_mb.global_blockers)
    assert any("'weld' is disabled" in b for b in plan_mb.global_blockers)

    # 3. Fused weldment post-weld milling rewrite handles missing workholding without 'None'
    gusset = Feature(id="G1", kind=FeatureKind.gusset, face_ids=[1], params={"thickness": 8.0})
    hole = Feature(id="H1", kind=FeatureKind.through_hole, face_ids=[2], params={"diameter": 10.0, "depth": 10.0},
                   axis=Vec3(x=0.0, y=0.0, z=1.0))
    geo_fused = PartGeometry(
        source_file="fused.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=80, z=40)),
        volume_mm3=80000.0, surface_area_mm2=22000.0, face_count=16,
        is_rotational=False, is_sheet_metal=False, stock=StockKind.plate,
        stock_size_mm=(106.0, 86.0, 44.0), removed_volume_mm3=20000.0,
        features=[gusset, hole],
    )
    part_pw = PartInput(
        part_number="FW-1", revision="A", description="Weldment", material="AL6061-T6", quantity=1,
        requirements=[Requirement(feature="10 mm bore after weld", requirement="ream", nominal=10.0, plus=0.02, minus=0.02)],
    )
    plan_pw = rl.plan_operations(part_pw, geo_fused, shop, mat, None)
    mill_ops = [o for o in plan_pw.ops if o.tag in ("mill", "mill5")]
    assert mill_ops and all("None" not in o.description and o.description.startswith("Post-weld ") for o in mill_ops)
