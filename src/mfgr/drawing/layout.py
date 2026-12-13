"""Decide WHERE annotations go: rows of linear dimensions stacked outward,
ordinate groups with jogged leaders, leader callouts and balloons placed by a
collision search against everything already on the sheet."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

from .annotate import Ann
from .sheet import (CENTER, DIMS, HIDDEN, TEXT, VISIBLE, Circle, Line, Poly, Rect, Sheet, Text, arrowhead,  # noqa
                    prim_bbox, rect_inflate, rects_overlap, seg_hits_rect, text_width)
from .views import View
from .flags import v2
from .fmt import num

_log = logging.getLogger(__name__)
_MAX_RELAXED_CANDS = 350


def _is_datum_box_line(lines: list[str], k: int) -> bool:
    """True when line k is a standalone '| X |' datum box preceded by a blank spacer line."""
    if k < 2 or k >= len(lines):
        return False
    parts = lines[k].split("│")
    return (
        len(parts) == 3
        and not parts[0].strip()
        and not parts[-1].strip()
        and bool(parts[1].strip())
        and not lines[k - 1].strip()
    )


def _is_shoulder_datum_line(lines: list[str], k: int) -> bool:
    """True when line k is a datum box sitting under a non-frame callout line (leader shoulder)."""
    return _is_datum_box_line(lines, k) and "│" not in lines[k - 2]

TS = 3.5  # dimension text size (mm)
CROSS_COST = 40.0  # relaxed callout search: one leader crossing a dimension or extension line, in mm of leader
ARROW = 3.0
EXT_GAP = 1.5
EXT_OVER = 2.0
FIRST_ROW = 10.0
ROW_GAP = 4.5
BALLOON_R = 3.8
BALLOON_TS = 3.5  # cap height 2.5 mm
LINE_H = 1.55 * TS


def seg_cross(a, b) -> bool:
    x1, y1, x2, y2 = a
    x3, y3, x4, y4 = b
    if (x1 <= x3 and x2 <= x3 and x1 <= x4 and x2 <= x4) or (x1 >= x3 and x2 >= x3 and x1 >= x4 and x2 >= x4):
        return False
    if (y1 <= y3 and y2 <= y3 and y1 <= y4 and y2 <= y4) or (y1 >= y3 and y2 >= y3 and y1 >= y4 and y2 >= y4):
        return False
    dx34, dy34 = x4 - x3, y4 - y3
    d1 = dx34 * (y1 - y3) - dy34 * (x1 - x3)
    d2 = dx34 * (y2 - y3) - dy34 * (x2 - x3)
    if d1 * d2 >= -1e-9:
        return False
    dx12, dy12 = x2 - x1, y2 - y1
    d3 = dx12 * (y3 - y1) - dy12 * (x3 - x1)
    d4 = dx12 * (y4 - y1) - dy12 * (x4 - x1)
    return (d3 * d4 < -1e-9)


def _row_clear(a: dict, b: dict) -> bool:
    """Two dims fit one row when their lines at most share an end point (a chain)
    and their texts stay 2 mm apart."""
    if a["ihi"] <= b["ilo"] + 1e-6 or b["ihi"] <= a["ilo"] + 1e-6:
        def text_iv(d):
            L = d["w"] if d.get("horiz", True) else TS
            return d["t_mid"] - L / 2, d["t_mid"] + L / 2
        (a0, a1), (b0, b1) = text_iv(a), text_iv(b)
        return a1 + 2.0 <= b0 or b1 + 2.0 <= a0
    return False


def _seg_param(p, q, a, b):
    """Parameter t on p->q where it crosses segment a-b, or None."""
    rx, ry = q[0] - p[0], q[1] - p[1]
    sx, sy = b[0] - a[0], b[1] - a[1]
    den = rx * sy - ry * sx
    if abs(den) < 1e-12:
        return None
    t = ((a[0] - p[0]) * sy - (a[1] - p[1]) * sx) / den
    u = ((a[0] - p[0]) * ry - (a[1] - p[1]) * rx) / den
    if 0 <= t <= 1 and 0 <= u <= 1:
        return t
    return None


class _SegGrid:
    """Segments bucketed on a coarse grid, for fast crossing tests against a view's outline."""

    CELL = 8.0

    def __init__(self, segs):
        self.cells: dict[tuple[int, int], list[int]] = {}
        self.segs = segs
        for i, (x1, y1, x2, y2) in enumerate(segs):
            for c in self._cells(x1, y1, x2, y2):
                self.cells.setdefault(c, []).append(i)

    def _cells(self, x1, y1, x2, y2):
        k = self.CELL
        for gx in range(int(math.floor(min(x1, x2) / k)), int(math.floor(max(x1, x2) / k)) + 1):
            for gy in range(int(math.floor(min(y1, y2) / k)), int(math.floor(max(y1, y2) / k)) + 1):
                yield (gx, gy)

    def _near(self, s):
        seen = set()
        for c in self._cells(*s):
            for i in self.cells.get(c, ()):
                if i not in seen:
                    seen.add(i)
                    yield self.segs[i]

    def crosses(self, s) -> bool:
        return any(seg_cross(s, L) for L in self._near(s))

    def count(self, s) -> int:
        return sum(1 for L in self._near(s) if seg_cross(s, L))


@dataclass
class Placed:
    ann: Ann
    texts: list[Text] = field(default_factory=list)
    balloons: list[tuple[int, float, float]] = field(default_factory=list)  # number, cx, cy


def clip_circle(pts, c, R):
    """Runs of a polyline inside the circle (c, R)."""
    out, cur = [], []

    def inside(p):
        return math.hypot(p[0] - c[0], p[1] - c[1]) <= R

    def cross(a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        fx, fy = a[0] - c[0], a[1] - c[1]
        A = dx * dx + dy * dy
        B = 2 * (fx * dx + fy * dy)
        C = fx * fx + fy * fy - R * R
        disc = B * B - 4 * A * C
        if A < 1e-18 or disc < 0:
            return []
        sq = math.sqrt(disc)
        return sorted(t for t in ((-B - sq) / (2 * A), (-B + sq) / (2 * A)) if 0.0 <= t <= 1.0)

    for a, b in zip(pts, pts[1:]):
        ia, ib = inside(a), inside(b)
        ts = cross(a, b)
        P = [(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t) for t in ts]
        if ia and ib:
            if not cur:
                cur = [a]
            cur.append(b)
        elif ia and not ib:
            if not cur:
                cur = [a]
            cur.append(P[-1] if P else b)
            out.append(cur)
            cur = []
        elif ib and not ia:
            cur = [P[0] if P else a, b]
        elif len(P) == 2:
            out.append([P[0], P[1]])
    if len(cur) >= 2:
        out.append(cur)
    return [r for r in out if len(r) >= 2]


class Layout:
    _GRID_CELL = 24.0

    def __init__(self, sheet: Sheet, frame: Rect, keepouts: list[Rect], balloon_no: dict[str, int]):
        self.sheet = sheet
        self.frame = frame
        self.rects: list[tuple[Rect, str]] = [(r, "keepout") for r in keepouts]
        self.segs: list[tuple[tuple[float, float, float, float], str]] = []
        self.leaders: list[tuple[float, float, float, float]] = []
        self.placed: dict[str, Placed] = {}
        self.balloon_no = balloon_no
        self.problems: list[str] = []
        self.relaxed: list[str] = []  # callouts whose leader had to cross other lines
        self.strain_why: dict[str, str] = {}
        self.strain_cost: dict[str, float] = {}
        self._r_cells: dict[tuple[int, int], list[int]] = {}
        self._r_synced_list: list | None = None
        self._r_synced_n: int = 0
        self._s_cells: dict[tuple[int, int], list[int]] = {}
        self._s_synced_list: list | None = None
        self._s_synced_n: int = 0
        self._l_cells: dict[tuple[int, int], list[int]] = {}
        self._l_synced_list: list | None = None
        self._l_synced_n: int = 0

    def _sync_rects(self) -> None:
        if self._r_synced_list is not self.rects or self._r_synced_n > len(self.rects):
            self._r_cells.clear()
            self._r_synced_list = self.rects
            self._r_synced_n = 0
        n = len(self.rects)
        if self._r_synced_n < n:
            c = self._GRID_CELL
            cells = self._r_cells
            for i in range(self._r_synced_n, n):
                q, _ = self.rects[i]
                gx0, gx1 = int(q[0] // c), int(q[2] // c)
                gy0, gy1 = int(q[1] // c), int(q[3] // c)
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        key = (gx, gy)
                        bucket = cells.get(key)
                        if bucket is None:
                            cells[key] = [i]
                        else:
                            bucket.append(i)
            self._r_synced_n = n

    def _sync_segs(self) -> None:
        if self._s_synced_list is not self.segs or self._s_synced_n > len(self.segs):
            self._s_cells.clear()
            self._s_synced_list = self.segs
            self._s_synced_n = 0
        n = len(self.segs)
        if self._s_synced_n < n:
            c = self._GRID_CELL
            cells = self._s_cells
            for i in range(self._s_synced_n, n):
                (x1, y1, x2, y2), _ = self.segs[i]
                gx0, gx1 = int((x1 if x1 < x2 else x2) // c), int((x2 if x2 > x1 else x1) // c)
                gy0, gy1 = int((y1 if y1 < y2 else y2) // c), int((y2 if y2 > y1 else y1) // c)
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        key = (gx, gy)
                        bucket = cells.get(key)
                        if bucket is None:
                            cells[key] = [i]
                        else:
                            bucket.append(i)
            self._s_synced_n = n

    def _sync_leaders(self) -> None:
        if self._l_synced_list is not self.leaders or self._l_synced_n > len(self.leaders):
            self._l_cells.clear()
            self._l_synced_list = self.leaders
            self._l_synced_n = 0
        n = len(self.leaders)
        if self._l_synced_n < n:
            c = self._GRID_CELL
            cells = self._l_cells
            for i in range(self._l_synced_n, n):
                x1, y1, x2, y2 = self.leaders[i]
                gx0, gx1 = int((x1 if x1 < x2 else x2) // c), int((x2 if x2 > x1 else x1) // c)
                gy0, gy1 = int((y1 if y1 < y2 else y2) // c), int((y2 if y2 > y1 else y1) // c)
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        key = (gx, gy)
                        bucket = cells.get(key)
                        if bucket is None:
                            cells[key] = [i]
                        else:
                            bucket.append(i)
            self._l_synced_n = n

    def _near_rect_indices(self, r: Rect):
        self._sync_rects()
        c = self._GRID_CELL
        gx0, gx1 = int(r[0] // c), int(r[2] // c)
        gy0, gy1 = int(r[1] // c), int(r[3] // c)
        cells = self._r_cells
        if gx0 == gx1 and gy0 == gy1:
            return cells.get((gx0, gy0), ())
        seen: set[int] = set()
        out: list[int] = []
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                for i in cells.get((gx, gy), ()):
                    if i not in seen:
                        seen.add(i)
                        out.append(i)
        return out

    def _near_seg_indices(self, x0: float, y0: float, x1: float, y1: float):
        self._sync_segs()
        c = self._GRID_CELL
        gx0, gx1 = int(x0 // c), int(x1 // c)
        gy0, gy1 = int(y0 // c), int(y1 // c)
        cells = self._s_cells
        if gx0 == gx1 and gy0 == gy1:
            return cells.get((gx0, gy0), ())
        seen: set[int] = set()
        out: list[int] = []
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                for i in cells.get((gx, gy), ()):
                    if i not in seen:
                        seen.add(i)
                        out.append(i)
        return out

    def _near_leader_indices(self, x0: float, y0: float, x1: float, y1: float):
        self._sync_leaders()
        c = self._GRID_CELL
        gx0, gx1 = int(x0 // c), int(x1 // c)
        gy0, gy1 = int(y0 // c), int(y1 // c)
        cells = self._l_cells
        if gx0 == gx1 and gy0 == gy1:
            return cells.get((gx0, gy0), ())
        seen: set[int] = set()
        out: list[int] = []
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                for i in cells.get((gx, gy), ()):
                    if i not in seen:
                        seen.add(i)
                        out.append(i)
        return out

    # ---------- registry ----------
    def basic_box(self, a: Ann, t: Text) -> None:
        """The basic-dimension frame round a placed dimension value."""
        if not a.basic:
            return
        x0, y0, x1, y1 = t.bbox()
        x0, y0, x1, y1 = x0 - 0.7, y0 - 0.7, x1 + 0.7, y1 + 0.7
        for q in ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)):
            self.sheet.add(Line(*q, layer=DIMS, style="thin", owner=a.id))

    def line(self, x1, y1, x2, y2, owner, layer=DIMS, style="thin", register=True):
        self.sheet.add(Line(x1, y1, x2, y2, layer=layer, style=style, owner=owner))
        if register:
            self.segs.append(((x1, y1, x2, y2), owner))

    def text(self, t: Text, register=True) -> Text:
        self.sheet.add(t)
        if register:
            self.rects.append((t.bbox(), t.owner or ""))
        return t

    def _blocker(self, r: Rect, pad: float) -> str:
        f = self.frame
        if r[0] < f[0] + 1 or r[1] < f[1] + 1 or r[2] > f[2] - 1 or r[3] > f[3] - 1:
            return "frame"
        rp = rect_inflate(r, pad)
        rects = self.rects
        for i in sorted(self._near_rect_indices(rp)):
            q, o = rects[i]
            if rects_overlap(rp, q):
                return o
        segs = self.segs
        for i in sorted(self._near_seg_indices(*rp)):
            s, o = segs[i]
            if seg_hits_rect(*s, rp):
                return "seg " + o.split(":")[0]
        return "?"

    def snapshot(self):
        return (
            len(self.sheet.prims),
            len(self.rects),
            len(self.segs),
            len(self.leaders),
            len(self.problems),
            set(self.placed),
            list(self.relaxed),
            dict(self.strain_cost),
            dict(self.strain_why),
        )

    def restore(self, snap) -> None:
        n_p, n_r, n_s, n_l, n_pr, keys, relaxed, strain_cost, strain_why = snap
        self.relaxed = list(relaxed)
        self.strain_cost = dict(strain_cost)
        self.strain_why = dict(strain_why)
        del self.sheet.prims[n_p:]
        del self.rects[n_r:]
        del self.segs[n_s:]
        del self.leaders[n_l:]
        del self.problems[n_pr:]
        self._r_synced_list = None
        self._s_synced_list = None
        self._l_synced_list = None
        for k in set(self.placed) - keys:
            del self.placed[k]

    def reserve_box(self, rect: Rect, owner: str = "keepout") -> None:
        """Reserve an exact bounding box (Notes, Title Block, General Tolerances, Ply Schedule,
        Parts List) before placing views, dimension chains, or callouts."""
        self.rects.append((rect, owner))

    def free(self, r: Rect, pad: float = 0.8, ignore_owner: str | None = None, check_segs: bool = True) -> bool:
        f = self.frame
        if r[0] < f[0] + 1 or r[1] < f[1] + 1 or r[2] > f[2] - 1 or r[3] > f[3] - 1:
            return False
        rp = (r[0] - pad, r[1] - pad, r[2] + pad, r[3] + pad)
        rx0, ry0, rx1, ry1 = rp
        rects = self.rects
        for i in self._near_rect_indices(rp):
            q, o = rects[i]
            if ignore_owner is not None and o == ignore_owner:
                continue
            if rx0 < q[2] and q[0] < rx1 and ry0 < q[3] and q[1] < ry1:
                return False
        if check_segs:
            segs = self.segs
            for i in self._near_seg_indices(rx0, ry0, rx1, ry1):
                s, _ = segs[i]
                if seg_hits_rect(s[0], s[1], s[2], s[3], rp):
                    return False
            leaders = self.leaders
            for i in self._near_leader_indices(rx0, ry0, rx1, ry1):
                s = leaders[i]
                if seg_hits_rect(s[0], s[1], s[2], s[3], rp):
                    return False
        return True

    # ---------- views ----------
    def draw_view(self, v: View, hidden: bool = True) -> None:
        own = f"view:{v.name}"
        clip = getattr(v, "clip", None)
        if clip is not None:
            # an enlarged detail: the parent's lines inside the detail circle, and the circle
            c = v.s(clip[0], clip[1])
            R = clip[2] * v.scale
            for pl in v.visible:
                for run in clip_circle([v.s(*p) for p in pl], c, R):
                    self.sheet.add(Poly(run, layer=VISIBLE, style="visible", owner=own))
                    for p0, p1 in zip(run, run[1:]):
                        self.segs.append(((p0[0], p0[1], p1[0], p1[1]), own))
            self.sheet.add(Circle(c[0], c[1], R, layer=VISIBLE, style="thin", owner=own))
            n_seg = 24
            ring = [(c[0] + R * math.cos(2.0 * math.pi * k / n_seg),
                     c[1] + R * math.sin(2.0 * math.pi * k / n_seg)) for k in range(n_seg + 1)]
            for p0, p1 in zip(ring, ring[1:]):
                self.segs.append(((p0[0], p0[1], p1[0], p1[1]), own))
            self.rects.append((v.sheet_rect(), own))
            return
        for pl in v.visible:
            self.sheet.add(Poly([v.s(*p) for p in pl], layer=VISIBLE, style="visible", owner=own))
        if hidden:
            for pl in v.hidden:
                self.sheet.add(Poly([v.s(*p) for p in pl], layer=HIDDEN, style="hidden", owner=own))
        self.rects.append((v.sheet_rect(), own))

    def hatch(self, v: View, pitch: float = 3.0) -> None:
        """45-degree section lining over the cut faces (thin lines, part of the view)."""
        from .section import hatch_lines

        own = f"view:{v.name}"
        if getattr(v, "members", None):
            self._member_hatch(v, pitch)
            return
        clip = getattr(v, "clip", None)
        for loops in v.hatch:
            sl = [[v.s(*p) for p in lp] for lp in loops]
            for x1, y1, x2, y2 in hatch_lines(sl, pitch):
                if clip is not None:
                    for run in clip_circle([(x1, y1), (x2, y2)], v.s(clip[0], clip[1]), clip[2] * v.scale):
                        self.sheet.add(Line(run[0][0], run[0][1], run[-1][0], run[-1][1], layer=VISIBLE,
                                            style="thin", owner=own))
                    continue
                self.sheet.add(Line(x1, y1, x2, y2, layer=VISIBLE, style="thin", owner=own))

    # adjacent members of a weldment section never share a hatch: base 45 degrees, the plates
    # standing on it 135 degrees, gussets (touching both) 45 degrees at a wider pitch
    MEMBER_HATCH = {"base": (45.0, 1.0), "rest": (135.0, 1.0), "gusset": (45.0, 1.8)}

    def _member_hatch(self, v: View, pitch: float) -> None:
        """Section lining of a weldment: each member hatched its own way, the bead of each
        fillet weld in the cut filled solid, and the joint lines between members drawn
        (a fused model has no edge there)."""
        from .section import hatch_lines

        own = f"view:{v.name}"
        mem = [(k, [v.s(*p) for p in poly]) for k, poly in v.members]
        polys = [p for _, p in mem]

        def inside(pt, poly) -> bool:
            x, y = pt
            c = False
            for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
                if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                    c = not c
            return c

        def kind(pt) -> str:
            for k in ("weld", "gusset", "base"):
                if any(kk == k and inside(pt, p) for kk, p in mem):
                    return k
            return "rest"

        def cuts(p, q, rings) -> list[float]:
            """Parameters along p->q where it crosses the edges of the rings."""
            ts = [0.0, 1.0]
            for ring in rings:
                for a, b in zip(ring, ring[1:] + ring[:1]):
                    t = _seg_param(p, q, a, b)
                    if t is not None:
                        ts.append(t)
            return sorted(ts)

        def pieces(p, q, rings):
            ts = cuts(p, q, rings)
            for t0, t1 in zip(ts, ts[1:]):
                if t1 - t0 < 1e-6:
                    continue
                a = (p[0] + (q[0] - p[0]) * t0, p[1] + (q[1] - p[1]) * t0)
                b = (p[0] + (q[0] - p[0]) * t1, p[1] + (q[1] - p[1]) * t1)
                yield a, b, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)

        for loops in v.hatch:
            sl = [[v.s(*p) for p in lp] for lp in loops]

            def in_face(pt) -> bool:
                return sum(inside(pt, lp) for lp in sl) % 2 == 1

            for cls, (ang, f) in self.MEMBER_HATCH.items():
                for x1, y1, x2, y2 in hatch_lines(sl, pitch * f, ang):
                    for a, b, m in pieces((x1, y1), (x2, y2), polys):
                        if kind(m) == cls:
                            self.sheet.add(Line(a[0], a[1], b[0], b[1], layer=VISIBLE, style="thin", owner=own))
            # the joint lines: member edges that run inside the cut face
            for k, poly in mem:
                for p, q in zip(poly, poly[1:] + poly[:1]):
                    for a, b, m in pieces(p, q, sl):
                        if in_face(m):
                            self.line(a[0], a[1], b[0], b[1], own, layer=VISIBLE, style="visible")
        for k, poly in mem:
            if k == "weld":
                self.sheet.add(Poly(poly, layer=VISIBLE, style="thin", closed=True, fill=True, owner=own))

    def cutting_plane(self, v: View) -> None:
        """Cutting-plane line (Y14.2 simplified form: thick ends only) with arrows in
        the viewing direction and the section letter at each end."""
        (px, py), (dx, dy), letter = v.cut_plane
        if not (math.isfinite(dx) and math.isfinite(dy)):
            self.problems.append(f"degenerate cut plane direction for {v.name!r}")
            return
        L = math.hypot(dx, dy)
        if L < 1e-12:
            self.problems.append(f"degenerate cut plane direction for {v.name!r}")
            return
        dx, dy = dx / L, dy / L
        tx, ty = -dy, dx
        if abs(tx) < 1e-9 and abs(ty) < 1e-9:
            self.problems.append(f"degenerate cut plane direction for {v.name!r}")
            return
        x0, y0, x1, y1 = v.sheet_rect()
        sx, sy = v.s(px, py)
        # measure from the point of the plane nearest the view's centre: a plane given by a
        # point on the outline (an origin on the base face) would otherwise put one end
        # at zero distance, and that end's strokes inside the view
        k = ((x0 + x1) / 2 - sx) * tx + ((y0 + y1) / 2 - sy) * ty
        sx, sy = sx + k * tx, sy + k * ty
        # where the plane leaves the view outline, along t
        if abs(tx) > abs(ty):
            ends = [((x0 - sx) / tx), ((x1 - sx) / tx)]
        else:
            ends = [((y0 - sy) / ty), ((y1 - sy) / ty)]
        own = f"cut:{v.name}"
        for e in ends:
            sgn = 1.0 if e > 0 else -1.0
            ox, oy = sx + tx * (e + sgn * 4.0), sy + ty * (e + sgn * 4.0)  # 4 mm outside
            ix, iy = ox - sgn * tx * 8.0, oy - sgn * ty * 8.0
            self.sheet.add(Line(ox, oy, ix, iy, layer=VISIBLE, style="border", owner=own))
            self.segs.append(((ox, oy, ix, iy), own))
            ax, ay = ox + dx * 7.0, oy + dy * 7.0
            self.sheet.add(Line(ox, oy, ax, ay, layer=DIMS, style="thin", owner=own))
            self.segs.append(((ox, oy, ax, ay), own))
            self.sheet.add(arrowhead((ax, ay), (dx, dy), own, length=ARROW, width=1.0))
            # the letter beyond the arrow tip, or beside the arrow when that is taken
            spots = [(ax + dx * 3.5, ay + dy * 3.5)]
            for k in (3.5, 4.5, 5.5, 7.0, 10.0, 14.0, 18.0, 23.0):
                for back in ((0.0, 2.0, -2.0, 3.5) if k < 6 else (3.5, -3.0, 8.0, -7.0)):
                    spots.append((ax + dx * back + tx * sgn * k, ay + dy * back + ty * sgn * k))
            # close to the arrow first (it must read as the arrow's letter), tighter
            # clearance before going further out
            # one letter height on every cutting plane (5 mm), never a smaller fallback
            tries = (
                [(p, 0.8, 5.0) for p in spots[:13]]
                + [(p, 0.2, 5.0) for p in spots[:13]]
                + [(p, 0.8, 5.0) for p in spots[13:]]
                + [(p, 0.2, 5.0) for p in spots[13:]]
                + [(p, 0.0, 5.0) for p in spots[:13]]
            )
            chosen_t = None
            for (lx, ly), pad, sz in tries:
                cand = Text(lx, ly, letter, sz, anchor="middle", owner=own, kind="label")
                if self.free(cand.bbox(), pad=pad):
                    chosen_t = cand
                    break
            self.text(chosen_t or Text(spots[0][0], spots[0][1], letter, 5.0, anchor="middle", owner=own, kind="label"))

    def section_label(self, v: View, below: float) -> None:
        """'SECTION A-A' centred under the view, at the first clear height."""
        x0, y0, x1, y1 = v.sheet_rect()
        s = getattr(v, "label", None) or f"SECTION {v.section}-{v.section}"
        w = text_width(s, 3.5)
        cx = (x0 + x1) / 2
        y = y0 - below
        while y > self.frame[1] + 4:
            r = (cx - w / 2, y - 2.5, cx + w / 2, y + 2.5)
            if self.free(r, pad=1.5):
                self.text(Text(cx, y, s, 3.5, anchor="middle", owner="label", kind="label"))
                return
            y -= 1.5
        self.problems.append("no clear space for the section label")

    def _cl(self, x1, y1, x2, y2, own, style="thin"):
        self.sheet.add(Line(x1, y1, x2, y2, layer=CENTER, style=style, owner=own))
        self.segs.append(((x1, y1, x2, y2), own))

    def centermark(self, v: View, cx: float, cy: float, r: float) -> None:
        own = f"cl:{v.name}"
        x, y = v.s(cx, cy)
        rs = r * v.scale
        if rs < 0.5:
            for dx, dy in ((1, 0), (0, 1)):
                self._cl(x - 2 * dx, y - 2 * dy, x + 2 * dx, y + 2 * dy, own)
            return
        small = 1.2 if rs > 2.5 else 0.6
        ext = rs + 2.5
        for dx, dy in ((1, 0), (0, 1)):
            self._cl(x - small * dx, y - small * dy, x + small * dx, y + small * dy, own)
            for sgn in (1, -1):
                a = small + 1.0
                if ext > a + 0.5:
                    self._cl(x + sgn * a * dx, y + sgn * a * dy, x + sgn * ext * dx, y + sgn * ext * dy, own)

    def _text_clear_of_view(self, v: View, r: Rect, rings=()) -> bool:
        """No line of the view (visible or hidden), no bolt circle and no other annotation
        runs through the rectangle (view outlines' own keep-out boxes aside)."""
        rp = rect_inflate(r, 0.4)
        f = self.frame
        if rp[0] < f[0] + 1 or rp[1] < f[1] + 1 or rp[2] > f[2] - 1 or rp[3] > f[3] - 1:
            return False
        for q, o in self.rects:
            if not o.startswith("view:") and rects_overlap(rp, q):
                return False
        for sg, o in self.segs:
            if seg_hits_rect(*sg, rp):
                return False
        for pl in list(v.visible) + list(v.hidden):
            q = [v.s(*u) for u in pl]
            if any(seg_hits_rect(a[0], a[1], b[0], b[1], rp) for a, b in zip(q, q[1:])):
                return False
        for (cx, cy, R) in rings:
            near = math.hypot(max(rp[0] - cx, 0, cx - rp[2]), max(rp[1] - cy, 0, cy - rp[3]))
            far = max(math.hypot(x - cx, y - cy) for x in (rp[0], rp[2]) for y in (rp[1], rp[3]))
            if near <= R <= far:
                return False
        return True

    def angle_dim(self, v: View, cx: float, cy: float, a0: float, a1: float, r: float, rings=(), ann=None,
                  basic: bool = False, later=()) -> None:
        """Angular dimension: an arc about (cx, cy) from a0 to a1 degrees with arrows at
        both ends, a thin radial line out to the arc, and the angle above the arc. The arc
        radius and the text spot are chosen so the value is crossed by no line of the view
        (a hole circle, a hidden edge, the bolt circle)."""
        own = "ang:" + v.name
        if a1 < a0:
            a0, a1 = a1, a0
        c0 = v.s(cx, cy)
        rings_s = [(c0[0], c0[1], R * v.scale) for R in rings]
        s = num(round(a1 - a0, 2)) + "°"
        if ann is not None and ann.char_ids:
            s = ann.text()  # the plan row's angle with its limits
        choice = None
        reach = max(rings, default=r + 9.0)

        def own_lines(rr: float) -> list:
            """The dimension's own arc and radial extension at radius rr (sheet coords)."""
            n = max(8, int((a1 - a0) / 2))
            q = [v.s(cx + rr * math.cos(math.radians(a0 + (a1 - a0) * k / n)),
                     cy + rr * math.sin(math.radians(a0 + (a1 - a0) * k / n))) for k in range(n + 1)]
            out = [(a[0], a[1], b[0], b[1]) for a, b in zip(q, q[1:])]
            t1 = math.radians(a1)
            p0 = v.s(cx + max(reach, rr + 2.0) * math.cos(t1), cy + max(reach, rr + 2.0) * math.sin(t1))
            d_in = max(rr - 2.0, 0.0)
            p1 = v.s(cx + d_in * math.cos(t1), cy + d_in * math.sin(t1))
            return out + [(p0[0], p0[1], p1[0], p1[1])]

        # near the features first; only when no spot is clear there, out past the view
        # (a small bolt circle), where the text must also miss other dimensions and leave
        # room for its balloon
        bw = text_width(s, TS) + 2 * BALLOON_R + 2.0 if ann is not None and ann.char_ids else 0.0
        # narrow rings of the view about this centre (a counterbore step round a bore): the
        # value never sits in one, where it reads as part of the feature
        conc = sorted({round(k.r, 3) for k in v.circles if k.visible and math.hypot(k.cx - cx, k.cy - cy) < 0.05})
        rings_narrow = [(a, b) for a, b in zip(conc, conc[1:]) if b - a < 6.0]

        # nor inside the bore and counterbore the bolt circle surrounds: the value reads
        # on the face between them and the holes
        inner = max([k for k in conc if k < max(rings, default=r) - 0.5], default=0.0)

        def in_ring(t) -> bool:
            x0, y0, x1, y1 = t.bbox()
            pts = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]
            rmin = min(math.hypot(px - c0[0], py - c0[1]) for px, py in pts) / v.scale
            rt = math.hypot((x0 + x1) / 2 - c0[0], (y0 + y1) / 2 - c0[1]) / v.scale
            return rmin < inner + 0.5 or any(a - 1.0 < rt < b + 1.0 for a, b in rings_narrow)
        # just past the outermost circle of the boss first (the value on the web beside it)
        boss = tuple((max(conc) + d) / r for d in (8.0, 10.0, 12.0)) if conc and r > 0 else ()
        why: dict[str, int] = {}
        passes = [(False, (1.0, 0.85, 1.15, 0.7, 0.55)), (True, boss + (1.5, 2.0, 2.6, 3.3, 4.0))]
        if ann is not None and ann.char_ids and text_width(s, TS) > 0.8 * r * v.scale:
            # a toleranced value wider than the arc is long: inside a small boss it sits among
            # the holes and their leaders, so out past the boss first
            passes.reverse()
        for far, rfs in passes:
            for rf in rfs:
                if r * rf < inner + 1.0 or any(a - 0.5 < r * rf < b + 0.5 for a, b in rings_narrow):
                    continue  # the arc would run along a counterbore step
                if far and conc and r * rf > max(conc) + 12.0:
                    continue  # never a long arc sweeping across the rest of the part
                ra = r * rf * v.scale
                mine = own_lines(r * rf)
                for tf in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8):
                    tm = math.radians(a0 + (a1 - a0) * tf)
                    # the text box's half extent along the radius: a wide value beside a
                    # steep arc must stand off further to clear it
                    ext = abs(text_width(s, TS) / 2 * math.cos(tm)) + abs(TS / 2 * math.sin(tm)) + 1.2
                    offs = (3.0, -3.5, 4.5, -5.0, -6.5) if far else (3.0, -3.5, 4.5, -5.0)
                    offs = offs + tuple(o for o in (ext, -ext) if abs(o) > 3.0)
                    for off in offs:
                        px, py = c0[0] + (ra + off) * math.cos(tm), c0[1] + (ra + off) * math.sin(tm)
                        t = Text(px, py - TS / 2, s, TS, layer=DIMS, anchor="middle", owner=own)
                        tb = rect_inflate(t.bbox(), 0.5)
                        if any(seg_hits_rect(*sg, tb) for sg in mine):
                            why["own"] = why.get("own", 0) + 1
                            continue
                        if any(seg_hits_rect(*sg, tb) for sg in later):
                            why["later"] = why.get("later", 0) + 1
                            continue  # an ordinate's extension line drawn after this
                        if (rings_narrow or inner) and in_ring(t):
                            why["ring"] = why.get("ring", 0) + 1
                            continue
                        if far and not self.free(tb, pad=0.4, ignore_owner=f"view:{v.name}"):
                            why["free"] = why.get("free", 0) + 1
                            continue
                        if far and bw:
                            tw = text_width(s, TS)
                            if not self.free((tb[2], tb[1] - 1.0, tb[2] + bw - tw, tb[3] + 1.0), pad=0.3) and                                     not self.free((tb[0] - bw + tw, tb[1] - 1.0, tb[0], tb[3] + 1.0), pad=0.3):
                                why["balloon"] = why.get("balloon", 0) + 1
                                continue
                        if self._text_clear_of_view(v, t.bbox(), rings_s):
                            choice = (r * rf, t)
                            break
                        why["view"] = why.get("view", 0) + 1
                    if choice:
                        break
                if choice:
                    break
            if choice:
                break
        led = None
        if choice is None and v2("angleleader"):
            led = self._angle_value_on_leader(v, c0, cx, cy, a0, a1, r, s, bw, rings_s, later)
            if led is not None:
                choice = (r, led[0])
        if choice is None:
            tm = math.radians((a0 + a1) / 2)
            ra = r * v.scale
            t = Text(c0[0] + (ra + 3.0) * math.cos(tm), c0[1] + (ra + 3.0) * math.sin(tm) - TS / 2, s, TS,
                     layer=DIMS, anchor="middle", owner=own)
            if not self.free(t.bbox(), pad=0.3):
                why["fallback_blocked"] = why.get("fallback_blocked", 0) + 1
            choice = (r, t)
            self.problems.append(f"text '{s}' of an angular dimension finds no spot clear of the {v.name} view"
                                 f" (r {r:.1f}, conc {conc}, inner {inner}, {why})")
        r, t = choice
        n = max(8, int((a1 - a0) / 2))
        pts = []
        for k in range(n + 1):
            tt = math.radians(a0 + (a1 - a0) * k / n)
            pts.append(v.s(cx + r * math.cos(tt), cy + r * math.sin(tt)))
        self.sheet.add(Poly(pts, layer=DIMS, style="thin", closed=False, owner=own))
        for a, b in zip(pts, pts[1:]):
            self.segs.append(((a[0], a[1], b[0], b[1]), own))
        # arrows tangent to the arc, pointing outward at each end
        self.sheet.add(arrowhead(pts[0], (pts[0][0] - pts[1][0], pts[0][1] - pts[1][1]), own))
        self.sheet.add(arrowhead(pts[-1], (pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]), own))
        # radial extension along the far side (the near side is the view's centre line)
        t1 = math.radians(a1)
        q0 = v.s(cx + max(reach, r + 2.0) * math.cos(t1), cy + max(reach, r + 2.0) * math.sin(t1))
        q1 = v.s(cx + r * math.cos(t1), cy + r * math.sin(t1))
        e = math.hypot(q1[0] - q0[0], q1[1] - q0[1]) or 1.0
        q1 = (q1[0] + (q1[0] - q0[0]) / e * 2.0, q1[1] + (q1[1] - q0[1]) / e * 2.0)
        if r > reach + 2.0 and reach > 3.0:
            # an arc out past the bolt circle: the radial line runs from inside the hole,
            # through its centre, out past the arc (not a stub floating off the hole)
            q0 = v.s(cx + (r + 2.0) * math.cos(t1), cy + (r + 2.0) * math.sin(t1))
            q1 = v.s(cx + (reach - 3.0) * math.cos(t1), cy + (reach - 3.0) * math.sin(t1))
        self.sheet.add(Line(q0[0], q0[1], q1[0], q1[1], layer=DIMS, style="thin", owner=own))
        self.segs.append(((q0[0], q0[1], q1[0], q1[1]), own))
        if conc and r > max(conc) + 2.0:
            # an arc out past the boss: the centre line stops short of it, so the near
            # side gets its own extension line for the arrow to end on
            t0 = math.radians(a0)
            e0 = v.s(cx + (max(conc) + 2.0) * math.cos(t0), cy + (max(conc) + 2.0) * math.sin(t0))
            e1 = v.s(cx + (r + 2.0) * math.cos(t0), cy + (r + 2.0) * math.sin(t0))
            self.sheet.add(Line(e0[0], e0[1], e1[0], e1[1], layer=DIMS, style="thin", owner=own))
            self.segs.append(((e0[0], e0[1], e1[0], e1[1]), own))
        self.text(t)
        if led is not None:
            # the value stands clear of the view on a leader that ends on the arc
            (x1, y1), (x2, y2) = led[1], led[2]
            self.line(x1, y1, x2, y2, own)
            self.leaders.append((x1, y1, x2, y2))
        if basic:
            # a basic angle in its frame (the clocking of a positioned bolt circle)
            x0, y0, x1, y1 = t.bbox()
            x0, y0, x1, y1 = x0 - 0.7, y0 - 0.7, x1 + 0.7, y1 + 0.7
            for q in ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)):
                self.sheet.add(Line(*q, layer=DIMS, style="thin", owner=own))
        if ann is not None and ann.char_ids:
            pl = self.placed.setdefault(ann.id, Placed(ann))
            pl.texts.append(t)
            out = 1 if t.x >= c0[0] else -1  # the balloon outboard of the text, away from the centre
            self.balloons_for(ann, t.bbox(), prefer=[(out, 0), (0, 1 if t.y >= c0[1] else -1)])

    def _angle_value_on_leader(self, v: View, c0, cx, cy, a0, a1, r, s, bw, rings_s, later):
        """When an angle's value fits nowhere beside its arc (a long toleranced value round a
        small bolt circle, among holes and leaders), the value goes out past the view, in the
        nearest clear spot on a ray through the middle of the arc, with room for its balloon,
        and a leader from the end of the value to the arc. Returns (text, leader start,
        leader end) or None."""
        tw = text_width(s, TS)
        tm0 = (a0 + a1) / 2
        vr = v.sheet_rect()

        def in_strip(box) -> bool:
            # beside the view, where the linear dimensions drawn after this run their
            # extension lines: only the corners past the view are clear of them
            m = 5.0  # the leader's start and a gap clear of the outermost extension line
            over_x = box[0] < vr[2] + m and box[2] > vr[0] - m
            over_y = box[1] < vr[3] + m and box[3] > vr[1] - m
            return over_x or over_y

        for corner in (True, False):
            got = self._angle_leader_search(v, c0, cx, cy, a0, a1, r, s, bw, rings_s, later, tw, tm0,
                                            in_strip if corner else None)
            if got is not None:
                return got
        return None

    def _angle_leader_search(self, v, c0, cx, cy, a0, a1, r, s, bw, rings_s, later, tw, tm0, reject):
        why: dict[str, int] = {}
        for dang in (0, 15, -15, 30, -30, 45, -45, 60, -60):
            ph = math.radians(tm0 + dang)
            u = (math.cos(ph), math.sin(ph))
            # the arc point the leader ends on: within the arc's sweep, nearest the ray
            ta = math.radians(min(max(tm0 + dang, a0 + 0.15 * (a1 - a0)), a1 - 0.15 * (a1 - a0)))
            end = v.s(cx + r * math.cos(ta), cy + r * math.sin(ta))
            for D in [6.0 + 3.0 * k for k in range(20)]:
                px, py = c0[0] + u[0] * D, c0[1] + u[1] * D
                right = u[0] >= 0
                t = Text(px, py, s, TS, layer=DIMS, anchor="start" if right else "end", owner="ang:" + v.name)
                box = t.bbox()
                if reject is not None and reject(box):
                    why["reject"] = why.get("reject", 0) + 1
                    continue
                if not self._text_clear_of_view(v, box, rings_s) or not self.free(box, pad=0.8):
                    why["view_or_free"] = why.get("view_or_free", 0) + 1
                    continue
                if any(seg_hits_rect(*sg, rect_inflate(box, 0.5)) for sg in later):
                    why["later"] = why.get("later", 0) + 1
                    continue
                if bw:
                    room = (box[2] + 1.0, box[1] - 1.0, box[2] + 1.0 + bw - tw, box[3] + 1.0) if right else \
                        (box[0] - 1.0 - bw + tw, box[1] - 1.0, box[0] - 1.0, box[3] + 1.0)
                    if not self.free(room, pad=0.3):
                        why["balloon"] = why.get("balloon", 0) + 1
                        continue
                start = (box[0] - 0.8, py) if right else (box[2] + 0.8, py)
                # the leader is inclined (never along the text line) and crosses no other value
                if abs(start[1] - end[1]) < 0.2 * abs(start[0] - end[0]) + 0.5:
                    why["slope"] = why.get("slope", 0) + 1
                    continue
                if any(seg_hits_rect(start[0], start[1], end[0], end[1], q) for q, o in self.rects
                       if not o.startswith("view:") and o != "keepout"):
                    why["rects"] = why.get("rects", 0) + 1
                    continue
                return t, start, end
        _log.debug("_angle_leader_search failed for %r in %s: %s", s, v.name, why)
        return None

    def thread_line(self, v: View, p, q) -> None:
        """Thin continuous thread line (minor diameter of an external thread, major of
        an internal one)."""
        own = f"thr:{v.name}"
        (x1, y1), (x2, y2) = v.s(*p), v.s(*q)
        if math.hypot(x2 - x1, y2 - y1) < 1e-6:
            return
        self.sheet.add(Line(x1, y1, x2, y2, layer=VISIBLE, style="thin", owner=own))
        self.segs.append(((x1, y1, x2, y2), own))

    def pcd_circle(self, v: View, cx: float, cy: float, r: float) -> None:
        """Bolt-circle centreline (chain line through the hole centres).

        Drawn on CENTER layer and sampled into ``self.segs`` as perimeter segments so
        text/balloon collision searches clear the circle perimeter without blocking the
        interior bore space with a filled rectangle.
        """
        x, y = v.s(cx, cy)
        rs = r * v.scale
        own = f"cl:{v.name}"
        self.sheet.add(Circle(x, y, rs, layer=CENTER, style="center", owner=own))
        if rs > 1e-6:
            n_seg = 16
            ring = [(x + rs * math.cos(2.0 * math.pi * k / n_seg),
                     y + rs * math.sin(2.0 * math.pi * k / n_seg)) for k in range(n_seg + 1)]
            for p0, p1 in zip(ring, ring[1:]):
                self.segs.append(((p0[0], p0[1], p1[0], p1[1]), own))

    def centerline(self, v: View, p, q) -> None:
        own = f"cl:{v.name}"
        (x1, y1), (x2, y2) = v.s(*p), v.s(*q)
        L = math.hypot(x2 - x1, y2 - y1)
        if L < 1e-6:
            return
        ux, uy = (x2 - x1) / L, (y2 - y1) / L
        x1, y1, x2, y2 = x1 - 2.5 * ux, y1 - 2.5 * uy, x2 + 2.5 * ux, y2 + 2.5 * uy
        # Clip centerline strictly to view bounding box + 3.0 mm max overshoot
        clipped = _clip_seg_to_rect(x1, y1, x2, y2, rect_inflate(v.sheet_rect(), 3.0))
        if clipped is None:
            return
        self._cl(*clipped, own, style="center")

    # ---------- linear dimensions ----------
    def linear_side(self, v: View, side: str, anns: list[Ann], start: float = FIRST_ROW) -> float:
        """Stack linear dims on one side of a view. Returns the outer extent (mm from the view edge)."""
        if not anns:
            return 0.0
        rect = v.sheet_rect()
        horiz = side in ("top", "bottom")
        items = []
        for a in anns:
            s1, s2 = v.s(*a.p1), v.s(*a.p2)
            k = 0 if horiz else 1
            lo, hi = sorted((s1[k], s2[k]))
            txt = a.text_lines()[0]
            w = text_width(txt, TS)
            nb = len(a.char_ids)
            bw = self.ann_bw(a)
            along_len = w if horiz else TS
            if hi - lo >= along_len + 2 * ARROW + 2.0:
                t_mid = (lo + hi) / 2
                inside = True
                ilo, ihi = lo, hi
            else:
                inside = False
                t_mid = hi + ARROW + 1.5 + along_len / 2
                ilo, ihi = lo - ARROW - 1.5, t_mid + along_len / 2
            if horiz:
                inner, outer = TS / 2, TS / 2 + (bw and 2 * BALLOON_R + 1.0)
            else:
                inner, outer = w / 2, w / 2 + bw
            items.append(dict(a=a, s1=s1, s2=s2, lo=lo, hi=hi, txt=txt, w=w, inside=inside, t_mid=t_mid, horiz=horiz,
                              ilo=ilo, ihi=ihi, inner=inner, outer=outer, rank=a.rank))
        items.sort(key=lambda it: (
            it["rank"] >= 2,
            bool(it["a"].ref or not it["a"].char_ids),
            it["rank"],
            it["hi"] - it["lo"],
        ))
        # a short dim whose high end is a neighbour's low end (a chain): its text goes on
        # the low side so both stand in one row
        for it in items:
            if it["inside"]:
                continue
            if any(o is not it and abs(o["lo"] - it["hi"]) < 0.5 and o["rank"] == it["rank"] for o in items) \
                    and not any(o is not it and abs(o["hi"] - it["lo"]) < 0.5 for o in items):
                L = it["w"] if horiz else TS
                it["t_mid"] = it["lo"] - ARROW - 1.5 - L / 2
                it["ilo"], it["ihi"], it["chain_hi"] = it["t_mid"] - L / 2, it["hi"], True
        # a short dim's text (and the balloon under it) beside its high end must not land
        # between the extension lines of a neighbouring dimension: then it goes low side
        ends = [(o, e) for o in items for e in (o["lo"], o["hi"])]
        zr = BALLOON_R + 1.0
        for it in items:
            if it["inside"] or it.get("chain_hi"):
                continue
            L = it["w"] if horiz else TS

            def clash(tm) -> bool:
                return any(o is not it and tm - L / 2 - zr < e < tm + L / 2 + zr
                           and abs(e - it["lo"]) > 0.5 and abs(e - it["hi"]) > 0.5 for o, e in ends)
            lo_t = it["lo"] - ARROW - 1.5 - L / 2
            if clash(it["t_mid"]) and not clash(lo_t):
                it["t_mid"] = lo_t
                it["ilo"], it["ihi"] = lo_t - L / 2, it["hi"] + ARROW + 1.5
        rows: list[list[dict]] = []
        first_outer_row = None
        for it in items:
            r0 = 0
            if it["rank"] >= 2:
                if first_outer_row is None:
                    first_outer_row = len(rows)
                r0 = first_outer_row
            r = r0
            while True:
                if r >= len(rows):
                    rows.append([])
                if all(_row_clear(it, o) for o in rows[r]):
                    rows[r].append(it)
                    break
                if not it["inside"]:
                    # text outside a short dim: try it on the low side so the dim can
                    # chain with a neighbour on the high side
                    alt = dict(it, t_mid=it["lo"] - ARROW - 1.5 - (it["w"] if horiz else TS) / 2)
                    alt["ilo"] = alt["t_mid"] - (it["w"] if horiz else TS) / 2
                    alt["ihi"] = it["hi"]  # chained: the arrow at hi sits on the shared extension line
                    alt["chain_hi"] = True
                    if all(_row_clear(alt, o) for o in rows[r]):
                        it.update(alt)
                        rows[r].append(it)
                        break
                r += 1
        # row offsets
        off = 0.0
        prev_outer = None
        for row in rows:
            inner = max(i["inner"] for i in row)
            outer = max(i["outer"] for i in row)
            if prev_outer is None:
                off = max(start, 6.0 + inner)
            else:
                off = off + prev_outer + ROW_GAP + inner
            for it in row:
                it["off"] = off
            prev_outer = outer
        # avoid outer-row extension lines cutting through an inner row's centered text
        for r_idx, row in enumerate(rows):
            outer_ext = [e for r2 in rows[r_idx + 1:] for o in r2 for e in (o["lo"], o["hi"])]
            if not outer_ext:
                continue
            for it in row:
                if not it["inside"]:
                    continue
                L = it["w"] if horiz else TS
                margin = L / 2 + 1.2
                if not any(abs(e - it["t_mid"]) < margin for e in outer_ext):
                    continue
                lim_lo = it["lo"] + L / 2 + ARROW + 1.2
                lim_hi = it["hi"] - L / 2 - ARROW - 1.2
                for o in row:
                    if o is it:
                        continue
                    Lo = o["w"] if horiz else TS
                    if o["t_mid"] < it["t_mid"]:
                        lim_lo = max(lim_lo, o["t_mid"] + Lo / 2 + 2.0 + L / 2)
                    else:
                        lim_hi = min(lim_hi, o["t_mid"] - Lo / 2 - 2.0 - L / 2)
                if lim_lo > lim_hi:
                    continue
                cands = [it["t_mid"]]
                for e in outer_ext:
                    cands += [e - margin - 0.5, e + margin + 0.5]
                valid = [c for c in cands if lim_lo - 1e-6 <= c <= lim_hi + 1e-6
                         and not any(abs(e - c) < margin for e in outer_ext)]
                if valid:
                    it["t_mid"] = min(valid, key=lambda c: abs(c - it["t_mid"]))
        extent = off + (prev_outer or 0.0)
        for row in rows:
            for it in row:
                self._draw_linear(v, side, rect, it)
        return extent

    def _draw_linear(self, v: View, side: str, rect: Rect, it: dict) -> None:
        a: Ann = it["a"]
        own = a.id
        horiz = side in ("top", "bottom")
        sign = 1 if side in ("top", "right") else -1
        edge = {"top": rect[3], "bottom": rect[1], "right": rect[2], "left": rect[0]}[side]
        pos = edge + sign * it["off"]
        # extension lines
        for (sx, sy), r, pm in ((it["s1"], a.r1, a.p1), (it["s2"], a.r2, a.p2)):
            gap = r * v.scale + EXT_GAP
            if r > 0 and pm is not None:
                # a hidden ring just outside the visible hole (a counterbore from the far
                # side): the extension line stops inside it, so it reads off the visible circle
                hid = [k.r * v.scale for k in v.circles if not k.visible
                       and math.hypot(k.cx - pm[0], k.cy - pm[1]) < 0.05 and r * v.scale < k.r * v.scale < gap + 0.3]
                if hid:
                    gap = max(r * v.scale + 0.3, min(min(hid) - 0.4, r * v.scale + 0.6))
            if horiz:
                y0 = sy + sign * gap
                if (pos - y0) * sign > 0:
                    self.line(sx, y0, sx, pos + sign * EXT_OVER, own)
            else:
                x0 = sx + sign * gap
                if (pos - x0) * sign > 0:
                    self.line(x0, sy, pos + sign * EXT_OVER, sy, own)
        lo, hi = it["lo"], it["hi"]

        def P(along, across):
            return (along, across) if horiz else (across, along)

        t_mid = it["t_mid"]
        along_len = it["w"] if horiz else TS
        t_lo, t_hi = t_mid - along_len / 2 - 1.0, t_mid + along_len / 2 + 1.0
        if it["inside"]:
            self.line(*P(lo, pos), *P(t_lo, pos), own)
            self.line(*P(t_hi, pos), *P(hi, pos), own)
            self.sheet.add(arrowhead(P(lo, pos), P(-1, 0) if horiz else (0, -1), own))
            self.sheet.add(arrowhead(P(hi, pos), P(1, 0) if horiz else (0, 1), own))
        elif t_mid < lo:  # text on the low side
            self.line(*P(t_hi, pos), *P(hi if it.get("chain_hi") else hi + ARROW + 1.5, pos), own)
            self.sheet.add(arrowhead(P(lo, pos), (1, 0) if horiz else (0, 1), own))
            self.sheet.add(arrowhead(P(hi, pos), (-1, 0) if horiz else (0, -1), own))
        else:
            self.line(*P(lo - ARROW - 1.5, pos), *P(lo, pos), own)
            self.line(*P(lo, pos), *P(t_lo, pos), own)
            self.sheet.add(arrowhead(P(lo, pos), (1, 0) if horiz else (0, 1), own))
            self.sheet.add(arrowhead(P(hi, pos), (-1, 0) if horiz else (0, -1), own))
        tx, ty = P(t_mid, pos)
        t = self.text(Text(tx, ty, it["txt"], TS, layer=DIMS, anchor="middle", owner=own, kind="dim"))
        self.basic_box(a, t)
        pl = self.placed.setdefault(a.id, Placed(a))
        pl.texts.append(t)
        out = (0, sign) if horiz else (sign, 0)
        self.balloons_for(a, t.bbox(), prefer=[out, (1, 0), (-1, 0), (-out[0], -out[1])])

    # ---------- ordinates ----------
    def ordinate_side(self, v: View, side: str, anns: list[Ann], linears: list[Ann] = ()) -> float:
        """Ordinates on one side of a view. linears: the linear dimensions that
        will be drawn beyond them on the same side (their extension lines cross
        the ordinate band); used by the unidirectional layout."""
        if not anns:
            return 0.0
        if side in ("top", "bottom") and v2("ordtext"):
            return self._x_ordinates_unidirectional(v, side, anns, linears)
        rect = v.sheet_rect()
        horiz = side in ("top", "bottom")  # x-ordinates (values along x)
        sign = 1 if side in ("top", "right") else -1
        edge = {"top": rect[3], "bottom": rect[1], "right": rect[2], "left": rect[0]}[side]
        items = []
        for a in anns:
            sx, sy = v.s(*a.p1)
            txt = a.text_lines()[0]
            items.append(dict(a=a, sx=sx, sy=sy, x=(sx if horiz else sy), txt=txt, w=text_width(txt, TS)))
        items.sort(key=lambda i: i["x"])
        sp = 1.7 * TS
        nb_max = max(len(i["a"].char_ids) for i in items)
        bw_max = max(self.ann_bw(i["a"]) for i in items)
        col_w = max([self._group_w(i["a"]) for i in items] + [0.0])
        col_h = max([self._column_h(i["a"]) for i in items] + [0.0])
        if nb_max:
            sp = max(sp, (col_w + 1.0) if horiz else 2 * BALLOON_R + 1.0)
        place = [i["x"] for i in items]
        for _ in range(3):
            for k in range(1, len(place)):
                place[k] = max(place[k], place[k - 1] + sp)
            shift = sum(i["x"] - p for i, p in zip(items, place)) / len(place)
            place = [p + shift for p in place]
            for k in range(1, len(place)):
                place[k] = max(place[k], place[k - 1] + sp)
        from .choose import v2 as sheet_v2

        if not horiz and linears and sheet_v2("origin") and any(getattr(i["a"], "zero_moved", False) for i in items):
            # the linear dimensions beyond the band run their extension lines straight through
            # it: a value set in line with its own line would sit on theirs (a face located
            # from the datum by a linear, the zero at that datum). Values step off those lines.
            ext = sorted({round(v.s(*q)[1], 3) for a in linears if a.orient == "v" for q in (a.p1, a.p2)})
            clr = 0.6 * TS + 0.8
            for _ in range(4):
                for k in range(len(place)):
                    hit = next((e for e in ext if abs(place[k] - e) < clr), None)
                    if hit is not None:
                        up, dn = hit + clr, hit - clr
                        place[k] = up if abs(up - place[k]) <= abs(dn - place[k]) else dn
                for k in range(1, len(place)):
                    place[k] = max(place[k], place[k - 1] + sp)
        j1, j2, j3 = 3.0, 7.0, 9.0
        maxw = 0.0
        for it, p in zip(items, place):
            a: Ann = it["a"]
            own = a.id
            fx, fy = it["sx"], it["sy"]
            gap = a.r1 * v.scale + EXT_GAP
            if horiz:
                y0 = fy + sign * gap
                ya, yb, yc = edge + sign * j1, edge + sign * j2, edge + sign * j3
                if (ya - y0) * sign > 0:
                    self.line(fx, y0, fx, ya, own)
                self.line(fx, ya, p, yb, own)
                self.line(p, yb, p, yc, own)
                t = Text(p, yc + sign * 1.0, it["txt"], TS, layer=DIMS, anchor="start" if sign > 0 else "end",
                         rot=90, owner=own)
            else:
                x0 = fx + sign * gap
                xa, xb, xc = edge + sign * j1, edge + sign * j2, edge + sign * j3
                if (xa - x0) * sign > 0:
                    self.line(x0, fy, xa, fy, own)
                self.line(xa, fy, xb, p, own)
                self.line(xb, p, xc, p, own)
                t = Text(xc + sign * 1.0, p, it["txt"], TS, layer=DIMS, anchor="start" if sign > 0 else "end",
                         owner=own)
            self.text(t)
            self.basic_box(a, t)
            pl = self.placed.setdefault(a.id, Placed(a))
            pl.texts.append(t)
            maxw = max(maxw, it["w"])
            out = (0, sign) if horiz else (sign, 0)
            if horiz and a.char_ids:
                self.balloon_column(a, t.bbox(), sign)
            else:
                self.balloons_for(a, t.bbox(), prefer=[out])
        return j3 + 1.0 + maxw + (col_h if horiz else bw_max)

    @staticmethod
    def _spread(xs: list[float], near: list[float], far: list[float] | None = None,
                lb: list[float] | None = None, ub: list[float] | None = None) -> list[float]:
        """Positions as close to xs as the spacing allows, keeping their order:
        p[k] >= p[k-1] + near[k], p[k] >= p[k-2] + far[k] when far is given, and
        lb[k] <= p[k] <= ub[k] when bounds are given. Spacing wins over a bound
        that cannot be met as well."""
        n = len(xs)
        far = far or [0.0] * n
        lb = lb or [-math.inf] * n
        ub = ub or [math.inf] * n
        place = list(xs)
        if not any(math.isfinite(b) for b in lb + ub):
            for _ in range(3):  # no bounds: spread, then centre the group on its targets
                for k in range(1, n):
                    place[k] = max(place[k], place[k - 1] + near[k], place[k - 2] + far[k] if k >= 2 else -math.inf)
                shift = sum(x - p for x, p in zip(xs, place)) / n
                place = [p + shift for p in place]
            for k in range(1, n):
                place[k] = max(place[k], place[k - 1] + near[k], place[k - 2] + far[k] if k >= 2 else -math.inf)
            return place

        def forward():
            for k in range(n):
                q = max(place[k], lb[k])
                if k >= 1:
                    q = max(q, place[k - 1] + near[k])
                if k >= 2:
                    q = max(q, place[k - 2] + far[k])
                place[k] = q

        def backward():
            for k in range(n - 1, -1, -1):
                q = min(place[k], ub[k])
                if k + 1 < n:
                    q = min(q, place[k + 1] - near[k + 1])
                if k + 2 < n:
                    q = min(q, place[k + 2] - far[k + 2])
                place[k] = q

        for _ in range(30):
            forward()
            backward()
        forward()
        return place

    def _x_ordinates_unidirectional(self, v: View, side: str, anns: list[Ann], linears=()) -> float:
        """X ordinates above or below a view with their values set horizontal
        (ASME unidirectional text). Each value is centred on the end of its
        extension line. When the values are too wide to sit side by side near
        their features, alternate values move out to a second tier, and that
        tier's extension lines pass between the first tier's values. The
        extension lines of the linear dimensions drawn beyond the ordinates on
        the same side (linears) run through the ordinate band, so no value or
        balloon is put across one."""
        rect = v.sheet_rect()
        sign = 1 if side == "top" else -1
        edge = rect[3] if side == "top" else rect[1]
        items = []
        for a in anns:
            sx, sy = v.s(*a.p1)
            txt = a.text_lines()[0]
            w = text_width(txt, TS) + (1.4 if a.basic else 0.0)
            half = max(w, self._group_w(a)) / 2
            items.append(dict(a=a, sx=sx, sy=sy, x=sx, txt=txt, w=w, half=half, col_h=self._column_h(a),
                              th=text_width(txt, TS) / 2))
        items.sort(key=lambda i: i["x"])
        xs = [i["x"] for i in items]
        hs = [i["half"] for i in items]
        n = len(items)
        CLEAR = 1.2  # between two values, or a value and a passing extension line
        # two values on one tier closer than a word space read as one label ('0 12.5'):
        # their text, frames aside, stays a wide space apart
        WORD = 0.8 * TS

        def sep(i: int, j: int) -> float:
            return max(hs[i] + hs[j] + CLEAR, items[i]["th"] + items[j]["th"] + WORD)
        walls = sorted({round(v.s(*q)[0], 3) for b in linears for q in (b.p1, b.p2)})
        lb, ub = [-math.inf] * n, [math.inf] * n
        if walls:
            for k, x in enumerate(xs):
                for wx in walls:
                    if abs(wx - x) < 0.05:
                        # a linear dimension shares this extension line: the value steps to
                        # the side with more room, so the line does not run through it
                        room_r = (xs[k + 1] - x) if k + 1 < n else math.inf
                        room_l = (x - xs[k - 1]) if k else math.inf
                        right = room_r >= room_l
                    else:
                        right = wx < x
                    if right:
                        lb[k] = max(lb[k], wx + hs[k] + CLEAR)
                    else:
                        ub[k] = min(ub[k], wx - hs[k] - CLEAR)

        def cost(pl):
            return max(abs(p - x) for p, x in zip(pl, xs))

        near1 = [0.0] + [sep(k - 1, k) for k in range(1, n)]
        place = self._spread(xs, near1, None, lb, ub)
        tiers = [0] * n
        d1 = cost(place)
        if n > 1 and d1 > 5.0:
            near2 = [0.0] + [(hs[k - 1] if k % 2 else hs[k]) + CLEAR for k in range(1, n)]
            far2 = [0.0, 0.0] + [sep(k - 2, k) for k in range(2, n)]
            two = self._spread(xs, near2, far2, lb, ub)
            if cost(two) < d1 - 1.0:
                place, tiers = two, [k % 2 for k in range(n)]
        disp = max(abs(p - x) for p, x in zip(place, xs))
        ja = 3.0
        jb = ja + max(4.0, min(12.0, disp))  # the jog stays at 45 degrees or steeper
        jc = jb + 2.0
        col0 = max([i["col_h"] for i, t in zip(items, tiers) if t == 0] + [0.0])
        tier_end = [jc + 1.0 + TS + col0]
        jc1 = tier_end[0] + 1.0
        col1 = max([i["col_h"] for i, t in zip(items, tiers) if t == 1] + [0.0])
        if 1 in tiers:
            tier_end.append(jc1 + 1.0 + TS + col1)
        for it, p, tier in zip(items, place, tiers):
            a: Ann = it["a"]
            own = a.id
            fx, fy = it["sx"], it["sy"]
            y0 = fy + sign * (a.r1 * v.scale + EXT_GAP)
            ya, yb = edge + sign * ja, edge + sign * jb
            yc = edge + sign * (jc1 if tier else jc)
            if (ya - y0) * sign > 0:
                self.line(fx, y0, fx, ya, own)
            self.line(fx, ya, p, yb, own)
            self.line(p, yb, p, yc, own)
            t = Text(p, yc + sign * (1.0 + TS / 2), it["txt"], TS, layer=DIMS, anchor="middle", owner=own)
            self.text(t)
            self.basic_box(a, t)
            self.placed.setdefault(a.id, Placed(a)).texts.append(t)
            if a.char_ids:
                self.balloon_column(a, t.bbox(), sign)
        return max(tier_end)

    # ---------- balloons ----------
    def balloon_candidates(self, box: Rect, n, direction) -> Rect:
        """n: list of characteristic ids (or a count) to balloon."""
        d = 2 * BALLOON_R
        gap = 1.0
        dx, dy = direction
        cx = (box[0] + box[2]) / 2
        cy = (box[1] + box[3]) / 2
        w = self._bw(n)
        if dx > 0:
            x0 = box[2] + gap
            return (x0, cy - BALLOON_R, x0 + w, cy + BALLOON_R)
        if dx < 0:
            x1 = box[0] - gap
            return (x1 - w, cy - BALLOON_R, x1, cy + BALLOON_R)
        if dy > 0:
            return (cx - w / 2, box[3] + gap, cx + w / 2, box[3] + gap + d)
        return (cx - w / 2, box[1] - gap - d, cx + w / 2, box[1] - gap)

    def _by_no(self, ids) -> dict[int, list[str]]:
        """balloon number -> the characteristics it stands for (one balloon per
        displayed dimension, which may carry several characteristics)."""
        out: dict[int, list[str]] = {}
        for c in ids:
            out.setdefault(self.balloon_no[c], []).append(c)
        return out

    def _bw(self, n) -> float:
        if isinstance(n, int):
            return n * (2 * BALLOON_R + 1.0) - 1.0
        return balloons_extent([self.balloon_no[c] for c in n])

    def ann_bw(self, a: Ann) -> float:
        ids = a.char_ids
        return (self._bw(ids) + 1.0) if ids else 0.0

    def _groups(self, a: Ann):
        return balloon_groups([self.balloon_no[c] for c in a.char_ids])

    def _group_w(self, a: Ann) -> float:
        gs = self._groups(a)
        return max([balloon_width(g) for g in gs] + [0.0])

    def _column_h(self, a: Ann) -> float:
        n = len(self._groups(a))
        return n * (2 * BALLOON_R + 1.0) + (1.0 if n else 0.0)

    def balloon_column(self, a: Ann, box: Rect, sign: int) -> None:
        """Balloons stacked in a column beyond the end of a rotated ordinate value."""
        cx = (box[0] + box[2]) / 2
        y = (box[3] + 1.0) if sign > 0 else (box[1] - 1.0)
        by_no = self._by_no(a.char_ids)
        gs = balloon_groups(list(by_no))
        if gs:
            # level with a neighbouring ordinate's balloon, the two read as one stacked
            # annotation: step this column out by half a balloon
            w0 = balloon_width(gs[0])
            cy0 = y + sign * BALLOON_R
            for q, o in self.rects:
                if not o.endswith(":b") or o == f"{a.id}:b":
                    continue
                if abs((q[1] + q[3]) / 2 - cy0) < 0.8 and min(abs(q[0] - (cx + w0 / 2)), abs((cx - w0 / 2) - q[2])) < 2.5:
                    y += sign * (BALLOON_R + 0.6)
                    break
        for g in gs:
            w = balloon_width(g)
            cy = y + sign * BALLOON_R
            r = (cx - w / 2, cy - BALLOON_R, cx + w / 2, cy + BALLOON_R)
            if not self.free(r, pad=0.3, check_segs=True):
                self.problems.append(f"balloon {balloon_label(g)} overlaps other content")
            self.draw_balloons(a, [c for n in range(g[0], g[1] + 1) for c in by_no.get(n, [])], r)
            y += sign * (2 * BALLOON_R + 1.0)

    def balloons_for(self, a: Ann, box: Rect, prefer, nudge_first: bool = False) -> None:
        ids = a.char_ids
        if not ids:
            return
        if not hasattr(self, "balloon_req"):
            self.balloon_req = {}
        self.balloon_req[a.id] = (a, box, list(prefer), nudge_first)
        n = ids
        dirs = [d for d in prefer if d and (d[0] or d[1])] + [(1, 0), (-1, 0), (0, 1), (0, -1)]
        chosen = None

        def stacked(r) -> bool:
            # a single balloon level with another single balloon beside it reads as two
            # characteristics on one annotation: keep neighbours at different heights
            if len(ids) != 1:
                return False
            cy = (r[1] + r[3]) / 2
            for q, o in self.rects:
                if not o.endswith(":b") or o == f"{a.id}:b" or q[2] - q[0] > 2 * BALLOON_R + 0.2:
                    continue
                if abs((q[1] + q[3]) / 2 - cy) < 0.8 and min(abs(q[0] - r[2]), abs(r[0] - q[2])) < 2.5:
                    return True
            return False
        cands = [(d, 0.0) for d in dirs]
        if nudge_first:
            # a callout's balloons stay on its text line, a little up or down, before they
            # move over or under the text (where they would read with the next callout)
            cands = cands[:1] + [(dirs[0], sy) for sy in (2.5, -2.5, 4.0, -4.0)] + cands[1:]
        for d, sy0 in cands:
            r = self.balloon_candidates(box, n, d)
            r = (r[0], r[1] + sy0, r[2], r[3] + sy0)
            if self.free(r, pad=0.6):
                if stacked(r):
                    for sy in (2.6, -2.6, 4.0):
                        r2 = (r[0], r[1] + sy * (d[1] or 1), r[2], r[3] + sy * (d[1] or 1))
                        if self.free(r2, pad=0.6) and not stacked(r2):
                            r = r2
                            break
                chosen = r
                break
        if chosen is None:
            # nudged a little along the text, still reading as its balloon
            for d in dirs:
                r0 = self.balloon_candidates(box, n, d)
                for sx, sy in ((0, 2.5), (0, -2.5), (2.5, 0), (-2.5, 0), (0, 5), (0, -5), (2.5, 2.5),
                               (-2.5, 2.5), (2.5, -2.5), (-2.5, -2.5), (5, 0), (-5, 0), (7.5, 0), (-7.5, 0),
                               (10, 0), (-10, 0)):
                    if d[0] and sx * d[0] < 0 or d[1] and sy * d[1] < 0:
                        continue  # never back over the text
                    if abs(sx) > 2.5 and not d[0]:
                        continue  # further out only along the text line (past an extension line)
                    r = (r0[0] + sx, r0[1] + sy, r0[2] + sx, r0[3] + sy)
                    if self.free(r, pad=0.6):
                        chosen = r
                        break
                if chosen is not None:
                    break
        if chosen is None:
            chosen = self.balloon_candidates(box, n, dirs[0])
            self.problems.append(f"balloons for {', '.join(ids)} overlap other content")
        self.draw_balloons(a, ids, chosen)

    def crossed_balloons(self) -> list[str]:
        """Annotations whose balloons a line drawn after them crosses (a check: nothing moves)."""
        out = []
        for aid, (a, *_rest) in getattr(self, "balloon_req", {}).items():
            own = f"{a.id}:b"
            rs = [q for q, o in self.rects if o == own]
            if rs and any(seg_hits_rect(*s, rect_inflate(q, -0.4)) for q in rs for s, o in self.segs if o != own):
                out.append(a.id)
        return out

    def fix_crossed_balloons(self) -> None:
        """Balloons placed before a later dimension drew its extension lines through
        them: placed again now that every line is down."""
        for aid, (a, box, prefer, nf) in list(getattr(self, "balloon_req", {}).items()):
            own = f"{a.id}:b"
            rs = [q for q, o in self.rects if o == own]
            if not rs or a.id not in self.placed:
                continue
            if not any(seg_hits_rect(*s, rect_inflate(q, -0.4)) for q in rs for s, o in self.segs if o != own):
                continue
            self.sheet.prims = [p for p in self.sheet.prims if getattr(p, "owner", None) != own]
            self.rects = [(q, o) for q, o in self.rects if o != own]
            self._r_synced_list = None
            self.placed[a.id].balloons = []
            self.balloons_for(a, box, prefer, nudge_first=nf)
            del self.balloon_req[aid]

    def draw_balloons(self, a: Ann, ids: list[str], r: Rect) -> None:
        pl = self.placed.setdefault(a.id, Placed(a))
        by_no = self._by_no(ids)
        x = r[0]
        cy = (r[1] + r[3]) / 2
        own = f"{a.id}:b"
        for g in balloon_groups(list(by_no)):
            w = balloon_width(g)
            cx = x + w / 2
            cids = [c for n in range(g[0], g[1] + 1) for c in by_no.get(n, [])]
            tag = {"balloon": balloon_label(g), "characteristic-id": " ".join(cids)}
            if g[0] == g[1]:
                self.sheet.add(Circle(cx, cy, BALLOON_R, layer=TEXT, style="medium", owner=own, tag=tag))
            else:  # stadium-shaped range balloon
                import math as _m
                R = BALLOON_R
                half = w / 2 - R
                pts = [(cx + half + R * _m.cos(t), cy + R * _m.sin(t))
                       for t in [(-_m.pi / 2 + _m.pi * k / 12) for k in range(13)]]
                pts += [(cx - half + R * _m.cos(t), cy + R * _m.sin(t))
                        for t in [(_m.pi / 2 + _m.pi * k / 12) for k in range(13)]]
                self.sheet.add(Poly(pts, layer=TEXT, style="medium", closed=True, owner=own, tag=tag))
            t = Text(cx, cy, balloon_label(g), BALLOON_TS, layer=TEXT, anchor="middle", owner=own, kind="balloon",
                     tag=tag)
            self.sheet.add(t)
            self.rects.append(((x, cy - BALLOON_R, x + w, cy + BALLOON_R), own))
            for n in range(g[0], g[1] + 1):
                pl.balloons.append((n, cx, cy))
            x += w + 1.0

    # ---------- leader callouts ----------
    ANGLES = [45, 135, -45, -135, 30, 150, -30, -150, 60, 120, -60, -120, 15, 165, -15, -165, 75, 105, -75, -105]
    # leaders stay off horizontal and vertical (Y14.5 leaders are inclined)
    FINE_ANGLES = [q * ang for ang in (20, 25, 35, 40, 50, 55, 65, 70, 80, 85) for q in (1, -1)] +                   [q * (180 - ang) for ang in (20, 25, 35, 40, 50, 55, 65, 70, 80, 85) for q in (1, -1)]

    def callout(self, v: View, a: Ann) -> None:
        lines = a.text_lines()
        widths = [text_width(s, TS) for s in lines]
        w = max(widths)
        n = len(lines)
        nb = len(a.char_ids)
        bw = self.ann_bw(a)
        cx, cy = v.s(*a.target)
        # a diameter may be called out on either outline edge of its section
        tgts = [(cx, cy)] + ([v.s(*a.alt_target)] if getattr(a, "alt_target", None) else [])
        r = a.target_r * v.scale
        vr = v.sheet_rect()
        best = None
        why: dict[str, int] = {}

        def no(k):
            why[k] = why.get(k, 0) + 1
        if "datum-tip" in a.notes and getattr(a, "flag", None) and n == 1 and self._datum_flag(v, a, lines[0], w):
            return
        # strict passes take the first clear spot; the relaxed pass weighs every spot by
        # leader length plus the lines it crosses (dimension lines and the part outline),
        # so a callout crosses one line next to its feature rather than run across the view
        passes = [(True, self.ANGLES), (True, self.FINE_ANGLES), (False, self.ANGLES + self.FINE_ANGLES)]
        outline = self._outline_grid(v)
        relaxed_best = None
        weld = getattr(a, "weld", None)
        weld_tw = (3.4 + text_width(_weld_tail(weld), TS)) if (weld and _weld_tail(weld)) else 0.0
        sh_datum = any(_is_shoulder_datum_line(lines, k) for k in range(2, n))
        gap = getattr(a, "gap", None)
        gap_cos = math.cos(math.radians(gap[2])) if gap is not None else 0.0
        cone = getattr(a, "cone", None)
        cone_cos = math.cos(math.radians(cone[2])) if cone is not None else 0.0
        other_views = [(q, o) for q, o in self.rects if o.startswith("view:") and o != f"view:{v.name}"]
        ang_vecs = {g: (math.cos(math.radians(g)), math.sin(math.radians(g))) for g in set(self.ANGLES + self.FINE_ANGLES)}
        rects = self.rects
        segs = self.segs
        leaders = self.leaders
        relaxed_evals = 0
        for strict, angles in passes:
            cand_pairs = [(ang_vecs[g][0], ang_vecs[g][1], t[0], t[1]) for g in angles for t in tgts]
            for d in [4 + 3 * k for k in range(45)]:
                if relaxed_best is not None and (d >= relaxed_best[0] or (not strict and relaxed_evals >= _MAX_RELAXED_CANDS)):
                    break
                for ux, uy, cx, cy in cand_pairs:
                    if gap is not None and ux * gap[0] + uy * gap[1] > gap_cos:
                        continue  # into the keyway's gap in the circle
                    if strict and cone is not None and ux * cone[0] + uy * cone[1] < cone_cos:
                        continue  # preferred side first; any side only in the relaxed passes
                    tip = (cx + r * ux, cy + r * uy)
                    el = (cx + (r + d) * ux, cy + (r + d) * uy)
                    if vr[0] - 2 < el[0] < vr[2] + 2 and vr[1] - 2 < el[1] < vr[3] + 2:
                        continue
                    right = ux >= 0
                    sh = (el[0] + (4.0 if right else -4.0), el[1])
                    tx0 = sh[0] + 1.0 if right else sh[0] - 1.0 - w - bw
                    top = el[1] + TS / 2
                    block = (tx0, top - TS - (n - 1) * LINE_H, tx0 + w + bw, top)
                    if weld:  # the size and length sit under the reference line (over it too, both sides)
                        block = (tx0, el[1] - 0.8 - TS, tx0 + w + bw, el[1] + (0.8 + TS if weld["both"] else 0.6))
                        if weld_tw:  # the tail and its text beyond the far end
                            block = (block[0] - (0 if right else weld_tw), min(block[1], el[1] - 1.8), block[2] +
                                     (weld_tw if right else 0), max(block[3], el[1] + 1.8))
                    if nb:  # balloons are taller than the text line they sit on
                        block = (block[0], min(block[1], el[1] - BALLOON_R - 0.5), block[2],
                                 max(block[3], el[1] + BALLOON_R + 0.5))
                    if sh_datum:  # the datum box hangs under the leader shoulder
                        block = (min(block[0], min(el[0], sh[0]) - 3.5), block[1],
                                 max(block[2], max(el[0], sh[0]) + 3.5), block[3])
                    if not self.free(block, pad=1.0):
                        no("s:block" if strict else "block")
                        continue
                    legs = ((tip[0], tip[1], el[0], el[1]), (el[0], el[1], sh[0], sh[1]))
                    bad = False
                    for s in legs:
                        sx0, sx1 = (s[0], s[2]) if s[0] < s[2] else (s[2], s[0])
                        sy0, sy1 = (s[1], s[3]) if s[1] < s[3] else (s[3], s[1])
                        for ri in self._near_rect_indices((sx0 - 0.5, sy0 - 0.5, sx1 + 0.5, sy1 + 0.5)):
                            q, o = rects[ri]
                            if o.startswith("view:"):
                                continue
                            if seg_hits_rect(s[0], s[1], s[2], s[3], (q[0] - 0.5, q[1] - 0.5, q[2] + 0.5, q[3] + 0.5)):
                                bad = True
                                no(("" if not strict else "s:") + "leg:" + o)
                                break
                        if bad:
                            break
                        for li in self._near_leader_indices(sx0, sy0, sx1, sy1):
                            if seg_cross(s, leaders[li]):
                                bad = True
                                no(("" if not strict else "s:") + "leader")
                                break
                        if bad:
                            break
                        if strict:
                            for si in self._near_seg_indices(sx0, sy0, sx1, sy1):
                                if seg_cross(s, segs[si][0]):
                                    bad = True
                                    no("s:cross")
                                    break
                            if bad:
                                break
                    if bad:
                        continue
                    if strict and outline.crosses(legs[0]):
                        no("s:outline")
                        continue  # a clear leader does not cut across the part
                    # the leader must not run through another view
                    for q, o in other_views:
                        if seg_hits_rect(legs[0][0], legs[0][1], legs[0][2], legs[0][3], q):
                            bad = True
                            no(("" if not strict else "s:") + "through " + o)
                            break
                    if bad:
                        continue
                    cand = (tip, el, sh, right, tx0, top, block, (ux, uy))
                    if not strict:
                        relaxed_evals += 1
                        cost = d + 20.0 * outline.count(legs[0])
                        lim = relaxed_best[0] if relaxed_best is not None else float("inf")
                        if cost >= lim:
                            if relaxed_evals >= _MAX_RELAXED_CANDS:
                                break
                            continue
                        for s in legs:
                            if cost >= lim:
                                break
                            sx0, sx1 = (s[0], s[2]) if s[0] < s[2] else (s[2], s[0])
                            sy0, sy1 = (s[1], s[3]) if s[1] < s[3] else (s[3], s[1])
                            for si in self._near_seg_indices(sx0, sy0, sx1, sy1):
                                if seg_cross(s, segs[si][0]):
                                    # a crossing costs more than a longer leader round the
                                    # dimension stack (LAY-04): ~13 mm of leader per line
                                    cost += CROSS_COST
                                    if cost >= lim:
                                        break
                        if cost < lim:
                            relaxed_best = (cost, cand)
                        if relaxed_best is not None and relaxed_evals >= _MAX_RELAXED_CANDS:
                            break
                        continue
                    best = cand
                    break
                if best:
                    break
            if best:
                break
        if best is None and relaxed_best is not None:
            best = relaxed_best[1]
            self.relaxed.append(a.id)
            self.strain_cost[a.id] = relaxed_best[0]
            self.strain_why[a.id] = ", ".join(f"{k} x{n}" for k, n in sorted(
                ((k, n) for k, n in why.items() if k.startswith("s:")), key=lambda kv: -kv[1])[:5])
        own = a.id
        cx, cy = v.s(*a.target)
        if best is None:
            top_why = ", ".join(f"{k} x{n}" for k, n in sorted(((k, n) for k, n in why.items() if not k.startswith("s:")),
                                                               key=lambda kv: -kv[1])[:6])
            self.problems.append(f"no clear space for callout '{' '.join(lines)}' in the {v.name} view ({top_why})")
            ux, uy = math.cos(math.radians(45)), math.sin(math.radians(45))
            tip = (cx + r * ux, cy + r * uy)
            el = (cx + (r + 15) * ux, cy + (r + 15) * uy)
            sh = (el[0] + 4, el[1])
            best = (tip, el, sh, True, sh[0] + 1, el[1] + TS / 2, None, (ux, uy))
        tip, el, sh, right, tx0, top, block, (ux, uy) = best
        if a.edge_snap:
            tip = self._first_edge(v, (cx, cy), el) or tip
        self.line(tip[0], tip[1], el[0], el[1], own)
        self.line(el[0], el[1], sh[0], sh[1], own)
        self.leaders += [(tip[0], tip[1], el[0], el[1]), (el[0], el[1], sh[0], sh[1])]
        if "datum-tip" in a.notes:
            # datum feature symbol: a filled triangle standing on the feature
            px, py = -uy, ux
            nx, ny = ux, uy
            fd = getattr(a, "face_dir", None)
            if fd is not None:
                # the triangle's base lies on the face, its apex away from the part
                q0, q1 = v.s(*a.target), v.s(a.target[0] + fd[0], a.target[1] + fd[1])
                fn = math.hypot(q1[0] - q0[0], q1[1] - q0[1]) or 1.0
                px, py = (q1[0] - q0[0]) / fn, (q1[1] - q0[1]) / fn
                nx, ny = -py, px
                if nx * (el[0] - tip[0]) + ny * (el[1] - tip[1]) < 0:
                    nx, ny = -nx, -ny
            ed = getattr(a, "edge_dir", None) if fd is None else None
            if ed is not None:
                # the base lies on the feature edge, the apex on the leader's side of it
                en = math.hypot(*ed) or 1.0
                px, py = ed[0] / en, ed[1] / en
                nx, ny = -py, px
                if nx * ux + ny * uy < 0:
                    nx, ny = -nx, -ny
            self.sheet.add(Poly([(tip[0] + px * 1.6, tip[1] + py * 1.6), (tip[0] - px * 1.6, tip[1] - py * 1.6),
                                 (tip[0] + nx * 2.6, tip[1] + ny * 2.6)], layer=DIMS, style="thin", closed=True,
                                fill=True, owner=own))
        else:
            self.sheet.add(arrowhead(tip, (-ux, -uy), own))
        for q in getattr(a, "extra_targets", []) or []:
            t2 = v.s(*q)
            dx, dy = t2[0] - el[0], t2[1] - el[1]
            dn = math.hypot(dx, dy) or 1.0
            self.line(t2[0], t2[1], el[0], el[1], own)
            self.leaders.append((t2[0], t2[1], el[0], el[1]))
            self.sheet.add(arrowhead(t2, (-dx / dn, -dy / dn), own))
        pl = self.placed.setdefault(a.id, Placed(a))
        if weld:
            self._weld_symbol(a, pl, el, right, tx0, w, bw, nb)
            return
        for k, s in enumerate(lines):
            yc = top - TS / 2 - k * LINE_H
            if right:
                t = Text(tx0, yc, s, TS, layer=DIMS, anchor="start", owner=own)
            else:
                t = Text(tx0 + bw + w, yc, s, TS, layer=DIMS, anchor="end", owner=own)
            self.text(t)
            pl.texts.append(t)
        self.frame_texts(pl.texts[-n:], own, shoulder=((el[0] + sh[0]) / 2, el[1]), sh_end=sh)
        if nb:
            first = pl.texts[-n].bbox()
            if right:
                rr = (tx0 + widths[0] + 1.0, first[1], 0, first[3])
                box = (tx0, first[1], tx0 + widths[0], first[3])
                self.balloons_for(a, box, prefer=[(1, 0)], nudge_first=True)
            else:
                box = (tx0 + bw + w - widths[0], first[1], tx0 + bw + w, first[3])
                self.balloons_for(a, box, prefer=[(-1, 0)], nudge_first=True)

    def _outline_grid(self, v: View) -> "_SegGrid":
        cache = self.__dict__.setdefault("_grids", {})
        if v.name not in cache:
            segs = []
            for pl in v.visible:
                q = [v.s(*u) for u in pl]
                segs += [(a[0], a[1], b[0], b[1]) for a, b in zip(q, q[1:])]
            cache[v.name] = _SegGrid(segs)
        return cache[v.name]

    def _datum_flag(self, v: View, a: Ann, s: str, w: float) -> bool:
        """Datum feature symbol on an extension line of the datum face, beyond the part:
        the triangle's base on the extension line, a short stem square to it and the
        datum box beside it (Y14.5-2018 fig. 6-2). False when no box finds room."""
        sx = 1.0 if a.flag > 0 else -1.0
        t0 = Text(0.0, 0.0, s, TS, layer=DIMS, anchor="start")
        us = [u for chunk, u, sym in t0.runs() if sym and chunk == "│"]
        c = 0.475 * TS
        if len(us) < 2:
            return False
        w0, w1 = us[0] + c, us[-1] + c  # box walls along the text
        grid = self._outline_grid(v)
        for ex, ey, dy in getattr(a, "flag_ends", None) or [(a.target[0], a.target[1], 0.0)]:
            e = v.s(ex, ey)
            for off in ([0.0] if not dy else [5.0 + 1.0 * k for k in range(30)]):
                tip = (e[0], e[1] + dy * off)
                x_box = tip[0] + sx * 3.3
                x_l = x_box if sx > 0 else x_box - (w1 - w0)
                block = (x_l - 0.2, tip[1] - 0.75 * TS, x_l + (w1 - w0) + 0.2, tip[1] + 0.75 * TS)
                # (clear of the extension line it stands on)
                stem = (min(tip[0] + sx * 0.6, x_box), tip[1] - 1.7, max(tip[0] + sx * 0.6, x_box), tip[1] + 1.7)
                if not (self.free(block, pad=0.5) and self.free(stem, pad=0.3)):
                    continue
                ext = (e[0], e[1] + dy * EXT_GAP, e[0], tip[1] + dy * EXT_OVER)
                if dy and (grid.crosses(ext) or any(seg_hits_rect(*ext, q) for q, o in self.rects
                                                    if not o.startswith("view:") and o != "keepout")):
                    continue  # the extension line would cut the outline or run through text
                own = a.id
                t = Text(x_l - w0, tip[1], s, TS, layer=DIMS, anchor="start", owner=own)
                self.text(t)
                self.placed.setdefault(a.id, Placed(a)).texts.append(t)
                self.frame_texts([t], own)
                if dy:
                    self.line(*ext, own)
                apex = (tip[0] + sx * 2.6, tip[1])
                self.sheet.add(Poly([(tip[0], tip[1] + 1.6), (tip[0], tip[1] - 1.6), apex], layer=DIMS,
                                    style="thin", closed=True, fill=True, owner=own))
                self.line(apex[0], apex[1], x_box, tip[1], own)
                self.rects.append((stem, own))
                return True
        return False

    def frame_texts(self, texts: list[Text], own: str, shoulder=None, sh_end=None) -> None:
        """Box the feature control frames and datum boxes among a callout's lines (the
        compartment walls are "│" glyphs, drawn as real lines with one text per
        compartment). A datum box after a blank line stands on the frame above it, or,
        under a size callout, on the leader shoulder (Y14.5-2018 6.3.2), by a stem and a
        filled triangle. When the first line is a standalone FCF on a leader, connect the
        leader shoulder directly into the nearest FCF side wall (ASME Y14.5 §6.4)."""
        text_strs = [tx.s for tx in texts]
        for k, t in enumerate(texts):
            if "│" not in t.s:
                continue
            us = [u for chunk, u, sym in t.runs() if sym and chunk == "│"]
            if len(us) < 2:
                continue
            u0 = t.start_u()
            c = 0.475 * t.size
            base = -t.baseline_offset()
            parts = t.s.split("│")
            lead, tail = parts[0], parts[-1]
            datum = len(us) == 2 and _is_datum_box_line(text_strs, k)
            above = texts[k - 2] if datum else None
            on_shoulder = datum and shoulder is not None and _is_shoulder_datum_line(text_strs, k)
            dx = 0.0
            if on_shoulder:
                dx = shoulder[0] - t.to_sheet(u0 + (us[0] + us[-1]) / 2 + c, 0)[0]

            def P_(u, v):
                q = t.to_sheet(u, v)
                return (q[0] + dx, q[1])
            for v in (-0.45 * t.size, 1.05 * t.size):
                a = P_(u0 + us[0] + c, base + v)
                b = P_(u0 + us[-1] + c, base + v)
                self.sheet.add(Line(a[0], a[1], b[0], b[1], layer=DIMS, style="thin", owner=own))
            # Connect the leader shoulder directly into a leadered FCF wall (no air gap)
            if k == 0 and sh_end is not None and not datum and not lead.strip() and not tail.strip():
                xl = P_(u0 + us[0] + c, 0)[0]
                xr = P_(u0 + us[-1] + c, 0)[0]
                x_wall = xl if abs(sh_end[0] - xl) <= abs(sh_end[0] - xr) else xr
                if 0.05 < abs(x_wall - sh_end[0]) <= 6.0:
                    self.sheet.add(Line(sh_end[0], sh_end[1], x_wall, sh_end[1], layer=DIMS, style="thin", owner=own))
            cells = [p.strip() for p in t.s.split("│")[1:-1]]
            if t.rot == 0 and len(cells) == len(us) - 1 and t in self.sheet.prims:
                # one text per compartment between real wall lines (as a CAD frame is
                # exported): a reader finds the symbol, the zone and each datum letter
                self.sheet.prims.remove(t)
                for u in us:
                    a = P_(u0 + u + c, base - 0.45 * t.size)
                    b = P_(u0 + u + c, base + 1.05 * t.size)
                    self.sheet.add(Line(a[0], a[1], b[0], b[1], layer=DIMS, style="thin", owner=own))
                for i, cell in enumerate(cells):
                    xm = P_(u0 + (us[i] + us[i + 1]) / 2 + c, 0)[0]
                    self.sheet.add(Text(xm, t.y, cell, t.size, layer=t.layer, anchor="middle", owner=t.owner,
                                        kind=t.kind, tag=t.tag))
                # a basic value inside a callout line ("EQ SP ON [Ø95] PCD"): the words
                # either side of its frame stay where they were
                if lead.strip():
                    self.sheet.add(Text(P_(u0, 0)[0], t.y, lead.rstrip(), t.size, layer=t.layer, anchor="start",
                                        owner=t.owner, kind=t.kind, tag=t.tag))
                if tail.strip():
                    self.sheet.add(Text(P_(u0 + us[-1] + 2 * c + 0.5 * c, 0)[0], t.y, tail.strip(), t.size,
                                        layer=t.layer, anchor="start", owner=t.owner, kind=t.kind, tag=t.tag))
            if datum:
                xm = P_(u0 + (us[0] + us[-1]) / 2 + c, 0)[0]
                y_box = P_(0, base + 1.05 * t.size)[1]
                if on_shoulder:
                    y_top = shoulder[1]
                else:
                    ab = above.bbox()
                    y_top = ab[1] - (0.25 * above.size if "│" in above.s else 0.1)
                self.sheet.add(Line(xm, y_box, xm, y_top - 2.2, layer=DIMS, style="thin", owner=own))
                self.sheet.add(Poly([(xm - 1.5, y_top), (xm + 1.5, y_top), (xm, y_top - 2.2)], layer=DIMS,
                                    style="thin", closed=True, fill=True, owner=own))
                if on_shoulder:
                    self.rects.append(((xm - 3.5, y_box - 0.3, xm + 3.5, y_top), own))

    def _weld_symbol(self, a: Ann, pl, el, right: bool, tx0: float, w: float, bw: float, nb: int) -> None:
        """AWS A2.4 fillet weld symbol on the leader's reference line: the triangle (its
        upright leg on the left) under the line for the arrow side, over it too for the
        other side; leg size to its left, length to its right."""
        own = a.id
        wd = a.weld
        x_start = tx0 if right else tx0 + bw
        x_end = x_start + w
        yl = el[1]
        self.line(min(el[0], x_start - 1.0), yl, max(el[0], x_end + 1.0), yl, own)
        h = 2.6
        ws = text_width(wd["size"], TS)
        x0 = x_start + ws + 0.9
        rows = [(-1.0, yl - 0.8 - TS / 2)] + ([(1.0, yl + 0.8 + TS / 2)] if wd["both"] else [])
        first = None
        for sgn, yc in rows:
            self.sheet.add(Poly([(x0, yl), (x0 + h, yl), (x0, yl + sgn * h)], layer=DIMS, style="thin",
                                closed=True, owner=own))
            for txt, x in ((wd["size"], x_start), (wd["length"], x0 + h + 0.9)):
                t = Text(x, yc, txt, TS, layer=DIMS, anchor="start", owner=own)
                self.text(t)
                pl.texts.append(t)
                first = first or t
        tail = _weld_tail(wd)
        lo, hi = x_start, x_end  # what the balloons stand beside
        if tail:
            # the tail: a fork at the far end of the reference line (away from the arrow), its
            # text (leg limits, the number of joints a shared symbol covers) beside it, and the
            # balloons beyond the text, clear of the line
            s = 1.0 if right else -1.0
            xf = x_end + 1.0 if right else x_start - 1.0
            self.line(xf, yl, xf + s * 1.8, yl + 1.8, own)
            self.line(xf, yl, xf + s * 1.8, yl - 1.8, own)
            tt = Text(xf + s * 2.4, yl, tail, TS, layer=DIMS, anchor="start" if right else "end", owner=own)
            self.text(tt)
            pl.texts.append(tt)
            tb = tt.bbox()
            lo, hi = (x_start, tb[2]) if right else (tb[0], x_end)
        if nb:
            yc = rows[0][1]
            box = (lo, yc - TS / 2, hi, yc + TS / 2)
            self.balloons_for(a, box, prefer=[(1, 0)] if right else [(-1, 0)], nudge_first=True)

    def _first_edge(self, v: View, p, q):
        """Point where segment p->q leaves through the last visible edge it crosses
        (the outline of the pocket the leader starts inside)."""
        best_t = None
        for pl in v.visible:
            pts = [v.s(*z) for z in pl]
            for a, b in zip(pts, pts[1:]):
                t = _seg_param(p, q, a, b)
                if t is not None and t > 1e-6 and (best_t is None or t < best_t):
                    best_t = t
        if best_t is None:
            return None
        return (p[0] + (q[0] - p[0]) * best_t, p[1] + (q[1] - p[1]) * best_t)

    # ---------- notes ----------
    def notes(self, x: float, y_top: float, lines: list[tuple[str, Ann | None]], size: float = 3.0,
              start_num: int = 1, heading: str = "NOTES:", pitch: float = 1.75) -> None:
        y = y_top - size / 2
        t = Text(x, y, heading, size, layer=TEXT, anchor="start", bold=True, owner="notes", kind="note")
        self.sheet.add(t)
        prev_ball = False
        for i, (s, a) in enumerate(lines, start=start_num):
            own = a.id if a else "notes"
            parts = s.split("\n")
            ball = a is not None and bool(a.char_ids)
            if ball and prev_ball:
                # two ballooned notes in a row: the balloons are taller than the line pitch
                y -= max(0.0, 2 * BALLOON_R + 0.8 - size * pitch)
            elif pitch < 1.70 and (ball or prev_ball):
                # at compact pitch, keep balloons clear of adjacent non-ballooned note lines
                y -= max(0.0, BALLOON_R + size * 0.55 + 0.6 - size * pitch)
            prev_ball = ball
            for k, sub in enumerate(parts):
                y -= size * pitch
                if k == 1 and ball and pitch < 1.70:
                    y -= max(0.0, BALLOON_R + size * 0.55 + 0.6 - size * pitch)
                prefix = f"{i}. " if k == 0 else "     "
                t = Text(x, y, prefix + sub.strip() if k else prefix + sub, size, layer=TEXT, anchor="start",
                         owner=own, kind="note")
                self.text(t)
                if k == 0:
                    first = t
            t = first
            if a is not None:
                pl = self.placed.setdefault(a.id, Placed(a))
                pl.texts.append(t)
                ids = a.char_ids
                if ids:
                    b = t.bbox()
                    # viewers substitute Helvetica with fonts up to ~5% wider; keep long note
                    # text clear of its balloons whatever the viewer
                    b = (b[0], b[1], b[2] + 0.08 * (b[2] - b[0]) + 1.0, b[3])
                    self.balloons_for(a, b, prefer=[(1, 0), (0, 1), (0, -1), (-1, 0)])


def _weld_tail(wd: dict) -> str:
    """The text in a weld symbol's tail: the leg limits, and "nX" when one symbol covers
    n like joints."""
    n = wd.get("count", 1)
    return " ".join(x for x in (wd.get("tol") or "", f"{n}X" if n > 1 else "") if x)


def notes_height(n_lines: int, size: float = 3.0, pitch: float = 1.75) -> float:
    return size * pitch * (n_lines + 1) + 2 * BALLOON_R


def balloon_groups(nums: list[int]) -> list[tuple[int, int]]:
    """Consecutive numbers collapse into ranges: [3,4,5,9] -> [(3,5),(9,9)]."""
    out: list[tuple[int, int]] = []
    for n in sorted(set(nums)):
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out  # a range of two is a range balloon too: no single balloons stacked on one value


def balloon_label(g: tuple[int, int]) -> str:
    return str(g[0]) if g[0] == g[1] else f"{g[0]}-{g[1]}"


def balloon_width(g: tuple[int, int]) -> float:
    if g[0] == g[1]:
        return 2 * BALLOON_R
    return max(2 * BALLOON_R, text_width(balloon_label(g), BALLOON_TS) + 2 * BALLOON_R * 0.75)


def _clip_seg_to_rect(x1: float, y1: float, x2: float, y2: float, r: Rect) -> tuple[float, float, float, float] | None:
    """Clip segment (x1, y1)-(x2, y2) to closed rectangle r (Liang-Barsky). Returns None if outside."""
    dx, dy = x2 - x1, y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - r[0]), (dx, r[2] - x1), (-dy, y1 - r[1]), (dy, r[3] - y1)):
        if abs(p) < 1e-12:
            if q < 0:
                return None
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return None
                t0 = max(t0, t)
            else:
                if t < t0:
                    return None
                t1 = min(t1, t)
    if t1 < t0:
        return None
    return (x1 + t0 * dx, y1 + t0 * dy, x1 + t1 * dx, y1 + t1 * dy)


#: Shared collision-check geometry constants aligned 1:1 with drawing_lint/rules.py (LAY-02).
LAY02_TEXT_INFLATE = -0.15
LAY02_TEXT_BALLOON_INFLATE = 0.25
LAY02_BALLOON_INFLATE = -0.15


def no_overlaps(sheet: Sheet, tb: Rect | None = None) -> list[str]:
    """Check text-to-text and text-to-balloon overlaps using the exact same bounding-box
    inflation geometry as drawing_lint.rules.rule_lay02_overlaps (LAY-02 parity)."""
    texts = [p for p in sheet.prims if isinstance(p, Text) and p.kind != "title"]
    balloons = [p for p in sheet.prims if isinstance(p, (Circle, Poly)) and p.tag and "balloon" in p.tag]
    if tb is not None:
        texts = [t for t in texts if not (tb[0] <= t.x <= tb[2] and tb[1] <= t.y <= tb[3])]
        kept_balloons = []
        for bl in balloons:
            if isinstance(bl, Poly) and not bl.pts:
                continue
            bb = prim_bbox(bl)
            bcx, bcy = (bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0
            if not (tb[0] <= bcx <= tb[2] and tb[1] <= bcy <= tb[3]):
                kept_balloons.append(bl)
        balloons = kept_balloons
    issues: list[str] = []
    for i, a in enumerate(texts):
        if a.kind == "balloon":
            continue
        ia = rect_inflate(a.bbox(), LAY02_TEXT_INFLATE)
        for b in texts[i + 1:]:
            if b.kind == "balloon":
                continue
            if rects_overlap(ia, rect_inflate(b.bbox(), LAY02_TEXT_INFLATE)):
                issues.append(f"text '{a.s}' overlaps '{b.s}'")
    for t in texts:
        if t.kind == "balloon":
            continue
        it = rect_inflate(t.bbox(), LAY02_TEXT_BALLOON_INFLATE)
        tcx = (t.bbox()[0] + t.bbox()[2]) / 2.0
        tcy = (t.bbox()[1] + t.bbox()[3]) / 2.0
        for bl in balloons:
            if isinstance(bl, Poly) and not bl.pts:
                continue
            bb = prim_bbox(bl)
            in_b = bb[0] <= tcx <= bb[2] and bb[1] <= tcy <= bb[3]
            if rects_overlap(it, rect_inflate(bb, LAY02_BALLOON_INFLATE)) and not in_b:
                issues.append(f"text '{t.s}' overlaps balloon {bl.tag.get('balloon', '')}")
    return issues


def balloons_extent(nums: list[int]) -> float:
    gs = balloon_groups(nums)
    return sum(balloon_width(g) for g in gs) + 1.0 * (len(gs) - 1)
