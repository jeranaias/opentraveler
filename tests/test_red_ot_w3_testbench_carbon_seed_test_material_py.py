"""Regression tests for testbench/carbon/seed_test_material.py (REM-OT-2418, 2419, 2421, 2422)."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.carbon import seed_test_material as sm  # noqa: E402


class _FakeBackend:
    def __init__(self, *, test_instance: bool = True, uom_exists: bool = True, view_cols: list[str] | None = None):
        self.company_id = "co_1"
        self.user_id = "u_admin"
        self.test_instance = test_instance
        self.uom_exists = uom_exists
        self.view_cols = view_cols or ["materialSubstanceId", "materialFormId"]
        self.inserted_items: list[tuple] = []
        self.material_inserted = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    @contextlib.contextmanager
    def tx(self):
        yield

    def _q(self, sql: str, params=()):
        if "information_schema.columns" in sql:
            return [{"column_name": c} for c in self.view_cols]
        if 'INSERT INTO "material"' in sql:
            self.material_inserted = True
        return []

    def _one(self, sql: str, params=()):
        if 'FROM "unitOfMeasure"' in sql:
            return {"code": sm.UOM} if self.uom_exists else None
        if 'SELECT "id" FROM "item"' in sql:
            return None
        if 'INSERT INTO "item"' in sql:
            self.inserted_items.append(tuple(params))
            return {"id": "item_mat_1"}
        if 'FROM "material"' in sql and "SELECT 1" in sql:
            return {"ok": 1} if self.material_inserted else None
        if 'FROM "material"' in sql and "materialSubstanceId" in sql:
            return {"id": sm.READABLE_ID, "materialSubstanceId": sm.SUBSTANCE, "materialFormId": sm.FORM}
        if 'FROM "materials"' in sql:
            return {
                "id": "item_mat_1",
                "unitOfMeasureCode": sm.UOM,
                "materialForm": sm.FORM,
                "materialSubstance": sm.SUBSTANCE,
            }
        return None


def test_no_sys_path_insert_zero_and_uom_validated():
    """REM-OT-2421 & REM-OT-2419: no sys.path.insert(0); UOM validated before insert."""
    src = Path(sm.__file__).read_text(encoding="utf-8")
    assert "sys.path.insert(0" not in src
    b = _FakeBackend(uom_exists=False)
    with pytest.raises(RuntimeError, match="unitOfMeasure"):
        sm.ensure(b, actor="ci-runner")
    assert not b.inserted_items


def test_actor_recorded_and_materials_view_verified(monkeypatch):
    """REM-OT-2422 & REM-OT-2418: actor stored in description and view columns queried dynamically."""
    b = _FakeBackend(view_cols=["materialSubstanceId", "materialFormId"])
    monkeypatch.setattr("testbench.carbon.cleanup_test_records.backend", lambda: b)
    rc = sm.main(["--actor", "jesse-qa"])
    assert rc == 0
    assert b.inserted_items and "jesse-qa" in b.inserted_items[0][2]

    b_prod = _FakeBackend(test_instance=False)
    with pytest.raises(RuntimeError, match="test_instance"):
        sm.ensure(b_prod, actor="jesse")
