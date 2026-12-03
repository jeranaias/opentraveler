"""Sheet primitives in sheet millimetres (origin bottom-left, y up).

Every exporter (SVG, PDF, DXF) draws the same primitive list, so the three
files cannot disagree, and the self-checks run on exactly what is exported.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from reportlab.pdfbase.pdfmetrics import stringWidth

# Layers (also DXF layer names).
VISIBLE = "VISIBLE"
HIDDEN = "HIDDEN"
CENTER = "CENTER"
DIMS = "DIMS"
TEXT = "TEXT"
BORDER = "BORDER"

# Line styles: (stroke width mm, dash pattern mm or None)
STYLES: dict[str, tuple[float, tuple[float, ...] | None]] = {
    "visible": (0.50, None),
    "hidden": (0.30, (3.0, 1.5)),
    "center": (0.25, (10.0, 1.5, 2.0, 1.5)),
    "thin": (0.25, None),
    "border": (0.70, None),
    "medium": (0.35, None),
}

FONT = "Helvetica"
FONT_BOLD = "Helvetica-Bold"

# Characters drawn as vector glyphs (not in the base-14 PDF fonts).
SYMBOLS = {"⌴": "counterbore", "↧": "depth", "⌵": "countersink", "│": "frame", "⏥": "flatness",
           "⟂": "perpendicularity", "↗": "runout", "⌰": "total_runout", "∥": "parallelism", "⌖": "position", "√": "surface",
           "⌓": "profile_surface", "⌒": "profile_line"}
SYMBOL_ADVANCE = 0.95  # in units of font size


@dataclass
class Line:
    x1: float
    y1: float
    x2: float
    y2: float
    layer: str = VISIBLE
    style: str = "visible"
    owner: str | None = None


@dataclass
class Poly:
    pts: list[tuple[float, float]]
    layer: str = VISIBLE
    style: str = "visible"
    closed: bool = False
    fill: bool = False
    owner: str | None = None
    tag: dict | None = None
    # a shaded face of a rendered view (assembly drawings): filled with this colour, outlined
    # only when ``stroke``; the DXF leaves these out (they only hide what lies behind)
    fill_rgb: tuple[float, float, float] | None = None
    stroke: bool = True


@dataclass
class Circle:
    cx: float
    cy: float
    r: float
    layer: str = VISIBLE
    style: str = "visible"
    owner: str | None = None
    tag: dict | None = None  # balloon metadata (SVG data- attributes)


@dataclass
class Text:
    """Text whose box is centred vertically on y. anchor: start|middle|end.
    rot is 0 or 90 (reads bottom-to-top). size is the font size in mm."""

    x: float
    y: float
    s: str
    size: float = 3.5
    layer: str = TEXT
    anchor: str = "middle"
    rot: int = 0
    bold: bool = False
    owner: str | None = None
    kind: str = "dim"  # dim | balloon | title | label | note
    tag: dict | None = None

    @property
    def width(self) -> float:
        return text_width(self.s, self.size, self.bold)

    def bbox(self) -> tuple[float, float, float, float]:
        w, h = self.width, self.size
        if self.anchor == "start":
            u0 = 0.0
        elif self.anchor == "end":
            u0 = -w
        else:
            u0 = -w / 2
        if self.rot == 0:
            return (self.x + u0, self.y - h / 2, self.x + u0 + w, self.y + h / 2)
        # rot 90: u runs up (+y), v runs left (-x)
        return (self.x - h / 2, self.y + u0, self.x + h / 2, self.y + u0 + w)

    def runs(self) -> list[tuple[str, float, bool]]:
        """[(chunk, u_offset_from_text_start, is_symbol)] in mm along the baseline."""
        out: list[tuple[str, float, bool]] = []
        u = 0.0
        buf = ""
        buf_u = 0.0
        font = FONT_BOLD if self.bold else FONT
        for ch in self.s:
            if ch in SYMBOLS:
                if buf:
                    out.append((buf, buf_u, False))
                    u = buf_u + stringWidth(buf, font, self.size)
                    buf = ""
                out.append((ch, u, True))
                u += SYMBOL_ADVANCE * self.size
                buf_u = u
            else:
                if not buf:
                    buf_u = u
                buf += ch
        if buf:
            out.append((buf, buf_u, False))
        return out

    def start_u(self) -> float:
        w = self.width
        return {"start": 0.0, "end": -w}.get(self.anchor, -w / 2)

    def baseline_offset(self) -> float:
        """Distance from the box centre down to the baseline."""
        return 0.30 * self.size

    def to_sheet(self, u: float, v: float) -> tuple[float, float]:
        """Map text-local (u along baseline from anchor, v up from box centre) to sheet."""
        if self.rot == 0:
            return (self.x + u, self.y + v)
        return (self.x - v, self.y + u)


def text_width(s: str, size: float, bold: bool = False) -> float:
    font = FONT_BOLD if bold else FONT
    w = 0.0
    for ch in s:
        if ch in SYMBOLS:
            w += SYMBOL_ADVANCE * size
        else:
            w += stringWidth(ch, font, size)
    return w


def symbol_strokes(kind: str, size: float) -> list[list[tuple[float, float]]]:
    """Vector strokes for a symbol glyph, in (u, v) mm relative to the glyph's
    baseline origin (u right, v up)."""
    h = 0.72 * size  # cap height
    w = 0.80 * size
    m = 0.08 * size
    if kind == "counterbore":
        return [[(m, h), (m, 0.0), (w - m, 0.0), (w - m, h)]]
    if kind == "countersink":
        return [[(m, h), (w / 2, 0.0), (w - m, h)]]
    s = size
    if kind == "surface":  # basic surface texture symbol, material removal required (Y14.36)
        return [[(0.05 * s, 0.45 * h), (0.3 * s, 0.0), (0.75 * s, 1.35 * h), (0.95 * s, 1.35 * h)],
                [(0.16 * s, 0.25 * h), (0.47 * s, 0.25 * h)]]
    if kind == "frame":  # compartment wall of a feature control frame / datum box
        c = 0.475 * s
        return [[(c, -0.45 * s), (c, 1.05 * s)]]
    if kind == "flatness":
        return [[(0.08 * s, 0.12 * s), (0.58 * s, 0.12 * s), (0.86 * s, 0.6 * s), (0.36 * s, 0.6 * s),
                 (0.08 * s, 0.12 * s)]]
    if kind == "perpendicularity":
        return [[(0.1 * s, 0.0), (0.85 * s, 0.0)], [(0.475 * s, 0.0), (0.475 * s, h)]]
    if kind == "runout":
        return [[(0.15 * s, 0.0), (0.75 * s, h)], [(0.45 * s, h), (0.75 * s, h), (0.72 * s, 0.4 * s)]]
    if kind == "total_runout":
        return [[(0.05 * s, 0.0), (0.55 * s, 0.0)], [(0.05 * s, 0.0), (0.45 * s, h)], [(0.35 * s, 0.0), (0.85 * s, h)],
                [(0.22 * s, h), (0.45 * s, h), (0.42 * s, 0.42 * s)], [(0.62 * s, h), (0.85 * s, h), (0.82 * s, 0.42 * s)]]
    if kind == "parallelism":
        return [[(0.15 * s, 0.0), (0.45 * s, h)], [(0.45 * s, 0.0), (0.75 * s, h)]]
    if kind == "position":
        import math as _m
        c, r = (0.475 * s, 0.36 * s), 0.25 * s
        circ = [(c[0] + r * _m.cos(2 * _m.pi * i / 16), c[1] + r * _m.sin(2 * _m.pi * i / 16)) for i in range(17)]
        return [circ, [(c[0] - 0.4 * s, c[1]), (c[0] + 0.4 * s, c[1])], [(c[0], c[1] - 0.4 * s), (c[0], c[1] + 0.4 * s)]]
    if kind in ("profile_surface", "profile_line"):  # a half circle; closed by its chord for a surface
        import math as _m
        c, r = (0.475 * s, 0.08 * s), 0.36 * s
        arc = [(c[0] + r * _m.cos(_m.pi * i / 16), c[1] + r * _m.sin(_m.pi * i / 16)) for i in range(17)]
        return [arc + [arc[0]]] if kind == "profile_surface" else [arc]
    if kind == "depth":
        c = w / 2
        return [[(m, h), (w - m, h)], [(c, h), (c, 0.0)],
                [(c - 0.22 * size, 0.30 * size), (c, 0.0), (c + 0.22 * size, 0.30 * size)]]
    return []


@dataclass
class Sheet:
    width: float = 420.0
    height: float = 297.0
    size_name: str = "A3"
    prims: list = field(default_factory=list)

    def add(self, *ps) -> None:
        self.prims.extend(ps)

    def texts(self) -> list[Text]:
        return [p for p in self.prims if isinstance(p, Text)]


# ---------- small geometry helpers ----------

Rect = tuple[float, float, float, float]


def rect_inflate(r: Rect, d: float) -> Rect:
    return (r[0] - d, r[1] - d, r[2] + d, r[3] + d)


def rects_overlap(a: Rect, b: Rect) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def rect_union(rs) -> Rect | None:
    rs = list(rs)
    if not rs:
        return None
    return (min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs))


def seg_hits_rect(x1, y1, x2, y2, r: Rect) -> bool:
    """True if the segment passes through the open interior of rect r."""
    # Liang-Barsky clipping
    dx, dy = x2 - x1, y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - r[0]), (dx, r[2] - x1), (-dy, y1 - r[1]), (dy, r[3] - y1)):
        if abs(p) < 1e-12:
            if q <= 0:
                return False
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return False
                t0 = max(t0, t)
            else:
                if t < t0:
                    return False
                t1 = min(t1, t)
    return t1 - t0 > 1e-6


def prim_bbox(p) -> Rect:
    if isinstance(p, Line):
        return (min(p.x1, p.x2), min(p.y1, p.y2), max(p.x1, p.x2), max(p.y1, p.y2))
    if isinstance(p, Poly):
        xs = [q[0] for q in p.pts]
        ys = [q[1] for q in p.pts]
        return (min(xs), min(ys), max(xs), max(ys))
    if isinstance(p, Circle):
        return (p.cx - p.r, p.cy - p.r, p.cx + p.r, p.cy + p.r)
    if isinstance(p, Text):
        return p.bbox()
    raise TypeError(p)


def segments(p) -> list[tuple[float, float, float, float]]:
    if isinstance(p, Line):
        return [(p.x1, p.y1, p.x2, p.y2)]
    if isinstance(p, Poly):
        pts = p.pts + ([p.pts[0]] if p.closed else [])
        return [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]
    if isinstance(p, Circle):
        n = 24
        pts = [(p.cx + p.r * math.cos(2 * math.pi * i / n), p.cy + p.r * math.sin(2 * math.pi * i / n))
               for i in range(n + 1)]
        return [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]
    return []


def arrowhead(tip: tuple[float, float], direction: tuple[float, float], owner: str | None,
              length: float = 3.0, width: float = 1.0) -> Poly:
    """Filled arrowhead with its tip at `tip`, pointing along `direction`."""
    dx, dy = direction
    n = math.hypot(dx, dy) or 1.0
    dx, dy = dx / n, dy / n
    bx, by = tip[0] - dx * length, tip[1] - dy * length
    px, py = -dy * width / 2, dx * width / 2
    return Poly([tip, (bx + px, by + py), (bx - px, by - py)], layer=DIMS, style="thin",
                closed=True, fill=True, owner=owner)
