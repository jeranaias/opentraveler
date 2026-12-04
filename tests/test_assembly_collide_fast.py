"""Tests for accelerated swept collision analysis (ASM-09 / ASM-10):
conservative-envelope decimation (certified Hausdorff error bound), body/triangle BVHs,
vectorised packet ray-casting, static obstacle caching, early exit, bounded multiprocessing,
exact-verdict agreement with ``collide.analyse_exact``, and golden verdicts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from mfgr.assembly import bom_io, bvh, collide
from mfgr.assembly import draft as draft_mod
from mfgr.assembly import example
from mfgr.assembly import mesh as M
from mfgr.assembly.support import point_triangle_distance

GOLDEN = Path(__file__).parent / "golden" / "assembly"
UPDATE = os.environ.get("MFGR_UPDATE_GOLDEN") == "1"


# ---------------------------------------------------------------- helpers


def _subdivided_box(sx: float, sy: float, sz: float, center=(0.0, 0.0, 0.0), n: int = 8) -> M.Mesh:
    cx, cy, cz = center
    hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
    xs = np.linspace(-hx, hx, n + 1)
    ys = np.linspace(-hy, hy, n + 1)
    zs = np.linspace(-hz, hz, n + 1)
    verts, faces, off = [], [], 0

    def add(u, v, fn, flip):
        nonlocal off
        uu, vv = np.meshgrid(u, v, indexing="ij")
        pts = fn(uu.ravel(), vv.ravel())
        idx = np.arange(len(u) * len(v), dtype=np.int64).reshape(len(u), len(v)) + off
        a, b, c, d = idx[:-1, :-1].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel(), idx[:-1, 1:].ravel()
        if flip:
            faces.append(np.vstack([np.column_stack([a, c, b]), np.column_stack([a, d, c])]))
        else:
            faces.append(np.vstack([np.column_stack([a, b, c]), np.column_stack([a, c, d])]))
        verts.append(pts)
        off += len(u) * len(v)

    add(xs, ys, lambda a, b: np.column_stack([a, b, np.full_like(a, hz)]), False)
    add(xs, ys, lambda a, b: np.column_stack([a, b, np.full_like(a, -hz)]), True)
    add(xs, zs, lambda a, b: np.column_stack([a, np.full_like(a, hy), b]), True)
    add(xs, zs, lambda a, b: np.column_stack([a, np.full_like(a, -hy), b]), False)
    add(ys, zs, lambda a, b: np.column_stack([np.full_like(a, hx), a, b]), False)
    add(ys, zs, lambda a, b: np.column_stack([np.full_like(a, -hx), a, b]), True)
    v = np.vstack(verts) + np.array([cx, cy, cz], dtype=float)
    f = np.vstack(faces)
    return M._weld(v[f].reshape(-1, 3), dp=5)


def _curved_trough(lx: float, sy: float, arch: float, thick: float, nx: int = 20, ny: int = 18) -> M.Mesh:
    xs = np.linspace(-lx / 2.0, lx / 2.0, nx + 1)
    ys = np.linspace(-sy / 2.0, sy / 2.0, ny + 1)
    xx, yy = np.meshgrid(xs, ys, indexing="ij")
    yn = yy / (sy / 2.0)
    z_mid = arch * (yn * yn)
    dz_dy = 2.0 * arch * yn / (sy / 2.0)
    inv = 1.0 / np.sqrt(1.0 + dz_dy * dz_dy)
    ny_n, nz_n = -dz_dy * inv, inv
    ht = thick / 2.0
    top = np.column_stack([xx.ravel(), (yy + ht * ny_n).ravel(), (z_mid + ht * nz_n).ravel()])
    bot = np.column_stack([xx.ravel(), (yy - ht * ny_n).ravel(), (z_mid - ht * nz_n).ravel()])
    ng = (nx + 1) * (ny + 1)
    ti = np.arange(ng, dtype=np.int64).reshape(nx + 1, ny + 1)
    bi = ti + ng

    def q(a, b, c, d):
        return np.vstack([np.column_stack([a, b, c]), np.column_stack([a, c, d])])

    faces = [
        q(ti[:-1, :-1].ravel(), ti[1:, :-1].ravel(), ti[1:, 1:].ravel(), ti[:-1, 1:].ravel()),
        q(bi[:-1, :-1].ravel(), bi[:-1, 1:].ravel(), bi[1:, 1:].ravel(), bi[1:, :-1].ravel()),
        q(bi[0, :-1], ti[0, :-1], ti[0, 1:], bi[0, 1:]),
        q(bi[-1, :-1], bi[-1, 1:], ti[-1, 1:], ti[-1, :-1]),
        q(bi[:-1, 0], bi[1:, 0], ti[1:, 0], ti[:-1, 0]),
        q(bi[:-1, -1], ti[:-1, -1], ti[1:, -1], bi[1:, -1]),
    ]
    return M.Mesh(np.vstack([top, bot]), np.vstack(faces))


def _exact_pts_to_mesh_dist(pts: np.ndarray, m: M.Mesh) -> np.ndarray:
    a0, b0, c0 = m.v[m.f[:, 0]], m.v[m.f[:, 1]], m.v[m.f[:, 2]]
    out = np.full(len(pts), np.inf)
    for i, p in enumerate(pts):
        pp = np.repeat(p[None, :], len(m.f), axis=0)
        out[i] = float(point_triangle_distance(pp, a0, b0, c0).min())
    return out


# ---------------------------------------------------------------- conservative decimation


def test_conservative_decimate_hausdorff_bound_and_error_cap():
    shell = _curved_trough(400.0, 300.0, 40.0, 6.0, nx=20, ny=18)  # 1,592 tris
    assert len(shell.f) > 1000
    env = M.conservative_decimate(shell, max_faces=400)
    assert env.orig_faces == len(shell.f)
    assert 0 < env.dec_faces < env.orig_faces
    assert env.error_mm > 0.0

    # Verify two-sided Hausdorff bound numerically on sampled vertices
    rng = np.random.default_rng(7)
    idx_o = rng.choice(len(shell.v), size=min(80, len(shell.v)), replace=False)
    d_orig_to_dec = _exact_pts_to_mesh_dist(shell.v[idx_o], env.mesh)
    assert float(d_orig_to_dec.max()) <= env.error_mm + 1e-6

    idx_d = rng.choice(len(env.mesh.v), size=min(80, len(env.mesh.v)), replace=False)
    d_dec_to_orig = _exact_pts_to_mesh_dist(env.mesh.v[idx_d], shell)
    assert float(d_dec_to_orig.max()) <= env.error_mm + 1e-6

    # Explicit max_error_mm cap is strictly respected
    capped = M.conservative_decimate(shell, max_faces=400, max_error_mm=4.0)
    assert capped.error_mm <= 4.0 + 1e-9

    # Small mesh is untouched with zero error
    small = M.box(20.0, 20.0, 20.0)
    env_small = M.conservative_decimate(small, max_faces=200)
    assert env_small.error_mm == 0.0 and env_small.dec_faces == len(small.f)


# ---------------------------------------------------------------- BVH broad & narrow phase


def test_aabb_tree_matches_bruteforce():
    rng = np.random.default_rng(123)
    for k in (10, 120):
        lo = rng.uniform(-500, 500, size=(k, 3))
        hi = lo + rng.uniform(5, 80, size=(k, 3))
        tree = bvh.AABBTree.build(lo, hi, leaf_size=8)
        for tol in (0.0, 0.5):
            for _ in range(25):
                qlo = rng.uniform(-500, 500, size=3)
                qhi = qlo + rng.uniform(10, 150, size=3)
                got = tree.query_box(qlo, qhi, tol=tol)
                want = np.nonzero(
                    np.all(hi >= qlo + tol, axis=1) & np.all(lo <= qhi - tol, axis=1)
                )[0].astype(np.int32)
                assert np.array_equal(got, want)


def test_tri_bvh_ray_inside_matches_exact_winding():
    shell = _curved_trough(300.0, 240.0, 35.0, 8.0, nx=14, ny=12)
    assert bvh.is_closed_mesh(shell.f)
    open_sheet = M.Mesh(shell.v, shell.f[1:])
    assert not bvh.is_closed_mesh(open_sheet.f)

    tb = bvh.TriBVH.build(shell.v, shell.f, leaf_size=16)
    rng = np.random.default_rng(99)
    pts = np.vstack([
        rng.uniform([-160, -130, -15], [160, 130, 50], size=(120, 3)),
        # Points aligned with vertex Y, Z coordinates to force grazing-ray multi-axis retries
        shell.v[:20] + np.array([-30.0, 0.0, 0.0]),
        np.column_stack([rng.uniform(-100, 100, 40), rng.uniform(-30, 30, 40), rng.uniform(-2.5, 2.5, 40)]),
    ])
    w_ray, amb = tb.ray_inside_batch(pts)
    w_ref = collide.winding(pts, shell.v, shell.f)
    clean = ~amb
    assert clean.sum() >= len(pts) - 2
    assert np.array_equal(w_ray[clean] >= 1, w_ref[clean] > collide.INSIDE)


def test_tri_bvh_dual_overlap_on_concave_shell():
    shell = _curved_trough(400.0, 300.0, 60.0, 6.0, nx=16, ny=14)
    block = _subdivided_box(40.0, 40.0, 30.0, center=(0.0, 0.0, 35.0), n=4)
    tb_s = bvh.TriBVH.build(shell.v, shell.f)
    tb_b = bvh.TriBVH.build(block.v, block.f)
    # Block sits cleanly inside the concave trough AABB (z in [20, 50], shell top at y=0 is z=3)
    assert not tb_b.overlaps_bvh(tb_s, np.zeros(3))
    # Lowered by 25 mm -> hits shell
    assert tb_b.overlaps_bvh(tb_s, np.array([0.0, 0.0, -25.0]))


def test_nested_solid_completely_inside_closed_solid_is_detected():
    outer = _subdivided_box(200.0, 200.0, 200.0, center=(0.0, 0.0, 0.0), n=12)  # 1,728 tris
    inner = _subdivided_box(40.0, 40.0, 40.0, center=(0.0, 0.0, 0.0), n=6)  # 432 tris
    ba = collide.Body("outer", outer.v, outer.f)
    bb = collide.Body("inner", inner.v, inner.f)
    ba.sample(5.0, seed=1)
    bb.sample(5.0, seed=2)
    ba.build_envelope()
    bb.build_envelope()
    d_fast, p_fast = collide.overlap(bb, ba, 0.2, early_exit=False, exact_winding=False)
    d_exact, p_exact = collide.overlap(bb, ba, 0.2, early_exit=False, exact_winding=True)
    assert d_fast > 70.0  # inner corner is 80 mm inside outer faces
    assert d_fast == pytest.approx(d_exact, abs=1e-6)
    assert p_fast is not None and p_exact is not None


def test_open_mesh_falls_back_to_exact_winding():
    cube = M.box(60.0, 60.0, 60.0, (0.0, 0.0, 30.0))
    open_cube = M.Mesh(cube.v, cube.f[2:])  # remove bottom face -> open mesh
    pin = M.box(10.0, 10.0, 80.0, (0.0, 0.0, 40.0))
    b_open = collide.Body("open", open_cube.v, open_cube.f)
    b_pin = collide.Body("pin", pin.v, pin.f)
    assert not b_open.is_closed
    b_open.sample(3.0, seed=1)
    b_pin.sample(3.0, seed=2)
    d_fast, _ = collide.overlap(b_pin, b_open, 0.2, exact_winding=False)
    d_exact, _ = collide.overlap(b_pin, b_open, 0.2, exact_winding=True)
    assert d_fast == pytest.approx(d_exact, abs=1e-6)


# ---------------------------------------------------------------- config & worker cap


def test_resolve_workers_config_precedence_and_default_cap(monkeypatch):
    monkeypatch.delenv("MFGR_COLLIDE_WORKERS", raising=False)
    default_w = collide.resolve_workers()
    assert 1 <= default_w <= collide.DEFAULT_MAX_WORKERS <= 8

    monkeypatch.setenv("MFGR_COLLIDE_WORKERS", "3")
    assert collide.resolve_workers() == 3
    assert collide.resolve_workers(tolerances={"collide_workers": 5}) == 5
    assert collide.resolve_workers(workers=2, tolerances={"collide_workers": 5}) == 2
    assert collide.resolve_workers(workers=0) == 1


# ---------------------------------------------------------------- validation assembly + golden


def _validation_draft():
    """Multi-op validation assembly exercising concave curved skin (>1,000 tris for decimation),
    open & closed ribs, seated tip-slide spar, blocked vertical drop, static interference,
    allowed overlap, and clear nested tray."""
    skin = _curved_trough(500.0, 360.0, 45.0, 6.0, nx=26, ny=22)  # 2,480 tris -> decimated
    rib_open = M.merge([
        M.box(8, 90, 80, (0, -55, 40)),
        M.box(8, 90, 80, (0, 55, 40)),
        M.box(8, 20, 60, (0, 0, 30)),
    ])
    rib_closed = M.merge([
        M.box(8, 90, 100, (0, -55, 50)),
        M.box(8, 90, 100, (0, 55, 50)),
        M.box(8, 20, 60, (0, 0, 30)),
        M.box(8, 20, 20, (0, 0, 90)),
    ])
    spar = M.box(360, 16, 16, (0, 0, 68))  # seated on notch floor z=60 -> [60, 76], fits under closed top bar [80, 100]
    tray = _subdivided_box(60, 50, 25, (0, 0, 12.5), n=8)  # 768 tris -> decimated

    meshes = {
        "SKIN": skin,
        "RIB-O": rib_open,
        "RIB-C": rib_closed,
        "SPAR": spar,
        "TRAY-OK": tray,
        "TRAY-HIT": tray,
        "TRAY-OVL": tray,
        "TRAY-ALLOW": tray,
    }
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,VAL-1,Validation box,1,ea,assembly,,,,,",
        "1,SKIN,Curved lower skin,1,ea,part,SKIN.glb,,0,0,0",
        "1,RIB-O,Open rib,1,ea,part,RIB-O.glb,,-120,0,16",
        "1,RIB-C,Closed rib,1,ea,part,RIB-C.glb,,120,0,16",
        "1,SPAR,Main spar,1,ea,part,SPAR.glb,,0,0,16",
        "1,TRAY-OK,Clear tray,1,ea,part,TRAY-OK.glb,,0,55,18",
        "1,TRAY-HIT,Blocked tray,1,ea,part,TRAY-HIT.glb,,0,0,18",
        "1,TRAY-OVL,Interfering tray,1,ea,part,TRAY-OVL.glb,,-95,55,18",
        "1,TRAY-ALLOW,Allowed press-fit,1,ea,part,TRAY-ALLOW.glb,,95,55,18",
        "1,JIG,Build board,1,ea,fixture,,520 380 16,0,0,-20",
    ]) + "\n"
    loc = {"method": "jig_stop", "features": "board stop", "by": ["JIG"]}
    meth = {"hold": "clamps", "tools": ["clamps"]}
    down = {"dir": [0, 0, -1], "distance_mm": 120}
    sequence = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 10.0, "path_clearance_mm": 0.0},
        "allow_overlap": [{"a": "TRAY-ALLOW", "b": "RIB-C", "reason": "press-fit tab"}],
        "steps": [
            {"title": "Lower skin", "kind": "place", "parts": ["SKIN"], "fixtures": ["JIG"],
             "place": {"SKIN": {"approach": down, "locate": loc}}, "method": meth},
            {"title": "Ribs", "kind": "place", "parts": ["RIB-O", "RIB-C"],
             "place": {"RIB-O": {"approach": down, "locate": loc}, "RIB-C": {"approach": down, "locate": loc}},
             "method": meth},
            {"title": "Spar tip-slide (clear)", "kind": "place", "parts": ["SPAR"],
             "place": {"SPAR": {"path": [[-420, 0, 0], [0, 0, 0]], "locate": loc}}, "method": meth},
            {"title": "Clear nested tray", "kind": "place", "parts": ["TRAY-OK"],
             "place": {"TRAY-OK": {"approach": down, "locate": loc}}, "method": meth},
            {"title": "Tray dropped through spar (blocked)", "kind": "place", "parts": ["TRAY-HIT"],
             "place": {"TRAY-HIT": {"approach": down, "locate": loc}}, "method": meth},
            {"title": "Interfering tray", "kind": "place", "parts": ["TRAY-OVL"],
             "place": {"TRAY-OVL": {"approach": down, "locate": loc}}, "method": meth},
            {"title": "Allowed overlap tray", "kind": "place", "parts": ["TRAY-ALLOW"],
             "place": {"TRAY-ALLOW": {"approach": down, "locate": loc}}, "method": meth},
        ],
    }
    bom = bom_io.load_bom(bom_csv.encode(), "bom.csv")
    steps = bom_io.load_sequence(json.dumps(sequence))
    shop = example.shop()
    d, _ = draft_mod.draft_assembly("asm_val", bom, shop, {}, steps=steps)
    meta = bom_io.sequence_meta(json.dumps(sequence))
    d.tolerances = meta["tolerances"]
    d.allow_overlap = meta["allow_overlap"]
    d.sequence_schema = meta.get("schema")
    return d, meshes


def test_validation_assembly_matches_exact_and_golden():
    d, meshes = _validation_draft()
    exact = collide.analyse_exact(d, meshes)
    fast_1 = collide.analyse(d, meshes, workers=1)
    fast_2 = collide.analyse(d, meshes, workers=2)

    def sig(c):
        return [(cl.kind, cl.op, cl.a, cl.b, cl.fraction, cl.allowed, cl.default_path) for cl in c.clashes]

    assert sig(fast_1) == sig(exact)
    assert sig(fast_2) == sig(exact)
    # Exact interference depths match identically
    inter_exact = [(cl.op, cl.a, cl.b, cl.depth_mm) for cl in exact.clashes if cl.kind == "interference"]
    inter_fast = [(cl.op, cl.a, cl.b, cl.depth_mm) for cl in fast_1.clashes if cl.kind == "interference"]
    assert inter_fast == inter_exact

    # Conservative envelope error bound is reported and positive for decimated bodies
    assert fast_1.decimation_error_mm is not None and fast_1.decimation_error_mm > 0.0
    assert fast_1.decimation_errors

    # Capped decimation error bound is respected without changing verdicts
    capped = collide.analyse(d, meshes, workers=1, decimate_error_mm=15.0)
    assert capped.decimation_error_mm is not None and capped.decimation_error_mm <= 15.0 + 1e-9
    assert sig(capped) == sig(exact)

    # Golden comparison
    got = {
        "clashes": [
            {"kind": cl.kind, "op": cl.op, "a": cl.a, "b": cl.b, "fraction": cl.fraction,
             "allowed": cl.allowed, "default_path": cl.default_path}
            for cl in fast_1.clashes
        ],
        "decimated_bodies": sorted(fast_1.decimation_errors.keys()),
    }
    p = GOLDEN / "collide_validation.json"
    text = json.dumps(got, indent=1, sort_keys=True) + "\n"
    if UPDATE or not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        if not UPDATE:
            pytest.skip(f"wrote new golden {p.name}")
    assert got == json.loads(p.read_text(encoding="utf-8")), (
        "collide validation differs from tests/golden/assembly/collide_validation.json "
        "(MFGR_UPDATE_GOLDEN=1 to refresh)"
    )


def test_long_single_op_station_waves_early_exit():
    """Single long path (>16 stations) on >10k faces exercises station-wave multiprocessing
    and returns the exact earliest hitting station."""
    wall = _subdivided_box(10.0, 200.0, 100.0, center=(0.0, 0.0, 50.0), n=22)  # 5,808 tris
    slider = _subdivided_box(40.0, 40.0, 40.0, center=(60.0, 0.0, 50.0), n=22)  # 5,808 tris
    bom_csv = "\n".join([
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,WAVE-1,Wave test,1,ea,assembly,,,,,",
        "1,WALL,Wall,1,ea,part,WALL.glb,,0,0,0",
        "1,SLIDER,Slider,1,ea,part,SLIDER.glb,,0,0,0",
    ]) + "\n"
    loc = {"method": "mate", "features": "face"}
    meth = {"hold": "clamps"}
    sequence = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5.0},
        "steps": [
            {"title": "Wall", "kind": "place", "parts": ["WALL"],
             "place": {"WALL": {"approach": {"dir": [0, 0, -1], "distance_mm": 50}, "locate": loc}}, "method": meth},
            {"title": "Slider across wall", "kind": "place", "parts": ["SLIDER"],
             "place": {"SLIDER": {"path": [[-160, 0, 0], [0, 0, 0]], "locate": loc}}, "method": meth},
        ],
    }
    bom = bom_io.load_bom(bom_csv.encode(), "bom.csv")
    d, _ = draft_mod.draft_assembly("asm_wave", bom, example.shop(), {},
                                    steps=bom_io.load_sequence(json.dumps(sequence)))
    d.tolerances = {"interference_mm": 0.2, "path_step_mm": 5.0}
    meshes = {"WALL": wall, "SLIDER": slider}
    r1 = collide.analyse(d, meshes, workers=1)
    r2 = collide.analyse(d, meshes, workers=2)
    assert len(r1.clashes) == 1 and r1.clashes[0].kind == "path"
    assert [(c.kind, c.op, c.a, c.b, c.fraction) for c in r2.clashes] == [
        (c.kind, c.op, c.a, c.b, c.fraction) for c in r1.clashes
    ]
