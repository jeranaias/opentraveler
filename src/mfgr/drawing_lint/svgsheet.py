"""Read a drawing SVG into a flat, typed sheet model the rules can reason about.

Coordinates are sheet millimetres in SVG orientation: origin top-left, y down.
The reader only relies on what a printed sheet shows (line weights, dash
patterns, text, balloons), plus the balloon data attributes the review UI
needs. It does not trust the generator's own bookkeeping.

Line classes come from stroke weight and dash pattern (ISO 128 line types):
  visible  continuous, wide (>= 0.45 mm)
  hidden   dashed, two-element pattern
  center   long-dash dot (four-element pattern or a long first dash)
  cutting  long-dash dot at >= 0.45 mm (cutting-plane line)
  thin     continuous, < 0.30 mm (dimension, extension, leader, hatching)
  medium   continuous, 0.30 to 0.45 mm (balloons, title-block rules)
  border   continuous, >= 0.6 mm (frame)
An explicit class or data-layer attribute naming one of these wins.
"""

from __future__ import annotations

import logging
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

_log = logging.getLogger(__name__)

try:
    from reportlab.pdfbase.pdfmetrics import stringWidth as _RL_STRING_WIDTH
except Exception as _rl_exc:  # pragma: no cover - optional fallback logging
    _RL_STRING_WIDTH = None  # type: ignore[assignment]
    _METRICS_FALLBACK_MSG = f"reportlab stringWidth unavailable ({_rl_exc}); using approximate width table"
    _log.warning(_METRICS_FALLBACK_MSG)
else:
    _METRICS_FALLBACK_MSG = ""

MAX_SVG_BYTES = 16 * 1024 * 1024
MAX_SVG_ELEMENTS = 250_000
_DTD_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.I)


class SvgSecurityError(ValueError):
    """Raised when an untrusted SVG exceeds size/element bounds, contains a DTD, or escapes root."""


class _PathTruncated(Exception):
    """Internal control-flow exception raised when SVG path tokens end early or corrupt."""

Rect = tuple[float, float, float, float]  # x0, y0, x1, y1 with y down

LINE_CLASSES = ("visible", "hidden", "center", "cutting", "thin", "medium", "border")
GEOMETRY = ("visible", "hidden")
SYM_DEPTH, SYM_CBORE, SYM_CSINK = "↧", "⌴", "⌵"


# ---------------------------------------------------------------- primitives

@dataclass
class Seg:
    x1: float
    y1: float
    x2: float
    y2: float
    cls: str
    idx: int = 0  # source element index (document order)

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)

    def bbox(self) -> Rect:
        return (min(self.x1, self.x2), min(self.y1, self.y2), max(self.x1, self.x2), max(self.y1, self.y2))

    def angle(self) -> float:
        """Direction in degrees, folded to [0, 180)."""
        return math.degrees(math.atan2(self.y2 - self.y1, self.x2 - self.x1)) % 180.0

    def axis_aligned(self, tol_deg: float = 2.0) -> bool:
        a = self.angle()
        return min(a, abs(a - 90.0), 180.0 - a) <= tol_deg


@dataclass
class Circ:
    cx: float
    cy: float
    r: float
    cls: str
    idx: int = 0

    def bbox(self) -> Rect:
        return (self.cx - self.r, self.cy - self.r, self.cx + self.r, self.cy + self.r)


@dataclass
class Txt:
    s: str
    x: float  # anchor point (sheet)
    y: float
    size: float  # font size (em) in mm
    rot: float  # reading direction in degrees, counter-clockwise on the printed sheet (0 or 90 usual)
    box: Rect
    bold: bool = False
    in_balloon: bool = False
    idx: int = 0
    region: str = "sheet"  # sheet | title | notes | balloon (assigned after frame/title detection)

    @property
    def cap_height(self) -> float:
        return 0.718 * self.size


@dataclass
class Balloon:
    label: str
    numbers: list[int]
    char_ids: list[str]
    cx: float
    cy: float
    r: float  # half-height of the shape
    box: Rect
    tagged: bool = True
    idx: int = 0


@dataclass
class Arrow:
    tip: tuple[float, float]
    dir: tuple[float, float]  # unit vector pointing at the tip
    pts: list[tuple[float, float]]


@dataclass
class View:
    """A connected cluster of visible/hidden geometry: one view on the sheet."""
    box: Rect
    segs: list[Seg] = field(default_factory=list)
    circles: list[Circ] = field(default_factory=list)
    pictorial: bool = False

    @property
    def w(self) -> float:
        return self.box[2] - self.box[0]

    @property
    def h(self) -> float:
        return self.box[3] - self.box[1]

    def length(self, cls: str) -> float:
        return sum(s.length for s in self.segs if s.cls == cls) + \
            sum(2 * math.pi * c.r for c in self.circles if c.cls == cls)


@dataclass
class SheetModel:
    width: float
    height: float
    segs: list[Seg]
    circles: list[Circ]
    texts: list[Txt]
    balloons: list[Balloon]
    arrows: list[Arrow]
    frame: Rect = (0.0, 0.0, 0.0, 0.0)
    title: Rect | None = None
    scale: float | None = None
    scale_text: str | None = None
    views: list[View] = field(default_factory=list)
    title_segs: list[Seg] = field(default_factory=list)  # internal cell divider segments inside sm.title
    warnings: list[str] = field(default_factory=list)

    def geometry_segs(self) -> list[Seg]:
        return [s for s in self.segs if s.cls in GEOMETRY]


# ---------------------------------------------------------------- geometry helpers

def rect_overlap(a: Rect, b: Rect) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def inflate(r: Rect, d: float) -> Rect:
    return (r[0] - d, r[1] - d, r[2] + d, r[3] + d)


def rect_contains(r: Rect, x: float, y: float, pad: float = 0.0) -> bool:
    return r[0] - pad <= x <= r[2] + pad and r[1] - pad <= y <= r[3] + pad


def seg_hits_rect(x1, y1, x2, y2, r: Rect) -> bool:
    """True if the segment passes through the open interior of r (Liang-Barsky)."""
    if (x1 <= r[0] and x2 <= r[0]) or (x1 >= r[2] and x2 >= r[2]) or (y1 <= r[1] and y2 <= r[1]) or (y1 >= r[3] and y2 >= r[3]):
        return False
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


def point_seg_dist(px, py, s: Seg) -> float:
    dx, dy = s.x2 - s.x1, s.y2 - s.y1
    L2 = dx * dx + dy * dy
    if L2 < 1e-18:
        return math.hypot(px - s.x1, py - s.y1)
    t = max(0.0, min(1.0, ((px - s.x1) * dx + (py - s.y1) * dy) / L2))
    return math.hypot(px - (s.x1 + t * dx), py - (s.y1 + t * dy))


def point_circle_dist(px, py, c: Circ) -> float:
    return abs(math.hypot(px - c.cx, py - c.cy) - c.r)


def seg_intersect(a: Seg, b: Seg, end_tol: float = 0.05) -> tuple[float, float] | None:
    """Proper intersection point of two segments (not within end_tol of either's ends)."""
    x1, y1, x2, y2 = a.x1, a.y1, a.x2, a.y2
    x3, y3, x4, y4 = b.x1, b.y1, b.x2, b.y2
    d = (x2 - x1) * (y4 - y3) - (y2 - y1) * (x4 - x3)
    if abs(d) < 1e-12:
        return None
    t = ((x3 - x1) * (y4 - y3) - (y3 - y1) * (x4 - x3)) / d
    u = ((x3 - x1) * (y2 - y1) - (y3 - y1) * (x2 - x1)) / d
    la, lb = max(a.length, 1e-9), max(b.length, 1e-9)
    ea, eb = end_tol / la, end_tol / lb
    if ea < t < 1 - ea and eb < u < 1 - eb:
        return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
    return None


def ray_hit(px, py, dx, dy, s: Seg) -> float | None:
    """Forward distance (t >= 0) along ray (px,py)+t(dx,dy) to segment s, or None."""
    ex, ey = s.x2 - s.x1, s.y2 - s.y1
    den = dx * ey - dy * ex
    if abs(den) < 1e-12:
        return None
    t = ((s.x1 - px) * ey - (s.y1 - py) * ex) / den
    u = ((s.x1 - px) * dy - (s.y1 - py) * dx) / den
    if -1e-6 <= u <= 1 + 1e-6 and t >= -1e-6:
        return max(0.0, t)
    return None


# ---------------------------------------------------------------- SVG parsing

_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _floats(s: str | None) -> list[float]:
    return [float(v) for v in _NUM.findall(s or "")]


def _mm(v: str | None, default: float) -> float:
    """Parse an SVG length assuming OpenTraveler's 1 user-unit == 1 sheet mm convention.

    Unitless values and ``px`` map 1:1 to sheet millimetres so ISO 128 stroke-weight
    thresholds (0.30 / 0.45 / 0.60 mm) classify identically regardless of ``px`` suffix.
    """
    if not v:
        return default
    m = _NUM.match(v.strip())
    if not m:
        return default
    x = float(m.group(0))
    unit = v.strip()[m.end():].strip().lower()
    return {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72.0, "px": 1.0, "": 1.0}.get(unit, 1.0) * x


Mat = tuple[float, float, float, float, float, float]  # a b c d e f (SVG order)
IDENT: Mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _mul(m: Mat, n: Mat) -> Mat:
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + c * B, b * A + d * B, a * C + c * D, b * C + d * D, a * E + c * F + e, b * E + d * F + f)


def _apply(m: Mat, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _parse_transform(s: str | None) -> Mat:
    m = IDENT
    if not s:
        return m
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", s):
        v = _floats(args)
        if not v:
            continue
        if name == "translate":
            t = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0.0)
        elif name == "scale":
            sx = v[0]
            sy = v[1] if len(v) > 1 else sx
            t = (sx, 0, 0, sy, 0, 0)
        elif name == "rotate":
            a = math.radians(v[0])
            r = (math.cos(a), math.sin(a), -math.sin(a), math.cos(a), 0, 0)
            if len(v) >= 3:
                cx, cy = v[1], v[2]
                t = _mul(_mul((1, 0, 0, 1, cx, cy), r), (1, 0, 0, 1, -cx, -cy))
            else:
                t = r
        elif name == "matrix" and len(v) == 6:
            t = tuple(v)  # type: ignore[assignment]
        else:
            continue
        m = _mul(m, t)  # type: ignore[arg-type]
    return m


def _style_dict(el: ET.Element) -> dict[str, str]:
    out = {}
    for part in (el.get("style") or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = v.strip()
    return out


INHERITED = ("stroke", "stroke-width", "stroke-dasharray", "fill", "font-size", "font-weight", "font-family",
             "text-anchor", "visibility")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def classify_line(width: float, dash: list[float], hint: str = "") -> str:
    h = hint.lower()
    for c in LINE_CLASSES:
        if c in h:
            return c
    if "dim" in h or "leader" in h or "hatch" in h:
        return "thin"
    if dash and any(d > 0 for d in dash):
        if len(dash) >= 4 or dash[0] >= 6.0:
            return "cutting" if width >= 0.45 else "center"
        return "hidden"
    if width >= 0.6:
        return "border"
    if width >= 0.45:
        return "visible"
    if width >= 0.30:
        return "medium"
    return "thin"


def _path_points(d: str, *, warnings: list[str] | None = None) -> list[list[tuple[float, float]]]:
    """Flatten SVG path data into polylines (curves and arcs sampled)."""
    toks = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d)
    polys: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []
    x = y = sx = sy = 0.0
    cmd = ""
    i = 0
    last_ctrl = None

    def num() -> float:
        nonlocal i
        if i >= len(toks):
            raise _PathTruncated(f"truncated SVG path data near command {cmd!r}")
        try:
            v = float(toks[i])
        except ValueError as exc:
            raise _PathTruncated(f"malformed path token {toks[i]!r} after {cmd!r}") from exc
        i += 1
        return v

    try:
        while i < len(toks):
            t = toks[i]
            if re.match(r"[A-Za-z]", t):
                cmd = t
                i += 1
                if cmd in "Zz":
                    if cur:
                        cur.append((sx, sy))
                        polys.append(cur)
                        cur = []
                    x, y = sx, sy
                    continue
            rel = cmd.islower()
            C = cmd.upper()
            if C == "M":
                nx, ny = num(), num()
                if rel:
                    nx, ny = x + nx, y + ny
                if cur:
                    polys.append(cur)
                cur = [(nx, ny)]
                x, y, sx, sy = nx, ny, nx, ny
                cmd = "l" if rel else "L"
            elif C == "L":
                nx, ny = num(), num()
                if rel:
                    nx, ny = x + nx, y + ny
                cur.append((nx, ny))
                x, y = nx, ny
            elif C == "H":
                nx = num()
                x = x + nx if rel else nx
                cur.append((x, y))
            elif C == "V":
                ny = num()
                y = y + ny if rel else ny
                cur.append((x, y))
            elif C in "CSQT":
                if C == "C":
                    p = [num() for _ in range(6)]
                elif C == "S":
                    p = [num() for _ in range(4)]
                elif C == "Q":
                    p = [num() for _ in range(4)]
                else:
                    p = [num() for _ in range(2)]
                if rel:
                    p = [v + (x if k % 2 == 0 else y) for k, v in enumerate(p)]
                if C == "C":
                    c1, c2, e = (p[0], p[1]), (p[2], p[3]), (p[4], p[5])
                elif C == "S":
                    c1 = (2 * x - last_ctrl[0], 2 * y - last_ctrl[1]) if last_ctrl else (x, y)
                    c2, e = (p[0], p[1]), (p[2], p[3])
                elif C == "Q":
                    q, e = (p[0], p[1]), (p[2], p[3])
                    c1 = (x + 2 / 3 * (q[0] - x), y + 2 / 3 * (q[1] - y))
                    c2 = (e[0] + 2 / 3 * (q[0] - e[0]), e[1] + 2 / 3 * (q[1] - e[1]))
                else:
                    e = (p[0], p[1])
                    c1 = c2 = ((x + e[0]) / 2, (y + e[1]) / 2)
                for k in range(1, 9):
                    tt = k / 8
                    mt = 1 - tt
                    px = mt ** 3 * x + 3 * mt * mt * tt * c1[0] + 3 * mt * tt * tt * c2[0] + tt ** 3 * e[0]
                    py = mt ** 3 * y + 3 * mt * mt * tt * c1[1] + 3 * mt * tt * tt * c2[1] + tt ** 3 * e[1]
                    cur.append((px, py))
                last_ctrl = c2
                x, y = e
                continue
            elif C == "A":
                rx, ry, phi, fa, fs, nx, ny = num(), num(), num(), num(), num(), num(), num()
                if rel:
                    nx, ny = x + nx, y + ny
                cur.extend(_arc_points(x, y, rx, ry, phi, int(fa), int(fs), nx, ny))
                x, y = nx, ny
            else:
                i += 1
            last_ctrl = None
    except _PathTruncated as exc:
        msg = str(exc)
        _log.warning("%s", msg)
        if warnings is not None:
            warnings.append(msg)
    if cur:
        polys.append(cur)
    return [p for p in polys if len(p) >= 2]


def _arc_points(x1, y1, rx, ry, phi, fa, fs, x2, y2, n: int = 24) -> list[tuple[float, float]]:
    """Endpoint-parameterised elliptical arc (SVG spec F.6.5) sampled to points."""
    if rx == 0 or ry == 0:
        return [(x2, y2)]
    rx, ry = abs(rx), abs(ry)
    p = math.radians(phi)
    cp, sp = math.cos(p), math.sin(p)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = x1p ** 2 / rx ** 2 + y1p ** 2 / ry ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num_ = rx ** 2 * ry ** 2 - rx ** 2 * y1p ** 2 - ry ** 2 * x1p ** 2
    den = rx ** 2 * y1p ** 2 + ry ** 2 * x1p ** 2
    co = math.sqrt(max(0.0, num_ / den)) if den else 0.0
    if fa == fs:
        co = -co
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not fs and dt > 0:
        dt -= 2 * math.pi
    elif fs and dt < 0:
        dt += 2 * math.pi
    out = []
    for k in range(1, n + 1):
        t = t1 + dt * k / n
        ex, ey = rx * math.cos(t), ry * math.sin(t)
        out.append((cp * ex - sp * ey + cx, sp * ex + cp * ey + cy))
    return out


def _fit_circle(pts: list[tuple[float, float]]) -> tuple[float, float, float, float] | None:
    """Least-squares circle; returns (cx, cy, r, max_residual)."""
    n = len(pts)
    if n < 6:
        return None
    sx = sum(p[0] for p in pts) / n
    sy = sum(p[1] for p in pts) / n
    u = [p[0] - sx for p in pts]
    v = [p[1] - sy for p in pts]
    suu = sum(a * a for a in u)
    svv = sum(b * b for b in v)
    suv = sum(a * b for a, b in zip(u, v))
    suuu = sum(a ** 3 for a in u)
    svvv = sum(b ** 3 for b in v)
    suvv = sum(a * b * b for a, b in zip(u, v))
    svuu = sum(b * a * a for a, b in zip(u, v))
    det = suu * svv - suv * suv
    if abs(det) < 1e-12:
        return None
    rhs1 = 0.5 * (suuu + suvv)
    rhs2 = 0.5 * (svvv + svuu)
    uc = (rhs1 * svv - rhs2 * suv) / det
    vc = (suu * rhs2 - suv * rhs1) / det
    cx, cy = uc + sx, vc + sy
    r = math.sqrt(uc * uc + vc * vc + (suu + svv) / n)
    res = max(abs(math.hypot(p[0] - cx, p[1] - cy) - r) for p in pts)
    return cx, cy, r, res


_METRICS_WARNED = False
_FALLBACK_SYMBOL_ADVANCE = 0.95
_FALLBACK_SYMBOLS = set("⌴↧⌵│⏥⟂⊥↗⌰∥⌖√⌓⌒⎯∠⌭○")


def _text_width(s: str, size: float, bold: bool) -> float:
    global _METRICS_WARNED
    if _RL_STRING_WIDTH is not None:
        return _RL_STRING_WIDTH(s, "Helvetica-Bold" if bold else "Helvetica", size)
    if not _METRICS_WARNED:
        _METRICS_WARNED = True
        _log.warning("Using fallback text-width table in svgsheet: %s", _METRICS_FALLBACK_MSG)
    narrow = set("iIlj1.,:;!|'\" ")
    wide = set("MWmw@#%&QGOD")
    w = 0.0
    scale_b = 1.05 if bold else 1.0
    for ch in s:
        if ch in _FALLBACK_SYMBOLS:
            w += _FALLBACK_SYMBOL_ADVANCE * size
        elif ch in narrow:
            w += 0.28 * size * scale_b
        elif ch in wide:
            w += 0.80 * size * scale_b
        else:
            w += 0.56 * size * scale_b
    return w


def _expand_numbers(label: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"[,\s]+", label.strip()):
        m = re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            out.extend(range(a, b + 1) if b >= a else [a, b])
        elif part.isdigit():
            out.append(int(part))
    return out


class _Reader:
    def __init__(self, root: ET.Element):
        self.root = root
        self.segs: list[Seg] = []
        self.circles: list[Circ] = []
        self.arrows: list[Arrow] = []
        self.balloons: list[Balloon] = []
        self.items: list[tuple] = []  # ordered: ("text", dict) | ("glyph", [pts], parent_id)
        self.warnings: list[str] = []
        self.idx = 0
        self.by_id: dict[str, ET.Element] = {}
        count = 0
        for node in root.iter():
            count += 1
            if count > MAX_SVG_ELEMENTS:
                raise SvgSecurityError(f"SVG exceeds element budget of {MAX_SVG_ELEMENTS} nodes")
            nid = node.get("id")
            if nid:
                self.by_id.setdefault(nid, node)

    def run(self, base: Mat):
        self._walk(self.root, base, {}, in_font_group=False, balloon=None, parent=0)

    def _walk(
        self,
        el,
        m: Mat,
        inh: dict,
        in_font_group: bool,
        balloon,
        parent: int,
        use_stack: frozenset[str] = frozenset(),
        use_depth: int = 0,
    ):
        tag = _local(el.tag)
        attrs = dict(inh)
        st = _style_dict(el)
        for k in INHERITED:
            if el.get(k) is not None:
                attrs[k] = el.get(k)
            if k in st:
                attrs[k] = st[k]
        disp = (el.get("display") or st.get("display") or "").strip().lower()
        if disp == "none":
            return
        vis_attr = (attrs.get("visibility") or "").strip().lower()
        hint = " ".join(filter(None, [el.get("class"), el.get("data-layer"), inh.get("_hint")]))
        attrs["_hint"] = hint
        m = _mul(m, _parse_transform(el.get("transform")))
        self.idx += 1
        if self.idx > MAX_SVG_ELEMENTS:
            raise SvgSecurityError(f"SVG traversal exceeds element budget of {MAX_SVG_ELEMENTS} nodes")
        my_id = self.idx
        if tag == "use":
            href = el.get("href") or el.get("{http://www.w3.org/1999/xlink}href") or ""
            ref_id = href.lstrip("#").strip()
            if ref_id and ref_id in self.by_id and ref_id not in use_stack and use_depth < 16:
                ux, uy = _mm(el.get("x"), 0.0), _mm(el.get("y"), 0.0)
                um = _mul(m, (1.0, 0.0, 0.0, 1.0, ux, uy))
                ref_el = self.by_id[ref_id]
                ref_tag = _local(ref_el.tag)
                next_stack = use_stack | {ref_id}
                if ref_tag in ("symbol", "g"):
                    font_group = in_font_group or ref_el.get("font-family") is not None
                    for ch in ref_el:
                        self._walk(ch, um, attrs, font_group, balloon, my_id, next_stack, use_depth + 1)
                else:
                    self._walk(ref_el, um, attrs, in_font_group, balloon, my_id, next_stack, use_depth + 1)
            return
        if tag == "g":
            font_group = in_font_group or el.get("font-family") is not None or "font-family" in st
            bal = balloon
            if "balloon" in (el.get("class") or "") or el.get("data-balloon") is not None:
                bal = {"label": el.get("data-balloon") or "", "ids": el.get("data-characteristic-id") or "",
                       "shape": None, "texts": [], "idx": my_id}
            for ch in el:
                self._walk(ch, m, attrs, font_group, bal, my_id, use_stack, use_depth)
            if bal is not None and bal is not balloon:
                self._finish_balloon(bal)
            return
        if tag in ("defs", "clipPath", "mask", "symbol", "title", "desc", "metadata", "style"):
            return
        if "watermark" in (el.get("class") or "").split():
            return
        if vis_attr in ("hidden", "collapse"):
            return
        sw = attrs.get("stroke-width")
        width = _mm(sw, 1.0) if sw is not None else 1.0
        scale = math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) or 1.0
        width *= scale
        dash_s = attrs.get("stroke-dasharray")
        dash = [] if not dash_s or dash_s == "none" else [d * scale for d in _floats(dash_s)]
        stroke = attrs.get("stroke", "none")
        fill = attrs.get("fill", "black")
        if tag == "text":
            self._text(el, m, attrs, balloon, parent)
            return
        pts_list: list[list[tuple[float, float]]] = []
        closed = False
        if tag == "line":
            p = [(_mm(el.get("x1"), 0), _mm(el.get("y1"), 0)), (_mm(el.get("x2"), 0), _mm(el.get("y2"), 0))]
            pts_list = [p]
        elif tag in ("polyline", "polygon"):
            v = _floats(el.get("points"))
            p = list(zip(v[0::2], v[1::2]))
            closed = tag == "polygon"
            if closed and p:
                p = p + [p[0]]
            pts_list = [p]
        elif tag == "rect":
            x, y = _mm(el.get("x"), 0), _mm(el.get("y"), 0)
            w, h = _mm(el.get("width"), 0), _mm(el.get("height"), 0)
            if stroke in (None, "none"):
                return  # background fill
            pts_list = [[(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]]
            closed = True
        elif tag in ("circle", "ellipse"):
            cx, cy = _mm(el.get("cx"), 0), _mm(el.get("cy"), 0)
            rx = _mm(el.get("r") or el.get("rx"), 0)
            ry = _mm(el.get("r") or el.get("ry"), 0)
            if balloon is not None:
                c = _apply(m, cx, cy)
                balloon["shape"] = ("circle", c[0], c[1], rx * scale)
                return
            if tag == "circle" and abs(m[0] - m[3]) < 1e-9 and abs(m[1] + m[2]) < 1e-9:
                c = _apply(m, cx, cy)
                cls = classify_line(width, dash, hint)
                if stroke not in (None, "none"):
                    self.circles.append(Circ(c[0], c[1], rx * scale, cls, my_id))
                return
            pts_list = [[(cx + rx * math.cos(2 * math.pi * k / 48), cy + ry * math.sin(2 * math.pi * k / 48))
                         for k in range(49)]]
        elif tag == "path":
            pts_list = _path_points(el.get("d") or "", warnings=self.warnings)
        else:
            for ch in el:
                self._walk(ch, m, attrs, in_font_group, balloon, my_id, use_stack, use_depth)
            return
        pts_list = [[_apply(m, *p) for p in pl] for pl in pts_list]
        if balloon is not None and balloon["shape"] is None:
            allp = [p for pl in pts_list for p in pl]
            balloon["shape"] = ("poly", allp)
            return
        if in_font_group and tag in ("polyline", "path", "line") and fill == "none":
            self.items.append(("glyph", pts_list, parent, my_id))
            return
        is_filled = fill not in (None, "none", "#ffffff", "#fff", "white") and tag in ("polygon", "path")
        if is_filled and len(pts_list) == 1:
            p = pts_list[0]
            uniq = p[:-1] if len(p) > 1 and p[0] == p[-1] else p
            if len(uniq) == 3 and _is_dark_fill(fill):
                self.arrows.append(_arrow(uniq))
                return
        if stroke in (None, "none"):
            return
        cls = classify_line(width, dash, hint)
        for pl in pts_list:
            fit = _fit_circle(pl[:-1] if pl[0] == pl[-1] else pl) if len(pl) >= 13 and \
                math.hypot(pl[0][0] - pl[-1][0], pl[0][1] - pl[-1][1]) < 1e-3 else None
            if fit and fit[3] < max(0.01, 0.01 * fit[2]):
                self.circles.append(Circ(fit[0], fit[1], fit[2], cls, my_id))
                continue
            for a, b in zip(pl, pl[1:]):
                if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-9:
                    self.segs.append(Seg(a[0], a[1], b[0], b[1], cls, my_id))

    def _text(self, el, m: Mat, attrs: dict, balloon, parent: int):
        s = "".join(el.itertext())
        if not s.strip():
            return
        size = _mm(attrs.get("font-size"), 3.5)
        x, y = _mm(el.get("x"), 0), _mm(el.get("y"), 0)
        bold = (attrs.get("font-weight") or "").lower() in ("bold", "700", "800", "900")
        anchor = attrs.get("text-anchor", "start")
        rec = {"s": s, "x": x, "y": y, "size": size, "bold": bold, "anchor": anchor, "m": m,
               "balloon": balloon is not None, "parent": parent, "idx": self.idx,
               "owner": el.get("data-owner") or attrs.get("data-owner")}
        if balloon is not None:
            balloon["texts"].append(rec)
        self.items.append(("text", rec, parent, self.idx))

    def _finish_balloon(self, bal):
        shape = bal["shape"]
        if shape is None:
            return
        if shape[0] == "circle":
            _, cx, cy, r = shape
            box = (cx - r, cy - r, cx + r, cy + r)
        else:
            pts = shape[1]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            box = (min(xs), min(ys), max(xs), max(ys))
            cx, cy, r = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2, (box[3] - box[1]) / 2
        label = bal["label"] or "".join(t["s"] for t in bal["texts"]).strip()
        ids = [i for i in re.split(r"[\s,;]+", bal["ids"]) if i]
        self.balloons.append(Balloon(label, _expand_numbers(label), ids, cx, cy, r, box, True, bal["idx"]))


def _is_dark_fill(fill: str | None) -> bool:
    """True for ink-dark fills (arrowheads, datum triangles), False for transparent/url/unknown/light fills."""
    if not fill:
        return False
    f = fill.strip().lower()
    if f in ("none", "transparent", "currentcolor") or "(" in f:
        return False
    if f in ("black", "#000", "#000000", "#111", "#111111", "#222", "#222222"):
        return True
    m3 = re.fullmatch(r"#([0-9a-f]{3})", f)
    if m3:
        hx = "".join(c * 2 for c in m3.group(1))
    else:
        m6 = re.fullmatch(r"#([0-9a-f]{6})", f)
        hx = m6.group(1) if m6 else ""
    if hx:
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        return (r + g + b) / 3.0 < 120.0
    return False


def _arrow(p: list[tuple[float, float]]) -> Arrow:
    """Resolve triangle arrowhead tip: choose the symmetry apex (equal incident sides),
    breaking equilateral ties by shortest opposite base."""
    def _apex_key(k: int) -> tuple[float, float]:
        a, b = p[(k + 1) % 3], p[(k + 2) % 3]
        d1 = math.dist(p[k], a)
        d2 = math.dist(p[k], b)
        opp = math.dist(a, b)
        return (round(abs(d1 - d2), 3), opp)

    k = min(range(3), key=_apex_key)
    tip = p[k]
    a, b = p[(k + 1) % 3], p[(k + 2) % 3]
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    dx, dy = tip[0] - mx, tip[1] - my
    n = math.hypot(dx, dy) or 1.0
    return Arrow(tip, (dx / n, dy / n), list(p))


def _glyph_symbol(strokes: list[list[tuple[float, float]]]) -> str:
    if len(strokes) >= 3:
        return SYM_DEPTH
    if len(strokes) == 1:
        n = len(strokes[0])
        if n == 4:
            return SYM_CBORE
        if n == 3:
            return SYM_CSINK
    return "?"


def _build_text(rec: dict, s: str | None = None, width_override: float | None = None) -> Txt:
    s = rec["s"] if s is None else s
    size, bold, m = rec["size"], rec["bold"], rec["m"]
    w = _text_width(s, size, bold) if width_override is None else width_override
    u0 = {"start": 0.0, "middle": -w / 2, "end": -w}.get(rec["anchor"], 0.0)
    x, y = rec["x"], rec["y"]
    corners = [(x + u0, y - 0.70 * size), (x + u0 + w, y - 0.70 * size), (x + u0 + w, y + 0.30 * size),
               (x + u0, y + 0.30 * size)]
    pts = [_apply(m, *c) for c in corners]
    xs, ys = [q[0] for q in pts], [q[1] for q in pts]
    ax, ay = _apply(m, x, y)
    ux, uy = _apply(m, x + 1, y)
    rot = (-math.degrees(math.atan2(uy - ay, ux - ax))) % 360.0
    if abs(rot - 360) < 0.5:
        rot = 0.0
    region = "partslist" if rec.get("owner") == "partslist" else "sheet"
    return Txt(s, ax, ay, size, round(rot, 1), (min(xs), min(ys), max(xs), max(ys)), bold, rec["balloon"],
               rec["idx"], region=region)


def _merge_texts(items: list[tuple]) -> list[Txt]:
    """Join the runs one label was split into (the generator draws symbols such as
    depth and counterbore as strokes between text runs on one baseline)."""
    out: list[Txt] = []
    cur: dict | None = None  # {"rec": first rec, "s": str, "end_u": float, "glyphs": [...]}

    def local_u(rec, gx, gy):
        # position along the first run's baseline in text-local units
        m = rec["m"]
        a, b, c, d, e, f = m
        det = a * d - b * c or 1.0
        lx = (d * (gx - e) - c * (gy - f)) / det
        ly = (-b * (gx - e) + a * (gy - f)) / det
        return lx, ly

    def flush():
        nonlocal cur
        if cur is not None:
            r = cur["rec"]
            out.append(_build_text(r, cur["s"], cur["end_u"] - cur["start_u"]))
        cur = None

    for it in items:
        if it[0] == "glyph":
            if cur is not None:
                cur["glyphs"].append(it[1])
            continue
        rec = it[1]
        if rec["balloon"]:
            flush()
            continue
        w = _text_width(rec["s"], rec["size"], rec["bold"])
        joined = False
        if cur is not None:
            r0 = cur["rec"]
            same = (r0["parent"] == rec["parent"] and abs(r0["size"] - rec["size"]) < 1e-6
                    and r0["bold"] == rec["bold"] and r0["anchor"] == rec["anchor"] == "start")
            if same:
                # the new run's anchor in the first run's frame
                gx, gy = _apply(rec["m"], rec["x"], rec["y"])
                lx, ly = local_u(r0, gx, gy)
                rot_same = all(abs(p - q) < 1e-6 for p, q in zip(r0["m"][:4], rec["m"][:4]))
                gap = lx - cur["end_u"]
                if rot_same and abs(ly - r0["y"]) < 0.05 and -0.3 <= gap <= 1.25 * rec["size"]:
                    if cur["glyphs"]:
                        sym = _glyph_symbol([s for g in cur["glyphs"] for s in g])
                        cur["s"] = cur["s"].rstrip() + " " + sym + " " + rec["s"].lstrip()
                        joined = True
                    elif gap <= 0.6 * rec["size"]:
                        cur["s"] = cur["s"] + (" " if gap > 0.15 * rec["size"] else "") + rec["s"]
                        joined = True
                    if joined:
                        cur["end_u"] = lx + w
                        cur["glyphs"] = []
        if not joined:
            flush()
            u_off = {"start": 0.0, "middle": -w / 2.0, "end": -w}.get(rec["anchor"], 0.0)
            cur = {"rec": rec, "s": rec["s"], "start_u": rec["x"] + u_off, "end_u": rec["x"] + u_off + w, "glyphs": []}
            if rec["anchor"] != "start":
                flush()
    flush()
    for t in out:
        t.s = re.sub(r"\s+", " ", t.s).strip()
    return [t for t in out if t.s]


# ---------------------------------------------------------------- sheet structure

def _find_frame(sm: SheetModel) -> Rect:
    hs = [s for s in sm.segs if s.cls == "border" and abs(s.y1 - s.y2) < 0.05 and s.length > 0.5 * sm.width]
    vs = [s for s in sm.segs if s.cls == "border" and abs(s.x1 - s.x2) < 0.05 and s.length > 0.5 * sm.height]
    if len(hs) >= 2 and len(vs) >= 2:
        return (min(s.x1 for s in vs), min(s.y1 for s in hs), max(s.x1 for s in vs), max(s.y1 for s in hs))
    return (10.0, 10.0, sm.width - 10.0, sm.height - 10.0)


_TB_WORDS = re.compile(r"^(PART (NUMBER|NO\.?)|DWG\.? NO\.?|DRAWING (NUMBER|NO\.?)|TITLE|REV|SCALE|SHEET|SIZE)$")


def _find_title(sm: SheetModel) -> Rect | None:
    fr = sm.frame
    midy = (fr[1] + fr[3]) / 2
    cands = [s for s in sm.segs if s.cls in ("medium", "border", "thin", "visible") and abs(s.y1 - s.y2) < 0.05
             and abs(max(s.x1, s.x2) - fr[2]) < 0.8 and s.y1 > midy and s.length < 0.9 * (fr[2] - fr[0])]
    labels = [t for t in sm.texts if t.box[1] > midy and _TB_WORDS.match(t.s.upper())]
    if cands:
        x0 = min(min(s.x1, s.x2) for s in cands)
        y0 = min(s.y1 for s in cands)
        if labels:
            y0 = min(y0, min(t.box[1] for t in labels if t.box[0] >= x0 - 1) - 1.0) if any(
                t.box[0] >= x0 - 1 for t in labels) else y0
        return (x0, y0, fr[2], fr[3])
    if labels:
        x0 = min(t.box[0] for t in labels) - 2
        y0 = min(t.box[1] for t in labels) - 2
        return (x0, y0, fr[2], fr[3])
    return None


_SCALE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)(?![\d.])")


def _find_scale(sm: SheetModel) -> tuple[float | None, str | None]:
    if sm.title is None:
        return None, None
    tb_texts = [t for t in sm.texts if rect_contains(sm.title, (t.box[0] + t.box[2]) / 2, (t.box[1] + t.box[3]) / 2)]
    label = next((t for t in tb_texts if t.s.upper().startswith("SCALE")), None)
    best = None
    for t in tb_texts:
        m = _SCALE.search(t.s)
        if not m or re.search(r"\d{4}-\d\d", t.s):
            continue
        d = 0.0 if label is None else math.hypot(t.x - label.x, t.y - label.y)
        if t is label:
            d = -1
        if best is None or d < best[0]:
            best = (d, m)
    if best is None:
        return None, None
    a, b = float(best[1].group(1)), float(best[1].group(2))
    return (a / b if b else None), best[1].group(0).replace(" ", "")


def _cluster(boxes: list[Rect], gap: float) -> list[list[int]]:
    """Union-find of boxes whose gap is <= `gap`, bucketed on a grid with sweep-line pruning."""
    n = len(boxes)
    if n == 0:
        return []
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    half = gap / 2.0
    ib = [(b[0] - half, b[1] - half, b[2] + half, b[3] + half) for b in boxes]
    cell = max(gap * 2.0, 4.0)
    grid: dict[tuple[int, int], list[int]] = {}
    for i, bb in enumerate(ib):
        gx0, gx1 = int(bb[0] // cell), int(bb[2] // cell)
        gy0, gy1 = int(bb[1] // cell), int(bb[3] // cell)
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                key = (gx, gy)
                bucket = grid.get(key)
                if bucket is None:
                    grid[key] = [i]
                else:
                    bucket.append(i)
    for members in grid.values():
        m = len(members)
        if m < 2:
            continue
        if m > 12:
            members.sort(key=lambda idx: ib[idx][0])
        for a_i in range(m):
            i = members[a_i]
            bi = ib[i]
            bi0, bi1, bi2, bi3 = bi
            ri = find(i)
            for b_i in range(a_i + 1, m):
                j = members[b_i]
                bj = ib[j]
                if m > 12 and bj[0] > bi2:
                    break
                rj = find(j)
                if ri == rj:
                    continue
                if bi0 <= bj[2] and bj[0] <= bi2 and bi1 <= bj[3] and bj[1] <= bi3:
                    parent[ri] = rj
                    ri = rj
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _pictorial_by_label(sm: SheetModel, views: list) -> None:
    """The sheet names its pictorial ('ISOMETRIC VIEW  SCALE ..', centred under it). When
    that label is there it decides: the view standing on the label is the pictorial and no
    other view is. The stroke heuristic alone takes a plan view whose outline is all
    splines and slots (no true circle: an airfoil rib, a skin panel) for a pictorial, and
    the sheet then looks empty to LAY-12."""
    labels = [t for t in sm.texts if re.search(r"\bISOMETRIC\b|\bPICTORIAL\b", t.s.upper())]
    if not labels or not views:
        return
    pic_all: set[int] = set()
    matched_any = False
    for t in labels:
        cx = (t.box[0] + t.box[2]) / 2
        above = [v for v in views if v.box[3] <= t.box[1] + 1.0 and v.box[0] - 2 <= cx <= v.box[2] + 2]
        if not above:
            continue
        matched_any = True
        pic = min(above, key=lambda v: t.box[1] - v.box[3])
        # Multi-body pictorials (e.g. disconnected kits) split into multiple small oblique clusters
        # sharing the same horizontal column directly above the ISOMETRIC label.
        span_x0 = min(t.box[0] - 40.0, pic.box[0] - 20.0)
        span_x1 = max(t.box[2] + 40.0, pic.box[2] + 20.0)
        span_y0 = min(pic.box[1], t.box[1] - 110.0)
        for v in views:
            if v is pic or (
                v.pictorial
                and v.box[3] <= t.box[1] + 1.0
                and v.box[1] >= span_y0
                and v.box[0] >= span_x0
                and v.box[2] <= span_x1
            ):
                pic_all.add(id(v))
    if matched_any:
        for v in views:
            v.pictorial = id(v) in pic_all


def _find_views(sm: SheetModel) -> list[View]:
    tb = sm.title
    items: list = []
    for s in sm.segs:
        if s.cls in GEOMETRY and not (tb and rect_overlap(s.bbox(), inflate(tb, -0.5))):
            items.append(s)
    for c in sm.circles:
        if c.cls in GEOMETRY and not (tb and rect_overlap(c.bbox(), inflate(tb, -0.5))):
            items.append(c)
    if not items:
        return []
    groups = _cluster([it.bbox() for it in items], gap=2.5)
    views = []
    for g in groups:
        segs = [items[i] for i in g if isinstance(items[i], Seg)]
        circles = [items[i] for i in g if isinstance(items[i], Circ)]
        bbs = [items[i].bbox() for i in g]
        box = (min(b[0] for b in bbs), min(b[1] for b in bbs), max(b[2] for b in bbs), max(b[3] for b in bbs))
        if (box[2] - box[0]) < 3 and (box[3] - box[1]) < 3 and len(g) < 4:
            continue
        v = View(box, segs, circles)
        vis = [s for s in segs if s.cls == "visible"]
        tot = sum(s.length for s in vis) or 1.0
        oblique = sum(s.length for s in vis if not s.axis_aligned(2.0))
        # a pictorial shows holes and turned diameters as ellipses, never as true circles;
        # an end view's circles drawn as polylines put many short oblique strokes in segs
        n_round = sum(1 for c in circles if c.cls == "visible")
        v.pictorial = n_round == 0 and oblique / tot > 0.45
        views.append(v)
    _pictorial_by_label(sm, views)
    # geometry inside another view's outline (holes, pockets) belongs to that view
    merged = True
    while merged:
        merged = False
        views.sort(key=lambda v: -(v.w * v.h))
        for i, big in enumerate(views):
            for j in range(i + 1, len(views)):
                small = views[j]
                bb = inflate(big.box, 1.0)
                if bb[0] <= small.box[0] and bb[1] <= small.box[1] and small.box[2] <= bb[2] and small.box[3] <= bb[3]:
                    big.segs += small.segs
                    big.circles += small.circles
                    del views[j]
                    merged = True
                    break
            if merged:
                break
        if not merged:
            # merge broken-view halves that share identical vertical extents and are bridged by a
            # horizontal centreline across a compact conventional break gap (<= 10 mm)
            cl_h = [s for s in sm.segs if s.cls == "center" and abs(s.y1 - s.y2) < 0.2]
            for i, a in enumerate(views):
                for j in range(i + 1, len(views)):
                    b = views[j]
                    if a.pictorial or b.pictorial:
                        continue
                    left, right = (a, b) if a.box[0] < b.box[0] else (b, a)
                    gap = right.box[0] - left.box[2]
                    if 0.0 < gap <= 10.0 and abs(left.box[1] - right.box[1]) < 0.6 and abs(left.box[3] - right.box[3]) < 0.6:
                        if any(min(s.x1, s.x2) <= left.box[2] + 0.5 and max(s.x1, s.x2) >= right.box[0] - 0.5
                               and left.box[1] <= s.y1 <= left.box[3] for s in cl_h):
                            left.box = (left.box[0], min(left.box[1], right.box[1]),
                                        right.box[2], max(left.box[3], right.box[3]))
                            left.segs += right.segs
                            left.circles += right.circles
                            del views[j if right is b else i]
                            merged = True
                            break
                if merged:
                    break
    views.sort(key=lambda v: (v.box[1], v.box[0]))
    return views


_ZONE_LABEL = re.compile(r"^(?:[1-9]|1[0-2]|[A-F])$")


def _find_revblock(sm: SheetModel) -> Rect | None:
    """Detect an ASME Y14.35 Revision Block anchored top-right inside the frame."""
    fr = sm.frame
    hdr = next((t for t in sm.texts if t.s.strip().upper() == "REVISIONS"
                and t.box[0] > (fr[0] + fr[2]) * 0.5 and t.box[1] < fr[1] + 20.0), None)
    if hdr is None:
        return None
    midy = (fr[1] + fr[3]) / 2.0
    cands = [s for s in sm.segs if s.cls in ("medium", "border", "thin") and abs(s.y1 - s.y2) < 0.05
             and abs(max(s.x1, s.x2) - fr[2]) < 0.8 and fr[1] - 0.5 <= s.y1 <= midy and s.length < 0.6 * (fr[2] - fr[0])]
    if not cands:
        return None
    x0 = min(min(s.x1, s.x2) for s in cands)
    y1 = max(s.y1 for s in cands)
    return (x0, fr[1], fr[2], y1)


def _in_zone_channel(sm: SheetModel, box: Rect) -> bool:
    """True when `box` sits inside the ASME Y14.100 alphanumeric zone channel outside `sm.frame`."""
    fr = sm.frame
    if fr[0] <= 11.0:
        return False  # non-zoned standard 10 mm frame
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    outside_inner = not rect_contains(fr, cx, cy)
    inside_outer = 6.0 <= box[0] and 6.0 <= box[1] and box[2] <= sm.width - 6.0 and box[3] <= sm.height - 6.0
    return outside_inner and inside_outer


def _assign_regions(sm: SheetModel) -> None:
    tb = sm.title
    rb = _find_revblock(sm)
    notes_head = [t for t in sm.texts if re.match(r"^NOTES?\s*[:(]?", t.s.upper()) and not t.in_balloon]
    for t in sm.texts:
        cx, cy = (t.box[0] + t.box[2]) / 2, (t.box[1] + t.box[3]) / 2
        if t.region == "partslist":
            continue
        if t.in_balloon:
            t.region = "balloon"
        elif tb and rect_contains(tb, cx, cy):
            t.region = "title"
        elif rb and rect_contains(rb, cx, cy):
            t.region = "title"
        elif _ZONE_LABEL.match(t.s.strip()) and _in_zone_channel(sm, t.box):
            t.region = "zone"
        else:
            t.region = "sheet"
    for h in notes_head:
        if h.region != "sheet":
            continue
        h.region = "notes"
        # the block below the heading: texts that start at or right of its left edge, stacked downwards
        col = sorted([t for t in sm.texts if t.region == "sheet" and t is not h and t.rot == 0
                      and t.box[0] >= h.box[0] - 0.5 and t.box[0] <= h.box[0] + 12 and t.y > h.y],
                     key=lambda t: t.y)
        last_y = h.y
        for t in col:
            if t.y - last_y > 2.6 * t.size:
                break
            t.region = "notes"
            last_y = t.y


def _contain_svg_path(raw: str | Path, upload_root: str | Path | None = None) -> Path:
    """Validate and resolve an SVG file path against null bytes, DTDs, symlinks, and optional root."""
    s = str(raw).strip()
    if not s:
        raise SvgSecurityError("SVG path cannot be empty")
    if "\x00" in s:
        raise SvgSecurityError("SVG path must not contain null bytes")
    norm = s.replace("\\", "/")
    if upload_root is not None:
        if ".." in Path(norm).parts:
            raise SvgSecurityError(f"SVG path must not contain parent traversal: {s!r}")
        p = Path(s)
        if p.is_symlink():
            raise SvgSecurityError(f"SVG path must not be a symlink: {s!r}")
        root = Path(upload_root).resolve()
        if not root.is_dir():
            raise SvgSecurityError(f"upload_root does not exist or is not a directory: {upload_root!r}")
        cand = p if p.is_absolute() else (root / p)
        if not p.is_absolute():
            cur = root
            for part in p.parts:
                cur = cur / part
                if cur.is_symlink():
                    raise SvgSecurityError(f"SVG path traverses symlink component {cur!r}")
        resolved = cand.resolve()
        if not resolved.is_relative_to(root):
            raise SvgSecurityError(f"SVG path {s!r} escapes upload root {str(root)!r}")
        return resolved
    return Path(s)


def read_svg(path_or_text: str | Path, *, upload_root: str | Path | None = None) -> SheetModel:
    """Parse a drawing SVG file (or its text) into a SheetModel with byte, element, DTD, and path guards."""
    if isinstance(path_or_text, str) and path_or_text.lstrip().startswith("<"):
        raw_bytes = path_or_text.encode("utf-8", errors="replace")
        if len(raw_bytes) > MAX_SVG_BYTES:
            raise SvgSecurityError(f"SVG text exceeds byte budget ({len(raw_bytes)} > {MAX_SVG_BYTES})")
        if _DTD_RE.search(path_or_text):
            raise SvgSecurityError("SVG XML cannot contain DOCTYPE or ENTITY declarations")
        root = ET.fromstring(path_or_text)
    else:
        p = _contain_svg_path(path_or_text, upload_root=upload_root)
        size = p.stat().st_size
        if size > MAX_SVG_BYTES:
            raise SvgSecurityError(f"SVG file {p} exceeds byte budget ({size} > {MAX_SVG_BYTES})")
        raw_txt = p.read_text(encoding="utf-8")
        if _DTD_RE.search(raw_txt):
            raise SvgSecurityError(f"SVG file {p} contains forbidden DOCTYPE or ENTITY declarations")
        root = ET.fromstring(raw_txt)
    vb = _floats(root.get("viewBox"))
    w_mm = _mm(root.get("width"), vb[2] if len(vb) == 4 else 420.0)
    h_mm = _mm(root.get("height"), vb[3] if len(vb) == 4 else 297.0)
    base = IDENT
    if len(vb) == 4 and vb[2] and vb[3]:
        base = _mul((w_mm / vb[2], 0, 0, h_mm / vb[3], 0, 0), (1, 0, 0, 1, -vb[0], -vb[1]))
    rd = _Reader(root)
    rd.run(base)
    texts = _merge_texts(rd.items)
    # balloon texts as their own Txt records (for overlap and height checks)
    for it in rd.items:
        if it[0] == "text" and it[1]["balloon"]:
            texts.append(_build_text(it[1]))
    warnings = list(rd.warnings)
    if _RL_STRING_WIDTH is None:
        warnings.append(_METRICS_FALLBACK_MSG)
    sm = SheetModel(w_mm, h_mm, rd.segs, rd.circles, texts, rd.balloons, rd.arrows, warnings=warnings)
    _untagged_balloons(sm)
    sm.frame = _find_frame(sm)
    sm.title = _find_title(sm)
    sm.scale, sm.scale_text = _find_scale(sm)
    if sm.title is not None:
        inner = inflate(sm.title, -0.3)

        def inside(r: Rect) -> bool:
            return inner[0] <= r[0] and inner[1] <= r[1] and r[2] <= inner[2] and r[3] <= inner[3]

        sm.title_segs = [s for s in sm.segs if inside(s.bbox())]
        sm.segs = [s for s in sm.segs if not inside(s.bbox())]
        sm.circles = [c for c in sm.circles if not inside(c.bbox())]
        sm.arrows = [a for a in sm.arrows if not rect_contains(inner, *a.tip)]
    _assign_regions(sm)
    sm.views = _find_views(sm)
    return sm


def _untagged_balloons(sm: SheetModel) -> None:
    """Numbered circles drawn without balloon tags still count as balloons."""
    keep = []
    used: set[int] = set()
    for c in sm.circles:
        if c.cls in ("medium", "thin") and 2.0 <= c.r <= 7.0:
            inside = [
                t for t in sm.texts
                if not t.in_balloon
                and id(t) not in used
                and re.fullmatch(r"\d+(\s*[-–]\s*\d+)?", t.s)
                and math.hypot((t.box[0] + t.box[2]) / 2 - c.cx, (t.box[1] + t.box[3]) / 2 - c.cy) < 0.6 * c.r
            ]
            if inside:
                for t in inside:
                    used.add(id(t))
                    t.in_balloon = True
                lbl = " ".join(t.s for t in inside) if len(inside) > 1 else inside[0].s
                nums: list[int] = []
                for t in inside:
                    nums.extend(_expand_numbers(t.s))
                sm.balloons.append(Balloon(lbl, nums, [], c.cx, c.cy, c.r,
                                           c.bbox(), tagged=False, idx=c.idx))
                continue
        keep.append(c)
    sm.circles = keep
