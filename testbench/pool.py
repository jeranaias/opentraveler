"""One process pool for the testbench: spawn start method on every platform (fork
after the in-process Carbon mock or OCCT has started threads can deadlock the
children), inline when workers <= 1, and a hard deadline that kills the workers and
raises instead of waiting forever. A worker that dies is reported by the executor
(BrokenProcessPool) rather than leaving the parent waiting."""

from __future__ import annotations

import logging
import math
import multiprocessing
import os
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor, TimeoutError as FuturesTimeout, as_completed
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager

DEFAULT_DEADLINE_S = 3600.0
log = logging.getLogger(__name__)


class PoolDeadline(RuntimeError):
    pass


class WorkerCrashError(BrokenProcessPool):
    """Raised when a pool worker terminates abnormally, carrying the failed job context."""

    def __init__(self, msg: str, *, job_index: int | None = None, part_id: str | None = None):
        super().__init__(msg)
        self.job_index = job_index
        self.part_id = part_id


def deadline_from_env(default: float | None = None) -> float | None:
    v = os.environ.get("MFGR_TB_DEADLINE_S")
    if v is None or v == "":
        return default
    try:
        val = float(v)
    except ValueError as exc:
        raise ValueError(f"MFGR_TB_DEADLINE_S must be a positive finite number, got {v!r}") from exc
    if not math.isfinite(val) or val <= 0:
        raise ValueError(f"MFGR_TB_DEADLINE_S must be positive and finite, got {v!r}")
    return val


def _kill(ex: ProcessPoolExecutor, *, workers: int = 0) -> None:
    """Terminate worker processes (best-effort via executor handles) and cancel pending futures."""
    procs = list((getattr(ex, "_processes", None) or {}).values())
    if not procs and workers > 1:
        log.warning("ProcessPoolExecutor._processes unavailable; relying on shutdown(cancel_futures=True)")
    for p in procs:
        try:
            p.kill()
        except ProcessLookupError:
            pass
        except OSError as exc:
            log.warning("failed killing pool worker pid=%s: %s", getattr(p, "pid", "?"), exc)
    ex.shutdown(wait=False, cancel_futures=True)


def _job_part_id(a: tuple) -> str | None:
    if not a:
        return None
    first = a[0]
    if isinstance(first, dict) and isinstance(first.get("part_id"), str):
        return first["part_id"]
    if isinstance(first, tuple) and first:
        return str(first[0])
    return str(first) if isinstance(first, str) else None


@contextmanager
def managed_pool(workers: int) -> Iterator[ProcessPoolExecutor]:
    """Context manager guaranteeing executor shutdown/kill on abnormal exit."""
    ex = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"))
    completed = False
    try:
        yield ex
        completed = True
    finally:
        if completed:
            ex.shutdown(wait=True)
        else:
            _kill(ex, workers=workers)


def run_all(fn: Callable, args: Iterable[tuple], workers: int, deadline_s: float | None = None) -> Iterator:
    """Yield fn(*a) for each a, in completion order. Enforces ``DEFAULT_DEADLINE_S`` when ``deadline_s`` is None."""
    args_list = list(args)
    effective_deadline = DEFAULT_DEADLINE_S if deadline_s is None else float(deadline_s)
    if not math.isfinite(effective_deadline) or effective_deadline <= 0:
        raise ValueError(f"deadline_s must be positive and finite, got {deadline_s!r}")
    t_end = time.monotonic() + effective_deadline
    if workers <= 1:
        for a in args_list:
            if time.monotonic() > t_end:
                raise PoolDeadline(f"deadline of {effective_deadline:.0f} s passed")
            yield fn(*a)
        return
    with managed_pool(workers) as ex:
        futs = {}
        for idx, a in enumerate(args_list):
            fut = ex.submit(fn, *a)
            futs[fut] = (idx, _job_part_id(a))
        left = max(0.1, t_end - time.monotonic())
        try:
            for f in as_completed(futs, timeout=left):
                idx, part_id = futs[f]
                try:
                    yield f.result()
                except BrokenProcessPool as exc:
                    raise WorkerCrashError(
                        f"worker crashed on job {idx} (part={part_id}): {exc}",
                        job_index=idx,
                        part_id=part_id,
                    ) from exc
        except FuturesTimeout:
            done = sum(f.done() for f in futs)
            raise PoolDeadline(
                f"deadline of {effective_deadline:.0f} s passed with {done}/{len(futs)} jobs done"
            ) from None
