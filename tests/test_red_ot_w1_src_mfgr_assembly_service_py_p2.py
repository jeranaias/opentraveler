"""Regression tests for service.py W1 straggler P2 fix (REM-OT-0452)."""

from __future__ import annotations

import pytest

from mfgr.api.store import Store
from mfgr.assembly import example
from mfgr.assembly.service import AsmConflict, AssemblyService


def test_add_serials_and_signoff_reject_empty_or_stale_approval_hash_rem_ot_0452(tmp_path):
    files = example.write(tmp_path / "ex")
    store = Store(tmp_path / "db.sqlite3")
    svc = AssemblyService(store=store, data_dir=tmp_path / "data", shop_fn=example.shop)
    d = svc.create(
        files["bom"].read_bytes(),
        "bom.csv",
        "alice",
        sequence=files["sequence"].read_bytes(),
        meshes={p.name: p.read_bytes() for p in sorted(files["meshes"].glob("*.glb"))},
        project="Example",
    )
    svc.approve(d.id, "alice", "Approve before creating serials")

    # Tamper / simulate missing approval_sha256 on an approved draft -> add_serials must refuse
    with svc._asm_lock(d.id):
        bad_d, ver = svc._get_versioned(d.id)
        orig_sha = bad_d.approval_sha256
        bad_d.approval_sha256 = ""
        svc._save(bad_d, expected_updated_at=ver)

    with pytest.raises(AsmConflict, match="approval hash"):
        svc.add_serials(d.id, "alice", serials=["SN-EMPTY"])

    # Restore valid hash, create a valid serial unit, then tamper unit.mbom_sha256 to empty ""
    with svc._asm_lock(d.id):
        ok_d, ver = svc._get_versioned(d.id)
        ok_d.approval_sha256 = orig_sha
        svc._save(ok_d, expected_updated_at=ver)

    d_with_serial = svc.add_serials(d.id, "alice", serials=["SN-001"])
    assert d_with_serial.serials[0].mbom_sha256 == orig_sha
    first_seq = d_with_serial.ordered_ops()[0].seq

    # Blank out unit.mbom_sha256 (empty hash) -> signoff must FAIL CLOSED
    with svc._asm_lock(d.id):
        tampered, ver = svc._get_versioned(d.id)
        tampered.serials[0].mbom_sha256 = ""
        svc._save(tampered, expected_updated_at=ver)

    with pytest.raises(AsmConflict, match="approval hash"):
        svc.signoff(d.id, "SN-001", first_seq, "alice", "done")

    # Restore unit hash, mutate MBOM / void approval -> stale hash must also fail signoff
    with svc._asm_lock(d.id):
        stale, ver = svc._get_versioned(d.id)
        stale.serials[0].mbom_sha256 = orig_sha
        stale.operations[0].title = "Unapproved edit after serial cut"
        svc._save(stale, expected_updated_at=ver)

    with pytest.raises(AsmConflict, match="approval hash"):
        svc.signoff(d.id, "SN-001", first_seq, "alice", "done")
