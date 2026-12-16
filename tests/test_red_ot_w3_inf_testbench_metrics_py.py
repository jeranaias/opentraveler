"""Regression tests for testbench/metrics.py (REM-OT-2507..2514)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench import metrics as M  # noqa: E402


def test_bipartite_matching_avoids_order_dependence_and_bbox_shape_guard():
    """REM-OT-2507, 2513, 2514: maximum bipartite match beats greedy scan; bbox length mismatch flagged."""
    # t0 fits g0 or g1; t1 ONLY fits g0. Greedy leaves t1 unmatched; bipartite matches both!
    t0 = {"id": "T0", "kind": "slot", "axis": {"x": 0, "y": 0, "z": 1}, "location": None, "params": {"width": 10.0}}
    t1 = {"id": "T1", "kind": "pocket", "axis": {"x": 0, "y": 0, "z": 1}, "location": None, "params": {"length": 10.0, "width": 10.0}}
    g0 = {"id": "F0", "kind": "pocket", "axis": {"x": 0, "y": 0, "z": 1}, "location": None, "params": {"length": 10.0, "width": 10.0}}
    g1 = {"id": "F1", "kind": "slot", "axis": {"x": 0, "y": 0, "z": 1}, "location": None, "params": {"width": 10.0}}
    truth = {
        "features": [t0, t1],
        "stock": {"kind": "plate"},
        "is_sheet_metal": False,
        "bbox_size": [100.0, 50.0],  # malformed 2D bbox_size
    }
    geo = {
        "features": [g0, g1],
        "stock": "plate",
        "is_sheet_metal": False,
        "bbox": {"min": {"x": 0, "y": 0, "z": 0}, "max": {"x": 100, "y": 50, "z": 10}},
    }
    s = M.score_features(truth, geo)
    assert s["matched"] == 2 and s["recall"] == 1.0 and s["precision"] == 1.0
    assert s["bbox_ok"] is False and s["bbox_error"] == "bbox_shape_mismatch"
    fmap = M.map_features(truth, geo)
    assert fmap == {"F0": t1, "F1": t0}
    src = Path(M.__file__).read_text(encoding="utf-8")
    assert src.count("import re") == 1 and src.index("import re") < src.index("def ")


def test_true_values_whitelist_and_weldment_planes_and_non_circular_measure_truth():
    """REM-OT-2508, 2511, 2512, 2510: non-dim params skipped; weldment safe; measure unit + unbiased selection."""
    t = {
        "family": "weldment",
        "params": {"style": "T", "t_upright": 6.0},  # missing L and t_base
        "characteristics_expected": [],
        "features": [{"id": "T1", "kind": "through_hole", "axis": {"x": 0, "y": 0, "z": 1},
                      "location": {"x": 20.0, "y": 15.0, "z": 10.0},
                      "params": {"diameter": 8.0, "removed_mm3": 1234.0, "count": 7}}],
        "bbox": {"min": [0.0, 0.0, 0.0], "max": [100.0, 80.0, 10.0]},
    }
    assert M._family_planes(t, 0) == [] and M._family_planes(t, 2) == []
    tv = M._true_values(t)
    assert (1234.0, "mm") not in tv and (7.0, "mm") not in tv

    geo = {"features": [
        {"id": "F1", "kind": "through_hole", "axis": {"x": 0, "y": 0, "z": 1}, "location": {"x": 20.0, "y": 15.0, "z": 10.0}, "params": {"diameter": 8.0}},
        {"id": "F2", "kind": "through_hole", "axis": {"x": 0, "y": 0, "z": 1}, "location": {"x": 80.0, "y": 15.0, "z": 10.0}, "params": {"diameter": 8.0}},
    ]}
    t["features"].append({
        "id": "T2", "kind": "through_hole", "axis": {"x": 0, "y": 0, "z": 1},
        "location": {"x": 80.0, "y": 15.0, "z": 10.0}, "params": {"diameter": 8.0},
    })
    plan_unit_bad = {
        "characteristics": [{
            "id": "C1", "description": "Hole dia", "nominal": 8.0, "unit": "deg",
            "confidence": {"ready": True},
            "measure": {"quantity": "size", "what": "diameter", "feature_ids": ["F1"]},
        }],
        "datums": [],
    }
    assert len(M.score_inspection(t, plan_unit_bad, geo)["escapes"]) == 1

    # Pattern without 'scope=pattern' or 'first' resolves to centre (50.0), so guessing 20.0 escapes!
    plan_pattern_escape = {
        "characteristics": [{
            "id": "C2", "description": "Pattern X", "nominal": 20.0, "unit": "mm",
            "confidence": {"ready": True},
            "measure": {"quantity": "location", "what": "offset", "from_face": "-x", "direction": "x", "feature_ids": ["F1", "F2"]},
        }],
        "datums": [],
    }
    assert len(M.score_inspection(t, plan_pattern_escape, geo)["escapes"]) == 1


def test_drawing_numbers_strip_tolerances_counts_threads_and_tags():
    """REM-OT-2509: tolerances, pattern counts, threads, feature IDs do not satisfy missing dims."""
    assert M._numbers("9.5 ±0.1") == [9.5]
    assert M._numbers("4X Ø12 THRU ON F003 AXIS M8x1.25") == [12.0]
    truth = {"drawing_required_dims": [{"label": "Dia", "nominal": 8.0, "unit": "mm"}]}
    drawing = {"dimensions": [{"text": "8X Ø10 +0.1/-0.05 M8x1.25"}], "confidence": {"ready": True}}
    res = M.score_drawing(truth, drawing)
    assert res["coverage"] == 0.0 and len(res["escapes"]) == 1
