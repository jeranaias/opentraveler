"""Wave 2 regression tests for src/mfgr/assembly/tasks.py (OT-W2-ASSEMBLY-TASKS-PY)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mfgr.assembly import example, mesh as mesh_mod, tasks
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume


def _draft_and_meshes(tmp_path: Path) -> tuple[AssemblyDraft, Path]:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "P1": AsmItem(part_number="P1", kind="part", description="Part 1", mesh="P1.glb"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1)],
    )
    d = AssemblyDraft(
        id="asm_tsk_w2",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Place 1", consumes=[Consume(line="L001", qty=1)])],
    )
    mdir = tmp_path / "meshes"
    mdir.mkdir(parents=True, exist_ok=True)
    mesh_mod.write_glb(mesh_mod.box(30.0, 30.0, 10.0), mdir / "P1.glb")
    return d, mdir


def test_tasks_reject_path_traversal_and_escape_job_root_rem_ot_0470(tmp_path: Path) -> None:
    job_root = tmp_path / "sandbox"
    job_root.mkdir()
    outside = tmp_path / "outside.stl"
    mesh_mod.write_stl(mesh_mod.box(10.0, 10.0, 10.0), outside)

    with pytest.raises(ValueError, match="job_root|traversal"):
        tasks.convert_meshes(
            [{"pn": "P1", "src": str(outside), "dest": "out/P1.glb"}],
            job_root=job_root,
        )

    with pytest.raises(ValueError, match="traversal"):
        tasks.convert_meshes(
            [{"pn": "P1", "src": "../outside.stl", "dest": "out/P1.glb"}],
        )

    d, mdir = _draft_and_meshes(job_root)
    with pytest.raises(ValueError, match="job_root|traversal"):
        tasks.build_document(
            d,
            "kits.html",
            str(tmp_path / "escape_kits.html"),
            str(mdir),
            example.shop(),
            job_root=job_root,
        )


def test_convert_meshes_avoids_discarded_decimation_and_duplicate_orient_rem_ot_0471(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "closed.stl"
    dest = tmp_path / "closed.glb"
    mesh_mod.write_stl(mesh_mod.box(20.0, 20.0, 20.0), src)

    decimate_calls = 0
    orient_calls = 0
    orig_dec = mesh_mod.decimate
    orig_ori = mesh_mod.orient_outward

    def _dec(m, target):
        nonlocal decimate_calls
        decimate_calls += 1
        return orig_dec(m, target)

    def _ori(m):
        nonlocal orient_calls
        orient_calls += 1
        return orig_ori(m)

    monkeypatch.setattr(tasks, "VIEWER_MAX_FACES", 10)  # box has 12 faces -> between 1x and 4x threshold
    monkeypatch.setattr(mesh_mod, "decimate", _dec)
    monkeypatch.setattr(mesh_mod, "orient_outward", _ori)

    res = tasks.convert_meshes([{"pn": "CLOSED", "src": str(src), "dest": str(dest)}])
    assert res["meshes"] == {"CLOSED": "closed.glb"}
    assert decimate_calls == 0
    assert orient_calls == 1


def test_document_requires_shop_and_records_sha256_rem_ot_0472_0469(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d, mdir = _draft_and_meshes(tmp_path)
    with pytest.raises(ValueError, match="shop"):
        tasks.document(
            {"draft": d.model_dump_json(), "kind": "kits.html", "dest": str(tmp_path / "kits.html"), "meshes_dir": str(mdir)},
            lambda _s: None,
        )

    shop = example.shop()
    out = tasks.document(
        {
            "draft": d.model_dump_json(),
            "kind": "kits.html",
            "dest": str(tmp_path / "kits.html"),
            "meshes_dir": str(mdir),
            "shop": shop.model_dump_json(),
        },
        lambda _s: None,
    )
    assert out["shop_sha256"] and len(out["shop_sha256"]) == 16
    assert (tmp_path / "kits.html").is_file()

    # Atomic replace failure cleans up temp file instead of clobbering dest or leaking .tmp
    dest = tmp_path / "atomic_contacts.json"
    monkeypatch.setattr(os, "replace", lambda _s, _d: (_ for _ in ()).throw(OSError("replace boom")))
    with pytest.raises(OSError, match="replace boom"):
        tasks._atomic_write_text(dest, "{}")
    assert not dest.exists()
    assert not list(tmp_path.glob(f".{dest.name}.*"))
