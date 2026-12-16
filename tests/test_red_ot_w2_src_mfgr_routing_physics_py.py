"""Regression tests for src/mfgr/routing/physics.py."""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.model import (  # noqa: E402
    BBox,
    Feature,
    FeatureKind,
    PartGeometry,
    PartInput,
    StockKind,
    Tolerance,
    Vec3,
)
from mfgr.routing import physics as ph  # noqa: E402
from mfgr.routing.rules import PlannedOp  # noqa: E402
from mfgr.routing.shop import demo_shop  # noqa: E402


def _base_geo(feats: list[Feature], removed: float = 50000.0) -> PartGeometry:
    return PartGeometry(
        source_file="part.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=100, y=80, z=40)),
        volume_mm3=200000.0,
        surface_area_mm2=25000.0,
        face_count=12,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.bar_rect,
        stock_size_mm=(106.0, 86.0, 44.0),
        removed_volume_mm3=removed,
        features=feats,
    )


def _part(qty: int = 10) -> PartInput:
    return PartInput(part_number="PH-1", revision="A", description="Test", material="AL6061-T6", quantity=qty)


def test_negative_tap_drill_and_zero_tolerance_band_and_long_pocket_notes():
    """REM-OT-1492, REM-OT-1495, REM-OT-1493: clamps invalid tap drill, drops zero half_band, notes huge roughing."""
    shop = demo_shop()
    vmc = next(w for w in shop.work_centers if w.id == "VMC-01")
    mat = next(m for m in shop.materials if m.code == "SS316")
    bad_thread = Feature(
        id="T1", kind=FeatureKind.threaded_hole, face_ids=[1],
        params={"diameter": 4.0, "pitch": 5.0, "depth": 10.0},
        tolerance=Tolerance(plus=0.0, minus=0.0, source="pmi"),
    )
    good_hole = Feature(
        id="H_OK", kind=FeatureKind.through_hole, face_ids=[3],
        params={"diameter": 10.0, "depth": 10.0},
        tolerance=Tolerance(plus=0.5, minus=0.5, source="pmi"),
    )
    huge_pocket = Feature(
        id="P1", kind=FeatureKind.pocket, face_ids=[2],
        params={"length": 400.0, "width": 300.0, "depth": 100.0, "volume": 12000000.0},
    )
    geo = _base_geo([bad_thread, good_hole, huge_pocket])
    tools = ph.feature_tools(geo, bad_thread, lathe=False)
    assert "drill_2.00" in tools

    op = PlannedOp("mill", vmc, "Mill", ["T1", "H_OK", "P1"])
    times, notes = ph.op_times(op, _part(5), geo, mat)
    assert times.features["tightest_half_band"] == 0.5  # zero band excluded in favor of genuine 0.5 band
    assert any("tap drill diameter" in n and "clamped" in n for n in notes)
    assert any("zero tolerance band; excluded" in n for n in notes)
    assert any("estimated roughing time" in n for n in notes)


def test_feature_volume_caching_manual_zero_machine_and_omit_unknown_qty(monkeypatch):
    """REM-OT-1496, REM-OT-1494, REM-OT-1491: caches feature volume, zeroes manual machine_min directly, omits NaN qty."""
    shop = demo_shop()
    vmc = next(w for w in shop.work_centers if w.id == "VMC-01")
    deb = next(w for w in shop.work_centers if w.kind == "deburr")
    mat = next(m for m in shop.materials if m.code == "AL6061-T6")
    pkt = Feature(id="P1", kind=FeatureKind.pocket, params={"length": 20.0, "width": 10.0, "depth": 5.0})
    geo = _base_geo([pkt], removed=20000.0)

    ph._FVOL_CACHE.clear()
    calls = [0]
    orig_fv = ph.feature_volume

    def spy_fv(g, f):
        calls[0] += 1
        return orig_fv(g, f)

    monkeypatch.setattr(ph, "feature_volume", spy_fv)
    op_mill = PlannedOp("mill", vmc, "Mill", ["P1"], ctx={"bulk_share": 0.5})
    ph.op_times(op_mill, _part(4), geo, mat)
    assert calls[0] == 1
    ph.op_times(op_mill, _part(4), geo, mat)
    assert calls[0] == 1  # second call reused _FVOL_CACHE

    # Manual op helper sets machine_min == 0.0 directly and omits unknown quantity (qty=0) instead of NaN
    op_deb = PlannedOp("deburr", deb, "Deburr", ["P1"])
    t_raw = ph._deburr(op_deb, geo)
    assert t_raw.machine_min == 0.0
    t_manual, _ = ph.op_times(op_deb, _part(0), geo, mat)
    assert t_manual.machine_min == 0.0
    assert "quantity" not in t_manual.features
    assert all(math.isfinite(v) for v in t_manual.features.values())
