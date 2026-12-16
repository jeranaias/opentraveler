"""draft_routing: rules -> physics times -> calibration -> confidence."""

from __future__ import annotations

import math

from mfgr.model import (Confidence, Material, Operation, PartGeometry, PartInput, Routing, RoutingAlternative,
                        ShopConfig)

from .calibration import MIN_ROWS_WC, Calibrator, Estimate, as_calibrator
from .physics import OpTimes, op_times
from .rules import Plan, PlannedOp, plan_operations
from .shop import resolve_material

# --- thresholds: a line is ready only inside all of these -------------------
AGREE_RUN = 0.20  # max spread between the three run estimates, relative to their median
AGREE_SETUP = 0.25  # setup actuals are noisier
MAX_INTERVAL = 0.60  # max (P90 - P10) / point estimate
MAX_NEAREST_DIST = 1.5  # nearest past op further than this (z-units RMS) -> novel part
WC_RATIO_RANGE = (0.5, 2.0)  # standard data off by more than this at a work center -> review the data
# an estimate disagreement / wide interval is a flag only when the gap matters: more than
# this in absolute terms, or more than LOT_SHARE of the part's whole lot labor
GAP_MIN = {"run": 1.0, "setup": 10.0}  # min/part run, min setup
LOT_SHARE = 0.05

_NAMES = {"physics_cal": "physics (shop-calibrated)", "model": "history model", "nearest": "nearest past part"}


def _material(part: PartInput, shop: ShopConfig) -> tuple[Material | None, str | None]:
    if part.material is None or not part.material.strip():
        return None, "Material not given: choose the material (" + ", ".join(m.code for m in shop.materials) + ")."
    m = resolve_material(part.material, shop)
    if m is None:
        return None, (f"Material '{part.material}' is not in the shop material list; choose one of "
                      + ", ".join(m.code for m in shop.materials) + ".")
    return m, None


MACHINING_TAGS = ("mill", "mill5", "turn")
DEFAULT_LOT_FOR_COST = 25  # lot used to price setup plans when the quantity is unknown


def _timed(part: PartInput, geo: PartGeometry, shop: ShopConfig, mat, note):
    plan = plan_operations(part, geo, shop, mat, note)
    timed = []
    for op in plan.ops:
        if plan.material is None:
            t = OpTimes(0.0, 0.0, 0.0, {}, {})
            notes = ["material unknown and shop has no fallback material"]
        else:
            t, notes = op_times(op, part, geo, plan.material)
        t.features["physics_setup_min"] = t.setup_min
        t.features["physics_run_min"] = t.run_min
        timed.append((op, t, notes))
    return plan, timed


def _price(label: str, timed, qty: int) -> RoutingAlternative:
    """Per-part cost across the full routing (setup amortized over lot, machine + labor run,
    plus outside unit/minimum costs), while reporting machining setup count and ops."""
    cost = machine = 0.0
    lines, setups = [], 0
    for op, t, _ in timed:
        rate_setup = op.wc.labor_rate_per_hr + op.wc.machine_rate_per_hr
        cost += t.setup_min / 60.0 * rate_setup / qty
        cost += t.machine_min / 60.0 * op.wc.machine_rate_per_hr + t.labor_min / 60.0 * op.wc.labor_rate_per_hr
        if op.tag == "outside":
            terms = op.ctx.get("terms")
            if terms is not None:
                if terms.unit_cost is not None:
                    cost += float(terms.unit_cost)
                if terms.minimum_cost is not None:
                    cost += float(terms.minimum_cost) / qty
        if op.tag not in MACHINING_TAGS:
            continue
        setups += 1
        machine += t.machine_min
        lines.append(f"{op.wc.id}: {op.description}")
    return RoutingAlternative(label=label, operations=lines, setups=setups, machine_min_per_part=round(machine, 2),
                              cost_per_part=round(cost, 2), lot_quantity=qty)


def _plan_choice(part: PartInput, geo: PartGeometry, shop: ShopConfig):
    """Price the setup plans the shop could run (one 5-axis clamping vs 3-axis op 1 /
    op 2 / side setups) at the lot size, keep the cheaper, list the other."""
    mat, note = _material(part, shop)
    plan, timed = _timed(part, geo, shop, mat, note)
    alts: list[RoutingAlternative] = []
    if shop.rules and {"five_axis_consolidate", "price_setup_plans"} <= set(shop.rules) \
            and any(op.tag == "mill5" for op in plan.ops):
        shop_data = shop.model_dump()
        shop_data["rules"] = [r for r in shop.rules if r != "five_axis_consolidate"]
        other_shop = ShopConfig.model_validate(shop_data)
        plan_b, timed_b = _timed(part, geo, other_shop, mat, note)
        sig_a = [(o.wc.id, o.tag, o.description) for o in plan.ops]
        sig_b = [(o.wc.id, o.tag, o.description) for o in plan_b.ops]
        if sig_b != sig_a and set(plan_b.global_blockers) <= set(plan.global_blockers):
            qty = part.quantity if part.quantity and part.quantity > 0 else DEFAULT_LOT_FOR_COST
            a = _price("5-axis: side features in one clamping", timed, qty)
            b = _price("3-axis: one setup per side", timed_b, qty)
            if b.cost_per_part < a.cost_per_part:
                plan, timed, a, b = plan_b, timed_b, b, a
            a.chosen = True
            alts = [a, b]
    return plan, timed, alts


def _plan(part: PartInput, geo: PartGeometry, shop: ShopConfig) -> tuple[Plan, list[tuple[PlannedOp, OpTimes, list[str]]]]:
    plan, timed, _ = _plan_choice(part, geo, shop)
    return plan, timed


def operation_features(part: PartInput, geo: PartGeometry, shop: ShopConfig) -> dict[int, dict]:
    """The feature dict per routing seq, as stored with a released op and joined to
    its actuals to make a history row."""
    _, timed = _plan(part, geo, shop)
    return {10 * (i + 1): {"work_center_id": op.wc.id, **t.features} for i, (op, t, _) in enumerate(timed)}


def _spread(vals: dict[str, float]) -> tuple[float, str]:
    """Relative spread (max-min)/median and a message naming the extreme pair."""
    items = [(k, v) for k, v in vals.items() if v is not None and v > 0]
    if len(items) < 2:
        return 0.0, ""
    vs = sorted(v for _, v in items)
    med = vs[len(vs) // 2] if len(vs) % 2 else (vs[len(vs) // 2 - 1] + vs[len(vs) // 2]) / 2
    lo = min(items, key=lambda kv: kv[1])
    hi = max(items, key=lambda kv: kv[1])
    s = (hi[1] - lo[1]) / med
    return s, f"{_NAMES.get(hi[0], hi[0])} and {_NAMES.get(lo[0], lo[0])} disagree by {s * 100:.0f}%"


NO_HISTORY = ("No shop history: {n} operation time(s) are physics / standard data only (no past jobs to check "
              "them against): confirm the times, or load the shop's job history")


def _matters(name: str, gap: float, lot: int, lot_labor: float | None) -> bool:
    """A time gap (minutes per part for run, minutes for setup) worth an engineer's look."""
    if gap > GAP_MIN[name]:
        return True
    if lot_labor and lot_labor > 0:
        return (gap * lot if name == "run" else gap) > LOT_SHARE * lot_labor
    return False


def assess(tag: str, est: dict[str, Estimate] | None, blockers: list[str],
           process: str | None = None, lot: int = 1,
           lot_labor: float | None = None, terms=None) -> tuple[Confidence, float, float]:
    """Confidence for one op, plus the chosen setup and run multipliers on physics.
    `lot` and `lot_labor` (the part's whole lot labor, minutes) size the gaps: a spread
    too small to matter stays in the estimates, not in the reasons."""
    reasons = list(blockers)
    estimates: dict[str, float] = {}
    s_mult = r_mult = 1.0
    if tag == "outside":
        # `terms`: the shop finish behind the op (mfgr.model.Finish). Its supplier and
        # lead time answer the purchasing question; unit_cost is optional on finishes, so
        # a missing unit_cost is surfaced in estimates/notes rather than blocking ready.
        if terms is not None and terms.supplier and terms.lead_days is not None:
            estimates["lead_days"] = float(terms.lead_days)
            if terms.unit_cost is not None:
                estimates["unit_cost"] = float(terms.unit_cost)
            else:
                estimates["unit_cost_missing"] = 1.0
            return Confidence(score=0.8 if not reasons else 0.1, ready=not reasons, reasons=reasons,
                              estimates=estimates), 1.0, 1.0
        if terms is not None and (terms.supplier or terms.lead_days is not None):
            gap = " and ".join(w for w, ok in (("supplier", terms.supplier), ("lead time", terms.lead_days is not None))
                               if not ok)
            reasons.append(f"purchasing: the shop's {terms.name} finish has no {gap}: set it on the Shop page "
                           "(finishes)")
        else:
            reasons.append(f"purchasing: choose the supplier for {process or 'this outside process'} and confirm "
                           "price and lead time")
        return Confidence(score=0.0, ready=False, reasons=reasons, estimates=estimates), 1.0, 1.0
    if est is None:
        # times from physics / standard data only: one draft-level confirmation
        # (NO_HISTORY), not a flag on every line
        return Confidence(score=0.5 if not blockers else 0.1, ready=not blockers, reasons=reasons,
                          estimates=estimates), 1.0, 1.0

    ratios: list[float] = []
    for name, thr in (("run", AGREE_RUN), ("setup", AGREE_SETUP)):
        e = est[name]
        estimates[f"physics_{name}"] = round(e.physics, 4)
        estimates[f"history_rows_{name}"] = float(e.n_wc_rows)
        if e.physics <= 0:
            continue
        if e.n_wc_rows == 0:
            reasons.append(f"no history for this work center ({name})")
            ratios.append(math.inf)
            continue
        if e.n_wc_rows < MIN_ROWS_WC:
            reasons.append(f"only {e.n_wc_rows} history rows at this work center ({name}); need {MIN_ROWS_WC}")
            ratios.append(math.inf)
        for k in ("physics_cal", "model", "p10", "p90", "nearest", "nearest_dist", "wc_ratio"):
            v = getattr(e, k)
            if v is not None:
                estimates[f"{k}_{name}"] = round(float(v), 4)
        if e.wc_ratio is not None and not (WC_RATIO_RANGE[0] <= e.wc_ratio <= WC_RATIO_RANGE[1]):
            reasons.append(f"standard data is off by {e.wc_ratio:.2f}x at this work center ({name}); "
                           "review the time standards")
        if e.model is None:
            if e.n_wc_rows >= MIN_ROWS_WC:
                reasons.append(f"not enough history overall for the calibrated model ({name})")
            ratios.append(math.inf)
        elif e.model <= 0:
            reasons.append(f"model collapsed to zero ({name})")
            ratios.append(math.inf)
        else:
            width = (e.p90 - e.p10) / e.model if e.p10 is not None and e.p90 is not None else math.inf
            big = not math.isfinite(width) or _matters(name, width * e.model, lot, lot_labor)
            if width > MAX_INTERVAL and big:
                reasons.append(f"P10-P90 interval is {width * 100:.0f}% of the estimate ({name}); too wide")
            ratios.append(width / MAX_INTERVAL if big else min(width / MAX_INTERVAL, 1.0))
        vals = {"physics_cal": e.physics_cal, "model": e.model, "nearest": e.nearest}
        spread, msg = _spread(vals)
        live = [v for v in vals.values() if v is not None and v > 0]
        big = len(live) > 1 and _matters(name, max(live) - min(live), lot, lot_labor)
        if spread > thr and big:
            reasons.append(f"{msg} ({name} time)")
        ratios.append(spread / thr if big else min(spread / thr, 1.0))
        if e.nearest_dist is not None:
            if e.nearest_dist > MAX_NEAREST_DIST:
                reasons.append(f"no similar past part at this work center (distance {e.nearest_dist:.1f}) ({name})")
            ratios.append(e.nearest_dist / MAX_NEAREST_DIST)
        best = e.model if e.model is not None else e.physics_cal
        if best is not None and e.physics > 0:
            if name == "run":
                r_mult = best / e.physics
            else:
                s_mult = best / e.physics
    worst = max(ratios) if ratios else math.inf
    score = 0.0 if not math.isfinite(worst) else max(0.0, min(1.0, 1.0 - 0.5 * worst))
    if not math.isfinite(worst):
        score = 0.15
    if blockers:
        score = min(score, 0.3)
    ready = not reasons and score >= 0.5
    s_mult = max(0.25, min(4.0, s_mult))
    r_mult = max(0.25, min(4.0, r_mult))
    return Confidence(score=round(score, 3), ready=ready, reasons=reasons, estimates=estimates), s_mult, r_mult


def draft_routing(part: PartInput, geo: PartGeometry, shop: ShopConfig, history: list[dict] | None = None) -> Routing:
    """Draft the routing. `history` is a list of history rows (see
    `mfgr.routing.calibration`) or an already-fitted `Calibrator`."""
    plan, timed, alts = _plan_choice(part, geo, shop)
    cal: Calibrator | None = as_calibrator(history)
    ops: list[Operation] = []
    notes_out: list[str] = []
    n_physics = 0
    lot = part.quantity if part.quantity and part.quantity > 0 else DEFAULT_LOT_FOR_COST
    lot_labor = sum(t.setup_min + t.labor_min * lot for _, t, _ in timed)
    for i, (op, t, notes) in enumerate(timed):
        blockers = list(plan.global_blockers) + list(op.blockers) + list(notes)
        # an unknown material is one question (approval waits on it), not a copy on every line
        est = cal.estimate(op.wc.id, t.features) if cal is not None and op.tag != "outside" else None
        if est is None and op.tag != "outside":
            n_physics += 1
        terms = op.ctx.get("terms")
        if op.tag == "outside" and terms is not None and terms.supplier and terms.lead_days is not None \
                and terms.unit_cost is None:
            notes_out.append(
                f"Outside op {op.wc.id} ({terms.name}): no unit_cost on shop finish; quote pricing will show TBD."
            )
        conf, s_mult, r_mult = assess(op.tag, est, blockers, op.wc.process_name.replace(" (outside)", "").lower(),
                                      lot, lot_labor, terms)
        conf.estimates.update({f"physics_{k}": round(v, 4) for k, v in t.breakdown.items()
                               if f"physics_{k}" not in conf.estimates})
        desc = op.description
        if op.tag == "inspect_inproc" and "after" in op.ctx:
            prev = next((o for o in ops if o.work_center_id == op.ctx["after"].wc.id
                         and o.description == op.ctx["after"].description), None)
            if prev is not None:
                desc = desc.replace(f"after {op.ctx['after'].wc.id}", f"after seq {prev.seq}")
        ops.append(Operation(
            seq=10 * (i + 1),
            work_center_id=op.wc.id,
            process_id=op.wc.process_id,
            description=desc,
            setup_min=round(t.setup_min * s_mult, 2),
            run_min_per_part=round(t.labor_min * r_mult, 3),
            machine_min_per_part=round(t.machine_min * r_mult, 3),
            feature_ids=list(op.feature_ids),
            confidence=conf,
        ))
    return Routing(part_number=part.part_number, revision=part.revision, operations=ops,
                   questions=list(plan.questions), alternatives=alts, notes=notes_out,
                   confirmations=list(plan.confirmations) + ([NO_HISTORY.format(n=n_physics)] if n_physics else []))
