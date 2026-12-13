"""Regression tests for src/mfgr/assembly/feasibility.py (REM-OT-0303, 0305, 0306)."""

from __future__ import annotations

from mfgr.assembly import collide, feasibility, mesh as M, support
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume


def test_engagement_zone_caps_tolerance_and_keeps_thin_wall_bisection_rem_ot_0306() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "BAFFLE": AsmItem(part_number="BAFFLE", kind="part", description="Thin baffle", mesh="B.glb"),
            "PANEL": AsmItem(part_number="PANEL", kind="part", description="Panel", mesh="P.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="BAFFLE", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="PANEL", find=2, qty=1),
        ],
    )
    # Mis-placed panel overlaps baffle by 5.0 mm even with allow_overlap:
    # capped engagement tolerance must reject deep overlap instead of inflating tol >= d_seat.
    meshes = {
        "BAFFLE": M.box(2.0, 80.0, 40.0, (0.0, 0.0, 20.0)),
        "PANEL": M.box(40.0, 40.0, 10.0, (16.0, 0.0, 20.0)),  # overlaps x=-1..+1 by 5.0 mm (PANEL x=-4..36)
    }
    d = AssemblyDraft(
        id="asm_eng",
        root="TOP",
        ebom=bom,
        mbom=bom,
        allow_overlap=[{"a": "PANEL", "b": "BAFFLE", "reason": "test allow"}],
        operations=[
            AsmOp(seq=10, title="Baffle", consumes=[Consume(line="L001", qty=1)]),
            AsmOp(
                seq=20,
                title="Panel",
                consumes=[Consume(line="L002", qty=1)],
                paths={"L002": [[0.0, 0.0, 60.0], [0.0, 0.0, 0.0]]},
            ),
        ],
    )
    rep = feasibility.analyse(d, meshes)
    assert any(f.kind == "path_through_solid" and f.op == 20 for f in rep.findings)


def test_reuse_collisions_cannot_mark_path_clear_without_strict_sweep_rem_ot_0305(monkeypatch) -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "WALL": AsmItem(part_number="WALL", kind="part", description="Wall", mesh="W.glb"),
            "PIN": AsmItem(part_number="PIN", kind="part", description="Pin", mesh="P.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="WALL", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="PIN", find=2, qty=1),
        ],
    )
    meshes = {
        "WALL": M.box(1.5, 60.0, 60.0, (0.0, 0.0, 0.0)),
        "PIN": M.box(1.5, 10.0, 10.0, (5.0, 0.0, 0.0)),
    }
    d = AssemblyDraft(
        id="asm_reuse",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(seq=10, title="Wall", consumes=[Consume(line="L001", qty=1)]),
            AsmOp(
                seq=20,
                title="Pin straight through thin wall",
                consumes=[Consume(line="L002", qty=1)],
                paths={"L002": [[-6.0, 0.0, 0.0], [0.0, 0.0, 0.0]]},  # stride misses thin wall at x=0 without bisect!
            ),
        ],
    )
    ck = support.contacts_key(d)
    col = collide.analyse(d, meshes, contacts_key=ck, workers=1)
    # Force an empty ASM-10 clashes list with matching key to exercise strict sweep bypass protection
    col.clashes = []
    d.collisions = col
    d.contacts = support.compute_contacts(d, meshes)

    calls: list[tuple[int, str]] = []
    orig_strict = feasibility._check_strict_swept_path

    def _spy_strict(op_seq, lead, *args, **kwargs):
        calls.append((op_seq, lead))
        return orig_strict(op_seq, lead, *args, **kwargs)

    monkeypatch.setattr(feasibility, "_check_strict_swept_path", _spy_strict)
    feasibility.analyse(d, meshes, contacts_key=ck, reuse_collisions=True)
    assert any(op == 20 and lead == "L002" for op, lead in calls)


def test_move_with_formed_in_place_lead_does_not_exempt_rigid_companion_rem_ot_0303() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly", description="Root"),
            "WALL": AsmItem(part_number="WALL", kind="part", description="Wall", mesh="W.glb"),
            "TAPE": AsmItem(
                part_number="TAPE", kind="part", description="Seal tape", mesh="T.glb", tags=["formed_in_place"]
            ),
            "BAR": AsmItem(part_number="BAR", kind="part", description="Rigid bar", mesh="B.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="WALL", find=1, qty=1),
            BomLine(id="L002", parent="TOP", child="TAPE", find=2, qty=1),
            BomLine(id="L003", parent="TOP", child="BAR", find=3, qty=1),
        ],
    )
    meshes = {
        "WALL": M.box(80.0, 80.0, 10.0, (0.0, 0.0, 40.0)),
        "TAPE": M.box(10.0, 10.0, 2.0, (0.0, 0.0, 5.0)),
        "BAR": M.box(10.0, 10.0, 10.0, (0.0, 0.0, 5.0)),
    }
    d = AssemblyDraft(
        id="asm_fip",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(seq=10, title="Roof wall", consumes=[Consume(line="L001", qty=1)]),
            AsmOp(
                seq=20,
                title="Tape and rigid bar",
                consumes=[Consume(line="L002", qty=1), Consume(line="L003", qty=1)],
                move_with={"L003": "L002"},
                formed_in_place=["L002"],
                paths={"L002": [[0.0, 0.0, 80.0], [0.0, 0.0, 0.0]]},
            ),
        ],
    )
    rep = feasibility.analyse(d, meshes)
    assert any(f.op == 20 and f.kind == "path_through_solid" for f in rep.findings)
