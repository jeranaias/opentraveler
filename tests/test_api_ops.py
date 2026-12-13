"""Release register, Carbon connection status and test, mapping check, people, typed names."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api_fakes import FakeBackend, fake_stages, make_client, upload  # noqa: E402
from mfgr.api import auth, ops  # noqa: E402
from mfgr.api.app import create_app  # noqa: E402
from mfgr.api.auth import AuthConfig, name_problem, parse_roles  # noqa: E402
from mfgr.api.carbon import CarbonConfig, basic_release, redact_dsn, redact_url  # noqa: E402
from mfgr.api.service import Service  # noqa: E402
from mfgr.api.store import Store  # noqa: E402

U = {"X-User": "j.engineer"}


@pytest.fixture
def ctx(tmp_path):
    client, svc, backend = make_client(tmp_path)
    with client:
        yield client, svc, backend


def approved(client, tmp_path, part="BRK-100", user="j.engineer") -> str:
    did = upload(client, tmp_path, part_number=part, material="6061-T6", quantity="10")
    h = {"X-User": user}
    assert client.patch(f"/drafts/{did}/routing/operations/20", json={"setup_min": 60}, headers=h).status_code == 200
    assert client.patch(f"/drafts/{did}/inspection/C002", json={"plus": 0.3}, headers=h).status_code == 200
    r = client.post(f"/drafts/{did}/approve", json={"user": user}, headers=h)
    assert r.status_code == 200, r.text
    return did


def releases(client, **params):
    r = client.get("/releases", params=params, headers=U)
    assert r.status_code == 200, r.text
    return r.json()["releases"]


# ---------- release register ----------

def test_register_empty_without_releases(ctx, tmp_path):
    client, _, _ = ctx
    assert releases(client) == []
    approved(client, tmp_path)  # approved but never released: still no release record
    assert releases(client) == []
    csv = client.get("/releases.csv", headers=U)
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    assert csv.text.lstrip(chr(0xFEFF)).splitlines() == [",".join(ops.CSV_COLUMNS)]


def test_register_records_release_with_approval_and_target(ctx, tmp_path):
    client, svc, _ = ctx
    did = approved(client, tmp_path)
    sha = client.get(f"/drafts/{did}", headers=U).json()["approval"]["content_sha256"]
    r = client.post(f"/drafts/{did}/release", json={"user": "j.engineer"}, headers=U)
    assert r.status_code == 202, r.text
    [rec] = releases(client)
    assert rec["job_id"] == r.json()["job_id"] and rec["draft_id"] == did
    assert (rec["part_number"], rec["part_revision"]) == ("BRK-100", "A")
    assert rec["approved_by"] == "j.engineer" and rec["approval_auth"] == "local"
    assert rec["content_sha256"] == sha and len(sha) == 64
    assert rec["approved_at"] <= rec["requested_at"] <= rec["released_at"]
    assert rec["result"] == "released" and rec["reason"] is None
    assert rec["target"] == {"backend": "mock", "instance": None, "app_url": None, "recorded": True}
    assert rec["carbon"]["item_id"] == "item-1" and rec["carbon"]["make_method_id"] == "mm-item-1"
    assert rec["carbon"]["inspection_plan_id"] == "ip-item-1" and rec["carbon"]["operations"] == 3
    assert rec["links"] == {"part": None, "make_method": None, "inspection_plan": None}  # mock: no Carbon web app
    assert rec["attachments"]["drawing"].startswith("not attached: the mock backend")


def test_register_refused_and_failed_attempts(tmp_path):
    client, svc, backend = make_client(tmp_path, backend=FakeBackend(fail="activate"))
    with client:
        did = upload(client, tmp_path, material="6061-T6", quantity="10")
        r = client.post(f"/drafts/{did}/release", json={"user": "j.engineer"}, headers=U)
        assert r.status_code == 409
        [refused] = releases(client)
        assert refused["result"] == "refused" and refused["job_id"] is None
        assert "only an approved draft" in refused["reason"]
        assert refused["requested_by"] == "j.engineer" and refused["approved_by"] is None
        assert refused["target"]["backend"] == "mock"
        # the refusal is in the append-only audit trail
        acts = [a["action"] for a in client.get(f"/drafts/{did}/audit", headers=U).json()["audit"]]
        assert ops.REFUSED_ACTION in acts

        did2 = approved(client, tmp_path, part="BRK-200")
        assert client.post(f"/drafts/{did2}/release", json={"user": "j.engineer"}, headers=U).status_code == 202
        rows = releases(client)
        assert [x["result"] for x in rows] == ["failed", "refused"]  # newest first
        assert "activate exploded" in rows[0]["reason"] and rows[0]["released_at"] is None
        assert rows[0]["approved_by"] == "j.engineer"

        assert [x["part_number"] for x in releases(client, part="brk-2")] == ["BRK-200"]
        assert [x["result"] for x in releases(client, result="refused")] == ["refused"]
        assert [x["result"] for x in releases(client, approver="J.Engineer")] == ["failed"]
        assert releases(client, approver="nobody") == []
        csv = client.get("/releases.csv", params={"result": "failed"}, headers=U).text.lstrip(chr(0xFEFF))
        lines = csv.splitlines()
        assert len(lines) == 2 and "BRK-200" in lines[1] and "activate exploded" in lines[1]


def test_preflight_refusal_vs_exception():
    assert ops._outcome({"state": "failed", "result": {"ok": False, "calls": 0,
                                                       "error": "routing has open questions: x"}})[0] == "refused"
    assert ops._outcome({"state": "failed", "result": {"ok": False, "calls": 0,
                                                       "error": "ensure_shop: ConnectError: refused"}})[0] == "failed"
    assert ops._outcome({"state": "failed", "error": "server restarted during release", "result": None})[0] == "failed"
    assert ops._outcome({"state": "running", "result": None})[0] == "in_progress"


def test_attachments_from_result():
    docs = {"P1_revA_drawing.pdf": 1200, "P1_revA_drawing.dxf": 800, "P1_revA_model.step": 5000}
    a = ops._attachments({"documents": docs, "warnings": []}, "http", {}, "done")
    assert a["drawing"] == "attached" and {f["kind"] for f in a["files"]} == {"STEP", "drawing PDF", "drawing DXF"}
    w = "drawing: not released; the sheet has not passed the checker gate (STEP only)"
    a = ops._attachments({"documents": {"P1_revA_model.step": 5000}, "warnings": [w]}, "http", {}, "done")
    assert a["drawing"] == "drawing withheld: the sheet has not passed the checker gate (STEP only)"
    assert [f["kind"] for f in a["files"]] == ["STEP"]
    a = ops._attachments({"documents": {}, "warnings": ["documents: not attached (no Carbon storage URL/key "
                                                        "configured)"]}, "db", {}, "done")
    assert a["drawing"] == "not attached: not attached (no Carbon storage URL/key configured)"


def test_csv_cells_cannot_run_as_formulas():
    assert ops._cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and ops._cell("@x") == "'@x"
    assert ops._cell("-1") == "'-1" and ops._cell("plain") == "plain" and ops._cell(None) == ""


# ---------- connection ----------

SECRET_URL = "https://svc:hunter2@carbon.example.com:8443/base/?token=abc#frag"


def test_redaction_helpers():
    assert redact_url(SECRET_URL) == "https://carbon.example.com:8443/base"
    assert redact_dsn("postgresql://u:pw@db.local:5432/carbon") == "postgresql://db.local:5432/carbon"
    assert redact_dsn("host=db.local port=5432 dbname=carbon user=u password='p w'") == \
        "postgresql://db.local:5432/carbon"


def test_connection_status_redacts_secrets(tmp_path):
    cfg = CarbonConfig(backend="http", api_url=SECRET_URL, api_key="crbn_live_secretkey",
                       db_url="postgresql://u:dbpass@db.local/c")
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data", stages=fake_stages(),
                  carbon=cfg, backend_factory=lambda c: FakeBackend(), release_impl=basic_release)
    with TestClient(create_app(svc, web_dist=False)) as client:
        r = client.get("/settings/connection", headers=U)
        assert r.status_code == 200
        body = r.json()
        c = body["carbon"]
        assert c["backend"] == "http" and c["instance"] == "https://carbon.example.com:8443/base"
        assert c["api_key_set"] is True and c["db_url_set"] is True and c["is_mock"] is False
        assert body["onshape"]["planned"] is True and body["onshape"]["enabled"] is False
        assert body["shop"]["configured"] is True and body["shop"]["work_centers"] == 4
        health = client.get("/health").text
        for text in (r.text, health):
            for secret in ("hunter2", "crbn_live_secretkey", "token=abc", "svc:", "dbpass", "frag"):
                assert secret not in text


def test_connection_test_against_carbon_mock(tmp_path):
    from testbench.carbon_mock.app import MockConfig
    from testbench.carbon_mock.server import serve

    with serve(MockConfig(window_s=1.0)) as srv:
        cfg = CarbonConfig(backend="http", api_url=srv.url, api_key=srv.key)
        svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data", stages=fake_stages(),
                      carbon=cfg)
        listed = ops.carbon_work_centers(svc.backend_factory(cfg))
        with TestClient(create_app(svc, web_dist=False)) as client:
            r = client.post("/settings/connection/test", headers=U)
            assert r.status_code == 200, r.text
            t = r.json()
            assert t["ok"] is True and t["backend"] == "http" and t["work_centers"] == len(listed)
            assert srv.key not in r.text
            assert client.get("/settings/connection", headers=U).json()["last_test"]["ok"] is True
            m = client.post("/settings/connection/mapping", headers=U).json()
            assert m["ok"] is True and m["carbon_checked"] is True
            assert [w["id"] for w in m["work_centers"]] == ["saw1", "vmc1", "vmc2", "qc1"]
            assert m["unmapped"]["work_centers"] == ["saw1", "vmc1", "vmc2", "qc1"]  # no mapping file
            assert m["unmapped"]["materials"] == ["6061-T6"]
            assert m["tools_checked"] is True and m["tools"] == [] and m["unmapped"]["tools"] == []

    # a wrong key: the test fails and the key is not echoed back
    with serve(MockConfig(window_s=1.0)) as srv:
        cfg = CarbonConfig(backend="http", api_url=srv.url, api_key="crbn_wrong_key_zzz")
        svc = Service(store=Store(tmp_path / "db2.sqlite3"), data_dir=tmp_path / "data2", stages=fake_stages(),
                      carbon=cfg)
        with TestClient(create_app(svc, web_dist=False)) as client:
            r = client.post("/settings/connection/test", headers=U)
            assert r.json()["ok"] is False and r.json()["error"]
            assert "crbn_wrong_key_zzz" not in r.text


def test_connection_test_mock_backend_is_not_a_carbon(ctx):
    client, _, _ = ctx
    t = client.post("/settings/connection/test", headers=U).json()
    assert t["ok"] is False and t["mock"] is True and "CARBON_BACKEND" in t["message"]


def test_mapping_lists_mapped_and_unmapped(ctx, tmp_path, monkeypatch):
    client, _, _ = ctx
    p = tmp_path / "mapping.json"
    p.write_text(json.dumps({"work_centers": {"vmc1": "wc_abc"}, "materials": {"6061-T6": "AL-PLATE"},
                             "tools": {"drill_6.80": "DR-6.8"}}))
    monkeypatch.setenv("MFGR_CARBON_MAPPING", str(p))
    m = client.post("/settings/connection/mapping", headers=U).json()
    by = {w["id"]: w for w in m["work_centers"]}
    assert by["vmc1"]["carbon_id"] == "wc_abc" and by["vmc1"]["mapped"] is True
    assert by["vmc1"]["in_carbon"] is None  # mock backend: not checked against a Carbon
    assert m["unmapped"] == {"work_centers": ["saw1", "vmc2", "qc1"], "materials": [], "tools": []}
    # a routing tool key mapped in the file is listed with the tool it names
    assert m["tools"] == [{"id": "drill_6.80", "name": "Drill Ø6.8", "kind": "drill", "diameter_mm": 6.8,
                           "carbon_item": "DR-6.8", "mapped": True, "mapped_by": "mapping file", "in_carbon": None}]
    assert m["materials"] == [{"code": "6061-T6", "name": "Al 6061-T6", "carbon_id": "AL-PLATE", "mapped": True}]


# ---------- people and typed names ----------

def test_people_local_mode(ctx, tmp_path):
    client, _, _ = ctx
    approved(client, tmp_path)
    p = client.get("/settings/people", headers=U).json()
    assert p["mode"] == "local" and p["label"]
    assert p["configured"] == []
    seen = {s["user"]: s for s in p["seen"]}
    assert seen["j.engineer"]["mode"] == "local" and seen["j.engineer"]["may_approve"] is True
    assert set(seen) == {"j.engineer", "anonymous"}  # the upload without a name is recorded as anonymous


def test_people_proxy_mode(tmp_path):
    auth.configure(AuthConfig(header="X-Forwarded-User", static_roles=parse_roles("rev=reviewer,boss=approver")))
    try:
        client, _, _ = make_client(tmp_path)
        with client:
            assert client.get("/settings/people", headers={"X-Forwarded-User": "rev"}).status_code == 403
            p = client.get("/settings/people", headers={"X-Forwarded-User": "boss"}).json()
            assert p["mode"] == "proxy" and p["header"] == "X-Forwarded-User"
            assert p["roles_source"] == {"kind": "static_map"}
            assert p["configured"] == [{"user": "boss", "roles": ["approver", "reviewer"], "may_approve": True},
                                       {"user": "rev", "roles": ["reviewer"], "may_approve": False}]
            assert client.get("/settings/people").status_code == 401
    finally:
        auth.configure(None)


@pytest.mark.parametrize("name", ["", "   ", "<script>alert(1)</script>", "javascript:alert(1)", "=HYPERLINK(1)",
                                  "@cmd", "-1", "a\nb", "x" * 81, "1234", "Bob\"; DROP"])
def test_approve_refuses_script_like_or_empty_names(ctx, tmp_path, name):
    client, _, _ = ctx
    did = upload(client, tmp_path, material="6061-T6", quantity="10")
    for ref in ("routing/operations/20", "inspection/C002"):
        assert client.patch(f"/drafts/{did}/{ref}", json={"plus": 0.3} if "C002" in ref else {"setup_min": 60},
                            headers=U).status_code == 200
    r = client.post(f"/drafts/{did}/approve", json={"user": name})
    assert r.status_code == 422, (name, r.text)
    assert client.get(f"/drafts/{did}", headers=U).json()["status"] != "approved"


def test_name_rules():
    for ok in ("j.engineer", "Jane O'Neil", "Zoë Müller", "a.b@shop.example", "x", "R2 (QA)"):
        assert name_problem(ok) is None, ok
    for bad in ("", "<b>", "{x}", "=1", "+1", "a\tb", "a\x00b", "a:b"):
        assert name_problem(bad), bad
