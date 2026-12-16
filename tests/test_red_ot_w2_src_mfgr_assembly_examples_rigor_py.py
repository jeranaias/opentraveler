"""Regression tests for ``src/mfgr/assembly/examples_rigor.py`` (Wave 2)."""

from __future__ import annotations

import csv
import io

from mfgr.assembly import bom_io
from mfgr.assembly import examples_rigor as exr


def test_all_four_examples_have_consistent_bom_headers_with_family_and_fixture_for() -> None:
    examples = [
        exr.slotted_rib_box(),
        exr.sheet_metal_enclosure(),
        exr.harness_through_grommets(),
        exr.inverted_build_with_flip(),
    ]
    headers = []
    for ex in examples:
        rows = list(csv.reader(io.StringIO(ex["bom_csv"])))
        hdr = rows[0]
        headers.append(hdr)
        assert "family" in hdr
        assert "fixture_for" in hdr
        for row in rows[1:]:
            assert len(row) == len(hdr), f"row width mismatch in {ex['root']}: {row}"
        bom = bom_io.load_bom(ex["bom_csv"].encode(), "bom.csv")
        assert bom.root == ex["root"]
        fixtures = [it for it in bom.items.values() if it.kind == "fixture"]
        assert fixtures
        assert any(ex["root"] in f.fixture_for for f in fixtures)
        parts = [it for it in bom.items.values() if it.kind == "part"]
        assert all(it.family for it in parts), f"missing family on parts in {ex['root']}"
    assert all(h == headers[0] for h in headers)


def test_harness_through_grommets_fail_sequence_deep_copies_pass_steps() -> None:
    ex = exr.harness_through_grommets()
    pass_steps = ex["pass_sequence"]["steps"]
    fail_steps = ex["fail_sequence"]["steps"]

    assert fail_steps[0] is not pass_steps[0]
    assert fail_steps[1] is not pass_steps[1]
    assert fail_steps[1]["place"]["SYN-HRN-GRM"] is not pass_steps[1]["place"]["SYN-HRN-GRM"]

    fail_steps[0]["title"] = "MUTATED"
    fail_steps[1]["place"]["SYN-HRN-GRM"][0]["path"][0][0] = 999
    assert pass_steps[0]["title"] != "MUTATED"
    assert pass_steps[1]["place"]["SYN-HRN-GRM"][0]["path"][0][0] != 999
