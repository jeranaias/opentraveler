"""Synthetic 100-op, ~1M-triangle airframe-scale benchmark and exact-verdict validator
for ``mfgr.assembly.collide.analyse``.

Usage (always runs at Idle CPU priority by default):

    python scripts/bench_collide.py --mode profile --ops 10
    python scripts/bench_collide.py --mode validate --ops 20 --workers 6
    python scripts/bench_collide.py --mode full --workers 6
"""

from __future__ import annotations

import argparse
import cProfile
import inspect
import io
import json
import math
import os
import pstats
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from mfgr.assembly import bom_io, collide  # noqa: E402
from mfgr.assembly import draft as draft_mod  # noqa: E402
from mfgr.assembly import example  # noqa: E402
from mfgr.assembly import mesh as M  # noqa: E402


def set_idle_priority() -> None:
    """Lower this process (and spawned children on POSIX) to Idle / nice 19."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.argtypes = []
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        h = k32.GetCurrentProcess()
        if not k32.SetPriorityClass(h, 0x00000040):  # IDLE_PRIORITY_CLASS
            print(f"warning: SetPriorityClass failed (winerror={ctypes.get_last_error()})", file=sys.stderr)
    else:
        try:
            os.nice(19)
        except OSError as exc:
            print(f"warning: could not set nice(19): {exc}", file=sys.stderr)


# ---------------------------------------------------------------- watertight subdivided meshes


def subdivided_box(
    sx: float,
    sy: float,
    sz: float,
    center: tuple[float, float, float] = (0.0, 0.0, 0.0),
    nx: int = 8,
    ny: int = 8,
    nz: int = 8,
) -> M.Mesh:
    """Closed, watertight box with outward-facing normals and 4*(nx*ny + ny*nz + nz*nx) triangles."""
    cx, cy, cz = center
    hx, hy, hz = sx / 2.0, sy / 2.0, sz / 2.0
    xs = np.linspace(-hx, hx, nx + 1)
    ys = np.linspace(-hy, hy, ny + 1)
    zs = np.linspace(-hz, hz, nz + 1)

    verts: list[np.ndarray] = []
    faces: list[np.ndarray] = []
    v_off = 0

    def add_grid(u: np.ndarray, v: np.ndarray, make_pts, flip: bool) -> None:
        nonlocal v_off
        nu, nv = len(u), len(v)
        uu, vv = np.meshgrid(u, v, indexing="ij")
        pts = make_pts(uu.ravel(), vv.ravel())
        idx = np.arange(nu * nv, dtype=np.int64).reshape(nu, nv) + v_off
        i00 = idx[:-1, :-1].ravel()
        i10 = idx[1:, :-1].ravel()
        i11 = idx[1:, 1:].ravel()
        i01 = idx[:-1, 1:].ravel()
        if flip:
            t1 = np.column_stack([i00, i11, i10])
            t2 = np.column_stack([i00, i01, i11])
        else:
            t1 = np.column_stack([i00, i10, i11])
            t2 = np.column_stack([i00, i11, i01])
        verts.append(pts)
        faces.append(np.vstack([t1, t2]))
        v_off += nu * nv

    # +Z and -Z
    add_grid(xs, ys, lambda a, b: np.column_stack([a, b, np.full_like(a, hz)]), flip=False)
    add_grid(xs, ys, lambda a, b: np.column_stack([a, b, np.full_like(a, -hz)]), flip=True)
    # +Y and -Y
    add_grid(xs, zs, lambda a, b: np.column_stack([a, np.full_like(a, hy), b]), flip=True)
    add_grid(xs, zs, lambda a, b: np.column_stack([a, np.full_like(a, -hy), b]), flip=False)
    # +X and -X
    add_grid(ys, zs, lambda a, b: np.column_stack([np.full_like(a, hx), a, b]), flip=False)
    add_grid(ys, zs, lambda a, b: np.column_stack([np.full_like(a, -hx), a, b]), flip=True)

    v = np.vstack(verts) + np.array([cx, cy, cz], dtype=float)
    f = np.vstack(faces)
    return M._weld(v[f].reshape(-1, 3), dp=5)


def curved_shell(
    length_x: float,
    span_y: float,
    arch_z: float,
    thickness: float,
    center: tuple[float, float, float] = (0.0, 0.0, 0.0),
    nx: int = 80,
    ny: int = 80,
    invert_arch: bool = False,
) -> M.Mesh:
    """Closed, watertight curved trough/canopy shell (concave along Y) with outward normals.
    Produces ~4*nx*ny + 4*(nx+ny) triangles (e.g., nx=80, ny=80 -> ~26,240 triangles)."""
    cx, cy, cz = center
    xs = np.linspace(-length_x / 2.0, length_x / 2.0, nx + 1)
    ys = np.linspace(-span_y / 2.0, span_y / 2.0, ny + 1)
    xx, yy = np.meshgrid(xs, ys, indexing="ij")
    yn = yy / (span_y / 2.0)  # -1..1
    # Parabolic trough: z = arch_z * yn^2 (lower skin cradle) or arch_z * (1 - yn^2) (upper canopy)
    if invert_arch:
        z_mid = arch_z * (1.0 - yn * yn)
    else:
        z_mid = arch_z * (yn * yn)
    # Approximate unit normal in Y-Z plane pointing towards +Z (for upper face)
    dz_dy = (-2.0 * arch_z * yn / (span_y / 2.0)) if invert_arch else (2.0 * arch_z * yn / (span_y / 2.0))
    inv_len = 1.0 / np.sqrt(1.0 + dz_dy * dz_dy)
    ny_n = -dz_dy * inv_len
    nz_n = inv_len

    half_t = thickness / 2.0
    top = np.column_stack([xx.ravel(), (yy + half_t * ny_n).ravel(), (z_mid + half_t * nz_n).ravel()])
    bot = np.column_stack([xx.ravel(), (yy - half_t * ny_n).ravel(), (z_mid - half_t * nz_n).ravel()])

    n_grid = (nx + 1) * (ny + 1)
    t_idx = np.arange(n_grid, dtype=np.int64).reshape(nx + 1, ny + 1)
    b_idx = t_idx + n_grid

    def quad_tris(a00, a10, a11, a01):
        return np.vstack([np.column_stack([a00, a10, a11]), np.column_stack([a00, a11, a01])])

    faces = [
        # Top surface (+normal)
        quad_tris(t_idx[:-1, :-1].ravel(), t_idx[1:, :-1].ravel(), t_idx[1:, 1:].ravel(), t_idx[:-1, 1:].ravel()),
        # Bottom surface (-normal)
        quad_tris(b_idx[:-1, :-1].ravel(), b_idx[:-1, 1:].ravel(), b_idx[1:, 1:].ravel(), b_idx[1:, :-1].ravel()),
        # Edge x = min (-X outward)
        quad_tris(b_idx[0, :-1], t_idx[0, :-1], t_idx[0, 1:], b_idx[0, 1:]),
        # Edge x = max (+X outward)
        quad_tris(b_idx[-1, :-1], b_idx[-1, 1:], t_idx[-1, 1:], t_idx[-1, :-1]),
        # Edge y = min (-Y outward)
        quad_tris(b_idx[:-1, 0], b_idx[1:, 0], t_idx[1:, 0], t_idx[:-1, 0]),
        # Edge y = max (+Y outward)
        quad_tris(b_idx[:-1, -1], t_idx[:-1, -1], t_idx[1:, -1], b_idx[1:, -1]),
    ]
    v = np.vstack([top, bot]) + np.array([cx, cy, cz], dtype=float)
    f = np.vstack(faces)
    return M.Mesh(v, f)


def subdivided_cylinder(
    r: float,
    h: float,
    axis: str = "x",
    center: tuple[float, float, float] = (0.0, 0.0, 0.0),
    n_ang: int = 48,
    n_ax: int = 40,
) -> M.Mesh:
    """Closed, watertight subdivided cylinder (~2*n_ang*n_ax + 2*n_ang triangles)."""
    ang = np.linspace(0.0, 2.0 * math.pi, n_ang, endpoint=False)
    zs = np.linspace(-h / 2.0, h / 2.0, n_ax + 1)
    c, s = np.cos(ang), np.sin(ang)
    # Rings: (n_ax+1, n_ang, 3)
    rings = np.zeros((n_ax + 1, n_ang, 3), dtype=float)
    rings[:, :, 0] = r * c[None, :]
    rings[:, :, 1] = r * s[None, :]
    rings[:, :, 2] = zs[:, None]
    v_rings = rings.reshape(-1, 3)
    cb_idx = len(v_rings)
    ct_idx = len(v_rings) + 1
    v = np.vstack([v_rings, [[0.0, 0.0, -h / 2.0], [0.0, 0.0, h / 2.0]]])

    faces = []
    idx = np.arange(len(v_rings), dtype=np.int64).reshape(n_ax + 1, n_ang)
    nxt = np.roll(idx, -1, axis=1)
    a00 = idx[:-1, :].ravel()
    a10 = nxt[:-1, :].ravel()
    a11 = nxt[1:, :].ravel()
    a01 = idx[1:, :].ravel()
    faces.append(np.column_stack([a00, a10, a11]))
    faces.append(np.column_stack([a00, a11, a01]))
    # Bottom cap (-Z)
    b0 = idx[0, :]
    b1 = nxt[0, :]
    faces.append(np.column_stack([np.full(n_ang, cb_idx, dtype=np.int64), b1, b0]))
    # Top cap (+Z)
    t0 = idx[-1, :]
    t1 = nxt[-1, :]
    faces.append(np.column_stack([np.full(n_ang, ct_idx, dtype=np.int64), t0, t1]))

    perm = {"z": [0, 1, 2], "x": [2, 0, 1], "y": [1, 2, 0]}[axis]
    v = v[:, perm] + np.asarray(center, dtype=float)
    return M.Mesh(v, np.vstack(faces))


def notched_rib(
    thickness: float = 8.0,
    width: float = 400.0,
    height: float = 120.0,
    notch_w: float = 28.0,
    notch_h: float = 24.0,
    closed: bool = False,
    sub: int = 18,
) -> M.Mesh:
    """Rib with a central top notch (open) or closed window, built from subdivided boxes."""
    side_w = (width - notch_w) / 2.0
    h_tot = height + (24.0 if closed else 0.0)
    parts = [
        subdivided_box(thickness, side_w, h_tot, (0.0, -(notch_w + side_w) / 2.0, h_tot / 2.0), 2, sub, sub),
        subdivided_box(thickness, side_w, h_tot, (0.0, +(notch_w + side_w) / 2.0, h_tot / 2.0), 2, sub, sub),
        subdivided_box(
            thickness, notch_w, height - notch_h, (0.0, 0.0, (height - notch_h) / 2.0), 2, max(4, sub // 3), sub
        ),
    ]
    if closed:
        parts.append(subdivided_box(thickness, notch_w, 24.0, (0.0, 0.0, height + 12.0), 2, max(4, sub // 3), 4))
    return M.merge(parts)


# ---------------------------------------------------------------- synthetic 100-op airframe builder


def build_synthetic_assembly(
    n_ops: int = 100,
    scale_tris: float = 1.0,
    step_mm: float = 5.0,
) -> tuple[object, dict[str, M.Mesh], dict]:
    """Build a realistic 100-op, ~1M-triangle synthetic airframe-scale assembly.

    Returns ``(draft, meshes, stats)``.
    - Op 10: Lower fuselage/wing curved trough shell on build cradle (~70k tris, concave shell enclosing interior)
    - Ops 20..500 (50 ribs/bulkheads along X and wing stations, ~9.5k tris each -> ~475k tris)
      Includes 2 closed-window ribs so vertical stringer drop collides, while tip-slide clears.
    - Ops 510..700 (20 longitudinal spars, stringers, tubular actuators, ~10k tris each -> ~200k tris)
      Includes deliberate path clashes and static interferences for exact-verdict validation.
    - Ops 710..950 (25 internal equipment trays, brackets, ducts, servos, ~8k tris each -> ~200k tris)
      All nested inside the lower shell AABB; includes 2 deliberate path clashes and 2 interferences.
    - Ops 960..1000 (4 upper skins / hatches / fairing shells, ~30k tris each -> ~120k tris)
    Total at n_ops=100, scale_tris=1.0: ~1.07M triangles across 100 ops.
    """
    s = math.sqrt(max(0.05, scale_tris))

    def sc(n: int, lo: int = 2) -> int:
        return max(lo, int(round(n * s)))

    # Shared template meshes (many instances or distinct parts, each realistic triangle density)
    m_lower_skin = curved_shell(2400.0, 1800.0, arch_z=120.0, thickness=6.0, center=(0.0, 0.0, 0.0),
                                nx=sc(135, 10), ny=sc(125, 10), invert_arch=False)  # ~68k tris
    m_upper_skin = curved_shell(1100.0, 800.0, arch_z=80.0, thickness=6.0, center=(0.0, 0.0, 220.0),
                                nx=sc(90, 8), ny=sc(80, 8), invert_arch=True)  # ~29k tris
    m_rib_open = notched_rib(thickness=8.0, width=420.0, height=130.0, notch_w=32.0, notch_h=28.0,
                             closed=False, sub=sc(30, 4))  # ~10k tris
    m_rib_closed = notched_rib(thickness=8.0, width=420.0, height=130.0, notch_w=32.0, notch_h=28.0,
                               closed=True, sub=sc(28, 4))  # ~10k tris
    m_wing_rib = subdivided_box(10.0, 240.0, 90.0, (0.0, 0.0, 45.0), sc(4, 2), sc(42, 4), sc(42, 4))  # ~8.5k tris
    m_spar = subdivided_box(1600.0, 24.0, 24.0, (0.0, 0.0, 114.0), sc(80, 6), sc(14, 2), sc(14, 2))  # ~10k tris
    m_tube = subdivided_cylinder(14.0, 700.0, axis="x", center=(0.0, 0.0, 90.0),
                                 n_ang=sc(52, 12), n_ax=sc(85, 8))  # ~9k tris
    m_tray = subdivided_box(140.0, 110.0, 45.0, (0.0, 0.0, 22.5), sc(26, 4), sc(24, 4), sc(18, 4))  # ~6.2k tris
    m_bracket = subdivided_box(60.0, 60.0, 60.0, (0.0, 0.0, 30.0), sc(28, 4), sc(28, 4), sc(28, 4))  # ~9.4k tris
    m_cradle = subdivided_box(2500.0, 1900.0, 20.0, (0.0, 0.0, -14.0), sc(40, 4), sc(32, 4), 2)  # ~5.5k tris

    meshes: dict[str, M.Mesh] = {
        "SKIN-LO": m_lower_skin,
        "SKIN-UP": m_upper_skin,
        "RIB-OPEN": m_rib_open,
        "RIB-CLSD": m_rib_closed,
        "WRIB": m_wing_rib,
        "SPAR": m_spar,
        "TUBE": m_tube,
        "TRAY": m_tray,
        "BRKT": m_bracket,
        "JIG-CRADLE": m_cradle,
    }

    bom_rows = [
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,AF-100,Synthetic airframe assembly,1,ea,assembly,,,,,",
        "1,JIG-CRADLE,Build cradle fixture,1,ea,fixture,JIG-CRADLE.glb,,0,0,0",
    ]
    steps: list[dict] = []
    expected_path_hits: set[int] = set()
    expected_interferences: set[int] = set()

    loc_std = {"method": "jig_stop", "features": "cradle datum", "by": ["JIG-CRADLE"]}
    method_std = {"hold": "clamps", "tools": ["clamps"]}

    def add_part(pn: str, mesh_key: str, desc: str, x: float, y: float, z: float,
                 path: list[list[float]] | None = None,
                 approach: dict | None = None,
                 fixtures: list[str] | None = None) -> int:
        seq = (len(steps) + 1) * 10
        # Give each unique part_number its own entry referencing mesh_key so steps target cleanly
        meshes[pn] = meshes[mesh_key]
        bom_rows.append(f"1,{pn},{desc},1,ea,part,{pn}.glb,,{x:.1f},{y:.1f},{z:.1f}")
        pl: dict = {"locate": loc_std}
        if path is not None:
            pl["path"] = path
        elif approach is not None:
            pl["approach"] = approach
        else:
            pl["approach"] = {"dir": [0, 0, -1], "distance_mm": 220}
        step: dict = {
            "title": f"Install {pn}",
            "kind": "place",
            "parts": [pn],
            "place": {pn: pl},
            "method": method_std,
        }
        if fixtures:
            step["fixtures"] = fixtures
        steps.append(step)
        return seq

    # Op 10: Lower skin (x in [-1200, 1200], y in [-900, 900], z_top(y) = 3 + 120*(y/900)^2)
    add_part("P001-SKIN-LO", "SKIN-LO", "Lower fuselage skin", 0.0, 0.0, 0.0,
             approach={"dir": [0, 0, -1], "distance_mm": 160}, fixtures=["JIG-CRADLE"])

    # Ops 20..100: 9 main fuselage ribs at x = -800..+800 step 200, y=0, z=14 (clear of skin z<=9.5)
    # Rib at x=200 has closed top bar at z in [144, 168]; notch window is y in [-16, 16], z in [116, 144]
    for rx in (-800, -600, -400, -200, 0, 200, 400, 600, 800):
        if len(steps) >= n_ops:
            break
        mk = "RIB-CLSD" if rx == 200 else "RIB-OPEN"
        add_part(f"P{len(steps)+1:03d}-RIB", mk, f"Main rib X{rx}", rx, 0.0, 14.0,
                 approach={"dir": [0, 0, -1], "distance_mm": 200})

    # Op 110: Spar sliding cleanly from -X tip through all 9 ribs (y=0, z_center = 128, box 1600x24x24 -> z in [116, 140], y in [-12, 12])
    # Seated exactly on notch floor (z=116 touches floor z=116: face contact, NOT interference!)
    if len(steps) < n_ops:
        add_part(f"P{len(steps)+1:03d}-SPAR-SLIDE", "SPAR", "Main spar (tip slide)", 0.0, 0.0, 14.0,
                 path=[[-1750.0, 0.0, 0.0], [0.0, 0.0, 0.0]])

    # Op 120: DELIBERATE PATH CLASH — actuator tube lowered straight down onto closed rib top bar at x=200, y=0
    # Final position is x=200, y=0, z_center=75 (clear below notch floor z=116? Wait: rib web is y in [-16,16] z in [14,116]!)
    # Put tube at x=200, y=80 (rib side wall is at z in [14,168], x in [196,204]), so put tube at x=300, y=0, z=105?
    # Better: put a short tube centered at x=200, y=0, z_world=100 -> Wait: RIB-CLSD has web at z in [14, 116] and top bar at [144, 168]!
    # So to hit ONLY on the path (and be clear at final position!), put a short bracket sitting at x=500, y=0, z=30 (in the bay between ribs x=400 and x=600)
    # with an angled approach path that passes straight through rib x=400!
    if len(steps) < n_ops:
        seq = add_part(f"P{len(steps)+1:03d}-BRKT-PATHHIT", "BRKT", "Bay bracket (path hits rib)",
                       500.0, 80.0, 20.0, path=[[-200.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
        expected_path_hits.add(seq)

    # Op 130: DELIBERATE STATIC INTERFERENCE — bracket lowered into bay x=-500, overlapping rib at x=-400 by 5 mm
    if len(steps) < n_ops:
        # Rib at x=-400 occupies x in [-404, -396]; bracket width 60 -> center at x=-429 occupies [-459, -399] -> 5 mm overlap!
        seq = add_part(f"P{len(steps)+1:03d}-BRKT-OVERLAP", "BRKT", "Bay bracket (interferes with rib)",
                       -429.0, 90.0, 20.0, approach={"dir": [0, 0, -1], "distance_mm": 200})
        expected_interferences.add(seq)

    # Op 140: Clean internal equipment tray nested inside lower skin between ribs x=-200 and x=0 (x=-100, y=-110, z=20)
    if len(steps) < n_ops:
        add_part(f"P{len(steps)+1:03d}-TRAY-OK", "TRAY", "Avionics tray bay 1",
                 -100.0, -110.0, 20.0, approach={"dir": [0, 0, -1], "distance_mm": 220})

    # Op 150: Clean tubular pushrod sliding along +X between ribs on the +Y side (clear of ribs? Wait: put at y=280 outside rib width 210!)
    if len(steps) < n_ops:
        # Skin at y=280 has z_top = 3 + 120*(280/900)^2 = 14.6 mm; tube radius 14 at z_center=90 -> z in [76, 104], well clear!
        add_part(f"P{len(steps)+1:03d}-TUBE-OK", "TUBE", "Actuator tube port",
                 -300.0, 280.0, 10.0, path=[[-800.0, 0.0, 0.0], [0.0, 0.0, 0.0]])

    # Op 160: Clean tubular pushrod on -Y side (y=-280)
    if len(steps) < n_ops:
        add_part(f"P{len(steps)+1:03d}-TUBE-OK2", "TUBE", "Actuator tube stbd",
                 300.0, -280.0, 10.0, path=[[800.0, 0.0, 0.0], [0.0, 0.0, 0.0]])

    # Op 170: DELIBERATE PATH CLASH — vertical drop of a bracket onto already-installed actuator tube at (-300, 280, 100)
    if len(steps) < n_ops:
        # Tube sits at x in [-650, 50], y in [266, 294], z in [86, 114].
        # Put bracket final position BELOW the tube at (-300, 280, 20) -> z in [20, 80] (clear of tube and skin z=14.6!),
        # lowered straight down from z+200 -> passes straight through tube at z=[86, 114]!
        seq = add_part(f"P{len(steps)+1:03d}-BRKT-TUBEHIT", "BRKT", "Lower mount (blocked by tube)",
                       -300.0, 280.0, 20.0, approach={"dir": [0, 0, -1], "distance_mm": 200})
        expected_path_hits.add(seq)

    # Op 180: Clean wing rib on port side (y=560)
    # Skin at y in [440, 680] has max z_top at y=680: 3 + 120*(680/900)^2 = 71.5 mm -> place at z=76 mm
    if len(steps) < n_ops:
        add_part(f"P{len(steps)+1:03d}-WRIB-P0", "WRIB", "Port wing rib 0",
                 -900.0, 560.0, 76.0, approach={"dir": [0, 0, -1], "distance_mm": 180})

    # Op 190: Clean wing rib on stbd side (y=-560)
    if len(steps) < n_ops:
        add_part(f"P{len(steps)+1:03d}-WRIB-S0", "WRIB", "Stbd wing rib 0",
                 -900.0, -560.0, 76.0, approach={"dir": [0, 0, -1], "distance_mm": 180})

    # Op 200: DELIBERATE STATIC INTERFERENCE — tray overlapping lower skin by 6 mm at y=0
    if len(steps) < n_ops:
        # Skin at y=0 has z in [-3, 3]; tray z in [z0, z0+45]. At z0=-3, overlaps skin by 6 mm!
        seq = add_part(f"P{len(steps)+1:03d}-TRAY-SKINHIT", "TRAY", "Battery tray (sunk into skin)",
                       700.0, -110.0, -3.0, approach={"dir": [0, 0, -1], "distance_mm": 180})
        expected_interferences.add(seq)

    # Now fill remaining ops up to n_ops - 4 with realistic wing ribs, fuselage bay trays, brackets, and sub-ribs
    # Wing ribs along X = -800..+900 step 70 mm on port (y=+560) and stbd (y=-560): up to 48 wing ribs!
    wing_positions = []
    for wx in range(-800, 950, 75):
        wing_positions.append((wx, 560.0, "Port"))
        wing_positions.append((wx, -560.0, "Stbd"))

    # Bay trays & brackets in remaining fuselage bays (x in {-700, -500, -300, -100, 100, 300, 500, 700}, y in {-110, +110})
    bay_positions = [
        (-700, -110), (-700, 110), (-500, -110), (-300, -110), (-300, 110),
        (-100, 110), (100, -110), (100, 110), (300, -110), (300, 110),
        (500, -110), (700, 110),
    ]
    # Outer wing brackets at y = +-780 (skin z_top at y=810 is 3 + 120*(810/900)^2 = 100.2 mm -> z=105)
    outer_positions = [(ox, sy) for ox in range(-850, 900, 160) for sy in (780.0, -780.0)]

    n_reserve_skins = 4 if n_ops >= 30 else 0
    limit_internal = n_ops - n_reserve_skins

    for idx_w, (wx, wy, side) in enumerate(wing_positions):
        if len(steps) >= limit_internal:
            break
        # Make 2 wing ribs deliberately collide along a side-entry path (ops ~45 and ~75)
        if idx_w in (20, 40):
            seq = add_part(f"P{len(steps)+1:03d}-WRIB-HIT", "WRIB", f"{side} wing rib X{wx} (path clash)",
                           wx, wy, 76.0, path=[[-150.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
            expected_path_hits.add(seq)
        else:
            add_part(f"P{len(steps)+1:03d}-WRIB", "WRIB", f"{side} wing rib X{wx}",
                     wx, wy, 76.0, approach={"dir": [0, 0, -1], "distance_mm": 180})

    for bx, by in bay_positions:
        if len(steps) >= limit_internal:
            break
        add_part(f"P{len(steps)+1:03d}-TRAY", "TRAY", f"Bay tray X{bx} Y{by}",
                 bx, by, 20.0, approach={"dir": [0, 0, -1], "distance_mm": 200})

    for ox, oy in outer_positions:
        if len(steps) >= limit_internal:
            break
        add_part(f"P{len(steps)+1:03d}-BRKT", "BRKT", f"Wingtip bracket X{ox} Y{oy:+.0f}",
                 ox, oy, 106.0, approach={"dir": [0, 0, -1], "distance_mm": 160})

    # Final 4 ops: upper closing skins/hatches lowered cleanly onto top (z >= 220, clear of all internals <= 185)
    upper_placements = [(-560.0, -410.0), (-560.0, 410.0), (560.0, -410.0), (560.0, 410.0)]
    for ux, uy in upper_placements:
        if len(steps) >= n_ops:
            break
        add_part(f"P{len(steps)+1:03d}-SKIN-UP", "SKIN-UP", f"Upper skin panel X{ux:+.0f} Y{uy:+.0f}",
                 ux, uy, 0.0, approach={"dir": [0, 0, -1], "distance_mm": 180})

    sequence = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": step_mm, "path_clearance_mm": 0.0},
        "steps": steps,
    }
    bom = bom_io.load_bom(("\n".join(bom_rows) + "\n").encode(), "bom.csv")
    loaded_steps = bom_io.load_sequence(json.dumps(sequence))
    shop = example.shop()
    d, _ = draft_mod.draft_assembly("asm_bench", bom, shop, {}, steps=loaded_steps)
    meta = bom_io.sequence_meta(json.dumps(sequence))
    d.tolerances, d.sequence_schema = meta["tolerances"], meta.get("schema")

    # Compute mesh stats and prune unreferenced template aliases
    used_pns = {ln.child for ln in d.mbom.lines} | {pn for pn, it in d.mbom.items.items() if it.kind == "fixture"}
    meshes = {pn: m for pn, m in meshes.items() if pn in used_pns}
    total_tris = sum(len(meshes[pn].f) for pn in used_pns if pn in meshes)
    total_verts = sum(len(meshes[pn].v) for pn in used_pns if pn in meshes)
    stats = {
        "n_ops": len(d.operations),
        "n_bodies": len([pn for pn in used_pns if pn in meshes]),
        "total_triangles": total_tris,
        "total_vertices": total_verts,
        "step_mm": step_mm,
        "expected_path_hits": sorted(expected_path_hits),
        "expected_interferences": sorted(expected_interferences),
    }
    return d, meshes, stats


def build_150_part_60_op_assembly(
    scale_tris: float = 0.35,
    step_mm: float = 5.0,
) -> tuple[object, dict[str, M.Mesh], dict]:
    """Build a synthetic 150-part, 60-op multi-part airframe-scale assembly (including thin
    1.5 mm ribs/baffles and >2,000-triangle curved shells) for full static + two-stage swept
    performance verification (< 120 s with <= 6 workers)."""
    s = math.sqrt(max(0.05, scale_tris))

    def sc(n: int, lo: int = 2) -> int:
        return max(lo, int(round(n * s)))

    m_lower_skin = curved_shell(2400.0, 1800.0, arch_z=120.0, thickness=4.0, center=(0.0, 0.0, 0.0),
                                nx=sc(70, 12), ny=sc(60, 12), invert_arch=False)
    m_upper_skin = curved_shell(1100.0, 800.0, arch_z=80.0, thickness=4.0, center=(0.0, 0.0, 220.0),
                                nx=sc(48, 10), ny=sc(40, 10), invert_arch=True)
    m_rib_open = notched_rib(thickness=8.0, width=420.0, height=130.0, notch_w=32.0, notch_h=28.0,
                             closed=False, sub=sc(16, 4))
    m_rib_closed = notched_rib(thickness=8.0, width=420.0, height=130.0, notch_w=32.0, notch_h=28.0,
                               closed=True, sub=sc(16, 4))
    m_thin_gusset = M.box(2.0, 30.0, 40.0, (0.0, 0.0, 20.0))
    m_thin_baffle = M.box(1.5, 80.0, 50.0, (0.0, 0.0, 25.0))
    m_wing_rib = subdivided_box(6.0, 220.0, 80.0, (0.0, 0.0, 40.0), 2, sc(20, 4), sc(18, 4))
    m_spar = subdivided_box(1600.0, 24.0, 24.0, (0.0, 0.0, 114.0), sc(40, 6), sc(8, 2), sc(8, 2))
    m_tray = subdivided_box(100.0, 90.0, 35.0, (0.0, 0.0, 17.5), sc(12, 3), sc(12, 3), sc(8, 3))
    m_bracket = subdivided_box(40.0, 40.0, 40.0, (0.0, 0.0, 20.0), sc(12, 3), sc(12, 3), sc(12, 3))
    m_cradle = subdivided_box(2500.0, 1900.0, 20.0, (0.0, 0.0, -14.0), sc(24, 4), sc(20, 4), 2)

    templates = {
        "SKIN-LO": m_lower_skin,
        "SKIN-UP": m_upper_skin,
        "RIB-OPEN": m_rib_open,
        "RIB-CLSD": m_rib_closed,
        "GUSSET": m_thin_gusset,
        "BAFFLE": m_thin_baffle,
        "WRIB": m_wing_rib,
        "SPAR": m_spar,
        "TRAY": m_tray,
        "BRKT": m_bracket,
        "JIG-CRADLE": m_cradle,
    }
    meshes: dict[str, M.Mesh] = {"JIG-CRADLE": m_cradle}
    bom_rows = [
        "level,part_number,description,qty,unit,kind,mesh,box_mm,x,y,z",
        "0,AF-150,Synthetic 150-part assembly,1,ea,assembly,,,,,",
        "1,JIG-CRADLE,Build cradle fixture,1,ea,fixture,JIG-CRADLE.glb,,0,0,0",
    ]
    steps: list[dict] = []
    expected_path_hits: set[int] = set()
    expected_interferences: set[int] = set()
    loc_std = {"method": "jig_stop", "features": "cradle datum", "by": ["JIG-CRADLE"]}
    method_std = {"hold": "clamps", "tools": ["clamps"]}
    part_counter = 0

    def add_op(
        title: str,
        items: list[tuple[str, str, float, float, float, list[list[float]] | None, dict | None]],
        fixtures: list[str] | None = None,
    ) -> int:
        nonlocal part_counter
        seq = (len(steps) + 1) * 10
        pns: list[str] = []
        place: dict[str, dict] = {}
        for mesh_key, desc, x, y, z, path, approach in items:
            part_counter += 1
            pn = f"P{part_counter:03d}-{mesh_key}"
            meshes[pn] = templates[mesh_key]
            bom_rows.append(f"1,{pn},{desc},1,ea,part,{pn}.glb,,{x:.1f},{y:.1f},{z:.1f}")
            pl: dict = {"locate": loc_std}
            if path is not None:
                pl["path"] = path
            elif approach is not None:
                pl["approach"] = approach
            else:
                pl["approach"] = {"dir": [0, 0, -1], "distance_mm": 180}
            pns.append(pn)
            place[pn] = pl
        step: dict = {
            "title": title,
            "kind": "place",
            "parts": pns,
            "place": place,
            "method": method_std,
        }
        if fixtures:
            step["fixtures"] = fixtures
        steps.append(step)
        return seq

    # Op 10 (1 part): Lower curved shell
    add_op("Install lower shell", [
        ("SKIN-LO", "Lower curved shell", 0.0, 0.0, 0.0, None, {"dir": [0, 0, -1], "distance_mm": 160}),
    ], fixtures=["JIG-CRADLE"])

    # Ops 20..100 (9 ops x 3 parts = 27 parts -> 28 total): Main ribs + thin 2 mm gussets
    for rx in (-800, -600, -400, -200, 0, 200, 400, 600, 800):
        mk = "RIB-CLSD" if rx == 200 else "RIB-OPEN"
        add_op(f"Install rib X{rx} with gussets", [
            (mk, f"Main rib X{rx}", float(rx), 0.0, 14.0, None, None),
            ("GUSSET", f"Port gusset X{rx}", float(rx + 25), 140.0, 20.0, None, None),
            ("GUSSET", f"Stbd gusset X{rx}", float(rx + 25), -140.0, 20.0, None, None),
        ])

    # Op 110 (1 part -> 29 total): Main spar sliding cleanly from -X tip through ribs
    add_op("Slide main spar", [
        ("SPAR", "Main spar", 0.0, 0.0, 14.0, [[-1750.0, 0.0, 0.0], [0.0, 0.0, 0.0]], None),
    ])

    # Op 120 (2 parts -> 31 total): Deliberate path hit across rib X=400 + clear partner bracket
    seq_ph1 = add_op("Install bay brackets (one blocked)", [
        ("BRKT", "Blocked bay bracket", 500.0, 80.0, 24.0, [[-200.0, 0.0, 0.0], [0.0, 0.0, 0.0]], None),
        ("BRKT", "Clear bay bracket", 500.0, -80.0, 24.0, None, None),
    ])
    expected_path_hits.add(seq_ph1)

    # Op 130 (2 parts -> 33 total): Deliberate static interference with rib X=-400 + clear partner
    seq_ov1 = add_op("Install forward brackets (one overlaps)", [
        ("BRKT", "Overlapping bracket", -421.0, 80.0, 24.0, None, None),
        ("BRKT", "Clear fwd bracket", -500.0, -80.0, 24.0, None, None),
    ])
    expected_interferences.add(seq_ov1)

    # Ops 140..480 (35 ops x 3 parts = 105 parts -> 138 total): Wing ribs, thin 1.5 mm baffles & bay brackets
    for idx_w in range(35):
        wx = -950.0 + idx_w * 56.0
        wy_rib = 560.0 if (idx_w % 2 == 0) else -560.0
        wy_baf = -310.0 if (idx_w % 2 == 0) else 310.0
        wy_brk = 780.0 if (idx_w % 2 == 0) else -780.0
        # Two deliberate path hits on side-sliding brackets crossing already-installed wing ribs
        if idx_w in (15, 29):
            seq_hit = add_op(f"Wing station {idx_w} (path clash)", [
                ("WRIB", f"Wing rib {idx_w}", wx, wy_rib, 76.0, [[-120.0, 0.0, 0.0], [0.0, 0.0, 0.0]], None),
                ("BAFFLE", f"Thin baffle {idx_w}", wx, wy_baf, 30.0, None, None),
                ("BRKT", f"Outer bracket {idx_w}", wx, wy_brk, 110.0, None, None),
            ])
            expected_path_hits.add(seq_hit)
        else:
            add_op(f"Wing station {idx_w}", [
                ("WRIB", f"Wing rib {idx_w}", wx, wy_rib, 76.0, None, None),
                ("BAFFLE", f"Thin baffle {idx_w}", wx, wy_baf, 30.0, None, None),
                ("BRKT", f"Outer bracket {idx_w}", wx, wy_brk, 110.0, None, None),
            ])

    # Ops 490..550 (7 ops = 8 parts -> 146 total; op 550 places 2 trays so 59 place + 1 final inspect = 60 ops)
    tray_xs = (-700.0, -500.0, -300.0, -100.0, 100.0, 300.0)
    for ti, tx in enumerate(tray_xs):
        ty = -100.0 if ti % 2 == 0 else 100.0
        add_op(f"Install equipment tray {ti + 1}", [
            ("TRAY", f"Equipment tray {ti + 1}", tx, ty, 24.0, None, None),
        ])
    add_op("Install aft equipment trays 7-8", [
        ("TRAY", "Equipment tray 7", 500.0, -100.0, 24.0, None, None),
        ("TRAY", "Equipment tray 8", 700.0, 100.0, 24.0, None, None),
    ])

    # Ops 560..590 (4 ops x 1 part = 4 parts -> 150 total; + auto final inspect op = 60 ops): Upper closing skins
    for ux, uy in ((-560.0, -410.0), (-560.0, 410.0), (560.0, -410.0), (560.0, 410.0)):
        add_op(f"Close upper skin ({ux:+.0f}, {uy:+.0f})", [
            ("SKIN-UP", f"Upper skin {ux:+.0f} {uy:+.0f}", ux, uy, 0.0, None, None),
        ])

    sequence = {
        "schema": "opentraveler.sequence/3",
        "tolerances": {"interference_mm": 0.2, "path_step_mm": step_mm, "path_clearance_mm": 0.0},
        "steps": steps,
    }
    bom = bom_io.load_bom(("\n".join(bom_rows) + "\n").encode(), "bom.csv")
    loaded_steps = bom_io.load_sequence(json.dumps(sequence))
    shop = example.shop()
    d, _ = draft_mod.draft_assembly("asm_bench150", bom, shop, {}, steps=loaded_steps)
    meta = bom_io.sequence_meta(json.dumps(sequence))
    d.tolerances, d.sequence_schema = meta["tolerances"], meta.get("schema")

    used_pns = {ln.child for ln in d.mbom.lines} | {pn for pn, it in d.mbom.items.items() if it.kind == "fixture"}
    meshes = {pn: m for pn, m in meshes.items() if pn in used_pns}
    total_tris = sum(len(meshes[pn].f) for pn in used_pns if pn in meshes)
    total_verts = sum(len(meshes[pn].v) for pn in used_pns if pn in meshes)
    stats = {
        "n_ops": len(d.operations),
        "n_parts": part_counter,
        "n_bodies": len([pn for pn in used_pns if pn in meshes]),
        "total_triangles": total_tris,
        "total_vertices": total_verts,
        "step_mm": step_mm,
        "expected_path_hits": sorted(expected_path_hits),
        "expected_interferences": sorted(expected_interferences),
    }
    return d, meshes, stats


def verdict_signature(c) -> list[tuple]:
    """Canonical verdict tuples for exact + quantized-depth/fraction comparison."""
    rows = [
        (
            str(cl.kind),
            int(cl.op),
            str(cl.a),
            str(cl.b),
            "" if cl.allowed is None else str(cl.allowed),
            round(float(cl.depth_mm), 1) if cl.depth_mm is not None else 0.0,
            round(float(cl.fraction), 2) if cl.fraction is not None else -1.0,
        )
        for cl in c.clashes
    ]
    return sorted(rows)


def _analyse(d, meshes: dict, workers: int):
    capped = max(1, min(int(workers), 6))
    params = inspect.signature(collide.analyse).parameters
    if "workers" in params:
        return collide.analyse(d, meshes, workers=capped)
    return collide.analyse(d, meshes)


def _assert_expected_clashes(res, stats: dict) -> bool:
    got_path = {cl.op for cl in res.clashes if cl.kind == "path"}
    got_inter = {cl.op for cl in res.clashes if cl.kind == "interference"}
    miss_path = sorted(set(stats.get("expected_path_hits", [])) - got_path)
    miss_inter = sorted(set(stats.get("expected_interferences", [])) - got_inter)
    if miss_path or miss_inter:
        print(
            f"ERROR: missed planted clashes (path={miss_path}, interference={miss_inter})",
            file=sys.stderr,
        )
        return False
    return True


def _json_default(obj):
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _write_report(out_path: str | Path, report: dict) -> Path:
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, indent=2, default=_json_default) + "\n"
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_name = fh.name
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, dest)
        tmp_name = None
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)
    return dest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("profile", "full", "validate", "stats", "bench150"), default="stats")
    ap.add_argument("--ops", type=int, default=100)
    ap.add_argument("--scale-tris", type=float, default=1.0)
    ap.add_argument("--step-mm", type=float, default=5.0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--no-idle", action="store_true")
    ap.add_argument("--out", type=str, default="")
    args = ap.parse_args()

    if not args.no_idle:
        set_idle_priority()

    t_build0 = time.perf_counter()
    if args.mode == "bench150":
        d, meshes, stats = build_150_part_60_op_assembly(scale_tris=args.scale_tris, step_mm=args.step_mm)
    else:
        d, meshes, stats = build_synthetic_assembly(n_ops=args.ops, scale_tris=args.scale_tris, step_mm=args.step_mm)
    t_build = time.perf_counter() - t_build0
    print(f"Built assembly: {stats['n_ops']} ops, {stats['n_bodies']} bodies, "
          f"{stats['total_triangles']:,} tris, {stats['total_vertices']:,} verts in {t_build:.2f}s")

    if args.mode == "stats":
        return

    capped_workers = max(1, min(int(args.workers), 6))

    if args.mode == "bench150":
        t0 = time.perf_counter()
        res = _analyse(d, meshes, capped_workers)
        dt = time.perf_counter() - t0
        report = {
            "stats": stats,
            "workers": capped_workers,
            "elapsed_s": round(dt, 3),
            "clashes": [cl.model_dump() for cl in res.clashes],
            "n_path_clashes": sum(1 for cl in res.clashes if cl.kind == "path"),
            "n_interference_clashes": sum(1 for cl in res.clashes if cl.kind == "interference"),
            "decimation_max_error_mm": getattr(res, "decimation_error_mm", None),
        }
        print(f"BENCH150 ({stats['n_parts']} parts, {stats['n_ops']} ops, {stats['total_triangles']:,} tris, "
              f"workers={capped_workers}): {dt:.2f}s (target < 120s)")
        print(f"  clashes: {len(res.clashes)} (path={report['n_path_clashes']}, "
              f"interference={report['n_interference_clashes']})")
        if args.out:
            _write_report(args.out, report)
        if not _assert_expected_clashes(res, stats):
            sys.exit(1)
        return

    if args.mode == "profile":
        pr = cProfile.Profile()
        t0 = time.perf_counter()
        pr.enable()
        res = collide.analyse(d, meshes)
        pr.disable()
        dt = time.perf_counter() - t0
        print(f"collide.analyse ({stats['n_ops']} ops, {stats['total_triangles']:,} tris): {dt:.2f}s, "
              f"clashes={len(res.clashes)}")
        for cl in res.clashes:
            print(f"  {cl.kind:12s} op={cl.op:4d} a={cl.a} b={cl.b} depth={cl.depth_mm} frac={cl.fraction}")
        buf = io.StringIO()
        pstats.Stats(pr, stream=buf).sort_stats("cumtime").print_stats(25)
        print(buf.getvalue())
        return

    if args.mode == "full":
        t0 = time.perf_counter()
        res = _analyse(d, meshes, capped_workers)
        dt = time.perf_counter() - t0
        report = {
            "stats": stats,
            "workers": capped_workers,
            "elapsed_s": round(dt, 3),
            "clashes": [cl.model_dump() for cl in res.clashes],
            "n_path_clashes": sum(1 for cl in res.clashes if cl.kind == "path"),
            "n_interference_clashes": sum(1 for cl in res.clashes if cl.kind == "interference"),
            "decimation_max_error_mm": getattr(res, "decimation_error_mm", None),
        }
        print(f"FULL BENCHMARK ({stats['n_ops']} ops, {stats['total_triangles']:,} tris, workers={capped_workers}): "
              f"{dt:.2f}s (target < 300s)")
        print(f"  clashes: {len(res.clashes)} (path={report['n_path_clashes']}, "
              f"interference={report['n_interference_clashes']})")
        if report["decimation_max_error_mm"] is not None:
            print(f"  conservative envelope error bound: {report['decimation_max_error_mm']} mm")
        if args.out:
            _write_report(args.out, report)
        if not _assert_expected_clashes(res, stats):
            sys.exit(1)
        return

    if args.mode == "validate":
        t0 = time.perf_counter()
        fast = _analyse(d, meshes, capped_workers)
        dt_fast = time.perf_counter() - t0
        t1 = time.perf_counter()
        exact = collide.analyse_exact(d, meshes)
        dt_exact = time.perf_counter() - t1
        sig_fast = verdict_signature(fast)
        sig_exact = verdict_signature(exact)
        agree = (sig_fast == sig_exact)
        planted_ok = _assert_expected_clashes(fast, stats) and _assert_expected_clashes(exact, stats)
        print(f"VALIDATION ({stats['n_ops']} ops, {stats['total_triangles']:,} tris):")
        print(f"  exact: {dt_exact:.2f}s ({len(exact.clashes)} clashes)")
        print(f"  fast ({capped_workers}w): {dt_fast:.2f}s ({len(fast.clashes)} clashes) -> {dt_exact/max(dt_fast, 1e-6):.1f}x")
        print(f"  verdict agreement: {'100% IDENTICAL' if agree else 'MISMATCH!'}")
        if not agree or not planted_ok:
            if not agree:
                print("  only in fast:", set(sig_fast) - set(sig_exact))
                print("  only in exact:", set(sig_exact) - set(sig_fast))
            sys.exit(1)


if __name__ == "__main__":
    main()
