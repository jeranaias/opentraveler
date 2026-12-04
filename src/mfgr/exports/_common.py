"""Shared lookups for the exports: balloons, outside processes, approval stamp, shop helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass

from mfgr.model import Characteristic, Draft, DraftStatus, Material, Operation, PartInput, ShopConfig, WorkCenter

APPROVED_STATES = {DraftStatus.approved, DraftStatus.releasing, DraftStatus.released}


def balloons(d: Draft) -> dict[str, tuple[int | None, str]]:
    """characteristic id -> (balloon number, view) from the drawing record."""
    out: dict[str, tuple[int | None, str]] = {}
    for dim in d.drawing.dimensions:
        if dim.characteristic_id and dim.characteristic_id not in out:
            out[dim.characteristic_id] = (dim.balloon, dim.view)
    return out


def char_number(d: Draft) -> dict[str, str]:
    """characteristic id -> the number shown on the sheet (balloon if drawn, else the id)."""
    b = balloons(d)
    return {c.id: (str(b[c.id][0]) if c.id in b and b[c.id][0] is not None else c.id)
            for c in d.inspection.characteristics}


def balloon_sort_key(c: Characteristic, bl_map: dict[str, tuple[int | None, str]]) -> tuple[int, int, int, str]:
    """Sort key placing ballooned characteristics in strict ascending balloon order, unballooned last."""
    info = bl_map.get(c.id)
    bnum = info[0] if info is not None else None
    if bnum is not None:
        return (0, int(bnum), 0 if c.operation_seq is not None else 1, c.id)
    return (1, 0 if c.operation_seq is not None else 1, int(c.operation_seq or 0), c.id)


def find_wc(op: Operation, shop: ShopConfig | None) -> WorkCenter | None:
    if shop is None:
        return None
    return next((w for w in shop.work_centers if w.id == op.work_center_id), None)


def is_outside(op: Operation, shop: ShopConfig | None) -> bool:
    wc = find_wc(op, shop)
    if wc is not None:
        return wc.kind == "outside"
    return op.work_center_id.upper().startswith("OSP") or op.description.lower().startswith("outside")


def outside_ops(d: Draft, shop: ShopConfig | None) -> list[Operation]:
    return [o for o in sorted(d.routing.operations, key=lambda o: o.seq) if is_outside(o, shop)]


def wc_name(op: Operation, shop: ShopConfig | None) -> str:
    wc = find_wc(op, shop)
    if wc is not None:
        return wc.name
    return op.work_center_id


def lookup_material(part: PartInput, shop: ShopConfig | None) -> Material | None:
    """Resolve ``part.material`` against ``shop.materials`` without raising."""
    if shop is None or not shop.materials or not (part.material or "").strip():
        return None
    from mfgr.routing.shop import resolve_material

    return resolve_material(part.material, shop)


def shop_units(shop: ShopConfig | None, default: str = "mm") -> str:
    """Effective length units for a shop ('mm' or 'in')."""
    if shop is not None:
        direct = (getattr(shop, "units", None) or "").strip().lower()
        if direct in ("mm", "in"):
            return direct
        if shop.drafting is not None:
            du = (shop.drafting.units or "").strip().lower()
            if du in ("mm", "in"):
                return du
    d = (default or "mm").strip().lower()
    return "in" if d == "in" else "mm"


def shop_currency(shop: ShopConfig | None, part: PartInput | None = None) -> str:
    """Effective ISO currency code, preferring part override then shop currency then USD."""
    if part is not None:
        pc = (getattr(part, "currency", None) or "").strip()
        if pc:
            return pc.upper()
    if shop is not None:
        sc = (getattr(shop, "currency", None) or "").strip()
        if sc:
            return sc.upper()
    return "USD"


def effective_family(d: Draft) -> str:
    """Normalized process category / family id for export formatting and costing."""
    mb = (getattr(d.part, "make_buy", "make") or "make").strip().lower()
    if mb in ("buy", "consumable"):
        return mb
    fam = (d.routing.family or d.part.process_family or "").strip().lower()
    if fam:
        return fam
    if d.routing.print_spec is not None or d.part.print_spec is not None:
        return "printed"
    if d.geometry.is_sheet_metal:
        return "sheet_metal"
    return "machined"


def _pos_int(val: object) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        iv = int(float(val))
    except (TypeError, ValueError):
        return None
    return iv if iv > 0 else None


def is_batch_cure(op: object, wc: object | None = None, qty: int | None = None) -> tuple[bool, int | None]:
    """Detect whether an operation/step runs as a shared thermal/cure batch rather than
    sequentially per part. Returns ``(is_batch, capacity)`` where ``capacity is None``
    means the entire lot shares one batch cycle.

    Guards against double-dividing operations whose ``machine_min_per_part`` has already
    been amortized across batch cycles (signalled via ``estimates['batch_amortized']``).
    """
    est = getattr(getattr(op, "confidence", None), "estimates", None)
    est = est if isinstance(est, dict) else {}
    if est.get("batch_amortized"):
        return False, None
    # Detect already-amortized batch step (e.g. machine_min_per_part == batches * cycle_min / qty)
    if qty and qty > 0 and "batches" in est and "cycle_min" in est:
        mach = float(getattr(op, "machine_min_per_part", 0.0) or 0.0)
        b_cnt = float(est["batches"] or 0.0)
        c_min = float(est["cycle_min"] or 0.0)
        if b_cnt > 0 and c_min > 0 and abs(mach * qty - b_cnt * c_min) <= max(1.0, 0.02 * b_cnt * c_min):
            return False, None

    eff_batch = bool(getattr(op, "batch_mode", False) or est.get("batch_mode"))
    cap = _pos_int(getattr(op, "cure_batch_capacity", None))
    if cap is None:
        cap = _pos_int(getattr(op, "batch_capacity", None))
    if cap is None:
        cap = _pos_int(est.get("cure_batch_capacity")) or _pos_int(est.get("batch_capacity"))
    if cap is not None:
        eff_batch = True

    if wc is not None:
        wc_cap = _pos_int(getattr(wc, "cure_batch_capacity", None)) or _pos_int(getattr(wc, "batch_capacity", None))
        phys = getattr(wc, "physics", None)
        if wc_cap is None and isinstance(phys, dict):
            wc_cap = _pos_int(phys.get("cure_batch_capacity")) or _pos_int(phys.get("batch_capacity"))
        if cap is None and wc_cap is not None:
            cap = wc_cap
        wc_kind = (getattr(wc, "kind", None) or "").strip().lower()
        run_m = float(getattr(op, "run_min_per_part", 0.0) or 0.0)
        mach_m = float(getattr(op, "machine_min_per_part", 0.0) or 0.0)
        if wc_kind == "cure" and run_m <= 1e-9 and mach_m > 0.0:
            eff_batch = True

    return eff_batch, cap


def batch_count(qty: int, capacity: int | None) -> int:
    """Number of oven/thermal batches needed for ``qty`` parts."""
    if qty <= 0:
        return 0
    if capacity is None or capacity <= 0:
        return 1
    return max(1, math.ceil(qty / capacity))


def approval_stamp(d: Draft, sha: str | None = None) -> tuple[bool, str]:
    """(approved, text). Exports of an unapproved draft carry a NOT APPROVED stamp."""
    if d.status in APPROVED_STATES and d.approved_by:
        s = f"Approved by {d.approved_by} {d.approved_at or ''}".strip()
        if sha:
            s += f"  sha256 {sha[:12]}"
        return True, s
    return False, f"NOT APPROVED - DRAFT ({d.status.value}) - DO NOT RELEASE TO THE FLOOR"


@dataclass(frozen=True)
class PrintInfo:
    """Print control for a document leaving the system: who exported it, when, and
    whether the draft has been superseded by a newer revision."""

    printed_by: str | None = None
    printed_at: str | None = None
    superseded_by: str | None = None

    def line(self) -> str:
        s = "printed"
        if self.printed_at:
            s += f" {self.printed_at}"
        if self.printed_by:
            s += f" by {self.printed_by}"
        return s

    def superseded_text(self) -> str | None:
        if not self.superseded_by:
            return None
        return f"SUPERSEDED by {self.superseded_by} - DO NOT USE"
