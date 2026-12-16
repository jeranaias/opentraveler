"""Roll-ups: hours by work centre, cost (parts + labour + consumables), lead time (material
lead plus the critical path through the sub-assemblies) and mass / CG."""

from __future__ import annotations

import logging
import math
from typing import Any

import numpy as np

from mfgr.model import ShopConfig

from . import scene as scene_mod
from . import support as support_mod
from .model import AssemblyDraft, Bom

log = logging.getLogger(__name__)

# Fallback shift length (hours per day) used only when shop/work-centre context omits shift configuration.
HOURS_PER_DAY = 8.0

_UNIT_SCALE: dict[tuple[str, str], float] = {
    ("kg", "g"): 1.0 / 1000.0,
    ("g", "kg"): 1000.0,
    ("m", "mm"): 1.0 / 1000.0,
    ("mm", "m"): 1000.0,
    ("l", "ml"): 1.0 / 1000.0,
    ("ml", "l"): 1000.0,
}


def _convert_qty(qty: float, src_unit: str, dst_unit: str, part_number: str) -> float:
    src = (src_unit or "ea").strip().lower()
    dst = (dst_unit or "ea").strip().lower()
    if src == dst:
        return qty
    scale = _UNIT_SCALE.get((dst, src))
    if scale is None:
        raise ValueError(f"cannot convert {part_number} line unit {src!r} to item unit {dst!r}")
    return qty * scale


def _simple_units(bom: Bom, pn: str) -> float:
    """Multiply line quantities down the tree; break cycles along simple paths on cyclic BOMs."""
    from .bom_io import BomError

    try:
        return bom.units(pn)
    except BomError as exc:
        log.debug("BOM units fallback to simple path for %s: %s", pn, exc)

    def _calc(node: str, path: tuple[str, ...]) -> float:
        if node == bom.root:
            return 1.0
        if node in path:
            return 0.0
        nxt = path + (node,)
        return sum(ln.qty * _calc(ln.parent, nxt) for ln in bom.parents_of(node))

    return _calc(pn, ())


def _positive_shift(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    if math.isfinite(v) and v > 0.0:
        return v
    return None


def _hours_per_day(d: AssemblyDraft, shop: ShopConfig | None, wcs: dict[str, Any],
                   hours_per_day: float | None = None) -> float:
    explicit = _positive_shift(hours_per_day)
    if explicit is not None:
        return explicit
    if shop is not None:
        wc_shifts: list[float] = []
        for op in d.ordered_ops():
            wc = wcs.get(op.work_center_id)
            if wc is None:
                continue
            phys = getattr(wc, "physics", None) or {}
            for attr in ("hours_per_day", "shift_hours", "hours_per_shift"):
                val = _positive_shift(getattr(wc, attr, None))
                if val is None and isinstance(phys, dict):
                    val = _positive_shift(phys.get(attr))
                if val is not None:
                    wc_shifts.append(val)
                    break
        if wc_shifts:
            return min(wc_shifts)
        for attr in ("hours_per_day", "shift_hours", "shift_length_hours"):
            val = _positive_shift(getattr(shop, attr, None))
            if val is not None:
                return val
    return HOURS_PER_DAY


def _parse_lead_days(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str) and not val.strip():
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0.0:
        return None
    return v


def _ancestor_multiplier(bom: Bom, inst_id: str, missing_ancestors: list[str]) -> float:
    anc_mult = 1.0
    for aid in inst_id.split("/")[:-1]:
        aln = bom.line(aid)
        if aln is None:
            if aid not in missing_ancestors:
                missing_ancestors.append(aid)
            continue
        anc_mult *= aln.qty
    return anc_mult


def _has_built_cycle(bom: Bom, built: set[str]) -> bool:
    state: dict[str, int] = {}  # 1 = visiting, 2 = done

    def visit(pn: str) -> bool:
        st = state.get(pn, 0)
        if st == 1:
            return True
        if st == 2:
            return False
        state[pn] = 1
        for ln in bom.direct_lines(pn):
            if ln.child in built and visit(ln.child):
                return True
        state[pn] = 2
        return False

    return visit(bom.root)


def op_owner(d: AssemblyDraft) -> dict[int, str]:
    """op seq -> the built assembly it works on (delegates to ``support.op_owners``)."""
    return support_mod.op_owners(d)


def rollup(d: AssemblyDraft, shop: ShopConfig | None, bounds: scene_mod.Bounds,
           hours_per_day: float | None = None) -> dict:
    bom = d.mbom
    wcs = {w.id: w for w in (shop.work_centers if shop else [])}
    # ---- hours
    hours: dict[str, dict] = {}
    labour_cost = 0.0
    unpriced_wcs: list[str] = []
    owner = op_owner(d)
    mult = {seq: max(1.0, _simple_units(bom, a)) for seq, a in owner.items()}  # a sub-assembly built n times
    for op in d.ordered_ops():
        h = hours.setdefault(op.work_center_id or "(none)", {"setup_min": 0.0, "run_min": 0.0, "labour_min": 0.0,
                                                             "unattended_cure_min": 0.0,
                                                             "ops": [], "kind": op.kind,
                                                             "name": wcs[op.work_center_id].name
                                                             if op.work_center_id in wcs else ""})
        k = mult.get(op.seq, 1.0)
        cure_unit = float(op.unattended_cure_min or 0.0) + (float(op.fixed_min) if op.kind == "cure" else 0.0)
        attended_run = op.fit_min_per_part * op.parts_count(bom) + (0.0 if op.kind == "cure" else op.fixed_min)
        # Parallel batch curing: multiple units of a sub-assembly cure together in one cycle while
        # attended fit/application work scales with unit count k.
        run = attended_run * k + cure_unit
        lab = op.labour_min(bom) * k
        h["setup_min"] += op.setup_min
        h["run_min"] += run
        h["labour_min"] += lab + op.setup_min
        h["unattended_cure_min"] += cure_unit
        h["ops"].append(op.seq)
        wc = wcs.get(op.work_center_id)
        if wc is not None:
            labour_cost += (lab + op.setup_min) / 60.0 * wc.labor_rate_per_hr
        else:
            unpriced_wcs.append(op.work_center_id or f"op:{op.seq}")
    for h in hours.values():
        h["hours"] = round((h["setup_min"] + h["run_min"]) / 60.0, 3)
        h["labour_hours"] = round(h["labour_min"] / 60.0, 3)
        h["cure_hours"] = round(h["unattended_cure_min"] / 60.0, 3)
    # ---- cost
    parts_cost = cons_cost = 0.0
    unpriced: list[str] = []
    for ln in bom.consumable_lines():
        it = bom.items[ln.child]
        if it.kind in ("assembly", "fixture"):
            continue
        per = max(1.0, _simple_units(bom, bom.owner(ln)))
        if it.unit_cost is None:
            unpriced.append(it.part_number)
            continue
        qty = _convert_qty(ln.qty, ln.unit, it.unit, it.part_number)
        qty *= per
        if it.kind == "consumable":
            cons_cost += qty * it.unit_cost
        else:
            parts_cost += qty * it.unit_cost
    # ---- lead time (a sub-assembly built n times: attended work scales by n, batch cures run in parallel)
    # Coverage: op_owner maps every op seq of the routing; an op missing from the map is
    # attributed to the root assembly (documented fallback, mirroring the hours loop's .get).
    own_min: dict[str, float] = {}
    for op in d.ordered_ops():
        a = owner.get(op.seq, bom.root)
        k = mult.get(op.seq, 1.0)
        cure_unit = float(op.unattended_cure_min or 0.0) + (float(op.fixed_min) if op.kind == "cure" else 0.0)
        attended_run = op.fit_min_per_part * op.parts_count(bom) + (0.0 if op.kind == "cure" else op.fixed_min)
        own_min[a] = own_min.get(a, 0.0) + op.setup_min + attended_run * k + cure_unit
    built = set(bom.built_assemblies())
    cyclic = _has_built_cycle(bom, built)
    memo: dict[Any, tuple[float, list[str]]] = {}

    def cp(asm: str, seen: tuple[str, ...] = ()) -> tuple[float, list[str]]:
        mkey = (asm, frozenset(seen)) if cyclic else asm
        if mkey in memo:
            return memo[mkey]
        best: tuple[float, list[str]] = (0.0, [])
        for ln in bom.direct_lines(asm):
            if ln.child in built and ln.child != asm and ln.child not in seen:
                c = cp(ln.child, seen + (asm,))
                if c[0] > best[0]:
                    best = c
        res = (best[0] + own_min.get(asm, 0.0), best[1] + [asm])
        memo[mkey] = res
        return res

    build_min, path = cp(bom.root)
    leads: list[tuple[float, str]] = []
    lead_warnings: list[str] = []
    for pn, it in bom.items.items():
        if it.kind == "assembly" or it.lead_days is None:
            continue
        ld = _parse_lead_days(it.lead_days)
        if ld is None:
            if not (isinstance(it.lead_days, (int, float)) and not isinstance(it.lead_days, bool)
                    and math.isfinite(float(it.lead_days)) and float(it.lead_days) == 0):
                lead_warnings.append(f"invalid lead_days {it.lead_days!r} on {pn}")
            continue
        leads.append((ld, pn))
    mat_lead, mat_item = max(leads) if leads else (0.0, None)
    # ---- mass / CG
    tot = 0.0
    positioned_mass = 0.0
    unpositioned_mass = 0.0
    unpositioned_items: list[str] = []
    missing_ancestors: list[str] = []
    mass_warnings: list[str] = []
    mom = np.zeros(3)
    missing: list[str] = []
    from .bom_io import BomError

    try:
        geom_instances = scene_mod.instances(bom)
        cons_instances = scene_mod.instances(bom, include_kinds=("consumable",))
    except BomError as exc:
        geom_instances = []
        cons_instances = []
        mass_warnings.append(str(exc))
    for inst in geom_instances:
        it = bom.items[inst.item]
        if it.mass_kg is None:
            missing.append(it.part_number)
            continue
        if it.cg_mm is not None:
            local = np.asarray(it.cg_mm, dtype=float)
        elif it.part_number in bounds:
            lo, hi = bounds[it.part_number]
            local = (lo + hi) / 2
        else:
            local = np.zeros(3)
        M = np.asarray(inst.matrix).reshape(4, 4)
        w = M[:3, :3] @ local + M[:3, 3]
        anc_mult = _ancestor_multiplier(bom, inst.id, missing_ancestors)
        m = it.mass_kg * inst.line.qty * anc_mult
        tot += m
        positioned_mass += m
        mom += m * w
    for inst in cons_instances:
        it = bom.items[inst.item]
        ln = inst.line
        anc_mult = _ancestor_multiplier(bom, inst.id, missing_ancestors)
        if ln.unit in ("g", "kg"):
            m = _convert_qty(ln.qty, ln.unit, "kg", it.part_number) * anc_mult
        elif it.mass_kg is not None:
            qty_in_item_unit = _convert_qty(ln.qty, ln.unit, it.unit, it.part_number)
            m = it.mass_kg * qty_in_item_unit * anc_mult
        else:
            m = None
        if m is None or m <= 0:
            continue
        tot += m
        if it.cg_mm is not None:
            M = np.asarray(inst.matrix).reshape(4, 4)
            w = M[:3, :3] @ np.asarray(it.cg_mm, dtype=float) + M[:3, 3]
            positioned_mass += m
            mom += m * w
        else:
            unpositioned_mass += m
            if it.part_number not in unpositioned_items:
                unpositioned_items.append(it.part_number)
    missing = sorted(set(missing))
    unpositioned_items = sorted(set(unpositioned_items))
    mass_warnings.extend(f"missing ancestor line {aid} in mass/CG multiplier" for aid in missing_ancestors)
    cg = (mom / positioned_mass).round(1).tolist() if positioned_mass > 0 else None
    cg_notes: list[str] = []
    if unpositioned_mass > 0:
        cg_notes.append(
            f"CG excludes {round(unpositioned_mass, 4):g} kg of unpositioned consumable(s) "
            f"({', '.join(unpositioned_items[:6])}{' ...' if len(unpositioned_items) > 6 else ''}); "
            "set cg_mm to include them in CG"
        )
    hpd = _hours_per_day(d, shop, wcs, hours_per_day)
    total_h = sum(h["setup_min"] + h["run_min"] for h in hours.values()) / 60.0
    cure_h = sum(h["unattended_cure_min"] for h in hours.values()) / 60.0
    lead_block: dict[str, Any] = {
        "material_days": mat_lead,
        "material_item": mat_item,
        "build_hours": round(build_min / 60.0, 2),
        "critical_path": path,
        "hours_per_day": hpd,
        "total_days": round(mat_lead + build_min / 60.0 / hpd, 2),
    }
    if lead_warnings:
        lead_block["warnings"] = lead_warnings
    mass_block: dict[str, Any] = {
        "kg": round(tot, 4) if tot else None,
        "cg_mm": cg,
        "missing": missing,
        "unpositioned_mass_kg": round(unpositioned_mass, 4),
        "unpositioned_items": unpositioned_items,
        "cg_notes": cg_notes,
    }
    if mass_warnings:
        mass_block["warnings"] = mass_warnings
        mass_block["missing_ancestors"] = list(missing_ancestors)
    return {
        "hours": hours,
        "total_hours": round(total_h, 3),
        "labour_hours": round(sum(h["labour_min"] for h in hours.values()) / 60.0, 3),
        "cure_hours": round(cure_h, 3),
        "cost": {
            "parts": round(parts_cost, 2),
            "labour": round(labour_cost, 2),
            "consumables": round(cons_cost, 2),
            "total": round(parts_cost + labour_cost + cons_cost, 2),
            "unpriced": sorted(set(unpriced)),
            "unpriced_work_centers": sorted(set(unpriced_wcs)),
        },
        "lead": lead_block,
        "mass": mass_block,
        "counts": {
            "items": len(bom.items),
            "lines": len(bom.lines),
            "ops": len(d.operations),
            "sub_assemblies": max(0, len(built) - (1 if bom.root in built else 0)),
        },
    }
