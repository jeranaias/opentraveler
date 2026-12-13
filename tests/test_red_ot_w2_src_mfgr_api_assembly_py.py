"""Wave 2 regression tests for ``mfgr.api.assembly`` (OT-W2-API-ASSEMBLY-PY)."""

from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient

from mfgr.api.app import create_app
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly.service import AssemblyService
from tests.api_fakes import fake_stages


def _bom_bytes() -> bytes:
    return (
        "level,part_number,revision,description,qty,unit,find,kind\n"
        "0,TOP-ASM,A,Top Assembly,1,ea,,assembly\n"
        "1,PART-1,A,Bought Bracket,2,ea,1,buy\n"
    ).encode("utf-8")


def _asm_client(tmp_path: Path, **client_kw):
    svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data", stages=fake_stages(), use_pool=False)
    app = create_app(svc, web_dist=False)
    return TestClient(app, **client_kw), svc


def test_rem_ot_0057_status_url_resolves_for_root_and_api_and_subpath(tmp_path: Path):
    client, _svc = _asm_client(tmp_path)
    files = [("bom", ("bom.csv", _bom_bytes(), "text/csv"))]
    r_async = client.post("/assemblies?sync=false", files=files, data={"user": "j.engineer"})
    assert r_async.status_code == 202
    s_url = r_async.json()["status_url"]
    assert s_url.startswith("/assemblies/jobs/")
    assert client.get(s_url).status_code == 200

    r_api = client.post("/api/assemblies", files=files, data={"user": "j.engineer"})
    assert r_api.status_code == 202
    assert r_api.json()["status_url"].startswith("/api/assemblies/jobs/")
    assert client.get(r_api.json()["status_url"]).status_code == 200

    sub_client, _ = _asm_client(tmp_path / "sub", root_path="/sub")
    r_sub = sub_client.post("/api/assemblies", files=files, data={"user": "j.engineer"})
    assert r_sub.status_code == 202 and r_sub.json()["status_url"].startswith("/sub/api/assemblies/jobs/")


def test_rem_ot_0056_0055_headers_sanitized_and_int_payloads_return_422(tmp_path: Path):
    client, svc = _asm_client(tmp_path)
    r = client.post("/assemblies", files=[("bom", ("bom.csv", _bom_bytes(), "text/csv"))], data={"user": "eng"})
    assert r.status_code == 201
    aid = r.json()["id"]
    asm_svc = AssemblyService(svc.store, svc.data_dir / "assemblies")
    d = asm_svc.get(aid)
    bad_root = '../bad"root\r\nname'
    asm_svc._save(d.model_copy(update={"root": bad_root}))
    r_csv = client.get(f"/assemblies/{aid}/ebom.csv")
    assert r_csv.status_code == 200
    cd = r_csv.headers["content-disposition"]
    assert "\r" not in cd and "\n" not in cd and ".." not in cd

    # Invalid integer fields must yield 422, not 500
    r_reord = client.post(f"/assemblies/{aid}/operations/reorder", json={"order": ["not-an-int"], "user": "eng"})
    assert r_reord.status_code == 422
    r_reord_bool = client.post(f"/assemblies/{aid}/operations/reorder", json={"order": [True], "user": "eng"})
    assert r_reord_bool.status_code == 422
    r_waiver = client.post(f"/assemblies/{aid}/waivers", json={"gate": "bom", "op": "abc", "reason": "bad op"})
    assert r_waiver.status_code == 422


def test_rem_ot_0053_0052_evicts_stale_outputs_and_passes_draft_watermark(tmp_path: Path, monkeypatch):
    import base64
    import re
    import zlib
    from mfgr.assembly.model import SerialUnit

    client, svc = _asm_client(tmp_path)
    r = client.post("/assemblies", files=[("bom", ("bom.csv", _bom_bytes(), "text/csv"))], data={"user": "eng"})
    assert r.status_code == 201
    aid = r.json()["id"]
    out_dir = svc.data_dir / "assemblies" / aid / "outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    stale_file = out_dir / "kits_0000000000000000.pdf"
    stale_file.write_bytes(b"stale")
    stale_dir = out_dir / "drawing_0000000000000000x"
    stale_dir.mkdir()
    (stale_dir / "old.pdf").write_bytes(b"stale")

    r_kits = client.get(f"/assemblies/{aid}/outputs/kits.pdf")
    assert r_kits.status_code == 200
    assert not stale_file.exists() and not stale_dir.exists()

    # Serial traveler pre-approval must retain DRAFT watermark
    asm_svc = AssemblyService(svc.store, svc.data_dir / "assemblies")
    d = asm_svc.get(aid)
    asm_svc._save(
        d.model_copy(
            update={
                "serials": [
                    SerialUnit(
                        serial="001",
                        mbom_sha256="0" * 64,
                        created_at="2026-01-01T00:00:00Z",
                        created_by="eng",
                    )
                ]
            }
        )
    )
    seen_watermarks: list[str | None] = []
    orig_work = AssemblyService.work

    def spy_work(self, name: str, args: dict, label: str):
        if name == "document" and args.get("kind") == "traveler.pdf":
            seen_watermarks.append(args.get("watermark"))
        return orig_work(self, name, args, label)

    monkeypatch.setattr(AssemblyService, "work", spy_work)
    r_trv = client.get(f"/assemblies/{aid}/outputs/traveler-001.pdf")
    assert r_trv.status_code == 200 and r_trv.content.startswith(b"%PDF")
    assert seen_watermarks == ["DRAFT"]
    raw_chunks = [r_trv.content]
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", r_trv.content, flags=re.S):
        chunk = m.group(1).strip().removeprefix(b"<~").removesuffix(b"~>")
        for cand in (chunk,):
            try:
                raw_chunks.append(zlib.decompress(cand))
            except zlib.error:
                try:
                    raw_chunks.append(zlib.decompress(base64.a85decode(cand)))
                except (ValueError, zlib.error):
                    pass
    assert b"DRAFT" in b"\n".join(raw_chunks)
