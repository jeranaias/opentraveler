"""Shop page API: read, validated section saves with an audit row each, stale-page
refusal, CSV round trip, time history, and a shop edit clearing a draft's question on
re-draft through the real routing."""

from __future__ import annotations

from pathlib import Path

import pytest
from api_fakes import fake_stages, make_client, upload
from test_routing_parts import bracket

from mfgr import pipeline

U = {"X-User": "s.planner"}


def analyze(step_path: str, out_dir: str):
    return bracket()[1].model_copy(update={"source_file": step_path})


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.delenv("MFGR_SHOP_CONFIG", raising=False)
    monkeypatch.delenv("MFGR_HISTORY_FILE", raising=False)
    # real routing on a fixed geometry, the shop from the service's shop file
    stages = fake_stages(analyze=analyze, draft_routing=pipeline._draft_routing, shop=pipeline.load_shop,
                         history=pipeline.load_history)
    client, svc, backend = make_client(tmp_path, stages=stages)
    with client:
        yield client, svc, tmp_path


def question_flags(d):
    return [f for f in d["flags"] if f["kind"] == "question"]


def test_get_shop_seeds_the_file(ctx):
    client, svc, tmp = ctx
    r = client.get("/api/shop")
    assert r.status_code == 200, r.text
    b = r.json()
    assert Path(svc.shop_file.path).is_file() and b["file"] == "shop.json"
    assert b["problems"] == [] and len(b["version"]) == 16
    assert {w["id"] for w in b["shop"]["work_centers"]} >= {"VMC-01", "OSP-ANOD"}
    assert "AL6061-T6" in {c["code"] for c in b["meta"]["cutting_classes"]}
    assert client.get("/shop/materials").json()["value"][0]["code"] == "AL6061-T6"
    assert client.get("/shop/nope").status_code == 404


def test_unknown_material_question_links_to_the_shop_and_clears_after_the_edit(ctx):
    client, svc, tmp = ctx
    did = upload(client, tmp, material="Unobtainium 42", quantity="10", finish="none")
    d = client.get(f"/drafts/{did}").json()
    q = next(f for f in question_flags(d) if "not in the shop material list" in f["label"])
    fx = q["shop_fix"]
    assert fx["section"] == "materials" and fx["action"] == "add"
    assert fx["label"] == "Add UNOBTAINIUM-42 to the shop's materials"
    assert fx["href"].startswith("#/shop/materials?add=")

    shop = client.get("/shop").json()
    v0, rows = shop["version"], shop["shop"]["materials"]
    # validation: implausible density and a duplicate code, each on its row and field
    bad = rows + [{**fx["prefill"], "density_g_cm3": 0.16, "machinability": 0.5}, dict(rows[0])]
    r = client.put("/shop/materials", json={"value": bad, "base_version": v0}, headers=U)
    assert r.status_code == 422, r.text
    probs = {(p["row"], p["field"]) for p in r.json()["detail"]["problems"]}
    assert ("UNOBTAINIUM-42", "density_g_cm3") in probs and (rows[0]["code"], "code") in probs
    assert client.get("/shop").json()["version"] == v0  # nothing saved

    new = {**fx["prefill"], "density_g_cm3": 4.5, "machinability": 0.5}
    r = client.put("/shop/materials", json={"value": rows + [new], "base_version": v0, "reason": "new alloy"},
                   headers=U)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["changed"] and b["diff"]["materials"]["added"] == ["UNOBTAINIUM-42"]
    assert [a["draft_id"] for a in b["affected"]] == [did]
    # a second save from the stale page is refused
    r = client.put("/shop/materials", json={"value": rows, "base_version": v0}, headers=U)
    assert r.status_code == 409
    # the audit row: who, when, what
    h = client.get("/shop/history", params={"section": "materials"}).json()["history"]
    assert len(h) == 1 and h[0]["actor"] == "s.planner" and h[0]["action"] == "shop_edit"
    assert h[0]["new"]["diff"]["added"] == ["UNOBTAINIUM-42"] and h[0]["reason"] == "new alloy" and h[0]["at"]

    r = client.post(f"/shop/redraft/{did}", json={}, headers=U)
    assert r.status_code == 200, r.text
    assert any("not in the shop material list" in c for c in r.json()["cleared"])
    d = client.get(f"/drafts/{did}").json()
    assert not any("not in the shop material list" in f["label"] for f in question_flags(d))
    assert client.get(f"/shop/affected", params={"section": "materials"}).json()["affected"] == []
    trail = client.get(f"/drafts/{did}/audit").json()["audit"]
    assert any(a["action"] == "redraft" and a["reason"] == "shop configuration changed" for a in trail)


def test_section_save_without_change_and_bad_payloads(ctx):
    client, svc, tmp = ctx
    s = client.get("/shop").json()
    r = client.put("/shop/drafting", json={"value": s["shop"]["drafting"]}, headers=U)
    assert r.status_code == 200 and r.json()["changed"] is False
    assert client.get("/shop/history").json()["history"] == []
    d = {**s["shop"]["drafting"], "linear": list(reversed(s["shop"]["drafting"]["linear"]))}
    r = client.put("/shop/drafting", json={"value": d}, headers=U)
    assert r.status_code == 422 and all(p["section"] == "drafting" for p in r.json()["detail"]["problems"])
    wcs = s["shop"]["work_centers"]
    wcs[1] = {**wcs[1], "machine_rate_per_hr": 0}
    r = client.put("/shop/work_centers", json={"value": wcs}, headers=U)
    assert r.status_code == 422
    assert {(p["row"], p["field"]) for p in r.json()["detail"]["problems"]} == {(wcs[1]["id"], "machine_rate_per_hr")}
    assert client.put("/shop/work_centers", json={}, headers=U).status_code == 422


def test_csv_export_import_round_trip(ctx):
    client, svc, tmp = ctx
    for sheet in ("work_centers", "materials"):
        r = client.get(f"/shop/export/{sheet}.csv")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
        back = client.post(f"/shop/import/{sheet}", json={"csv": r.text, "mode": "replace"}, headers=U)
        assert back.status_code == 200, back.text
        assert back.json()["changed"] is False
    txt = client.get("/shop/export/materials.csv").text + "NEW-9,New alloy,3.1,0.7,30,,,,\n"
    dry = client.post("/shop/import/materials", json={"csv": txt, "dry_run": True}, headers=U).json()
    assert dry["diff"]["materials"]["added"] == ["NEW-9"]
    assert "NEW-9" not in client.get("/shop/export/materials.csv").text
    r = client.post("/shop/import/materials", json={"csv": "code,name\nX,Y\n"}, headers=U)
    assert r.status_code == 422 and "density_g_cm3" in r.text


def test_time_history_stats_and_import(ctx):
    client, svc, tmp = ctx
    did = upload(client, tmp, material="6061-T6", quantity="10", finish="none")
    d = client.get(f"/drafts/{did}").json()
    th = client.get("/shop/time-history").json()
    assert th["total"] == 0 and all(w["rows"] == 0 for w in th["work_centers"])
    op = d["routing"]["operations"][1]
    hist_fix = [f["shop_fix"] for f in d["flags"] if f.get("shop_fix", {}).get("section") == "time_history"]
    assert hist_fix and hist_fix[0]["action"] == "import"
    csv = ("part_number,revision,op_seq,work_center_id,actual_setup_min,actual_run_min,qty,date\n"
           f"BRK-100,A,{op['seq']},{op['work_center_id']},40,9.5,10,2026-11-01\n"
           "NOPE-1,A,10,SAW-01,5,1,1,2026-11-02\n")
    dry = client.post("/shop/time-history/import", json={"csv": csv, "dry_run": True}, headers=U).json()
    assert dry["imported"] == 1 and len(dry["skipped"]) == 1
    assert client.get("/shop/time-history").json()["total"] == 0
    r = client.post("/shop/time-history/import", json={"csv": csv}, headers=U)
    assert r.status_code == 200, r.text
    th = client.get("/shop/time-history").json()
    row = next(w for w in th["work_centers"] if w["work_center_id"] == op["work_center_id"])
    assert th["total"] == 1 and row["actual"] == 1 and row["calibrated"] is False
    assert svc.history_path.is_file()
    assert client.get("/shop/history", params={"section": "time_history"}).json()["history"][0]["new"]["rows"] == 1


def test_finish_terms_reach_the_carbon_mapping(ctx):
    client, svc, tmp = ctx
    from mfgr.carbon.mapping import CarbonMapping, with_shop

    s = client.get("/shop").json()
    fins = [{**f, "supplier": "Anodiser", "lead_days": 6, "unit_cost": 3.5, "carbon_supplier_process_id": "sp_9"}
            if f["work_center_id"] == "OSP-ANOD" else f for f in s["shop"]["finishes"]]
    r = client.put("/shop/finishes", json={"value": fins, "base_version": s["version"]}, headers=U)
    assert r.status_code == 200, r.text
    m = with_shop(CarbonMapping(), svc.stages.shop())
    assert m.outside["OSP-ANOD"].supplier_process_id == "sp_9" and m.outside["OSP-ANOD"].lead_days == 6
