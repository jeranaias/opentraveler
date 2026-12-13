"""Sheet primitives in sheet millimetres (origin bottom-left, y up).

Every exporter (SVG, PDF, DXF) draws the same primitive list, so the three
files cannot disagree, and the self-checks run on exactly what is exported.
"""

from __future__ import annotations

import functools
import math
from dataclasses import dataclass, field

from reportlab.pdfbase.pdfmetrics import stringWidth

# Standard ISO metric (A-series) and ANSI imperial drawing sheet dimensions (width, height) in mm.
ISO_SHEET_SERIES: tuple[str, ...] = ("A4", "A3", "A2", "A1", "A0")
ANSI_SHEET_SERIES: tuple[str, ...] = ("A", "B", "C", "D")

SHEET_DIMENSIONS: dict[str, tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
    "A0": (1189.0, 841.0),
    "A": (279.4, 215.9),
    "B": (431.8, 279.4),
    "C": (558.8, 431.8),
    "D": (863.6, 558.8),
}


def sheet_series(units: str = "mm") -> tuple[str, ...]:
    """Return the standard drawing sheet series for `units` ('mm' -> ISO A4..A0, 'in' -> ANSI A..D)."""
    return ANSI_SHEET_SERIES if (units or "").strip().lower() in ("in", "inch", "inches") else ISO_SHEET_SERIES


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
    "hidden_thin": (0.22, (2.2, 1.2)),
    "center": (0.25, (10.0, 1.5, 2.0, 1.5)),
    "phantom": (0.28, (12.0, 2.0, 2.0, 2.0, 2.0, 2.0)),
    "thin_ref": (0.20, (4.0, 2.0)),
    "cutting": (0.60, (12.0, 2.0, 2.5, 2.0, 2.5, 2.0)),
    "thin": (0.25, None),
    "hatch": (0.16, None),
    "hairline": (0.13, None),
    "border": (0.70, None),
    "medium": (0.35, None),
}

FONT = "Helvetica"
FONT_BOLD = "Helvetica-Bold"

# Characters drawn as vector glyphs (not in the base-14 PDF fonts).
SYMBOLS = {"⌴": "counterbore", "↧": "depth", "⌵": "countersink", "│": "frame", "⏥": "flatness",
           "⟂": "perpendicularity", "⊥": "perpendicularity", "↗": "runout", "⌰": "total_runout", "∥": "parallelism", "⌖": "position", "√": "surface",
           "⌓": "profile_surface", "⌒": "profile_line", "⎯": "straightness", "∠": "angularity", "⌭": "cylindricity", "○": "circularity"}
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
    stroke_rgb: tuple[float, float, float] | None = None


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
    stroke_rgb: tuple[float, float, float] | None = None
    fill_alpha: float = 1.0


@dataclass
class Circle:
    cx: float
    cy: float
    r: float
    layer: str = VISIBLE
    style: str = "visible"
    owner: str | None = None
    tag: dict | None = None  # balloon metadata (SVG data- attributes)
    fill: bool = False
    stroke_rgb: tuple[float, float, float] | None = None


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

    def __post_init__(self) -> None:
        if self.rot not in (0, 90):
            raise ValueError(f"Text.rot must be 0 or 90, got {self.rot!r}")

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


@functools.lru_cache(maxsize=4096)
def _char_width(ch: str, font: str, size: float) -> float:
    if ch in SYMBOLS:
        return SYMBOL_ADVANCE * size
    return float(stringWidth(ch, font, size))


def text_width(s: str, size: float, bold: bool = False) -> float:
    font = FONT_BOLD if bold else FONT
    return sum(_char_width(ch, font, size) for ch in s)


def symbol_strokes(kind: str, size: float) -> list[list[tuple[float, float]]]:
    """Vector strokes for a symbol glyph, in (u, v) mm relative to the glyph's
    baseline origin (u right, v up). Every non-frame glyph fits within
    ``[0, SYMBOL_ADVANCE * size]`` horizontally."""
    h = 0.72 * size  # cap height
    w = 0.80 * size
    m = 0.08 * size
    if kind == "counterbore":
        return [[(m, h), (m, 0.0), (w - m, 0.0), (w - m, h)]]
    if kind == "countersink":
        return [[(m, h), (w / 2, 0.0), (w - m, h)]]
    s = size
    if kind == "surface":  # basic surface texture symbol, material removal required (Y14.36)
        return [[(0.05 * s, 0.42 * h), (0.28 * s, 0.0), (0.70 * s, 1.25 * h), (0.90 * s, 1.25 * h)],
                [(0.15 * s, 0.23 * h), (0.44 * s, 0.23 * h)]]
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
    if kind == "straightness":
        return [[(0.08 * s, 0.36 * s), (0.87 * s, 0.36 * s)]]
    if kind == "angularity":
        return [[(0.85 * s, 0.0), (0.10 * s, 0.0), (0.78 * s, h)]]
    if kind == "circularity":
        import math as _m
        c, r = (0.475 * s, 0.36 * s), 0.30 * s
        return [[(c[0] + r * _m.cos(2 * _m.pi * i / 20), c[1] + r * _m.sin(2 * _m.pi * i / 20)) for i in range(21)]]
    if kind == "cylindricity":
        import math as _m
        c, r = (0.475 * s, 0.36 * s), 0.24 * s
        circ = [(c[0] + r * _m.cos(2 * _m.pi * i / 20), c[1] + r * _m.sin(2 * _m.pi * i / 20)) for i in range(21)]
        return [circ, [(0.08 * s, 0.02 * s), (0.34 * s, h)], [(0.61 * s, 0.02 * s), (0.87 * s, h)]]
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
    # Fast AABB reject before Liang-Barsky clipping
    if (x1 <= r[0] and x2 <= r[0]) or (x1 >= r[2] and x2 >= r[2]) or (y1 <= r[1] and y2 <= r[1]) or (y1 >= r[3] and y2 >= r[3]):
        return False
    # Liang-Barsky clipping
    dx, dy = x2 - x1, y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - r[0]), (dx, r[2] - x1), (-dy, y1 - r[1]), (dy, r[3] - y1)):
        if -1e-12 < p < 1e-12:
            if q <= 0:
                return False
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return False
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return False
                if t < t1:
                    t1 = t
    return t1 - t0 > 1e-6


def prim_bbox(p) -> Rect:
    if isinstance(p, Line):
        return (min(p.x1, p.x2), min(p.y1, p.y2), max(p.x1, p.x2), max(p.y1, p.y2))
    if isinstance(p, Poly):
        if not p.pts:
            # An empty polyline carries no geometry: report a zero-area rect so one
            # degenerate primitive cannot abort a whole sheet bbox pass.
            return (0.0, 0.0, 0.0, 0.0)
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
        if not p.pts:
            # Nothing to draw: an empty polyline contributes no segments and must
            # not index ``p.pts[0]`` when closing the loop.
            return []
        pts = p.pts + ([p.pts[0]] if p.closed else [])
        return [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]
    if isinstance(p, Circle):
        n = 24
        pts = [(p.cx + p.r * math.cos(2 * math.pi * i / n), p.cy + p.r * math.sin(2 * math.pi * i / n))
               for i in range(n + 1)]
        return [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]
    if isinstance(p, Text):
        return []
    raise TypeError(p)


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


def wrap_text(s: str, size: float, max_w: float, bold: bool = False) -> list[str]:
    """Word-wrap ``s`` so every line fits inside ``max_w`` mm at font ``size`` without ellipsis."""
    if max_w <= 0:
        raise ValueError(f"max_w must be positive, got {max_w!r}")
    text = " ".join(str(s or "").split())
    if not text:
        return [""]
    font = FONT_BOLD if bold else FONT
    if text_width(text, size, bold) <= max_w:
        return [text]
    space_w = _char_width(" ", font, size)
    words = text.split(" ")
    lines: list[str] = []
    cur = ""
    cur_w = 0.0
    for word in words:
        word_w = text_width(word, size, bold)
        if cur:
            if cur_w + space_w + word_w <= max_w:
                cur = f"{cur} {word}"
                cur_w += space_w + word_w
                continue
            lines.append(cur)
            cur = ""
            cur_w = 0.0
        if word_w <= max_w:
            cur = word
            cur_w = word_w
        else:
            # Split an overlong token (e.g. long code or hyphenated spec) without truncating
            buf = ""
            buf_w = 0.0
            for ch in word:
                chw = _char_width(ch, font, size)
                if buf and buf_w + chw > max_w:
                    lines.append(buf)
                    buf = ch
                    buf_w = chw
                else:
                    buf += ch
                    buf_w += chw
            cur = buf
            cur_w = buf_w
    if cur:
        lines.append(cur)
    return lines or [text]
