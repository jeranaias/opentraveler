"""Regression tests for OpenTraveler W2 findings in mfgr.api.package_zip."""

from __future__ import annotations

import io
import zipfile

from api_fakes import make_client, upload
from mfgr.api import package_zip
from mfgr.assembly import example as asm_example
from mfgr.assembly import tasks as asm_tasks
from mfgr.assembly.service import AssemblyService


def test_project_drafts_and_assemblies_filter_before_hydration(tmp_path, monkeypatch):
    """REM-OT-0105 & REM-OT-0107: _project_drafts and _project_assemblies avoid _q and only hydrate matching projects."""
    client, svc, _ = make_client(tmp_path)
    with client:
        d_alpha = upload(client, tmp_path, part_number="ALP-1", project="Alpha")
        d_beta = upload(client, tmp_path, part_number="BET-1", project="Beta")

        asm_svc = AssemblyService(store=svc.store, data_dir=tmp_path / "data", shop_fn=asm_example.shop)
        ex = asm_example.write(tmp_path / "ex")
        a_alpha = asm_svc.create(ex["bom"].read_bytes(), "bom.csv", "j.engineer", project="Alpha")
        a_beta = asm_svc.create(ex["bom"].read_bytes(), "bom.csv", "j.engineer", project="Beta")

        hydrated_drafts = []
        orig_get_draft = svc.store.get_draft

        def spy_get_draft(did):
            hydrated_drafts.append(did)
            return orig_get_draft(did)

        hydrated_asms = []
        orig_get_asm = asm_svc.get

        orig_q = asm_svc.store._q

        def spy_get_asm(aid):
            hydrated_asms.append(aid)
            monkeypatch.setattr(asm_svc.store, "_q", orig_q)
            try:
                return orig_get_asm(aid)
            finally:
                monkeypatch.setattr(asm_svc.store, "_q", fail_q)

        def fail_q(*_a, **_kw):
            raise AssertionError("_q should not be called directly by package_zip helpers")

        monkeypatch.setattr(svc.store, "get_draft", spy_get_draft)
        monkeypatch.setattr(asm_svc, "get", spy_get_asm)

        out_drafts = package_zip._project_drafts(svc, "Alpha")
        assert [d.id for d in out_drafts] == [d_alpha]
        assert d_beta not in hydrated_drafts

        monkeypatch.setattr(asm_svc.store, "_q", fail_q)
        orig_list = asm_svc.list

        def mocked_list(project=None, **kw):
            monkeypatch.setattr(asm_svc.store, "_q", orig_q)
            try:
                return orig_list(project=project, **kw)
            finally:
                monkeypatch.setattr(asm_svc.store, "_q", fail_q)

        monkeypatch.setattr(asm_svc, "list", mocked_list)
        out_asms = package_zip._project_assemblies(asm_svc, "Alpha")
        assert [a.id for a in out_asms] == [a_alpha.id]
        assert a_beta.id not in hydrated_asms


def test_build_zip_avoids_private_shop_helper_and_handles_edge_cases(tmp_path, monkeypatch):
    """REM-OT-0106, REM-OT-0109, REM-OT-0111: public shop loader, safe tokens, and resilient assembly docs."""
    client, svc, _ = make_client(tmp_path)
    with client:
        did = upload(client, tmp_path, part_number="..", project="Gamma")
        d = svc.store.get_draft(did)
        assert package_zip._safe_token("..") == "item"
        assert d is not None

        def fail_private_shop():
            raise AssertionError("_shop_or_none must not be called")

        monkeypatch.setattr(svc, "_shop_or_none", fail_private_shop)

        asm_svc = AssemblyService(store=svc.store, data_dir=tmp_path / "data", shop_fn=asm_example.shop)
        ex = asm_example.write(tmp_path / "ex2")
        a = asm_svc.create(ex["bom"].read_bytes(), "bom.csv", "j.engineer", project="Gamma")
        # Force approved state with empty serials list & simulate load_meshes failure
        with svc.store.tx():
            a_upd = a.model_copy(update={"status": "approved", "approved_by": "j.engineer",
                                         "approved_at": None, "serials": []})
            asm_svc._save(a_upd)

        def broken_meshes(*_a, **_kw):
            raise OSError("corrupt stl")

        monkeypatch.setattr(asm_tasks, "load_meshes", broken_meshes)
        zbytes, manifest = package_zip.build_project_package_zip(svc, "Gamma", asm_svc)
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            names = zf.namelist()
            assert "MANIFEST_SHA256.json" in names
            assert all(".." not in n.split("/") for n in names)
        assert any("meshes skipped" in n for n in manifest.get("notes", []))
