"""Regression tests for src/mfgr/assembly/tasks.py (REM-OT-0466, REM-OT-0467, REM-OT-0468)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mfgr.assembly import mesh as mesh_mod, support, tasks
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume


def _draft_and_meshes(tmp_path: Path, *, write_p2: bool = True) -> tuple[AssemblyDraft, Path]:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "P1": AsmItem(part_number="P1", kind="part", description="Part 1", mesh="P1.glb"),
            "P2": AsmItem(part_number="P2", kind="part", description="Part 2", mesh="P2.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="P2", find=2, qty=1),
        ],
    )
    d = AssemblyDraft(
        id="asm_tsk",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(seq=10, title="Place 1", consumes=[Consume(line="L001", qty=1)]),
            AsmOp(seq=20, title="Place 2", consumes=[Consume(line="L002", qty=1)]),
        ],
    )
    mdir = tmp_path / "meshes"
    mdir.mkdir(parents=True, exist_ok=True)
    mesh_mod.write_glb(mesh_mod.box(40.0, 40.0, 10.0), mdir / "P1.glb")
    if write_p2:
        mesh_mod.write_glb(mesh_mod.box(20.0, 20.0, 10.0), mdir / "P2.glb")
    return d, mdir


def test_convert_meshes_isolates_failures_and_creates_parent_atomically_rem_ot_0468(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good_stl = tmp_path / "good.stl"
    bad_write_stl = tmp_path / "bad_write.stl"
    mesh_mod.write_stl(mesh_mod.box(30.0, 30.0, 10.0), good_stl)
    mesh_mod.write_stl(mesh_mod.box(20.0, 20.0, 10.0), bad_write_stl)

    dest_good = tmp_path / "nested" / "good.glb"
    dest_fail = tmp_path / "nested" / "bad_write.glb"
    real_write_glb = mesh_mod.write_glb

    def _flaky_write(m, path):
        if Path(path).name.startswith(".bad_write.glb"):
            Path(path).write_bytes(b"glTFpartial")
            raise OSError("simulated disk write failure")
        return real_write_glb(m, path)

    monkeypatch.setattr(mesh_mod, "write_glb", _flaky_write)

    res = tasks.convert_meshes(
        [
            {"pn": "GOOD", "src": str(good_stl), "dest": str(dest_good)},
            {"pn": "BAD", "src": str(bad_write_stl), "dest": str(dest_fail)},
        ]
    )
    assert res["meshes"] == {"GOOD": "good.glb"}
    assert "BAD" in res["errors"]
    assert dest_good.is_file()
    assert not dest_fail.exists()
    assert not dest_fail.with_name(".bad_write.glb.tmp").exists()


def test_missing_meshes_fail_worker_gates_explicitly_rem_ot_0466(tmp_path: Path) -> None:
    d, mdir = _draft_and_meshes(tmp_path, write_p2=False)
    loaded, missing = tasks.load_meshes_checked(d, mdir)
    assert set(loaded) == {"P1"}
    assert missing == ["P2"]

    ck = support.contacts_key(d)
    c = support.compute_contacts(d, {"P1": loaded["P1"], "P2": mesh_mod.box(20.0, 20.0, 10.0)})
    (tmp_path / f"contacts_{ck}.json").write_text(c.model_dump_json(), encoding="utf-8")
    args = {
        "draft": d.model_dump_json(),
        "meshes_dir": str(mdir),
        "dest": str(tmp_path / "out.json"),
        "contacts_key": ck,
    }
    for fn in (tasks.collisions, tasks.contacts, tasks.feasibility):
        with pytest.raises(ValueError, match="P2"):
            fn(args, lambda _msg: None)


def test_empty_or_stale_contacts_key_rejected_rem_ot_0467(tmp_path: Path) -> None:
    d, mdir = _draft_and_meshes(tmp_path, write_p2=True)
    base_args = {
        "draft": d.model_dump_json(),
        "meshes_dir": str(mdir),
        "dest": str(tmp_path / "out.json"),
    }
    # 1. Missing / empty contacts_key
    for fn in (tasks.collisions, tasks.feasibility):
        with pytest.raises(ValueError, match="contacts_key"):
            fn(dict(base_args), lambda _msg: None)

    # 2. Stale contacts_key not matching draft hash
    with pytest.raises(ValueError, match="stale"):
        tasks.collisions({**base_args, "contacts_key": "deadbeef00000000"}, lambda _msg: None)

    # 3. Matching key but absent contacts artifact
    ck = support.contacts_key(d)
    with pytest.raises(FileNotFoundError, match=ck):
        tasks.collisions({**base_args, "contacts_key": ck}, lambda _msg: None)

    # 4. Corrupt / stale-key contacts file on disk
    bad_payload = json.dumps({"key": "wrong", "tol_mm": 0.2, "pairs": []})
    (tmp_path / f"contacts_{ck}.json").write_text(bad_payload, encoding="utf-8")
    with pytest.raises(ValueError, match="stale"):
        tasks.feasibility({**base_args, "contacts_key": ck}, lambda _msg: None)
