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


def family_geometry(geo: PartGeometry, family: str) -> PartGeometry:
    """``geo`` as the family sees it. Idempotent (a re-draft passes the result back in)."""
    keep = LAMINATE_KINDS if family in ("moulded_shell", "wound_tube") else None
    feats = [f for f in geo.features if f.kind not in WELDMENT_KINDS and (keep is None or f.kind in keep)]
    if family == "routed_panel":
        # a round panel's outline read as a turned diameter (length = the sheet): it is the
        # routed outline, dimensioned by the overall size
        t = min(geo.bbox.size)
        feats = [f for f in feats if not (f.kind == K.turned_diameter and abs(f.params.get("length", 0.0) - t) <= 0.05)]
    if family == "wound_tube":
        # the tube's own bore is the mandrel's, not a hole drilled in it
        feats = [f for f in feats if not _is_bore(f, geo)]
    a, b, c = sorted(geo.bbox.size, reverse=True)
    upd: dict = {"features": feats, "removed_volume_mm3": 0.0}
    if family == "routed_panel":
        # cut from a sheet of the panel's thickness: no stock allowance, no facing
        # a round panel is routed, never turned: no turning axis, no turned datums
        upd.update(stock=StockKind.sheet, stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)), is_rotational=False)
    elif family in ("printed", "moulded_shell", "wound_tube"):
        upd.update(stock_size_mm=(round(a, 3), round(b, 3), round(c, 3)))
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
    return float(min(geo.bbox.size))


def hole_count(geo: PartGeometry) -> int:
    n = 0
    for f in geo.features:
        if f.kind in HOLE_KINDS:
            n += int(f.params.get("count", 1) or 1)
    return n
