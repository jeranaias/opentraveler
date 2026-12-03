"""Interference (ASM-09) and insertion paths (ASM-10) from the real meshes.

ASM-09: after every op, no two installed solids (and no solid with an active fixture) overlap
deeper than ``interference_mm``. Face contact (bonded faces, a part seated in a notch) is fine;
volume overlap is not.

ASM-10: every part an op adds moves in from its staging position along its path (straight down
when the sequence gives none), swept in ``path_step_mm`` increments against what is already in
and the active fixtures. The first place it would pass through a solid is reported.

How the depth is measured (numpy and scipy only, no new dependency): each body is a closed
triangle mesh with surface samples about ``spacing`` apart (its vertices plus area-weighted
points). A sample of body A that lies inside body B (generalized winding number) at a distance d
from B's surface means the solids overlap by at least d there; the depth of a pair is the largest
such d both ways. The resolution is the sample spacing: an overlap thinner than it between two
faces with no vertex or sample inside the other body can be missed. Open meshes are judged as
closed by the winding number (a sheet still reads its inside from its normals) and are noted.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field

import numpy as np

from . import scene as scene_mod
from .model import AssemblyDraft, Clash, Collisions
from .support import (_samples, fixture_key, op_owners, normal_orientation, orientation_matrix,
                      point_triangle_distance)

INTERFERENCE_MM = 0.2
PATH_STEP_MM = 5.0
#: finest sample spacing (mm); coarser for big bodies (MAX_SAMPLES per body in support)
SPACING_MM = 1.5
#: a default (straight-down) path lifts the part this many times its own height (at least MIN_LIFT_MM)
LIFT = 1.2
MIN_LIFT_MM = 50.0
#: meshes up to this many faces get the exact point-to-surface distance (else nearest samples)
EXACT_FACES = 600
#: a point is inside when its winding number is above this (on the surface it is 0.5)
INSIDE = 0.75


@dataclass
class Body:
    key: str
    v: np.ndarray
    f: np.ndarray
    lo: np.ndarray = field(init=False)
    hi: np.ndarray = field(init=False)
    pts: np.ndarray = field(init=False)
    tri: np.ndarray = field(init=False)
    _tree: object = field(default=None, init=False, repr=False)
    _planes: tuple[np.ndarray, np.ndarray] | None = field(default=None, init=False, repr=False)
    _planes_checked: bool = field(default=False, init=False, repr=False)
    pieces: list = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        self.lo, self.hi = self.v.min(axis=0), self.v.max(axis=0)

    def convex_planes(self) -> tuple[np.ndarray, np.ndarray] | None:
        if not self._planes_checked:
            self._planes = _convex_planes(self.v, self.f)
            self._planes_checked = True
        return self._planes

    def sample(self, spacing: float, seed: int) -> None:
        self.pts, self.tri = _samples(self.v, self.f, spacing, seed)
        self.pieces = [self]
        comps = _components(self.f, len(self.v))
        if len(comps) > 1:
            self.pieces = []
            for i, fi in enumerate(comps):
                used = np.unique(self.f[fi])
                remap = np.full(len(self.v), -1)
                remap[used] = np.arange(len(used))
                p = Body(f"{self.key}#{i}", self.v[used], remap[self.f[fi]])
                p.pts, p.tri = _samples(p.v, p.f, spacing, seed * 100 + i)
                p.pieces = [p]
                self.pieces.append(p)

    @property
    def tree(self):
        if self._tree is None:
            from scipy.spatial import cKDTree

            self._tree = cKDTree(self.pts)
        return self._tree


def _components(f: np.ndarray, nv: int) -> list[np.ndarray]:
    """Face index lists of the connected pieces of a mesh (shared vertices)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    if len(f) == 0:
        return []
    rows = np.concatenate([f[:, 0], f[:, 1], f[:, 2]])
    cols = np.concatenate([f[:, 1], f[:, 2], f[:, 0]])
    g = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(nv, nv))
    n, lab = connected_components(g, directed=False)
    if n <= 1:
        return [np.arange(len(f))]
    fl = lab[f[:, 0]]
    return [np.nonzero(fl == k)[0] for k in np.unique(fl)]


def _convex_planes(v: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """For a closed, outward-oriented convex polyhedron, return deduplicated outward unit face
    normals and plane offsets ``(N, D)`` such that ``x`` is inside iff ``x @ N.T < D``.
    Returns None for non-convex, open, inverted, or very large meshes."""
    if len(f) < 4 or len(f) > 512 or len(v) < 4:
        return None
    # Verify closed manifold (every directed edge matched by its opposite)
    e0 = np.concatenate([f[:, 0], f[:, 1], f[:, 2]])
    e1 = np.concatenate([f[:, 1], f[:, 2], f[:, 0]])
    nv = len(v)
    fwd = np.sort(e0.astype(np.int64) * nv + e1.astype(np.int64))
    rev = np.sort(e1.astype(np.int64) * nv + e0.astype(np.int64))
    if not np.array_equal(fwd, rev):
        return None
    v0, v1, v2 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    if float(np.einsum("ij,ij->i", v0, np.cross(v1, v2)).sum()) <= 1e-6:
        return None
    fn = np.cross(v1 - v0, v2 - v0)
    ln = np.linalg.norm(fn, axis=1)
    if np.any(ln < 1e-9):
        return None
    fn = fn / ln[:, None]
    d = np.einsum("ij,ij->i", fn, v0)
    if float((v @ fn.T - d[None, :]).max()) > 1e-3:
        return None
    # Deduplicate coplanar face planes
    keep_n: list[np.ndarray] = []
    keep_d: list[float] = []
    for n_i, d_i in zip(fn, d):
        dup = False
        for kn, kd in zip(keep_n, keep_d):
            if float(n_i @ kn) > 0.9999 and abs(float(d_i) - kd) < 1e-3:
                dup = True
                break
        if not dup:
            keep_n.append(n_i)
            keep_d.append(float(d_i))
    return np.asarray(keep_n, float), np.asarray(keep_d, float)


def winding(p: np.ndarray, v: np.ndarray, f: np.ndarray) -> np.ndarray:
    """Generalized winding number of each point (about 1 inside a closed mesh, 0 outside)."""
    if len(p) == 0 or len(f) == 0:
        return np.zeros(len(p))
    out = np.zeros(len(p))
    a0, b0, c0 = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    chunk = max(1, int(4e6 // max(1, len(f))))
    for s in range(0, len(p), chunk):
        q = p[s:s + chunk, None, :]
        a, b, c = a0[None] - q, b0[None] - q, c0[None] - q
        la = np.sqrt(np.einsum("ijk,ijk->ij", a, a))
        lb = np.sqrt(np.einsum("ijk,ijk->ij", b, b))
        lc = np.sqrt(np.einsum("ijk,ijk->ij", c, c))
        det = (a[..., 0] * (b[..., 1] * c[..., 2] - b[..., 2] * c[..., 1])
               + a[..., 1] * (b[..., 2] * c[..., 0] - b[..., 0] * c[..., 2])
               + a[..., 2] * (b[..., 0] * c[..., 1] - b[..., 1] * c[..., 0]))
        den = (la * lb * lc + np.einsum("ijk,ijk->ij", a, b) * lc + np.einsum("ijk,ijk->ij", b, c) * la
               + np.einsum("ijk,ijk->ij", c, a) * lb)
        out[s:s + chunk] = np.arctan2(det, den).sum(axis=1) / (2 * math.pi)
    return out


def surface_distance(p: np.ndarray, b: Body) -> np.ndarray:
    """Distance from each point to body b's surface (exact against the faces of its nearest samples)."""
    if len(p) == 0:
        return np.zeros(0)
    if len(b.f) <= EXACT_FACES:  # small mesh: exact, against every face
        best = np.full(len(p), np.inf)
        a0, b0, c0 = b.v[b.f[:, 0]], b.v[b.f[:, 1]], b.v[b.f[:, 2]]
        chunk = max(1, int(2e6 // len(b.f)))
        for s in range(0, len(p), chunk):
            q = p[s:s + chunk]
            n, m = len(q), len(b.f)
            dd = point_triangle_distance(np.repeat(q, m, axis=0), np.tile(a0, (n, 1)), np.tile(b0, (n, 1)),
                                         np.tile(c0, (n, 1))).reshape(n, m)
            best[s:s + chunk] = dd.min(axis=1)
        return best
    k = min(8, len(b.pts))
    _, j = b.tree.query(p, k=k)
    if k == 1:
        j = j[:, None]
    best = np.full(len(p), np.inf)
    for col in range(k):
        fi = b.tri[j[:, col]]
        has = fi >= 0
        if has.any():
            t = b.f[fi[has]]
            dd = point_triangle_distance(p[has], b.v[t[:, 0]], b.v[t[:, 1]], b.v[t[:, 2]])
            best[has] = np.minimum(best[has], dd)
        if (~has).any():
            best[~has] = np.minimum(best[~has], np.linalg.norm(p[~has] - b.pts[j[~has, col]], axis=1))
    return best


def _inside_depth(p: np.ndarray, b: Body, tol: float) -> tuple[float, np.ndarray | None]:
    """The deepest of the points p inside body b (deeper than tol), and where."""
    m = np.all((p > b.lo + tol) & (p < b.hi - tol), axis=1)
    if not m.any():
        return 0.0, None
    q = p[m]
    planes = b.convex_planes()
    if planes is not None:
        pn, pd = planes
        depth = (pd[None, :] - q @ pn.T).min(axis=1)
        i = int(np.argmax(depth))
        if depth[i] > tol:
            return float(depth[i]), q[i]
        return 0.0, None
    # Non-convex piece: every sample in b.pts lies on b's surface, so exact_dist <= nn1;
    # any point with nn1 <= tol cannot be deeper than tol.
    nn, _ = b.tree.query(q, k=1)
    cand = nn > tol
    if not cand.any():
        return 0.0, None
    q = q[cand]
    inside = winding(q, b.v, b.f) > INSIDE
    if not inside.any():
        return 0.0, None
    q_in = q[inside]
    d = surface_distance(q_in, b)
    i = int(np.argmax(d))
    if d[i] > tol:
        return float(d[i]), q_in[i]
    return 0.0, None


def overlap(a: Body, b: Body, tol: float, shift: np.ndarray | None = None) -> tuple[float, np.ndarray | None]:
    """How deep body a (moved by ``shift``) and body b overlap: (depth mm, a point) or (0, None).
    Each body is judged by its pieces (a set of two wheels is two solids), with tight boxes."""
    s = np.zeros(3) if shift is None else shift
    if np.any(a.lo + s > b.hi - tol) or np.any(b.lo > a.hi + s - tol):
        return 0.0, None
    best: tuple[float, np.ndarray | None] = (0.0, None)
    for pa in a.pieces:
        for pb in b.pieces:
            r = _overlap1(pa, pb, tol, s)
            if r[0] > best[0]:
                best = r
    return best


def _overlap1(a: Body, b: Body, tol: float, s: np.ndarray) -> tuple[float, np.ndarray | None]:
    if np.any(a.lo + s > b.hi - tol) or np.any(b.lo > a.hi + s - tol):
        return 0.0, None
    d1, p1 = _inside_depth(a.pts + s, b, tol)
    d2, p2 = _inside_depth(b.pts - s, a, tol)  # b's samples inside a, in a's own frame
    if d1 >= d2:
        return d1, p1
    return d2, (p2 + s if p2 is not None else None)


def collisions_key(d: AssemblyDraft, contacts_key: str) -> str:
    body = {"c": contacts_key, "t": d.tolerances, "w": d.allow_overlap,
            "o": [(o.seq, [c.line for c in o.consumes], o.fixtures, o.orientation, o.paths, o.move_with)
                  for o in d.ordered_ops()],
            "v": 2}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _bodies(d: AssemblyDraft, meshes: dict) -> tuple[dict[str, Body], list[str]]:
    bom = d.mbom
    out: dict[str, Body] = {}
    unchecked: list[str] = []
    for inst in scene_mod.instances(bom):
        m = meshes.get(inst.item)
        if m is None or len(m.v) == 0 or len(m.f) == 0:
            unchecked.append(inst.id)
            continue
        t = m.transformed(inst.matrix)
        out[inst.id] = Body(inst.id, np.asarray(t.v, float), np.asarray(t.f, int))
    for pn, it in bom.items.items():
        if it.kind != "fixture" or it.placement is None:
            continue
        m = meshes.get(pn) if it.mesh else None
        if m is None and it.box_mm:
            from .support import _box_mesh

            m = _box_mesh(it.box_mm)
        if m is None or len(m.v) == 0:
            continue
        t = m.transformed(it.placement)
        out[fixture_key(pn)] = Body(fixture_key(pn), np.asarray(t.v, float), np.asarray(t.f, int))
    return out, unchecked


def _allowed(d: AssemblyDraft, a: str, b: str) -> str | None:
    """The allow_overlap reason for this pair (refs match a part number, line id or fixture)."""
    bom = d.mbom

    def names(key: str) -> set[str]:
        if key.startswith("fx:"):
            return {key[3:].lower()}
        out = set()
        for lid in key.split("/"):
            ln = bom.line(lid)
            out.add(lid.lower())
            if ln is not None:
                out.add(ln.child.lower())
        return out

    na, nb = names(a), names(b)
    for w in d.allow_overlap:
        x, y = w["a"].lower(), w["b"].lower()
        if (x in na and y in nb) or (x in nb and y in na):
            return w["reason"]
    return None


def default_path(body_lo: np.ndarray, body_hi: np.ndarray, R: np.ndarray) -> list[list[float]]:
    """Straight down: staged above its place by LIFT x its height (world frame)."""
    corners = np.array([[x, y, z] for x in (body_lo[0], body_hi[0]) for y in (body_lo[1], body_hi[1])
                        for z in (body_lo[2], body_hi[2])])
    h = float(np.ptp(corners @ R[2]))
    return [[0.0, 0.0, round(max(MIN_LIFT_MM, LIFT * h), 1)], [0.0, 0.0, 0.0]]


def _stations(path_world: list[list[float]], R: np.ndarray, step: float) -> list[tuple[float, np.ndarray]]:
    """(share of the move done, product-frame offset) every ``step`` mm from staging, not the end."""
    pts = [R.T @ np.asarray(p, float) for p in path_world]
    seg = [float(np.linalg.norm(pts[i + 1] - pts[i])) for i in range(len(pts) - 1)]
    total = sum(seg)
    if total <= 0:
        return []
    out = []
    done = 0.0
    for i, L in enumerate(seg):
        n = max(1, int(math.ceil(L / step)))
        for k in range(n):
            t = k / n
            out.append(((done + t * L) / total, pts[i] + t * (pts[i + 1] - pts[i])))
        done += L
    return out


def analyse(d: AssemblyDraft, meshes: dict, contacts_key: str = "") -> Collisions:
    tol = float(d.tolerances.get("interference_mm", INTERFERENCE_MM))
    step = float(d.tolerances.get("path_step_mm", PATH_STEP_MM))
    clear = float(d.tolerances.get("path_clearance_mm", 0.0))
    out = Collisions(key=collisions_key(d, contacts_key), tol_mm=tol, step_mm=step)
    bodies, out.unchecked = _bodies(d, meshes)
    if not bodies:
        return out
    lo = np.min([b.lo for b in bodies.values()], axis=0)
    hi = np.max([b.hi for b in bodies.values()], axis=0)
    spacing = float(np.clip(np.max(hi - lo) / 400.0, SPACING_MM, 10.0))
    for i, k in enumerate(sorted(bodies)):
        bodies[k].sample(spacing, seed=i + 1)
    under: dict[str, list[str]] = {}  # line id -> body keys under it
    for k in bodies:
        if not k.startswith("fx:"):
            for lid in k.split("/"):
                under.setdefault(lid, []).append(k)
    owners = op_owners(d)
    installed: dict[str, list[str]] = {}
    active: dict[str, list[str]] = {}
    orient: dict[str, str] = {}
    seen_pairs: set[tuple[str, str]] = set()
    for op in d.ordered_ops():
        ctx = owners[op.seq]
        try:
            name = normal_orientation(op.orientation) or orient.get(ctx, "upright")
        except ValueError:
            name = orient.get(ctx, "upright")
        orient[ctx] = name
        R = orientation_matrix(name)
        if op.fixtures:
            active[ctx] = list(op.fixtures)
        fx = [fixture_key(f) for f in active.get(ctx, []) if fixture_key(f) in bodies]
        have = installed.setdefault(ctx, [])
        used_paths: dict[str, list[list[float]]] = {}
        placed_now: list[str] = []
        groups: dict[str, list[str]] = {}  # leader line -> lines moving with it
        for c in op.consumes:
            groups.setdefault(op.move_with.get(c.line, c.line), []).append(c.line)
        for lead, lines in groups.items():
            keys = [k for ln in lines for k in under.get(ln, []) if k not in have and k not in placed_now]
            if not keys:
                continue
            given = op.paths.get(lead)
            blo = np.min([bodies[k].lo for k in keys], axis=0)
            bhi = np.max([bodies[k].hi for k in keys], axis=0)
            path = given or default_path(blo, bhi, R)
            for ln in lines:
                used_paths[ln] = path
            obstacles = fx + have + placed_now
            pts_prod = np.asarray([R.T @ np.asarray(p, float) for p in path], float)
            s_lo = blo + pts_prod.min(axis=0) - (tol + clear)
            s_hi = bhi + pts_prod.max(axis=0) + (tol + clear)
            near_obs = [o for o in obstacles
                        if not (np.any(bodies[o].hi < s_lo) or np.any(bodies[o].lo > s_hi))]
            hit = None
            if near_obs:
                for frac, off in _stations(path, R, step):
                    for k in keys:
                        for o in near_obs:
                            if _allowed(d, k, o):
                                continue
                            dep, at = overlap(bodies[k], bodies[o], tol + clear, shift=off)
                            if dep > 0:
                                hit = (frac, k, o, dep, at)
                                break
                        if hit:
                            break
                    if hit:
                        break
            if hit:
                frac, k, o, dep, at = hit
                out.clashes.append(Clash(kind="path", op=op.seq, a=lead, b=o, depth_mm=round(dep, 2),
                                         at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                                         fraction=round(frac, 3), default_path=not given))
            placed_now += keys
        # what is in after the op: new bodies against everything, and newly active fixtures
        new = placed_now
        for i, k in enumerate(new):
            for o in fx + have + new[i + 1:]:
                pair = tuple(sorted((k, o)))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                dep, at = overlap(bodies[k], bodies[o], tol)
                if dep > 0:
                    out.clashes.append(Clash(kind="interference", op=op.seq, a=k, b=o, depth_mm=round(dep, 2),
                                             at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                                             allowed=_allowed(d, k, o)))
        for f in fx:
            for k in have:
                pair = tuple(sorted((k, f)))
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                dep, at = overlap(bodies[k], bodies[f], tol)
                if dep > 0:
                    out.clashes.append(Clash(kind="interference", op=op.seq, a=k, b=f, depth_mm=round(dep, 2),
                                             at=tuple(round(float(x), 1) for x in at) if at is not None else None,
                                             allowed=_allowed(d, k, f)))
        have += new
        # a sub-assembly consumed here brings its own installed bodies into this context
        for c in op.consumes:
            for sub_ctx, keys in list(installed.items()):
                if sub_ctx != ctx and any(c.line in k.split("/") for k in keys):
                    have += [k for k in keys if k not in have]
        if used_paths:
            out.paths[str(op.seq)] = used_paths
    return out


# ---------------------------------------------------------------- the checks


def _label(d: AssemblyDraft, key: str) -> str:
    from .support import _label as lab

    if key.startswith("fx:"):
        return lab(d.mbom, key)
    return lab(d.mbom, key.split("/")[-1])


def path_question(d: AssemblyDraft, c: Clash) -> str:
    """'Stringer S3 can't be lowered in: it hits rib R4 at 60 % of the move; ...'"""
    op = d.op(c.op)
    path = (op.paths.get(c.a) if op else None)
    verb = "lowered in"
    if path and len(path) >= 2:
        v = np.asarray(path[-1]) - np.asarray(path[0])
        n = float(np.linalg.norm(v))
        if n > 0:
            v = v / n
            verb = ("lowered in" if v[2] < -0.7 else "lifted in" if v[2] > 0.7 else "slid in")
    what, hit = _label(d, c.a), _label(d, c.b)
    later = [o.seq for o in d.ordered_ops() if o.seq <= c.op and any(
        x.line in c.b.split("/") for x in o.consumes)]
    fix = (f"insert it before {hit} (op {later[0]})" if later and not c.b.startswith("fx:")
           else f"move {hit} out of the way first")
    pct = round((c.fraction or 0) * 100)
    head = (f"{what} can't be {verb} at op {c.op}: it hits {hit} at {pct} % of the move "
            f"({c.depth_mm:g} mm overlap)")
    if c.default_path:
        return head + f"; the sequence gives no approach, so it was lowered straight down: give its approach " \
                      f"(another direction or waypoints) or {fix}"
    return head + f"; {fix}, or bring it in another way (another direction or waypoints)"


def interference_text(d: AssemblyDraft, c: Clash) -> str:
    return (f"{_label(d, c.a)} and {_label(d, c.b)} overlap by {c.depth_mm:g} mm after op {c.op}"
            + (f" (allowed: {c.allowed})" if c.allowed else ""))


# ---------------------------------------------------------------- the step player


SIDES = {"front": [0, -1, 0.45], "back": [0, 1, 0.45], "left": [-1, 0, 0.45], "right": [1, 0, 0.45],
         "top": [0.05, -0.1, 1]}


def scene_steps(d: AssemblyDraft) -> dict[str, dict]:
    """Per op, for the step player: the path each new part moves in on (world frame: the op's
    orientation, +Z up), how it is located, the method statement, the camera side and the clashes
    (red: the player shows a part stopping where it hits, never passing through)."""
    out: dict[str, dict] = {}
    used = d.collisions.paths if d.collisions else {}
    for op in d.ordered_ops():
        s = str(op.seq)
        paths = {k: v for k, v in (used.get(s) or {}).items()}
        paths.update(op.paths)
        sug_paths = sorted({x.line for x in d.suggestions if x.status == "suggested" and x.kind == "path"
                            and x.op == op.seq and x.line})
        sug_locs = sorted({x.line for x in d.suggestions if x.status == "suggested" and x.kind == "locate"
                           and x.op == op.seq and x.line})
        cam = None
        if op.camera:
            side = op.camera.get("side")
            cam = SIDES.get(str(side).lower()) if side else op.camera.get("from")
        clashes = []
        for c in (d.collisions.clashes if d.collisions else []):
            if c.op != op.seq:
                continue
            text = path_question(d, c) if c.kind == "path" else interference_text(d, c)
            clashes.append({"kind": c.kind, "a": c.a, "b": c.b, "depth_mm": c.depth_mm, "fraction": c.fraction,
                            "at": c.at, "allowed": c.allowed, "text": text})
        out[s] = {"paths": paths, "given": sorted(op.paths), "suggested_paths": sug_paths,
                  "suggested_locates": sug_locs,
                  "locate": {k: {"method": v.method, "text": v.sentence(), "by": v.by, "at_mm": v.at_mm}
                             for k, v in op.locate.items()},
                  "method": [list(r) for r in (op.method.rows() if op.method else [])],
                  "camera": cam, "clashes": clashes}
    return out
