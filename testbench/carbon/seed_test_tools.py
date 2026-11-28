"""Create the cutting-tool items the demo shop's tools map to, in the Carbon TEST instance.

On a real shop the ERP admin owns these records; on our test instance this script stands in
for that admin, as seed_test_material.py does for the stock item. It writes what Carbon's own
tool form writes: an ``item`` of type Tool and its ``tool`` row (keyed by the readable id,
which is how Carbon's ``tools`` view and items/getTools find it). Carbon's item triggers add
the cost, replenishment and planning rows. Idempotent: an existing tool is left as it is.

The demo shop's tools (mfgr.shopconf.store.demo_tools) map to these items, by the same id, in
testbench/carbon/mapping.test-instance.json. Run on the test machine (the test Carbon is on
127.0.0.1 there), before a release that should list tools:
    uv run python testbench/carbon/seed_test_tools.py            # report what is missing
    uv run python testbench/carbon/seed_test_tools.py --create   # create it
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


def ensure(b, readable: str, name: str, create: bool) -> tuple[str | None, str]:
    """(item id, what happened) for one tool item."""
    co = b.company_id
    with b.tx():
        row = b._one('SELECT "id" FROM "item" WHERE "readableId" = %s AND "companyId" = %s AND "type" = \'Tool\'',
                     (readable, co))
        has_tool = b._one('SELECT 1 AS ok FROM "tool" WHERE "id" = %s AND "companyId" = %s', (readable, co))
        if row and has_tool:
            return row["id"], "already there"
        if not create:
            return (row or {}).get("id"), "missing" if not row else "item without its tool row"
        if not row:
            row = b._one(
                'INSERT INTO "item" ("readableId", "name", "description", "type", "replenishmentSystem", '
                '"defaultMethodType", "itemTrackingType", "unitOfMeasureCode", "active", "companyId", "createdBy") '
                "VALUES (%s, %s, %s, 'Tool', 'Buy', 'Pull from Inventory', 'Inventory', 'EA', true, %s, %s) "
                'RETURNING "id"',
                (readable, name, f"{name} (test instance tool crib)", co, b.user_id))
        if not has_tool:
            b._q('INSERT INTO "tool" ("id", "companyId", "createdBy") VALUES (%s, %s, %s)', (readable, co, b.user_id))
    return row["id"], "created"


def main(argv: list[str] | None = None) -> int:
    from cleanup_test_records import _backend

    from mfgr.shopconf.store import demo_tools

    ap = argparse.ArgumentParser()
    ap.add_argument("--create", action="store_true", help="create the missing tool items (default: report)")
    a = ap.parse_args(argv)
    missing = 0
    with _backend() as b:
        for t in demo_tools():
            item_id, what = ensure(b, t.id, t.name, a.create)
            missing += what not in ("already there", "created")
            print(f"{t.id}: {what}{f' (item {item_id})' if item_id else ''}")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
