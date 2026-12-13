"""Regression tests for OpenTraveler W2 findings in mfgr.api.projects."""

from __future__ import annotations

import gc

from api_fakes import make_client, upload
from mfgr.api import projects
from mfgr.assembly import example as asm_example
from mfgr.assembly.service import AssemblyService


def test_projects_cache_weakref_and_mid_build_mutation_skip(tmp_path, monkeypatch):
    """REM-OT-0113 & REM-OT-0116: weakref cache drops dead stores cleanly and skips caching stale concurrent builds."""
    c1, s1, _ = make_client(tmp_path / "s1")
    with c1:
        upload(c1, tmp_path / "s1", part_number="PRJ-1", project="Alpha")
        snap1 = projects.get_snapshot(s1, None)
        assert snap1["totals"]["parts"]["total"] == 1

    # Simulate concurrent mutation during _build_snapshot -> key_after != key_before
    c2, s2, _ = make_client(tmp_path / "s2")
    with c2:
        upload(c2, tmp_path / "s2", part_number="PRJ-2", project="Beta")
        put_calls = []
        orig_put = projects._SNAPSHOT_CACHE.put
        monkeypatch.setattr(projects._SNAPSHOT_CACHE, "put", lambda st, k, v: put_calls.append(k) or orig_put(st, k, v))

        orig_build = projects._build_snapshot

        def mutating_build(svc, asm_svc):
            res = orig_build(svc, asm_svc)
            upload(c2, tmp_path / "s2", part_number="PRJ-3", project="Beta")
            return res

        monkeypatch.setattr(projects, "_build_snapshot", mutating_build)
        projects.get_snapshot(s2, None)
        assert put_calls == []

    del s1, c1
    gc.collect()


def test_projects_batch_fetch_corrupt_tolerance_and_unassigned_pending(tmp_path, monkeypatch):
    """REM-OT-0114 & REM-OT-0117 & REM-OT-0118: batch fetch drafts, skip corrupt JSON, track unassigned pending & assembly/release statuses."""
    client, svc, _ = make_client(tmp_path)
    with client:
        upload(client, tmp_path, part_number="PRJ-GOOD", project="Alpha")
        # Insert an unassigned pending submission + corrupt draft row
        svc.store.add_submission("sub_unassigned", "p.step", {"part_number": "UN-PEND", "revision": "A",
                                                              "description": "Pending", "step_path": "p.step"})
        with svc.store.tx():
            svc.store._db.execute(
                "INSERT INTO drafts (id, root_id, revision, status, part_number, data, created_at, updated_at) "
                "VALUES ('bad_d', 'bad_d', 1, 'drafted', 'BAD', '{not-json', '2026-01-01', '2026-01-01')"
            )
            svc.store._db.execute(
                "INSERT INTO draft_index (id, root_id, revision, status, part_number, project, created_at, updated_at) "
                "VALUES ('bad_d', 'bad_d', 1, 'drafted', 'BAD', 'Alpha', '2026-01-01', '2026-01-01')"
            )

        asm_svc = AssemblyService(store=svc.store, data_dir=tmp_path / "data", shop_fn=asm_example.shop)
        ex = asm_example.write(tmp_path / "ex")
        asm = asm_svc.create(ex["bom"].read_bytes(), "bom.csv", "j.engineer", project="Alpha")
        with svc.store.tx():
            asm_svc._save(asm.model_copy(update={"status": "releasing"}))

        get_calls = []
        monkeypatch.setattr(svc.store, "get_draft", lambda did: get_calls.append(did))

        ov = projects.projects_overview(svc, asm_svc)
        assert get_calls == []  # batch fetched via SQL instead of N+1 get_draft()
        assert ov["unassigned"]["parts"] == 1
        alpha = next(p for p in ov["projects"] if p["name"] == "Alpha")
        assert alpha["assemblies"]["releasing"] == 1
        assert "other" in alpha["releases"] and "other" in alpha["assemblies"]


def test_projects_updated_sort_tiebreak_and_utc_bump_ts(tmp_path, monkeypatch):
    """REM-OT-0115: UTC timestamp comparison across Z/+00:00 and ascending name tiebreak on sort='updated'."""
    b = projects._empty_bucket("P")
    projects._bump_ts(b, "2026-01-01T12:00:00+02:00")  # 10:00Z
    assert b["updated_at"] == "2026-01-01T12:00:00+02:00"
    projects._bump_ts(b, "2026-01-01T11:00:00Z")  # 11:00Z > 10:00Z
    assert b["updated_at"] == "2026-01-01T11:00:00Z"

    client, svc, _ = make_client(tmp_path)
    with client:
        b_alpha = projects._empty_bucket("Alpha")
        b_alpha["updated_at"] = "2026-01-02T00:00:00Z"
        b_zeta = projects._empty_bucket("Zeta")
        b_zeta["updated_at"] = "2026-01-02T00:00:00Z"
        b_newer = projects._empty_bucket("Mid")
        b_newer["updated_at"] = "2026-01-03T00:00:00Z"
        snap = {"buckets": {"Zeta": b_zeta, "Alpha": b_alpha, "Mid": b_newer},
                "totals": projects._empty_bucket(""),
                "unassigned": {"parts": 0, "assemblies": 0, "releases": 0}}
        monkeypatch.setattr(projects, "get_snapshot", lambda _s, _a: snap)
        ov = projects.projects_overview(svc, None, sort="updated")
        assert [p["name"] for p in ov["projects"]] == ["Mid", "Alpha", "Zeta"]
