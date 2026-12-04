"""RC-CODE-21 tests (part 1): read-only idempotent GET /exports, explicit POST /exports,
contained source STEP/cut_dxf/drawing_pdf downloads, and configurable /api/health."""

from __future__ import annotations

from pathlib import Path

from api_fakes import make_client, upload

U = {"X-User": "q.inspector"}


def _tree_snapshot(root: Path) -> set[tuple[str, int]]:
    out: set[tuple[str, int]] = set()
    for p in root.rglob("*"):
        if p.is_file():
            # Exclude SQLite WAL/SHM transient sidecars from file-tree snapshot
            if p.name.endswith(("-wal", "-shm")):
                continue
            out.add((p.relative_to(root).as_posix(), p.stat().st_size))
    return out


def test_get_exports_is_strictly_readonly_zero_disk_and_sqlite_writes(tmp_path):
    client, svc, _backend = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, part_number="SYN-EXP-101", material="6061-T6", quantity="25")

        draft_dir = svc.draft_dir(did)
        files_before = _tree_snapshot(draft_dir)
        audit_before = svc.store._q("SELECT COUNT(*) AS n FROM audit")[0]["n"]

        for kind, prefix in (
            ("traveler", b"%PDF-"),
            ("quote", b"seq,work_center"),
            ("fai", b"PK"),
            ("qif", b"<"),
            ("inspection", b"id,feature_id"),
            ("erp", b"part_number,revision"),
            ("packet", b"PK"),
        ):
            r = client.get(f"/api/drafts/{did}/exports/{kind}", headers=U)
            assert r.status_code == 200, (kind, r.text)
            assert r.content.startswith(prefix), (kind, r.content[:40])

        files_after = _tree_snapshot(draft_dir)
        audit_after = svc.store._q("SELECT COUNT(*) AS n FROM audit")[0]["n"]
        assert files_after == files_before, f"GET /exports wrote files: {files_after - files_before}"
        assert audit_after == audit_before, f"GET /exports inserted {audit_after - audit_before} SQLite audit row(s)"

        # Explicit POST /exports/{kind} persists on disk and writes an audit row
        r_post = client.post(f"/api/drafts/{did}/exports/traveler", headers=U)
        assert r_post.status_code == 200 and r_post.content.startswith(b"%PDF-")
        assert svc.store._q("SELECT COUNT(*) AS n FROM audit")[0]["n"] == audit_before + 1
        assert len(_tree_snapshot(draft_dir)) > len(files_before)


def test_draft_source_files_download_and_traversal_blocked(tmp_path):
    client, svc, _backend = make_client(tmp_path)
    with client:
        step_bytes = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
        cut_bytes = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
        r = client.post(
            "/api/parts",
            files=[
                ("file", ("syn_panel_201.step", step_bytes, "application/step")),
                ("cut_dxf", ("syn_panel_201_cut.dxf", cut_bytes, "application/dxf")),
            ],
            data={"part_number": "SYN-PNL-201", "material": "6061-T6", "quantity": "10", "user": "a.reviewer"},
        )
        assert r.status_code == 202, r.text
        did = r.json()["draft_id"]

        # Download source STEP, 1:1 cut_dxf, and generated drawing_pdf / drawing_svg / drawing_dxf
        r_step = client.get(f"/api/drafts/{did}/files/step", headers=U)
        assert r_step.status_code == 200 and r_step.content == step_bytes

        r_cut = client.get(f"/api/drafts/{did}/files/cut_dxf", headers=U)
        assert r_cut.status_code == 200 and r_cut.content == cut_bytes

        r_pdf = client.get(f"/api/drafts/{did}/files/drawing_pdf", headers=U)
        assert r_pdf.status_code == 200 and len(r_pdf.content) > 0

        r_svg = client.get(f"/api/drafts/{did}/files/drawing_svg", headers=U)
        assert r_svg.status_code == 200 and len(r_svg.content) > 0

        r_dxf = client.get(f"/api/drafts/{did}/files/drawing_dxf", headers=U)
        assert r_dxf.status_code == 200 and len(r_dxf.content) > 0

        # Traversal attempts must be rejected (400 or 404)
        for bad_path in (
            f"/api/drafts/{did}/files/..%2F..%2Fmfgr.sqlite3",
            f"/api/drafts/{did}/files/sub%2F..%2Fstep",
            f"/api/drafts/{did}/files/%2e%2e/secret",
        ):
            r_bad = client.get(bad_path, headers=U)
            assert r_bad.status_code in (400, 404), (bad_path, r_bad.status_code)

        # Even if a stored draft points outside its workspace, containment blocks it
        secret_file = tmp_path / "outside_secret.step"
        secret_file.write_bytes(b"SECRET")
        d_obj = svc.store.get_draft(did)
        svc.store.save_draft(
            d_obj.model_copy(update={"part": d_obj.part.model_copy(update={"dxf_file": str(secret_file)})})
        )
        r_esc = client.get(f"/api/drafts/{did}/files/cut_dxf", headers=U)
        assert r_esc.status_code == 404 or r_esc.content != b"SECRET"


def test_health_exposes_auth_mode_and_configurable_erp_label(tmp_path, monkeypatch):
    monkeypatch.delenv("MFGR_ERP_LABEL", raising=False)
    client, _svc, _backend = make_client(tmp_path)
    with client:
        h = client.get("/api/health").json()
        assert h["ok"] is True
        assert h["auth_mode"] == "local"
        assert h["erp_label"] == "ERP"

        monkeypatch.setenv("MFGR_ERP_LABEL", "ShopERP")
        h2 = client.get("/api/health").json()
        assert h2["erp_label"] == "ShopERP"
