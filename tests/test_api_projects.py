"""Multi-project switcher, sorting/filtering, scoped search, shop usage, and per-project dashboards.

Uses strictly synthetic example fixtures (Atlas Robotics, Boreal Fluidics, Helios Motion).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from api_fakes import make_client, passing_checker, upload  # noqa: E402

U = {"X-User": "j.engineer"}


def _approve_draft(client, did: str, user: str = "j.engineer") -> None:
    h = {"X-User": user}
    assert client.patch(f"/drafts/{did}/routing/operations/20", json={"setup_min": 55}, headers=h).status_code == 200
    assert client.patch(f"/drafts/{did}/inspection/C002", json={"plus": 0.25}, headers=h).status_code == 200
    r = client.post(f"/drafts/{did}/approve", json={"user": user}, headers=h)
    assert r.status_code == 200, r.text


def _import_synthetic_assembly(client, project: str, root: str, desc: str) -> dict:
    bom = (
        "level,part_number,revision,description,qty,unit,kind,make_buy,mass_kg\n"
        f"0,{root},A,{desc},1,ea,assembly,make,\n"
        f"1,{root}-FRAME,A,Main frame,1,ea,part,make,1.2\n"
        f"1,{root}-PLATE,A,Mounting plate,2,ea,part,make,0.35\n"
    ).encode("utf-8")
    seq = json.dumps({
        "steps": [
            {"seq": 10, "title": "Base frame on bench", "kind": "bench", "parts": [f"{root}-FRAME"]},
            {"seq": 20, "title": "Fasten mounting plates", "kind": "fasten", "parts": [f"{root}-PLATE"]},
        ],
    }).encode("utf-8")
    r = client.post(
        "/assemblies",
        files={
            "bom": (f"{root}.csv", bom, "text/csv"),
            "sequence": (f"{root}_seq.json", seq, "application/json"),
        },
        data={"project": project, "user": "j.engineer"},
        headers=U,
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def multi_project_ctx(tmp_path):
    client, svc, backend = make_client(tmp_path, checker=passing_checker)
    with client:
        # Atlas Robotics: 2 parts (1 released, 1 drafted) + 1 assembly
        a1 = upload(client, tmp_path, part_number="ATL-BRK-101", material="6061-T6", quantity="10",
                    description="Servo mount bracket", project="Atlas Robotics")
        _approve_draft(client, a1)
        rel_r = client.post(f"/drafts/{a1}/release", json={"user": "j.engineer"}, headers=U)
        assert rel_r.status_code == 202, rel_r.text

        a2 = upload(client, tmp_path, part_number="ATL-HUB-102", material="6061-T6", quantity="4",
                    description="Drive hub flange", project="Atlas Robotics")

        # Boreal Fluidics: 1 approved part + 1 assembly
        b1 = upload(client, tmp_path, part_number="BOR-MAN-201", material="6061-T6", quantity="5",
                    description="Manifold block", project="Boreal Fluidics")
        _approve_draft(client, b1)

        # Helios Motion: 1 drafted part (no assembly)
        h1 = upload(client, tmp_path, part_number="HEL-ARM-301", material="6061-T6", quantity="2",
                    description="Sensor boom arm", project="Helios Motion")

        # Unassigned part
        u1 = upload(client, tmp_path, part_number="GEN-PIN-901", material="6061-T6", quantity="20",
                    description="Locating pin")

        asm_atlas = _import_synthetic_assembly(client, "Atlas Robotics", "ATL-ASM-001", "Atlas drive module")
        asm_boreal = _import_synthetic_assembly(client, "Boreal Fluidics", "BOR-ASM-001", "Boreal pump manifold")

        yield {
            "client": client,
            "svc": svc,
            "ids": {"a1": a1, "a2": a2, "b1": b1, "h1": h1, "u1": u1},
            "asms": {"atlas": asm_atlas, "boreal": asm_boreal},
        }


def test_projects_overview_and_per_project_dashboards(multi_project_ctx):
    c = multi_project_ctx["client"]
    r = c.get("/api/projects", headers=U)
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["count"] == 3
    assert [p["name"] for p in body["projects"]] == ["Atlas Robotics", "Boreal Fluidics", "Helios Motion"]
    assert body["totals"]["parts"]["total"] == 5
    assert body["totals"]["assemblies"]["total"] == 2
    assert body["totals"]["releases"]["released"] == 1
    assert body["unassigned"] == {"parts": 1, "assemblies": 0, "releases": 0}

    by = {p["name"]: p for p in body["projects"]}
    atlas = by["Atlas Robotics"]
    assert atlas["parts"]["total"] == 2
    assert atlas["parts"]["released"] == 1
    assert atlas["parts"]["drafted"] == 1
    assert atlas["drawings"]["total"] == 2
    assert atlas["drawings"]["accepted"] == 2
    assert atlas["assemblies"]["total"] == 1
    assert atlas["assemblies"]["ops"] == len(multi_project_ctx["asms"]["atlas"]["operations"])
    assert atlas["assemblies"]["checks_total"] > 0
    assert atlas["releases"]["released"] == 1
    assert "vmc1" in atlas["shop"]["work_centers"]

    boreal = by["Boreal Fluidics"]
    assert boreal["parts"]["total"] == 1
    assert boreal["parts"]["approved"] == 1
    assert boreal["assemblies"]["total"] == 1

    helios = by["Helios Motion"]
    assert helios["parts"]["total"] == 1
    assert helios["assemblies"]["total"] == 0

    # Sorting & filtering /api/projects
    by_parts = c.get("/api/projects", params={"sort": "parts"}, headers=U).json()
    assert by_parts["projects"][0]["name"] == "Atlas Robotics"

    by_ready = c.get("/api/projects", params={"sort": "readiness"}, headers=U).json()
    assert by_ready["projects"][0]["name"] == "Boreal Fluidics"

    q_hit = c.get("/api/projects", params={"q": "fluid"}, headers=U).json()
    assert [p["name"] for p in q_hit["projects"]] == ["Boreal Fluidics"]

    # Single project dashboard endpoint
    dash = c.get("/api/projects/Atlas Robotics/dashboard", headers=U)
    assert dash.status_code == 200
    assert dash.json()["name"] == "Atlas Robotics"
    assert c.get("/api/projects/NoSuchProject/dashboard", headers=U).status_code == 404


def test_drafts_project_sort_pagination_and_scoped_search(multi_project_ctx):
    c = multi_project_ctx["client"]

    # Project-scoped search
    res = c.get("/api/drafts", params={"project": "Atlas Robotics", "q": "hub"}, headers=U).json()
    assert res["total"] == 1
    assert [d["part_number"] for d in res["drafts"]] == ["ATL-HUB-102"]

    # Cross-project search returns empty when scoped to wrong project
    empty = c.get("/api/drafts", params={"project": "Helios Motion", "q": "hub"}, headers=U).json()
    assert empty["total"] == 0 and empty["drafts"] == []

    # Sort by project with keyset cursor pagination across pages
    seen = []
    cursor = None
    for _ in range(5):
        params = {"limit": 2, "sort": "project"}
        if cursor:
            params["cursor"] = cursor
        page = c.get("/api/drafts", params=params, headers=U).json()
        seen.extend(page["drafts"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 5
    projects_order = [(d.get("project") or "") for d in seen]
    assert projects_order == sorted(projects_order)


def test_assemblies_project_filter_sort_and_scoped_search(multi_project_ctx):
    c = multi_project_ctx["client"]

    only_atlas = c.get("/api/assemblies", params={"project": "Atlas Robotics"}, headers=U).json()
    assert len(only_atlas) == 1
    assert only_atlas[0]["root"] == "ATL-ASM-001"
    assert only_atlas[0]["checks_total"] > 0
    assert isinstance(only_atlas[0]["checks"], list)

    # Scoped search matches MBOM item part number / description
    scoped_hit = c.get("/api/assemblies", params={"project": "Boreal Fluidics", "q": "manifold"}, headers=U).json()
    assert [a["root"] for a in scoped_hit] == ["BOR-ASM-001"]

    scoped_miss = c.get("/api/assemblies", params={"project": "Atlas Robotics", "q": "manifold"}, headers=U).json()
    assert scoped_miss == []

    sorted_proj = c.get("/api/assemblies", params={"sort": "project"}, headers=U).json()
    assert [a["project"] for a in sorted_proj] == ["Atlas Robotics", "Boreal Fluidics"]


def test_releases_and_shop_usage_filter_by_project(multi_project_ctx):
    c = multi_project_ctx["client"]

    # Releases filter by project + CSV export
    atlas_rel = c.get("/api/releases", params={"project": "Atlas Robotics"}, headers=U).json()
    assert len(atlas_rel["releases"]) == 1
    assert atlas_rel["releases"][0]["project"] == "Atlas Robotics"
    assert atlas_rel["releases"][0]["part_number"] == "ATL-BRK-101"

    boreal_rel = c.get("/api/releases", params={"project": "Boreal Fluidics"}, headers=U).json()
    assert boreal_rel["releases"] == []

    csv_r = c.get("/api/releases.csv", params={"project": "Atlas Robotics", "sort": "project"}, headers=U)
    assert csv_r.status_code == 200
    lines = csv_r.text.lstrip("\ufeff").splitlines()
    assert len(lines) == 2 and "Atlas Robotics" in lines[1] and "ATL-BRK-101" in lines[1]

    # Shop usage scoped by project
    all_use = c.get("/api/shop/usage", headers=U).json()
    assert set(all_use["projects"]) == {"Atlas Robotics", "Boreal Fluidics", "Helios Motion"}
    assert "vmc1" in all_use["work_centers"]
    assert all_use["work_centers"]["vmc1"]["count"] >= 5

    atlas_use = c.get("/api/shop/usage", params={"project": "Atlas Robotics"}, headers=U).json()
    assert atlas_use["project"] == "Atlas Robotics"
    assert "vmc1" in atlas_use["work_centers"]
    assert atlas_use["work_centers"]["vmc1"]["project_count"] == 2
    assert "6061-T6" in atlas_use["materials"]

    # Cache invalidates when another draft is approved
    before = c.get("/api/projects/Helios Motion/dashboard", headers=U).json()
    assert before["parts"]["approved"] == 0
    _approve_draft(c, multi_project_ctx["ids"]["h1"])
    after = c.get("/api/projects/Helios Motion/dashboard", headers=U).json()
    assert after["parts"]["approved"] == 1
    assert after["readiness_pct"] > before["readiness_pct"]
