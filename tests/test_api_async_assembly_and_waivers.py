"""RC-CODE-22 tests: non-blocking async POST /api/assemblies, preview traveler PDF,
kit/BOM CSV & PDF routes, path-waypoint editor, and targeted per-op gate waivers."""

from __future__ import annotations

import csv
import io
import re
import time
import zlib

from fastapi.testclient import TestClient

from api_fakes import fake_stages, passing_checker
from mfgr.api.app import create_app
from mfgr.api.carbon import CarbonConfig, InMemoryBackend, basic_release
from mfgr.api.service import Service
from mfgr.api.store import Store
from mfgr.assembly import example

U = {"X-User": "m.approver"}


def _make_asm_client(tmp_path):
    files = example.write(tmp_path / "ex")
    shop = example.shop()
    svc = Service(
        store=Store(tmp_path / "db.sqlite3"),
        data_dir=tmp_path / "data",
        stages=fake_stages(shop=lambda: shop),
        carbon=CarbonConfig(backend="mock"),
        backend_factory=lambda _cfg: InMemoryBackend(),
        release_impl=basic_release,
        drawing_checker=passing_checker,
    )
    app = create_app(svc, web_dist=False)
    return app, files


def _upload_files(files):
    up = [
        ("bom", ("bom.csv", files["bom"].read_bytes(), "text/csv")),
        ("sequence", ("sequence.json", files["sequence"].read_bytes(), "application/json")),
    ]
    for p in sorted(files["meshes"].glob("*.glb")):
        up.append(("meshes", (p.name, p.read_bytes(), "model/gltf-binary")))
    return up


def test_async_post_api_assemblies_returns_202_and_health_stays_under_100ms(tmp_path):
    app, files = _make_asm_client(tmp_path)
    asm_svc = app.state.assemblies
    orig_create = asm_svc.create

    def slow_create(*args, **kwargs):
        time.sleep(0.35)
        return orig_create(*args, **kwargs)

    asm_svc.create = slow_create

    with TestClient(app) as client:
        r = client.post(
            "/api/assemblies",
            files=_upload_files(files),
            data={"project": "SynProj", "user": "m.approver"},
        )
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["job_id"].startswith("asmjob_")
        assert body["status"] in ("running", "completed")
        job_id = body["job_id"]

        # While the assembly job is running in the worker pool, /api/health responds in < 100 ms
        t0 = time.perf_counter()
        h = client.get("/api/health")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert h.status_code == 200 and h.json()["ok"] is True
        assert elapsed_ms < 100.0, f"/api/health took {elapsed_ms:.1f} ms while assembly job ran"

        # Poll job endpoint until completed
        deadline = time.time() + 30.0
        status_doc = None
        while time.time() < deadline:
            jr = client.get(f"/api/assemblies/jobs/{job_id}", headers=U)
            assert jr.status_code == 200, jr.text
            status_doc = jr.json()
            if status_doc["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)
        assert status_doc is not None and status_doc["status"] == "completed", status_doc
        assert status_doc["assembly_id"]
        assert status_doc["result"]["id"] == status_doc["assembly_id"]


def test_preview_traveler_kits_bom_csv_waivers_and_path_waypoints(tmp_path):
    app, files = _make_asm_client(tmp_path)
    with TestClient(app) as client:
        # ?sync=true convenience mode returns 201 directly
        r = client.post(
            "/api/assemblies?sync=true",
            files=_upload_files(files),
            data={"project": "SynProj", "user": "m.approver"},
        )
        assert r.status_code == 201, r.text
        asm = r.json()
        aid = asm["id"]
        assert asm["status"] != "approved"

        # 1. Preview assembly traveler works BEFORE approval and carries DRAFT watermark
        r_prev = client.get(f"/api/assemblies/{aid}/traveler/preview.pdf", headers=U)
        assert r_prev.status_code == 200 and r_prev.content.startswith(b"%PDF-")
        import base64
        pdf_text_chunks = [r_prev.content.decode("latin-1", errors="ignore")]
        for m in re.finditer(rb"stream\r?\n(.*?)\r?\n?endstream", r_prev.content, re.S):
            raw_s = m.group(1).strip()
            try:
                pdf_text_chunks.append(zlib.decompress(raw_s).decode("latin-1", errors="ignore"))
                continue
            except zlib.error:
                pass
            try:
                a85 = raw_s[:-2] if raw_s.endswith(b"~>") else raw_s
                pdf_text_chunks.append(
                    zlib.decompress(base64.a85decode(a85)).decode("latin-1", errors="ignore")
                )
            except (ValueError, zlib.error):
                continue
        all_text = "\n".join(pdf_text_chunks)
        assert "DRAFT" in all_text.upper(), all_text[:400]

        # 2. Kit pick lists (PDF & CSV, grouped by op and partner) + EBOM / MBOM CSV
        for url, mime in (
            (f"/api/assemblies/{aid}/kits.pdf", "application/pdf"),
            (f"/api/assemblies/{aid}/kits.pdf?group_by=partner", "application/pdf"),
            (f"/api/assemblies/{aid}/kits.csv", "text/csv"),
            (f"/api/assemblies/{aid}/kits.csv?group_by=partner", "text/csv"),
            (f"/api/assemblies/{aid}/ebom.csv", "text/csv"),
            (f"/api/assemblies/{aid}/mbom.csv", "text/csv"),
        ):
            resp = client.get(url, headers=U)
            assert resp.status_code == 200, (url, resp.text)
            assert resp.headers["content-type"].startswith(mime), (url, resp.headers["content-type"])
            if mime == "text/csv":
                rows = list(csv.DictReader(io.StringIO(resp.text)))
                assert len(rows) >= 1, url

        # 3. Targeted gate waiver rejects < 20 char rationale (422) and accepts substantive rationale (200)
        r_bad_waive = client.post(
            f"/api/assemblies/{aid}/gates/ASM-09/waive",
            json={"reason": "ok", "role": "lead_engineer", "op_seq": 10},
            headers=U,
        )
        assert r_bad_waive.status_code == 422, r_bad_waive.text

        good_reason = "Press-fit bushing clearance verified on first-article inspection gauge"
        r_waive = client.post(
            f"/api/assemblies/{aid}/gates/ASM-09/waive",
            json={"reason": good_reason, "role": "lead_engineer", "op_seq": 10, "part_ref": "EX-RAIL-201"},
            headers=U,
        )
        assert r_waive.status_code == 200, r_waive.text
        waivers = r_waive.json()["waivers"]
        assert len(waivers) == 1
        assert waivers[0]["gate"] == "ASM-09"
        assert waivers[0]["reason"] == good_reason
        assert waivers[0]["op"] == 10

        # 4. Path-waypoint editor updates op waypoints cleanly (200) without deleting MBOM lines
        op10 = next(o for o in asm["operations"] if o["seq"] == 10)
        first_line = op10["consumes"][0]["line"]
        mbom_count_before = len(asm["mbom"]["lines"])
        r_path = client.patch(
            f"/api/assemblies/{aid}/ops/10/path",
            json={"line": first_line, "path": [[0, 0, 150], [0, 0, 40], [0, 0, 0]], "reason": "clear fixture clamp"},
            headers=U,
        )
        assert r_path.status_code == 200, r_path.text
        updated = r_path.json()
        assert len(updated["mbom"]["lines"]) == mbom_count_before
        updated_op10 = next(o for o in updated["operations"] if o["seq"] == 10)
        assert updated_op10["paths"][first_line] == [[0.0, 0.0, 150.0], [0.0, 0.0, 40.0], [0.0, 0.0, 0.0]]

        # Invalid waypoint format rejected with 422
        r_bad_path = client.patch(
            f"/api/assemblies/{aid}/ops/10/path",
            json={"line": first_line, "path": [[0, 0]]},
            headers=U,
        )
        assert r_bad_path.status_code == 422
