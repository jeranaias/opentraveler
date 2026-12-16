"""REM-OT-1418 — environment-supplied pool settings must be range-checked.

``PoolConfig`` reads every knob straight out of the environment with no validation, so a
stray or hostile value turns the supervisor into a spawn/kill loop:

* ``MFGR_WORKER_MAX_JOBS=0`` — the supervisor retires an idle worker once
  ``done >= max_jobs``; a brand new worker has ``done == 0``, so it is killed the moment it
  is created and no task ever runs;
* ``MFGR_JOB_TIMEOUT_S=0`` — every task is already past its deadline when it starts, so it
  fails with "timed out after 0 s" before doing any work;
* negative ``MFGR_WORKERS`` / ``MFGR_WORKER_MEM_MB`` — workers that can never be scheduled
  and a memory cap that cannot be applied.

Each case below pins the documented behaviour: log a warning, then fall back to the
built-in default. Values that are already in range must keep working exactly as before.
"""

from __future__ import annotations

import logging

import pytest

from mfgr.jobs.pool import PoolConfig, WorkerPool

#: every environment knob ``PoolConfig`` reads; cleared between cases so a leaked value
#: from the shell or another test cannot change what a case measures.
ENV_KEYS = (
    "MFGR_WORKERS",
    "MFGR_INTERACTIVE_WORKERS",
    "MFGR_JOB_TIMEOUT_S",
    "MFGR_WORKER_MEM_MB",
    "MFGR_WORKER_MAX_JOBS",
    "MFGR_WORKER_PRIORITY",
    "MFGR_WORKER_IDLE_S",
)


@pytest.fixture
def clean_env(monkeypatch):
    """A monkeypatch with every pool knob removed, so defaults are the only source."""
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


@pytest.fixture
def baseline(clean_env):
    """The built-in defaults, measured before any case touches the environment."""
    return PoolConfig()


def _warning_messages(caplog) -> list[str]:
    return [rec.getMessage().lower() for rec in caplog.records if rec.levelno >= logging.WARNING]


def _warned_about(caplog, *needles: str) -> bool:
    """True when a warning names the offending knob (by env var or by field)."""
    return any(any(needle in msg for needle in needles) for msg in _warning_messages(caplog))


#: (env var, bad value, PoolConfig field, warning needles, in-range predicate)
OUT_OF_RANGE = [
    pytest.param("MFGR_WORKERS", "-1", "workers", ("mfgr_workers", "workers"),
                 lambda v: v >= 0, id="workers_negative"),
    pytest.param("MFGR_INTERACTIVE_WORKERS", "-3", "interactive_workers",
                 ("mfgr_interactive_workers", "interactive_workers"),
                 lambda v: v >= 0, id="interactive_workers_negative"),
    pytest.param("MFGR_JOB_TIMEOUT_S", "0", "timeout_s", ("mfgr_job_timeout_s", "timeout"),
                 lambda v: v > 0, id="timeout_zero"),
    pytest.param("MFGR_JOB_TIMEOUT_S", "-5", "timeout_s", ("mfgr_job_timeout_s", "timeout"),
                 lambda v: v > 0, id="timeout_negative"),
    pytest.param("MFGR_WORKER_MEM_MB", "-1024", "mem_mb", ("mfgr_worker_mem_mb", "mem_mb", "memory"),
                 lambda v: v >= 0, id="mem_mb_negative"),
    pytest.param("MFGR_WORKER_MAX_JOBS", "0", "max_jobs", ("mfgr_worker_max_jobs", "max_jobs"),
                 lambda v: v >= 1, id="max_jobs_zero"),
    pytest.param("MFGR_WORKER_MAX_JOBS", "-1", "max_jobs", ("mfgr_worker_max_jobs", "max_jobs"),
                 lambda v: v >= 1, id="max_jobs_negative"),
    pytest.param("MFGR_WORKER_IDLE_S", "0", "idle_stop_s", ("mfgr_worker_idle_s", "idle"),
                 lambda v: v > 0, id="idle_stop_zero"),
    pytest.param("MFGR_WORKER_IDLE_S", "-1", "idle_stop_s", ("mfgr_worker_idle_s", "idle"),
                 lambda v: v > 0, id="idle_stop_negative"),
]


@pytest.mark.parametrize("var,value,field_name,needles,in_range", OUT_OF_RANGE)
def test_out_of_range_env_value_falls_back_to_default(
    clean_env, caplog, baseline, var, value, field_name, needles, in_range
):
    """A bad knob warns and is replaced by the default, never handed to the supervisor."""
    clean_env.setenv(var, value)

    with caplog.at_level(logging.WARNING):
        cfg = PoolConfig()

    assert getattr(cfg, field_name) == getattr(baseline, field_name), (
        f"{var}={value} was accepted; {field_name} must fall back to the built-in default"
    )
    assert in_range(getattr(cfg, field_name)), f"{field_name} is still outside its allowed range"
    assert _warned_about(caplog, *needles), f"{var}={value} was ignored without a warning"


def test_zero_max_jobs_cannot_retire_a_fresh_worker(clean_env, caplog):
    """The spawn/kill thrash: ``done >= max_jobs`` must never be true for a new worker."""
    clean_env.setenv("MFGR_WORKER_MAX_JOBS", "0")

    with caplog.at_level(logging.WARNING):
        cfg = PoolConfig()

    # the supervisor retires an idle worker once ``done >= max_jobs``; a brand new worker has
    # ``done == 0``, so an unvalidated 0 kills it before it can pick up a single task.
    assert not (0 >= cfg.max_jobs), "a fresh worker would be retired before running any task"


def test_zero_timeout_does_not_expire_a_task_that_just_started(clean_env, caplog):
    """The instant-timeout symptom: a task must have a positive deadline to burn."""
    clean_env.setenv("MFGR_JOB_TIMEOUT_S", "0")

    with caplog.at_level(logging.WARNING):
        cfg = PoolConfig()

    elapsed_s = 0.001  # the supervisor's first look at a task it has just handed out
    assert not (elapsed_s > cfg.timeout_s), "every task would fail as already timed out"


def test_pool_is_built_from_a_sanitised_environment(clean_env, caplog):
    """The pool never carries an unusable setting into worker spawn or kill decisions."""
    clean_env.setenv("MFGR_WORKER_MAX_JOBS", "0")
    clean_env.setenv("MFGR_JOB_TIMEOUT_S", "-1")
    clean_env.setenv("MFGR_WORKER_MEM_MB", "-2048")
    clean_env.setenv("MFGR_WORKERS", "-2")

    with caplog.at_level(logging.WARNING):
        pool = WorkerPool(PoolConfig())

    assert pool.cfg.max_jobs >= 1
    assert pool.cfg.timeout_s > 0
    assert pool.cfg.mem_mb >= 0
    assert pool.cfg.workers >= 0


def test_valid_environment_values_are_still_honoured(clean_env):
    """In-range values — including the boundaries — keep their existing meaning."""
    clean_env.setenv("MFGR_WORKERS", "4")
    clean_env.setenv("MFGR_INTERACTIVE_WORKERS", "0")
    clean_env.setenv("MFGR_JOB_TIMEOUT_S", "12.5")
    clean_env.setenv("MFGR_WORKER_MEM_MB", "0")  # 0 means "no cap", not "invalid"
    clean_env.setenv("MFGR_WORKER_MAX_JOBS", "1")
    clean_env.setenv("MFGR_WORKER_IDLE_S", "1.5")

    cfg = PoolConfig()

    assert cfg.workers == 4
    assert cfg.interactive_workers == 0
    assert cfg.timeout_s == pytest.approx(12.5)
    assert cfg.mem_mb == 0
    assert cfg.max_jobs == 1
    assert cfg.idle_stop_s == pytest.approx(1.5)


def test_unparsable_environment_values_keep_their_existing_fallback(clean_env, baseline):
    """Garbage already fell back to the default; range checking must not change that."""
    clean_env.setenv("MFGR_WORKERS", "many")
    clean_env.setenv("MFGR_JOB_TIMEOUT_S", "")
    clean_env.setenv("MFGR_WORKER_MAX_JOBS", "not-a-number")

    cfg = PoolConfig()

    assert cfg.workers == baseline.workers
    assert cfg.timeout_s == baseline.timeout_s
    assert cfg.max_jobs == baseline.max_jobs
