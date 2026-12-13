"""Reproducer tests for REM-OT-0083 and REM-OT-0082 in src/mfgr/api/decisions.py.

REM-OT-0083: Index-based confirm refs are unstable and can confirm the wrong confirmation.
REM-OT-0082: Unguarded int() on client-supplied ref crashes bulk confirm with a 500.

These tests assert the *expected safe behavior* so they FAIL on the current
buggy code and PASS after the fix is applied.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any
from unittest.mock import MagicMock

import pytest

from mfgr.api.decisions import Decisions
from mfgr.api.service import Invalid


# ---------------------------------------------------------------------------
# Helpers to build minimal Draft-like objects without importing Geometry
# ---------------------------------------------------------------------------

def _make_confidence(ready: bool = True, reasons: list[str] | None = None) -> dict:
    return {"ready": ready, "reasons": reasons or [], "score": 1.0 if ready else 0.0}


def _make_draft(
    draft_id: str = "d-001",
    confirmations: list[str] | None = None,
    status: str = "in_review",
) -> MagicMock:
    """Build a mock Draft with the minimum surface area that Decisions needs."""
    draft = MagicMock()
    draft.id = draft_id
    draft.status = MagicMock()
    draft.status.value = status
    draft.status.__eq__ = lambda self, other: (
        self.value == other.value if hasattr(other, "value") else self.value == other
    )
    draft.status.__hash__ = lambda self: hash(self.value)

    # Routing with confirmations and empty operations/questions
    routing = MagicMock()
    routing.confirmations = confirmations or []
    routing.operations = []
    routing.questions = []
    draft.routing = routing

    # Inspection with empty characteristics
    inspection = MagicMock()
    inspection.characteristics = []
    inspection.confirmations = []
    draft.inspection = inspection

    # Edits list (mutable)
    draft.edits = []

    # Drawing
    draft.drawing = MagicMock()
    draft.drawing.confidence = _make_confidence()
    draft.drawing.required = False
    draft.drawing.svg_path = None
    draft.drawing.checks = {}

    # Part
    draft.part = MagicMock()
    draft.part.drawing_pdf = None

    return draft


def _make_service(draft: MagicMock) -> MagicMock:
    """Build a mock Service whose store returns *draft* for get_draft."""
    svc = MagicMock()
    svc.store.get_draft.return_value = draft
    svc.store.draft_meta.return_value = {"superseded_by": None}
    svc.store.save_draft.return_value = None
    svc.store.audit.return_value = {}
    svc.store.tx.return_value = MagicMock(
        __enter__=MagicMock(return_value=None),
        __exit__=MagicMock(return_value=False),
    )
    svc._lock = MagicMock()
    svc._lock.__enter__ = MagicMock(return_value=None)
    svc._lock.__exit__ = MagicMock(return_value=False)
    svc._acting.return_value = MagicMock(
        __enter__=MagicMock(return_value="tester"),
        __exit__=MagicMock(return_value=False),
    )
    svc._editable.return_value = draft
    svc.shop_file.load.return_value = MagicMock(review_rules=[])
    return svc


# ---------------------------------------------------------------------------
# REM-OT-0082: Unguarded int() crashes bulk confirm with a 500
# ---------------------------------------------------------------------------


class TestBulkConfirmMalformedRef:
    """A malformed confirm ref (non-integer index) must not crash the batch."""

    @pytest.mark.parametrize("bad_index", ["abc", "1.5", "NaN", "inf", "-1", "0x10"])
    def test_non_integer_confirm_index_returns_ok_false(self, bad_index: str):
        """``confirm:<non-integer>`` should return ok=False, not raise ValueError."""
        draft = _make_draft(confirmations=["Some confirmation"])
        svc = _make_service(draft)
        api = Decisions(svc)

        items = [{"draft_id": "d-001", "ref": f"confirm:{bad_index}"}]

        # This should NOT raise; it should return ok=False for the bad item
        result = api.bulk_confirm(items, reason="batch reason", actor="tester")

        assert len(result["results"]) == 1
        item_result = result["results"][0]
        assert item_result["ok"] is False, (
            f"confirm:{bad_index} should return ok=False, "
            f"got: {item_result}"
        )
        assert "error" in item_result

    def test_float_confirm_index_returns_ok_false(self):
        """``confirm:1.5`` should return ok=False, not crash."""
        draft = _make_draft(confirmations=["A", "B"])
        svc = _make_service(draft)
        api = Decisions(svc)

        items = [{"draft_id": "d-001", "ref": "confirm:1.5"}]
        result = api.bulk_confirm(items, reason="batch reason", actor="tester")

        assert result["results"][0]["ok"] is False

    def test_mixed_batch_continues_past_malformed_ref(self):
        """A batch with one malformed ref and one valid ref should process both
        independently — the malformed one returns ok=False, the valid one
        proceeds (or returns its own ok/error)."""
        draft = _make_draft(confirmations=["First confirmation"])
        svc = _make_service(draft)
        api = Decisions(svc)

        items = [
            {"draft_id": "d-001", "ref": "confirm:abc"},   # malformed
            {"draft_id": "d-001", "ref": "confirm:0"},     # valid index
        ]

        result = api.bulk_confirm(items, reason="batch reason", actor="tester")

        assert len(result["results"]) == 2
        # First item: malformed, must be ok=False
        assert result["results"][0]["ok"] is False
        assert "error" in result["results"][0]


# ---------------------------------------------------------------------------
# REM-OT-0083: Index-based confirm refs are unstable
# ---------------------------------------------------------------------------


class TestConfirmRefStability:
    """Confirm refs should use a stable key, not a positional index."""

    def test_confirm_ref_uses_stable_key_format(self):
        """After the fix, confirm refs should use a content-derived stable key
        (e.g. ``confirm:<sha256(text)[:12]>``) rather than a positional index.

        This test checks that the system accepts a content-hash-based ref.
        On the current buggy code, only integer indices are accepted, so a
        hash-based ref will be rejected — which is the bug.
        """
        text = "General tolerance block confirmation"
        content_ref = f"confirm:{hashlib.sha256(text.encode()).hexdigest()[:12]}"

        draft = _make_draft(confirmations=[text])
        svc = _make_service(draft)
        api = Decisions(svc)

        items = [{"draft_id": "d-001", "ref": content_ref}]

        try:
            result = api.bulk_confirm(items, reason="batch reason", actor="tester")
            # If we get here, check whether it was accepted
            item_result = result["results"][0]
            # On buggy code this will be ok=False because the ref format
            # is not recognized. After the fix it should be ok=True.
            assert item_result["ok"] is True, (
                f"Content-based confirm ref '{content_ref}' was rejected. "
                f"Confirm refs should use a stable key derived from the "
                f"confirmation text, not a positional index. "
                f"Got: {item_result}"
            )
        except (NotFound, Invalid, ValueError, IndexError):
            pytest.fail(
                f"System does not support content-based confirm refs. "
                f"Ref '{content_ref}' was rejected. "
                f"Confirm refs should use a stable key derived from the "
                f"confirmation text, not a positional index."
            )

    def test_stale_index_rejected_when_confirmation_list_changed(self):
        """In the bulk path, a stale index ref should be rejected with a
        clear error message, not silently confirm the wrong item."""
        confirmations = ["First confirmation", "Second confirmation"]
        draft = _make_draft(draft_id="d-bulk-stale", confirmations=confirmations)
        svc = _make_service(draft)
        api = Decisions(svc)

        # Simulate: ref was captured when there were 3 confirmations
        # Now there are only 2 — index 2 is out of range
        items = [
            {"draft_id": "d-bulk-stale", "ref": "confirm:2"},  # stale
        ]

        result = api.bulk_confirm(items, reason="batch reason", actor="tester")

        assert len(result["results"]) == 1
        item_result = result["results"][0]
        # Should be ok=False with a clear error about the stale/invalid index
        assert item_result["ok"] is False, (
            "confirm:2 on a draft with only 2 confirmations (indices 0-1) "
            "should return ok=False"
        )
        assert "error" in item_result


# ---------------------------------------------------------------------------
# Integration: both bugs together — edge cases
# ---------------------------------------------------------------------------


class TestBulkConfirmEdgeCases:
    """Combined edge cases for the bulk confirm path."""

    def test_empty_string_index_returns_ok_false(self):
        """``confirm:`` (empty string after colon) should return ok=False."""
        draft = _make_draft(confirmations=["Some confirmation"])
        svc = _make_service(draft)
        api = Decisions(svc)

        items = [{"draft_id": "d-001", "ref": "confirm:"}]
        result = api.bulk_confirm(items, reason="batch reason", actor="tester")

        assert len(result["results"]) == 1
        assert result["results"][0]["ok"] is False

    def test_whitespace_index_returns_ok_false(self):
        """``confirm:  `` (whitespace) should return ok=False."""
        draft = _make_draft(confirmations=["Some confirmation"])
        svc = _make_service(draft)
        api = Decisions(svc)

        items = [{"draft_id": "d-001", "ref": "confirm:  "}]
        result = api.bulk_confirm(items, reason="batch reason", actor="tester")

        assert len(result["results"]) == 1
        assert result["results"][0]["ok"] is False

    def test_huge_index_returns_ok_false(self):
        """``confirm:999999`` should return ok=False (out of range)."""
        draft = _make_draft(confirmations=["Only one"])
        svc = _make_service(draft)
        api = Decisions(svc)

        items = [{"draft_id": "d-001", "ref": "confirm:999999"}]
        result = api.bulk_confirm(items, reason="batch reason", actor="tester")

        assert len(result["results"]) == 1
        assert result["results"][0]["ok"] is False
