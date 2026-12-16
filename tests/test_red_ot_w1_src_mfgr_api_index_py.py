"""Reproducer for the draft-index defects in ``src/mfgr/api/index.py``.

Two independent failures are pinned here:

* REM-OT-0089 — removing a draft never removes its ``draft_index`` row, so the
  parts list keeps showing a phantom part. ``DraftIndex`` must expose a
  ``delete(draft_id)`` that drops the row and bumps the index version.
* REM-OT-0090 — ``_dec`` only checks that a cursor decodes to a 3-element list.
  A crafted cursor whose sort value is a dict/list (or whose last id is not a
  string) is handed straight to SQLite binding and raises
  ``sqlite3.InterfaceError`` instead of a clean ``ValueError`` the route can
  turn into HTTP 400.
"""

from __future__ import annotations

import pytest

from mfgr.api.index import DraftIndex, _dec, _enc
from mfgr.api.store import Store


def _insert_row(store, draft_id, *, status="drafted", part_number="P-1", project="prog",
                updated_at="2024-01-01T00:00:00.000Z"):
    """Seed one index row directly, as a refreshed draft would have left it."""
    with store._lock:
        store._db.execute(
            "INSERT OR REPLACE INTO draft_index (id, status, part_number, project, work,"
            " gate_pending, assets, search, created_at, updated_at, version)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (draft_id, status, part_number, project, 0, 0, "{}", part_number.lower(),
             updated_at, updated_at, 1))


def _kv_version(store) -> int:
    return store._q("SELECT value FROM kv WHERE key='version'")[0]["value"]


def _listed_ids(index) -> set[str]:
    return {r["id"] for r in index.page(limit=None)["rows"]}


@pytest.fixture
def store():
    s = Store(":memory:")
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def index(store):
    return DraftIndex(store, counts=lambda d: {}, assets=lambda draft_id: {})


# ----- REM-OT-0089: a removed draft must leave no phantom index row -----

def test_draft_index_exposes_delete():
    assert hasattr(DraftIndex, "delete"), \
        "DraftIndex must expose delete(draft_id) so a removed draft leaves no phantom row"


def test_delete_removes_the_index_row(store, index):
    _insert_row(store, "draft-gone")
    _insert_row(store, "draft-kept")
    index.delete("draft-gone")
    assert _listed_ids(index) == {"draft-kept"}


def test_delete_bumps_the_index_version(store, index):
    _insert_row(store, "draft-gone")
    before = _kv_version(store)
    index.delete("draft-gone")
    assert _kv_version(store) > before


def test_delete_of_an_unknown_draft_is_a_noop(store, index):
    _insert_row(store, "draft-kept")
    index.delete("never-indexed")
    assert _listed_ids(index) == {"draft-kept"}


# ----- REM-OT-0090: a crafted cursor must fail as ValueError, not InterfaceError -----

def test_dec_accepts_a_well_formed_cursor():
    payload = ["updated", "2024-01-01T00:00:00.000Z", "draft-1"]
    assert _dec(_enc(payload)) == payload


def test_dec_accepts_a_null_sort_value():
    assert _dec(_enc(["project", None, "draft-1"])) == ["project", None, "draft-1"]


def test_dec_rejects_a_non_string_sort():
    with pytest.raises(ValueError, match="bad cursor"):
        _dec(_enc([42, "2024-01-01", "draft-1"]))


def test_dec_rejects_a_structured_sort_value():
    with pytest.raises(ValueError, match="bad cursor"):
        _dec(_enc(["updated", {"$ne": None}, "draft-1"]))


def test_dec_rejects_a_list_sort_value():
    with pytest.raises(ValueError, match="bad cursor"):
        _dec(_enc(["updated", ["a", "b"], "draft-1"]))


def test_dec_rejects_a_non_string_last_id():
    with pytest.raises(ValueError, match="bad cursor"):
        _dec(_enc(["updated", "2024-01-01", 7]))


def test_page_with_a_crafted_cursor_raises_value_error(store, index):
    _insert_row(store, "draft-1")
    crafted = _enc(["updated", {"$ne": None}, "draft-1"])
    with pytest.raises(ValueError):
        index.page(cursor=crafted, sort="updated")


def test_page_still_pages_with_a_valid_cursor(store, index):
    for i in range(3):
        _insert_row(store, f"draft-{i}", updated_at=f"2024-01-0{i + 1}T00:00:00.000Z")
    first = index.page(limit=2, sort="updated")
    assert len(first["rows"]) == 2
    second = index.page(limit=2, sort="updated", cursor=first["next_cursor"])
    assert {r["id"] for r in second["rows"]} == {"draft-0"}


def test_page_rejects_a_cursor_from_another_sort(store, index):
    crafted = _enc(["part", "P-1", "draft-1"])
    with pytest.raises(ValueError, match="cursor is for another sort"):
        index.page(cursor=crafted, sort="updated")
