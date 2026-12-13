"""The geometry a family is drafted from: the recognised model with the machining-only
readings taken out.

Feature recognition reads every model as a machined part. On a laminate or a print some
of its readings are wrong in kind: plates, gussets and weld beads (weldment vocabulary)
on a sandwich panel, and a removed-stock share on a part that was never cut from stock.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Literal

from mfgr.model import FeatureKind as K
from mfgr.model import PartGeometry, StockKind

log = logging.getLogger(__name__)

WELDMENT_KINDS = {K.gusset, K.weld, K.plate}
HOLE_KINDS = {K.through_hole, K.blind_hole, K.threaded_hole, K.counterbore}
#: a laminate's shape is the mould's or the mandrel's: only what is cut or drilled after cure
#: is a feature of the part
LAMINATE_KINDS = HOLE_KINDS | {K.slot}


#: families that are never sheet metal (clear is_sheet_metal so no duplicate sheet thickness check fires)
NON_SHEET_FAMILIES = {"printed", "moulded_shell", "wound_tube", "cored_control_surface"}
#: families whose shape is the mould's or mandrel's: only post-cure cuts/bores remain
LAMINATE_FAMILIES = {"moulded_shell", "wound_tube", "cored_control_surface"}
#: families that keep weldment features intact
WELDMENT_FAMILIES = {"machined", "weldment", "fabricated"}
#: non-stock families whose removed_volume_mm3 is zero (net-shape / 2D sheet profile)
ZERO_REMOVED_VOL_FAMILIES = LAMINATE_FAMILIES | {"routed_panel", "printed"}
#: minimum cylindrical arc sweep (deg) for a wound tube to be treated as a full rotational tube
FULL_TUBE_ARC_MIN_DEG = 330.0
_UNIT_SCALE_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}


def _pos_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f <= 0.0:
        return None
    return f


def _valid_dims3(raw: Any) -> tuple[float, float, float] | None:
    if raw is None:
        return None
    try:
        items = list(raw)
    except TypeError:
        return None
    if len(items) != 3:
        return None
    parsed: list[float] = []
    for x in items:
        f = _pos_float(x)
        if f is None:
            return None
        parsed.append(f)
    a, b, c = sorted(parsed, reverse=True)
    return (a, b, c)


def obb_dims_with_source(geo: PartGeometry) -> tuple[tuple[float, float, float], Literal["obb", "aabb"]]:
    """Return ``((L, W, T), source)`` where ``source`` records ``'obb'`` or ``'aabb'`` fallback."""
    if geo.obb_size_mm is not None:
        valid = _valid_dims3(geo.obb_size_mm)
        if valid is not None:
            return valid, "obb"
        log.warning("invalid obb_size_mm %r for %s; falling back to AABB", geo.obb_size_mm, geo.source_file)
    a, b, c = sorted((float(x) if (x is not None and math.isfinite(float(x))) else 0.0 for x in geo.bbox.size),
                      reverse=True)
    return (a, b, c), "aabb"


def obb_dims(geo: PartGeometry) -> tuple[float, float, float]:
    """True oriented bounding box dimensions sorted largest-to-smallest (L, W, T), falling
    back to sorted world-axis AABB dimensions when OBB was not populated."""
    dims, _ = obb_dims_with_source(geo)
    return dims


def _is_open_arc_shell(geo: PartGeometry) -> bool:
    """True when a wound_tube solid is an open C-channel / hatch arc (< 330 deg sweep)."""
    if geo.arc_sweep_deg is not None:
        return geo.arc_sweep_deg < FULL_TUBE_ARC_MIN_DEG
    # Fallback when arc_sweep_deg is absent (e.g. hand-built PartGeometry): a full circular
    # tube has two nearly equal cross-section dimensions perpendicular to its long axis.
    a, b, c = obb_dims(geo)
    return b > 0 and c < 0.80 * b


def family_geometry(geo: PartGeometry, family: str) -> PartGeometry:
    """``geo`` as the family sees it. Idempotent (a re-draft passes the result back in)."""
    weld_strip = family not in WELDMENT_FAMILIES
    keep = LAMINATE_KINDS if family in LAMINATE_FAMILIES else None
    feats = [
        f for f in geo.features
        if (not weld_strip or f.kind not in WELDMENT_KINDS) and (keep is None or f.kind in keep)
    ]
    if family == "routed_panel":
        # a round panel's outline read as a turned diameter (length = the sheet): it is the
        # routed outline, dimensioned by the overall size
        scale = _UNIT_SCALE_MM.get((getattr(geo, "units", "mm") or "mm").lower(), 1.0)
        t_mm = panel_thickness(geo) * scale
        tol_mm = max(0.05 * scale, 1e-3 * t_mm)
        filtered = []
        for f in feats:
            if f.kind == K.turned_diameter:
                flen = _pos_float(f.params.get("length"))
                if flen is not None and abs(flen * scale - t_mm) <= tol_mm:
                    continue
            filtered.append(f)
        feats = filtered
    if family == "wound_tube":
        # the tube's own bore is the mandrel's, not a hole drilled in it
        feats = [f for f in feats if not _is_bore(f, geo)]
    a, b, c = obb_dims(geo)
    upd: dict[str, Any] = {"features": feats}
    if family in ZERO_REMOVED_VOL_FAMILIES:
        upd["removed_volume_mm3"] = 0.0
    if family in NON_SHEET_FAMILIES:
        upd.update(is_sheet_metal=False, sheet_thickness_mm=None)
    if family == "routed_panel":
        # cut from a sheet of the panel's thickness: no stock allowance, no facing
        # a round panel is routed, never turned: no turning axis, no turned datums
        upd.update(stock=StockKind.sheet, stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)), is_rotational=False)
    elif family in ("moulded_shell", "cored_control_surface"):
        upd.update(stock=StockKind.plate, stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)), is_rotational=False)
    elif family == "wound_tube":
        upd.update(stock=StockKind.tube, stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)))
        if _is_open_arc_shell(geo):
            upd["is_rotational"] = False
    elif family == "printed":
        upd.update(stock=StockKind.plate, stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)))
    return geo.model_copy(update=upd)


def _is_bore(f, geo: PartGeometry) -> bool:
    """A hole along the part's long axis at least half its smaller OBB cross size: the tube's bore."""
    if f.kind not in HOLE_KINDS or f.axis is None:
        return False
    dia = _pos_float(f.params.get("diameter"))
    if dia is None:
        return False
    a_obb, b_obb, c_obb = obb_dims(geo)
    cross = min(b_obb, c_obb)
    if cross <= 0.0:
        return False
    s = geo.bbox.size
    a = (abs(float(f.axis.x)), abs(float(f.axis.y)), abs(float(f.axis.z)))
    if max(a) <= 0.0:
        return False
    s_sorted = sorted(s, reverse=True)
    long_ax = max(range(3), key=lambda k: s[k])
    if s_sorted[0] > 1.05 * max(s_sorted[1], 1e-9):
        if max(range(3), key=lambda k: a[k]) != long_ax:
            return False
    elif a_obb > 1.2 * max(b_obb, 1e-9):
        # Oblique tube: axis must lie within the dominant AABB extent axes (not along the narrowest AABB axis).
        short_ax = min(range(3), key=lambda k: s[k])
        if s[short_ax] < 0.8 * s_sorted[0] and a[short_ax] > max(a[k] for k in range(3) if k != short_ax):
            return False
    elif max(range(3), key=lambda k: a[k]) != long_ax:
        return False
    return dia >= 0.5 * cross


def panel_thickness(geo: PartGeometry) -> float:
    """True panel thickness from OBB (smallest OBB extent), falling back to AABB."""
    return float(obb_dims(geo)[2])


def hole_count(geo: PartGeometry) -> int:
    n = 0
    for f in geo.features:
        if f.kind in HOLE_KINDS:
            n += int(f.params.get("count", 1) or 1)
    return n
