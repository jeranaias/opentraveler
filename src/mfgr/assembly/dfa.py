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

import hashlib
import html
import json
import re
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, field_validator

from mfgr.model import ShopConfig

from . import bvh as bvh_mod
from . import checks as checks_mod
from . import collide
from . import support as sup
from .model import LOCATE_METHODS, AsmItem, AssemblyDraft

class DfaError(ValueError):
    """Raised on malformed assembly inputs during DFA report generation/rendering."""

    def __init__(self, message: str, assembly_id: str | None = None):
        super().__init__(message)
        self.assembly_id = assembly_id


def _pdf_safe(s: object) -> str:
    """Sanitize text to Latin-1/WinAnsi-safe characters before passing to ReportLab drawString."""
    txt = str(s if s is not None else "")
    for old, new in (
        ("\u2014", "-"),
        ("\u2013", "-"),
        ("\u2018", "'"),
        ("\u2019", "'"),
        ("\u201c", '"'),
        ("\u201d", '"'),
        ("\u00b7", "|"),
        ("\u00b1", "+/-"),
        ("\u00b0", " deg"),
        ("\u2026", "..."),
    ):
        txt = txt.replace(old, new)
    return txt.encode("latin-1", errors="replace").decode("latin-1")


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
    gate: str  # ASM-08 .. ASM-13 or ACCESS
    op: int
    line: str | None = None
    part_number: str | None = None
    part_description: str = ""
    other_part: str | None = None
    title: str
    detail: str
    location_mm: tuple[float, float, float] | None = None
    suggested_fixes: list[DfaFix] = Field(default_factory=list)

    @field_validator("category")
    @classmethod
    def _known_category(cls, v: str) -> str:
        if v not in CATEGORY_LABEL:
            raise ValueError(f"unknown DFA category {v!r}")
        return v

    @field_validator("gate")
    @classmethod
    def _non_empty_gate(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean:
            raise ValueError("DFA finding gate must be non-empty")
        return clean


class DfaReport(BaseModel):
    """Complete design-for-assembly report for one assembly draft."""

    schema_version: str = "opentraveler.dfa/1"
    assembly_id: str
    root: str
    revision: str
    process_pack: str
    counts: dict[str, int] = Field(default_factory=dict)
    findings: list[DfaFinding] = Field(default_factory=list)
    access_evaluated: bool = True
    warnings: list[str] = Field(default_factory=list)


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


_COMPOSITE_SHELL_FAMILIES = frozenset({"moulded_shell", "wound_tube", "cored_control_surface"})
_COMPOSITE_SKIN_TAGS = frozenset({
    "skin", "shell", "laminate", "moulded_shell", "wound_tube",
    "cored_control_surface", "oml", "radome", "fairing", "cowl",
})
_COMPOSITE_SKIN_WORDS = (
    "skin", "shell", "radome", "fairing", "cowl", "moulded",
    "wound tube", "laminate", "canopy",
)
#: minimum wall thickness (mm) below which cross-halving / tab-and-slot notches are unsafe
MIN_NOTCH_THICKNESS_MM = 2.0


def _mesh_thickness_mm(
    d: AssemblyDraft,
    pn: str | None,
    key: str | None,
    meshes: dict | None,
    *,
    cache: dict[tuple[str | None, str | None], float | None] | None = None,
) -> float | None:
    """Estimate wall thickness of a part (AABB min-extent; 2*V/S only on verified closed manifolds)."""
    ck = (pn, key)
    if cache is not None and ck in cache:
        return cache[ck]
    val: float | None = None
    if meshes and pn and pn in meshes:
        m = meshes[pn]
        if len(m.v) > 0:
            ext = np.asarray(m.v.max(axis=0) - m.v.min(axis=0), dtype=float)
            min_ext = float(np.min(ext))
            val = min_ext
            if len(m.f) > 0 and bvh_mod.is_closed_mesh(m.f):
                v0, v1, v2 = m.v[m.f[:, 0]], m.v[m.f[:, 1]], m.v[m.f[:, 2]]
                cross = np.cross(v1 - v0, v2 - v0)
                area = float(0.5 * np.linalg.norm(cross, axis=1).sum())
                if area > 1e-6:
                    vol = abs(float(np.einsum("ij,ij->i", v0 - v0[0], np.cross(v1 - v0[0], v2 - v0[0])).sum()) / 6.0)
                    if vol > 1e-12:
                        val = min(min_ext, 2.0 * vol / area)
    elif d.contacts is not None and key:
        box = d.contacts.boxes.get(key)
        if box is None:
            for k, b in d.contacts.boxes.items():
                if not k.startswith("fx:") and k.split("/")[-1] == key:
                    box = b
                    break
        if box is not None:
            lo, hi = box
            val = min(float(hi[i] - lo[i]) for i in range(3))
    if cache is not None:
        cache[ck] = val
    return val


def _is_thin_or_composite_shell(
    d: AssemblyDraft,
    it: AsmItem | None,
    key: str | None = None,
    meshes: dict | None = None,
    *,
    cache: dict[tuple[str | None, str | None], float | None] | None = None,
) -> bool:
    """True when a part is a thin skin (< 2.0 mm) or composite laminate/moulded/wound shell
    where cross-halving / tab-and-slot notches would destroy structural integrity."""
    if it is not None:
        if (it.family or "").strip().lower() in _COMPOSITE_SHELL_FAMILIES:
            return True
        if {t.lower() for t in it.tags} & _COMPOSITE_SKIN_TAGS:
            return True
        txt = " " + re.sub(r"[^a-z0-9]+", " ", f"{it.description} {it.part_number}".lower()).strip() + " "
        if any(f" {w} " in txt or f" {w}s " in txt for w in _COMPOSITE_SKIN_WORDS):
            return True
    t = _mesh_thickness_mm(d, it.part_number if it else None, key, meshes, cache=cache)
    return t is not None and t < MIN_NOTCH_THICKNESS_MM


def _is_routed_or_sheet(it: AsmItem | None, pack: str) -> bool:
    fam = (it.family or "").strip().lower() if it is not None else ""
    if fam in _COMPOSITE_SHELL_FAMILIES:
        return False
    if pack in ("flat_cut_composite", "sheet_metal"):
        return True
    if it is None:
        return False
    if fam in ("routed_panel", "sheet_metal", "flat_cut"):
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


def _fixes_for_no_locator(
    d: AssemblyDraft,
    it: AsmItem | None,
    desc: str,
    pack: str,
    *,
    thin_or_composite: bool = False,
) -> list[DfaFix]:
    fixes: list[DfaFix] = []
    if thin_or_composite:
        fixes.append(DfaFix(
            kind="pin_hole",
            label="Bonded alignment pins / tooling tabs",
            action=f"Add external bonded alignment pins or sacrificial edge tooling tabs to locate {desc} without cutting the skin/laminate.",
            cost_impact="low",
            cost_note="Preserves continuous laminate plies and aerodynamic surface.",
        ))
        fixes.append(DfaFix(
            kind="placement_template",
            label="External alignment jig / cradle",
            action=f"Register {desc} in a contoured cradle or flat-cut alignment jig referenced to datum stops.",
            cost_impact="medium",
            cost_note="Reusable shop tooling; zero cuts into thin composite skin.",
        ))
        return fixes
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
                            op_seq: int, b_key: str, *, thin_or_composite: bool = False) -> list[DfaFix]:
    fixes: list[DfaFix] = []
    lid_b = b_key.split("/")[-1] if b_key else ""
    earlier_ops = [o.seq for o in d.ordered_ops() if o.seq < op_seq
                   and any(c.line == lid_b for c in o.consumes)]
    if earlier_ops and not b_key.startswith("fx:"):
        fixes.append(DfaFix(
            kind="resequence",
            label="Re-sequence build order",
            action=f"Install {desc_a} before {other_desc} (currently op {earlier_ops[0]}) so the path stays open.",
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
    if not thin_or_composite:
        fixes.append(DfaFix(
            kind="notch",
            label="Open window into a notch",
            action=f"Replace the closed slot/window in {other_desc} with an open-top notch so {desc_a} drops in cleanly.",
            cost_impact="low",
            cost_note="Low CAD profile change on the blocking part.",
        ))
    else:
        fixes.append(DfaFix(
            kind="placement_template",
            label="Use multi-waypoint approach / external jig",
            action=(f"Add a multi-waypoint insertion path or stage {desc_a} in an external jig before closing "
                    f"{other_desc}, avoiding cuts into thin skins or composite shells."),
            cost_impact="low",
            cost_note="Preserves continuous laminate plies and composite shell integrity.",
        ))
    fixes.append(DfaFix(
        kind="clearance_cutout",
        label="Add insertion clearance relief",
        action=f"Add a chamfer or clearance cutout on {other_desc} along {desc_a}'s approach path.",
        cost_impact="low",
        cost_note="Low CAD profile change.",
    ))
    return fixes


def _fixes_for_overlap(desc_a: str, desc_b: str, depth_mm: float, *, thin_or_composite: bool = False) -> list[DfaFix]:
    if thin_or_composite:
        return [
            DfaFix(
                kind="clearance_cutout",
                label="Relieve internal mating profile / bond-line offset",
                action=(f"Adjust mating rib/stringer contour or CAD OML offset by {depth_mm + 0.5:g} mm between "
                        f"{desc_a} and {desc_b} without notching thin skins or composite shells."),
                cost_impact="low",
                cost_note="CAD clearance update preserving continuous laminate plies.",
            ),
            DfaFix(
                kind="placement_template",
                label="Use bonded alignment pins / external jig",
                action=(f"Locate {desc_a} relative to {desc_b} using bonded alignment pins or an external "
                        "cradle/caul jig instead of cross-halving notches."),
                cost_impact="medium",
                cost_note="Composite-safe locating without cutting thin skins or shells.",
            ),
        ]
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


def _fixes_for_no_fixture_hold(
    desc: str,
    *,
    unsupported: bool = False,
    thin_or_composite: bool = False,
) -> list[DfaFix]:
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
        label="Placement template (flat-cut jig)" if not thin_or_composite else "Alignment cradle / caul jig",
        action=f"Add a flat-cut placement template or cradle jig to support and clamp {desc} during the op.",
        cost_impact="medium",
        cost_note="Reusable flat-cut shop fixture.",
    ))
    if not thin_or_composite:
        fixes.append(DfaFix(
            kind="tab_and_slot",
            label="Self-retaining tab and slot",
            action=f"Add interlocking tab-and-slot geometry on {desc} so it stays registered without manual holding.",
            cost_impact="low",
            cost_note="Low CAD update; reduces clamp/fixture count.",
        ))
    fixes.append(DfaFix(
        kind="pin_hole",
        label="Alignment / cleco pin hole" if not thin_or_composite else "Bonded alignment pins / tooling tabs",
        action=(f"Add temporary pin or cleco holes so {desc} is held mechanically until bonded or fastened."
                if not thin_or_composite else
                f"Use bonded alignment pins or external tooling lugs to register {desc} during cure without cutting the laminate."),
        cost_impact="low",
        cost_note="Low CAD update; uses standard shop clecos/pins." if not thin_or_composite else "Composite-safe hold.",
    ))
    return fixes


def analyse_dfa(d: AssemblyDraft, meshes: dict | None = None, shop: ShopConfig | None = None) -> DfaReport:
    """Analyse ``d`` and return a deterministic ``DfaReport`` covering all five DFA categories."""
    pack = checks_mod.effective_process_pack(d)
    raw: list[DfaFinding] = []
    thick_cache: dict[tuple[str | None, str | None], float | None] = {}
    warnings_out: list[str] = []

    # 1. Overlaps (ASM-09)
    if d.collisions is not None:
        for cl in d.collisions.clashes:
            if cl.kind != "interference" or cl.allowed:
                continue
            lid_a, pn_a, desc_a = _line_part(d, cl.a)
            _, pn_b, desc_b = _line_part(d, cl.b)
            it_a = d.mbom.items.get(pn_a) if pn_a else None
            it_b = d.mbom.items.get(pn_b) if pn_b else None
            thin_comp = (_is_thin_or_composite_shell(d, it_a, cl.a, meshes, cache=thick_cache)
                         or _is_thin_or_composite_shell(d, it_b, cl.b, meshes, cache=thick_cache))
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
                suggested_fixes=_fixes_for_overlap(desc_a, desc_b, cl.depth_mm, thin_or_composite=thin_comp),
            ))

    # 2. Blocked insertion paths (ASM-10)
    if d.collisions is not None:
        for cl in d.collisions.clashes:
            if cl.kind != "path":
                continue
            lid_a, pn_a, desc_a = _line_part(d, cl.a)
            _, pn_b, desc_b = _line_part(d, cl.b)
            it_a = d.mbom.items.get(pn_a) if pn_a else None
            it_b = d.mbom.items.get(pn_b) if pn_b else None
            thin_comp = (_is_thin_or_composite_shell(d, it_a, cl.a, meshes, cache=thick_cache)
                         or _is_thin_or_composite_shell(d, it_b, cl.b, meshes, cache=thick_cache))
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
                suggested_fixes=_fixes_for_blocked_path(
                    d, desc_a, pn_b, desc_b, cl.op, cl.b, thin_or_composite=thin_comp,
                ),
            ))

    # 3. No hand / tool access
    access_list = list(d.access_checks)
    access_evaluated = True
    if not access_list:
        if meshes:
            from . import propose as propose_mod

            access_list = propose_mod.check_access(d, meshes, shop)
        else:
            access_evaluated = False
            warnings_out.append("access: no_access check was not evaluated (missing access_checks and meshes)")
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
            thin_comp = _is_thin_or_composite_shell(d, it, lid, meshes, cache=thick_cache)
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
                suggested_fixes=_fixes_for_no_locator(d, it, desc, pack, thin_or_composite=thin_comp),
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
        cure_m = sup.op_cure_min(op)
        # 5a. Unsupported under gravity (ASM-08)
        for lid, why in sorted((op_sup.unsupported if op_sup is not None else {}).items()):
            _, pn, desc = _line_part(d, lid)
            it = d.mbom.items.get(pn) if pn else None
            thin_comp = _is_thin_or_composite_shell(d, it, lid, meshes, cache=thick_cache)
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
                suggested_fixes=_fixes_for_no_fixture_hold(desc, unsupported=True, thin_or_composite=thin_comp),
            ))
        # 5b. Parts explicitly flagged as hand/clamp held (NEVER hidden when has_jig is True!)
        for lid in op.held:
            if (op.seq, lid) in seen_hold:
                continue
            _, pn, desc = _line_part(d, lid)
            it = d.mbom.items.get(pn) if pn else None
            thin_comp = _is_thin_or_composite_shell(d, it, lid, meshes, cache=thick_cache)
            seen_hold.add((op.seq, lid))
            sev: Literal["critical", "major", "minor"] = "major" if cure_m >= 15.0 else "minor"
            if has_jig:
                fx_list = ", ".join(active_fx[:3])
                title = f"{desc} is marked hand-held while fixture(s) are listed at op {op.seq}"
                detail = (f"Op {op.seq} ({op.title}): {desc} is marked op.held=True even though holding fixture(s) "
                          f"({fx_list}) are active; clarify fixture support or clamp mechanically"
                          + (f" (hand-holding is invalid for a {cure_m:g} min cure)." if cure_m >= 15.0 else "."))
            else:
                title = f"{desc} relies on manual hold/clamp with no fixture at op {op.seq}"
                detail = (f"Op {op.seq} ({op.title}): {desc} is marked held by hand/clamp with no active "
                          "holding fixture; consider self-locating tabs, pin holes or a flat-cut jig.")
            raw.append(DfaFinding(
                id="",
                category="no_fixture_hold",
                severity=sev,
                gate="ASM-08",
                op=op.seq,
                line=lid,
                part_number=pn,
                part_description=desc,
                title=title,
                detail=detail,
                location_mm=_box_center(d, lid),
                suggested_fixes=_fixes_for_no_fixture_hold(desc, unsupported=False, thin_or_composite=thin_comp),
            ))
        # 5c. Bond op without a fixture, or added parts with no jig and no hold statement (ASM-12)
        added = checks_mod._added(d, op)
        if added:
            self_held = checks_mod.is_op_self_held(op, added, cure_m)
            needs_hold_stmt = (not has_jig) and (not (op.method and op.method.hold)) and (not self_held)
            bond_no_fx = (op.kind == "bond" or (cure_m >= 15.0 and op.kind != "cure")) and (not has_jig) and (not op.freehand)
            if needs_hold_stmt or bond_no_fx:
                for lid in added:
                    if (op.seq, lid) in seen_hold:
                        continue
                    _, pn, desc = _line_part(d, lid)
                    it = d.mbom.items.get(pn) if pn else None
                    thin_comp = _is_thin_or_composite_shell(d, it, lid, meshes, cache=thick_cache)
                    seen_hold.add((op.seq, lid))
                    gate = "ASM-12"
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
                        suggested_fixes=_fixes_for_no_fixture_hold(desc, unsupported=False, thin_or_composite=thin_comp),
                    ))

    # Filter findings through release gate policy (warn) and named valid waivers so DFA report agrees with release state
    filtered: list[DfaFinding] = []
    for f in raw:
        f_ref = f"op:{f.op}:{f.line}" if f.line else f"op:{f.op}"
        if f.gate in checks_mod.RIGOR_GATES and checks_mod.gate_mode(f.gate, d, shop) == "warn":
            continue
        if f.gate in checks_mod.WAIVABLE_GATES and any(
            w.gate == f.gate
            and checks_mod._waiver_problem(w) is None
            and checks_mod.waiver_matches_ref(w, f_ref)
            for w in d.waivers
        ):
            continue
        filtered.append(f)
    raw = filtered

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
        access_evaluated=access_evaluated,
        warnings=warnings_out,
    )


# ---------------------------------------------------------------- change-request JSON export

def _payload_sha(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def change_request_item(report: DfaReport, f: DfaFinding) -> dict:
    """Export one DFA finding as a change-request JSON issue."""
    affected = [p for p in dict.fromkeys((f.part_number, f.other_part)) if p]
    cat_lbl = CATEGORY_LABEL.get(f.category, f.category)
    gate_low = (f.gate or "").lower()
    item = {
        "schema": "opentraveler.change_request/1",
        "id": f"CR-{f.id}",
        "global_id": f"CR-{report.assembly_id}-{report.revision}-{f.id}",
        "finding_id": f.id,
        "generated_from_revision": report.revision,
        "issue_type": "design_for_assembly",
        "status": "open",
        "source": "opentraveler",
        "assembly": {
            "id": report.assembly_id,
            "root": report.root,
            "revision": report.revision,
            "process_pack": report.process_pack,
        },
        "title": f"[{cat_lbl}] {f.title}",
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
        "labels": ["dfa", f.category, gate_low, f.severity],
    }
    item["content_hash"] = _payload_sha(item)
    return item


def change_requests(report: DfaReport) -> dict:
    """Export all findings as a change-request bundle JSON."""
    items = [change_request_item(report, f) for f in report.findings]
    bundle = {
        "schema": "opentraveler.change_request_bundle/1",
        "source": "opentraveler",
        "generated_from_revision": report.revision,
        "access_evaluated": report.access_evaluated,
        "warnings": list(report.warnings),
        "assembly": {
            "id": report.assembly_id,
            "root": report.root,
            "revision": report.revision,
            "process_pack": report.process_pack,
        },
        "counts": dict(report.counts),
        "change_requests": items,
    }
    bundle["content_hash"] = _payload_sha(bundle)
    return bundle


def change_request_for(report: DfaReport, finding_id: str) -> dict | None:
    """Export a single finding's change-request JSON by ``finding_id`` (e.g. ``DFA-001``)."""
    fid = (finding_id or "").strip().upper()
    prefix = f"CR-{report.assembly_id}-{report.revision}-".upper()
    if fid.startswith(prefix):
        fid = fid[len(prefix):]
    elif fid.startswith("CR-"):
        fid = fid[3:]
    found = next((f for f in report.findings if f.id.upper() == fid), None)
    return change_request_item(report, found) if found is not None else None


# ---------------------------------------------------------------- HTML & PDF report

def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _require_root_item(d: AssemblyDraft) -> AsmItem:
    root = d.mbom.items.get(d.root)
    if root is None:
        raise DfaError(f"assembly {d.id}: root item {d.root!r} missing from MBOM items", assembly_id=d.id)
    return root


def dfa_html(d: AssemblyDraft, report: DfaReport, shop: ShopConfig | None = None) -> str:
    """Printable HTML Design-for-Assembly report."""
    from . import docs as docs_mod

    root = _require_root_item(d)
    stamp = "" if docs_mod.is_approval_valid(d) else '<div class="stamp">DRAFT</div>'
    shop_tag = f" &middot; shop {_e(shop.name)}" if (shop and (shop.name or "").strip()) else ""
    warn_banner = (
        "<div class='call'>" + " ".join(_e(w) for w in report.warnings) + "</div>"
        if report.warnings
        else ""
    )
    kpis = "".join(
        f"<div style='border:1px solid #d0d5dd;border-radius:8px;padding:8px 12px;background:#fafbfc'>"
        f"<div class='muted'>{_e(CATEGORY_LABEL.get(cat, cat))}</div>"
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
            f"<td><b>{_e(CATEGORY_LABEL.get(f.category, f.category))}</b><br><span class='muted'>{_e(f.severity)}</span></td>"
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
        f"{report.counts.get('total', 0)} finding(s) &middot; {_e(docs_mod._status(d))}{shop_tag}</div></div>{stamp}</div>"
        f"{warn_banner}"
        f"<div style='display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin:12px 0 16px'>{kpis}</div>"
        f"{body_table}</div></body></html>"
    )


def dfa_pdf(
    d: AssemblyDraft,
    report: DfaReport,
    path: str | Path,
    shop: ShopConfig | None = None,
    *,
    output_root: str | Path | None = None,
) -> Path:
    """Landscape A4 PDF Design-for-Assembly report with findings and suggested CAD fixes."""
    from . import docs as docs_mod

    raw_path = Path(path)
    if ".." in raw_path.parts:
        raise ValueError(f"path traversal ('..') rejected in dfa_pdf path: {path!r}")
    if output_root is not None:
        root_dir = Path(output_root).resolve()
        resolved = (raw_path if raw_path.is_absolute() else (root_dir / raw_path)).resolve()
        if not resolved.is_relative_to(root_dir):
            raise ValueError(f"dfa_pdf output path escapes output_root {root_dir}: {path!r}")
        path = resolved
    else:
        path = raw_path
    root = _require_root_item(d)
    path.parent.mkdir(parents=True, exist_ok=True)
    c, (W, H) = docs_mod._pdf_canvas(path, _pdf_safe(f"DFA report {d.root}"), shop)
    approved = docs_mod.is_approval_valid(d)

    def head():
        c.setFont("Helvetica-Bold", 15)
        c.drawString(28, H - 40, _pdf_safe(f"Design-for-assembly report: {root.description or d.root}"))
        c.setFont("Helvetica", 9)
        c.drawString(
            28, H - 55,
            _pdf_safe(
                f"{d.root} rev {d.revision}  |  pack: {report.process_pack}  |  "
                f"{report.counts.get('total', 0)} finding(s)  |  "
                + "  ".join(f"{CATEGORY_LABEL.get(cat, cat)}: {report.counts.get(cat, 0)}" for cat in DFA_CATEGORIES)
            ),
        )
        c.setFont("Helvetica", 7.5)
        c.setFillColorRGB(0.4, 0.42, 0.47)
        c.drawString(28, 18, _pdf_safe(f"{d.root} rev {d.revision} | assembly {d.id} | {docs_mod._status(d)}"))
        c.drawRightString(W - 28, 18, f"page {c.getPageNumber()}")
        c.setFillColorRGB(0.1, 0.1, 0.12)
        if not approved:
            docs_mod._watermark(c, W, H, "DRAFT")

    head()
    y = H - 78
    if not report.findings:
        c.setFont("Helvetica-Bold", 11)
        msg = "No design-for-assembly findings: every part has a locator, clear path, access and support."
        if report.warnings:
            msg = f"Note: {'; '.join(report.warnings)}"
        c.drawString(28, y, _pdf_safe(msg[:120]))
        c.showPage()
        c.save()
        return path

    max_detail_lines = 50
    max_fix_lines = 24
    for f in report.findings:
        fix_lines = [f"- {fx.label} ({fx.cost_impact} cost): {fx.action}" for fx in f.suggested_fixes]
        detail_lines = [_pdf_safe(ln) for ln in docs_mod._wrap(_pdf_safe(f.detail), 118)]
        if len(detail_lines) > max_detail_lines:
            detail_lines = detail_lines[: max_detail_lines - 1] + ["... (truncated)"]
        wrapped_fixes = [_pdf_safe(ln) for fl in fix_lines for ln in docs_mod._wrap(_pdf_safe(fl), 114)]
        if len(wrapped_fixes) > max_fix_lines:
            cr_id = f"CR-{d.id}-{d.revision}-{f.id}"
            wrapped_fixes = wrapped_fixes[: max_fix_lines - 1] + [f"... (truncated - see change request {cr_id})"]
        need = 22 + 11 * (len(detail_lines) + len(wrapped_fixes)) + 10
        page_body_h = H - 78 - 36
        if need <= page_body_h:
            while y - need < 36:
                c.showPage()
                head()
                y = H - 78
        elif y - 48 < 36:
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
        cat_lbl = CATEGORY_LABEL.get(f.category, f.category)
        hdr = _pdf_safe(f"{f.id} [{f.gate} / {cat_lbl}] Op {f.op}: {f.title}")
        c.drawString(28, y, hdr[:120])
        c.setFillColorRGB(0.1, 0.1, 0.12)
        y -= 13
        c.setFont("Helvetica", 8.5)
        for ln in detail_lines:
            if y - 11 < 36:
                c.showPage()
                head()
                y = H - 78
                c.setFont("Helvetica", 8.5)
                c.setFillColorRGB(0.1, 0.1, 0.12)
            c.drawString(36, y, ln)
            y -= 11
        c.setFillColorRGB(0.22, 0.28, 0.36)
        for ln in wrapped_fixes:
            if y - 11 < 36:
                c.showPage()
                head()
                y = H - 78
                c.setFont("Helvetica", 8.5)
                c.setFillColorRGB(0.22, 0.28, 0.36)
            c.drawString(42, y, ln)
            y -= 11
        c.setFillColorRGB(0.1, 0.1, 0.12)
        c.setStrokeColorRGB(0.85, 0.86, 0.88)
        if y - 10 >= 36:
            c.line(28, y - 2, W - 28, y - 2)
        y -= 10

    c.showPage()
    c.save()
    return path
