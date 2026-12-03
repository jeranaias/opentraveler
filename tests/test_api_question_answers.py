"""Geometry and route questions are answered with a reason (no part field answers them): the answer
is audited, clears the flag, lets the draft release, and prints on the traveler."""

import pytest

from api_fakes import make_client, upload
from mfgr.exports.traveler import answered_rows, write_traveler

U = {"X-User": "j.engineer"}
GEO = "Geometry: 4 small solid bodies beside the main body (inserts / pins / fasteners?) were left out of the feature analysis; confirm on the print."
ROUTE = "No work center for welding the members: shop has no weld work center."


@pytest.fixture
def ctx(tmp_path):
    client, svc, backend = make_client(tmp_path)
    with client:
        yield client, svc, backend


def _with_questions(client, svc, tmp_path, *qs):
    did = upload(client, tmp_path)
    did = client.post(f"/drafts/{did}/answers", json={"answers": {"material": "6061-T6", "quantity": 25}},
                      headers=U).json()["id"]
    d = svc.store.get_draft(did)
    svc.store.save_draft(d.model_copy(update={"routing": d.routing.model_copy(update={"questions": list(qs)})}))
    return did


def test_a_geometry_question_answered_with_a_reason_releases_and_prints(ctx, tmp_path):
    client, svc, _ = ctx
    did = _with_questions(client, svc, tmp_path, GEO, ROUTE)
    d = client.get(f"/drafts/{did}").json()
    qflags = [f for f in d["flags"] if f["kind"] == "question"]
    assert [f["ref"] for f in qflags] == ["question:0", "question:1"] and all(f["answer_with_reason"] for f in qflags)

    r = client.post(f"/drafts/{did}/questions/0/answer", json={"reason": "ok"}, headers=U)
    assert r.status_code in (400, 422), r.text  # a reason the reviewer can read
    why = "the four small bodies are bought threaded inserts, called out on the tooling drawing"
    r = client.post(f"/drafts/{did}/questions/0/answer", json={"reason": why}, headers=U)
    assert r.status_code == 200, r.text
    did = r.json()["draft_id"]
    d = client.get(f"/drafts/{did}").json()
    assert [f["label"] for f in d["flags"] if f["kind"] == "question"] == [ROUTE]
    r = client.post(f"/drafts/{did}/approve", json={"user": "j.engineer"})
    assert r.status_code == 409  # the route question is still open
    client.post(f"/drafts/{did}/questions/1/answer", json={"reason": "bolted extrusion frame, no welding: "
                                                                     "assembled on the bench"}, headers=U)
    flagged = [f["ref"] for f in client.get(f"/drafts/{did}").json()["flags"]]
    r = client.post(f"/drafts/{did}/approve", json={"user": "j.engineer", "accept": [
        {"ref": ref, "reason": "as drafted for the test"} for ref in flagged]})
    assert r.status_code == 200, r.text
    r = client.post(f"/drafts/{did}/release", json={"user": "j.engineer"})
    assert r.status_code == 202, r.text

    audit = [a for a in client.get(f"/drafts/{did}/audit").json()["audit"] if a["action"] == "question_answered"]
    assert [a["reason"] for a in audit][0] == why and audit[0]["old"] == GEO
    rows = answered_rows(svc.store.get_draft(did))
    assert rows[0][0] == GEO and rows[0][1] == why and rows[0][2] == "j.engineer"
    assert len(rows) == 2
    pdf = write_traveler(svc.store.get_draft(did), tmp_path / "traveler.pdf", invariant=True)
    assert pdf.stat().st_size > 1000


def test_a_field_question_is_not_answered_by_a_reason(ctx, tmp_path):
    client, svc, _ = ctx
    did = upload(client, tmp_path)
    r = client.post(f"/drafts/{did}/questions/0/answer", json={"reason": "material is whatever is in stock"},
                    headers=U)
    assert r.status_code in (400, 422) and "part field" in r.text
