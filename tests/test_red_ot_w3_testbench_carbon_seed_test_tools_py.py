"""Regression tests for testbench/carbon/seed_test_tools.py (REM-OT-2424..2429)."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from testbench.carbon import seed_test_tools as st  # noqa: E402


class _FakeToolBackend:
    def __init__(self, *, returning=None, existing=None, has_tool=False, fail_ids=()):
        self.company_id = "co_1"
        self.user_id = "u_admin"
        self.test_instance = True
        self.returning = returning
        self.existing = existing
        self.has_tool = has_tool
        self.fail_ids = set(fail_ids)
        self.sqls: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    @contextlib.contextmanager
    def tx(self):
        yield

    def _q(self, sql: str, params=()):
        self.sqls.append(sql)
        if 'INSERT INTO "tool"' in sql:
            self.has_tool = True
        return []

    def _one(self, sql: str, params=()):
        self.sqls.append(sql)
        if params and params[0] in self.fail_ids:
            raise RuntimeError(f"db failure on {params[0]}")
        if 'SELECT "id", "name"' in sql:
            return self.existing
        if 'INSERT INTO "item"' in sql:
            assert "ON CONFLICT" in sql
            return self.returning
        if 'FROM "tool"' in sql:
            return {"ok": 1} if self.has_tool else None
        return None


def test_on_conflict_and_drift_and_returning_guards():
    """REM-OT-2424, 2427, 2428: ON CONFLICT used, drifted tool attributes flagged, bad RETURNING raises."""
    src = Path(st.__file__).read_text(encoding="utf-8")
    assert "sys.path.insert(0" not in src and "from cleanup_test_records import _backend" not in src

    b_empty = _FakeToolBackend(returning=None)
    with pytest.raises(RuntimeError, match="yielded no id"):
        st.ensure(b_empty, "TOOL-1", "1/2 Endmill", create=True)

    b_drift = _FakeToolBackend(
        existing={"id": "it_t1", "name": "Wrong Name", "unitOfMeasureCode": "EA", "active": True},
        has_tool=True,
    )
    item_id, status = st.ensure(b_drift, "TOOL-1", "1/2 Endmill", create=True)
    assert item_id == "it_t1" and status == "drifted"


def test_non_test_instance_refused_and_loop_continues_on_error(monkeypatch, capsys):
    """REM-OT-2425 & 2426: refuses non-test DSN/instance; reports all tools when one fails."""
    b_non_test = _FakeToolBackend()
    b_non_test.test_instance = False
    with pytest.raises(SystemExit, match="test_instance"):
        st.assert_test_instance(b_non_test, "postgresql://u:p@127.0.0.1:5432/db")
    monkeypatch.delenv("CARBON_ENV", raising=False)
    monkeypatch.delenv("MFGR_CARBON_TEST_INSTANCE", raising=False)
    b_non_test.test_instance = True
    with pytest.raises(SystemExit, match="non-loopback"):
        st.assert_test_instance(b_non_test, "postgresql://u:p@prod.erp.example.com:5432/db")

    tools = [SimpleNamespace(id="T1", name="Tool 1"), SimpleNamespace(id="T2", name="Tool 2")]
    b = _FakeToolBackend(returning={"id": "it_ok"}, fail_ids={"T1"})
    monkeypatch.setattr("testbench.carbon.cleanup_test_records.backend", lambda: b)
    monkeypatch.setattr("testbench.carbon.release_hero.dsn", lambda: "postgresql://postgres@127.0.0.1:54329/postgres")
    monkeypatch.setattr("mfgr.shopconf.store.demo_tools", lambda: tools)
    rc = st.main(["--create"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "T1: error" in out and "T2: created" in out
