"""Regression tests for OpenTraveler W2 findings in mfgr.api.runner."""

from __future__ import annotations

import pytest

from api_fakes import STEP_BYTES, fake_stages
from mfgr.api import auth
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.runner import AssemblyJobManager, _validated_job_auth
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.jobs.pool import PoolConfig
from mfgr.model import PartInput


def _make_pool_svc(tmp_path, *, workers: int = 1):
    svc = Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(),
        carbon=CarbonConfig(backend="mock"),
        backend_factory=lambda _c: InMemoryBackend(),
        release_impl=basic_release,
        use_pool=True,
        job_tasks="pool_fakes",
        pool_config=PoolConfig(workers=workers, interactive_workers=workers, timeout_s=30, mem_mb=0),
    )
    svc.startup()
    return svc


def test_start_repairs_submissions_and_submit_draft_rejects_empty_actor(tmp_path):
    """REM-OT-0122 & REM-OT-0123: startup repair in tx, empty actor refused, and stale local stamp rejected in proxy mode."""
    svc = _make_pool_svc(tmp_path)
    try:
        r = svc.runner
        p_file = tmp_path / "p.step"
        p_file.write_bytes(STEP_BYTES)
        part = PartInput(part_number="RN-1", revision="A", description="Test", step_path=str(p_file))
        with pytest.raises(ValueError, match="non-empty actor"):
            r.submit_draft("sub_bad", part, "")

        # Verify empty payload["who"] fails cleanly in _store_draft rather than falling back to anonymous
        bad_job = {
            "id": "job_bad_who",
            "ref": "sub_1",
            "payload": {"part": part.model_dump(mode="json"), "who": "", "auth": None},
        }
        svc.store.add_submission("sub_1", "p.step", part.model_dump(mode="json"))
        from mfgr import pipeline
        from mfgr.model import Draft, DraftStatus, Drawing, InspectionPlan, Routing
        d = Draft(
            id="sub_1", part=part, geometry=pipeline._envelope_unknown(part, "test"),
            routing=Routing(part_number="RN-1", revision="A", operations=[]),
            inspection=InspectionPlan(part_number="RN-1", revision="A", characteristics=[]),
            drawing=Drawing(
                part_number="RN-1",
                revision="A",
                views=["front"],
                dimensions=[],
                svg_path="",
                pdf_path="",
                dxf_path="",
            ),
            status=DraftStatus.drafted,
        )
        fake_res = {"draft": d.model_dump_json()}
        with pytest.raises(ValueError, match="missing actor"):
            r._store_draft(bad_job, fake_res)

        # Auth stamp check in proxy mode rejects local mode stamp
        old_cfg = auth.config()
        try:
            auth.configure(auth.AuthConfig(header="X-Forwarded-User"))
            assert _validated_job_auth({"mode": "local", "roles": ["approver"]}) is None
            assert _validated_job_auth({"mode": "proxy", "roles": ["approver", "evil"]}) == {
                "mode": "proxy", "roles": ["approver"]
            }
        finally:
            auth.configure(old_cfg)

        # Startup repair handles orphaned running submissions cleanly
        svc2 = _make_pool_svc(tmp_path / "repair", workers=0)
        try:
            r2 = svc2.runner
            svc2.store.add_submission("sub_r", "p.step", part.model_dump(mode="json"))
            jid = r2.submit_draft("sub_r", part, "alice")
            claimed = r2.queue.claim(("draft",))
            assert claimed is not None and claimed["id"] == jid
            with svc2.store.tx():
                svc2.store.set_submission("sub_r", "running")
                r2.queue.finish(jid, False, "boom")
            r2.start()
            sub_row = svc2.store.get_submission("sub_r")
            assert sub_row["state"] == "failed"
            assert "boom" in (sub_row.get("error") or "")
        finally:
            svc2.shutdown()
    finally:
        svc.shutdown()


def test_feed_releases_store_lock_before_precheck_and_gate_later_discards_on_error(tmp_path, monkeypatch):
    """REM-OT-0124 & REM-OT-0125: _feed runs precheck without store._lock; gate_later cleans _gates_running on submit error."""
    svc = _make_pool_svc(tmp_path, workers=0)
    try:
        r = svc.runner
        p_file = tmp_path / "p.step"
        p_file.write_bytes(STEP_BYTES)
        part = PartInput(part_number="RN-2", revision="A", description="Test", step_path=str(p_file))
        svc.store.add_submission("sub_feed", "p.step", part.model_dump(mode="json"))
        r.queue.enqueue("draft", "sub_feed", {"part": part.model_dump(mode="json"), "who": "alice", "auth": None})

        lock_owned_in_precheck = []
        import mfgr.api.runner as runner_mod
        orig_precheck = runner_mod.precheck

        def spy_precheck(path):
            lock_owned_in_precheck.append(svc.store._lock._is_owned())
            return orig_precheck(path)

        monkeypatch.setattr(runner_mod, "precheck", spy_precheck)
        task = r._feed()
        assert task is not None
        assert lock_owned_in_precheck == [False]

        # gate_later discards key if pool.submit raises
        from mfgr import pipeline
        from mfgr.model import Draft, DraftStatus, Drawing, InspectionPlan, Routing
        d = Draft(
            id="d_gl", part=part, geometry=pipeline._envelope_unknown(part, "test"),
            routing=Routing(part_number="RN-2", revision="A", operations=[]),
            inspection=InspectionPlan(part_number="RN-2", revision="A", characteristics=[]),
            drawing=Drawing(
                part_number="RN-2",
                revision="A",
                views=["front"],
                dimensions=[],
                svg_path="",
                pdf_path="",
                dxf_path="",
            ),
            status=DraftStatus.drafted,
        )
        monkeypatch.setattr(r.pool, "submit", lambda _t: (_ for _ in ()).throw(RuntimeError("pool down")))
        with pytest.raises(RuntimeError, match="pool down"):
            r.gate_later(d, "gkey_1")
        assert "gkey_1" not in r._gates_running
    finally:
        svc.shutdown()


def test_derive_missing_bounds_dedups_and_pokes_once_and_asm_manager_bounded(tmp_path, monkeypatch):
    """REM-OT-0126 & REM-OT-0127: derive_missing caps, deduplicates active jobs, pokes once; AssemblyJobManager evicts and strips result."""
    svc = _make_pool_svc(tmp_path, workers=0)
    try:
        r = svc.runner
        for i in range(4):
            with svc.store._lock:
                svc.store._db.execute(
                    "INSERT INTO draft_index (id, root_id, revision, status, part_number, assets, gate_pending, "
                    "created_at, updated_at) VALUES (?, ?, 1, 'drafted', ?, '{}', 1, ?, ?)",
                    (f"d_{i}", f"d_{i}", f"PN-{i}", "2026-01-01", f"2026-01-0{i + 1}"),
                )
        r.queue.enqueue("derive", "d_3", {})  # already queued
        pokes = 0
        monkeypatch.setattr(r.pool, "poke", lambda: exec_poke())

        def exec_poke():
            nonlocal pokes
            pokes += 1

        queued = r.derive_missing(limit=2)
        assert queued == 2
        assert pokes == 1
        queued_refs = {row["ref"] for row in svc.store._q("SELECT ref FROM work_queue WHERE kind='derive'")}
        assert len(queued_refs) == 3  # d_3 + 2 new ones (total 3 <= original 4)
    finally:
        svc.shutdown()

    mgr = AssemblyJobManager(max_workers=1, max_jobs=2)
    try:
        futs = []
        for i in range(4):
            rec = mgr.submit(lambda i=i: (f"asm_{i}", {"large_blob": list(range(100))}))
            futs.append(rec["job_id"])
        mgr.shutdown()
        assert len(mgr._jobs) == 2
        listed = mgr.list_jobs()
        assert len(listed) == 2
        assert all("result" not in item and "has_result" in item for item in listed)
        last_rec = mgr.get(futs[-1])
        assert last_rec is not None and last_rec["result"] == {"large_blob": list(range(100))}
    finally:
        pass
