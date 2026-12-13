"""Body faces a sheet dimensions from: the bounding box, except where lugs stand out
of the body (a lug tip is a full round, not a face to measure from)."""

from __future__ import annotations

import math
from typing import Sequence
import weakref

from mfgr.model import Feature, FeatureKind, PartGeometry

_PROTRUDING_BOSS_KINDS: frozenset[FeatureKind] = frozenset({FeatureKind.step, FeatureKind.plate})
_DATUM_CACHE: dict[tuple[int, str], tuple[tuple, tuple[tuple[float, ...], tuple[float, ...]]]] = {}


def _unit_scale(unit: str) -> float:
    u = (unit or "mm").strip().lower()
    if u in ("mm", "millimeter", "millimeters"):
        return 1.0
    if u in ("in", "inch", "inches"):
        return 1.0 / 25.4
    raise ValueError(f"unsupported bodyfaces unit: {unit!r}")


def _p(f: Feature, *names: str) -> float | None:
    for n in names:
        v = f.params.get(n)
        if v is None or isinstance(v, bool):
            continue
        try:
            num = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(num) and num > 0:
            return num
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


def _axis_protrusion(g, axis_idx: int, d_edge: float, slack: float = 0.5) -> float:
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
        if d_edge < d - slack and 0.2 * d - slack <= d_edge <= 0.65 * d + slack
    ]
    if not candidates:
        return 0.0
    return min(candidates, key=lambda d: abs(d - 2.0 * d_edge))


def _geo_cache_key(geo: PartGeometry, unit: str) -> tuple:
    return (
        unit,
        geo.bbox.min.x, geo.bbox.min.y, geo.bbox.min.z,
        geo.bbox.max.x, geo.bbox.max.y, geo.bbox.max.z,
        tuple(
            (
                f.id,
                f.kind,
                (f.location.x, f.location.y, f.location.z) if f.location is not None else None,
                (f.axis.x, f.axis.y, f.axis.z) if f.axis is not None else None,
                tuple(sorted(f.params.items())),
            )
            for f in geo.features
        ),
    )


def body_datums(geo: PartGeometry, unit: str = "mm") -> tuple[list[float], list[float]]:
    """Faces per axis (lo, hi): the bounding box, or where lugs stand out of the body,
    the body face the lugs stand out of. ``PartGeometry`` coordinates are canonical mm;
    ``unit`` scales the standoff slack and comparison epsilon."""
    cache_slot = (id(geo), unit)
    ck = _geo_cache_key(geo, unit)
    cached = _DATUM_CACHE.get(cache_slot)
    if cached is not None and cached[0] == ck:
        return list(cached[1][0]), list(cached[1][1])

    scale = _unit_scale(unit)
    slack = 0.5 * scale
    bmin = (geo.bbox.min.x, geo.bbox.min.y, geo.bbox.min.z)
    bmax = (geo.bbox.max.x, geo.bbox.max.y, geo.bbox.max.z)
    lo = list(bmin)
    hi = list(bmax)
    bosses = [
        g for g in geo.features
        if g.kind in _PROTRUDING_BOSS_KINDS and _p(g, "boss") and g.location is not None
    ]
    for i in range(3):
        mn = bmin[i]
        mx = bmax[i]
        for g in bosses:
            if _axis_index(g) == i:
                continue  # a lug stands out across its own thickness direction, not along it
            c = (g.location.x, g.location.y, g.location.z)[i]
            d_lo = c - mn
            d_hi = mx - c
            ext_lo = _axis_protrusion(g, i, d_lo, slack=slack)
            ext_hi = _axis_protrusion(g, i, d_hi, slack=slack)
            qualifies_lo = ext_lo > 0 and d_lo < ext_lo - slack and d_lo <= 0.65 * ext_lo + slack
            qualifies_hi = ext_hi > 0 and d_hi < ext_hi - slack and d_hi <= 0.65 * ext_hi + slack
            # A centered boss cannot stand out past both opposite ends of the same axis.
            if qualifies_lo and qualifies_hi:
                continue
            if qualifies_lo:
                lo[i] = max(lo[i], mn + ext_lo)
            if qualifies_hi:
                hi[i] = min(hi[i], mx - ext_hi)
        if lo[i] >= hi[i]:
            if mn < mx:
                lo[i], hi[i] = mn, mx
            else:
                mid = 0.5 * (mn + mx)
                lo[i], hi[i] = mid, mid
    _DATUM_CACHE[cache_slot] = (ck, (tuple(lo), tuple(hi)))
    try:
        weakref.finalize(geo, _DATUM_CACHE.pop, cache_slot, None)
    except TypeError:
        cached = None
    return lo, hi


def on_lug(
    f: Feature,
    geo: PartGeometry,
    i: int,
    *,
    datums: tuple[Sequence[float], Sequence[float]] | None = None,
    unit: str = "mm",
) -> bool:
    """A hole in a lug, outside the body along axis i: the lug's full round locates it."""
    if f.location is None:
        return False
    eps = 1e-6 * _unit_scale(unit)
    lo, hi = datums if datums is not None else body_datums(geo, unit=unit)
    v = (f.location.x, f.location.y, f.location.z)[i]
    return v < lo[i] - eps or v > hi[i] + eps
