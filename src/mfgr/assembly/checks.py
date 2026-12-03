"""Assembly checks. Each returns one CheckResult; release refuses while a critical or major
check fails.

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
* ASM-12 each op's method statement covers how the parts are held, and a bond op's adhesive and cure.

ASM-10 (for parts with no given path), ASM-11 and ASM-12 are required of a v3 sequence (one that
gives paths, locating and method statements); for older sequences they are notes (info).
"""

from __future__ import annotations

from mfgr.model import ShopConfig

from .model import AssemblyDraft, CheckResult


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
    bom = d.mbom
    built = set(bom.built_assemblies())
    last_op: dict[str, int] = {}
    for op in d.ordered_ops():
        for c in op.consumes:
            ln = bom.line(c.line)
            if ln is not None:
                own = bom.owner(ln)
                last_op[own] = max(last_op.get(own, 0), op.seq)
        for lid in op.works_on:
            ln = bom.line(lid)
            if ln is not None:
                own = bom.owner(ln)
                last_op[own] = max(last_op.get(own, 0), op.seq)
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
    f, refs = [], []
    for op in d.ordered_ops():
        for fx in op.fixtures:
            it = d.mbom.items.get(fx)
            if it is None or it.kind != "fixture":
                f.append(f"op {op.seq} uses fixture {fx}, which is not a fixture item")
                refs.append(f"op:{op.seq}")
        if op.kind == "bond" and not op.fixtures and not op.freehand:
            f.append(f"op {op.seq} ({op.title}) bonds with no fixture and is not confirmed free-hand")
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
    if d.declared_cg_mm is not None and cg:
        off = [cg[i] - d.declared_cg_mm[i] for i in range(3)]
        dist = sum(x * x for x in off) ** 0.5
        if dist > d.cg_tol_mm:
            ok = False
            f.append(f"CG off the declared point by {dist:.1f} mm (limit {d.cg_tol_mm:g} mm)")
        else:
            f.append(f"CG within {dist:.1f} mm of the declared point")
    missing = m.get("missing") or []
    if missing:
        f.append(f"{len(missing)} item(s) carry no mass: {', '.join(missing[:6])}" + (" ..." if len(missing) > 6 else ""))
    return CheckResult(id="ASM-05", name="Mass and CG roll-up against the declared value", ok=ok, severity=sev,
                       findings=f)


def check_inspection(d: AssemblyDraft) -> CheckResult:
    f, refs = [], []
    for op in d.ordered_ops():
        for ip in op.inspection:
            if not ip.method or not ip.has_limit():
                f.append(f"op {op.seq} {ip.id} '{ip.characteristic}': "
                         + ", ".join(x for x, bad in (("no method", not ip.method), ("no limit", not ip.has_limit()))
                                     if bad))
                refs.append(f"ip:{ip.id}")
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


def check_interference(d: AssemblyDraft) -> CheckResult:
    from .collide import interference_text

    name = "No two solids overlap (interference)"
    c = d.collisions
    if c is None:
        return CheckResult(id="ASM-09", name=name, ok=True, severity="info",
                           findings=["no meshes: interference not checked"])
    bad = [x for x in c.clashes if x.kind == "interference" and not x.allowed]
    ok_ = [x for x in c.clashes if x.kind == "interference" and x.allowed]
    f = [interference_text(d, x) for x in bad] + [interference_text(d, x) for x in ok_]
    if c.unchecked:
        f.append(f"{len(c.unchecked)} part instance(s) have no mesh and were not checked")
    return CheckResult(id="ASM-09", name=name, ok=not bad, severity="critical" if bad else "info", findings=f,
                       refs=[f"op:{x.op}:{x.a}" for x in bad])


def check_paths(d: AssemblyDraft) -> CheckResult:
    from .collide import path_question

    name = "Every part can move in along its path"
    c = d.collisions
    if c is None:
        return CheckResult(id="ASM-10", name=name, ok=True, severity="info",
                           findings=["no meshes: insertion paths not checked"])
    v3 = is_v3(d)
    hits = [x for x in c.clashes if x.kind == "path"]
    hard = [x for x in hits if not x.default_path or v3]
    f = [path_question(d, x) for x in hits]
    if v3:
        no_path = [f"Op {o.seq}: {_what(d, lid)} has no approach path (lowered straight down)"
                   for o in d.ordered_ops() for lid in _added(d, o) if lid not in o.paths
                   and o.move_with.get(lid) not in o.paths]
        f += no_path
    return CheckResult(id="ASM-10", name=name, ok=not hard, severity="major" if hard else "info", findings=f,
                       refs=[f"op:{x.op}:{x.a}" for x in hard])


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
    if not is_v3(d):
        return CheckResult(id="ASM-11", name=name, ok=True, severity="info",
                           findings=([f"{len(f)} part(s) have no locating method (not required of this sequence)"]
                                     if f else []))
    return CheckResult(id="ASM-11", name=name, ok=not f, severity="major", findings=f, refs=refs)


def check_method(d: AssemblyDraft) -> CheckResult:
    name = "Each op's method statement covers holding, bond and cure"
    f, refs = [], []
    for o in d.ordered_ops():
        m = o.method
        added = _added(d, o)
        if added:
            self_held = all((o.locate.get(x) and o.locate[x].method in ("pin", "hole")) or x in o.held
                            or x in o.mounts for x in added)
            if not (m and m.hold) and not self_held:
                f.append(f"Op {o.seq} ({o.title}): say how the parts are held until fixed (clamps, pins, tape, a "
                         "person holds them)")
                refs.append(f"op:{o.seq}")
        if o.kind == "bond":
            if not (m and m.bond.get("adhesive")):
                f.append(f"Op {o.seq} ({o.title}): name the adhesive, the bead and the open time")
                refs.append(f"op:{o.seq}")
            nxt = next((x for x in d.ordered_ops() if x.seq > o.seq), None)
            cured = ((m and m.cure) or any(c.startswith("Cure ") for c in o.callouts)
                     or (nxt is not None and nxt.kind == "cure"))
            if not cured:
                f.append(f"Op {o.seq} ({o.title}): give the cure (time and temperature)")
                refs.append(f"op:{o.seq}")
    v3 = is_v3(d)
    return CheckResult(id="ASM-12", name=name, ok=not (f and v3), severity="minor" if v3 else "info",
                       findings=f if v3 else ([f"{len(f)} method statement gap(s) (not required of this sequence)"]
                                              if f else []), refs=refs if v3 else [])


def run_checks(d: AssemblyDraft, shop: ShopConfig | None) -> list[CheckResult]:
    from .support import check_support

    return [check_consumed_once(d), check_quantities(d), check_subassembly_order(d), check_fixtures(d),
            check_mass_cg(d), check_inspection(d), check_work_centres(d, shop), check_support(d),
            check_interference(d), check_paths(d), check_locating(d), check_method(d)]


def blocking(d: AssemblyDraft) -> list[CheckResult]:
    return [c for c in d.checks if not c.ok and c.severity in ("critical", "major")]
