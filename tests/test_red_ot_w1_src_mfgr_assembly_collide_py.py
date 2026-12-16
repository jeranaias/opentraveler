"""Regression tests for src/mfgr/assembly/collide.py (REM-OT-0204, 0210, 0211, 0212)."""

from __future__ import annotations

import numpy as np

from mfgr.assembly import collide, mesh as M
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Clash, Collisions, Consume


def test_thin_wall_bisect_checks_midpoint_before_sub_step_skip_rem_ot_0204() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "WALL": AsmItem(part_number="WALL", kind="part", description="Wall", mesh="W.glb"),
            "BLADE": AsmItem(part_number="BLADE", kind="part", description="Blade", mesh="B.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="WALL", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="BLADE", find=2, qty=1),
        ],
    )
    d = AssemblyDraft(id="asm_bis", root="TOP", ebom=bom, mbom=bom)
    bodies, _ = collide._bodies(
        d,
        {
            "WALL": M.box(2.0, 20.0, 20.0, (0.0, 0.0, 0.0)),
            "BLADE": M.box(2.0, 10.0, 10.0, (0.0, 0.0, 0.0)),
        },
    )
    for i, b in enumerate(bodies.values()):
        b.sample(None, seed=i + 1)
    # Segment length = 6.0 <= sub_step=10.0 with overlap right at midpoint off=(0,0,0)
    dep, _at, frac = collide._thin_wall_bisect_hit(
        bodies["L002"],
        bodies["L001"],
        0.2,
        np.array([-3.0, 0.0, 0.0]),
        np.array([3.0, 0.0, 0.0]),
        0.0,
        1.0,
        sub_step=10.0,
        max_depth=3,
    )
    assert dep > 0.0
    assert frac == 0.5


def test_thread_branch_preserves_certified_envelope_rem_ot_0210(monkeypatch) -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "P1": AsmItem(part_number="P1", kind="part", description="P1", mesh="P1.glb"),
            "P2": AsmItem(part_number="P2", kind="part", description="P2", mesh="P2.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="P2", find=2, qty=1),
        ],
    )
    d = AssemblyDraft(
        id="asm_thr",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(seq=10, title="First", consumes=[Consume(line="L001", qty=1)]),
            AsmOp(seq=20, title="Second", consumes=[Consume(line="L002", qty=1)],
                  paths={"L002": [[0.0, 0.0, 120.0], [0.0, 0.0, 0.0]]}),
        ],
    )
    meshes = {
        "P1": M.box(40.0, 40.0, 10.0, (0.0, 0.0, 5.0)),
        "P2": M.box(20.0, 20.0, 10.0, (0.0, 0.0, 25.0)),
    }
    calls: list[tuple[int, float | None]] = []
    orig_build = collide.Body.build_envelope

    def _spy_build(self, max_faces=collide.DECIMATE_TARGET_FACES, max_error_mm=None):
        calls.append((max_faces, max_error_mm))
        return orig_build(self, max_faces=max_faces, max_error_mm=max_error_mm)

    monkeypatch.setattr(collide.Body, "build_envelope", _spy_build)
    monkeypatch.setattr(collide, "_is_daemon_process", lambda: True)
    monkeypatch.setattr(collide, "MP_MIN_TASKS", 1)
    collide.analyse(d, meshes, workers=2, decimate_error_mm=0.25)
    assert len(calls) == len(meshes) and calls == [(collide.DECIMATE_TARGET_FACES, 0.25)] * len(meshes)


def test_scene_steps_rejects_stale_collisions_provenance_rem_ot_0212() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "P1": AsmItem(part_number="P1", kind="part", description="P1", mesh="P1.glb"),
        },
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, qty=1)],
    )
    meshes = {"P1": M.box(20.0, 20.0, 10.0, (0.0, 0.0, 5.0))}
    bounds = {"P1": meshes["P1"].bounds}
    d = AssemblyDraft(
        id="asm_st",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Place", consumes=[Consume(line="L001", qty=1)])],
    )
    d.collisions = Collisions(
        key="stale_key_not_matching",
        tol_mm=0.2,
        step_mm=5.0,
        clashes=[Clash(kind="path", op=10, a="L001", b="GHOST", depth_mm=5.0)],
        paths={"10": {"L001": [[999.0, 0.0, 0.0], [0.0, 0.0, 0.0]]}},
    )
    st = collide.scene_steps(d, bounds=bounds)
    assert st["10"]["collisions_stale"] is True
    assert st["10"]["clashes"] == []
    assert st["10"]["paths"]["L001"] != [[999.0, 0.0, 0.0], [0.0, 0.0, 0.0]]


def test_check_player_frames_uses_exact_winding_and_path_clearance_rem_ot_0211() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "BASE": AsmItem(part_number="BASE", kind="part", description="Base", mesh="BASE.glb"),
            "MOV": AsmItem(part_number="MOV", kind="part", description="Moving", mesh="MOV.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="BASE", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="MOV", find=2, qty=1),
        ],
    )
    # BASE top at z=10, MOV bottom passes at z=9.88 -> 0.12 mm overlap.
    # With interference_mm=0.20 and path_clearance_mm=0.15 => path_tol = 0.05 mm.
    meshes = {
        "BASE": M.box(40.0, 40.0, 10.0, (0.0, 0.0, 5.0)),
        "MOV": M.box(10.0, 10.0, 10.0, (0.0, 0.0, 14.88)),
    }
    d = AssemblyDraft(
        id="asm_plr",
        root="TOP",
        ebom=bom,
        mbom=bom,
        tolerances={"interference_mm": 0.2, "path_clearance_mm": 0.15},
        operations=[
            AsmOp(seq=10, title="Base", consumes=[Consume(line="L001", qty=1)]),
            AsmOp(
                seq=20,
                title="Slide",
                consumes=[Consume(line="L002", qty=1)],
                paths={"L002": [[-100.0, 0.0, 0.0], [0.0, 0.0, 0.0]]},
            ),
        ],
    )
    hits = collide.check_player_frames(d, meshes)
    assert hits and hits[0]["b"] == "L001"
    assert hits[0]["tol_mm"] == 0.05
