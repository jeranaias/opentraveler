"""Approval is bound to the draft and its drawing: the drawing gate, release without drawing, and
approvals voided by a re-draft."""

from pathlib import Path

import pytest

from api_fakes import draft_routing, fake_stages, make_client, upload

U = {"X-User": "j.engineer"}
FAILING = {"ok": False, "critical": 1, "major": 2, "minor": 0}


def ready(client, tmp_path) -> str:
    """A draft with nothing left to decide in its lines."""
    did = upload(client, tmp_path, material="6061-T6", quantity="25")
    assert client.patch(f"/drafts/{did}/routing/operations/20", json={"setup_min": 60},
                        headers=U).status_code == 200
    r = client.patch(f"/drafts/{did}/inspection/C002", json={"plus": 0.3}, headers=U)
    assert r.status_code == 200 and r.json()["flags"] == [], r.text
    return did


@pytest.fixture
def ok(tmp_path):
    client, svc, backend = make_client(tmp_path)
    with client:
        yield client, svc, backend


@pytest.fixture
def unchecked(tmp_path):
    client, svc, backend = make_client(tmp_path, checker=lambda d: dict(FAILING))
    with client:
        yield client, svc, backend


def audit(client, did, action):
    return [a for a in client.get(f"/drafts/{did}/audit", headers=U).json()["audit"] if a["action"] == action]


def test_own_checks_failed_is_released_without_drawing(ok, tmp_path):
    client, svc, _ = ok
    did = ready(client, tmp_path)
    d = svc.store.get_draft(did)
    svc.store.save_draft(d.model_copy(update={"drawing": d.drawing.model_copy(
        update={"checks": {"all_characteristics_dimensioned": False, "title_block": True}})}))
    v = client.get(f"/drafts/{did}", headers=U).json()
    assert v["drawing_gate"]["checks_failed"] == ["all_characteristics_dimensioned"]
    assert v["decisions"]["drawing"] == 1 and v["decisions"]["count"] >= 1  # never "nothing to decide"
    row = next(r for r in client.get("/drafts", headers=U).json()["drafts"] if r["id"] == did)
    assert row["decision_count"] >= 1 and row["drawing_checks_failed"] == 1
    # a sheet that fails its own checks is the generator's problem, not the approver's: the
    # choices are release without drawing or the shop's own PDF, never "fix or regenerate"
    r = client.post(f"/drafts/{did}/approve", json={}, headers=U)
    assert r.status_code == 409 and r.json()["detail"]["needs_without_drawing"] is True
    msg = r.json()["detail"]["message"]
    assert "all characteristics dimensioned" in msg and "regenerate" not in msg
    assert client.get(f"/drafts/{did}", headers=U).json()["status"] == "in_review"
    assert client.post(f"/drafts/{did}/approve", json={"without_drawing": True}, headers=U).status_code == 422
    r = client.post(f"/drafts/{did}/approve",
                    json={"without_drawing": True,
                          "waiver_reason": "Shop will inspect directly against the released 3D STEP model"},
                    headers=U)
    assert r.status_code == 200, r.text
    assert r.json()["release_without_drawing"] is True


PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def test_shop_drawing_pdf_replaces_the_generated_sheet(ok, tmp_path):
    client, svc, _ = ok
    did = ready(client, tmp_path)
    d = svc.store.get_draft(did)
    svc.store.save_draft(d.model_copy(update={"drawing": d.drawing.model_copy(
        update={"checks": {"no_overlaps": False}})}))
    files = {"file": ("A-100 rev A.pdf", PDF, "application/pdf")}
    bad = {"file": ("x.pdf", b"not a pdf", "application/pdf")}
    assert client.post(f"/drafts/{did}/drawing/attachment", files=bad, headers=U).status_code == 422
    r = client.post(f"/drafts/{did}/drawing/attachment", files=files, headers=U)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["part"]["drawing_pdf"] and v["drawing_gate"]["attached"] == "shop_drawing.pdf"
    assert v["decisions"]["drawing"] == 0
    row = audit(client, did, "drawing_attached")[0]
    assert row["actor"] == "j.engineer" and row["new"] == "A-100 rev A.pdf"
    assert client.get(f"/files/{did}/shop_drawing.pdf", headers=U).content == PDF
    # approved without the "release without drawing" choice: the shop's drawing goes instead
    v = client.post(f"/drafts/{did}/approve", json={}, headers=U)
    assert v.status_code == 200, v.text
    assert v.json()["release_without_drawing"] is False
    # replacing the PDF changes what was signed: the approval is revoked
    r = client.post(f"/drafts/{did}/drawing/attachment",
                    files={"file": ("rev B.pdf", PDF + b"%B\n", "application/pdf")}, headers=U)
    assert r.json()["status"] == "in_review" and r.json()["approved_by"] is None
    r = client.request("DELETE", f"/drafts/{did}/drawing/attachment", json={}, headers=U)
    assert r.status_code == 200 and r.json()["part"]["drawing_pdf"] is None
    assert r.json()["decisions"]["drawing"] == 1


def test_naming_datums_writes_print_notes_and_redrafts(ok, tmp_path):
    client, svc, _ = ok
    did = upload(client, tmp_path, material="6061-T6", quantity="25")
    d = svc.store.get_draft(did)
    fid = d.geometry.features[0].id
    r = client.post(f"/drafts/{did}/answers", json={"answers": {"datums": {"A": fid}}}, headers=U)
    assert r.status_code == 200, r.text
    notes = r.json()["part"]["notes"]
    assert any(n.startswith(f"Datum A = {fid}") for n in notes)
    r = client.post(f"/drafts/{did}/answers", json={"answers": {"datums": {"A": fid}}}, headers=U)
    assert sum(n.startswith("Datum A =") for n in r.json()["part"]["notes"]) == 1  # replaced, not added
    for bad in ({"A": "F999"}, {"I": fid}, {}, "A"):
        assert client.post(f"/drafts/{did}/answers", json={"answers": {"datums": bad}}, headers=U).status_code == 422


def test_checker_gate_needs_release_without_drawing(unchecked, tmp_path):
    client, _, backend = unchecked
    did = ready(client, tmp_path)
    v = client.get(f"/drafts/{did}", headers=U).json()
    assert v["drawing_gate"]["checks_failed"] == [] and v["drawing_gate"]["checker"]["ok"] is False
    assert v["decisions"]["count"] == 1 and v["decisions"]["drawing"] == 1
    r = client.post(f"/drafts/{did}/approve", json={}, headers=U)
    assert r.status_code == 409 and r.json()["detail"]["needs_without_drawing"] is True
    assert client.post(f"/drafts/{did}/approve", json={"without_drawing": True}, headers=U).status_code == 422
    r = client.post(f"/drafts/{did}/approve",
                    json={"without_drawing": True,
                          "waiver_reason": "Shop will machine and inspect directly from the approved STEP model"},
                    headers=U)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["status"] == "approved" and v["release_without_drawing"] is True
    assert v["drawing_waiver"]["waived_by"] == "j.engineer"
    assert v["decisions"]["count"] == 0
    assert audit(client, did, "release_without_drawing")[0]["actor"] == "j.engineer"
    job = client.post(f"/drafts/{did}/release", json={}, headers=U).json()["job_id"]
    res = client.get(f"/jobs/{job}", headers=U).json()
    assert res["state"] == "done", res
    assert any(w.startswith("drawing:") for w in res["result"]["warnings"])


def test_checker_that_cannot_run_is_not_a_pass(tmp_path):
    client, _, _ = make_client(tmp_path, checker=lambda d: {"ok": None, "error": "no sheet"})
    with client:
        did = ready(client, tmp_path)
        assert client.post(f"/drafts/{did}/approve", json={}, headers=U).status_code == 409


def test_passing_drawing_approves_without_the_choice(ok, tmp_path):
    client, _, _ = ok
    did = ready(client, tmp_path)
    v = client.get(f"/drafts/{did}", headers=U).json()
    assert v["decisions"]["count"] == 0 and v["approval_void"] is None
    v = client.post(f"/drafts/{did}/approve", json={}, headers=U).json()
    assert v["status"] == "approved" and v["release_without_drawing"] is False


def test_redrawn_sheet_voids_the_approval(ok, tmp_path):
    client, svc, _ = ok
    did = ready(client, tmp_path)
    assert client.post(f"/drafts/{did}/approve", json={}, headers=U).status_code == 200
    Path(svc.store.get_draft(did).drawing.svg_path).write_text("svg re-drafted after approval")
    v = client.get(f"/drafts/{did}", headers=U).json()
    assert v["status"] == "in_review" and v["approved_by"] is None
    assert v["approval_void"]["approved_by"] == "j.engineer" and v["approval_void"]["approved_at"]
    assert "drawing files changed" in v["approval_void"]["reason"]
    row = next(r for r in client.get("/drafts", headers=U).json()["drafts"] if r["id"] == did)
    assert row["status"] == "in_review"
    r = client.post(f"/drafts/{did}/release", json={}, headers=U)
    assert r.status_code == 409 and "no longer holds" in r.json()["detail"]
    # approving again first records the void, then signs the new sheet
    assert client.post(f"/drafts/{did}/approve", json={}, headers=U).status_code == 200
    assert audit(client, did, "approval_revoked")[-1]["reason"] == "drawing files changed since it was approved"
    assert client.post(f"/drafts/{did}/release", json={}, headers=U).status_code == 202


def test_out_of_band_redraft_voids_the_approval(ok, tmp_path):
    client, svc, _ = ok
    did = ready(client, tmp_path)
    assert client.post(f"/drafts/{did}/approve", json={}, headers=U).status_code == 200
    d = svc.store.get_draft(did)
    ops = [o.model_copy(update={"setup_min": 75}) if o.seq == 20 else o for o in d.routing.operations]
    svc.store.save_draft(d.model_copy(update={"routing": d.routing.model_copy(update={"operations": ops})}))
    v = client.get(f"/drafts/{did}", headers=U).json()
    assert v["status"] == "in_review" and v["approval"] is None
    assert v["approval_void"]["reason"] == "draft changed since it was approved"


def _routing_asking_for_passivate(part, geo, shop, history=None):
    r = draft_routing(part, geo, shop, history)
    if part.finish and "passivate" in part.finish.lower():
        r = r.model_copy(update={"questions": r.questions + [
            f"Finish '{part.finish}' is not a process this shop routes; add the operation manually."]})
    return r


def test_manual_operation_question_gates_approval(tmp_path):
    client, svc, _ = make_client(tmp_path, stages=fake_stages(draft_routing=_routing_asking_for_passivate))
    with client:
        did = upload(client, tmp_path, material="6061-T6", quantity="25", finish="Passivate per ASTM A967")
        client.patch(f"/drafts/{did}/routing/operations/20", json={"setup_min": 60}, headers=U)
        v = client.patch(f"/drafts/{did}/inspection/C002", json={"plus": 0.3}, headers=U).json()
        assert v["missing_operations"] == ["Passivate per ASTM A967"]
        r = client.post(f"/drafts/{did}/approve", json={}, headers=U)
        assert r.status_code == 409
        assert r.json()["detail"]["missing_operations"] == ["Passivate per ASTM A967"]
        # an unrelated answer does not close it
        v = client.post(f"/drafts/{did}/answers", json={"answers": {"quantity": 50}}, headers=U).json()
        assert v["missing_operations"] == ["Passivate per ASTM A967"] and not audit(client, did, "question_closed")
        # correcting the finish closes it, and the history says no operation was added
        v = client.post(f"/drafts/{did}/answers", json={"answers": {"finish": "As machined"}}, headers=U).json()
        assert v["missing_operations"] == [] and v["routing"]["questions"] == []
        closed = audit(client, did, "question_closed")
        assert len(closed) == 1 and "no operation was added" in closed[0]["reason"]


def test_manual_operation_present_in_routing_is_covered(ok, tmp_path):
    from mfgr.api.service import missing_operations

    _, svc, _ = ok
    client = ok[0]
    did = ready(client, tmp_path)
    d = svc.store.get_draft(did)
    q = "Finish 'Passivate per ASTM A967' is not a process this shop routes; add the operation manually."
    d = d.model_copy(update={"routing": d.routing.model_copy(update={"questions": [q]})})
    assert missing_operations(d) == ["Passivate per ASTM A967"]
    op = d.routing.operations[-1].model_copy(update={"seq": 40, "description": "Passivate (outside)"})
    d = d.model_copy(update={"routing": d.routing.model_copy(update={"operations": [*d.routing.operations, op]})})
    assert missing_operations(d) == []


def test_released_only_with_carbon_ids(ok, tmp_path):
    from mfgr.model import ReleaseResult

    client, svc, _ = ok
    did = ready(client, tmp_path)
    client.post(f"/drafts/{did}/approve", json={}, headers=U)
    svc.release_impl = lambda d, backend: ReleaseResult(draft_id=d.id, ok=True)
    job = client.post(f"/drafts/{did}/release", json={}, headers=U).json()["job_id"]
    res = client.get(f"/jobs/{job}", headers=U).json()
    assert res["state"] == "failed" and "no part or make-method id" in res["error"]
    v = client.get(f"/drafts/{did}", headers=U).json()
    assert v["status"] == "failed" and v["release"] is None


def test_released_view_shows_carbon_ids_and_link(ok, tmp_path):
    client, svc, _ = ok
    svc.carbon.app_url = "http://carbon.test"
    did = ready(client, tmp_path)
    client.post(f"/drafts/{did}/approve", json={}, headers=U)
    job = client.post(f"/drafts/{did}/release", json={}, headers=U).json()["job_id"]
    assert client.get(f"/jobs/{job}", headers=U).json()["state"] == "done"
    rel = client.get(f"/drafts/{did}", headers=U).json()["release"]
    assert rel["carbon_item_id"] and rel["carbon_make_method_id"] and rel["requested_by"] == "j.engineer"
    assert rel["part_url"] == f"http://carbon.test/x/part/{rel['carbon_item_id']}"


def test_edit_after_approval_reports_the_void(ok, tmp_path):
    client, _, _ = ok
    did = ready(client, tmp_path)
    appr = client.post(f"/drafts/{did}/approve", json={}, headers=U).json()
    r = client.post(f"/drafts/{did}/answers", json={"answers": {"quantity": 50}}, headers=U)
    v = r.json()
    assert v["status"] == "in_review"
    assert v["approval_void"]["approved_by"] == "j.engineer"
    assert v["approval_void"]["approved_at"] == appr["approved_at"]
