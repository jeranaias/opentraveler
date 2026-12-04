"""Unit tests for ASM-13 assembly feasibility & topological threading checks
(mfgr.assembly.feasibility):

- Synthetic ring-on-rod (unblocked axial slide from open end -> PASS)
- Synthetic ring-on-rod (straight vertical drop through rod -> FAIL: path_through_solid + threading_blocked)
- Synthetic ring-on-rod with BOTH ends capped (axial through cap OR mid-rod spawn -> FAIL: threading blocked)
- Synthetic ring-on-rod with ONE end capped (capped end -> FAIL; open end -> PASS)
- Synthetic open-bottom U-ring dropping over double-capped rod -> PASS
- Synthetic split half-ring sliding laterally onto double-capped rod -> PASS
- Synthetic near-closed hairline-slit collar dogleg on a capped spine -> FAIL: threading blocked
- Target-mate / allow_overlap transit pass-through -> FAIL: path_through_solid
- Trapped staging inside a closed cavity -> FAIL: trapped_staging
- Degenerate zero-move path without vs with formed_in_place (and protruding-rod through-hole trap)
- Internal liner marked formed_in_place inside an enclosing shell -> PASS
- Open-hatch internal dogleg from outside a hollow enclosure -> PASS
- Allow-overlap cradle fixture seating engagement vs transit pass-through -> PASS / FAIL
"""

from __future__ import annotations

import json
import math

import numpy as np

from mfgr.assembly import bom_io, collide, example, feasibility
from mfgr.assembly import draft as draft_mod
from mfgr.assembly import mesh as M


def _make_annular_ring(
    r_in: float,
    r_out: float,
    x_lo: float,
    x_hi: float,
    *,
    n_seg: int = 48,
    gap_half_deg: float = 0.0,
    gap_center_deg: float = -90.0,
) -> M.Mesh:
    """Watertight closed ring (when ``gap_half_deg == 0``) or C/U-ring extruded along X."""
    if gap_half_deg <= 0.0:
        angles = np.linspace(0.0, 2.0 * math.pi, n_seg, endpoint=False)
        verts: list[list[float]] = []
        # 4 rings of vertices: (in_lo, out_lo, in_hi, out_hi)
        for a in angles:
            c, s = math.cos(a), math.sin(a)
            verts.append([x_lo, r_in * c, r_in * s])
        for a in angles:
            c, s = math.cos(a), math.sin(a)
            verts.append([x_lo, r_out * c, r_out * s])
        for a in angles:
            c, s = math.cos(a), math.sin(a)
            verts.append([x_hi, r_in * c, r_in * s])
        for a in angles:
            c, s = math.cos(a), math.sin(a)
            verts.append([x_hi, r_out * c, r_out * s])
        faces: list[list[int]] = []
        for i in range(n_seg):
            j = (i + 1) % n_seg
            il0, il1 = i, j
            ol0, ol1 = n_seg + i, n_seg + j
            ih0, ih1 = 2 * n_seg + i, 2 * n_seg + j
            oh0, oh1 = 3 * n_seg + i, 3 * n_seg + j
            # -X face (normal -X)
            faces.append([il0, ol1, ol0])
            faces.append([il0, il1, ol1])
            # +X face (normal +X)
            faces.append([ih0, oh0, oh1])
            faces.append([ih0, oh1, ih1])
            # Outer wall (normal +r)
            faces.append([ol0, ol1, oh1])
            faces.append([ol0, oh1, oh0])
            # Inner bore (normal -r)
            faces.append([il0, ih1, il1])
            faces.append([il0, ih0, ih1])
        return M.orient_outward(M.Mesh(np.asarray(verts, float), np.asarray(faces, int)))

    # Open arc C/U-ring from gap_center + gap_half to gap_center + 360 - gap_half
    start_rad = math.radians(gap_center_deg + gap_half_deg)
    end_rad = math.radians(gap_center_deg + 360.0 - gap_half_deg)
    angles = np.linspace(start_rad, end_rad, n_seg + 1)
    m = len(angles)
    verts = []
    for a in angles:
        c, s = math.cos(a), math.sin(a)
        verts.append([x_lo, r_in * c, r_in * s])
    for a in angles:
        c, s = math.cos(a), math.sin(a)
        verts.append([x_lo, r_out * c, r_out * s])
    for a in angles:
        c, s = math.cos(a), math.sin(a)
        verts.append([x_hi, r_in * c, r_in * s])
    for a in angles:
        c, s = math.cos(a), math.sin(a)
        verts.append([x_hi, r_out * c, r_out * s])
    faces = []
    for i in range(m - 1):
        j = i + 1
        il0, il1 = i, j
        ol0, ol1 = m + i, m + j
        ih0, ih1 = 2 * m + i, 2 * m + j
        oh0, oh1 = 3 * m + i, 3 * m + j
        faces.append([il0, ol1, ol0])
        faces.append([il0, il1, ol1])
        faces.append([ih0, oh0, oh1])
        faces.append([ih0, oh1, ih1])
        faces.append([ol0, ol1, oh1])
        faces.append([ol0, oh1, oh0])
        faces.append([il0, ih1, il1])
        faces.append([il0, ih0, ih1])
    # Two radial end-caps closing the open arc
    # Start cap (i = 0)
    faces.append([0, m, 3 * m])
    faces.append([0, 3 * m, 2 * m])
    # End cap (i = m - 1)
    k = m - 1
    faces.append([k, 3 * m + k, m + k])
    faces.append([k, 2 * m + k, 3 * m + k])
    return M.orient_outward(M.Mesh(np.asarray(verts, float), np.asarray(faces, int)))


def _make_rod(radius: float, x_lo: float, x_hi: float, n_seg: int = 32) -> M.Mesh:
    """Watertight solid cylinder along X."""
    angles = np.linspace(0.0, 2.0 * math.pi, n_seg, endpoint=False)
    verts = [[x_lo, 0.0, 0.0], [x_hi, 0.0, 0.0]]
    for a in angles:
        verts.append([x_lo, radius * math.cos(a), radius * math.sin(a)])
    for a in angles:
        verts.append([x_hi, radius * math.cos(a), radius * math.sin(a)])
    faces: list[list[int]] = []
    for i in range(n_seg):
        j = (i + 1) % n_seg
        l0, l1 = 2 + i, 2 + j
        h0, h1 = 2 + n_seg + i, 2 + n_seg + j
        faces.append([0, l1, l0])
        faces.append([1, h0, h1])
        faces.append([l0, l1, h1])
        faces.append([l0, h1, h0])
    return M.orient_outward(M.Mesh(np.asarray(verts, float), np.asarray(faces, int)))


def _build_draft(
    parts_rows: list[str],
    meshes: dict[str, M.Mesh],
    steps: list[dict],
    allow_overlap: list[dict] | None = None,
):
    rows = [
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,TEST-ASM,Synthetic feasibility test,1,ea,assembly,,,,,",
    ] + parts_rows
    bom = bom_io.load_bom(("\n".join(rows) + "\n").encode(), "bom.csv")
    seq = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": 5.0},
        "allow_overlap": allow_overlap or [],
        "steps": steps,
    }
    shop = example.shop()
    d, seeds = draft_mod.draft_assembly("asm_feas", bom, shop, {}, steps=bom_io.load_sequence(json.dumps(seq)))
    meta = bom_io.sequence_meta(json.dumps(seq))
    d.tolerances = meta["tolerances"]
    d.allow_overlap = meta["allow_overlap"]
    d.sequence_schema = meta.get("schema")
    d.collisions = collide.analyse(d, meshes)
    d.feasibility = feasibility.analyse(d, meshes)
    draft_mod.refresh(d, shop, {}, seeds)
    return d


def _asm13(d):
    return next(c for c in d.checks if c.id == "ASM-13")


LOC = {"method": "mate", "features": "test datum"}
METH = {"hold": "fixture"}


# ---------------------------------------------------------------- ring-on-rod tests


def test_ring_on_rod_unblocked_axial_slide_passes():
    """Closed ring sliding axially onto an unobstructed rod end passes ASM-13."""
    meshes = {
        "ROD": _make_rod(10.0, -100.0, 100.0),
        "RING": _make_annular_ring(12.0, 35.0, -5.0, 5.0),
    }
    rows = [
        "1,ROD,Shaft rod,1,ea,part,ROD.glb,,0,0,0",
        "1,RING,Closed collar ring,1,ea,part,RING.glb,,0,0,0",
    ]
    steps = [
        {"title": "Stage rod", "kind": "place", "parts": ["ROD"],
         "place": {"ROD": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Thread ring from +X end", "kind": "place", "parts": ["RING"],
         "place": {"RING": {"path": [[130, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d = _build_draft(rows, meshes, steps)
    assert d.feasibility.findings == [], d.feasibility.findings
    assert _asm13(d).ok


def test_ring_on_rod_straight_drop_through_rod_fails_threading_and_path():
    """Dropping a closed ring straight down through the rod fails ASM-13 with threading blocked."""
    meshes = {
        "ROD": _make_rod(10.0, -100.0, 100.0),
        "RING": _make_annular_ring(12.0, 35.0, -5.0, 5.0),
    }
    rows = [
        "1,ROD,Shaft rod,1,ea,part,ROD.glb,,0,0,0",
        "1,RING,Closed collar ring,1,ea,part,RING.glb,,0,0,0",
    ]
    steps = [
        {"title": "Stage rod", "kind": "place", "parts": ["ROD"],
         "place": {"ROD": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Drop ring straight down", "kind": "place", "parts": ["RING"],
         "place": {"RING": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d = _build_draft(rows, meshes, steps)
    kinds = {f.kind for f in d.feasibility.findings}
    assert "path_through_solid" in kinds
    assert "threading_blocked" in kinds
    r = _asm13(d)
    assert not r.ok and any("threading blocked" in msg.lower() for msg in r.findings)


def test_ring_on_double_capped_rod_is_threading_blocked():
    """Both ends of the rod are capped: neither axial slide nor mid-rod spawn can pass."""
    meshes = {
        "ROD": _make_rod(10.0, -100.0, 100.0),
        "CAP-L": M.box(10, 90, 90, (-105, 0, 0)),
        "CAP-R": M.box(10, 90, 90, (105, 0, 0)),
        "RING": _make_annular_ring(12.0, 35.0, -5.0, 5.0),
    }
    rows = [
        "1,ROD,Shaft rod,1,ea,part,ROD.glb,,0,0,0",
        "1,CAP-L,Left end cap,1,ea,part,CAP-L.glb,,0,0,0",
        "1,CAP-R,Right end cap,1,ea,part,CAP-R.glb,,0,0,0",
        "1,RING,Closed collar ring,1,ea,part,RING.glb,,0,0,0",
    ]
    base_steps = [
        {"title": "Place rod and both end caps", "kind": "place", "parts": ["ROD", "CAP-L", "CAP-R"],
         "place": {
             "ROD": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC},
             "CAP-L": {"path": [[-80, 0, 0], [0, 0, 0]], "locate": LOC},
             "CAP-R": {"path": [[80, 0, 0], [0, 0, 0]], "locate": LOC},
         }, "method": METH},
    ]

    # Case A: axial arrival from beyond +X cap hits CAP-R -> threading blocked
    d_cap = _build_draft(rows, meshes, base_steps + [
        {"title": "Thread ring through cap", "kind": "place", "parts": ["RING"],
         "place": {"RING": {"path": [[160, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ])
    assert any(f.kind == "threading_blocked" and "threading blocked" in f.detail.lower() for f in d_cap.feasibility.findings)
    assert not _asm13(d_cap).ok

    # Case B: spawning mid-rod at x=+50 between the two caps (ASM-10 misses it) -> ASM-13 flags threading blocked
    d_mid = _build_draft(rows, meshes, base_steps + [
        {"title": "Spawn ring mid-rod", "kind": "place", "parts": ["RING"],
         "place": {"RING": {"path": [[50, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ])
    assert [c for c in d_mid.collisions.clashes if c.kind == "path"] == []
    assert any(f.kind == "threading_blocked" and "threading blocked" in f.detail.lower() for f in d_mid.feasibility.findings)
    assert not _asm13(d_mid).ok


def test_ring_on_single_capped_rod_blocked_from_cap_passes_from_open_end():
    """One end capped: threading from capped end fails; threading from open end passes."""
    meshes = {
        "ROD": _make_rod(10.0, -100.0, 100.0),
        "CAP-R": M.box(10, 90, 90, (105, 0, 0)),
        "RING": _make_annular_ring(12.0, 35.0, -5.0, 5.0),
    }
    rows = [
        "1,ROD,Shaft rod,1,ea,part,ROD.glb,,0,0,0",
        "1,CAP-R,Right end cap,1,ea,part,CAP-R.glb,,0,0,0",
        "1,RING,Closed collar ring,1,ea,part,RING.glb,,0,0,0",
    ]
    setup = [
        {"title": "Rod and right cap", "kind": "place", "parts": ["ROD", "CAP-R"],
         "place": {
             "ROD": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC},
             "CAP-R": {"path": [[80, 0, 0], [0, 0, 0]], "locate": LOC},
         }, "method": METH},
    ]
    d_bad = _build_draft(rows, meshes, setup + [
        {"title": "From capped +X end", "kind": "place", "parts": ["RING"],
         "place": {"RING": {"path": [[160, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ])
    assert not _asm13(d_bad).ok
    assert any(f.kind == "threading_blocked" for f in d_bad.feasibility.findings)

    d_ok = _build_draft(rows, meshes, setup + [
        {"title": "From open -X end", "kind": "place", "parts": ["RING"],
         "place": {"RING": {"path": [[-140, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ])
    assert d_ok.feasibility.findings == [], d_ok.feasibility.findings
    assert _asm13(d_ok).ok


def test_open_bottom_u_ring_and_split_half_ring_drop_over_double_capped_rod():
    """Open-bottom U-ring dropping from above and split half-rings sliding laterally both PASS."""
    meshes = {
        "ROD": _make_rod(10.0, -100.0, 100.0),
        "CAP-L": M.box(10, 90, 90, (-105, 0, 0)),
        "CAP-R": M.box(10, 90, 90, (105, 0, 0)),
        # Open-bottom U-ring: wide bottom opening (> 24 mm clear for 20 mm dia rod)
        "U-RING": _make_annular_ring(12.0, 35.0, -35.0, -25.0, gap_half_deg=55.0, gap_center_deg=-90.0),
        # Split half-rings (+Y and -Y halves)
        "HALF-R": _make_annular_ring(12.0, 35.0, 25.0, 35.0, gap_half_deg=92.0, gap_center_deg=180.0),
        "HALF-L": _make_annular_ring(12.0, 35.0, 25.0, 35.0, gap_half_deg=92.0, gap_center_deg=0.0),
    }
    rows = [
        "1,ROD,Shaft rod,1,ea,part,ROD.glb,,0,0,0",
        "1,CAP-L,Left cap,1,ea,part,CAP-L.glb,,0,0,0",
        "1,CAP-R,Right cap,1,ea,part,CAP-R.glb,,0,0,0",
        "1,U-RING,Open bottom U-ring,1,ea,part,U-RING.glb,,0,0,0",
        "1,HALF-R,Right half ring,1,ea,part,HALF-R.glb,,0,0,0",
        "1,HALF-L,Left half ring,1,ea,part,HALF-L.glb,,0,0,0",
    ]
    steps = [
        {"title": "Rod and both caps", "kind": "place", "parts": ["ROD", "CAP-L", "CAP-R"],
         "place": {
             "ROD": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC},
             "CAP-L": {"path": [[-80, 0, 0], [0, 0, 0]], "locate": LOC},
             "CAP-R": {"path": [[80, 0, 0], [0, 0, 0]], "locate": LOC},
         }, "method": METH},
        {"title": "Drop open-bottom U-ring from above", "kind": "place", "parts": ["U-RING"],
         "place": {"U-RING": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Slide split half-rings from sides", "kind": "place", "parts": ["HALF-R", "HALF-L"],
         "place": {
             "HALF-R": {"path": [[0, 80, 0], [0, 0, 0]], "locate": LOC},
             "HALF-L": {"path": [[0, -80, 0], [0, 0, 0]], "locate": LOC},
         }, "method": METH},
    ]
    d = _build_draft(rows, meshes, steps)
    assert d.feasibility.findings == [], d.feasibility.findings
    assert _asm13(d).ok


def test_hairline_slit_ring_dogleg_on_capped_spine_is_threading_blocked():
    """Near-closed 355-deg hairline-slit collar using a mid-spine dogleg must be flagged as
    threading blocked even when ASM-10 finds zero path collisions."""
    # Thin 3 mm spine plate capped at both ends
    spine = M.box(200.0, 3.0, 80.0, (0.0, 0.0, 0.0))
    cap_l = M.box(6.0, 90.0, 90.0, (-103.0, 0.0, 0.0))
    cap_r = M.box(6.0, 90.0, 90.0, (103.0, 0.0, 0.0))
    # 355-deg ring with 3.4 mm hairline bottom slit (gap_half_deg=2.8 deg at r_in=35)
    ring = _make_annular_ring(35.0, 60.0, -2.5, 2.5, n_seg=72, gap_half_deg=2.8, gap_center_deg=-90.0)
    meshes = {"SPINE": spine, "CAP-L": cap_l, "CAP-R": cap_r, "SLIT-RING": ring}
    rows = [
        "1,SPINE,Spine plate,1,ea,part,SPINE.glb,,0,0,0",
        "1,CAP-L,Left end plate,1,ea,part,CAP-L.glb,,0,0,0",
        "1,CAP-R,Right end plate,1,ea,part,CAP-R.glb,,0,0,0",
        "1,SLIT-RING,Hairline slit collar,1,ea,part,SLIT-RING.glb,,0,0,0",
    ]
    steps = [
        {"title": "Spine and end plates", "kind": "place", "parts": ["SPINE", "CAP-L", "CAP-R"],
         "place": {
             "SPINE": {"path": [[0, 0, 120], [0, 0, 0]], "locate": LOC},
             "CAP-L": {"path": [[-120, 0, 0], [0, 0, 0]], "locate": LOC},
             "CAP-R": {"path": [[120, 0, 0], [0, 0, 0]], "locate": LOC},
         }, "method": METH},
        {"title": "Dogleg hairline slit collar mid-spine", "kind": "place", "parts": ["SLIT-RING"],
         "place": {"SLIT-RING": {"path": [[-45, 0, 150], [-45, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d = _build_draft(rows, meshes, steps)
    assert any(f.kind == "threading_blocked" and "threading blocked" in f.detail.lower() for f in d.feasibility.findings)
    assert not _asm13(d).ok


def test_target_mate_allow_overlap_transit_passthrough_is_caught():
    """Swept path may NOT pass through any placed solid, including the part's own
    target mate even if declared in allow_overlap."""
    meshes = {
        "PLATE": M.box(120.0, 120.0, 10.0, (0.0, 0.0, 0.0)),
        # Bracket seats on top of PLATE (z = +5..+25) with minor 0.5 mm press overlap at z = +4.5..+5.0
        "BRKT": M.box(30.0, 30.0, 20.0, (0.0, 0.0, 14.5)),
    }
    rows = [
        "1,PLATE,Target mate plate,1,ea,part,PLATE.glb,,0,0,0",
        "1,BRKT,Mating bracket,1,ea,part,BRKT.glb,,0,0,0",
    ]
    # Approach from BELOW (-Z) passing straight THROUGH its own target mate PLATE
    steps = [
        {"title": "Place plate", "kind": "place", "parts": ["PLATE"],
         "place": {"PLATE": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Pass bracket through its own mate", "kind": "place", "parts": ["BRKT"],
         "place": {"BRKT": {"path": [[0, 0, -80], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d = _build_draft(rows, meshes, steps, allow_overlap=[{"a": "BRKT", "b": "PLATE", "reason": "seated boss overlap"}])
    # ASM-10 skipped PLATE because of allow_overlap:
    assert [c for c in d.collisions.clashes if c.kind == "path"] == []
    # ASM-13 catches transit pass-through of the target mate:
    assert any(f.kind == "path_through_solid" for f in d.feasibility.findings)
    assert not _asm13(d).ok

    # Same bracket approaching cleanly from ABOVE (+Z) passes ASM-13:
    steps_ok = [
        steps[0],
        {"title": "Lower bracket from above", "kind": "place", "parts": ["BRKT"],
         "place": {"BRKT": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d_ok = _build_draft(rows, meshes, steps_ok, allow_overlap=[{"a": "BRKT", "b": "PLATE", "reason": "seated boss overlap"}])
    assert d_ok.feasibility.findings == [], d_ok.feasibility.findings
    assert _asm13(d_ok).ok


def test_trapped_staging_inside_closed_cavity_is_caught():
    """Part staged completely inside a sealed enclosure with short path must fail ASM-13."""
    # Sealed hollow box (6 walls) enclosing [-50..50]^3; small part staged inside at (0,0,15) -> (0,0,0)
    walls = M.merge([
        M.box(120, 120, 10, (0, 0, -55)),
        M.box(120, 120, 10, (0, 0, 55)),
        M.box(10, 120, 100, (-55, 0, 0)),
        M.box(10, 120, 100, (55, 0, 0)),
        M.box(100, 10, 100, (0, -55, 0)),
        M.box(100, 10, 100, (0, 55, 0)),
    ])
    inner = M.box(20, 20, 20, (0, 0, -35))
    meshes = {"BOX": walls, "INNER": inner}
    rows = [
        "1,BOX,Sealed enclosure,1,ea,part,BOX.glb,,0,0,0",
        "1,INNER,Internal block,1,ea,part,INNER.glb,,0,0,0",
    ]
    steps = [
        {"title": "Place closed box", "kind": "place", "parts": ["BOX"],
         "place": {"BOX": {"path": [[0, 0, 150], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Spawn internal part inside closed box", "kind": "place", "parts": ["INNER"],
         "place": {"INNER": {"path": [[0, 0, 40], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d = _build_draft(rows, meshes, steps)
    assert any(f.kind == "trapped_staging" for f in d.feasibility.findings)
    assert not _asm13(d).ok


def test_formed_in_place_allows_wrap_around_internal_core_but_blocks_protruding_rod():
    """A wrap sleeve marked formed_in_place may wrap an internal core, but CANNOT wrap while a
    long through-rod protrudes out both sides through closed holes in the wrap."""
    core = _make_annular_ring(12.0, 33.0, -10.0, 10.0)
    # Hollow wrap tube spanning X=[-40..40], R_in=35, R_out=40
    wrap = _make_annular_ring(35.0, 40.0, -40.0, 40.0)
    # Long rod piercing out both +X and -X past wrap (X=[-120..120])
    rod = _make_rod(10.0, -120.0, 120.0)
    meshes = {"CORE": core, "WRAP": wrap, "THROUGH-ROD": rod}
    rows = [
        "1,CORE,Internal core,1,ea,part,CORE.glb,,0,0,0",
        "1,WRAP,Wrap sleeve,1,ea,part,WRAP.glb,,0,0,0",
        "1,THROUGH-ROD,Through rod,1,ea,part,THROUGH-ROD.glb,,0,0,0",
    ]

    # Case 1: WRAP formed_in_place around CORE, then THROUGH-ROD slides in from +X -> PASS
    steps_ok = [
        {"title": "Core", "kind": "place", "parts": ["CORE"],
         "place": {"CORE": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Wrap in place", "kind": "place", "parts": ["WRAP"], "formed_in_place": ["WRAP"],
         "place": {"WRAP": {"path": [[0, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Slide rod from +X", "kind": "place", "parts": ["THROUGH-ROD"],
         "place": {"THROUGH-ROD": {"path": [[200, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d_ok = _build_draft(rows, meshes, steps_ok)
    assert d_ok.feasibility.findings == [], d_ok.feasibility.findings
    assert _asm13(d_ok).ok

    # Case 2: THROUGH-ROD installed BEFORE WRAP -> even with formed_in_place, protruding rod triggers threading blocked
    steps_bad = [
        {"title": "Core and protruding rod", "kind": "place", "parts": ["CORE", "THROUGH-ROD"],
         "place": {
             "CORE": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC},
             "THROUGH-ROD": {"path": [[200, 0, 0], [0, 0, 0]], "locate": LOC},
         }, "method": METH},
        {"title": "Wrap over protruding rod", "kind": "place", "parts": ["WRAP"], "formed_in_place": ["WRAP"],
         "place": {"WRAP": {"path": [[0, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d_bad = _build_draft(rows, meshes, steps_bad)
    assert any(f.kind == "threading_blocked" for f in d_bad.feasibility.findings)
    assert not _asm13(d_bad).ok


def test_formed_in_place_item_tag_works_and_allows_internal_liner():
    """AsmItem.tags=['formed_in_place'] works equivalently to op.formed_in_place, including
    wet-laid / flexible liners formed inside an already-placed enclosing tube."""
    core = _make_annular_ring(12.0, 33.0, -10.0, 10.0)
    wrap = _make_annular_ring(35.0, 40.0, -40.0, 40.0)
    meshes = {"CORE": core, "WRAP": wrap}
    rows = [
        "1,CORE,Internal core,1,ea,part,CORE.glb,,0,0,0",
        "1,WRAP,Outer sleeve,1,ea,part,WRAP.glb,,0,0,0",
    ]
    steps = [
        {"title": "Core", "kind": "place", "parts": ["CORE"],
         "place": {"CORE": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Wrap in place", "kind": "place", "parts": ["WRAP"],
         "place": {"WRAP": {"path": [[0, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d = _build_draft(rows, meshes, steps)
    # Without tag -> fails degenerate_path + threading_blocked
    assert any(f.kind == "degenerate_path" for f in d.feasibility.findings)
    # With item tag -> passes cleanly
    d.mbom.items["WRAP"].tags.append("formed_in_place")
    rep = feasibility.analyse(d, meshes)
    assert rep.findings == [], rep.findings

    # Placed outer tube encloses moving formed_in_place inner ply/liner -> passes cleanly
    steps_inner = [
        {"title": "Outer tube", "kind": "place", "parts": ["WRAP"],
         "place": {"WRAP": {"path": [[0, 0, 100], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Lay inner liner in place", "kind": "place", "parts": ["CORE"], "formed_in_place": ["CORE"],
         "place": {"CORE": {"path": [[0, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d_inner = _build_draft(rows, meshes, steps_inner)
    assert d_inner.feasibility.findings == [], d_inner.feasibility.findings
    assert _asm13(d_inner).ok


def test_small_part_entering_open_hatch_via_clear_dogleg_passes():
    """A small component reaching inside a hollow enclosure through a wide open top hatch from
    outside along a collision-free dogleg path is physically feasible and passes ASM-13."""
    # Hollow box spanning X=[-100..100], Y=[-50..50], Z=[-50..50] with a wide top hatch on X=[+20..+90]
    walls = M.merge([
        M.box(200, 100, 6, (0, 0, -53)),          # floor
        M.box(120, 100, 6, (-40, 0, 53)),         # roof forward of hatch (X=-100..+20)
        M.box(6, 100, 100, (-103, 0, 0)),         # front end wall
        M.box(6, 100, 100, (103, 0, 0)),          # rear end wall
        M.box(200, 6, 100, (0, -53, 0)),          # left side wall
        M.box(200, 6, 100, (0, 53, 0)),           # right side wall
    ])
    # Sensor sits at X=[-20..0], under the closed roof section, 60 mm forward of the open hatch
    sensor = M.box(20, 20, 20, (-10, 0, 10))
    meshes = {"ENCL": walls, "SENSOR": sensor}
    rows = [
        "1,ENCL,Hollow enclosure with top access hatch,1,ea,part,ENCL.glb,,0,0,0",
        "1,SENSOR,Internal sensor module,1,ea,part,SENSOR.glb,,0,0,0",
    ]
    steps = [
        {"title": "Place enclosure", "kind": "place", "parts": ["ENCL"],
         "place": {"ENCL": {"path": [[0, 0, 160], [0, 0, 0]], "locate": LOC}}, "method": METH},
        {"title": "Drop sensor through top hatch and slide forward", "kind": "place", "parts": ["SENSOR"],
         "place": {"SENSOR": {"path": [[65, 0, 140], [65, 0, 0], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d = _build_draft(rows, meshes, steps)
    assert d.feasibility.findings == [], d.feasibility.findings
    assert _asm13(d).ok


def test_allow_overlap_cradle_fixture_allows_seating_zone_but_blocks_transit():
    """An allow_overlap support cradle fixture permits minor faceted seating overlap within
    the final seating engagement zone when lowered from above, while still blocking a path
    that transits straight through the cradle from below."""
    cradle = M.box(120.0, 120.0, 12.0, (0.0, 0.0, -6.0))  # z = -12..0
    shell = M.box(60.0, 60.0, 6.0, (0.0, 0.0, 2.8))       # seats at z = -0.2..+5.8 (0.2 mm faceted contact)
    meshes = {"JIG-CRADLE": cradle, "SHELL": shell}
    rows = [
        "1,JIG-CRADLE,Support cradle fixture,1,ea,fixture,JIG-CRADLE.glb,,0,0,0",
        "1,SHELL,Curved shell panel,1,ea,part,SHELL.glb,,0,0,0",
    ]
    allow = [{"a": "SHELL", "b": "JIG-CRADLE", "reason": "faceted curved cradle contact"}]

    steps_ok = [
        {"title": "Lower shell onto cradle", "kind": "place", "parts": ["SHELL"],
         "fixtures": ["JIG-CRADLE"],
         "place": {"SHELL": {"path": [[0, 0, 80], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d_ok = _build_draft(rows, meshes, steps_ok, allow_overlap=allow)
    assert d_ok.feasibility.findings == [], d_ok.feasibility.findings
    assert _asm13(d_ok).ok

    steps_bad = [
        {"title": "Push shell through cradle from below", "kind": "place", "parts": ["SHELL"],
         "fixtures": ["JIG-CRADLE"],
         "place": {"SHELL": {"path": [[0, 0, -80], [0, 0, 0]], "locate": LOC}}, "method": METH},
    ]
    d_bad = _build_draft(rows, meshes, steps_bad, allow_overlap=allow)
    assert any(f.kind == "path_through_solid" for f in d_bad.feasibility.findings)
    assert not _asm13(d_bad).ok
