"""Tests for per-body thin-wall sampling (RC-CODE-14B) and the true two-stage coarse-to-fine
swept collision engine (RC-CODE-14C):
- 1.0 mm thin baffle inside a 4,000 mm assembly bounding box caught 100% of the time;
- 1.0 mm thin plate tunneling through a 1.0 mm baffle between discrete 5 mm stations caught;
- Clear pass-through through a 25 x 25 mm cutout produces zero false collisions;
- Optional op.fixtures_after_insert excludes post-seating clamps from that op's sweep while
  still checking them in the seated static state and in subsequent ops;
- Worker pool strictly capped to <= 6 workers;
- Synthetic 150-part, 60-op assembly runs full static + two-stage swept checks in < 120 s.
"""

from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from mfgr.assembly import bom_io, bvh, collide
from mfgr.assembly import draft as draft_mod
from mfgr.assembly import example
from mfgr.assembly import mesh as M


def _baffle_with_cutout(
    thickness: float = 1.0,
    width: float = 120.0,
    height: float = 120.0,
    cut_w: float = 25.0,
    cut_h: float = 25.0,
) -> M.Mesh:
    """1.0 mm thick baffle centered at (0, 0, 0) in X-Y-Z with a centered rectangular cutout
    of cut_w x cut_h in the Y-Z plane."""
    side_y = (width - cut_w) / 2.0
    side_z = (height - cut_h) / 2.0
    parts = [
        # Left and right full-height strips
        M.box(thickness, side_y, height, (0.0, -(cut_w + side_y) / 2.0, 0.0)),
        M.box(thickness, side_y, height, (0.0, +(cut_w + side_y) / 2.0, 0.0)),
        # Bottom and top strips spanning the cutout width
        M.box(thickness, cut_w, side_z, (0.0, 0.0, -(cut_h + side_z) / 2.0)),
        M.box(thickness, cut_w, side_z, (0.0, 0.0, +(cut_h + side_z) / 2.0)),
    ]
    return M.merge(parts)


def _make_draft(bom_csv: str, sequence: dict, asm_id: str = "asm_thin") -> object:
    bom = bom_io.load_bom(bom_csv.encode(), "bom.csv")
    steps = bom_io.load_sequence(json.dumps(sequence))
    shop = example.shop()
    d, _ = draft_mod.draft_assembly(asm_id, bom, shop, {}, steps=steps)
    meta = bom_io.sequence_meta(json.dumps(sequence))
    d.tolerances = meta["tolerances"]
    d.allow_overlap = meta.get("allow_overlap", [])
    d.sequence_schema = meta.get("schema")
    return d


# ---------------------------------------------------------------- per-body thin-wall sampling


def test_per_body_thin_wall_sampling_ignores_global_4m_bbox():
    """A 1.0 mm thin baffle (axis-aligned or rotated 37 deg) gets ~1.0 mm per-body spacing,
    is_thin=True, and includes all triangle vertices AND unique edge midpoints."""
    baffle = M.box(1.0, 80.0, 80.0)
    b = collide.Body("BAFFLE", baffle.v, baffle.f)
    b.sample(None, seed=1)
    assert b.is_thin
    assert b.sample_spacing_mm == pytest.approx(collide.MIN_SPACING_MM, abs=1e-9)
    # Must contain all 8 vertices AND all 18 unique edge midpoints of the 12-triangle box
    for vert in baffle.v:
        assert float(np.linalg.norm(b.pts - vert, axis=1).min()) <= 1e-12
    mids, _ = collide._unique_edge_midpoints(baffle.v, baffle.f)
    assert len(mids) == 18
    for mp in mids:
        assert float(np.linalg.norm(b.pts - mp, axis=1).min()) <= 1e-12

    # Rotated 37 deg thin plate: world AABB min dim is ~49 mm, but PCA OBB still detects 1.0 mm!
    ang = math.radians(37.0)
    rot = np.array([
        [math.cos(ang), -math.sin(ang), 0.0],
        [math.sin(ang), math.cos(ang), 0.0],
        [0.0, 0.0, 1.0],
    ])
    v_rot = baffle.v @ rot.T
    assert float((v_rot.max(axis=0) - v_rot.min(axis=0)).min()) > 40.0
    obb_min, _obb_diag, eff_min = collide.body_obb_dims(v_rot, baffle.f, is_closed=True)
    assert obb_min == pytest.approx(1.0, abs=1e-6)
    assert 0.95 <= eff_min <= 1.0 + 1e-6
    b_rot = collide.Body("BAFFLE_ROT", v_rot, baffle.f)
    b_rot.sample(None, seed=2)
    assert b_rot.is_thin
    assert 0.95 <= b_rot.min_dim_mm <= 1.0 + 1e-6
    assert b_rot.sample_spacing_mm == pytest.approx(collide.MIN_SPACING_MM, abs=1e-9)


# ---------------------------------------------------------------- thin-wall tunneling & pass-through


def test_thin_wall_1mm_baffle_in_4000mm_assembly_caught_by_two_stage_sweep():
    """A 1.0 mm thick baffle at x = 120 mm inside a 4,000 mm global assembly bounding box
    (where old max/400 spacing was 10.0 mm and old 40 mm step jumped straight through it):
    sliding a 15 x 15 x 30 mm block along +X from x = 0 to x = 250 mm MUST catch the collision
    at x ~= 120 mm with 0 missed hits."""
    meshes = {
        "ANCHOR-LO": M.box(20.0, 20.0, 20.0),
        "ANCHOR-HI": M.box(20.0, 20.0, 20.0),
        "BAFFLE": M.box(1.0, 120.0, 120.0),
        "BLOCK": M.box(15.0, 15.0, 30.0),
    }
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,THIN-ASM,4m assembly with 1mm baffle,1,ea,assembly,,,,,",
        "1,ANCHOR-LO,Forward datum block,1,ea,part,ANCHOR-LO.glb,,0,500,0",
        "1,ANCHOR-HI,Aft datum block,1,ea,part,ANCHOR-HI.glb,,4000,500,0",
        "1,BAFFLE,1mm thin baffle,1,ea,part,BAFFLE.glb,,120,0,0",
        "1,BLOCK,Sliding test block,1,ea,part,BLOCK.glb,,250,0,0",
    ]) + "\n"
    loc = {"method": "mate", "features": "datum"}
    meth = {"hold": "clamps"}
    sequence = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5.0, "path_clearance_mm": 0.0},
        "steps": [
            {
                "title": "Install anchors and 1mm baffle",
                "kind": "place",
                "parts": ["ANCHOR-LO", "ANCHOR-HI", "BAFFLE"],
                "place": {
                    "ANCHOR-LO": {"approach": {"dir": [0, 0, -1], "distance_mm": 50}, "locate": loc},
                    "ANCHOR-HI": {"approach": {"dir": [0, 0, -1], "distance_mm": 50}, "locate": loc},
                    "BAFFLE": {"approach": {"dir": [0, 0, -1], "distance_mm": 50}, "locate": loc},
                },
                "method": meth,
            },
            {
                "title": "Slide 15x15x30 block from x=0 to x=250 across 1mm baffle",
                "kind": "place",
                "parts": ["BLOCK"],
                "place": {"BLOCK": {"path": [[-250.0, 0.0, 0.0], [0.0, 0.0, 0.0]], "locate": loc}},
                "method": meth,
            },
        ],
    }
    d = _make_draft(bom_csv, sequence, "asm_thin_hit")
    res = collide.analyse(d, meshes, workers=1)
    path_hits = [c for c in res.clashes if c.kind == "path"]
    assert len(path_hits) == 1, res.clashes
    hit = path_hits[0]
    assert hit.op == 20
    assert d.mbom.line(hit.b).child == "BAFFLE"
    # Block center starts at x=0 (leading face x=7.5) and hits baffle at x=120:
    # first penetration (> 0.2 mm) occurs around block center x = 112.5..120 mm -> frac ~ 0.45..0.52
    hit_x = 250.0 * float(hit.fraction)
    assert 110.0 <= hit_x <= 125.0, f"expected hit near x=120 mm, got x={hit_x:.1f} mm (frac={hit.fraction})"
    assert hit.at is not None and abs(hit.at[0] - 120.0) <= 2.0


def test_thin_plate_sliding_through_thin_baffle_between_discrete_5mm_stations():
    """Even a 1.0 mm plate moving across a 1.0 mm baffle where discrete 5 mm stations land on
    x=117.5 mm and x=122.5 mm (both clear!) is caught by the continuous thin-wall guard."""
    meshes = {
        "BAFFLE": M.box(1.0, 100.0, 100.0),
        "PLATE": M.box(1.0, 20.0, 20.0),
    }
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,THIN-ON-THIN,Thin plate vs thin baffle,1,ea,assembly,,,,,",
        "1,BAFFLE,1mm baffle,1,ea,part,BAFFLE.glb,,120,0,0",
        # Placed at x=247.5, moving from offset -250 -> x=-2.5 in 5.0 mm steps:
        # stations hit x = ..., 117.5, 122.5, ... straddling x=120.0 without ever landing on it!
        "1,PLATE,1mm moving plate,1,ea,part,PLATE.glb,,247.5,0,0",
    ]) + "\n"
    loc = {"method": "mate", "features": "datum"}
    meth = {"hold": "clamps"}
    sequence = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5.0, "path_clearance_mm": 0.0},
        "steps": [
            {"title": "Baffle", "kind": "place", "parts": ["BAFFLE"],
             "place": {"BAFFLE": {"approach": {"dir": [0, 0, -1], "distance_mm": 40}, "locate": loc}},
             "method": meth},
            {"title": "Slide 1mm plate", "kind": "place", "parts": ["PLATE"],
             "place": {"PLATE": {"path": [[-250.0, 0.0, 0.0], [0.0, 0.0, 0.0]], "locate": loc}},
             "method": meth},
        ],
    }
    d = _make_draft(bom_csv, sequence, "asm_thin_on_thin")
    res = collide.analyse(d, meshes, workers=1)
    path_hits = [c for c in res.clashes if c.kind == "path"]
    assert len(path_hits) == 1, res.clashes
    hit = path_hits[0]
    assert d.mbom.line(hit.b).child == "BAFFLE"
    hit_x = -2.5 + 250.0 * float(hit.fraction)
    assert 119.0 <= hit_x <= 121.0, f"expected hit at x~=120 mm, got x={hit_x:.2f} mm"


def test_clear_passthrough_through_25x25_cutout_has_zero_false_collisions():
    """Same 1.0 mm baffle at x = 120 mm inside a 4,000 mm assembly with a 25 x 25 mm cutout
    aligned to the 15 x 15 x 30 mm block (5.0 mm nominal clearance on all 4 sides):
    0 false collisions and exact clearance >= 4.9 mm."""
    # Orient block so its 15 x 15 mm cross-section passes through the 25 x 25 mm Y-Z cutout
    # (30 mm long along +X, 15 mm in Y, 15 mm in Z).
    baffle = _baffle_with_cutout(thickness=1.0, width=120.0, height=120.0, cut_w=25.0, cut_h=25.0)
    block = M.box(30.0, 15.0, 15.0)
    meshes = {
        "ANCHOR-LO": M.box(20.0, 20.0, 20.0),
        "ANCHOR-HI": M.box(20.0, 20.0, 20.0),
        "BAFFLE-CUT": baffle,
        "BLOCK": block,
    }
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,CUT-ASM,4m assembly with baffle cutout,1,ea,assembly,,,,,",
        "1,ANCHOR-LO,Forward datum block,1,ea,part,ANCHOR-LO.glb,,0,500,0",
        "1,ANCHOR-HI,Aft datum block,1,ea,part,ANCHOR-HI.glb,,4000,500,0",
        "1,BAFFLE-CUT,1mm baffle with 25x25 cutout,1,ea,part,BAFFLE-CUT.glb,,120,0,0",
        "1,BLOCK,15x15x30 sliding block,1,ea,part,BLOCK.glb,,250,0,0",
    ]) + "\n"
    loc = {"method": "mate", "features": "datum"}
    meth = {"hold": "clamps"}
    sequence = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5.0, "path_clearance_mm": 0.0},
        "steps": [
            {
                "title": "Install anchors and cutout baffle",
                "kind": "place",
                "parts": ["ANCHOR-LO", "ANCHOR-HI", "BAFFLE-CUT"],
                "place": {
                    "ANCHOR-LO": {"approach": {"dir": [0, 0, -1], "distance_mm": 50}, "locate": loc},
                    "ANCHOR-HI": {"approach": {"dir": [0, 0, -1], "distance_mm": 50}, "locate": loc},
                    "BAFFLE-CUT": {"approach": {"dir": [0, 0, -1], "distance_mm": 50}, "locate": loc},
                },
                "method": meth,
            },
            {
                "title": "Slide 15x15x30 block cleanly through 25x25 cutout",
                "kind": "place",
                "parts": ["BLOCK"],
                "place": {"BLOCK": {"path": [[-250.0, 0.0, 0.0], [0.0, 0.0, 0.0]], "locate": loc}},
                "method": meth,
            },
        ],
    }
    d = _make_draft(bom_csv, sequence, "asm_cutout_clear")
    res = collide.analyse(d, meshes, workers=1)
    assert res.clashes == [], res.clashes

    # Verify exact TriBVH clearance at x = 120 mm (block straddling cutout) >= 4.9 mm
    tb_baffle = bvh.TriBVH.build(baffle.v + np.array([120.0, 0.0, 0.0]), baffle.f)
    b_block = collide.Body("BLOCK", block.v + np.array([120.0, 0.0, 0.0]), block.f)
    b_block.sample(None, seed=3)
    min_clr = float(tb_baffle.nearest_distance(b_block.pts).min())
    assert min_clr >= 4.9, f"expected >= 4.9 mm clearance through cutout, got {min_clr:.4f} mm"


# ---------------------------------------------------------------- fixtures_after_insert


def test_fixtures_after_insert_excludes_top_clamp_from_sweep_only():
    """Op 20 lowers a plate along -Z while a top clamp occupies the -Z approach corridor
    directly above the seated plate. When the clamp is listed in op.fixtures_after_insert:
    - Op 20 insertion sweep passes cleanly;
    - Op 20 seated static check still checks the clamp;
    - Subsequent Op 30 still sees the clamp active and catches a drop through it."""
    meshes = {
        "BASE": M.box(120.0, 120.0, 10.0),
        "PLATE": M.box(80.0, 80.0, 4.0),
        "CAP": M.box(40.0, 40.0, 10.0),
    }
    # Base: z in [0, 10]; Plate: seated z in [10, 14]; Top clamp fixture: z in [15, 25]
    # (clear of seated plate by 1 mm, directly blocking -Z approach from z+80!);
    # Op 30 CAP: seated at z in [4, 14] at x=0 (or z in [10, 14] beside plate, wait: put CAP
    # at x=0, y=0, z in [14, 14.5]? Better: CAP seated under the clamp at z in [10, 14] at x=45
    # while clamp spans x in [-60, 60], y in [-20, 20], z in [15, 25]!).
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,CLAMP-ASM,Post-insert clamp assembly,1,ea,assembly,,,,,",
        "1,BASE,Base block,1,ea,part,BASE.glb,,0,0,5",
        "1,PLATE,Inserted plate,1,ea,part,PLATE.glb,,-15,0,12",
        "1,CAP,Subsequent block under clamp,1,ea,part,CAP.glb,,35,0,12",
        "1,JIG-CLAMP,Top hold-down clamp,1,ea,fixture,,120 40 10,0,0,15",
    ]) + "\n"
    loc = {"method": "mate", "features": "base face"}
    meth = {"hold": "top clamp"}
    sequence = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5.0, "path_clearance_mm": 0.0},
        "steps": [
            {"title": "Place base", "kind": "place", "parts": ["BASE"],
             "place": {"BASE": {"approach": {"dir": [0, 0, -1], "distance_mm": 60}, "locate": loc}},
             "method": meth},
            {"title": "Place plate then clamp", "kind": "place", "parts": ["PLATE"],
             "fixtures": ["JIG-CLAMP"],
             "place": {"PLATE": {"approach": {"dir": [0, 0, -1], "distance_mm": 80}, "locate": loc}},
             "method": meth},
            {"title": "Drop cap (clamp still active)", "kind": "place", "parts": ["CAP"],
             "place": {"CAP": {"approach": {"dir": [0, 0, -1], "distance_mm": 80}, "locate": loc}},
             "method": meth},
        ],
    }

    # Control run WITHOUT fixtures_after_insert: BOTH Op 20 and Op 30 hit fx:JIG-CLAMP
    d_before = _make_draft(bom_csv, sequence, "asm_clamp_before")
    r_before = collide.analyse(d_before, meshes, workers=1)
    ops_hit_before = sorted((c.op, c.b) for c in r_before.clashes if c.kind == "path")
    assert ops_hit_before == [(20, "fx:JIG-CLAMP"), (30, "fx:JIG-CLAMP")], r_before.clashes

    # Run WITH op 20 fixtures_after_insert = ["JIG-CLAMP"] (set dynamically without touching model.py):
    # Op 20 sweep passes cleanly, while Op 30 still sees JIG-CLAMP active!
    d_after = _make_draft(bom_csv, sequence, "asm_clamp_after")
    op20 = d_after.op(20)
    assert op20 is not None
    object.__setattr__(op20, "fixtures_after_insert", ["JIG-CLAMP"])
    # collisions_key must reflect fixtures_after_insert so caches do not collide
    assert collide.collisions_key(d_after, "") != collide.collisions_key(d_before, "")

    r_after = collide.analyse(d_after, meshes, workers=1)
    ops_hit_after = sorted((c.op, c.b) for c in r_after.clashes if c.kind == "path")
    assert ops_hit_after == [(30, "fx:JIG-CLAMP")], r_after.clashes

    # Verify seated static interference with a fixtures_after_insert clamp IS still caught on Op 20!
    bom_clash_clamp = bom_csv.replace("0,0,15", "0,0,11")  # clamp z in [11, 21] overlaps seated plate [10, 14]
    d_static = _make_draft(bom_clash_clamp, sequence, "asm_clamp_static")
    object.__setattr__(d_static.op(20), "fixtures_after_insert", ["JIG-CLAMP"])
    r_static = collide.analyse(d_static, meshes, workers=1)
    # Op 20 sweep still skipped JIG-CLAMP, but seated ASM-09 interference caught it!
    assert not any(c.kind == "path" and c.op == 20 for c in r_static.clashes)
    assert any(c.kind == "interference" and c.op == 20 and c.b == "fx:JIG-CLAMP" for c in r_static.clashes)


# ---------------------------------------------------------------- worker cap <= 6


def test_worker_pool_strictly_capped_to_six(monkeypatch):
    monkeypatch.delenv("OT_COLLIDE_WORKERS", raising=False)
    monkeypatch.delenv("MFGR_COLLIDE_WORKERS", raising=False)
    assert collide.DEFAULT_MAX_WORKERS == 6
    assert 1 <= collide.resolve_workers() <= 6
    assert collide.resolve_workers(workers=16) == 6
    assert collide.resolve_workers(tolerances={"collide_workers": 12}) == 6
    monkeypatch.setenv("OT_COLLIDE_WORKERS", "10")
    assert collide.resolve_workers() == 6
    monkeypatch.setenv("OT_COLLIDE_WORKERS", "4")
    assert collide.resolve_workers() == 4


# ---------------------------------------------------------------- 150-part, 60-op perf gate


def test_large_150_part_60_op_assembly_under_120s():
    """Synthetic 150-part assembly with 60 ops runs full static + two-stage 5 mm swept checks
    in < 120 s (capped <= 6 workers) and catches all planted clashes."""
    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import bench_collide  # noqa: E402

    d, meshes, stats = bench_collide.build_150_part_60_op_assembly(scale_tris=0.35, step_mm=5.0)
    assert stats["n_parts"] == 150
    assert stats["n_ops"] == 60

    t0 = time.perf_counter()
    res = collide.analyse(d, meshes, workers=6)
    dt = time.perf_counter() - t0

    assert dt < 120.0, f"150-part 60-op analysis took {dt:.2f}s (limit < 120s)"
    got_path_ops = {c.op for c in res.clashes if c.kind == "path"}
    got_inter_ops = {c.op for c in res.clashes if c.kind == "interference"}
    assert set(stats["expected_path_hits"]).issubset(got_path_ops), (
        f"missed planted path clashes: expected {stats['expected_path_hits']}, got {sorted(got_path_ops)}"
    )
    assert set(stats["expected_interferences"]).issubset(got_inter_ops), (
        f"missed planted interferences: expected {stats['expected_interferences']}, got {sorted(got_inter_ops)}"
    )
