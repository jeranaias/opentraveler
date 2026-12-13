"""Remove the records our own tests created in the Carbon TEST instance, and nothing else.

What counts as ours (by tag or by the test naming, never by guess):
  * work centers tagged ``customFields.mfgr.id`` = ``T-*`` and processes tagged ``T-P-*``
    (tests/test_carbon_db_release.py's test shop; the real shop's VMC-01, SAW-01, ... are
    tagged with their own ids and are kept);
  * items whose readable id starts with ``TB-`` (test parts ``TB-<RUN>-...`` and the test
    stock item ``TB-AL6061-PLATE``, test tool items ``TB-<RUN>-T-*``), with their make
    methods, operations (and their tools, steps and slides), stock lines, inspection plans,
    item files and tool rows;
  * the supplier ``TB Anodizer`` the tests use for outside processing.
OT-1001 and every other record is left alone. The script refuses to delete if any record
outside this set still uses one of the test work centers or processes.

Dry run by default: prints what it would remove. ``--delete`` removes it in one transaction.
Run on the test host (the test Carbon is on 127.0.0.1 there):
    uv run python testbench/carbon/cleanup_test_records.py            # report only
    uv run python testbench/carbon/cleanup_test_records.py --delete   # after the report is agreed
Tests call :func:`cleanup` on teardown for the records of their own run.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
log = logging.getLogger(__name__)

TEST_ITEM_PREFIX = "TB-"
TEST_WC_TAG = "T-"
TEST_PROCESS_TAG = "T-P-"
TEST_SUPPLIER = "TB Anodizer"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _ensure_src_on_path() -> None:
    if importlib.util.find_spec("mfgr") is None:
        src = str(ROOT / "src")
        if src not in sys.path:
            sys.path.append(src)


def _like(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _query_blockers(b, wcs: list[dict], procs: list[dict], ids: list[str]) -> list[str]:
    wc_ids = [w["id"] for w in wcs]
    proc_ids = [p["id"] for p in procs]
    clauses: list[str] = []
    params: list[object] = []
    if wc_ids:
        clauses.append('o."workCenterId" = ANY(%s)')
        params.append(wc_ids)
    if proc_ids:
        clauses.append('o."processId" = ANY(%s)')
        params.append(proc_ids)
    if not clauses:
        return []
    sql = (
        'SELECT DISTINCT i."readableId" FROM "methodOperation" o '
        'JOIN "makeMethod" m ON m."id" = o."makeMethodId" '
        'JOIN "item" i ON i."id" = m."itemId" '
        f'WHERE ({" OR ".join(clauses)})'
    )
    if ids:
        sql += ' AND NOT (i."id" = ANY(%s))'
        params.append(ids)
    rows = b._q(sql, tuple(params))
    return [r["readableId"] for r in rows]


def plan(b, item_prefix: str = TEST_ITEM_PREFIX, shared: bool = True) -> dict:
    """What a cleanup would remove (read only). ``item_prefix`` narrows the items (a test run
    passes ``TB-<RUN>-``); ``shared`` adds the test shop, stock item and supplier."""
    co = b.company_id
    with b.tx():
        items = b._q('SELECT "id", "readableId", "type" FROM "item" WHERE "companyId" = %s AND "readableId" LIKE %s '
                     'ORDER BY "readableId"', (co, _like(item_prefix)))
        if not shared:  # keep the shared stock item out of a per-run cleanup
            items = [i for i in items if i["type"] != "Material"]
        ids = [i["id"] for i in items]
        n: dict[str, int | None] = {
            "make_methods": 0,
            "operations": 0,
            "stock_lines": 0,
            "inspection_plans": 0,
            "part_rows": 0,
            "files": 0,
        }
        if ids:
            n["make_methods"] = b._one('SELECT count(*) AS n FROM "makeMethod" WHERE "itemId" = ANY(%s)', (ids,))["n"]
            n["operations"] = b._one('SELECT count(*) AS n FROM "methodOperation" o JOIN "makeMethod" m ON m."id" = '
                                     'o."makeMethodId" WHERE m."itemId" = ANY(%s)', (ids,))["n"]
            n["stock_lines"] = b._one('SELECT count(*) AS n FROM "methodMaterial" mm JOIN "makeMethod" m ON m."id" = '
                                      'mm."makeMethodId" WHERE m."itemId" = ANY(%s)', (ids,))["n"]
            n["inspection_plans"] = b._one('SELECT count(*) AS n FROM "inspectionDocument" WHERE "partId" = ANY(%s)',
                                           (ids,))["n"]
            non_mat_readables = [i["readableId"] for i in items if i["type"] != "Material"]
            if non_mat_readables:
                n["part_rows"] = b._one(
                    'SELECT count(*) AS n FROM "part" WHERE "companyId" = %s AND "id" = ANY(%s)',
                    (co, non_mat_readables),
                )["n"]
            try:
                n["files"] = b._one("SELECT count(*) AS n FROM storage.objects WHERE bucket_id = %s AND "
                                    "split_part(name, '/', 3) = ANY(%s)", (b._bucket(), ids))["n"]
            except Exception as exc:  # noqa: BLE001 - storage schema not readable with this role
                log.warning("cleanup plan: storage.objects count unavailable: %s: %s", type(exc).__name__, exc)
                n["files"] = None
        wcs, procs, sups = [], [], []
        if shared:
            wcs = b._q('SELECT "id", "name", "customFields"->\'mfgr\'->>\'id\' AS tag, "overheadRate" FROM "workCenter" '
                       'WHERE "companyId" = %s AND "customFields"->\'mfgr\'->>\'id\' LIKE %s ORDER BY "name"',
                       (co, _like(TEST_WC_TAG)))
            wcs = [w for w in wcs if not (w["tag"] or "").startswith(TEST_PROCESS_TAG)]
            procs = b._q('SELECT "id", "name", "customFields"->\'mfgr\'->>\'id\' AS tag FROM "process" '
                         'WHERE "companyId" = %s AND "customFields"->\'mfgr\'->>\'id\' LIKE %s ORDER BY "name"',
                         (co, _like(TEST_PROCESS_TAG)))
            sups = b._q('SELECT "id", "name" FROM "supplier" WHERE "companyId" = %s AND "name" = %s',
                        (co, TEST_SUPPLIER))
        # Anything outside the set that still uses a test work center or process blocks the cleanup.
        blockers = _query_blockers(b, wcs, procs, ids)
    return {"company_id": co, "item_prefix": item_prefix, "items": items, "counts": n, "work_centers": wcs,
            "processes": procs, "suppliers": sups, "blockers": blockers}


def report(p: dict) -> str:
    parts = sum(1 for i in p["items"] if i["type"] != "Material")
    mats = [i["readableId"] for i in p["items"] if i["type"] == "Material"]
    lines = [f"company {p['company_id']}: records our tests created (items {p['item_prefix']}*)",
             f"  items: {len(p['items'])} ({parts} test parts, materials {mats})",
             "  " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in p["counts"].items())]
    for w in p["work_centers"]:
        lines.append(f"  work center {w['name']!r} {w['id']} (tag {w['tag']})")
    for pr in p["processes"]:
        lines.append(f"  process {pr['name']!r} {pr['id']} (tag {pr['tag']})")
    for s in p["suppliers"]:
        lines.append(f"  supplier {s['name']!r} {s['id']} (and its supplier processes)")
    if p["blockers"]:
        lines.append(f"  BLOCKED: other items use the test work centers/processes: {p['blockers'][:20]}")
    return "\n".join(lines)


def _list_storage_files(b, ids: list[str]) -> tuple[list[str], str | None]:
    """Read object paths for ``ids`` from ``storage.objects`` without breaking the delete tx on role error."""
    if not ids:
        return [], None
    try:
        with b.tx():
            rows = b._q(
                "SELECT name FROM storage.objects WHERE bucket_id = %s AND split_part(name, '/', 3) = ANY(%s)",
                (b._bucket(), ids),
            )
    except Exception as exc:  # noqa: BLE001 - storage schema may be inaccessible to this DB role
        msg = f"storage.objects lookup skipped ({type(exc).__name__}: {exc})"
        log.warning("cleanup: %s", msg)
        return [], msg
    return [r["name"] for r in rows], None


def _delete_storage_objects(b, names: list[str]) -> tuple[int, list[str], list[str]]:
    """Best-effort delete of storage object names after DB commit; returns (deleted, orphaned, errors)."""
    if not names or not (b.storage_url and b.service_key):
        return 0, list(names), ["storage credentials unavailable"] if names else []
    import httpx

    headers = {"Authorization": f"Bearer {b.service_key}", "apikey": b.service_key}
    deleted = 0
    orphaned: list[str] = []
    errors: list[str] = []
    with httpx.Client(timeout=60) as http:
        for i in range(0, len(names), 100):
            batch = names[i:i + 100]
            try:
                r = http.request(
                    "DELETE",
                    f"{b.storage_url}/object/{b._bucket()}",
                    headers=headers,
                    json={"prefixes": batch},
                )
            except Exception as exc:  # noqa: BLE001 - record failed batch after DB commit
                orphaned.extend(batch)
                errors.append(f"storage delete failed ({type(exc).__name__}: {exc})")
                continue
            if r.status_code >= 300:
                orphaned.extend(batch)
                errors.append(f"storage delete: HTTP {r.status_code} {r.text[:200]}")
            else:
                deleted += len(batch)
    return deleted, orphaned, errors


def _delete_files(b, ids: list[str]) -> int:
    """Item files through the storage API (the test instance's own key), not by editing its tables."""
    if not ids:
        return 0
    if not (b.storage_url and b.service_key):
        log.warning("cleanup _delete_files: storage credentials unconfigured for %d item(s)", len(ids))
        return 0
    names, err = _list_storage_files(b, ids)
    if err or not names:
        return 0
    deleted, _orphaned, errors = _delete_storage_objects(b, names)
    if errors:
        raise RuntimeError("; ".join(errors))
    return deleted


def _delete_supplier_processes(b, sup_ids: list[str], proc_ids: list[str]) -> None:
    clauses: list[str] = []
    params: list[object] = []
    if sup_ids:
        clauses.append('"supplierId" = ANY(%s)')
        params.append(sup_ids)
    if proc_ids:
        clauses.append('"processId" = ANY(%s)')
        params.append(proc_ids)
    if not clauses:
        return
    params.append(b.company_id)
    b._q(f'DELETE FROM "supplierProcess" WHERE ({" OR ".join(clauses)}) AND "companyId" = %s', tuple(params))


def delete(b, p: dict) -> dict:
    """Remove what :func:`plan` listed: DB rows inside a transaction (re-validating blockers),
    then storage objects after commit (best-effort, recording any orphans instead of raising)."""
    if p.get("blockers"):
        raise RuntimeError(f"not deleting: other items use the test work centers/processes: {p['blockers'][:20]}")
    ids = [i["id"] for i in p["items"]]
    parts = [i["id"] for i in p["items"] if i["type"] != "Material"]
    mats = [i["id"] for i in p["items"] if i["type"] == "Material"]
    wcs = p.get("work_centers", [])
    procs = p.get("processes", [])
    sups = p.get("suppliers", [])
    notes: list[str] = []
    file_names: list[str] = []
    if ids:
        file_names, lookup_err = _list_storage_files(b, ids)
        if lookup_err:
            notes.append(lookup_err)
        if not (b.storage_url and b.service_key):
            known_files = (p.get("counts") or {}).get("files")
            if file_names or known_files is None or (isinstance(known_files, int) and known_files > 0):
                raise RuntimeError(
                    "not deleting DB rows: storage credentials unavailable and item blobs may remain"
                )
            notes.append("storage deletion skipped: storage credentials unavailable (0 indexed blobs)")
    with b.tx():
        live_blockers = _query_blockers(b, wcs, procs, ids)
        if live_blockers:
            raise RuntimeError(f"not deleting: other items use the test work centers/processes: {live_blockers[:20]}")
        # inspection plans hold their part (RESTRICT); deleting an item cascades its make methods,
        # their operations and stock lines; the stock item goes once no stock line uses it.
        if ids:
            b._q('DELETE FROM "inspectionDocument" WHERE "partId" = ANY(%s) AND "companyId" = %s', (ids, b.company_id))
        tools = sorted({i["readableId"] for i in p["items"] if i["type"] == "Tool"})
        if tools:  # a Tool item's "tool" row is keyed by its readable id (no foreign key to cascade)
            b._q('DELETE FROM "tool" WHERE "id" = ANY(%s) AND "companyId" = %s', (tools, b.company_id))
        if parts:
            # assembly BOM lines point at their child items (RESTRICT): drop them before the items
            b._q('DELETE FROM "methodMaterial" WHERE "itemId" = ANY(%s) AND "companyId" = %s', (parts, b.company_id))
            b._q('DELETE FROM "item" WHERE "id" = ANY(%s) AND "companyId" = %s', (parts, b.company_id))
            readable = sorted({i["readableId"] for i in p["items"] if i["type"] != "Material"})
            for side in ("part", "consumable", "fixture"):
                b._q(f'DELETE FROM "{side}" WHERE "id" = ANY(%s) AND "companyId" = %s', (readable, b.company_id))
        if mats:
            b._q('DELETE FROM "item" WHERE "id" = ANY(%s) AND "companyId" = %s', (mats, b.company_id))
        sup_ids = [s["id"] for s in sups]
        proc_ids = [x["id"] for x in procs]
        if sup_ids or proc_ids:
            _delete_supplier_processes(b, sup_ids, proc_ids)
        if sup_ids:
            b._q('DELETE FROM "supplier" WHERE "id" = ANY(%s) AND "companyId" = %s', (sup_ids, b.company_id))
        if wcs:
            b._q('DELETE FROM "workCenter" WHERE "id" = ANY(%s) AND "companyId" = %s',
                 ([w["id"] for w in wcs], b.company_id))
        if proc_ids:
            b._q('DELETE FROM "process" WHERE "id" = ANY(%s) AND "companyId" = %s', (proc_ids, b.company_id))
    files_deleted = 0
    orphaned_files: list[str] = []
    if file_names and b.storage_url and b.service_key:
        files_deleted, orphaned_files, del_errs = _delete_storage_objects(b, file_names)
        if del_errs:
            notes.extend(del_errs)
        if orphaned_files:
            notes.append(f"orphaned storage blobs left behind after DB commit: {len(orphaned_files)}")
    return {
        "items": len(ids),
        "files": files_deleted,
        "work_centers": len(wcs),
        "processes": len(procs),
        "suppliers": len(sups),
        "orphaned_files": orphaned_files,
        "notes": notes,
    }


def _merge_delete_result(done: dict, res: dict, notes: list[str]) -> None:
    for k, v in res.items():
        if k == "notes":
            notes.extend(v)
        elif k == "orphaned_files":
            if v:
                done.setdefault("orphaned_files", []).extend(v)
        elif isinstance(v, int):
            done[k] = done.get(k, 0) + v


def cleanup(b, item_prefix: str, shared: bool = True) -> tuple[dict, list[str]]:
    """Test teardown: remove one run's items, then the shared test records if nothing else
    still uses them. Returns (what was removed, notes)."""
    notes: list[str] = []
    done: dict = {}
    _merge_delete_result(done, delete(b, plan(b, item_prefix, shared=False)), notes)
    if shared:
        p = plan(b, TEST_ITEM_PREFIX, shared=True)
        if any(i["type"] != "Material" for i in p["items"]):
            notes.append(f"shared test records kept: {sum(i['type'] != 'Material' for i in p['items'])} "
                         "test parts from other runs still exist (run cleanup_test_records.py)")
        else:
            try:
                _merge_delete_result(done, delete(b, p), notes)
            except Exception as e:  # noqa: BLE001 - leave them; the report says why
                notes.append(f"shared test records kept: {type(e).__name__}: {e}")
    return done, notes


def _derive_storage_url(dsn_str: str) -> str:
    parsed = urlparse(dsn_str)
    host = (parsed.hostname or "127.0.0.1").strip("[]")
    api_port = int(os.environ.get("MFGR_CARBON_API_PORT", "54321"))
    explicit = os.environ.get("CARBON_STORAGE_URL") or os.environ.get("MFGR_CARBON_STORAGE_URL")
    if explicit:
        ex_parsed = urlparse(explicit)
        ex_host = (ex_parsed.hostname or "").strip("[]").lower()
        if ex_host != host.lower():
            raise RuntimeError(f"storage URL host {ex_host!r} drifts from DSN host {host!r}")
        if ex_parsed.scheme == "http" and ex_host not in _LOOPBACK_HOSTS:
            raise RuntimeError(f"refusing plaintext http:// storage_url to non-loopback host {ex_host!r}")
        return explicit.rstrip("/")
    if host.lower() not in _LOOPBACK_HOSTS:
        raise RuntimeError(
            f"refusing plaintext http:// storage URL with service_role_key to non-loopback host {host!r}"
        )
    fmt_host = f"[{host}]" if ":" in host else host
    return f"http://{fmt_host}:{api_port}/storage/v1"


def _backend():
    _ensure_src_on_path()
    if importlib.util.find_spec("testbench") is None:
        root_s = str(ROOT)
        if root_s not in sys.path:
            sys.path.append(root_s)
    from testbench.carbon.release_hero import dsn

    from mfgr.carbon.db_backend import DbBackend

    dsn_str = dsn()
    host = (urlparse(dsn_str).hostname or "").strip("[]").lower()
    env_test = os.environ.get("CARBON_ENV", "").strip().lower() == "test"
    if host not in _LOOPBACK_HOSTS and not env_test:
        raise RuntimeError(f"refusing cleanup backend on non-loopback DSN host {host!r} without CARBON_ENV=test")
    state = Path(os.environ.get("MFGR_CARBON_STATE", Path.home() / ".mfgr-carbon"))
    key_file = state / "secrets" / "service_role_key"
    key = key_file.read_text(encoding="utf-8").strip() if key_file.exists() else None
    storage_url = _derive_storage_url(dsn_str) if key else None
    return DbBackend(dsn_str, storage_url=storage_url, service_key=key,
                     test_instance=True, connect_timeout=600)


backend = _backend


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delete", action="store_true", help="remove the listed records (default: report only)")
    ap.add_argument("--prefix", default=TEST_ITEM_PREFIX, help="item readable-id prefix (default TB-)")
    a = ap.parse_args(argv)
    if not a.prefix.startswith(TEST_ITEM_PREFIX):
        raise SystemExit(f"--prefix must start with {TEST_ITEM_PREFIX!r}")
    with _backend() as b:
        p = plan(b, a.prefix, shared=a.prefix == TEST_ITEM_PREFIX)
        print(report(p))
        print("CLEANUP_PLAN_JSON " + json.dumps({k: v for k, v in p.items() if k != "items"}
                                                | {"items": len(p["items"])}, default=str))
        if not a.delete:
            print("dry run: nothing deleted (rerun with --delete)")
            return 0
        print("deleted:", delete(b, p))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
