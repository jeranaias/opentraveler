"""Shared helpers for the hero example parts. Units: mm."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
from pathlib import Path

from build123d import Face, Part, Vector, Wire, export_step, extrude

LOG = logging.getLogger(__name__)
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_SKIPPED_OPS: list[dict[str, str]] = []


def skipped_ops() -> list[dict[str, str]]:
    """Return a copy of cosmetic operations skipped by :func:`try_op`."""
    return [dict(item) for item in _SKIPPED_OPS]


def clear_skipped_ops() -> None:
    """Clear recorded skipped cosmetic operations."""
    _SKIPPED_OPS.clear()


def tangent_hull(c1: tuple[float, float], r1: float, c2: tuple[float, float], r2: float):
    """Points of the quadrilateral joining two circles along their outer tangents.

    The union of this polygon and both circles is the convex hull of the circles.
    """
    if r1 <= 0 or r2 <= 0:
        raise ValueError(f"circle radii must be positive, got r1={r1}, r2={r2}")
    (x1, y1), (x2, y2) = c1, c2
    dx, dy = x2 - x1, y2 - y1
    d = math.hypot(dx, dy)
    if d <= 1e-12:
        raise ValueError("coincident circles (d == 0); cannot compute outer tangents")
    if abs(r1 - r2) > d + 1e-9:
        raise ValueError(f"one circle contains the other (|r1 - r2|={abs(r1 - r2):.6g} > d={d:.6g})")
    base = math.atan2(dy, dx)
    ratio = max(-1.0, min(1.0, (r1 - r2) / d))
    theta = math.acos(ratio)
    pts = []
    for sgn in (1, -1):
        a = base + sgn * theta
        pts.append((x1 + r1 * math.cos(a), y1 + r1 * math.sin(a)))
        pts.append((x2 + r2 * math.cos(a), y2 + r2 * math.sin(a)))
    # order: c1+, c2+, c2-, c1-
    return [pts[0], pts[1], pts[3], pts[2]]


def prism(points: list[tuple[float, float, float]], direction: tuple[float, float, float]) -> Part:
    """Extrude a planar polygon (3D points) along `direction` (its length is the distance)."""
    if len(points) < 3:
        raise ValueError(f"prism requires at least 3 points, got {len(points)}")
    v = Vector(*direction)
    if v.length < 1e-9:
        raise ValueError(f"zero-length direction: {direction}")
    pts = [Vector(*p) for p in points]
    # Check planarity via Newell normal across all vertices before Face creation.
    nx = ny = nz = 0.0
    m = len(pts)
    for i in range(m):
        p0, p1 = pts[i], pts[(i + 1) % m]
        nx += (p0.Y - p1.Y) * (p0.Z + p1.Z)
        ny += (p0.Z - p1.Z) * (p0.X + p1.X)
        nz += (p0.X - p1.X) * (p0.Y + p1.Y)
    nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
    if nlen < 1e-9:
        raise ValueError("prism polygon is collinear or has zero area")
    normal = Vector(nx / nlen, ny / nlen, nz / nlen)
    origin = pts[0]
    max_dev = max(abs((pt - origin).dot(normal)) for pt in pts)
    if max_dev > 1e-5:
        raise ValueError(f"prism polygon is non-planar (max deviation {max_dev:.6g} mm)")
    wire = Wire.make_polygon(pts, close=True)
    try:
        face = Face(wire)
    except Exception:  # older build123d
        face = Face.make_from_wires(wire)
    return extrude(face, amount=v.length, dir=v.normalized())


def edges_where(shape, pred):
    return [e for e in shape.edges() if pred(e)]


def near(a: float, b: float, tol: float = 1e-3) -> bool:
    return abs(a - b) < tol


def try_op(fn, shape, label: str):
    """Apply an optional cosmetic operation; keep the shape unchanged if OCCT refuses,
    recording skipped operations for artifact/manifest visibility."""
    reason: str | None = None
    try:
        out = fn(shape)
        if out is not None and valid(out):
            return out
        reason = "returned None" if out is None else "produced invalid shape"
    except Exception as exc:  # noqa: BLE001
        reason = f"{type(exc).__name__}: {exc}"
    _SKIPPED_OPS.append({"label": label, "reason": reason})
    LOG.warning("skipped %s: %s", label, reason)
    print(f"  note: skipped {label}: {reason}", file=sys.stderr)
    if os.environ.get("MFGR_HERO_STRICT") == "1":
        raise RuntimeError(f"required cosmetic operation {label!r} failed: {reason}")
    return shape


def _validate_part_name(name: str) -> str:
    if not isinstance(name, str) or not name or name in (".", "..") or ".." in name:
        raise ValueError(f"invalid part name: {name!r}")
    if "/" in name or "\\" in name or "\x00" in name or not _SAFE_NAME_RE.fullmatch(name):
        raise ValueError(f"invalid part name: {name!r}")
    return name


def save(part, name: str, out_dir: str | Path) -> Path:
    safe_name = _validate_part_name(name)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    out_resolved = out.resolve()
    path = out / f"{safe_name}.step"
    if path.is_symlink():
        raise ValueError(f"refusing to write through symlink: {path}")
    if not path.resolve().is_relative_to(out_resolved):
        raise ValueError(f"output path escapes out_dir: {path}")
    if hasattr(part, "is_valid") and not valid(part):
        raise ValueError(f"refusing to export invalid shape for {safe_name!r}")
    tmp = out / f".{safe_name}.{os.getpid()}.tmp.step"
    try:
        export_step(part, str(tmp))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    if _SKIPPED_OPS:
        warn_path = out / f"{safe_name}.warnings.json"
        warn_tmp = out / f".{safe_name}.{os.getpid()}.warnings.tmp"
        try:
            warn_tmp.write_text(json.dumps({"part": safe_name, "skipped_ops": list(_SKIPPED_OPS)}, indent=2), encoding="utf-8")
            os.replace(warn_tmp, warn_path)
        finally:
            if warn_tmp.exists():
                warn_tmp.unlink(missing_ok=True)
    return path


def gtype(edge) -> str:
    """Geometry type name ("LINE", "CIRCLE", ...) across build123d versions."""
    g = edge.geom_type
    g = g() if callable(g) else g
    return getattr(g, "name", str(g)).upper()


def valid(shape) -> bool:
    v = shape.is_valid
    return bool(v() if callable(v) else v)


def inset_polygon(pts: list[tuple[float, float]], d: float) -> list[tuple[float, float]]:
    """Offset a convex polygon inward by d (mitred corners). Works for either winding."""
    if len(pts) < 3:
        raise ValueError(f"inset_polygon requires at least 3 vertices, got {len(pts)}")
    # Collapse consecutive duplicate / zero-length edges
    clean: list[tuple[float, float]] = []
    for p in pts:
        if not clean or math.hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) >= 1e-12:
            clean.append((float(p[0]), float(p[1])))
    if len(clean) >= 2 and math.hypot(clean[0][0] - clean[-1][0], clean[0][1] - clean[-1][1]) < 1e-12:
        clean.pop()
    n = len(clean)
    if n < 3:
        raise ValueError("degenerate polygon with fewer than 3 distinct vertices")
    area_in = sum(clean[i][0] * clean[(i + 1) % n][1] - clean[(i + 1) % n][0] * clean[i][1] for i in range(n))
    if abs(area_in) < 1e-12:
        raise ValueError("degenerate polygon with zero area")
    sgn = 1.0 if area_in > 0 else -1.0
    lines = []
    for i in range(n):
        (x1, y1), (x2, y2) = clean[i], clean[(i + 1) % n]
        ex, ey = x2 - x1, y2 - y1
        L = math.hypot(ex, ey)
        if L < 1e-12:
            raise ValueError(f"zero-length edge at index {i}")
        nx, ny = -ey / L * sgn, ex / L * sgn  # inward normal
        lines.append(((x1 + nx * d, y1 + ny * d), (ex, ey)))
    out = []
    for i in range(n):
        (p, r), (q, s) = lines[i - 1], lines[i]
        den = r[0] * s[1] - r[1] * s[0]
        if abs(den) < 1e-12:
            # Parallel or collinear adjacent edges share the shifted corner q.
            out.append((q[0], q[1]))
        else:
            t = ((q[0] - p[0]) * s[1] - (q[1] - p[1]) * s[0]) / den
            out.append((p[0] + t * r[0], p[1] + t * r[1]))
    area_out = sum(out[i][0] * out[(i + 1) % n][1] - out[(i + 1) % n][0] * out[i][1] for i in range(n))
    if area_out * area_in <= 0 or abs(area_out) < 1e-9:
        raise ValueError(f"inset distance {d} collapses or inverts polygon")
    for i in range(n):
        ox, oy = out[(i + 1) % n][0] - out[i][0], out[(i + 1) % n][1] - out[i][1]
        cx, cy = clean[(i + 1) % n][0] - clean[i][0], clean[(i + 1) % n][1] - clean[i][1]
        if ox * cx + oy * cy < -1e-9:
            raise ValueError(f"inset distance {d} causes edge inversion at edge {i}")
    return out
