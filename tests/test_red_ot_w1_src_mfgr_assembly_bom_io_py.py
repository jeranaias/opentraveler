"""Reproducer tests for bom_io.py defects REM-OT-0170, REM-OT-0171, REM-OT-0172.

Each test asserts the *expected safe* behaviour so that it FAILS on the
current buggy code and PASSES once the fix is applied.
"""

import pytest

from mfgr.assembly.bom_io import BomError, from_json


# ---------------------------------------------------------------------------
# REM-OT-0170: _placement raises IndexError/ValueError on malformed input
# ---------------------------------------------------------------------------

class TestPlacementMalformedInput:
    """Malformed placement values must raise BomError, never raw IndexError/ValueError."""

    def test_empty_placement_list_raises_bom_error(self):
        """An empty list for placement should raise BomError, not IndexError."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "CHILD", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "CHILD", "placement": []},
            ],
        }
        with pytest.raises(BomError, match="placement"):
            from_json(data)

    def test_non_numeric_placement_string_raises_bom_error(self):
        """A placement string with non-numeric tokens should raise BomError, not ValueError."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "CHILD", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "CHILD", "placement": "abc def ghi jkl mno pqr stu vwx 1.0"},
            ],
        }
        with pytest.raises(BomError, match="placement"):
            from_json(data)

    def test_placement_wrong_length_raises_bom_error(self):
        """A placement with wrong number of values should raise BomError (existing check)."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "CHILD", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "CHILD", "placement": [1, 2, 3]},
            ],
        }
        with pytest.raises(BomError, match="placement"):
            from_json(data)

    def test_placement_nested_list_with_non_numeric_raises_bom_error(self):
        """A nested-list placement containing non-numeric values should raise BomError."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "CHILD", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "CHILD", "placement": [[1, 2, "x", 4], [5, 6, 7, 8], [9, 10, 11, 12], [13, 14, 15, 16]]},
            ],
        }
        with pytest.raises(BomError, match="placement"):
            from_json(data)


# ---------------------------------------------------------------------------
# REM-OT-0171: lines rows read raw keys, ignoring _norm_row aliases
# ---------------------------------------------------------------------------

class TestLinesAliasResolution:
    """The lines loop in from_json must resolve aliased column names via _norm_row."""

    def test_lines_qty_alias_quantity_is_respected(self):
        """A line with 'quantity' (alias for qty) should be parsed, not silently defaulted to 1."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "CHILD", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "CHILD", "quantity": 5},
            ],
        }
        bom = from_json(data)
        assert bom.lines[0].qty == 5.0, (
            "Expected qty=5 from aliased 'quantity' column, got default 1"
        )

    def test_lines_find_alias_findnumber_is_respected(self):
        """A line with 'findnumber' (alias for find) should be parsed, not auto-incremented."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "CHILD", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "CHILD", "findnumber": 7},
            ],
        }
        bom = from_json(data)
        assert bom.lines[0].find == 7, (
            "Expected find=7 from aliased 'findnumber' column, got auto-increment"
        )

    def test_lines_unit_alias_uom_is_respected(self):
        """A line with 'uom' (alias for unit) should be parsed, not silently defaulted to 'ea'."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "ADHESIVE", "kind": "consumable", "consumable_basis": "weight"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "ADHESIVE", "uom": "g", "qty": 100},
            ],
        }
        bom = from_json(data)
        assert bom.lines[0].unit == "g", (
            "Expected unit='g' from aliased 'uom' column, got default 'ea'"
        )

    def test_lines_id_alias_is_respected(self):
        """A line with an explicit 'id' should keep it, not be overwritten with auto-generated id."""
        data = {
            "root": "ROOT",
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "CHILD", "kind": "part"},
            ],
            "lines": [
                {"id": "CUSTOM-1", "parent": "ROOT", "child": "CHILD"},
            ],
        }
        bom = from_json(data)
        assert bom.lines[0].id == "CUSTOM-1", (
            "Expected explicit id 'CUSTOM-1', got auto-generated id"
        )


# ---------------------------------------------------------------------------
# REM-OT-0172: Nondeterministic root inference from set iteration
# ---------------------------------------------------------------------------

class TestDeterministicRootInference:
    """Root inference from set iteration must be deterministic; ambiguous cases must raise BomError."""

    def test_ambiguous_root_raises_bom_error(self):
        """When multiple candidates exist for root inference, BomError should be raised
        instead of silently picking one via nondeterministic set iteration."""
        data = {
            "items": [
                {"part_number": "ROOT", "kind": "assembly"},
                {"part_number": "SUB_A", "kind": "assembly"},
                {"part_number": "SUB_B", "kind": "assembly"},
                {"part_number": "CHILD_1", "kind": "part"},
                {"part_number": "CHILD_2", "kind": "part"},
            ],
            "lines": [
                {"parent": "ROOT", "child": "SUB_A"},
                {"parent": "ROOT", "child": "SUB_B"},
                {"parent": "SUB_A", "child": "CHILD_1"},
                {"parent": "SUB_B", "child": "CHILD_2"},
            ],
        }
        # No explicit "root" field; multiple assemblies exist (ROOT, SUB_A, SUB_B).
        # The set-based inference is nondeterministic. The fix should either:
        #   (a) raise BomError requiring an explicit root, or
        #   (b) deterministically pick the true root (the one that is never a child).
        # We accept either: either BomError is raised, or the correct root is chosen.
        try:
            bom = from_json(data)
        except BomError:
            return  # Acceptable: explicit error for ambiguous case
        # If it doesn't raise, it must deterministically pick the correct root
        assert bom.root == "ROOT", (
            f"Expected deterministic root 'ROOT', got '{bom.root}'"
        )

    def test_single_candidate_root_is_deterministic(self):
        """When there is exactly one candidate root, it should be chosen reliably."""
        data = {
            "items": [
                {"part_number": "TOP", "kind": "assembly"},
                {"part_number": "PART_A", "kind": "part"},
            ],
            "lines": [
                {"parent": "TOP", "child": "PART_A"},
            ],
        }
        bom = from_json(data)
        assert bom.root == "TOP"

    def test_root_inference_is_stable_across_calls(self):
        """Calling from_json multiple times with the same ambiguous data must
        produce the same result (or the same error) every time."""
        data = {
            "items": [
                {"part_number": "ASM_X", "kind": "assembly"},
                {"part_number": "ASM_Y", "kind": "assembly"},
                {"part_number": "LEAF", "kind": "part"},
            ],
            "lines": [
                {"parent": "ASM_X", "child": "LEAF"},
                {"parent": "ASM_Y", "child": "LEAF"},
            ],
        }
        results = []
        for _ in range(20):
            try:
                bom = from_json(data)
                results.append(bom.root)
            except BomError:
                results.append("BomError")
        # All results must be identical (deterministic)
        assert len(set(results)) == 1, (
            f"Root inference is nondeterministic: got {set(results)} across 20 calls"
        )
