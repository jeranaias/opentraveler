"""A supervised pool of worker processes for geometry and drafting.

Nothing heavy runs in the API process. Each task goes to one of N worker processes
(``spawn`` start method on every platform) and the supervisor thread watches every worker:

- a worker that dies mid-task (a native crash, the memory cap, a kill) fails that task
  with the stage it was in ("worker crashed while sectioning: ...") and is replaced; the
  other workers carry on;
- a task past its wall-clock deadline has its worker killed (with its children) and fails
  with "timed out after N s while <stage>";
- a worker is recycled after ``max_jobs`` tasks (native libraries leak);
- interactive tasks (a redraw after an edit) jump the queue, and get a worker of their own
  when every bulk worker is busy, so an edit never waits behind a bulk load.

Bulk work comes from a ``feeder`` callable (the persistent queue in mfgr.jobs.queue) that is
asked for the next task whenever a bulk worker is free. In-memory tasks are submitted with
``submit`` and return a ``concurrent.futures.Future``.

The handler run in the worker is a dotted path ``"package.module:function"`` called as
``fn(args: dict, progress: Callable[[str], None]) -> Any`` (picklable result).
"""

from __future__ import annotations

import atexit
import collections
import importlib
import itertools
import logging
import multiprocessing
import os
import queue
import threading
import time
import traceback
import weakref
from concurrent.futures import Future
from dataclasses import dataclass, field
from multiprocessing.connection import wait
from typing import Any, Callable

from mfgr.jobs.limits import WorkerJob, limit_self

log = logging.getLogger(__name__)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


#: the built-in values; the only thing an unusable environment setting falls back to
DEFAULTS: dict[str, Any] = {
    "workers": 2,
    "interactive_workers": 1,
    "timeout_s": 900.0,
    "mem_mb": 6144,
    "max_jobs": 40,
    "priority": "below_normal",
    "idle_stop_s": 300.0,
}

#: field -> (env var, in-range predicate, why it matters). A value outside the range would
#: turn the supervisor into a spawn/kill loop (max_jobs=0 retires a brand new worker, whose
#: ``done`` is 0) or expire every task the moment it starts (timeout_s=0), so it is replaced
#: by the built-in default with a warning instead of being handed to the pool.
_VALIDATORS: dict[str, tuple[str, Callable[[Any], bool], str]] = {
    "workers": ("MFGR_WORKERS", lambda v: v >= 0, "worker count must be 0 or more"),
    "interactive_workers": ("MFGR_INTERACTIVE_WORKERS", lambda v: v >= 0,
                            "interactive worker count must be 0 or more"),
    "timeout_s": ("MFGR_JOB_TIMEOUT_S", lambda v: v > 0, "per-task timeout must be more than 0 s"),
    "mem_mb": ("MFGR_WORKER_MEM_MB", lambda v: v >= 0, "worker memory cap must be 0 MB (no cap) or more"),
    "max_jobs": ("MFGR_WORKER_MAX_JOBS", lambda v: v >= 1, "tasks per worker must be 1 or more"),
    "idle_stop_s": ("MFGR_WORKER_IDLE_S", lambda v: v > 0, "idle stop must be more than 0 s"),
}


@dataclass
class PoolConfig:
    #: bulk workers (MFGR_WORKERS); 0 = no pool, work runs inline in the caller
    workers: int = field(default_factory=lambda: _env_int("MFGR_WORKERS", DEFAULTS["workers"]))
    #: extra workers only interactive tasks may start (MFGR_INTERACTIVE_WORKERS)
    interactive_workers: int = field(
        default_factory=lambda: _env_int("MFGR_INTERACTIVE_WORKERS", DEFAULTS["interactive_workers"]))
    #: default per-task wall-clock limit (MFGR_JOB_TIMEOUT_S)
    timeout_s: float = field(
        default_factory=lambda: _env_float("MFGR_JOB_TIMEOUT_S", DEFAULTS["timeout_s"]))
    #: per-worker memory cap, the worker and its children together (MFGR_WORKER_MEM_MB; 0 = none)
    mem_mb: int = field(default_factory=lambda: _env_int("MFGR_WORKER_MEM_MB", DEFAULTS["mem_mb"]))
    #: tasks per worker before it is replaced (MFGR_WORKER_MAX_JOBS)
    max_jobs: int = field(default_factory=lambda: _env_int("MFGR_WORKER_MAX_JOBS", DEFAULTS["max_jobs"]))
    #: idle | below_normal | normal (MFGR_WORKER_PRIORITY)
    priority: str = field(
        default_factory=lambda: os.environ.get("MFGR_WORKER_PRIORITY", DEFAULTS["priority"]))
    #: a worker that sits idle this long is stopped (it starts again on demand)
    idle_stop_s: float = field(
        default_factory=lambda: _env_float("MFGR_WORKER_IDLE_S", DEFAULTS["idle_stop_s"]))

    def __post_init__(self) -> None:
        """Range-check every knob: an unusable value warns and falls back to the default."""
        for name, (var, in_range, why) in _VALIDATORS.items():
            value = getattr(self, name)
            try:
                ok = bool(in_range(value))
            except TypeError:
                ok = False
            if ok:
                continue
            default = DEFAULTS[name]
            log.warning("%s=%r is not usable (%s); using the built-in default %r instead", var, value, why,
                        default)
            setattr(self, name, default)


@dataclass
class Task:
    handler: str
    args: dict
    timeout_s: float | None = None
    interactive: bool = False
    #: shown in failure messages ("drafting PN-100")
    label: str = ""
    id: str = ""
    future: Future = field(default_factory=Future)
    #: set by the pool
    stage: str = "starting"
    started: float = 0.0
    worker_pid: int | None = None
    #: called on the supervisor thread with each stage name
    on_progress: Callable[[str], None] | None = None


class TaskFailed(RuntimeError):
    """A task did not finish: it raised, its worker crashed, or it ran out of time.
    ``kind`` is error | crashed | timeout; ``stage`` is where it was."""

    def __init__(self, message: str, kind: str, stage: str, detail: str | None = None):
        super().__init__(message)
        self.kind = kind
        self.stage = stage
        self.detail = detail


# ---------- the worker process ----------

def _resolve(path: str) -> Callable:
    mod, _, name = path.partition(":")
    return getattr(importlib.import_module(mod), name)


def worker_main(conn, mem_mb: int, priority: str, warm: tuple[str, ...]) -> None:  # pragma: no cover - child
    # one worker is one CPU: native libraries must not start a thread per core each
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, "1")
    limit_self(mem_mb, priority)
    os.environ["MFGR_IN_WORKER"] = "1"
    for mod in warm:  # import the heavy libraries once, before the first task
        try:
            importlib.import_module(mod)
        except Exception as exc:  # noqa: BLE001 - a warm-up miss only costs time later
            log.debug("warm-up import %s failed: %s", mod, exc)
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            return
        if msg is None:
            return
        task_id, handler, args = msg
        stage = ["starting"]

        def progress(name: str, _id=task_id) -> None:
            stage[0] = name
            try:
                conn.send(("progress", _id, name))
            except (OSError, ValueError) as exc:  # the supervisor is gone; the task ends with the worker
                log.debug("progress not sent: %s", exc)

        try:
            result = _resolve(handler)(args, progress)
            conn.send(("done", task_id, result))
        except BaseException as exc:  # noqa: BLE001 - every failure goes back to the supervisor
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            try:
                conn.send(("error", task_id, (f"{type(exc).__name__}: {exc}", stage[0],
                                              traceback.format_exc(limit=12))))
            except (OSError, ValueError):
                return


# ---------- the supervisor ----------

@dataclass
class _Worker:
    proc: Any
    conn: Any
    job: WorkerJob
    interactive: bool
    task: Task | None = None
    done: int = 0
    idle_since: float = field(default_factory=time.monotonic)
    # what goes down the pipe, sent by the worker's own thread: a pipe write blocks until the
    # worker reads (a fresh worker is still importing), and the supervisor must never block
    outbox: queue.SimpleQueue = field(default_factory=queue.SimpleQueue)
    send_error: str | None = None


@dataclass
class PoolStats:
    started: int = 0
    crashes: int = 0
    timeouts: int = 0
    recycled: int = 0
    completed: int = 0
    failed: int = 0
    peak_worker_mb: float = 0.0


class WorkerPool:
    def __init__(self, cfg: PoolConfig | None = None, feeder: Callable[[], Task | None] | None = None,
                 warm: tuple[str, ...] = ()):
        self.cfg = cfg or PoolConfig()
        self.feeder = feeder
        self.warm = warm
        self.stats = PoolStats()
        self._ctx = multiprocessing.get_context("spawn")
        self._workers: list[_Worker] = []
        self._pending: collections.deque[Task] = collections.deque()
        self._pending_i: collections.deque[Task] = collections.deque()
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seq = itertools.count(1)
        _ref = weakref.ref(self)
        atexit.register(lambda: (_p := _ref()) is not None and _p.stop(timeout=2.0))

    # ----- public -----

    def start(self) -> "WorkerPool":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="mfgr-pool", daemon=True)
            self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
        with self._lock:
            for w in list(self._workers):
                self._retire(w, kill=True)
            for t in list(self._pending) + list(self._pending_i):
                if not t.future.done():
                    t.future.set_exception(TaskFailed("the job runner stopped", "error", t.stage))
            self._pending.clear()
            self._pending_i.clear()

    def submit(self, task: Task) -> Future:
        # no lock: deque appends are atomic, and a request must never wait for the supervisor
        # (it may be in the feeder, which reads the STEP pre-check)
        task.id = task.id or f"t{next(self._seq)}"
        (self._pending_i if task.interactive else self._pending).append(task)
        self._wake.set()
        return task.future

    def poke(self) -> None:
        """New bulk work may be waiting in the feeder."""
        self._wake.set()

    def snapshot(self) -> dict:
        """What the workers are doing. Lock-free (a copy of the worker list), so a status poll
        never waits for the supervisor."""
        workers = list(self._workers)
        running = []
        for w in workers:
            t = w.task
            if t is not None:
                running.append({"id": t.id, "label": t.label, "stage": t.stage, "pid": w.proc.pid,
                                "seconds": round(time.monotonic() - t.started, 1)})
        return {"configured": self.cfg.workers, "interactive": self.cfg.interactive_workers,
                "alive": sum(1 for w in workers if w.proc.is_alive()), "busy": len(running), "running": running,
                "queued_in_memory": len(self._pending) + len(self._pending_i), **dict(self.stats.__dict__)}

    # ----- internals -----

    def _spawn(self, interactive: bool) -> _Worker:
        parent, child = self._ctx.Pipe(duplex=True)
        proc = self._ctx.Process(target=worker_main, args=(child, self.cfg.mem_mb, self.cfg.priority, self.warm),
                                 name="mfgr-worker", daemon=False)
        proc.start()
        child.close()
        w = _Worker(proc=proc, conn=parent, job=WorkerJob(proc.pid, self.cfg.mem_mb, self.cfg.priority),
                    interactive=interactive)
        threading.Thread(target=self._sender, args=(w,), name=f"mfgr-send-{proc.pid}", daemon=True).start()
        self._workers.append(w)
        self.stats.started += 1
        return w

    def _sender(self, w: _Worker) -> None:
        while True:
            msg = w.outbox.get()
            try:
                w.conn.send(msg)
            except (OSError, ValueError, EOFError) as exc:
                w.send_error = f"{type(exc).__name__}: {exc}"
                self._wake.set()
                return
            if msg is None:
                return

    def _retire(self, w: _Worker, kill: bool = False) -> None:
        if w not in self._workers and not kill:
            return  # already on its way out
        peak = w.job.peak_mb()
        if peak:
            self.stats.peak_worker_mb = max(self.stats.peak_worker_mb, round(peak, 1))
        if w in self._workers:
            self._workers.remove(w)
        if kill:
            w.job.kill()
            if w.proc.is_alive():
                w.proc.kill()
        else:
            w.outbox.put(None)  # asks it to exit; the reaper below makes sure
        # waiting for the exit happens off the supervisor (it holds the pool lock)
        threading.Thread(target=self._reap, args=(w, kill), name=f"mfgr-reap-{w.proc.pid}", daemon=True).start()

    def _reap(self, w: _Worker, killed: bool) -> None:
        try:
            w.proc.join(2.0 if killed else 10.0)
            if w.proc.is_alive():
                w.job.kill()
                w.proc.kill()
                w.proc.join(2.0)
        finally:
            w.job.close()
            try:
                w.conn.close()
            except OSError as exc:
                log.debug("worker pipe not closed: %s", exc)

    def _finish(self, w: _Worker, ok: bool, value: Any) -> None:
        t = w.task
        w.task = None
        w.done += 1
        w.idle_since = time.monotonic()
        if t is None:
            return
        if ok:
            self.stats.completed += 1
            if not t.future.done():
                t.future.set_result(value)
        else:
            self.stats.failed += 1
            if not t.future.done():
                t.future.set_exception(value)

    def _next_task(self, interactive_worker: bool) -> Task | None:
        if self._pending_i:
            return self._pending_i.popleft()
        if interactive_worker:
            return None
        if self._stop.is_set():
            return None
        if self._pending:
            return self._pending.popleft()
        if self.feeder is not None:
            try:
                return self.feeder()
            except Exception as exc:  # noqa: BLE001 - a feeder bug must not stop the supervisor
                log.exception("job feeder failed: %s", exc)
        return None

    def _assign(self) -> None:
        now = time.monotonic()
        # recycle worn workers and stop long-idle ones
        for w in list(self._workers):
            if w.task is None and (w.done >= self.cfg.max_jobs or not w.proc.is_alive()
                                   or now - w.idle_since > self.cfg.idle_stop_s):
                if w.done >= self.cfg.max_jobs:
                    self.stats.recycled += 1
                self._retire(w)
        while True:
            idle_b = [w for w in self._workers if w.task is None and not w.interactive]
            idle_i = [w for w in self._workers if w.task is None and w.interactive]
            bulk_n = sum(1 for w in self._workers if not w.interactive)
            inter_n = len(self._workers) - bulk_n
            if self._pending_i:
                if idle_i or idle_b:
                    w = (idle_i or idle_b)[0]
                elif inter_n < self.cfg.interactive_workers:
                    w = self._spawn(True)
                elif bulk_n < self.cfg.workers:
                    w = self._spawn(False)
                else:
                    return
                self._start(w, self._pending_i.popleft())
                continue
            if not idle_b and bulk_n >= self.cfg.workers:
                return
            t = self._next_task(False)
            if t is None:
                return
            self._start(idle_b[0] if idle_b else self._spawn(False), t)

    def _start(self, w: _Worker, t: Task) -> None:
        t.started = time.monotonic()
        t.stage = "starting"
        t.worker_pid = w.proc.pid
        w.task = t
        w.outbox.put((t.id, t.handler, t.args))

    def _crash_message(self, t: Task, w: _Worker) -> str:
        code = w.proc.exitcode
        what = f"{t.label}: " if t.label else ""
        return (f"{what}worker crashed while {t.stage} (exit code {code}): retry, or submit the native CAD model "
                "if it happens again")

    def _run(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                self._assign()
                busy = [w for w in self._workers if w.task is not None]
                waitables = []
                for w in busy:
                    waitables += [w.conn, w.proc.sentinel]
                deadlines = [w.task.started + (w.task.timeout_s or self.cfg.timeout_s) for w in busy]
            timeout = 0.25
            if deadlines:
                timeout = max(0.0, min(timeout, min(deadlines) - time.monotonic()))
            if waitables:
                ready = wait(waitables, timeout=timeout)
            else:
                self._wake.wait(timeout)
                ready = []
            self._wake.clear()
            with self._lock:
                self._handle(ready)

    def _handle(self, ready: list) -> None:
        now = time.monotonic()
        for w in list(self._workers):
            t = w.task
            if t is None:
                continue
            if w.conn in ready:
                try:
                    while w.conn.poll():
                        kind, task_id, payload = w.conn.recv()
                        if task_id != t.id:
                            continue
                        if kind == "progress":
                            t.stage = payload
                            if t.on_progress is not None:
                                try:
                                    t.on_progress(payload)
                                except Exception as exc:  # noqa: BLE001
                                    log.warning("progress callback failed: %s", exc)
                        elif kind == "done":
                            self._finish(w, True, payload)
                            break
                        elif kind == "error":
                            msg, stage, tb = payload
                            self._finish(w, False, TaskFailed(msg, "error", stage, tb))
                            break
                except (EOFError, OSError) as exc:  # the sentinel check below reports the crash
                    log.debug("worker %s pipe closed: %s", w.proc.pid, exc)
                if w.task is None:
                    continue
            if w.send_error is not None and w.proc.is_alive():
                self._finish(w, False, TaskFailed(f"{t.label + ': ' if t.label else ''}worker unavailable "
                                                  f"({w.send_error}): retry", "crashed", t.stage))
                self._retire(w, kill=True)
                continue
            if not w.proc.is_alive():
                self.stats.crashes += 1
                log.warning("worker %s died while %s (%s)", w.proc.pid, t.stage, t.label)
                self._finish(w, False, TaskFailed(self._crash_message(t, w), "crashed", t.stage))
                self._retire(w, kill=True)
                continue
            limit = t.timeout_s or self.cfg.timeout_s
            if now - t.started > limit:
                self.stats.timeouts += 1
                log.warning("task %s timed out after %.0f s while %s; killing worker %s", t.label, limit,
                            t.stage, w.proc.pid)
                what = f"{t.label}: " if t.label else ""
                self._finish(w, False, TaskFailed(
                    f"{what}timed out after {limit:.0f} s while {t.stage}: retry, simplify the model, or submit "
                    "the native CAD model", "timeout", t.stage))
                self._retire(w, kill=True)
