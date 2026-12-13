"""Reproducer tests for defects in src/mfgr/assembly/example.py.

Covers:
  REM-OT-0291  fixture_for type inconsistency between ROWS and FIXTURE
  REM-OT-OT-0288  Redundant meshes() call inside bom_rows loop
  REM-OT-0289  Redundant table_meshes() call inside table_bom_csv loop
  REM-OT-0290  write_table() omits shop.json unlike write()
"""

import csv
import inspect
import io
import json
import re
import textwrap
from pathlib import Path

import pytest

from mfgr.assembly import example


# ---------------------------------------------------------------------------
# REM-OT-0291: fixture_for is a bare string in ROWS but a list in FIXTURE
# ---------------------------------------------------------------------------

class TestFixtureForConsistency:
    """fixture_for must have the same type everywhere it appears in example.py."""

    def test_rows_fixture_for_is_list(self):
        """Every ROWS entry whose kind is 'fixture' must carry fixture_for as a list,
        matching the FIXTURE constant which already uses a list."""
        for lvl, pn, desc, qty, unit, kind, extra in example.ROWS:
            if kind == "fixture" and "fixture_for" in extra:
                val = extra["fixture_for"]
                assert isinstance(val, list), (
                    f"ROWS entry for {pn!r} has fixture_for={val!r} (type {type(val).__name__}), "
                    f"but FIXTURE constant uses a list. Normalize to list."
                )

    def test_fixture_constant_uses_list(self):
        """The FIXTURE constant must use a list for fixture_for."""
        assert isinstance(example.FIXTURE["fixture_for"], list), (
            f"FIXTURE constant has fixture_for={example.FIXTURE['fixture_for']!r}, "
            f"expected a list."
        )

    def test_rows_and_fixture_types_agree(self):
        """All fixture_for values across ROWS and FIXTURE must share the same type."""
        types = set()
        for lvl, pn, desc, qty, unit, kind, extra in example.ROWS:
            if "fixture_for" in extra:
                types.add(type(extra["fixture_for"]))
        types.add(type(example.FIXTURE["fixture_for"]))
        assert len(types) == 1, (
            f"fixture_for types are inconsistent: {types}. "
            f"ROWS and FIXTURE must agree on the container type."
        )


# ---------------------------------------------------------------------------
# REM-OT-0288: Redundant meshes() reconstruction inside bom_rows loop
# ---------------------------------------------------------------------------

class TestBomRowsMeshEfficiency:
    """bom_rows() must not call meshes() on every iteration of the ROWS loop."""

    def test_bom_rows_calls_meshes_at_most_once(self, monkeypatch):
        """Instrument meshes() to count invocations during a single bom_rows() call.
        The function should call meshes() at most once (hoisted before the loop)."""
        call_count = 0
        original = example.meshes

        def counting_meshes():
            nonlocal call_count
            call_count += 1
            return original()

        monkeypatch.setattr(example, "meshes", counting_meshes)
        example.bom_rows()
        assert call_count <= 1, (
            f"bom_rows() called meshes() {call_count} times; "
            f"it should hoist the call before the loop (at most 1 call)."
        )

    def test_bom_rows_output_unchanged(self):
        """Verify bom_rows still produces correct mesh references after hoisting."""
        rows = example.bom_rows()
        mesh_pns = {r["part_number"] for r in rows if "mesh" in r}
        expected = set(example.meshes().keys())
        # Every mesh-producing part should have a mesh reference
        assert expected.issubset(mesh_pns), (
            f"Parts with meshes missing from bom_rows output: {expected - mesh_pns}"
        )


# ---------------------------------------------------------------------------
# REM-OT-0289: Redundant table_meshes() reconstruction inside table_bom_csv loop
# ---------------------------------------------------------------------------

class TestTableBomCsvMeshEfficiency:
    """table_bom_csv() must not call table_meshes() on every iteration."""

    def test_table_bom_csv_calls_table_meshes_at_most_once(self, monkeypatch):
        """Instrument table_meshes() to count invocations during a single
        table_bom_csv() call. Should be at most 1."""
        call_count = 0
        original = example.table_meshes

        def counting_table_meshes():
            nonlocal call_count
            call_count += 1
            return original()

        monkeypatch.setattr(example, "table_meshes", counting_table_meshes)
        example.table_bom_csv()
        assert call_count <= 1, (
            f"table_bom_csv() called table_meshes() {call_count} times; "
            f"it should hoist the call before the loop (at most 1 call)."
        )

    def test_table_bom_csv_output_unchanged(self):
        """Verify table_bom_csv still produces correct mesh references."""
        csv_text = example.table_bom_csv()
        reader = csv.DictReader(io.StringIO(csv_text))
        mesh_pns = set()
        for row in reader:
            if row.get("mesh"):
                mesh_pns.add(row["part_number"])
        expected = set(example.table_meshes().keys())
        assert expected.issubset(mesh_pns), (
            f"Parts with meshes missing from table_bom_csv output: {expected - mesh_pns}"
        )


# ---------------------------------------------------------------------------
# REM-OT-0290: write_table() omits shop.json unlike write()
# ---------------------------------------------------------------------------

class TestWriteTableShopJson:
    """write_table() should produce shop.json for shape-uniformity with write(),
    or at minimum the return dict should document the intentional omission."""

    def test_write_table_returns_shop_key(self, tmp_path):
        """write_table() must include a 'shop' key in its return dict,
        matching the shape of write()'s return dict."""
        result = example.write_table(tmp_path)
        assert "shop" in result, (
            f"write_table() return dict keys are {sorted(result.keys())}; "
            f"expected 'shop' key to match write()'s shape."
        )

    def test_write_table_produces_shop_json_file(self, tmp_path):
        """write_table() must write a shop.json file to the output directory."""
        example.write_table(tmp_path)
        shop_path = tmp_path / "shop.json"
        assert shop_path.exists(), (
            f"write_table() did not produce shop.json in {tmp_path}; "
            f"write() produces it but write_table() does not."
        )

    def test_write_table_shop_json_is_valid(self, tmp_path):
        """The shop.json written by write_table must be valid JSON
        and contain a ShopConfig-compatible structure."""
        example.write_table(tmp_path)
        shop_path = tmp_path / "shop.json"
        if shop_path.exists():
            data = json.loads(shop_path.read_text(encoding="utf-8"))
            assert "name" in data, "shop.json missing 'name' field"
            assert "work_centers" in data, "shop.json missing 'work_centers' field"

    def test_write_and_write_table_return_same_keys(self, tmp_path):
        """write() and write_table() should return dicts with the same key set."""
        cart_dir = tmp_path / "cart"
        table_dir = tmp_path / "table"
        cart_result = example.write(cart_dir)
        table_result = example.write_table(table_dir)
        assert set(cart_result.keys()) == set(table_result.keys()), (
            f"write() returns keys {sorted(cart_result.keys())} but "
            f"write_table() returns {sorted(table_result.keys())}. "
            f"Shapes should be uniform."
        )
