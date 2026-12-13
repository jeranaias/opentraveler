"""Roll-ups: hours by work centre, cost (parts + labour + consumables), lead time (material
lead plus the critical path through the sub-assemblies) and mass / CG."""

from __future__ import annotations

import numpy as np

from mfgr.model import ShopConfig

from . import scene as scene_mod
from . import support as support_mod
from .model import AssemblyDraft

HOURS_PER_DAY = 8.0


def op_owner(d: AssemblyDraft) -> dict[int, str]:
    """op seq -> the built assembly it works on (delegates to ``support.op_owners``)."""
    return support_mod.op_owners(d)


def rollup(d: AssemblyDraft, shop: ShopConfig | None, bounds: scene_mod.Bounds) -> dict:
    bom = d.mbom
    wcs = {w.id: w for w in (shop.work_centers if shop else [])}
    # ---- hours
    hours: dict[str, dict] = {}
    labour_cost = 0.0
    owner = op_owner(d)
    mult = {seq: max(1.0, bom.units(a)) for seq, a in owner.items()}  # a sub-assembly built n times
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
        per = max(1.0, bom.units(bom.owner(ln)))
        if it.unit_cost is None:
            unpriced.append(it.part_number)
            continue
        qty = ln.qty / 1000.0 if (it.unit == "kg" and ln.unit == "g") or (it.unit == "m" and ln.unit == "mm") \
            or (it.unit == "l" and ln.unit == "ml") else ln.qty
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
    memo: dict[str, tuple[float, list[str]]] = {}

    def cp(asm: str, seen: tuple[str, ...] = ()) -> tuple[float, list[str]]:
        if asm in memo:
            return memo[asm]
        best: tuple[float, list[str]] = (0.0, [])
        for ln in bom.direct_lines(asm):
            if ln.child in built and ln.child not in seen:
                c = cp(ln.child, seen + (asm,))
                if c[0] > best[0]:
                    best = c
        memo[asm] = (best[0] + own_min.get(asm, 0.0), best[1] + [asm])
        return memo[asm]

    build_min, path = cp(bom.root)
    leads = [(it.lead_days, pn) for pn, it in bom.items.items() if it.lead_days and it.kind != "assembly"]
    mat_lead, mat_item = max(leads) if leads else (0.0, None)
    # ---- mass / CG
    tot = 0.0
    positioned_mass = 0.0
    unpositioned_mass = 0.0
    unpositioned_items: list[str] = []
    mom = np.zeros(3)
    missing: list[str] = []
    for inst in scene_mod.instances(bom):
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
        anc_mult = 1.0
        for aid in inst.id.split("/")[:-1]:
            aln = bom.line(aid)
            if aln is not None:
                anc_mult *= aln.qty
        m = it.mass_kg * inst.line.qty * anc_mult
        tot += m
        positioned_mass += m
        mom += m * w
    for inst in scene_mod.instances(bom, include_kinds=("consumable",)):
        it = bom.items[inst.item]
        ln = inst.line
        anc_mult = 1.0
        for aid in inst.id.split("/")[:-1]:
            aln = bom.line(aid)
            if aln is not None:
                anc_mult *= aln.qty
        if ln.unit == "g":
            m = (ln.qty / 1000.0) * anc_mult
        elif ln.unit == "kg":
            m = ln.qty * anc_mult
        elif it.mass_kg is not None:
            m = it.mass_kg * ln.qty * anc_mult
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
    cg = (mom / positioned_mass).round(1).tolist() if positioned_mass > 0 else None
    cg_notes: list[str] = []
    if unpositioned_mass > 0:
        cg_notes.append(
            f"CG excludes {round(unpositioned_mass, 4):g} kg of unpositioned consumable(s) "
            f"({', '.join(unpositioned_items[:6])}{' ...' if len(unpositioned_items) > 6 else ''}); "
            "set cg_mm to include them in CG"
        )
    total_h = sum(h["setup_min"] + h["run_min"] for h in hours.values()) / 60.0
    cure_h = sum(h["unattended_cure_min"] for h in hours.values()) / 60.0
    return {
        "hours": hours,
        "total_hours": round(total_h, 3),
        "labour_hours": round(sum(h["labour_min"] for h in hours.values()) / 60.0, 3),
        "cure_hours": round(cure_h, 3),
        "cost": {"parts": round(parts_cost, 2), "labour": round(labour_cost, 2), "consumables": round(cons_cost, 2),
                 "total": round(parts_cost + labour_cost + cons_cost, 2), "unpriced": sorted(set(unpriced))},
        "lead": {"material_days": mat_lead, "material_item": mat_item, "build_hours": round(build_min / 60.0, 2),
                 "critical_path": path, "total_days": round(mat_lead + build_min / 60.0 / HOURS_PER_DAY, 2)},
        "mass": {"kg": round(tot, 4) if tot else None, "cg_mm": cg, "missing": missing,
                 "unpositioned_mass_kg": round(unpositioned_mass, 4), "unpositioned_items": unpositioned_items,
                 "cg_notes": cg_notes},
        "counts": {"items": len(bom.items), "lines": len(bom.lines), "ops": len(d.operations),
                   "sub_assemblies": len(built) - 1},
    }
