"""MBOM edits and the EBOM <-> MBOM diff. The EBOM is the BOM as designed and never changes
after import; the MBOM is edited for the build. Every edit needs a reason and is logged
(``AssemblyDraft.changes``), so the diff can say why each difference exists.
"""

from __future__ import annotations

from .model import AsmItem, AssemblyDraft, Bom, BomLine, MbomChange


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
        n = len(op.consumes)
        op.consumes = [c for c in op.consumes if c.line != lid]
        op.approach.pop(lid, None)
        op.works_on = [x for x in op.works_on if x != lid]
        if len(op.consumes) != n:
            hit.append(op.seq)
    return hit


def regroup(d: AssemblyDraft, line_ids: list[str], part_number: str, description: str, by: str, at: str,
            reason: str) -> MbomChange:
    """Move lines that share a parent under a new build sub-assembly."""
    _need(reason)
    bom = d.mbom
    lines = [_line(bom, x) for x in line_ids]
    if not lines:
        raise MbomError("regroup needs at least one line")
    parents = {ln.parent for ln in lines}
    if len(parents) != 1:
        raise MbomError(f"regrouped lines must share one parent, not {', '.join(sorted(parents))}")
    if part_number in bom.items:
        raise MbomError(f"{part_number} already exists")
    parent = parents.pop()
    bom.items[part_number] = AsmItem(part_number=part_number, description=description, kind="assembly",
                                     family="assembly", origin="mbom",
                                     revision=bom.items[parent].revision)
    new = BomLine(id=bom.next_line_id(), parent=parent, child=part_number, find=bom.next_find(parent), qty=1,
                  origin="mbom")
    bom.lines.append(new)
    for i, ln in enumerate(sorted(lines, key=lambda x: x.find), start=1):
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
    ln.phantom = on
    if on:
        _drop_consumption(d, line_id)  # its children go into the parent instead
    return _log(d, by, at, "phantom" if on else "unphantom", line_id, {"phantom": before}, {"phantom": on}, reason)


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
    if any(x.parent == ln.child for x in bom.lines) and len(bom.parents_of(ln.child)) == 1:
        raise MbomError(f"{ln.child} has children; move or remove them first")
    bom.lines.remove(ln)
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
    ln.parent, ln.find = new_parent, bom.next_find(new_parent)
    from .bom_io import BomError, finish

    try:
        finish(bom)
    except BomError as e:
        ln.parent = before
        raise MbomError(str(e)) from None
    return _log(d, by, at, "move", line_id, {"parent": before}, {"parent": new_parent}, reason)


def diff(d: AssemblyDraft) -> list[dict]:
    """EBOM -> MBOM differences, each with the reason of the change that made it."""
    e, m = d.ebom, d.mbom
    why: dict[str, str] = {}
    for ch in d.changes:
        why[ch.target] = ch.reason
        for lid in (ch.before or {}).get("lines", []) if isinstance(ch.before, dict) else []:
            why.setdefault(lid, ch.reason)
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
    for pn, it in m.items.items():
        if pn not in e.items and it.kind in ("fixture", "assembly"):
            out.append({"change": "item", "part_number": pn, "kind": it.kind, "description": it.description,
                        "reason": why.get(pn, "")})
    return out
