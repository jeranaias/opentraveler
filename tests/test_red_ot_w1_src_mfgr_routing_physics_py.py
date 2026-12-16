"""Regression tests for src/mfgr/routing/physics.py (REM-OT-1490)."""

from __future__ import annotations

import math

from test_routing_parts import bracket, shaft, sheet_bracket

from mfgr.routing import draft_routing
from mfgr.routing.physics import _p
from mfgr.routing.shop import demo_shop


def test_p_preserves_positive_guard_against_zero_or_nonfinite():
    """REM-OT-1490: _p continues rejecting zero/negative/non-finite params to avoid div-by-zero."""
    part, geo = bracket()
    zero_hole = geo.features[1].model_copy(update={"params": {"diameter": 0.0, "depth": -2.0}})
    nan_hole = geo.features[1].model_copy(update={"params": {"diameter": math.nan}})
    assert _p(zero_hole, "diameter") is None
    assert _p(zero_hole, "depth") is None
    assert _p(nan_hole, "diameter") is None


def test_zero_diameter_and_degenerate_params_are_explicitly_flagged():
    """REM-OT-1490: zero-valued params never pass silently in machining or laser routing."""
    shop = demo_shop()

    # 1. Machined hole with diameter=0.0
    part_b, geo_b = bracket()
    feats_b = [
        f.model_copy(update={"params": {**f.params, "diameter": 0.0}}) if f.id == "F002" else f
        for f in geo_b.features
    ]
    r_b = draft_routing(part_b, geo_b.model_copy(update={"features": feats_b}), shop)
    mill_b = next(o for o in r_b.operations if "F002" in o.feature_ids)
    assert not mill_b.confidence.ready
    assert any("F002" in x and "degenerate hole diameter" in x for x in mill_b.confidence.reasons)

    # 2. Turned shaft with diameter=0.0
    part_s, geo_s = shaft()
    feats_s = [
        f.model_copy(update={"params": {**f.params, "diameter": 0.0}}) if f.id == "F002" else f
        for f in geo_s.features
    ]
    r_s = draft_routing(part_s, geo_s.model_copy(update={"features": feats_s}), shop)
    lathe = next(o for o in r_s.operations if "F002" in o.feature_ids)
    assert not lathe.confidence.ready
    assert any("F002" in x and "degenerate turned diameter" in x for x in lathe.confidence.reasons)

    # 3. Sheet metal laser hole with diameter=0.0 (previously completely silent!)
    part_sh, geo_sh = sheet_bracket()
    feats_sh = [
        f.model_copy(update={"params": {"diameter": 0.0}}) if f.id == "F002" else f
        for f in geo_sh.features
    ]
    r_sh = draft_routing(part_sh, geo_sh.model_copy(update={"features": feats_sh}), shop)
    laser = next(o for o in r_sh.operations if o.work_center_id.startswith("LASER"))
    assert not laser.confidence.ready
    assert any("F002" in x and "degenerate laser hole diameter" in x for x in laser.confidence.reasons)

    # 4. Pocket with zero corner radius
    feats_p = [
        f.model_copy(update={"params": {**f.params, "radius": 0.0}}) if f.id == "F005" else f
        for f in geo_b.features
    ]
    r_p = draft_routing(part_b, geo_b.model_copy(update={"features": feats_p}), shop)
    mill_p = next(o for o in r_p.operations if "F005" in o.feature_ids)
    assert not mill_p.confidence.ready
    assert any("F005" in x and "non-positive corner radius" in x for x in mill_p.confidence.reasons)
