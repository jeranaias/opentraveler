"""Full section views: cut the part on a plane parallel to a view, remove the half
toward the viewer, project the rest by HLR (no hidden lines, as Y14.3 sections are
drawn) and hatch the cut faces at 45 degrees.
"""

from __future__ import annotations

import math

import numpy as np

from .flags import v2
from .views import View, _edges, exact_bbox, frame_for, project_view

HATCH_PITCH = 3.0  # mm on the sheet


def section_view(shape, name: str, A, V, depth: float, frame_of: View) -> View | None:
    """`depth`: position of the cutting plane along the view direction (model mm,
    measured as P.zdir). The section keeps the frame (bbox) of `frame_of`, the
    unsectioned view, so dimensions and datums stay where they were."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    x, y, z = frame_for(name, A, V)
    big = 1e4
    # a box covering everything toward the viewer from the plane
    origin = z * depth - x * big / 2 - y * big / 2
    ax = gp_Ax2(gp_Pnt(*origin), gp_Dir(*z), gp_Dir(*x))
    try:
        box = BRepPrimAPI_MakeBox(ax, big, big, big).Shape()
        cut = BRepAlgoAPI_Cut(shape, box)
        cut.Build()
        if not cut.IsDone():
            return None
        rest = cut.Shape()
    except Exception:
        return None
    v = project_view(rest, name, A, V, hidden=False)
    if not v.visible:
        return None
    v.bbox = frame_of.bbox
    v.hatch, dropped = _cut_faces(rest, x, y, z, depth)
    if dropped:
        import logging
        logging.getLogger(__name__).debug(
            "section_view: %d wire loop(s) dropped (< 3 chained points)", dropped)
    v.visible = _clear_of_cut(v.visible, v.hatch)
    v.section = "A"
    return v


def _clear_of_cut(polys, faces, inset: float = 0.25):
    """Edges behind the plane never show through the cut face (a pocket floor's tangent
    edge running on across the web between pockets): the pieces of a visible polyline
    lying inside a hatched face, clear of its boundary, are dropped."""
    if not faces:
        return polys

    def inside(px, py) -> bool:
        for loops in faces:
            n_cross = 0
            near = False
            for lp in loops:
                for (ax, ay), (bx, by) in zip(lp, lp[1:] + lp[:1]):
                    if (ay > py) != (by > py):
                        xi = ax + (py - ay) * (bx - ax) / (by - ay)
                        if xi > px:
                            n_cross += 1
                    # distance to this boundary edge
                    dx, dy = bx - ax, by - ay
                    L2 = dx * dx + dy * dy
                    t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
                    if math.hypot(px - ax - t * dx, py - ay - t * dy) < inset:
                        near = True
            if n_cross % 2 == 1 and not near:
                return True
        return False

    out = []
    for pl in polys:
        run = []
        for a, b in zip(pl, pl[1:]):
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            n = max(1, int(L / 0.5))
            for k in range(n):
                p = (a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
                q = (a[0] + (b[0] - a[0]) * (k + 1) / n, a[1] + (b[1] - a[1]) * (k + 1) / n)
                if inside((p[0] + q[0]) / 2, (p[1] + q[1]) / 2):
                    if len(run) > 1:
                        out.append(run)
                    run = []
                    continue
                if not run:
                    run = [p]
                run.append(q)
        if len(run) > 1:
            out.append(run)
    # merge collinear sub-steps back: keep only the end points of straight runs
    merged = []
    for r in out:
        keep = [r[0]]
        for i in range(1, len(r) - 1):
            (ax, ay), (bx, by), (cx_, cy_) = keep[-1], r[i], r[i + 1]
            if abs((bx - ax) * (cy_ - ay) - (by - ay) * (cx_ - ax)) > 1e-6:
                keep.append(r[i])
        keep.append(r[-1])
        merged.append(keep)
    return merged


def _cut_faces(shape, x, y, z, depth) -> tuple[list[list[list[tuple[float, float]]]], int]:
    """Faces lying in the cutting plane, each as a list of 2D loops (view coords).
    Returns (loops, dropped_wires) where dropped_wires counts wire loops discarded
    for having fewer than 3 chained points."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_FACE, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    def cast(s, kind):
        f = getattr(TopoDS, kind, None) or getattr(TopoDS, kind + "_s")
        return f(s)

    out = []
    dropped_wires = 0
    ex = TopExp_Explorer(shape, TopAbs_FACE)
    while ex.More():
        face = cast(ex.Current(), "Face")
        ex.Next()
        ad = BRepAdaptor_Surface(face)
        if ad.GetType() != GeomAbs_Plane:
            continue
        pl = ad.Plane()
        n = pl.Axis().Direction()
        nv = np.array([n.X(), n.Y(), n.Z()])
        p0 = pl.Location()
        if abs(abs(float(nv @ z)) - 1.0) > 1e-6:
            continue
        if abs(float(np.array([p0.X(), p0.Y(), p0.Z()]) @ z) - depth) > 1e-4:
            continue
        loops = []
        wx = TopExp_Explorer(face, TopAbs_WIRE)
        while wx.More():
            wire = wx.Current()
            wx.Next()
            segs = [q for q in (_edge_pts(e, x, y) for e in _edges(wire)) if len(q) >= 2]
            pts = _chain(segs)
            if len(pts) >= 3:
                loops.append(pts)
            else:
                dropped_wires += 1
        if loops:
            out.append(loops)
    return out, dropped_wires


def _edge_pts(edge, x, y) -> list[tuple[float, float]]:
    """A 3D edge as points projected to view coordinates."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GCPnts import GCPnts_QuasiUniformDeflection
    from OCP.GeomAbs import GeomAbs_Line

    c = BRepAdaptor_Curve(edge)
    t0, t1 = c.FirstParameter(), c.LastParameter()
    if c.GetType() == GeomAbs_Line:
        ps = [c.Value(t0), c.Value(t1)]
    else:
        disc = GCPnts_QuasiUniformDeflection(c, 0.01)
        if disc.IsDone() and disc.NbPoints() >= 2:
            ps = [disc.Value(i) for i in range(1, disc.NbPoints() + 1)]
        else:
            ps = [c.Value(t0 + (t1 - t0) * i / 32) for i in range(33)]
    out = []
    for p in ps:
        q = np.array([p.X(), p.Y(), p.Z()])
        out.append((float(q @ x), float(q @ y)))
    return out


def _chain(segs: list[list[tuple[float, float]]]) -> list[tuple[float, float]]:
    if not segs:
        return []
    segs = [list(s) for s in segs]
    path = segs.pop(0)
    visited: set[int] = set()
    while segs:
        end = path[-1]
        best, bi, rev = None, -1, False
        for i, s in enumerate(segs):
            if i in visited:
                continue
            for r, p in ((False, s[0]), (True, s[-1])):
                d = math.hypot(p[0] - end[0], p[1] - end[1])
                if best is None or d < best:
                    best, bi, rev = d, i, r
        if bi < 0:
            break
        visited.add(bi)
        s = segs.pop(bi)
        path += list(reversed(s))[1:] if rev else s[1:]
    return path


MIN_HATCH_STROKE = 1.0  # mm on the sheet: a shorter stroke does not read as section lining
MIN_HATCH_LINES = 4  # and fewer lines than this is not a hatch (the checker's own measure, CON-06)


def section_legible(v, scale: float, pitch: float = HATCH_PITCH) -> bool:
    """Whether the cut faces, drawn at `scale`, carry a readable hatch: MIN_HATCH_LINES
    strokes of MIN_HATCH_STROKE or more. A cut through a 3 mm plate at 1:5 is a 0.6 mm
    sliver; its 'section' hatches nothing, and SECTION A-A over it says the drawing
    shows something it does not."""
    if not getattr(v, "hatch", None):
        return False
    n = 0
    for loops in v.hatch:
        sl = [[(x * scale, y * scale) for x, y in lp] for lp in loops]
        for x1, y1, x2, y2 in hatch_lines(sl, pitch):
            if math.hypot(x2 - x1, y2 - y1) >= MIN_HATCH_STROKE:
                n += 1
                if n >= MIN_HATCH_LINES:
                    return True
    return False


def cut_area(v) -> float:
    """Area of a section's cut faces (model mm2, even-odd over each face's loops)."""
    tot = 0.0
    for loops in getattr(v, "hatch", None) or []:
        for k, lp in enumerate(loops):
            a = 0.5 * sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(lp, lp[1:] + lp[:1]))
            tot += abs(a) if k == 0 else -abs(a)
    return max(tot, 0.0)


def hatch_lines(loops: list[list[tuple[float, float]]], pitch: float, angle_deg: float = 45.0
                ) -> list[tuple[float, float, float, float]]:
    """45-degree hatch segments filling the loops (even-odd), in the loops' coordinates."""
    a = math.radians(angle_deg)
    d = (math.cos(a), math.sin(a))
    nrm = (-d[1], d[0])
    pts = [p for lp in loops for p in lp]
    if not pts:
        return []
    ts = [p[0] * nrm[0] + p[1] * nrm[1] for p in pts]
    # Precompute per-edge (x1, y1, x2, y2, t_min, t_max) for scan-line pruning
    edges = []
    for lp in loops:
        for (x1, y1), (x2, y2) in zip(lp, lp[1:] + lp[:1]):
            ta = x1 * nrm[0] + y1 * nrm[1]
            tb = x2 * nrm[0] + y2 * nrm[1]
            edges.append((x1, y1, x2, y2, min(ta, tb), max(ta, tb)))
    out = []
    k0 = math.floor(min(ts) / pitch) + 1
    k1 = math.ceil(max(ts) / pitch)
    for k in range(k0, k1):
        c = k * pitch
        xs = []
        for x1, y1, x2, y2, t_lo, t_hi in edges:
            # skip edges whose t-range does not straddle this scan line
            if t_hi < c or t_lo > c:
                continue
            t1 = x1 * nrm[0] + y1 * nrm[1] - c
            t2 = x2 * nrm[0] + y2 * nrm[1] - c
            if (t1 > 0) == (t2 > 0) or t1 == t2:
                continue
            u = t1 / (t1 - t2)
            px, py = x1 + u * (x2 - x1), y1 + u * (y2 - y1)
            xs.append(px * d[0] + py * d[1])
        xs.sort()
        for s0, s1 in zip(xs[0::2], xs[1::2]):
            out.append((c * nrm[0] + s0 * d[0], c * nrm[1] + s0 * d[1],
                        c * nrm[0] + s1 * d[0], c * nrm[1] + s1 * d[1]))
    return out


def plan_section(shape, geo, views: dict, orient, names: list[str]):
    """Which view becomes SECTION A-A and where the cutting plane lies.
    Returns (view name, depth, cutting-plane view name) or None.

    Turned or bored parts are cut through the main axis when they have internal
    features (a bore, a keyed bore, a face groove). Prismatic parts are cut through
    their largest bore lying across the front view, when nothing is drilled or milled
    along the front view direction (the cut would remove it)."""
    from mfgr.model import FeatureKind as K

    from .annotate import HOLE_KINDS, _vec

    if "front" not in names or "front" not in views:
        return None
    v = views["front"]
    z = np.asarray(v.zdir, dtype=float)
    A = np.asarray(orient.A, dtype=float)

    def vec(a):
        return None if a is None else _vec(a)

    def par(a, b):
        return a is not None and abs(abs(float(a @ b) / (np.linalg.norm(a) or 1.0)) - 1.0) < 1e-3

    def perp(a, b):
        return a is not None and abs(float(a @ b) / (np.linalg.norm(a) or 1.0)) < 1e-3

    fs = geo.features
    if orient.family == "rotational":
        internal = [f for f in fs if (f.kind in HOLE_KINDS and par(vec(f.axis), A)) or
                    (f.kind == K.slot and (f.params.get("groove") or f.params.get("internal")))]
        if not internal:
            return None
        # a keyseat facing the viewer would be cut away
        if any(f.kind == K.slot and f.params.get("keyway") and not f.params.get("internal")
               and par(vec(f.axis), z) for f in fs):
            return None
        if any(f.kind in HOLE_KINDS and par(vec(f.axis), z) for f in fs):
            return None
        bb = exact_bbox(shape)
        if bb is None:
            return None
        c = np.array([(bb[0] + bb[3]) / 2, (bb[1] + bb[4]) / 2, (bb[2] + bb[5]) / 2])
        on_axis = [f for f in internal if f.kind in HOLE_KINDS and f.location is not None]
        depth = float(vec(on_axis[0].location) @ z) if on_axis else float(c @ z)
        return "front", depth, ("right" if "right" in names else "top")
    if orient.family != "prismatic":
        return None
    if v2("weldsec") and any(f.kind == K.weld for f in fs):
        wp = _plan_weld_section(fs, views, names, orient, par, vec, HOLE_KINDS, K)
        if wp is not None:
            return wp
    if any((f.kind in HOLE_KINDS or f.kind in (K.pocket, K.slot)) and par(vec(f.axis), z) for f in fs):
        return _plan_right_section(fs, views, names, par, perp, vec, K, HOLE_KINDS)
    bores = [f for f in fs if f.kind in HOLE_KINDS and perp(vec(f.axis), z) and f.location is not None
             and (f.params.get("diameter") or 0) >= 8.0]
    if not bores:
        return None
    big = max(bores, key=lambda f: f.params.get("diameter") or 0)
    depth = float(vec(big.location) @ z)
    return "front", depth, ("top" if "top" in names else "right")


def _plan_right_section(fs, views, names, par, perp, vec, K, HOLE_KINDS):
    """The front view cannot be cut (holes are drilled toward the viewer): a bore seen
    end-on in the right view, with counterbored or tapped holes across it (a split clamp's
    screws), is shown by cutting the right view through those holes' axes. The bore stays
    whole (a through bore keeps its far half); blind features along the cut direction
    would be cut away, so none may exist."""
    if "right" not in names or "right" not in views:
        return None
    zr = np.asarray(views["right"].zdir, dtype=float)
    blind = (K.blind_hole, K.pocket, K.slot)
    if any(f.kind in blind and par(vec(f.axis), zr) for f in fs):
        return None
    bores = [f for f in fs if f.kind in HOLE_KINDS and par(vec(f.axis), zr) and f.location is not None
             and (f.params.get("diameter") or 0) >= 8.0 and f.params.get("through", True)]
    if not bores:
        return None
    across = [f for f in fs if f.kind in HOLE_KINDS and perp(vec(f.axis), zr) and f.location is not None
              and (f.kind == K.counterbore or f.params.get("tap_drill_for_M"))]
    if not across:
        return None
    pick = min(across, key=lambda f: (f.kind != K.counterbore, float(vec(f.location) @ zr)))
    depth = float(vec(pick.location) @ zr)
    return "right", depth, "front"


def _plan_weld_section(fs, views, names, orient, par, vec, HOLE_KINDS, K):
    """A weldment with a bore seen end-on in the front view (a clevis pin bore through
    its lugs) is cut in the right view on the plane through the bore axis, so the bore
    shows through every lug and each member is seen cut. Returns the plan with the
    member regions of the cut (weld_members) as a fourth item."""
    if "right" not in names or "right" not in views or "front" not in views:
        return None
    zf = np.asarray(views["front"].zdir, dtype=float)
    bores = [f for f in fs if f.kind in HOLE_KINDS and par(vec(f.axis), zf) and f.location is not None
             and (f.params.get("diameter") or 0) >= 8.0]
    if not bores:
        return None
    big = max(bores, key=lambda f: f.params.get("diameter") or 0)
    x, y, z = frame_for("right", orient.A, orient.V)
    depth = float(vec(big.location) @ z)
    # the plane is shown on the plan view: the front view under it carries the datum
    # feature and the base welds along its lower edge
    cut = "top" if "top" in names and "top" in views else "front"
    return "right", depth, cut, weld_members(fs, x, y, z, depth)


_AX = {"x": 0, "y": 1, "z": 2}


def weld_members(fs, x, y, z, depth: float) -> list[tuple[str, list[tuple[float, float]]]]:
    """Regions of a weldment's cut face that belong to one member, in view coordinates:
    ("weld", bead triangle) for each fillet bead crossing the plane, ("gusset", box)
    for each gusset plate the plane cuts, and ("base", half-plane as a large polygon) for
    the plate most beads stand on. The rest of the cut is the plates the beads join to it
    (the lugs). A fused model has no faces between its members, so they are rebuilt from
    the modelled features."""
    from mfgr.model import FeatureKind as K

    from .annotate import _vec

    def v2d(p):
        return (float(p @ x), float(p @ y))

    def across(ax):
        return ax is not None and abs(abs(float(ax @ z)) / (np.linalg.norm(ax) or 1.0) - 1.0) < 1e-3

    out = []
    votes: dict[tuple[str, float, int], int] = {}
    for f in fs:
        if f.location is None or f.axis is None:
            continue
        P, loc, ax = f.params, _vec(f.location), _vec(f.axis)
        if f.kind == K.weld and across(ax):
            if abs(float(loc @ z) - depth) > float(P.get("length") or 0.0) / 2:
                continue
            toes = {a: float(P[f"toe_face_{a}"]) for a in "xyz" if f"toe_face_{a}" in P}
            legs = {a: float(P[f"leg_{a}"]) for a in toes if f"leg_{a}" in P}
            if len(legs) != 2:
                continue
            root = np.array(loc, dtype=float)
            for a, t in toes.items():
                root[_AX[a]] = t
            pts = [root]
            for a, leg in legs.items():
                q = root.copy()
                sgn = 1.0 if loc[_AX[a]] >= toes[a] else -1.0
                q[_AX[a]] += sgn * leg
                pts.append(q)
                key = (a, round(toes[a], 3), -int(sgn))
                votes[key] = votes.get(key, 0) + 1
            out.append(("weld", [v2d(p) for p in pts]))
        elif f.kind == K.gusset and across(ax):
            if abs(float(loc @ z) - depth) > float(P.get("thickness") or 0.0) / 2:
                continue
            axes = [a for a in "xyz" if f"heel_{a}" in P and f"leg_{a}_end" in P]
            if len(axes) != 2:
                continue
            heel = np.array(loc, dtype=float)
            for a in axes:
                heel[_AX[a]] = float(P[f"heel_{a}"])
            # the box from the heel to both leg ends, not the triangle: a gusset with a
            # clipped toe (a flat at the leg end) would leave a sliver beyond the slant hatched
            # as the plate beside it and the slant drawn twice. Inside the cut that box holds
            # only the gusset (the beads are matched first).
            a0, a1 = axes
            e0, e1, corner = heel.copy(), heel.copy(), heel.copy()
            e0[_AX[a0]] = corner[_AX[a0]] = float(P[f"leg_{a0}_end"])
            e1[_AX[a1]] = corner[_AX[a1]] = float(P[f"leg_{a1}_end"])
            out.append(("gusset", [v2d(p) for p in (heel, e0, corner, e1)]))
    if votes:
        (a, t, side), _ = max(votes.items(), key=lambda kv: kv[1])
        e = np.zeros(3)
        e[_AX[a]] = 1.0
        n2 = np.array([float(e @ x), float(e @ y)])
        if np.linalg.norm(n2) > 0.5:  # the base plane is seen edge-on in this view
            n2 = n2 / np.linalg.norm(n2)
            tg = np.array([-n2[1], n2[0]])
            c = n2 * (t - float(e @ z) * depth)
            B = 1e4
            out.append(("base", [tuple(c - B * tg), tuple(c + B * tg), tuple(c + B * tg + side * B * n2),
                                 tuple(c - B * tg + side * B * n2)]))
    return out


def apply_section(shape, views: dict, orient, plan, letter: str = "A") -> bool:
    """Replaces the planned view's lines with the section (same frame). Records the
    cutting plane on the other view as `views[cut].cut_plane`. A weldment plan carries
    its member regions, so each member of the cut is hatched its own way."""
    name, depth, cut = plan[:3]
    v = views[name]
    sec = section_view(shape, name, orient.A, orient.V, depth, v)
    if sec is None or not sec.hatch:
        return False
    v.visible, v.hidden, v.hatch, v.section = sec.visible, [], sec.hatch, letter
    if len(plan) > 3 and plan[3]:
        v.members = plan[3]
    v.circles = list(sec.circles)  # the unsectioned view's circles are gone with the cut half
    v.lines_v = sec.lines_v + [ln for ln in v.lines_v if ln not in sec.lines_v]
    w = views[cut]
    p0 = np.asarray(v.zdir, dtype=float) * depth
    look = -np.asarray(v.zdir, dtype=float)
    w.cut_plane = (w.project(p0), w.project_dir(look), letter)
    return True


def removed_section(shape, A, V, depth: float, letter: str) -> View | None:
    """A removed section across the turning axis (Y14.3): only the cut face, outlined
    and hatched, seen from the right (as the end view). `depth` is the plane's position
    along the end view's direction."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    x, y, z = frame_for("right", A, V)
    big = 1e4
    origin = z * depth - x * big / 2 - y * big / 2
    try:
        box = BRepPrimAPI_MakeBox(gp_Ax2(gp_Pnt(*origin), gp_Dir(*z), gp_Dir(*x)), big, big, big).Shape()
        cut = BRepAlgoAPI_Cut(shape, box)
        cut.Build()
        if not cut.IsDone():
            return None
        faces, dropped = _cut_faces(cut.Shape(), x, y, z, depth)
    except Exception:
        return None
    if dropped:
        import logging
        logging.getLogger(__name__).debug(
            "removed_section: %d wire loop(s) dropped (< 3 chained points)", dropped)
    if not faces:
        return None
    v = View(f"sec{letter}", x, y, z)
    pts = []
    for loops in faces:
        for lp in loops:
            v.visible.append(list(lp) + [lp[0]])
            pts += lp
            for a, b in zip(lp, lp[1:] + [lp[0]]):
                if math.hypot(b[0] - a[0], b[1] - a[1]) > 1.0:
                    v.lines_v.append((a[0], a[1], b[0], b[1]))
    from .views import ViewCircle

    for loops in faces:
        for lp in loops:
            if len(lp) < 12:
                continue
            cx = (min(p[0] for p in lp) + max(p[0] for p in lp)) / 2
            cy = (min(p[1] for p in lp) + max(p[1] for p in lp)) / 2
            rs = [math.hypot(p[0] - cx, p[1] - cy) for p in lp]
            if max(rs) - min(rs) < 0.02 * max(rs):
                v.circles.append(ViewCircle(cx, cy, sum(rs) / len(rs), True))
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    v.bbox = (min(xs), min(ys), max(xs), max(ys))
    v.hatch = faces
    v.section = letter
    return v


def plan_removed_sections(shape, geo, views: dict, orient, first_letter: str, taken=frozenset()) -> list:
    """Removed sections a turned part needs: one through each outside keyseat (its
    depth is given there, from the opposite side) and one through each pair of
    wrench flats (the across-flats size). Returns [(feature id, view, cut)], cut =
    (point on the plane in front-view coords, viewing direction, letter)."""
    from mfgr.model import FeatureKind as K

    from .annotate import _vec

    if orient.family != "rotational" or "front" not in views:
        return []
    f = views["front"]
    out = []
    letter = first_letter
    for ft in geo.features:
        if ft.location is None:
            continue
        p = ft.params
        keyseat = ft.kind == K.slot and p.get("keyway") and not p.get("internal")
        flats = ft.kind == K.step and p.get("flat")
        if not (keyseat or flats):
            continue
        _, _, z = frame_for("right", orient.A, orient.V)
        loc = _vec(ft.location)
        depth = float(loc @ z)
        v = removed_section(shape, orient.A, orient.V, depth, letter)
        if v is None:
            continue
        cut = (f.project(loc), f.project_dir(-z), letter)
        out.append((ft.id, v, cut))
        letter = chr(ord(letter) + 1)
        while letter in taken or letter in "IOQ":
            letter = chr(ord(letter) + 1)
        # Guard against exceeding 'Z': stop if we would overflow
        if ord(letter) > ord('Z'):
            break
    return out
