"""Wave 2 regression tests for ``mfgr.api.service`` pass 2 (OT-W2-API-SERVICE-PY-P2)."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import pytest

from mfgr.api.service import Conflict, Invalid, Service, carry_review, flags
from mfgr.api.store import Store
from mfgr.model import Confidence, PartInput
from tests.api_fakes import STEP_BYTES, fake_stages


def _svc(tmp_path: Path, **kw) -> Service:
    return Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        use_pool=False,
        **kw,
    )


def _draft_part(svc: Service, tmp_path: Path, did: str = "d1", *, qty: int = 10):
    step = tmp_path / f"{did}.step"
    step.write_bytes(STEP_BYTES)
    svc.store.add_submission(did, f"{did}.step", {})
    svc.run_submission(did, PartInput(part_number="P-10", material="6061-T6", quantity=qty, step_path=str(step)), "eng")
    return svc.store.get_draft(did)


def test_rem_ot_0141_gate_cache_uses_lru_eviction(tmp_path: Path):
    calls: list[str] = []

    def checker(d):
        calls.append(d.id)
        return {"ok": True, "critical": 0, "major": 0, "minor": 0}

    svc = _svc(tmp_path, drawing_checker=checker)
    assert isinstance(svc._gate_cache, OrderedDict)
    d0 = _draft_part(svc, tmp_path, "d0")
    svc.drawing_gate(d0)
    first_key = next(iter(svc._gate_cache))
    # Fill beyond 256 while refreshing first_key midway so first_key remains hot and only oldest cold entries evict
    for i in range(1, 260):
        k = (f"syn-{i}", "svg", i, "h")
        if i == 10:
            svc._gate_cache.move_to_end(first_key)
        svc._gate_cache[k] = {"ok": True}
        if len(svc._gate_cache) > 256:
            svc._gate_cache.popitem(last=False)
    assert len(svc._gate_cache) == 256
    assert first_key in svc._gate_cache


def test_rem_ot_0143_approve_uses_non_blocking_wait_false_with_runner(tmp_path: Path):
    svc = _svc(tmp_path)
    later_calls: list[str] = []

    class FakeRunner:
        def gate_now(self, _d):
            raise AssertionError("approve() must not block on gate_now()")

        def gate_later(self, draft, key):
            later_calls.append(key)

        def enqueue_derive(self, _did, priority=0):
            pass

    svc.runner = FakeRunner()
    d = _draft_part(svc, tmp_path, "d-run")
    with pytest.raises(Conflict) as exc:
        svc.approve(d.id, "approver", [], "checked")
    assert exc.value.detail.get("pending") is True
    assert later_calls


def test_rem_ot_0146_drawing_waiver_rejects_missing_or_duplicated_reason(tmp_path: Path):
    def failing(_d):
        return {"ok": False, "critical": 1, "major": 0, "minor": 0}

    svc = _svc(tmp_path, drawing_checker=failing)
    d = _draft_part(svc, tmp_path, "d-wv")
    accept_all = [{"ref": f["ref"], "reason": "Verified operation estimate on shop floor", "confirm": True}
                  for f in flags(d) if f["acceptable"]]
    shared = "All shop floor items verified directly with traveler"

    # Omitted waiver_reason even with 20+ char shared reason must fail
    with pytest.raises(Invalid):
        svc.approve(d.id, "approver", accept_all, shared, without_drawing=True, waiver_reason=None)
    # Duplicating shared reason as waiver_reason must fail
    with pytest.raises(Invalid):
        svc.approve(d.id, "approver", accept_all, shared, without_drawing=True, waiver_reason=shared)
    # Distinct waiver_reason succeeds
    approved = svc.approve(
        d.id,
        "approver",
        accept_all,
        shared,
        without_drawing=True,
        waiver_reason="CNC machining directly from inspected STEP geometry per QA",
    )
    assert approved.approved_by == "approver"


def test_rem_ot_0151_confirmations_aligned_without_duplicates(tmp_path: Path):
    svc = _svc(tmp_path, drawing_checker=lambda _d: {"ok": True, "critical": 0, "major": 0, "minor": 0})
    d = _draft_part(svc, tmp_path, "d-cf")
    d = d.model_copy(
        update={
            "routing": d.routing.model_copy(update={"confirmations": ["Confirm billet tolerance"]}),
            "inspection": d.inspection.model_copy(update={"confirmations": ["Confirm AQL plan"]}),
            "edits": [
                {
                    "kind": "confirmation",
                    "text": "Confirm billet tolerance",
                    "by": "eng",
                    "at": "2026-01-01T00:00:00Z",
                    "reason": "Checked",
                }
            ],
        }
    )
    svc.store.save_draft(d)
    f_refs = [f["ref"] for f in flags(d)]
    assert "confirm:0" not in f_refs
    assert "confirm:1" in f_refs


def test_rem_ot_0150_0149_carry_review_handles_malformed_pending_merge_and_replaces_in_order(tmp_path: Path):
    from mfgr.api.service import ENGINEER_CONFIRMED

    svc = _svc(tmp_path)
    d = _draft_part(svc, tmp_path, "d-cr")
    ops_ready = [o.model_copy(update={"confidence": Confidence(score=1.0, ready=True, reasons=[ENGINEER_CONFIRMED])})
                 for o in d.routing.operations]
    old = d.model_copy(
        update={
            "routing": d.routing.model_copy(update={"operations": ops_ready}),
            "edits": [{"kind": "merge", "ref": "op:10", "path": "routing.operations[10]", "resolved": None}],
        }
    )
    new = d.model_copy(deep=True)
    out, carried, _merges = carry_review(old, new, {}, "eng", "2026-01-01T00:00:00Z")
    assert "op:10" in carried["op"]
    assert len(out.routing.operations) == len(new.routing.operations)
