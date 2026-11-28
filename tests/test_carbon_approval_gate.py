"""Every release path refuses a draft without a real approval: a named approver, an approval
time, and a signed content hash that still matches. Nothing is written to Carbon."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from mfgr.api.carbon import basic_release  # noqa: E402
from mfgr.carbon.queue import ReleaseQueue, release_via_queue  # noqa: E402
from mfgr.carbon.release import release  # noqa: E402
from mfgr.model import DraftStatus, approval_hash, approval_problems  # noqa: E402
from testbench.carbon_mock.fixtures import draft, shop, signed  # noqa: E402


class NoWrites:
    """A backend that fails the test on any call."""

    mapping = None

    def __getattr__(self, name):
        if name.startswith("__") or name in ("set_release_context", "attach_documents", "calls"):
            raise AttributeError(name)
        raise AssertionError(f"backend.{name} called for an unapproved draft")


def _stamped():
    """The record the panel found: a script name as approver, no time, a hash of its own."""
    d = draft("TP-9001", approved=False)
    return d.model_copy(update={"status": DraftStatus.approved, "approved_by": "testbench/release_hero.py",
                                "approved_at": None})


BAD = {
    "script approver, no time, no hash": _stamped,
    "no approver": lambda: signed(draft("TP-9002"), by=""),
    "approved then edited": lambda: draft("TP-9003").model_copy(update={
        "part": draft("TP-9003").part.model_copy(update={"quantity": 99})}),
    "hash of other content": lambda: draft("TP-9004").model_copy(update={"approval_sha256": "0" * 64}),
}


def test_signed_draft_has_no_problems():
    d = draft("TP-9000")
    assert approval_problems(d) == []
    assert d.approval_sha256 == approval_hash(d)
    # the approver's name and the time are not part of what is signed
    assert approval_problems(d.model_copy(update={"approved_by": "Second Approver"})) == []


def test_problems_name_the_reason():
    p = approval_problems(_stamped())
    assert any("not a person" in x for x in p)
    assert "no approval time" in p and "no signed content hash" in p
    assert any("approve again" in x for x in approval_problems(BAD["approved then edited"]()))
    assert "no named approver" in approval_problems(BAD["no approver"]())
    for who in ("scripts\\hero.py", "release_hero.py", "a/b"):
        d = signed(draft("TP-9005"), by=who)
        assert any("not a person" in x for x in approval_problems(d)), who


@pytest.mark.parametrize("case", sorted(BAD))
def test_release_refuses(case):
    r = release(BAD[case](), NoWrites(), shop=shop())
    assert not r.ok and r.calls == 0 and "approval:" in (r.error or "")


@pytest.mark.parametrize("case", sorted(BAD))
def test_basic_release_refuses(case):
    r = basic_release(BAD[case](), NoWrites(), shop=shop())
    assert not r.ok and r.calls == 0 and (r.error or "").startswith("approval:")


@pytest.mark.parametrize("case", sorted(BAD))
def test_queue_refuses(case, tmp_path):
    q = ReleaseQueue(str(tmp_path / "q.sqlite"))
    r = release_via_queue(q, NoWrites(), BAD[case](), shop())
    assert not r.ok and r.calls == 0 and "no valid approval" in (r.error or "")
