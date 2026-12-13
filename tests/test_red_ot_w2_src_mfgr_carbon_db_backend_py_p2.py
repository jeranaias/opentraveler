"""Regression tests for src/mfgr/carbon/db_backend.py Part 2."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import db_backend as db_mod  # noqa: E402
from mfgr.carbon.mapping import CarbonMapping  # noqa: E402
from mfgr.model import Characteristic, Confidence, SamplingRule  # noqa: E402


def _make_stub_backend() -> db_mod.DbBackend:
    be = db_mod.DbBackend.__new__(db_mod.DbBackend)
    be.conn = MagicMock()
    be._depth = 0
    be.company_id = "co_1"
    be.user_id = "usr_1"
    be.mapping = CarbonMapping()
    be._location_id = "loc_1"
    be.storage_url = None
    be.service_key = None
    be._shop = None
    be._draft = None
    be._gauge_types = {}
    be._tool_cache = {}
    be.calls = 0
    be.warnings = []
    return be


def _char(cid: str, desc: str) -> Characteristic:
    return Characteristic(
        id=cid,
        feature_id=f"F_{cid}",
        description=desc,
        nominal=10.0,
        plus=0.1,
        minus=0.1,
        unit="mm",
        gauge="caliper",
        sampling=SamplingRule(kind="all"),
        operation_seq=10,
        critical=False,
        confidence=Confidence(score=0.95, ready=True),
    )


def test_replace_inspection_plan_rebuilds_when_surviving_rows_are_not_prefix():
    """REM-OT-0517: inserting a new label ahead of surviving rows triggers full order rebuild."""
    be = _make_stub_backend()
    be._item = lambda item_id: {"id": item_id, "readableId": "P1", "revision": "A"}  # type: ignore[method-assign]
    be._gauge_type = lambda name: "gt_caliper"  # type: ignore[method-assign]
    be._plan_group = lambda item, lock=False: [{"id": "plan_1", "status": "Draft", "version": 1}]  # type: ignore[method-assign]
    be._feature_rows = lambda pid: [  # type: ignore[method-assign]
        {
            "id": "feat_2",
            "label": "B1",
            "description": "Existing",
            "nominalValue": Decimal("10"),
            "tolerancePlus": Decimal("0.1"),
            "toleranceMinus": Decimal("0.1"),
            "unit": "mm",
            "type": "Measurement",
            "gaugeTypeId": None,
            "gauge": "caliper",
            "samplingPlanType": "All",
            "samplingSampleSize": None,
            "samplingPercentage": None,
            "samplingAql": None,
            "samplingInspectionLevel": None,
            "samplingSeverity": None,
            "pageNumber": 1,
            "customFields": {"mfgr": {"id": "B1"}},
        }
    ]
    deleted: list[tuple] = []
    inserted: list[str] = []

    def fake_q(sql: str, params: tuple = ()):
        if 'DELETE FROM "inspectionFeature"' in sql:
            deleted.append(params)
        elif 'INSERT INTO "inspectionFeature"' in sql:
            inserted.append(params[1])
        return []

    be._q = fake_q  # type: ignore[method-assign]
    pid = be.replace_inspection_plan("item_1", [_char("A1", "New first"), _char("B1", "Existing")])
    assert pid == "plan_1"
    assert deleted and deleted[0][0] == "feat_2"
    assert inserted == ["A1", "B1"]


def test_replace_bom_batches_lookups_and_inserts():
    """REM-OT-0518: replace_bom resolves items, MTO methods, and UOMs in batched queries."""
    be = _make_stub_backend()
    be._method = lambda mm_id, lock=False: {"id": mm_id, "status": "Draft"}  # type: ignore[method-assign]
    be._op_ids_by_seq = lambda mm_id: {10: "op_10"}  # type: ignore[method-assign]
    sqls: list[str] = []

    def fake_q(sql: str, params: tuple = ()):
        sqls.append(sql)
        if 'FROM "item" WHERE "id" = ANY' in sql:
            return [{"id": "i1", "type": "Part"}, {"id": "i2", "type": "Part"}]
        if 'FROM "makeMethod"' in sql:
            return [{"itemId": "i2", "id": "sub_mm_2"}]
        if 'FROM "unitOfMeasure"' in sql:
            return [{"code": "EA"}]
        if 'INSERT INTO "methodMaterial"' in sql:
            return [{"id": "bm_1"}, {"id": "bm_2"}]
        return []

    be._q = fake_q  # type: ignore[method-assign]
    out = be.replace_bom(
        "mm_1",
        [
            {"item_id": "i1", "quantity": 2, "unit": "EA", "operation_seq": 10, "find": "1"},
            {"item_id": "i2", "quantity": 4, "unit": "ea", "method_type": "Make to Order", "find": "2"},
        ],
    )
    assert out == ["bm_1", "bm_2"]
    assert sum('INSERT INTO "methodMaterial"' in s for s in sqls) == 1
    assert any('FROM "unitOfMeasure"' in s and "ANY" in s for s in sqls)


def test_replace_op_tools_batches_reads_and_preserves_non_fixture_tools():
    """REM-OT-0526 & REM-OT-0520: batches across ops and avoids deleting/re-inserting non-Fixture tools."""
    be = _make_stub_backend()
    be._method = lambda mm_id, lock=False: {"id": mm_id, "status": "Draft"}  # type: ignore[method-assign]
    be._op_ids_by_seq = lambda mm_id: {10: "op_10", 20: "op_20"}  # type: ignore[method-assign]
    sqls: list[str] = []
    inserts: list[tuple] = []
    deletes: list[tuple] = []

    def fake_q(sql: str, params: tuple = ()):
        sqls.append(sql)
        s = sql.lstrip()
        if s.startswith("DELETE"):
            deletes.append(params)
            return []
        if s.startswith("INSERT"):
            inserts.append(params)
            return []
        if s.startswith("SELECT") and 'FROM "methodOperationTool"' in sql:
            return [
                {"id": "mot_nf", "operationId": "op_10", "toolId": "tool_endmill", "itemType": "Tool"},
                {"id": "mot_stale", "operationId": "op_20", "toolId": "fix_old", "itemType": "Fixture"},
            ]
        return []

    be._q = fake_q  # type: ignore[method-assign]
    be.replace_op_tools("mm_1", {10: ["tool_endmill", "fix_new"], 20: []})
    assert sum(s.lstrip().startswith("SELECT") and 'FROM "methodOperationTool"' in s for s in sqls) == 1
    assert deletes == [("mot_stale", "co_1")]
    assert inserts == [("op_10", "fix_new", "co_1", "usr_1")]


def test_require_audit_identity_blocks_blank_company_or_user():
    """REM-OT-0524: empty company_id or user_id aborts Carbon DB writes."""
    be = _make_stub_backend()
    be.user_id = "   "
    with pytest.raises(db_mod.CarbonReleaseError, match="user_id is required"):
        be.replace_op_tools("mm_1", {})

    be.user_id = "usr_1"
    be.company_id = ""
    with pytest.raises(db_mod.CarbonReleaseError, match="company_id is required"):
        be.activate("mm_1", "plan_1")


def test_read_back_bom_and_read_back_coerce_null_fields_and_preserve_uom_casing():
    """REM-OT-0522, REM-OT-0521, REM-OT-0525: NULL numerics/UOMs, consistent UOM casing, safe missing feature keys."""
    be = _make_stub_backend()
    be._stored_documents = lambda item_id: {}  # type: ignore[method-assign]
    be._item = lambda item_id: {  # type: ignore[method-assign]
        "id": item_id, "readableId": "ASM-1", "revision": "A", "type": "Assembly",
        "replenishmentSystem": "Make", "name": "Asm 1", "description": "Desc",
    }
    be._method_rows = lambda item_id: [{"id": "mm_1", "status": "Active", "version": 1, "customFields": {}}]  # type: ignore[method-assign]
    be._plan_group = lambda item, lock=False: [{"id": "plan_1", "status": "Active", "version": 1}]  # type: ignore[method-assign]
    be._feature_rows = lambda pid: [  # type: ignore[method-assign]
        {
            "label": "D1",
            "nominalValue": Decimal("12.0"),
            "samplingPlanType": "All",
            "samplingSampleSize": None,
        }
    ]
    be._floor_rows = lambda oids: {"op_1": {"tools": [{"toolId": "t1", "quantity": None}], "steps": []}}  # type: ignore[method-assign]

    def fake_q(sql: str, params: tuple = ()):
        if 'FROM "makeMethod"' in sql:
            return [{"id": "mm_1", "status": "Active", "version": 1, "customFields": {}}]
        if 'FROM "methodOperation"' in sql and '"customFields"' not in sql:
            return [{"id": "op_1", "order": Decimal("10")}]
        if 'FROM "methodMaterial" m' in sql and 'mfgr' in sql:
            return [{"itemId": "comp_1", "quantity": None, "unitOfMeasureCode": None,
                     "methodType": "Pull from Inventory", "methodOperationId": "op_1", "customFields": None}]
        if 'FROM "item" WHERE "id" = ANY' in sql:
            return [{"id": "comp_1", "readableId": "COMP-1", "revision": "A", "type": "Part",
                     "replenishmentSystem": "Buy", "unitOfMeasureCode": "EA", "name": "Comp"}]
        if 'FROM "methodMaterial" m LEFT JOIN "item"' in sql:
            return [{"id": "mat_1", "itemId": "raw_1", "readableId": "RAW-AL", "quantity": None,
                     "unitOfMeasureCode": "EA", "customFields": {}}]
        if 'FROM "methodOperation"' in sql:
            return [{"id": "op_1", "order": Decimal("10"), "operationType": "Process",
                     "inspectionDocumentId": None, "workCenterId": "wc_1", "processId": "p_1",
                     "description": None, "machineTime": Decimal("1"), "machineUnit": "Minutes/Piece",
                     "laborTime": Decimal("1"), "laborUnit": "Minutes/Piece", "setupTime": Decimal("5"),
                     "setupUnit": "Total Minutes", "operationSupplierProcessId": None, "operationLeadTime": None,
                     "operationMinimumCost": None, "operationUnitCost": None, "customFields": {}}]
        return []

    be._q = fake_q  # type: ignore[method-assign]
    bom = be.read_back_bom("item_asm")
    assert bom["materials"][0]["quantity"] == 0.0
    assert bom["materials"][0]["unit"] == ""
    assert bom["items"]["comp_1"]["unit"] == "ea"

    part_back = be.read_back("item_1")
    assert part_back["materials"][0]["quantity"] == 0.0
    assert part_back["materials"][0]["unit"] == "EA"
    assert part_back["operations"][0]["floor"]["tools"] == [{"tool_id": "t1", "quantity": 0.0}]
    assert part_back["characteristics"][0]["id"] == "D1"
    assert part_back["characteristics"][0]["description"] == ""
