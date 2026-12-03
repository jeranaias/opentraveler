"""The machine's first pass at an assembly: the routing (from an imported build sequence, or
a proposed order), consumables placed, fixtures, times, inspection points, work centres,
kits and only the questions a person really has to answer.

Proposed order, per built assembly, deepest sub-assembly first: structure (inner before
outer), bonded parts, mechanical parts, electrical / kit-out, test, then closure (skins,
covers) and a final inspection with the weigh-and-CG check on the product.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import numpy as np

from mfgr.model import ShopConfig, WorkCenterKind

from . import scene as scene_mod
from .model import (AsmItem, AsmOp, AsmQuestion, AssemblyDraft, Bom, Consume, Decision, InspectionPoint)

# ---------------------------------------------------------------- work-centre kinds

#: assembly kinds and their time models (per_count: base_min fixed + rate per piece fitted).
#: A shop's WorkCenterKind of the same id replaces one.
ASSEMBLY_KINDS: dict[str, WorkCenterKind] = {k.id: k for k in (
    WorkCenterKind(id="bench", name="Assembly bench", time_model="per_count", base_min=0.0, rate=4.0, setup_min=5.0),
    WorkCenterKind(id="bond", name="Bonding", time_model="per_count", base_min=10.0, rate=8.0, setup_min=10.0),
    WorkCenterKind(id="cure", name="Cure", time_model="fixed", base_min=0.0, setup_min=5.0, labour_share=0.0),
    WorkCenterKind(id="flip", name="Flip / rotate the assembly", time_model="fixed", base_min=10.0, setup_min=0.0),
    WorkCenterKind(id="paint", name="Paint", time_model="fixed", base_min=45.0, setup_min=15.0, labour_share=0.6),
    WorkCenterKind(id="kit_out", name="Kit-out", time_model="per_count", base_min=0.0, rate=12.0, setup_min=5.0),
    WorkCenterKind(id="test", name="Test", time_model="fixed", base_min=30.0, setup_min=5.0),
    WorkCenterKind(id="inspect", name="Inspection", time_model="per_count", base_min=10.0, rate=0.5, setup_min=0.0),
)}

#: where a kind may run when the shop has no work centre of that kind (in order)
FALLBACK = {"bench": ("bench", "deburr", "inspect"), "bond": ("bond", "bench", "deburr"),
            "cure": ("cure", "bond", "bench"), "paint": ("paint", "finish"),
            "kit_out": ("kit_out", "bench", "deburr"), "test": ("test", "inspect"), "inspect": ("inspect", "cmm"),
            "flip": ("flip", "bench", "inspect")}
_OUTSIDE = {"paint": ("paint", "primer", "coat"), "cure": ("cure", "oven")}


def asm_kinds(shop: ShopConfig | None) -> dict[str, WorkCenterKind]:
    out = dict(ASSEMBLY_KINDS)
    for k in (shop.work_center_kinds if shop else []):
        if k.id in out or k.id not in ("bench", "cure"):
            out[k.id] = k
    return out


def resolve_work_center(kind: str, shop: ShopConfig | None) -> tuple[str, str | None]:
    """(work centre id, note); ("", why) when the shop has none for the kind."""
    if shop is None:
        return "", f"no shop config: no work centre for {kind}"
    for i, k in enumerate(FALLBACK.get(kind, (kind,))):
        wc = next((w for w in shop.work_centers if w.kind == k), None)
        if wc is not None:
            return wc.id, None if i == 0 else f"no {kind} work centre in the shop; drafted at {wc.id} ({wc.name})"
    words = _OUTSIDE.get(kind, ())
    wc = next((w for w in shop.work_centers if w.kind == "outside" and any(x in w.name.lower() for x in words)), None)
    if wc is not None:
        return wc.id, f"no in-house {kind} work centre; drafted at {wc.id} ({wc.name})"
    return "", f"the shop has no work centre for {kind}"


# ---------------------------------------------------------------- classification

_WORDS = {
    "consumable": ("adhesive", "epoxy", "glue", "sealant", "tape", "cloth", "filler", "primer", "resin",
                   "threadlocker", "grease", "solder", "cable tie", "zip tie", "peel ply"),
    "electrical": ("harness", "cable", "wire", "connector", "sensor", "battery", "controller", "motor", "servo",
                   "esc", "receiver", "antenna", "gnss", "gps", "telemetry", "switch", "light", "led", "pcb",
                   "board", "camera", "radio", "fuse", "avionics", "autopilot", "transponder", "strobe", "beacon"),
    "closure": ("skin", "cover", "fairing", "lid", "shell", "cowl", "hatch", "door", "closure", "canopy", "radome",
                "enclosure", "cap", "panel cover", "access panel"),
    "mechanical": ("bolt", "screw", "nut", "washer", "rivet", "pin", "fastener", "insert", "clip", "hinge",
                   "bearing", "bushing", "spacer", "standoff", "wheel", "caster", "handle", "axle", "propeller",
                   "prop", "linkage", "pushrod", "horn", "latch", "gear"),
    "structure": ("frame", "spar", "rib", "bulkhead", "longeron", "beam", "chassis", "base", "rail", "strut", "keel",
                  "former", "stringer", "member", "crossmember", "bracket", "arm", "deck", "tube", "plate", "mount", "boom", "body", "core"),
}
PHASES = ("structure", "bonded", "mechanical", "electrical", "test", "closure", "inspect")
_PHASE_KIND = {"structure": "bench", "bonded": "bond", "mechanical": "bench", "electrical": "kit_out",
               "closure": "bench"}
_PHASE_TITLE = {"structure": "Fit the structure", "bonded": "Bond", "mechanical": "Fit the mechanical parts",
                "electrical": "Install and connect", "closure": "Close up"}
_BONDED_FAMILIES = ("routed_panel", "moulded_shell", "wound_tube")
_ADHESIVE = ("adhesive", "epoxy", "glue", "resin", "sealant")


def _has(text: str, words: tuple[str, ...]) -> bool:
    t = " " + re.sub(r"[^a-z0-9]+", " ", text.lower()) + " "
    return any(f" {w} " in t or (len(w) > 5 and w in t) or f" {w}s " in t for w in words)


def classify(it: AsmItem) -> tuple[str | None, str]:
    """(category, why). The item's tags win; else words in the description and part number."""
    for t in it.tags:
        t = t.lower()
        if t in ("structure", "inner", "spar", "frame"):
            return "structure", f"tag '{t}'"
        if t in ("bonded",):
            return "bonded", f"tag '{t}'"
        if t in ("mechanical", "fastener", "hardware"):
            return "mechanical", f"tag '{t}'"
        if t in ("electrical", "kit_out", "kit-out", "avionics", "test_point"):
            return "electrical", f"tag '{t}'"
        if t in ("closure", "skin", "outer", "cover"):
            return "closure", f"tag '{t}'"
    if it.kind == "consumable":
        return "consumable", "consumable"
    if it.kind == "assembly":
        return "structure", "sub-assembly"
    text = f"{it.description} {it.part_number}"
    for cat in ("electrical", "closure", "mechanical", "structure"):
        if _has(text, _WORDS[cat]):
            return cat, f"'{text.strip()}' reads as {cat}"
    if it.family in _BONDED_FAMILIES:
        return "structure", f"{it.family} part"
    return None, "no tag or word places it"


def is_adhesive(it: AsmItem) -> bool:
    return it.kind == "consumable" and (_has(f"{it.description} {it.part_number}", _ADHESIVE)
                                        or "adhesive" in [t.lower() for t in it.tags])


# ---------------------------------------------------------------- times

def apply_times(op: AsmOp, bom: Bom, kinds: dict[str, WorkCenterKind], keep: bool = False) -> None:
    """Fill fit time per piece, fixed time and setup from the kind's time model. ``keep``: leave
    values the sequence or a person set."""
    k = kinds.get(op.kind) or ASSEMBLY_KINDS["bench"]
    per = k.rate if k.time_model == "per_count" else 0.0
    if not keep or op.fit_min_per_part == 0.0:
        op.fit_min_per_part = per
    if not keep or op.fixed_min == 0.0:
        if op.kind == "cure":
            op.fixed_min = max(op.fixed_min, cure_time(op, bom) or 0.0)
        else:
            op.fixed_min = k.base_min
    if not keep or op.setup_min == 0.0:
        op.setup_min = k.setup_min
    op.labour_share = k.labour_share


def cure_time(op: AsmOp, bom: Bom) -> float | None:
    """The longest cure of the adhesives bonded in the op this cure follows (or consumes)."""
    vals = []
    for c in op.consumes:
        ln = bom.line(c.line)
        it = bom.items.get(ln.child) if ln else None
        if it is not None and it.cure_min:
            vals.append(it.cure_min)
    return max(vals) if vals else None


# ---------------------------------------------------------------- the proposed order

def _centre_dist(bom: Bom, bounds: scene_mod.Bounds) -> dict[str, float]:
    """line id -> distance of its box centre from its parent's centre, as a share of the
    parent's size (0 inner .. 1 outer)."""
    boxes = scene_mod.line_boxes(bom, bounds)
    out: dict[str, float] = {}
    by_parent: dict[str, list[str]] = {}
    for ln in bom.lines:
        by_parent.setdefault(ln.parent, []).append(ln.id)
    for parent, lids in by_parent.items():
        bs = [boxes[x] for x in lids if x in boxes]
        if not bs:
            continue
        lo = np.min([b[0] for b in bs], axis=0)
        hi = np.max([b[1] for b in bs], axis=0)
        c, size = (lo + hi) / 2, float(np.max(hi - lo)) or 1.0
        for x in lids:
            if x in boxes:
                b = boxes[x]
                out[x] = float(np.linalg.norm((b[0] + b[1]) / 2 - c)) / size
    return out


def _approach(bom: Bom, bounds: scene_mod.Bounds, lid: str, size: float) -> list[float]:
    """Explode offset for a line: out from its parent's centre (up when it sits at the centre)."""
    boxes = scene_mod.line_boxes(bom, bounds)
    ln = bom.line(lid)
    if ln is None or lid not in boxes:
        return [0.0, 0.0, 0.3 * size]
    sib = [boxes[x.id] for x in bom.children(ln.parent) if x.id in boxes]
    lo = np.min([b[0] for b in sib], axis=0)
    hi = np.max([b[1] for b in sib], axis=0)
    d = (boxes[lid][0] + boxes[lid][1]) / 2 - (lo + hi) / 2
    n = float(np.linalg.norm(d))
    if n < 0.05 * size:
        return [0.0, 0.0, round(0.3 * size, 1)]
    d = d / n
    if d[2] > -0.3:  # bias upward so parts come in from above, as a person fits them
        d = d + np.array([0, 0, 0.6])
        d = d / float(np.linalg.norm(d))
    return [round(float(x) * 0.35 * size, 1) for x in d]


MAX_LINES_PER_OP = 8

#: parts that go on after the structure that carries them: moving, hinged, wheels and legs
_LATE_WORDS = ("hinge", "hinged", "door", "wheel", "caster", "gear", "leg", "flap", "control surface", "rudder",
               "aileron", "elevator", "landing", "castor", "track")
_LATE_TAGS = ("moving", "hinged", "late", "control_surface", "gear")
#: a bought item at least this heavy (kg) is mounted late, onto its mount
HEAVY_KG = 2.0

#: proposed order buckets: (phase for the op kind, title)
_BUCKETS = (("structure", "Fit the structure"), ("bonded", "Bond"), ("mechanical", "Fit the mechanical parts"),
            ("electrical", "Install and connect"), ("closure", "Close up"),
            ("mechanical", "Mount the heavy equipment"), ("mechanical", "Fit the moving parts and running gear"))


def _bucket(cat: str, it: AsmItem) -> int:
    tags = [t.lower() for t in it.tags]
    if any(t in _LATE_TAGS for t in tags) or (not tags and _has(f"{it.description} {it.part_number}", _LATE_WORDS)):
        return 6
    if it.kind == "buy" and (it.mass_kg or 0) >= HEAVY_KG and cat in ("mechanical", "electrical"):
        return 5
    return {"structure": 0, "bonded": 1, "mechanical": 2, "electrical": 3, "closure": 4}[cat]


def _runs(lids: list[str], bucket: dict[str, int]) -> list[tuple[int, list[str]]]:
    """Consecutive lines of one bucket (structure and mechanical fitting count as one bench
    run, titled by the first), at most MAX_LINES_PER_OP per run."""
    out: list[tuple[int, list[str]]] = []

    def fam(b: int) -> int:
        return 0 if b in (0, 2) else b

    for x in lids:
        if out and fam(out[-1][0]) == fam(bucket[x]) and len(out[-1][1]) < MAX_LINES_PER_OP:
            out[-1][1].append(x)
        else:
            out.append((bucket[x], [x]))
    return out


def propose_ops(bom: Bom, shop: ShopConfig | None, bounds: scene_mod.Bounds,
                contacts=None) -> tuple[list[AsmOp], list[dict]]:
    """Ops for every built assembly, deepest first; and the guesses as question seeds.

    With contacts (mfgr.assembly.support) the order builds up from the assembly's fixture
    through what touches what: a part goes in once something installed holds it, and among
    those the structure first, then bonded, mechanical, electrical, the closing skins, heavy
    bought items onto their mounts, and the moving parts and running gear last. Upright and
    inverted are both tried; the one that leaves fewer parts unsupported wins (an inverted
    build ends with a flip). Without contacts: the rule order, inner before outer."""
    from . import support as sup

    kinds = asm_kinds(shop)
    dist = _centre_dist(bom, bounds)
    pb = scene_mod.product_box(bom, bounds)
    size = float(np.max(pb[1] - pb[0])) if pb is not None else 1000.0
    probe = AssemblyDraft(id="probe", root=bom.root, ebom=bom, mbom=bom, contacts=contacts)
    g = sup._graph(probe) if contacts is not None else None
    tol = contacts.tol_mm if contacts is not None else sup.TOL_MM
    ops: list[AsmOp] = []
    guesses: list[dict] = []
    seq = 10
    fixtures = {pn: it for pn, it in bom.items.items() if it.kind == "fixture"}
    for asm in bom.built_assemblies():
        lines = bom.direct_lines(asm)
        cats: dict[str, str] = {}
        consumables: list[str] = []
        unclassified: list[str] = []
        adhesive = any(is_adhesive(bom.items[ln.child]) for ln in lines)
        for ln in lines:
            it = bom.items[ln.child]
            if it.kind == "fixture":
                continue
            cat, _why = classify(it)
            if cat == "consumable":
                consumables.append(ln.id)
                continue
            if cat is None:
                unclassified.append(ln.id)
                cat = "mechanical"
            if cat == "structure" and adhesive and (it.family in _BONDED_FAMILIES or "bonded" in it.tags):
                cat = "bonded"
            cats[ln.id] = cat
        if unclassified:
            guesses.append({"code": "unclassified", "asm": asm, "lines": unclassified})
        bucket = {x: _bucket(c, bom.items[bom.line(x).child]) for x, c in cats.items()}
        rank = {x: (bucket[x], dist.get(x, 0.5), bom.line(x).find) for x in cats}
        asm_fix = [pn for pn, f in fixtures.items() if asm in f.fixture_for]
        orientation = None
        how = "rule order"
        if g is not None and any(g.body_box(x) is not None for x in cats):
            geo = [x for x in cats if g.body_box(x) is not None]
            # the base: the assembly's own fixtures; with none, whichever placed fixture holds the
            # most (the floor, a stand), else nothing (and the check asks)
            bases = [asm_fix] if asm_fix else (
                [[pn] for pn, f in fixtures.items() if f.placement is not None and sup.fixture_key(pn) in g.boxes]
                + [[]])
            best = None
            for base in bases:
                for name in ("upright", "inverted"):
                    order, lost = sup.order_by_support(geo, rank, g, base, sup.orientation_matrix(name), tol)
                    other = any(fixtures[f].fixture_for and asm not in fixtures[f].fixture_for for f in base)
                    surface = all("surface" in [t.lower() for t in fixtures[f].tags] for f in base)
                    score = (len(lost), name != "upright", other, not surface)
                    if best is None or score < best[0]:
                        best = (score, name, order, base)
            _score, name, order, base = best
            if not asm_fix and base:
                asm_fix = list(base)
            orientation = name if name != "upright" else None
            order += sorted((x for x in cats if x not in geo), key=lambda x: rank[x])
            how = "built up from the fixture through what touches what"
        else:
            order = sorted(cats, key=lambda x: rank[x])
        first_seq = seq
        desc = bom.items[asm].description or asm
        runs = _runs(order, bucket)
        counts: dict[int, int] = {}
        for b, _ in runs:
            counts[b] = counts.get(b, 0) + 1
        seen: dict[int, int] = {}
        electrical_done = False
        for b, chunk in runs:
            phase, label = _BUCKETS[b]
            if b == 4 and not electrical_done and any(bucket[x] == 3 for x in order):
                ops.append(AsmOp(seq=seq, title=f"Function test before closing: {desc}", kind="test",
                                 source="proposed", reasons=["test points before closure"],
                                 inspection=[InspectionPoint(id="", characteristic="Function check of the installed "
                                                                                  "equipment", kind="function",
                                                             method="test procedure", limit_text="pass")]))
                seq += 10
                electrical_done = True
            seen[b] = seen.get(b, 0) + 1
            title = f"{label}: {desc}" + (f" ({seen[b]} of {counts[b]})" if counts[b] > 1 else "")
            op = AsmOp(seq=seq, title=title, kind=_PHASE_KIND[phase],
                       consumes=[Consume(line=x, qty=bom.line(x).qty) for x in chunk],
                       fixtures=list(asm_fix), source="proposed",
                       reasons=[f"{phase} ({how})" if g is not None else
                                f"{phase} ({'inner before outer' if phase == 'structure' else 'rule order'})"])
            if g is None:
                op.approach = {x: _approach(bom, bounds, x, size) for x in chunk}
            if seq == first_seq and orientation:
                op.orientation = orientation
                op.reasons.append(f"built {orientation}: fewer parts need holding")
            op.text = _op_text(op, bom)
            ops.append(op)
            seq += 10
            if phase == "bonded":
                ops.append(AsmOp(seq=seq, title=f"Cure the bond: {desc}", kind="cure", source="proposed",
                                 fixtures=list(asm_fix), reasons=["a bond is followed by its cure"]))
                seq += 10
        own_ops = [o for o in ops if o.seq >= first_seq]
        if not own_ops:
            ops.append(AsmOp(seq=seq, title=f"Assemble: {desc}", kind="bench",
                             source="proposed", reasons=["no classified children"]))
            seq += 10
            own_ops = ops[-1:]
        if orientation:
            # turned upright onto whatever then holds it (a surface or stand that it rests on)
            up = sup.orientation_matrix("upright")
            geo_in = [x for x in order if g.body_box(x) is not None]
            onto = [pn for pn, f in fixtures.items() if f.placement is not None
                    and sup.rests_on(g, geo_in, [pn], up, tol)]
            ops.append(AsmOp(seq=seq, title=f"Turn the {desc} upright", kind="flip", orientation="upright",
                             fixtures=onto, source="proposed",
                             reasons=[f"built {orientation}; upright for what follows"]))
            seq += 10
        guesses.append({"code": "sequence_guess", "asm": asm, "ops": [o.seq for o in own_ops]})
        for lid in consumables:
            it = bom.items[bom.line(lid).child]
            target = _consumable_target(it, own_ops)
            target.consumes.append(Consume(line=lid, qty=bom.line(lid).qty))
            target.reasons.append(f"{it.part_number} consumed here (drafted)")
    root = bom.root
    final = AsmOp(seq=seq, title=f"Final inspection: weigh and check CG ({bom.items[root].description or root})",
                  kind="inspect", source="proposed", reasons=["every product ends with a weigh and CG check"],
                  inspection=[InspectionPoint(id="", characteristic="Product mass and CG", kind="mass_cg",
                                              method="scales / CG rig")])
    ops.append(final)
    _bond_cures(ops, bom)
    for op in ops:
        apply_times(op, bom, kinds)
    return ops, guesses


def fill_approach(d: AssemblyDraft, bounds: scene_mod.Bounds) -> None:
    """Explode offsets for lines that have none: away from what holds the part (support), else
    out from its parent's centre."""
    from . import support as sup

    pb = scene_mod.product_box(d.mbom, bounds)
    size = float(np.max(pb[1] - pb[0])) if pb is not None else 1000.0
    g = sup._graph(d)
    rep = sup.analyse(d) if g is not None else None
    for op in d.operations:
        r = rep.ops.get(op.seq) if rep else None
        for c in op.consumes:
            if c.line in op.approach:
                continue
            if g is not None and r is not None and g.body_box(c.line) is not None:
                keys = [sup.fixture_key(f) for f in r.fixtures] + [ln.id for ln in d.mbom.direct_lines(r.context)]
                by = [k for k in keys if k != c.line and g.touch(c.line, k) is not None]
                op.approach[c.line] = sup.approach_vector(g, c.line, by, sup.orientation_matrix(r.orientation), size)
            else:
                op.approach[c.line] = _approach(d.mbom, bounds, c.line, size)


def _consumable_target(it: AsmItem, ops: list[AsmOp]) -> AsmOp:
    if is_adhesive(it):
        for o in ops:
            if o.kind == "bond":
                return o
    words = f"{it.description} {it.part_number}".lower()
    if any(w in words for w in ("tie", "tape", "solder", "heat shrink")):
        for o in ops:
            if o.kind == "kit_out":
                return o
    if any(w in words for w in ("threadlocker", "grease", "fastener", "screw", "rivet")):
        for o in ops:
            if o.kind == "bench" and any(True for _ in o.consumes):
                return o
    return next((o for o in ops if o.kind not in ("cure", "test", "inspect")), ops[0])


def _bond_cures(ops: list[AsmOp], bom: Bom) -> None:
    """A cure op takes its time from the adhesive of the bond op before it (noted in reasons)."""
    last_bond: AsmOp | None = None
    for op in sorted(ops, key=lambda o: o.seq):
        if op.kind == "bond":
            last_bond = op
        elif op.kind == "cure" and last_bond is not None:
            cm = cure_time(last_bond, bom)
            if cm:
                op.fixed_min = cm
                op.callouts = [c for c in op.callouts if not c.startswith("Cure ")] + [f"Cure {cm:g} min"]


def _op_text(op: AsmOp, bom: Bom) -> str:
    names = []
    for c in op.consumes:
        ln = bom.line(c.line)
        it = bom.items[ln.child]
        names.append(f"{c.qty:g} x {it.description or it.part_number} (find {ln.find})")
    return "; ".join(names)


# ---------------------------------------------------------------- an imported sequence

def _ref_index(bom: Bom) -> dict[str, list[str]]:
    """ref (line id, part number, description, lower case) -> line ids, in build order."""
    idx: dict[str, list[str]] = {}
    for ln in bom.consumable_lines():
        it = bom.items[ln.child]
        for key in {ln.id, ln.child, it.description.strip()} - {""}:
            idx.setdefault(key.lower(), []).append(ln.id)
    return idx


def ops_from_sequence(bom: Bom, steps: list[dict], shop: ShopConfig | None,
                      bounds: scene_mod.Bounds) -> tuple[list[AsmOp], list[dict], list[str]]:
    """Ops from the build steps, in order. Returns (ops, question seeds, notes)."""
    from .bom_io import FABRICATION_KINDS, STEP_KINDS

    kinds = asm_kinds(shop)
    idx = _ref_index(bom)
    used: dict[str, float] = {}
    pb = scene_mod.product_box(bom, bounds)
    size = float(np.max(pb[1] - pb[0])) if pb is not None else 1000.0
    ops: list[AsmOp] = []
    seeds: list[dict] = []
    notes: list[str] = []
    seq = 10
    orient_now: str | None = None
    for n, s in enumerate(steps, start=1):
        skind = str(s.get("kind", "place")).strip().lower()
        if skind in FABRICATION_KINDS:
            notes.append(f"step {n} '{s['title']}' is part fabrication; it stays in the parts' own routings")
            continue
        kind = s.get("work_center_kind") or STEP_KINDS.get(skind, "bench")
        op = AsmOp(seq=seq, title=str(s["title"]).strip(), text=str(s.get("text") or s.get("sub") or "").strip(),
                   kind=kind, partner=s.get("partner") or s.get("who"), source="sequence",
                   callouts=[str(c) for c in s.get("callouts", [])])
        qtys = s.get("qty") or {}
        app = s.get("approach") or {}
        if s.get("orientation"):
            orient_now = str(s["orientation"])
        lines_of: dict[str, list[str]] = {}
        for ref in s["parts"]:
            cands = idx.get(ref.strip().lower(), [])
            if not cands:
                seeds.append({"code": "unknown_part", "op": seq, "ref": ref})
                continue
            want = qtys.get(ref)
            took = False
            if want is None:
                # no quantity: every open line of the ref inside the assembly of the first open one
                open_ = [x for x in cands if bom.line(x).qty - used.get(x, 0.0) > 1e-9]
                if open_:
                    own = bom.owner(bom.line(open_[0]))
                    cands = [x for x in open_ if bom.owner(bom.line(x)) == own]
            for lid in cands:
                ln = bom.line(lid)
                left = ln.qty - used.get(lid, 0.0)
                if left <= 1e-9:
                    continue
                q = min(left, float(want)) if want is not None else left
                op.consumes.append(Consume(line=lid, qty=q))
                lines_of.setdefault(ref, []).append(lid)
                used[lid] = used.get(lid, 0.0) + q
                vec = app.get(ref)
                if vec is not None:
                    v = [float(x) for x in vec]
                    op.approach[lid] = [round(x * size, 1) for x in v] if max(abs(x) for x in v) <= 2 else v
                took = True
                if want is not None and used[lid] >= float(want):
                    break
            if not took:
                # every line of this ref is already in: this step works on it again (bend, trim, rig)
                op.works_on += [x for x in cands if x not in op.works_on]
        for f in s.get("fixtures", []):
            op.fixtures.append(str(f))
        for k in ("fit_min_per_part", "fixed_min", "setup_min"):
            if s.get(k) is not None:
                setattr(op, k, float(s[k]))
        if s.get("cure_min") is not None:
            op.fixed_min = float(s["cure_min"])
            op.callouts.append(f"Cure {float(s['cure_min']):g} min")
        for i, ip in enumerate(s.get("inspection", []), start=1):
            op.inspection.append(InspectionPoint(
                id="", characteristic=str(ip.get("characteristic") or ip.get("name") or "check"),
                kind=ip.get("kind", "other"), method=ip.get("method"), nominal=ip.get("nominal"),
                plus=ip.get("plus"), minus=ip.get("minus"), unit=ip.get("unit"),
                limit_text=ip.get("limit") or ip.get("limit_text")))
        if s.get("freehand"):
            op.freehand = True
        if s.get("orientation"):
            from .support import normal_orientation

            try:
                op.orientation = normal_orientation(str(s["orientation"]))
            except ValueError as e:
                notes.append(f"step {n}: {e}; kept the previous orientation")
        if kind == "flip" and not op.orientation:
            notes.append(f"step {n} '{op.title}' turns the work but names no orientation")
        # parts the step says are held (clamped, taped) until fixed: their lines in this op
        mine = {c.line for c in op.consumes}
        op.held = [x for ref in (s.get("held") or []) for x in idx.get(str(ref).strip().lower(), []) if x in mine]
        # parts fixed to another by hardware the model does not show: {part: the part it is on}
        for ref, on in (s.get("mounts") or {}).items():
            ons = idx.get(str(on).strip().lower(), [])
            for x in idx.get(str(ref).strip().lower(), []):
                if x in mine and ons:
                    op.mounts[x] = ons[0]
            if not ons:
                seeds.append({"code": "unknown_part", "op": seq, "ref": str(on)})
        # v3: insertion paths, locating methods, the method statement, the camera
        place = s.get("place") or {}
        if not isinstance(place, dict):
            raise ValueError(f"step {n}: place is an object keyed by the parts of the step")
        for ref, spec in place.items():
            lids = lines_of.get(ref) or [x for x in idx.get(str(ref).strip().lower(), []) if x in mine]
            if not lids:
                notes.append(f"step {n}: place names {ref}, which this step does not add")
                continue
            # one spec for every line of the ref, or a list: one per line, in BOM order
            specs = spec if isinstance(spec, list) else [spec] * len(lids)
            if len(specs) != len(lids):
                notes.append(f"step {n} {ref}: {len(specs)} place specs for {len(lids)} lines; matched in order")
            for lid, sp in zip(lids, specs):
                path, why = _path(sp, orient_now)
                if why:
                    notes.append(f"step {n} {ref}: {why}")
                if path:
                    op.paths[lid] = path
                if sp.get("locate"):
                    op.locate[lid] = _locate(sp["locate"], idx, n, ref, notes)
            spec = specs[0] if specs else {}
            lead = spec.get("with")
            if lead:
                leads = lines_of.get(lead) or [x for x in idx.get(str(lead).strip().lower(), []) if x in mine]
                for lid in lids:
                    if leads and leads[0] != lid:
                        op.move_with[lid] = leads[0]
                        if leads[0] in op.paths:
                            op.paths[lid] = op.paths[leads[0]]
        if s.get("method"):
            from .model import MethodStatement

            op.method = MethodStatement.model_validate(s["method"])
        if s.get("camera"):
            op.camera = dict(s["camera"])
        op.reasons.append(f"build step {n}")
        apply_times(op, bom, kinds, keep=True)
        ops.append(op)
        seq += 10
    # consumables the steps do not name: into the first fitting op of their assembly
    for ln in bom.consumable_lines():
        it = bom.items[ln.child]
        if it.kind != "consumable" or used.get(ln.id, 0) > 0:
            continue
        owner = bom.owner(ln)
        own = [o for o in ops if any(bom.owner(bom.line(c.line)) == owner for c in o.consumes
                                     if bom.line(c.line))]
        if own:
            t = _consumable_target(it, own)
            t.consumes.append(Consume(line=ln.id, qty=ln.qty))
            t.reasons.append(f"{it.part_number} consumed here (drafted; the sequence does not name it)")
            used[ln.id] = ln.qty
    _bond_cures(ops, bom)
    if not any(o.kind == "inspect" and any(ip.kind == "mass_cg" for ip in o.inspection) for o in ops):
        root = bom.root
        fin = AsmOp(seq=seq, title=f"Final inspection: weigh and check CG ({bom.items[root].description or root})",
                    kind="inspect", source="proposed", reasons=["every product ends with a weigh and CG check"],
                    inspection=[InspectionPoint(id="", characteristic="Product mass and CG", kind="mass_cg",
                                                method="scales / CG rig")])
        apply_times(fin, bom, kinds)
        ops.append(fin)
    return ops, seeds, notes


# ---------------------------------------------------------------- inspection points

def complete_inspection(d: AssemblyDraft, rolled_mass: float | None) -> None:
    """Ids for every point; fastener torques from the item; the weigh point from the declared
    mass (or the roll-up). Points left without a limit become questions."""
    bom = d.mbom
    for op in d.operations:
        has_torque = {ip.characteristic for ip in op.inspection if ip.kind == "torque"}
        for c in op.consumes:
            ln = bom.line(c.line)
            it = bom.items.get(ln.child) if ln else None
            if it is None or it.torque_nm is None:
                continue
            name = f"Torque {it.description or it.part_number}"
            if name not in has_torque:
                op.inspection.append(InspectionPoint(id="", characteristic=name, kind="torque", method="torque wrench",
                                                     nominal=it.torque_nm, plus=round(0.1 * it.torque_nm, 3),
                                                     minus=round(0.1 * it.torque_nm, 3), unit="N.m"))
                op.callouts.append(f"Torque {it.description or it.part_number} to {it.torque_nm:g} N.m")
        if op.kind == "bond" and not any(ip.kind == "bond_line" for ip in op.inspection):
            op.inspection.append(InspectionPoint(id="", characteristic="Bond line: continuous squeeze-out, no voids "
                                                                       "at the edges", kind="bond_line",
                                                 method="visual", limit_text="continuous fillet, no voids"))
        for ip in op.inspection:
            if ip.kind == "mass_cg" and not ip.has_limit():
                nominal = d.declared_mass_kg or rolled_mass
                if nominal:
                    ip.nominal = round(nominal, 3)
                    ip.plus = ip.minus = round(nominal * d.mass_tol_pct / 100, 2)
                    ip.unit = "kg"
                    if d.declared_mass_kg is None:
                        ip.characteristic = "Product mass (against the roll-up) and CG"
        for i, ip in enumerate(op.inspection, start=1):
            ip.id = f"IP{op.seq:03d}-{i}"


# ---------------------------------------------------------------- questions

def _q(code: str, ref: str, text: str, hint: str, answer_kind: str, options: list[str] | None = None) -> AsmQuestion:
    return AsmQuestion(id=f"{code}:{ref}", code=code, ref=ref, text=text, hint=hint, answer_kind=answer_kind,
                       options=options or [])


def questions(d: AssemblyDraft, shop: ShopConfig | None, seeds: list[dict] | None = None) -> list[AsmQuestion]:
    """Only real questions: things the drafter cannot know and a person must decide."""
    bom = d.mbom
    out: list[AsmQuestion] = []
    ops = d.ordered_ops()
    # work centres the shop does not have
    missing_wc: dict[str, list[int]] = {}
    for op in ops:
        if not op.work_center_id:
            missing_wc.setdefault(op.kind, []).append(op.seq)
    for kind, seqs in missing_wc.items():
        out.append(_q("work_center", f"kind:{kind}", f"The shop has no work centre for {kind} "
                      f"(op {', '.join(map(str, seqs))}): pick the work centre that does it",
                      "Add the work centre on the Shop page, or name an existing one.", "work_center",
                      [w.id for w in (shop.work_centers if shop else [])]))
    # fixtures on bond ops
    for op in ops:
        if op.kind == "bond" and not op.fixtures and not op.freehand:
            out.append(_q("no_fixture", f"op:{op.seq}", f"No fixture declared for op {op.seq} ({op.title}): add one "
                          "or confirm free-hand", "A bond sets the alignment for good; most shops jig it.",
                          "fixture", [pn for pn, it in bom.items.items() if it.kind == "fixture"]))
    # cure times
    for op in ops:
        if op.kind != "cure" or op.fixed_min > 0:
            continue
        prev = [o for o in ops if o.seq < op.seq and o.kind == "bond"]
        adh = []
        for o in prev[-1:]:
            for c in o.consumes:
                ln = bom.line(c.line)
                it = bom.items.get(ln.child) if ln else None
                if it is not None and is_adhesive(it) and not it.cure_min:
                    adh.append(it.part_number)
        if adh:
            for pn in adh:
                out.append(_q("cure_time", f"item:{pn}", f"Cure time for {bom.items[pn].description or pn} is not "
                              f"known (op {op.seq})", "From the adhesive data sheet, at the shop's cure temperature.",
                              "cure_min"))
        else:
            out.append(_q("cure_time", f"op:{op.seq}", f"Cure time for op {op.seq} ({op.title}) is not known",
                          "No adhesive with a cure time is bonded before it.", "cure_min"))
    out = list({q.id: q for q in out}.values())
    # children never consumed
    consumed: dict[str, float] = {}
    for op in ops:
        for c in op.consumes:
            consumed[c.line] = consumed.get(c.line, 0.0) + c.qty
    for ln in bom.consumable_lines():
        it = bom.items[ln.child]
        if it.kind == "fixture":
            continue
        if consumed.get(ln.id, 0.0) <= 1e-9:
            out.append(_q("never_consumed", f"line:{ln.id}", f"{it.description or it.part_number} "
                          f"(find {ln.find} on {ln.parent}) is never consumed by any op",
                          "Pick the op that fits it, or remove it from the MBOM with a reason.", "op",
                          [str(o.seq) for o in ops]))
    # parts nothing holds when they go in, and work resting on nothing (ASM-08)
    from .checks import waiver_covers_question
    from .support import analyse

    rep = analyse(d)
    fixtures = [pn for pn, it in bom.items.items() if it.kind == "fixture"]
    for seq, r in rep.ops.items():
        for lid, msg in r.unsupported.items():
            qref = f"op:{seq}:{lid}"
            if waiver_covers_question(d, "unsupported", qref, shop):
                continue
            out.append(_q("unsupported", qref, msg,
                          "Answer with a fixture that holds it, the op that should fit it (after its mount), or "
                          "confirm it is held (clamp, tape, hand) until it is fixed.", "support",
                          fixtures))
        if not r.resting:
            qref = f"op:{seq}"
            if waiver_covers_question(d, "unrested", qref, shop):
                continue
            first = next((m for m in rep.findings if m.startswith(f"After op {seq} ")), None)
            if first:
                out.append(_q("unrested", qref, first, "Name the fixture or build surface (and place it) "
                              "that the work stands on from this op.", "fixture", fixtures))
    # parts whose insertion path is blocked (ASM-10)
    if d.collisions is not None:
        from .collide import path_question

        for c in d.collisions.clashes:
            if c.kind == "path":
                qref = f"op:{c.op}:{c.a}"
                if waiver_covers_question(d, "path_blocked", qref, shop):
                    continue
                out.append(_q("path_blocked", qref, path_question(d, c),
                              "Answer with the op that fits it instead (before what it hits), or give another "
                              "path: waypoints from where it is staged to its place.", "op",
                              [str(o.seq) for o in ops if o.seq != c.op]))
    # inspection points without a method or limit
    for op in ops:
        for ip in op.inspection:
            if not ip.method or not ip.has_limit():
                miss = " and ".join(x for x, ok in (("method", bool(ip.method)), ("limit", ip.has_limit())) if not ok)
                out.append(_q("inspection_limit", f"ip:{ip.id}", f"Op {op.seq}: '{ip.characteristic}' has no {miss}",
                              "A sign-off needs a method and a limit to judge against.", "limit"))
    # seeds from drafting (guesses, unknown refs)
    for s in seeds or []:
        if s["code"] == "unknown_part":
            out.append(_q("unknown_part", f"op:{s['op']}:{s['ref']}", f"Build step at op {s['op']} names "
                          f"'{s['ref']}', which is not in the MBOM", "Map it to a part number, or ignore it.",
                          "part_number"))
        elif s["code"] == "unclassified":
            names = ", ".join(bom.items[bom.line(x).child].description or bom.line(x).child for x in s["lines"])
            out.append(_q("unclassified", f"asm:{s['asm']}", f"Could not tell where these go in "
                          f"{bom.items[s['asm']].description or s['asm']}: {names}. Drafted with the mechanical "
                          "parts", "Tag them (structure, closure, electrical ...), move them to another op, or "
                          "confirm.", "confirm"))
        elif s["code"] == "sequence_guess":
            out.append(_q("sequence_guess", f"asm:{s['asm']}", f"Build order for "
                          f"{bom.items[s['asm']].description or s['asm']} was proposed (built up from its fixture "
                          "through what touches what; structure, bonded, mechanical, electrical, closure, heavy "
                          "equipment, moving parts): confirm or reorder",
                          "Import a build sequence to replace the guess.", "confirm"))
    return out


def merge_questions(d: AssemblyDraft, fresh: list[AsmQuestion]) -> list[AsmQuestion]:
    """Fresh open questions, with confirm-type answers and agent proposals carried; answered
    questions that no longer arise stay listed as answered (history)."""
    out: list[AsmQuestion] = []
    seen = set()
    for q in fresh:
        dec = d.decisions.get(q.id)
        if dec is not None and (q.answer_kind == "confirm" or dec.value.get("confirm") or dec.value.get("freehand")
                                or dec.value.get("ignore")):
            q.status, q.answer = "answered", dec
        elif q.id in d.proposals:
            q.status, q.proposal = "proposed", d.proposals[q.id]
        out.append(q)
        seen.add(q.id)
    for q in d.questions:
        if q.id not in seen and q.status == "answered":
            out.append(q)
    return out


def answered_question(q: AsmQuestion, dec: Decision) -> AsmQuestion:
    return q.model_copy(update={"status": "answered", "answer": dec, "proposal": None})


# ---------------------------------------------------------------- the whole draft

def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def assign_work_centres(d: AssemblyDraft, shop: ShopConfig | None) -> None:
    for op in d.operations:
        if op.work_center_id and shop and any(w.id == op.work_center_id for w in shop.work_centers):
            continue
        wc, note = resolve_work_center(op.kind, shop)
        op.work_center_id = wc
        op.reasons = [r for r in op.reasons if not r.startswith("no ") or "work centre" not in r]
        if note and wc:
            op.reasons.append(note)


def assign_partners(d: AssemblyDraft) -> None:
    """An op with no partner takes the partner most of its parts name."""
    for op in d.operations:
        if op.partner:
            continue
        votes: dict[str, int] = {}
        for c in op.consumes:
            ln = d.mbom.line(c.line)
            it = d.mbom.items.get(ln.child) if ln else None
            if it is not None and it.partner:
                votes[it.partner] = votes.get(it.partner, 0) + 1
        if votes:
            op.partner = max(sorted(votes), key=lambda k: votes[k])
    # ops with no parts (cure, test) inherit the partner of the op before them
    last = None
    for op in d.ordered_ops():
        if op.partner:
            last = op.partner
        elif last:
            op.partner = last



def _path(spec: dict, orientation: str | None) -> tuple[list[list[float]], str | None]:
    """A place spec's insertion path as world-frame offsets from the final position, staging
    first, ending at the origin. ``approach: {dir, distance_mm}`` (the direction the part moves)
    or ``path: [[x, y, z], ...]``; ``frame: "product"`` turns them by the orientation."""
    pts: list[list[float]] = []
    if spec.get("path"):
        pts = [[float(x) for x in p] for p in spec["path"]]
        if any(len(p) != 3 for p in pts):
            return [], "path waypoints are [x, y, z] in mm"
    elif spec.get("approach"):
        a = spec["approach"]
        v = np.asarray([float(x) for x in a.get("dir", [0, 0, -1])])
        n = float(np.linalg.norm(v))
        if n == 0:
            return [], "approach dir is a non-zero vector"
        dist = float(a.get("distance_mm", 100.0))
        pts = [list(-v / n * dist)]
    else:
        return [], None
    frame = (spec.get("frame") or (spec.get("approach") or {}).get("frame") or "world").lower()
    if frame == "product":
        from .support import normal_orientation, orientation_matrix

        R = orientation_matrix(normal_orientation(orientation) or "upright")
        pts = [list(R @ np.asarray(p)) for p in pts]
    if not pts or any(abs(x) > 1e-9 for x in pts[-1]):
        pts.append([0.0, 0.0, 0.0])
    return [[round(float(x), 3) for x in p] for p in pts], None


def _locate(loc: dict, idx: dict, n: int, ref: str, notes: list[str]):
    from .model import LOCATE_METHODS, Locate

    m = str(loc.get("method", "")).strip().lower()
    if m not in LOCATE_METHODS:
        notes.append(f"step {n} {ref}: locate method {m or '(none)'} is not one of {', '.join(LOCATE_METHODS)}")
    by: list[str] = []
    for r in loc.get("by") or []:
        hits = idx.get(str(r).strip().lower(), [])
        by += hits if hits else [f"fx:{r}"]
    return Locate(method=m, features=str(loc.get("features") or ""), by=by,
                  at_mm=[[float(x) for x in p] for p in (loc.get("at_mm") or [])], text=str(loc.get("text") or ""),
                  datum=loc.get("datum"), distance_mm=loc.get("distance_mm"))


def draft_assembly(asm_id: str, ebom: Bom, shop: ShopConfig | None, bounds: scene_mod.Bounds,
                   steps: list[dict] | None = None, project: str | None = None,
                   declared_mass_kg: float | None = None,
                   declared_cg_mm: tuple[float, float, float] | None = None,
                   placements_source: str = "none", contacts=None) -> tuple[AssemblyDraft, list[dict]]:
    """A new draft: the MBOM starts as a copy of the EBOM. Returns the draft and the question
    seeds (kept by the caller so a refresh can raise them again)."""
    mbom = ebom.model_copy(deep=True)
    notes: list[str] = []
    if steps:
        ops, seeds, notes = ops_from_sequence(mbom, steps, shop, bounds)
        src = "imported"
    else:
        ops, seeds = propose_ops(mbom, shop, bounds, contacts)
        src = "proposed"
    d = AssemblyDraft(id=asm_id, root=ebom.root, revision=ebom.items[ebom.root].revision, project=project,
                      ebom=ebom, mbom=mbom, operations=ops, sequence_source=src,
                      placements_source=placements_source, declared_mass_kg=declared_mass_kg,
                      declared_cg_mm=declared_cg_mm, created_at=now(), notes=notes, contacts=contacts)
    fill_approach(d, bounds)
    assign_work_centres(d, shop)
    assign_partners(d)
    return d, seeds


def refresh(d: AssemblyDraft, shop: ShopConfig | None, bounds: scene_mod.Bounds, seeds: list[dict] | None = None,
            meshes_mass: dict | None = None) -> AssemblyDraft:
    """Recompute what derives from the content: inspection ids and limits, roll-ups, checks and
    questions. Never changes a person's edits."""
    from . import checks as checks_mod
    from . import rollup as rollup_mod

    assign_work_centres(d, shop)
    roll = rollup_mod.rollup(d, shop, bounds)
    complete_inspection(d, (roll.get("mass") or {}).get("kg"))
    d.rollup = roll
    d.checks = checks_mod.run_checks(d, shop)
    d.questions = merge_questions(d, questions(d, shop, seeds))
    return d


# ---------------------------------------------------------------- kits

def kits(d: AssemblyDraft) -> list[dict]:
    """Per op, the pick list: item, qty, unit, location, partner; fixtures to stage."""
    bom = d.mbom
    out = []
    for op in d.ordered_ops():
        rows = []
        for c in op.consumes:
            ln = bom.line(c.line)
            if ln is None:
                continue
            it = bom.items[ln.child]
            rows.append({"line": ln.id, "find": ln.find, "part_number": it.part_number, "revision": it.revision,
                         "description": it.description, "qty": c.qty, "unit": ln.unit, "kind": it.kind,
                         "location": it.location or ("sub-assembly (built at op "
                                                     f"{_built_at(d, it.part_number)})" if it.kind == "assembly"
                                                     else "stores"),
                         "basis": it.consumable_basis if it.kind == "consumable" else None,
                         "mesh": bool(it.mesh)})
        out.append({"seq": op.seq, "title": op.title, "kind": op.kind, "work_center_id": op.work_center_id,
                    "partner": op.partner, "rows": rows,
                    "fixtures": [{"part_number": f, "description": (bom.items.get(f).description
                                                                    if bom.items.get(f) else ""),
                                  "known": f in bom.items} for f in op.fixtures]})
    return out


def _built_at(d: AssemblyDraft, pn: str) -> str:
    seqs = [o.seq for o in d.operations if any(d.mbom.owner(d.mbom.line(c.line)) == pn
                                                for c in o.consumes if d.mbom.line(c.line))]
    return str(max(seqs)) if seqs else "?"
