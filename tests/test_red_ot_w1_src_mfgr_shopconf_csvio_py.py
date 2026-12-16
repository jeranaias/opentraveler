"""Regression tests for OT-W1-SHOPCONF-CSVIO-PY (REM-OT-1533).

Validates that ``mfgr.shopconf.csvio.import_csv`` validates ``sheet`` and ``mode``
before touching ``_rows``, wraps CSV/validation errors into ``line N: ...`` problems,
and preserves normal merge/replace imports.
"""

from __future__ import annotations

import csv

import pytest
from pydantic import ValidationError

from mfgr.shopconf import csvio
from mfgr.shopconf.store import seed_shop


def test_import_csv_validates_sheet_before_calling_rows(monkeypatch):
    called = False

    def boom(_src):
        nonlocal called
        called = True
        raise AssertionError("_rows should not run for an unknown sheet")

    monkeypatch.setattr(csvio, "_rows", boom)
    rows, probs = csvio.import_csv(seed_shop(), "unknown_sheet", "id,name\n1,\x00\n")
    assert rows == []
    assert called is False
    assert len(probs) == 1 and "work_centers" in probs[0]


def test_import_csv_validates_mode_before_calling_rows(monkeypatch):
    called = False

    def boom(_src):
        nonlocal called
        called = True
        raise AssertionError("_rows should not run for an invalid mode")

    monkeypatch.setattr(csvio, "_rows", boom)
    rows, probs = csvio.import_csv(seed_shop(), "materials", "code,name\nAL,\x00\n", mode="upsert")
    assert rows == []
    assert called is False
    assert probs == ["mode is merge or replace, not 'upsert'"]


@pytest.mark.parametrize("exc_factory", [
    lambda: csv.Error("bad csv quoting"),
    lambda: ValueError("malformed input"),
    lambda: ValidationError.from_exception_data("ShopTool", []),
])
def test_import_csv_catches_rows_exceptions_as_line_problems(monkeypatch, exc_factory):
    monkeypatch.setattr(csvio, "_rows", lambda _src: (_ for _ in ()).throw(exc_factory()))
    rows, probs = csvio.import_csv(seed_shop(), "tools", "id,name,kind\nT1,Tool,spot\n")
    assert rows == []
    assert len(probs) == 1 and probs[0].startswith("line 1:")


def test_import_csv_handles_field_limit_nul_bytes_and_jagged_rows_without_raising():
    shop = seed_shop()
    rows_nul, probs_nul = csvio.import_csv(
        shop, "materials", "code,name,density_g_cm3,machinability\nX,Y,\x00,1\n", mode="replace",
    )
    assert rows_nul == []
    assert probs_nul and probs_nul[0].startswith("line ")

    rows_jag, probs_jag = csvio.import_csv(shop, "materials", "code,name\nX,Y,EXTRA_COL\n")
    assert rows_jag == []
    assert probs_jag and probs_jag[0].startswith("line ")

    old_limit = csv.field_size_limit()
    try:
        csv.field_size_limit(10)
        rows_big, probs_big = csvio.import_csv(
            shop, "tools", "id,name,kind\nT1,VeryLongToolNameExceedingLimit,spot\n",
        )
    finally:
        csv.field_size_limit(old_limit)
    assert rows_big == []
    assert probs_big and probs_big[0].startswith("line 1:")


def test_import_csv_rejects_non_finite_tool_diameter_and_keeps_valid_merge():
    shop = seed_shop()
    rows_nan, probs_nan = csvio.import_csv(shop, "tools", "id,name,kind,diameter_mm\nT-NAN,Bad,drill,NaN\n")
    assert probs_nan and "line 2:" in probs_nan[0]

    rows_ok, probs_ok = csvio.import_csv(
        shop, "tools", "id,name,kind,diameter_mm,carbon_item\nT-DR6.8,Drill 6.8,drill,6.8,CB-68\n", mode="merge",
    )
    assert probs_ok == []
    assert any(t.id == "T-DR6.8" and t.carbon_item == "CB-68" for t in rows_ok)
