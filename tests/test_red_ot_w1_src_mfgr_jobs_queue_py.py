"""Regression tests for the persistent work queue (``src/mfgr/jobs/queue.py``).

Covers three defects:

* the queue schema creates an index on the ``submissions`` table, which the queue
  module does not own or create, so initialising the queue against a store without
  that table raises ``sqlite3.OperationalError``;
* ``max_attempts`` is only consulted by ``resume()``, never on the live
  claim/requeue path, so a job can be retried indefinitely;
* ``finish()`` updates any row regardless of its state, so a late duplicate can
  overwrite a terminal ``done``/``failed`` result or complete a job that was never
  claimed.
"""

from __future__ import annotations

import pytest

from mfgr.api.store import Store
from mfgr.jobs.queue import WorkQueue


@pytest.fixture
def queue():
    """A work queue over an in-memory store with a small attempt cap."""
    store = Store(":memory:")
    try:
        yield WorkQueue(store, max_attempts=2)
    finally:
        store.close()


# ----- REM-OT-1432: schema must not depend on a table the queue does not own -----


def test_queue_init_survives_a_store_without_the_submissions_table(tmp_path):
    """Initialising the queue must not fail when the foreign ``submissions`` table
    is absent: the index on it must be guarded or owned by the module that creates
    the table."""
    store = Store(tmp_path / "queue.db")
    store._db.execute("DROP TABLE submissions")
    try:
        WorkQueue(store)  # must not raise sqlite3.OperationalError
    finally:
        store.close()


def test_queue_init_still_works_with_the_submissions_table_present(tmp_path):
    """Backwards compatibility: the normal store layout keeps working."""
    store = Store(tmp_path / "queue.db")
    try:
        q = WorkQueue(store)
        assert q.counts() == {"queued": 0, "running": 0, "done": 0, "failed": 0}
    finally:
        store.close()


# ----- REM-OT-1433: max_attempts must be enforced on the live claim/requeue path -----


def test_requeue_fails_a_job_that_has_exhausted_its_attempts(queue):
    """After ``max_attempts`` claims, ``requeue`` must mark the job failed instead
    of putting it back in the queue for another retry."""
    queue.enqueue("draft", "ref-1", {})

    job = queue.claim()
    assert job is not None
    assert job["attempts"] == 1
    queue.finish(job["id"], ok=False, error="boom")
    queue.requeue(job["id"], "retry")
    # the first retry is still allowed
    assert queue.get(job["id"])["state"] == "queued"

    job = queue.claim()
    assert job is not None
    assert job["attempts"] == 2  # == max_attempts
    queue.finish(job["id"], ok=False, error="boom")
    queue.requeue(job["id"], "retry")

    row = queue.get(job["id"])
    assert row["state"] == "failed"
    assert queue.claim() is None


def test_claim_skips_jobs_already_at_the_attempt_cap(queue):
    """``claim`` must not hand out a job whose attempt count has reached the cap."""
    queue.enqueue("draft", "ref-1", {})
    queue.store._db.execute("UPDATE work_queue SET attempts=2 WHERE ref='ref-1'")

    assert queue.claim() is None


# ----- REM-OT-1434: finish() must guard on state and detect no-op updates -----


def test_finish_cannot_overwrite_a_terminal_state(queue):
    """A second ``finish`` on an already-done job must not resurrect it as failed;
    raising on the no-op update is an acceptable alternative to skipping."""
    queue.enqueue("draft", "ref-1", {})
    job = queue.claim()
    queue.finish(job["id"], ok=True)
    assert queue.get(job["id"])["state"] == "done"

    try:
        queue.finish(job["id"], ok=False, error="late duplicate")
    except Exception:
        pass  # raising when no running row matched is a valid guard

    after = queue.get(job["id"])
    assert after["state"] == "done"
    assert after["error"] is None


def test_finish_does_not_complete_a_job_that_was_never_claimed(queue):
    """``finish`` is restricted to running jobs: a queued job must not be marked
    done by a stray or duplicated completion call."""
    job_id = queue.enqueue("draft", "ref-1", {})

    try:
        queue.finish(job_id, ok=True)
    except Exception:
        pass  # raising when no running row matched is a valid guard

    assert queue.get(job_id)["state"] == "queued"
