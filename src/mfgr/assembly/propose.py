"""Deterministic assembly proposer (no AI): contact graph with face normals, sequence search
with orientation flips, shortest-clear insertion path search (with 2-3 waypoint fallback),
geometric locator detection (slots, notches, tabs, holes, pins, jig stops) and configurable
hand/tool access checks.

Everything the proposer guesses is returned as a ``Suggestion`` (status ``suggested``) so a
person reviews and confirms it; release stays blocked until every suggestion is confirmed and
all release gates pass (or are waived by name).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import numpy as np

from mfgr.model import ShopConfig

from . import checks as checks_mod
from . import collide
from . import draft as draft_mod
from . import scene as scene_mod
from . import support as sup
from .model import (AccessResult, AsmItem, AsmOp, AssemblyDraft, Consume, InspectionPoint,
                    Locate, MethodStatement, Suggestion)

#: default hand and tool envelope for access checks (mm), configurable per shop process pack or tolerances
DEFAULT_TOOL_DIA_MM = 22.0
DEFAULT_TOOL_REACH_MM = 120.0
DEFAULT_HAND_MM: tuple[float, float, float] = (70.0, 50.0, 80.0)

#: words/tags identifying mounts & hardpoints that go before what attaches to them
_MOUNT_WORDS = ("mount", "hardpoint", "hard point", "standoff", "captive", "clinch", "nutplate",
                "grommet", "bushing", "insert", "boss", "anchor", "bracket", "rail", "rib",
                "bulkhead", "spar", "frame", "base", "chassis", "deck", "top")
_MOUNT_TAGS = ("mount", "hardpoint", "hard_point", "captive", "grommet", "base")
#: closing parts that trap inner parts if fitted early
_CLOSING_WORDS = ("closing", "lid", "cover", "skin", "fairing", "shell", "cowl", "hatch",
                  "door", "closure", "canopy", "radome", "cap", "access panel")
_CLOSING_TAGS = ("closure", "closing", "skin", "outer", "cover", "lid")
#: finish items installed last
_FINISH_WORDS = ("paint", "primer", "decal", "label", "stencil", "placard", "coating",
                 "protective film", "trim", "finish")
_FINISH_TAGS = ("finish", "paint", "decal", "label")
#: fasteners checked by tool access
_FASTENER_WORDS = ("screw", "bolt", "nut", "fastener", "rivet", "captive", "clinch", "stud")
_FASTENER_TAGS = ("fastener", "hardware", "captive")


@dataclass(frozen=True)
class AccessEnvelope:
    tool_diameter_mm: float = DEFAULT_TOOL_DIA_MM
    tool_reach_mm: float = DEFAULT_TOOL_REACH_MM
    hand_mm: tuple[float, float, float] = DEFAULT_HAND_MM


def access_envelope(d: AssemblyDraft, shop: ShopConfig | None = None) -> AccessEnvelope:
    """Resolve the hand/tool access envelope from shop process-pack policy and draft tolerances."""
    pol = checks_mod.gate_policy(d, shop)
    dia = float(d.tolerances.get("tool_diameter_mm",
                                 pol.tool_diameter_mm if pol and pol.tool_diameter_mm else DEFAULT_TOOL_DIA_MM))
    reach = float(d.tolerances.get("tool_reach_mm",
                                   pol.tool_reach_mm if pol and pol.tool_reach_mm else DEFAULT_TOOL_REACH_MM))
    hand_raw = tuple(pol.hand_envelope_mm) if pol and pol.hand_envelope_mm else DEFAULT_HAND_MM
    if len(hand_raw) != 3 or not all(math.isfinite(float(x)) and float(x) > 0.0 for x in hand_raw):
        raise ValueError(f"hand_envelope_mm must be 3 positive finite dimensions, got {hand_raw!r}")
    hand = (float(hand_raw[0]), float(hand_raw[1]), float(hand_raw[2]))
    if "hand_clearance_mm" in d.tolerances:
        hc = float(d.tolerances["hand_clearance_mm"])
        if not math.isfinite(hc) or hc <= 0.0:
            raise ValueError(f"hand_clearance_mm must be positive and finite, got {hc!r}")
        hand = (hc, hc, hc)
    return AccessEnvelope(tool_diameter_mm=dia, tool_reach_mm=reach, hand_mm=hand)


# ---------------------------------------------------------------- contact graph

def contact_graph(d: AssemblyDraft, orientation: str = "upright") -> dict:
    """Contact graph for an assembly in ``orientation``:
    * ``touches``: body -> bodies within contact tolerance (mesh proximity);
    * ``rests_on``: body -> bodies that support it against gravity (face normals under ``R``);
    * ``normals``: ``"a|b"`` -> outward contact face normals on ``a`` and ``b``."""
    g = sup._graph(d)
    if g is None:
        return {"orientation": orientation, "touches": {}, "rests_on": {}, "normals": {}}
    R = sup.orientation_matrix(orientation)
    tol = d.contacts.tol_mm if d.contacts else sup.TOL_MM
    touches: dict[str, list[str]] = {}
    rests: dict[str, list[str]] = {}
    normals: dict[str, dict] = {}
    keys = sorted(g.boxes)
    for a in keys:
        ts = sorted(g.adj.get(a, {}))
        touches[a] = ts
        rs = [b for b in ts if sup.rests_on_pair(g, a, b, R, tol)]
        rests[a] = rs
    for p in (d.contacts.pairs if d.contacts else []):
        normals[f"{p.a}|{p.b}"] = {"a": [list(v) for v in p.normals_a], "b": [list(v) for v in p.normals_b]}
    return {"orientation": orientation, "touches": touches, "rests_on": rests, "normals": normals}


# ---------------------------------------------------------------- geometric feature extraction

def _piece_features(piece: collide.Body) -> tuple[list[dict], list[dict]]:
    """Detect cylindrical holes (inward normals) and pins/shafts (outward normals) on one
    connected mesh piece, using numpy + scipy only."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    v, f = piece.v, piece.f
    if len(f) < 6:
        return [], []
    a0, b0, c0 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    cross = np.cross(b0 - a0, c0 - a0)
    area = 0.5 * np.linalg.norm(cross, axis=1)
    good = area > 1e-6
    if not good.any():
        return [], []
    fn = cross / np.where(area[:, None] > 1e-6, 2.0 * area[:, None], 1.0)
    fc = (a0 + b0 + c0) / 3.0

    # face-to-face adjacency through shared edges (for splitting cylindrical bands cleanly)
    holes: list[dict] = []
    pins: list[dict] = []
    cand_axes = [np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])]
    for ax in cand_axes:
        perp = good & (np.abs(fn @ ax) < 0.12)
        idx = np.nonzero(perp)[0]
        if len(idx) < 6:
            continue
        # connect perpendicular faces that share at least one vertex
        sub_f = f[idx]
        # vertex -> local face indices
        v2f: dict[int, list[int]] = {}
        for li, tri in enumerate(sub_f.tolist()):
            for vi in tri:
                v2f.setdefault(vi, []).append(li)
        rows, cols = [], []
        for flist in v2f.values():
            if len(flist) > 1:
                first = flist[0]
                for other in flist[1:]:
                    rows.append(first)
                    cols.append(other)
        n_sub = len(idx)
        if rows:
            mat = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(n_sub, n_sub))
            nc, labels = connected_components(mat, directed=False)
        else:
            nc, labels = n_sub, np.arange(n_sub)
        # orthogonal basis (u1, u2) perpendicular to ax
        ref = np.array([0.0, 0.0, 1.0]) if abs(ax[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
        u1 = np.cross(ax, ref)
        u1 = u1 / float(np.linalg.norm(u1))
        u2 = np.cross(ax, u1)
        for cid in range(nc):
            c_local = idx[labels == cid]
            if len(c_local) < 6:
                continue
            cn = fn[c_local]
            # count distinct normal angles around ax (a rectangular box has only 4; cylinders/hexes have >= 6)
            angs = np.arctan2(cn @ u2, cn @ u1)
            bins = np.unique(np.round(angs / (math.pi / 12.0)).astype(int) % 24)
            if len(bins) < 6:
                continue
            # check angular coverage spans > 180 degrees (max gap < pi)
            sa = np.sort(angs)
            gaps = np.diff(np.concatenate([sa, [sa[0] + 2 * math.pi]]))
            if float(gaps.max()) > math.pi + 0.25:
                continue
            cc = fc[c_local]
            verts_used = np.unique(f[c_local])
            v_pts = v[verts_used]
            # center of the cylindrical ring in the plane perpendicular to ax (box midpoint of ring verts)
            p1, p2 = v_pts @ u1, v_pts @ u2
            c1, c2 = 0.5 * (float(p1.min()) + float(p1.max())), 0.5 * (float(p2.min()) + float(p2.max()))
            ca = float((v_pts @ ax).mean())
            length = float(np.ptp(v_pts @ ax))
            center = c1 * u1 + c2 * u2 + ca * ax
            radial = cc - center
            radial = radial - (radial @ ax)[:, None] * ax[None, :]
            rad_len = np.linalg.norm(radial, axis=1)
            r_med = float(np.median(rad_len))
            if r_med < 0.5:
                continue
            # radius consistency: allow hex prisms (~15% variation) and circular cylinders (<5%)
            if float(np.std(rad_len)) / r_med > 0.22:
                continue
            rad_unit = radial / np.where(rad_len[:, None] > 1e-6, rad_len[:, None], 1.0)
            dots = np.einsum("ij,ij->i", cn, rad_unit)
            mean_dot = float(dots.mean())
            rec = {"axis": [round(float(x), 4) for x in ax],
                   "center": [round(float(x), 2) for x in center],
                   "radius_mm": round(r_med, 2),
                   "length_mm": round(length, 2)}
            if mean_dot < -0.45:
                holes.append(rec)
            elif mean_dot > 0.45:
                pins.append(rec)
    return holes, pins


def detect_mesh_features(body: collide.Body) -> dict:
    """Extract cylindrical holes/bores, pins/shafts, and candidate feature axes from a Body."""
    holes, pins = [], []
    for p in (body.pieces or [body]):
        h, pn = _piece_features(p)
        holes.extend(h)
        pins.extend(pn)
    axes: list[np.ndarray] = []
    for item in holes + pins:
        u = np.asarray(item["axis"], float)
        if not any(abs(float(u @ e)) > 0.98 for e in axes):
            axes.append(u)
    return {"holes": holes, "pins": pins, "axes": axes}


def _features_of(key: str, bodies: dict[str, collide.Body], cache: dict[str, dict]) -> dict:
    if key not in cache:
        b = bodies.get(key)
        cache[key] = detect_mesh_features(b) if b is not None else {"holes": [], "pins": [], "axes": []}
    return cache[key]


# ---------------------------------------------------------------- insertion direction search

def _dedup_dirs(vecs: list[np.ndarray], cos_tol: float = 0.988) -> list[np.ndarray]:
    out: list[np.ndarray] = []
    for v in vecs:
        n = float(np.linalg.norm(v))
        if n < 1e-6:
            continue
        u = v / n
        if not any(float(u @ e) >= cos_tol for e in out):
            out.append(u)
    return out


def _box_corners(lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    return np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])], float)


def _ortho_overlap(alo: np.ndarray, ahi: np.ndarray, blo: np.ndarray, bhi: np.ndarray,
                   u: np.ndarray, pad: float) -> bool:
    """True when two AABBs overlap when projected onto the plane perpendicular to unit vector ``u``."""
    ref = np.array([0.0, 0.0, 1.0]) if abs(u[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    e1 = np.cross(u, ref)
    e1 = e1 / float(np.linalg.norm(e1))
    e2 = np.cross(u, e1)
    ca = _box_corners(alo, ahi)
    cb = _box_corners(blo, bhi)
    for e in (e1, e2):
        pa, pb = ca @ e, cb @ e
        if float(pa.max()) + pad < float(pb.min()) or float(pb.max()) + pad < float(pa.min()):
            return False
    return True


def _staging_distance(keys: list[str], bodies: dict[str, collide.Body], obstacles: list[str],
                      u: np.ndarray, shift: np.ndarray | None = None, margin: float = 35.0) -> float:
    """Distance along product-frame escape unit vector ``u`` from ``shift`` (default origin)
    so the moving bodies clear every obstacle in the ray's corridor."""
    s = np.zeros(3) if shift is None else shift
    blo = np.min([bodies[k].lo for k in keys], axis=0) + s
    bhi = np.max([bodies[k].hi for k in keys], axis=0) + s
    pc = _box_corners(blo, bhi) @ u
    pmin, pmax = float(pc.min()), float(pc.max())
    need = max(collide.MIN_LIFT_MM, collide.LIFT * (pmax - pmin))
    for o in obstacles:
        ob = bodies.get(o)
        if ob is None:
            continue
        if not _ortho_overlap(blo, bhi, ob.lo, ob.hi, u, pad=5.0):
            continue
        oc = _box_corners(ob.lo, ob.hi) @ u
        omax = float(oc.max())
        if omax > pmin - 1.0:
            need = max(need, (omax - pmin) + margin)
    return round(float(need), 1)


def _segment_clear(keys: list[str], bodies: dict[str, collide.Body], obstacles: list[str],
                   start_prod: np.ndarray, end_prod: np.ndarray, d: AssemblyDraft,
                   tol: float, step: float, clear: float, include_end: bool = False) -> tuple[bool, str | None]:
    """Sweep moving ``keys`` along product-frame segment ``start_prod -> end_prod``.
    Pre-filters obstacles against the swept AABB and checks stations nearest the target first
    (where collisions almost always occur) for instant early rejection."""
    delta = end_prod - start_prod
    L = float(np.linalg.norm(delta))
    if L < 1e-6:
        return True, None
    # pre-filter obstacles whose AABB overlaps the swept volume of keys
    valid_obs = [o for o in obstacles if o in bodies and o not in keys]
    if not valid_obs:
        return True, None
    klo = np.min([bodies[k].lo for k in keys], axis=0)
    khi = np.max([bodies[k].hi for k in keys], axis=0)
    s_lo = klo + np.minimum(start_prod, end_prod) - (tol + clear)
    s_hi = khi + np.maximum(start_prod, end_prod) + (tol + clear)
    near_obs = [o for o in valid_obs
                if not (np.any(bodies[o].hi < s_lo) or np.any(bodies[o].lo > s_hi))]
    if not near_obs:
        return True, None
    # fast check at staging/start point first
    for k in keys:
        for o in near_obs:
            if collide._allowed(d, k, o):
                continue
            dep, _ = collide.overlap(bodies[k], bodies[o], tol + clear, shift=start_prod)
            if dep > 0:
                return False, o
    n = max(1, int(math.ceil(L / step)))
    # check nearest to end_prod first (blockers are usually close to the mating seat), coarse stride then fine
    ks_all = list(range(n, 0, -1)) if include_end else list(range(n - 1, 0, -1))
    stride = max(1, n // 8)
    ordered = ks_all[::stride] + [i for idx, i in enumerate(ks_all) if idx % stride != 0]
    if not ordered:
        mid_off = start_prod + 0.5 * delta
        for k in keys:
            for o in near_obs:
                if collide._allowed(d, k, o):
                    continue
                dep, _ = collide.overlap(bodies[k], bodies[o], tol + clear, shift=mid_off)
                if dep > 0:
                    return False, o
    for i in ordered:
        off = start_prod + (i / n) * delta
        for k in keys:
            for o in near_obs:
                if collide._allowed(d, k, o):
                    continue
                dep, _ = collide.overlap(bodies[k], bodies[o], tol + clear, shift=off)
                if dep > 0:
                    return False, o
    return True, None


def _dir_label(u_world: np.ndarray) -> str:
    """Human-readable label for a world-frame escape direction (where the part comes FROM)."""
    ax = int(np.argmax(np.abs(u_world)))
    if abs(u_world[ax]) > 0.85:
        return {(2, 1): "from above (-Z)", (2, -1): "from below (+Z)",
                (0, 1): "from +X", (0, -1): "from -X",
                (1, 1): "from +Y", (1, -1): "from -Y"}[(ax, 1 if u_world[ax] > 0 else -1)]
    return f"along [{u_world[0]:+.2f}, {u_world[1]:+.2f}, {u_world[2]:+.2f}]"


def _path_length_mm(pts: list[list[float]]) -> float:
    return sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def find_insertion_path(keys: list[str], bodies: dict[str, collide.Body], obstacles: list[str],
                        R: np.ndarray, d: AssemblyDraft, contacts=None, *,
                        tol: float | None = None, step: float | None = None, clear: float | None = None,
                        features_cache: dict[str, dict] | None = None,
                        allow_waypoints: bool = True) -> dict:
    """Search for the shortest clear insertion path for ``keys`` against ``obstacles``.
    Tries:
    1. Straight paths along: straight down (world +Z), mating-face normals, nearest slot/hole/bore axes,
       main world axes (±X, ±Y, -Z) and elevated diagonals; keeps the shortest clear path.
    2. 2-waypoint fallback ([stage, mid, [0,0,0]]) and 3-waypoint fallback ([stage, mid2, mid1, [0,0,0]])
       when no straight path is clear.
    Returns world-frame waypoints ending at [0, 0, 0]."""
    tol = collide.INTERFERENCE_MM if tol is None else tol
    step = collide.PATH_STEP_MM if step is None else step
    clear = 0.0 if clear is None else clear
    fcache = features_cache if features_cache is not None else {}
    obs = [o for o in obstacles if o in bodies and o not in keys]
    if not keys or not all(k in bodies for k in keys):
        missing = [k for k in keys if k not in bodies] or ["(none)"]
        return {
            "clear": False,
            "path": [[0.0, 0.0, 80.0], [0.0, 0.0, 0.0]],
            "kind": "unverified",
            "length_mm": 80.0,
            "reason": f"no mesh for {', '.join(missing)}; unverified insertion path",
            "blocked_by": "missing_mesh",
            "unverified": True,
        }
    if not obs:
        blo = np.min([bodies[k].lo for k in keys], axis=0)
        bhi = np.max([bodies[k].hi for k in keys], axis=0)
        p = collide.default_path(blo, bhi, R)
        return {"clear": True, "path": p, "kind": "straight", "length_mm": round(_path_length_mm(p), 1),
                "reason": "no obstacles; lowered straight down", "blocked_by": None}

    seg_cache: dict[tuple[tuple[float, ...], tuple[float, ...], float, bool], tuple[bool, str | None]] = {}

    def _cached_seg(s_vec: np.ndarray, e_vec: np.ndarray, s_step: float, *, include_end: bool = False) -> tuple[bool, str | None]:
        ck = (
            tuple(round(float(x), 4) for x in s_vec),
            tuple(round(float(x), 4) for x in e_vec),
            round(float(s_step), 4),
            include_end,
        )
        got = seg_cache.get(ck)
        if got is None:
            got = _segment_clear(keys, bodies, obs, s_vec, e_vec, d, tol, s_step, clear, include_end=include_end)
            seg_cache[ck] = got
        return got

    # 1. Gather candidate escape directions (product frame: final -> staging)
    cands: list[tuple[np.ndarray, str]] = []
    # world +Z (lowered straight down)
    cands.append((R.T @ np.array([0.0, 0.0, 1.0]), "straight down"))
    # mating-face normals from contacts (obstacle outward normal points away from obstacle toward part)
    touching_obs: set[str] = set()
    if contacts is not None:
        key_set = set(keys)
        obs_set = set(obs)
        for pair in contacts.pairs:
            if pair.a in key_set and pair.b in obs_set:
                touching_obs.add(pair.b)
                for n in pair.normals_b:
                    cands.append((np.asarray(n, float), "mating-face normal"))
            elif pair.b in key_set and pair.a in obs_set:
                touching_obs.add(pair.a)
                for n in pair.normals_a:
                    cands.append((np.asarray(n, float), "mating-face normal"))
    # slot / hole / pin axes from the moving part and from touching obstacles
    for k in list(keys) + sorted(touching_obs):
        ft = _features_of(k, bodies, fcache)
        for ax in ft["axes"]:
            cands.append((ax, "hole/bore axis"))
            cands.append((-ax, "hole/bore axis"))
    # main world axes (±X, ±Y, -Z)
    for wv, lbl in (([1.0, 0.0, 0.0], "main axis"), ([-1.0, 0.0, 0.0], "main axis"),
                    ([0.0, 1.0, 0.0], "main axis"), ([0.0, -1.0, 0.0], "main axis"),
                    ([0.0, 0.0, -1.0], "main axis"),
                    ([0.707, 0.0, 0.707], "diagonal"), ([-0.707, 0.0, 0.707], "diagonal"),
                    ([0.0, 0.707, 0.707], "diagonal"), ([0.0, -0.707, 0.707], "diagonal")):
        cands.append((R.T @ np.asarray(wv, float), lbl))

    # Deduplicate keeping first source label
    unique: list[tuple[np.ndarray, str]] = []
    for vec, src in cands:
        n = float(np.linalg.norm(vec))
        if n < 1e-6:
            continue
        u = vec / n
        if not any(float(u @ e) >= 0.988 for e, _ in unique):
            unique.append((u, src))

    # Evaluate shortest candidate straight paths first and branch-and-bound once a clear path is found
    ranked = []
    for u, src in unique:
        dist = _staging_distance(keys, bodies, obs, u)
        uw = R @ u
        from_below = 1 if uw[2] < -0.25 else 0
        eff_len = dist - (15.0 if uw[2] > 0.95 else 0.0)
        ranked.append(((from_below, eff_len, dist), dist, u, src))
    ranked.sort(key=lambda x: x[0])

    best_straight = None  # (score_tuple, dist, u, src)
    first_blocker: str | None = None
    for score, dist, u, src in ranked:
        ok, blk = _cached_seg(dist * u, np.zeros(3), step)
        if not ok:
            first_blocker = first_blocker or blk
            continue
        best_straight = (score, dist, u, src)
        break  # ranked ascending by score -> first clear candidate wins

    if best_straight is not None:
        _, dist, u, src = best_straight
        uw = R @ (dist * u)
        pts = [[round(float(x), 1) for x in uw], [0.0, 0.0, 0.0]]
        plen = round(_path_length_mm(pts), 1)
        return {"clear": True, "path": pts, "kind": "straight", "length_mm": plen,
                "reason": f"clear straight path ({src}, {_dir_label(R @ u)}, {plen:g} mm)",
                "blocked_by": None}

    if not allow_waypoints:
        blo = np.min([bodies[k].lo for k in keys], axis=0)
        bhi = np.max([bodies[k].hi for k in keys], axis=0)
        fallback = collide.default_path(blo, bhi, R)
        return {"clear": False, "path": fallback, "kind": "blocked", "length_mm": round(_path_length_mm(fallback), 1),
                "reason": "no clear straight path found", "blocked_by": first_blocker}

    # 2. Fallback: 2-waypoint path search [stage, mid, [0, 0, 0]] (screen coarsely, verify at full step)
    wstep = max(step * 3.0, 15.0)
    main_w = [R.T @ np.asarray(v, float) for v in ([0, 0, 1], [1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, -1])]
    local_dirs = _dedup_dirs([u for u, _ in unique[:4]] + main_w)[:8]
    all_lo = np.min([bodies[k].lo for k in obs + keys], axis=0)
    all_hi = np.max([bodies[k].hi for k in obs + keys], axis=0)
    span = float(np.max(all_hi - all_lo)) or 200.0
    local_steps = [s for s in (25.0, 65.0, 130.0) if s <= max(120.0, 0.8 * span)]
    clear_mids: list[tuple[float, np.ndarray, np.ndarray]] = []  # (s1, mid1, d1)
    for d1 in local_dirs:
        for s1 in local_steps:
            mid1 = s1 * d1
            ok, _ = _cached_seg(mid1, np.zeros(3), wstep)
            if ok:
                clear_mids.append((s1, mid1, d1))
            else:
                break  # farther along the same ray hits the same obstacle

    best_2wp = None  # (score, total_len, stage, mid1)
    escape_dirs = _dedup_dirs(main_w + [u for u, _ in unique[:3]])[:6]
    for s1, mid1, d1 in clear_mids:
        for d2 in escape_dirs:
            if abs(float(d1 @ d2)) > 0.92:
                continue
            d_esc = _staging_distance(keys, bodies, obs, d2, shift=mid1)
            stage = mid1 + d_esc * d2
            ok, _ = _cached_seg(stage, mid1, wstep, include_end=False)
            if ok:
                total = s1 + d_esc
                uw = R @ d2
                score = (1 if uw[2] < -0.25 else 0, total)
                if best_2wp is None or score < best_2wp[0]:
                    # verify winner at exact path step
                    ok1, _ = _cached_seg(mid1, np.zeros(3), step)
                    ok2, _ = _cached_seg(stage, mid1, step) if ok1 else (False, None)
                    if ok1 and ok2:
                        best_2wp = (score, total, stage, mid1)

    if best_2wp is not None:
        _, total, stage, mid1 = best_2wp
        pts = [[round(float(x), 1) for x in (R @ stage)],
               [round(float(x), 1) for x in (R @ mid1)],
               [0.0, 0.0, 0.0]]
        plen = round(_path_length_mm(pts), 1)
        return {"clear": True, "path": pts, "kind": "2_waypoint", "length_mm": plen,
                "reason": f"clear 2-waypoint path ({plen:.0f} mm)", "blocked_by": None}

    # 3. Fallback: 3-waypoint path search [stage, mid2, mid1, [0, 0, 0]]
    best_3wp = None
    seeds_by_dir: dict[int, tuple[float, np.ndarray, np.ndarray]] = {}
    for item in clear_mids:
        for k_dir, dd in enumerate(local_dirs):
            if float(item[2] @ dd) > 0.99:
                cur = seeds_by_dir.get(k_dir)
                if cur is None or item[0] > cur[0]:
                    seeds_by_dir[k_dir] = item
                break
    for s1, mid1, d1 in list(seeds_by_dir.values())[:5]:
        for d2 in escape_dirs[:5]:
            if abs(float(d1 @ d2)) > 0.92:
                continue
            for s2 in local_steps[:2]:
                mid2 = mid1 + s2 * d2
                ok2, _ = _cached_seg(mid2, mid1, wstep)
                if not ok2:
                    break
                for d3 in escape_dirs[:5]:
                    if abs(float(d2 @ d3)) > 0.92:
                        continue
                    d_esc = _staging_distance(keys, bodies, obs, d3, shift=mid2)
                    stage = mid2 + d_esc * d3
                    ok3, _ = _cached_seg(stage, mid2, wstep)
                    if ok3:
                        total = s1 + s2 + d_esc
                        uw = R @ d3
                        score = (1 if uw[2] < -0.25 else 0, total)
                        if best_3wp is None or score < best_3wp[0]:
                            v1, _ = _cached_seg(mid1, np.zeros(3), step)
                            v2, _ = _cached_seg(mid2, mid1, step) if v1 else (False, None)
                            v3, _ = _cached_seg(stage, mid2, step) if v2 else (False, None)
                            if v1 and v2 and v3:
                                best_3wp = (score, total, stage, mid2, mid1)

    if best_3wp is not None:
        _, total, stage, mid2, mid1 = best_3wp
        pts = [[round(float(x), 1) for x in (R @ stage)],
               [round(float(x), 1) for x in (R @ mid2)],
               [round(float(x), 1) for x in (R @ mid1)],
               [0.0, 0.0, 0.0]]
        plen = round(_path_length_mm(pts), 1)
        return {"clear": True, "path": pts, "kind": "3_waypoint", "length_mm": plen,
                "reason": f"clear 3-waypoint path ({plen:.0f} mm)", "blocked_by": None}

    # Blocked from every searched path
    blo = np.min([bodies[k].lo for k in keys], axis=0)
    bhi = np.max([bodies[k].hi for k in keys], axis=0)
    fallback = collide.default_path(blo, bhi, R)
    return {"clear": False, "path": fallback, "kind": "blocked", "length_mm": round(_path_length_mm(fallback), 1),
            "reason": "no clear straight or 2-3 waypoint path found", "blocked_by": first_blocker}


# ---------------------------------------------------------------- geometric locator detection

def _coaxial(a: dict, b: dict) -> bool:
    ua, ub = np.asarray(a["axis"], float), np.asarray(b["axis"], float)
    if abs(float(ua @ ub)) < 0.95:
        return False
    ca, cb = np.asarray(a["center"], float), np.asarray(b["center"], float)
    diff = ca - cb
    perp = diff - float(diff @ ua) * ua
    r_min = min(float(a["radius_mm"]), float(b["radius_mm"]))
    tol = min(2.0, max(0.5, 0.2 * r_min))
    return float(np.linalg.norm(perp)) <= tol


def _opposing_pair(normals: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray] | None:
    for i, a in enumerate(normals):
        for b in normals[i + 1:]:
            if float(a @ b) <= -0.92:
                return a, b
    return None


def _perpendicular_normals(normals: list[np.ndarray], axis: np.ndarray) -> list[np.ndarray]:
    return [n for n in normals if abs(float(n @ axis)) < 0.2]


def _by_ref(key: str) -> str:
    return key if key.startswith("fx:") else key.split("/")[-1]


def _obs_label(d: AssemblyDraft, key: str) -> str:
    return sup._label(d.mbom, _by_ref(key))


def detect_locators(line_id: str, keys: list[str], bodies: dict[str, collide.Body],
                    obstacles: list[str], d: AssemblyDraft, contacts=None, *,
                    features_cache: dict[str, dict] | None = None) -> dict | None:
    """Detect geometric locating features pairing ``keys`` with installed ``obstacles`` (parts or
    active fixtures): matched holes, pins/bores, slots, notches, tabs, jig stops, or multi-face
    mating corners. Returns None when only a single flat face touches (under-constrained)."""
    if contacts is None or not keys:
        return None
    fcache = features_cache if features_cache is not None else {}
    key_set = set(keys)
    obs_set = set(o for o in obstacles if o in bodies and o not in key_set)
    # collect touching obstacle pairs with patch and normals
    touch_info: dict[str, dict] = {}
    for pair in contacts.pairs:
        if pair.a in key_set and pair.b in obs_set:
            ok = pair.b
            na = [np.asarray(v, float) for v in pair.normals_a]
            nb = [np.asarray(v, float) for v in pair.normals_b]
        elif pair.b in key_set and pair.a in obs_set:
            ok = pair.a
            na = [np.asarray(v, float) for v in pair.normals_b]
            nb = [np.asarray(v, float) for v in pair.normals_a]
        else:
            continue
        p_mid = (np.asarray(pair.patch[0], float) + np.asarray(pair.patch[1], float)) / 2.0
        rec = touch_info.setdefault(ok, {"na": [], "nb": [], "pts": []})
        rec["na"].extend(na)
        rec["nb"].extend(nb)
        rec["pts"].append(p_mid)

    # Also check nearby obstacles for coaxial holes/pins (e.g. a fastener passing through a bore with radial clearance)
    alo = np.min([bodies[k].lo for k in keys], axis=0)
    ahi = np.max([bodies[k].hi for k in keys], axis=0)
    near_obs = set(touch_info)
    for o in obs_set:
        ob = bodies[o]
        if not (np.any(alo > ob.hi + 6.0) or np.any(ob.lo > ahi + 6.0)):
            near_obs.add(o)

    part_holes: list[dict] = []
    part_pins: list[dict] = []
    for k in keys:
        ft = _features_of(k, bodies, fcache)
        part_holes.extend(ft["holes"])
        part_pins.extend(ft["pins"])

    # 1. Coaxial hole / pin pairings (strongest cylindrical locators)
    matched_holes_by: list[str] = []
    matched_hole_pts: list[list[float]] = []
    pin_into_hole_by: list[str] = []
    pin_into_hole_pts: list[list[float]] = []
    hole_over_pin_by: list[str] = []
    hole_over_pin_pts: list[list[float]] = []
    for o in sorted(near_obs):
        ft_o = _features_of(o, bodies, fcache)
        # hole on part <-> hole on obstacle (matched fastener / dowel holes)
        for ha in part_holes:
            for hb in ft_o["holes"]:
                r_tol = max(1.5, 0.25 * max(float(ha["radius_mm"]), float(hb["radius_mm"])))
                if _coaxial(ha, hb) and abs(float(ha["radius_mm"]) - float(hb["radius_mm"])) <= r_tol:
                    matched_holes_by.append(o)
                    matched_hole_pts.append(ha["center"])
                    break
        # pin/shaft on part -> hole/bore on obstacle (axle in wheel bore, screw in nut, cable in grommet)
        for pa in part_pins:
            for hb in ft_o["holes"]:
                if _coaxial(pa, hb) and pa["radius_mm"] <= hb["radius_mm"] + 2.5:
                    pin_into_hole_by.append(o)
                    pin_into_hole_pts.append(hb["center"])
                    break
        # hole/bore on part -> pin/shaft on obstacle (wheel/nut onto axle, PCB over standoff)
        for ha in part_holes:
            for pb in ft_o["pins"]:
                if _coaxial(ha, pb) and pb["radius_mm"] <= ha["radius_mm"] + 2.5:
                    hole_over_pin_by.append(o)
                    hole_over_pin_pts.append(pb["center"])
                    break

    if pin_into_hole_by:
        by_refs = list(dict.fromkeys(_by_ref(o) for o in pin_into_hole_by))
        labels = ", ".join(dict.fromkeys(_obs_label(d, o) for o in pin_into_hole_by))
        n_h = len(pin_into_hole_pts)
        return {
            "locate": Locate(
                method="hole",
                features=f"{n_h} bore{'s' if n_h > 1 else ''} in {labels}",
                by=by_refs,
                at_mm=pin_into_hole_pts[:8],
                text="insert coaxially through the bore(s) until seated",
            ),
            "confidence": "high",
            "reason": f"detected coaxial pin/shaft pairing with {n_h} bore(s) on {labels}",
        }

    if hole_over_pin_by:
        by_refs = list(dict.fromkeys(_by_ref(o) for o in hole_over_pin_by))
        labels = ", ".join(dict.fromkeys(_obs_label(d, o) for o in hole_over_pin_by))
        n_p = len(hole_over_pin_pts)
        return {
            "locate": Locate(
                method="pin",
                features=f"{n_p} pin/shaft feature{'s' if n_p > 1 else ''} on {labels}",
                by=by_refs,
                at_mm=hole_over_pin_pts[:8],
                text="fit over the pin/shaft until seated",
            ),
            "confidence": "high",
            "reason": f"detected bore-over-pin pairing on {labels}",
        }

    if matched_holes_by:
        by_refs = list(dict.fromkeys(_by_ref(o) for o in matched_holes_by))
        labels = ", ".join(dict.fromkeys(_obs_label(d, o) for o in matched_holes_by))
        n_m = len(matched_hole_pts)
        return {
            "locate": Locate(
                method="hole",
                features=f"{n_m} matched hole{'s' if n_m > 1 else ''} on {labels}",
                by=by_refs,
                at_mm=matched_hole_pts[:8],
                text="align the matched holes and seat flush",
            ),
            "confidence": "high",
            "reason": f"detected {n_m} coaxial hole pair(s) with {labels}",
        }

    # bump contacts_key check not needed here; check inward cavity walls for slots/notches
    # 2. Slots, notches and tabs (opposing parallel walls bracketing the part or part straddling obstacle)
    notch_obs: list[str] = []
    slot_obs: list[str] = []
    jig_stop_obs: list[str] = []
    feat_pts: list[list[float]] = []
    for o, info in sorted(touch_info.items()):
        nb = _dedup_dirs(info["nb"], cos_tol=0.95)
        na = _dedup_dirs(info["na"], cos_tol=0.95)
        opp_b = _opposing_pair(nb)
        opp_a = _opposing_pair(na)
        pts = [[round(float(x), 1) for x in p] for p in info["pts"]]
        if opp_b is not None:
            perp_b = _perpendicular_normals(nb, opp_b[0])
            has_both_flr_ceil = _opposing_pair(perp_b) is not None
            if o.startswith("fx:"):
                jig_stop_obs.append(o)
                feat_pts.extend(pts)
            elif has_both_flr_ceil:
                slot_obs.append(o)
                feat_pts.extend(pts)
            elif len(perp_b) >= 1:
                notch_obs.append(o)
                feat_pts.extend(pts)
            else:
                slot_obs.append(o)
                feat_pts.extend(pts)
        elif opp_a is not None and len(nb) >= 2:
            # part straddles obstacle only if obstacle also presents opposing/multiple mating faces
            if o.startswith("fx:"):
                jig_stop_obs.append(o)
            else:
                slot_obs.append(o)
            feat_pts.extend(pts)
        elif o.startswith("fx:") and len(nb) >= 2:
            # fixture touches part on >= 2 distinct non-parallel faces -> seat + stop
            if any(abs(float(nb[0] @ other)) < 0.7 for other in nb[1:]):
                jig_stop_obs.append(o)
                feat_pts.extend(pts)

    if notch_obs:
        by_refs = list(dict.fromkeys(_by_ref(o) for o in notch_obs))
        labels = ", ".join(dict.fromkeys(_obs_label(d, o) for o in notch_obs))
        n_n = len(notch_obs)
        return {
            "locate": Locate(
                method="notch",
                features=f"{n_n} notch{'es' if n_n > 1 else ''} in {labels}",
                by=by_refs,
                at_mm=feat_pts[:8],
                text="seat fully onto the notch floor(s)",
            ),
            "confidence": "high",
            "reason": f"detected 3-sided notch geometry (opposing walls + floor) on {labels}",
        }

    if slot_obs:
        by_refs = list(dict.fromkeys(_by_ref(o) for o in slot_obs))
        labels = ", ".join(dict.fromkeys(_obs_label(d, o) for o in slot_obs))
        n_s = len(slot_obs)
        return {
            "locate": Locate(
                method="slot",
                features=f"{n_s} slot{'s' if n_s > 1 else ''} in {labels}",
                by=by_refs,
                at_mm=feat_pts[:8],
                text="slide into the slot(s) until fully engaged",
            ),
            "confidence": "high",
            "reason": f"detected opposing slot/tab walls on {labels}",
        }

    if jig_stop_obs:
        by_refs = list(dict.fromkeys(_by_ref(o) for o in jig_stop_obs))
        labels = ", ".join(dict.fromkeys(_obs_label(d, o) for o in jig_stop_obs))
        return {
            "locate": Locate(
                method="jig_stop",
                features=f"seat and stop on {labels}",
                by=by_refs,
                at_mm=feat_pts[:8],
                text="seat firmly against the fixture stops",
            ),
            "confidence": "high",
            "reason": f"detected multi-face fixture seat/stop contact on {labels}",
        }

    # 3. Multi-face corner mate across installed parts (>= 2 non-parallel face directions)
    all_nb: list[np.ndarray] = []
    part_obs: list[str] = []
    all_pts: list[list[float]] = []
    for o, info in sorted(touch_info.items()):
        if o.startswith("fx:"):
            continue
        part_obs.append(o)
        all_nb.extend(info["nb"])
        all_pts.extend([[round(float(x), 1) for x in p] for p in info["pts"]])
    uniq_nb = _dedup_dirs(all_nb, cos_tol=0.92)
    # require >= 2 non-parallel (not just opposite) directions to constrain >= 2 axes
    has_corner = any(abs(float(a @ b)) < 0.7 for i, a in enumerate(uniq_nb) for b in uniq_nb[i + 1:])
    if has_corner and part_obs:
        by_refs = list(dict.fromkeys(_by_ref(o) for o in part_obs))
        labels = ", ".join(dict.fromkeys(_obs_label(d, o) for o in part_obs))
        return {
            "locate": Locate(
                method="mate",
                features=f"mating corner against {labels}",
                by=by_refs,
                at_mm=all_pts[:8],
                text="register flush against the mating faces",
            ),
            "confidence": "medium",
            "reason": f"detected multi-axis mating contact ({len(uniq_nb)} face directions) against {labels}",
        }

    # Single flat face only (or no contact) -> under-constrained: do NOT fabricate a locator
    return None


# ---------------------------------------------------------------- access check

def _canonical_basis(u: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Orthonormal (e1, e2) perpendicular to unit vector ``u`` such that reflections across
    X=0, Y=0 or Z=0 map the 8-direction octagon and symmetric hand grid 1-to-1."""
    if abs(float(u[2])) > 0.999:
        return np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0])
    if abs(float(u[1])) > 0.999:
        return np.array([1.0, 0.0, 0.0]), np.array([0.0, 0.0, 1.0])
    if abs(float(u[0])) > 0.999:
        return np.array([0.0, 1.0, 0.0]), np.array([0.0, 0.0, 1.0])
    ref = np.array([0.0, 0.0, 1.0])
    e1 = np.cross(u, ref)
    e1 = e1 / float(np.linalg.norm(e1))
    e2 = np.cross(u, e1)
    return e1, e2


def _nearest_ray_bundle_hit(
    origins: np.ndarray,
    u: np.ndarray,
    t_min: np.ndarray,
    t_max: np.ndarray,
    ob: collide.Body,
) -> float | None:
    """Exact double-sided Möller-Trumbore ray-triangle hit test for a bundle of parallel rays
    along unit vector ``u``. Returns the smallest hit distance ``t`` within ``[t_min, t_max]``,
    or None if every ray is clear (never tunnels through thin closed tube walls)."""
    if len(ob.f) == 0 or len(origins) == 0:
        return None
    # Ray-AABB broadphase per ray
    inv_u = np.where(np.abs(u) > 1e-12, 1.0 / np.where(np.abs(u) > 1e-12, u, 1.0), np.inf)
    lo = ob.lo - 1e-5
    hi = ob.hi + 1e-5
    active_idx: list[int] = []
    for ri in range(len(origins)):
        o = origins[ri]
        t0, t1 = float(t_min[ri]), float(t_max[ri])
        miss = False
        for ax in range(3):
            if abs(float(u[ax])) <= 1e-12:
                if o[ax] < lo[ax] or o[ax] > hi[ax]:
                    miss = True
                    break
            else:
                a0 = (lo[ax] - o[ax]) * inv_u[ax]
                a1 = (hi[ax] - o[ax]) * inv_u[ax]
                if a0 > a1:
                    a0, a1 = a1, a0
                t0 = max(t0, a0)
                t1 = min(t1, a1)
                if t1 < t0:
                    miss = True
                    break
        if not miss:
            active_idx.append(ri)
    if not active_idx:
        return None

    act_o = origins[active_idx]
    act_tmin = t_min[active_idx]
    act_tmax = t_max[active_idx]
    # Narrow triangles to those overlapping the obstacle-clamped ray bundle box
    # Project obstacle AABB onto u to get tight finite upper bound for swept box
    ob_corners = _box_corners(ob.lo, ob.hi)
    ob_proj_max = float((ob_corners @ u).max())
    eff_end = np.minimum(act_tmax, np.maximum(act_tmin, ob_proj_max - (act_o @ u) + 1.0))
    p_start = act_o + act_tmin[:, None] * u[None, :]
    p_end = act_o + eff_end[:, None] * u[None, :]
    r_lo = np.minimum(p_start.min(axis=0), p_end.min(axis=0)) - 1e-4
    r_hi = np.maximum(p_start.max(axis=0), p_end.max(axis=0)) + 1e-4

    v0 = ob.v[ob.f[:, 0]]
    v1 = ob.v[ob.f[:, 1]]
    v2 = ob.v[ob.f[:, 2]]
    tri_lo = np.minimum(np.minimum(v0, v1), v2)
    tri_hi = np.maximum(np.maximum(v0, v1), v2)
    t_mask = np.all((tri_hi >= r_lo[None, :]) & (tri_lo <= r_hi[None, :]), axis=1)
    if not t_mask.any():
        return None
    v0, v1, v2 = v0[t_mask], v1[t_mask], v2[t_mask]
    e1 = v1 - v0
    e2 = v2 - v0
    h = np.cross(u[None, :], e2)
    a = np.einsum("ij,ij->i", e1, h)
    valid = np.abs(a) > 1e-12
    if not valid.any():
        return None
    v0, e1, e2, h = v0[valid], e1[valid], e2[valid], h[valid]
    f_inv = 1.0 / a[valid]

    best_t: float | None = None
    for ri in range(len(act_o)):
        s = act_o[ri] - v0
        ub = f_inv * np.einsum("ij,ij->i", s, h)
        m1 = (ub >= -1e-6) & (ub <= 1.0 + 1e-6)
        if not m1.any():
            continue
        q = np.cross(s[m1], e1[m1])
        vb = f_inv[m1] * (q @ u)
        m2 = (vb >= -1e-6) & (ub[m1] + vb <= 1.0 + 1e-6)
        if not m2.any():
            continue
        th = f_inv[m1][m2] * np.einsum("ij,ij->i", e2[m1][m2], q[m2])
        ok_t = th[(th >= act_tmin[ri]) & (th <= act_tmax[ri])]
        if len(ok_t):
            mt = float(ok_t.min())
            if best_t is None or mt < best_t:
                best_t = mt
    return best_t


def _verts_in_tool_cylinder(
    ctr: np.ndarray,
    u: np.ndarray,
    t_start: float,
    t_end: float,
    radius: float,
    ob: collide.Body,
) -> float | None:
    """Deterministic check for any obstacle vertex inside the tool approach cylinder
    (catches thin pins/webs that sit strictly between cylinder rays without RNG noise)."""
    if len(ob.v) == 0:
        return None
    rel = ob.v - ctr[None, :]
    ax = rel @ u
    in_ax = (ax >= t_start) & (ax <= t_end)
    if not in_ax.any():
        return None
    perp = rel[in_ax] - ax[in_ax, None] * u[None, :]
    r2 = np.einsum("ij,ij->i", perp, perp)
    hit = r2 < (radius * radius)
    if not hit.any():
        return None
    return float(ax[in_ax][hit].min())


def _access_dir_blocker(
    ctr: np.ndarray,
    ext: np.ndarray,
    tb_lo: np.ndarray,
    tb_hi: np.ndarray,
    kind: str,
    u: np.ndarray,
    env: AccessEnvelope,
    other_obs: list[str],
    bodies: dict[str, collide.Body],
) -> tuple[str | None, float]:
    """Test full tool approach cylinder + centerline exit ray + mirror-symmetric hand envelope
    along unit direction ``u`` out to infinity. Returns ``(nearest_blocker_key, hit_dist)`` or
    ``(None, inf)`` when completely clear."""
    e1, e2 = _canonical_basis(u)
    half_along = 0.5 * float(np.abs(u) @ ext)
    stand_off_mated = half_along + 3.0
    stand_off_clear = half_along + 0.5
    r_tool = max(1.0, env.tool_diameter_mm / 2.0)

    # 1. Centerline + 8-ray symmetric octagon + 4 mid-radius rays across the full tool approach
    #    cylinder out to infinity (never tunnels through thin closed tube walls).
    #    Obstacles physically mated/threaded to a fastener (e.g. axle shaft or clamped flange)
    #    use thread-protrusion stand-off (half_along + 3 mm); non-mated obstacles (lids, tube
    #    walls, adjacent shells) are checked from half_along + 0.5 mm.
    tool_origins = [ctr]
    for ang_i in range(8):
        ang = ang_i * (math.pi / 4.0)
        off = (0.85 * r_tool) * (math.cos(ang) * e1 + math.sin(ang) * e2)
        tool_origins.append(ctr + off)
    for ang_i in range(4):
        ang = ang_i * (math.pi / 2.0)
        off = (0.45 * r_tool) * (math.cos(ang) * e1 + math.sin(ang) * e2)
        tool_origins.append(ctr + off)
    tool_orig_arr = np.asarray(tool_origins, dtype=float)
    tool_tmin_mated = np.full(len(tool_origins), stand_off_mated, dtype=float)
    tool_tmin_clear = np.full(len(tool_origins), stand_off_clear, dtype=float)
    tool_tmax_arr = np.full(len(tool_origins), math.inf, dtype=float)

    best_blk: str | None = None
    best_dist = math.inf
    for o in other_obs:
        ob = bodies[o]
        is_mated = (
            kind == "fastener"
            and bool(np.all(ob.hi >= tb_lo - 0.5) and np.all(ob.lo <= tb_hi + 0.5))
        )
        t_start = stand_off_mated if is_mated else stand_off_clear
        tmins = tool_tmin_mated if is_mated else tool_tmin_clear
        ht = _nearest_ray_bundle_hit(tool_orig_arr, u, tmins, tool_tmax_arr, ob)
        vt = _verts_in_tool_cylinder(ctr, u, t_start, t_start + env.tool_reach_mm, 0.85 * r_tool, ob)
        d_hit = min(ht if ht is not None else math.inf, vt if vt is not None else math.inf)
        if d_hit < best_dist - 1e-6 or (abs(d_hit - best_dist) <= 1e-6 and (best_blk is None or o < best_blk)):
            best_dist = d_hit
            best_blk = o
    if best_blk is not None:
        return best_blk, best_dist

    # 2. Hand clearance envelope behind tool reach: test BOTH 0 deg and 90 deg wrist orientations
    #    so L/R mirrored parts produce strictly identical verdicts even when hand_w != hand_d.
    h_w, h_d, _h_l = env.hand_mm
    t_hand_mated = stand_off_mated + env.tool_reach_mm
    t_hand_clear = stand_off_clear + env.tool_reach_mm
    wrist_opts = [(h_w, h_d)] if abs(h_w - h_d) < 1e-6 else [(h_w, h_d), (h_d, h_w)]
    hand_clear = True
    hand_fail_blk: str | None = None
    hand_fail_dist = math.inf
    for ww, dd in wrist_opts:
        h_origins = [
            ctr + (fx * 0.42 * ww) * e1 + (fy * 0.42 * dd) * e2
            for fx in (-1.0, 0.0, 1.0)
            for fy in (-1.0, 0.0, 1.0)
        ]
        h_orig_arr = np.asarray(h_origins, dtype=float)
        h_tmin_mated = np.full(len(h_origins), t_hand_mated, dtype=float)
        h_tmin_clear = np.full(len(h_origins), t_hand_clear, dtype=float)
        h_tmax_arr = np.full(len(h_origins), math.inf, dtype=float)
        w_blk: str | None = None
        w_dist = math.inf
        for o in other_obs:
            ob = bodies[o]
            is_mated = (
                kind == "fastener"
                and bool(np.all(ob.hi >= tb_lo - 0.5) and np.all(ob.lo <= tb_hi + 0.5))
            )
            ht = _nearest_ray_bundle_hit(
                h_orig_arr, u, h_tmin_mated if is_mated else h_tmin_clear, h_tmax_arr, ob
            )
            if ht is not None and (ht < w_dist - 1e-6 or (abs(ht - w_dist) <= 1e-6 and (w_blk is None or o < w_blk))):
                w_dist = ht
                w_blk = o
        if w_blk is not None:
            hand_clear = False
            if w_dist < hand_fail_dist - 1e-6 or (abs(w_dist - hand_fail_dist) <= 1e-6 and (hand_fail_blk is None or w_blk < hand_fail_blk)):
                hand_fail_dist = w_dist
                hand_fail_blk = w_blk
    if hand_clear:
        return None, math.inf
    return hand_fail_blk, hand_fail_dist


def _is_fastener_item(it: AsmItem) -> bool:
    tags = [t.lower() for t in it.tags]
    if it.torque_nm is not None or any(t in _FASTENER_TAGS for t in tags):
        return True
    return draft_mod._has(f"{it.description} {it.part_number}", _FASTENER_WORDS)


def check_access(d: AssemblyDraft, meshes: dict, shop: ShopConfig | None = None, *,
                 bodies: dict[str, collide.Body] | None = None,
                 env: AccessEnvelope | None = None) -> list[AccessResult]:
    """Check whether a configurable hand and tool envelope reaches every fastener and bond
    area along a clear line at the op where it is worked on. Uses exact ray-triangle testing
    across the full tool approach cylinder (never tunneling through closed tube walls) with
    mirror-symmetric evaluation and canonical tie-breaking."""
    if not meshes and bodies is None:
        return []
    env = env or access_envelope(d, shop)
    if bodies is None:
        bodies, _ = collide._bodies(d, meshes)
        if not bodies:
            return []

    under: dict[str, list[str]] = {}
    for k in sorted(bodies):
        if not k.startswith("fx:"):
            for lid in k.split("/"):
                under.setdefault(lid, []).append(k)

    owners = sup.op_owners(d)
    installed: dict[str, list[str]] = {}
    active: dict[str, list[str]] = {}
    orient: dict[str, str] = {}
    results: list[AccessResult] = []

    for op in d.ordered_ops():
        ctx = owners[op.seq]
        try:
            name = sup.normal_orientation(op.orientation) or orient.get(ctx, "upright")
        except ValueError:
            name = orient.get(ctx, "upright")
        orient[ctx] = name
        R = sup.orientation_matrix(name)
        if op.fixtures:
            active[ctx] = list(op.fixtures)
        fx = [sup.fixture_key(f) for f in active.get(ctx, []) if sup.fixture_key(f) in bodies]
        have = installed.setdefault(ctx, [])
        obstacles = fx + have
        placed_now: list[str] = []

        # check each consumed line that is a fastener or bonded part in sequential op order
        for c in op.consumes:
            ln = d.mbom.line(c.line)
            it = d.mbom.items.get(ln.child) if ln else None
            if it is None or it.kind in ("consumable", "fixture"):
                continue
            lkeys = sorted(k for k in under.get(c.line, []) if k in bodies)
            if not lkeys:
                continue
            is_fast = _is_fastener_item(it)
            is_bond = (op.kind == "bond") or (sup.op_cure_min(op) > 0 and op.kind != "cure")
            if not (is_fast or is_bond):
                placed_now.extend(k for k in lkeys if k not in placed_now)
                continue
            kind: str = "fastener" if is_fast else "bond"
            # Canonical piece list (never dependent on unsorted order or RNG sampling)
            if is_fast:
                target_pieces = []
                for k in lkeys:
                    b = bodies[k]
                    target_pieces.extend(b.pieces if b.pieces else [b])
            else:
                target_pieces = [bodies[k] for k in lkeys]
            other_obs = sorted(o for o in set(obstacles + placed_now) if o not in lkeys)
            # Candidate access directions pointing OUT from target (excluding downward through the floor)
            cand_w: list[np.ndarray] = []
            if c.line in op.paths and len(op.paths[c.line]) >= 2:
                v_app = np.asarray(op.paths[c.line][-2], float) - np.asarray(op.paths[c.line][-1], float)
                if float(np.linalg.norm(v_app)) > 1e-6:
                    cand_w.append(v_app / float(np.linalg.norm(v_app)))
            for wv in ([0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, -1.0, 0.0]):
                cand_w.append(np.asarray(wv, float))
            cand_prod = _dedup_dirs([R.T @ w for w in cand_w if w[2] >= -0.25])

            all_ok = True
            best_dir: np.ndarray | None = None
            worst_target = np.zeros(3)
            blockers: list[str] = []
            for piece in target_pieces:
                ctr = 0.5 * (piece.lo + piece.hi)
                ext = piece.hi - piece.lo
                clear_dirs: list[tuple[tuple, np.ndarray]] = []
                piece_blockers: list[tuple[float, str]] = []
                for u in cand_prod:
                    blk, dist = _access_dir_blocker(ctr, ext, piece.lo, piece.hi, kind, u, env, other_obs, bodies)
                    if blk is None:
                        uw = R @ u
                        # Canonical mirror-symmetric tie-break: prefer most upward (+Z), then
                        # smallest |X|/|Y| asymmetry, then deterministic axis order
                        score = (
                            -round(float(uw[2]), 4),
                            -round(abs(float(uw[0])), 4),
                            -round(abs(float(uw[1])), 4),
                            -round(float(uw[0]), 4),
                            -round(float(uw[1]), 4),
                        )
                        clear_dirs.append((score, u))
                    else:
                        piece_blockers.append((dist, blk))
                if clear_dirs:
                    clear_dirs.sort(key=lambda item: item[0])
                    if best_dir is None:
                        best_dir = clear_dirs[0][1]
                else:
                    all_ok = False
                    worst_target = ctr
                    piece_blockers.sort(key=lambda item: (round(item[0], 3), item[1]))
                    blockers.extend(b for _, b in piece_blockers)
            if all_ok:
                ctr0 = 0.5 * (target_pieces[0].lo + target_pieces[0].hi)
                results.append(AccessResult(
                    op=op.seq, line=c.line, kind=kind, ok=True,
                    target_mm=tuple(round(float(x), 1) for x in ctr0),
                    direction=tuple(round(float(x), 3) for x in best_dir) if best_dir is not None else None,
                    detail=f"clear {kind} access ({env.tool_diameter_mm:g} mm tool x {env.tool_reach_mm:g} mm reach)",
                ))
            else:
                uniq_blk = list(dict.fromkeys(blockers))
                blk_names = ", ".join(dict.fromkeys(_obs_label(d, b) for b in uniq_blk[:3]))
                results.append(AccessResult(
                    op=op.seq, line=c.line, kind=kind, ok=False,
                    target_mm=tuple(round(float(x), 1) for x in worst_target),
                    blocked_by=uniq_blk,
                    detail=(f"Op {op.seq}: no clear {kind} access to {sup._label(d.mbom, c.line)} "
                            f"({env.tool_diameter_mm:g} mm tool / {env.hand_mm[0]:g}x{env.hand_mm[1]:g} mm hand "
                            f"blocked by {blk_names})"),
                ))
            placed_now.extend(k for k in lkeys if k not in placed_now)
        have += [k for k in placed_now if k not in have]
        for c in op.consumes:
            for sub_ctx, keys_sub in list(installed.items()):
                if sub_ctx != ctx and any(c.line in k.split("/") for k in keys_sub):
                    have += [k for k in keys_sub if k not in have]
    return results


# ---------------------------------------------------------------- sequence search & full proposer

def _has_word(text: str, words: tuple[str, ...]) -> bool:
    """Whole-word match (never matches 'closure' inside 'enclosure')."""
    t = " " + re.sub(r"[^a-z0-9]+", " ", text.lower()) + " "
    return any(f" {w} " in t or f" {w}s " in t for w in words)


def _proposer_bucket(cat: str, it: AsmItem) -> int:
    """Extended deterministic priority bucket:
    0 = base/mount/hardpoint, 1 = structure, 2 = bonded, 3 = mechanical/fasteners,
    4 = electrical/harness, 5 = closure (lids, covers, skins, closing ribs),
    6 = heavy bought items (>= HEAVY_KG), 7 = moving/running gear, 8 = finish (paint, decals)."""
    tags = [t.lower() for t in it.tags]
    text = f"{it.description} {it.part_number}"
    if any(t in _FINISH_TAGS for t in tags) or (not tags and _has_word(text, _FINISH_WORDS)):
        return 8
    if any(t in draft_mod._LATE_TAGS for t in tags) or (not tags and draft_mod._has(text, draft_mod._LATE_WORDS)):
        return 7
    if any(t in _CLOSING_TAGS for t in tags) or (
        not any(t in ("structure", "base", "mount") for t in tags) and _has_word(text, _CLOSING_WORDS)
    ):
        return 5
    if it.kind == "buy" and (it.mass_kg or 0) >= draft_mod.HEAVY_KG and cat in ("mechanical", "electrical"):
        return 6
    if any(t in _MOUNT_TAGS for t in tags) or (cat == "structure" and _has_word(text, _MOUNT_WORDS)):
        return 0
    if cat == "mechanical" and it.torque_nm is None and not _has_word(text, ("screw", "bolt")) and _has_word(
        text, ("captive", "clinch", "nutplate", "grommet", "standoff", "insert")
    ):
        return 0
    return {"structure": 1, "bonded": 2, "mechanical": 3, "electrical": 4, "closure": 5}.get(cat, 3)


_PBUCKET_META = (
    ("structure", "Fit the base and mounts"),
    ("structure", "Fit the structure"),
    ("bonded", "Bond"),
    ("mechanical", "Fit the mechanical parts"),
    ("electrical", "Install and connect"),
    ("closure", "Close up"),
    ("mechanical", "Mount the heavy equipment"),
    ("mechanical", "Fit the moving parts and running gear"),
    ("paint", "Apply finish and markings"),
)
_PBUCKET_KIND = {
    "structure": "bench", "bonded": "bond", "mechanical": "bench",
    "electrical": "kit_out", "closure": "bench", "paint": "paint",
}

_SEARCH_ORIENTATIONS = ("upright", "inverted", "x_up", "-x_up", "y_up", "-y_up")


def _blocks_remaining(cand: str, remaining: list[str], installed_keys: list[str],
                      under: dict[str, list[str]], bodies: dict[str, collide.Body],
                      R: np.ndarray, d: AssemblyDraft, g: sup._Graph, tol: float, step: float,
                      fcache: dict[str, dict]) -> bool:
    """True when placing ``cand`` now would leave some remaining part that touches ``cand``
    with NO clear straight insertion path (lookahead trap detection)."""
    cand_keys = under.get(cand, [])
    if not cand_keys:
        return False
    obs_with = installed_keys + cand_keys
    fast_step = max(step * 2.5, 15.0)
    pmemo: dict[tuple, dict] = fcache.setdefault("_path_memo", {})
    orient_k = tuple(round(float(x), 4) for x in R.ravel())

    def _fast_path(okeys: list[str], obs: list[str]) -> dict:
        mk = (tuple(okeys), tuple(sorted(obs)), orient_k, round(fast_step, 3))
        got = pmemo.get(mk)
        if got is None:
            got = find_insertion_path(
                okeys, bodies, obs, R, d, d.contacts,
                tol=tol, step=fast_step, features_cache=fcache, allow_waypoints=False,
            )
            pmemo[mk] = got
        return got

    for other in remaining:
        if other == cand:
            continue
        if g.touch(cand, other) is None:
            continue
        okeys = under.get(other, [])
        if not okeys:
            continue
        res_after = _fast_path(okeys, obs_with)
        if not res_after["clear"]:
            res_before = _fast_path(okeys, installed_keys)
            if res_before["clear"]:
                return True
    return False


def _search_asm_sequence(asm: str, geo: list[str], rank: dict[str, tuple], bucket: dict[str, int],
                         g: sup._Graph, base_options: list[list[str]], fixtures: dict[str, AsmItem],
                         bodies: dict[str, collide.Body], under: dict[str, list[str]],
                         d: AssemblyDraft, tol: float, step: float,
                         fcache: dict[str, dict]) -> tuple[str, list[str], list[tuple[str, str, list[str]]], set[str]]:
    """Deterministic sequence search for one assembly.
    Returns (initial_orientation, initial_fixtures, segments, unsupported_set) where each segment
    is (orientation, reason, [line_ids]) — multiple segments occur when a mid-build flip is needed."""
    def _fx_keys(base: list[str]) -> list[str]:
        return [
            sup.fixture_key(f) for f in base
            if sup.fixture_key(f) in g.boxes and (not bodies or sup.fixture_key(f) in bodies)
        ]

    # Pick best initial (base_fixtures, orientation) minimizing unsupported parts (upright preferred)
    best_init = None
    for base in base_options:
        for orient in ("upright", "inverted"):
            order, lost = sup.order_by_support(geo, rank, g, base, sup.orientation_matrix(orient), tol)
            other = any(fixtures[f].fixture_for and asm not in fixtures[f].fixture_for for f in base)
            surface = all("surface" in [t.lower() for t in fixtures[f].tags] for f in base)
            score = (len(lost), orient != "upright", other, not surface)
            if best_init is None or score < best_init[0]:
                best_init = (score, orient, base)
    # If upright/inverted still leave parts unsupported, try side orientations too
    if best_init is not None and best_init[0][0] > 0:
        for base in base_options:
            for orient in ("x_up", "-x_up", "y_up", "-y_up"):
                order, lost = sup.order_by_support(geo, rank, g, base, sup.orientation_matrix(orient), tol)
                other = any(fixtures[f].fixture_for and asm not in fixtures[f].fixture_for for f in base)
                surface = all("surface" in [t.lower() for t in fixtures[f].tags] for f in base)
                score = (len(lost), True, other, not surface)
                if score < best_init[0]:
                    best_init = (score, orient, base)

    if best_init is None:
        return "upright", [], [("upright", "no candidate base fixture", list(geo))], set(geo)

    init_orient, init_base = best_init[1], list(best_init[2])
    cur_orient = init_orient
    cur_base = list(init_base)
    R = sup.orientation_matrix(cur_orient)
    left = list(geo)
    installed_lids: list[str] = []
    support_set = _fx_keys(cur_base)
    installed_keys = list(support_set)
    segments: list[tuple[str, str, list[str]]] = [(cur_orient, "initial orientation", [])]
    lost_all: set[str] = set()

    while left:
        ready = [b for b in left if any(sup.rests_on_pair(g, b, x, R, tol) for x in support_set)]
        # If nothing is supported in the current orientation, try a mid-build orientation flip!
        if not ready and installed_lids:
            flipped = None
            for alt_o in _SEARCH_ORIENTATIONS:
                if alt_o == cur_orient:
                    continue
                R_alt = sup.orientation_matrix(alt_o)
                # find a fixture/surface the installed work rests on in alt_o (or keep active)
                onto = [pn for pn, f in fixtures.items()
                        if f.placement is not None and sup.rests_on(g, installed_lids, [pn], R_alt, tol)]
                sup_alt = _fx_keys(onto) + installed_lids
                ready_alt = [b for b in left if any(sup.rests_on_pair(g, b, x, R_alt, tol) for x in sup_alt)]
                if ready_alt:
                    score_f = (not bool(onto), -len(ready_alt), alt_o != "upright")
                    if flipped is None or score_f < flipped[0]:
                        flipped = (score_f, alt_o, onto, sup_alt, ready_alt)
            if flipped is not None:
                _, cur_orient, cur_base, support_set, ready = flipped
                R = sup.orientation_matrix(cur_orient)
                installed_keys = _fx_keys(cur_base) + [
                    k for lid in installed_lids for k in under.get(lid, [])
                ]
                segments.append((cur_orient, f"flipped to {cur_orient} to support remaining parts", []))

        pool = ready if ready else left
        base_fx = _fx_keys(cur_base)
        # Prefer parts resting directly on the base fixture/surface before parts stacked on top of them
        # within the same priority bucket (so e.g. both floor axles go down before the chassis sits across them).
        pool_sorted = sorted(
            pool,
            key=lambda b: (bucket[b], 0 if any(sup.rests_on_pair(g, b, fxk, R, tol) for fxk in base_fx) else 1, rank[b]),
        )
        pick = None
        if bodies and len(pool_sorted) > 1:
            # Prefer a candidate that has a clear path AND does not trap another remaining part
            for cand in pool_sorted:
                ckeys = under.get(cand, [])
                if not ckeys:
                    pick = cand
                    break
                res_p = find_insertion_path(ckeys, bodies, installed_keys, R, d, d.contacts,
                                            tol=tol, step=max(step * 2.5, 15.0), features_cache=fcache,
                                            allow_waypoints=False)
                if not res_p["clear"]:
                    continue
                if bucket[cand] >= 5 and any(bucket[o] < 5 for o in pool_sorted if o != cand):
                    continue
                if _blocks_remaining(cand, left, installed_keys, under, bodies, R, d, g, tol, step, fcache):
                    continue
                pick = cand
                break
        if pick is None:
            if not pool_sorted:
                break
            pick = pool_sorted[0]
            if not ready:
                lost_all.add(pick)
        segments[-1][2].append(pick)
        installed_lids.append(pick)
        support_set.append(pick)
        installed_keys.extend(k for k in under.get(pick, []) if k not in installed_keys)
        left.remove(pick)

    return init_orient, init_base, [s for s in segments if s[2]], lost_all


def _draft_method_for_op(op: AsmOp, d: AssemblyDraft, geom_locates: dict[str, Locate]) -> MethodStatement:
    """Draft a suggested MethodStatement from fixtures, detected locators and BOM consumables."""
    bom = d.mbom
    fx_desc = ", ".join(bom.items[f].description or f for f in op.fixtures if f in bom.items)
    added = [c.line for c in op.consumes
             if (ln := bom.line(c.line)) is not None and (it := bom.items.get(ln.child)) is not None
             and it.kind in ("part", "buy", "assembly")]
    loc_bits = [f"{sup._label(bom, lid)}: {loc.features}" for lid, loc in geom_locates.items() if loc.features]
    self_held = bool(added) and all((geom_locates.get(x) and geom_locates[x].method in ("pin", "hole")) for x in added)
    if op.kind == "flip":
        hold = ""
        safety = "two-person lift if over 15 kg; confirm work rests securely after turning"
    elif op.kind == "cure":
        hold = ""
        safety = ""
    elif not added:
        hold = ""
        safety = ""
    elif self_held:
        hold = "retained by pins/fasteners; torque or secure before moving"
        safety = ""
    elif fx_desc:
        hold = f"held on {fx_desc}; clamp or weight until fixed"
        safety = ""
    else:
        hold = "hold or clamp in position until fixed (confirm holding method)"
        safety = ""
    bond_dict: dict[str, str | float | int | None] = {}
    cure_dict: dict[str, str | float | int | None] = {}
    if op.kind == "bond":
        for c in op.consumes:
            ln = bom.line(c.line)
            it = bom.items.get(ln.child) if ln else None
            if it is not None and draft_mod.is_adhesive(it):
                bond_dict = {"adhesive": f"{it.description or it.part_number} ({it.part_number})",
                             "bead": "continuous bead along mating faces", "open_time_min": 20}
                if it.cure_min:
                    cure_dict = {"min": it.cure_min, "temp_c": 23}
                break
        safety = safety or "nitrile gloves and ventilation"
    elif op.kind == "cure" and sup.op_cure_min(op) > 0:
        cure_dict = {"min": sup.op_cure_min(op), "temp_c": 23}
    tools: list[str] = []
    if op.kind == "bond":
        tools = ["abrasive pad", "solvent wipe", "dispensing gun", "clamps"]
    elif op.kind == "kit_out":
        tools = ["hand tools", "cable-tie gun"]
    elif any((ln := bom.line(c.line)) is not None and (it := bom.items.get(ln.child)) is not None
             and it.torque_nm for c in op.consumes):
        tools = ["torque driver / wrench"]
    return MethodStatement(
        tools=tools, fixture=fx_desc, locate="; ".join(loc_bits[:4]), hold=hold,
        bond=bond_dict, cure=cure_dict, safety=safety,
    )


def propose_assembly(d: AssemblyDraft, meshes: dict, shop: ShopConfig | None = None,
                     contacts=None) -> tuple[list[AsmOp], list[Suggestion], list[AccessResult], list[dict]]:
    """Run the full deterministic proposer on ``d.mbom`` + ``meshes``:
    1. Compute/reuse face-normal contact graph and sampled mesh bodies.
    2. Search build sequence per assembly (mounts before dependents, inside before closing,
       heavy bought late, finish last, orientation flips when unsupported).
    3. Search shortest clear insertion path per part (straight, then 2-3 waypoint fallback).
    4. Detect geometric locators per part (holes, pins, notches, slots, jig stops, mating corners).
    5. Draft suggested method statements and run hand/tool access checks.
    6. Record every guess as a ``Suggestion(status="suggested")`` for human confirmation.
    """
    bom = d.mbom
    bounds = {pn: m.bounds for pn, m in meshes.items() if len(m.v)}
    if contacts is None and meshes:
        contacts = sup.compute_contacts(d, meshes)
    probe = d.model_copy(update={
        "root": bom.root,
        "contacts": contacts,
        "tolerances": dict(d.tolerances),
        "allow_overlap": list(d.allow_overlap),
    })
    g = sup._graph(probe) if contacts is not None else None
    raw_tol = float(d.tolerances.get("interference_mm", collide.INTERFERENCE_MM))
    raw_step = float(d.tolerances.get("path_step_mm", collide.PATH_STEP_MM))
    raw_clear = float(d.tolerances.get("path_clearance_mm", 0.0))
    if not (math.isfinite(raw_tol) and math.isfinite(raw_step) and math.isfinite(raw_clear)):
        raise ValueError("draft tolerances must be finite floats")
    tol = max(raw_tol, 0.0)
    step = max(raw_step, 1e-6)
    clear = max(raw_clear, 0.0)
    sup_tol = contacts.tol_mm if contacts is not None else sup.TOL_MM

    bodies: dict[str, collide.Body] = {}
    if meshes:
        bodies, _ = collide._bodies(probe, meshes)
        if bodies:
            lo = np.min([b.lo for b in bodies.values()], axis=0)
            hi = np.max([b.hi for b in bodies.values()], axis=0)
            spacing = float(np.clip(np.max(hi - lo) / 400.0, collide.SPACING_MM, 10.0))
            for i, k in enumerate(sorted(bodies)):
                bodies[k].sample(spacing, seed=i + 1)

    under: dict[str, list[str]] = {}
    for k in bodies:
        if not k.startswith("fx:"):
            for lid in k.split("/"):
                under.setdefault(lid, []).append(k)

    fcache: dict[str, dict] = {}
    kinds = draft_mod.asm_kinds(shop)
    dist = draft_mod._centre_dist(bom, bounds)
    pb = scene_mod.product_box(bom, bounds)
    size = float(np.max(pb[1] - pb[0])) if pb is not None else 1000.0
    fixtures = {pn: it for pn, it in bom.items.items() if it.kind == "fixture"}

    ops: list[AsmOp] = []
    suggestions: list[Suggestion] = []
    guesses: list[dict] = []
    seq = 10

    for asm in bom.built_assemblies():
        lines = bom.direct_lines(asm)
        cats: dict[str, str] = {}
        consumables: list[str] = []
        unclassified: list[str] = []
        adhesive = any(draft_mod.is_adhesive(bom.items[ln.child]) for ln in lines)
        for ln in lines:
            it = bom.items[ln.child]
            if it.kind == "fixture":
                continue
            cat, _why = draft_mod.classify(it)
            if cat == "consumable":
                consumables.append(ln.id)
                continue
            if cat is None:
                unclassified.append(ln.id)
                cat = "mechanical"
            if cat == "structure" and adhesive and (it.family in draft_mod._BONDED_FAMILIES or "bonded" in it.tags):
                cat = "bonded"
            cats[ln.id] = cat
        if unclassified:
            guesses.append({"code": "unclassified", "asm": asm, "lines": unclassified})
        bucket = {x: _proposer_bucket(c, bom.items[bom.line(x).child]) for x, c in cats.items()}
        rank = {x: (bucket[x], dist.get(x, 0.5), bom.line(x).find) for x in cats}
        asm_fix = [pn for pn, f in fixtures.items() if asm in f.fixture_for]
        desc = bom.items[asm].description or asm
        first_seq = seq
        final_orient = "upright"

        if g is not None and any(g.body_box(x) is not None for x in cats):
            geo = [x for x in cats if g.body_box(x) is not None]
            non_geo = sorted((x for x in cats if x not in geo), key=lambda x: rank[x])
            bases = [asm_fix] if asm_fix else (
                [[pn] for pn, f in fixtures.items() if f.placement is not None and sup.fixture_key(pn) in g.boxes]
                + [[]])
            init_orient, init_base, segments, _lost = _search_asm_sequence(
                asm, geo, rank, bucket, g, bases, fixtures, bodies, under, probe, tol, step, fcache)
            if not asm_fix and init_base:
                asm_fix = list(init_base)
            if non_geo:
                if segments:
                    segments[-1] = (segments[-1][0], segments[-1][1], segments[-1][2] + non_geo)
                else:
                    segments = [(init_orient, "rule order", non_geo)]
            how = "contact graph and collision-aware sequence search"
        else:
            order = sorted(cats, key=lambda x: rank[x])
            init_orient = "upright"
            segments = [("upright", "rule order", order)] if order else []
            how = "rule order"

        electrical_done = False
        cur_orient = "upright"
        for seg_idx, (seg_orient, seg_why, seg_lids) in enumerate(segments):
            if seg_idx > 0 and seg_orient != cur_orient:
                # mid-build orientation flip
                onto = [pn for pn, f in fixtures.items()
                        if f.placement is not None and g is not None
                        and sup.rests_on(g, [c.line for o in ops if o.seq >= first_seq for c in o.consumes],
                                         [pn], sup.orientation_matrix(seg_orient), sup_tol)]
                flip_op = AsmOp(
                    seq=seq, title=f"Turn {desc} ({sup.ORIENTATION_LABEL.get(seg_orient, seg_orient).lower()})",
                    kind="flip", orientation=seg_orient, fixtures=onto or list(asm_fix), source="proposed",
                    reasons=[seg_why],
                )
                ops.append(flip_op)
                suggestions.append(Suggestion(
                    id=f"sug:orient:{seq}", kind="orientation", op=seq,
                    summary=f"Op {seq}: flip {desc} to {seg_orient}",
                    value={"orientation": seg_orient, "fixtures": flip_op.fixtures},
                    reason=seg_why, confidence="high",
                ))
                seq += 10
                cur_orient = seg_orient
            elif seg_idx == 0:
                cur_orient = seg_orient

            # Group segment lines into runs (split on bucket transitions except mount+structure together
            # when neither is closure, keeping MAX_LINES_PER_OP)
            runs: list[tuple[int, list[str]]] = []
            for x in seg_lids:
                bx = bucket[x]
                fam = 0 if bx in (0, 1) else bx
                prev_fam = (0 if runs[-1][0] in (0, 1) else runs[-1][0]) if runs else -1
                if runs and prev_fam == fam and len(runs[-1][1]) < draft_mod.MAX_LINES_PER_OP:
                    runs[-1][1].append(x)
                else:
                    runs.append((bx, [x]))

            counts: dict[int, int] = {}
            for b, _ in runs:
                counts[b] = counts.get(b, 0) + 1
            seen: dict[int, int] = {}
            for b, chunk in runs:
                phase, label = _PBUCKET_META[b]
                if b == 5 and not electrical_done and any(bucket[x] == 4 for x in cats):
                    ops.append(AsmOp(seq=seq, title=f"Function test before closing: {desc}", kind="test",
                                     source="proposed", reasons=["test points before closure"],
                                     inspection=[InspectionPoint(id="", characteristic="Function check of the installed "
                                                                                      "equipment", kind="function",
                                                                 method="test procedure", limit_text="pass")]))
                    seq += 10
                    electrical_done = True
                seen[b] = seen.get(b, 0) + 1
                title = f"{label}: {desc}" + (f" ({seen[b]} of {counts[b]})" if counts[b] > 1 else "")
                op = AsmOp(seq=seq, title=title, kind=_PBUCKET_KIND[phase],
                           consumes=[Consume(line=x, qty=bom.line(x).qty) for x in chunk],
                           fixtures=list(asm_fix), source="proposed",
                           reasons=[f"{phase} ({how})"])
                if g is None:
                    op.approach = {x: draft_mod._approach(bom, bounds, x, size) for x in chunk}
                if seq == first_seq and cur_orient != "upright":
                    op.orientation = cur_orient
                    op.reasons.append(f"built {cur_orient}: fewer parts need holding")
                    suggestions.append(Suggestion(
                        id=f"sug:orient:{seq}", kind="orientation", op=seq,
                        summary=f"Op {seq}: build {desc} {cur_orient}",
                        value={"orientation": cur_orient, "fixtures": list(asm_fix)},
                        reason="minimizes unsupported parts under gravity", confidence="high",
                    ))
                op.text = draft_mod._op_text(op, bom)
                ops.append(op)
                seq += 10
                if phase == "bonded":
                    ops.append(AsmOp(seq=seq, title=f"Cure the bond: {desc}", kind="cure", source="proposed",
                                     fixtures=list(asm_fix), reasons=["a bond is followed by its cure"]))
                    seq += 10
            if not electrical_done and any(bucket[x] == 4 for x in cats) and not any(b == 5 for b, _ in runs):
                ops.append(AsmOp(seq=seq, title=f"Function test before closing: {desc}", kind="test",
                                 source="proposed", reasons=["test points before closure"],
                                 inspection=[InspectionPoint(id="", characteristic="Function check of the installed "
                                                                                  "equipment", kind="function",
                                                             method="test procedure", limit_text="pass")]))
                seq += 10
                electrical_done = True
            final_orient = cur_orient

        own_ops = [o for o in ops if o.seq >= first_seq]
        if not own_ops:
            ops.append(AsmOp(seq=seq, title=f"Assemble: {desc}", kind="bench",
                             source="proposed", reasons=["no classified children"]))
            seq += 10
            own_ops = ops[-1:]
        if final_orient != "upright" and g is not None:
            up = sup.orientation_matrix("upright")
            geo_in = [x for x in cats if g.body_box(x) is not None]
            onto = [pn for pn, f in fixtures.items() if f.placement is not None
                    and sup.rests_on(g, geo_in, [pn], up, sup_tol)]
            ops.append(AsmOp(seq=seq, title=f"Turn the {desc} upright", kind="flip", orientation="upright",
                             fixtures=onto, source="proposed",
                             reasons=[f"built {final_orient}; upright for what follows"]))
            suggestions.append(Suggestion(
                id=f"sug:orient:{seq}", kind="orientation", op=seq,
                summary=f"Op {seq}: turn {desc} upright onto {', '.join(onto) or 'bench'}",
                value={"orientation": "upright", "fixtures": onto},
                reason=f"return from {final_orient} to upright", confidence="high",
            ))
            seq += 10
        guesses.append({"code": "sequence_guess", "asm": asm, "ops": [o.seq for o in own_ops]})
        suggestions.append(Suggestion(
            id=f"sug:seq:{asm}", kind="sequence", op=own_ops[0].seq,
            summary=f"Build sequence for {desc} ({len(own_ops)} ops)",
            value={"assembly": asm, "ops": [o.seq for o in own_ops]},
            reason=how, confidence="medium",
        ))
        for lid in consumables:
            it = bom.items[bom.line(lid).child]
            target = draft_mod._consumable_target(it, own_ops)
            target.consumes.append(Consume(line=lid, qty=bom.line(lid).qty))
            target.reasons.append(f"{it.part_number} consumed here (drafted)")

    root = bom.root
    final = AsmOp(seq=seq, title=f"Final inspection: weigh and check CG ({bom.items[root].description or root})",
                  kind="inspect", source="proposed", reasons=["every product ends with a weigh and CG check"],
                  inspection=[InspectionPoint(id="", characteristic="Product mass and CG", kind="mass_cg",
                                              method="scales / CG rig")])
    ops.append(final)
    draft_mod._bond_cures(ops, bom)
    for op in ops:
        draft_mod.apply_times(op, bom, kinds)

    # Now walk ops in exact build order to search insertion paths, detect geometric locators,
    # draft method statements and run access checks on the real meshes
    probe_ops = probe.model_copy(update={"operations": ops})
    owners = sup.op_owners(probe_ops)
    installed: dict[str, list[str]] = {}
    lid_to_keys: dict[str, dict[str, list[str]]] = {}  # sub_ctx -> {lid: [keys]}
    active: dict[str, list[str]] = {}
    orient_ctx: dict[str, str] = {}

    for op in sorted(ops, key=lambda o: o.seq):
        ctx = owners[op.seq]
        try:
            oname = sup.normal_orientation(op.orientation) or orient_ctx.get(ctx, "upright")
        except ValueError:
            oname = orient_ctx.get(ctx, "upright")
        orient_ctx[ctx] = oname
        R = sup.orientation_matrix(oname)
        if op.fixtures:
            active[ctx] = list(op.fixtures)
        fx = [sup.fixture_key(f) for f in active.get(ctx, []) if sup.fixture_key(f) in bodies]
        have = installed.setdefault(ctx, [])
        ctx_lids = lid_to_keys.setdefault(ctx, {})
        placed_now: list[str] = []
        geom_locates: dict[str, Locate] = {}

        if bodies:
            for c in op.consumes:
                ln = bom.line(c.line)
                it = bom.items.get(ln.child) if ln else None
                if it is None or it.kind in ("consumable", "fixture"):
                    continue
                lkeys = [k for k in under.get(c.line, []) if k not in have and k not in placed_now]
                if not lkeys:
                    continue
                obstacles = fx + have + placed_now
                # 1. Insertion direction search (straight, then 2-3 waypoint fallback)
                pres = find_insertion_path(lkeys, bodies, obstacles, R, probe_ops, contacts,
                                           tol=tol, step=step, clear=clear, features_cache=fcache)
                if pres["clear"]:
                    op.paths[c.line] = pres["path"]
                    suggestions.append(Suggestion(
                        id=f"sug:path:{op.seq}:{c.line}", kind="path", op=op.seq, line=c.line,
                        summary=f"Op {op.seq} {sup._label(bom, c.line)}: {pres['kind']} insertion ({pres['length_mm']:g} mm)",
                        value={"path": pres["path"], "kind": pres["kind"], "length_mm": pres["length_mm"]},
                        reason=pres["reason"], confidence="high" if pres["kind"] == "straight" else "medium",
                    ))
                # 2. Geometric locator detection
                loc_res = detect_locators(c.line, lkeys, bodies, obstacles, probe_ops, contacts,
                                          features_cache=fcache)
                if loc_res is not None:
                    loc = loc_res["locate"]
                    op.locate[c.line] = loc
                    geom_locates[c.line] = loc
                    suggestions.append(Suggestion(
                        id=f"sug:locate:{op.seq}:{c.line}", kind="locate", op=op.seq, line=c.line,
                        summary=f"Op {op.seq} {sup._label(bom, c.line)}: {loc.sentence()}",
                        value=loc.model_dump(mode="json"),
                        reason=loc_res["reason"], confidence=loc_res["confidence"],
                    ))
                placed_now.extend(lkeys)

        # 3. Draft suggested method statement for ops that add parts or bond/cure/flip
        if op.consumes or op.kind in ("bond", "cure", "flip"):
            ms = _draft_method_for_op(op, probe_ops, geom_locates)
            if ms.rows():
                op.method = ms
                suggestions.append(Suggestion(
                    id=f"sug:method:{op.seq}", kind="method", op=op.seq,
                    summary=f"Op {op.seq} ({op.title}): drafted method statement",
                    value=ms.model_dump(mode="json"),
                    reason="drafted from fixtures, detected locators and consumables",
                    confidence="medium",
                ))

        have.extend(placed_now)
        for pk in placed_now:
            for seg in pk.split("/"):
                ctx_lids.setdefault(seg, []).append(pk)
        for c in op.consumes:
            for sub_ctx, sub_map in lid_to_keys.items():
                if sub_ctx != ctx and c.line in sub_map:
                    have.extend(k for k in sub_map[c.line] if k not in have)

    probe_ops = probe.model_copy(update={"operations": ops})
    acc = check_access(probe_ops, meshes, shop, bodies=bodies) if bodies else []
    return ops, suggestions, acc, guesses
