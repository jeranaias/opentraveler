"""Wave 2 regression tests for src/mfgr/assembly/collide.py Part 2 (OT-W2-ASSEMBLY-COLLIDE-PY-P2)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from mfgr.assembly import collide
from mfgr.assembly import mesh as M
from mfgr.assembly.model import AssemblyDraft, AsmItem, AsmOp, Bom, BomLine, Consume, mat4_translate


def test_stations_samples_midpoint_on_short_segment_rem_ot_0207() -> None:
    R = np.eye(3)
    # 2 mm segment << default 5 mm step must sample interior midpoint as well as t=0!
    stations = collide._stations(
        [[0.0, 0.0, 2.0], [0.0, 0.0, 0.0]],
        R,
        step=5.0,
        include_player_frames=False,
    )
    fracs = [fr for fr, _ in stations]
    assert len(fracs) >= 2
    assert any(0.4 < fr < 0.6 for fr in fracs)


def test_fixtures_after_insert_normalized_when_prefixed_rem_ot_0205_0213() -> None:
    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", mesh="p1.glb"),
            "FX-CLAMP": AsmItem(
                part_number="FX-CLAMP", kind="fixture", placement=mat4_translate(0.0, 0.0, 30.0), box_mm=(40.0, 40.0, 10.0)
            ),
        },
        lines=[BomLine(id="L001", parent="TOP", child="P1", find=1, placement=mat4_translate(0.0, 0.0, 0.0))],
    )
    # Mixed prefixed "fx:FX-CLAMP" in fixtures and bare "FX-CLAMP" in fixtures_after_insert!
    op = AsmOp(
        seq=10,
        title="Insert under post-clamp",
        consumes=[Consume(line="L001", qty=1)],
        fixtures=["fx:FX-CLAMP"],
        fixtures_after_insert=("FX-CLAMP",),
        paths={"L001": [[0.0, 0.0, 80.0], [0.0, 0.0, 0.0]]},
    )
    d = AssemblyDraft(id="f1", root="TOP", ebom=bom, mbom=bom, operations=[op])
    meshes = {"P1": M.box(20.0, 20.0, 10.0, center=(0.0, 0.0, 5.0))}

    col = collide.analyse(d, meshes, workers=1)
    assert [c for c in col.clashes if c.kind == "path"] == []
    hits = collide.check_player_frames(d, meshes, n_frames=12, tol_mm=0.2)
    assert hits == []


def test_op_obstacle_cache_thread_safe_and_unchecked_mesh_reported_rem_ot_0214_0217() -> None:
    m = M.box(10.0, 10.0, 10.0)
    b = collide.Body(key="L001", v=m.v, f=m.f)
    cache = collide._OpObstacleCache({"L001": b})
    with ThreadPoolExecutor(max_workers=4) as pool:
        trees = list(pool.map(lambda _: cache.get(("L001",)), range(8)))
    assert all(t is trees[0] for t in trees)

    bom = Bom(
        root="TOP",
        items={
            "TOP": AsmItem(part_number="TOP", kind="assembly"),
            "P1": AsmItem(part_number="P1", mesh="p1.glb"),
            "MISSING": AsmItem(part_number="MISSING", mesh="missing.glb"),
        },
        lines=[
            BomLine(id="L001", parent="TOP", child="P1", find=1),
            BomLine(id="L002", parent="TOP", child="MISSING", find=2),
        ],
    )
    d = AssemblyDraft(
        id="u1",
        root="TOP",
        ebom=bom,
        mbom=bom,
        operations=[AsmOp(seq=10, title="Fit", consumes=[Consume(line="L001", qty=1), Consume(line="L002", qty=1)])],
    )
    unchecked: list[str] = []
    collide.check_player_frames(d, {"P1": m}, unchecked_out=unchecked)
    assert "L002" in unchecked
    with pytest.raises(ValueError, match="L002"):
        collide.check_player_frames(d, {"P1": m}, strict_meshes=True)
