"""Print requirements at upload: a meta.json alongside the STEP and/or requirement rows
and notes on the form reach the PartInput the pipeline drafts from."""

import json

import pytest

from api_fakes import STEP_BYTES, make_client

U = {"X-User": "j.engineer"}
META = {
    "part_number": "ARM-7", "revision": "B", "description": "Arm", "material": "AL6061-T6",
    "quantity": 12, "finish": "Clear anodize",
    "tolerances": [
        {"feature": "Bearing seat dia", "nominal": 47.0, "plus": 0.025, "minus": 0.0, "critical": True, "note": "H7"},
        {"feature": "Overall length", "nominal": 120.0, "plus": 0.2, "minus": 0.2},
    ],
    "notes": ["Datum A = bearing seat bore", "Break all sharp edges 0.2 max"],
}


@pytest.fixture
def client(tmp_path):
    c, _, _ = make_client(tmp_path)
    with c:
        yield c


def post(client, data=None, meta=None):
    files = {"file": ("arm.step", STEP_BYTES, "application/step")}
    if meta is not None:
        files["meta"] = ("arm.meta.json", meta if isinstance(meta, bytes) else json.dumps(meta).encode(), "application/json")
    return client.post("/parts", data=data or {}, files=files, headers=U)


def test_meta_file_fills_the_part(client):
    r = post(client, meta=META)
    assert r.status_code == 202, r.text
    d = client.get(f"/drafts/{r.json()['draft_id']}", headers=U).json()
    p = d["part"]
    assert (p["part_number"], p["revision"], p["material"], p["quantity"], p["finish"]) == \
        ("ARM-7", "B", "AL6061-T6", 12, "Clear anodize")
    assert [q["feature"] for q in p["requirements"]] == ["Bearing seat dia", "Overall length"]
    seat = p["requirements"][0]
    assert seat["critical"] is True and seat["note"] == "H7" and seat["plus"] == 0.025
    assert p["notes"] == META["notes"]


def test_form_rows_and_notes_override_and_add(client):
    rows = [{"feature": "overall length", "nominal": 120, "plus": 0.1, "minus": 0.1},
            {"feature": "Pilot bore dia", "nominal": 30, "plus": 0.021, "minus": 0, "critical": True}]
    r = post(client, data={"part_number": "ARM-8", "finish": "Black anodize", "requirements": json.dumps(rows),
                           "notes": "Datum B = pilot bore\n\nWeld all around"}, meta=META)
    assert r.status_code == 202, r.text
    p = client.get(f"/drafts/{r.json()['draft_id']}", headers=U).json()["part"]
    assert p["part_number"] == "ARM-8" and p["finish"] == "Black anodize"  # form wins over the meta
    reqs = {q["feature"]: q for q in p["requirements"]}
    assert set(reqs) == {"Bearing seat dia", "overall length", "Pilot bore dia"}
    assert reqs["overall length"]["plus"] == 0.1
    assert p["notes"][-2:] == ["Datum B = pilot bore", "Weld all around"]


def test_form_only_finish_and_notes_json(client):
    r = post(client, data={"description": "Plate", "finish": "Passivate", "notes": json.dumps(["Datum A = bottom face"])})
    assert r.status_code == 202, r.text
    p = client.get(f"/drafts/{r.json()['draft_id']}", headers=U).json()["part"]
    assert p["finish"] == "Passivate" and p["notes"] == ["Datum A = bottom face"] and p["requirements"] == []


@pytest.mark.parametrize("data,meta,msg", [
    ({"requirements": "not json"}, None, "JSON list"),
    ({"requirements": json.dumps({"feature": "x"})}, None, "JSON list"),
    ({"requirements": json.dumps([{"nominal": 3}])}, None, "feature name"),
    ({"requirements": json.dumps([{"feature": "Bore", "nominal": "abc"}])}, None, "must be a number"),
    ({"requirements": json.dumps([{"feature": "Bore", "nominal": 3, "plus": -0.1}])}, None, "positive"),
    ({}, b"{not json", "not valid JSON"),
    ({}, b"[1, 2]", "JSON object"),
])
def test_bad_requirements_are_refused(client, data, meta, msg):
    r = post(client, data=data, meta=meta)
    assert r.status_code == 422 and msg in r.text, r.text
