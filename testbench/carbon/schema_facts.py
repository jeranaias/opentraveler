"""Print Carbon interface facts (table columns, enum values, storage buckets) from the test DB.

Read-only. Used to check the column and enum names the backends write against the pinned
Carbon version:
    uv run python testbench/carbon/schema_facts.py [table ...]
"""

from __future__ import annotations

import sys

from mfgr.carbon.db_backend import connect, dsn

TABLES = ["methodMaterial", "methodOperation", "makeMethod", "material", "item", "location",
          "supplier", "supplierProcess", "itemReplenishment", "workCenter", "process"]


def main(tables: list[str]) -> None:
    c = connect(dsn())
    try:
        c.run("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        missing_tables: list[str] = []
        for t in tables:
            rows = c.run("SELECT column_name, data_type, udt_name, is_nullable, column_default FROM "
                         "information_schema.columns WHERE table_schema = 'public' AND table_name = :t "
                         "ORDER BY ordinal_position", t=t)
            if not rows:
                missing_tables.append(t)
            print(f"== {t}" + ("" if rows else " (no such table)"))
            for name, dtype, udt, null, default in rows:
                print(f"  {name:<32} {udt if dtype == 'USER-DEFINED' else dtype:<28} "
                      f"{'null' if null == 'YES' else 'not null':<8} {default or ''}")
        enum_rows = c.run(
            "SELECT DISTINCT t.typname, "
            "string_agg(e.enumlabel, ' | ' ORDER BY e.enumsortorder) "
            "FROM pg_type t "
            "JOIN pg_enum e ON e.enumtypid = t.oid "
            "JOIN pg_namespace n ON n.oid = t.typnamespace "
            "JOIN information_schema.columns col "
            "  ON col.udt_name = t.typname "
            "  AND col.table_schema = 'public' "
            "WHERE n.nspname = 'public' "
            "  AND col.table_name = ANY(:tables) "
            "GROUP BY t.typname ORDER BY t.typname",
            tables=tables,
        )
        print("== enums")
        for name, labels in enum_rows:
            print(f"  {name}: {labels}")
        print("== storage buckets")
        has_storage = c.run("SELECT to_regnamespace('storage')")
        if has_storage and has_storage[0][0] is not None:
            for (b,) in c.run("SELECT id FROM storage.buckets ORDER BY id"):
                print("  ", b)
        else:
            print("  storage schema absent")
        print("== locations")
        for r in c.run('SELECT "id", "name" FROM "location" ORDER BY "name"'):
            print("  ", r)
        c.run("COMMIT")
    finally:
        c.close()
    if missing_tables:
        print(f"ERROR: missing tables: {', '.join(missing_tables)}")
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:] or TABLES)
