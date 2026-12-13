"""Create the stock Material item the hero parts are cut from, in the Carbon TEST instance.

On a real shop the ERP admin owns this record; on our test instance this script stands in
for that admin. It writes what Carbon's own material form writes: an ``item`` of type
Material and its ``material`` row (substance Aluminum, form Plate), so the item shows in
Carbon's Materials list. Carbon's item triggers add the cost, replenishment and planning
rows. Idempotent: an existing item is left as it is.

The demo shop's material AL6061-T6 maps to it in testbench/carbon/mapping.test-instance.json.
Run on the test machine (the test Carbon is on 127.0.0.1 there):
    uv run python testbench/carbon/seed_test_material.py
"""

from __future__ import annotations

import argparse
import getpass
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _ensure_import_paths() -> None:
    if importlib.util.find_spec("testbench") is None:
        root_s = str(ROOT)
        if root_s not in sys.path:
            sys.path.append(root_s)


READABLE_ID = "AL6061-T6-PLATE"
NAME = "Aluminium 6061-T6 plate"
UOM = "kg"  # plate stock is bought and issued by weight; a blank's quantity is its mass
SUBSTANCE = "aluminum"  # Carbon's materialSubstance id
FORM = "plate"  # Carbon's materialForm id


def _assert_test_instance(b) -> None:
    if not getattr(b, "test_instance", False):
        raise RuntimeError("refusing to seed material on a backend not marked test_instance=True")


def _resolve_actor(actor: str | None) -> str:
    val = (actor or os.environ.get("OT_TEST_ACTOR", "")).strip()
    if not val:
        val = getpass.getuser().strip() or "testbench-seeder"
    return val


def _validate_uom(b, code: str) -> None:
    row = b._one('SELECT "code" FROM "unitOfMeasure" WHERE "code" = %s', (code,))
    if not row or row.get("code") != code:
        raise RuntimeError(f"UOM {code!r} does not exist in Carbon's unitOfMeasure catalogue")


def ensure(b, actor: str | None = None) -> tuple[str, bool]:
    """(item id, created) for the stock item.

    Requires Carbon triggers/FKs on ``item`` and ``material`` (plus valid ``unitOfMeasure``,
    ``materialSubstance``, and ``materialForm`` lookup rows). Records the named seeding
    actor alongside ``createdBy``.
    """
    _assert_test_instance(b)
    actor_name = _resolve_actor(actor)
    if not getattr(b, "user_id", None):
        raise RuntimeError("backend user_id is required to attribute createdBy on master data")
    co = b.company_id
    desc = f"6061-T6 aluminium plate stock, counted by weight [seeded by {actor_name}]"
    with b.tx():
        _validate_uom(b, UOM)
        row = b._one('SELECT "id" FROM "item" WHERE "readableId" = %s AND "companyId" = %s AND "type" = \'Material\'',
                     (READABLE_ID, co))
        created = False
        if not row:
            row = b._one(
                'INSERT INTO "item" ("readableId", "name", "description", "type", "replenishmentSystem", '
                '"defaultMethodType", "itemTrackingType", "unitOfMeasureCode", "active", "companyId", "createdBy") '
                "VALUES (%s, %s, %s, 'Material', 'Buy', 'Pull from Inventory', 'Inventory', %s, true, %s, %s) "
                'RETURNING "id"',
                (READABLE_ID, NAME, desc, UOM, co, b.user_id))
            if not isinstance(row, dict) or not row.get("id"):
                raise RuntimeError(f"INSERT...RETURNING yielded no item id for {READABLE_ID!r}")
            created = True
        if not b._one('SELECT 1 AS ok FROM "material" WHERE "id" = %s AND "companyId" = %s', (READABLE_ID, co)):
            b._q('INSERT INTO "material" ("id", "materialSubstanceId", "materialFormId", "companyId", "createdBy") '
                 "VALUES (%s, %s, %s, %s, %s)", (READABLE_ID, SUBSTANCE, FORM, co, b.user_id))
    return row["id"], created


def _verify_materials_listing(b) -> dict | None:
    cols_rows = b._q(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'materials'"
    )
    cols = {r["column_name"] for r in cols_rows} if cols_rows else set()
    sub_col = next((c for c in ("materialSubstance", "materialSubstanceId", "substance") if c in cols),
                   "materialSubstance")
    form_col = next((c for c in ("materialForm", "materialFormId", "form") if c in cols), "materialForm")
    listed = b._one(
        f'SELECT "id", "unitOfMeasureCode", "{form_col}" AS "materialForm", '
        f'"{sub_col}" AS "materialSubstance" FROM "materials" '
        'WHERE "readableId" = %s AND "companyId" = %s',
        (READABLE_ID, b.company_id),
    )
    mat_row = b._one(
        'SELECT "id", "materialSubstanceId", "materialFormId" FROM "material" '
        'WHERE "id" = %s AND "companyId" = %s',
        (READABLE_ID, b.company_id),
    )
    if not mat_row or not mat_row.get("materialSubstanceId") or not mat_row.get("materialFormId"):
        return None
    if not listed or listed.get("unitOfMeasureCode") != UOM:
        return None
    if not listed.get("materialForm") or not listed.get("materialSubstance"):
        return None
    return listed


def main(argv: list[str] | None = None) -> int:
    _ensure_import_paths()
    from testbench.carbon.cleanup_test_records import backend

    ap = argparse.ArgumentParser()
    ap.add_argument("--actor", default=None, help="named actor recorded on seeded master data")
    args = ap.parse_args(argv)
    actor = _resolve_actor(args.actor)
    with backend() as b:
        item_id, created = ensure(b, actor=actor)
        with b.tx():
            listed = _verify_materials_listing(b)
    print(f"{READABLE_ID}: item {item_id} ({'created' if created else 'already there'}, actor {actor}); "
          f"in Carbon's Materials list: {listed}")
    return 0 if listed else 1


if __name__ == "__main__":
    raise SystemExit(main())
