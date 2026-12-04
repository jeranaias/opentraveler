"""GET /drafts/{id}/exports/{kind}: FAI, traveler, QIF and quote over the API."""

import io

import pytest

from api_fakes import make_client, upload


@pytest.fixture
def ctx(tmp_path):
    client, svc, backend = make_client(tmp_path)
    with client:
        yield client, svc


def test_exports_over_api(ctx, tmp_path):
    client, _ = ctx
    did = upload(client, tmp_path, material="6061-T6", quantity="25")
    r = client.get(f"/drafts/{did}/exports/traveler?units=in")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf" and r.content[:5] == b"%PDF-"
    r = client.get(f"/api/drafts/{did}/exports/fai")
    assert r.status_code == 200 and r.content[:2] == b"PK"  # xlsx is a zip
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(r.content))
    assert "NOT APPROVED" in str(wb["Form 3"]["A2"].value)  # draft not approved yet
    r = client.get(f"/drafts/{did}/exports/qif")
    assert r.status_code == 200 and b"QIFDocument" in r.content
    r = client.get(f"/drafts/{did}/exports/quote")
    assert r.status_code == 200 and r.text.startswith("seq,work_center")


def test_exports_bad_kind_and_units(ctx, tmp_path):
    client, _ = ctx
    did = upload(client, tmp_path)
    assert client.get(f"/drafts/{did}/exports/nope").status_code == 404
    assert client.get(f"/drafts/{did}/exports/fai?units=ft").status_code == 422
    assert client.get("/drafts/missing/exports/fai").status_code == 404


def test_exports_are_audited_and_print_controlled(ctx, tmp_path):
    client, svc = ctx
    did = upload(client, tmp_path)
    # GET is strictly read-only (0 SQLite audit writes)
    r_get = client.get(f"/drafts/{did}/exports/fai?units=in", headers={"X-User": "q.insp"})
    assert r_get.status_code == 200
    assert [a for a in client.get(f"/drafts/{did}/audit").json()["audit"] if a["action"] == "export"] == []
    # POST persists and audits the export
    r = client.post(f"/drafts/{did}/exports/fai?units=in", headers={"X-User": "q.insp"})
    assert r.status_code == 200
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(r.content))
    exported = [row for row in wb["Form 1"].iter_rows(values_only=True) if row[0] == "Exported"]
    assert exported and exported[0][1].endswith("by q.insp")
    rows = [a for a in client.get(f"/drafts/{did}/audit").json()["audit"] if a["action"] == "export"]
    assert len(rows) == 1
    a = rows[0]
    assert a["actor"] == "q.insp" and a["field"] == "fai"
    assert a["new"]["units"] == "in" and len(a["new"]["sha256"]) == 64 and a["new"]["superseded_by"] is None
    assert a["auth"]["mode"] == "local"


def test_superseded_draft_exports_marked(ctx, tmp_path):
    client, svc = ctx
    did = upload(client, tmp_path)
    new = svc.store.new_revision(svc.store.get_draft(did), "j.engineer")
    r = client.post(f"/drafts/{did}/exports/fai", headers={"X-User": "q.insp"})
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(r.content))
    assert str(wb["Form 3"]["A2"].value).startswith(f"SUPERSEDED by {new.id}")
    r = client.post(f"/drafts/{did}/exports/traveler", headers={"X-User": "q.insp"})
    assert r.status_code == 200 and r.content[:5] == b"%PDF-"
    rows = [a for a in client.get(f"/drafts/{did}/audit").json()["audit"] if a["action"] == "export"]
    assert [a["new"]["superseded_by"] for a in rows] == [new.id, new.id]
