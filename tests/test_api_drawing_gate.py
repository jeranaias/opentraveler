"""Approval is bound to the draft and its drawing: the drawing gate, release without drawing, and
approvals voided by a re-draft."""

from pathlib import Path

import pytest

from api_fakes import make_client, upload
from mfgr.api.service import DRAWING_WITHHELD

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


def test_approve_blocked_while_own_checks_fail(ok, tmp_path):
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
    for body in ({}, {"without_drawing": True}):  # no way around the sheet's own checks
        r = client.post(f"/drafts/{did}/approve", json=body, headers=U)
        assert r.status_code == 409
        msg = r.json()["detail"]["message"]
        assert msg.startswith("Drawing checks failed: all characteristics dimensioned") and "regenerate" in msg
    assert client.get(f"/drafts/{did}", headers=U).json()["status"] == "in_review"


def test_checker_gate_needs_release_without_drawing(unchecked, tmp_path):
    client, _, backend = unchecked
    did = ready(client, tmp_path)
    v = client.get(f"/drafts/{did}", headers=U).json()
    assert v["drawing_gate"]["checks_failed"] == [] and v["drawing_gate"]["checker"]["ok"] is False
    assert v["decisions"]["count"] == 1 and v["decisions"]["drawing"] == 1
    r = client.post(f"/drafts/{did}/approve", json={}, headers=U)
    assert r.status_code == 409 and r.json()["detail"]["needs_without_drawing"] is True
    r = client.post(f"/drafts/{did}/approve", json={"without_drawing": True}, headers=U)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["status"] == "approved" and v["release_without_drawing"] is True
    assert v["decisions"]["count"] == 0
    assert audit(client, did, "release_without_drawing")[0]["actor"] == "j.engineer"
    job = client.post(f"/drafts/{did}/release", json={}, headers=U).json()["job_id"]
    res = client.get(f"/jobs/{job}", headers=U).json()
    assert res["state"] == "done", res
    assert DRAWING_WITHHELD in res["result"]["warnings"]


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


def test_edit_after_approval_reports_the_void(ok, tmp_path):
    client, _, _ = ok
    did = ready(client, tmp_path)
    appr = client.post(f"/drafts/{did}/approve", json={}, headers=U).json()
    r = client.post(f"/drafts/{did}/answers", json={"answers": {"quantity": 50}}, headers=U)
    v = r.json()
    assert v["status"] == "in_review"
    assert v["approval_void"]["approved_by"] == "j.engineer"
    assert v["approval_void"]["approved_at"] == appr["approved_at"]
