"""REM-OT-0376: Gate waivers must validate ``by`` and ``role`` identity fields.

``mfgr.model.approver_problem`` rejects script paths and empty names for
approvals, but ``GateWaiver`` currently accepts any free-text string for
``by`` and ``role``.  These tests assert that the same identity validation
is enforced on waiver construction so that a script path or blank name
cannot masquerade as a human approver on a physical release gate.
"""

import pytest

from mfgr.assembly.model import GateWaiver
from mfgr.model import approver_problem


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _waiver_kwargs(**overrides) -> dict:
    """Return a minimal valid GateWaiver construction dict with overrides."""
    base = dict(
        id="W001",
        gate="ASM-08",
        reason="Part is supported by bonded standoff; gravity check waived.",
        by="Jane Doe",
        role="QA Lead",
        at="2025-06-15T10:30:00Z",
    )
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# approver_problem baseline — confirm the existing guard works
# ---------------------------------------------------------------------------

class TestApproverProblemBaseline:
    """Sanity-check that approver_problem already rejects bad identities."""

    def test_rejects_empty_name(self):
        assert approver_problem("") is not None

    def test_rejects_none(self):
        assert approver_problem(None) is not None

    def test_rejects_script_path(self):
        assert approver_problem("/usr/bin/release_bot") is not None

    def test_rejects_python_file(self):
        assert approver_problem("auto_approve.py") is not None

    def test_accepts_person_name(self):
        assert approver_problem("Jane Doe") is None


# ---------------------------------------------------------------------------
# GateWaiver identity validation — the actual bug
# ---------------------------------------------------------------------------

class TestGateWaiverByIdentityValidation:
    """GateWaiver.by must reject script paths and empty strings, just like
    approvals do via approver_problem."""

    def test_rejects_empty_by(self):
        """An empty ``by`` must not be accepted as a valid waiver identity."""
        with pytest.raises((ValueError, Exception)):
            GateWaiver(**_waiver_kwargs(by=""))

    def test_rejects_whitespace_only_by(self):
        """Whitespace-only ``by`` must not pass as a named person."""
        with pytest.raises((ValueError, Exception)):
            GateWaiver(**_waiver_kwargs(by="   "))

    def test_rejects_script_path_by(self):
        """A Unix-style path in ``by`` must be rejected (not a person)."""
        with pytest.raises((ValueError, Exception)):
            GateWaiver(**_waiver_kwargs(by="/usr/local/bin/auto_waive"))

    def test_rejects_windows_path_by(self):
        """A Windows-style path in ``by`` must be rejected."""
        with pytest.raises((ValueError, Exception)):
            GateWaiver(**_waiver_kwargs(by=r"C:\scripts\waive_gate.py"))

    def test_rejects_python_file_by(self):
        """A .py filename in ``by`` must be rejected."""
        with pytest.raises((ValueError, Exception)):
            GateWaiver(**_waiver_kwargs(by="release_bot.py"))

    def test_accepts_valid_person_by(self):
        """A normal person name must still be accepted."""
        w = GateWaiver(**_waiver_kwargs(by="Jane Doe"))
        assert w.by == "Jane Doe"


class TestGateWaiverByRoleValidation:
    """GateWaiver.role must also reject script paths and empty strings when
    provided, since it identifies the approver's authority."""

    def test_rejects_script_path_role(self):
        """A path in ``role`` must be rejected."""
        with pytest.raises((ValueError, Exception)):
            GateWaiver(**_waiver_kwargs(role="/opt/scripts/qa_bot"))

    def test_rejects_python_file_role(self):
        """A .py filename in ``role`` must be rejected."""
        with pytest.raises((ValueError, Exception)):
            GateWaiver(**_waiver_kwargs(role="auto_approve.py"))

    def test_accepts_valid_role(self):
        """A normal role string must still be accepted."""
        w = GateWaiver(**_waiver_kwargs(role="Chief Engineer"))
        assert w.role == "Chief Engineer"

    def test_accepts_empty_role(self):
        """Empty role is allowed (optional field) — only non-empty bad
        identities should be rejected."""
        w = GateWaiver(**_waiver_kwargs(role=""))
        assert w.role == ""


class TestGateWaiverValidConstruction:
    """Confirm that a fully valid waiver still constructs without error."""

    def test_valid_waiver_round_trips(self):
        w = GateWaiver(**_waiver_kwargs(
            id="W042",
            gate="ASM-10",
            op=3,
            part_ref="L007",
            by="Alice Smith",
            role="Manufacturing Engineer",
        ))
        assert w.id == "W042"
        assert w.gate == "ASM-10"
        assert w.op == 3
        assert w.part_ref == "L007"
        assert w.by == "Alice Smith"
        assert w.role == "Manufacturing Engineer"
