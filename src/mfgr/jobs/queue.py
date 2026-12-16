"""The persistent work queue (a table in the API's SQLite store).

A row per job: ``queued -> running -> done | failed``. Workers never touch the database: the
supervisor claims a row (``claim``), hands the task to a worker and records the outcome
(``finish``). After a restart, rows left ``running`` go back to ``queued`` (``resume``), at
most ``max_attempts`` times, so a job is neither lost nor run twice to completion: the
result is stored in the same transaction that marks the row done.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from mfgr.api.store import Store, now

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_queue (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL,
    payload TEXT NOT NULL,
    state TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    stage TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS work_queue_next ON work_queue (state, priority DESC, created_at, id);
CREATE INDEX IF NOT EXISTS work_queue_ref ON work_queue (ref, kind);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT OR IGNORE INTO kv (key, value) VALUES ('version', 0);
"""

ACTIVE = ("queued", "running")


class WorkQueue:
    def __init__(self, store: Store, max_attempts: int = 3):
        self.store = store
        self.max_attempts = max_attempts
        with store._lock:
            store._db.executescript(SCHEMA)

    # ----- the change counter the web polls -----

    def bump(self) -> int:
        with self.store._lock:
            self.store._db.execute("UPDATE kv SET value = value + 1 WHERE key='version'")
            return self.version()

    def version(self) -> int:
        rows = self.store._q("SELECT value FROM kv WHERE key='version'")
        return int(rows[0]["value"]) if rows else 0

    # ----- jobs -----

    def enqueue(self, kind: str, ref: str, payload: dict, priority: int = 0) -> str:
        """A job for ``ref``; an active job of the same kind for the same ref is reused.

        Reusing a *queued* row refreshes it with the newer payload and priority -- the request
        that just arrived is the one the shop actually wants, and dropping it silently would
        run stale work. A *running* row is left exactly as it is: swapping its payload
        underneath the worker would change the job mid-flight.
        """
        with self.store._lock:
            row = self.store._db.execute(
                "SELECT id, state FROM work_queue WHERE ref=? AND kind=? AND state IN ('queued','running')",
                (ref, kind)).fetchone()
            if row is not None:
                if row["state"] == "queued":
                    self.store._db.execute(
                        "UPDATE work_queue SET payload=?, priority=?, updated_at=?"
                        " WHERE id=? AND state='queued'",
                        (json.dumps(payload), priority, now(), row["id"]))
                    self.bump()
                return row["id"]
            job_id = "w_" + uuid.uuid4().hex[:12]
            t = now()
            self.store._db.execute(
                "INSERT INTO work_queue (id, kind, ref, payload, state, priority, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)", (job_id, kind, ref, json.dumps(payload), "queued", priority, t, t))
        self.bump()
        return job_id

    def claim(self, kinds: tuple[str, ...] | None = None) -> dict | None:
        """The next queued job, now marked running (attempts + 1); None when the queue is empty."""
        with self.store._lock:
            q = "SELECT * FROM work_queue WHERE state='queued' AND attempts < ?"
            args: tuple = (self.max_attempts,)
            if kinds:
                q += f" AND kind IN ({','.join('?' * len(kinds))})"
                args = args + kinds
            row = self.store._db.execute(q + " ORDER BY priority DESC, created_at, id LIMIT 1", args).fetchone()
            if row is None:
                return None
            t = now()
            cur = self.store._db.execute(
                "UPDATE work_queue SET state='running', attempts=attempts+1, started_at=?, updated_at=?, stage=?"
                " WHERE id=? AND state='queued' AND attempts < ?",
                (t, t, "starting", row["id"], self.max_attempts))
            if cur.rowcount != 1:
                return None
            out = self._row(row)
            out.update(state="running", attempts=row["attempts"] + 1, started_at=t)
        self.bump()
        return out

    def update_payload(self, job_id: str, payload: dict) -> None:
        """Replace a job's payload.

        Only queued/running rows are writable -- a done/failed job is history and keeps the
        payload it was recorded with. The write stamps ``updated_at`` and moves the version
        counter, because that is what the web polls to notice the change.
        """
        with self.store._lock:
            cur = self.store._db.execute(
                "UPDATE work_queue SET payload=?, updated_at=? WHERE id=? AND state IN ('queued','running')",
                (json.dumps(payload), now(), job_id))
            if cur.rowcount == 1:
                self.bump()

    def set_stage(self, job_id: str, stage: str) -> None:
        with self.store._lock:
            self.store._db.execute("UPDATE work_queue SET stage=?, updated_at=? WHERE id=?", (stage, now(), job_id))
        self.bump()

    def finish(self, job_id: str, ok: bool, error: str | None = None) -> None:
        """Mark a job done or failed. Call inside the transaction that stores its result.

        The caller already holds ``Store._lock`` (the result is written in the caller's own
        transaction), so this deliberately does *not* re-acquire it: a worker reporting into a
        transaction the supervisor holds would otherwise block behind that very transaction.
        The version counter is bumped inline for the same reason -- ``bump()`` takes the lock.
        """
        t = now()
        cur = self.store._db.execute(
            "UPDATE work_queue SET state=?, error=?, finished_at=?, updated_at=?"
            " WHERE id=? AND state='running'",
            ("done" if ok else "failed", error, t, t, job_id))
        if cur.rowcount != 1:
            raise RuntimeError(f"finish({job_id}): no running job matched (already terminal or never claimed)")
        self.store._db.execute("UPDATE kv SET value = value + 1 WHERE key='version'")

    def requeue(self, job_id: str, error: str | None = None) -> None:
        with self.store._lock:
            row = self.store._db.execute(
                "SELECT attempts FROM work_queue WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return
            if row["attempts"] >= self.max_attempts:
                self.store._db.execute(
                    "UPDATE work_queue SET state='failed', error=?, finished_at=?, updated_at=?"
                    " WHERE id=? AND state IN ('running','queued')",
                    (error or 'max attempts reached', now(), now(), job_id))
            else:
                self.store._db.execute(
                    "UPDATE work_queue SET state='queued', error=?, updated_at=? WHERE id=?",
                    (error, now(), job_id))
        self.bump()

    def resume(self) -> dict:
        """After a restart: jobs that were running go back to the queue (or fail, after
        ``max_attempts``). Returns how many of each."""
        t = now()
        with self.store._lock:
            failed = self.store._db.execute(
                "UPDATE work_queue SET state='failed', finished_at=?, updated_at=?, error="
                "'interrupted ' || attempts || ' times (server restarts or worker crashes while ' || "
                "COALESCE(stage, 'starting') || '); retry or submit the native CAD model'"
                " WHERE state='running' AND attempts >= ?", (t, t, self.max_attempts)).rowcount
            requeued = self.store._db.execute(
                "UPDATE work_queue SET state='queued', updated_at=?, stage=NULL WHERE state='running'",
                (t,)).rowcount
        self.bump()
        return {"requeued": requeued, "failed": failed}

    def get(self, job_id: str) -> dict | None:
        rows = self.store._q("SELECT * FROM work_queue WHERE id=?", (job_id,))
        return self._row(rows[0]) if rows else None

    def by_ref(self, ref: str, kind: str | None = None) -> dict | None:
        q, args = "SELECT * FROM work_queue WHERE ref=?", (ref,)
        if kind:
            q, args = q + " AND kind=?", (ref, kind)
        rows = self.store._q(q + " ORDER BY created_at DESC LIMIT 1", args)
        return self._row(rows[0]) if rows else None

    def counts(self) -> dict[str, int]:
        out = {"queued": 0, "running": 0, "done": 0, "failed": 0}
        for r in self.store._q("SELECT state, COUNT(*) AS n FROM work_queue GROUP BY state"):
            out[r["state"]] = r["n"]
        return out

    def running(self, limit: int = 50) -> list[dict]:
        return [self._row(r, payload=False) for r in self.store._q(
            "SELECT * FROM work_queue WHERE state='running' ORDER BY started_at LIMIT ?", (limit,))]

    def stages(self, refs: list[str]) -> dict[str, str]:
        """The current stage of the active job of each ref (for the pending cards).

        One answer per ref, chosen deterministically: the highest-priority active job wins
        (``priority DESC``, then newest ``created_at``, then ``id``), so repeated polls never
        flip between two active kinds for the same ref. A running row whose stage was never
        written reports ``"running"`` instead of ``None``, which callers render as a blank card.
        """
        if not refs:
            return {}
        out: dict[str, str] = {}
        for i in range(0, len(refs), 500):
            chunk = refs[i:i + 500]
            rows = self.store._q(
                f"SELECT ref, stage, state FROM work_queue WHERE ref IN ({','.join('?' * len(chunk))})"
                " AND state IN ('queued','running')"
                " ORDER BY priority DESC, created_at DESC, id", tuple(chunk))
            for r in rows:
                ref = r["ref"]
                if ref in out:
                    continue
                if r["state"] == "running":
                    out[ref] = r["stage"] or "running"
                else:
                    out[ref] = r["stage"] or "queued"
        return out

    @staticmethod
    def _row(r: Any, payload: bool = True) -> dict:
        d = dict(r)
        if payload:
            raw = d.get("payload")
            if raw:
                try:
                    d["payload"] = json.loads(raw)
                except (json.JSONDecodeError, ValueError):
                    # one corrupt row is data to report, not a crash for every reader
                    log.warning("work_queue payload for %s is not valid JSON; reading it as empty",
                                d.get("id"))
                    d["payload"] = {}
            else:
                d["payload"] = {}
        else:
            d.pop("payload", None)
        return d
