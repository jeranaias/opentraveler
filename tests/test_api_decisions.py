"""Distinct decisions left on a draft: a question that clears several flagged lines counts once."""

import pytest

from api_fakes import make_client, upload
from mfgr.api.service import open_decisions, question_covers

U = {"X-User": "j.engineer"}


@pytest.fixture
def env(tmp_path):
    c, svc, _ = make_client(tmp_path)
    with c:
        yield c, svc, tmp_path


@pytest.mark.parametrize("q,reason,hit", [
    ("Typical lot size not specified", "lot quantity unknown; sampling not final", True),
    ("Lot quantity not given: enter the typical order quantity.", "lot quantity unknown; setup plan", True),
    ("Material not specified", "material unknown; times use a 6061-T6 placeholder", True),
    ("Material not specified", "lot quantity unknown; sampling not final", False),
    ("Finish 'zinc-rich primer' is not a process this shop routes", "routing incomplete: finish 'zinc-rich primer' not routed", True),
    ("Finish 'zinc-rich primer' is not a process this shop routes", "routing incomplete: finish 'passivate' not routed", False),
    ("Typical lot size not specified", "time estimates disagree by 40%", False),
])
def test_question_covers(q, reason, hit):
    assert question_covers(q, reason) is hit


def test_unrelated_flags_are_their_own_decisions(env):
    c, _, tmp = env
    did = upload(c, tmp)  # no material, no lot size: 2 questions; op 20 and C002 flagged for other reasons
    d = c.get(f"/drafts/{did}", headers=U).json()
    dec = d["decisions"]
    assert [q["clears"] for q in dec["questions"]] == [[], []]
    assert dec["lines"] == ["op:20", "char:C002"] and dec["count"] == 4 and dec["flagged"] == 2
    row = next(r for r in c.get("/drafts", headers=U).json()["drafts"] if r["id"] == did)
    assert (row["decision_count"], row["flag_count"], row["question_count"]) == (4, 2, 2)


def test_a_question_absorbs_the_lines_it_explains(env):
    c, svc, tmp = env
    did = upload(c, tmp)
    d = svc.store.get_draft(did)
    d.routing.operations[1].confidence.reasons = ["lot quantity unknown; setup plan depends on it"]
    d.inspection.characteristics[1].confidence.reasons = ["material unknown; times use a placeholder",
                                                          "default tolerance, no PMI"]
    dec = open_decisions(d)
    material, lot = dec["questions"]
    assert lot["clears"] == ["op:20"] and material["clears"] == []
    assert material["touches"] == ["char:C002"]  # answering it removes one reason, not the flag
    assert dec["lines"] == ["char:C002"] and dec["count"] == 3
