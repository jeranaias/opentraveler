"""Reproducer tests for two defects in src/mfgr/assembly/support.py.

REM-OT-0459 (L613): Fixture keys are not normalized before diffing before/after sets.
    When op.fixtures or fixtures_after_insert contain entries with a leading "fx:" prefix,
    the set-difference logic (act_during, act_after) fails to deduplicate correctly because
    "fx:JIG" and "JIG" are treated as different strings.

REM-OT-0458 (L700): Ungrounded-work message indexes bom.items[ctx] without existence check.
    When an operation's resolved assembly context (ctx) is not present in bom.items, the
    ungrounded-work finding path raises a KeyError instead of emitting a graceful diagnostic.
"""

import pytest

from mfgr.assembly.model import (
    AsmItem,
    AsmOp,
    AssemblyDraft,
    Bom,
    BomLine,
    Consume,
    Contacts,
)
from mfgr.assembly.support import analyse, fixture_key


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_bom(root: str = "ASM-1", items: dict[str, AsmItem] | None = None,
              lines: list[BomLine] | None = None) -> Bom:
    """Build a minimal Bom with the given root, items, and lines."""
    return Bom(root=root, items=items or {}, lines=lines or [])


def _make_draft(
    bom: Bom,
    ops: list[AsmOp],
    contacts: Contacts | None = None,
) -> AssemblyDraft:
    """Build a minimal AssemblyDraft wrapping *bom* and *ops*."""
    return AssemblyDraft(
        id="TEST-1",
        root=bom.root,
        ebom=bom,
        mbom=bom,
        operations=ops,
        contacts=contacts,
    )


# ---------------------------------------------------------------------------
# REM-OT-0459: Fixture keys not normalized before diffing before/after sets
# ---------------------------------------------------------------------------

class TestFixtureKeyNormalization:
    """op.fixtures and fixtures_after_insert entries that carry a leading 'fx:'
    prefix must be normalized to bare part numbers before the act_before /
    after_set / act_during / act_after diffing logic runs."""

    def test_fx_prefixed_fixtures_after_insert_deduplicates_with_bare_name(self):
        """When op.fixtures lists 'JIG' and fixtures_after_insert lists 'fx:JIG',
        the fixture should appear exactly once in the resolved active set — not twice
        under two different string representations."""
        jig = AsmItem(part_number="JIG", kind="fixture", description="Build Jig")
        part = AsmItem(part_number="P1", kind="part", description="Part One")
        bom = _make_bom(
            root="ASM-1",
            items={"ASM-1": AsmItem(part_number="ASM-1", kind="assembly"),
                   "JIG": jig, "P1": part},
            lines=[
                BomLine(id="L001", parent="ASM-1", child="P1", find=1, qty=1),
            ],
        )

        op = AsmOp(
            seq=10,
            title="Install P1",
            consumes=[Consume(line="L001", qty=1)],
            fixtures=["JIG"],
            fixtures_after_insert=("fx:JIG",),
        )
        draft = _make_draft(bom, [op])

        report = analyse(draft)
        op_support = report.ops.get(10)
        assert op_support is not None, "Op 10 should appear in the support report"

        # After normalization, 'fx:JIG' and 'JIG' are the same fixture.
        # The resolved fixtures list must not contain duplicates.
        fixtures = op_support.fixtures
        bare = [f if not f.startswith("fx:") else f[3:] for f in fixtures]
        assert len(bare) == len(set(bare)), (
            f"Fixture list contains duplicates after normalization: {fixtures}"
        )

    def test_fx_prefixed_entry_in_op_fixtures_normalized_in_act_during(self):
        """When op.fixtures contains 'fx:JIG' and a prior op listed 'JIG',
        the act_during set should recognize them as the same fixture and not
        treat the 'fx:JIG' entry as a brand-new fixture."""
        jig = AsmItem(part_number="JIG", kind="fixture", description="Build Jig")
        part_a = AsmItem(part_number="PA", kind="part", description="Part A")
        part_b = AsmItem(part_number="PB", kind="part", description="Part B")
        bom = _make_bom(
            root="ASM-1",
            items={
                "ASM-1": AsmItem(part_number="ASM-1", kind="assembly"),
                "JIG": jig, "PA": part_a, "PB": part_b,
            },
            lines=[
                BomLine(id="L001", parent="ASM-1", child="PA", find=1, qty=1),
                BomLine(id="L002", parent="ASM-1", child="PB", find=2, qty=1),
            ],
        )

        op1 = AsmOp(
            seq=10,
            title="Install PA",
            consumes=[Consume(line="L001", qty=1)],
            fixtures=["JIG"],
        )
        op2 = AsmOp(
            seq=20,
            title="Install PB",
            consumes=[Consume(line="L002", qty=1)],
            fixtures=["fx:JIG"],  # same fixture, but with fx: prefix
        )
        draft = _make_draft(bom, [op1, op2])

        report = analyse(draft)
        op2_support = report.ops.get(20)
        assert op2_support is not None

        # The fixture should be recognized as the same JIG, not a new one.
        # After normalization, fixtures_during_insert should contain "JIG" (not "fx:JIG").
        all_fixtures = op2_support.fixtures_during_insert + op2_support.fixtures_after_insert
        bare = [f if not f.startswith("fx:") else f[3:] for f in all_fixtures]
        # JIG should appear at most once across the resolved sets
        jig_count = bare.count("JIG")
        assert jig_count <= 1, (
            f"JIG appears {jig_count} times across fixture sets; "
            f"fx: prefix was not normalized: {all_fixtures}"
        )


# ---------------------------------------------------------------------------
# REM-OT-0458: Ungrounded-work message indexes bom.items[ctx] without check
# ---------------------------------------------------------------------------

class TestUngroundedWorkContextGuard:
    """When an operation's resolved assembly context (ctx) is not present in
    bom.items, the ungrounded-work finding path must not raise a KeyError.
    Instead it should emit a graceful diagnostic finding."""

    def test_unknown_assembly_context_does_not_raise_keyerror(self):
        """An op whose resolved owner is a part number not registered as an
        assembly in bom.items must not crash with KeyError during analyse()."""
        # The BOM has no item for "GHOST-ASM" — it only exists as a root label.
        part = AsmItem(part_number="P1", kind="part", description="Part One")
        bom = _make_bom(
            root="GHOST-ASM",
            items={"P1": part},  # "GHOST-ASM" is intentionally absent from items
            lines=[
                BomLine(id="L001", parent="GHOST-ASM", child="P1", find=1, qty=1),
            ],
        )

        # Create a contact graph so the support analysis actually runs
        # (without contacts, analyse() short-circuits and skips the ungrounded path).
        contacts = Contacts(
            key="test-key",
            tol_mm=1.5,
            boxes={
                "L001": ((0.0, 0.0, 0.0), (10.0, 10.0, 10.0)),
            },
            pairs=[],
        )

        op = AsmOp(
            seq=10,
            title="Install P1",
            consumes=[Consume(line="L001", qty=1)],
        )
        draft = _make_draft(bom, [op], contacts=contacts)

        # This must NOT raise KeyError.
        try:
            report = analyse(draft)
        except KeyError as exc:
            pytest.fail(
                f"analyse() raised KeyError({exc}) when the assembly context "
                f"'GHOST-ASM' is not in bom.items — the ungrounded-work path "
                f"should guard the bom.items[ctx] lookup"
            )

        # The report should contain a finding about the unknown assembly
        # rather than silently succeeding with no diagnostics.
        # (At minimum, no crash is the primary assertion; a finding is ideal.)
        assert report is not None

    def test_unknown_context_emits_finding_not_silent_pass(self):
        """When ctx is unknown, the analysis should produce a finding mentioning
        the unknown assembly rather than silently passing with no issues."""
        part = AsmItem(part_number="P1", kind="part", description="Part One")
        bom = _make_bom(
            root="MISSING-ASM",
            items={"P1": part},
            lines=[
                BomLine(id="L001", parent="MISSING-ASM", child="P1", find=1, qty=1),
            ],
        )

        contacts = Contacts(
            key="test-key-2",
            tol_mm=1.5,
            boxes={
                "L001": ((0.0, 0.0, 0.0), (10.0, 10.0, 10.0)),
            },
            pairs=[],
        )

        op = AsmOp(
            seq=10,
            title="Install P1",
            consumes=[Consume(line="L001", qty=1)],
        )
        draft = _make_draft(bom, [op], contacts=contacts)

        try:
            report = analyse(draft)
        except KeyError:
            pytest.fail(
                "analyse() raised KeyError for unknown assembly context "
                "'MISSING-ASM' — should guard and emit a finding instead"
            )

        # The report should flag the unknown assembly context.
        # Check that at least one finding references the unknown assembly.
        all_text = " ".join(report.findings)
        assert "MISSING-ASM" in all_text or "unknown" in all_text.lower(), (
            f"Expected a finding about unknown assembly 'MISSING-ASM' but got: "
            f"{report.findings}"
        )
