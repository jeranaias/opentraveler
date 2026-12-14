"""Wave 2 regression tests for src/mfgr/assembly/service.py Part 1 (OT-W2-ASSEMBLY-SERVICE-PY-P1)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from mfgr.api.store import ACTING_AUTH, Store
from mfgr.assembly import example, support as support_mod
from mfgr.assembly.service import AsmConflict, AsmInvalid, AssemblyService


def _svc(tmp_path: Path) -> tuple[Store, AssemblyService, dict]:
    files = example.write(tmp_path / "ex")
    store = Store(tmp_path / "db.sqlite3")
    svc = AssemblyService(store=store, data_dir=tmp_path / "data", shop_fn=example.shop)
    return store, svc, files


def _draft(svc: AssemblyService, files: dict, project: str = "Alpha"):
    return svc.create(
        files["bom"].read_bytes(),
        "bom.csv",
        "alice",
        sequence=files["sequence"].read_bytes(),
        meshes={p.name: p.read_bytes() for p in sorted(files["meshes"].glob("*.glb"))},
        project=project,
    )


def test_waiver_rationale_actor_role_and_monotonic_ids_rem_ot_0439_0447_0448(tmp_path: Path) -> None:
    _store, svc, files = _svc(tmp_path)
    d = _draft(svc, files)

    # Low-diversity repetition rejected
    with pytest.raises(AsmInvalid, match="repeated|placeholder|justification"):
        svc.waive_gate(d.id, "ASM-09", "bracket bracket bracket bracket pin", "alice")

    # The app's placeholder identities and script paths are rejected across waive_gate,
    # revoke_waiver, approve (machine actors are kept out by role, not by a name prefix)
    for bad_who in ("system", "unknown", "anonymous", "bin/approve.py"):
        with pytest.raises(AsmConflict, match="refused"):
            svc.waive_gate(d.id, "ASM-09", "Engineering fixture clamp interference cleared visually", bad_who)
        with pytest.raises(AsmConflict, match="refused"):
            svc.revoke_waiver(d.id, "W001", "Revoking non-person check", bad_who)
        with pytest.raises(AsmConflict, match="refused"):
            svc.approve(d.id, bad_who, "Approve")

    # Server-bound ACTING_AUTH role conflict rejected; matching role accepted
    tok = ACTING_AUTH.set({"role": "Chief QA"})
    try:
        with pytest.raises(AsmConflict, match="authenticated role"):
            svc.waive_gate(
                d.id, "ASM-09",
                "Verified bracket flange clearance by feeler gauge measurement",
                "alice", role="Operator",
            )
        w1 = svc.waive_gate(
            d.id, "ASM-09",
            "Verified bracket flange clearance by feeler gauge measurement",
            "alice", role="Chief QA",
        )
        assert w1.waivers[0].id == "W001"
        assert w1.waivers[0].role == "Chief QA"
    finally:
        ACTING_AUTH.reset(tok)

    # Duplicate normalized rationale for same gate rejected
    with pytest.raises(AsmInvalid, match="duplicate waiver rationale"):
        svc.waive_gate(
            d.id, "ASM-09",
            "  verified bracket flange clearance by feeler gauge measurement! ",
            "alice",
        )

    # Revoke W001 -> next waiver allocates monotonic W002 (never reuses W001)
    svc.revoke_waiver(d.id, "W001", "Re-checking fit", "alice")
    w2 = svc.waive_gate(
        d.id, "ASM-09",
        "Second distinct rationale after fixture pad rework verification",
        "alice",
    )
    assert [w.id for w in w2.waivers] == ["W002"]


def test_startup_recovery_and_list_sql_and_cache_versioning_rem_ot_0441_0438_0440_0436_0437(tmp_path: Path) -> None:
    store, svc1, files = _svc(tmp_path)
    d1 = _draft(svc1, files, project="ProjA")
    d2 = _draft(svc1, files, project="ProjB")

    # Startup stale meshes/_in cleanup
    stale_in = svc1.dir(d1.id) / "meshes" / "_in"
    stale_in.mkdir(parents=True, exist_ok=True)
    (stale_in / "leftover.bin").write_bytes(b"stale")

    # Mark d1 as releasing + queued/running job and recover once
    with store._lock:
        d1_cur = svc1.get(d1.id)
        d1_cur.status = "releasing"
        svc1._save(d1_cur)

    svc2 = AssemblyService(store=store, data_dir=tmp_path / "data", shop_fn=example.shop)
    svc3 = AssemblyService(store=store, data_dir=tmp_path / "data", shop_fn=example.shop)
    assert not stale_in.exists()
    assert svc3.get(d1.id).status in ("approved", "in_review")
    rel_fails = [h for h in svc3.history(d1.id) if h["action"] == "release_failed"]
    assert len(rel_fails) == 1

    # SQL-filtered list matches project and status accurately
    listed_a = svc3.list(project="ProjA")
    assert [x["id"] for x in listed_a] == [d1.id]
    listed_rev = svc3.list(status="review")
    assert {x["id"] for x in listed_rev} == {d1.id, d2.id}

    # Unversioned / tampered contacts cache is rejected and recomputed cleanly
    ck = support_mod.contacts_key(d1_cur)
    c_path = svc3.dir(d1.id) / f"contacts_{ck}.json"
    assert c_path.is_file()
    raw = json.loads(c_path.read_text(encoding="utf-8"))
    raw.pop("_cache_version", None)
    c_path.write_text(json.dumps(raw), encoding="utf-8")

    with patch.object(svc3, "work", wraps=svc3.work) as spy_work:
        recomputed = svc3.contacts(svc3.get(d1.id).model_copy(update={"contacts": None}))
        assert recomputed is not None
        assert spy_work.call_count == 1
        stamped = json.loads(c_path.read_text(encoding="utf-8"))
        assert "_cache_version" in stamped and "_cache_sha256" in stamped

    # _store_meshes cleans _in dir on worker error and handles unknown pn in errors
    bom = d1_cur.mbom
    with patch.object(svc3, "work", side_effect=RuntimeError("worker crashed")):
        with pytest.raises(RuntimeError, match="worker crashed"):
            svc3._store_meshes(d2.id, bom, {"EX-RAIL-201.glb": b"bad"})
    assert not (svc3.dir(d2.id) / "meshes" / "_in").exists()

    with patch.object(svc3, "work", return_value={"meshes": {}, "errors": {"GHOST-PN": "bad glb"}}):
        notes = svc3._store_meshes(d2.id, bom, {"EX-RAIL-201.glb": b"bad"})
    assert any("GHOST-PN" in n for n in notes)
