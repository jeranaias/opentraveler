"""Regression tests for src/mfgr/carbon/db_backend.py Part 3."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon import db_backend as db_mod  # noqa: E402
from mfgr.carbon.mapping import CarbonMapping  # noqa: E402


def test_read_back_queries_stored_documents_inside_read_transaction_with_savepoint():
    """REM-OT-0523: _stored_documents executes inside read_back's tx() and isolates permission errors via SAVEPOINT."""
    be = db_mod.DbBackend.__new__(db_mod.DbBackend)
    tx_log: list[str] = []

    class FakeConn:
        columns: list = []

        def run(self, sql: str, **params):
            tx_log.append(sql)
            if "storage.objects" in sql:
                raise RuntimeError("permission denied for schema storage")
            return []

    be.conn = FakeConn()
    be._depth = 0
    be.company_id = "co_1"
    be.user_id = "usr_1"
    be.mapping = CarbonMapping()
    be._location_id = None
    be.storage_url = None
    be.service_key = None
    be._shop = None
    be._draft = None
    be._gauge_types = None
    be._tool_cache = {}
    be.calls = 0
    be.warnings = []

    observed_depth: list[int] = []
    orig_stored = be._stored_documents

    def spy_stored(item_id: str):
        observed_depth.append(be._depth)
        return orig_stored(item_id)

    be._stored_documents = spy_stored  # type: ignore[method-assign]
    be._item = lambda item_id: {  # type: ignore[method-assign]
        "id": item_id,
        "readableId": "P1",
        "revision": "A",
        "type": "Part",
        "name": "Part 1",
        "description": "Desc",
    }
    be._method_rows = lambda item_id: []  # type: ignore[method-assign]
    be._plan_group = lambda item, lock=False: []  # type: ignore[method-assign]

    out = be.read_back("item_1")
    assert observed_depth == [1]
    assert out["documents"] is None
    assert "BEGIN" in tx_log and "COMMIT" in tx_log
    assert any("SAVEPOINT mfgr_stored_docs" in q for q in tx_log)
    assert any("ROLLBACK TO SAVEPOINT mfgr_stored_docs" in q for q in tx_log)
