"""Physical support: a part may only be added where something already holds it.

ASM-08: every body an op adds (a part, or a built sub-assembly as one body) must touch,
within the contact tolerance, a body already installed in the same assembly, or a fixture
or build surface active at that op, and the touch must hold it against gravity in the op's
orientation (a part that only touches something above it would fall). After every op the
work must rest on an active fixture or build surface. A person can confirm a part is held
(clamp, tape, hand) until it is fixed. A step can declare that a part is fixed to another by
hardware the model does not show (standoffs, a bracket, rails): that counts as support when
the mount is already in and within MOUNT_GAP_MM of the part.

Contacts come from the placed meshes: surface samples of every body, compared with a k-d
tree, then the exact distance from each nearby sample to the other body's faces. Two bodies
touch when some point of one is within the tolerance of the other's surface (or inside
it: a tab in a slot). The check is about what holds what, not about fit. Fixtures with a placement take part like parts (their mesh, or a
block of ``box_mm``); a fixture without a placement is taken to hold every part of the ops
that list it.

Orientation: the product frame has +Z up when the assembly is upright. An op may set
``orientation``: upright, inverted (rolled 180 degrees about X), or ``<axis>_up`` naming the
product axis that points up (x_up, -x_up, y_up, -y_up, z_up, -z_up). An op without one keeps
the previous op's (per assembly). Gravity is world -Z.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
from dataclasses import dataclass, field

import numpy as np

from . import scene as scene_mod
from .model import AssemblyDraft, Bom, CheckResult, Contact, Contacts

#: contact tolerance (mm) on top of the sample spacing
TOL_MM = 1.5
#: most surface samples per body
MAX_SAMPLES = 20000
#: a declared mount (hardware the model does not show) must be at most this far away (mm)
MOUNT_GAP_MM = 120.0

ORIENTATIONS: dict[str, np.ndarray] = {}


def _rx(deg: float) -> np.ndarray:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], dtype=float)


def _ry(deg: float) -> np.ndarray:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], dtype=float)


ORIENTATIONS.update({
    "upright": np.eye(3), "z_up": np.eye(3), "inverted": _rx(180), "-z_up": _rx(180),
    "x_up": _ry(-90), "-x_up": _ry(90), "y_up": _rx(90), "-y_up": _rx(-90),
})
ORIENTATION_LABEL = {"upright": "Upright", "z_up": "Upright", "inverted": "Inverted", "-z_up": "Inverted",
                     "x_up": "On end (+X up)", "-x_up": "On end (-X up)", "y_up": "On its side (+Y up)",
                     "-y_up": "On its side (-Y up)"}


def orientation_matrix(name: str | None) -> np.ndarray:
    """Product frame -> shop frame rotation for an orientation name (ValueError if unknown)."""
    key = (name or "upright").strip().lower().replace(" ", "_")
    if key not in ORIENTATIONS:
        raise ValueError(f"orientation {name!r} is not one of {', '.join(sorted(ORIENTATIONS))}")
    return ORIENTATIONS[key]


def normal_orientation(name: str | None) -> str | None:
    if name is None or not str(name).strip():
        return None
    key = str(name).strip().lower().replace(" ", "_")
    orientation_matrix(key)
    return {"z_up": "upright", "-z_up": "inverted"}.get(key, key)


# ---------------------------------------------------------------- bodies and contacts

def fixture_key(pn: str) -> str:
    return f"fx:{pn}"


def _fixture_pn(name: object) -> str:
    """Bare part number of a fixture reference: ``"fx:JIG"`` and ``"JIG"`` name the same fixture.

    ``op.fixtures`` and ``op.fixtures_after_insert`` may carry either spelling. Normalising once
    here keeps the before/after set diffing from double-counting a fixture under two string
    representations, and keeps ``fixture_key()`` from building a doubly-prefixed ``"fx:fx:JIG"``
    body key that would never match a placed fixture.
    """
    s = str(name).strip()
    return s[3:] if s.startswith("fx:") else s


def _mesh_content_digest(
    d: AssemblyDraft,
    meshes: dict | None = None,
    meshes_dir: Path | str | None = None,
) -> dict[str, str]:
    digests: dict[str, str] = {}
    bom = d.mbom
    if meshes is not None:
        for pn, m in sorted(meshes.items()):
            if m is None or not hasattr(m, "v") or not hasattr(m, "f"):
                continue
            h = hashlib.sha256()
            v_arr = np.ascontiguousarray(m.v, dtype=np.float64)
            f_arr = np.ascontiguousarray(m.f, dtype=np.int64)
            h.update(f"{len(v_arr)}:{len(f_arr)}:".encode("ascii"))
            h.update(v_arr.tobytes())
            h.update(f_arr.tobytes())
            digests[pn] = h.hexdigest()[:16]
    elif meshes_dir is not None:
        mdir = Path(meshes_dir)
        for pn, it in sorted(bom.items.items()):
            if not it.mesh:
                continue
            mp = mdir / Path(it.mesh).name
            if mp.is_file():
                h = hashlib.sha256()
                h.update(mp.read_bytes())
                digests[pn] = f"{mp.stat().st_size}:{h.hexdigest()[:16]}"
    return digests


def contacts_key(
    d: AssemblyDraft,
    meshes: dict | None = None,
    meshes_dir: Path | str | None = None,
) -> str:
    """Changes when a placement, a mesh (filename or content when provided) or a fixture placement changes."""
    bom = d.mbom
    body: dict[str, object] = {
        "i": [(i.id, i.item, [round(x, 4) for x in i.matrix], bom.items[i.item].mesh)
              for i in scene_mod.instances(bom)],
        "f": [(pn, it.placement, it.box_mm, it.mesh) for pn, it in sorted(bom.items.items())
              if it.kind == "fixture"],
        "t": TOL_MM,
        "v": 2,
    }
    if meshes is not None or meshes_dir is not None:
        body["md"] = sorted(_mesh_content_digest(d, meshes=meshes, meshes_dir=meshes_dir).items())
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _box_mesh(size: tuple[float, float, float]):
    from . import mesh as mesh_mod

    return mesh_mod.box(size[0], size[1], size[2], center=(0.0, 0.0, size[2] / 2))


def _samples(v: np.ndarray, f: np.ndarray, spacing: float, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Vertices plus area-weighted surface samples about ``spacing`` apart, and for each the
    index of a face it lies on (for the exact distance)."""
    if len(f) == 0:
        return v, np.full(len(v), -1)
    vt = np.full(len(v), -1)
    for k in range(3):
        vt[f[:, k]] = np.arange(len(f))
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    area = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    total = float(area.sum())
    if total <= 0:
        return v, vt
    s = max(spacing, math.sqrt(total / MAX_SAMPLES))
    n = np.floor(area / (s * s)).astype(int)
    frac = area / (s * s) - n
    rng = np.random.default_rng(seed)
    n += (rng.random(len(n)) < frac).astype(int)
    idx = np.repeat(np.arange(len(f)), n)
    if len(idx) == 0:
        return v, vt
    r1, r2 = rng.random(len(idx)), rng.random(len(idx))
    flip = r1 + r2 > 1
    r1[flip], r2[flip] = 1 - r1[flip], 1 - r2[flip]
    pts = a[idx] + r1[:, None] * (b[idx] - a[idx]) + r2[:, None] * (c[idx] - a[idx])
    return np.vstack([v, pts]), np.concatenate([vt, idx])


def point_triangle_distance(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Distance from each point to its triangle (all arrays (n, 3)); Ericson's closest point."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = np.einsum("ij,ij->i", ab, ap), np.einsum("ij,ij->i", ac, ap)
    bp = p - b
    d3, d4 = np.einsum("ij,ij->i", ab, bp), np.einsum("ij,ij->i", ac, bp)
    cp = p - c
    d5, d6 = np.einsum("ij,ij->i", ab, cp), np.einsum("ij,ij->i", ac, cp)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    q = np.empty_like(p)
    done = np.zeros(len(p), dtype=bool)

    def put(mask, val):
        m = mask & ~done
        q[m] = val[m]
        done[m] = True

    put((d1 <= 0) & (d2 <= 0), a)
    put((d3 >= 0) & (d4 <= d3), b)
    with np.errstate(divide="ignore", invalid="ignore"):
        v = d1 / (d1 - d3)
        put((vc <= 0) & (d1 >= 0) & (d3 <= 0), a + v[:, None] * ab)
        put((d6 >= 0) & (d5 <= d6), c)
        w = d2 / (d2 - d6)
        put((vb <= 0) & (d2 >= 0) & (d6 <= 0), a + w[:, None] * ac)
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        put((va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0), b + w[:, None] * (c - b))
        den = va + vb + vc
        v, w = vb / den, vc / den
        rest = a + v[:, None] * ab + w[:, None] * ac
    put(np.ones(len(p), dtype=bool), rest)
    return np.linalg.norm(p - q, axis=1)


def _near(pa: np.ndarray, vb: np.ndarray, fb: np.ndarray, sb: np.ndarray, tb: np.ndarray, reach: float,
          tol: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Points of pa within tol of body b's surface (exact, against the faces of the nearest
    samples of b), their distances, the matched face index on body b, and the boolean hit mask
    into pa."""
    from scipy.spatial import cKDTree

    k = min(6, len(sb))
    dist, j = cKDTree(sb).query(pa, k=k, distance_upper_bound=reach)
    if k == 1:
        dist, j = dist[:, None], j[:, None]
    cand = np.isfinite(dist[:, 0])
    if not cand.any():
        return pa[:0], dist[:0, 0], np.zeros(0, dtype=np.int64), np.zeros(len(pa), dtype=bool)
    best = np.full(len(pa), np.inf)
    best_fi = np.full(len(pa), -1, dtype=np.int64)
    for col in range(k):
        ok = cand & np.isfinite(dist[:, col])
        if not ok.any():
            continue
        fi = tb[j[ok, col]]
        has = fi >= 0
        idx = np.nonzero(ok)[0]
        dd = np.full(len(idx), np.inf)
        if has.any():
            tri = fb[fi[has]]
            dd[has] = point_triangle_distance(pa[idx[has]], vb[tri[:, 0]], vb[tri[:, 1]], vb[tri[:, 2]])
        dd[~has] = dist[ok, col][~has]
        better = dd < best[idx]
        if better.any():
            win = idx[better]
            best[win] = dd[better]
            best_fi[win] = fi[better]
    hit = best <= tol
    return pa[hit], best[hit], best_fi[hit], hit


def _face_normals(v: np.ndarray, f: np.ndarray) -> np.ndarray:
    """Outward unit normal per triangle (m, 3)."""
    if len(f) == 0:
        return np.zeros((0, 3))
    n = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    return n / np.where(ln == 0, 1.0, ln)


def _cluster_normals(normals: np.ndarray, max_out: int = 8) -> list[tuple[float, float, float]]:
    """Distinct unit face normals clustered within ~18 deg, strongest (most hits) first."""
    arr = np.asarray(normals, dtype=np.float64)
    if len(arr) == 0:
        return []
    norms = np.linalg.norm(arr, axis=1)
    valid = norms >= 1e-6
    if not valid.any():
        return []
    rem = arr[valid] / norms[valid, None]
    clusters: list[tuple[np.ndarray, int]] = []
    while len(rem) > 0:
        seed = rem[0]
        mask = (rem @ seed) >= 0.95
        grp = rem[mask]
        vec = grp.sum(axis=0)
        ln = float(np.linalg.norm(vec))
        if ln > 1e-12:
            clusters.append((vec / ln, int(len(grp))))
        rem = rem[~mask]
    clusters.sort(key=lambda c: -c[1])
    return [
        (round(float(u[0]), 3), round(float(u[1]), 3), round(float(u[2]), 3))
        for u, _ in clusters[:max_out]
    ]


def compute_contacts(d: AssemblyDraft, meshes: dict, tol_mm: float = TOL_MM) -> Contacts:
    """Contacts between every placed body: instances with a mesh, and fixtures with a placement
    (mesh or ``box_mm``). ``meshes``: part number -> mfgr.assembly.mesh.Mesh (item frame)."""
    bom = d.mbom
    bodies: dict[str, tuple[np.ndarray, np.ndarray]] = {}  # key -> (vertices, faces) product frame
    from . import mesh as mesh_mod

    for inst in scene_mod.instances(bom):
        m = meshes.get(inst.item)
        if m is None or len(m.v) == 0:
            continue
        t = mesh_mod.orient_outward(m.transformed(inst.matrix))
        bodies[inst.id] = (t.v, t.f)
    for pn, it in bom.items.items():
        if it.kind != "fixture" or it.placement is None:
            continue
        m = meshes.get(pn) if it.mesh else None
        if m is None and it.box_mm:
            m = _box_mesh(it.box_mm)
        if m is None or len(m.v) == 0:
            continue
        t = mesh_mod.orient_outward(m.transformed(it.placement))
        bodies[fixture_key(pn)] = (t.v, t.f)
    out = Contacts(key=contacts_key(d), tol_mm=tol_mm)
    if not bodies:
        return out
    lo_all = np.min([v.min(axis=0) for v, _ in bodies.values()], axis=0)
    hi_all = np.max([v.max(axis=0) for v, _ in bodies.values()], axis=0)
    spacing = float(np.clip(np.max(hi_all - lo_all) / 300.0, 2.0, 20.0))
    keys = sorted(bodies)
    pts, tris, boxes, fnorms = {}, {}, {}, {}
    for i, k in enumerate(keys):
        v, f = bodies[k]
        pts[k], tris[k] = _samples(v, f, spacing, seed=i + 1)
        boxes[k] = (v.min(axis=0), v.max(axis=0))
        fnorms[k] = _face_normals(v, f)
        out.boxes[k] = (tuple(float(x) for x in boxes[k][0]), tuple(float(x) for x in boxes[k][1]))
    for i, a in enumerate(keys):
        alo, ahi = boxes[a]
        for b in keys[i + 1:]:
            if a.startswith("fx:") and b.startswith("fx:"):
                continue
            blo, bhi = boxes[b]
            if np.any(alo > bhi + tol_mm) or np.any(blo > ahi + tol_mm):
                continue
            near, gaps = [], []
            opp_normals: dict[str, list[np.ndarray]] = {a: [], b: []}
            raw_normals: dict[str, list[np.ndarray]] = {a: [], b: []}
            for x, y, ylo, yhi in ((a, b, blo, bhi), (b, a, alo, ahi)):
                inbox = np.all((pts[x] >= ylo - tol_mm) & (pts[x] <= yhi + tol_mm), axis=1)
                py = np.all((pts[y] >= np.minimum(alo, blo) - spacing * 4) & (pts[y] <= np.maximum(ahi, bhi)
                                                                                + spacing * 4), axis=1)
                if not inbox.any() or not py.any():
                    continue
                vy, fy = bodies[y]
                reach = tol_mm + 2.5 * max(spacing, _spacing_of(pts[y], tris[y], vy, fy))
                p, dd, fi_y, hit_mask = _near(pts[x][inbox], vy, fy, pts[y][py], tris[y][py], reach, tol_mm)
                if len(p):
                    near.append(p)
                    gaps.append(float(dd.min()))
                    # Use interior face samples (not corner vertices shared by 3 orthogonal faces)
                    # and keep genuinely opposing mating face normals (n_x · n_y <= -0.5)
                    inbox_idx = np.nonzero(inbox)[0][hit_mask]
                    is_interior = inbox_idx >= len(bodies[x][0])
                    fi_x = tris[x][inbox_idx]
                    valid = is_interior & (fi_x >= 0) & (fi_y >= 0)
                    if valid.any():
                        nx_v = fnorms[x][fi_x[valid]]
                        ny_v = fnorms[y][fi_y[valid]]
                        dots = np.einsum("ij,ij->i", nx_v, ny_v)
                        opp = dots <= -0.5
                        if opp.any():
                            opp_normals[x].append(nx_v[opp])
                            opp_normals[y].append(ny_v[opp])
                    valid_y = fi_y >= 0
                    if valid_y.any():
                        raw_normals[y].append(fnorms[y][fi_y[valid_y]])
            if not near:
                continue
            allp = np.vstack(near)
            na_src = opp_normals[a] or raw_normals[a]
            nb_src = opp_normals[b] or raw_normals[b]
            na = _cluster_normals(np.vstack(na_src)) if na_src else []
            nb = _cluster_normals(np.vstack(nb_src)) if nb_src else []
            out.pairs.append(Contact(a=a, b=b, gap_mm=round(min(gaps), 2),
                                     patch=(tuple(round(float(x), 2) for x in allp.min(axis=0)),
                                            tuple(round(float(x), 2) for x in allp.max(axis=0))),
                                     normals_a=na, normals_b=nb))
    return out


def _spacing_of(p: np.ndarray, t: np.ndarray, v: np.ndarray, f: np.ndarray) -> float:
    """The sample spacing a body was sampled at (its area over its samples)."""
    if len(f) == 0 or len(p) == 0:
        return 0.0
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    area = float(0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1).sum())
    return math.sqrt(area / max(1, len(p) - len(v)))


# ---------------------------------------------------------------- the analysis

#: op kinds that belong to the preceding sub-assembly at a sub-assembly boundary
POST_OP_KINDS: frozenset[str] = frozenset({"cure", "test", "inspect", "flip"})
#: whole-word title cues for post-op teardown / cleanup / inspection belonging to the preceding sub-assembly
_POST_OP_WORDS: tuple[str, ...] = (
    "remove", "strip", "demould", "demold", "unclamp", "release", "teardown",
    "clean", "deburr", "trim", "inspect", "weigh", "cure", "flip",
)
_SETUP_OP_WORDS: tuple[str, ...] = ("setup", "stage", "staging")


def op_cure_min(op) -> float:
    """Effective cure duration (min) on an op from unattended_cure_min, kind=='cure' fixed_min,
    method.cure.min, or a 'Cure <N> min' callout."""
    best = float(getattr(op, "unattended_cure_min", 0.0) or 0.0)
    if getattr(op, "kind", "") == "cure" and float(getattr(op, "fixed_min", 0.0) or 0.0) > 0:
        best = max(best, float(op.fixed_min))
    meth = getattr(op, "method", None)
    if meth is not None and getattr(meth, "cure", None) and meth.cure.get("min") is not None:
        try:
            best = max(best, float(meth.cure["min"]))
        except (TypeError, ValueError):
            best = best
    for c in getattr(op, "callouts", ()) or ():
        m = re.match(r"^\s*cure\s+([0-9]+(?:\.[0-9]+)?)\s*min", str(c), re.IGNORECASE)
        if m:
            best = max(best, float(m.group(1)))
    return best


def _is_post_op(op, bom: Bom, prev_owner: str, next_owner: str) -> bool:
    """True when a 0-part op sitting at a sub-assembly boundary (prev_owner -> next_owner)
    is a post-op teardown/clean/cure/inspect/flip belonging to ``prev_owner`` rather than a
    setup/prep op for ``next_owner``. Keep mirrored with web/src/asm/logic.ts:opOwners."""
    if op.fixtures:
        fx_for = {a for f in op.fixtures if f in bom.items for a in bom.items[f].fixture_for}
        if next_owner in fx_for and prev_owner not in fx_for:
            return False
        if prev_owner in fx_for and next_owner not in fx_for:
            return True
    if op.kind in POST_OP_KINDS:
        return True
    title = " " + re.sub(r"[^a-z0-9]+", " ", (op.title or "").lower()).strip() + " "
    if " set up " in title or any(f" {w} " in title for w in _SETUP_OP_WORDS):
        return False
    return any(f" {w} " in title or f" {w}s " in title for w in _POST_OP_WORDS)


def op_owners(d: AssemblyDraft) -> dict[int, str]:
    """op seq -> the built assembly it works in.

    Resolution order (mirrored by ``web/src/asm/logic.ts:opOwners``):
    1. Explicit ``op.assembly`` override when non-empty.
    2. Majority ``bom.owner(line)`` across ``op.consumes`` and ``op.works_on`` (sorted tie-break).
    3. For 0-part ops with blank ``op.assembly``:
       - At the start of the routing (no preceding anchor): look forward to the next anchor.
       - At the end of the routing (no following anchor): keep the preceding anchor.
       - Inside one sub-assembly (preceding == following): use that sub-assembly.
       - Across a sub-assembly boundary (prev != next): leading post-ops (cure/test/inspect/flip
         or teardown/remove/clean titles, or fixtures tagged for ``prev``) stay with ``prev``;
         from the first non-post-op (setup/jig-load/prep) onward, look forward to ``next``.
    """
    bom = d.mbom
    ops = d.ordered_ops()
    anchored: list[str | None] = []
    for op in ops:
        explicit = (op.assembly or "").strip()
        if explicit:
            anchored.append(explicit)
            continue
        votes: dict[str, int] = {}
        for lid in [c.line for c in op.consumes] + list(op.works_on):
            ln = bom.line(lid)
            if ln is not None:
                o = bom.owner(ln)
                votes[o] = votes.get(o, 0) + 1
        anchored.append(max(sorted(votes), key=lambda k: votes[k]) if votes else None)

    n = len(ops)
    resolved: list[str] = [bom.root] * n
    i = 0
    while i < n:
        if anchored[i] is not None:
            resolved[i] = anchored[i]  # type: ignore[assignment]
            i += 1
            continue
        # contiguous run [i, j) of 0-part ops without explicit assembly
        j = i
        while j < n and anchored[j] is None:
            j += 1
        prev_owner = resolved[i - 1] if i > 0 else None
        next_owner = anchored[j] if j < n else None
        if prev_owner is None:
            owner = next_owner or bom.root
            for k in range(i, j):
                resolved[k] = owner
        elif next_owner is None or prev_owner == next_owner:
            for k in range(i, j):
                resolved[k] = prev_owner
        else:
            # boundary prev_owner -> next_owner: leading post-ops belong to prev, rest look ahead to next
            in_next = False
            for k in range(i, j):
                if not in_next and _is_post_op(ops[k], bom, prev_owner, next_owner):
                    resolved[k] = prev_owner
                else:
                    in_next = True
                    resolved[k] = next_owner
        i = j
    return {ops[k].seq: resolved[k] for k in range(n)}


def _label(bom: Bom, key: str) -> str:
    if key.startswith("fx:"):
        it = bom.items.get(key[3:])
        return (it.description or it.part_number) if it else key[3:]
    ln = bom.line(key)
    it = bom.items.get(ln.child) if ln else None
    return (it.description or it.part_number) if it else key


@dataclass
class _Graph:
    """Contacts lifted from instances to bodies (a consumed line: the instances under it)."""

    inst_of: dict[str, list[str]]  # line id -> instance ids under it
    adj: dict[str, dict[str, tuple[np.ndarray, np.ndarray]]]  # instance / fixture key -> {other: patch}
    boxes: dict[str, tuple[np.ndarray, np.ndarray]]
    #: (body_key, other_key) -> (normals on body_key, normals on other_key) at the contact
    normals: dict[tuple[str, str], tuple[list[np.ndarray], list[np.ndarray]]] = field(default_factory=dict)

    def body_box(self, key: str) -> tuple[np.ndarray, np.ndarray] | None:
        ks = [key] if key.startswith("fx:") else self.inst_of.get(key, [])
        bs = [self.boxes[k] for k in ks if k in self.boxes]
        if not bs:
            return None
        return np.min([b[0] for b in bs], axis=0), np.max([b[1] for b in bs], axis=0)

    def touch(self, a: str, b: str) -> tuple[np.ndarray, np.ndarray] | None:
        """The patch where body a touches body b, or None."""
        ia = [a] if a.startswith("fx:") else self.inst_of.get(a, [])
        ib = set([b] if b.startswith("fx:") else self.inst_of.get(b, []))
        lo, hi = None, None
        for x in ia:
            for y, p in self.adj.get(x, {}).items():
                if y in ib:
                    lo = p[0] if lo is None else np.minimum(lo, p[0])
                    hi = p[1] if hi is None else np.maximum(hi, p[1])
        return None if lo is None else (lo, hi)

    def contact_normals(self, a: str, b: str) -> tuple[list[np.ndarray], list[np.ndarray]]:
        """Outward face normals (on a, on b) across all touching instances of a and b."""
        ia = [a] if a.startswith("fx:") else self.inst_of.get(a, [])
        ib = set([b] if b.startswith("fx:") else self.inst_of.get(b, []))
        na, nb = [], []
        for x in ia:
            for y in ib:
                got = self.normals.get((x, y))
                if got:
                    na.extend(got[0])
                    nb.extend(got[1])
        return na, nb


def _contacts_is_stale(d: AssemblyDraft) -> str | None:
    c = d.contacts
    if c is None:
        return None
    expected = contacts_key(d)
    if c.key == expected:
        return None
    has_geom = any(it.mesh or (it.kind == "fixture" and it.box_mm) for it in d.mbom.items.values())
    if c.key.startswith("test-") and not has_geom:
        return None
    return f"stale contacts cache ({c.key} != {expected}): recompute contacts after MBOM or placement edits"


def _graph(d: AssemblyDraft) -> _Graph | None:
    c = d.contacts
    if c is None or not c.boxes or _contacts_is_stale(d) is not None:
        return None
    inst_of: dict[str, list[str]] = {}
    for iid in c.boxes:
        if iid.startswith("fx:"):
            continue
        for lid in iid.split("/"):
            inst_of.setdefault(lid, []).append(iid)
    adj: dict[str, dict] = {}
    normals: dict[tuple[str, str], tuple[list[np.ndarray], list[np.ndarray]]] = {}
    for p in c.pairs:
        patch = (np.asarray(p.patch[0]), np.asarray(p.patch[1]))
        adj.setdefault(p.a, {})[p.b] = patch
        adj.setdefault(p.b, {})[p.a] = patch
        na = [np.asarray(v, float) for v in p.normals_a]
        nb = [np.asarray(v, float) for v in p.normals_b]
        normals[(p.a, p.b)] = (na, nb)
        normals[(p.b, p.a)] = (nb, na)
    boxes = {k: (np.asarray(v[0]), np.asarray(v[1])) for k, v in c.boxes.items()}
    return _Graph(inst_of=inst_of, adj=adj, boxes=boxes, normals=normals)


def _z(R: np.ndarray, box: tuple[np.ndarray, np.ndarray]) -> tuple[float, float]:
    """(lowest, highest) height of a product-frame box in the shop frame."""
    lo, hi = box
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    h = corners @ R[2]
    return float(h.min()), float(h.max())


def holds(R: np.ndarray, patch, body_box, tol: float,
          normals_body: list[np.ndarray] | None = None,
          normals_supporter: list[np.ndarray] | None = None) -> bool:
    """Whether a contact holds ``body_box`` against gravity (-Z in shop frame R).
    Uses face normals when present: the supporter offers an upward-facing surface (or the body
    rests on a downward-facing surface) and the contact is not purely above the body's midline.
    Falls back to contact height when normals are absent."""
    plo, _ = _z(R, patch)
    blo, bhi = _z(R, body_box)
    if plo > (blo + bhi) / 2 + tol:
        return False
    if normals_supporter or normals_body:
        up_sup = any(float((R @ n)[2]) >= 0.25 for n in (normals_supporter or ()))
        dn_body = any(float((R @ n)[2]) <= -0.25 for n in (normals_body or ()))
        return up_sup or dn_body
    return True


def rests_on_pair(g: _Graph, body: str, supporter: str, R: np.ndarray, tol: float) -> bool:
    """True when ``body`` rests on ``supporter`` under gravity in orientation ``R``."""
    p = g.touch(body, supporter)
    bb = g.body_box(body)
    if p is None or bb is None:
        return False
    na, nb = g.contact_normals(body, supporter)
    return holds(R, p, bb, tol, na, nb)


@dataclass
class OpSupport:
    seq: int
    context: str
    orientation: str
    fixtures: list[str]  # active fixtures after the op (listed, or carried from the op before)
    fixtures_during_insert: list[str] = field(default_factory=list)  # active while parts fly in
    fixtures_after_insert: list[str] = field(default_factory=list)  # placed only after parts seat
    supported_by: dict[str, list[str]] = field(default_factory=dict)  # line -> supporter labels
    unsupported: dict[str, str] = field(default_factory=dict)  # line -> plain message
    resting: bool = True  # the work rests on an active fixture after the op
    rests_on: list[str] = field(default_factory=list)
    resting_rule: str = ""


@dataclass
class SupportReport:
    ops: dict[int, OpSupport]
    findings: list[str]
    refs: list[str]
    checked: bool
    stale: bool = False


def analyse(d: AssemblyDraft) -> SupportReport:
    bom = d.mbom
    stale_msg = _contacts_is_stale(d)
    g = None if stale_msg is not None else _graph(d)
    owners = op_owners(d)
    tol = d.contacts.tol_mm if d.contacts else TOL_MM
    ops: dict[int, OpSupport] = {}
    findings: list[str] = [stale_msg] if stale_msg is not None else []
    refs: list[str] = []
    installed: dict[str, list[str]] = {}
    active: dict[str, list[str]] = {}
    orient: dict[str, str] = {}
    first_install: dict[str, int] = {}
    for op in d.ordered_ops():
        for c in op.consumes:
            first_install.setdefault(c.line, op.seq)
    ungrounded_from: dict[str, int | None] = {}
    for op in d.ordered_ops():
        ctx = owners[op.seq]
        try:
            name = normal_orientation(op.orientation) or orient.get(ctx, "upright")
        except ValueError:
            name = orient.get(ctx, "upright")
        orient[ctx] = name
        R = orientation_matrix(name)
        if op.fixtures:
            active[ctx] = [_fixture_pn(f) for f in op.fixtures]
        act_before = list(active.get(ctx, []))
        after_pns = [_fixture_pn(f) for f in (getattr(op, "fixtures_after_insert", None) or ())]
        after_set = set(after_pns)
        act_during = [f for f in act_before if f not in after_set]
        act_after_only = [f for f in dict.fromkeys(after_pns) if f not in act_during]
        act_after = list(dict.fromkeys(act_before + after_pns))
        if after_pns:
            active[ctx] = act_after
        res = OpSupport(
            seq=op.seq,
            context=ctx,
            orientation=name,
            fixtures=list(act_after),
            fixtures_during_insert=act_during,
            fixtures_after_insert=act_after_only,
        )
        ops[op.seq] = res
        if g is None:
            continue
        placed_fx = [f for f in act_during if fixture_key(f) in g.boxes]
        placed_fx_after = [f for f in act_after if fixture_key(f) in g.boxes]
        holds_all = [f for f in act_after if f in bom.items and bom.items[f].placement is None]
        have = installed.setdefault(ctx, [])
        new = [c.line for c in op.consumes if g.body_box(c.line) is not None]
        # Post-seat/cure support includes both pre-insert fixtures and clamps/cauls applied after insert.
        support_set = [fixture_key(f) for f in placed_fx_after] + list(have)
        cure_m = op_cure_min(op)
        held_allowed = cure_m < 15.0
        pending = list(new)
        changed = True
        while pending and changed:
            changed = False
            for lid in list(pending):
                bb = g.body_box(lid)
                by = [x for x in support_set if rests_on_pair(g, lid, x, R, tol)]
                mount = op.mounts.get(lid)
                if not by and mount and _in(g, mount, support_set) and _gap(bb, g.body_box(mount)) <= MOUNT_GAP_MM:
                    res.supported_by[lid] = [f"{_label(bom, mount)} (mount not modelled)"]
                    support_set.append(lid)
                    pending.remove(lid)
                    changed = True
                    continue
                if by or holds_all or (held_allowed and lid in op.held):
                    res.supported_by[lid] = (list(dict.fromkeys(_label(bom, x) for x in by))
                                             or [_label(bom, f) for f in holds_all]
                                             or ["held in place (confirmed)"])
                    support_set.append(lid)
                    pending.remove(lid)
                    changed = True
        for lid in pending:
            bb = g.body_box(lid)
            what = _label(bom, lid)
            above = [x for x in support_set if g.touch(lid, x) is not None]
            later = sorted({first_install[x] for x in g_candidates(g, lid, bom, ctx)
                            if first_install.get(x, 0) > op.seq})
            mount = op.mounts.get(lid)
            if not held_allowed and lid in op.held:
                msg = (f"Op {op.seq} marks {what} as held during a {cure_m:g} min cure (>= 15 min): "
                       "hold with a fixture or clamp instead of hand-holding")
            elif mount and not _in(g, mount, support_set):
                msg = (f"Op {op.seq} adds {what} on {_label(bom, mount)}, which is not in yet: fit "
                       f"{_label(bom, mount)} first")
            elif mount:
                mb = g.body_box(mount)
                if bb is None or mb is None:
                    missing = _label(bom, lid) if bb is None else _label(bom, mount)
                    msg = (f"Op {op.seq} declares {what} mounted on {_label(bom, mount)}, "
                           f"but {missing} has no modelled geometry")
                else:
                    msg = (f"Op {op.seq} declares {what} mounted on {_label(bom, mount)}, but they are "
                           f"{_gap(bb, mb):.0f} mm apart (at most {MOUNT_GAP_MM:g})")
            elif above:
                msg = (f"Op {op.seq} adds {what} but it only touches {_label(bom, above[0])} from above "
                       f"({ORIENTATION_LABEL.get(name, name).lower()}): it would fall. Build it in another "
                       "orientation, hold it in a fixture, or confirm it is held until it is fixed")
            elif later:
                msg = (f"Op {op.seq} adds {what} but nothing it touches is installed yet (what holds it goes in at "
                       f"op {later[0]}): install its mount first or add a fixture")
            else:
                msg = (f"Op {op.seq} adds {what} but nothing it touches is installed yet: install its mount first "
                       "or add a fixture")
            res.unsupported[lid] = msg
            findings.append(msg)
            refs.append(f"op:{op.seq}:{lid}")
        have += new
        # the work rests on something
        if have:
            on = rests_on(g, have, placed_fx_after, R, tol)
            res.rests_on = [_label(bom, fixture_key(f)) for f in on]
            if on:
                res.resting = True
                res.resting_rule = "placed_fixture"
            elif held_allowed and bool(set(op.held) & set(new)):
                res.resting = True
                res.resting_rule = "held_in_place"
            elif holds_all:
                res.resting = True
                res.resting_rule = "unplaced_fixture"
                res.rests_on = [_label(bom, f) for f in holds_all]
            else:
                res.resting = False
                res.resting_rule = ""
        if not res.resting:
            if ungrounded_from.get(ctx) is None:
                ungrounded_from[ctx] = op.seq
                ctx_item = bom.items.get(ctx)
                if ctx_item is None:
                    msg = (f"Op {op.seq} names unknown assembly {ctx}: it is not in the MBOM, so the "
                           "resting check cannot name what the work sits on")
                    findings.append(msg)
                    refs.append(f"op:{op.seq}")
                else:
                    desc = ctx_item.description or ctx
                    msg = (f"After op {op.seq} the {desc} rests on nothing ({ORIENTATION_LABEL.get(name, name).lower()}):"
                           " name the cradle, board or stand it sits on")
                    findings.append(msg)
                    refs.append(f"op:{op.seq}")
        else:
            ungrounded_from[ctx] = None
    return SupportReport(ops=ops, findings=findings, refs=refs, checked=g is not None, stale=stale_msg is not None)


def _in(g: _Graph, line: str, installed: list[str]) -> bool:
    """A line is in: installed itself, or inside an installed sub-assembly."""
    if line in installed:
        return True
    mine = set(g.inst_of.get(line, []))
    return bool(mine) and any(mine & set(g.inst_of.get(x, [])) for x in installed if not x.startswith("fx:"))


def _gap(a, b) -> float:
    """Distance between two boxes (0 when they overlap)."""
    if a is None or b is None:
        return math.inf
    d = np.maximum(0.0, np.maximum(a[0] - b[1], b[0] - a[1]))
    return float(np.linalg.norm(d))


def g_candidates(g: _Graph, lid: str, bom: Bom, ctx: str) -> list[str]:
    """Lines of the same assembly that touch this body (installed or not)."""
    out = []
    for ln in bom.direct_lines(ctx):
        if ln.id != lid and g.body_box(ln.id) is not None and g.touch(lid, ln.id) is not None:
            out.append(ln.id)
    return out


def rests_on(g: _Graph, have: list[str], fixtures: list[str], R: np.ndarray, tol: float) -> list[str]:
    """The active fixtures the installed work rests on (some body touches it from below)."""
    out = []
    for f in fixtures:
        fk = fixture_key(f)
        for lid in have:
            if rests_on_pair(g, lid, fk, R, tol):
                out.append(f)
                break
    return out


def check_support(d: AssemblyDraft, report: SupportReport | None = None) -> CheckResult:
    r = report or analyse(d)
    name = "Every part is supported when it goes in"
    if r.stale:
        return CheckResult(id="ASM-08", name=name, ok=False, severity="major", findings=r.findings, refs=r.refs)
    if not r.checked:
        return CheckResult(id="ASM-08", name=name, ok=True, severity="info",
                           findings=["no meshes or placements: support not checked"])
    return CheckResult(id="ASM-08", name=name, ok=not r.findings, severity="major", findings=r.findings,
                       refs=r.refs)


# ---------------------------------------------------------------- order by support

def order_by_support(bodies: list[str], rank: dict[str, tuple], g: _Graph, base: list[str], R: np.ndarray,
                     tol: float) -> tuple[list[str], set[str]]:
    """Build up from the base fixtures through the contact graph: at each step the lowest-rank
    body that something installed holds. Returns (order, the bodies that had no support)."""
    left = [b for b in bodies]
    order: list[str] = []
    lost: set[str] = set()
    support = [fixture_key(f) for f in base if fixture_key(f) in g.boxes]
    while left:
        ok = []
        for b in left:
            bb = g.body_box(b)
            if bb is not None and any(rests_on_pair(g, b, x, R, tol) for x in support):
                ok.append(b)
        if ok:
            pick = min(ok, key=lambda b: rank.get(b, (math.inf,)))
        else:
            pick = min(left, key=lambda b: rank.get(b, (math.inf,)))
            lost.add(pick)
        order.append(pick)
        if g.body_box(pick) is not None:
            support.append(pick)
        left.remove(pick)
    return order, lost


def approach_vector(g: _Graph, lid: str, supporters: list[str], R: np.ndarray, size: float) -> list[float]:
    """Where a body comes in from (product frame, mm): away from what holds it, never up from
    below the floor."""
    bb = g.body_box(lid)
    if bb is None:
        return [0.0, 0.0, round(0.3 * size, 1)]
    c = (bb[0] + bb[1]) / 2
    pc = [((p[0] + p[1]) / 2) for x in supporters if (p := g.touch(lid, x)) is not None]
    w = R @ (c - np.mean(pc, axis=0)) if pc else np.array([0.0, 0.0, 1.0])
    n = float(np.linalg.norm(w))
    w = w / n if n > 1e-6 else np.array([0.0, 0.0, 1.0])
    if w[2] < 0.3:  # come in from above or the side, as a person brings a part to the work
        w = w + np.array([0.0, 0.0, 0.6 - w[2]])
        w = w / float(np.linalg.norm(w))
    v = R.T @ (w * 0.25 * size)
    return [round(float(x), 1) for x in v]


def scene_support(d: AssemblyDraft) -> dict:
    """Per op, for the step player: the orientation (label and the 3x3 rotation, row-major),
    the active fixtures, what holds each new part, what fails and what the work rests on."""
    r = analyse(d)
    out = {}
    for seq, o in r.ops.items():
        out[str(seq)] = {"context": o.context, "orientation": o.orientation,
                         "orientation_label": ORIENTATION_LABEL.get(o.orientation, o.orientation),
                         "rotation": [round(float(x), 6) for x in orientation_matrix(o.orientation).ravel()],
                         "fixtures": o.fixtures,
                         "fixtures_during_insert": o.fixtures_during_insert,
                         "fixtures_after_insert": o.fixtures_after_insert,
                         "supported_by": o.supported_by, "unsupported": o.unsupported,
                         "resting": o.resting, "rests_on": o.rests_on}
    return {"checked": r.checked, "ops": out}
