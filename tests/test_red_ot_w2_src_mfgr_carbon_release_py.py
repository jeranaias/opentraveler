"""Regression tests for src/mfgr/carbon/release.py (Wave 2: REM-OT-0577..REM-OT-0580)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import release as rel_mod  # noqa: E402
from mfgr.carbon.release import at_carbon_precision, diff, release  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop, signed  # noqa: E402


def test_at_carbon_precision_uses_half_up_rounding():
    """REM-OT-0580: Operation times round half-up (matching DB NUMERIC(.., 2)), not half-to-even."""
    d = draft("REL-HALFUP", n_ops=1, n_chars=0)
    op = d.routing.operations[0].model_copy(
        update={
            "setup_min": 2.675,  # half-to-even gives 2.67 in float, half-up gives 2.68
            "run_min_per_part": 1.005,
            "machine_min_per_part": 0.125,
        }
    )
    d = signed(d.model_copy(update={"routing": d.routing.model_copy(update={"operations": [op]})}))
    rounded = at_carbon_precision(d).routing.operations[0]
    assert rounded.setup_min == 2.68
    assert rounded.run_min_per_part == 1.01
    assert rounded.machine_min_per_part == 0.13


def test_diff_calls_diff_readback_once_and_normalizes_seq_types(monkeypatch):
    """REM-OT-0579: diff() evaluates diff_readback once and compares coerced integer seqs."""
    d = draft("REL-SEQ", n_ops=2, n_chars=0)
    calls = 0
    orig = rel_mod.diff_readback

    def counted(dr, rb, wcm):
        nonlocal calls
        calls += 1
        return orig(dr, rb, wcm)

    monkeypatch.setattr(rel_mod, "diff_readback", counted)
    wc_map = {o.work_center_id: o.work_center_id for o in d.routing.operations}
    wc_map.update({f"process:{o.process_id}": o.process_id for o in d.routing.operations})
    rb = {
        "make_method_id": "mm-1",
        "operations": [
            {
                "seq": str(o.seq),
                "work_center_id": o.work_center_id,
                "process_id": o.process_id,
                "description": o.description,
                "setup_min": o.setup_min,
                "run_min_per_part": o.run_min_per_part,
                "machine_min_per_part": o.machine_min_per_part,
            }
            for o in sorted(d.routing.operations, key=lambda x: x.seq)
        ],
        "characteristics": [],
    }
    assert diff(d, rb, wc_map) == []
    assert calls == 1


def test_stale_backend_warnings_are_cleared_across_releases():
    """REM-OT-0578: Prior release backend.warnings do not leak into subsequent releases."""
    d = draft("REL-WARN", n_ops=1, n_chars=0)

    class _Backend:
        mapping = None

        def __init__(self) -> None:
            self.warnings = ["stale warning from earlier release"]

        def ensure_shop(self, _shop):
            raise RuntimeError("stop early before ensure_shop finishes")

        def upsert_part(self, _part):
            return "item-1"

        def draft_make_method(self, _item_id):
            return "mm-1"

        def replace_operations(self, _mm_id, _ops, _wc_map):
            return []

        def replace_inspection_plan(self, _item_id, _chars):
            return "ip-1"

        def activate(self, _mm_id, _plan_id):
            return None

        def read_back(self, _item_id):
            return {}

    be = _Backend()
    res = release(d, be, shop())  # type: ignore[arg-type]
    assert not res.ok
    assert "stale warning from earlier release" not in res.warnings


def test_mid_sequence_failure_preserves_created_ids_and_reports_partial_state():
    """REM-OT-0577: Failure after draft_make_method/replace_inspection_plan keeps partial ids and flags state."""
    d = draft("REL-PARTIAL", n_ops=1, n_chars=1)

    class _PartialBackend:
        mapping = None
        warnings: list[str] = []

        def ensure_shop(self, _shop):
            return {"wc_saw": "wc_saw", "process:p_saw": "p_saw"}

        def upsert_part(self, _part):
            return "item-partial"

        def draft_make_method(self, _item_id):
            return "mm-draft-7"

        def replace_inspection_plan(self, _item_id, _chars):
            return "ip-draft-9"

        def replace_operations(self, _mm_id, _ops, _wc_map):
            raise RuntimeError("network dropped")

        def activate(self, _mm_id, _plan_id):
            return None

        def read_back(self, _item_id):
            return {"make_method_id": None, "operations": [], "characteristics": []}

    res = release(d, _PartialBackend(), shop())  # type: ignore[arg-type]
    assert not res.ok
    assert res.carbon_item_id == "item-partial"
    assert res.carbon_make_method_id == "mm-draft-7"
    assert res.carbon_inspection_plan_id == "ip-draft-9"
    assert any("partial_state" in w for w in res.warnings)
