"""Regression tests for OpenTraveler W2 findings in mfgr.jobs.pool."""

from __future__ import annotations

import queue
import threading
import time
import pytest

from mfgr.jobs.pool import PoolConfig, Task, TaskFailed, WorkerPool, _Worker, _resolve


def test_workers_zero_inline_mode_executes_without_hanging():
    """REM-OT-1416: workers=0 runs submitted allowlisted tasks inline and populates future."""
    pool = WorkerPool(PoolConfig(workers=0, interactive_workers=0, mem_mb=0))
    stages = []
    fut = pool.submit(Task("pool_fakes:square", {"x": 7}, on_progress=stages.append))
    assert fut.result(timeout=5) == 49
    assert stages == ["squaring"]
    assert pool.stats.completed == 1

    fut_err = pool.submit(Task("pool_fakes:boom", {}))
    with pytest.raises(TaskFailed, match="no work center"):
        fut_err.result(timeout=5)
    assert pool.stats.failed == 1


def test_handler_allowlist_blocks_arbitrary_and_private_targets():
    """REM-OT-1417: _resolve and submit reject non-allowlisted modules and private handlers."""
    pool = WorkerPool(PoolConfig(workers=0, interactive_workers=0, mem_mb=0))
    for bad in ("os:system", "builtins:eval", "subprocess:run", "mfgr.jobs.tasks:_hook", "bad_path"):
        with pytest.raises(ValueError):
            _resolve(bad)
        with pytest.raises(ValueError):
            pool.submit(Task(bad, {}))


def test_stop_resolves_inflight_futures_and_retire_kill_unblocks_sender():
    """REM-OT-1419 & REM-OT-1420: stop() resolves active task future; _retire(kill=True) stops _sender thread."""
    pool = WorkerPool(PoolConfig(workers=1, interactive_workers=0, timeout_s=30, mem_mb=0))
    pool.start()
    try:
        fut = pool.submit(Task("pool_fakes:hang", {}))
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not any(w.task is not None for w in pool._workers):
            time.sleep(0.05)
        assert any(w.task is not None for w in pool._workers)
        pool.stop(timeout=2.0)
        assert fut.done()
        with pytest.raises(TaskFailed, match="stopped"):
            fut.result(timeout=1.0)
    finally:
        pool.stop(timeout=2.0)

    # Verify _retire(kill=True) unblocks _sender cleanly
    class _DummyJob:
        def peak_mb(self):
            return 0.0

        def kill(self):
            pass

        def close(self):
            pass

    class _DummyProc:
        pid = 999999

        def is_alive(self):
            return False

        def join(self, _t=None):
            pass

    class _DummyConn:
        def send(self, _m):
            raise AssertionError("killed sender must not send None down pipe")

        def close(self):
            pass

    w = _Worker(proc=_DummyProc(), conn=_DummyConn(), job=_DummyJob(), interactive=False, outbox=queue.SimpleQueue())
    sender_t = threading.Thread(target=pool._sender, args=(w,), daemon=True)
    w.sender = sender_t
    sender_t.start()
    pool._workers.append(w)
    pool._retire(w, kill=True)
    sender_t.join(timeout=2.0)
    assert not sender_t.is_alive()


def test_feeder_and_progress_callbacks_run_outside_pool_lock():
    """REM-OT-1421, REM-OT-1422, REM-OT-1423: feeder and on_progress do not hold pool._lock; dead sender triggers retire."""
    pool_lock_in_feeder = []
    pool_lock_in_progress = []
    done_ev = threading.Event()
    fed = [False]

    def feeder():
        pool_lock_in_feeder.append(pool._lock._is_owned())
        if fed[0]:
            return None
        fed[0] = True
        t = Task(
            "pool_fakes:square",
            {"x": 3},
            on_progress=lambda _s: pool_lock_in_progress.append(pool._lock._is_owned()),
        )
        t.future.add_done_callback(lambda _f: done_ev.set())
        return t

    pool = WorkerPool(PoolConfig(workers=1, interactive_workers=0, timeout_s=30, mem_mb=0), feeder=feeder)
    pool.start()
    try:
        assert done_ev.wait(timeout=15.0)
        assert pool_lock_in_feeder and all(x is False for x in pool_lock_in_feeder)
        assert all(x is False for x in pool_lock_in_progress)

        # _start refuses dead sender / send_error
        class _BadProc:
            pid = 88888

            def is_alive(self):
                return True

            def kill(self):
                pass

            def join(self, _timeout=None):
                pass

        class _DummyJob2:
            def peak_mb(self):
                return 0.0

            def kill(self):
                pass

            def close(self):
                pass

        class _DummyConn2:
            def close(self):
                pass

        w_bad = _Worker(
            proc=_BadProc(), conn=_DummyConn2(), job=_DummyJob2(), interactive=False, send_error="BrokenPipe"
        )
        pool._workers.append(w_bad)
        t_bad = Task("pool_fakes:square", {"x": 2}, label="BAD")
        pool._start(w_bad, t_bad)
        assert t_bad.future.done()
        with pytest.raises(TaskFailed, match="worker unavailable"):
            t_bad.future.result()
    finally:
        pool.stop(timeout=2.0)
