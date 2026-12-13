"""Wave 2 regression tests for ``mfgr.api.app`` pass 1 (OT-W2-API-APP-PY-P1)."""

from __future__ import annotations

import logging
from pathlib import Path
from fastapi.testclient import TestClient

from mfgr import assets as assets_mod
from mfgr.api.app import create_app, item_fields, max_upload_bytes
from mfgr.api.service import Service
from mfgr.api.store import Store
from tests.api_fakes import fake_stages, make_client, upload


def test_rem_ot_0040_0041_print_spec_and_safe_max_upload_bytes(monkeypatch, caplog):
    got = item_fields({}, print_spec='{"orientation": "+x", "sources": {"forged": "yes"}}')
    assert got["print_spec"].orientation == "+x" and got["print_spec"].sources == {}

    monkeypatch.setenv("MFGR_MAX_UPLOAD_MB", "not_a_number")
    with caplog.at_level(logging.WARNING):
        assert max_upload_bytes() == 200 * 1024 * 1024
    assert "invalid MFGR_MAX_UPLOAD_MB" in caplog.text

    monkeypatch.setenv("MFGR_MAX_UPLOAD_MB", "-5")
    assert max_upload_bytes() == 200 * 1024 * 1024


def test_rem_ot_0035_0036_0037_health_mode_empty_unlink_and_cut_dxf_stream(tmp_path: Path, monkeypatch):
    import mfgr.api.app as app_mod

    client, svc, _ = make_client(tmp_path)
    h = client.get("/health").json()
    assert h["auth_mode"] in ("local", "proxy", "custom") and isinstance(h["auth_mode"], str)

    # Empty model file leaves no orphaned upload on disk
    r_empty = client.post("/parts", data={"part_number": "EMP-1"}, files={"file": ("empty.step", b"", "application/step")})
    assert r_empty.status_code == 422
    assert list((svc.data_dir / "uploads").rglob("empty.step")) == []

    # Oversized cut_dxf streams cleanly with limit and leaves no orphaned files
    monkeypatch.setattr(app_mod, "MAX_UPLOAD_BYTES", 32)
    r_big_dxf = client.post(
        "/parts",
        data={"part_number": "BIGDXF-1"},
        files=[
            ("file", ("ok.step", b"0" * 16, "application/step")),
            ("cut_dxf", ("huge.dxf", b"1" * 64, "application/dxf")),
        ],
    )
    assert r_big_dxf.status_code == 413
    assert list((svc.data_dir / "uploads").rglob("*huge.dxf")) == []
    assert list((svc.data_dir / "uploads").rglob("*ok.step")) == []


def test_rem_ot_0038_summary_skips_rehydrating_clean_drafts(tmp_path: Path, monkeypatch):
    client, svc, _ = make_client(tmp_path)
    upload(client, tmp_path, part_number="SUM-1", material="6061-T6", quantity="5")
    calls: list[str] = []
    orig_get = svc.store.get_draft

    def tracked_get(did: str):
        calls.append(did)
        return orig_get(did)

    monkeypatch.setattr(svc.store, "get_draft", tracked_get)
    r = client.get("/drafts/summary")
    assert r.status_code == 200
    assert r.json()["drawing_checks_failed"] == 0
    assert calls == []


def test_rem_ot_0044_proxy_auth_protects_non_thumbnail_blobs(tmp_path: Path, monkeypatch):
    from mfgr.api import auth

    monkeypatch.setenv("MFGR_AUTH_HEADER", "X-Auth-User")
    monkeypatch.setenv("MFGR_AUTH_ROLES", "eng:reviewer")
    auth.configure(None)
    try:
        svc = Service(store=Store(tmp_path / "db.sqlite3"), data_dir=tmp_path / "data", stages=fake_stages(), use_pool=False)
        client = TestClient(create_app(svc, web_dist=False))

        assets_dir = svc.data_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        glb_src = tmp_path / "part.glb"
        glb_src.write_bytes(b"glTF-binary")
        glb_name = assets_mod.publish(glb_src, assets_dir)

        png_src = tmp_path / "thumb.png"
        png_src.write_bytes(b"\x89PNG\r\n\x1a\n")
        png_name = assets_mod.publish(png_src, assets_dir)

        assert client.get(f"/blobs/{png_name}").status_code == 200
        assert client.get(f"/blobs/{glb_name}").status_code == 401
        r_auth = client.get(f"/blobs/{glb_name}", headers={"X-Auth-User": "eng"})
        assert r_auth.status_code == 200 and "private" in r_auth.headers["cache-control"]
    finally:
        auth.configure(None)


def test_rem_ot_0046_post_export_rejects_traversal_before_sanitization(tmp_path: Path, monkeypatch):
    client, svc, _ = make_client(tmp_path)
    did = upload(client, tmp_path, material="6061-T6", quantity="5")
    d = svc.store.get_draft(did)
    bad = d.model_copy(update={"part": d.part.model_copy(update={"part_number": "../escape"})})
    svc.store.save_draft(bad)
    r = client.post(f"/drafts/{did}/exports/inspection", params={"user": "j.engineer"})
    assert r.status_code == 400
    assert not (tmp_path / "escape_revA_inspection.csv").exists()
