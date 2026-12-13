"""Parametric job-shop part families.

Each ``gen_*`` takes a ``random.Random`` and returns ``(shape, spec)`` where
``spec`` holds everything the ground truth needs that the generator knows
exactly: features, analytic bbox and volume, stock, expected operations and the
cylinder radii a re-measure must find. All lengths in mm.
"""

from __future__ import annotations

import math
import random

from build123d import (
    Align,
    Axis,
    Box,
    Compound,
    Cylinder,
    Face,
    Plane,
    Polygon,
    Pos,
    RectangleRounded,
    Rot,
    Wire,
    extrude,
    revolve,
)

from .truth import (
    FeatureList,
    box_mm3,
    cyl_checks,
    cyl_mm3,
    keyway_area_mm2,
    revolved_polygon_mm3,
    rounded_rect_mm2,
)

MIN = (Align.MIN, Align.MIN, Align.MIN)
CTR = (Align.CENTER, Align.CENTER, Align.CENTER)

# Drill / counterbore pairs for metric socket-head screws (clearance, cb dia, cb depth)
CBORE = [(5.5, 10.0, 5.5), (6.6, 11.0, 6.5), (9.0, 15.0, 8.6), (11.0, 18.0, 10.8), (13.5, 20.0, 13.0)]
DRILLS = [3.3, 4.2, 5.0, 5.5, 6.6, 6.8, 8.5, 9.0, 10.2, 11.0]
PLATE_T = [6.0, 8.0, 10.0, 12.0, 16.0, 20.0, 25.0]
# Codes from the demo shop (mfgr.routing.shop); "5052-H32" is deliberately not stocked so some sheet parts must be flagged.
MACH_MATERIALS = ["AL6061-T6", "AL6061-T6", "AL7075-T6", "CS1018", "SS304"]
SHEET_MATERIALS = ["AL6061-T6", "CS1018", "SS304", "5052-H32"]
FINISHES = [None, None, "clear anodize", "black anodize", "zinc plate", "powder coat"]


def _q(rng: random.Random, lo: float, hi: float, step: float = 5.0) -> float:
    """Uniform value on a grid of ``step`` within [lo, hi]."""
    n = int(math.floor((hi - lo) / step))
    return lo + step * rng.randint(0, max(n, 0))


def _ops(*steps) -> list[dict]:
    out = []
    for i, s in enumerate(steps):
        kind, desc, axis, fids = (list(s) + [None, None])[:4]
        out.append({"seq": 10 * (i + 1), "kind": kind, "description": desc,
                    "setup_axis": axis, "feature_ids": fids or []})
    return out


def _mill_setups(fl: FeatureList, back_face: bool = False, top: str = "+Z") -> list[tuple]:
    """The fewest setups a shop with a 5-axis would use: op 1 from the top, with any
    side features in the same clamping on the 5-axis (3+2); op 2 flips to the bottom
    when features sit there or the stock is thicker than the part (face to size)."""
    from .truth import axis_label

    by: dict[str, list[str]] = {}
    for f in fl.items:
        if f["kind"] in ("through_hole", "blind_hole", "counterbore", "pocket", "slot") and f["axis"]:
            a = f["axis"]
            key = axis_label((a["x"], a["y"], a["z"]))
            if f["kind"] == "through_hole" and key == "-" + top[1]:
                key = top  # a through hole is drilled from either side: from op 1
            by.setdefault(key, []).append(f["id"])
    bottom = ("-" if top[0] == "+" else "+") + top[1]
    sides = [k for k in ("+X", "-X", "+Y", "-Y", "+Z", "-Z") if k in by and k not in (top, bottom)]
    out = []
    if sides:
        out.append(("mill_5ax", f"5-axis op 1: {top} side and {', '.join(sides)}", top,
                    by.get(top, []) + [x for k in sides for x in by[k]]))
    else:
        out.append(("mill_3ax", f"Mill op 1: {top} side", top, by.get(top, [])))
    if bottom in by or back_face:
        out.append(("mill_3ax", f"Mill op 2 (flip): {bottom} side", bottom, by.get(bottom, [])))
    return out


def _hole_tool(d: float, length: float, at, axis: str):
    """A cylinder of diameter d, centred at ``at``, along the given principal axis."""
    c = Cylinder(d / 2, length, align=CTR)
    rot = {"Z": Rot(0, 0, 0), "X": Rot(0, 90, 0), "Y": Rot(90, 0, 0)}[axis]
    return Pos(*at) * rot * c


def _bbox(mn, mx) -> dict:
    return {"min": list(mn), "max": list(mx)}


# ---------------------------------------------------------------- plate
def gen_plate(rng: random.Random):
    T = rng.choice(PLATE_T)
    fl = FeatureList()
    variant = rng.choice(["grid", "grid", "bolt_circle"])
    cyl: list[tuple[float, int]] = []
    removed = 0.0
    if variant == "grid":
        L = _q(rng, 80, 250)
        W = _q(rng, 50, min(L, 180))
        cb = rng.random() < 0.5 and T >= 8
        if cb:
            opts = [c for c in CBORE if c[2] < T - 2 and c[1] < min(L, W) / 4]
            cb = bool(opts)
        if cb:
            d, cbd, cbh = rng.choice(opts)
            env = cbd
        else:
            d = rng.choice([x for x in DRILLS if x < min(L, W) / 6])
            env = d
        m = max(env / 2 + 6.0, 1.5 * env)
        cols = 3 if (L >= 140 and rng.random() < 0.6) else 2
        xs = [m + i * (L - 2 * m) / (cols - 1) for i in range(cols)]
        ys = [m, W - m]
        part = Box(L, W, T, align=MIN)
        for x in xs:
            for y in ys:
                if cb:
                    part -= _hole_tool(d, 3 * T, (x, y, T / 2), "Z")
                    part -= Pos(x, y, T - cbh) * Cylinder(cbd / 2, cbh + 1, align=(Align.CENTER, Align.CENTER, Align.MIN))
                    v = cyl_mm3(cbd, cbh) + cyl_mm3(d, T - cbh)
                    fl.add("counterbore", {"diameter": d, "cb_diameter": cbd, "cb_depth": cbh, "depth": T},
                           (0, 0, 1), (x, y, T), v, "edge_pattern")
                else:
                    part -= _hole_tool(d, 3 * T, (x, y, T / 2), "Z")
                    v = cyl_mm3(d, T)
                    fl.add("through_hole", {"diameter": d, "depth": T}, (0, 0, 1), (x, y, T), v, "edge_pattern")
                removed += v
        n = cols * 2
        cyl.append((d / 2, n))
        if cb:
            cyl.append((cbd / 2, n))
        # optional blind holes from the bottom at the short-edge midpoints -> second setup
        if rng.random() < 0.35 and T >= 10:
            bd = rng.choice([4.2, 5.0, 6.8])
            bh = round(min(T - 3, 2.5 * bd), 1)
            if W / 2 - m > (env + bd) / 2 + 3:
                for x in (m, L - m):
                    part -= Pos(x, W / 2, -1) * Cylinder(bd / 2, bh + 1, align=(Align.CENTER, Align.CENTER, Align.MIN))
                    v = cyl_mm3(bd, bh)
                    fl.add("blind_hole", {"diameter": bd, "depth": bh}, (0, 0, -1), (x, W / 2, 0), v, "bottom")
                    removed += v
                cyl.append((bd / 2, 2))
        # optional central pocket
        if rng.random() < 0.6 and T >= 8:
            inset = m + env / 2 + 5
            a_max, b_max = L - 2 * inset, W - 2 * inset
            if any(f["group"] == "bottom" for f in fl.items):
                a_max = min(a_max, L - 2 * (m + 6) - 2 * 6)
            if a_max >= 20 and b_max >= 15:
                a = _q(rng, 20, a_max, 2.5)
                b = _q(rng, 15, b_max, 2.5)
                rc = rng.choice([3.0, 4.0, 5.0, 6.0])
                rc = min(rc, b / 2 - 1)
                dp = round(min(T - 3, rng.choice([3.0, 4.0, 5.0, 6.0, 8.0])), 1)
                part -= extrude(Plane.XY.offset(T - dp) * Pos(L / 2, W / 2) * RectangleRounded(a, b, rc), amount=dp + 1)
                v = rounded_rect_mm2(a, b, rc) * dp
                fl.add("pocket", {"length": a, "width": b, "depth": dp, "corner_radius": rc},
                       (0, 0, 1), (L / 2, W / 2, T), v, "pocket")
                removed += v
                cyl.append((rc, 4))
    else:
        L = W = _q(rng, 80, 200)
        Dc = _q(rng, 20, L / 3, 2.0)
        d = rng.choice([5.5, 6.6, 9.0])
        n = rng.choice([4, 6, 8])
        rmin = Dc / 2 + d / 2 + 5
        rmax = L / 2 - d / 2 - 6
        Rbc = round(rng.uniform(rmin, rmax), 1) if rmax > rmin else rmin
        part = Box(L, W, T, align=MIN)
        part -= _hole_tool(Dc, 3 * T, (L / 2, W / 2, T / 2), "Z")
        v = cyl_mm3(Dc, T)
        fl.add("through_hole", {"diameter": Dc, "depth": T}, (0, 0, 1), (L / 2, W / 2, T), v, "center_bore")
        removed += v
        for i in range(n):
            ang = 2 * math.pi * i / n
            x, y = L / 2 + Rbc * math.cos(ang), W / 2 + Rbc * math.sin(ang)
            part -= _hole_tool(d, 3 * T, (x, y, T / 2), "Z")
            v = cyl_mm3(d, T)
            fl.add("through_hole", {"diameter": d, "depth": T, "bolt_circle_diameter": 2 * Rbc},
                   (0, 0, 1), (x, y, T), v, "bolt_circle")
            removed += v
        cyl += [(Dc / 2, 1), (d / 2, n)]
    vol = box_mm3(L, W, T) - removed
    spec = dict(
        params={"variant": variant, "L": L, "W": W, "T": T},
        features=fl, bbox=_bbox((0, 0, 0), (L, W, T)), volume_mm3=vol, bodies=1,
        stock={"kind": "plate", "size_mm": [L + 6, W + 6, T]},
        is_rotational=False, is_sheet_metal=False, sheet_thickness_mm=None,
        operations=_ops(("saw", "Saw plate blank"), *_mill_setups(fl), ("deburr", "Deburr"),
                        ("inspect", "Final inspection"), ("pack", "Pack")),
        cyl=cyl_checks(cyl), description=f"Plate {L:g}x{W:g}x{T:g}",
    )
    return part, spec


# ---------------------------------------------------------------- L-bracket
def gen_l_bracket(rng: random.Random):
    T = rng.choice([6.0, 8.0, 10.0, 12.0])
    L = _q(rng, 50, 150)
    W = _q(rng, 30, 100)
    H = _q(rng, 40, 120)
    d = rng.choice([x for x in DRILLS if 5 <= x <= 11])
    m = max(d / 2 + 5, 1.5 * d)
    part = Box(L, W, T, align=MIN) + Box(T, W, H, align=MIN)
    fl = FeatureList()
    removed = 0.0
    ys = [W / 2] if W < 45 else [m, W - m]
    bx = [L - m] if (L - T) < 4 * m else [T + 2 * m, L - m]
    nbase = 0
    for x in bx:
        for y in ys:
            part -= _hole_tool(d, 3 * T, (x, y, T / 2), "Z")
            v = cyl_mm3(d, T)
            fl.add("through_hole", {"diameter": d, "depth": T}, (0, 0, 1), (x, y, T), v, "base")
            removed += v
            nbase += 1
    nleg = 0
    zs = [T + (H - T) / 2] if H - T < 4 * m else [T + 2 * m, H - m]
    for z in zs:
        for y in ys:
            part -= _hole_tool(d, 3 * T, (T / 2, y, z), "X")
            v = cyl_mm3(d, T)
            fl.add("through_hole", {"diameter": d, "depth": T}, (-1, 0, 0), (0, y, z), v, "leg")
            removed += v
            nleg += 1
    vol = box_mm3(L, W, T) + box_mm3(T, W, H - T) - removed
    spec = dict(
        params={"L": L, "W": W, "H": H, "T": T, "hole": d},
        features=fl, bbox=_bbox((0, 0, 0), (L, W, H)), volume_mm3=vol, bodies=1,
        stock={"kind": "bar_rect", "size_mm": [L + 3, W + 3, H + 3]},
        is_rotational=False, is_sheet_metal=False, sheet_thickness_mm=None,
        operations=_ops(("saw", "Saw block"), *_mill_setups(fl, back_face=True), ("deburr", "Deburr"),
                        ("inspect", "Final inspection"), ("pack", "Pack")),
        cyl=cyl_checks([(d / 2, nbase + nleg)]), description=f"L-bracket {L:g}x{W:g}x{H:g} t{T:g}",
    )
    return part, spec


# ---------------------------------------------------------------- housing block
def gen_housing(rng: random.Random):
    L = _q(rng, 60, 200)
    W = _q(rng, 50, min(L, 160))
    H = _q(rng, 25, 80)
    wall = rng.choice([8.0, 10.0, 12.0, 15.0])
    a, b = L - 2 * wall, W - 2 * wall
    dp = round(_q(rng, 10, max(10, H - 12), 2.5), 1)
    floor = H - dp
    rc = rng.choice([4.0, 5.0, 6.0, 8.0])
    rc = min(rc, b / 2 - 1)
    part = Box(L, W, H, align=MIN)
    part -= extrude(Plane.XY.offset(H - dp) * Pos(L / 2, W / 2) * RectangleRounded(a, b, rc), amount=dp + 1)
    fl = FeatureList()
    v = rounded_rect_mm2(a, b, rc) * dp
    fl.add("pocket", {"length": a, "width": b, "depth": dp, "corner_radius": rc}, (0, 0, 1), (L / 2, W / 2, H), v, "pocket")
    removed = v
    cyl = [(rc, 4)]
    # tapped-style blind holes in the four corners of the rim
    td = max([x for x in (3.3, 4.2, 5.0, 6.8) if x <= wall - 4] or [3.3])
    th = round(min(2.5 * td, H - 4), 1)
    for x in (wall / 2, L - wall / 2):
        for y in (wall / 2, W - wall / 2):
            part -= Pos(x, y, H - th) * Cylinder(td / 2, th + 1, align=(Align.CENTER, Align.CENTER, Align.MIN))
            v = cyl_mm3(td, th)
            fl.add("blind_hole", {"diameter": td, "depth": th}, (0, 0, 1), (x, y, H), v, "rim")
            removed += v
    cyl.append((td / 2, 4))
    # side ports into the floor, from +X and optionally -X
    sides = ["+X"] + (["-X"] if rng.random() < 0.5 else [])
    sd = max([x for x in (5.0, 6.8, 8.5, 10.2) if x <= floor - 6] or [0])
    nside = 0
    if sd:
        sh = round(min(L / 3, 20.0), 1)
        for s in sides:
            x0 = L - sh if s == "+X" else -1
            tool = Pos(x0, W / 2, floor / 2) * Rot(0, 90, 0) * Cylinder(sd / 2, sh + 1, align=(Align.CENTER, Align.CENTER, Align.MIN))
            part -= tool
            v = cyl_mm3(sd, sh)
            ax = (1, 0, 0) if s == "+X" else (-1, 0, 0)
            fl.add("blind_hole", {"diameter": sd, "depth": sh}, ax, (L if s == "+X" else 0, W / 2, floor / 2), v, "side")
            removed += v
            nside += 1
        cyl.append((sd / 2, nside))
    vol = box_mm3(L, W, H) - removed
    spec = dict(
        params={"L": L, "W": W, "H": H, "wall": wall, "pocket_depth": dp},
        features=fl, bbox=_bbox((0, 0, 0), (L, W, H)), volume_mm3=vol, bodies=1,
        stock={"kind": "bar_rect", "size_mm": [L + 3, W + 3, H + 3]},
        is_rotational=False, is_sheet_metal=False, sheet_thickness_mm=None,
        operations=_ops(("saw", "Saw block"), *_mill_setups(fl, back_face=True), ("deburr", "Deburr"),
                        ("inspect", "Final inspection"), ("pack", "Pack")),
        cyl=cyl_checks(cyl), description=f"Housing {L:g}x{W:g}x{H:g}",
    )
    return part, spec


# ---------------------------------------------------------------- stepped shaft
def _revolve_rz(pts):
    face = Plane.XZ * Polygon(*pts, align=None)
    return revolve(face, Axis.Z, 360)


def gen_shaft(rng: random.Random):
    nseg = rng.randint(2, 4)
    pool = [10.0, 12.0, 16.0, 20.0, 25.0, 30.0, 35.0, 40.0, 50.0]
    while True:
        ds = [rng.choice(pool) for _ in range(nseg)]
        if len(set(ds)) == nseg and all(abs(ds[i] - ds[i + 1]) >= 4 for i in range(nseg - 1)):
            break
    ls = [_q(rng, 15, 80) for _ in range(nseg)]
    c_end = rng.choice([0.5, 1.0, 1.5])
    cs = 0.5
    # (r, z) profile with end chamfers and a chamfer on every shoulder's outer edge
    pts = [(0.0, 0.0), (ds[0] / 2 - c_end, 0.0), (ds[0] / 2, c_end)]
    z = 0.0
    for i in range(nseg - 1):
        z += ls[i]
        r0, r1 = ds[i] / 2, ds[i + 1] / 2
        if r1 < r0:
            pts += [(r0, z - cs), (r0 - cs, z), (r1, z)]
        else:
            pts += [(r0, z), (r1 - cs, z), (r1, z + cs)]
    z += ls[-1]
    pts += [(ds[-1] / 2, z - c_end), (ds[-1] / 2 - c_end, z), (0.0, z)]
    Ltot = z
    part = _revolve_rz(pts)
    vol = revolved_polygon_mm3(pts)
    fl = FeatureList()
    z = 0.0
    for i in range(nseg):
        fl.add("turned_diameter", {"diameter": ds[i], "length": ls[i], "z_start": z, "z_end": z + ls[i]}, (0, 0, 1), (0, 0, z + ls[i] / 2), 0.0, "turn")
        z += ls[i]
    fl.add("chamfer", {"size": c_end, "diameter": ds[0]}, (0, 0, -1), (0, 0, 0), 0.0, "end")
    fl.add("chamfer", {"size": c_end, "diameter": ds[-1]}, (0, 0, 1), (0, 0, Ltot), 0.0, "end")
    z = 0.0
    for i in range(nseg - 1):
        z += ls[i]
        fl.add("chamfer", {"size": cs, "diameter": max(ds[i], ds[i + 1])}, (0, 0, 1), (0, 0, z), 0.0, "shoulder")
    ops = [("saw", "Saw bar"), ("lathe", "Turn complete")]
    # keyway on the largest segment that is long enough
    cand = [i for i in range(nseg) if ds[i] >= 12 and ls[i] >= 25]
    if cand and rng.random() < 0.75:
        i = max(cand, key=lambda j: ds[j])
        R = ds[i] / 2
        w = {12: 4, 16: 5, 20: 6, 25: 8, 30: 8, 35: 10, 40: 12, 50: 14}[int(ds[i])]
        kd = {4: 2.5, 5: 3.0, 6: 3.5, 8: 4.0, 10: 5.0, 12: 5.0, 14: 5.5}[w]
        kl = _q(rng, 10, ls[i] - 10, 2.5)
        z0 = sum(ls[:i]) + (ls[i] - kl) / 2
        part -= Pos(R - kd, -w / 2, z0) * Box(kd + 5, w, kl, align=MIN)
        kv = keyway_area_mm2(R, w, kd) * kl
        vol -= kv
        kid = fl.add("slot", {"width": float(w), "depth": kd, "length": kl}, (1, 0, 0), (R, 0, z0 + kl / 2), kv, "keyway")
        ops.append(("mill_3ax", "Mill keyway", "+X", [kid]))
    Dmax = max(ds)
    spec = dict(
        params={"diameters": ds, "lengths": ls, "end_chamfer": c_end},
        features=fl, bbox=_bbox((-Dmax / 2, -Dmax / 2, 0), (Dmax / 2, Dmax / 2, Ltot)), volume_mm3=vol, bodies=1,
        stock={"kind": "bar_round", "size_mm": [Dmax + 3, Dmax + 3, Ltot + 4]},
        is_rotational=True, is_sheet_metal=False, sheet_thickness_mm=None,
        operations=_ops(*ops, ("deburr", "Deburr"), ("inspect", "Final inspection"), ("pack", "Pack")),
        cyl=cyl_checks([(d / 2, 1) for d in ds]), description=f"Stepped shaft {nseg} dia L{Ltot:g}",
    )
    return part, spec


# ---------------------------------------------------------------- flanged bushing
def gen_bushing(rng: random.Random):
    bore = rng.choice([8.0, 10.0, 12.0, 16.0, 20.0, 25.0])
    Db = bore + rng.choice([6.0, 8.0, 10.0, 12.0])
    Df = Db + rng.choice([10.0, 16.0, 20.0, 30.0])
    Tf = rng.choice([4.0, 5.0, 6.0, 8.0])
    Lb = _q(rng, 10, 60)
    c = rng.choice([0.5, 1.0])
    cb = 0.5
    rb, Rb, Rf = bore / 2, Db / 2, Df / 2
    Z = Tf + Lb
    pts = [(rb + cb, 0.0), (Rf, 0.0), (Rf, Tf), (Rb, Tf), (Rb, Z - c), (Rb - c, Z),
           (rb + cb, Z), (rb, Z - cb), (rb, cb)]
    part = _revolve_rz(pts)
    vol = revolved_polygon_mm3(pts)
    fl = FeatureList()
    fl.add("through_hole", {"diameter": bore, "depth": Z}, (0, 0, 1), (0, 0, Z), 0.0, "bore")
    fl.add("turned_diameter", {"diameter": Df, "length": Tf, "z_start": 0.0, "z_end": Tf}, (0, 0, 1), (0, 0, Tf / 2), 0.0, "flange")
    fl.add("turned_diameter", {"diameter": Db, "length": Lb, "z_start": Tf, "z_end": Z}, (0, 0, 1), (0, 0, Tf + Lb / 2), 0.0, "body")
    fl.add("chamfer", {"size": c, "diameter": Db}, (0, 0, 1), (0, 0, Z), 0.0, "end")
    fl.add("chamfer", {"size": cb, "diameter": bore}, (0, 0, -1), (0, 0, 0), 0.0, "bore")
    fl.add("chamfer", {"size": cb, "diameter": bore}, (0, 0, 1), (0, 0, Z), 0.0, "bore")
    cyl = [(rb, 1), (Rb, 1), (Rf, 1)]
    ops = [("saw", "Saw bar"), ("lathe", "Turn complete")]
    hd = rng.choice([4.2, 5.5, 6.6])
    if Rf - Rb >= hd + 6 and rng.random() < 0.6:
        n = rng.choice([3, 4, 6])
        Rbc = (Rf + Rb) / 2
        ids = []
        for i in range(n):
            ang = 2 * math.pi * i / n
            x, y = Rbc * math.cos(ang), Rbc * math.sin(ang)
            part -= _hole_tool(hd, 3 * Tf, (x, y, Tf / 2), "Z")
            v = cyl_mm3(hd, Tf)
            vol -= v
            ids.append(fl.add("through_hole", {"diameter": hd, "depth": Tf, "bolt_circle_diameter": 2 * Rbc},
                              (0, 0, 1), (x, y, Tf), v, "flange_holes"))
        cyl.append((hd / 2, n))
        ops.append(("mill_3ax", "Drill flange holes", "+Z", ids))
    spec = dict(
        params={"bore": bore, "body_dia": Db, "flange_dia": Df, "flange_t": Tf, "body_len": Lb},
        features=fl, bbox=_bbox((-Rf, -Rf, 0), (Rf, Rf, Z)), volume_mm3=vol, bodies=1,
        stock={"kind": "bar_round", "size_mm": [Df + 3, Df + 3, Z + 4]},
        is_rotational=True, is_sheet_metal=False, sheet_thickness_mm=None,
        operations=_ops(*ops, ("deburr", "Deburr"), ("inspect", "Final inspection"), ("pack", "Pack")),
        cyl=cyl_checks(cyl), description=f"Flanged bushing D{Df:g}/{Db:g} bore {bore:g}",
    )
    return part, spec


# ---------------------------------------------------------------- sheet-metal bracket
def _face(pts3):
    w = Wire.make_polygon([tuple(p) for p in pts3], close=True)
    try:
        return Face(w)
    except Exception:  # older build123d
        return Face.make_from_wires(w)


def _rot_y(p, c, ang):
    """Rotate point p (x, z) about centre c by ang (rad) in the XZ plane, sense matching Rot about +Y."""
    dx, dz = p[0] - c[0], p[1] - c[1]
    # rotation about +Y: x' = x cos + z sin, z' = -x sin + z cos
    return (c[0] + dx * math.cos(ang) + dz * math.sin(ang), c[1] - dx * math.sin(ang) + dz * math.cos(ang))


def gen_sheet(rng: random.Random):
    t = rng.choice([1.5, 2.0, 3.0])
    ri = rng.choice([1.0, 1.5]) * t
    rm = ri + t / 2
    W = _q(rng, 30, 120)
    nb = rng.randint(1, 3)
    for _ in range(50):
        turns = [rng.choice([1, -1]) for _ in range(nb)]
        lens = [_q(rng, 20, 80) for _ in range(nb + 1)]
        # 2D turtle on the centreline; each flange is a straight segment
        hd = [(1.0, 0.0)]
        for s in turns:
            ux, uz = hd[-1]
            hd.append((-uz * s, ux * s))  # left turn for s=+1
        segs, p = [], (0.0, 0.0)
        for i, L in enumerate(lens):
            u = hd[i]
            a = p
            b = (a[0] + u[0] * L, a[1] + u[1] * L)
            segs.append((a, b, u))
            if i < nb:
                s = turns[i]
                n = (-u[1] * s, u[0] * s)  # towards the bend centre
                cc = (b[0] + n[0] * rm, b[1] + n[1] * rm)
                u2 = hd[i + 1]
                # start of the next straight = centre - n2*rm, n2 = next flange's normal towards the centre
                n2 = (-u2[1] * s, u2[0] * s)
                p = (cc[0] - n2[0] * rm, cc[1] - n2[1] * rm)
        # self-intersection check on the flanges' outer rectangles (non-adjacent)
        rects = []
        for a, b, u in segs:
            nx, nz = -u[1], u[0]
            xs = [a[0] + nx * t / 2, a[0] - nx * t / 2, b[0] + nx * t / 2, b[0] - nx * t / 2]
            zs = [a[1] + nz * t / 2, a[1] - nz * t / 2, b[1] + nz * t / 2, b[1] - nz * t / 2]
            rects.append((min(xs), max(xs), min(zs), max(zs)))
        ok = True
        for i in range(len(rects)):
            for j in range(i + 2, len(rects)):
                A, B = rects[i], rects[j]
                if A[0] < B[1] + 3 and B[0] < A[1] + 3 and A[2] < B[3] + 3 and B[2] < A[3] + 3:
                    ok = False
        if ok:
            break
    if not ok:
        raise RuntimeError(
            "gen_sheet: failed to find non-self-intersecting layout in 50 attempts"
        )
    pieces = []
    corners_x, corners_z = [], []
    for a, b, u in segs:
        nx, nz = -u[1], u[0]
        quad = [(a[0] + nx * t / 2, 0, a[1] + nz * t / 2), (b[0] + nx * t / 2, 0, b[1] + nz * t / 2),
                (b[0] - nx * t / 2, 0, b[1] - nz * t / 2), (a[0] - nx * t / 2, 0, a[1] - nz * t / 2)]
        corners_x += [q[0] for q in quad]
        corners_z += [q[2] for q in quad]
        pieces.append(extrude(_face(quad), amount=W, dir=(0, 1, 0)))
    fl = FeatureList()
    cyl = []
    for i in range(nb):
        a, b, u = segs[i]
        s = turns[i]
        n = (-u[1] * s, u[0] * s)
        cc = (b[0] + n[0] * rm, b[1] + n[1] * rm)
        nx, nz = -u[1], u[0]
        end_face = _face([(b[0] + nx * t / 2, 0, b[1] + nz * t / 2), (b[0] - nx * t / 2, 0, b[1] - nz * t / 2),
                          (b[0] - nx * t / 2, W, b[1] - nz * t / 2), (b[0] + nx * t / 2, W, b[1] + nz * t / 2)])
        target = segs[i + 1][0]
        ang = None
        for sign in (1, -1):
            q = _rot_y(b, cc, math.radians(90 * sign))
            if abs(q[0] - target[0]) < 1e-6 and abs(q[1] - target[1]) < 1e-6:
                ang = 90 * sign
        if ang is None:
            raise RuntimeError("bend construction failed")
        pieces.append(revolve(end_face, Axis((cc[0], 0, cc[1]), (0, 1, 0)), ang))
        fl.add("bend", {"angle": 90.0, "inner_radius": ri, "thickness": t, "length": W},
               (0, 1, 0), (cc[0], 0, cc[1]), 0.0, "bend")
        cyl += [(ri, 1), (ri + t, 1)]
    part = pieces[0]
    for pc in pieces[1:]:
        part = part + pc
    removed = 0.0
    hdia = rng.choice([4.5, 5.5, 6.6])
    nh = 0
    for i, (a, b, u) in enumerate(segs):
        L = lens[i]
        if L < hdia + 4 * t + 10:
            continue
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        nx, nz = -u[1], u[0]
        ys = [W / 3, 2 * W / 3] if W >= 3 * hdia + 15 else [W / 2]
        for y in ys:
            tool = Pos(mid[0], y, mid[1]) * Rot(0, math.degrees(math.atan2(nx, nz)), 0) * Cylinder(hdia / 2, t + 1, align=CTR)
            part -= tool
            v = cyl_mm3(hdia, t)
            fl.add("through_hole", {"diameter": hdia, "depth": t}, (nx, 0, nz),
                   (mid[0] + nx * t / 2, y, mid[1] + nz * t / 2), v, f"flange{i + 1}")
            removed += v
            nh += 1
    if nh:
        cyl.append((hdia / 2, nh))
    vol = t * W * (sum(lens) + nb * rm * math.pi / 2) - removed
    spec = dict(
        params={"t": t, "inner_radius": ri, "W": W, "flanges": lens, "turns": turns},
        features=fl,
        bbox=_bbox((min(corners_x), 0, min(corners_z)), (max(corners_x), W, max(corners_z))),
        volume_mm3=vol, bodies=1,
        stock={"kind": "sheet", "size_mm": [round(sum(lens) + nb * rm * math.pi / 2, 3), W, t]},
        is_rotational=False, is_sheet_metal=True, sheet_thickness_mm=t,
        operations=_ops(("laser", "Laser cut flat blank"), ("deburr", "Deburr"),
                        ("brake", f"Form {nb} bend{'s' if nb > 1 else ''}", None,
                         [f["id"] for f in fl.items if f["kind"] == "bend"]),
                        ("inspect", "Final inspection"), ("pack", "Pack")),
        cyl=cyl_checks(cyl), description=f"Sheet bracket {nb} bend t{t:g}",
    )
    return part, spec


# ---------------------------------------------------------------- weldment
def gen_weldment(rng: random.Random):
    t1 = rng.choice([8.0, 10.0, 12.0, 16.0])
    t2 = rng.choice([6.0, 8.0, 10.0, 12.0])
    L = _q(rng, 100, 250)
    W = _q(rng, 60, 160)
    H = _q(rng, 50, 150)
    style = rng.choice(["L", "T"])
    x0 = 0.0 if style == "L" else round((L - t2) / 2, 1)
    base = Box(L, W, t1, align=MIN)
    up = Pos(x0, 0, t1) * Box(t2, W, H, align=MIN)
    fl = FeatureList()
    d = rng.choice([9.0, 11.0, 13.5])
    m = max(15.0, 1.5 * d)
    xs = [L - m] if style == "L" else [m, L - m]
    removed = 0.0
    for x in xs:
        for y in (m, W - m):
            base -= _hole_tool(d, 3 * t1, (x, y, t1 / 2), "Z")
            v = cyl_mm3(d, t1)
            fl.add("through_hole", {"diameter": d, "depth": t1}, (0, 0, 1), (x, y, t1), v, "base")
            removed += v
    bodies = [base, up]
    welds = [{"between": ["base", "upright"], "length_mm": 2 * W}]
    vol = box_mm3(L, W, t1) + box_mm3(t2, W, H) - removed
    tg = rng.choice([6.0, 8.0])
    room = (L - m - d / 2 - 3) - (x0 + t2)
    if rng.random() < 0.6 and room >= 25 and W / 2 - tg / 2 > m + d / 2 + 2:
        a = _q(rng, 25, max(25, room), 5)
        b = _q(rng, 25, max(25, 0.8 * H), 5)
        gx = x0 + t2
        tri = [(gx, W / 2 - tg / 2, t1), (gx + a, W / 2 - tg / 2, t1), (gx, W / 2 - tg / 2, t1 + b)]
        gus = extrude(_face(tri), amount=tg, dir=(0, 1, 0))
        bodies.append(gus)
        vol += 0.5 * a * b * tg
        welds += [{"between": ["gusset", "base"], "length_mm": 2 * a},
                  {"between": ["gusset", "upright"], "length_mm": 2 * b}]
    try:
        shape = Compound(bodies)
    except Exception:  # older build123d
        shape = Compound.make_compound(bodies)
    spec = dict(
        params={"style": style, "L": L, "W": W, "H": H, "t_base": t1, "t_upright": t2, "welds": welds},
        features=fl, bbox=_bbox((0, 0, 0), (L, W, t1 + H)), volume_mm3=vol, bodies=len(bodies),
        stock={"kind": "plate", "size_mm": [L, W, t1]},
        is_rotational=False, is_sheet_metal=False, sheet_thickness_mm=None,
        operations=_ops(("laser", "Laser cut plates"), ("weld", f"Weld {len(welds)} joint(s)"),
                        ("deburr", "Deburr / clean welds"), ("inspect", "Final inspection"), ("pack", "Pack")),
        cyl=cyl_checks([(d / 2, len(xs) * 2)]), description=f"Weldment {style} {len(bodies)} plates",
    )
    return shape, spec


FAMILIES = {
    "plate": ("PLT", gen_plate, MACH_MATERIALS),
    "l_bracket": ("LBK", gen_l_bracket, MACH_MATERIALS),
    "housing": ("HSG", gen_housing, MACH_MATERIALS),
    "shaft": ("SHF", gen_shaft, ["CS1018", "AS4140", "SS304", "AL6061-T6"]),
    "bushing": ("BSH", gen_bushing, ["POM", "AL6061-T6", "CS1018", "SS304"]),
    "sheet_bracket": ("SMB", gen_sheet, SHEET_MATERIALS),
    "weldment": ("WLD", gen_weldment, ["A36", "A36", "AL6061-T6"]),
}
