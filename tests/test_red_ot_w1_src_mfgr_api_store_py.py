"""Regression tests for OT-W1-API-STORE-PY (REM-OT-0161, REM-OT-0160, REM-OT-0163)."""

from __future__ import annotations

import sqlite3
import threading

import pytest

from mfgr.api.store import RevisionConflict, Store, content_hash
from mfgr.model import (
    BBox,
    Confidence,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    PartGeometry,
    PartInput,
    Routing,
    StockKind,
    Vec3,
)


def _draft(draft_id: str = "d-store-1") -> Draft:
    c = Confidence(score=0.95, ready=True)
    part = PartInput(part_number="STR-1", revision="A", description="Bracket", material="6061-T6")
    geo = PartGeometry(
        source_file="bracket.step",
        bbox=BBox(min=Vec3(x=0, y=0, z=0), max=Vec3(x=10, y=10, z=10)),
        volume_mm3=1000,
        surface_area_mm2=600,
        face_count=6,
        is_rotational=False,
        is_sheet_metal=False,
        stock=StockKind.plate,
        stock_size_mm=(15, 15, 15),
        removed_volume_mm3=2375,
        features=[],
    )
    return Draft(
        id=draft_id,
        part=part,
        geometry=geo,
        routing=Routing(part_number="STR-1", revision="A", operations=[]),
        inspection=InspectionPlan(part_number="STR-1", revision="A", characteristics=[]),
        drawing=Drawing(
            part_number="STR-1",
            revision="A",
            views=["front"],
            dimensions=[],
            svg_path="",
            pdf_path="",
            dxf_path="",
            confidence=c,
        ),
        status=DraftStatus.released,
    )


def test_tx_releases_rlock_on_begin_failure_and_supports_nested_savepoints(tmp_path):
    """REM-OT-0161: failing BEGIN must release _lock; nested tx() uses savepoints cleanly."""
    db_path = tmp_path / "tx.sqlite3"
    store = Store(db_path)
    store.insert_draft(_draft("d-tx"))

    # Hold SQLite write lock from another connection so BEGIN IMMEDIATE fails immediately.
    blocker = sqlite3.connect(str(db_path), isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    store._db.execute("PRAGMA busy_timeout=0")
    try:
        with pytest.raises(sqlite3.OperationalError):
            with store.tx():
                pytest.fail("should not enter body when BEGIN fails")
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()

    assert store._tx_depth == 0
    # Verify from a second thread that RLock count returned to zero (not leaked!).
    acquired: list[bool] = []

    def _probe():
        got = store._lock.acquire(blocking=False)
        if got:
            store._lock.release()
        acquired.append(got)

    t = threading.Thread(target=_probe)
    t.start()
    t.join(timeout=5)
    assert acquired == [True]

    # Nested tx() savepoint isolation: inner exception rolls back inner write without aborting outer tx.
    with store.tx():
        store.audit("d-tx", "alice", "outer_ok", "field", None, "keep")
        with pytest.raises(RuntimeError, match="inner abort"):
            with store.tx():
                store.audit("d-tx", "alice", "inner_bad", "field", None, "drop")
                raise RuntimeError("inner abort")
        with store.tx():
            store.audit("d-tx", "alice", "inner_ok", "field", None, "keep2")

    actions = [a["action"] for a in store.audit_trail("d-tx")]
    assert actions == ["outer_ok", "inner_ok"]


def test_new_revision_atomic_under_threads_and_handles_conflict(tmp_path, monkeypatch):
    """REM-OT-0160: concurrent new_revision calls allocate sequential unique revisions cleanly."""
    store = Store(tmp_path / "rev.sqlite3")
    root = _draft("d-rev-0")
    store.insert_draft(root)

    barrier = threading.Barrier(6)
    created: list[str] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def _worker(i: int):
        try:
            barrier.wait()
            rev = store.new_revision(root, f"eng{i}")
            with lock:
                created.append(rev.id)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert errors == []
    assert sorted(created) == [f"d-rev-0-r{i}" for i in range(2, 8)]

    # Persistent IntegrityError surfaces RevisionConflict cleanly rather than 500.
    monkeypatch.setattr(
        store,
        "insert_draft",
        lambda *a, **k: (_ for _ in ()).throw(sqlite3.IntegrityError("UNIQUE constraint failed")),
    )
    with pytest.raises(RevisionConflict):
        store.new_revision(root, "alice")
    assert store._tx_depth == 0


def test_approval_mutations_always_emit_append_only_audit_rows(tmp_path):
    """REM-OT-0163: record_approval, record_approval_terms, clear_approval write audit entries."""
    store = Store(tmp_path / "appr.sqlite3")
    d = _draft("d-appr")
    store.insert_draft(d)
    sha = content_hash(d)

    with store.tx():
        store.record_approval(d.id, "boss", "2026-01-01T00:00:00Z", sha, [], actor="boss", reason="ok")
        store.record_approval_terms(d.id, "filesha-1", True, actor="boss", reason="waiver reason")
        store.clear_approval(d.id, actor="alice", reason="edited dimension")

    trail = store.audit_trail(d.id)
    by_action = {a["action"]: a for a in trail}
    assert "approval_recorded" in by_action
    assert by_action["approval_recorded"]["new"]["content_sha256"] == sha
    assert "approval_terms_recorded" in by_action
    assert by_action["approval_terms_recorded"]["new"]["without_drawing"] is True
    assert "approval_cleared" in by_action
    assert by_action["approval_cleared"]["old"]["content_sha256"] == sha
    assert by_action["approval_cleared"]["new"] is None
    assert by_action["approval_cleared"]["actor"] == "alice"
    assert by_action["approval_cleared"]["reason"] == "edited dimension"
