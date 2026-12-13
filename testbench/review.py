"""Automated reviewer: approves every draft (so release is exercised) and counts
what a human reviewer would have had to look at."""

from __future__ import annotations

import os

from mfgr.model import DraftStatus, approval_hash, approver_problem

REVIEWER = "Testbench Reviewer"
TESTBENCH_APPROVED_AT = "2026-01-01T00:00:00+00:00"


def _in_testbench_context(explicit: bool | None) -> bool:
    if explicit is not None:
        return explicit
    return os.environ.get("MFGR_TESTBENCH_CONTEXT", "").strip().lower() in ("1", "true", "yes")


def _harness_reviewer(reviewer: str | None = None) -> str:
    name = (reviewer if reviewer is not None else os.environ.get("MFGR_TESTBENCH_REVIEWER") or REVIEWER).strip()
    problem = approver_problem(name)
    if problem:
        raise ValueError(f"invalid testbench reviewer {name!r}: {problem}")
    return name


def flags(draft) -> list[dict]:
    out = []
    routing = getattr(draft, "routing", None)
    if routing is None:
        out.append({"where": "routing", "reasons": ["missing routing section"]})
    else:
        for o in getattr(routing, "operations", None) or ():
            conf = getattr(o, "confidence", None)
            if conf is None or not conf.ready:
                reasons = (conf.reasons if conf and conf.reasons else None) or ["not ready"]
                out.append({"where": f"op {getattr(o, 'seq', '?')}", "reasons": reasons})
        for q in getattr(routing, "questions", None) or ():
            out.append({"where": "question", "reasons": [q]})

    inspection = getattr(draft, "inspection", None)
    if inspection is None:
        out.append({"where": "inspection", "reasons": ["missing inspection section"]})
    else:
        for c in getattr(inspection, "characteristics", None) or ():
            conf = getattr(c, "confidence", None)
            if conf is None or not conf.ready:
                reasons = (conf.reasons if conf and conf.reasons else None) or ["not ready"]
                out.append({"where": f"char {getattr(c, 'id', '?')}", "reasons": reasons})

    drawing = getattr(draft, "drawing", None)
    if drawing is None:
        out.append({"where": "drawing", "reasons": ["missing drawing section"]})
    else:
        conf = getattr(drawing, "confidence", None)
        if conf is None or not conf.ready:
            reasons = (conf.reasons if conf and conf.reasons else None) or ["not ready"]
            out.append({"where": "drawing", "reasons": reasons})
    return out


def line_count(draft) -> int:
    routing = getattr(draft, "routing", None)
    inspection = getattr(draft, "inspection", None)
    drawing = getattr(draft, "drawing", None)
    n_ops = len(getattr(routing, "operations", None) or ()) if routing is not None else 0
    n_qs = len(getattr(routing, "questions", None) or ()) if routing is not None else 0
    n_chars = len(getattr(inspection, "characteristics", None) or ()) if inspection is not None else 0
    return n_ops + n_chars + (1 if drawing is not None else 0) + n_qs


def sign_draft(draft, by: str, at: str):
    """Single source of approval-field signing: clears prior hash before hashing."""
    base = draft.model_copy(update={
        "status": DraftStatus.approved,
        "approved_by": by,
        "approved_at": at,
        "approval_sha256": None,
    })
    return base.model_copy(update={"approval_sha256": approval_hash(base)})


def approve(
    draft,
    *,
    testbench_context: bool | None = None,
    reviewer: str | None = None,
    approved_at: str | None = None,
):
    """Approve inside an explicit testbench harness context using a deterministic timestamp
    and validated reviewer identity so approval_sha256 is reproducible."""
    if not _in_testbench_context(testbench_context):
        raise PermissionError(
            "testbench.review.approve may only be called from an explicit testbench harness context"
        )
    by = _harness_reviewer(reviewer)
    at = approved_at or os.environ.get("MFGR_TESTBENCH_APPROVED_AT") or TESTBENCH_APPROVED_AT
    return sign_draft(draft, by, at)
