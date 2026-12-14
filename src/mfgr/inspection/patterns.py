"""Feature patterns: identical features on a bolt circle or on a straight pitch.

A pattern is inspected (and drawn) as one thing: the member size once, the circle
diameter (PCD) or the pitch, and where the pattern sits, instead of every member's
X and Y. The drawing and the inspection plan use the same patterns so a balloon on
"6X Ø11 THRU EQ SP ON Ø95 PCD" maps to the same characteristics as the plan.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from mfgr.model import Feature, FeatureKind

K = FeatureKind
PATTERN_KINDS = {K.through_hole, K.blind_hole, K.threaded_hole, K.counterbore, K.slot, K.pocket}
TOL = 0.02  # mm
ANG_TOL = 0.2  # deg


@dataclass
class Pattern:
    kind: str  # "circular" | "linear" | "grid"
    members: list[Feature]  # in pattern order (by angle, or along the pitch)
    axis: np.ndarray  # member axis (unit)
    center: np.ndarray | None = None  # circular: the circle centre (3D)
    diameter: float = 0.0  # circular: PCD
    equal: bool = True  # circular: equally spaced over 360 deg
    start_deg: float = 0.0  # circular: angle of the first member in the plane frame
    pitch: float = 0.0  # linear / grid: spacing (X / first in-plane axis for rect_grid)
    pitch_y: float = 0.0  # rect_grid: spacing along second in-plane axis
    direction: np.ndarray | None = None  # linear / rect_grid: unit direction
    direction_y: np.ndarray | None = None  # rect_grid: orthogonal unit direction
    hexagonal: bool = False  # grid: staggered (60 deg) rather than square

    @property
    def ids(self) -> list[str]:
        return [f.id for f in self.members]

    @property
    def count(self) -> int:
        return len(self.members)


def _vec(v) -> np.ndarray:
    return np.array([v.x, v.y, v.z], dtype=float)


def _sig_val(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return round(float(v), 3)
    try:
        hash(v)
        return v
    except TypeError:
        return repr(v)


def _signature(f: Feature, ax: np.ndarray) -> tuple:
    keep = {k: _sig_val(v) for k, v in (f.params or {}).items() if k not in ("length",) or f.kind != K.chamfer}
    i = int(np.argmax(np.abs(ax)))
    tol = (f.tolerance.plus, f.tolerance.minus) if f.tolerance is not None else None
    return (f.kind, i, tuple(sorted(keep.items())), tol)


def _frame(ax: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Two in-plane axes for a member axis along a principal direction (X, Y, Z order)."""
    i = int(np.argmax(np.abs(ax)))
    others = [k for k in range(3) if k != i]
    u = np.zeros(3)
    u[others[0]] = 1.0
    v = np.zeros(3)
    v[others[1]] = 1.0
    return u, v


def find_patterns(features: list[Feature], min_linear: int = 3) -> list[Pattern]:
    groups: dict[tuple, list[Feature]] = {}
    for f in features:
        if f.kind not in PATTERN_KINDS or f.axis is None or f.location is None:
            continue
        if f.params.get("keyway") or f.params.get("groove"):
            continue
        ax = _vec(f.axis)
        n = np.linalg.norm(ax)
        if n < 1e-9 or np.max(np.abs(ax)) / n < math.cos(math.radians(1.0)):
            continue  # compound axis: no pattern
        groups.setdefault(_signature(f, ax / n), []).append(f)
    out: list[Pattern] = []
    centres = _centres(features)
    for key, fs in groups.items():
        if len(fs) < 2:
            continue
        ax = np.zeros(3)
        ax[key[1]] = 1.0
        u, v = _frame(ax)
        pts = np.array([[_vec(f.location) @ u, _vec(f.location) @ v] for f in fs])
        level = float(np.mean([_vec(f.location) @ ax for f in fs]))
        grid = _grid(fs, pts, ax)
        if grid is not None:
            out.append(grid)  # a vent or hole field: one size, one pitch
            continue
        bores = [np.array([loc @ u, loc @ v]) for loc, cax in centres if abs(abs(float(cax @ ax)) - 1.0) < 1e-3]
        bores = [c for c in bores if np.min(np.hypot(*(pts - c).T)) > 1.0]  # not a member itself
        # a hole of this same group is never the centre of a pair of its own siblings: three
        # like holes in a row are a row at a pitch, not "2X ON PCD" about the middle one
        own = [(_vec(f.location), ax) for f in fs]
        real = [c for c in centres if not any(np.linalg.norm(c[0] - o[0]) < TOL for o in own)]
        for p in _circular(fs, pts, ax, u, v, level, bores):
            # a pair is "2X ... ON Ø PCD" only about a real centre (a bore, a turned axis,
            # the centre of another circle); otherwise two holes are just two holes
            if p.count >= 3 or any(_same_centre(p, c) for c in real + [q for q in out if q.count >= 3]):
                out.append(p)
        used = {i for p in out for i in p.ids}
        rest = [f for f in fs if f.id not in used]
        if len(rest) >= min_linear:
            rp = np.array([[_vec(f.location) @ u, _vec(f.location) @ v] for f in rest])
            lin = _linear(rest, rp, ax, u, v, min_linear)
            if lin:
                out.append(lin)
    return out


def _centres(features: list[Feature]) -> list[tuple[np.ndarray, np.ndarray]]:
    out = []
    for f in features:
        if f.axis is None or f.location is None:
            continue
        if f.kind in (K.turned_diameter, K.through_hole, K.blind_hole, K.counterbore) or (f.params or {}).get("groove"):
            ax = _vec(f.axis)
            n = float(np.linalg.norm(ax))
            if n < 1e-9:
                continue
            out.append((_vec(f.location), ax / n))
    return out


def _same_centre(p: "Pattern", c) -> bool:
    if isinstance(c, Pattern):
        loc, ax = c.center, c.axis
    else:
        loc, ax = c
    if loc is None or abs(abs(float(ax @ p.axis)) - 1.0) > 1e-3:
        return False
    d = loc - p.center
    d = d - (d @ p.axis) * p.axis
    return float(np.linalg.norm(d)) < TOL


def _circular(fs, pts, ax, u, v, level, bores=()) -> list[Pattern]:
    if fs[0].kind in (K.slot, K.pocket):
        return []
    res: list[Pattern] = []
    taken: set[int] = set()
    mean = pts.mean(axis=0)
    # centres to try: the members' common centre, then every bore along the same axis
    # (two bolt circles of one hole size around two bores)
    for ci, c in enumerate([mean] + list(bores)):
        res += _circles_about(fs, pts, ax, u, v, level, c, real=ci > 0, taken=taken)
    return res


def _circles_about(fs, pts, ax, u, v, level, c, real: bool, taken: set) -> list[Pattern]:
    r = np.hypot(*(pts - c).T)
    res: list[Pattern] = []
    # cluster radii within TOL and compute exact mean radius before doubling
    clusters: list[float] = []
    for x in sorted(float(v) for v in r):
        if not clusters or x - clusters[-1] >= TOL:
            clusters.append(x)
    for rad in clusters:
        idx = [k for k in range(len(fs)) if abs(r[k] - rad) < TOL and k not in taken]
        if len(idx) < 2 or rad < 1.0:
            continue
        mean_r = float(np.mean(r[idx]))
        sub = pts[idx]
        if np.hypot(*(sub.mean(axis=0) - c)) > TOL:
            continue  # this subset alone is not centred: not a circle pattern
        if len(idx) >= 3:
            # Least-squares algebraic circle fit (sub - c_fit)^2 = R^2; verify centre matches c
            # and all points lie within TOL of the fitted circle.
            d_sub = sub - c
            A = np.column_stack([2.0 * d_sub[:, 0], 2.0 * d_sub[:, 1], np.ones(len(idx))])
            b_vec = d_sub[:, 0] ** 2 + d_sub[:, 1] ** 2
            sol, _, rank, _ = np.linalg.lstsq(A, b_vec, rcond=None)
            if rank < 3:
                continue
            dc = np.array([sol[0], sol[1]])
            r_fit = float(math.sqrt(max(0.0, sol[2] + dc @ dc)))
            if np.hypot(*dc) > TOL or float(np.max(np.abs(np.hypot(*(d_sub - dc).T) - r_fit))) > TOL:
                continue
        ang = np.degrees(np.arctan2(sub[:, 1] - c[1], sub[:, 0] - c[0])) % 360.0
        order = np.argsort(ang)
        ang = ang[order]
        steps = np.diff(np.concatenate([ang, [ang[0] + 360.0]]))
        equal = bool(np.all(np.abs(steps - 360.0 / len(idx)) < ANG_TOL))
        if len(idx) >= 3 and not equal:
            continue
        if len(idx) == 2 and abs(steps[0] - 180.0) > ANG_TOL:
            continue
        members = [fs[idx[k]] for k in order]
        taken |= set(idx)
        center = c[0] * u + c[1] * v + level * ax
        res.append(Pattern("circular", members, ax, center=center, diameter=round(2 * mean_r, 3), equal=equal,
                           start_deg=round(float(ang[0]), 3)))
    return res


def _linear(fs, pts, ax, u, v, min_n) -> Pattern | None:
    # direction of spread
    span = pts.max(axis=0) - pts.min(axis=0)
    k = int(np.argmax(span))
    if span[1 - k] > TOL:
        return None  # not on a straight row along X or Y of the view
    order = np.argsort(pts[:, k])
    xs = pts[order, k]
    steps = np.diff(xs)
    if len(xs) < min_n or np.max(np.abs(steps - steps.mean())) > TOL or steps.mean() < TOL:
        return None
    direction = u if k == 0 else v
    return Pattern("linear", [fs[i] for i in order], ax, pitch=round(float(steps.mean()), 3), direction=direction)


def _cluster_1d(vals: list[float], tol: float = 0.05) -> list[float]:
    clusters: list[list[float]] = []
    for x in sorted(vals):
        if clusters and x - clusters[-1][-1] <= tol:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    return [sum(c) / len(c) for c in clusters]


def _rect_grid(fs, pts, ax, min_n: int) -> Pattern | None:
    """Axis-aligned rectangular m x n grid (e.g. 2x3 counterbores or non-square 2x2)
    using the same criteria as inspection.plan._grid (excluding 2x2 squares and
    equal-pitch >=7 grilles which go to SQUARE / SQUARE GRID)."""
    n = len(fs)
    cols = _cluster_1d([float(p[0]) for p in pts])
    rows = _cluster_1d([float(p[1]) for p in pts])
    if len(cols) < 2 or len(rows) < 2 or len(cols) * len(rows) != n:
        return None
    seen = set()
    for x, y in pts:
        i = min(range(len(cols)), key=lambda k: abs(cols[k] - x))
        j = min(range(len(rows)), key=lambda k: abs(rows[k] - y))
        seen.add((i, j))
    if len(seen) != n:
        return None
    sx = [b - a for a, b in zip(cols, cols[1:])]
    sy = [b - a for a, b in zip(rows, rows[1:])]
    if max(sx) - min(sx) > 0.05 or max(sy) - min(sy) > 0.05:
        return None
    px = (cols[-1] - cols[0]) / (len(cols) - 1)
    py = (rows[-1] - rows[0]) / (len(rows) - 1)
    if px < 1.0 or py < 1.0:
        return None
    if len(cols) == 2 and len(rows) == 2 and abs(px - py) <= 0.01:
        return None  # 2x2 square handled via _circular -> 'ON S X S SQUARE' / PCD
    if n >= min_n and abs(px - py) <= TOL:
        return None  # >=7 equal-pitch grille handled by _grid -> 'SQUARE GRID ON P PITCH'
    u, v = _frame(ax)
    # Order so members[0] is min(u), min(v) — matching plan.py 'first of field'
    order = sorted(range(n), key=lambda k: (round(float(pts[k, 0]), 2), round(float(pts[k, 1]), 2)))
    return Pattern("rect_grid", [fs[i] for i in order], ax, pitch=round(px, 3), pitch_y=round(py, 3),
                   direction=u, direction_y=v)


def _grid(fs, pts, ax, min_n: int = 7) -> Pattern | None:
    """A field of identical features at one nearest-neighbour pitch (a vent grille):
    square or staggered at 60 degrees, or a rectangular m x n hole field."""
    n = len(fs)
    if fs[0].kind in (K.slot, K.pocket):
        return None
    # a full m x n rectangle first: the corners of a non-square 2x2 all lie on one circle,
    # so the polygon test below would otherwise hide it (a 2x2 square is left to _circular)
    rect = _rect_grid(fs, pts, ax, min_n)
    if rect is not None:
        return rect
    if n >= 3:
        rs = np.hypot(*(pts - pts.mean(axis=0)).T)
        if float(rs.max() - rs.min()) < TOL:
            return None  # regular polygon on one circle (e.g. 8X bolt circle), never a grid
    if n < min_n:
        return None
    tree = cKDTree(pts)
    dists, _ = tree.query(pts, k=2)
    nn = dists[:, 1]
    pitch = float(np.median(nn))
    if pitch < 1.0:
        return None
    inlier_idx = np.where(np.abs(nn - pitch) <= TOL)[0]
    if len(inlier_idx) < min_n or len(inlier_idx) / n < 0.8:
        return None
    sub_fs = [fs[i] for i in inlier_idx]
    sub_pts = pts[inlier_idx]
    sub_tree = tree if len(inlier_idx) == n else cKDTree(sub_pts)
    if len(inlier_idx) != n:
        sub_dists, _ = sub_tree.query(sub_pts, k=2)
        sub_nn = sub_dists[:, 1]
        pitch = float(np.median(sub_nn))
        if pitch < 1.0 or float(np.max(np.abs(sub_nn - pitch))) > TOL:
            return None
    # every member has at least two neighbours at the pitch (a field, not a scatter)
    nbrs = sub_tree.query_ball_point(sub_pts, r=pitch + TOL)
    hexa = False
    for i, cand in enumerate(nbrs):
        js = [j for j in cand if j != i and abs(float(np.hypot(*(sub_pts[j] - sub_pts[i]))) - pitch) < TOL]
        if len(js) < 2:
            return None
        for a_pos in range(len(js)):
            va = sub_pts[js[a_pos]] - sub_pts[i]
            for b_pos in range(a_pos + 1, len(js)):
                vb = sub_pts[js[b_pos]] - sub_pts[i]
                cosang = float(va @ vb) / (pitch * pitch)
                if abs(cosang - 0.5) < 0.01:
                    hexa = True
    order = np.lexsort((sub_pts[:, 0], sub_pts[:, 1]))
    return Pattern("grid", [sub_fs[i] for i in order], ax, pitch=round(pitch, 3), hexagonal=hexa)
