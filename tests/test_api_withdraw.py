"""An unreleased draft can be withdrawn (audited, with a reason); a released one never."""

import pytest

from api_fakes import make_client, upload

U = {"X-User": "j.engineer"}


@pytest.fixture
def ctx(tmp_path):
    client, svc, backend = make_client(tmp_path)
    with client:
        yield client, svc, backend


def _release(client, did):
    did = client.post(f"/drafts/{did}/answers", json={"answers": {"material": "6061-T6", "quantity": 25}},
                      headers=U).json()["id"]
    flagged = [f["ref"] for f in client.get(f"/drafts/{did}").json()["flags"]]
    r = client.post(f"/drafts/{did}/approve", json={"user": "j.engineer", "accept": [
        {"ref": ref, "reason": "as drafted for the test"} for ref in flagged]})
    assert r.status_code == 200, r.text
    assert client.post(f"/drafts/{did}/release", json={"user": "j.engineer"}).status_code == 202
    return did


def test_withdraw_an_unreleased_duplicate(ctx, tmp_path):
    client, svc, _ = ctx
    keep, dup = upload(client, tmp_path), upload(client, tmp_path)
    r = client.post(f"/drafts/{dup}/withdraw", json={"reason": "dup"}, headers=U)
    assert r.status_code in (400, 422)
    r = client.post(f"/drafts/{dup}/withdraw", json={"reason": "duplicate upload of the same part"}, headers=U)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "withdrawn"
    assert client.get(f"/drafts/{dup}").json()["status"] == "withdrawn"
    audit = [a for a in client.get(f"/drafts/{dup}/audit").json()["audit"] if a["action"] == "withdraw"]
    assert audit and audit[0]["reason"] == "duplicate upload of the same part" and audit[0]["actor"] == "j.engineer"
    ids = [d["id"] for d in client.get("/drafts").json()["drafts"]]
    assert keep in ids and dup not in ids  # the default list leaves it out
    assert dup in [d["id"] for d in client.get("/drafts?status=withdrawn").json()["drafts"]]
    r = client.post(f"/drafts/{dup}/answers", json={"answers": {"material": "6061-T6"}}, headers=U)
    assert r.status_code == 409  # a withdrawn draft takes no more edits
    assert client.post(f"/drafts/{dup}/release", json={"user": "j.engineer"}).status_code == 409


def test_a_released_draft_is_never_withdrawn(ctx, tmp_path):
    client, svc, _ = ctx
    did = _release(client, upload(client, tmp_path))
    r = client.post(f"/drafts/{did}/withdraw", json={"reason": "no longer wanted on the floor"}, headers=U)
    assert r.status_code == 409 and "never withdrawn" in r.text
    assert client.get(f"/drafts/{did}").json()["status"] == "released"
