"""Design-for-assembly (DFA) report: actionable feedback from assembly checks back to CAD design.

Lists five categories of manufacturability issues found on the assembly draft:
1. ``overlap`` — solid interferences deeper than tolerance (ASM-09);
2. ``blocked_path`` — parts whose insertion path collides with installed parts or fixtures (ASM-10);
3. ``no_access`` — bond or fastener areas blocked from the hand/tool access envelope;
4. ``no_locator`` — parts added with no positive locating method (ASM-11);
5. ``no_fixture_hold`` — parts needing a hold, clamp or support with no fixture (ASM-08 / ASM-12).

Every finding carries concrete suggested CAD/process fixes (e.g., scribe/engrave line on the cut
file at no added cost for routed parts, notch, pin hole, tab and slot, placement template / flat-cut
jig, or re-sequence) and exports as Datum-importable change-request JSON (bundle or single finding)
plus HTML and PDF reports.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from mfgr.model import ShopConfig

from . import checks as checks_mod
from . import collide
from . import support as sup
from .model import LOCATE_METHODS, AsmItem, AssemblyDraft

DfaCategory = Literal["no_locator", "blocked_path", "no_access", "no_fixture_hold", "overlap"]
DfaFixKind = Literal[
    "scribe_line",
    "notch",
    "pin_hole",
    "tab_and_slot",
    "placement_template",
    "resequence",
    "clearance_cutout",
    "tool_access_cutout",
]

DFA_CATEGORIES: tuple[DfaCategory, ...] = (
    "overlap",
    "blocked_path",
    "no_access",
    "no_locator",
    "no_fixture_hold",
)

CATEGORY_LABEL: dict[DfaCategory, str] = {
    "overlap": "Overlaps",
    "blocked_path": "Blocked paths",
    "no_access": "No tool / hand access",
    "no_locator": "No locator",
    "no_fixture_hold": "Needs hold / fixture",
}

_SEV_ORDER = {"critical": 0, "major": 1, "minor": 2}
_CAT_ORDER = {c: i for i, c in enumerate(DFA_CATEGORIES)}


class DfaFix(BaseModel):
    """One concrete CAD or process fix suggested for a DFA finding."""

    kind: DfaFixKind
    label: str
    action: str
    cost_impact: Literal["none", "low", "medium"] = "low"
    cost_note: str = ""


class DfaFinding(BaseModel):
    """One design-for-assembly finding tied to an op and affected part(s)."""

    id: str
    category: DfaCategory
    severity: Literal["critical", "major", "minor"] = "major"
    gate: str  # ASM-08 .. ASM-12 or ACCESS
    op: int
    line: str | None = None
    part_number: str | None = None
    part_description: str = ""
    other_part: str | None = None
    title: str
    detail: str
    location_mm: tuple[float, float, float] | None = None
    suggested_fixes: list[DfaFix] = Field(default_factory=list)


class DfaReport(BaseModel):
    """Complete design-for-assembly report for one assembly draft."""

    schema_version: str = "opentraveler.dfa/1"
    assembly_id: str
    root: str
    revision: str
    process_pack: str
    counts: dict[str, int] = Field(default_factory=dict)
    findings: list[DfaFinding] = Field(default_factory=list)


def _line_part(d: AssemblyDraft, key: str | None) -> tuple[str | None, str | None, str]:
    """Return ``(line_id, part_number, description)`` for a line id, instance path or ``fx:<pn>``."""
    if not key:
        return None, None, ""
    if key.startswith("fx:"):
        pn = key[3:]
        it = d.mbom.items.get(pn)
        return None, pn, (it.description or pn) if it else pn
    lid = key.split("/")[-1]
    ln = d.mbom.line(lid)
    if ln is not None:
        it = d.mbom.items.get(ln.child)
        return lid, ln.child, (it.description or ln.child) if it else ln.child
    it = d.mbom.items.get(key)
    if it is not None:
        return None, it.part_number, it.description or it.part_number
    return lid, None, key


def _is_routed_or_sheet(it: AsmItem | None, pack: str) -> bool:
    if pack in ("flat_cut_composite", "sheet_metal"):
        return True
    if it is None:
        return False
    if it.family in ("routed_panel", "sheet_metal", "flat_cut"):
        return True
    tags = {t.lower() for t in it.tags}
    if tags & {"routed", "composite", "sheet", "panel", "flat_cut", "laser", "waterjet"}:
        return True
    desc = f"{it.description} {it.part_number}".lower()
    return any(w in desc for w in ("rib", "panel", "plate", "bulkhead", "sheet", "skin", "deck", "plate", "board"))


def _box_center(d: AssemblyDraft, key: str | None) -> tuple[float, float, float] | None:
    if not key or d.contacts is None:
        return None
    box = d.contacts.boxes.get(key)
    if box is None:
        for k, b in d.contacts.boxes.items():
            if not k.startswith("fx:") and k.split("/")[-1] == key:
                box = b
                break
    if box is None:
        return None
    lo, hi = box
    return tuple(round((lo[i] + hi[i]) / 2.0, 1) for i in range(3))


def _fixes_for_no_locator(d: AssemblyDraft, it: AsmItem | None, desc: str, pack: str) -> list[DfaFix]:
    fixes: list[DfaFix] = []
    if _is_routed_or_sheet(it, pack):
        fixes.append(DfaFix(
            kind="scribe_line",
            label="Scribe / engrave line on cut file",
            action=f"Add an engraved alignment line on the mating cut file showing where {desc} seats.",
            cost_impact="none",
            cost_note="No added cost for routed parts (uses the existing CNC/laser cut file).",
        ))
    fixes.append(DfaFix(
        kind="tab_and_slot",
        label="Tab and slot",
        action=f"Add matching tab-and-slot features between {desc} and its mating structure to lock X/Y position.",
        cost_impact="low",
        cost_note="Low CAD update; self-locates without extra hardware.",
    ))
    fixes.append(DfaFix(
        kind="notch",
        label="Locating notch",
        action=f"Add a locating notch on the supporting part so {desc} drops to a positive stop.",
        cost_impact="low",
        cost_note="Low CAD update on supporting cut profile.",
    ))
    fixes.append(DfaFix(
        kind="pin_hole",
        label="Pin hole",
        action=f"Add two alignment pin / cleco holes (e.g. 3–4 mm) across {desc} and its mating part.",
        cost_impact="low",
        cost_note="Low CAD update; uses reusable dowel or cleco pins.",
    ))
    fixes.append(DfaFix(
        kind="placement_template",
        label="Placement template (flat-cut jig)",
        action=f"Cut a flat-cut placement template jig that registers {desc} against an existing datum edge.",
        cost_impact="medium",
        cost_note="Flat-cut shop jig sheet, reusable across serials.",
    ))
    return fixes


def _fixes_for_blocked_path(d: AssemblyDraft, desc_a: str, other_pn: str | None, other_desc: str,
                            op_seq: int, b_key: str) -> list[DfaFix]:
    fixes: list[DfaFix] = []
    later_ops = [o.seq for o in d.ordered_ops() if o.seq <= op_seq
                 and any(c.line in b_key.split("/") for c in o.consumes)]
    if later_ops and not b_key.startswith("fx:"):
        fixes.append(DfaFix(
            kind="resequence",
            label="Re-sequence build order",
            action=f"Install {desc_a} before {other_desc} (currently op {later_ops[0]}) so the path stays open.",
            cost_impact="none",
            cost_note="No part-design cost; routing sequence change only.",
        ))
    else:
        fixes.append(DfaFix(
            kind="resequence",
            label="Re-sequence or stage fixture later",
            action=f"Move {desc_a} earlier or install/clamp {other_desc} after {desc_a} is seated.",
            cost_impact="none",
            cost_note="No part-design cost; routing or staging change only.",
        ))
    fixes.append(DfaFix(
        kind="notch",
        label="Open window into a notch",
        action=f"Replace the closed slot/window in {other_desc} with an open-top notch so {desc_a} drops in cleanly.",
        cost_impact="low",
        cost_note="Low CAD profile change on the blocking part.",
    ))
    fixes.append(DfaFix(
        kind="clearance_cutout",
        label="Add insertion clearance relief",
        action=f"Add a chamfer or clearance cutout on {other_desc} along {desc_a}'s approach path.",
        cost_impact="low",
        cost_note="Low CAD profile change.",
    ))
    return fixes


def _fixes_for_overlap(desc_a: str, desc_b: str, depth_mm: float) -> list[DfaFix]:
    return [
        DfaFix(
            kind="clearance_cutout",
            label="Relieve interference overlap",
            action=f"Trim or add a {depth_mm + 0.5:g} mm clearance cutout between {desc_a} and {desc_b}.",
            cost_impact="low",
            cost_note="CAD geometry fix required before cutting parts.",
        ),
        DfaFix(
            kind="notch",
            label="Add interlocking notch",
            action=f"Cut matching cross-halving notches where {desc_a} intersects {desc_b}.",
            cost_impact="low",
            cost_note="Turns interference into a positive locating joint.",
        ),
    ]


def _fixes_for_no_access(desc: str, blocker_names: str, kind: str) -> list[DfaFix]:
    return [
        DfaFix(
            kind="resequence",
            label="Re-sequence before closing",
            action=f"Complete the {kind} step on {desc} before installing {blocker_names}.",
            cost_impact="none",
            cost_note="No part-design cost; sequence change only.",
        ),
        DfaFix(
            kind="tool_access_cutout",
            label="Tool access cutout",
            action=f"Add a driver/tool clearance hole or scallop in {blocker_names} aligned with {desc}.",
            cost_impact="low",
            cost_note="Low CAD cutout change on the obstructing panel.",
        ),
        DfaFix(
            kind="pin_hole",
            label="Relocate fastener / captive hardware",
            action=f"Move {desc} to an accessible flange or switch to captive hardware installed in an earlier sub-step.",
            cost_impact="low",
            cost_note="Low CAD update.",
        ),
    ]


def _fixes_for_no_fixture_hold(desc: str, *, unsupported: bool = False) -> list[DfaFix]:
    fixes: list[DfaFix] = []
    if unsupported:
        fixes.append(DfaFix(
            kind="resequence",
            label="Re-sequence or flip orientation",
            action=f"Install supporting structure first or turn the assembly so {desc} rests under gravity.",
            cost_impact="none",
            cost_note="No tooling cost; sequence or orientation change only.",
        ))
    fixes.append(DfaFix(
        kind="placement_template",
        label="Placement template (flat-cut jig)",
        action=f"Add a flat-cut placement template or cradle jig to support and clamp {desc} during the op.",
        cost_impact="medium",
        cost_note="Reusable flat-cut shop fixture.",
    ))
    fixes.append(DfaFix(
        kind="tab_and_slot",
        label="Self-retaining tab and slot",
        action=f"Add interlocking tab-and-slot geometry on {desc} so it stays registered without manual holding.",
        cost_impact="low",
        cost_note="Low CAD update; reduces clamp/fixture count.",
    ))
    fixes.append(DfaFix(
        kind="pin_hole",
        label="Alignment / cleco pin hole",
        action=f"Add temporary pin or cleco holes so {desc} is held mechanically until bonded or fastened.",
        cost_impact="low",
        cost_note="Low CAD update; uses standard shop clecos/pins.",
    ))
    return fixes


def analyse_dfa(d: AssemblyDraft, meshes: dict | None = None, shop: ShopConfig | None = None) -> DfaReport:
    """Analyse ``d`` and return a deterministic ``DfaReport`` covering all five DFA categories."""
    pack = checks_mod.effective_process_pack(d)
    raw: list[DfaFinding] = []

    # 1. Overlaps (ASM-09)
    if d.collisions is not None:
        for cl in d.collisions.clashes:
            if cl.kind != "interference" or cl.allowed:
                continue
            lid_a, pn_a, desc_a = _line_part(d, cl.a)
            _, pn_b, desc_b = _line_part(d, cl.b)
            raw.append(DfaFinding(
                id="",
                category="overlap",
                severity="critical",
                gate="ASM-09",
                op=cl.op,
                line=lid_a,
                part_number=pn_a,
                part_description=desc_a,
                other_part=pn_b,
                title=f"{desc_a} overlaps {desc_b} by {cl.depth_mm:g} mm",
                detail=collide.interference_text(d, cl),
                location_mm=cl.at,
                suggested_fixes=_fixes_for_overlap(desc_a, desc_b, cl.depth_mm),
            ))

    # 2. Blocked insertion paths (ASM-10)
    if d.collisions is not None:
        for cl in d.collisions.clashes:
            if cl.kind != "path":
                continue
            lid_a, pn_a, desc_a = _line_part(d, cl.a)
            _, pn_b, desc_b = _line_part(d, cl.b)
            raw.append(DfaFinding(
                id="",
                category="blocked_path",
                severity="major",
                gate="ASM-10",
                op=cl.op,
                line=lid_a,
                part_number=pn_a,
                part_description=desc_a,
                other_part=pn_b,
                title=f"{desc_a} insertion path blocked by {desc_b}",
                detail=collide.path_question(d, cl),
                location_mm=cl.at,
                suggested_fixes=_fixes_for_blocked_path(d, desc_a, pn_b, desc_b, cl.op, cl.b),
            ))

    # 3. No hand / tool access
    access_list = list(d.access_checks)
    if not access_list and meshes:
        from . import propose as propose_mod

        access_list = propose_mod.check_access(d, meshes, shop)
    for acc in access_list:
        if acc.ok:
            continue
        lid, pn, desc = _line_part(d, acc.line)
        other_pns = []
        other_descs = []
        for bk in acc.blocked_by:
            _, bpn, bdesc = _line_part(d, bk)
            if bpn and bpn not in other_pns:
                other_pns.append(bpn)
            if bdesc and bdesc not in other_descs:
                other_descs.append(bdesc)
        blk_text = ", ".join(other_descs[:3]) or "installed structure"
        raw.append(DfaFinding(
            id="",
            category="no_access",
            severity="major",
            gate="ACCESS",
            op=acc.op,
            line=lid,
            part_number=pn,
            part_description=desc,
            other_part=other_pns[0] if other_pns else None,
            title=f"No {acc.kind} access to {desc} (blocked by {blk_text})",
            detail=acc.detail or f"Op {acc.op}: no clear {acc.kind} envelope to {desc}; blocked by {blk_text}.",
            location_mm=acc.target_mm,
            suggested_fixes=_fixes_for_no_access(desc, blk_text, acc.kind),
        ))

    # 4. Parts with no locator (ASM-11)
    for op in d.ordered_ops():
        for lid in checks_mod._added(d, op):
            loc = op.locate.get(lid)
            if loc is not None and loc.method in LOCATE_METHODS:
                continue
            _, pn, desc = _line_part(d, lid)
            it = d.mbom.items.get(pn) if pn else None
            raw.append(DfaFinding(
                id="",
                category="no_locator",
                severity="major",
                gate="ASM-11",
                op=op.seq,
                line=lid,
                part_number=pn,
                part_description=desc,
                title=f"{desc} has no locating feature at op {op.seq}",
                detail=(f"Op {op.seq} ({op.title}) adds {desc} with no locating method; add a positive feature "
                        "or cut-file reference so the builder knows exactly where it seats."),
                location_mm=_box_center(d, lid),
                suggested_fixes=_fixes_for_no_locator(d, it, desc, pack),
            ))

    # 5. Parts needing a hold or clamp with no fixture (ASM-08 / ASM-12 / bond without fixture)
    def _is_surface(pn: str) -> bool:
        it = d.mbom.items.get(pn)
        return it is not None and any(t.lower() == "surface" for t in it.tags)

    seen_hold: set[tuple[int, str | None]] = set()
    sup_rep = sup.analyse(d) if d.contacts is not None else None
    for op in d.ordered_ops():
        op_sup = sup_rep.ops.get(op.seq) if sup_rep is not None else None
        active_fx = list(op_sup.fixtures if op_sup is not None else op.fixtures)
        has_jig = any(not _is_surface(fx) for fx in active_fx)
        # 5a. Unsupported under gravity (ASM-08)
        for lid, why in sorted((op_sup.unsupported if op_sup is not None else {}).items()):
            _, pn, desc = _line_part(d, lid)
            seen_hold.add((op.seq, lid))
            raw.append(DfaFinding(
                id="",
                category="no_fixture_hold",
                severity="major",
                gate="ASM-08",
                op=op.seq,
                line=lid,
                part_number=pn,
                part_description=desc,
                title=f"{desc} is unsupported at op {op.seq} with no holding fixture",
                detail=f"Op {op.seq} ({op.title}): {desc} — {why}.",
                location_mm=_box_center(d, lid),
                suggested_fixes=_fixes_for_no_fixture_hold(desc, unsupported=True),
            ))
        # 5b. Parts explicitly flagged as hand/clamp held when no holding jig is active
        if not has_jig:
            for lid in op.held:
                if (op.seq, lid) in seen_hold:
                    continue
                _, pn, desc = _line_part(d, lid)
                seen_hold.add((op.seq, lid))
                raw.append(DfaFinding(
                    id="",
                    category="no_fixture_hold",
                    severity="minor",
                    gate="ASM-08",
                    op=op.seq,
                    line=lid,
                    part_number=pn,
                    part_description=desc,
                    title=f"{desc} relies on manual hold/clamp with no fixture at op {op.seq}",
                    detail=(f"Op {op.seq} ({op.title}): {desc} is marked held by hand/clamp with no active "
                            "holding fixture; consider self-locating tabs, pin holes or a flat-cut jig."),
                    location_mm=_box_center(d, lid),
                    suggested_fixes=_fixes_for_no_fixture_hold(desc, unsupported=False),
                ))
        # 5c. Bond op without a fixture, or added parts with no jig and no hold statement (ASM-12)
        added = checks_mod._added(d, op)
        if added:
            self_held = all((op.locate.get(x) and op.locate[x].method in ("pin", "hole"))
                            or x in op.mounts for x in added)
            needs_hold_stmt = (not has_jig) and (not (op.method and op.method.hold)) and (not self_held)
            bond_no_fx = (op.kind == "bond") and (not op.fixtures) and (not op.freehand)
            if needs_hold_stmt or bond_no_fx:
                for lid in added:
                    if (op.seq, lid) in seen_hold:
                        continue
                    _, pn, desc = _line_part(d, lid)
                    seen_hold.add((op.seq, lid))
                    gate = "ASM-04" if bond_no_fx and not needs_hold_stmt else "ASM-12"
                    why = ("bonded without a fixture" if bond_no_fx
                           else "no holding method or fixture specified until fixed")
                    raw.append(DfaFinding(
                        id="",
                        category="no_fixture_hold",
                        severity="major",
                        gate=gate,
                        op=op.seq,
                        line=lid,
                        part_number=pn,
                        part_description=desc,
                        title=f"{desc} needs a hold/clamp with no fixture at op {op.seq}",
                        detail=f"Op {op.seq} ({op.title}): {desc} — {why}.",
                        location_mm=_box_center(d, lid),
                        suggested_fixes=_fixes_for_no_fixture_hold(desc, unsupported=False),
                    ))

    # Deterministic sort and sequential ID assignment
    raw.sort(key=lambda f: (_SEV_ORDER.get(f.severity, 9), f.op, _CAT_ORDER.get(f.category, 9),
                            f.part_number or "", f.line or "", f.title))
    for i, f in enumerate(raw, start=1):
        f.id = f"DFA-{i:03d}"

    counts = {cat: sum(1 for f in raw if f.category == cat) for cat in DFA_CATEGORIES}
    counts["total"] = len(raw)
    return DfaReport(
        assembly_id=d.id,
        root=d.root,
        revision=d.revision,
        process_pack=pack,
        counts=counts,
        findings=raw,
    )


# ---------------------------------------------------------------- Datum change-request JSON export

def change_request_item(report: DfaReport, f: DfaFinding) -> dict:
    """Export one DFA finding as a Datum-importable change-request JSON issue."""
    affected = [p for p in dict.fromkeys((f.part_number, f.other_part)) if p]
    return {
        "schema": "opentraveler.change_request/1",
        "id": f"CR-{f.id}",
        "finding_id": f.id,
        "issue_type": "design_for_assembly",
        "status": "open",
        "source": "opentraveler",
        "assembly": {
            "id": report.assembly_id,
            "root": report.root,
            "revision": report.revision,
            "process_pack": report.process_pack,
        },
        "title": f"[{CATEGORY_LABEL[f.category]}] {f.title}",
        "category": f.category,
        "severity": f.severity,
        "gate": f.gate,
        "part_number": f.part_number,
        "affected_parts": affected,
        "operation_seq": f.op,
        "line_id": f.line,
        "location_mm": list(f.location_mm) if f.location_mm is not None else None,
        "description": f.detail,
        "suggested_fixes": [fx.model_dump(mode="json") for fx in f.suggested_fixes],
        "labels": ["dfa", f.category, f.gate.lower(), f.severity],
    }


def change_requests(report: DfaReport) -> dict:
    """Export all findings as a Datum-importable change-request bundle JSON."""
    return {
        "schema": "opentraveler.change_request_bundle/1",
        "source": "opentraveler",
        "assembly": {
            "id": report.assembly_id,
            "root": report.root,
            "revision": report.revision,
            "process_pack": report.process_pack,
        },
        "counts": dict(report.counts),
        "change_requests": [change_request_item(report, f) for f in report.findings],
    }


def change_request_for(report: DfaReport, finding_id: str) -> dict | None:
    """Export a single finding's change-request JSON by ``finding_id`` (e.g. ``DFA-001``)."""
    fid = (finding_id or "").strip().upper()
    if fid.startswith("CR-"):
        fid = fid[3:]
    found = next((f for f in report.findings if f.id.upper() == fid), None)
    return change_request_item(report, found) if found is not None else None


# ---------------------------------------------------------------- HTML & PDF report

def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def dfa_html(d: AssemblyDraft, report: DfaReport, shop: ShopConfig | None = None) -> str:
    """Printable HTML Design-for-Assembly report."""
    from . import docs as docs_mod

    root = d.mbom.items[d.root]
    stamp = "" if d.status in ("approved", "released") else '<div class="stamp">DRAFT</div>'
    kpis = "".join(
        f"<div style='border:1px solid #d0d5dd;border-radius:8px;padding:8px 12px;background:#fafbfc'>"
        f"<div class='muted'>{_e(CATEGORY_LABEL[cat])}</div>"
        f"<div style='font-size:20px;font-weight:700'>{report.counts.get(cat, 0)}</div></div>"
        for cat in DFA_CATEGORIES
    )
    rows = []
    for f in report.findings:
        fixes_html = "".join(
            f"<li><b>{_e(fx.label)}</b> <span class='tag'>{_e(fx.cost_impact)} cost</span> &mdash; "
            f"{_e(fx.action)}"
            + (f" <span class='muted'>({_e(fx.cost_note)})</span>" if fx.cost_note else "")
            + "</li>"
            for fx in f.suggested_fixes
        )
        loc_s = f" @ ({f.location_mm[0]:g}, {f.location_mm[1]:g}, {f.location_mm[2]:g}) mm" if f.location_mm else ""
        rows.append(
            f"<tr><td><b>{_e(f.id)}</b><br><span class='tag'>{_e(f.gate)}</span></td>"
            f"<td><b>{_e(CATEGORY_LABEL[f.category])}</b><br><span class='muted'>{_e(f.severity)}</span></td>"
            f"<td>Op {f.op}</td>"
            f"<td><b>{_e(f.part_number or '')}</b><br><span class='muted'>{_e(f.part_description)}</span>"
            + (f"<br><span class='muted'>vs {_e(f.other_part)}</span>" if f.other_part else "")
            + "</td>"
            f"<td><b>{_e(f.title)}</b>{_e(loc_s)}<div class='muted'>{_e(f.detail)}</div>"
            f"<ul style='margin:6px 0 0;padding-left:18px'>{fixes_html}</ul></td></tr>"
        )
    body_table = (
        "<table><tr><th>ID</th><th>Category</th><th>Op</th><th>Part</th><th>Finding &amp; suggested design fixes</th></tr>"
        + "".join(rows) + "</table>"
        if rows else "<div class='call'>No design-for-assembly issues found.</div>"
    )
    return (
        f"<!doctype html><html><head><meta charset='utf-8'><title>DFA report {_e(d.root)}</title>"
        f"<style>{docs_mod.CSS}</style></head><body><div class='page'>"
        f"<div class='hdr'><div><h1>Design-for-assembly report: {_e(root.description or d.root)}</h1>"
        f"<div class='muted'>{_e(d.root)} rev {_e(d.revision)} &middot; pack {_e(report.process_pack)} &middot; "
        f"{report.counts.get('total', 0)} finding(s) &middot; {_e(docs_mod._status(d))}</div></div>{stamp}</div>"
        f"<div style='display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:12px 0 16px'>{kpis}</div>"
        f"{body_table}</div></body></html>"
    )


def dfa_pdf(d: AssemblyDraft, report: DfaReport, path: str | Path, shop: ShopConfig | None = None) -> Path:
    """Landscape A4 PDF Design-for-Assembly report with findings and suggested CAD fixes."""
    from . import docs as docs_mod

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    c, (W, H) = docs_mod._pdf_canvas(path, f"DFA report {d.root}", shop)
    approved = d.status in ("approved", "released")
    root = d.mbom.items[d.root]

    def head():
        c.setFont("Helvetica-Bold", 15)
        c.drawString(28, H - 40, f"Design-for-assembly report: {root.description or d.root}")
        c.setFont("Helvetica", 9)
        c.drawString(
            28, H - 55,
            f"{d.root} rev {d.revision}  |  pack: {report.process_pack}  |  "
            f"{report.counts.get('total', 0)} finding(s)  |  "
            + "  ".join(f"{CATEGORY_LABEL[cat]}: {report.counts.get(cat, 0)}" for cat in DFA_CATEGORIES),
        )
        c.setFont("Helvetica", 7.5)
        c.setFillColorRGB(0.4, 0.42, 0.47)
        c.drawString(28, 18, f"{d.root} rev {d.revision} | assembly {d.id} | {docs_mod._status(d)}")
        c.drawRightString(W - 28, 18, f"page {c.getPageNumber()}")
        c.setFillColorRGB(0.1, 0.1, 0.12)
        if not approved:
            docs_mod._watermark(c, W, H, "DRAFT")

    head()
    y = H - 78
    if not report.findings:
        c.setFont("Helvetica-Bold", 11)
        c.drawString(28, y, "No design-for-assembly findings: every part has a locator, clear path, access and support.")
        c.showPage()
        c.save()
        return path

    for f in report.findings:
        fix_lines = [f"- {fx.label} ({fx.cost_impact} cost): {fx.action}" for fx in f.suggested_fixes[:3]]
        detail_lines = docs_mod._wrap(f.detail, 118)
        wrapped_fixes = [ln for fl in fix_lines for ln in docs_mod._wrap(fl, 114)]
        need = 22 + 11 * (len(detail_lines) + len(wrapped_fixes)) + 10
        if y - need < 36:
            c.showPage()
            head()
            y = H - 78
        # Header line for finding
        c.setFont("Helvetica-Bold", 9.5)
        if f.severity == "critical":
            c.setFillColorRGB(0.71, 0.14, 0.09)
        elif f.severity == "major":
            c.setFillColorRGB(0.65, 0.35, 0.04)
        else:
            c.setFillColorRGB(0.2, 0.25, 0.35)
        hdr = f"{f.id} [{f.gate} / {CATEGORY_LABEL[f.category]}] Op {f.op}: {f.title}"
        c.drawString(28, y, hdr[:120])
        c.setFillColorRGB(0.1, 0.1, 0.12)
        y -= 13
        c.setFont("Helvetica", 8.5)
        for ln in detail_lines:
            c.drawString(36, y, ln)
            y -= 11
        c.setFillColorRGB(0.22, 0.28, 0.36)
        for ln in wrapped_fixes:
            c.drawString(42, y, ln)
            y -= 11
        c.setFillColorRGB(0.1, 0.1, 0.12)
        c.setStrokeColorRGB(0.85, 0.86, 0.88)
        c.line(28, y - 2, W - 28, y - 2)
        y -= 10

    c.showPage()
    c.save()
    return path
