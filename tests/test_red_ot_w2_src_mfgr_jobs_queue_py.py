"""Reproducer tests for the work-queue contract in ``src/mfgr/jobs/queue.py``.

Each test here pins one behaviour the queue must have for the API to stay honest:

* ``enqueue`` must not silently throw away a newer payload/priority when it reuses an
  active job of the same ``(ref, kind)``.
* ``update_payload`` must stamp ``updated_at`` and publish the change through the
  version counter the web polls, and must never rewrite a terminal job.
* ``finish`` must be callable from inside the caller's transaction (the caller already
  holds ``Store._lock``), i.e. it must not re-acquire a non-reentrant lock.
* ``stages`` must pick one active job per ref deterministically and never report a
  ``None`` stage for a job that is running.
* ``_row`` must survive a corrupt payload instead of taking readers down with it.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from mfgr.api.store import Store
from mfgr.jobs.queue import WorkQueue


@pytest.fixture
def store():
    """A fresh in-memory store per test, so a wedged lock cannot poison another test."""
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture
def queue(store: Store) -> WorkQueue:
    return WorkQueue(store)


# ---------------------------------------------------------------------------
# enqueue: reusing an active job must not discard the newer request
# ---------------------------------------------------------------------------


def test_enqueue_reuses_queued_job_and_applies_new_payload_and_priority(queue, store):
    """A queued job of the same (ref, kind) is reused, but the new request wins."""
    first = queue.enqueue("draft", "OT-1", {"part": "OT-1", "rev": 1}, priority=0)
    again = queue.enqueue("draft", "OT-1", {"part": "OT-1", "rev": 2}, priority=7)

    assert again == first, "an active job of the same kind for the same ref must be reused"

    row = queue.get(again)
    assert row is not None
    assert row["state"] == "queued", "reusing a queued job must leave it queued"
    assert row["payload"] == {"part": "OT-1", "rev": 2}, (
        "the queued job still carries the discarded first payload; the newer request "
        "must replace it")
    assert row["priority"] == 7, "the newer request's priority must take effect"


def test_enqueue_leaves_a_running_job_untouched(queue, store):
    """Work already in flight keeps its payload; only queued rows are refreshed."""
    job_id = queue.enqueue("draft", "OT-2", {"part": "OT-2", "rev": 1}, priority=0)
    assert queue.claim(("draft",)) is not None

    again = queue.enqueue("draft", "OT-2", {"part": "OT-2", "rev": 2}, priority=9)

    assert again == job_id
    row = queue.get(job_id)
    assert row["state"] == "running"
    assert row["payload"] == {"part": "OT-2", "rev": 1}, (
        "a running job must not have its payload swapped underneath the worker")
    assert row["priority"] == 0


# ---------------------------------------------------------------------------
# update_payload: visible to pollers, timestamped, never rewrites finished work
# ---------------------------------------------------------------------------


def test_update_payload_stamps_updated_at_and_bumps_version(queue, store):
    """Pollers watch the version counter; a payload change has to move it."""
    job_id = queue.enqueue("draft", "OT-3", {"stage": "precheck"}, priority=0)
    before = queue.version()
    original = queue.get(job_id)
    time.sleep(0.005)  # updated_at has millisecond precision

    queue.update_payload(job_id, {"stage": "routing"})

    row = queue.get(job_id)
    assert row["payload"] == {"stage": "routing"}
    assert row["updated_at"] > original["updated_at"], (
        "update_payload left updated_at stale, so the row looks untouched")
    assert queue.version() > before, (
        "update_payload did not bump the version counter, so pollers never see the change")


def test_update_payload_does_not_rewrite_a_terminal_job(queue, store):
    """A done/failed job is history: its payload must stay as it was recorded."""
    job_id = queue.enqueue("draft", "OT-4", {"stage": "precheck"}, priority=0)
    queue.claim(("draft",))
    queue.finish(job_id, ok=True)

    queue.update_payload(job_id, {"stage": "tampered"})

    row = queue.get(job_id)
    assert row["state"] == "done"
    assert row["payload"] == {"stage": "precheck"}, (
        "update_payload rewrote a terminal job; it must be restricted to queued/running")


# ---------------------------------------------------------------------------
# finish: callable from inside the caller's transaction
# ---------------------------------------------------------------------------


def test_finish_is_callable_while_the_caller_holds_the_store_lock(queue, store):
    """The result is stored in the caller's transaction, which already holds the lock."""
    job_id = queue.enqueue("draft", "OT-5", {"stage": "precheck"}, priority=0)
    assert queue.claim(("draft",)) is not None

    outcome: dict = {}

    def run_inside_caller_transaction():
        with store._lock:  # the caller's transaction, exactly as the runner does it
            try:
                queue.finish(job_id, ok=True)
                outcome["ok"] = True
            except BaseException as exc:  # noqa: BLE001 - reported, not swallowed
                outcome["error"] = exc

    worker = threading.Thread(target=run_inside_caller_transaction, daemon=True)
    worker.start()
    worker.join(timeout=5)

    assert not worker.is_alive(), (
        "finish() blocked while the caller already held Store._lock: it must not "
        "re-acquire a non-reentrant lock (or the lock must be reentrant)")
    assert "error" not in outcome, f"finish() raised inside the caller's transaction: {outcome.get('error')!r}"
    assert queue.get(job_id)["state"] == "done"


# ---------------------------------------------------------------------------
# stages: one deterministic answer per ref, never None for a running job
# ---------------------------------------------------------------------------


def test_stages_reports_a_stage_for_a_running_job_with_no_stage_recorded(queue, store):
    """A running row whose stage was never written must not surface as None."""
    job_id = queue.enqueue("draft", "OT-6", {"stage": "precheck"}, priority=0)
    assert queue.claim(("draft",)) is not None
    store._db.execute("UPDATE work_queue SET stage=NULL WHERE id=?", (job_id,))

    stages = queue.stages(["OT-6"])

    assert stages["OT-6"] is not None, (
        "stages() returned None for a running job, which callers render as a blank card")
    assert isinstance(stages["OT-6"], str)


def test_stages_picks_the_highest_priority_active_job_deterministically(queue, store):
    """Several active kinds for one ref: the winner is stable and priority-ordered."""
    queue.enqueue("low_kind", "OT-7", {"i": 1}, priority=1)
    queue.enqueue("high_kind", "OT-7", {"i": 2}, priority=9)
    store._db.execute("UPDATE work_queue SET state='running', stage='low-stage' WHERE kind='low_kind'")
    store._db.execute("UPDATE work_queue SET state='running', stage='high-stage' WHERE kind='high_kind'")

    seen = {queue.stages(["OT-7"])["OT-7"] for _ in range(5)}

    assert len(seen) == 1, f"stages() flip-flopped between active jobs for one ref: {seen}"
    assert seen == {"high-stage"}, (
        "stages() must order by priority DESC (with created_at/id tiebreakers) per ref")


# ---------------------------------------------------------------------------
# _row: a corrupt payload is data loss to report, not a crash for every reader
# ---------------------------------------------------------------------------


def test_row_survives_a_corrupt_payload(queue, store):
    """Unparseable payload JSON degrades to an empty payload instead of raising."""
    job_id = queue.enqueue("draft", "OT-8", {"stage": "precheck"}, priority=0)
    store._db.execute("UPDATE work_queue SET payload=? WHERE id=?", ("{not json", job_id))

    row = queue.get(job_id)

    assert row is not None
    assert row["payload"] == {}, "a corrupt payload must read back as empty, not raise"
    assert row["state"] == "queued", "the rest of the row must still be readable"


def test_row_without_payload_still_omits_the_field(queue, store):
    """The payload=False path is unaffected by payload parsing."""
    job_id = queue.enqueue("draft", "OT-9", {"stage": "precheck"}, priority=0)
    store._db.execute("UPDATE work_queue SET payload=? WHERE id=?", ("{not json", job_id))

    row = queue._row(store._db.execute("SELECT * FROM work_queue WHERE id=?", (job_id,)).fetchone(),
                     payload=False)

    assert "payload" not in row
    assert row["id"] == job_id


def test_valid_payload_is_still_parsed(queue, store):
    """The corrupt-payload guard must not swallow well-formed payloads."""
    job_id = queue.enqueue("draft", "OT-10", {"stage": "routing", "n": 3}, priority=0)

    row = queue.get(job_id)

    assert row["payload"] == json.loads(json.dumps({"stage": "routing", "n": 3}))
