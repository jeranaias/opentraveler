"""The API side of the job runner: the persistent queue, the worker pool and what is done
with their results.

- Uploads become ``draft`` jobs in the queue (mfgr.jobs.queue). The pool asks for the next
  job whenever a bulk worker is free; the file pre-check (mfgr.jobs.precheck) picks the path
  and the time budget before the worker starts.
- A finished job is stored in one transaction (the draft, its audit row, the submission and
  the queue row), so a restart never loses or doubles it.
- Interactive work for an open request (a redraw after an edit, a re-draft after an answer,
  the checker gate before approval) runs in the pool too, ahead of the bulk queue, and the
  request waits for it: a crash there fails the request, not the server.
- ``derive`` jobs make what a draft is missing (the checker gate result, thumbnails, the
  preview mesh) in the background, e.g. for drafts made before the runner existed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from mfgr.api.store import ACTING_AUTH, NotFound, now
from mfgr.jobs.pool import PoolConfig, Task, TaskFailed, WorkerPool
from mfgr.jobs.precheck import job_timeout, precheck
from mfgr.jobs.queue import WorkQueue
from mfgr.model import Draft, Drawing, PartInput

if TYPE_CHECKING:
    from mfgr.api.service import Service

log = logging.getLogger(__name__)

TASKS = "mfgr.jobs.tasks"
#: interactive work in an open request is given this long before it fails
INTERACTIVE_TIMEOUT_S = 600.0


def _strip_conf(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _strip_conf(v) for k, v in x.items() if k not in ("confidence", "confirmations")}
    if isinstance(x, list):
        return [_strip_conf(v) for v in x]
    return x


def _file_sha(path: str | None) -> str:
    """Content SHA-256 of ``path``, or a path-bound missing sentinel on OSError."""
    if not path:
        return ""
    p = Path(path)
    resolved = str(p.resolve(strict=False))
    try:
        with p.open("rb") as fh:
            return hashlib.file_digest(fh, "sha256").hexdigest()
    except OSError:
        return "missing:" + hashlib.sha256(resolved.encode("utf-8")).hexdigest()


def gate_key(d: Draft) -> str:
    """What the checker gate's verdict depends on: the sheet's bytes, and the plan, drawing
    record and geometry it is checked against (confidences left out: confirming a line does
    not change the sheet)."""
    h = hashlib.sha256()
    h.update(_file_sha(d.drawing.svg_path).encode())
    for part in (d.inspection, d.drawing, d.geometry):
        h.update(json.dumps(_strip_conf(part.model_dump(mode="json")), sort_keys=True, default=str).encode())
    return "g1:" + h.hexdigest()


def _validated_job_auth(raw_auth: Any) -> dict[str, Any] | None:
    if not isinstance(raw_auth, dict):
        return None
    from mfgr.api import auth

    cfg = auth.config()
    mode = str(raw_auth.get("mode") or "").strip()
    if not mode:
        return None
    if cfg.mode != "local" and mode == "local":
        return None
    allowed_roles = {auth.REVIEWER, auth.APPROVER}
    roles = sorted({str(r) for r in (raw_auth.get("roles") or ()) if r in allowed_roles})
    return {"mode": mode, "roles": roles}


class JobRunner:
    def __init__(self, svc: "Service", cfg: PoolConfig | None = None, tasks: str = TASKS):
        self.svc = svc
        self.cfg = cfg or PoolConfig()
        self.tasks = tasks
        self.queue = WorkQueue(svc.store)
        self.assets_dir = Path(svc.data_dir) / "assets"
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self.pool = WorkerPool(self.cfg, feeder=self._feed, warm=self._warm())
        self._fresh: dict[str, dict] = {}
        self._gates_running: set[str] = set()
        self._lock = threading.Lock()
        self._stopping = False
        # results and progress are written to the store here, never on the supervisor thread:
        # the supervisor must keep serving workers while a request holds the store lock
        self._io = ThreadPoolExecutor(1, thread_name_prefix="mfgr-results")

    def _warm(self) -> tuple[str, ...]:
        if self.tasks != TASKS:
            return ()
        from mfgr.jobs.tasks import WARM

        return WARM

    def handler(self, name: str) -> str:
        return f"{self.tasks}:{name}"

    # ----- lifecycle -----

    def start(self) -> dict:
        self._stopping = False
        res = self.queue.resume()
        st = self.svc.store
        with st.tx():
            active = {
                r["ref"]
                for r in st._db.execute("SELECT ref FROM work_queue WHERE kind='draft' AND state='queued'")
            }
            failed = {
                r["ref"]: r["error"]
                for r in st._db.execute("SELECT ref, error FROM work_queue WHERE kind='draft' AND state='failed'")
            }
            pending = [
                r["id"]
                for r in st._db.execute("SELECT id FROM submissions WHERE state IN ('pending','running')")
            ]
            for sid in pending:
                if sid in active:
                    st.set_submission(sid, "pending")
                else:
                    st.set_submission(sid, "failed", failed.get(sid) or "server restarted while drafting")
        self.pool.start()
        return res

    def stop(self) -> None:
        self._stopping = True
        self.pool.stop()
        self._io.shutdown(wait=True)

    def status(self) -> dict:
        return {"workers": self.pool.snapshot(), "queue": self.queue.counts(), "version": self.queue.version()}

    # ----- submitting -----

    def submit_draft(self, sub_id: str, part: PartInput, actor) -> str:
        from mfgr.api.auth import Identity

        who = (actor.user if isinstance(actor, Identity) else str(actor or "")).strip()
        if not who:
            raise ValueError("submit_draft requires a non-empty actor")
        stamp = actor.stamp() if isinstance(actor, Identity) else None
        job = self.queue.enqueue("draft", sub_id, {"part": part.model_dump(mode="json"), "who": who, "auth": stamp})
        self.pool.poke()
        return job

    def enqueue_derive(self, draft_id: str, priority: int = -1) -> str:
        job = self.queue.enqueue("derive", draft_id, {}, priority=priority)
        self.pool.poke()
        return job

    # ----- the feeder (supervisor thread) -----

    def _common(self) -> dict:
        shop = self.svc._shop_or_none()
        try:
            history = self.svc.stages.history()
        except Exception as exc:  # noqa: BLE001 - drafting without the history is still drafting
            log.warning("time history not loaded (%s); drafting without it", exc)
            history = None
        return {"shop": shop.model_dump(mode="json") if shop is not None else None, "history": history,
                "assets_dir": str(self.assets_dir)}

    def _claim_next(self) -> tuple[dict, Draft | None] | None:
        # Hold store._lock only for queue.claim() (and optional derive Draft lookup), never across slow disk I/O.
        lock = self.svc.store._lock
        if not lock.acquire(blocking=False):
            return None
        try:
            while True:
                job = self.queue.claim()
                if job is None:
                    return None
                if job["kind"] == "derive":
                    try:
                        d = self.svc.store.get_draft(job["ref"])
                    except NotFound:
                        self._finish_simple(job, True)
                        continue
                    return job, d
                return job, None
        finally:
            lock.release()

    def _feed(self) -> Task | None:
        while True:
            claimed = self._claim_next()
            if claimed is None:
                return None
            job, prefetched_draft = claimed
            try:
                task = self._task_for(job, prefetched_draft=prefetched_draft)
            except Exception as exc:  # noqa: BLE001 - a job that cannot be prepared fails, the queue goes on
                log.warning("job %s (%s) not started: %s", job["id"], job["kind"], exc)
                self._fail(job, f"could not start: {type(exc).__name__}: {exc}")
                continue
            if task is None:
                continue
            return task

    def _task_for(self, job: dict, *, prefetched_draft: Draft | None = None) -> Task | None:
        kind, payload = job["kind"], job["payload"]
        if kind == "draft":
            part = PartInput.model_validate(payload["part"])
            pc = payload.get("precheck")
            if pc is None:
                if not part.step_path and part.make_buy in ("buy", "consumable"):
                    pc = precheck("").as_dict()
                else:
                    try:
                        pc = precheck(part.step_path).as_dict()
                    except OSError as exc:
                        raise RuntimeError(f"Model file unreadable ({exc})") from exc
                payload["precheck"] = pc
                self.queue.update_payload(job["id"], payload)
            if pc.get("kind") == "surface" and not part.shell_thickness_mm and part.make_buy not in ("buy", "consumable"):
                self._fail(job, "STEP file has no solid body (surfaces only); give the laminate thickness "
                                "(shell_thickness_mm) for a moulded shell, or submit the solid model")
                return None
            self.svc.store.set_submission(job["ref"], "running")
            args = {**self._common(), "part": payload["part"], "out_dir": str(self.svc.draft_dir(job["ref"])),
                    "draft_id": job["ref"], "precheck": pc, "step_path": part.step_path}
            label = f"drafting {part.part_number}"
            timeout = job_timeout(_PC(pc), self.cfg.timeout_s)
        elif kind == "derive":
            d = prefetched_draft
            if d is None:
                try:
                    d = self.svc.store.get_draft(job["ref"])
                except NotFound:
                    self._finish_simple(job, True)
                    return None
            args = {**self._common(), "draft": d.model_dump_json(), "out_dir": str(self.svc.draft_dir(d.id)),
                    "step_path": d.part.step_path}
            label = f"thumbnails and checks of {d.part.part_number}"
            timeout = self.cfg.timeout_s
        else:
            self._fail(job, f"unknown job kind {kind!r}")
            return None
        t = Task(self.handler(kind), args, timeout_s=timeout, label=label, id=job["id"],
                 on_progress=lambda s, _id=job["id"]: self._io.submit(self.queue.set_stage, _id, s))
        t.future.add_done_callback(lambda f, _job=job: self._io.submit(self._done, _job, f))
        return t

    # ----- results (supervisor thread) -----

    def _fail(self, job: dict, error: str) -> None:
        st = self.svc.store
        with st.tx():
            if job["kind"] == "draft":
                st.set_submission(job["ref"], "failed", error)
            self.queue.finish(job["id"], False, error)

    def _finish_simple(self, job: dict, ok: bool, error: str | None = None) -> None:
        with self.svc.store.tx():
            self.queue.finish(job["id"], ok, error)

    def _done(self, job: dict, fut) -> None:
        try:
            exc = fut.exception()
            if exc is not None:
                if self._stopping and isinstance(exc, TaskFailed) and str(exc) == "the job runner stopped":
                    # Interrupted by clean server shutdown: leave DB state 'running' for WorkQueue.resume().
                    return
                msg = str(exc) if isinstance(exc, TaskFailed) else f"{type(exc).__name__}: {exc}"
                if isinstance(exc, TaskFailed) and exc.kind == "error" and job["kind"] == "draft":
                    msg = msg if "stage failed" in msg else f"{exc.stage}: {msg}"
                self._fail(job, msg)
                return
            res = fut.result()
            if job["kind"] == "draft":
                self._store_draft(job, res)
            elif job["kind"] == "derive":
                self._store_derived(job["ref"], res)
                self._finish_simple(job, True)
        except Exception as exc:  # noqa: BLE001 - the supervisor must survive a bad result
            log.exception("job %s: result not stored: %s", job["id"], exc)
            try:
                self._fail(job, f"result not stored: {type(exc).__name__}: {exc}")
            except Exception:  # noqa: BLE001
                log.exception("job %s: failure not recorded", job["id"])

    def _remember(self, d: Draft, res: dict) -> None:
        """Gate result and asset manifest of a fresh result, before the draft is written (the
        index row reads them)."""
        if res.get("gate") is not None:
            self.svc.index.gate_put(gate_key(d), res["gate"])
        if res.get("assets") is not None:
            with self._lock:
                self._fresh[d.id] = res["assets"]

    def fresh_manifest(self, draft_id: str) -> dict | None:
        with self._lock:
            got = self._fresh.pop(draft_id, None)
        return got

    def _store_draft(self, job: dict, res: dict) -> None:
        from mfgr.api.service import flags

        d = Draft.model_validate_json(res["draft"])
        payload = job["payload"]
        who = str(payload.get("who") or "").strip()
        if not who:
            raise ValueError(f"draft job {job['id']} missing actor in payload")
        auth_stamp = _validated_job_auth(payload.get("auth"))
        part = PartInput.model_validate(payload["part"])
        st = self.svc.store
        self._remember(d, res)
        token = ACTING_AUTH.set(auth_stamp)
        try:
            with st.tx():
                exists = st._db.execute("SELECT 1 FROM drafts WHERE id=?", (d.id,)).fetchone()
                if exists is None:
                    st.insert_draft(d)
                    st.audit(d.id, who, "drafted", None, None,
                             {"part": part.model_dump(mode="json"), "flags": len(flags(d))})
                st.set_submission(job["ref"], "done")
                self.queue.finish(job["id"], True)
        finally:
            ACTING_AUTH.reset(token)
        self.svc._after_draft(d.id)

    def _store_derived(self, draft_id: str, res: dict) -> None:
        try:
            d = self.svc.store.get_draft(draft_id)
        except NotFound:
            return
        self._remember(d, res)
        manifest = self.fresh_manifest(draft_id)
        if manifest is not None:
            self.svc.index.set_assets_only(draft_id, manifest)
        self.svc.index.refresh(d)

    # ----- interactive work (request threads) -----

    def call(self, name: str, args: dict, label: str, timeout_s: float = INTERACTIVE_TIMEOUT_S) -> dict:
        fut = self.pool.submit(Task(self.handler(name), args, timeout_s=timeout_s, interactive=True, label=label))
        return fut.result()

    def redraw(self, d: Draft) -> Drawing:
        res = self.call("redraw", {**self._common(), "draft": d.model_dump_json(),
                                   "out_dir": str(self.svc.draft_dir(d.id)), "step_path": d.part.step_path},
                        f"redrawing {d.part.part_number}")
        drawing = Drawing.model_validate_json(res["drawing"])
        self._remember(d.model_copy(update={"drawing": drawing}), res)
        return drawing

    def redraft(self, d: Draft) -> Draft:
        res = self.call("redraft", {**self._common(), "draft": d.model_dump_json(),
                                    "out_dir": str(self.svc.draft_dir(d.id)), "step_path": d.part.step_path},
                        f"re-drafting {d.part.part_number}")
        new = Draft.model_validate_json(res["draft"])
        self._remember(new, res)
        return new

    def gate_now(self, d: Draft) -> dict:
        res = self.call("gate", {"draft": d.model_dump_json(), "step_path": d.part.step_path},
                        f"checking the sheet of {d.part.part_number}")
        return res["gate"]

    def gate_later(self, d: Draft, key: str) -> None:
        """Check the sheet in the background; the index row is refreshed when it is done."""
        with self._lock:
            if key in self._gates_running:
                return
            self._gates_running.add(key)

        def done(f, _id=d.id):
            with self._lock:
                self._gates_running.discard(key)
            try:
                gate = f.result()["gate"]
            except Exception as exc:  # noqa: BLE001 - an unchecked sheet is reported, never passed
                gate = {"ok": None, "error": f"the checker did not finish: {exc}"}
            self.svc.index.gate_put(key, gate)
            self.svc.index.refresh_id(_id)

        try:
            fut = self.pool.submit(
                Task(self.handler("gate"), {"draft": d.model_dump_json(), "step_path": d.part.step_path},
                     timeout_s=INTERACTIVE_TIMEOUT_S, interactive=True,
                     label=f"checking the sheet of {d.part.part_number}")
            )
            fut.add_done_callback(lambda f: self._io.submit(done, f))
        except Exception:
            with self._lock:
                self._gates_running.discard(key)
            raise

    def derive_missing(self, limit: int = 200) -> int:
        """Queue a bounded batch of ``derive`` jobs for drafts with missing assets or gate verdict."""
        cap = max(0, int(limit))
        if cap == 0:
            return 0
        active = {
            r["ref"]
            for r in self.svc.store._q("SELECT ref FROM work_queue WHERE kind='derive' AND state IN ('queued','running')")
        }
        n = 0
        for did in missing_derive_ids(self.svc.store):
            if did in active:
                continue
            self.queue.enqueue("derive", did, {}, priority=-1)
            active.add(did)
            n += 1
            if n >= cap:
                break
        if n > 0:
            self.pool.poke()
        return n


def missing_derive_ids(store) -> list[str]:
    """Drafts a derive pass should run for, newest first: no assets at all, no checker verdict,
    or thumbnails that failed (or are missing beside a published model: mfgr.assets.thumbs_missing)."""
    from mfgr.assets import thumbs_missing

    out = []
    for r in store._q("SELECT id, assets, gate_pending FROM draft_index ORDER BY updated_at DESC"):
        try:
            m = json.loads(r["assets"]) if r["assets"] else {}
        except ValueError:
            m = {}
        if not m or r["gate_pending"] == 1 or thumbs_missing(m):
            out.append(r["id"])
    return out


class _PC:
    def __init__(self, d: dict):
        self.faces = int(d.get("faces") or 0)


class AssemblyJobManager:
    """Bounded background worker pool (<= 4 threads) for non-blocking assembly creation jobs.

    Keeps heavy collision/mesh analysis off FastAPI's event loop so ``/api/health`` and
    other endpoints stay responsive while assembly imports run.
    """

    def __init__(self, max_workers: int = 4, *, max_jobs: int = 200):
        self.max_workers = max(1, min(4, int(max_workers)))
        self._max_jobs = max(1, int(max_jobs))
        self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="mfgr-asm")
        self._lock = threading.Lock()
        self._jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def _evict_if_full(self) -> None:
        while len(self._jobs) > self._max_jobs:
            victim = next((jid for jid, rec in self._jobs.items() if rec.get("status") != "running"), None)
            if victim is None:
                self._jobs.popitem(last=False)
            else:
                self._jobs.pop(victim, None)

    def submit(self, fn: Callable[[], tuple[str, dict[str, Any]]]) -> dict[str, Any]:
        """Dispatch an assembly creation job asynchronously and return its initial job record."""
        job_id = "asmjob_" + uuid.uuid4().hex[:12]
        t = now()
        rec: dict[str, Any] = {
            "job_id": job_id,
            "assembly_id": None,
            "status": "running",
            "created_at": t,
            "updated_at": t,
            "error": None,
            "result": None,
        }
        with self._lock:
            self._jobs[job_id] = rec
            self._evict_if_full()

        def _run() -> None:
            try:
                asm_id, result = fn()
            except Exception as exc:  # noqa: BLE001 - surfaced cleanly on the job status record
                log.warning("assembly job %s failed: %s: %s", job_id, type(exc).__name__, exc)
                with self._lock:
                    rec["status"] = "failed"
                    rec["error"] = str(exc) or f"{type(exc).__name__}"
                    rec["updated_at"] = now()
                return
            with self._lock:
                rec["assembly_id"] = asm_id
                rec["status"] = "completed"
                rec["result"] = result
                rec["updated_at"] = now()

        self._pool.submit(_run)
        return self.get(job_id) or dict(rec)

    def submit_future(self, fn: Callable[[], Any]) -> Future:
        """Run a callable on the bounded assembly worker pool and return its Future."""
        return self._pool.submit(fn)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._jobs.get(job_id)
            return dict(rec) if rec is not None else None

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = []
            for r in self._jobs.values():
                summary = {k: v for k, v in r.items() if k != "result"}
                summary["has_result"] = r.get("result") is not None
                rows.append(summary)
            return sorted(rows, key=lambda x: x["created_at"], reverse=True)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)
