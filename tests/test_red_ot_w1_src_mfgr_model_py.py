"""Red reproducer: approver identity and approval-state gates in ``mfgr.model``.

Two release-integrity gaps are pinned here:

* an approver name is free text, so one of the app's own placeholder identities
  ("system", "anonymous", ...) could sign an approval; machine actors are told apart by
  an identity directory's explicit ``kind``, never by guessing from a name prefix;
* ``approval_problems`` only inspects the signature, never the draft's place in the
  state machine, so a withdrawn or failed draft still clears the release gate.

The content hash stays status-free by design (an approval must survive a re-draft of
the signed content); the *gate* is what has to bind to the state machine.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from mfgr.model import (  # noqa: E402
    BBox,
    Draft,
    DraftStatus,
    Drawing,
    InspectionPlan,
    PartGeometry,
    PartInput,
    Routing,
    StockKind,
    Vec3,
    approval_hash,
    approval_problems,
    approver_problem,
)

HUMAN = "Dana Whitfield"
SIGNED_AT = "2026-01-01T00:00:00+00:00"

#: the identities the app itself writes for events no person performed
PLACEHOLDER_ACTORS = ["system", "anonymous", "unknown", "unnamed", "unnamed (local mode)", "System", " anonymous "]

#: real people whose names merely start like a machine word: a prefix is not an identity
PEOPLE_WITH_MACHINE_LOOKING_NAMES = ["System Safety Engineer", "Botha", "Bot Hansen", "Service Manager Lee",
                                    "Ci Wang", "Auto Mendez", "Agentha Rowe", "Systema Okoro"]

#: statuses that may not reach a release, whatever the signature says
NON_RELEASABLE = [
    DraftStatus.drafted,
    DraftStatus.in_review,
    DraftStatus.failed,
    DraftStatus.withdrawn,
]

#: statuses a signed draft may still be released from
RELEASABLE = [
    DraftStatus.approved,
    DraftStatus.releasing,
    DraftStatus.released,
]


def _draft(status: DraftStatus = DraftStatus.approved) -> Draft:
    """A minimal but complete draft, so only the gate under test can fail it."""
    return Draft(
        id="D-OT-1001",
        part=PartInput(part_number="OT-1001", revision="A", description="Robot elbow bracket"),
        geometry=PartGeometry(
            source_file="ot-1001.step",
            bbox=BBox(min=Vec3(x=0.0, y=0.0, z=0.0), max=Vec3(x=40.0, y=25.0, z=12.0)),
            volume_mm3=9_000.0,
            surface_area_mm2=5_400.0,
            face_count=14,
            is_rotational=False,
            is_sheet_metal=False,
            stock=StockKind.plate,
            stock_size_mm=(40.0, 25.0, 12.0),
            removed_volume_mm3=1_200.0,
            features=[],
        ),
        routing=Routing(part_number="OT-1001", revision="A", operations=[]),
        inspection=InspectionPlan(part_number="OT-1001", revision="A", characteristics=[]),
        drawing=Drawing(
            part_number="OT-1001",
            revision="A",
            views=["front", "top", "right", "iso"],
            dimensions=[],
            svg_path="ot-1001.svg",
            pdf_path="ot-1001.pdf",
            dxf_path="ot-1001.dxf",
        ),
        status=status,
    )


def _signed(draft: Draft, who: str = HUMAN) -> Draft:
    """Stamp a draft the way an approver does: name, time, and the content hash."""
    draft.approved_by = who
    draft.approved_at = SIGNED_AT
    draft.approval_sha256 = approval_hash(draft)
    return draft


# ---------- approver identity ----------


@pytest.mark.parametrize("who", PLACEHOLDER_ACTORS)
def test_approver_problem_rejects_the_apps_placeholder_identities(who: str) -> None:
    """The names the app writes for system events and unsigned local mode never sign a release."""
    problem = approver_problem(who)
    assert problem, f"approver {who!r} is a placeholder and must not be accepted"


@pytest.mark.parametrize("who", PEOPLE_WITH_MACHINE_LOOKING_NAMES)
def test_approver_problem_does_not_guess_machines_from_a_name(who: str) -> None:
    assert approver_problem(who) is None


def test_approver_problem_still_rejects_scripts_and_paths() -> None:
    """The existing path/script guard must survive the identity check."""
    for who in ("scripts/approve.py", "/opt/mfgr/approve", "release\\sign.py"):
        assert approver_problem(who), f"approver {who!r} is a script or path"


def test_approver_problem_rejects_a_missing_approver() -> None:
    assert approver_problem(None)
    assert approver_problem("   ")


@pytest.mark.parametrize("who", [HUMAN, "M. Okafor", "Ana Ruiz"])
def test_approver_problem_accepts_a_named_person(who: str) -> None:
    """A real engineer's name is still a valid approver (no false positives)."""
    assert approver_problem(who) is None


def test_approver_problem_can_resolve_against_a_human_directory() -> None:
    """Free text is not an identity: a name must resolve to a known human."""
    extra = [p for name, p in inspect.signature(approver_problem).parameters.items() if name != "name"]
    if not extra:
        pytest.skip("approver_problem does not take an identity directory yet")

    directory = [{"name": HUMAN, "kind": "human"}, {"name": "svc-carbon", "kind": "service"}]
    call = lambda who: approver_problem(who, directory)  # noqa: E731
    assert call(HUMAN) is None
    assert call("svc-carbon"), "a directory-known service actor must not sign"
    assert call("Nobody In Particular"), "an unresolvable name is not an approver"


# ---------- approval state gate ----------


@pytest.mark.parametrize("status", NON_RELEASABLE)
def test_approval_problems_blocks_a_non_releasable_status(status: DraftStatus) -> None:
    """A withdrawn or failed draft must not clear the release gate on a valid hash."""
    draft = _signed(_draft(status))
    problems = approval_problems(draft)
    assert any("not releasable" in p for p in problems), (
        f"draft in status {status.value!r} passed the release gate: {problems}"
    )


@pytest.mark.parametrize("status", RELEASABLE)
def test_approval_problems_allows_a_signed_releasable_status(status: DraftStatus) -> None:
    """A signed draft in a releasable state carries no problems (backwards compatible)."""
    draft = _signed(_draft(status))
    assert approval_problems(draft) == []


def test_content_hash_stays_status_free_while_the_gate_binds_to_status() -> None:
    """Re-stating the state must not invalidate the signature; the gate must still refuse."""
    draft = _signed(_draft(DraftStatus.approved))
    signed_hash = draft.approval_sha256

    draft.status = DraftStatus.withdrawn

    assert draft.approval_sha256 == signed_hash == approval_hash(draft)
    assert any("not releasable" in p for p in approval_problems(draft))


def test_approval_problems_still_catches_tampered_content() -> None:
    """The hash check is untouched by the state gate."""
    draft = _signed(_draft(DraftStatus.approved))
    draft.part.description = "edited after approval"
    problems = approval_problems(draft)
    assert any("signed hash does not match" in p for p in problems)


def test_approval_problems_still_catches_a_missing_signature() -> None:
    draft = _draft(DraftStatus.approved)
    problems = approval_problems(draft)
    assert any("no signed content hash" in p for p in problems)
    assert any("no named approver" in p for p in problems)


def test_machine_actor_cannot_sign_even_a_releasable_draft() -> None:
    """Identity and state are independent gates: both must hold to release."""
    draft = _signed(_draft(DraftStatus.approved), who="system")
    problems = approval_problems(draft)
    assert any("'system'" in p for p in problems), problems
    assert not any("not releasable" in p for p in problems), problems


def test_withdrawn_draft_cannot_be_released_by_any_actor() -> None:
    """The full gate: a withdrawn draft signed by a service actor is doubly refused."""
    draft = _signed(_draft(DraftStatus.withdrawn), who="anonymous")
    problems = approval_problems(draft)
    assert any("not releasable" in p for p in problems)
    assert any("anonymous" in p for p in problems)
