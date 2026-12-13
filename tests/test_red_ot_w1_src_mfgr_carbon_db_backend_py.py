"""Regression tests for src/mfgr/carbon/db_backend.py (REM-OT-0512, REM-OT-0513, REM-OT-0519)."""

from __future__ import annotations

import logging
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mfgr.carbon.db_backend import CarbonReleaseError, DbBackend  # noqa: E402
from mfgr.carbon.mapping import CarbonMapping  # noqa: E402
from testbench.carbon_mock.fixtures import draft  # noqa: E402


class _FakeDbBackend(DbBackend):
    """In-memory stub of DbBackend bypassing network/Postgres connections."""

    def __init__(self, *, company_id: str = "co-1", storage_url: str = "http://127.0.0.1:54321/storage/v1",
                 service_key: str = "svc-key"):
        self.test_instance = True
        self.conn = SimpleNamespace(close=lambda: None, run=lambda *a, **kw: [], columns=[])
        self._depth = 0
        self.company_id = company_id
        self.user_id = "user-1"
        self.mapping = CarbonMapping()
        self._location_id = "loc-1"
        self.storage_url = storage_url
        self.service_key = service_key
        self._shop_kinds = {}
        self._shop = None
        self._draft = None
        self.warnings = []
        self.calls = 0
        self.queries: list[tuple[str, tuple]] = []
        self.ops_rows: list[dict] = [{"id": "op-10", "order": 10.0}]
        self.tool_rows: dict[str, list[dict]] = {"op-10": []}

    @contextmanager
    def tx(self):
        yield

    def _q(self, sql: str, params: tuple = ()) -> list[dict]:
        self.queries.append((sql, params))
        if 'FROM "methodOperation"' in sql:
            return list(self.ops_rows)
        if 'FROM "methodOperationTool"' in sql:
            op_id = params[0]
            return list(self.tool_rows.get(op_id, []))
        if 'DELETE FROM "methodOperationTool"' in sql:
            row_id = params[0]
            for op_id, rows in self.tool_rows.items():
                self.tool_rows[op_id] = [r for r in rows if r["id"] != row_id]
            return []
        if 'INSERT INTO "methodOperationTool"' in sql:
            op_id, tid = params[0], params[1]
            self.tool_rows.setdefault(op_id, []).append({"id": f"mot-{len(self.tool_rows.get(op_id, [])) + 1}", "toolId": tid})
            return []
        return []


def test_attach_documents_handles_unknown_and_dotless_extensions(tmp_path, monkeypatch, caplog):
    """REM-OT-0512: unknown or dotless document names fall back to application/octet-stream and log a warning."""
    be = _FakeDbBackend()
    be._stored_documents = lambda _item_id: {}
    txt = tmp_path / "notes.txt"
    txt.write_text("inspect edges", encoding="utf-8")
    dotless = tmp_path / "README"
    dotless.write_text("readme", encoding="utf-8")
    pdf = tmp_path / "dwg.PDF"
    pdf.write_bytes(b"%PDF-1.7")

    monkeypatch.setattr("mfgr.carbon.db_backend.document_names",
                        lambda _d: {"notes.txt": str(txt), "README": str(dotless), "dwg.PDF": str(pdf)})
    monkeypatch.setattr("mfgr.carbon.db_backend.floor_mod.floor_files", lambda *_a, **_kw: {})

    posted: list[tuple[str, str]] = []

    class _FakeHttp:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def post(self, url, content=None, headers=None):
            posted.append((url, headers["Content-Type"]))
            return SimpleNamespace(status_code=200, text="ok")

    import httpx
    monkeypatch.setattr(httpx, "Client", _FakeHttp)

    with caplog.at_level(logging.WARNING, logger="mfgr.carbon.db_backend"):
        out = be.attach_documents("item-123", draft())

    assert out == {"notes.txt": len(b"inspect edges"), "README": len(b"readme"), "dwg.PDF": len(b"%PDF-1.7")}
    assert posted == [
        ("http://127.0.0.1:54321/storage/v1/object/co-1/co-1/parts/item-123/notes.txt", "application/octet-stream"),
        ("http://127.0.0.1:54321/storage/v1/object/co-1/co-1/parts/item-123/README", "application/octet-stream"),
        ("http://127.0.0.1:54321/storage/v1/object/co-1/co-1/parts/item-123/dwg.PDF", "application/pdf"),
    ]
    assert "unknown extension" in caplog.text


@pytest.mark.parametrize("bad_id", ["../other", "a/b", "id?x=1", "", "id with space"])
def test_attach_documents_and_prefix_reject_invalid_item_id(bad_id, tmp_path):
    """REM-OT-0513: item_id is strictly validated before path construction."""
    be = _FakeDbBackend()
    with pytest.raises(CarbonReleaseError, match="item_id"):
        be._item_prefix(bad_id)
    with pytest.raises(CarbonReleaseError, match="item_id"):
        be.attach_documents(bad_id, draft())


@pytest.mark.parametrize("bad_name", ["../escape.pdf", "sub/file.pdf", "sub\\file.pdf", "..", "."])
def test_attach_documents_rejects_path_traversal_document_names(bad_name, tmp_path, monkeypatch):
    """REM-OT-0513: document filenames containing path separators or '..' are rejected."""
    be = _FakeDbBackend()
    p = tmp_path / "dummy.pdf"
    p.write_bytes(b"%PDF")
    monkeypatch.setattr("mfgr.carbon.db_backend.document_names", lambda _d: {bad_name: str(p)})
    monkeypatch.setattr("mfgr.carbon.db_backend.floor_mod.floor_files", lambda *_a, **_kw: {})

    with pytest.raises(CarbonReleaseError, match="document name"):
        be.attach_documents("item-123", draft())


def test_attach_documents_quotes_url_segments(tmp_path, monkeypatch):
    """REM-OT-0513: special characters in filename are URL-encoded per path segment."""
    be = _FakeDbBackend()
    be._stored_documents = lambda _item_id: {}
    p = tmp_path / "my part.pdf"
    p.write_bytes(b"%PDF")
    monkeypatch.setattr("mfgr.carbon.db_backend.document_names", lambda _d: {"my part.pdf": str(p)})
    monkeypatch.setattr("mfgr.carbon.db_backend.floor_mod.floor_files", lambda *_a, **_kw: {})

    urls: list[str] = []

    class _FakeHttp:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def post(self, url, content=None, headers=None):
            urls.append(url)
            return SimpleNamespace(status_code=200, text="ok")

    import httpx
    monkeypatch.setattr(httpx, "Client", _FakeHttp)

    be.attach_documents("item_OK-1", draft())
    assert urls == ["http://127.0.0.1:54321/storage/v1/object/co-1/co-1/parts/item_OK-1/my%20part.pdf"]


def test_replace_op_tools_normalizes_string_seq_keys():
    """REM-OT-0519: string-keyed seq dicts (e.g. {'10': ['FX-1']}) normalize before lookup."""
    be = _FakeDbBackend()
    be.replace_op_tools("mm-1", {"10": ["FX-1", "FX-2"]})  # type: ignore[arg-type]
    assert [r["toolId"] for r in be.tool_rows["op-10"]] == ["FX-1", "FX-2"]

    with pytest.raises(CarbonReleaseError, match="duplicate operation seq"):
        be.replace_op_tools("mm-1", {10: ["FX-1"], "10": ["FX-2"]})  # type: ignore[arg-type]
