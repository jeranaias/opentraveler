"""Wave 2 regression tests for src/mfgr/assembly/release.py (OT-W2-ASSEMBLY-RELEASE-PY)."""

from __future__ import annotations

import json

from mfgr.assembly import bom_io, checks, collide, draft as D, example, feasibility, release as rel, support
from mfgr.assembly.model import InspectionPoint, approval_hash


def _approved_draft():
    ebom = bom_io.load_bom(example.bom_csv().encode(), "bom.csv")
    shop = example.shop()
    bounds = {pn: m.bounds for pn, m in example.meshes().items()}
    steps = bom_io.load_sequence(json.dumps(example.sequence()))
    d, seeds = D.draft_assembly("asm_rel_w2", ebom, shop, bounds, steps=steps)
    D.refresh(d, shop, bounds, seeds)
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


def test_plan_preserves_custom_characteristic_units_rem_ot_0409() -> None:
    d, shop = _approved_draft()
    op = d.ordered_ops()[0]
    op.inspection = [
        InspectionPoint(id="IP-DEG", characteristic="Angle", nominal=90.0, plus=0.5, minus=0.5, unit="deg"),
        InspectionPoint(id="IP-KG", characteristic="Mass visual", unit="kg"),
        InspectionPoint(id="IP-TRQ", characteristic="Torque", nominal=12.0, plus=1.0, minus=1.0, unit="N.m"),
        InspectionPoint(id="IP-MM", characteristic="Gap", nominal=1.0, plus=0.1, minus=0.1, unit=None),
        InspectionPoint(id="IP-EA", characteristic="Visual clip", unit=None),
    ]
    p = rel.plan(d, shop)
    units = {c.id: c.unit for m in p["methods"].values() for c in m["characteristics"]}
    assert units["IP-DEG"] == "deg"
    assert units["IP-KG"] == "kg"
    assert units["IP-TRQ"] == "ea"  # unsupported literal falls back safely while remaining in description
    assert units["IP-MM"] == "mm"
    assert units["IP-EA"] == "ea"


def test_release_fails_explicitly_on_missing_material_item_id_rem_ot_0408() -> None:
    d, shop = _approved_draft()
    p = rel.plan(d, shop)
    first_asm = p["order"][0]
    missing_mat = p["methods"][first_asm]["materials"][0]["part_number"]

    class _DroppingItemsBackend:
        def ensure_shop(self, _shop):
            return {w.id: f"wc_{w.id}" for w in _shop.work_centers}

        def upsert_item(self, spec):
            return f"id_{spec['part_number']}"

        def draft_make_method(self, item_id):
            return f"mm_{item_id}"

        def replace_operations(self, mm, ops, wc_map):
            return ["op1"]

        def replace_bom(self, mm, lines):
            return ["bom1"]

        def replace_op_tools(self, mm, tools):
            return None

        def replace_inspection_plan(self, item_id, chars):
            return "ip1"

        def activate(self, mm, plan_id):
            return None

        def read_back(self, iid):
            return {"make_method_id": "mm", "operations": []}

        def read_back_bom(self, iid):
            return {"materials": [], "tools": {}}

    # Wrap upsert_item via _MissingAfterUpsert wrapper removing missing_mat after upsert loop
    orig_release_items_backend = _DroppingItemsBackend()
    res = rel.AssemblyRelease(assembly_id=d.id, ok=True, items={pn: f"id_{pn}" for pn in p["items"] if pn != missing_mat})
    try:
        rel.read_back_diff(d, orig_release_items_backend, p, res, {w.id: f"wc_{w.id}" for w in shop.work_centers})
        raise AssertionError("expected ValueError for missing material item")
    except ValueError as exc:
        assert missing_mat in str(exc)


def test_readback_calls_missing_seq_and_partial_state_rollback_rem_ot_0411_0410_0407() -> None:
    d, shop = _approved_draft()
    p = rel.plan(d, shop)
    wc_map = {w.id: f"wc_{w.id}" for w in shop.work_centers}

    class _EarlyContinueBackend:
        def read_back(self, _iid):
            return {"make_method_id": None}

        def read_back_bom(self, _iid):  # must not be called when make_method_id missing
            raise AssertionError("read_back_bom should not run")

    res_calls = rel.AssemblyRelease(
        assembly_id=d.id,
        ok=True,
        items={pn: f"id_{pn}" for pn in p["items"]},
    )
    diffs = rel.read_back_diff(d, _EarlyContinueBackend(), p, res_calls, wc_map)
    assert len(diffs) == len(p["order"])
    assert res_calls.calls == len(p["order"])  # 1 call per assembly, not 2*len

    class _MissingSeqBackend:
        def read_back(self, _iid):
            return {
                "make_method_id": "mm_1",
                "operations": [{"work_center_id": next(iter(wc_map.values())), "setup_min": 1.0}],
            }

        def read_back_bom(self, _iid):
            return {"materials": [], "tools": {}}

    diffs2 = rel.read_back_diff(d, _MissingSeqBackend(), p, res_calls, wc_map)
    assert any("missing required 'seq'/'order'" in msg for msg in diffs2)

    voided: list[str] = []

    class _MidFailRollbackBackend:
        def __init__(self):
            self._n = 0

        def ensure_shop(self, _shop):
            return wc_map

        def upsert_item(self, spec):
            return f"id_{spec['part_number']}"

        def draft_make_method(self, item_id):
            return f"mm_{item_id}"

        def replace_operations(self, mm, ops, wmap):
            return ["op1"]

        def replace_bom(self, mm, lines):
            self._n += 1
            if self._n >= 1:
                raise RuntimeError("bom sync timeout")
            return ["bom1"]

        def replace_op_tools(self, mm, tools):
            return None

        def activate(self, mm, plan_id):
            return None

        def void_make_method(self, mm):
            voided.append(mm)

    out = rel.release(d, _MidFailRollbackBackend(), shop)
    assert out.ok is False
    assert out.partial_state is True
    assert len(voided) >= 1
