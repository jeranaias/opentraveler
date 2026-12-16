"""Approvals signed before the approval-hash change still verify.

tests/fixtures/approved_on_main/ holds a part draft (with an edit log and absolute upload paths)
and an assembly draft, each approved by the code on main before the hash changed (the part
hash then left out the edit log and kept artifact paths; the assembly hash kept suggestion
status). They were written by running main's own API and AssemblyService, not by hand.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mfgr.assembly import model as asm_model
from mfgr.assembly.model import AssemblyDraft
from mfgr.exports._common import approval_stamp
from mfgr.model import Draft, approval_hash, approval_hash_matches, approval_problems, legacy_approval_hash

FIX = Path(__file__).resolve().parent / "fixtures" / "approved_on_main"


def _part() -> Draft:
    return Draft.model_validate_json((FIX / "part_draft_approved_on_main.json").read_text(encoding="utf-8"))


def _asm() -> AssemblyDraft:
    return AssemblyDraft.model_validate_json((FIX / "assembly_draft_approved_on_main.json").read_text(encoding="utf-8"))


def test_part_approval_written_by_main_still_verifies():
    d = _part()
    assert d.edits, "the fixture must carry an edit log, which main's hash left out"
    assert d.approval_sha256 != approval_hash(d), "fixture no longer exercises the legacy path"
    assert d.approval_sha256 == legacy_approval_hash(d)
    assert approval_hash_matches(d, d.approval_sha256)
    assert approval_problems(d) == []
    ok, stamp = approval_stamp(d)
    assert ok, stamp


def test_part_legacy_approval_still_catches_a_content_change():
    d = _part()
    op = d.routing.operations[0]
    changed = d.model_copy(update={"routing": d.routing.model_copy(update={
        "operations": [op.model_copy(update={"setup_min": op.setup_min + 1.0})] + d.routing.operations[1:]})})
    assert not approval_hash_matches(changed, changed.approval_sha256)
    assert any("content changed" in p for p in approval_problems(changed))


def test_assembly_approval_written_by_main_still_verifies():
    a = _asm()
    assert a.approval_sha256 == asm_model.legacy_approval_hash(a)
    assert asm_model.approval_hash_matches(a, a.approval_sha256)
    assert asm_model.approval_problems(a) == []


def test_assembly_legacy_approval_still_catches_a_content_change():
    a = _asm()
    body = json.loads(a.model_dump_json())
    body["operations"][0]["title"] = (body["operations"][0].get("title") or "") + " (changed)"
    changed = AssemblyDraft.model_validate(body)
    assert not asm_model.approval_hash_matches(changed, changed.approval_sha256)
    assert asm_model.approval_problems(changed)


@pytest.mark.parametrize("bad", [None, "", "0" * 64])
def test_no_hash_or_a_wrong_hash_never_matches(bad):
    assert not approval_hash_matches(_part(), bad)
    assert not asm_model.approval_hash_matches(_asm(), bad)
