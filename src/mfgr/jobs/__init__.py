"""The job runner's parts: a supervised pool of worker processes (pool), their resource
limits (limits), the STEP pre-check (precheck), the persistent queue (queue) and what the
workers run (tasks). The API side is mfgr.api.runner; see docs/performance.md.

Authentication and authorization occur at the HTTP seam (:mod:`mfgr.api.runner` /
:mod:`mfgr.api.app`) and STEP pre-checks (:func:`precheck`) inspect inputs before jobs are
enqueued onto ``WorkQueue`` and dispatched to allowlisted worker handlers.
"""

from __future__ import annotations

import importlib
from typing import Any

__all__ = (
    "PoolConfig",
    "PoolStats",
    "Task",
    "TaskFailed",
    "WorkQueue",
    "WorkerPool",
    "job_timeout",
    "precheck",
)

_EXPORTS = {
    "PoolConfig": ("mfgr.jobs.pool", "PoolConfig"),
    "PoolStats": ("mfgr.jobs.pool", "PoolStats"),
    "Task": ("mfgr.jobs.pool", "Task"),
    "TaskFailed": ("mfgr.jobs.pool", "TaskFailed"),
    "WorkerPool": ("mfgr.jobs.pool", "WorkerPool"),
    "WorkQueue": ("mfgr.jobs.queue", "WorkQueue"),
    "job_timeout": ("mfgr.jobs.precheck", "job_timeout"),
    "precheck": ("mfgr.jobs.precheck", "precheck"),
}


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    return getattr(importlib.import_module(mod_name), attr)
