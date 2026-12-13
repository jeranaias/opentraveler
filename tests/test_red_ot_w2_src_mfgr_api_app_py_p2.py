"""Wave 2 regression tests for ``mfgr.api.app`` pass 2 (OT-W2-API-APP-PY-P2)."""

from __future__ import annotations

from pathlib import Path
import pytest

from tests.api_fakes import make_client, upload


def test_rem_ot_0047_post_export_bundle_rolls_back_written_files_on_failure(tmp_path: Path, monkeypatch):
    client, svc, _ = make_client(tmp_path)
    did = upload(client, tmp_path, material="6061-T6", quantity="5")

    orig_audit = svc.store.audit
    seen = 0

    def fail_second_audit(*args, **kwargs):
        nonlocal seen
        if len(args) >= 3 and args[2] == "export":
            seen += 1
            if seen == 2:
                raise RuntimeError("simulated disk/db audit failure mid-bundle")
        return orig_audit(*args, **kwargs)

    monkeypatch.setattr(svc.store, "audit", fail_second_audit)
    with pytest.raises(RuntimeError, match="simulated"):
        client.post(f"/drafts/{did}/exports", json={"kinds": ["traveler", "fai"], "user": "j.engineer"})

    out_dir = svc.draft_dir(did) / "exports" / "mm"
    assert not out_dir.exists() or list(out_dir.iterdir()) == []


def test_rem_ot_0048_tdp_zip_returns_404_for_missing_project_and_audits_post(tmp_path: Path):
    client, svc, _ = make_client(tmp_path)
    assert client.get("/projects/NoSuchProject/package.zip").status_code == 404
    assert client.post("/projects/NoSuchProject/package.zip", params={"user": "j.engineer"}).status_code == 404

    did = upload(client, tmp_path, project="PRJ-TDP", material="6061-T6", quantity="5")
    r_get = client.get("/projects/PRJ-TDP/package.zip")
    assert r_get.status_code == 200
    assert not [a for a in svc.store.audit_trail(did) if a["action"] == "project_package"]

    r_post = client.post("/projects/PRJ-TDP/package.zip", params={"user": "j.engineer"})
    assert r_post.status_code == 200
    pkg_audits = [a for a in svc.store.audit_trail(did) if a["action"] == "project_package"]
    assert len(pkg_audits) == 1 and pkg_audits[0]["actor"] == "j.engineer"
