"""End to end on the synthetic example cart, through the REST API:
import -> draft -> review -> approve -> release (in-memory backend) -> read-back, plus
serials, sign-offs and every document."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api_fakes import fake_stages, passing_checker
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly import example

U = {"X-User": "j.engineer"}


@pytest.fixture
def ctx(tmp_path):
    files = example.write(tmp_path / "ex")
    backend = InMemoryBackend()
    shop = example.shop()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=fake_stages(shop=lambda: shop),
                  carbon=CarbonConfig(backend="mock"), backend_factory=lambda cfg: backend,
                  release_impl=basic_release, drawing_checker=passing_checker)
    with TestClient(create_app(svc, web_dist=False)) as client:
        yield client, files, backend


def _import(client, files, sequence=True):
    up = [("bom", ("bom.csv", files["bom"].read_bytes(), "text/csv"))]
    if sequence:
        up.append(("sequence", ("sequence.json", files["sequence"].read_bytes(), "application/json")))
    for p in sorted(files["meshes"].glob("*.glb")):
        up.append(("meshes", (p.name, p.read_bytes(), "model/gltf-binary")))
    r = client.post("/assemblies", files=up, data={"project": "Example", "user": "j.engineer"})
    assert r.status_code == 201, r.text
    return r.json()


def test_import_with_sequence_is_clean(ctx):
    client, files, _ = ctx
    d = _import(client, files)
    assert d["sequence_source"] == "imported"
    assert [q for q in d["questions"] if q["status"] != "answered"] == []
    assert all(c["ok"] for c in d["checks"] if c["severity"] != "info"), d["checks"]
    consumed = {c["line"] for o in d["operations"] for c in o["consumes"]}
    lines = {ln["id"] for ln in d["mbom"]["lines"] if not ln["phantom"]}
    assert lines <= consumed
    assert {k["partner"] for k in d["kits"]} >= {"Frame cell", "Kit-out cell"}
    assert d["rollup"]["mass"]["kg"] > 0
    assert client.get("/assemblies").json()[0]["id"] == d["id"]
    sc = client.get(f"/assemblies/{d['id']}/scene").json()
    assert sc["instances"] and all(i["step"] is not None for i in sc["instances"])
    assert client.get(f"/assemblies/{d['id']}/mesh/EX-RAIL-201.glb").status_code == 200


def test_proposed_order_asks_only_order_questions(ctx):
    client, files, _ = ctx
    d = _import(client, files, sequence=False)
    codes = {q["code"] for q in d["questions"]}
    assert codes <= {"sequence_guess"}, codes


def test_review_approve_release_readback(ctx):
    client, files, backend = ctx
    d = _import(client, files)
    aid = d["id"]
    # an edit needs a reason and is in the history
    seq = d["operations"][0]["seq"]
    r = client.patch(f"/assemblies/{aid}/operations/{seq}",
                     json={"changes": {"setup_min": 7}, "reason": "bench is set up already"}, headers=U)
    assert r.status_code == 200, r.text
    r = client.post(f"/assemblies/{aid}/mbom/set_phantom", json={"line": "nope", "phantom": True}, headers=U)
    assert r.status_code in (404, 422)
    # an agent may not release before approval
    assert client.post(f"/assemblies/{aid}/release", json={"user": "j.engineer"}).status_code == 409
    r = client.post(f"/assemblies/{aid}/approve", json={"user": "j.engineer"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved" and r.json()["approval_valid"]
    r = client.post(f"/assemblies/{aid}/release", json={"user": "j.engineer"})
    assert r.status_code == 202, r.text
    job = client.get(r.json()["status_url"]).json()
    assert job["state"] == "done", job
    res = job["result"]
    assert res["ok"] and res["readback_diff"] == [], res
    d = client.get(f"/assemblies/{aid}").json()
    assert d["status"] == "released" and d["release"]
    # the make methods carry sub-components: one per built assembly
    assert len(res["methods"]) == 4
    actions = [h["action"] for h in client.get(f"/assemblies/{aid}/history").json()]
    assert {"import", "edit_op", "approve", "released"} <= set(actions)


def test_serial_signoff_and_documents(ctx):
    client, files, _ = ctx
    aid = _import(client, files)["id"]
    assert client.post(f"/assemblies/{aid}/approve", json={"user": "j.engineer"}).status_code == 200
    d = client.post(f"/assemblies/{aid}/serials", json={"serials": ["001"]}, headers=U).json()
    assert [s["serial"] for s in d["serials"]] == ["001"]
    first = d["operations"][0]
    r = client.post(f"/assemblies/{aid}/serials/001/ops/{d['operations'][1]['seq']}", json={"status": "done"},
                    headers=U)
    assert r.status_code == 422 and "op" in r.json()["detail"]  # earlier ops first
    values = {ip["id"]: str(ip.get("nominal") or "ok") for ip in first["inspection"]}
    r = client.post(f"/assemblies/{aid}/serials/001/ops/{first['seq']}", json={"status": "done", "values": values},
                    headers=U)
    assert r.status_code == 200, r.text
    for name, kind in (("drawing.pdf", "application/pdf"), ("drawing-1.svg", "image/svg+xml"),
                       ("instructions.html", "text/html"), ("kits.html", "text/html"), ("kits.pdf", "application/pdf"),
                       ("traveler-001.html", "text/html"), ("traveler-001.pdf", "application/pdf"),
                       ("mbom.csv", "text/csv")):
        r = client.get(f"/assemblies/{aid}/outputs/{name}")
        assert r.status_code == 200, (name, r.text[:300])
        assert r.headers["content-type"].startswith(kind), name
    html = client.get(f"/assemblies/{aid}/outputs/traveler-001.html").text
    assert "j.engineer" in html and "001" in html


def test_errors_map_to_status_codes(ctx):
    client, _, _ = ctx
    assert client.get("/assemblies/asm_0000000000").status_code == 404
    r = client.post("/assemblies", files=[("bom", ("bom.csv", b"nonsense", "text/csv"))], data={"user": "x"})
    assert r.status_code == 422


def test_mcp_assembly_tools_propose_only_and_refuse_release(ctx, tmp_path):
    import json as _json

    import anyio

    from mfgr.mcp.server import IdentitySource, build_server

    client, files, backend = ctx
    server = build_server(client=client, identity=IdentitySource(env={}, user="j.engineer"))

    def call(name, **args):
        res = anyio.run(lambda: server.call_tool(name, args))
        if isinstance(res, tuple):
            content, structured = res
            if isinstance(structured, dict):
                return structured.get("result", structured) if set(structured) == {"result"} else structured
            res = content
        if isinstance(res, dict):
            return res
        out = [_json.loads(b.text) for b in res]
        return out[0] if len(out) == 1 and isinstance(out[0], dict) else out

    names = {t.name for t in anyio.run(server.list_tools)}
    assert {"draft_assembly", "propose_sequence", "list_open_questions", "release_assembly"} <= names
    d = call(
        "draft_assembly",
        bom_path=str(files["bom"]),
        mesh_paths=[str(p) for p in sorted(files["meshes"].glob("*.glb"))],
    )  # no sequence: order guesses to confirm
    aid = d["id"]
    qs = call("list_open_questions", asm_id=aid)
    assert qs and all(q["code"] == "sequence_guess" for q in qs)
    d = call("answer_question", draft_id=aid, field=qs[0]["id"], value='{"ok": true, "reason": "looks right"}')
    q0 = next(q for q in call("list_open_questions", asm_id=aid) if q["id"] == qs[0]["id"])
    assert q0["status"] == "proposed"  # an agent proposes; a person answers
    with pytest.raises(Exception, match="refused"):
        call("release_assembly", asm_id=aid, human_approved=True)
    d = call("propose_sequence", asm_id=aid, sequence_path=str(files["sequence"]), reason="shop's own order")
    assert d["sequence_source"] == "imported" and d["open_questions"] == []
    assert client.post(f"/assemblies/{aid}/approve", json={"user": "j.engineer"}).status_code == 200
    with pytest.raises(Exception, match="go-ahead"):
        call("release_assembly", asm_id=aid)
    job = call("release_assembly", asm_id=aid, human_approved=True)
    assert client.get(f"/jobs/{job['job_id']}").json()["state"] == "done"


def test_assemblies_run_through_the_worker_pool_and_serve_meshes_as_blobs(tmp_path):
    """With the job runner on, mesh conversion and documents run in worker processes; the
    scene hands out immutable /blobs URLs; every save moves the /queue store version."""
    from mfgr.jobs.pool import PoolConfig

    files = example.write(tmp_path / "ex")
    shop = example.shop()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=fake_stages(shop=lambda: shop), carbon=CarbonConfig(backend="mock"),
                  backend_factory=lambda cfg: InMemoryBackend(), release_impl=basic_release,
                  drawing_checker=passing_checker, use_pool=True, job_tasks="pool_fakes",
                  pool_config=PoolConfig(workers=1, interactive_workers=1, timeout_s=120, mem_mb=0, max_jobs=50,
                                         priority="below_normal", idle_stop_s=300))
    with TestClient(create_app(svc, web_dist=False)) as client:
        v0 = client.get("/queue", headers=U).json()["version"]
        d = _import(client, files)
        stats = client.get("/queue", headers=U).json()["workers"]
        assert stats["completed"] >= 1, stats  # the meshes were read in a worker
        assert client.get("/queue", headers=U).json()["version"] > v0
        sc = client.get(f"/assemblies/{d['id']}/scene").json()
        url = sc["blobs"]["EX-RAIL-201"]
        assert url.startswith("/blobs/") and url.endswith(".glb")
        r = client.get(url)
        assert r.status_code == 200 and r.content[:4] == b"glTF"
        assert "immutable" in r.headers["cache-control"]
        r = client.get(f"/assemblies/{d['id']}/mesh/EX-RAIL-201.glb", follow_redirects=False)
        assert r.status_code == 307
        done = stats["completed"]
        r = client.get(f"/assemblies/{d['id']}/outputs/kits.pdf")
        assert r.status_code == 200 and r.content[:4] == b"%PDF"
        assert client.get("/queue", headers=U).json()["workers"]["completed"] > done  # built in a worker
        assert client.get("/queue", headers=U).json()["releasing"] == 0


def test_a_release_cut_off_by_a_restart_goes_back_to_approved(tmp_path):
    from mfgr.assembly.service import AssemblyService

    st = Store(tmp_path / "db.sqlite3")
    svc = AssemblyService(store=st, data_dir=tmp_path / "data", shop_fn=example.shop)
    files = example.write(tmp_path / "ex")
    ms = {p.name: p.read_bytes() for p in sorted(files["meshes"].glob("*.glb"))}
    d = svc.create(files["bom"].read_bytes(), "bom.csv", "j.engineer", sequence=files["sequence"].read_bytes(), meshes=ms)
    svc.approve(d.id, "j.engineer", None)
    svc.start_release(d.id, "j.engineer")
    assert svc.get(d.id).status == "releasing"
    again = AssemblyService(store=st, data_dir=tmp_path / "data", shop_fn=example.shop)
    assert again.get(d.id).status == "approved"
    assert again.history(d.id)[-1]["action"] == "release_failed"
