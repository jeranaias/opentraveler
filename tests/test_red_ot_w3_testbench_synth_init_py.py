"""Regression tests for testbench/synth/__init__.py (REM-OT-2551..2557)."""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.routing.shop import demo_shop  # noqa: E402
from testbench import synth  # noqa: E402


def test_shop_materials_matches_demo_shop_and_bbox_and_outside_op_guards():
    """REM-OT-2551, 2555, 2552, 2556: synced materials, strict bbox len=3, inspect lookup & outside op fields."""
    assert synth.SHOP_MATERIALS == {m.code for m in demo_shop().materials}
    assert "5052-H32" not in synth.SHOP_MATERIALS

    spec = {
        "description": "bad",
        "params": {},
        "bodies": 1,
        "bbox": {"min": [0, 0], "max": [10, 10, 10]},
        "features": type("_F", (), {"items": [], "counts": lambda self: {}})(),
        "operations": [{"seq": 10, "kind": "mill_3ax", "description": "m", "setup_axis": "+Z", "feature_ids": []}],
        "volume_mm3": 100.0,
        "stock": {"kind": "plate", "size_mm": [10, 10, 10]},
        "is_rotational": False,
        "is_sheet_metal": False,
        "sheet_thickness_mm": None,
    }
    with pytest.raises(ValueError, match="3D bbox"):
        synth.build_truth(0, 1, "plate", spec, random.Random(0))

    from testbench.synth.families import FAMILIES, FINISHES

    spec["bbox"]["min"] = [0, 0, 0]
    materials = FAMILIES["plate"][2]
    anodize_seed = None
    for s in range(100):
        t_rng = random.Random(s)
        _ = t_rng.choice(materials)
        _ = t_rng.choice([1, 5, 10, 25, 50, 100])
        fin = t_rng.choice(FINISHES)
        if fin and "anodize" in fin:
            anodize_seed = s
            break
    assert anodize_seed is not None
    # force outside finish on spec missing inspect op
    with pytest.raises(ValueError, match="no inspect operation"):
        synth.build_truth(0, 1, "plate", spec, random.Random(anodize_seed))

    # With inspect op present, outside op keeps canonical fields
    spec["operations"].append({"seq": 20, "kind": "inspect", "description": "insp", "setup_axis": None, "feature_ids": []})
    t = synth.build_truth(0, 1, "plate", spec, random.Random(anodize_seed))
    out_ops = [o for o in t["operations_expected"] if o["kind"] == "outside"]
    assert len(out_ops) == 1 and set(out_ops[0]) == set(spec["operations"][0])


def test_atomic_generate_and_filtered_load_truths(tmp_path):
    """REM-OT-2557, 2554, 2553: valid STEP/JSON written atomically; load_truths skips non-truth files."""
    t = synth.generate_one(0, 4, tmp_path)
    assert not list((tmp_path / "parts").glob("*.tmp*"))
    assert synth.step_path_for(tmp_path, t).exists()

    (tmp_path / "parts" / "random.json").write_text(json.dumps({"not": "truth"}), encoding="utf-8")
    (tmp_path / "parts" / "TB-BAD.json").write_text("{corrupt", encoding="utf-8")
    loaded = synth.load_truths(tmp_path)
    assert [x["part_id"] for x in loaded] == [t["part_id"]]
