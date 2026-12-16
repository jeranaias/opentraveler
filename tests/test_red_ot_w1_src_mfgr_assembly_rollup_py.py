"""Roll-up lead time must survive an incomplete op -> assembly owner map.

``rollup`` guards the hours loop with ``mult.get(op.seq, 1.0)`` but reads the owner map
unguarded in the lead-time loop, so a single op whose ``seq`` is missing from the owner map
raises ``KeyError`` and takes the whole roll-up (hours, cost, lead, mass) down with it.

The contract under test:

* ``op_owner`` covers every operation of the routing (the coverage assertion), and
* when it does not, ``rollup`` falls back the same way the hours loop does -- either skip the
  op's own-minutes contribution or attribute it to the root -- instead of raising.
"""

from __future__ import annotations

import numpy as np
import pytest

from mfgr.assembly import rollup as rollup_mod
from mfgr.assembly.model import AsmItem, AsmOp, AssemblyDraft, Bom, BomLine, Consume
from mfgr.model import ShopConfig, WorkCenter

ROOT = "ASM-ROOT"
PART = "PN-100"
WC = "BENCH-01"


def _bom() -> Bom:
    """A one-part root assembly: enough structure for the roll-up to walk."""
    return Bom(
        root=ROOT,
        items={
            ROOT: AsmItem(part_number=ROOT, kind="assembly", description="Test assembly"),
            PART: AsmItem(part_number=PART, kind="part", description="Test part",
                          mass_kg=1.5, cg_mm=(5.0, 5.0, 5.0), unit="ea"),
        },
        lines=[BomLine(id="L001", parent=ROOT, child=PART, find=1, qty=1.0, unit="ea")],
    )


def _ops() -> list[AsmOp]:
    """Two attended bench ops: op 10 fits the part, op 20 works on it again."""
    return [
        AsmOp(seq=10, title="Fit part", kind="bench", work_center_id=WC,
              consumes=[Consume(line="L001", qty=1.0)],
              fit_min_per_part=2.0, fixed_min=3.0, setup_min=1.0),
        AsmOp(seq=20, title="Trim and check", kind="bench", work_center_id=WC,
              works_on=["L001"], fit_min_per_part=1.0, fixed_min=0.0, setup_min=0.0),
    ]


def _draft() -> AssemblyDraft:
    bom = _bom()
    return AssemblyDraft(id="ASM-TEST-1", root=ROOT, ebom=bom, mbom=bom, operations=_ops())


def _shop() -> ShopConfig:
    return ShopConfig(
        name="Test Shop",
        work_centers=[WorkCenter(id=WC, name="Bench", process_id="P-BENCH", process_name="Bench",
                                 kind="bench", max_envelope_mm=(1000.0, 1000.0, 1000.0),
                                 labor_rate_per_hr=60.0, machine_rate_per_hr=0.0,
                                 default_setup_min=0.0)],
        materials=[],
    )


def _bounds() -> dict:
    return {PART: (np.zeros(3), np.full(3, 10.0))}


def _own_minutes(op: AsmOp) -> float:
    """Setup + attended run for one op of this single-unit assembly (no cure, k == 1)."""
    return op.setup_min + op.fit_min_per_part * op.parts_count(_bom()) + op.fixed_min


# ------------------------------------------------------------------ coverage of the owner map

def test_owner_map_covers_every_operation():
    """Every op of the routing resolves to a built assembly: the lead loop may rely on it."""
    d = _draft()
    owner = rollup_mod.op_owner(d)
    seqs = {op.seq for op in d.ordered_ops()}

    assert set(owner) >= seqs, f"op_owner dropped ops: missing {sorted(seqs - set(owner))}"
    assert set(owner.values()) <= set(d.mbom.built_assemblies()), \
        "op_owner named an assembly the MBOM does not build"


# ------------------------------------------------------------------ the unguarded read

def test_rollup_tolerates_an_owner_map_missing_an_operation(monkeypatch):
    """A partial owner map must degrade, not raise: the covered op still counts."""
    d = _draft()
    ops = d.ordered_ops()
    covered, missing = ops[0], ops[1]
    monkeypatch.setattr(rollup_mod, "op_owner", lambda _d: {covered.seq: ROOT})

    res = rollup_mod.rollup(d, _shop(), _bounds())

    covered_h = round(_own_minutes(covered) / 60.0, 2)
    full_h = round(sum(_own_minutes(op) for op in ops) / 60.0, 2)
    # Either documented fallback: skip the unmapped op, or attribute it to the root.
    assert res["lead"]["build_hours"] in {covered_h, full_h}
    assert res["lead"]["build_hours"] >= covered_h, "the mapped op's minutes were lost"
    assert ROOT in res["lead"]["critical_path"]


def test_rollup_tolerates_an_empty_owner_map(monkeypatch):
    """No owner at all is still a valid degenerate input: the roll-up returns numbers."""
    d = _draft()
    monkeypatch.setattr(rollup_mod, "op_owner", lambda _d: {})

    res = rollup_mod.rollup(d, _shop(), _bounds())

    assert res["lead"]["build_hours"] >= 0.0
    assert res["total_hours"] > 0.0, "hours roll-up must not depend on the owner map"
    assert res["mass"]["kg"] == pytest.approx(1.5)


def test_rollup_is_unaffected_by_the_owner_map_when_complete():
    """Baseline: the real owner map keeps the existing lead-time behaviour."""
    d = _draft()
    res = rollup_mod.rollup(d, _shop(), _bounds())

    expected = round(sum(_own_minutes(op) for op in d.ordered_ops()) / 60.0, 2)
    assert res["lead"]["build_hours"] == expected
    assert res["lead"]["critical_path"] == [ROOT]
