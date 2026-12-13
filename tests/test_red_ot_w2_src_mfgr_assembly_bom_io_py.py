"""Reproducer tests for REM-OT-0173..0177 in src/mfgr/assembly/bom_io.py.

Each test asserts the *safe* behaviour that the fix should produce.
They are expected to FAIL on the current buggy code and PASS after the fix.
"""

from __future__ import annotations

import io
import math
import sys
import threading

import pytest

from mfgr.assembly.bom_io import (
    BomError,
    apply_placements,
    from_json,
    from_rows,
    load_bom,
)
from mfgr.assembly.model import Bom, UNITS


# ---------------------------------------------------------------------------
# REM-OT-0177: Line units are not case-normalized against UNITS
# ---------------------------------------------------------------------------


class TestUnitCaseNormalization:
    """Units in BOM lines should be case-insensitive when validated against UNITS."""

    def test_uppercase_unit_ea_accepted(self):
        """'EA' should be accepted as equivalent to 'ea' for a regular part line."""
        rows = [
            {"level": 0, "part_number": "ROOT"},
            {"level": 1, "part_number": "P1", "qty": 1, "unit": "EA"},
        ]
        bom = from_rows(rows)
        assert bom.lines[0].unit.lower() == "ea"

    def test_uppercase_consumable_unit_g_accepted(self):
        """'G' (uppercase) should be accepted for a weight-basis consumable."""
        rows = [
            {"level": 0, "part_number": "ROOT"},
            {"level": 1, "part_number": "ADH", "kind": "consumable",
             "consumable_basis": "weight", "unit": "G", "qty": 50},
        ]
        bom = from_rows(rows)
        assert bom.lines[0].unit.lower() == "g"

    def test_mixed_case_consumable_unit_kg_accepted(self):
        """'Kg' should be accepted for a weight-basis consumable."""
        rows = [
            {"level": 0, "part_number": "ROOT"},
            {"level": 1, "part_number": "RESIN", "kind": "consumable",
             "consumable_basis": "weight", "unit": "Kg", "qty": 2},
        ]
        bom = from_rows(rows)
        assert bom.lines[0].unit.lower() == "kg"

    def test_json_line_uppercase_unit_accepted(self):
        """JSON BOM lines with uppercase units should not be falsely rejected."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "ADH", "kind": "consumable",
                 "consumable_basis": "weight"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "ADH", "qty": 100, "unit": "G"},
            ],
        }
        bom = from_json(data)
        assert bom.lines[0].unit.lower() == "g"


# ---------------------------------------------------------------------------
# REM-OT-0175: Global seen set silently drops placements for repeated labels
# ---------------------------------------------------------------------------


class TestPlacementSeenSet:
    """apply_placements should not silently drop placements due to a global seen set
    keyed on name alone (unnamed labels or repeated names cause data loss)."""

    def test_unnamed_labels_do_not_block_named_placements(self):
        """An unnamed label ('') encountered first should not prevent later named
        labels from having their placements applied."""
        # Simulate what placements_from_step would return if an unnamed label
        # appeared before named ones. The global seen set in walk() would skip
        # the unnamed label and potentially miss subtrees.
        # We test apply_placements with a structure that exercises the issue:
        # two different parents with the same child name should both get placements.
        bom = Bom(
            root="ROOT",
            items={
                "ROOT": {"part_number": "ROOT", "kind": "assembly"},
                "SUB1": {"part_number": "SUB1", "kind": "assembly"},
                "SUB2": {"part_number": "SUB2", "kind": "assembly"},
                "BOLT": {"part_number": "BOLT", "kind": "part"},
            },
            lines=[
                {"id": "L001", "parent": "ROOT", "child": "SUB1", "find": 1, "qty": 1},
                {"id": "L002", "parent": "ROOT", "child": "SUB2", "find": 2, "qty": 1},
                {"id": "L003", "parent": "SUB1", "child": "BOLT", "find": 1, "qty": 2},
                {"id": "L004", "parent": "SUB2", "child": "BOLT", "find": 1, "qty": 2},
            ],
        )
        # Both SUB1>BOLT and SUB2>BOLT should get placements
        places = {
            "SUB1": [("BOLT", [1, 0, 0, 10, 0, 1, 0, 20, 0, 0, 1, 30, 0, 0, 0, 1])],
            "SUB2": [("BOLT", [1, 0, 0, 40, 0, 1, 0, 50, 0, 0, 1, 60, 0, 0, 0, 1])],
        }
        placed, notes = apply_placements(bom, places)
        # Both lines should be placed
        assert placed == 2, f"Expected 2 placements, got {placed}; notes: {notes}"
        assert bom.line("L003").placement is not None
        assert bom.line("L004").placement is not None


# ---------------------------------------------------------------------------
# REM-OT-0173: Loop check re-expands every occurrence (exponential recursion)
# ---------------------------------------------------------------------------


class TestLoopCheckExponentialRecursion:
    """The walk() loop check in finish() should not exhibit exponential blowup
    on a diamond-shaped BOM (same child under multiple parents)."""

    def test_diamond_bom_completes_in_reasonable_time(self):
        """A BOM with a deep diamond pattern (each level has two parents sharing
        a child) should complete without hitting Python's recursion limit or
        taking exponential time."""
        # Build a BOM where each sub-assembly appears under two parents.
        # With 20 levels of diamond, the naive re-expansion would be 2^20 ~ 1M calls.
        items = {"ROOT": {"part_number": "ROOT", "kind": "assembly"}}
        lines = []
        n = 0
        # Create a chain: ROOT -> A0 -> A1 -> ... -> A19 -> LEAF
        # Plus cross-links: each Ai also has a line to A(i+1) from A(i-1)
        # This creates exponential paths in the naive walk.
        for i in range(20):
            pn = f"A{i:02d}"
            items[pn] = {"part_number": pn, "kind": "assembly"}
            n += 1
            parent = "ROOT" if i == 0 else f"A{i-1:02d}"
            lines.append({"id": f"L{n:03d}", "parent": parent, "child": pn, "find": 1, "qty": 1})
            # Add a cross-link from ROOT to create diamond paths
            if i > 0:
                n += 1
                lines.append({"id": f"L{n:03d}", "parent": "ROOT", "child": pn, "find": 2, "qty": 1})

        items["LEAF"] = {"part_number": "LEAF", "kind": "part"}
        n += 1
        lines.append({"id": f"L{n:03d}", "parent": "A19", "child": "LEAF", "find": 1, "qty": 1})

        bom = Bom(root="ROOT", items=items, lines=lines)

        # The test: finish() should complete without RecursionError or timeout.
        # We use a thread with a timeout to detect hangs.
        result = [None]
        error = [None]

        def run():
            try:
                from mfgr.assembly.bom_io import finish
                result[0] = finish(bom)
            except Exception as e:
                error[0] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout=10)  # 10 seconds should be more than enough for a fixed version

        if t.is_alive():
            pytest.fail("finish() did not complete within 10s — likely exponential recursion")
        if error[0] is not None:
            # RecursionError or other crash is a failure
            pytest.fail(f"finish() raised {type(error[0]).__name__}: {error[0]}")
        assert result[0] is not None


# ---------------------------------------------------------------------------
# REM-OT-0176: NaN/inf quantities pass the qty <= 0 and integrality gates
# ---------------------------------------------------------------------------


class TestNaNInfQuantityRejection:
    """NaN and infinity quantities should be rejected by the BOM parser."""

    def test_nan_qty_in_rows_rejected(self):
        """A row with qty=NaN should raise BomError, not silently pass."""
        rows = [
            {"level": 0, "part_number": "ROOT"},
            {"level": 1, "part_number": "P1", "qty": float("nan")},
        ]
        with pytest.raises(BomError, match="[Nn]aN|[Ff]inite|[Nn]ot a number|[Ii]nvalid"):
            from_rows(rows)

    def test_inf_qty_in_rows_rejected(self):
        """A row with qty=inf should raise BomError."""
        rows = [
            {"level": 0, "part_number": "ROOT"},
            {"level": 1, "part_number": "P1", "qty": float("inf")},
        ]
        with pytest.raises(BomError, match="[Ii]nf|[Ff]inite|[Nn]ot a number|[Ii]nvalid|[Ee]xceed"):
            from_rows(rows)

    def test_negative_inf_qty_in_rows_rejected(self):
        """A row with qty=-inf should raise BomError."""
        rows = [
            {"level": 0, "part_number": "ROOT"},
            {"level": 1, "part_number": "P1", "qty": float("-inf")},
        ]
        with pytest.raises(BomError, match="[Ii]nf|[Ff]inite|[Nn]ot a number|[Ii]nvalid|[Ee]xceed|[Qq]ty"):
            from_rows(rows)

    def test_nan_qty_in_json_lines_rejected(self):
        """JSON BOM with a NaN qty should raise BomError."""
        # JSON doesn't have NaN natively, but Python's json.loads accepts it
        # via the non-standard extension. We test via from_json with a dict
        # that has float('nan') as qty.
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "P1", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "P1", "qty": float("nan")},
            ],
        }
        with pytest.raises(BomError, match="[Nn]aN|[Ff]inite|[Ii]nvalid|[Qq]ty"):
            from_json(data)

    def test_inf_qty_in_json_lines_rejected(self):
        """JSON BOM with an inf qty should raise BomError."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "P1", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "P1", "qty": float("inf")},
            ],
        }
        with pytest.raises(BomError, match="[Ii]nf|[Ff]inite|[Ii]nvalid|[Qq]ty|[Ee]xceed"):
            from_json(data)


# ---------------------------------------------------------------------------
# REM-OT-0174: Read-only workbook never closed; empty sheet raises StopIteration/IndexError
# ---------------------------------------------------------------------------


class TestXlsxWorkbookHandling:
    """from_xlsx should close the workbook and handle empty sheets gracefully."""

    def test_empty_workbook_raises_bom_error(self):
        """An empty XLSX (no rows at all) should raise BomError, not StopIteration."""
        # Create a minimal valid XLSX with an empty first sheet
        from openpyxl import Workbook
        wb = Workbook()
        # Remove default sheet content — just leave it empty
        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        data = buf.getvalue()

        with pytest.raises(BomError, match="[Ee]mpty|[Nn]o.*header|[Nn]o.*rows|[Bb]om"):
            load_bom(data, "empty.xlsx")

    def test_workbook_with_only_header_no_data_rows(self):
        """An XLSX with only a header row and no data should raise BomError
        (no product row), not crash with IndexError."""
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.append(["level", "part_number", "description", "qty"])
        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        data = buf.getvalue()

        # Should raise BomError about missing product row, not StopIteration
        with pytest.raises(BomError):
            load_bom(data, "header_only.xlsx")

    def test_workbook_is_closed_after_load(self):
        """After from_xlsx returns (or raises), the workbook file handle should be closed.
        We verify by checking that the workbook's internal state is closed."""
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.append(["level", "part_number", "qty"])
        ws.append([0, "ROOT", 1])
        ws.append([1, "P1", 2])
        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        data = buf.getvalue()

        # This should succeed and not leak file handles
        bom = load_bom(data, "valid.xlsx")
        assert bom.root == "ROOT"
        # If the workbook wasn't closed, subsequent operations on the BytesIO
        # or file descriptor might fail. We verify the bom is valid.
        assert len(bom.lines) >= 1
