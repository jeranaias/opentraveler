"""Body faces a sheet dimensions from: the bounding box, except where lugs stand out
of the body (a lug tip is a full round, not a face to measure from)."""

from __future__ import annotations

import math

from mfgr.model import Feature, FeatureKind, PartGeometry


def _p(f: Feature, *names: str) -> float | None:
    for n in names:
        v = f.params.get(n)
        if v is not None and v > 0:
            return float(v)
    return None


def _axis_index(f: Feature) -> int | None:
    if f.axis is None:
        return None
    a = (abs(f.axis.x), abs(f.axis.y), abs(f.axis.z))
    n = math.sqrt(sum(x * x for x in a))
    if n < 1e-12:
        return None
    i = max(range(3), key=lambda k: a[k])
    return i if a[i] / n >= math.cos(math.radians(1.0)) else None


def _axis_protrusion(g, axis_idx: int, d_edge: float) -> float:
    """Resolve the lug protrusion distance along ``axis_idx`` for an outer face ``d_edge`` away."""
    ax = "xyz"[axis_idx]
    for key in (f"protrusion_{ax}", f"standoff_{ax}", "protrusion", "standoff"):
        val = _p(g, key)
        if val is not None and val > 0:
            return float(val)
    dims = [float(v) for v in (_p(g, "width"), _p(g, "length")) if v is not None and v > 0]
    if not dims:
        return 0.0
    # Pick the in-plane lug dimension consistent with a lug standing out to the outer edge
    # (centroid sits around 0.2..0.65 of total protrusion from the extreme face).
    candidates = [
        d for d in dims
        if d_edge < d - 0.5 and 0.2 * d - 0.5 <= d_edge <= 0.65 * d + 0.5
    ]
    if not candidates:
        return 0.0
    return min(candidates, key=lambda d: abs(d - 2.0 * d_edge))


def body_datums(geo: PartGeometry) -> tuple[list[float], list[float]]:
    """Faces per axis (lo, hi): the bounding box, or where lugs stand out of the body,
    the body face the lugs stand out of."""
    lo = [geo.bbox.min.x, geo.bbox.min.y, geo.bbox.min.z]
    hi = [geo.bbox.max.x, geo.bbox.max.y, geo.bbox.max.z]
    bosses = [g for g in geo.features if g.kind == FeatureKind.step and _p(g, "boss") and g.location is not None]
    for i in range(3):
        mn = getattr(geo.bbox.min, "xyz"[i])
        mx = getattr(geo.bbox.max, "xyz"[i])
        for g in bosses:
            if _axis_index(g) == i:
                continue  # a lug stands out across its own thickness direction, not along it
            c = (g.location.x, g.location.y, g.location.z)[i]
            d_lo = c - mn
            d_hi = mx - c
            ext_lo = _axis_protrusion(g, i, d_lo)
            ext_hi = _axis_protrusion(g, i, d_hi)
            qualifies_lo = ext_lo > 0 and d_lo < ext_lo - 0.5 and d_lo <= 0.65 * ext_lo + 0.5
            qualifies_hi = ext_hi > 0 and d_hi < ext_hi - 0.5 and d_hi <= 0.65 * ext_hi + 0.5
            # A centered boss cannot stand out past both opposite ends of the same axis.
            if qualifies_lo and qualifies_hi:
                continue
            if qualifies_lo:
                lo[i] = max(lo[i], mn + ext_lo)
            if qualifies_hi:
                hi[i] = min(hi[i], mx - ext_hi)
        if lo[i] > hi[i]:
            lo[i], hi[i] = mn, mx
    return lo, hi


def on_lug(f: Feature, geo: PartGeometry, i: int) -> bool:
    """A hole in a lug, outside the body along axis i: the lug's full round locates it."""
    if f.location is None:
        return False
    lo, hi = body_datums(geo)
    v = (f.location.x, f.location.y, f.location.z)[i]
    return v < lo[i] - 1e-6 or v > hi[i] + 1e-6
