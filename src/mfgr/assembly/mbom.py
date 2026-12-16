"""MBOM edits and the EBOM <-> MBOM diff. The EBOM is the BOM as designed and never changes
after import; the MBOM is edited for the build. Every edit needs a reason and is logged
(``AssemblyDraft.changes``), so the diff can say why each difference exists.
"""

from __future__ import annotations

from .model import AsmItem, AssemblyDraft, Bom, BomLine, Consume, MbomChange


class MbomError(ValueError):
    pass


def _need(reason: str) -> None:
    if not (reason or "").strip():
        raise MbomError("every MBOM change needs a reason")


def _log(d: AssemblyDraft, by: str, at: str, action: str, target: str, before, after, reason: str) -> MbomChange:
    if not (reason or "").strip():
        raise MbomError("every MBOM change needs a reason")
    ch = MbomChange(seq=len(d.changes) + 1, at=at, by=by, action=action, target=target, before=before, after=after,
                    reason=reason.strip())
    d.changes.append(ch)
    return ch


def _line(bom: Bom, lid: str) -> BomLine:
    ln = bom.line(lid)
    if ln is None:
        raise MbomError(f"no MBOM line {lid}")
    return ln


def _drop_consumption(d: AssemblyDraft, lid: str) -> list[int]:
    hit = []
    for op in d.operations:
        had_consume = any(c.line == lid for c in op.consumes)
        had_approach = lid in op.approach
        had_works_on = lid in op.works_on
        op.consumes = [c for c in op.consumes if c.line != lid]
        op.approach.pop(lid, None)
        op.works_on = [x for x in op.works_on if x != lid]
        if had_consume or had_approach or had_works_on:
            hit.append(op.seq)
    return hit


def regroup(d: AssemblyDraft, line_ids: list[str], part_number: str, description: str, by: str, at: str,
            reason: str) -> MbomChange:
    """Move lines that share a parent under a new build sub-assembly."""
    _need(reason)
    if not line_ids:
        raise MbomError("regroup needs at least one line")
    if not (part_number or "").strip():
        raise MbomError("regroup needs a part number")
    bom = d.mbom
    lines = [_line(bom, x) for x in line_ids]
    raw_parents = {ln.parent for ln in lines}
    if None in raw_parents or any(not str(p).strip() for p in raw_parents):
        raise MbomError("regrouped lines must have a valid parent")
    parents = sorted(str(p) for p in raw_parents)
    if len(parents) != 1:
        raise MbomError(f"regrouped lines must share one parent, not {', '.join(parents)}")
    parent = parents[0]
    if parent not in bom.items or not bom.is_assembly(parent):
        raise MbomError(f"parent {parent!r} is not an assembly in the MBOM")
    if part_number in bom.items:
        raise MbomError(f"{part_number} already exists")
    bom.items[part_number] = AsmItem(part_number=part_number, description=description, kind="assembly",
                                     family="assembly", origin="mbom",
                                     revision=bom.items[parent].revision)
    new = BomLine(id=bom.next_line_id(), parent=parent, child=part_number, find=bom.next_find(parent), qty=1,
                  origin="mbom")
    bom.lines.append(new)
    unique_lines = list(dict.fromkeys(lines)) if len(lines) != len(set(id(x) for x in lines)) else lines
    for i, ln in enumerate(sorted(unique_lines, key=lambda x: x.find), start=1):
        ln.parent = part_number
        ln.find = i
    return _log(d, by, at, "regroup", part_number, {"parent": parent, "lines": line_ids},
                {"sub_assembly": part_number, "line": new.id}, reason)


def set_phantom(d: AssemblyDraft, line_id: str, on: bool, by: str, at: str, reason: str) -> MbomChange:
    _need(reason)
    bom = d.mbom
    ln = _line(bom, line_id)
    if not bom.is_assembly(ln.child):
        raise MbomError(f"{line_id} ({ln.child}) is not a sub-assembly; only a sub-assembly can be phantom")
    before = ln.phantom
    if on:
        ops_removed: list[dict] = []
        for op in d.operations:
            qty = next((c.qty for c in op.consumes if c.line == line_id), None)
            app = list(op.approach[line_id]) if line_id in op.approach else None
            in_works = line_id in op.works_on
            if qty is not None or app is not None or in_works:
                ops_removed.append({
                    "seq": op.seq,
                    "qty": qty,
                    "approach": app,
                    "works_on": in_works,
                })
        ln.phantom = True
        hit = _drop_consumption(d, line_id)  # its children go into the parent instead
        return _log(
            d, by, at, "phantom", line_id,
            {"phantom": before, "ops_removed": ops_removed},
            {"phantom": True, "ops_updated": hit},
            reason,
        )

    ln.phantom = False
    restored_ops: list[int] = []
    saved_entries: list[dict] = []
    for ch in reversed(d.changes):
        if ch.target != line_id:
            continue
        if ch.action == "unphantom":
            break
        if ch.action == "phantom" and isinstance(ch.before, dict):
            saved_entries = list(ch.before.get("ops_removed") or [])
            break
    by_seq = {op.seq: op for op in d.operations}
    for entry in saved_entries:
        op = by_seq.get(entry.get("seq"))
        if op is None:
            continue
        changed = False
        if entry.get("qty") is not None and not any(c.line == line_id for c in op.consumes):
            op.consumes.append(Consume(line=line_id, qty=float(entry["qty"])))
            changed = True
        if entry.get("approach") is not None and line_id not in op.approach:
            op.approach[line_id] = list(entry["approach"])
            changed = True
        if entry.get("works_on") and line_id not in op.works_on:
            op.works_on.append(line_id)
            changed = True
        if changed:
            restored_ops.append(op.seq)
    after_payload: dict = {"phantom": False, "ops_restored": restored_ops}
    if not restored_ops:
        after_payload["note"] = "unphantom did not restore prior op consumption; verify ASM-01 consumption"
    return _log(d, by, at, "unphantom", line_id, {"phantom": before}, after_payload, reason)


def add_line(d: AssemblyDraft, parent: str, item: AsmItem, qty: float, unit: str, by: str, at: str, reason: str,
             notes: str | None = None) -> MbomChange:
    _need(reason)
    bom = d.mbom
    if not bom.is_assembly(parent):
        raise MbomError(f"{parent} is not an assembly in the MBOM")
    if item.kind == "fixture":
        raise MbomError("a fixture is not consumed: add it as an item (add_item) and name it on the ops")
    if qty <= 0:
        raise MbomError("quantity must be above zero")
    from .bom_io import BomError, finish

    candidate = item.model_copy(update={"origin": "mbom"})
    ln = BomLine(id=bom.next_line_id(), parent=parent, child=candidate.part_number, find=bom.next_find(parent),
                 qty=qty, unit=unit, notes=notes, origin="mbom")
    saved_items = dict(bom.items)
    saved_lines = list(bom.lines)
    if candidate.part_number not in bom.items:
        bom.items[candidate.part_number] = candidate
    bom.lines.append(ln)
    try:
        finish(bom)
    except BomError as e:
        # a rejected line leaves no trace: restore the MBOM exactly and log nothing
        bom.items.clear()
        bom.items.update(saved_items)
        bom.lines.clear()
        bom.lines.extend(saved_lines)
        raise MbomError(str(e)) from None
    return _log(d, by, at, "add", ln.id, None, {"parent": parent, "child": item.part_number, "qty": qty, "unit": unit},
                reason)


def add_item(d: AssemblyDraft, item: AsmItem, by: str, at: str, reason: str) -> MbomChange:
    """An item that is not consumed (a fixture), or an item to use later."""
    _need(reason)
    if item.part_number in d.mbom.items:
        raise MbomError(f"{item.part_number} already exists")
    d.mbom.items[item.part_number] = item.model_copy(update={"origin": "mbom"})
    return _log(d, by, at, "item", item.part_number, None, item.model_dump(exclude_defaults=True), reason)


def edit_item(d: AssemblyDraft, pn: str, changes: dict, by: str, at: str, reason: str) -> MbomChange:
    _need(reason)
    allowed = {"description", "cure_min", "torque_nm", "tags", "mass_kg", "partner", "location", "unit_cost",
               "lead_days", "fixture_for", "supplier", "mpn", "notes", "cg_mm"}
    it = d.mbom.items.get(pn)
    if it is None:
        raise MbomError(f"no item {pn}")
    bad = set(changes) - allowed
    if bad:
        raise MbomError(f"item fields {', '.join(sorted(bad))} cannot be edited here")
    before = {k: getattr(it, k) for k in changes}
    candidate = it.model_copy(update=changes)
    AsmItem.model_validate(candidate.model_dump())
    d.mbom.items[pn] = candidate
    return _log(d, by, at, "item", pn, before, changes, reason)


def remove_line(d: AssemblyDraft, line_id: str, by: str, at: str, reason: str) -> MbomChange:
    _need(reason)
    bom = d.mbom
    ln = _line(bom, line_id)
    if any(x.parent == ln.child for x in bom.lines):
        raise MbomError(f"{ln.child} has children; move or remove them first")
    if ln.parent not in bom.items:
        raise MbomError(f"parent {ln.parent!r} does not exist in MBOM")
    from .bom_io import BomError, finish

    saved_items = dict(bom.items)
    saved_lines = list(bom.lines)
    bom.lines.remove(ln)
    try:
        finish(bom)
    except BomError as e:
        bom.items.clear()
        bom.items.update(saved_items)
        bom.lines.clear()
        bom.lines.extend(saved_lines)
        raise MbomError(str(e)) from None
    ops = _drop_consumption(d, line_id)
    return _log(d, by, at, "remove", line_id, ln.model_dump(exclude_none=True), {"ops_updated": ops}, reason)


def set_qty(d: AssemblyDraft, line_id: str, qty: float, by: str, at: str, reason: str) -> MbomChange:
    _need(reason)
    ln = _line(d.mbom, line_id)
    if qty <= 0:
        raise MbomError("quantity must be above zero")
    before = ln.qty
    ln.qty = qty
    # an op that consumed the whole line keeps consuming the whole line
    for op in d.operations:
        cs = [c for c in op.consumes if c.line == line_id]
        if len(cs) == 1 and abs(cs[0].qty - before) < 1e-9:
            cs[0].qty = qty
    return _log(d, by, at, "qty", line_id, {"qty": before}, {"qty": qty}, reason)


def move_line(d: AssemblyDraft, line_id: str, new_parent: str, by: str, at: str, reason: str) -> MbomChange:
    _need(reason)
    bom = d.mbom
    ln = _line(bom, line_id)
    if not bom.is_assembly(new_parent):
        raise MbomError(f"{new_parent} is not an assembly")
    before = ln.parent
    find_before = ln.find
    saved_items = dict(bom.items)
    saved_lines = list(bom.lines)
    ln.parent, ln.find = new_parent, bom.next_find(new_parent)
    from .bom_io import BomError, finish

    try:
        finish(bom)
    except BomError as e:
        ln.parent = before
        ln.find = find_before
        bom.items.clear()
        bom.items.update(saved_items)
        bom.lines.clear()
        bom.lines.extend(saved_lines)
        raise MbomError(str(e)) from None
    return _log(d, by, at, "move", line_id, {"parent": before}, {"parent": new_parent}, reason)


def diff(d: AssemblyDraft) -> list[dict]:
    """EBOM -> MBOM differences, each with the reason of the change that made it."""
    e, m = d.ebom, d.mbom
    why: dict[str, str] = {}
    for ch in d.changes:
        why[ch.target] = ch.reason
        if isinstance(ch.before, dict):
            for lid in ch.before.get("lines", []):
                why.setdefault(lid, ch.reason)
        if isinstance(ch.after, dict) and ch.after.get("child"):
            why.setdefault(str(ch.after["child"]), ch.reason)
    out: list[dict] = []
    el = {ln.id: ln for ln in e.lines}
    ml = {ln.id: ln for ln in m.lines}
    for lid, ln in ml.items():
        if lid not in el:
            out.append({"change": "added", "line": lid, "parent": ln.parent, "child": ln.child, "qty": ln.qty,
                        "unit": ln.unit, "reason": why.get(lid) or why.get(ln.child, "")})
            continue
        old = el[lid]
        diffs = {k: (getattr(old, k), getattr(ln, k)) for k in ("parent", "qty", "unit", "phantom")
                 if getattr(old, k) != getattr(ln, k)}
        if diffs:
            out.append({"change": "changed", "line": lid, "child": ln.child,
                        "fields": {k: {"ebom": a, "mbom": b} for k, (a, b) in diffs.items()},
                        "reason": why.get(lid) or why.get(ln.parent, "")})
    for lid, ln in el.items():
        if lid not in ml:
            out.append({"change": "removed", "line": lid, "parent": ln.parent, "child": ln.child, "qty": ln.qty,
                        "reason": why.get(lid, "")})
    compare_fields = [f for f in AsmItem.model_fields if f != "origin"]
    for pn, it in m.items.items():
        if pn not in e.items:
            out.append({"change": "item", "part_number": pn, "kind": it.kind, "description": it.description,
                        "reason": why.get(pn, "")})
        else:
            old_it = e.items[pn]
            item_diffs = {k: (getattr(old_it, k), getattr(it, k)) for k in compare_fields
                          if getattr(old_it, k) != getattr(it, k)}
            if item_diffs:
                out.append({"change": "item", "part_number": pn, "kind": it.kind,
                            "fields": {k: {"ebom": a, "mbom": b} for k, (a, b) in item_diffs.items()},
                            "reason": why.get(pn, "")})
    for pn, old_it in e.items.items():
        if pn not in m.items:
            out.append({"change": "item_removed", "part_number": pn, "kind": old_it.kind,
                        "description": old_it.description, "reason": why.get(pn, "")})
    return out
