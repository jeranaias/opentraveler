"""Strict release order (opt-in): an item that declares ``release_after`` is released only once those
part numbers are released, e.g. the fixtures before the assembly that uses them."""

import pytest
from fastapi.testclient import TestClient

from api_fakes import fake_stages, make_client, passing_checker, upload
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly import example

U = {"X-User": "j.engineer"}


def _approve(client, did):
    did = client.post(f"/drafts/{did}/answers", json={"answers": {"material": "6061-T6", "quantity": 5}},
                      headers=U).json()["id"]
    flagged = [f["ref"] for f in client.get(f"/drafts/{did}").json()["flags"]]
    r = client.post(f"/drafts/{did}/approve", json={"user": "j.engineer", "accept": [
        {"ref": ref, "reason": "as drafted for the test"} for ref in flagged]})
    assert r.status_code == 200, r.text
    return did


def test_a_part_waits_for_the_parts_it_is_released_after(tmp_path):
    client, svc, _ = make_client(tmp_path)
    with client:
        jig = _approve(client, upload(client, tmp_path, part_number="JIG-1"))
        part = _approve(client, upload(client, tmp_path, part_number="BRK-200", release_after="JIG-1"))
        assert svc.store.get_draft(part).part.release_after == ["JIG-1"]
        r = client.post(f"/drafts/{part}/release", json={"user": "j.engineer"})
        assert r.status_code == 409 and "release JIG-1 first" in r.text
        assert client.post(f"/drafts/{jig}/release", json={"user": "j.engineer"}).status_code == 202
        assert client.post(f"/drafts/{part}/release", json={"user": "j.engineer"}).status_code == 202


@pytest.fixture
def asm_ctx(tmp_path):
    files = example.write(tmp_path / "ex")
    shop = example.shop()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=fake_stages(shop=lambda: shop), carbon=CarbonConfig(backend="mock"),
                  backend_factory=lambda cfg: InMemoryBackend(), release_impl=basic_release,
                  drawing_checker=passing_checker, use_pool=False)
    with TestClient(create_app(svc, web_dist=False)) as client:
        yield client, files


def test_an_assembly_waits_for_its_fixtures(asm_ctx, tmp_path):
    client, files = asm_ctx
    up = [("bom", ("bom.csv", files["bom"].read_bytes(), "text/csv")),
          ("sequence", ("sequence.json", files["sequence"].read_bytes(), "application/json"))]
    for p in sorted(files["meshes"].glob("*.glb")):
        up.append(("meshes", (p.name, p.read_bytes(), "model/gltf-binary")))
    r = client.post("/assemblies", files=up, data={"project": "Example", "user": "j.engineer",
                                                   "release_after": "fixtures"})
    assert r.status_code == 201, r.text
    aid, fixtures = r.json()["id"], ["EX-FLOOR-830", "EX-JIG-800", "EX-MAT-820"]
    assert client.post(f"/assemblies/{aid}/approve", json={"user": "j.engineer"}).status_code == 200
    r = client.post(f"/assemblies/{aid}/release", json={"user": "j.engineer"})
    assert r.status_code == 409 and all(pn in r.text for pn in fixtures), r.text
    for pn in fixtures:
        did = _approve(client, upload(client, tmp_path, part_number=pn, description=f"Fixture {pn}"))
        assert client.post(f"/drafts/{did}/release", json={"user": "j.engineer"}).status_code == 202
    r = client.post(f"/assemblies/{aid}/release", json={"user": "j.engineer"})
    assert r.status_code == 202, r.text
