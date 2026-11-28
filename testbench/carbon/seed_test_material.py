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

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

READABLE_ID = "AL6061-T6-PLATE"
NAME = "Aluminium 6061-T6 plate"
UOM = "kg"  # plate stock is bought and issued by weight; a blank's quantity is its mass
SUBSTANCE = "aluminum"  # Carbon's materialSubstance id
FORM = "plate"  # Carbon's materialForm id


def ensure(b) -> tuple[str, bool]:
    """(item id, created) for the stock item."""
    co = b.company_id
    with b.tx():
        row = b._one('SELECT "id" FROM "item" WHERE "readableId" = %s AND "companyId" = %s AND "type" = \'Material\'',
                     (READABLE_ID, co))
        if row:
            return row["id"], False
        row = b._one(
            'INSERT INTO "item" ("readableId", "name", "description", "type", "replenishmentSystem", '
            '"defaultMethodType", "itemTrackingType", "unitOfMeasureCode", "active", "companyId", "createdBy") '
            "VALUES (%s, %s, %s, 'Material', 'Buy', 'Pull from Inventory', 'Inventory', %s, true, %s, %s) "
            'RETURNING "id"',
            (READABLE_ID, NAME, "6061-T6 aluminium plate stock, counted by weight", UOM, co, b.user_id))
        if not b._one('SELECT 1 AS ok FROM "material" WHERE "id" = %s AND "companyId" = %s', (READABLE_ID, co)):
            b._q('INSERT INTO "material" ("id", "materialSubstanceId", "materialFormId", "companyId", "createdBy") '
                 "VALUES (%s, %s, %s, %s, %s)", (READABLE_ID, SUBSTANCE, FORM, co, b.user_id))
    return row["id"], True


def main() -> int:
    from cleanup_test_records import _backend

    with _backend() as b:
        item_id, created = ensure(b)
        with b.tx():
            listed = b._one('SELECT "id", "unitOfMeasureCode", "materialForm", "materialSubstance" FROM "materials" '
                            'WHERE "readableId" = %s AND "companyId" = %s', (READABLE_ID, b.company_id))
    print(f"{READABLE_ID}: item {item_id} ({'created' if created else 'already there'}); "
          f"in Carbon's Materials list: {listed}")
    return 0 if listed else 1


if __name__ == "__main__":
    raise SystemExit(main())
