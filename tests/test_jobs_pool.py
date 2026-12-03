"""The supervised worker pool: a crash or a hang fails one task with the stage it was in,
the worker is replaced and the other tasks carry on."""

import time

import pytest

from mfgr.jobs.pool import PoolConfig, Task, TaskFailed, WorkerPool

pytestmark = pytest.mark.timeout(120, method="thread")


def cfg(**kw) -> PoolConfig:
    base = dict(workers=2, interactive_workers=1, timeout_s=60, mem_mb=0, max_jobs=50, priority="below_normal",
                idle_stop_s=300)
    return PoolConfig(**{**base, **kw})


@pytest.fixture
def pool():
    p = WorkerPool(cfg()).start()
    yield p
    p.stop()


def test_results_come_back(pool):
    futs = [pool.submit(Task("pool_fakes:square", {"x": i})) for i in range(6)]
    assert sorted(f.result(60) for f in futs) == [0, 1, 4, 9, 16, 25]


def test_crashed_worker_fails_only_its_task_and_is_replaced(pool):
    bad = pool.submit(Task("pool_fakes:crash", {}, label="drafting PART-1"))
    good = [pool.submit(Task("pool_fakes:square", {"x": i})) for i in range(4)]
    with pytest.raises(TaskFailed) as e:
        bad.result(60)
    assert e.value.kind == "crashed" and e.value.stage == "sectioning"
    assert "worker crashed while sectioning" in str(e.value) and "PART-1" in str(e.value)
    assert "retry" in str(e.value) and "native CAD" in str(e.value)
    assert sorted(f.result(60) for f in good) == [0, 1, 4, 9]
    assert pool.submit(Task("pool_fakes:square", {"x": 7})).result(60) == 49
    assert pool.snapshot()["crashes"] == 1


def test_hung_task_times_out_and_the_pool_goes_on(pool):
    t0 = time.monotonic()
    hung = pool.submit(Task("pool_fakes:hang", {}, timeout_s=2, label="drafting PART-2"))
    ok = pool.submit(Task("pool_fakes:square", {"x": 3}))
    with pytest.raises(TaskFailed) as e:
        hung.result(60)
    assert e.value.kind == "timeout" and "timed out after 2 s while sleeping" in str(e.value)
    assert time.monotonic() - t0 < 30
    assert ok.result(60) == 9
    assert pool.submit(Task("pool_fakes:square", {"x": 4})).result(60) == 16
    assert pool.snapshot()["timeouts"] == 1


def test_an_exception_is_reported_with_its_stage(pool):
    with pytest.raises(TaskFailed) as e:
        pool.submit(Task("pool_fakes:boom", {})).result(60)
    assert e.value.kind == "error" and e.value.stage == "routing" and "no work center" in str(e.value)
    assert "ValueError" in (e.value.detail or "")
    assert pool.snapshot()["crashes"] == 0


def test_interactive_work_does_not_wait_behind_bulk_work():
    p = WorkerPool(cfg(workers=1, interactive_workers=1)).start()
    try:
        bulk = [p.submit(Task("pool_fakes:slow", {"s": 3, "x": i})) for i in range(3)]
        time.sleep(0.5)
        t0 = time.monotonic()
        fast = p.submit(Task("pool_fakes:square", {"x": 5}, interactive=True))
        assert fast.result(60) == 25
        assert time.monotonic() - t0 < 2.5  # not after the 9 s of bulk work
        assert [f.result(60) for f in bulk] == [0, 1, 2]
    finally:
        p.stop()


def test_workers_are_recycled_after_max_jobs():
    p = WorkerPool(cfg(workers=1, max_jobs=2)).start()
    try:
        pids = [p.submit(Task("pool_fakes:pid", {})).result(60) for _ in range(4)]
        assert len(set(pids)) == 2
        assert p.snapshot()["recycled"] >= 1
    finally:
        p.stop()


def test_memory_cap_kills_only_that_worker(tmp_path):
    p = WorkerPool(cfg(workers=1, mem_mb=1500)).start()
    try:
        with pytest.raises(TaskFailed) as e:
            p.submit(Task("pool_fakes:hog", {}, label="drafting PART-3")).result(90)
        assert e.value.kind in ("crashed", "error")
        assert p.submit(Task("pool_fakes:square", {"x": 2})).result(60) == 4
    finally:
        p.stop()


def test_submit_never_waits_for_a_worker_that_is_still_starting():
    # a big task for a worker still importing: the pipe write blocks until the worker reads,
    # which must stall neither the supervisor nor a request that submits or polls
    p = WorkerPool(cfg(workers=1), warm=("pool_slow_import",)).start()
    try:
        big = p.submit(Task("pool_fakes:square", {"x": 2, "pad": "x" * 4_000_000}))
        time.sleep(0.5)  # the supervisor has handed it to the starting worker
        t0 = time.monotonic()
        later = [p.submit(Task("pool_fakes:square", {"x": i}, interactive=True)) for i in range(3)]
        snap = p.snapshot()
        assert time.monotonic() - t0 < 0.5
        assert snap["started"] >= 1
        assert big.result(60) == 4
        assert sorted(f.result(60) for f in later) == [0, 1, 4]
    finally:
        p.stop()
