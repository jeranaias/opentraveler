"""Frame-sampled StepPlayer collision gate tests.

Verifies that:
1. ``mesh.orient_outward`` repairs inverted-normal and flipped-seam shells so neither WebGL
   FrontSide rendering nor TriBVH inside-solid checks ever see inside-out geometry.
2. ``collide.scene_steps(d, bounds=...)`` serves the exact same canonical path definition
   (``resolve_op_paths``) checked by ASM-10, even before collisions are cached.
3. ``support.scene_support(d)`` separates ``fixtures_during_insert`` and ``fixtures_after_insert``
   so StepPlayer hides post-seating clamps/cauls/push-rods until all moving parts finish seating.
4. ASM-10 (``collide.analyse``) samples the StepPlayer quadratic ease-out curve
   (``e = 1 - (1 - k)^2``, 25 frames/move), catching near-seating grazes that uniform 5 mm
   linear steps can jump over.
"""
from __future__ import annotations

import numpy as np

from mfgr.assembly import bvh, collide, mesh as M, support
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume


def _signed_vol(m: M.Mesh) -> float:
    a, b, c = m.v[m.f[:, 0]], m.v[m.f[:, 1]], m.v[m.f[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0


def test_orient_outward_repairs_inverted_and_seam_flip_shells():
    base = M.box(40.0, 40.0, 40.0)
    assert _signed_vol(base) > 0.0 and bvh.is_closed_mesh(base.f)

    # 1. Completely inverted mesh (negative signed volume)
    inv = M.Mesh(base.v.copy(), base.f[:, [0, 2, 1]].copy())
    assert _signed_vol(inv) < 0.0
    fixed_inv = M.orient_outward(inv)
    assert _signed_vol(fixed_inv) > 0.0
    assert bvh.is_closed_mesh(fixed_inv.f)

    # 2. Opposite-winding seam (2 faces flipped -> undirected closed, directed open)
    seam = M.Mesh(base.v.copy(), base.f.copy())
    seam.f[:2] = seam.f[:2][:, [0, 2, 1]]
    assert not bvh.is_closed_mesh(seam.f)
    fixed_seam = M.orient_outward(seam)
    assert _signed_vol(fixed_seam) > 0.0
    assert bvh.is_closed_mesh(fixed_seam.f)

    # 3. collide._bodies automatically repairs inverted meshes so inner overlap is detected
    bom = Bom(
        root="ASM",
        items={
            "ASM": AsmItem(part_number="ASM", kind="assembly", description="Root"),
            "OUTER": AsmItem(part_number="OUTER", kind="part", description="Outer", mesh="OUTER.glb"),
            "INNER": AsmItem(part_number="INNER", kind="part", description="Inner", mesh="INNER.glb"),
        },
        lines=[
            BomLine(id="L1", parent="ASM", child="OUTER", find=1, qty=1),
            BomLine(id="L2", parent="ASM", child="INNER", find=2, qty=1),
        ],
    )
    d = AssemblyDraft(
        id="asm_inv_test",
        root="ASM",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(seq=10, title="Place outer", consumes=[Consume(line="L1", qty=1)]),
            AsmOp(seq=20, title="Place inner", consumes=[Consume(line="L2", qty=1)],
                       paths={"L2": [[0.0, 0.0, 80.0], [0.0, 0.0, 0.0]]}),
        ],
    )
    meshes = {"OUTER": inv, "INNER": M.box(10.0, 10.0, 10.0)}
    col = collide.analyse(d, meshes, workers=1)
    assert any(c.kind == "interference" and not c.allowed for c in col.clashes), "Inverted outer mesh must still detect overlap"


def test_scene_steps_shares_canonical_path_and_support_splits_fixtures_after_insert():
    bom = Bom(
        root="ASM",
        items={
            "ASM": AsmItem(part_number="ASM", kind="assembly", description="Root"),
            "BASE": AsmItem(part_number="BASE", kind="part", description="Base", mesh="BASE.glb"),
            "TOP": AsmItem(part_number="TOP", kind="part", description="Top", mesh="TOP.glb"),
            "FX-JIG": AsmItem(part_number="FX-JIG", kind="fixture", description="Base jig",
                              mesh="FX-JIG.glb", placement=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
            "FX-CAUL": AsmItem(part_number="FX-CAUL", kind="fixture", description="Top clamping caul",
                               mesh="FX-CAUL.glb", placement=[1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
        },
        lines=[
            BomLine(id="L1", parent="ASM", child="BASE", find=1, qty=1),
            BomLine(id="L2", parent="ASM", child="TOP", find=2, qty=1),
        ],
    )
    meshes = {
        "BASE": M.box(100.0, 100.0, 10.0, center=(0.0, 0.0, 5.0)),
        "TOP": M.box(100.0, 100.0, 10.0, center=(0.0, 0.0, 15.0)),
        "FX-JIG": M.box(120.0, 120.0, 10.0, center=(0.0, 0.0, -5.0)),
        "FX-CAUL": M.box(120.0, 120.0, 12.0, center=(0.0, 0.0, 26.2)),  # sits 0.2 mm above TOP, directly in its -Z drop path
    }
    bounds = {k: m.bounds for k, m in meshes.items()}
    d = AssemblyDraft(
        id="asm_fai_test",
        root="ASM",
        ebom=bom,
        mbom=bom,
        operations=[
            AsmOp(seq=10, title="Place base on jig", consumes=[Consume(line="L1", qty=1)],
                       fixtures=["FX-JIG"]),
            AsmOp(seq=20, title="Drop top onto base then clamp caul", consumes=[Consume(line="L2", qty=1)],
                       fixtures=["FX-JIG", "FX-CAUL"], fixtures_after_insert=("FX-CAUL",)),
        ],
    )
    # 1. Even with d.collisions is None, scene_steps MUST serve the exact canonical default_path
    assert d.collisions is None
    st = collide.scene_steps(d, bounds=bounds)
    canon = collide.resolve_op_paths(d, bounds=bounds)
    assert st["10"]["paths"] == canon["10"]
    assert st["20"]["paths"] == canon["20"]
    assert "L2" in st["20"]["paths"] and st["20"]["paths"]["L2"][-1] == [0.0, 0.0, 0.0]

    # 2. scene_support MUST split fixtures_during_insert vs fixtures_after_insert
    sup = support.scene_support(d)["ops"]["20"]
    assert sup["fixtures"] == ["FX-JIG", "FX-CAUL"]
    assert sup["fixtures_during_insert"] == ["FX-JIG"]
    assert sup["fixtures_after_insert"] == ["FX-CAUL"]

    # 3. With fixtures_after_insert, BOTH ASM-10 and 25-frame StepPlayer check report 0 overlaps
    col = collide.analyse(d, meshes, workers=1)
    assert [c for c in col.clashes if not c.allowed] == []
    assert collide.check_player_frames(d, meshes, n_frames=25, tol_mm=0.2) == []

    # 4. Control: removing fixtures_after_insert MUST flag FX-CAUL in BOTH ASM-10 and check_player_frames
    d.operations[1].fixtures_after_insert = ()
    col_bad = collide.analyse(d, meshes, workers=1)
    assert any(c.kind == "path" and c.b == "fx:FX-CAUL" for c in col_bad.clashes)
    hits_bad = collide.check_player_frames(d, meshes, n_frames=25, tol_mm=0.2)
    assert any(h["b"] == "fx:FX-CAUL" for h in hits_bad)


def test_wp04_asm10_catches_quadratic_ease_out_player_graze():
    """A narrow obstacle sitting strictly between uniform 5 mm linear stations (e.g. dx = -3.12 mm
    on a 200 mm move, matching k=21/24 -> e=0.984375) must be caught by BOTH ASM-10 and
    check_player_frames()."""
    bom = Bom(
        root="ASM",
        items={
            "ASM": AsmItem(part_number="ASM", kind="assembly", description="Root"),
            "BEVEL": AsmItem(part_number="BEVEL", kind="part", description="Tip bevel obstacle", mesh="BEVEL.glb"),
            "STRIP": AsmItem(part_number="STRIP", kind="part", description="Swept strip", mesh="STRIP.glb"),
        },
        lines=[
            BomLine(id="L1", parent="ASM", child="BEVEL", find=1, qty=1),
            BomLine(id="L2", parent="ASM", child="STRIP", find=2, qty=1),
        ],
    )
    # STRIP sits at x=[0..2] seated; BEVEL sits at x=[-3.6..-2.6] (width 1.0 mm), clear of STRIP at x=0 and at x=-5.0!
    # At quadratic ease-out frame k=21/24 (e=0.984375), dx = -200*(1-0.984375) = -3.125 mm -> STRIP x=[-3.125..-1.125],
    # overlapping BEVEL by ~0.525 mm (> 0.2 mm)! Uniform 5 mm steps hit -5.0 (x=[-5..-3], overlap=0.6? Wait: pick STRIP width 1.2 mm!)
    # With STRIP x=[0..1.2] and BEVEL x=[-3.3..-2.1] (width 1.2 mm):
    # - at dx=0: STRIP [0, 1.2] vs BEVEL [-3.3, -2.1] -> clear by 2.1 mm
    # - at dx=-5.0: STRIP [-5.0, -3.8] vs BEVEL [-3.3, -2.1] -> clear by 0.5 mm
    # - at dx=-3.125 (k=21/24): STRIP [-3.125, -1.925] vs BEVEL [-3.3, -2.1] -> overlaps by 1.025 mm!
    meshes = {
        "BEVEL": M.box(1.2, 20.0, 20.0, center=(-2.7, 0.0, 0.0)),
        "STRIP": M.box(1.2, 10.0, 10.0, center=(0.6, 0.0, 0.0)),
    }
    d = AssemblyDraft(
        id="asm_ease_graze",
        root="ASM",
        ebom=bom,
        mbom=bom,
        tolerances={"interference_mm": 0.2, "path_step_mm": 5.0, "path_clearance_mm": 0.0},
        operations=[
            AsmOp(seq=10, title="Place bevel", consumes=[Consume(line="L1", qty=1)]),
            AsmOp(seq=20, title="Slide strip in", consumes=[Consume(line="L2", qty=1)],
                       paths={"L2": [[-200.0, 0.0, 0.0], [0.0, 0.0, 0.0]]}),
        ],
    )
    col = collide.analyse(d, meshes, workers=1)
    path_clashes = [c for c in col.clashes if c.kind == "path" and not c.allowed]
    assert path_clashes, "ASM-10 must catch ease-out graze between uniform 5 mm stations"
    hits = collide.check_player_frames(d, meshes, n_frames=25, tol_mm=0.2)
    assert any(h["op"] == 20 and h["depth_mm"] > 0.2 for h in hits)
