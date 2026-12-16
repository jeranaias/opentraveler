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
import importlib.util
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _ensure_import_paths() -> None:
    if importlib.util.find_spec("testbench") is None:
        root_s = str(ROOT)
        if root_s not in sys.path:
            sys.path.append(root_s)
    if importlib.util.find_spec("mfgr") is None:
        src_s = str(ROOT / "src")
        if src_s not in sys.path:
            sys.path.append(src_s)


def assert_test_instance(b, dsn_str: str | None = None) -> None:
    """Verify the backend points at the Carbon TEST instance before mutating master data."""
    if not getattr(b, "test_instance", False):
        raise SystemExit("refusing to seed tools: backend is not marked test_instance=True")
    if dsn_str:
        host = (urlparse(dsn_str).hostname or "").strip("[]").lower()
        env_test = (
            os.environ.get("CARBON_ENV", "").strip().lower() == "test"
            or os.environ.get("MFGR_CARBON_TEST_INSTANCE", "").strip().lower() in ("1", "true", "yes")
        )
        if host not in _LOOPBACK_HOSTS and not env_test:
            raise SystemExit(f"refusing to seed tools against non-loopback host {host!r} without CARBON_ENV=test")


def ensure(b, readable: str, name: str, create: bool) -> tuple[str | None, str]:
    """(item id, what happened) for one tool item."""
    co = b.company_id
    with b.tx():
        row = b._one(
            'SELECT "id", "name", "unitOfMeasureCode", "active" FROM "item" '
            'WHERE "readableId" = %s AND "companyId" = %s AND "type" = \'Tool\'',
            (readable, co),
        )
        has_tool = b._one('SELECT 1 AS ok FROM "tool" WHERE "id" = %s AND "companyId" = %s', (readable, co))
        if row and has_tool:
            if row.get("name") != name or row.get("unitOfMeasureCode") != "EA" or row.get("active") is not True:
                return row["id"], "drifted"
            return row["id"], "already there"
        if not create:
            return (row or {}).get("id"), "missing" if not row else "item without its tool row"
        assert_test_instance(b)
        if not row:
            row = b._one(
                'INSERT INTO "item" ("readableId", "name", "description", "type", "replenishmentSystem", '
                '"defaultMethodType", "itemTrackingType", "unitOfMeasureCode", "active", "companyId", "createdBy") '
                "VALUES (%s, %s, %s, 'Tool', 'Buy', 'Pull from Inventory', 'Inventory', 'EA', true, %s, %s) "
                'ON CONFLICT ("companyId", "readableId") DO NOTHING RETURNING "id"',
                (readable, name, f"{name} (test instance tool crib)", co, b.user_id),
            )
            if row is None:
                existing = b._one(
                    'SELECT "id", "type", "name", "unitOfMeasureCode", "active" FROM "item" '
                    'WHERE "readableId" = %s AND "companyId" = %s',
                    (readable, co),
                )
                if not isinstance(existing, dict) or not existing.get("id"):
                    raise RuntimeError(f"INSERT...RETURNING yielded no id for {readable!r}")
                if existing.get("type") != "Tool":
                    raise RuntimeError(f"existing item {readable!r} has type {existing.get('type')!r}, expected 'Tool'")
                row = existing
        if not isinstance(row, dict) or not row.get("id"):
            raise RuntimeError(f"INSERT...RETURNING yielded no id for {readable!r}")
        item_id = row["id"]
        if not has_tool:
            b._q(
                'INSERT INTO "tool" ("id", "companyId", "createdBy") VALUES (%s, %s, %s) '
                'ON CONFLICT ("id", "companyId") DO NOTHING',
                (readable, co, b.user_id),
            )
            if not b._one('SELECT 1 AS ok FROM "tool" WHERE "id" = %s AND "companyId" = %s', (readable, co)):
                raise RuntimeError(f"tool row missing after insert for {readable!r}")
        if (
            "name" in row
            and (row.get("name") != name or row.get("unitOfMeasureCode") != "EA" or row.get("active") is not True)
        ):
            return item_id, "drifted"
    return item_id, "created"


def main(argv: list[str] | None = None) -> int:
    _ensure_import_paths()
    from testbench.carbon.cleanup_test_records import backend
    from testbench.carbon.release_hero import dsn

    from mfgr.shopconf.store import demo_tools

    ap = argparse.ArgumentParser()
    ap.add_argument("--create", action="store_true", help="create the missing tool items (default: report)")
    a = ap.parse_args(argv)
    missing = 0
    dsn_str = dsn()
    with backend() as b:
        if a.create:
            assert_test_instance(b, dsn_str)
        for t in demo_tools():
            try:
                item_id, what = ensure(b, t.id, t.name, a.create)
            except Exception as exc:  # noqa: BLE001 - report each tool failure without aborting loop
                missing += 1
                print(f"{t.id}: error ({type(exc).__name__}: {exc})")
                continue
            missing += what not in ("already there", "created")
            print(f"{t.id}: {what}{f' (item {item_id})' if item_id else ''}")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
