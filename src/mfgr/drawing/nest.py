"""Manufacturing nest layout drawings — a dedicated document type separate from part drawings.

Ingests multi-part nested sheet layouts (directly from ``NestInput`` or from multi-layer DXFs
with SHEET, CUT, SCRIBE, DRILL, USED and LABELS layers), computes gross & used-zone material
utilisation, remnant dimensions, inside-before-outside cut order, runs automated shop-floor
checks (NST-01..NST-05), and renders a true ISO 5455 scaled nest verification sheet (SVG, PDF,
DXF) obeying the >= 40% sheet-width view-scale rule.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from mfgr.drawing import titleblock as tb
from mfgr.drawing.export import write_dxf, write_pdf, write_svg
from mfgr.drawing.scale import ScaleChoice, choose_sheet_and_scale
from mfgr.drawing.sheet import (
    BORDER,
    CENTER,
    DIMS,
    HIDDEN,
    TEXT,
    VISIBLE,
    Circle,
    Line,
    Poly,
    Rect,
    Sheet,
    Text,
    arrowhead,
    rect_inflate,
    rects_overlap,
    seg_hits_rect,
    text_width,
    wrap_text,
)
from mfgr.model import ShopConfig

_log = logging.getLogger(__name__)

Pt = tuple[float, float]


class NestDxfWriteError(OSError):
    """Raised when writing a manufacturing nest DXF fails atomically."""


class NestPathError(ValueError):
    """Raised when a nest DXF path fails containment or traversal checks."""


_NEST_WRITE_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_NEST_LOCKS_GUARD = threading.Lock()


def _nest_lock(nest_id: str, revision: str) -> threading.Lock:
    """Return a per-(nest_id, revision) lock protecting concurrent artifact writes."""
    key = (nest_id, revision)
    with _NEST_LOCKS_GUARD:
        lock = _NEST_WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _NEST_WRITE_LOCKS[key] = lock
        return lock


def _contain_dxf_path(raw: str | Path, upload_root: str | Path | None = None) -> Path:
    """Validate and resolve a DXF path against traversal escapes, symlinks, and optional upload root."""
    s = str(raw).strip()
    if not s:
        raise NestPathError("DXF path cannot be empty")
    if "\x00" in s:
        raise NestPathError("DXF path must not contain null bytes")
    norm = s.replace("\\", "/")
    if ".." in Path(norm).parts:
        raise NestPathError(f"DXF path must not contain parent traversal: {s!r}")
    p = Path(s)
    if p.is_symlink():
        raise NestPathError(f"DXF path must not be a symlink: {s!r}")
    if upload_root is not None:
        root = Path(upload_root).resolve()
        if not root.is_dir():
            raise NestPathError(f"upload_root does not exist or is not a directory: {upload_root!r}")
        cand = p if p.is_absolute() else (root / p)
        if not p.is_absolute():
            cur = root
            for part in p.parts:
                cur = cur / part
                if cur.is_symlink():
                    raise NestPathError(f"DXF path traverses symlink component {cur!r}")
        resolved = cand.resolve()
        if not resolved.is_relative_to(root):
            raise NestPathError(f"DXF path {s!r} escapes upload root {str(root)!r}")
        return resolved
    return p.resolve()


# ---------------------------------------------------------------- Data model (own document type)


class NestPartRef(BaseModel):
    """Links a nest code (e.g. 'P01') to a released part number and revision."""

    part_number: str
    revision: str = "A"
    description: str = ""
    material: str | None = None
    thickness_mm: float | None = None
    warp_angle_deg: float | None = None


class NestPart(BaseModel):
    """One placed part instance on a nested sheet (coordinates in sheet mm, origin bottom-left)."""

    nest_id: str  # e.g. "P01"
    part_number: str = ""
    revision: str = ""
    description: str = ""
    outer: list[Pt]  # closed polygon ring
    holes: list[list[Pt]] = Field(default_factory=list)
    drills: list[tuple[float, float, float]] = Field(default_factory=list)  # (cx, cy, dia_mm)
    scribes: list[list[Pt]] = Field(default_factory=list)
    cut_order: int | None = None  # optional explicit profile cut sequence (1..N)
    thickness_mm: float | None = None  # required part thickness (NST-07)
    warp_angle_deg: float | None = None  # required composite ply warp/fibre angle (NST-08)
    placed_angle_deg: float | None = None  # actual placed angle on the ply nest sheet (NST-08)
    warp_tol_deg: float | None = None  # per-ply angular tolerance override (NST-08)
    instance_id: str | None = None  # optional unique cut-list instance key across sheets (NST-06)


class CutStep(BaseModel):
    """One sequenced operation in the sheet cut order."""

    order: int
    kind: Literal["drill", "scribe", "cutout", "profile"]
    nest_id: str
    part_number: str
    start_xy: Pt
    length_mm: float = 0.0


class NestCheck(BaseModel):
    """Result of one automated nest check (NST-01..NST-05)."""

    id: str
    name: str
    ok: bool
    severity: Literal["critical", "major", "minor"] = "major"
    findings: list[str] = Field(default_factory=list)


class NestMetrics(BaseModel):
    """Computed material utilisation, remnant, gap and path-length statistics."""

    part_count: int
    stock_area_mm2: float
    net_part_area_mm2: float
    used_length_mm: float
    used_area_mm2: float
    remnant_length_mm: float
    remnant_width_mm: float
    gross_utilisation_pct: float
    used_utilisation_pct: float
    min_part_gap_mm: float | None = None
    total_cut_length_mm: float


class NestInput(BaseModel):
    """Input definition for a manufacturing sheet nest layout."""

    nest_id: str
    revision: str = "A"
    description: str = ""
    project: str | None = None
    dxf_path: str | None = None
    material_code: str
    stock_length_mm: float
    stock_width_mm: float
    stock_thickness_mm: float
    margin_mm: float = 10.0
    kerf_mm: float = 3.175  # router bit / cutting kerf diameter (mm)
    bridge_tab_mm: float = 0.0
    process: Literal["cnc_router", "laser", "waterjet", "plasma", "knife"] = "cnc_router"
    thickness_tol_mm: float = 0.5  # allowed part vs stock thickness deviation (NST-07)
    warp_tol_deg: float = 2.0  # allowed composite ply warp/grain angular deviation (NST-08)
    warp_symmetric_180: bool = True  # True: fibre warp angle is symmetric under 180 deg rotation
    part_map: dict[str, NestPartRef] = Field(default_factory=dict)
    parts: list[NestPart] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    cam_dxf: str | None = None
    warp_direction: str | None = None
    general_tol_note: str | None = None
    revisions: list[tuple[str, str, str, str, str]] | None = None
    status: str | None = None
    checked_by: str = ""
    approved_by: str = ""
    content_hash: str = ""
    signer_record: dict | None = None


def compute_nest_content_hash(nest: NestInput) -> str:
    """Compute a deterministic SHA-256 content hash over the nest specification and part geometry."""
    payload = {
        "nest_id": nest.nest_id,
        "revision": nest.revision,
        "description": nest.description,
        "material_code": nest.material_code,
        "stock": (nest.stock_length_mm, nest.stock_width_mm, nest.stock_thickness_mm),
        "margin_mm": nest.margin_mm,
        "kerf_mm": nest.kerf_mm,
        "process": nest.process,
        "part_map": {
            k: v.model_dump(mode="json")
            for k, v in sorted(nest.part_map.items())
        },
        "parts": [
            p.model_dump(mode="json")
            for p in nest.parts
        ],
        "notes": list(nest.notes),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _is_verified_nest_release(nest: NestInput) -> bool:
    """Verify independent checker/approver identities, revision match, and SHA-256 integrity."""
    chk = nest.checked_by.strip()
    app = nest.approved_by.strip()
    if not chk or not app or chk.lower() == app.lower():
        return False
    rec = nest.signer_record
    if not isinstance(rec, dict):
        return False
    if str(rec.get("rev") or nest.revision).strip() != nest.revision.strip():
        return False
    if str(rec.get("checked_by") or "").strip() != chk or str(rec.get("approved_by") or "").strip() != app:
        return False
    expected = compute_nest_content_hash(nest)
    if str(rec.get("content_hash") or "").strip() != expected:
        return False
    if nest.content_hash.strip() and nest.content_hash.strip() != expected:
        return False
    return True


class NestDocument(BaseModel):
    """Standalone manufacturing nest layout document — intentionally separate from part Drawing."""

    doc_type: Literal["nest_layout"] = "nest_layout"
    nest_id: str
    revision: str
    description: str
    material: str
    stock_mm: tuple[float, float, float]
    process: str
    sheet_size: str
    scale: str
    width_share: float
    meets_width_rule: bool
    metrics: NestMetrics
    cut_order: list[CutStep]
    parts_index: list[dict]
    checks: list[NestCheck]
    svg_path: str = ""
    pdf_path: str = ""
    dxf_path: str = ""
    master_dxf_path: str = ""


@dataclass
class NestSheetOut:
    document: NestDocument
    sheet: Sheet
    choice: ScaleChoice
    summary: dict
    date: str = ""
    date_source: str = ""


# ---------------------------------------------------------------- 2D Polygon geometry helpers


def _poly_area(pts: list[Pt]) -> float:
    if len(pts) < 3:
        return 0.0
    a = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        a += x1 * y2 - x2 * y1
    return abs(a) * 0.5


def _poly_perimeter(pts: list[Pt], closed: bool = True) -> float:
    if len(pts) < 2:
        return 0.0
    segs = list(zip(pts, pts[1:])) + ([(pts[-1], pts[0])] if closed and pts[0] != pts[-1] else [])
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in segs)


def _poly_bbox(pts: list[Pt]) -> Rect:
    if not pts:
        raise ValueError("cannot compute bounding box of an empty polygon")
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _point_in_poly(pt: Pt, poly: list[Pt]) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _pt_seg_dist(p: Pt, a: Pt, b: Pt) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 < 1e-12:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _seg_seg_dist(a: Pt, b: Pt, c: Pt, d: Pt) -> float:
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    if (orient(a, b, c) * orient(a, b, d) < 0) and (orient(c, d, a) * orient(c, d, b) < 0):
        return 0.0
    return min(_pt_seg_dist(a, c, d), _pt_seg_dist(b, c, d), _pt_seg_dist(c, a, b), _pt_seg_dist(d, a, b))


def _poly_edges(poly: list[Pt]) -> list[tuple[Pt, Pt]]:
    if len(poly) < 2:
        return []
    pts = poly[:-1] if len(poly) > 2 and poly[0] == poly[-1] else poly
    out: list[tuple[Pt, Pt]] = []
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        if math.hypot(b[0] - a[0], b[1] - a[1]) >= 1e-9:
            out.append((a, b))
    return out


class _SegGrid:
    """Uniform spatial grid indexing 2D line segments for O(1)-expected rect hit queries."""

    def __init__(self, segs: list[tuple[float, float, float, float]], cell_size: float = 20.0) -> None:
        self.cell_size = max(1.0, float(cell_size))
        self.segs = segs
        self.cells: dict[tuple[int, int], list[int]] = {}
        cs = self.cell_size
        for idx, (x1, y1, x2, y2) in enumerate(segs):
            gx0 = math.floor(min(x1, x2) / cs)
            gx1 = math.floor(max(x1, x2) / cs)
            gy0 = math.floor(min(y1, y2) / cs)
            gy1 = math.floor(max(y1, y2) / cs)
            for gx in range(gx0, gx1 + 1):
                for gy in range(gy0, gy1 + 1):
                    self.cells.setdefault((gx, gy), []).append(idx)

    def hits_rect(self, bb: Rect) -> bool:
        cs = self.cell_size
        gx0 = math.floor(bb[0] / cs)
        gx1 = math.floor(bb[2] / cs)
        gy0 = math.floor(bb[1] / cs)
        gy1 = math.floor(bb[3] / cs)
        seen: set[int] = set()
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                for idx in self.cells.get((gx, gy), ()):
                    if idx in seen:
                        continue
                    seen.add(idx)
                    if seg_hits_rect(*self.segs[idx], bb):
                        return True
        return False


def _bbox_gap(b1: Rect, b2: Rect) -> float:
    dx = max(b1[0] - b2[2], b2[0] - b1[2], 0.0)
    dy = max(b1[1] - b2[3], b2[1] - b1[3], 0.0)
    return math.hypot(dx, dy)


def _poly_poly_dist(p1: list[Pt], p2: list[Pt], cutoff: float = math.inf) -> float:
    # Fast exact bbox lower-bound pruning before containment / edge-edge checks
    if not p1 or not p2:
        return math.inf
    bb1, bb2 = _poly_bbox(p1), _poly_bbox(p2)
    g0 = _bbox_gap(bb1, bb2)
    if g0 >= cutoff:
        return g0
    if g0 == 0.0 and (any(_point_in_poly(p, p2) for p in p1) or any(_point_in_poly(p, p1) for p in p2)):
        return 0.0
    e1, e2 = _poly_edges(p1), _poly_edges(p2)
    best = cutoff
    e2_bb = [
        (c, d, min(c[0], d[0]), min(c[1], d[1]), max(c[0], d[0]), max(c[1], d[1]))
        for c, d in e2
    ]
    for a, b in e1:
        ax0, ax1 = (a[0], b[0]) if a[0] <= b[0] else (b[0], a[0])
        ay0, ay1 = (a[1], b[1]) if a[1] <= b[1] else (b[1], a[1])
        if _bbox_gap((ax0, ay0, ax1, ay1), bb2) >= best:
            continue
        for c, d, cx0, cy0, cx1, cy1 in e2_bb:
            if ax0 - cx1 >= best or cx0 - ax1 >= best or ay0 - cy1 >= best or cy0 - ay1 >= best:
                continue
            dd = _seg_seg_dist(a, b, c, d)
            if dd < best:
                best = dd
                if best == 0.0:
                    return 0.0
    return best


def _best_interior_point(part: NestPart) -> tuple[Pt, float]:
    """Grid-searched visual centre inside ``part.outer`` and outside all holes, maximizing
    clearance to every boundary edge."""
    x0, y0, x1, y1 = _poly_bbox(part.outer)
    edges = _poly_edges(part.outer)
    for h in part.holes:
        edges.extend(_poly_edges(h))
    nx, ny = 15, 15
    best_pt = ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
    best_d = -1.0
    for i in range(1, nx):
        px = x0 + (x1 - x0) * i / nx
        for j in range(1, ny):
            py = y0 + (y1 - y0) * j / ny
            pt = (px, py)
            if not _point_in_poly(pt, part.outer):
                continue
            if any(_point_in_poly(pt, h) for h in part.holes):
                continue
            d = min((_pt_seg_dist(pt, a, b) for a, b in edges), default=0.0)
            for dx, dy, dia in part.drills:
                d = min(d, math.hypot(px - dx, py - dy) - dia / 2.0)
            if d > best_d:
                best_d = d
                best_pt = pt
    return best_pt, max(best_d, 0.0)


def _fast_dxf_label_point(part: NestPart) -> Pt:
    """Fast O(edges) interior label point for DXF export; falls back to 15x15 grid only when needed."""
    if not part.outer:
        return (0.0, 0.0)
    x0, y0, x1, y1 = _poly_bbox(part.outer)
    cands = [((x0 + x1) * 0.5, (y0 + y1) * 0.5)]
    if len(part.outer) >= 3:
        n = len(part.outer)
        cands.append((sum(pt[0] for pt in part.outer) / n, sum(pt[1] for pt in part.outer) / n))
    edges = _poly_edges(part.outer)
    for h in part.holes:
        edges.extend(_poly_edges(h))
    min_clear = min(5.0, max(1.5, 0.12 * min(x1 - x0, y1 - y0)))
    for pt in cands:
        if not _point_in_poly(pt, part.outer):
            continue
        if any(_point_in_poly(pt, h) for h in part.holes):
            continue
        d = min((_pt_seg_dist(pt, a, b) for a, b in edges), default=0.0)
        for dx, dy, dia in part.drills:
            d = min(d, math.hypot(pt[0] - dx, pt[1] - dy) - dia / 2.0)
        if d >= min_clear:
            return pt
    cxy, _ = _best_interior_point(part)
    return cxy


# ---------------------------------------------------------------- Multi-layer DXF I/O (ezdxf)


def write_nest_dxf(
    nest: NestInput,
    path: str | Path,
    *,
    saved_by: str = "OpenTraveler",
    watermark: str | None = None,
) -> Path:
    """Write a multi-layer CNC nest DXF with SHEET, CUT, SCRIBE, DRILL, USED and LABELS layers.

    Strips third-party library metadata (``EZDXF`` AppID, ``EZDXF_META`` dictionary and its
    ``CREATED_BY_EZDXF``/``WRITTEN_BY_EZDXF`` entries) and sets ``$LASTSAVEDBY`` to ``saved_by``
    so exported client CAM DXFs stay 100% AutoCAD/audit valid with clean owner attribution.
    """
    import ezdxf
    from ezdxf.lldxf.tagwriter import TagWriter

    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    doc.header["$INSUNITS"] = 4
    layer_defs = [
        ("SHEET", 8), ("CUT", 7), ("SCRIBE", 3), ("DRILL", 1), ("USED", 4), ("LABELS", 5),
    ]
    if watermark:
        layer_defs.append(("WATERMARK", 9))
    for lname, col in layer_defs:
        doc.layers.add(lname, color=col)
    msp = doc.modelspace()

    L, W = nest.stock_length_mm, nest.stock_width_mm
    msp.add_lwpolyline([(0, 0), (L, 0), (L, W), (0, W)], close=True, dxfattribs={"layer": "SHEET"})

    max_x = 0.0
    for p in nest.parts:
        if p.outer:
            msp.add_lwpolyline(p.outer, close=True, dxfattribs={"layer": "CUT"})
            max_x = max(max_x, max(pt[0] for pt in p.outer))
        for h in p.holes:
            msp.add_lwpolyline(h, close=True, dxfattribs={"layer": "CUT"})
        for cx, cy, dia in p.drills:
            msp.add_circle((cx, cy), dia / 2.0, dxfattribs={"layer": "DRILL"})
        for sc in p.scribes:
            if len(sc) >= 2:
                msp.add_lwpolyline(sc, close=False, dxfattribs={"layer": "SCRIBE"})
        cxy = _fast_dxf_label_point(p)
        msp.add_text(p.nest_id, height=8.0, dxfattribs={"layer": "LABELS", "insert": cxy})

    used_x = min(L, max_x + nest.margin_mm)
    msp.add_line((used_x, 0), (used_x, W), dxfattribs={"layer": "USED"})
    if watermark:
        wm_h = max(12.0, min(L, W) * 0.06)
        msp.add_text(
            str(watermark).strip(),
            height=wm_h,
            dxfattribs={"layer": "WATERMARK", "insert": (L * 0.25, W * 0.45), "rotation": 25.0},
        )

    doc.commit_pending_changes()
    doc.update_all()
    doc.header["$LASTSAVEDBY"] = saved_by or "OpenTraveler"
    if "EZDXF_META" in doc.rootdict:
        meta_obj = doc.rootdict.get("EZDXF_META")
        if hasattr(meta_obj, "items"):
            for k, v in list(meta_obj.items()):
                meta_obj.discard(k)
                if v is not None:
                    doc.objects.delete_entity(v)
        doc.rootdict.discard("EZDXF_META")
        if meta_obj is not None:
            doc.objects.delete_entity(meta_obj)
    if doc.appids.has_entry("EZDXF"):
        doc.appids.remove("EZDXF")

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / f".{out.stem}.{uuid.uuid4().hex}.tmp.dxf"
    try:
        with open(tmp, "wt", encoding=doc.output_encoding, errors="dxfreplace") as fp:
            tw = TagWriter(fp, write_handles=True, dxfversion=doc.dxfversion)
            doc.export_sections(tw)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, out)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise NestDxfWriteError(f"failed to write nest DXF {out}: {exc}") from exc
    return out


def _entity_poly(e) -> list[Pt]:
    etype = e.dxftype()
    if etype == "LWPOLYLINE":
        return [(float(p[0]), float(p[1])) for p in e.get_points("xy")]
    if etype == "POLYLINE":
        return [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in e.vertices]
    if etype == "LINE":
        p1 = (float(e.dxf.start.x), float(e.dxf.start.y))
        p2 = (float(e.dxf.end.x), float(e.dxf.end.y))
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 1e-9:
            return []
        return [p1, p2]
    if etype == "CIRCLE":
        cx, cy, r = float(e.dxf.center.x), float(e.dxf.center.y), float(e.dxf.radius)
        return [(cx + r * math.cos(2 * math.pi * k / 32), cy + r * math.sin(2 * math.pi * k / 32)) for k in range(32)]
    return []


def load_nest_dxf(
    dxf_path: str | Path,
    *,
    nest_id: str,
    material_code: str,
    stock_thickness_mm: float,
    revision: str = "A",
    description: str = "",
    margin_mm: float = 10.0,
    kerf_mm: float = 3.175,
    process: Literal["cnc_router", "laser", "waterjet", "plasma", "knife"] = "cnc_router",
    part_map: dict[str, NestPartRef] | None = None,
    upload_root: str | Path | None = None,
) -> NestInput:
    """Parse a multi-layer master nest DXF (SHEET, CUT, SCRIBE, DRILL, USED, LABELS) into NestInput."""
    import ezdxf

    safe_path = _contain_dxf_path(dxf_path, upload_root=upload_root)
    doc = ezdxf.readfile(str(safe_path))
    msp = doc.modelspace()
    sheet_polys: list[list[Pt]] = []
    cut_polys: list[list[Pt]] = []
    drills: list[tuple[float, float, float]] = []
    scribes: list[list[Pt]] = []
    labels: list[tuple[str, Pt]] = []

    for e in msp:
        layer = (e.dxf.layer or "").upper()
        etype = e.dxftype()
        if layer == "SHEET":
            pl = _entity_poly(e)
            if len(pl) >= 3:
                sheet_polys.append(pl)
        elif layer == "CUT":
            pl = _entity_poly(e)
            if len(pl) >= 3:
                cut_polys.append(pl)
        elif layer == "DRILL":
            if etype == "CIRCLE":
                drills.append((float(e.dxf.center.x), float(e.dxf.center.y), float(e.dxf.radius) * 2.0))
            elif etype == "POINT":
                drills.append((float(e.dxf.location.x), float(e.dxf.location.y), kerf_mm))
        elif layer == "SCRIBE":
            pl = _entity_poly(e)
            if len(pl) >= 2:
                scribes.append(pl)
        elif layer in ("LABELS", "LABEL", "TEXT") and etype in ("TEXT", "MTEXT"):
            txt = (e.dxf.text if etype == "TEXT" else e.text).strip()
            ins = e.dxf.insert
            if txt:
                labels.append((txt, (float(ins.x), float(ins.y))))

    # Stock outline dimensions (fail closed on empty/geometry-less DXFs)
    if sheet_polys:
        sx0, sy0, sx1, sy1 = _poly_bbox([p for pl in sheet_polys for p in pl])
        stock_L, stock_W = round(sx1 - sx0, 2), round(sy1 - sy0, 2)
    elif cut_polys:
        sx0, sy0, sx1, sy1 = _poly_bbox([p for pl in cut_polys for p in pl])
        stock_L, stock_W = round(sx1 + margin_mm, 2), round(sy1 + margin_mm, 2)
    else:
        raise ValueError(f"DXF {safe_path} contains no SHEET or CUT contour geometry")

    # Separate outer part contours from interior cutouts by polygon containment (largest area first)
    ordered = sorted(cut_polys, key=_poly_area, reverse=True)
    outers: list[list[Pt]] = []
    holes_for: dict[int, list[list[Pt]]] = {}
    for pl in ordered:
        probe = pl[0]
        parent_idx = next((i for i, o in enumerate(outers) if _point_in_poly(probe, o)), None)
        if parent_idx is not None:
            holes_for.setdefault(parent_idx, []).append(pl)
        else:
            outers.append(pl)

    pmap = dict(part_map or {})
    parts: list[NestPart] = []
    for idx, outer in enumerate(outers):
        holes = holes_for.get(idx, [])
        # Match DXF label text inside this outer polygon
        lbl = next((txt for txt, pt in labels if _point_in_poly(pt, outer)), f"P{idx + 1:02d}")
        p_drills = [d for d in drills if _point_in_poly((d[0], d[1]), outer)]
        p_scribes = [sc for sc in scribes if _point_in_poly(sc[0], outer)]
        ref = pmap.get(lbl)
        parts.append(NestPart(
            nest_id=lbl,
            part_number=ref.part_number if ref else "",
            revision=ref.revision if ref else "",
            description=ref.description if ref else "",
            outer=outer,
            holes=holes,
            drills=p_drills,
            scribes=p_scribes,
        ))

    return NestInput(
        nest_id=nest_id, revision=revision, description=description, dxf_path=str(dxf_path),
        material_code=material_code, stock_length_mm=stock_L, stock_width_mm=stock_W,
        stock_thickness_mm=stock_thickness_mm, margin_mm=margin_mm, kerf_mm=kerf_mm,
        process=process, part_map=pmap, parts=parts,
    )


def _pt_poly_dist(pt: Pt, poly: list[Pt]) -> float:
    if _point_in_poly(pt, poly):
        return 0.0
    return min((_pt_seg_dist(pt, a, b) for a, b in _poly_edges(poly)), default=math.inf)


def _parse_dxf_label(txt: str, used_codes: set[str]) -> tuple[str, str, str]:
    """Parse ``CODE [PLY (m/n)] [desc]`` cleanly, only extracting ply suffixes with explicit PLY/LAYUP markers."""
    toks = txt.split(None, 1)
    base_code = toks[0]
    rest = toks[1].strip() if len(toks) > 1 else ""
    code = base_code
    m_ply = re.match(r"^(?:PLY|LAYUP)\s*:?\s*\((\d+)/(\d+)\)\s*(.*)$", rest, re.I)
    if m_ply:
        code = f"{base_code}-P{m_ply.group(1)}"
        tail = m_ply.group(3).strip()
        rest = f"ply {m_ply.group(1)}/{m_ply.group(2)}" + (f" {tail}" if tail else "")
    elif code in used_codes:
        suf = 2
        while f"{base_code}-P{suf}" in used_codes:
            suf += 1
        code = f"{base_code}-P{suf}"
    if code in used_codes:
        suf = 2
        while f"{code}-{suf}" in used_codes:
            suf += 1
        code = f"{code}-{suf}"
    return code, base_code, rest


def parse_nest_dxf(
    dxf_path: str | Path,
    *,
    prefix: str = "P",
    split_partner_tol_mm: float = 4.0,
    upload_root: str | Path | None = None,
) -> tuple[float, float, list[dict]]:
    """Parse a multi-layer nest DXF (tolerant of varied layer names) with exact two-pass
    spatial point-in-polygon label matching and collinear split-strip pairing.

    Pass 1 assigns every DXF TEXT/MTEXT label whose insertion point lies strictly inside a
    ``CUT`` contour to that exact polygon (preserving both the nest code and the remaining
    label text as ``label_desc``).

    Pass 2 resolves any remaining unlabeled ``CUT`` contour by first checking for a collinear
    split-strip partner (e.g. a notched rib cap split into forward/aft sub-segments), renaming
    the pair ``<CODE>A`` / ``<CODE>B`` and preserving ``base_code = <CODE>`` so downstream BOM
    lookups remain exact without stealing neighbouring codes or fabricating orphan IDs.
    """
    import ezdxf

    safe_path = _contain_dxf_path(dxf_path, upload_root=upload_root)
    doc = ezdxf.readfile(str(safe_path))
    msp = doc.modelspace()
    sheet_pts: list[Pt] = []
    cut_polys: list[list[Pt]] = []
    scribes: list[list[Pt]] = []
    drills: list[tuple[float, float, float]] = []
    labels: list[tuple[float, float, str]] = []

    for e in msp:
        lay = (e.dxf.layer or "").upper()
        et = e.dxftype()
        if et in ("LWPOLYLINE", "POLYLINE"):
            pts = (
                [(float(p[0]), float(p[1])) for p in e.get_points("xy")]
                if et == "LWPOLYLINE"
                else [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in e.vertices]
            )
            if len(pts) < 2:
                continue
            if lay == "SHEET" or "STOCK" in lay or "BORDER" in lay:
                sheet_pts.extend(pts)
            elif "SCRIBE" in lay or "ENGRAVE" in lay or "GRID" in lay:
                if _poly_perimeter(pts, closed=False) >= 1e-9:
                    scribes.append(pts)
            elif any(tok in lay for tok in ("REMNANT", "USED", "NOTE", "DIM", "LABEL", "TEXT", "LEGEND", "TITLE")):
                continue
            elif len(pts) >= 3:
                cut_polys.append(pts)
        elif et == "CIRCLE":
            cx, cy, r = float(e.dxf.center.x), float(e.dxf.center.y), float(e.dxf.radius)
            if r <= 1e-6:
                continue
            if "DRILL" in lay:
                drills.append((cx, cy, 2.0 * r))
            elif any(tok in lay for tok in ("CUT", "CONTOUR", "PROFILE")):
                pts = [
                    (cx + r * math.cos(2.0 * math.pi * k / 32), cy + r * math.sin(2.0 * math.pi * k / 32))
                    for k in range(32)
                ]
                cut_polys.append(pts)
            elif "SCRIBE" in lay or "ENGRAVE" in lay:
                pts = [
                    (cx + r * math.cos(2.0 * math.pi * k / 32), cy + r * math.sin(2.0 * math.pi * k / 32))
                    for k in range(33)
                ]
                scribes.append(pts)
            else:
                _log.warning("Skipping ambiguous CIRCLE (r=%.3f, layer=%r) in %s", r, lay, safe_path)
        elif et == "LINE":
            p1 = (float(e.dxf.start.x), float(e.dxf.start.y))
            p2 = (float(e.dxf.end.x), float(e.dxf.end.y))
            if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) >= 1e-9:
                scribes.append([p1, p2])
        elif et in ("TEXT", "MTEXT"):
            txt = (e.dxf.text if et == "TEXT" else e.text).strip()
            ins = e.dxf.insert
            if txt:
                labels.append((float(ins.x), float(ins.y), txt))

    all_pts = sheet_pts or [p for pl in cut_polys for p in pl]
    if not all_pts:
        return 2440.0, 1220.0, []
    sx0, sy0, sx1, sy1 = _poly_bbox(all_pts)
    stock_L, stock_W = round(sx1 - sx0, 2), round(sy1 - sy0, 2)

    def _sh(pts: list[Pt]) -> list[Pt]:
        return [(p[0] - sx0, p[1] - sy0) for p in pts]

    cut_polys = [_sh(pl) for pl in cut_polys]
    scribes = [_sh(sc) for sc in scribes]
    drills = [(x - sx0, y - sy0, d) for x, y, d in drills]
    labels = [(x - sx0, y - sy0, t) for x, y, t in labels]

    meta = [(pl, _poly_bbox(pl), _poly_area(pl)) for pl in cut_polys if _poly_area(pl) > 25.0]
    meta.sort(key=lambda t: -t[2])
    used = [False] * len(meta)
    parts: list[dict] = []

    for i, (pl, bb, area) in enumerate(meta):
        if used[i]:
            continue
        used[i] = True
        holes: list[list[Pt]] = []
        for j in range(i + 1, len(meta)):
            if used[j]:
                continue
            pj, bbj, aj = meta[j]
            if (
                aj < area * 0.95
                and bbj[0] >= bb[0] - 1.0
                and bbj[2] <= bb[2] + 1.0
                and bbj[1] >= bb[1] - 1.0
                and bbj[3] <= bb[3] + 1.0
                and _point_in_poly(pj[0], pl)
            ):
                holes.append(pj)
                used[j] = True
        p_drills = [d for d in drills if _point_in_poly((d[0], d[1]), pl)]
        p_scribes = [
            sc
            for sc in scribes
            if len(sc) >= 2
            and _point_in_poly(((sc[0][0] + sc[-1][0]) * 0.5, (sc[0][1] + sc[-1][1]) * 0.5), pl)
        ]
        parts.append({
            "nest_id": "",
            "base_code": "",
            "label_desc": "",
            "outer": pl,
            "holes": holes,
            "drills": p_drills,
            "scribes": p_scribes,
            "bbox": bb,
        })

    # Pass 1: Strict point-in-polygon label assignment
    used_lbl = [False] * len(labels)
    used_codes: set[str] = set()
    for p in parts:
        pl = p["outer"]
        bb = p["bbox"]
        cx0, cy0 = 0.5 * (bb[0] + bb[2]), 0.5 * (bb[1] + bb[3])
        cands = []
        for li, (lx, ly, txt) in enumerate(labels):
            if used_lbl[li]:
                continue
            if _point_in_poly((lx, ly), pl):
                cands.append((math.hypot(lx - cx0, ly - cy0), li, txt))
        if cands:
            cands.sort()
            _, best_li, txt = cands[0]
            used_lbl[best_li] = True
            code, base_code, rest = _parse_dxf_label(txt, used_codes)
            p["nest_id"] = code
            p["base_code"] = base_code
            p["label_desc"] = rest
            used_codes.add(code)

    # Pass 2: Collinear split-strip pairing for remaining unlabeled contours, then strict edge-distance fallback
    split_paired: set[int] = set()
    for p in parts:
        if p["nest_id"]:
            continue
        bb = p["bbox"]
        pw, ph = bb[2] - bb[0], bb[3] - bb[1]
        is_horiz = pw > ph * 3.0 and ph <= 35.0
        is_vert = ph > pw * 3.0 and pw <= 35.0
        partner: dict | None = None
        best_gap = math.inf
        if is_horiz or is_vert:
            for q in parts:
                if q is p or not q["nest_id"] or id(q) in split_paired:
                    continue
                qbb = q["bbox"]
                qw, qh = qbb[2] - qbb[0], qbb[3] - qbb[1]
                if is_horiz and qw > qh * 3.0 and abs(ph - qh) <= 2.5:
                    if abs(bb[1] - qbb[1]) <= split_partner_tol_mm and abs(bb[3] - qbb[3]) <= split_partner_tol_mm:
                        gap = max(bb[0] - qbb[2], qbb[0] - bb[2], 0.0)
                        if gap <= 220.0 and gap < best_gap:
                            best_gap, partner = gap, q
                elif is_vert and qh > qw * 3.0 and abs(pw - qw) <= 2.5:
                    if abs(bb[0] - qbb[0]) <= split_partner_tol_mm and abs(bb[2] - qbb[2]) <= split_partner_tol_mm:
                        gap = max(bb[1] - qbb[3], qbb[1] - bb[3], 0.0)
                        if gap <= 220.0 and gap < best_gap:
                            best_gap, partner = gap, q
        if partner is not None:
            base = partner["base_code"] or partner["nest_id"]
            bdesc = partner["label_desc"]
            # Order A (lower coordinate / forward segment) and B (higher coordinate / aft segment)
            p_first = (bb[0] < partner["bbox"][0]) if is_horiz else (bb[1] < partner["bbox"][1])
            used_codes.discard(partner["nest_id"])
            if p_first:
                p["nest_id"], partner["nest_id"] = f"{base}A", f"{base}B"
                p["label_desc"] = f"{bdesc} (fwd seg)".strip()
                partner["label_desc"] = f"{bdesc} (aft seg)".strip()
            else:
                partner["nest_id"], p["nest_id"] = f"{base}A", f"{base}B"
                partner["label_desc"] = f"{bdesc} (fwd seg)".strip()
                p["label_desc"] = f"{bdesc} (aft seg)".strip()
            p["base_code"] = base
            partner["base_code"] = base
            split_paired.add(id(p))
            split_paired.add(id(partner))
            used_codes.update({p["nest_id"], partner["nest_id"]})
            continue

        # Fallback: unused label strictly within 12 mm of polygon boundary
        best_li, best_d = None, 12.0
        for li, (lx, ly, _txt) in enumerate(labels):
            if used_lbl[li]:
                continue
            d = _pt_poly_dist((lx, ly), p["outer"])
            if d < best_d:
                best_d, best_li = d, li
        if best_li is not None:
            used_lbl[best_li] = True
            code, base_code, rest = _parse_dxf_label(labels[best_li][2], used_codes)
            p["nest_id"] = code
            p["base_code"] = base_code
            p["label_desc"] = rest
            used_codes.add(code)
        else:
            n = 1
            while f"{prefix}{n:02d}" in used_codes:
                n += 1
            code = f"{prefix}{n:02d}"
            p["nest_id"] = code
            p["base_code"] = code
            used_codes.add(code)

    return stock_L, stock_W, parts


def _rotate_part_dict(p: dict, deg: float) -> dict:
    """Rotate all geometry of a parsed nest part dict by ``deg`` CCW and normalize bbox to (0, 0)."""
    outer_in = p.get("outer")
    if not outer_in or len(outer_in) < 3:
        raise ValueError(f"nest part {p.get('nest_id', '<unknown>')!r} has missing or degenerate outer contour")
    rad = math.radians(deg)
    ca, sa = math.cos(rad), math.sin(rad)

    def _rot(pt: Pt) -> Pt:
        return (pt[0] * ca - pt[1] * sa, pt[0] * sa + pt[1] * ca)

    outer = [_rot(pt) for pt in outer_in]
    holes = [[_rot(pt) for pt in hl] for hl in (p.get("holes") or [])]
    drills = [(*_rot((x, y)), d) for x, y, d in (p.get("drills") or [])]
    scribes = [[_rot(pt) for pt in sc] for sc in (p.get("scribes") or [])]
    x0, y0, x1, y1 = _poly_bbox(outer)
    pw, ph = x1 - x0, y1 - y0
    prior_deg = float(p.get("rotated_deg", 0.0) or 0.0)
    return {
        **p,
        "outer": [(x - x0, y - y0) for x, y in outer],
        "holes": [[(x - x0, y - y0) for x, y in hl] for hl in holes],
        "drills": [(x - x0, y - y0, d) for x, y, d in drills],
        "scribes": [[(x - x0, y - y0) for x, y in sc] for sc in scribes],
        "w": pw,
        "h": ph,
        "bbox": (0.0, 0.0, pw, ph),
        "rotated_deg": round((prior_deg + deg) % 360.0, 2),
    }


def repack_nest_to_bed(
    raw_parts: list[dict],
    *,
    stock_length_mm: float = 2500.0,
    stock_width_mm: float = 1250.0,
    margin_mm: float = 20.0,
    gap_mm: float = 14.0,
    align_warp_by_scribes: bool = False,
    align_symmetric_twins: bool = False,
) -> list[list[dict]]:
    """Repack parsed nest parts onto standard-size router bed sheets with optional spar-scribe
    ``0° WARP`` alignment and L/R twin orientation consistency."""
    norm: list[dict] = []
    for idx_p, p in enumerate(raw_parts):
        if not isinstance(p, dict) or not p.get("outer") or len(p["outer"]) < 3:
            raise ValueError(f"raw_parts[{idx_p}] missing valid outer polygon (>= 3 points)")
        bb = p.get("bbox") or _poly_bbox(p["outer"])
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        deg = 0.0
        if align_warp_by_scribes and max(w, h) > 600.0 and p.get("scribes"):
            # Dominant long internal scribe line defines spar/ruling warp axis
            long_sc = []
            for sc in p["scribes"]:
                if len(sc) >= 2:
                    length = _poly_perimeter(sc, closed=False)
                    if length >= 250.0:
                        ang = math.degrees(math.atan2(sc[-1][1] - sc[0][1], sc[-1][0] - sc[0][0])) % 180.0
                        long_sc.append((length, ang))
            if long_sc:
                long_sc.sort(reverse=True)
                dom_ang = long_sc[0][1]
                # Rotate oblique primary skins so spar scribe aligns strictly to 0° (sheet +X)
                if 5.0 < dom_ang < 85.0 or 95.0 < dom_ang < 175.0:
                    deg = -dom_ang if dom_ang <= 90.0 else (180.0 - dom_ang)
        # Rotate narrow vertical strips or tall parts onto horizontal 0° sheet X axis
        if deg == 0.0 and ((w <= 35.0 and h > 150.0) or (h > stock_width_mm - 2.0 * margin_mm and w <= stock_width_mm - 2.0 * margin_mm)):
            deg = 90.0
        norm.append(_rotate_part_dict(p, deg))

    if align_symmetric_twins:
        # Align L/R twin panels using an immutable pre-pass snapshot so rotation is order-independent
        snapshot = list(norm)
        aligned: list[dict] = []
        for i, a in enumerate(snapshot):
            if a["w"] > 100.0 and a["h"] > 100.0 and a["h"] > a["w"]:
                twins = [
                    b for j, b in enumerate(snapshot)
                    if j != i and abs(b["w"] - a["h"]) < 1.5 and abs(b["h"] - a["w"]) < 1.5 and b["w"] > b["h"]
                ]
                if twins:
                    aligned.append(_rotate_part_dict(a, 90.0))
                    continue
            aligned.append(a)
        norm = aligned

    # Shelf-pack tallest-first onto stock_length_mm x stock_width_mm beds
    norm.sort(key=lambda d: (-d["h"], -d["w"], d.get("nest_id", "")))
    remaining = list(norm)
    sheets_packed: list[list[dict]] = []
    while remaining:
        placed: list[dict] = []
        shelves: list[list[float]] = []
        next_rem: list[dict] = []
        for p in remaining:
            pw, ph = p["w"], p["h"]
            ok = False
            ox, oy = margin_mm, margin_mm
            for shf in shelves:
                yb, sh_h, xc = shf
                if ph <= sh_h + 1e-6 and xc + pw <= stock_length_mm - margin_mm:
                    ox, oy = xc, yb
                    shf[2] = xc + pw + gap_mm
                    ok = True
                    break
            if not ok:
                y_new = margin_mm if not shelves else (shelves[-1][0] + shelves[-1][1] + gap_mm)
                if y_new + ph <= stock_width_mm - margin_mm and margin_mm + pw <= stock_length_mm - margin_mm:
                    ox, oy = margin_mm, y_new
                    shelves.append([y_new, ph, margin_mm + pw + gap_mm])
                    ok = True
            if ok:
                shifted_outer = [(x + ox, y + oy) for x, y in p["outer"]]
                placed.append({
                    **p,
                    "outer": shifted_outer,
                    "holes": [[(x + ox, y + oy) for x, y in hl] for hl in (p.get("holes") or [])],
                    "drills": [(x + ox, y + oy, d) for x, y, d in (p.get("drills") or [])],
                    "scribes": [[(x + ox, y + oy) for x, y in sc] for sc in (p.get("scribes") or [])],
                    "bbox": _poly_bbox(shifted_outer),
                })
            else:
                next_rem.append(p)
        sheets_packed.append(placed)
        if len(next_rem) == len(remaining):
            break
        remaining = next_rem
    return sheets_packed


# ---------------------------------------------------------------- Cut order, Metrics, and Checks


def _resolve_parts(nest: NestInput, parts_override: list[NestPart] | None = None) -> list[NestPart]:
    """Ensure parts carry part_number / revision / description / thickness / warp populated from ``part_map``."""
    src_parts = nest.parts if parts_override is None else parts_override
    out: list[NestPart] = []
    for p in src_parts:
        ref = nest.part_map.get(p.nest_id)
        if ref is not None:
            upd = {}
            if not p.part_number and ref.part_number:
                upd["part_number"] = ref.part_number
            if not p.revision and ref.revision:
                upd["revision"] = ref.revision
            if not p.description and ref.description:
                upd["description"] = ref.description
            if p.thickness_mm is None and ref.thickness_mm is not None:
                upd["thickness_mm"] = ref.thickness_mm
            if p.warp_angle_deg is None and ref.warp_angle_deg is not None:
                upd["warp_angle_deg"] = ref.warp_angle_deg
            out.append(p.model_copy(update=upd) if upd else p)
        else:
            out.append(p)
    return out


def _net_poly_area_mm2(p: NestPart) -> float:
    """Unsigned net polygon area (outer minus unsigned holes, clamped >= 0)."""
    outer_a = abs(_poly_area(p.outer))
    holes_a = sum(abs(_poly_area(h)) for h in p.holes)
    return max(0.0, outer_a - holes_a)


def plan_cut_order(parts: list[NestPart]) -> tuple[list[CutStep], dict[str, int]]:
    """Deterministic inside-before-outside cut sequence minimizing rapid travel from (0, 0).

    Sequence order:
      1. Drill / pilot pierce operations (nearest-neighbor)
      2. Scribe / etch marks (while sheet is uncut and rigid)
      3. Interior cutouts / pockets (inside-before-outside!)
      4. Outer profiles (explicit ``cut_order`` if all parts specify it, else nearest-neighbor)

    Returns (full CutStep list, {nest_id: profile_rank 1..N_parts}).
    """
    steps: list[CutStep] = []
    cur: Pt = (0.0, 0.0)
    seq = 0

    def _nn_consume(items: list[tuple[Pt, str, str, str, float]]):
        nonlocal cur, seq
        rem = list(items)
        while rem:
            best_i = min(range(len(rem)), key=lambda i: (math.hypot(rem[i][0][0] - cur[0], rem[i][0][1] - cur[1]),
                                                         rem[i][2]))
            pt, kind, nid, pn, length = rem.pop(best_i)
            seq += 1
            steps.append(CutStep(order=seq, kind=kind, nest_id=nid, part_number=pn,
                                 start_xy=(round(pt[0], 2), round(pt[1], 2)), length_mm=round(length, 2)))
            cur = pt

    # 1. Drills
    drill_items = [
        ((cx, cy), "drill", p.nest_id, p.part_number, math.pi * dia)
        for p in parts for (cx, cy, dia) in p.drills
    ]
    _nn_consume(drill_items)

    # 2. Scribes
    scribe_items = [
        (sc[0], "scribe", p.nest_id, p.part_number, _poly_perimeter(sc, closed=False))
        for p in parts for sc in p.scribes if len(sc) >= 2
    ]
    _nn_consume(scribe_items)

    # 3. Interior cutouts
    hole_items = [
        (h[0], "cutout", p.nest_id, p.part_number, _poly_perimeter(h, closed=True))
        for p in parts for h in p.holes if len(h) >= 3
    ]
    _nn_consume(hole_items)

    # 4. Outer profiles (restart sweep near sheet origin (0, 0) for predictable operator cut flow)
    cur = (0.0, 0.0)
    profile_rank: dict[str, int] = {}
    if parts and all(p.cut_order is not None for p in parts):
        ordered_parts = sorted(parts, key=lambda p: (int(p.cut_order or 0), p.nest_id))
        for rank, p in enumerate(ordered_parts, start=1):
            seq += 1
            st = p.outer[0] if p.outer else (0.0, 0.0)
            steps.append(CutStep(order=seq, kind="profile", nest_id=p.nest_id, part_number=p.part_number,
                                 start_xy=(round(st[0], 2), round(st[1], 2)),
                                 length_mm=round(_poly_perimeter(p.outer, closed=True), 2)))
            profile_rank[p.nest_id] = rank
    else:
        rem = list(parts)
        rank = 0
        while rem:
            def _key(i):
                p = rem[i]
                pt = p.outer[0] if p.outer else (0.0, 0.0)
                return (math.hypot(pt[0] - cur[0], pt[1] - cur[1]), p.nest_id)

            best_i = min(range(len(rem)), key=_key)
            p = rem.pop(best_i)
            pt = p.outer[0] if p.outer else (0.0, 0.0)
            seq += 1
            rank += 1
            steps.append(CutStep(order=seq, kind="profile", nest_id=p.nest_id, part_number=p.part_number,
                                 start_xy=(round(pt[0], 2), round(pt[1], 2)),
                                 length_mm=round(_poly_perimeter(p.outer, closed=True), 2)))
            profile_rank[p.nest_id] = rank
            cur = pt

    return steps, profile_rank


def compute_nest_metrics(nest: NestInput, parts: list[NestPart]) -> NestMetrics:
    L, W = nest.stock_length_mm, nest.stock_width_mm
    stock_area = max(L * W, 1e-6)
    net_area = 0.0
    max_x = 0.0
    total_cut = 0.0
    for p in parts:
        net_area += _net_poly_area_mm2(p)
        if p.outer:
            max_x = max(max_x, max(pt[0] for pt in p.outer))
            total_cut += _poly_perimeter(p.outer, closed=True)
        for h in p.holes:
            total_cut += _poly_perimeter(h, closed=True)
        for _, _, dia in p.drills:
            total_cut += math.pi * dia
    used_len = min(L, round(max_x + nest.margin_mm, 1)) if parts else 0.0
    used_area = max(used_len * W, 1e-6)
    rem_len = max(0.0, round(L - used_len, 1))

    min_gap: float | None = None
    for i, a in enumerate(parts):
        for b in parts[i + 1:]:
            d = _poly_poly_dist(a.outer, b.outer, cutoff=min_gap if min_gap is not None else math.inf)
            min_gap = d if min_gap is None else min(min_gap, d)

    return NestMetrics(
        part_count=len(parts),
        stock_area_mm2=round(stock_area, 1),
        net_part_area_mm2=round(net_area, 1),
        used_length_mm=used_len,
        used_area_mm2=round(used_area, 1),
        remnant_length_mm=rem_len,
        remnant_width_mm=round(W, 1),
        gross_utilisation_pct=round(100.0 * net_area / stock_area, 1),
        used_utilisation_pct=round(100.0 * net_area / used_area, 1) if used_len > 0 else 0.0,
        min_part_gap_mm=round(min_gap, 2) if min_gap is not None else None,
        total_cut_length_mm=round(total_cut, 1),
    )


def _warp_angle_diff(placed: float, target: float, symmetric_180: bool = True) -> float:
    """Smallest angular error (deg) between `placed` and `target`."""
    period = 180.0 if symmetric_180 else 360.0
    diff = abs((placed - target) % period)
    return min(diff, period - diff)


def check_nest_thickness(nest: NestInput, parts: list[NestPart]) -> NestCheck:
    """NST-07 (critical): every nested part's declared thickness must match its assigned stock
    sheet thickness within `nest.thickness_tol_mm`."""
    f07: list[str] = []
    tol = max(0.0, float(nest.thickness_tol_mm))
    for p in parts:
        if p.thickness_mm is None:
            continue
        if abs(float(p.thickness_mm) - float(nest.stock_thickness_mm)) > tol + 1e-6:
            f07.append(
                f"{p.nest_id} ({p.part_number or p.nest_id}): part thickness {p.thickness_mm:g} mm "
                f"does not match stock sheet {nest.nest_id} thickness {nest.stock_thickness_mm:g} mm "
                f"(tolerance ±{tol:g} mm)"
            )
    return NestCheck(id="NST-07", name="Part thickness matches stock thickness", ok=not f07,
                     severity="critical", findings=f07)


def check_nest_warp(nest: NestInput, parts: list[NestPart]) -> NestCheck:
    """NST-08 (major): for composite ply nests with fibre warp orientation, verify each nested
    ply's placed angle matches its declared warp/grain orientation within tolerance."""
    f08: list[str] = []
    for p in parts:
        if p.warp_angle_deg is None:
            continue
        tol = float(p.warp_tol_deg if p.warp_tol_deg is not None else nest.warp_tol_deg)
        if p.placed_angle_deg is None:
            f08.append(f"{p.nest_id} ({p.part_number or p.nest_id}): declares warp angle "
                       f"{p.warp_angle_deg:g} deg but placed_angle_deg is unspecified")
            continue
        err = _warp_angle_diff(float(p.placed_angle_deg), float(p.warp_angle_deg), nest.warp_symmetric_180)
        if err > tol + 1e-6:
            f08.append(
                f"{p.nest_id} ({p.part_number or p.nest_id}): placed angle {p.placed_angle_deg:g} deg "
                f"deviates {err:.2f} deg from declared warp {p.warp_angle_deg:g} deg "
                f"(limit ±{tol:g} deg)"
            )
    return NestCheck(id="NST-08", name="Composite ply warp/grain orientation", ok=not f08,
                     severity="major", findings=f08)


def check_nest_set(
    nests: list[NestInput] | tuple[NestInput, ...],
    expected_cut_list: list[str] | tuple[str, ...] | dict[str, int] | None = None,
) -> list[NestCheck]:
    """Run multi-sheet R3 nest checks across a set of sheets:
      - NST-06 (critical): cross-sheet bijection — every part instance in the cut list appears on
        exactly one sheet (0 missing, 0 duplicate cuts across sheets).
      - NST-07 (critical): part thickness matches stock thickness on every sheet.
      - NST-08 (major): composite ply warp/grain orientation on every sheet."""
    f06: list[str] = []
    f07: list[str] = []
    f08: list[str] = []
    seen_inst: dict[str, list[str]] = {}
    counts_by_pn: dict[str, int] = {}
    for sheet in nests:
        resolved = _resolve_parts(sheet)
        for p in resolved:
            key = (p.instance_id or p.nest_id).strip()
            seen_inst.setdefault(key, []).append(sheet.nest_id)
            pn_key = (p.part_number or p.nest_id).strip()
            counts_by_pn[pn_key] = counts_by_pn.get(pn_key, 0) + 1
        c07 = check_nest_thickness(sheet, resolved)
        c08 = check_nest_warp(sheet, resolved)
        f07.extend(c07.findings)
        f08.extend(c08.findings)

    for inst_id, sh_ids in sorted(seen_inst.items()):
        if len(sh_ids) > 1:
            f06.append(f"duplicate cut for instance '{inst_id}' appearing {len(sh_ids)} times across "
                       f"sheet(s): {', '.join(sh_ids)}")

    if expected_cut_list is not None:
        if isinstance(expected_cut_list, dict):
            all_pns = sorted(set(expected_cut_list) | set(counts_by_pn))
            for pn in all_pns:
                want = int(expected_cut_list.get(pn, 0))
                got = int(counts_by_pn.get(pn, 0))
                if got < want:
                    f06.append(f"missing cut for '{pn}': expected {want}, nested {got}")
                elif got > want:
                    f06.append(f"duplicate/extra cut for '{pn}': expected {want}, nested {got}")
        else:
            want_set = [str(x).strip() for x in expected_cut_list]
            want_counts: dict[str, int] = {}
            for x in want_set:
                want_counts[x] = want_counts.get(x, 0) + 1
            for inst_id in sorted(set(want_counts) | set(seen_inst)):
                want = want_counts.get(inst_id, 0)
                got = len(seen_inst.get(inst_id, []))
                if got < want:
                    f06.append(f"missing cut for instance '{inst_id}' (expected {want}, nested {got})")
                elif got > want and len(seen_inst.get(inst_id, [])) <= 1:
                    f06.append(f"unexpected cut for instance '{inst_id}' not in expected cut list")

    return [
        NestCheck(id="NST-06", name="Cross-sheet cut-list bijection (0 missing, 0 duplicates)",
                  ok=not f06, severity="critical", findings=f06),
        NestCheck(id="NST-07", name="Part thickness matches stock thickness",
                  ok=not f07, severity="critical", findings=f07),
        NestCheck(id="NST-08", name="Composite ply warp/grain orientation",
                  ok=not f08, severity="major", findings=f08),
    ]


def check_nest(
    nest: NestInput,
    parts: list[NestPart],
    cut_order: list[CutStep],
    label_boxes: list[tuple[str, Rect]] | None = None,
    contour_segs_sheet: list[tuple[float, float, float, float]] | None = None,
    *,
    expected_cut_list: list[str] | tuple[str, ...] | dict[str, int] | None = None,
    all_sheets: list[NestInput] | tuple[NestInput, ...] | None = None,
    include_extended: bool = True,
    seg_grid: _SegGrid | None = None,
) -> list[NestCheck]:
    """Run automated manufacturing nest checks NST-01..NST-08."""
    parts = _resolve_parts(nest, parts_override=parts)
    out: list[NestCheck] = []
    L, W, m = nest.stock_length_mm, nest.stock_width_mm, nest.margin_mm

    def _in_margin(x: float, y: float) -> bool:
        return (m - 1e-3) <= x <= (L - m + 1e-3) and (m - 1e-3) <= y <= (W - m + 1e-3)

    # NST-01: All nested contours, holes, drills (+/- r) and scribes lie inside stock margin
    f01: list[str] = []
    for p in parts:
        if len(p.outer) < 3:
            f01.append(f"{p.nest_id}: missing or degenerate outer contour (< 3 vertices)")
            continue
        x0, y0, x1, y1 = _poly_bbox(p.outer)
        if x0 < m - 1e-3 or y0 < m - 1e-3 or x1 > L - m + 1e-3 or y1 > W - m + 1e-3:
            f01.append(f"{p.nest_id} ({x0:.1f},{y0:.1f})-({x1:.1f},{y1:.1f}) violates {m:g} mm stock margin "
                       f"on {L:g}x{W:g} mm sheet")
        for hi, h in enumerate(p.holes, start=1):
            if any(not _in_margin(hx, hy) for hx, hy in h):
                hx0, hy0, hx1, hy1 = _poly_bbox(h)
                f01.append(f"{p.nest_id} hole #{hi} ({hx0:.1f},{hy0:.1f})-({hx1:.1f},{hy1:.1f}) violates "
                           f"{m:g} mm stock margin on {L:g}x{W:g} mm sheet")
        for di, (dx, dy, dia) in enumerate(p.drills, start=1):
            r = max(0.0, float(dia)) * 0.5
            if (dx - r < m - 1e-3 or dx + r > L - m + 1e-3
                    or dy - r < m - 1e-3 or dy + r > W - m + 1e-3):
                f01.append(f"{p.nest_id} drill #{di} ({dx:.1f},{dy:.1f}, Ø{dia:g}) violates "
                           f"{m:g} mm stock margin on {L:g}x{W:g} mm sheet")
        for si, sc in enumerate(p.scribes, start=1):
            if any(not _in_margin(sx, sy) for sx, sy in sc):
                f01.append(f"{p.nest_id} scribe #{si} violates {m:g} mm stock margin on {L:g}x{W:g} mm sheet")
    out.append(NestCheck(id="NST-01", name="Contours inside stock margin", ok=not f01,
                         severity="critical", findings=f01))

    # NST-02: Minimum part-to-part gap exceeds tool/kerf diameter
    f02: list[str] = []
    for i, a in enumerate(parts):
        if len(a.outer) < 3:
            continue
        for b in parts[i + 1:]:
            if len(b.outer) < 3:
                continue
            d = _poly_poly_dist(a.outer, b.outer, cutoff=nest.kerf_mm)
            if d < nest.kerf_mm - 1e-3:
                f02.append(f"{a.nest_id} and {b.nest_id} clearance {d:.2f} mm < kerf/bit {nest.kerf_mm:g} mm")
    out.append(NestCheck(id="NST-02", name="Part-to-part clearance >= kerf", ok=not f02,
                         severity="critical", findings=f02))

    # NST-03: Every nested part code maps to a released part number & revision
    f03: list[str] = []
    for p in parts:
        if not p.part_number.strip() or not p.revision.strip():
            f03.append(f"{p.nest_id}: missing released part number or revision")
    out.append(NestCheck(id="NST-03", name="Part number and revision mapping", ok=not f03,
                         severity="major", findings=f03))

    # NST-04: Zero label bounding boxes overlap part contours or each other
    f04: list[str] = []
    if label_boxes:
        for i, (na, ba) in enumerate(label_boxes):
            for nb, bb in label_boxes[i + 1:]:
                if rects_overlap(rect_inflate(ba, -0.1), rect_inflate(bb, -0.1)):
                    f04.append(f"label '{na}' overlaps label '{nb}'")
        grid = seg_grid if seg_grid is not None else (_SegGrid(contour_segs_sheet) if contour_segs_sheet else None)
        if grid is not None:
            for na, ba in label_boxes:
                inner = rect_inflate(ba, -0.15)
                if grid.hits_rect(inner):
                    f04.append(f"label '{na}' overlaps a cut contour")
    out.append(NestCheck(id="NST-04", name="Label clearance from contours and labels", ok=not f04,
                         severity="major", findings=f04[:20]))

    # NST-05: Cut order sequencing (sequential 1..N, interior cuts before parent outer profile)
    f05: list[str] = []
    orders = [s.order for s in cut_order]
    if orders != list(range(1, len(cut_order) + 1)):
        f05.append(f"cut order is not sequential 1..{len(cut_order)}")
    prof_order = {s.nest_id: s.order for s in cut_order if s.kind == "profile"}
    for p in parts:
        if p.nest_id not in prof_order:
            f05.append(f"{p.nest_id}: outer profile missing from cut order")
    for s in cut_order:
        if s.kind in ("drill", "scribe", "cutout") and s.nest_id in prof_order:
            if s.order > prof_order[s.nest_id]:
                f05.append(f"{s.nest_id}: {s.kind} (step {s.order}) scheduled after outer profile "
                           f"(step {prof_order[s.nest_id]})")
    out.append(NestCheck(id="NST-05", name="Inside-before-outside cut order", ok=not f05,
                         severity="major", findings=f05))
    if include_extended:
        if all_sheets is not None:
            set_checks = check_nest_set(list(all_sheets), expected_cut_list=expected_cut_list)
            out.append(set_checks[0])
        else:
            single_sheet = nest.model_copy(update={"parts": list(parts)})
            out.append(check_nest_set([single_sheet], expected_cut_list=expected_cut_list)[0])
        out.append(check_nest_thickness(nest, parts))
        out.append(check_nest_warp(nest, parts))
    return out


# ---------------------------------------------------------------- Material lookup & Sheet rendering


def _resolve_material(material_code: str, shop: ShopConfig | None) -> str:
    if shop is None:
        return material_code
    key = material_code.strip().lower()
    for m in shop.materials:
        names = [m.code, m.name, *m.aliases]
        if any(n.strip().lower() == key for n in names):
            return f"{m.code} ({m.name})" if m.name and m.name != m.code else m.code
    return material_code


def _format_material_with_thk(mat_label: str, thk_mm: float) -> str:
    """Append thickness '(T mm)' only when not already stated in ``mat_label``."""
    thk_s = f"{thk_mm:g}"
    if re.search(rf"(?<![\d.]){re.escape(thk_s)}\s*mm\b", mat_label, re.I):
        return mat_label
    return f"{mat_label} ({thk_s} mm)"


def _fit_text(s: str, size: float, maxw: float, bold: bool = False, floor: float = 2.0) -> tuple[str, float]:
    while size > floor and text_width(s, size, bold) > maxw:
        size = max(floor, round(size - 0.1, 2))
    return s, size


def _draw_dim_h(sh: Sheet, x1: float, x2: float, y_ref: float, y_dim: float, label: str, owner: str) -> None:
    lo, hi = sorted((x1, x2))
    sgn = 1.0 if y_dim >= y_ref else -1.0
    sh.add(Line(lo, y_ref + sgn * 1.5, lo, y_dim + sgn * 2.0, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(hi, y_ref + sgn * 1.5, hi, y_dim + sgn * 2.0, layer=DIMS, style="thin", owner=owner))
    xm = (lo + hi) / 2.0
    tw = text_width(label, 3.2)
    if hi - lo >= tw + 9.0:
        sh.add(Line(lo, y_dim, xm - tw / 2.0 - 1.5, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(Line(xm + tw / 2.0 + 1.5, y_dim, hi, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(arrowhead((lo, y_dim), (-1.0, 0.0), owner))
        sh.add(arrowhead((hi, y_dim), (1.0, 0.0), owner))
        sh.add(Text(xm, y_dim, label, 3.2, layer=DIMS, anchor="middle", owner=owner, kind="dim"))
    else:
        sh.add(Line(lo, y_dim, hi, y_dim, layer=DIMS, style="thin", owner=owner))
        sh.add(Text(xm, y_dim + sgn * 3.0, label, 3.0, layer=DIMS, anchor="middle", owner=owner, kind="dim"))


def _draw_dim_v(sh: Sheet, x_ref: float, y1: float, y2: float, x_dim: float, label: str, owner: str) -> None:
    lo, hi = sorted((y1, y2))
    sgn = 1.0 if x_dim >= x_ref else -1.0
    sh.add(Line(x_ref + sgn * 1.5, lo, x_dim + sgn * 2.0, lo, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(x_ref + sgn * 1.5, hi, x_dim + sgn * 2.0, hi, layer=DIMS, style="thin", owner=owner))
    ym = (lo + hi) / 2.0
    sh.add(Line(x_dim, lo, x_dim, ym - 2.6, layer=DIMS, style="thin", owner=owner))
    sh.add(Line(x_dim, ym + 2.6, x_dim, hi, layer=DIMS, style="thin", owner=owner))
    sh.add(arrowhead((x_dim, lo), (0.0, -1.0), owner))
    sh.add(arrowhead((x_dim, hi), (0.0, 1.0), owner))
    sh.add(Text(x_dim, ym, label, 3.2, layer=DIMS, anchor="middle", owner=owner, kind="dim"))


_SCRIBE_RGB = (0.06, 0.36, 0.72)
_DRILL_RGB = (0.74, 0.12, 0.12)
_WARP_RGB = (0.08, 0.42, 0.18)


def _draw_warp_arrow(sh: Sheet, x0: float, y0: float, width: float, height: float,
                     label: str, fs: float = 2.6) -> Rect:
    """Draw a framed composite ``0° WARP`` fiber-direction reference arrow symbol."""
    x1, y1 = x0 + width, y0 + height
    own = "warp"
    sh.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer=BORDER, style="thin",
                closed=True, fill_rgb=(0.96, 0.99, 0.96), stroke=True, owner=own))
    sh.add(Text(x0 + 3.0, y1 - 4.2, "COMPOSITE FIBER DIRECTION", fs, bold=True,
                anchor="start", layer=TEXT, owner=own, kind="label"))
    ay = y0 + height * 0.42
    ax0, ax1 = x0 + 6.0, x0 + min(width - 8.0, 52.0)
    sh.add(Line(ax0, ay, ax1, ay, layer=VISIBLE, style="visible", stroke_rgb=_WARP_RGB, owner=own))
    sh.add(Line(ax0, ay - 2.2, ax0, ay + 2.2, layer=VISIBLE, style="medium", stroke_rgb=_WARP_RGB, owner=own))
    ah = arrowhead((ax1, ay), (1.0, 0.0), own, length=3.8, width=1.6)
    ah.stroke_rgb = _WARP_RGB
    sh.add(ah)
    txt_x = ax1 + 4.5 if (x1 - ax1) >= text_width(label, fs, True) + 8.0 else x0 + 6.0
    txt_y = ay if txt_x > ax1 else y0 + 3.6
    sh.add(Text(txt_x, txt_y, label, fs, bold=True, anchor="start", layer=TEXT, owner=own, kind="label"))
    return (x0, y0, x1, y1)


def _draw_toolpath_legend(
    sh: Sheet,
    x0: float,
    y0: float,
    width: float,
    height: float,
    *,
    has_scribes: bool,
    has_drills: bool,
    drill_dia_mm: float | None = None,
    drill_dias_mm: list[float] | None = None,
    fs: float = 2.5,
) -> Rect:
    """Draw a framed ``TOOLPATH / LAYER LEGEND`` separating through-cuts from scribes and drills."""
    x1, y1 = x0 + width, y0 + height
    own = "legend"
    sh.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer=BORDER, style="thin",
                closed=True, fill_rgb=(0.985, 0.988, 0.995), stroke=True, owner=own))
    hdr_h = max(5.6, fs + 3.0)
    sh.add(Poly([(x0, y1 - hdr_h), (x1, y1 - hdr_h), (x1, y1), (x0, y1)], layer=BORDER, style="thin",
                closed=True, fill_rgb=(0.93, 0.95, 0.97), stroke=True, owner=own))
    sh.add(Text(x0 + 2.5, y1 - hdr_h / 2.0, "TOOLPATH / LAYER LEGEND", fs, bold=True,
                anchor="start", layer=TEXT, owner=own, kind="label"))

    items: list[tuple[str, str]] = [("cut", "CUT — THROUGH-CUT PERIMETER / CUTOUT (FULL THK)")]
    if has_scribes:
        items.append(("scribe", "SCRIBE — INK/LASER MARK ONLY (0 CUT PLIES, DO NOT CUT THRU)"))
    if has_drills:
        uniq_d = sorted({round(float(d), 2) for d in (drill_dias_mm or []) if d and d > 0})
        if len(uniq_d) > 1:
            d_list = ", ".join(f"Ø{d:g}" for d in uniq_d)
            items.append(("drill", f"DRILL — {d_list} mm BORES (DRILL/REAM BEFORE PROFILE)"))
        else:
            d_val = uniq_d[0] if len(uniq_d) == 1 else drill_dia_mm
            d_txt = f"Ø{d_val:g} mm " if d_val else ""
            items.append(("drill", f"DRILL — {d_txt}PILOT HOLE (CUT BEFORE PROFILE)"))
    items.append(("margin", "MARGIN / USED — STOCK KEEP-IN BORDER & USED-LENGTH LINE"))

    body_h = max(4.0, height - hdr_h - 2.0)
    min_item_fs = fs if fs >= 2.5 else min(fs, 2.0)
    sw_x0, sw_x1 = x0 + 3.5, x0 + 16.5
    txt_x = sw_x1 + 3.5
    max_tw = max(12.0, x1 - txt_x - 2.0)
    rendered_items: list[tuple[str, list[str], float]] = []
    for kind, desc in items:
        ds, dfs = _fit_text(desc, fs, max_tw, floor=min_item_fs)
        if text_width(ds, dfs) > max_tw:
            lines = wrap_text(desc, fs, max_tw) or [desc]
            rendered_items.append((kind, lines, fs))
        else:
            rendered_items.append((kind, [ds], dfs))

    total_lines = sum(len(lns) for _, lns, _ in rendered_items)
    n_items = max(len(rendered_items), 1)
    max_dfs = max((dfs for _, _, dfs in rendered_items), default=fs)
    raw_pitch = max(max_dfs * 1.25, body_h / max(total_lines + 0.35 * max(0, n_items - 1), 1.0))
    scale_y = min(1.0, body_h / max(total_lines * raw_pitch, 1e-6))
    line_pitch = raw_pitch * scale_y
    extra_gap = max(0.0, (body_h - total_lines * line_pitch) / max(n_items, 1))

    y_cur = y1 - hdr_h - 1.0 - 0.5 * line_pitch

    for kind, lines, dfs in rendered_items:
        sw_y = y_cur - 0.5 * (len(lines) - 1) * line_pitch
        if kind == "cut":
            sh.add(Line(sw_x0, sw_y, sw_x1, sw_y, layer=VISIBLE, style="visible", owner=own))
        elif kind == "scribe":
            sh.add(Line(sw_x0, sw_y, sw_x1, sw_y, layer=DIMS, style="hidden_thin",
                        stroke_rgb=_SCRIBE_RGB, owner=own))
        elif kind == "drill":
            cx, cy = 0.5 * (sw_x0 + sw_x1), sw_y
            sh.add(Circle(cx, cy, 1.35, layer=VISIBLE, style="medium", stroke_rgb=_DRILL_RGB, owner=own))
            sh.add(Line(cx - 2.4, cy, cx + 2.4, cy, layer=CENTER, style="thin", stroke_rgb=_DRILL_RGB, owner=own))
            sh.add(Line(cx, cy - 2.4, cx, cy + 2.4, layer=CENTER, style="thin", stroke_rgb=_DRILL_RGB, owner=own))
        else:
            sh.add(Line(sw_x0, sw_y, sw_x1, sw_y, layer=HIDDEN, style="hidden", owner=own))
        for ln in lines:
            sh.add(Text(txt_x, y_cur, ln, dfs, anchor="start", layer=TEXT, owner=own, kind="label"))
            y_cur -= line_pitch
        y_cur -= extra_gap
    return (x0, y0, x1, y1)


def _draw_notes_block(
    sh: Sheet,
    x0: float,
    y_top: float,
    width: float,
    y_bot_min: float,
    notes: list[str],
    *,
    fs: float = 2.5,
    owner: str = "notes",
    dropped_out: list[str] | None = None,
) -> Rect:
    """Render numbered ASME Y14.100 general & specific notes wrapped cleanly with zero ellipsis."""
    cur_fs = fs
    avail_h = y_top - y_bot_min
    min_fs = 2.0
    if avail_h < cur_fs * 2.5:
        for idx, raw in enumerate(notes, start=1):
            txt = re.sub(r"\s+", " ", str(raw or "")).strip()
            if txt:
                msg = f"{idx}. {txt}"
                if dropped_out is not None:
                    dropped_out.append(msg)
        if dropped_out:
            _log.warning("Notes block omitted %d line(s): available height %.1f mm below floor",
                         len(dropped_out), avail_h)
        return (x0, max(y_bot_min, y_top), x0 + width, y_top)

    lines: list[str] = []
    while True:
        lh = cur_fs * 1.42
        hdr_h = cur_fs * 1.6 + 2.0
        wrapped: list[str] = []
        for idx, raw in enumerate(notes, start=1):
            txt = re.sub(r"\s+", " ", str(raw or "")).strip()
            if not txt:
                continue
            prefix = f"{idx}. "
            p_w = text_width(prefix, cur_fs)
            sub = wrap_text(txt, cur_fs, max(20.0, width - p_w - 2.0))
            for si, sl in enumerate(sub):
                wrapped.append((prefix if si == 0 else "   ") + sl)
        if hdr_h + len(wrapped) * lh <= avail_h or cur_fs <= min_fs:
            lines = wrapped
            break
        cur_fs = max(min_fs, round(cur_fs - 0.1, 2))

    lh = cur_fs * 1.42
    sh.add(Text(x0, y_top - cur_fs * 0.6, "NOTES:", max(cur_fs, 2.5 if fs >= 2.5 else 2.2),
                bold=True, anchor="start", layer=TEXT, owner=owner, kind="note"))
    y = y_top - cur_fs * 1.8 - 1.5
    for idx, ln in enumerate(lines):
        if y - cur_fs * 0.5 < y_bot_min:
            rem = lines[idx:]
            if dropped_out is not None:
                dropped_out.extend(rem)
            _log.warning("Notes block truncated %d line(s) at bottom floor %.1f mm", len(rem), y_bot_min)
            break
        sh.add(Text(x0, y, ln, cur_fs, anchor="start", layer=TEXT, owner=owner, kind="note"))
        y -= lh
    return (x0, max(y_bot_min, y), x0 + width, y_top)


def _build_nest_notes(nest: NestInput) -> list[str]:
    """Assemble mandatory Note 1 (units/origin), Note 2 (general tolerances), Note 3 (CAM DXF),
    and caller-supplied sheet notes without duplicates."""
    out: list[str] = [
        "DIMENSIONS ARE IN MILLIMETRES. INTERPRET PER ASME Y14.5-2018. STOCK ORIGIN (X0, Y0) AT BOTTOM-LEFT CORNER.",
    ]
    if nest.general_tol_note:
        out.append(nest.general_tol_note.strip())
    else:
        proc = nest.process.replace("_", " ").upper()
        out.append(
            f"UNLESS OTHERWISE SPECIFIED, GENERAL {proc} TOLERANCES: PROFILE LINEAR ±0.5 mm, "
            f"DRILLED HOLES ±0.2 mm, ANGLES ±0.5°; KERF Ø{nest.kerf_mm:g} mm."
        )
    cam_name = nest.cam_dxf or (Path(nest.dxf_path).name if nest.dxf_path else "")
    if cam_name and not any(cam_name.lower() in n.lower() for n in nest.notes):
        out.append(f"CAM MASTER DXF: {cam_name} (REV {nest.revision}). CUT PROFILES AND HOLES PER CONTROLLED DXF.")
    seen = {n.upper() for n in out}
    for n in nest.notes:
        s = re.sub(r"\s+", " ", str(n or "")).strip()
        if s and s.upper() not in seen:
            seen.add(s.upper())
            out.append(s)
    return out


_PLACEHOLDER_DATE = "2026-01-01"


def _resolve_nest_date(nest: NestInput, date: str | None) -> tuple[str, str]:
    """Resolve drawing date (UTC today when None) and reject placeholder dates on released nests."""
    if date is None:
        resolved = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        source = "utc_now"
    else:
        resolved = str(date).strip()
        if not resolved:
            raise ValueError("drawing date cannot be empty")
        source = "caller"
    verified_release = _is_verified_nest_release(nest)
    has_placeholder_rev = any(
        len(row) >= 4 and str(row[3]).strip() == _PLACEHOLDER_DATE
        for row in (nest.revisions or [])
    )
    if verified_release and (resolved == _PLACEHOLDER_DATE or has_placeholder_rev):
        raise ValueError(
            f"verified released nest {nest.nest_id} rev {nest.revision} cannot carry "
            f"placeholder date {_PLACEHOLDER_DATE!r}"
        )
    if resolved == _PLACEHOLDER_DATE:
        _log.warning("Nest %s rev %s rendered with placeholder date %s", nest.nest_id, nest.revision, _PLACEHOLDER_DATE)
    return resolved, source


def nest_sheet(
    nest: NestInput,
    shop: ShopConfig | None = None,
    *,
    requested_sheet: str = "A3",
    date: str | None = None,
    show_cut_path: bool = True,
    expected_cut_list: list[str] | tuple[str, ...] | dict[str, int] | None = None,
    all_sheets: list[NestInput] | tuple[NestInput, ...] | None = None,
    include_all_checks: bool = False,
    upload_root: str | Path | None = None,
) -> NestSheetOut:
    """Generate a standalone manufacturing nest layout sheet (separate from part drawings)."""
    if nest.dxf_path and not nest.parts:
        safe_in = _contain_dxf_path(nest.dxf_path, upload_root=upload_root)
        nest = load_nest_dxf(
            safe_in, nest_id=nest.nest_id, material_code=nest.material_code,
            stock_thickness_mm=nest.stock_thickness_mm, revision=nest.revision,
            description=nest.description, margin_mm=nest.margin_mm, kerf_mm=nest.kerf_mm,
            process=nest.process, part_map=nest.part_map, upload_root=upload_root,
        )

    resolved_date, date_source = _resolve_nest_date(nest, date)
    parts = _resolve_parts(nest)
    cut_order, prof_rank = plan_cut_order(parts)
    metrics = compute_nest_metrics(nest, parts)
    mat_label = _resolve_material(nest.material_code, shop)
    L, W_stk, T_stk = nest.stock_length_mm, nest.stock_width_mm, nest.stock_thickness_mm

    use_asme = bool(
        nest.revisions is not None
        or nest.status is not None
        or nest.cam_dxf is not None
        or nest.warp_direction is not None
        or nest.revision.strip().upper() != "A"
    )
    req_sz = requested_sheet if requested_sheet in ("A3", "A2", "A1") else "A2"
    if len(parts) > 18 and req_sz == "A3":
        req_sz = "A2"
    if use_asme and len(parts) > 20 and req_sz == "A2":
        req_sz = "A1"

    col_w_plan = (250.0 if req_sz == "A1" else 212.0) if use_asme else tb.TB_W
    choice = choose_sheet_and_scale(
        {"nest": (L, W_stk)},
        layout="single",
        requested_sheet=req_sz,
        candidate_sheets=("A3", "A2", "A1"),
        reserve_right=(col_w_plan + 8.0) if (use_asme or len(parts) > 12) else 0.0,
        reserve_bottom=(tb.TB_H + 34.0) if (not use_asme and len(parts) <= 12) else (165.0 if use_asme else 36.0),
        band_x=44.0,
        band_y=46.0,
    )
    SW, SH = choice.sheet_mm
    sh = Sheet(width=SW, height=SH, size_name=choice.sheet_size)
    tbo = shop.title_block if shop else None
    owner_name = (tbo.owner if tbo and tbo.owner else "")
    col_w = (250.0 if choice.sheet_size == "A1" else 212.0) if use_asme else tb.TB_W

    rev_rect: Rect | None = None
    if use_asme:
        fx0, fy0, fx1, fy1 = tb.draw_zoned_border(sh)
        rev_rows = nest.revisions or [(nest.revision, "ALL", f"Rev {nest.revision} CNC nest layout (pending sign-off)", resolved_date, "")]
        rev_rect = tb.draw_revision_block(sh, rows=rev_rows, rev=nest.revision, date=resolved_date, width=col_w)
        tbr = tb.draw_asme_title_block(
            sh,
            part_number=nest.nest_id,
            revision=nest.revision,
            description=nest.description or f"CNC NEST LAYOUT - {mat_label}",
            material=_format_material_with_thk(mat_label, T_stk),
            finish=f"{nest.process.replace('_', ' ').upper()} | KERF Ø{nest.kerf_mm:g} mm",
            scale=choice.scale_text,
            sheet_no="1 OF 1",
            date=resolved_date,
            owner=owner_name,
            project=nest.project or "",
            variant="CNC Nest",
            mass="-",
            drawing_type="NEST LAYOUT",
            drawn_by=f"{owner_name} {resolved_date}".strip(),
            checked_by=nest.checked_by,
            approved_by=nest.approved_by,
            status=_resolve_nest_status(nest),
        )
    else:
        extra: list[tuple[str, str]] = [("DOC TYPE", "NEST LAYOUT")]
        if tbo is not None:
            if tbo.owner:
                extra.append(("OWNER", tbo.owner))
            if tbo.show_project and nest.project:
                extra.append(("PROJECT", nest.project))
        token = tb.TITLE_EXTRA.set(extra)
        try:
            tb.draw_border(sh)
            tbr = tb.draw_title_block(
                sh,
                part_number=nest.nest_id,
                revision=nest.revision,
                description=nest.description or f"CNC NEST LAYOUT - {mat_label}",
                material=f"{mat_label} {T_stk:g} MM",
                finish=f"{nest.process.replace('_', ' ').upper()} | KERF {nest.kerf_mm:g} MM",
                scale=choice.scale_text,
                sheet_no="1 OF 1",
                date=resolved_date,
                size=choice.sheet_size,
            )
        finally:
            tb.TITLE_EXTRA.reset(token)
        fx0, fy0, fx1, fy1 = tb.frame_rect(sh)

    s = choice.scale
    nest_w_s, nest_h_s = L * s, W_stk * s
    right_col_x0 = fx1 - col_w

    nest_above_tb = (not use_asme) and (len(parts) <= 12) and (tbr[3] + 24.0 + nest_h_s + 26.0 <= fy1)
    if nest_above_tb:
        right_panel_w = 0.0
        avail_right = (fx1 - fx0) - (nest_w_s + 44.0)
        if avail_right >= 92.0:
            right_panel_w = min(avail_right - 8.0, 118.0)
        ox = fx0 + 24.0 + max(0.0, ((fx1 - fx0 - right_panel_w) - 36.0 - nest_w_s) / 2.0)
        oy = tbr[3] + 28.0 + max(0.0, (fy1 - (tbr[3] + 28.0) - 24.0 - nest_h_s) / 2.0)
    elif use_asme:
        right_panel_w = col_w
        # Upper-left zone above Legend/Warp/Notes; leave leader bay to right & below stock outline
        left_zone_w = right_col_x0 - fx0 - 8.0
        ox = fx0 + 24.0 + max(0.0, min(14.0, (left_zone_w - 30.0 - nest_w_s) * 0.25))
        oy = fy1 - 28.0 - nest_h_s
    else:
        right_panel_w = col_w
        ox = fx0 + 24.0 + max(0.0, (tbr[0] - fx0 - 34.0 - nest_w_s) / 2.0)
        oy = fy0 + 52.0 + max(0.0, (fy1 - fy0 - 74.0 - nest_h_s) / 2.0)

    def S(x: float, y: float) -> tuple[float, float]:
        return (ox + x * s, oy + y * s)

    # Sheet title banner top-left
    sh.add(Text(fx0 + 6.0, fy1 - 6.0,
                f"MANUFACTURING NEST LAYOUT  |  STOCK {L:g} x {W_stk:g} x {T_stk:g} MM  |  SCALE {choice.scale_text}",
                3.2, bold=True, anchor="start", owner="heading", kind="label"))

    # ---- Sheet stock outline, usable margin, and used-length divider
    stk_pts = [S(0, 0), S(L, 0), S(L, W_stk), S(0, W_stk)]
    sh.add(Poly(stk_pts, layer=VISIBLE, style="visible", closed=True,
                fill_rgb=(0.985, 0.985, 0.98), stroke=True, owner="view:nest:stock"))
    m = nest.margin_mm
    if m > 0:
        sh.add(Poly([S(m, m), S(L - m, m), S(L - m, W_stk - m), S(m, W_stk - m)],
                    layer=HIDDEN, style="hidden", closed=True, owner="view:nest:margin"))
    o0 = S(0, 0)
    sh.add(Circle(o0[0], o0[1], 1.6, layer=DIMS, style="medium", owner="datum"))
    o_fs = 2.5 if choice.sheet_size in ("A2", "A1") else 2.0
    sh.add(Text(o0[0] - 2.5, o0[1] - 3.5, "X0,Y0", o_fs, bold=True, anchor="end", owner="datum", kind="label"))

    remnant_boxes: list[Rect] = []
    if 0 < metrics.used_length_mm < L - 1.0:
        ux0, uy0 = S(metrics.used_length_mm, 0)
        ux1, uy1 = S(metrics.used_length_mm, W_stk)
        sh.add(Line(ux0, uy0 - 2.0, ux1, uy1 + 2.0, layer=CENTER, style="center", owner="used"))
        if metrics.remnant_length_mm * s >= 24.0:
            rmx = (ux0 + S(L, 0)[0]) / 2.0
            rmy = (uy0 + uy1) / 2.0
            r_fs = 2.5 if choice.sheet_size in ("A2", "A1") else 2.2
            t_r1 = Text(rmx, rmy + 2.4, "OFFCUT / REMNANT", r_fs, bold=True, anchor="middle",
                        owner="used", kind="label")
            t_r2 = Text(rmx, rmy - 2.0, f"{metrics.remnant_length_mm:g} x {W_stk:g} mm",
                        r_fs if choice.sheet_size in ("A2", "A1") else 2.1,
                        anchor="middle", owner="used", kind="label")
            sh.add(t_r1)
            sh.add(t_r2)
            remnant_boxes.extend([rect_inflate(t_r1.bbox(), 1.5), rect_inflate(t_r2.bbox(), 1.5)])

    # ---- Pass 1: Draw ALL nested parts & collect COMPLETE contour_segs_sheet + drill_boxes BEFORE placing any label
    contour_segs_sheet: list[tuple[float, float, float, float]] = []
    part_polys_sheet: list[list[Pt]] = []
    drill_boxes: list[Rect] = []
    has_scribes = False
    has_drills = False
    drill_dias: list[float] = []

    for p in parts:
        own = f"view:nest:{p.nest_id}"
        s_outer = [S(x, y) for x, y in p.outer]
        part_polys_sheet.append(s_outer)
        sh.add(Poly(s_outer, layer=VISIBLE, style="visible", closed=True,
                    fill_rgb=(0.94, 0.96, 0.985), stroke=True, owner=own))
        for a, b in _poly_edges(s_outer):
            contour_segs_sheet.append((a[0], a[1], b[0], b[1]))
        for h in p.holes:
            s_h = [S(x, y) for x, y in h]
            sh.add(Poly(s_h, layer=VISIBLE, style="visible", closed=True,
                        fill_rgb=(1.0, 1.0, 1.0), stroke=True, owner=own))
            for a, b in _poly_edges(s_h):
                contour_segs_sheet.append((a[0], a[1], b[0], b[1]))
        for cx, cy, dia in p.drills:
            has_drills = True
            drill_dias.append(dia)
            scx, scy = S(cx, cy)
            sr = max(0.6, (dia / 2.0) * s)
            sh.add(Circle(scx, scy, sr, layer=VISIBLE, style="medium",
                          stroke_rgb=_DRILL_RGB if use_asme else None, owner=own))
            sh.add(Line(scx - sr - 1.0, scy, scx + sr + 1.0, scy, layer=CENTER, style="thin",
                        stroke_rgb=_DRILL_RGB if use_asme else None, owner=own))
            sh.add(Line(scx, scy - sr - 1.0, scx, scy + sr + 1.0, layer=CENTER, style="thin",
                        stroke_rgb=_DRILL_RGB if use_asme else None, owner=own))
            drill_boxes.append((scx - sr - 1.2, scy - sr - 1.2, scx + sr + 1.2, scy + sr + 1.2))
        for sc in p.scribes:
            if len(sc) >= 2:
                has_scribes = True
                sh.add(Poly([S(x, y) for x, y in sc], layer=DIMS,
                            style="hidden_thin" if use_asme else "thin",
                            stroke_rgb=_SCRIBE_RGB if use_asme else None,
                            closed=False, owner=own))

    # ---- Overall stock L, W and USED LENGTH dimensions
    x_s0, y_s0 = S(0, 0)
    x_s1, y_s1 = S(L, W_stk)
    _draw_dim_h(sh, x_s0, x_s1, y_s1, y_s1 + 14.0, f"STOCK LENGTH {L:g}", owner="dim:stock_L")
    if 0 < metrics.used_length_mm < L - 1.0:
        used_lbl = (
            f"USED {metrics.used_length_mm:g} (INCL. {nest.margin_mm:g} MARGIN)"
            if (use_asme and nest.margin_mm > 0)
            else f"USED {metrics.used_length_mm:g}"
        )
        _draw_dim_h(sh, x_s0, S(metrics.used_length_mm, 0)[0], y_s1, y_s1 + 7.0,
                    used_lbl, owner="dim:used_L")
    _draw_dim_v(sh, x_s0, y_s0, y_s1, x_s0 - 11.0, f"{W_stk:g}", owner="dim:stock_W")

    # ---- Optional subtle rapid-traverse cut-order path between profile start points
    if show_cut_path:
        prof_steps = [st for st in cut_order if st.kind == "profile"]
        prev_pt = o0
        for st in prof_steps:
            p_sh = S(*st.start_xy)
            sh.add(Circle(p_sh[0], p_sh[1], 1.1, layer=DIMS, style="medium", owner="cutpath"))
            dx, dy = p_sh[0] - prev_pt[0], p_sh[1] - prev_pt[1]
            dist = math.hypot(dx, dy)
            if dist > 4.0:
                sh.add(Line(prev_pt[0], prev_pt[1], p_sh[0], p_sh[1],
                            layer=CENTER, style="center", owner="cutpath"))
                mid = ((prev_pt[0] + p_sh[0]) / 2.0, (prev_pt[1] + p_sh[1]) / 2.0)
                sh.add(arrowhead(mid, (dx, dy), "cutpath", length=2.2, width=0.8))
            prev_pt = p_sh

    # ---- Pass 2: Collision-free part-ID labels (>= 2.5 mm on A2/A1, >= 2.0 mm on A3, external leader fallback)
    lbl_fs = 2.5 if choice.sheet_size in ("A2", "A1") else 2.0
    label_boxes: list[tuple[str, Rect]] = []
    placed_labels: list[tuple[Text, Pt | None, bool]] = []  # (Text, leader_anchor_or_None, is_inside)
    stock_edges_sheet = [(a[0], a[1], b[0], b[1]) for a, b in _poly_edges(stk_pts)]

    # Open region bounds for external leader callouts derived from the computed right_panel_w
    ext_x_min = fx0 + 4.0
    if not nest_above_tb:
        ext_x_max = right_col_x0 - 4.0
    elif right_panel_w > 0:
        ext_x_max = fx1 - right_panel_w - 6.0
    else:
        ext_x_max = fx1 - 4.0
    ext_y_min = (y_s0 - 34.0) if use_asme else (tbr[3] + 6.0)
    ext_y_max = y_s1 + 2.0
    contour_grid = _SegGrid(contour_segs_sheet)
    all_edges_grid = _SegGrid(contour_segs_sheet + stock_edges_sheet)

    # Place larger parts first so their interior labels claim interior whitespace cleanly
    parts_by_area = sorted(parts, key=lambda p: -_poly_area(p.outer))
    used_compact_ord = False
    for p in parts_by_area:
        c_model, clear_model = _best_interior_point(p)
        c_sh = S(*c_model)
        ord_no = prof_rank.get(p.nest_id, 0)
        tag_txt = f"{p.nest_id} [#{ord_no}]"
        compact_txt = f"#{ord_no}"
        is_long_id = len(p.nest_id) > 6
        fs_pref = 2.5 if (clear_model * s >= 6.5 or choice.sheet_size in ("A2", "A1")) else lbl_fs

        def _interior_ok(bb_c: Rect) -> bool:
            if use_asme:
                # Account for bold Helvetica glyph sidebearings, opaque badge (+0.45 mm), and cut-line half-stroke
                pad_x = max(1.0, 0.05 * (bb_c[2] - bb_c[0]))
                pad_y = 0.75
                safe_bb = (bb_c[0] - pad_x, bb_c[1] - pad_y, bb_c[2] + pad_x, bb_c[3] + pad_y)
            else:
                safe_bb = rect_inflate(bb_c, 0.15)
            if contour_grid.hits_rect(safe_bb):
                return False
            if any(rects_overlap(rect_inflate(bb_c, 0.35), ob) for _, ob in label_boxes):
                return False
            if any(rects_overlap(bb_c, db) for db in drill_boxes):
                return False
            if any(rects_overlap(bb_c, rb) for rb in remnant_boxes):
                return False
            return True

        chosen_t: Text | None = None
        chosen_bb: Rect | None = None
        chosen_anchor: Pt | None = None
        chosen_inside = True

        # Stage 1: Try best interior point + interior grid at >= lbl_fs.
        # For long part-number tags (e.g. FX-106-07), also try compact '#ORD' inside before going external.
        fs_tries = (fs_pref,) if fs_pref <= lbl_fs else (fs_pref, lbl_fs)
        lbl_tries = (tag_txt, compact_txt) if is_long_id else (tag_txt,)
        for lbl_cand in lbl_tries:
            for fs_try in fs_tries:
                tc0 = Text(c_sh[0], c_sh[1], lbl_cand, fs_try, bold=True, anchor="middle",
                           owner=f"tag:{p.nest_id}", kind="label")
                bb0 = tc0.bbox()
                if _interior_ok(bb0):
                    chosen_t, chosen_bb = tc0, bb0
                    break
                px0, py0, px1, py1 = _poly_bbox(p.outer)
                for fi in (0.5, 0.32, 0.68, 0.2, 0.8, 0.12, 0.88):
                    for fj in (0.5, 0.78, 0.22, 0.88, 0.12, 0.65, 0.35):
                        mpt = (px0 + (px1 - px0) * fi, py0 + (py1 - py0) * fj)
                        if not _point_in_poly(mpt, p.outer) or any(_point_in_poly(mpt, h) for h in p.holes):
                            continue
                        spt = S(*mpt)
                        tc = Text(spt[0], spt[1], lbl_cand, fs_try, bold=True, anchor="middle",
                                  owner=f"tag:{p.nest_id}", kind="label")
                        bb_c = tc.bbox()
                        if _interior_ok(bb_c):
                            chosen_t, chosen_bb = tc, bb_c
                            break
                    if chosen_t is not None:
                        break
                if chosen_t is not None:
                    break
            if chosen_t is not None:
                if lbl_cand == compact_txt:
                    used_compact_ord = True
                break

        # Stage 2: Collision-free external leader callout in open sheet/margin whitespace
        if chosen_t is None:
            chosen_inside = False
            ext_lbl = compact_txt if is_long_id else tag_txt
            if ext_lbl == compact_txt:
                used_compact_ord = True

            def _ext_ok(bb_c: Rect) -> bool:
                if bb_c[0] < ext_x_min or bb_c[2] > ext_x_max or bb_c[1] < ext_y_min or bb_c[3] > ext_y_max:
                    return False
                # Avoid overlapping left vertical dimension band
                if bb_c[0] < x_s0 - 1.5 and bb_c[3] > y_s0 - 2.0:
                    return False
                if all_edges_grid.hits_rect(rect_inflate(bb_c, 0.3)):
                    return False
                # Must not sit inside another part polygon
                cx_b, cy_b = 0.5 * (bb_c[0] + bb_c[2]), 0.5 * (bb_c[1] + bb_c[3])
                if any(_point_in_poly((cx_b, cy_b), sp) for sp in part_polys_sheet):
                    return False
                if any(rects_overlap(rect_inflate(bb_c, 0.55), ob) for _, ob in label_boxes):
                    return False
                if any(rects_overlap(bb_c, db) for db in drill_boxes):
                    return False
                if any(rects_overlap(bb_c, rb) for rb in remnant_boxes):
                    return False
                return True

            cand_pts: list[tuple[float, float, float]] = []
            # Radial search rings inside open stock voids and around stock edges
            for rad in (7.0, 11.0, 16.0, 22.0, 30.0, 40.0, 52.0, 66.0, 82.0, 100.0):
                for k in range(24):
                    ang = 2.0 * math.pi * k / 24.0
                    tx = c_sh[0] + rad * math.cos(ang)
                    ty = c_sh[1] + rad * math.sin(ang)
                    cand_pts.append((rad, tx, ty))
            # Structured perimeter bays right of stock and below stock
            tw_est = text_width(ext_lbl, lbl_fs, True)
            if ext_x_max - x_s1 >= tw_est + 6.0:
                rx = x_s1 + 4.5 + tw_est * 0.5
                for ky in range(int((y_s1 - y_s0) // 5.5) + 1):
                    ry = y_s0 + 3.0 + ky * 5.5
                    cand_pts.append((math.hypot(rx - c_sh[0], ry - c_sh[1]) + 8.0, rx, ry))
            for row_i in range(5):
                by = y_s0 - 5.5 - row_i * 5.6
                if by < ext_y_min + 2.0:
                    break
                step_x = tw_est + 4.5
                nx = max(1, int((ext_x_max - x_s0) // step_x))
                for kx in range(nx):
                    bx = x_s0 + tw_est * 0.5 + 2.0 + kx * step_x
                    cand_pts.append((math.hypot(bx - c_sh[0], by - c_sh[1]) + 6.0, bx, by))

            cand_pts.sort(key=lambda t: t[0])
            for _, tx, ty in cand_pts:
                tc = Text(tx, ty, ext_lbl, lbl_fs, bold=True, anchor="middle",
                          owner=f"tag:{p.nest_id}", kind="label")
                bb_c = tc.bbox()
                if _ext_ok(bb_c):
                    chosen_t, chosen_bb, chosen_anchor = tc, bb_c, c_sh
                    break

            if chosen_t is None:
                # Last-resort placement at centroid (should not trigger in normal sheets)
                chosen_t = Text(c_sh[0], c_sh[1], ext_lbl, lbl_fs, bold=True, anchor="middle",
                                owner=f"tag:{p.nest_id}", kind="label")
                chosen_bb = chosen_t.bbox()
                chosen_inside = True

        assert chosen_t is not None and chosen_bb is not None
        label_boxes.append((chosen_t.s, chosen_bb))
        placed_labels.append((chosen_t, chosen_anchor, chosen_inside))

    # Draw external leaders first, then crisp opaque label badges on top
    for t_lbl, anc, is_inside in placed_labels:
        bx0, by0, bx1, by1 = rect_inflate(t_lbl.bbox(), 0.45)
        if anc is not None and not is_inside:
            # Nearest point on label bbox edge to anchor
            cx_l = max(bx0, min(bx1, anc[0]))
            cy_l = max(by0, min(by1, anc[1]))
            sh.add(Line(anc[0], anc[1], cx_l, cy_l, layer=DIMS, style="thin",
                        stroke_rgb=(0.25, 0.25, 0.25), owner=t_lbl.owner))
            sh.add(Circle(anc[0], anc[1], 0.55, layer=DIMS, style="thin", fill=True, owner=t_lbl.owner))
        fill_c = (0.94, 0.96, 0.985) if is_inside else (1.0, 1.0, 1.0)
        sh.add(Poly([(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)],
                    layer=BORDER, style="thin", closed=True,
                    fill_rgb=fill_c, stroke=not is_inside,
                    stroke_rgb=(0.65, 0.68, 0.72) if not is_inside else None, owner=t_lbl.owner))
        sh.add(t_lbl)

    # ---- Run NST-01..NST-08 checks (only compute extended NST-06..08 when active!)
    inst_keys = [(p.instance_id or p.nest_id).strip() for p in parts]
    has_dup_cuts = len(set(inst_keys)) < len(inst_keys)
    ext_active = (
        include_all_checks
        or expected_cut_list is not None
        or all_sheets is not None
        or has_dup_cuts
        or any(p.thickness_mm is not None or p.warp_angle_deg is not None or p.placed_angle_deg is not None
               for p in parts)
    )
    checks = check_nest(
        nest, parts, cut_order, label_boxes=label_boxes, contour_segs_sheet=contour_segs_sheet,
        expected_cut_list=expected_cut_list, all_sheets=all_sheets,
        include_extended=ext_active, seg_grid=contour_grid,
    )

    # ---- Build Nested Parts Index table data
    parts_index: list[dict] = []
    for p in sorted(parts, key=lambda x: (prof_rank.get(x.nest_id, 999), x.nest_id)):
        x0, y0, x1, y1 = _poly_bbox(p.outer)
        area_cm2 = round(_net_poly_area_mm2(p) / 100.0, 1)
        parts_index.append({
            "cut_order": prof_rank.get(p.nest_id, 0),
            "nest_id": p.nest_id,
            "part_number": p.part_number,
            "revision": p.revision,
            "description": p.description,
            "size_mm": f"{x1 - x0:.0f} x {y1 - y0:.0f}",
            "area_cm2": area_cm2,
            "holes": len(p.holes),
            "drills": len(p.drills),
        })

    # ---- Draw Utilisation Summary & Nested Parts Index tables (zero ellipsis truncation!)
    def _draw_tbl(
        tx0: float,
        ty_top: float,
        title: str,
        cols: list[tuple[str, float, str]],
        rows: list[list[str]],
        row_h: float = 5.0,
        fs: float = 2.1,
        owner: str = "table",
        allow_wrap: bool = False,
        min_fs: float = 2.0,
    ) -> float:
        tw = sum(w for _, w, _ in cols)
        th = max(5.6, fs + 3.2)
        hh = max(5.4, fs + 3.0)
        sh.add(Poly([(tx0, ty_top - th), (tx0 + tw, ty_top - th), (tx0 + tw, ty_top), (tx0, ty_top)],
                    layer=BORDER, style="medium", closed=True,
                    fill_rgb=(0.94, 0.95, 0.97), stroke=True, owner=owner))
        sh.add(Text(tx0 + 2.0, ty_top - th / 2.0, title, max(2.6, fs), bold=True,
                    anchor="start", owner=owner, kind="label"))
        hy = ty_top - th - hh
        x = tx0
        for cname, cw, _ in cols:
            cs, cfs = _fit_text(cname, max(min_fs, fs - 0.1), cw - 1.4, bold=True, floor=min_fs)
            sh.add(Text(x + cw / 2.0, hy + hh / 2.0, cs, cfs, bold=True, anchor="middle", owner=owner, kind="label"))
            x += cw
        sh.add(Line(tx0, hy, tx0 + tw, hy, layer=BORDER, style="medium", owner=owner))
        y = hy
        for r_i, row in enumerate(rows):
            cell_lines: list[tuple[list[str], float]] = []
            max_lines = 1
            for (_, cw, _), val in zip(cols, row):
                sval = str(val)
                maxw = cw - 2.0
                if allow_wrap and text_width(sval, fs) > maxw:
                    lns = wrap_text(sval, fs, maxw)
                    cell_lines.append((lns, fs))
                    max_lines = max(max_lines, len(lns))
                else:
                    vs, vfs = _fit_text(sval, fs, maxw, floor=min_fs)
                    if text_width(vs, vfs) > maxw:
                        lns = wrap_text(vs, vfs, maxw)
                        cell_lines.append((lns, vfs))
                        max_lines = max(max_lines, len(lns))
                    else:
                        cell_lines.append(([vs], vfs))
            eff_rh = max(row_h, max_lines * (fs * 1.25) + 1.6)
            yn = y - eff_rh
            if r_i % 2 == 1:
                sh.add(Poly([(tx0, yn), (tx0 + tw, yn), (tx0 + tw, y), (tx0, y)],
                            layer=BORDER, style="thin", closed=True,
                            fill_rgb=(0.985, 0.985, 0.99), stroke=False, owner=owner))
            x = tx0
            for (_, cw, anch), (lns, vfs) in zip(cols, cell_lines):
                tx = x + cw / 2.0 if anch == "middle" else (x + cw - 1.0 if anch == "end" else x + 1.0)
                pitch = vfs * 1.25
                blk_h = len(lns) * pitch
                y_start = yn + eff_rh / 2.0 + (blk_h - pitch) / 2.0
                for li, ln in enumerate(lns):
                    sh.add(Text(tx, y_start - li * pitch, ln, vfs, anchor=anch, owner=owner, kind="label"))
                x += cw
            sh.add(Line(tx0, yn, tx0 + tw, yn, layer=BORDER, style="thin", owner=owner))
            y = yn
        sh.add(Poly([(tx0, y), (tx0 + tw, y), (tx0 + tw, ty_top - th), (tx0, ty_top - th)],
                    layer=BORDER, style="medium", closed=True, owner=owner))
        x = tx0
        for _, cw, _ in cols[:-1]:
            x += cw
            sh.add(Line(x, y, x, ty_top - th, layer=BORDER, style="thin", owner=owner))
        return y

    all_ok = all(c.ok for c in checks)
    cam_name = nest.cam_dxf or (Path(nest.dxf_path).name if nest.dxf_path else "")
    has_hold_notes = any("HOLD" in str(n).upper() for n in nest.notes)
    if use_asme:
        if all_ok:
            chk_str = (
                "ALL PASS (MARGIN, KERF, PN, LABELS, ORDER) — SEE NOTES FOR CAD/THK HOLDS"
                if has_hold_notes
                else "ALL PASS (MARGIN, KERF, PN, LABELS, ORDER)"
            )
        else:
            chk_str = "PRE-RELEASE REVIEW — SEE AUDIT LOG"
    else:
        chk_str = "ALL PASS (NST-01..05)" if all_ok else ", ".join(f"{c.id} FAIL" for c in checks if not c.ok)
    mat_sum_txt = _format_material_with_thk(mat_label, T_stk) if use_asme else f"{mat_label}, {T_stk:g} mm"
    sum_rows = [
        ["MATERIAL / THK", mat_sum_txt],
        *(
            [["CAM MASTER DXF", cam_name]]
            if (use_asme and cam_name)
            else []
        ),
        ["PROCESS / KERF", f"{nest.process.replace('_', ' ').upper()}, Ø{nest.kerf_mm:g} mm"],
        ["PARTS NESTED", f"{metrics.part_count} pcs ({len(cut_order)} cut steps)"],
        ["GROSS UTILISATION", f"{metrics.gross_utilisation_pct:.1f}% (of {L:g}x{W_stk:g})"],
        ["USED UTILISATION", f"{metrics.used_utilisation_pct:.1f}% (used {metrics.used_length_mm:g} mm)"],
        ["REMNANT / OFFCUT", f"{metrics.remnant_length_mm:g} x {metrics.remnant_width_mm:g} mm"],
        ["MIN GAP / CUT LEN",
         f"{metrics.min_part_gap_mm if metrics.min_part_gap_mm is not None else '-'} mm / "
         f"{metrics.total_cut_length_mm / 1000.0:.2f} m"],
        ["CHECKS" if not use_asme else "VERIFY STATUS", chk_str],
    ]
    idx_rows = [
        [str(r["cut_order"]), r["nest_id"], r["part_number"], r["revision"],
         r["description"], r["size_mm"], f"{r['area_cm2']:g}"]
        for r in parts_index
    ]

    sheet_notes = _build_nest_notes(nest)
    if used_compact_ord and sheet_notes:
        sheet_notes[0] = f"{sheet_notes[0]} COMPACT '#ORD' TAGS KEY TO ORD COLUMN IN NESTED PARTS INDEX."
    dom_drill = round(sum(drill_dias) / len(drill_dias), 2) if drill_dias else None

    dropped_notes: list[str] = []
    idx_overflow_rows = 0

    def _fit_idx_cols(
        total_w: float,
        fixed_specs: list[tuple[str, float, str]],
        desc_idx: int,
        min_desc: float = 24.0,
    ) -> list[tuple[str, float, str]]:
        fixed_sum = sum(w for i, (_, w, _) in enumerate(fixed_specs) if i != desc_idx)
        rem = total_w - fixed_sum
        if rem >= min_desc:
            out_c: list[tuple[str, float, str]] = []
            for i, (nm, w, al) in enumerate(fixed_specs):
                out_c.append((nm, rem, al) if i == desc_idx else (nm, w, al))
            return out_c
        avail_fixed = max(total_w - min_desc, 20.0)
        scale_f = avail_fixed / max(fixed_sum, 1.0)
        out_c = []
        used_w = 0.0
        for i, (nm, w, al) in enumerate(fixed_specs):
            if i != desc_idx:
                sw = round(w * scale_f, 1)
                used_w += sw
                out_c.append((nm, sw, al))
            else:
                out_c.append((nm, 0.0, al))
        nm, _, al = out_c[desc_idx]
        out_c[desc_idx] = (nm, max(min_desc, round(total_w - used_w, 1)), al)
        return out_c

    def _fit_idx_rows_to_height(
        cols: list[tuple[str, float, str]],
        rows: list[list[str]],
        avail_h: float,
        cand_sizes: tuple[float, ...],
        allow_wrap: bool,
    ) -> tuple[float, float, list[list[str]], int]:
        chosen_fs = cand_sizes[-1]
        chosen_rh = 4.2
        rows_draw = list(rows)
        for cand_fs in cand_sizes:
            hdr_est = max(5.6, cand_fs + 3.2) + max(5.4, cand_fs + 3.0)
            rh_est = max(3.6, cand_fs * 1.25 + 1.6)
            tot_est = hdr_est
            for row in rows:
                ml = max(
                    (len(wrap_text(str(val), cand_fs, max(4.0, cw - 2.0))) if allow_wrap else 1)
                    for (_, cw, _), val in zip(cols, row)
                )
                tot_est += max(rh_est, ml * (cand_fs * 1.25) + 1.6)
            chosen_fs = cand_fs
            chosen_rh = min(6.0, max(3.6, (avail_h - hdr_est) / max(len(rows), 1)))
            if tot_est <= avail_h:
                return chosen_fs, chosen_rh, rows_draw, 0
        # Even smallest font overflows avail_h: trim rows safely so table stays strictly above title block
        hdr_est = max(5.6, chosen_fs + 3.2) + max(5.4, chosen_fs + 3.0)
        rh_est = max(3.6, chosen_fs * 1.25 + 1.6)
        tot_est = hdr_est
        kept: list[list[str]] = []
        for row in rows:
            ml = max(
                (len(wrap_text(str(val), chosen_fs, max(4.0, cw - 2.0))) if allow_wrap else 1)
                for (_, cw, _), val in zip(cols, row)
            )
            step_h = max(rh_est, ml * (chosen_fs * 1.25) + 1.6)
            if tot_est + step_h > avail_h:
                break
            tot_est += step_h
            kept.append(row)
        overflow = len(rows) - len(kept)
        if overflow > 0:
            _log.warning("Nested parts index overflow: omitted %d row(s) to clear title block (avail=%.1f mm)",
                         overflow, avail_h)
        chosen_rh = min(6.0, max(3.6, (avail_h - hdr_est) / max(len(kept), 1)))
        return chosen_fs, chosen_rh, kept, overflow

    if nest_above_tb:
        idx_w = max(80.0, tbr[0] - fx0 - 10.0)
        idx_cols = _fit_idx_cols(
            idx_w,
            [
                ("ORD", 11.0, "middle"),
                ("CODE", 15.0, "middle"),
                ("PART NUMBER", 36.0, "start"),
                ("REV", 11.0, "middle"),
                ("DESCRIPTION", 0.0, "start"),
                ("SIZE (mm)", 24.0, "middle"),
                ("CM2", 18.0, "end"),
            ],
            desc_idx=4,
        )
        idx_top_y = tbr[3] + 10.0 if (tbr[3] + 10.0 < oy - 6.0) else tbr[3]
        idx_avail_h = max(12.0, idx_top_y - fy0 - 4.0)
        _, idx_row_h, idx_rows_draw, idx_overflow_rows = _fit_idx_rows_to_height(
            idx_cols, idx_rows, idx_avail_h, (2.0, 1.8), allow_wrap=False,
        )
        _draw_tbl(fx0 + 4.0, idx_top_y,
                  "NESTED PARTS INDEX & CUT ORDER", idx_cols, idx_rows_draw, row_h=idx_row_h, fs=2.0, owner="partsindex")
        sum_w = min(116.0, fx1 - (ox + nest_w_s + 8.0))
        if sum_w >= 86.0:
            s_cols = [("METRIC", 38.0, "start"), ("VALUE", sum_w - 38.0, "start")]
            y_sum_bot = _draw_tbl(fx1 - sum_w - 4.0, y_s1 + 14.0, "NEST UTILISATION & CUT DATA",
                                  s_cols, sum_rows, row_h=5.2, fs=2.0, owner="summary")
            # Place Toolpath Legend + Notes cleanly below Summary table and above Title Block
            panel_x0 = fx1 - sum_w - 4.0
            cur_y_top = y_sum_bot - 4.0
            if (has_scribes or has_drills) and cur_y_top - 26.0 > tbr[3] + 24.0:
                leg_h = 26.0
                _draw_toolpath_legend(sh, panel_x0, cur_y_top - leg_h, sum_w, leg_h,
                                      has_scribes=has_scribes, has_drills=has_drills,
                                      drill_dia_mm=dom_drill, drill_dias_mm=drill_dias, fs=2.0)
                cur_y_top = cur_y_top - leg_h - 4.0
            if cur_y_top > tbr[3] + 14.0:
                _draw_notes_block(sh, panel_x0, cur_y_top, sum_w, tbr[3] + 3.0, sheet_notes,
                                  fs=2.0, dropped_out=dropped_notes)
        else:
            s_w = tb.TB_W
            s_cols = [("METRIC", 54.0, "start"), ("VALUE", s_w - 54.0, "start")]
            _draw_tbl(tbr[0], min(oy - 8.0, tbr[3] + 56.0), "NEST UTILISATION & CUT DATA",
                      s_cols, sum_rows, row_h=4.6, fs=2.0, owner="summary")
    elif use_asme:
        # Right column: Revisions (already drawn at top) -> Summary -> Parts Index -> Title Block (bottom)
        tbl_fs = 2.5
        sum_top = (rev_rect[1] - 4.0) if rev_rect is not None else (fy1 - 4.0)
        s_cols = [("METRIC", 56.0, "start"), ("VALUE", col_w - 56.0, "start")]
        y_after_sum = _draw_tbl(right_col_x0, sum_top, "NEST UTILISATION & CUT DATA",
                                s_cols, sum_rows, row_h=5.4, fs=tbl_fs, owner="summary",
                                allow_wrap=True, min_fs=2.5)
        dup_code_pn = bool(parts_index) and all(r["nest_id"] == r["part_number"] for r in parts_index)
        if dup_code_pn:
            idx_cols = _fit_idx_cols(
                col_w,
                [
                    ("ORD", 12.0, "middle"),
                    ("PART NUMBER", 42.0, "start"),
                    ("REV", 11.0, "middle"),
                    ("DESCRIPTION", 0.0, "start"),
                    ("SIZE", 26.0, "middle"),
                    ("CM2", 18.0, "end"),
                ],
                desc_idx=3,
            )
            asme_idx_rows = [
                [f"#{r['cut_order']}", r["part_number"], r["revision"],
                 r["description"], r["size_mm"], f"{r['area_cm2']:g}"]
                for r in parts_index
            ]
        else:
            idx_cols = _fit_idx_cols(
                col_w,
                [
                    ("ORD", 12.0, "middle"),
                    ("CODE", 15.0, "middle"),
                    ("PART NUMBER", 38.0, "start"),
                    ("REV", 12.0, "middle"),
                    ("DESCRIPTION", 0.0, "start"),
                    ("SIZE", 26.0, "middle"),
                    ("CM2", 16.0, "end"),
                ],
                desc_idx=4,
            )
            asme_idx_rows = idx_rows
        avail_h = max(12.0, (y_after_sum - 4.0) - (tbr[3] + 4.0))
        idx_fs, base_rh, asme_rows_draw, idx_overflow_rows = _fit_idx_rows_to_height(
            idx_cols, asme_idx_rows, avail_h, (2.5, 2.3, 2.1, 2.0), allow_wrap=True,
        )
        _draw_tbl(right_col_x0, y_after_sum - 4.0, "NESTED PARTS INDEX & CUT ORDER",
                  idx_cols, asme_rows_draw, row_h=base_rh, fs=idx_fs, owner="partsindex",
                  allow_wrap=True, min_fs=idx_fs)

        # Left lower zone below nest + external leader bay: Warp Arrow + Toolpath Legend + Numbered Notes
        left_x0 = fx0 + 4.0
        left_w = right_col_x0 - left_x0 - 8.0
        lowest_lbl_y = min((b[1] for _, b in label_boxes), default=y_s0)
        strip_top = min(y_s0 - 8.0, lowest_lbl_y - 5.0)
        strip_h = 30.0 if choice.sheet_size == "A2" else 34.0
        strip_bot = strip_top - strip_h
        n_fs = 2.5 if choice.sheet_size == "A2" else 2.8

        if nest.warp_direction and (has_scribes or has_drills):
            w_warp = min(132.0 if choice.sheet_size == "A2" else 175.0, left_w * 0.38)
            _draw_warp_arrow(sh, left_x0, strip_bot, w_warp, strip_h, nest.warp_direction, fs=n_fs)
            _draw_toolpath_legend(sh, left_x0 + w_warp + 6.0, strip_bot, left_w - w_warp - 6.0, strip_h,
                                  has_scribes=has_scribes, has_drills=has_drills,
                                  drill_dia_mm=dom_drill, drill_dias_mm=drill_dias, fs=n_fs)
        elif nest.warp_direction:
            _draw_warp_arrow(sh, left_x0, strip_bot, min(180.0, left_w), strip_h, nest.warp_direction, fs=n_fs)
        elif has_scribes or has_drills:
            _draw_toolpath_legend(sh, left_x0, strip_bot, min(260.0, left_w), strip_h,
                                  has_scribes=has_scribes, has_drills=has_drills,
                                  drill_dia_mm=dom_drill, drill_dias_mm=drill_dias, fs=n_fs)
        else:
            strip_bot = strip_top + 4.0

        asme_notes_top = strip_bot - 5.0
        if asme_notes_top > fy0 + 16.0:
            _draw_notes_block(sh, left_x0, asme_notes_top, left_w, fy0 + 4.0, sheet_notes,
                              fs=n_fs, dropped_out=dropped_notes)
        elif sheet_notes:
            dropped_notes.extend(sheet_notes)
            _log.warning("ASME notes block omitted: notes_top %.1f mm at or below frame floor %.1f mm",
                         asme_notes_top, fy0 + 16.0)
    else:
        s_cols = [("METRIC", 52.0, "start"), ("VALUE", col_w - 52.0, "start")]
        y_after_sum = _draw_tbl(tbr[0], fy1 - 6.0, "NEST UTILISATION & CUT DATA",
                                s_cols, sum_rows, row_h=5.0, fs=2.1, owner="summary")
        idx_cols = _fit_idx_cols(
            col_w,
            [
                ("ORD", 11.0, "middle"),
                ("CODE", 15.0, "middle"),
                ("PART NUMBER", 36.0, "start"),
                ("REV", 11.0, "middle"),
                ("DESCRIPTION", 0.0, "start"),
                ("SIZE", 24.0, "middle"),
                ("CM2", 16.0, "end"),
            ],
            desc_idx=4,
        )
        avail_h = max(12.0, (y_after_sum - 6.0) - (tbr[3] + 4.0))
        iso_fs, rh, idx_rows_draw, idx_overflow_rows = _fit_idx_rows_to_height(
            idx_cols, idx_rows, avail_h, (2.0, 1.8), allow_wrap=True,
        )
        _draw_tbl(tbr[0], y_after_sum - 6.0, "NESTED PARTS INDEX & CUT ORDER",
                  idx_cols, idx_rows_draw, row_h=rh, fs=iso_fs, owner="partsindex", allow_wrap=True, min_fs=iso_fs)
        left_x0 = fx0 + 4.0
        left_w = tbr[0] - left_x0 - 8.0
        notes_top = min(y_s0 - 8.0, min((b[1] for _, b in label_boxes), default=y_s0) - 4.0)
        if notes_top > fy0 + 20.0:
            _draw_notes_block(sh, left_x0, notes_top, left_w, fy0 + 4.0, sheet_notes,
                              fs=2.0, dropped_out=dropped_notes)
        elif sheet_notes:
            dropped_notes.extend(sheet_notes)

    if dropped_notes:
        checks.append(NestCheck(
            id="NST-09",
            name="Notes block completeness",
            ok=False,
            severity="major",
            findings=[f"{len(dropped_notes)} note line(s) truncated/omitted due to frame space"],
        ))
    if idx_overflow_rows > 0:
        checks.append(NestCheck(
            id="NST-10",
            name="Nested parts index fits above title block",
            ok=False,
            severity="major",
            findings=[f"{idx_overflow_rows} parts-index row(s) omitted to avoid title-block overlap"],
        ))

    actual_share = nest_w_s / SW
    doc = NestDocument(
        nest_id=nest.nest_id,
        revision=nest.revision,
        description=nest.description,
        material=mat_label,
        stock_mm=(L, W_stk, T_stk),
        process=nest.process,
        sheet_size=choice.sheet_size,
        scale=choice.scale_text,
        width_share=round(actual_share, 4),
        meets_width_rule=actual_share >= 0.40 - 1e-9,
        metrics=metrics,
        cut_order=cut_order,
        parts_index=parts_index,
        checks=checks,
    )
    summary = {
        **doc.model_dump(),
        "texts": sorted({t.s for t in sh.texts()}),
    }
    return NestSheetOut(
        document=doc, sheet=sh, choice=choice, summary=summary,
        date=resolved_date, date_source=date_source,
    )


def _resolve_nest_status(nest: NestInput) -> str:
    """Gate RELEASED title-block stamp behind verified independent signers + SHA-256 content integrity."""
    verified = _is_verified_nest_release(nest)
    raw_status = (nest.status or "").strip()
    if verified:
        return raw_status or "RELEASED"
    if raw_status:
        up = raw_status.upper()
        if "RELEASE" in up and "PRE-RELEASE" not in up and "CHECK PRINT" not in up:
            _log.warning("Unverified RELEASED status %r on nest %s downgraded to CHECK PRINT", raw_status, nest.nest_id)
            return "CHECK PRINT"
        return raw_status
    return "CHECK PRINT"


def _safe_nest_slug(raw: str, fallback: str) -> str:
    """Sanitize a filename component and strip traversal segments."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "").strip())
    cleaned = cleaned.replace("..", "_").strip("._-")
    return cleaned or fallback


def write_nest_layout(
    nest: NestInput,
    out_dir: str | Path,
    shop: ShopConfig | None = None,
    *,
    requested_sheet: str = "A3",
    date: str | None = None,
    watermark: str | None = None,
    write_master_dxf: bool = True,
    upload_root: str | Path | None = None,
) -> tuple[NestSheetOut, dict[str, Path]]:
    """Render and atomically write SVG, PDF, drawing DXF, optional watermarked master DXF, and JSON manifest."""
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    safe_id = _safe_nest_slug(nest.nest_id, "nest")
    safe_rev = _safe_nest_slug(nest.revision, "0")
    stem = f"{safe_id}_{safe_rev}"
    meta = None
    if shop and shop.title_block:
        t = shop.title_block
        meta = {"creator": t.pdf_creator, "producer": t.pdf_producer, "author": t.pdf_author}
    p_svg = (out / f"{stem}_nest.svg").resolve()
    p_pdf = (out / f"{stem}_nest.pdf").resolve()
    p_dxf = (out / f"{stem}_sheet.dxf").resolve()
    p_json = (out / f"{stem}_nest.json").resolve()
    p_master = (out / f"{stem}_master.dxf").resolve() if write_master_dxf else None
    check_targets = [p_svg, p_pdf, p_dxf, p_json] + ([p_master] if p_master is not None else [])
    for path_obj in check_targets:
        if not path_obj.is_relative_to(out):
            raise ValueError(f"refusing to write outside output directory {out}: {path_obj}")

    with _nest_lock(safe_id, safe_rev):
        res = nest_sheet(nest, shop=shop, requested_sheet=requested_sheet, date=date, upload_root=upload_root)
        run_tag = uuid.uuid4().hex
        staged: list[tuple[Path, Path]] = []
        replaced_targets: list[Path] = []
        try:
            tmp_svg = out / f".{stem}.{run_tag}.tmp.svg"
            staged.append((tmp_svg, p_svg))
            write_svg(res.sheet, str(tmp_svg), watermark=watermark)

            tmp_pdf = out / f".{stem}.{run_tag}.tmp.pdf"
            staged.append((tmp_pdf, p_pdf))
            write_pdf(res.sheet, str(tmp_pdf), title=f"{nest.nest_id} rev {nest.revision} nest layout",
                      metadata=meta, watermark=watermark)

            tmp_dxf = out / f".{stem}.{run_tag}.tmp.sheet.dxf"
            staged.append((tmp_dxf, p_dxf))
            write_dxf(res.sheet, str(tmp_dxf), metadata=meta)

            paths: dict[str, Path] = {"svg": p_svg, "pdf": p_pdf, "dxf": p_dxf, "json": p_json}
            if write_master_dxf and p_master is not None:
                saved_by = (
                    (meta or {}).get("author")
                    or (meta or {}).get("creator")
                    or (shop.title_block.owner if shop and shop.title_block and shop.title_block.owner else "")
                    or "OpenTraveler"
                )
                tmp_master = out / f".{stem}.{run_tag}.tmp.master.dxf"
                staged.append((tmp_master, p_master))
                write_nest_dxf(nest, tmp_master, saved_by=saved_by, watermark=watermark)
                res.document.master_dxf_path = str(p_master)
                paths["master_dxf"] = p_master

            res.document.svg_path = str(p_svg)
            res.document.pdf_path = str(p_pdf)
            res.document.dxf_path = str(p_dxf)
            res.summary = {
                **res.document.model_dump(),
                "texts": sorted({t.s for t in res.sheet.texts()}),
            }

            manifest_payload = {
                **res.document.model_dump(),
                "date": res.date,
                "date_source": res.date_source,
            }
            tmp_json = out / f".{stem}.{run_tag}.tmp.json"
            staged.append((tmp_json, p_json))
            with open(tmp_json, "wt", encoding="utf-8") as fp:
                fp.write(json.dumps(manifest_payload, indent=1, ensure_ascii=False) + "\n")
                fp.flush()
                os.fsync(fp.fileno())

            for tmp_p, dst_p in staged:
                os.replace(tmp_p, dst_p)
                replaced_targets.append(dst_p)
        except Exception:
            for tmp_p, _ in staged:
                tmp_p.unlink(missing_ok=True)
            for dst_p in replaced_targets:
                dst_p.unlink(missing_ok=True)
            raise
    return res, paths
