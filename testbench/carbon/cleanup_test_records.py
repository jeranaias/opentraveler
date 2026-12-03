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
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

TEST_ITEM_PREFIX = "TB-"
TEST_WC_TAG = "T-"
TEST_PROCESS_TAG = "T-P-"
TEST_SUPPLIER = "TB Anodizer"


def _like(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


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
        n = {"make_methods": 0, "operations": 0, "stock_lines": 0, "inspection_plans": 0, "files": 0}
        if ids:
            n["make_methods"] = b._one('SELECT count(*) AS n FROM "makeMethod" WHERE "itemId" = ANY(%s)', (ids,))["n"]
            n["operations"] = b._one('SELECT count(*) AS n FROM "methodOperation" o JOIN "makeMethod" m ON m."id" = '
                                     'o."makeMethodId" WHERE m."itemId" = ANY(%s)', (ids,))["n"]
            n["stock_lines"] = b._one('SELECT count(*) AS n FROM "methodMaterial" mm JOIN "makeMethod" m ON m."id" = '
                                      'mm."makeMethodId" WHERE m."itemId" = ANY(%s)', (ids,))["n"]
            n["inspection_plans"] = b._one('SELECT count(*) AS n FROM "inspectionDocument" WHERE "partId" = ANY(%s)',
                                           (ids,))["n"]
            n["part_rows"] = b._one('SELECT count(*) AS n FROM "part" WHERE "companyId" = %s AND "id" = ANY(%s)',
                                    (co, [i["readableId"] for i in items if i["type"] != "Material"] or [""]))["n"]
            try:
                n["files"] = b._one("SELECT count(*) AS n FROM storage.objects WHERE bucket_id = %s AND "
                                    "split_part(name, '/', 3) = ANY(%s)", (b._bucket(), ids))["n"]
            except Exception:  # noqa: BLE001 - storage schema not readable with this role
                n["files"] = None
        wcs = procs = sups = []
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
        blockers = []
        if wcs or procs:
            blockers = b._q(
                'SELECT DISTINCT i."readableId" FROM "methodOperation" o JOIN "makeMethod" m ON m."id" = o."makeMethodId" '
                'JOIN "item" i ON i."id" = m."itemId" WHERE (o."workCenterId" = ANY(%s) OR o."processId" = ANY(%s)) '
                'AND NOT (i."id" = ANY(%s))',
                ([w["id"] for w in wcs] or [""], [p["id"] for p in procs] or [""], ids or [""]))
    return {"company_id": co, "item_prefix": item_prefix, "items": items, "counts": n, "work_centers": wcs,
            "processes": procs, "suppliers": sups, "blockers": [r["readableId"] for r in blockers]}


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


def _delete_files(b, ids: list[str]) -> int:
    """Item files through the storage API (the test instance's own key), not by editing its tables."""
    if not (ids and b.storage_url and b.service_key):
        return 0
    import httpx

    with b.tx():
        rows = b._q("SELECT name FROM storage.objects WHERE bucket_id = %s AND split_part(name, '/', 3) = ANY(%s)",
                    (b._bucket(), ids))
    names = [r["name"] for r in rows]
    headers = {"Authorization": f"Bearer {b.service_key}", "apikey": b.service_key}
    with httpx.Client(timeout=60) as http:
        for i in range(0, len(names), 100):
            r = http.request("DELETE", f"{b.storage_url}/object/{b._bucket()}", headers=headers,
                             json={"prefixes": names[i:i + 100]})
            if r.status_code >= 300:
                raise RuntimeError(f"storage delete: HTTP {r.status_code} {r.text[:200]}")
    return len(names)


def delete(b, p: dict) -> dict:
    """Remove what :func:`plan` listed, in one transaction (files first, through storage)."""
    if p["blockers"]:
        raise RuntimeError(f"not deleting: other items use the test work centers/processes: {p['blockers'][:20]}")
    ids = [i["id"] for i in p["items"]]
    files = _delete_files(b, ids)
    parts = [i["id"] for i in p["items"] if i["type"] != "Material"]
    mats = [i["id"] for i in p["items"] if i["type"] == "Material"]
    with b.tx():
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
        if p["suppliers"]:
            b._q('DELETE FROM "supplier" WHERE "id" = ANY(%s) AND "companyId" = %s',
                 ([s["id"] for s in p["suppliers"]], b.company_id))
        if p["work_centers"]:
            b._q('DELETE FROM "workCenter" WHERE "id" = ANY(%s) AND "companyId" = %s',
                 ([w["id"] for w in p["work_centers"]], b.company_id))
        if p["processes"]:
            b._q('DELETE FROM "process" WHERE "id" = ANY(%s) AND "companyId" = %s',
                 ([x["id"] for x in p["processes"]], b.company_id))
    return {"items": len(ids), "files": files, "work_centers": len(p["work_centers"]),
            "processes": len(p["processes"]), "suppliers": len(p["suppliers"])}


def cleanup(b, item_prefix: str, shared: bool = True) -> tuple[dict, list[str]]:
    """Test teardown: remove one run's items, then the shared test records if nothing else
    still uses them. Returns (what was removed, notes)."""
    notes: list[str] = []
    done = delete(b, plan(b, item_prefix, shared=False))
    if shared:
        p = plan(b, TEST_ITEM_PREFIX, shared=True)
        if any(i["type"] != "Material" for i in p["items"]):
            notes.append(f"shared test records kept: {sum(i['type'] != 'Material' for i in p['items'])} "
                         "test parts from other runs still exist (run cleanup_test_records.py)")
        else:
            try:
                for k, v in delete(b, p).items():
                    done[k] = done.get(k, 0) + v
            except Exception as e:  # noqa: BLE001 - leave them; the report says why
                notes.append(f"shared test records kept: {type(e).__name__}: {e}")
    return done, notes


def _backend():
    from release_hero import dsn

    from mfgr.carbon.db_backend import DbBackend

    state = Path(os.environ.get("MFGR_CARBON_STATE", Path.home() / ".mfgr-carbon"))
    key_file = state / "secrets" / "service_role_key"
    key = key_file.read_text().strip() if key_file.exists() else None
    return DbBackend(dsn(), storage_url="http://127.0.0.1:54321/storage/v1" if key else None, service_key=key,
                     test_instance=True, connect_timeout=600)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delete", action="store_true", help="remove the listed records (default: report only)")
    ap.add_argument("--prefix", default=TEST_ITEM_PREFIX, help="item readable-id prefix (default TB-)")
    a = ap.parse_args(argv)
    if not a.prefix.startswith(TEST_ITEM_PREFIX):
        raise SystemExit(f"--prefix must start with {TEST_ITEM_PREFIX!r}")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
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
