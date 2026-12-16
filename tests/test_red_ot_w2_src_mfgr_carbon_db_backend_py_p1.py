"""Regression tests for src/mfgr/carbon/db_backend.py Part 1."""

from __future__ import annotations

import ssl
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import db_backend as db_mod  # noqa: E402
from mfgr.carbon.mapping import CarbonMapping, OutsideProcess  # noqa: E402
from mfgr.model import Confidence, Operation, WorkCenter  # noqa: E402


def _make_stub_backend() -> db_mod.DbBackend:
    be = db_mod.DbBackend.__new__(db_mod.DbBackend)
    be.conn = MagicMock()
    be._depth = 0
    be.company_id = "co_1"
    be.user_id = "usr_1"
    be.mapping = CarbonMapping(create_missing=True)
    be._location_id = "loc_1"
    be.storage_url = "https://storage.example.test/storage/v1"
    be.service_key = "svc-key"
    be._shop = None
    be._draft = None
    be._gauge_types = None
    be._tool_cache = {}
    be.calls = 0
    be.warnings = []
    return be


def test_connect_enforces_sslmode_verify_full_and_rejects_unknown(monkeypatch):
    """REM-OT-0508: sslmode=verify-full passes check_hostname=True + CERT_REQUIRED."""
    captured: list[dict] = []

    def fake_conn(**kwargs):
        captured.append(kwargs)
        return MagicMock()

    monkeypatch.setattr(db_mod.pg8000.native, "Connection", fake_conn)
    db_mod.connect("postgresql://u:p@db.example.com:5432/app?sslmode=verify-full")
    ctx_full = captured[-1]["ssl_context"]
    assert isinstance(ctx_full, ssl.SSLContext)
    assert ctx_full.check_hostname is True
    assert ctx_full.verify_mode == ssl.CERT_REQUIRED

    db_mod.connect("postgresql://u:p@db.example.com:5432/app?sslmode=verify-ca")
    ctx_ca = captured[-1]["ssl_context"]
    assert isinstance(ctx_ca, ssl.SSLContext)
    assert ctx_ca.check_hostname is False
    assert ctx_ca.verify_mode == ssl.CERT_REQUIRED

    db_mod.connect("postgresql://u:p@db.example.com:5432/app?sslmode=disable")
    assert captured[-1]["ssl_context"] is None

    with pytest.raises(db_mod.CarbonReleaseError, match="unsupported sslmode"):
        db_mod.connect("postgresql://u:p@db.example.com:5432/app?sslmode=bogus")


def test_init_closes_connection_when_post_connect_lookup_fails(monkeypatch):
    """REM-OT-0505: connection is closed on exception during __init__ after connect()."""
    fake_conn = MagicMock()
    monkeypatch.setattr(db_mod, "connect", lambda dsn, timeout=10: fake_conn)
    monkeypatch.setattr(db_mod.DbBackend, "_only_company", lambda self: (_ for _ in ()).throw(RuntimeError("boom")))

    with pytest.raises(RuntimeError, match="boom"):
        db_mod.DbBackend("postgresql://u:p@localhost/db")

    fake_conn.close.assert_called_once()


def test_ensure_work_center_insert_omits_nonexistent_process_type():
    """REM-OT-0506: workCenter INSERT does not write a nonexistent processType column."""
    be = _make_stub_backend()
    be._loc = lambda: "loc_1"  # type: ignore[method-assign]
    queries: list[str] = []

    def fake_one(sql: str, params: tuple = ()):
        queries.append(sql)
        if 'INSERT INTO "workCenter"' in sql:
            return {"id": "wc_new"}
        return None

    be._one = fake_one  # type: ignore[method-assign]
    be._q = lambda sql, params=(): []  # type: ignore[method-assign]
    wc = WorkCenter(
        id="VMC-99",
        name="Mill 99",
        kind="mill_3ax",
        process_id="P1",
        process_name="Mill",
        max_envelope_mm=(500.0, 400.0, 300.0),
        labor_rate_per_hr=40.0,
        machine_rate_per_hr=25.0,
        default_setup_min=30.0,
    )
    got = be._ensure_work_center(wc, "proc_1")
    assert got == "wc_new"
    ins = next(q for q in queries if 'INSERT INTO "workCenter"' in q)
    assert "processType" not in ins


def test_outside_terms_handles_null_minimum_cost_with_flag():
    """REM-OT-0509: NULL supplier process minimumCost is flagged and leaves field None."""
    be = _make_stub_backend()
    be.mapping = CarbonMapping(outside={"OSP-ANOD": OutsideProcess(supplier_process_id="sp_1")})
    be._one = lambda sql, params=(): {  # type: ignore[method-assign]
        "id": "sp_1",
        "processId": "proc_anod",
        "leadTime": 5,
        "minimumCost": None,
        "unitCost": Decimal("2.50"),
    }
    op = Operation(
        seq=10,
        work_center_id="OSP-ANOD",
        process_id="P-ANOD",
        description="Anodize",
        setup_min=0.0,
        run_min_per_part=0.0,
        machine_min_per_part=0.0,
        labor_min_per_part=0.0,
        confidence=Confidence(score=0.9, ready=True),
    )
    flags: list[str] = []
    out = be._outside_terms(op, "proc_anod", flags)
    assert out["operationMinimumCost"] is None
    assert out["operationLeadTime"] == 5
    assert any("minimum cost is not set" in f for f in flags)


def test_replace_operations_memoizes_tool_item_id_and_preserves_float_order_keys(monkeypatch):
    """REM-OT-0510 & REM-OT-0507: deduplicates tool lookups and avoids float order key collisions."""
    from testbench.carbon_mock.fixtures import draft as mock_draft

    be = _make_stub_backend()
    be._draft = mock_draft("DB-OPS")
    be._method = lambda mm_id, lock=False: {"id": mm_id, "status": "Draft", "itemId": "item_1"}  # type: ignore[method-assign]
    existing = [
        {"id": "op_a", "order": 10.1, "customFields": None},
        {"id": "op_b", "order": 10.2, "customFields": None},
    ]

    def fake_q(sql: str, params: tuple = ()):
        if 'FROM "methodOperation"' in sql:
            return existing
        if 'INSERT INTO "methodOperation"' in sql:
            return [{"id": "op_created_10"}]
        return []

    be._q = fake_q  # type: ignore[method-assign]
    be._delete_op = lambda oid: None  # type: ignore[method-assign]
    be._replace_stock_line = lambda mm_id, flags: None  # type: ignore[method-assign]
    be._record_approval = lambda mm_id, flags: None  # type: ignore[method-assign]
    be._op_args = lambda op, wc_id, p_id, flags, mm_id: {  # type: ignore[method-assign]
        "order": Decimal(str(op.seq)),
        "machineTime": Decimal("1"),
        "machineUnit": "Minutes/Piece",
        "laborTime": Decimal("1"),
        "laborUnit": "Minutes/Piece",
        "setupTime": Decimal("5"),
        "setupUnit": "Minutes",
        "workCenterId": wc_id,
        "processId": p_id,
        "operationType": "Inside",
        "description": op.description,
        "operationSupplierProcessId": None,
        "operationLeadTime": None,
        "operationMinimumCost": None,
        "operationUnitCost": None,
        "customFields": {"mfgr": {}},
    }

    written_floors: list[tuple] = []
    be._write_floor = lambda item_id, op_ids, view, tool_ids, prev: written_floors.append((op_ids, prev))  # type: ignore[method-assign]

    tool_calls: list[str] = []
    be._tool_item_id = lambda r: tool_calls.append(r) or f"tid_{r}"  # type: ignore[method-assign]
    monkeypatch.setattr(db_mod.floor_mod, "floor_view", lambda d, s, m: SimpleNamespace(
        ops={10: SimpleNamespace(tools={"a": "EM-6", "b": "EM-6"}, steps=[]),
             20: SimpleNamespace(tools={"c": "EM-6"}, steps=[])},
        flags=[],
    ))
    monkeypatch.setattr(db_mod.floor_mod, "missing_tool_flag", lambda v, m: [])

    be.sync_shop = lambda shop: None  # type: ignore[method-assign]
    be._shop_kinds = {"VMC-01": "mill_3ax"}  # type: ignore[attr-defined]
    # Test _op_ids_by_seq directly with 10.1 vs 10.2 float orders too
    op_ids_map = be._op_ids_by_seq("mm_1")
    assert op_ids_map[10.1] == "op_a" and op_ids_map[10.2] == "op_b"
    assert db_mod._order_key("10.0") == 10 and type(db_mod._order_key("10.0")) is int
    assert db_mod._order_key(10.1) != db_mod._order_key(10.2)

    op = Operation(
        seq=10,
        work_center_id="VMC-01",
        process_id="P1",
        description="Mill",
        setup_min=5.0,
        run_min_per_part=1.0,
        machine_min_per_part=1.0,
        labor_min_per_part=1.0,
        confidence=Confidence(score=0.95, ready=True),
    )
    be.replace_operations("mm_1", [op], {"VMC-01": "wc_1", db_mod.PROCESS_KEY_PREFIX + "P1": "proc_1"})
    assert tool_calls == ["EM-6"]
    assert written_floors[0][1] == {10.1: {}, 10.2: {}}


def test_replace_stock_line_acquires_lock_and_uses_for_update():
    """REM-OT-0515: stock-line replacement runs in a transaction with advisory lock and FOR UPDATE."""
    be = _make_stub_backend()
    locks: list[str] = []
    sqls: list[str] = []
    be._lock = lambda key: locks.append(key)  # type: ignore[method-assign]

    def fake_q(sql: str, params: tuple = ()):
        sqls.append(sql)
        return []

    be._q = fake_q  # type: ignore[method-assign]
    flags: list[str] = []
    be._replace_stock_line("mm_stock", flags)
    assert "stock:mm_stock" in locks
    assert any('FROM "methodMaterial"' in s and "FOR UPDATE" in s for s in sqls)


def test_attach_documents_rolls_back_prior_uploads_and_records_warning(tmp_path, monkeypatch):
    """REM-OT-0514: failure on a second upload deletes prior uploaded objects and appends warning."""
    be = _make_stub_backend()
    be._stored_documents = lambda item_id: {}  # type: ignore[method-assign]

    f1 = tmp_path / "doc1.pdf"
    f2 = tmp_path / "doc2.dxf"
    f1.write_bytes(b"%PDF-1")
    f2.write_bytes(b"0\nEOF\n")
    draft = SimpleNamespace(
        part=SimpleNamespace(part_number="P1", step_path=""),
        drawing=SimpleNamespace(pdf_path=str(f1), dxf_path=str(f2)),
    )

    posts: list[str] = []
    deletes: list[str] = []

    class FakeHttp:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            posts.append(url)
            if len(posts) == 1:
                return SimpleNamespace(status_code=200, text="ok")
            return SimpleNamespace(status_code=500, text="server error")

        def delete(self, url, **kwargs):
            deletes.append(url)
            return SimpleNamespace(status_code=200)

    monkeypatch.setattr(db_mod, "document_names", lambda d: {"doc1.pdf": str(f1), "doc2.dxf": str(f2)})
    monkeypatch.setattr(db_mod.floor_mod, "floor_files", lambda *a, **k: {})
    monkeypatch.setattr("httpx.Client", FakeHttp)
    with pytest.raises(db_mod.CarbonReleaseError, match="HTTP 500"):
        be.attach_documents("item_1", draft)  # type: ignore[arg-type]

    assert len(posts) == 2
    assert deletes == [posts[0]]
    assert any("documents:" in w and "HTTP 500" in w for w in be.warnings)
