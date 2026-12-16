"""Adversarial reproducer for MBOM mutation-before-validation defects.

Two ordering bugs are exercised here:

* ``add_line`` inserts the new item into ``bom.items`` *before* the quantity and
  ``finish()`` checks run, so a rejected line leaves an orphan item behind.
* ``edit_item`` assigns the mutated copy into ``bom.items`` *before* validating
  it, so an invalid edit corrupts the stored item even though the call fails.

Each test asserts the safe behaviour (state untouched on failure) and therefore
fails against the current implementation and passes once the checks are moved
ahead of the mutation.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from mfgr.assembly.mbom import MbomError, add_line, edit_item
from mfgr.assembly.model import AsmItem, AssemblyDraft, Bom, BomLine


def _draft() -> AssemblyDraft:
    """A minimal two-level draft: ROOT (assembly) -> PN-1 (made part, 2.5 kg)."""
    root = AsmItem(part_number="ROOT", kind="assembly", family="assembly")
    child = AsmItem(part_number="PN-1", kind="part", mass_kg=2.5)
    bom = Bom(
        root="ROOT",
        items={"ROOT": root, "PN-1": child},
        lines=[BomLine(id="L001", parent="ROOT", child="PN-1", find=1, qty=1.0)],
    )
    return AssemblyDraft(
        id="ASM-1",
        root="ROOT",
        ebom=bom,
        mbom=bom.model_copy(deep=True),  # EBOM stays pristine; MBOM is the editable copy
    )


# ---------------------------------------------------------------- add_line rollback


def test_add_line_rejects_nonpositive_qty_without_inserting_the_item() -> None:
    """qty <= 0 must be refused before the item is added to the MBOM."""
    d = _draft()
    new_item = AsmItem(part_number="PN-NEW", kind="part")

    with pytest.raises(MbomError):
        add_line(d, "ROOT", new_item, qty=0.0, unit="ea", by="eng", at="t", reason="r")

    # The rejected item must not linger in the MBOM, and nothing must be logged.
    assert "PN-NEW" not in d.mbom.items
    assert d.changes == []


def test_add_line_rolls_back_the_item_when_finish_rejects_the_line() -> None:
    """A line that ``finish()`` rejects (consumable kitted by weight counted in ea)
    must leave both the line *and* the newly-inserted item removed."""
    d = _draft()
    glue = AsmItem(part_number="ADHESIVE", kind="consumable", consumable_basis="weight")

    with pytest.raises(MbomError):
        add_line(d, "ROOT", glue, qty=1.0, unit="ea", by="eng", at="t", reason="r")

    assert "ADHESIVE" not in d.mbom.items
    assert all(ln.child != "ADHESIVE" for ln in d.mbom.lines)
    assert d.changes == []


def test_add_line_still_appends_a_valid_line() -> None:
    """Backwards compatibility: a well-formed line is still added and logged."""
    d = _draft()

    add_line(
        d, "ROOT", AsmItem(part_number="PN-NEW", kind="part"),
        qty=2.0, unit="ea", by="eng", at="t", reason="r",
    )

    assert "PN-NEW" in d.mbom.items
    assert any(ln.child == "PN-NEW" for ln in d.mbom.lines)
    assert len(d.changes) == 1


# ---------------------------------------------------------------- edit_item validation


def test_edit_item_leaves_the_item_untouched_when_the_change_is_invalid() -> None:
    """An invalid field value must not corrupt the stored item, even though the
    call raises."""
    d = _draft()
    before = d.mbom.items["PN-1"].model_dump()

    with pytest.raises((ValidationError, MbomError)):
        edit_item(d, "PN-1", {"mass_kg": "not-a-number"}, by="eng", at="t", reason="r")

    # The stored item must be byte-for-byte what it was before the failed edit.
    assert d.mbom.items["PN-1"].model_dump() == before
    assert d.changes == []


def test_edit_item_still_applies_a_valid_change() -> None:
    """Backwards compatibility: a valid edit updates the item and is logged."""
    d = _draft()

    edit_item(d, "PN-1", {"mass_kg": 3.0}, by="eng", at="t", reason="r")

    assert d.mbom.items["PN-1"].mass_kg == 3.0
    assert len(d.changes) == 1
