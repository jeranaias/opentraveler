"""The draft index: one precomputed summary row per draft, so lists never parse a draft.

Every write of a draft refreshes its row (``DraftIndex.refresh``, wired to the store by the
service). The row holds what the parts list, the header count and the filters need: part
fields, the status as it truly stands, the work counts, the asset names and a lower-case
search text. Lists are SQL over this table, keyset-paginated with an opaque cursor.

A database made before the index existed is backfilled at startup: the basic columns in
one SQL statement (rows show at once), the counts by a background pass.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
from typing import Any, Callable

from mfgr.api.store import Store, now
from mfgr.model import Draft, open_questions

log = logging.getLogger(__name__)

#: bump when the row's meaning changes: rows of an older version are recomputed at startup
INDEX_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS draft_index (
    id TEXT PRIMARY KEY,
    root_id TEXT, revision INTEGER, status TEXT NOT NULL, part_number TEXT NOT NULL,
    part_revision TEXT, description TEXT, material TEXT, quantity INTEGER, finish TEXT,
    project TEXT, customer TEXT, make_buy TEXT, family TEXT,
    decision_count INTEGER, flag_count INTEGER, question_count INTEGER, drawing_checks_failed INTEGER,
    work INTEGER NOT NULL DEFAULT -1,
    ops INTEGER, chars INTEGER, setup_min REAL, run_min REAL, machine_min REAL,
    gate_pending INTEGER NOT NULL DEFAULT 0,
    assets TEXT, search TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, indexed_at TEXT,
    version INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS di_updated ON draft_index (updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS di_part ON draft_index (part_number, id);
CREATE INDEX IF NOT EXISTS di_work ON draft_index (work DESC, id DESC);
CREATE INDEX IF NOT EXISTS di_status ON draft_index (status);
CREATE INDEX IF NOT EXISTS di_project ON draft_index (project);
CREATE INDEX IF NOT EXISTS di_root ON draft_index (root_id, revision);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT OR IGNORE INTO kv (key, value) VALUES ('version', 0);
CREATE TABLE IF NOT EXISTS gate_cache (key TEXT PRIMARY KEY, result TEXT NOT NULL, at TEXT NOT NULL);
"""

COLUMNS = ("id", "root_id", "revision", "status", "part_number", "part_revision", "description", "material",
           "quantity", "finish", "project", "customer", "make_buy", "family", "decision_count", "flag_count",
           "question_count", "drawing_checks_failed", "work", "ops", "chars", "setup_min", "run_min", "machine_min",
           "gate_pending", "assets", "search", "created_at", "updated_at", "indexed_at", "version")

STATUS_GROUPS = {"review": ("drafted", "in_review"), "approved": ("approved", "releasing"),
                 "released": ("released",), "failed": ("failed",), "withdrawn": ("withdrawn",)}

SORTS = {
    # name: (column, direction)
    "updated": ("updated_at", "DESC"),
    "part": ("part_number", "ASC"),
    "flags": ("work", "DESC"),
    "created": ("created_at", "DESC"),
    "project": ("project", "ASC"),
}


def search_text(*parts: Any) -> str:
    return " ".join(str(p) for p in parts if p not in (None, "")).lower()


def _enc(v: list) -> str:
    return base64.urlsafe_b64encode(json.dumps(v, separators=(",", ":")).encode()).decode().rstrip("=")


def _dec(c: str) -> list:
    try:
        v = json.loads(base64.urlsafe_b64decode(c + "=" * (-len(c) % 4)))
    except (ValueError, TypeError) as exc:
        raise ValueError("bad cursor") from exc
    if not isinstance(v, list) or len(v) != 3:
        raise ValueError("bad cursor")
    s, val, last_id = v
    if not isinstance(s, str):
        raise ValueError("bad cursor")
    if val is not None and not isinstance(val, (str, int, float)):
        raise ValueError("bad cursor")
    if not isinstance(last_id, str):
        raise ValueError("bad cursor")
    return v


def _like(q: str) -> str:
    return "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class DraftIndex:
    def __init__(self, store: Store, counts: Callable[[Draft], dict], assets: Callable[[str], dict | None]):
        """``counts(draft)``: status as it stands and the work counts (the service's review
        state); ``assets(draft_id)``: the stored asset manifest of a draft, or None."""
        self.store = store
        self.counts = counts
        self.assets = assets
        self._backfill: threading.Thread | None = None
        with store._lock:
            store._db.executescript(SCHEMA)

    # ----- writing -----

    def row(self, d: Draft, meta: dict) -> dict:
        c: dict = {}
        try:
            c = self.counts(d)
        except Exception as exc:  # noqa: BLE001 - a draft that cannot be counted still lists
            log.warning("index: counts of %s failed (%s: %s)", d.id, type(exc).__name__, exc)
        p = d.part
        ops = d.routing.operations
        dec = c.get("decision_count")
        flag = c.get("flag_count")
        return {
            "id": d.id, "root_id": meta.get("root_id") or d.id, "revision": meta.get("revision") or 1,
            "status": c.get("status") or d.status.value, "part_number": p.part_number,
            "part_revision": p.revision, "description": p.description or "", "material": p.material,
            "quantity": p.quantity, "finish": p.finish, "project": p.project, "customer": p.customer,
            "make_buy": p.make_buy or "make", "family": d.routing.family,
            "decision_count": dec, "flag_count": flag, "question_count": len(open_questions(d)),
            "drawing_checks_failed": c.get("drawing_checks_failed"),
            "work": dec if dec is not None else (flag if flag is not None else -1),
            "ops": len(ops), "chars": len(d.inspection.characteristics),
            "setup_min": round(sum(o.setup_min for o in ops), 3),
            "run_min": round(sum(o.run_min_per_part for o in ops), 3),
            "machine_min": round(sum(o.machine_min_per_part for o in ops), 3),
            "gate_pending": 1 if c.get("gate_pending") else 0,
            "assets": json.dumps(self.assets(d.id) or {}),
            "search": search_text(p.part_number, p.description, p.material, p.project, p.customer, p.revision),
            "created_at": meta.get("created_at") or now(), "updated_at": meta.get("updated_at") or now(),
            "indexed_at": now(), "version": INDEX_VERSION,
        }

    def refresh(self, d: Draft, meta: dict | None = None) -> None:
        """Recompute and store the row of ``d`` (``meta``: its drafts-table row, read when None)."""
        try:
            if meta is None:
                rows = self.store._q("SELECT root_id, revision, created_at, updated_at FROM drafts WHERE id=?",
                                     (d.id,))
                meta = dict(rows[0]) if rows else {}
            r = self.row(d, meta)
            with self.store._lock:
                self.store._db.execute(
                    f"INSERT OR REPLACE INTO draft_index ({','.join(COLUMNS)}) VALUES ({','.join('?' * len(COLUMNS))})",
                    tuple(r[k] for k in COLUMNS))
                self.store._db.execute("UPDATE kv SET value = value + 1 WHERE key='version'")
        except Exception as exc:  # noqa: BLE001 - the index never fails a write
            log.warning("index: row of %s not refreshed (%s: %s)", d.id, type(exc).__name__, exc)

    def refresh_id(self, draft_id: str) -> None:
        try:
            d = self.store.get_draft(draft_id)
        except KeyError:
            return
        self.refresh(d)

    def heal(self, d: Draft, status: str) -> None:
        """Refresh the row of ``d`` when its stored status is not ``status`` (as just computed)."""
        rows = self.store._q("SELECT status FROM draft_index WHERE id=?", (d.id,))
        if not rows or rows[0]["status"] != status:
            self.refresh(d)

    def set_assets_only(self, draft_id: str, manifest: dict) -> None:
        with self.store._lock:
            self.store._db.execute("UPDATE draft_index SET assets=? WHERE id=?", (json.dumps(manifest), draft_id))
            self.store._db.execute("UPDATE kv SET value = value + 1 WHERE key='version'")

    def delete(self, draft_id: str) -> None:
        """Remove the index row for *draft_id* (no-op if absent) and bump the version."""
        with self.store._lock:
            self.store._db.execute("DELETE FROM draft_index WHERE id=?", (draft_id,))
            self.store._db.execute("UPDATE kv SET value = value + 1 WHERE key='version'")

    # ----- backfill -----

    def backfill_basic(self) -> int:
        """Rows for drafts the index has never seen, from the drafts table alone (one SQL
        statement, no draft parsing). Their counts come later from ``backfill_full``."""
        with self.store._lock:
            cur = self.store._db.execute("""
                INSERT INTO draft_index (id, root_id, revision, status, part_number, part_revision, description,
                    material, quantity, finish, project, customer, make_buy, family, work, gate_pending, assets,
                    search, created_at, updated_at, version)
                SELECT d.id, d.root_id, d.revision, d.status, d.part_number,
                    json_extract(d.data, '$.part.revision'), COALESCE(json_extract(d.data, '$.part.description'), ''),
                    json_extract(d.data, '$.part.material'), json_extract(d.data, '$.part.quantity'),
                    json_extract(d.data, '$.part.finish'), json_extract(d.data, '$.part.project'),
                    json_extract(d.data, '$.part.customer'), COALESCE(json_extract(d.data, '$.part.make_buy'), 'make'),
                    json_extract(d.data, '$.routing.family'), -1, 1, '{}',
                    lower(d.part_number || ' ' || COALESCE(json_extract(d.data, '$.part.description'), '') || ' ' ||
                          COALESCE(json_extract(d.data, '$.part.material'), '') || ' ' ||
                          COALESCE(json_extract(d.data, '$.part.project'), '')),
                    d.created_at, d.updated_at, 0
                FROM drafts d WHERE d.id NOT IN (SELECT id FROM draft_index)""")
            n = cur.rowcount
            if n:
                self.store._db.execute("UPDATE kv SET value = value + 1 WHERE key='version'")
        return n

    def stale_ids(self) -> list[str]:
        return [r["id"] for r in self.store._q(
            "SELECT i.id FROM draft_index i JOIN drafts d ON d.id = i.id"
            " WHERE i.version < ? OR i.updated_at != d.updated_at ORDER BY i.updated_at DESC", (INDEX_VERSION,))]

    def backfill_full(self, stop: threading.Event | None = None) -> int:
        n = 0
        for draft_id in self.stale_ids():
            if stop is not None and stop.is_set():
                break
            self.refresh_id(draft_id)
            n += 1
        return n

    def start_backfill(self, stop: threading.Event | None = None, after: Callable[[], None] | None = None) -> None:
        self.backfill_basic()
        if not self.stale_ids():
            if after:
                after()
            return

        def run():
            try:
                n = self.backfill_full(stop)
                log.info("index: %d draft rows recomputed", n)
            except Exception as exc:  # noqa: BLE001
                log.warning("index backfill stopped: %s", exc)
            if after:
                after()

        self._backfill = threading.Thread(target=run, name="mfgr-index-backfill", daemon=True)
        self._backfill.start()

    # ----- reading -----

    def _where(self, status: str | None, project: str | None, q: str | None, make_buy: str | None,
               family: str | None) -> tuple[list[str], list]:
        where, args = [], []
        if status and status != "all":
            group = STATUS_GROUPS.get(status, (status,))
            where.append(f"status IN ({','.join('?' * len(group))})")
            args += list(group)
        elif not status:  # the default list leaves withdrawn drafts out ("all" or "withdrawn" shows them)
            where.append("status != 'withdrawn'")
        if project:
            where.append("COALESCE(project, '') = ?")
            args.append(project)
        if make_buy:
            where.append("make_buy = ?")
            args.append(make_buy)
        if family:
            where.append("family = ?")
            args.append(family)
        if q and q.strip():
            for word in q.strip().split():
                where.append("search LIKE ? ESCAPE '\\'")
                args.append(_like(word))
        return where, args

    def page(self, *, limit: int | None = None, cursor: str | None = None, sort: str = "updated",
             status: str | None = None, project: str | None = None, q: str | None = None,
             make_buy: str | None = None, family: str | None = None) -> dict:
        """One page of rows (``limit`` None = all), the cursor of the next page and the total
        that matches the filters."""
        col, direction = SORTS.get(sort, SORTS["updated"])
        col_sql = "COALESCE(project, '')" if col == "project" else col
        where, args = self._where(status, project, q, make_buy, family)
        base_where = list(where)
        base_args = list(args)
        if cursor:
            s, v, last_id = _dec(cursor)
            if s != sort:
                raise ValueError("cursor is for another sort order")
            op = "<" if direction == "DESC" else ">"
            where.append(f"({col_sql} {op} ? OR ({col_sql} = ? AND id {op} ?))")
            args += [v, v, last_id]
        sql = f"SELECT * FROM draft_index{' WHERE ' + ' AND '.join(where) if where else ''}" \
              f" ORDER BY {col_sql} {direction}, id {direction}"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit) + 1)
        rows = [dict(r) for r in self.store._q(sql, tuple(args))]
        nxt = None
        if limit is not None and len(rows) > limit:
            rows = rows[:limit]
            last = rows[-1]
            cur_val = (last.get("project") or "") if col == "project" else last[col]
            nxt = _enc([sort, cur_val, last["id"]])
        total = self.store._q(f"SELECT COUNT(*) AS n FROM draft_index"
                              f"{' WHERE ' + ' AND '.join(base_where) if base_where else ''}",
                              tuple(base_args))[0]["n"]
        return {"rows": rows, "next_cursor": nxt, "total": total}

    def summary(self, project: str | None = None) -> dict:
        where, args = self._where(None, project, None, None, None)
        w = f" WHERE {' AND '.join(where)}" if where else ""
        by = {r["status"]: r["n"] for r in self.store._q(
            f"SELECT status, COUNT(*) AS n FROM draft_index{w} GROUP BY status", tuple(args))}
        open_w = (w + " AND " if w else " WHERE ") + "status IN ('drafted','in_review')"
        agg = self.store._q(
            f"SELECT COALESCE(SUM(COALESCE(decision_count, flag_count, 0)), 0) AS work,"
            f" SUM(CASE WHEN decision_count IS NULL THEN 1 ELSE 0 END) AS inexact,"
            f" SUM(gate_pending) AS gate_pending FROM draft_index{open_w}", tuple(args))[0]
        total = sum(by.values())
        groups = {k: sum(by.get(s, 0) for s in v) for k, v in STATUS_GROUPS.items()}
        return {"total": total, "by_status": by, "review": groups["review"], "approved": groups["approved"],
                "releasing": by.get("releasing", 0), "released": groups["released"], "failed": groups["failed"],
                "decisions": int(agg["work"] or 0), "exact": not agg["inexact"],
                "gate_pending": int(agg["gate_pending"] or 0), "projects": self.projects()}

    def projects(self) -> list[str]:
        return [r["project"] for r in self.store._q(
            "SELECT DISTINCT project FROM draft_index WHERE project IS NOT NULL AND project != '' ORDER BY project")]

    def project_counts(self) -> dict[str, int]:
        rows = self.store._q(
            "SELECT COALESCE(project, '') AS proj, COUNT(*) AS n FROM draft_index"
            " WHERE status != 'withdrawn' GROUP BY proj ORDER BY proj"
        )
        return {r["proj"]: int(r["n"]) for r in rows}

    def manifest(self, draft_id: str) -> dict:
        rows = self.store._q("SELECT assets FROM draft_index WHERE id=?", (draft_id,))
        if not rows or not rows[0]["assets"]:
            return {}
        try:
            return json.loads(rows[0]["assets"])
        except ValueError:
            return {}

    # ----- the checker gate's results, kept across restarts -----

    def gate_get(self, key: str) -> dict | None:
        rows = self.store._q("SELECT result FROM gate_cache WHERE key=?", (key,))
        return json.loads(rows[0]["result"]) if rows else None

    def gate_put(self, key: str, result: dict) -> None:
        with self.store._lock:
            self.store._db.execute("INSERT OR REPLACE INTO gate_cache (key, result, at) VALUES (?,?,?)",
                                   (key, json.dumps(result), now()))
