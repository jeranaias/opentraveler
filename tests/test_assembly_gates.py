"""Section 1: Assembly release gates (ASM-08..12 blocking by default), per-process-pack shop
warn overrides, named + reasoned waivers (audited, printed on work instructions & traveler),
and release summaries showing gates passed and waivers."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from api_fakes import fake_stages, passing_checker
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly import example, mesh as M
from mfgr.model import AssemblyGatePolicy

from test_assembly_collide import LOC_STR, MESHES, ribs_step, seq, stringer_step


def _stl_bytes(m: M.Mesh) -> bytes:
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "m.stl"
        M.write_stl(m, p)
        return p.read_bytes()


def _make_client(tmp_path, shop=None):
    sh = shop or example.shop()
    backend = InMemoryBackend()
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data",
                  stages=fake_stages(shop=lambda: sh), carbon=CarbonConfig(backend="mock"),
                  backend_factory=lambda cfg: backend, release_impl=basic_release,
                  drawing_checker=passing_checker)
    return TestClient(create_app(svc, web_dist=False)), svc, backend


def _box_bom_csv(stringer_z: float = 0.0) -> str:
    rows = [
        "level,part_number,description,qty,unit,kind,mass_kg,mesh,box_mm,x,y,z",
        "0,BOX-1,Box section,1,ea,assembly,,,,,,",
        "1,RIB-N,Notched rib,1,ea,part,0.3,RIB-N.stl,,-200,0,0",
        "1,RIB-N,Notched rib,1,ea,part,0.3,RIB-N.stl,,0,0,0",
        "1,RIB-C,Closing rib,1,ea,part,0.35,RIB-C.stl,,200,0,0",
        f"1,STR-1,Stringer,1,ea,part,0.55,STR-1.stl,,0,0,{stringer_z}",
        "1,JIG-B,Build board,1,ea,fixture,,,600 240 20,0,0,-20",
    ]
    return "\n".join(rows) + "\n"


def _upload_box(client, sequence: dict, *, stringer_z: float = 0.0, process_pack: str | None = None):
    up = [("bom", ("bom.csv", _box_bom_csv(stringer_z).encode(), "text/csv")),
          ("sequence", ("sequence.json", json.dumps(sequence).encode(), "application/json"))]
    for pn, m in MESHES.items():
        up.append(("meshes", (f"{pn}.stl", _stl_bytes(m), "model/stl")))
    data = {"user": "a.engineer", "declared_mass_kg": "1.5"}
    if process_pack:
        data["process_pack"] = process_pack
    r = client.post("/assemblies", files=up, data=data)
    assert r.status_code == 201, r.text
    return r.json()


def test_asm12_blocks_approval_by_default_and_shop_pack_can_warn(tmp_path):
    # op 20 is a bond step missing adhesive and cure -> ASM-12 fails
    bond_step = {**stringer_step({"path": [[-700, 0, 0], [0, 0, 0]], "locate": LOC_STR}),
                 "kind": "bond", "fixtures": ["JIG-B"], "method": {"hold": "spring clamps"}}
    sequence = seq([ribs_step(), bond_step])

    client, _, _ = _make_client(tmp_path / "strict")
    with client:
        d = _upload_box(client, sequence, process_pack="flat_cut_composite")
        asm12 = next(c for c in d["checks"] if c["id"] == "ASM-12")
        assert not asm12["ok"] and asm12["mode"] == "block" and asm12["severity"] == "major"
        r = client.post(f"/assemblies/{d['id']}/approve", json={"user": "m.approver"})
        assert r.status_code == 409 and "ASM-12" in r.text

    # Configure shop to set ASM-12 -> warn for flat_cut_composite (other packs stay block)
    shop = example.shop()
    shop.assembly_gates = [AssemblyGatePolicy(process_pack="flat_cut_composite", gates={"ASM-12": "warn"})]
    client2, _, _ = _make_client(tmp_path / "warn", shop=shop)
    with client2:
        d_fc = _upload_box(client2, sequence, process_pack="flat_cut_composite")
        asm12 = next(c for c in d_fc["checks"] if c["id"] == "ASM-12")
        assert not asm12["ok"] and asm12["mode"] == "warn" and asm12["severity"] == "minor"
        r = client2.post(f"/assemblies/{d_fc['id']}/approve", json={"user": "m.approver"})
        assert r.status_code == 200, r.text
        rs = r.json()["release_summary"]
        assert "ASM-12" in rs["gates_warned"] and rs["ready"]

        # Another process pack is still blocked on ASM-12
        d_sm = _upload_box(client2, sequence, process_pack="sheet_metal")
        r = client2.post(f"/assemblies/{d_sm['id']}/approve", json={"user": "m.approver"})
        assert r.status_code == 409 and "ASM-12" in r.text


def test_waiver_requires_person_and_reason_is_audited_and_printed_on_wi_and_traveler(tmp_path):
    # Op 20 has no locating method for stringer -> ASM-11 fails
    no_loc = stringer_step({"path": [[-700, 0, 0], [0, 0, 0]]})
    sequence = seq([ribs_step(), no_loc])

    client, svc, _ = _make_client(tmp_path)
    with client:
        d = _upload_box(client, sequence)
        aid = d["id"]
        # Blocked without waiver
        r = client.post(f"/assemblies/{aid}/approve", json={"user": "m.approver"})
        assert r.status_code == 409 and "ASM-11" in r.text

        # Empty reason refused (422)
        r = client.post(f"/assemblies/{aid}/waivers", json={"gate": "ASM-11", "op": 20, "reason": "", "user": "m.approver"})
        assert r.status_code == 422

        # Anonymous/system person refused (409)
        r = client.post(f"/assemblies/{aid}/waivers",
                        json={"gate": "ASM-11", "op": 20, "reason": "prototype build", "user": "system"})
        assert r.status_code == 409

        # BOM integrity gate ASM-01 cannot be waived
        r = client.post(f"/assemblies/{aid}/waivers",
                        json={"gate": "ASM-01", "reason": "skip check", "user": "m.approver"})
        assert r.status_code == 422

        # Valid named waiver on op 20 clears ASM-11
        reason = "Prototype hand-aligned from rib edge; locating notch scheduled for rev B"
        r = client.post(f"/assemblies/{aid}/waivers",
                        json={"gate": "ASM-11", "op": 20, "reason": reason, "user": "m.chen"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert len(d["waivers"]) == 1
        wid = d["waivers"][0]["id"]
        asm11 = next(c for c in d["checks"] if c["id"] == "ASM-11")
        assert asm11["waived"] is True and wid in asm11["waivers"]

        # Audit trail records waiver with named person & reason
        hist = client.get(f"/assemblies/{aid}/history").json()
        waive_rows = [h for h in hist if h["action"] == "waive_gate"]
        assert len(waive_rows) == 1
        assert waive_rows[0]["actor"] == "m.chen" and waive_rows[0]["reason"] == reason

        # Now approval and release succeed, and release summary names the waiver & who waived it
        r = client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"})
        assert r.status_code == 200, r.text
        rs = r.json()["release_summary"]
        assert "ASM-11" in rs["gates_waived"]
        assert "ASM-09" in rs["gates_passed"] and "ASM-10" in rs["gates_passed"]
        assert rs["waivers"][0]["by"] == "m.chen" and rs["waivers"][0]["reason"] == reason

        rel = client.post(f"/assemblies/{aid}/release", json={"user": "m.chen"})
        assert rel.status_code == 202, rel.text
        job = client.get(rel.json()["status_url"]).json()
        assert job["state"] == "done"
        res_summary = job["result"]["release_summary"]
        assert "ASM-11" in res_summary["gates_waived"]
        assert res_summary["waivers"][0]["by"] == "m.chen"

        # Printed on work instructions (HTML and PDF)
        wi_html = client.get(f"/assemblies/{aid}/outputs/instructions.html").text
        assert f"WAIVER {wid} (ASM-11)" in wi_html
        assert reason in wi_html and "m.chen" in wi_html
        wi_pdf = client.get(f"/assemblies/{aid}/outputs/instructions.pdf")
        assert wi_pdf.status_code == 200 and wi_pdf.content[:4] == b"%PDF"

        # Printed on traveler (HTML and PDF)
        r = client.post(f"/assemblies/{aid}/serials", json={"serials": ["001"], "user": "m.chen"})
        assert r.status_code == 200, r.text
        tr_html = client.get(f"/assemblies/{aid}/outputs/traveler-001.html").text
        assert f"WAIVER {wid} (ASM-11)" in tr_html
        assert reason in tr_html and "m.chen" in tr_html
        tr_pdf = client.get(f"/assemblies/{aid}/outputs/traveler-001.pdf")
        assert tr_pdf.status_code == 200 and tr_pdf.content[:4] == b"%PDF"


def test_revoking_waiver_voids_approval_and_blocks_again(tmp_path):
    no_loc = stringer_step({"path": [[-700, 0, 0], [0, 0, 0]]})
    sequence = seq([ribs_step(), no_loc])

    client, _, _ = _make_client(tmp_path)
    with client:
        aid = _upload_box(client, sequence)["id"]
        d = client.post(f"/assemblies/{aid}/waivers",
                        json={"gate": "ASM-11", "op": 20,
                              "reason": "temporary engineering waiver while datum pins are machined",
                              "user": "m.chen"}).json()
        wid = d["waivers"][0]["id"]
        assert client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"}).status_code == 200

        # Revoking voids approval and re-blocks ASM-11
        r = client.request("DELETE", f"/assemblies/{aid}/waivers/{wid}",
                           json={"reason": "locator added in CAD", "user": "m.chen"})
        assert r.status_code == 200, r.text
        d2 = r.json()
        assert d2["status"] == "in_review" and d2["waivers"] == []
        asm11 = next(c for c in d2["checks"] if c["id"] == "ASM-11")
        assert not asm11["ok"] and not asm11["waived"]
        assert client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"}).status_code == 409


def test_partial_op_waiver_does_not_unblock_other_failing_ops(tmp_path):
    # Both op 10 and op 20 lack locating methods
    s1 = {"title": "Ribs", "kind": "place", "parts": ["RIB-N", "RIB-C"], "fixtures": ["JIG-B"],
          "place": {"RIB-N": {"approach": {"dir": [0, 0, -1], "distance_mm": 120}},
                    "RIB-C": {"approach": {"dir": [0, 0, -1], "distance_mm": 120}}},
          "method": {"hold": "slots"}}
    s2 = stringer_step({"path": [[-700, 0, 0], [0, 0, 0]]})
    client, _, _ = _make_client(tmp_path)
    with client:
        aid = _upload_box(client, seq([s1, s2]))["id"]
        # Waive op 20 only -> op 10 still fails ASM-11
        d = client.post(f"/assemblies/{aid}/waivers",
                        json={"gate": "ASM-11", "op": 20,
                              "reason": "op 20 stringer aligned using calibrated steel scale on bench",
                              "user": "m.chen"}).json()
        asm11 = next(c for c in d["checks"] if c["id"] == "ASM-11")
        assert not asm11["waived"]
        assert client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"}).status_code == 409
        # Waive op 10 too -> now covered
        d = client.post(f"/assemblies/{aid}/waivers",
                        json={"gate": "ASM-11", "op": 10,
                              "reason": "op 10 ribs located against scribed board marks per tech review",
                              "user": "m.chen"}).json()
        asm11 = next(c for c in d["checks"] if c["id"] == "ASM-11")
        assert asm11["waived"] is True
        assert client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"}).status_code == 200


def test_waiving_path_blocked_gate_clears_path_question_and_allows_approval(tmp_path):
    # Stringer lowered after closing rib -> ASM-10 blocked + path_blocked question
    sequence = seq([ribs_step(), stringer_step()])
    client, _, _ = _make_client(tmp_path)
    with client:
        d = _upload_box(client, sequence)
        aid = d["id"]
        assert any(q["code"] == "path_blocked" for q in d["questions"])
        d = client.post(f"/assemblies/{aid}/waivers",
                        json={"gate": "ASM-10", "op": 20, "reason": "flexible part springs past rib",
                              "user": "m.chen"}).json()
        assert not [q for q in d["questions"] if q["code"] == "path_blocked" and q["status"] != "answered"]
        assert next(c for c in d["checks"] if c["id"] == "ASM-10")["waived"] is True
        # ASM-13 feasibility / threading check still blocks until explicitly waived
        assert client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"}).status_code == 409
        d = client.post(f"/assemblies/{aid}/waivers",
                        json={"gate": "ASM-13", "op": 20, "reason": "flexible part springs past closed window per shop test",
                              "user": "m.chen"}).json()
        assert next(c for c in d["checks"] if c["id"] == "ASM-13")["waived"] is True
        assert client.post(f"/assemblies/{aid}/approve", json={"user": "m.chen"}).status_code == 200
