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
    pitch: float = 0.0  # linear: spacing
    direction: np.ndarray | None = None  # linear: unit direction of the row
    hexagonal: bool = False  # grid: staggered (60 deg) rather than square

    @property
    def ids(self) -> list[str]:
        return [f.id for f in self.members]

    @property
    def count(self) -> int:
        return len(self.members)


def _vec(v) -> np.ndarray:
    return np.array([v.x, v.y, v.z], dtype=float)


def _signature(f: Feature, ax: np.ndarray) -> tuple:
    keep = {k: round(v, 3) for k, v in f.params.items() if k not in ("length",) or f.kind != K.chamfer}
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
        if f.kind in (K.turned_diameter, K.through_hole, K.blind_hole, K.counterbore) or f.params.get("groove"):
            ax = _vec(f.axis)
            out.append((_vec(f.location), ax / (np.linalg.norm(ax) or 1.0)))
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
    # members at one radius about the centre form one circle (16/19 motor patterns
    # split into two 2X circles; a single ring is one circle)
    for rad in sorted({round(float(x), 2) for x in r}):
        idx = [k for k in range(len(fs)) if abs(r[k] - rad) < TOL and k not in taken]
        if len(idx) < 2 or rad < 1.0:
            continue
        sub = pts[idx]
        if np.hypot(*(sub.mean(axis=0) - c)) > TOL and not (real and len(idx) >= 3):
            continue  # this subset alone is not centred: not a circle pattern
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
        res.append(Pattern("circular", members, ax, center=center, diameter=round(2 * rad, 3), equal=equal,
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


def _grid(fs, pts, ax, min_n: int = 7) -> Pattern | None:
    """A field of identical features at one nearest-neighbour pitch (a vent grille):
    square or staggered at 60 degrees."""
    n = len(fs)
    if n < min_n or fs[0].kind in (K.slot, K.pocket):
        return None
    d = np.hypot(pts[:, None, 0] - pts[None, :, 0], pts[:, None, 1] - pts[None, :, 1])
    np.fill_diagonal(d, np.inf)
    nn = d.min(axis=1)
    pitch = float(np.median(nn))
    if pitch < 1.0 or np.max(np.abs(nn - pitch)) > TOL:
        return None
    # every member has at least two neighbours at the pitch (a field, not a scatter)
    if np.min(np.sum(np.abs(d - pitch) < TOL, axis=1)) < 2:
        return None
    hexa = False
    for i in range(n):
        js = np.where(np.abs(d[i] - pitch) < TOL)[0]
        for a_ in js:
            for b_ in js:
                if a_ < b_:
                    va, vb = pts[a_] - pts[i], pts[b_] - pts[i]
                    cosang = float(va @ vb) / (pitch * pitch)
                    if abs(cosang - 0.5) < 0.01:
                        hexa = True
    order = np.lexsort((pts[:, 0], pts[:, 1]))
    return Pattern("grid", [fs[i] for i in order], ax, pitch=round(pitch, 3), hexagonal=hexa)
