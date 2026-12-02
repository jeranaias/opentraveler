"""The job runner behind the API: uploads drafted in worker processes from a persistent
queue that survives a restart, crash isolation through the API, paginated lists from the
index, and content-addressed assets that change name when the content changes."""

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api_fakes import STEP_BYTES, FakeBackend, fake_stages, passing_checker
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, basic_release
from mfgr.api.runner import gate_key
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.jobs.pool import PoolConfig
from mfgr.jobs.queue import WorkQueue

pytestmark = pytest.mark.timeout(180, method="thread")
U = {"X-User": "j.engineer"}


def service(tmp_path: Path, workers: int = 2, db: str = "db.sqlite3") -> Service:
    return Service(store=Store(tmp_path / db), data_dir=tmp_path / "data", stages=fake_stages(),
                   carbon=CarbonConfig(backend="mock"), backend_factory=lambda cfg: FakeBackend(),
                   release_impl=basic_release, drawing_checker=passing_checker, use_pool=True,
                   job_tasks="pool_fakes",
                   pool_config=PoolConfig(workers=workers, interactive_workers=1, timeout_s=20, mem_mb=0,
                                          max_jobs=50, priority="below_normal", idle_stop_s=300))


def upload(c: TestClient, pn: str, body: bytes = STEP_BYTES) -> str:
    r = c.post("/parts", data={"part_number": pn, "description": f"Synthetic {pn}"},
               files={"file": (f"{pn}.step", body, "application/step")}, headers=U)
    assert r.status_code == 202, r.text
    return r.json()["draft_id"]


def wait_idle(c: TestClient, timeout: float = 90) -> dict:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        q = c.get("/queue", headers=U).json()
        if q["queue"]["queued"] == 0 and q["queue"]["running"] == 0:
            time.sleep(0.3)  # the results thread stores the last one
            return q
        time.sleep(0.2)
    raise AssertionError("queue did not drain")


def test_uploads_draft_in_workers_and_a_crash_fails_only_that_part(tmp_path):
    with TestClient(create_app(service(tmp_path), web_dist=False)) as c:
        good = [upload(c, f"SYN-{i:03d}") for i in range(4)]
        bad = upload(c, "SYN-CRASH", STEP_BYTES.replace(b"HEADER;", b"HEADER;\n/* FAKE_CRASH */"))
        more = upload(c, "SYN-AFTER")
        q = wait_idle(c)
        assert q["runner"] and q["workers"]["crashes"] == 1
        body = c.get("/drafts", headers=U).json()
        ids = {d["id"] for d in body["drafts"]}
        assert set(good) | {more} <= ids and bad not in ids
        failed = next(p for p in body["pending"] if p["id"] == bad)
        assert failed["state"] == "failed" and "worker crashed while sectioning" in failed["error"]
        assert failed["part_number"] == "SYN-CRASH"
        v = c.get(f"/drafts/{good[0]}", headers=U).json()
        assert v["assets"]["glb"].startswith("/blobs/") and v["assets"]["thumb_light"].endswith(".webp")
        row = next(d for d in body["drafts"] if d["id"] == good[0])
        assert row["thumb"]["light"] == v["assets"]["thumb_light"] and row["decision_count"] is not None
        r = c.get(v["assets"]["thumb_light"])
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
        assert "immutable" in r.headers["cache-control"]
        assert c.get(v["assets"]["thumb_light"], headers={"If-None-Match": r.headers["etag"]}).status_code == 304


def test_hung_part_times_out_and_the_queue_goes_on(tmp_path):
    svc = service(tmp_path, workers=1)
    svc.pool_config.timeout_s = 3
    with TestClient(create_app(svc, web_dist=False)) as c:
        hung = upload(c, "SYN-HANG", STEP_BYTES.replace(b"HEADER;", b"HEADER;\n/* FAKE_HANG */"))
        after = upload(c, "SYN-NEXT")
        q = wait_idle(c)
        assert q["workers"]["timeouts"] == 1
        sub = c.get(f"/parts/{hung}", headers=U).json()
        assert sub["state"] == "failed" and "timed out after 3 s while projecting views" in sub["error"]
        assert c.get(f"/drafts/{after}", headers=U).status_code == 200


def test_queue_resumes_after_a_restart_without_losing_or_doubling_work(tmp_path, monkeypatch):
    monkeypatch.setenv("MFGR_FAKE_SLOW_S", "1.5")
    svc = service(tmp_path, workers=1)
    c = TestClient(create_app(svc, web_dist=False))
    c.__enter__()
    subs = [upload(c, f"SYN-R{i}") for i in range(4)]
    t0 = time.monotonic()
    while c.get("/queue", headers=U).json()["queue"]["running"] == 0:
        assert time.monotonic() - t0 < 60
        time.sleep(0.1)
    c.__exit__(None, None, None)  # the server stops mid-draft: workers are killed
    q = WorkQueue(svc.store).counts()
    assert q["running"] + q["queued"] >= 3
    monkeypatch.setenv("MFGR_FAKE_SLOW_S", "0")
    svc2 = service(tmp_path, workers=2)
    with TestClient(create_app(svc2, web_dist=False)) as c2:
        wait_idle(c2)
        rows = c2.get("/drafts", headers=U).json()
        assert sorted(d["id"] for d in rows["drafts"]) == sorted(subs)
        assert rows["pending"] == []
        n = svc2.store._q("SELECT COUNT(*) AS n FROM drafts")[0]["n"]
        audits = svc2.store._q("SELECT COUNT(*) AS n FROM audit WHERE action='drafted'")[0]["n"]
        assert n == 4 and audits == 4
        jobs = svc2.store._q("SELECT state, attempts FROM work_queue WHERE kind='draft'")
        assert all(j["state"] == "done" for j in jobs) and max(j["attempts"] for j in jobs) == 2


def test_a_job_interrupted_too_often_fails_with_the_reason(tmp_path):
    svc = service(tmp_path)
    wq = WorkQueue(svc.store, max_attempts=3)
    svc.store.add_submission("sub000000001", "x.step", {"part_number": "SYN-X"})
    jid = wq.enqueue("draft", "sub000000001", {"part": {}})
    svc.store._db.execute("UPDATE work_queue SET state='running', attempts=3, stage='sectioning' WHERE id=?", (jid,))
    with TestClient(create_app(svc, web_dist=False)) as c:
        sub = c.get("/parts/sub000000001", headers=U).json()
        assert sub["state"] == "failed" and "interrupted 3 times" in sub["error"] and "sectioning" in sub["error"]


def _seed(svc: Service, n: int) -> list[str]:
    from mfgr import pipeline
    from mfgr.model import PartInput

    ids = []
    for i in range(n):
        part = PartInput(part_number=f"SYN-{(i * 37) % n:03d}", revision="A", description=f"plate {i % 5}",
                         material="6061-T6" if i % 2 else None, quantity=5 if i % 3 else None,
                         project=["ALPHA", "BETA", None][i % 3], step_path=str(svc.data_dir / "x.step"))
        d = pipeline.run(part, svc.draft_dir(f"d{i:04d}"), fake_stages(), draft_id=f"d{i:04d}")
        svc.store.insert_draft(d)
        ids.append(d.id)
    return ids


@pytest.mark.parametrize("sort", ["updated", "part", "flags", "created"])
def test_cursor_pages_cover_the_list_exactly_once(tmp_path, sort):
    svc = Service(store=Store(tmp_path / "db"), data_dir=tmp_path / "data", stages=fake_stages(),
                  drawing_checker=passing_checker, use_pool=False)
    _seed(svc, 57)
    with TestClient(create_app(svc, web_dist=False)) as c:
        for filt in ({}, {"project": "ALPHA"}, {"q": "plate 3"}, {"status": "review"}, {"q": "syn-01"}):
            full = c.get("/drafts", params={"sort": sort, **filt}, headers=U).json()
            seen, cursor, pages = [], None, 0
            while True:
                params = {"sort": sort, "limit": 10, **filt, **({"cursor": cursor} if cursor else {})}
                body = c.get("/drafts", params=params, headers=U).json()
                assert body["total"] == len(full["drafts"])
                seen += [d["id"] for d in body["drafts"]]
                pages += 1
                cursor = body["next_cursor"]
                if not cursor:
                    break
            assert seen == [d["id"] for d in full["drafts"]], (sort, filt)
            assert len(set(seen)) == len(seen)
            assert pages == max(1, -(-len(seen) // 10))
        alpha = c.get("/drafts", params={"project": "ALPHA"}, headers=U).json()["drafts"]
        assert alpha and all(d["project"] == "ALPHA" for d in alpha)
        assert c.get("/drafts", params={"limit": 5, "cursor": "nonsense"}, headers=U).status_code == 422
        s = c.get("/drafts/summary", headers=U).json()
        assert s["total"] == 57 and s["review"] == 57 and s["projects"] == ["ALPHA", "BETA"]


def test_old_databases_are_backfilled_into_the_index(tmp_path):
    svc = Service(store=Store(tmp_path / "db"), data_dir=tmp_path / "data", stages=fake_stages(),
                  drawing_checker=passing_checker, use_pool=False)
    _seed(svc, 12)
    svc.store._db.execute("DELETE FROM draft_index")
    svc2 = Service(store=Store(tmp_path / "db"), data_dir=tmp_path / "data", stages=fake_stages(),
                   drawing_checker=passing_checker, use_pool=False)
    with TestClient(create_app(svc2, web_dist=False)) as c:
        t0 = time.monotonic()
        while True:
            rows = c.get("/drafts", headers=U).json()["drafts"]
            if len(rows) == 12 and all(r["decision_count"] is not None for r in rows):
                break
            assert time.monotonic() - t0 < 30
            time.sleep(0.1)


def test_assets_change_name_when_the_drawing_or_revision_changes(tmp_path):
    svc = service(tmp_path)
    with TestClient(create_app(svc, web_dist=False)) as c:
        did = upload(c, "SYN-ASSET")
        wait_idle(c)
        v1 = c.get(f"/drafts/{did}", headers=U).json()
        a1 = v1["assets"]
        f1 = c.get(f"/files/{did}/drawing.svg", headers=U)
        k1 = gate_key(svc.store.get_draft(did))
        # an inspection edit redraws the sheet (in a worker): new sheet bytes, new names
        r = c.patch(f"/drafts/{did}/inspection/C002", json={"nominal": 101.5}, headers=U)
        assert r.status_code == 200, r.text
        a2 = r.json()["assets"]
        assert a2["svg"] != a1["svg"] and a2["glb"] == a1["glb"]
        assert gate_key(svc.store.get_draft(did)) != k1
        f2 = c.get(f"/files/{did}/drawing.svg", headers=U)
        assert f2.headers["etag"] != f1.headers["etag"] and "101.5" in f2.text
        assert c.get(f"/files/{did}/drawing.svg", headers={**U, "If-None-Match": f2.headers["etag"]}).status_code == 304
        old = c.get(a1["svg"])  # the old name still serves the old bytes
        assert old.status_code == 200 and "101.5" not in old.text and "100.0" in old.text
        # a new revision of the draft gets its own manifest; the old revision keeps its own
        d = svc.store.get_draft(did)
        new = svc.store.new_revision(d, "j.engineer")
        svc._copy_files(did, new.id)
        r = c.patch(f"/drafts/{new.id}/inspection/C002", json={"nominal": 99.25}, headers=U)
        assert r.status_code == 200, r.text
        a3 = r.json()["assets"]
        assert a3["svg"] not in (a1["svg"], a2["svg"])
        assert c.get(f"/drafts/{did}", headers=U).json()["assets"]["svg"] == a2["svg"]
        row = {x["id"]: x for x in c.get("/drafts", headers=U).json()["drafts"]}
        assert row[new.id]["thumb"] is not None
