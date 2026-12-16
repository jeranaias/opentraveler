"""Regression tests for testbench/carbon/cleanup_test_records.py (REM-OT-2384..2391)."""

from __future__ import annotations

import contextlib
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _mod():
    spec = importlib.util.spec_from_file_location(
        "cleanup_test_records",
        ROOT / "testbench" / "carbon" / "cleanup_test_records.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeBackend:
    def __init__(self, *, storage_url="http://127.0.0.1:54321/storage/v1", service_key="svc-secret"):
        self.company_id = "co_1"
        self.storage_url = storage_url
        self.service_key = service_key
        self.queries: list[tuple[str, tuple]] = []
        self.items_rows = []
        self.part_count = 0
        self.storage_count: int | Exception = 0
        self.storage_names: list[dict] = []
        self.blockers_sequence: list[list[dict]] = []

    def _bucket(self):
        return "parts"

    @contextlib.contextmanager
    def tx(self):
        yield

    def _q(self, sql: str, params=()):
        self.queries.append((sql, tuple(params)))
        if "storage.objects" in sql:
            if isinstance(self.storage_count, Exception):
                raise self.storage_count
            return self.storage_names
        if "methodOperation" in sql:
            if self.blockers_sequence:
                return self.blockers_sequence.pop(0)
            return []
        if 'FROM "item"' in sql and "SELECT" in sql:
            return list(self.items_rows)
        return []

    def _one(self, sql: str, params=()):
        self.queries.append((sql, tuple(params)))
        if "storage.objects" in sql:
            if isinstance(self.storage_count, Exception):
                raise self.storage_count
            return {"n": self.storage_count}
        if 'FROM "part"' in sql:
            return {"n": self.part_count}
        return {"n": 0}


def test_plan_counts_initialized_and_independent_lists():
    """REM-OT-2390 & REM-OT-2384: part_rows always present; returned lists are independent."""
    mod = _mod()
    b = _FakeBackend()
    b.items_rows = [{"id": "mat_1", "readableId": "TB-MAT", "type": "Material"}]
    p = mod.plan(b, shared=False)
    assert p["counts"]["part_rows"] == 0
    assert not any('FROM "part"' in sql for sql, _ in b.queries)
    p["work_centers"].append({"id": "wc_x"})
    assert p["processes"] == [] and p["suppliers"] == []


def test_delete_revalidates_blockers_inside_tx_and_deletes_supplier_processes():
    """REM-OT-2387 & REM-OT-2391: blockers re-checked in tx; supplierProcess deleted explicitly."""
    mod = _mod()
    b = _FakeBackend()
    p = {
        "company_id": "co_1",
        "item_prefix": "TB-",
        "items": [],
        "counts": {"part_rows": 0, "files": 0},
        "work_centers": [{"id": "wc_1", "name": "Saw", "tag": "T-SAW"}],
        "processes": [{"id": "pr_1", "name": "Sawing", "tag": "T-P-SAW"}],
        "suppliers": [{"id": "sup_1", "name": "TB Anodizer"}],
        "blockers": [],
    }
    b.blockers_sequence = [[{"readableId": "RACE-PART"}]]
    with pytest.raises(RuntimeError, match="RACE-PART"):
        mod.delete(b, p)
    assert not any("DELETE FROM" in sql for sql, _ in b.queries)

    b.blockers_sequence = [[]]
    b.queries.clear()
    res = mod.delete(b, p)
    assert res["suppliers"] == 1
    delete_sqls = [sql for sql, _ in b.queries if sql.startswith("DELETE")]
    sp_idx = next(i for i, s in enumerate(delete_sqls) if '"supplierProcess"' in s)
    sup_idx = next(i for i, s in enumerate(delete_sqls) if '"supplier"' in s and '"supplierProcess"' not in s)
    assert sp_idx < sup_idx


def test_delete_refuses_to_orphan_blobs_when_storage_creds_missing():
    """REM-OT-2385: missing storage creds refuse DB deletion when blobs exist or count is unknown."""
    mod = _mod()
    b = _FakeBackend(storage_url=None, service_key=None)
    p = {
        "company_id": "co_1",
        "item_prefix": "TB-",
        "items": [{"id": "it_1", "readableId": "TB-1", "type": "Part"}],
        "counts": {"part_rows": 1, "files": 2},
        "work_centers": [],
        "processes": [],
        "suppliers": [],
        "blockers": [],
    }
    with pytest.raises(RuntimeError, match="storage credentials unavailable"):
        mod.delete(b, p)
    assert not any("DELETE FROM" in sql for sql, _ in b.queries)


def test_delete_files_handles_unreadable_storage_and_post_commit_orphans(monkeypatch):
    """REM-OT-2388 & REM-OT-2386: storage query errors do not crash _delete_files; post-commit failure records orphans."""
    mod = _mod()
    b = _FakeBackend()
    b.storage_count = PermissionError("permission denied for schema storage")
    assert mod._delete_files(b, ["it_1"]) == 0

    b2 = _FakeBackend()
    b2.storage_names = [{"name": "co_1/parts/it_1/drawing.pdf"}]
    p = {
        "company_id": "co_1",
        "item_prefix": "TB-",
        "items": [{"id": "it_1", "readableId": "TB-1", "type": "Part"}],
        "counts": {"part_rows": 1, "files": 1},
        "work_centers": [],
        "processes": [],
        "suppliers": [],
        "blockers": [],
    }
    monkeypatch.setattr(mod, "_delete_storage_objects", lambda _b, names: (0, list(names), ["HTTP 502"]))
    res = mod.delete(b2, p)
    assert any('DELETE FROM "item"' in sql for sql, _ in b2.queries)
    assert res["orphaned_files"] == ["co_1/parts/it_1/drawing.pdf"]
    assert res["notes"]


def test_storage_url_must_be_loopback_and_match_dsn_host(monkeypatch):
    """REM-OT-2389: plaintext HTTP service_key blocked off-loopback and URL drift rejected."""
    mod = _mod()
    with pytest.raises(RuntimeError, match="non-loopback"):
        mod._derive_storage_url("postgresql://user:pass@prod-db.internal:5432/postgres")
    monkeypatch.setenv("CARBON_STORAGE_URL", "http://other.local:54321/storage/v1")
    with pytest.raises(RuntimeError, match="drifts"):
        mod._derive_storage_url("postgresql://user:pass@127.0.0.1:54329/postgres")
    monkeypatch.delenv("CARBON_STORAGE_URL")
    assert mod._derive_storage_url("postgresql://user:pass@localhost:54329/postgres") == "http://localhost:54321/storage/v1"
