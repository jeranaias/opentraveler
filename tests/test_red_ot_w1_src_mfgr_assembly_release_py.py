"""Regression tests for src/mfgr/assembly/release.py (REM-OT-0406)."""

from __future__ import annotations

import json

import pytest

from mfgr.assembly import bom_io, checks, draft as D, example, release as rel
from mfgr.assembly.model import approval_hash


def _ready_draft():
    ebom = bom_io.load_bom(example.bom_csv().encode(), "bom.csv")
    shop = example.shop()
    bounds = {pn: m.bounds for pn, m in example.meshes().items()}
    steps = bom_io.load_sequence(json.dumps(example.sequence()))
    d, seeds = D.draft_assembly("asm_rel_wc", ebom, shop, bounds, steps=steps)
    D.refresh(d, shop, bounds, seeds)
    from mfgr.assembly import collide, feasibility, support

    ck = support.contacts_key(d)
    d.contacts = support.compute_contacts(d, example.meshes())
    d.collisions = collide.analyse(d, example.meshes(), contacts_key=ck, workers=1)
    d.feasibility = feasibility.analyse(d, example.meshes(), contacts_key=ck)
    D.refresh(d, shop, bounds, seeds)
    for q in d.questions:
        q.status = "answered"
    d.checks = checks.run_checks(d, shop)
    d.status = "approved"
    d.approved_by = "j.engineer"
    d.approved_at = "2026-01-01T00:00:00Z"
    d.approval_sha256 = approval_hash(d)
    return d, shop


class _BadEnsureBackend:
    def __init__(self, bad_wc_map):
        self._wc_map = bad_wc_map

    def ensure_shop(self, shop):
        return self._wc_map


@pytest.mark.parametrize(
    "bad_map",
    [
        {"ASM-BENCH": None},
        {"ASM-BENCH": {"id": "wc_1"}},
        {"": "wc_1"},
        ["not", "a", "dict"],
    ],
)
def test_release_rejects_malformed_wc_map_rem_ot_0406(bad_map) -> None:
    d, shop = _ready_draft()
    res = rel.release(d, _BadEnsureBackend(bad_map), shop)
    assert res.ok is False
    assert res.calls == 1
    assert res.error is not None
    assert "work-centre map" in res.error or "dict[str, str]" in res.error


def test_read_back_diff_rejects_invalid_wc_map_rem_ot_0406() -> None:
    d, shop = _ready_draft()
    p = rel.plan(d, shop)
    res = rel.AssemblyRelease(assembly_id=d.id, ok=True)
    with pytest.raises(ValueError, match="work-centre map"):
        rel.read_back_diff(d, object(), p, res, {"ASM-BENCH": None})  # type: ignore[arg-type]
