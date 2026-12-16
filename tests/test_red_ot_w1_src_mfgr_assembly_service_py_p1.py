"""Regression tests for service.py W1 straggler P1 fixes (REM-OT-0434, 0442, 0443, 0444, 0445, 0446, 0450, 0451)."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from mfgr.api.carbon import InMemoryBackend
from mfgr.api.store import Store
from mfgr.assembly import collide as collide_mod, example, support as support_mod
from mfgr.assembly.model import AccessResult, AsmQuestion, Clash, GateWaiver, Suggestion
from mfgr.assembly.service import AsmConflict, AsmInvalid, AssemblyService


def _new_service(tmp_path: Path, name: str = "db.sqlite3") -> tuple[Store, AssemblyService, dict]:
    files = example.write(tmp_path / "ex")
    store = Store(tmp_path / name)
    svc = AssemblyService(store=store, data_dir=tmp_path / "data", shop_fn=example.shop)
    return store, svc, files


def _create_example_draft(svc: AssemblyService, files: dict, *, with_seq: bool = True):
    return svc.create(
        files["bom"].read_bytes(),
        "bom.csv",
        "alice",
        sequence=files["sequence"].read_bytes() if with_seq else None,
        meshes={p.name: p.read_bytes() for p in sorted(files["meshes"].glob("*.glb"))},
        project="Example",
    )


def test_editable_accepts_who_and_apply_answer_rejects_malformed_ref_rem_ot_0445(tmp_path):
    _store, svc, files = _new_service(tmp_path)
    d = _create_example_draft(svc, files, with_seq=True)

    # Two-argument _editable(asm_id, who) call must succeed cleanly
    editable = svc._editable(d.id, "alice")
    assert editable.id == d.id

    bad_questions = [
        ("no_fixture", "op"),
        ("path_blocked", "op:notint:L001"),
        ("cure_time", "no_colon"),
        ("unknown_fixture", "op:bad"),
        ("unsupported", "onlyone"),
    ]
    for code, ref in bad_questions:
        q = AsmQuestion(id=f"{code}:{ref}", code=code, ref=ref, text="bad ref")
        with pytest.raises(AsmInvalid, match="malformed question ref"):
            svc._apply_answer(editable, q, {"confirm": True}, "alice", "test")


def test_cross_instance_lock_and_cas_prevent_lost_updates_rem_ot_0434(tmp_path):
    store, svc1, files = _new_service(tmp_path)
    svc2 = AssemblyService(store=store, data_dir=tmp_path / "data", shop_fn=example.shop)
    d = _create_example_draft(svc1, files, with_seq=True)
    assert len(d.operations) >= 2
    s1, s2 = d.operations[0].seq, d.operations[1].seq

    # Both service instances targeting the same store/asm_id must share the identical lock object
    assert svc1._lock_for(d.id) is svc2._lock_for(d.id)

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def _edit_op_worker(svc: AssemblyService, seq: int, text: str) -> None:
        try:
            barrier.wait(timeout=5)
            svc.edit_op(d.id, seq, {"text": text}, "alice", "concurrent edit")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t1 = threading.Thread(target=_edit_op_worker, args=(svc1, s1, "note-one"))
    t2 = threading.Thread(target=_edit_op_worker, args=(svc2, s2, "note-two"))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert errors == []

    latest = svc1.get(d.id)
    assert latest.op(s1).text == "note-one"
    assert latest.op(s2).text == "note-two"

    # External stale write between versioned load and _save must trigger CAS AsmConflict
    with svc1._asm_lock(d.id):
        loaded, _ver = svc1._get_versioned(d.id)
        with store._lock:
            store._db.execute("UPDATE assemblies SET updated_at=? WHERE id=?", ("2099-01-01T00:00:00+00:00", d.id))
        with pytest.raises(AsmConflict, match="modified concurrently"):
            svc1._save(loaded)


def test_set_op_path_non_person_only_proposes_and_leaves_question_open_rem_ot_0443(tmp_path):
    store, svc, files = _new_service(tmp_path)
    d = _create_example_draft(svc, files, with_seq=True)
    op = next(o for o in d.operations if o.consumes)
    lid = op.consumes[0].line
    qid = f"path_blocked:op:{op.seq}:{lid}"

    # Plant a path clash + open path_blocked question and a pending path suggestion on cur
    with svc._asm_lock(d.id):
        cur, ver = svc._get_versioned(d.id)
        assert cur.collisions is not None
        ck = cur.contacts.key if cur.contacts else support_mod.contacts_key(cur)
        cur.collisions.clashes.append(Clash(kind="path", op=op.seq, a=lid, b="EX-FRAME-101", depth_mm=2.0))
        cur.collisions.key = collide_mod.collisions_key(cur, ck)
        cur.questions.append(
            AsmQuestion(id=qid, code="path_blocked", ref=f"op:{op.seq}:{lid}", text="Path blocked", answer_kind="op")
        )
        cur.suggestions.append(
            Suggestion(id=f"sug:path:{op.seq}:{lid}", kind="path", op=op.seq, line=lid, summary="Auto path", status="suggested")
        )
        svc._save(cur, expected_updated_at=ver)

    orig_path = d.op(op.seq).paths.get(lid)
    # the app's placeholder identities only propose (agents are kept out by role at the API)
    for machine_actor in ("system", "anonymous", "unknown", ""):
        res_d = svc.set_op_path(d.id, op.seq, lid, [[0.0, 0.0, 40.0], [0.0, 0.0, 0.0]], machine_actor, "auto suggestion")
        assert res_d.op(op.seq).paths.get(lid) == orig_path
        assert qid not in res_d.decisions
        assert qid in res_d.proposals
        q_cur = next(q for q in res_d.questions if q.id == qid)
        assert q_cur.status != "answered"
        s_cur = next(s for s in res_d.suggestions if s.id == f"sug:path:{op.seq}:{lid}")
        assert s_cur.status == "suggested"

    # A named human engineer commits the path, answers the question, and confirms the suggestion
    res_human = svc.set_op_path(d.id, op.seq, lid, [[0.0, 0.0, 40.0], [0.0, 0.0, 0.0]], "alice", "verified clearance")
    assert res_human.op(op.seq).paths[lid] == [[0.0, 0.0, 40.0], [0.0, 0.0, 0.0]]
    assert qid in res_human.decisions
    assert next(q for q in res_human.questions if q.id == qid).status == "answered"
    assert next(s for s in res_human.suggestions if s.id == f"sug:path:{op.seq}:{lid}").status == "confirmed"


def test_reorder_remaps_questions_decisions_suggestions_waivers_and_access_rem_ot_0444(tmp_path):
    _store, svc, files = _new_service(tmp_path)
    d = _create_example_draft(svc, files, with_seq=True)
    seqs = [o.seq for o in d.ordered_ops()]
    assert len(seqs) >= 2
    first_seq, second_seq = seqs[0], seqs[1]

    # Clear op-bound state to plant explicit refs on second_seq, then move second_seq to first position
    with svc._asm_lock(d.id):
        cur, ver = svc._get_versioned(d.id)
        cur.suggestions.append(
            Suggestion(
                id=f"sug:orient:{second_seq}",
                kind="orientation",
                op=second_seq,
                summary="Orient upright",
                value={"op": second_seq, "ops": [second_seq, first_seq]},
                status="suggested",
            )
        )
        cur.waivers.append(
            GateWaiver(
                id="W001",
                gate="ASM-11",
                ref=f"op:{second_seq}",
                op=second_seq,
                op_seq=second_seq,
                reason="Engineering waiver with over twenty characters for op ref remap",
                by="alice",
                role="Lead ME",
                at="2026-01-01T00:00:00+00:00",
            )
        )
        cur.access_checks.append(
            AccessResult(op=second_seq, line="L001", kind="fastener", ok=True, target_mm=(0.0, 0.0, 0.0))
        )
        # Remove fixtures on second_seq so draft.refresh keeps open no_fixture:op:<new_seq> question!
        target_op = cur.op(second_seq)
        target_op.fixtures = []
        target_op.freehand = False
        svc._save(cur, expected_updated_at=ver)

    new_order = [second_seq, first_seq, *seqs[2:]]
    reordered = svc.reorder(d.id, new_order, "alice", "Move fixtureless op to first position")

    # old second_seq became seq 10; old first_seq became seq 20
    assert any(q.id == "no_fixture:op:10" and q.ref == "op:10" for q in reordered.questions)
    assert any(s.op == 10 and s.id == "sug:orient:10" and s.value.get("op") == 10 for s in reordered.suggestions)
    assert reordered.suggestions[-1].value.get("ops") == [10, 20]
    assert reordered.waivers[0].op == 10 and reordered.waivers[0].op_seq == 10 and reordered.waivers[0].ref == "op:10"
    assert any(a.op == 10 for a in reordered.access_checks)

    # Confirm answering the remapped question updates the newly numbered op 10 instead of failing or hitting op 20
    answered = svc.answer(d.id, "no_fixture:op:10", {"freehand": True}, "alice", "bench hold is fine")
    assert answered.op(10).freehand is True


def test_confirm_suggestion_and_confirm_all_require_named_person_rem_ot_0442(tmp_path):
    _store, svc, files = _new_service(tmp_path)
    d = _create_example_draft(svc, files, with_seq=True)
    with svc._asm_lock(d.id):
        cur, ver = svc._get_versioned(d.id)
        cur.suggestions.append(
            Suggestion(id="sug:orient:10", kind="orientation", op=10, summary="Upright", status="suggested")
        )
        svc._save(cur, expected_updated_at=ver)

    for bad_actor in ("system", "unknown", "anonymous", "scripts/confirm.py", ""):
        with pytest.raises(AsmInvalid, match="refused"):
            svc.confirm_suggestion(d.id, "sug:orient:10", bad_actor)
        with pytest.raises(AsmInvalid, match="refused"):
            svc.confirm_all_suggestions(d.id, bad_actor)
        assert svc.get(d.id).suggestions[0].status == "suggested"

    # a name that merely starts like a machine word is a person
    done = svc.confirm_all_suggestions(d.id, "Botha", "Human engineer verified suggestion")
    assert done.suggestions[0].status == "confirmed"
    assert done.suggestions[0].confirmed_by == "Botha"


def test_run_release_job_claim_cas_blocks_duplicate_release_rem_ot_0446(tmp_path):
    _store, svc, files = _new_service(tmp_path)
    d = _create_example_draft(svc, files, with_seq=True)
    svc.approve(d.id, "alice", "Ready for release")
    job_id = svc.start_release(d.id, "alice")

    backend = InMemoryBackend()
    out1 = svc.run_release(job_id, backend)
    assert out1["result"]["ok"] is True
    assert svc.get(d.id).status == "released"

    # Re-running the same claimed/completed job MUST raise AsmConflict and never push again
    with pytest.raises(AsmConflict, match="cannot be claimed"):
        svc.run_release(job_id, backend)


def test_run_release_load_failure_marks_job_failed_and_recovers_draft_rem_ot_0450(tmp_path):
    store, svc, files = _new_service(tmp_path)
    d = _create_example_draft(svc, files, with_seq=True)
    svc.approve(d.id, "alice", "Ready for release")
    job_id = svc.start_release(d.id, "alice")
    assert svc.get(d.id).status == "releasing"

    real_get = svc.get
    calls = {"n": 0}

    def _boom_once(asm_id: str):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient read error")
        return real_get(asm_id)

    with patch.object(svc, "get", side_effect=_boom_once):
        out = svc.run_release(job_id, InMemoryBackend())

    assert out["result"]["ok"] is False
    assert "RuntimeError" in out["result"]["error"]
    assert store.get_job(job_id)["state"] == "failed"
    assert svc.get(d.id).status == "approved"


def test_run_release_detects_mid_release_voided_approval_rem_ot_0451(tmp_path):
    store, svc, files = _new_service(tmp_path)
    d = _create_example_draft(svc, files, with_seq=True)
    svc.approve(d.id, "alice", "Initial approval")
    job_id = svc.start_release(d.id, "alice")

    class _TamperingBackend(InMemoryBackend):
        def ensure_shop(self, shop):
            # Simulate concurrent approval void / content change while slow release push runs
            cur_d, ver = svc._get_versioned(d.id)
            cur_d.approval_sha256 = None
            cur_d.approved_by = None
            svc._save(cur_d, expected_updated_at=ver)
            return super().ensure_shop(shop)

    out = svc.run_release(job_id, _TamperingBackend())
    assert out["result"]["ok"] is False
    assert "stale approval" in out["result"]["error"]
    assert store.get_job(job_id)["state"] == "failed"
    latest = svc.get(d.id)
    assert latest.status != "released"
    hist = svc.history(d.id)
    assert any(h["action"] == "release_failed" and "stale approval" in (h.get("reason") or "") for h in hist)
