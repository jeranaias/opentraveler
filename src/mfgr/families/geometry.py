"""The geometry a family is drafted from: the recognised model with the machining-only
readings taken out.

Feature recognition reads every model as a machined part. On a laminate or a print some
of its readings are wrong in kind: plates, gussets and weld beads (weldment vocabulary)
on a sandwich panel, and a removed-stock share on a part that was never cut from stock.
"""

from __future__ import annotations

from mfgr.model import FeatureKind as K
from mfgr.model import PartGeometry, StockKind

WELDMENT_KINDS = {K.gusset, K.weld, K.plate}
HOLE_KINDS = {K.through_hole, K.blind_hole, K.threaded_hole, K.counterbore}
#: a laminate's shape is the mould's or the mandrel's: only what is cut or drilled after cure
#: is a feature of the part
LAMINATE_KINDS = HOLE_KINDS | {K.slot}


#: families that are never sheet metal (clear is_sheet_metal so no duplicate sheet thickness check fires)
NON_SHEET_FAMILIES = {"printed", "moulded_shell", "wound_tube", "cored_control_surface"}
#: families whose shape is the mould's or mandrel's: only post-cure cuts/bores remain
LAMINATE_FAMILIES = {"moulded_shell", "wound_tube", "cored_control_surface"}
#: minimum cylindrical arc sweep (deg) for a wound tube to be treated as a full rotational tube
FULL_TUBE_ARC_MIN_DEG = 330.0


def obb_dims(geo: PartGeometry) -> tuple[float, float, float]:
    """True oriented bounding box dimensions sorted largest-to-smallest (L, W, T), falling
    back to sorted world-axis AABB dimensions when OBB was not populated."""
    if geo.obb_size_mm is not None and len(geo.obb_size_mm) == 3 and all(x > 0 for x in geo.obb_size_mm):
        a, b, c = sorted((float(x) for x in geo.obb_size_mm), reverse=True)
        return (a, b, c)
    a, b, c = sorted((float(x) for x in geo.bbox.size), reverse=True)
    return (a, b, c)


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
    keep = LAMINATE_KINDS if family in LAMINATE_FAMILIES else None
    feats = [f for f in geo.features if f.kind not in WELDMENT_KINDS and (keep is None or f.kind in keep)]
    if family == "routed_panel":
        # a round panel's outline read as a turned diameter (length = the sheet): it is the
        # routed outline, dimensioned by the overall size
        t = panel_thickness(geo)
        feats = [f for f in feats if not (f.kind == K.turned_diameter and abs(f.params.get("length", 0.0) - t) <= 0.05)]
    if family == "wound_tube":
        # the tube's own bore is the mandrel's, not a hole drilled in it
        feats = [f for f in feats if not _is_bore(f, geo)]
    a, b, c = obb_dims(geo)
    upd: dict = {"features": feats, "removed_volume_mm3": 0.0}
    if family in NON_SHEET_FAMILIES:
        upd.update(is_sheet_metal=False, sheet_thickness_mm=None)
    if family == "routed_panel":
        # cut from a sheet of the panel's thickness: no stock allowance, no facing
        # a round panel is routed, never turned: no turning axis, no turned datums
        upd.update(stock=StockKind.sheet, stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)), is_rotational=False)
    elif family in ("moulded_shell", "cored_control_surface"):
        upd.update(stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)), is_rotational=False)
    elif family == "wound_tube":
        upd.update(stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)))
        if _is_open_arc_shell(geo):
            upd["is_rotational"] = False
    elif family == "printed":
        upd.update(stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)))
        if family == "moulded_shell" and geo.is_rotational:
            # A true axisymmetric moulded shell (dome / radome) has two nearly equal cross-section
            # dimensions perpendicular to its revolution axis; a partial-arc curved shell patch
            # (e.g. an opening edge frame) has an elongated cross-section and must never be treated
            # as a turned solid.
            dims = sorted(geo.bbox.size)
            has_equal_pair = (
                abs(dims[0] - dims[1]) <= 0.15 * max(dims[1], 1e-6)
                or abs(dims[1] - dims[2]) <= 0.15 * max(dims[2], 1e-6)
            )
            if not has_equal_pair:
                upd["is_rotational"] = False
    return geo.model_copy(update=upd)


def _is_bore(f, geo: PartGeometry) -> bool:
    """A hole along the part's long axis at least half its smaller cross size: the tube's bore."""
    if f.kind not in HOLE_KINDS or f.axis is None:
        return False
    s = geo.bbox.size
    long_ax = max(range(3), key=lambda k: s[k])
    a = (abs(f.axis.x), abs(f.axis.y), abs(f.axis.z))
    if max(range(3), key=lambda k: a[k]) != long_ax:
        return False
    cross = min(s[k] for k in range(3) if k != long_ax)
    return f.params.get("diameter", 0.0) >= 0.5 * cross


def panel_thickness(geo: PartGeometry) -> float:
    """True panel thickness from OBB (smallest OBB extent), falling back to AABB."""
    return float(obb_dims(geo)[2])


def hole_count(geo: PartGeometry) -> int:
    n = 0
    for f in geo.features:
        if f.kind in HOLE_KINDS:
            n += int(f.params.get("count", 1) or 1)
    return n
