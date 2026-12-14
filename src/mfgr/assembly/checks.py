"""Assembly checks. Each returns one CheckResult; release refuses while a blocking check
fails unless it is covered by a named, reasoned waiver (or configured as ``warn`` for the
assembly's process pack in ShopConfig.assembly_gates).

* ASM-01 every MBOM child is consumed by exactly one op (or its line is phantom; a
  consumable may be split across ops);
* ASM-02 quantities balance: what the ops consume equals what the MBOM lists;
* ASM-03 no op consumes a sub-assembly before every op that builds it;
* ASM-04 fixtures the ops name exist as fixture items; bond ops have one or are free-hand;
* ASM-05 the mass and CG roll-up matches the declared value within tolerance;
* ASM-06 every inspection point has a method and a limit;
* ASM-07 every op has a work centre;
* ASM-08 every part is supported when it goes in: it touches something already installed or
  an active fixture, held against gravity in the op's orientation, and the work rests on a
  fixture or build surface after every op (mfgr.assembly.support);
* ASM-09 no two installed solids, or a solid and an active fixture, overlap deeper than the
  interference tolerance (mfgr.assembly.collide);
* ASM-10 every part can move in along its insertion path without passing through a solid;
* ASM-11 every part added names how the builder locates it (slot, notch, pin, mark, jig stop...);
* ASM-12 each op's method statement covers how the parts are held, and a bond op's adhesive and cure;
* ASM-13 every part is physically buildable: strict current-state swept paths (including target mates
  outside seating engagement), non-trapped staging, and unobstructed axial threading for enclosing
  rings/collars/enclosures (mfgr.assembly.feasibility).

ASM-08..13 are blocking for release by default, whether the plan was written by a person, by the
built-in proposer or by an AI agent.
"""

from __future__ import annotations

import math
import re
from typing import Literal

from mfgr.model import ASSEMBLY_GATES, AssemblyGatePolicy, ShopConfig

from .model import AssemblyDraft, CheckResult, GateWaiver

#: release gates enforced by default; a shop config may set any of these to "warn" per process pack
RIGOR_GATES: tuple[str, ...] = ASSEMBLY_GATES
#: BOM accounting gates that cannot be waived under any circumstances
NON_WAIVABLE_GATES: tuple[str, ...] = ("ASM-01", "ASM-02", "ASM-03")
#: gates a named approver may waive with a reason (BOM accounting checks ASM-01..03 cannot be waived)
WAIVABLE_GATES: tuple[str, ...] = tuple(g for g in RIGOR_GATES if g not in NON_WAIVABLE_GATES)
#: question codes directly produced by a rigor gate (suppressed when that gate is waived or warn)
GATE_QUESTION_CODES: dict[str, str] = {
    "unsupported": "ASM-08",
    "unrested": "ASM-08",
    "path_blocked": "ASM-10",
    "feasibility_blocked": "ASM-13",
}


def _consumed(d: AssemblyDraft) -> dict[str, list[tuple[int, float]]]:
    out: dict[str, list[tuple[int, float]]] = {}
    for op in d.ordered_ops():
        for c in op.consumes:
            out.setdefault(c.line, []).append((op.seq, c.qty))
    return out


def check_consumed_once(d: AssemblyDraft) -> CheckResult:
    bom = d.mbom
    got = _consumed(d)
    valid = {ln.id for ln in bom.consumable_lines()}
    f, refs = [], []
    for ln in bom.consumable_lines():
        it = bom.items[ln.child]
        if it.kind == "fixture":
            continue
        ops = got.get(ln.id, [])
        if not ops:
            f.append(f"{ln.id} {ln.child} (find {ln.find} on {ln.parent}) is not consumed by any op")
            refs.append(f"line:{ln.id}")
        elif len({s for s, _ in ops}) > 1 and it.kind != "consumable":
            f.append(f"{ln.id} {ln.child} is consumed by ops {', '.join(str(s) for s, _ in ops)}")
            refs.append(f"line:{ln.id}")
    for lid, ops in got.items():
        if lid not in valid:
            ln = bom.line(lid)
            why = "is not in the MBOM" if ln is None else (
                f"is inside phantom/sub-assembly {ln.parent}" if ln.parent != bom.root else "is not consumable")
            f.append(f"op {ops[0][0]} consumes {lid}, which {why}")
            refs.append(f"op:{ops[0][0]}")
    return CheckResult(id="ASM-01", name="Every MBOM child is consumed by exactly one op", ok=not f,
                       severity="critical", findings=f, refs=refs)


def check_quantities(d: AssemblyDraft) -> CheckResult:
    got = _consumed(d)
    f, refs = [], []
    for ln in d.mbom.consumable_lines():
        ops = got.get(ln.id)
        if not ops:
            continue
        tot = sum(q for _, q in ops)
        if abs(tot - ln.qty) > 1e-6 * max(1.0, ln.qty):
            f.append(f"{ln.id} {ln.child}: the MBOM lists {ln.qty:g} {ln.unit}, the ops consume {tot:g}")
            refs.append(f"line:{ln.id}")
    return CheckResult(id="ASM-02", name="Quantities balance", ok=not f, severity="critical", findings=f, refs=refs)


def check_subassembly_order(d: AssemblyDraft) -> CheckResult:
    from .support import op_owners

    bom = d.mbom
    built = set(bom.built_assemblies())
    owners = op_owners(d)
    last_op: dict[str, int] = {}
    for op in d.ordered_ops():
        own = owners.get(op.seq)
        if own:
            last_op[own] = max(last_op.get(own, 0), op.seq)
        for c in op.consumes:
            ln = bom.line(c.line)
            if ln is not None:
                o = bom.owner(ln)
                last_op[o] = max(last_op.get(o, 0), op.seq)
        for lid in op.works_on:
            ln = bom.line(lid)
            if ln is not None:
                o = bom.owner(ln)
                last_op[o] = max(last_op.get(o, 0), op.seq)
    f, refs = [], []
    for op in d.ordered_ops():
        for c in op.consumes:
            ln = bom.line(c.line)
            if ln is None or ln.child not in built:
                continue
            done = last_op.get(ln.child)
            if done is None:
                f.append(f"op {op.seq} consumes sub-assembly {ln.child}, which no op builds")
                refs.append(f"op:{op.seq}")
            elif done >= op.seq:
                f.append(f"op {op.seq} consumes sub-assembly {ln.child} before op {done} finishes it")
                refs.append(f"op:{op.seq}")
    return CheckResult(id="ASM-03", name="No op consumes a part before its sub-assembly exists", ok=not f,
                       severity="critical", findings=f, refs=refs)


def check_fixtures(d: AssemblyDraft) -> CheckResult:
    from .support import op_cure_min

    f, refs = [], []
    for op in d.ordered_ops():
        all_fx = list(op.fixtures) + list(op.fixtures_after_insert)
        for fx in all_fx:
            it = d.mbom.items.get(fx)
            if it is None or it.kind != "fixture":
                f.append(f"op {op.seq} uses fixture {fx}, which is not a fixture item")
                refs.append(f"op:{op.seq}")
        cm = op_cure_min(op)
        needs_fx = (op.kind == "bond") or (cm >= 15.0 and op.kind != "cure")
        if needs_fx and not all_fx and not op.freehand:
            f.append(f"op {op.seq} ({op.title}) bonds/cures with no fixture and is not confirmed free-hand")
            refs.append(f"op:{op.seq}")
    return CheckResult(id="ASM-04", name="Fixtures exist for the ops that need them", ok=not f, severity="major",
                       findings=f, refs=refs)


def check_mass_cg(d: AssemblyDraft) -> CheckResult:
    m = (d.rollup or {}).get("mass") or {}
    kg, cg = m.get("kg"), m.get("cg_mm")
    f, ok, sev = [], True, "major"
    if d.declared_mass_kg is None:
        sev = "info"
        f.append(f"no declared mass: roll-up {kg:.3f} kg" if kg else "no declared mass and no part masses")
    elif not math.isfinite(d.declared_mass_kg) or d.declared_mass_kg <= 0.0:
        ok = False
        f.append(f"declared mass {d.declared_mass_kg!r} kg must be > 0")
    elif not kg:
        ok = False
        f.append("no part masses to roll up")
    else:
        dev = 100.0 * (kg - d.declared_mass_kg) / d.declared_mass_kg
        if abs(dev) > d.mass_tol_pct:
            ok = False
            f.append(f"roll-up {kg:.3f} kg vs declared {d.declared_mass_kg:.3f} kg ({dev:+.1f} %, limit "
                     f"±{d.mass_tol_pct:g} %)")
        else:
            f.append(f"roll-up {kg:.3f} kg vs declared {d.declared_mass_kg:.3f} kg ({dev:+.1f} %)")
    if d.declared_cg_mm is not None and cg is not None:
        if (
            not isinstance(cg, (list, tuple))
            or len(cg) != 3
            or not isinstance(d.declared_cg_mm, (list, tuple))
            or len(d.declared_cg_mm) != 3
            or not all(math.isfinite(float(x)) for x in (*cg, *d.declared_cg_mm))
        ):
            ok = False
            f.append("CG vector malformed (must have 3 finite coordinates in mm)")
        else:
            off = [float(cg[i]) - float(d.declared_cg_mm[i]) for i in range(3)]
            dist = sum(x * x for x in off) ** 0.5
            if dist > d.cg_tol_mm:
                ok = False
                f.append(f"CG off the declared point by {dist:.1f} mm (limit {d.cg_tol_mm:g} mm)")
            else:
                f.append(f"CG within {dist:.1f} mm of the declared point")
    missing = m.get("missing") or []
    if missing:
        f.append(f"{len(missing)} item(s) carry no mass: {', '.join(missing[:6])}" + (" ..." if len(missing) > 6 else ""))
    for note in m.get("cg_notes") or []:
        f.append(note)
    return CheckResult(id="ASM-05", name="Mass and CG roll-up against the declared value", ok=ok, severity=sev,
                       findings=f)


def check_inspection(d: AssemblyDraft) -> CheckResult:
    from .support import op_cure_min

    f, refs = [], []
    for op in d.ordered_ops():
        for ip in op.inspection:
            if not ip.method or not ip.has_limit():
                f.append(f"op {op.seq} {ip.id} '{ip.characteristic}': "
                         + ", ".join(x for x, bad in (("no method", not ip.method), ("no limit", not ip.has_limit()))
                                     if bad))
                refs.append(f"ip:{ip.id}")
        cm = op_cure_min(op)
        if cm >= 15.0 and op.held:
            f.append(f"op {op.seq} ({op.title}): manual hold (op.held) is forbidden on a {cm:g} min cure op "
                     "(>= 15 min); hold parts with a fixture or clamp instead")
            refs.append(f"op:{op.seq}")
    return CheckResult(id="ASM-06", name="Every inspection point has a method and a limit", ok=not f,
                       severity="major", findings=f, refs=refs)


def check_work_centres(d: AssemblyDraft, shop: ShopConfig | None) -> CheckResult:
    ids = {w.id for w in (shop.work_centers if shop else [])}
    f, refs = [], []
    for op in d.ordered_ops():
        if not op.work_center_id:
            f.append(f"op {op.seq} ({op.kind}) has no work centre")
            refs.append(f"op:{op.seq}")
        elif shop is not None and op.work_center_id not in ids:
            f.append(f"op {op.seq}: work centre {op.work_center_id} is not in the shop")
            refs.append(f"op:{op.seq}")
    return CheckResult(id="ASM-07", name="Every op has a work centre", ok=not f, severity="major", findings=f,
                       refs=refs)


def is_v3(d: AssemblyDraft) -> bool:
    """The sequence states paths, locating and method statements (schema 3, or any of them given)."""
    return bool((d.sequence_schema or "").endswith("/3")
                or any(o.paths or o.locate or o.method for o in d.operations))


def _added(d: AssemblyDraft, op) -> list[str]:
    """Lines an op adds that a builder places: parts and sub-assemblies, not consumables."""
    out = []
    for c in op.consumes:
        ln = d.mbom.line(c.line)
        it = d.mbom.items.get(ln.child) if ln else None
        if it is not None and it.kind in ("part", "buy", "assembly"):
            out.append(c.line)
    return out


def _what(d: AssemblyDraft, lid: str) -> str:
    ln = d.mbom.line(lid)
    it = d.mbom.items.get(ln.child) if ln else None
    return (it.description or it.part_number) if it else lid


_TRIVIAL_FASTENER_WORDS = frozenset({
    "screw", "screws", "bolt", "bolts", "nut", "nuts", "washer", "washers",
    "rivet", "rivets", "pin", "pins", "clip", "clips", "tie", "ties", "insert", "inserts",
})


def _is_trivial_fastener(it) -> bool:
    if it is None or it.kind != "buy":
        return False
    tags = {t.lower() for t in it.tags}
    if tags & {"fastener", "hardware"} or it.torque_nm is not None:
        return True
    tokens = set(re.split(r"[^a-z0-9]+", f"{it.description} {it.part_number}".lower()))
    return bool(tokens & _TRIVIAL_FASTENER_WORDS)


def _bom_only(d: AssemblyDraft) -> bool:
    """No item carries a mesh: the geometric gates (ASM-09/10/13) have nothing to check."""
    return not any(getattr(it, "mesh", None) for it in d.mbom.items.values())


def _not_run(gate_id: str, name: str, d: AssemblyDraft, what: str, run: str) -> CheckResult:
    """A geometric gate whose run is missing. A BOM-only assembly (no meshes at all) releases
    with a warning; an assembly that has meshes but was never run still blocks."""
    if _bom_only(d):
        return CheckResult(id=gate_id, name=name, ok=False, severity="minor",
                           findings=[f"BOM-only assembly (no meshes): {what} not checked"])
    return CheckResult(id=gate_id, name=name, ok=False, severity="major",
                       findings=[f"no {run} run: {what} not checked"])


def check_interference(d: AssemblyDraft) -> CheckResult:
    from .collide import interference_text

    name = "No two solids overlap (interference)"
    c = d.collisions
    if c is None:
        return _not_run("ASM-09", name, d, "interference", "collision")
    bad = [x for x in c.clashes if x.kind == "interference" and not x.allowed]
    ok_ = [x for x in c.clashes if x.kind == "interference" and x.allowed]
    f = [interference_text(d, x) for x in bad]
    allowed_info = [interference_text(d, x) for x in ok_]
    if c.unchecked:
        allowed_info.append(f"{len(c.unchecked)} part instance(s) have no mesh and were not checked")
    return CheckResult(id="ASM-09", name=name, ok=not bad, severity="critical" if bad else "info", findings=f,
                       refs=[f"op:{x.op}:{x.a}" for x in bad], allowed=allowed_info)


def check_paths(d: AssemblyDraft) -> CheckResult:
    from .collide import path_question

    name = "Every part can move in along its path"
    c = d.collisions
    if c is None:
        return _not_run("ASM-10", name, d, "insertion paths", "collision")
    hits = [x for x in c.clashes if x.kind == "path" and not x.allowed]
    ok_ = [x for x in c.clashes if x.kind == "path" and x.allowed]
    f = [path_question(d, x) for x in hits]
    allowed_info = [path_question(d, x) for x in ok_]
    refs = [f"op:{x.op}:{x.a}" for x in hits]
    hit_keys = {(x.op, x.a) for x in hits} | {(x.op, x.a) for x in ok_}
    v3 = is_v3(d)
    no_path: list[str] = []
    no_path_refs: list[str] = []
    for o in d.ordered_ops():
        for lid in _added(d, o):
            if lid in o.paths or o.move_with.get(lid) in o.paths:
                continue
            if (o.seq, lid) in hit_keys:
                continue
            ln = d.mbom.line(lid)
            it = d.mbom.items.get(ln.child) if ln else None
            if not v3 and (_is_trivial_fastener(it) or (it is not None and it.kind != "assembly" and not it.mesh)):
                continue
            no_path.append(f"Op {o.seq}: {_what(d, lid)} has no insertion path (lowered straight down)")
            no_path_refs.append(f"op:{o.seq}:{lid}")
    all_f = f + no_path
    all_refs = refs + no_path_refs
    failing = bool(hits or no_path)
    return CheckResult(id="ASM-10", name=name, ok=not failing, severity="major" if failing else "info",
                       findings=all_f, refs=all_refs, allowed=allowed_info)


def check_feasibility(d: AssemblyDraft) -> CheckResult:
    name = "Every part is physically buildable (swept paths and topological threading)"
    rep = d.feasibility
    if rep is None:
        return _not_run("ASM-13", name, d, "assembly feasibility", "feasibility")
    f = [x.detail for x in rep.findings]
    refs = [f"op:{x.op}:{x.a}" for x in rep.findings]
    return CheckResult(id="ASM-13", name=name, ok=not f, severity="major" if f else "info",
                       findings=f, refs=refs)


def check_locating(d: AssemblyDraft) -> CheckResult:
    from .model import LOCATE_METHODS

    name = "Every part says how the builder locates it"
    f, refs = [], []
    for o in d.ordered_ops():
        for lid in _added(d, o):
            loc = o.locate.get(lid)
            if loc is None or loc.method not in LOCATE_METHODS:
                f.append(f"Op {o.seq} adds {_what(d, lid)} with no locating method: say how the builder knows where "
                         f"it goes ({', '.join(LOCATE_METHODS)})")
                refs.append(f"op:{o.seq}:{lid}")
                continue
            for ref in loc.by:
                if ref.startswith("fx:"):
                    fx_pn = ref[3:]
                    it = d.mbom.items.get(fx_pn)
                    if it is None or it.kind != "fixture":
                        f.append(f"Op {o.seq} locates {_what(d, lid)} by unknown fixture '{fx_pn}'")
                        refs.append(f"op:{o.seq}:{lid}")
                elif d.mbom.line(ref) is None and ref not in d.mbom.items:
                    f.append(f"Op {o.seq} locates {_what(d, lid)} by unknown reference '{ref}'")
                    refs.append(f"op:{o.seq}:{lid}")
    return CheckResult(id="ASM-11", name=name, ok=not f, severity="major", findings=f, refs=refs)


SELF_HOLD_LOCATE_METHODS = frozenset({"pin", "hole"})


def is_positive_hold_locate(loc) -> bool:
    """True when a Locate feature physically captures/holds a part without external clamping."""
    return loc is not None and getattr(loc, "method", None) in SELF_HOLD_LOCATE_METHODS


def is_op_self_held(op, added: list[str] | set[str], cure_min: float) -> bool:
    """Shared self-held predicate across ASM-12 (checks.py) and DFA hold checks (dfa.py)."""
    held_allowed = cure_min < 15.0
    held_set = set(op.held)
    mounts_set = set(op.mounts)
    return all(
        is_positive_hold_locate(op.locate.get(x))
        or (held_allowed and x in held_set)
        or x in mounts_set
        for x in added
    )


def check_method(d: AssemblyDraft) -> CheckResult:
    from .support import op_cure_min

    name = "Each op's method statement covers holding, bond and cure"
    f, refs = [], []
    ordered = d.ordered_ops()
    for idx_o, o in enumerate(ordered):
        m = o.method
        added = _added(d, o)
        cm = op_cure_min(o)
        if cm >= 15.0 and o.held:
            f.append(f"Op {o.seq} ({o.title}): op.held is forbidden on a {cm:g} min cure op (>= 15 min); "
                     "hold parts with a fixture or clamp instead of hand-holding")
            refs.append(f"op:{o.seq}")
        if added:
            self_held = is_op_self_held(o, added, cm)
            if not (m and m.hold) and not self_held:
                f.append(f"Op {o.seq} ({o.title}): say how the parts are held until fixed (clamps, pins, tape, a "
                         "person holds them)")
                refs.append(f"op:{o.seq}")
        is_bond_or_cure = (o.kind == "bond") or (cm > 0 and o.kind != "cure")
        if is_bond_or_cure:
            if not (m and m.bond.get("adhesive")):
                f.append(f"Op {o.seq} ({o.title}): name the adhesive, the bead and the open time")
                refs.append(f"op:{o.seq}")
            nxt = ordered[idx_o + 1] if idx_o + 1 < len(ordered) else None
            cured = ((m and m.cure) or cm > 0 or (nxt is not None and nxt.kind == "cure"))
            if not cured:
                f.append(f"Op {o.seq} ({o.title}): give the cure (time and temperature)")
                refs.append(f"op:{o.seq}")
    return CheckResult(id="ASM-12", name=name, ok=not f, severity="major", findings=f, refs=refs)


def effective_process_pack(d: AssemblyDraft) -> str:
    """The process pack key used to look up shop gate overrides (``default`` when unset)."""
    return (d.process_pack or "").strip().lower() or "default"


def gate_policy(d: AssemblyDraft, shop: ShopConfig | None) -> AssemblyGatePolicy | None:
    """Matching ShopConfig.assembly_gates entry for this assembly's process pack (or default)."""
    if shop is None or not shop.assembly_gates:
        return None
    pack = effective_process_pack(d)
    by = {p.process_pack.strip().lower(): p for p in shop.assembly_gates}
    return by.get(pack) or by.get("default")


def gate_mode(gate_id: str, d: AssemblyDraft, shop: ShopConfig | None) -> Literal["block", "warn"]:
    """Effective mode for a gate: ``block`` by default; a shop config may set ASM-08..13 to
    ``warn`` per process pack (exact pack beats ``default``)."""
    if gate_id not in RIGOR_GATES or shop is None or not shop.assembly_gates:
        return "block"
    pack = effective_process_pack(d)
    by = {p.process_pack.strip().lower(): p for p in shop.assembly_gates}
    for key in (pack, "default") if pack != "default" else ("default",):
        pol = by.get(key)
        if pol is not None and gate_id in pol.gates:
            return pol.gates[gate_id]
    return "block"


_PLACEHOLDER_WAIVER_REASONS = frozenset({"", "ok", "yes", "n/a", "na", "none", "waived", "skip", "-"})


def _waiver_problem(w: GateWaiver) -> str | None:
    """Return why a GateWaiver cannot waive a gate (None when valid, named, and reasoned)."""
    from mfgr.model import approver_problem

    gate_id = (w.gate or "").strip().upper()
    if gate_id not in WAIVABLE_GATES:
        return f"gate {gate_id or w.gate!r} cannot be waived"
    who = (w.by or "").strip()
    bad = approver_problem(who)
    if bad:
        return bad
    if (w.role or "").strip():
        role_bad = approver_problem(w.role)
        if role_bad:
            return role_bad
    reason_low = (w.reason or "").strip().lower()
    if reason_low in _PLACEHOLDER_WAIVER_REASONS:
        return "waiver has no substantive reason"
    return None


def _waiver_op(w: GateWaiver) -> int | None:
    return w.op_seq if w.op_seq is not None else w.op


def waiver_matches_ref(w: GateWaiver, ref: str) -> bool:
    """True when waiver ``w`` covers check/question reference ``ref``."""
    eff_op = _waiver_op(w)
    part_ref = (w.part_ref or "").strip()
    if part_ref:
        if eff_op is not None:
            exact = f"op:{eff_op}:{part_ref}"
            return ref == exact or ref.startswith(exact + ":")
        return ref == part_ref or ref.endswith(f":{part_ref}")
    if w.ref is not None:
        return ref == w.ref or ref.startswith(w.ref + ":")
    if eff_op is not None:
        return ref == f"op:{eff_op}" or ref.startswith(f"op:{eff_op}:")
    return True


def waiver_covers_question(d: AssemblyDraft, code: str, ref: str, shop: ShopConfig | None) -> bool:
    """True when a gate-generated question is suppressed by a shop ``warn`` policy or a named waiver."""
    gate = GATE_QUESTION_CODES.get(code)
    if gate is None:
        return False
    if gate_mode(gate, d, shop) == "warn":
        return True
    if gate not in WAIVABLE_GATES:
        return False
    return any(w.gate == gate and _waiver_problem(w) is None and waiver_matches_ref(w, ref) for w in d.waivers)


def waivers_for_op(d: AssemblyDraft, seq: int) -> list[GateWaiver]:
    """Waivers that apply to op ``seq`` (explicit op/ref waivers, plus any whole-gate waiver whose
    gate has a finding at this op)."""
    out: list[GateWaiver] = []
    prefix = f"op:{seq}"
    failed_gates = {c.id for c in d.checks if not c.ok and any(
        r == prefix or r.startswith(prefix + ":") for r in c.refs)}
    for w in d.waivers:
        if _waiver_problem(w) is not None:
            continue
        eff_op = _waiver_op(w)
        if eff_op == seq or (w.ref is not None and (w.ref == prefix or w.ref.startswith(prefix + ":"))):
            out.append(w)
        elif eff_op is None and w.ref is None and not (w.part_ref or "").strip() and w.gate in failed_gates:
            out.append(w)
        elif eff_op is None and (w.part_ref or "").strip() and any(
            c.id == w.gate and not c.ok and any(
                (r == prefix or r.startswith(prefix + ":")) and waiver_matches_ref(w, r) for r in c.refs
            ) for c in d.checks
        ):
            out.append(w)
    return out


def _apply_policy_and_waivers(results: list[CheckResult], d: AssemblyDraft,
                              shop: ShopConfig | None) -> list[CheckResult]:
    for c in results:
        mode = gate_mode(c.id, d, shop)
        c.mode = mode
        if mode == "warn" and c.id in RIGOR_GATES and not c.ok:
            c.severity = "minor"
        raw_matching = [w for w in d.waivers if w.gate == c.id]
        if c.id not in WAIVABLE_GATES:
            if not c.ok and raw_matching:
                c.findings.append(f"waiver refused: {c.id} cannot be waived")
            continue
        valid_matching: list[GateWaiver] = []
        for w in raw_matching:
            err = _waiver_problem(w)
            if err is not None:
                if not c.ok:
                    c.findings.append(f"waiver {w.id} refused: {err}")
            else:
                valid_matching.append(w)
        c.waivers = [w.id for w in valid_matching]
        if not c.ok and valid_matching:
            if c.refs:
                c.waived = all(any(waiver_matches_ref(w, r) for w in valid_matching) for r in c.refs)
            else:
                c.waived = any(w.ref is None and _waiver_op(w) is None and not (w.part_ref or "").strip()
                               for w in valid_matching)
    return results


def run_checks(d: AssemblyDraft, shop: ShopConfig | None) -> list[CheckResult]:
    from .support import check_support

    results = [check_consumed_once(d), check_quantities(d), check_subassembly_order(d), check_fixtures(d),
               check_mass_cg(d), check_inspection(d), check_work_centres(d, shop), check_support(d),
               check_interference(d), check_paths(d), check_locating(d), check_method(d),
               check_feasibility(d)]
    return _apply_policy_and_waivers(results, d, shop)


def blocking(d: AssemblyDraft) -> list[CheckResult]:
    return [c for c in d.checks if not c.ok and c.mode != "warn" and not c.waived
            and c.severity in ("critical", "major")]


def release_summary(d: AssemblyDraft, shop: ShopConfig | None = None, *, recompute: bool = False) -> dict:
    """Release gate summary: gates passed, gates warned, active waivers and who waived them."""
    if recompute or not d.checks:
        checks = run_checks(d, shop)
    else:
        checks = _apply_policy_and_waivers([c.model_copy(deep=True) for c in d.checks], d, shop)
    waiver_by_id = {w.id: w for w in d.waivers}
    gates = []
    for c in checks:
        wlist = [waiver_by_id[wid] for wid in c.waivers if wid in waiver_by_id]
        if c.ok:
            status = "passed"
        elif c.waived:
            status = "waived"
        elif c.mode == "warn" or c.severity in ("minor", "info"):
            status = "warn"
        else:
            status = "blocked"
        gates.append({
            "id": c.id,
            "name": c.name,
            "status": status,
            "mode": c.mode,
            "severity": c.severity,
            "findings_count": len(c.findings),
            "allowed_count": len(c.allowed),
            "allowed": list(c.allowed),
            "waivers": [{"id": w.id, "op": w.op, "op_seq": _waiver_op(w), "part_ref": w.part_ref, "ref": w.ref,
                         "reason": w.reason, "by": w.by, "role": w.role, "at": w.at}
                        for w in wlist],
            "waived_by": list(dict.fromkeys(w.by for w in wlist)),
        })
    return {
        "process_pack": effective_process_pack(d),
        "ready": not any(g["status"] == "blocked" for g in gates),
        "gates": gates,
        "gates_passed": [g["id"] for g in gates if g["status"] == "passed"],
        "gates_waived": [g["id"] for g in gates if g["status"] == "waived"],
        "gates_warned": [g["id"] for g in gates if g["status"] == "warn"],
        "gates_blocked": [g["id"] for g in gates if g["status"] == "blocked"],
        "waivers": [w.model_dump(mode="json") for w in d.waivers],
    }
