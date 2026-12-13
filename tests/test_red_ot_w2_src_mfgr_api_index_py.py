"""Regression tests for OpenTraveler W2 findings in mfgr.api.index."""

from __future__ import annotations

import threading
import pytest

from api_fakes import make_client, upload
from mfgr.api.index import COLUMNS, DraftIndex, LIST_COLUMNS, MAX_GATE_CACHE, MAX_PAGE_LIMIT
from mfgr.api.store import Store


def test_schema_migration_adds_missing_columns_on_legacy_db(tmp_path):
    """REM-OT-0091: DraftIndex migrates existing tables missing new columns via ALTER TABLE."""
    db_path = tmp_path / "legacy.sqlite3"
    store = Store(db_path)
    with store._lock:
        store._db.execute("DROP TABLE IF EXISTS draft_index")
        store._db.execute(
            "CREATE TABLE draft_index (id TEXT PRIMARY KEY, status TEXT NOT NULL, part_number TEXT NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
    idx = DraftIndex(store, counts=lambda _d: {}, assets=lambda _id: {})
    cols = {r["name"] for r in store._db.execute("PRAGMA table_info(draft_index)")}
    assert set(COLUMNS) <= cols
    assert idx.page(limit=10)["total"] == 0


def test_refresh_reads_assets_under_lock_and_tracks_failures(tmp_path):
    """REM-OT-0092 & REM-OT-0093: refresh serializes with set_assets_only and queues failed refreshes for retry."""
    client, svc, _ = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, part_number="IDX-1")
        entered = threading.Event()
        release = threading.Event()

        def slow_counts(d):
            entered.set()
            release.wait(timeout=2.0)
            return {"status": d.status.value, "decision_count": 0, "flag_count": 0}

        svc.index.counts = slow_counts
        t = threading.Thread(target=svc.index.refresh, args=(svc.store.get_draft(did),))
        t.start()
        assert entered.wait(timeout=2.0)
        svc.index.set_assets_only(did, {"thumb_light": "abc.webp"})
        release.set()
        t.join(timeout=2.0)
        assert svc.index.manifest(did) == {"thumb_light": "abc.webp"}

        # Broken refresh gets queued in failed_ids and surfaces degraded=True in summary
        def failing_assets(_did):
            raise RuntimeError("manifest read error")

        orig_assets = svc.index.assets
        svc.index.assets = failing_assets
        svc.index.refresh(svc.store.get_draft(did))
        assert did in svc.index.failed_ids()
        summ = svc.index.summary()
        assert summ["degraded"] is True and summ["degraded_count"] == 1 and summ["exact"] is False

        svc.index.assets = orig_assets
        svc.index.backfill_full()
        assert did not in svc.index.failed_ids()
        assert svc.index.summary()["degraded"] is False


def test_start_backfill_single_flight_and_clean_after_only(tmp_path):
    """REM-OT-0094: start_backfill avoids duplicate threads and skips after() when stopped or failed."""
    client, svc, _ = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, part_number="IDX-BF")
        with svc.store._lock:
            svc.store._db.execute("UPDATE draft_index SET version = 0 WHERE id=?", (did,))

        after_calls = []
        stop = threading.Event()
        stop.set()
        svc.index.start_backfill(stop=stop, after=lambda: after_calls.append(True))
        if svc.index._backfill is not None:
            svc.index._backfill.join(timeout=2.0)
        assert after_calls == []

        # Exception in backfill_full prevents after() from running; duplicate start_backfill does not spawn 2 threads
        orig_bf = svc.index.backfill_full

        def _err_bf(_stop=None):
            raise RuntimeError("backfill failure")

        svc.index.backfill_full = _err_bf
        svc.index._backfill = None
        svc.index.start_backfill(after=lambda: after_calls.append("err"))
        if svc.index._backfill is not None:
            svc.index._backfill.join(timeout=2.0)
        assert after_calls == []

        svc.index.backfill_full = orig_bf
        gate_ev = threading.Event()
        started_ev = threading.Event()

        def _slow_bf(_stop=None):
            started_ev.set()
            gate_ev.wait(timeout=2.0)
            return 0

        svc.index.backfill_full = _slow_bf
        svc.index._backfill = None
        svc.index.start_backfill()
        assert started_ev.wait(timeout=2.0)
        first_thread = svc.index._backfill
        svc.index.start_backfill()
        assert svc.index._backfill is first_thread
        gate_ev.set()
        first_thread.join(timeout=2.0)


def test_page_explicit_columns_clamped_limit_and_gate_cache_safety(tmp_path):
    """REM-OT-0095 & REM-OT-0096: page excludes search/indexed_at, validates/caps limit; gate_cache handles corrupt/overflow."""
    client, svc, _ = make_client(tmp_path)
    with client:
        upload(client, tmp_path, part_number="IDX-P1")
        with pytest.raises(ValueError, match="at least 1"):
            svc.index.page(limit=0)
        with pytest.raises(ValueError, match="at least 1"):
            svc.index.page(limit=-5)
        res = svc.index.page(limit=MAX_PAGE_LIMIT + 500)
        assert len(res["rows"]) == 1
        row_keys = set(res["rows"][0])
        assert set(LIST_COLUMNS) <= row_keys
        assert "search" not in row_keys and "indexed_at" not in row_keys

        # Corrupt JSON in gate_cache returns None and removes corrupt row
        with svc.store._lock:
            svc.store._db.execute("INSERT OR REPLACE INTO gate_cache (key, result, at) VALUES ('bad_k', '{corrupt', '2026-01-01')")
        assert svc.index.gate_get("bad_k") is None
        assert svc.store._q("SELECT 1 FROM gate_cache WHERE key='bad_k'") == []

        # gate_put caps table size at MAX_GATE_CACHE
        with svc.store._lock:
            rows = [(f"gk_{i}", '{"ok":true}', f"2026-01-01T00:00:{i % 60:02d}") for i in range(MAX_GATE_CACHE + 50)]
            svc.store._db.executemany("INSERT OR REPLACE INTO gate_cache (key, result, at) VALUES (?,?,?)", rows)
        svc.index.gate_put("gk_final", {"ok": True})
        cnt = svc.store._q("SELECT COUNT(*) AS n FROM gate_cache")[0]["n"]
        assert cnt <= MAX_GATE_CACHE
