"""Decisions across parts: confirmations confirmed before approval, bulk confirm, review rules."""

import pytest

from api_fakes import make_client, upload

U = {"X-User": "j.engineer"}
GENERAL = "General tolerance block applies to 3 line(s): confirm the shop's general tolerances hold for them."


@pytest.fixture
def ctx(tmp_path):
    client, svc, backend = make_client(tmp_path)
    with client:
        yield client, svc, backend


def audit(client, did, action=None):
    return [a for a in client.get(f"/drafts/{did}/audit", headers=U).json()["audit"]
            if action is None or a["action"] == action]


def refs(client, did):
    return [f["ref"] for f in client.get(f"/drafts/{did}", headers=U).json()["flags"]]


def with_confirmation(svc, did, text=GENERAL):
    d = svc.store.get_draft(did)
    svc.store.save_draft(d.model_copy(update={"inspection": d.inspection.model_copy(update={"confirmations": [text]})}))


def test_estimate_gap_rule_confirms_covered_lines_only(ctx, tmp_path):
    client, _, _ = ctx
    did = upload(client, tmp_path, material="6061-T6", quantity="25")
    assert "op:20" in refs(client, did)  # "time estimates disagree by 40%"
    r = client.post("/shop/review-rules", json={"cause": "estimate_gap", "max_gap_pct": 30}, headers=U)
    assert r.status_code == 200 and r.json()["applied"] == []
    r = client.post("/shop/review-rules", json={"cause": "estimate_gap", "max_gap_pct": 50, "reason": "shop standard"},
                    headers=U)
    assert r.status_code == 200, r.text
    rule = r.json()["rule"]
    assert rule["created_by"] == "j.engineer" and rule["created_at"]
    assert r.json()["applied"] == [{"draft_id": did, "refs": ["op:20"]}]
    v = client.get(f"/drafts/{did}", headers=U).json()
    op = next(o for o in v["routing"]["operations"] if o["seq"] == 20)
    note = f"auto-confirmed by rule {rule['name']} (set by j.engineer {rule['created_at'][:10]})"
    assert op["confidence"]["ready"] is True and op["confidence"]["reasons"] == [note]
    row = [a for a in audit(client, did, "confirm") if a["field"].startswith("routing.operations[20]")][-1]
    assert row["actor"] == "system" and row["reason"] == note
    # C002 ("default tolerance, no PMI") is print data: no rule covers it
    assert "char:C002" in refs(client, did)
    # the rule is in the shop file, with who and when
    rules = client.get("/shop/review-rules", headers=U).json()["rules"]
    assert [x["max_gap_pct"] for x in rules] == [30, 50]
    assert client.get("/shop", headers=U).json()["shop"]["review_rules"][1]["id"] == rule["id"]


def test_rules_never_cover_other_kinds(ctx):
    client, _, _ = ctx
    for cause in ("drawing", "approval", "print", "checks_failed", ""):
        assert client.post("/shop/review-rules", json={"cause": cause}, headers=U).status_code == 422
    assert client.post("/shop/review-rules", json={"cause": "estimate_gap"}, headers=U).status_code == 422


def test_new_draft_gets_the_rules(ctx, tmp_path):
    client, _, _ = ctx
    client.post("/shop/review-rules", json={"cause": "estimate_gap", "max_gap_pct": 45}, headers=U)
    did = upload(client, tmp_path, material="6061-T6", quantity="25")
    assert "op:20" not in refs(client, did)
    assert client.get(f"/drafts/{did}", headers=U).json()["status"] == "in_review"


def test_general_tolerance_rule_and_approval_signs_it(ctx, tmp_path):
    client, svc, _ = ctx
    did = upload(client, tmp_path, material="6061-T6", quantity="25")
    with_confirmation(svc, did)
    assert "confirm:0" in refs(client, did)
    r = client.post("/shop/review-rules", json={"cause": "general_tolerance"}, headers=U)
    assert {"draft_id": did, "refs": ["confirm:0"]} in r.json()["applied"]
    assert "confirm:0" not in refs(client, did)
    assert client.get(f"/drafts/{did}", headers=U).json()["decisions"]["confirmations"] == 0
    client.patch(f"/drafts/{did}/routing/operations/20", json={"setup_min": 60}, headers=U)
    client.patch(f"/drafts/{did}/inspection/C002", json={"plus": 0.3}, headers=U)
    v = client.post(f"/drafts/{did}/approve", json={}, headers=U)
    assert v.status_code == 200, v.text
    acc = v.json()["approval"]["accepted"]
    pre = next(a for a in acc if a["ref"] == "confirm:0")
    assert pre["by"] == "system" and pre["rule"] == r.json()["rule"]["id"] and "auto-confirmed by rule" in pre["reason"]


def test_confirm_a_confirmation_needs_a_reason(ctx, tmp_path):
    client, svc, _ = ctx
    did = upload(client, tmp_path, material="6061-T6", quantity="25")
    with_confirmation(svc, did)
    assert client.post(f"/drafts/{did}/confirmations/0", json={}, headers=U).status_code == 422
    assert client.post(f"/drafts/{did}/confirmations/5", json={"reason": "checked the block"}, headers=U).status_code == 404
    r = client.post(f"/drafts/{did}/confirmations/0", json={"reason": "title block is ISO 2768-m"}, headers=U)
    assert r.status_code == 200, r.text
    assert "confirm:0" not in refs(client, did)
    row = audit(client, did, "confirm")[-1]
    assert row["field"] == "confirmations[0]" and row["actor"] == "j.engineer" and row["reason"] == "title block is ISO 2768-m"


def test_bulk_confirm_records_each_line_and_refuses_what_it_must(ctx, tmp_path):
    client, svc, _ = ctx
    a = upload(client, tmp_path, material="6061-T6", quantity="25")
    b = upload(client, tmp_path, name="b.step", part_number="BRK-200", material="6061-T6", quantity="25")
    d = svc.store.get_draft(b)
    chars = [c.model_copy(update={"critical": True}) if c.id == "C002" else c for c in d.inspection.characteristics]
    svc.store.save_draft(d.model_copy(update={"inspection": d.inspection.model_copy(update={"characteristics": chars})}))
    items = [{"draft_id": a, "ref": "op:20"}, {"draft_id": b, "ref": "op:20"}, {"draft_id": b, "ref": "char:C002"},
             {"draft_id": a, "ref": "drawing"}, {"draft_id": a, "ref": "question:0"}]
    assert client.post("/decisions/confirm", json={"items": items}, headers=U).status_code == 422  # no reason
    r = client.post("/decisions/confirm", json={"items": items, "reason": "times match the last lot"}, headers=U)
    assert r.status_code == 200, r.text
    res = r.json()["results"]
    assert [x["ok"] for x in res] == [True, True, False, False, False]
    assert "one at a time" in res[2]["error"] and "never confirmed in bulk" in res[3]["error"]
    for did in (a, b):
        assert "op:20" not in refs(client, did)
        row = [x for x in audit(client, did, "confirm") if x["field"].startswith("routing.operations[20]")][-1]
        assert row["reason"] == "times match the last lot" and row["actor"] == "j.engineer"
    assert "char:C002" in refs(client, b)


def test_bulk_confirm_skips_closed_drafts(ctx, tmp_path):
    client, _, _ = ctx
    did = upload(client, tmp_path, material="6061-T6", quantity="25")
    client.patch(f"/drafts/{did}/routing/operations/20", json={"setup_min": 60}, headers=U)
    client.patch(f"/drafts/{did}/inspection/C002", json={"plus": 0.3}, headers=U)
    assert client.post(f"/drafts/{did}/approve", json={}, headers=U).status_code == 200
    r = client.post("/decisions/confirm", json={"items": [{"draft_id": did, "ref": "op:20"}], "reason": "checked it"},
                    headers=U).json()
    assert r["confirmed"] == 0 and "approved" in r["results"][0]["error"]
    assert client.get(f"/drafts/{did}", headers=U).json()["status"] == "approved"


def test_delete_rule(ctx):
    client, _, _ = ctx
    rid = client.post("/shop/review-rules", json={"cause": "no_history"}, headers=U).json()["rule"]["id"]
    assert client.delete(f"/shop/review-rules/{rid}", headers=U).status_code == 200
    assert client.get("/shop/review-rules", headers=U).json()["rules"] == []
    assert client.delete(f"/shop/review-rules/{rid}", headers=U).status_code == 404
    hist = client.get("/shop/history", headers=U).json()["history"]
    assert [h["action"] for h in hist if h["field"] == "review_rules"] == ["review_rule_add", "review_rule_delete"]
