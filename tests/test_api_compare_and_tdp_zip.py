"""RC-CODE-21 tests (part 2): deterministic GET /api/compare revision diff and
complete Technical Data Package (TDP) ZIP with SHA-256 manifest verification."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest

from api_fakes import make_client, upload
from mfgr.assembly import example

U = {"X-User": "a.reviewer"}


def test_revision_compare_returns_exact_added_removed_and_mass_changed(tmp_path):
    client, _svc, _backend = make_client(tmp_path)
    with client:
        # Base revision A.1 (project RevA1)
        upload(client, tmp_path, part_number="SYN-KEEP-100", revision="A.1",
               material="6061-T6", quantity="10", project="RevA1", mass_kg="0.500")
        upload(client, tmp_path, part_number="SYN-MOD-200", revision="A.1",
               material="6061-T6", quantity="10", project="RevA1", mass_kg="0.250")
        upload(client, tmp_path, part_number="SYN-REM-300", revision="A.1",
               material="6061-T6", quantity="10", project="RevA1", mass_kg="0.120")

        # Target revision A.2 (project RevA2)
        upload(client, tmp_path, part_number="SYN-KEEP-100", revision="A.1",
               material="6061-T6", quantity="10", project="RevA2", mass_kg="0.500")
        upload(client, tmp_path, part_number="SYN-MOD-200", revision="A.2",
               material="7075-T6", quantity="10", project="RevA2", mass_kg="0.310")
        upload(client, tmp_path, part_number="SYN-ADD-400", revision="A.2",
               material="6061-T6", quantity="10", project="RevA2", mass_kg="0.200")

        # Project comparison
        r = client.get("/api/compare?base_project=RevA1&target_project=RevA2", headers=U)
        assert r.status_code == 200, r.text
        diff = r.json()
        assert [p["part_number"] for p in diff["added"]] == ["SYN-ADD-400"]
        assert [p["part_number"] for p in diff["removed"]] == ["SYN-REM-300"]
        assert diff["unchanged"] == ["SYN-KEEP-100"]
        assert len(diff["changed"]) == 1
        ch = diff["changed"][0]
        assert ch["part_number"] == "SYN-MOD-200"
        assert ch["base_revision"] == "A.1" and ch["target_revision"] == "A.2"
        assert ch["mass_delta_kg"] == pytest.approx(0.06, abs=1e-6)
        assert {"revision", "material", "mass_kg"} <= set(ch["changes"])
        # Total mass delta: +0.200 (added) - 0.120 (removed) + 0.060 (changed) = +0.140 kg
        assert diff["summary"]["total_mass_delta_kg"] == pytest.approx(0.14, abs=1e-6)

        # Revision comparison (?base_rev=A.1&target_rev=A.2)
        r_rev = client.get("/api/compare?base_rev=A.1&target_rev=A.2", headers=U)
        assert r_rev.status_code == 200, r_rev.text
        rdiff = r_rev.json()
        assert [p["part_number"] for p in rdiff["added"]] == ["SYN-ADD-400"]
        assert [p["part_number"] for p in rdiff["removed"]] == ["SYN-KEEP-100", "SYN-REM-300"]
        assert len(rdiff["changed"]) == 1 and rdiff["changed"][0]["part_number"] == "SYN-MOD-200"

        # Missing params -> 422
        assert client.get("/api/compare", headers=U).status_code == 422


def test_project_package_zip_contains_all_sections_and_verified_sha256_manifest(tmp_path):
    client, svc, _backend = make_client(tmp_path)
    asm_files = example.write(tmp_path / "ex")
    with client:
        # Upload part with attached 1:1 cut_dxf into project TDPDemo
        step_bytes = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
        cut_bytes = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
        r_up = client.post(
            "/api/parts",
            files=[
                ("file", ("syn_rib_100.step", step_bytes, "application/step")),
                ("cut_dxf", ("syn_rib_100_cut.dxf", cut_bytes, "application/dxf")),
            ],
            data={
                "part_number": "SYN-RIB-100",
                "revision": "A.1",
                "material": "6061-T6",
                "quantity": "15",
                "project": "TDPDemo",
                "user": "a.reviewer",
            },
        )
        assert r_up.status_code == 202, r_up.text

        # Also import an assembly in the same project
        asm_up = [
            ("bom", ("bom.csv", asm_files["bom"].read_bytes(), "text/csv")),
            ("sequence", ("sequence.json", asm_files["sequence"].read_bytes(), "application/json")),
        ]
        r_asm = client.post(
            "/api/assemblies?sync=true",
            files=asm_up,
            data={"project": "TDPDemo", "user": "a.reviewer"},
        )
        assert r_asm.status_code == 201, r_asm.text

        audit_before = svc.store._q("SELECT COUNT(*) AS n FROM audit")[0]["n"]

        # GET /api/projects/{project}/package.zip is read-only and streams a valid ZIP
        r_zip = client.get("/api/projects/TDPDemo/package.zip", headers=U)
        assert r_zip.status_code == 200, r_zip.text
        assert r_zip.headers["content-type"] == "application/zip"
        assert svc.store._q("SELECT COUNT(*) AS n FROM audit")[0]["n"] == audit_before

        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            names = set(zf.namelist())
            assert "MANIFEST_SHA256.json" in names
            assert "01_bom/ebom.csv" in names
            assert "01_bom/quote.csv" in names
            assert "02_drawings/SYN-RIB-100_A.1.pdf" in names
            assert "02_drawings/SYN-RIB-100_A.1.dxf" in names
            assert "03_travelers/SYN-RIB-100_A.1_traveler.pdf" in names
            assert "04_cut_profiles/SYN-RIB-100_cut.dxf" in names
            assert any(n.startswith("05_assemblies/") and n.endswith("_drawing.pdf") for n in names)
            assert any(n.startswith("05_assemblies/") and n.endswith("_booklet.pdf") for n in names)
            assert any(n.startswith("05_assemblies/") and n.endswith("_kits.pdf") for n in names)
            assert any(n.startswith("05_assemblies/") and n.endswith("_traveler.pdf") for n in names)

            manifest = json.loads(zf.read("MANIFEST_SHA256.json").decode("utf-8"))
            assert manifest["project"] == "TDPDemo"
            assert manifest["release_status"] == "DRAFT"
            assert manifest["contains_unapproved_drafts"] is True

            # Verify EVERY bundled file matches its SHA-256 digest and byte size in MANIFEST_SHA256.json
            manifest_paths = {entry["path"]: entry for entry in manifest["files"]}
            non_manifest = names - {"MANIFEST_SHA256.json"}
            assert set(manifest_paths) == non_manifest
            for path, meta in manifest_paths.items():
                raw = zf.read(path)
                assert len(raw) == meta["bytes"], path
                assert hashlib.sha256(raw).hexdigest() == meta["sha256"], path
                assert meta["status"] == "DRAFT"

        # POST /api/projects/{project}/package.zip also succeeds
        r_post = client.post("/api/projects/TDPDemo/package.zip", headers=U)
        assert r_post.status_code == 200 and r_post.content[:2] == b"PK"

        # Unknown project -> 404
        assert client.get("/api/projects/NoSuchProject/package.zip", headers=U).status_code == 404
