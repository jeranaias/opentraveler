"""The machine's first pass at an assembly: the routing (from an imported build sequence, or
a proposed order), consumables placed, fixtures, times, inspection points, work centres,
kits and only the questions a person really has to answer.

Proposed order, per built assembly, deepest sub-assembly first: structure (inner before
outer), bonded parts, mechanical parts, electrical / kit-out, test, then closure (skins,
covers) and a final inspection with the weigh-and-CG check on the product.
"""

from __future__ import annotations

import hashlib
import math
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
    """Shop work-centre kinds replace built-ins of the same id (see ASSEMBLY_KINDS)."""
    out = dict(ASSEMBLY_KINDS)
    for k in (shop.work_center_kinds if shop else []):
        out[k.id] = k
    return out


def _wc_partner_affinity(wc, partner: str | None, other_partners: set[str] | None = None) -> int:
    """0 = matches partner/facility, 1 = neutral/shared WC, 2 = belongs to another facility/partner."""
    if not partner or not partner.strip():
        return 0
    p_low = partner.strip().lower()
    p_tokens = [t for t in re.split(r"[^a-z0-9]+", p_low) if len(t) >= 3 and t not in ("partner", "shop", "cell", "the", "and")]
    p_re = re.compile(rf"(?<![a-z0-9]){re.escape(p_low)}(?![a-z0-9])")
    fac = (getattr(wc, "facility", None) or "").strip().lower()
    if fac:
        fac_tokens = set(re.split(r"[^a-z0-9]+", fac))
        if fac == p_low or p_re.search(fac):
            return 0
        if p_tokens and all(t in fac_tokens for t in p_tokens):
            return 0
        return 2
    hay = f"{wc.name} {wc.process_name}".lower()
    hay_tokens = set(re.split(r"[^a-z0-9]+", hay))
    if p_re.search(hay) or (p_tokens and all(t in hay_tokens for t in p_tokens)):
        return 0
    for op_name in other_partners or ():
        o_low = op_name.strip().lower()
        if not o_low or o_low == p_low:
            continue
        o_tokens = [t for t in re.split(r"[^a-z0-9]+", o_low) if len(t) >= 3 and t not in ("partner", "shop", "cell", "the", "and")]
        o_re = re.compile(rf"(?<![a-z0-9]){re.escape(o_low)}(?![a-z0-9])")
        if o_re.search(hay) or (o_tokens and all(t in hay_tokens for t in o_tokens)):
            return 2
    return 1


def _wc_fits_envelope(wc, envelope_mm: tuple[float, float, float] | None) -> bool:
    """True when ``envelope_mm`` fits within ``wc.max_envelope_mm`` (allowing 90-degree bench rotation)."""
    if envelope_mm is None:
        return True
    env_sorted = sorted((float(x) for x in envelope_mm), reverse=True)
    max_sorted = sorted((float(x) for x in wc.max_envelope_mm), reverse=True)
    return all(e <= m + 1e-6 for e, m in zip(env_sorted, max_sorted))


def resolve_work_center(
    kind: str,
    shop: ShopConfig | None,
    *,
    partner: str | None = None,
    envelope_mm: tuple[float, float, float] | None = None,
    other_partners: set[str] | None = None,
) -> tuple[str, str | None]:
    """(work centre id, note); ("", why) when the shop has none for the kind.
    Honors partner/facility affinity and ``max_envelope_mm`` so ops stay in the owning facility
    and never silently misroute onto another shop or an undersized bench."""
    if shop is None:
        return "", f"no shop config: no work centre for {kind}"
    scored = []
    kind_tok = kind.replace("_", " ").lower()
    for i, k in enumerate(FALLBACK.get(kind, (kind,))):
        for idx, w in enumerate(shop.work_centers):
            if w.kind != k:
                continue
            aff = _wc_partner_affinity(w, partner, other_partners)
            fits = _wc_fits_envelope(w, envelope_mm)
            w_txt = f"{w.id} {w.name} {w.process_name}".lower()
            cap_match = (i == 0) or (kind.lower() in w_txt) or (kind_tok in w_txt)
            # Priority within the op kind's valid fallback chain:
            # 1) Never route onto another partner's WC (aff == 2)
            # 2) Respect max_envelope_mm fit (not fits)
            # 3) Require genuine capability match before using a partner's unrelated fallback WC
            #    (e.g. a partner's "bond / assembly bench" matches bond, whereas an inspect scales
            #    bench does not steal a bench assembly op from a neutral Assembly bench)
            # 4) Stay inside the owning partner/facility (aff == 0 beats generic aff == 1)
            # 5) Exact work-center kind before fallback (i)
            scored.append(((aff == 2, not fits, not cap_match, aff, i, idx), i, k, aff, fits, w))
    if scored:
        scored.sort(key=lambda t: t[0])
        _, i, k, aff, fits, wc = scored[0]
        notes: list[str] = []
        if i > 0 and not (aff == 0 and (kind.lower() in f"{wc.id} {wc.name}".lower())):
            notes.append(f"no {kind} work centre in the shop; drafted at {wc.id} ({wc.name})")
        if not fits and envelope_mm is not None:
            e_txt = " x ".join(f"{x:.0f}" for x in sorted(envelope_mm, reverse=True))
            m_txt = " x ".join(f"{x:.0f}" for x in sorted(wc.max_envelope_mm, reverse=True))
            notes.append(f"assembly envelope ({e_txt} mm) exceeds {wc.id} max_envelope_mm ({m_txt} mm)")
        if aff == 2 and partner:
            notes.append(f"no {partner} {k} work centre; routed to {wc.id} ({wc.name})")
        return wc.id, ("; ".join(notes) if notes else None)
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

def apply_times(
    op: AsmOp,
    bom: Bom,
    kinds: dict[str, WorkCenterKind],
    keep: bool = False,
    explicit: set[str] | None = None,
) -> None:
    """Fill fit time per piece, fixed time and setup from the kind's time model. ``keep``: leave
    values the sequence or a person set."""
    exp = explicit or set()
    k = kinds.get(op.kind) or ASSEMBLY_KINDS["bench"]
    per = k.rate if k.time_model == "per_count" else 0.0
    if not keep or ("fit_min_per_part" not in exp and op.fit_min_per_part == 0.0):
        op.fit_min_per_part = per
    if not keep or ("fixed_min" not in exp and op.fixed_min == 0.0):
        if op.kind == "cure":
            if op.unattended_cure_min == 0.0:
                op.fixed_min = max(op.fixed_min, cure_time(op, bom) or 0.0)
        else:
            op.fixed_min = k.base_min
    if not keep or ("setup_min" not in exp and op.setup_min == 0.0):
        op.setup_min = k.setup_min
    if not keep or ("labour_share" not in exp and op.labour_share == 1.0):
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


def _approach(bom: Bom, bounds: scene_mod.Bounds, lid: str, size: float,
              *, boxes: dict | None = None) -> list[float]:
    """Explode offset for a line: out from its parent's centre (up when it sits at the centre)."""
    boxes = boxes if boxes is not None else scene_mod.line_boxes(bom, bounds)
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
    lboxes = scene_mod.line_boxes(bom, bounds)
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
                op.approach = {x: _approach(bom, bounds, x, size, boxes=lboxes) for x in chunk}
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
    lboxes = scene_mod.line_boxes(d.mbom, bounds)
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
                op.approach[c.line] = _approach(d.mbom, bounds, c.line, size, boxes=lboxes)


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


def _fixture_index(bom: Bom) -> dict[str, str]:
    """ref (part number or description, lower case) -> fixture part number for defined fixtures."""
    out: dict[str, str] = {}
    for pn, it in bom.items.items():
        if it.kind != "fixture":
            continue
        out[pn.strip().lower()] = pn
        if it.description and it.description.strip():
            out.setdefault(it.description.strip().lower(), pn)
    return out


def _parse_nonneg_minutes(
    raw: object,
    field_name: str,
    step_no: int,
    seq: int,
    notes: list[str],
    seeds: list[dict],
) -> float | None:
    if isinstance(raw, bool):
        notes.append(f"step {step_no}: invalid {field_name}={raw!r} (expected non-negative number)")
        seeds.append({"code": "invalid_step_time", "op": seq, "ref": f"op:{seq}:{field_name}"})
        return None
    try:
        val = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        notes.append(f"step {step_no}: invalid {field_name}={raw!r} (expected non-negative number)")
        seeds.append({"code": "invalid_step_time", "op": seq, "ref": f"op:{seq}:{field_name}"})
        return None
    if not math.isfinite(val) or val < 0:
        notes.append(f"step {step_no}: negative/non-finite {field_name}={raw!r}; ignored")
        seeds.append({"code": "invalid_step_time", "op": seq, "ref": f"op:{seq}:{field_name}"})
        return None
    return val


def _step_contexts(bom: Bom, steps: list[dict], idx: dict[str, list[str]]) -> list[str]:
    """Pre-resolve sub-assembly owner per step (mirroring support.op_owners) so orientation
    tracking stays isolated per sub-assembly."""
    from .bom_io import FABRICATION_KINDS, STEP_KINDS
    from .support import op_owners

    probe_ops: list[AsmOp] = []
    seq = 10
    step_to_seq: list[int | None] = []
    for s in steps:
        if not isinstance(s, dict):
            step_to_seq.append(None)
            continue
        skind = str(s.get("kind", "place")).strip().lower()
        if skind in FABRICATION_KINDS:
            step_to_seq.append(None)
            continue
        kind = s.get("work_center_kind") or STEP_KINDS.get(skind, "bench")
        consumes: list[Consume] = []
        for ref in s.get("parts") or []:
            cands = idx.get(str(ref).strip().lower(), [])
            if cands:
                consumes.append(Consume(line=cands[0], qty=1.0))
        probe_ops.append(AsmOp(
            seq=seq,
            title=str(s.get("title") or "").strip(),
            kind=kind,
            consumes=consumes,
            fixtures=[str(f) for f in s.get("fixtures", [])],
            assembly=str(s.get("assembly") or "").strip(),
        ))
        step_to_seq.append(seq)
        seq += 10
    probe = AssemblyDraft(id="probe", root=bom.root, ebom=bom, mbom=bom, operations=probe_ops)
    owners = op_owners(probe)
    return [owners.get(sq, bom.root) if sq is not None else bom.root for sq in step_to_seq]


def ops_from_sequence(bom: Bom, steps: list[dict], shop: ShopConfig | None,
                      bounds: scene_mod.Bounds) -> tuple[list[AsmOp], list[dict], list[str]]:
    """Ops from the build steps, in order. Returns (ops, question seeds, notes)."""
    from .bom_io import FABRICATION_KINDS, STEP_KINDS

    kinds = asm_kinds(shop)
    idx = _ref_index(bom)
    fx_idx = _fixture_index(bom)
    step_ctxs = _step_contexts(bom, steps, idx)
    used: dict[str, float] = {}
    pb = scene_mod.product_box(bom, bounds)
    size = float(np.max(pb[1] - pb[0])) if pb is not None else 1000.0
    ops: list[AsmOp] = []
    seeds: list[dict] = []
    notes: list[str] = []
    seq = 10
    orient_by_asm: dict[str, str] = {}
    for step_i, s in enumerate(steps):
        n = step_i + 1
        if not isinstance(s, dict):
            notes.append(f"step {n}: expected sequence step object, got {type(s).__name__}; skipped")
            continue
        title = str(s.get("title") or f"Step {n}").strip() or f"Step {n}"
        skind = str(s.get("kind", "place")).strip().lower()
        if skind in FABRICATION_KINDS:
            notes.append(f"step {n} '{title}' is part fabrication; it stays in the parts' own routings")
            continue
        ctx = step_ctxs[step_i]
        kind = s.get("work_center_kind") or STEP_KINDS.get(skind, "bench")
        raw_callouts = s.get("callouts")
        callouts = [str(c) for c in raw_callouts] if isinstance(raw_callouts, (list, tuple)) else []
        op = AsmOp(seq=seq, title=title, text=str(s.get("text") or s.get("sub") or "").strip(),
                   kind=kind, partner=s.get("partner") or s.get("who"), source="sequence",
                   assembly=str(s.get("assembly") or "").strip(),
                   callouts=callouts)
        raw_qtys = s.get("qty")
        qtys = {str(k).strip().lower(): v for k, v in raw_qtys.items()} if isinstance(raw_qtys, dict) else {}
        raw_app = s.get("approach")
        app = {str(k).strip().lower(): v for k, v in raw_app.items()} if isinstance(raw_app, dict) else {}
        lines_of: dict[str, list[str]] = {}
        raw_parts = s.get("parts") or []
        if not isinstance(raw_parts, (list, tuple)):
            raw_parts = [raw_parts]
        for raw_ref in raw_parts:
            ref = str(raw_ref).strip()
            ref_key = ref.lower()
            if not ref_key:
                continue
            cands = idx.get(ref_key, [])
            if not cands:
                seeds.append({"code": "unknown_part", "op": seq, "ref": ref})
                continue
            want_raw = qtys.get(ref_key)
            want: float | None = None
            if want_raw is not None:
                try:
                    want_val = float(want_raw)
                except (TypeError, ValueError):
                    notes.append(f"step {n} {ref}: invalid qty {want_raw!r}; ignored")
                    want_val = math.nan
                if math.isfinite(want_val) and want_val > 0.0:
                    want = want_val
                elif want_raw is not None and not math.isnan(want_val):
                    notes.append(f"step {n} {ref}: non-positive qty {want_raw!r}; ignored")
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
                q = min(left, want) if want is not None else left
                op.consumes.append(Consume(line=lid, qty=q))
                lines_of.setdefault(ref_key, []).append(lid)
                used[lid] = used.get(lid, 0.0) + q
                vec = app.get(ref_key)
                if vec is not None:
                    app_units = str(s.get("approach_units") or "").strip().lower()
                    if isinstance(vec, dict):
                        app_units = str(vec.get("units") or app_units).strip().lower()
                        vec = vec.get("vector")
                    if vec is None or (isinstance(vec, (list, tuple)) and len(vec) == 0):
                        pass
                    else:
                        try:
                            v = [float(x) for x in vec]
                        except (TypeError, ValueError):
                            v = []
                        if len(v) == 3 and all(math.isfinite(x) for x in v):
                            if app_units == "mm":
                                op.approach[lid] = v
                            elif app_units == "normalized" or (not app_units and max(abs(x) for x in v) <= 2):
                                op.approach[lid] = [round(x * size, 1) for x in v]
                            else:
                                op.approach[lid] = v
                        else:
                            notes.append(f"step {n} {ref}: invalid approach vector {vec!r}; ignored")
                took = True
                if want is not None and used[lid] >= want:
                    break
            if not took:
                # every line of this ref is already in: this step works on it again (bend, trim, rig)
                op.works_on += [x for x in cands if x not in op.works_on]
        for f in s.get("fixtures", []):
            fs = str(f).strip()
            op.fixtures.append(fs)
            if fs.lower() not in fx_idx and fs not in bom.items:
                notes.append(f"step {n}: fixture '{fs}' is not defined in the BOM")
                seeds.append({"code": "unknown_fixture", "op": seq, "ref": fs})
        if s.get("fixtures_after_insert"):
            after_fx: list[str] = []
            for f in s.get("fixtures_after_insert") or []:
                fs = str(f).strip()
                after_fx.append(fs)
                if fs.lower() not in fx_idx and fs not in bom.items:
                    notes.append(f"step {n}: fixtures_after_insert '{fs}' is not defined in the BOM")
                    seeds.append({"code": "unknown_fixture", "op": seq, "ref": fs})
            op.fixtures_after_insert = tuple(after_fx)
        explicit_times: set[str] = set()
        for k in ("fit_min_per_part", "fixed_min", "setup_min", "unattended_cure_min"):
            if s.get(k) is not None:
                v = _parse_nonneg_minutes(s[k], k, n, seq, notes, seeds)
                if v is not None:
                    setattr(op, k, v)
                    explicit_times.add(k)
        if s.get("cure_min") is not None:
            cm = _parse_nonneg_minutes(s["cure_min"], "cure_min", n, seq, notes, seeds)
            if cm is not None and cm > 0:
                op.unattended_cure_min = max(op.unattended_cure_min, cm)
                if not any(c.lower().startswith("cure ") for c in op.callouts):
                    op.callouts.append(f"Cure {cm:g} min")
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
                if op.orientation:
                    orient_by_asm[ctx] = op.orientation
            except ValueError as e:
                notes.append(f"step {n}: {e}; kept the previous orientation")
        if kind == "flip" and not op.orientation:
            notes.append(f"step {n} '{op.title}' turns the work but names no orientation")
        # parts the step says are held (clamped, taped) until fixed: their lines in this op
        mine = {c.line for c in op.consumes}
        op.held = [x for ref in (s.get("held") or []) for x in idx.get(str(ref).strip().lower(), []) if x in mine]
        # parts formed/wrapped/laid-up in place (flat wrap skins, wet-laid plies)
        fip_raw = s.get("formed_in_place") or []
        if fip_raw is True:
            op.formed_in_place = [c.line for c in op.consumes]
        elif isinstance(fip_raw, (list, tuple)):
            op.formed_in_place = [x for ref in fip_raw for x in idx.get(str(ref).strip().lower(), []) if x in mine]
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
        orient_ctx = orient_by_asm.get(ctx)
        for ref, spec in place.items():
            ref_key = str(ref).strip().lower()
            lids = lines_of.get(ref_key) or [x for x in idx.get(ref_key, []) if x in mine]
            if not lids:
                notes.append(f"step {n}: place names {ref}, which this step does not add")
                continue
            # one spec for every line of the ref, or a list: one per line, in BOM order
            specs = spec if isinstance(spec, list) else [spec] * len(lids)
            if len(specs) != len(lids):
                notes.append(f"step {n} {ref}: {len(specs)} place specs for {len(lids)} lines; matched in order")
            for lid, sp in zip(lids, specs):
                if not isinstance(sp, dict):
                    notes.append(f"step {n} {ref}: place entry must be an object, got {type(sp).__name__}")
                    continue
                path, why = _path(sp, orient_ctx)
                if why:
                    notes.append(f"step {n} {ref}: {why}")
                if path:
                    op.paths[lid] = path
                if sp.get("formed_in_place") and lid not in op.formed_in_place:
                    op.formed_in_place.append(lid)
                if sp.get("locate") is not None:
                    if isinstance(sp["locate"], dict):
                        op.locate[lid] = _locate(sp["locate"], idx, n, str(ref), notes, fx_idx=fx_idx,
                                                 seeds=seeds, seq=seq)
                    else:
                        notes.append(f"step {n} {ref}: locate must be an object")
            first_spec = specs[0] if specs and isinstance(specs[0], dict) else {}
            lead = first_spec.get("with")
            if lead:
                lead_key = str(lead).strip().lower()
                leads = lines_of.get(lead_key) or [x for x in idx.get(lead_key, []) if x in mine]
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
        apply_times(op, bom, kinds, keep=True, explicit=explicit_times)
        ops.append(op)
        seq += 10
    # Unassigned consumables: do NOT silently dump into an arbitrary op; emit explicit diagnostic
    unassigned_ids: list[str] = []
    for ln in bom.consumable_lines():
        it = bom.items[ln.child]
        if it.kind != "consumable" or used.get(ln.id, 0.0) > 1e-9:
            continue
        unassigned_ids.append(it.part_number)
        seeds.append({"code": "unassigned_consumable", "line": ln.id, "part_number": it.part_number,
                      "asm": bom.owner(ln)})
    if unassigned_ids:
        notes.append("unassigned consumable(s) not referenced by any step: " + ", ".join(unassigned_ids))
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
        used_ids = {ip.id for ip in op.inspection if (ip.id or "").strip()}
        for ip in op.inspection:
            if (ip.id or "").strip():
                continue
            digest = hashlib.sha1(f"{op.seq}:{ip.kind}:{ip.characteristic}".encode("utf-8")).hexdigest()[:6]
            cand = f"IP{op.seq:03d}-{digest}"
            n_dup = 2
            while cand in used_ids:
                cand = f"IP{op.seq:03d}-{digest}-{n_dup}"
                n_dup += 1
            ip.id = cand
            used_ids.add(cand)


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
        if op.kind != "cure" or (op.fixed_min + op.unattended_cure_min) > 0:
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
            if it.kind == "consumable":
                out.append(_q("unassigned_consumable", f"line:{ln.id}",
                              f"Consumable {it.part_number} ({it.description or it.part_number}, {ln.qty:g} {ln.unit} "
                              f"on {ln.parent}) is not assigned to any op",
                              "Assign this consumable to the operation(s) that use it, or remove it from the MBOM "
                              "with a reason.", "op", [str(o.seq) for o in ops]))
            else:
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
    # physical feasibility / threading violations (ASM-13)
    if d.feasibility is not None:
        for ff in d.feasibility.findings:
            qref = f"op:{ff.op}:{ff.a}"
            if waiver_covers_question(d, "feasibility_blocked", qref, shop):
                continue
            out.append(_q("feasibility_blocked", qref, ff.detail,
                          "Reorder the step before the obstructing end-part, split/open the enclosing part, "
                          "or provide an unobstructed axial insertion path from beyond an open end.", "op",
                          [str(o.seq) for o in ops if o.seq != ff.op]))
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
        elif s["code"] == "unknown_fixture":
            out.append(_q("unknown_fixture", f"op:{s['op']}:{s['ref']}", f"Build step at op {s['op']} references "
                          f"undefined fixture '{s['ref']}' (not a fixture item in the MBOM)",
                          "Map it to an existing fixture item in the MBOM or add the fixture item.", "fixture",
                          fixtures))
        elif s["code"] == "unclassified":
            resolved_names: list[str] = []
            for x in s.get("lines") or ():
                ln = bom.line(x)
                it = bom.items.get(ln.child) if ln else None
                if it is not None:
                    resolved_names.append(it.description or ln.child)
                else:
                    resolved_names.append(str(x))
            if not resolved_names:
                continue
            names = ", ".join(resolved_names)
            asm_pn = s.get("asm", "")
            asm_it = bom.items.get(asm_pn)
            asm_label = (asm_it.description if asm_it else None) or asm_pn
            out.append(_q("unclassified", f"asm:{asm_pn}", f"Could not tell where these go in "
                          f"{asm_label}: {names}. Drafted with the mechanical "
                          "parts", "Tag them (structure, closure, electrical ...), move them to another op, or "
                          "confirm.", "confirm"))
        elif s["code"] == "sequence_guess":
            asm_pn = s.get("asm", "")
            asm_it = bom.items.get(asm_pn)
            asm_label = (asm_it.description if asm_it else None) or asm_pn
            out.append(_q("sequence_guess", f"asm:{asm_pn}", f"Build order for "
                          f"{asm_label} was proposed (built up from its fixture "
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


def _assembly_envelopes(d: AssemblyDraft, bounds: scene_mod.Bounds | None) -> dict[str, tuple[float, float, float]]:
    """Built assembly PN -> (dx, dy, dz) bounding box in mm from placed item meshes."""
    if not bounds:
        return {}
    by_asm: dict[str, list[tuple[np.ndarray, np.ndarray]]] = {}
    for inst in scene_mod.instances(d.mbom):
        wb = scene_mod.world_box(inst, bounds)
        if wb is None:
            continue
        for anc in inst.path:
            by_asm.setdefault(anc, []).append(wb)
    out: dict[str, tuple[float, float, float]] = {}
    for asm, bs in by_asm.items():
        lo = np.min([b[0] for b in bs], axis=0)
        hi = np.max([b[1] for b in bs], axis=0)
        sz = hi - lo
        out[asm] = (float(sz[0]), float(sz[1]), float(sz[2]))
    return out


def assign_work_centres(d: AssemblyDraft, shop: ShopConfig | None, bounds: scene_mod.Bounds | None = None) -> None:
    from .support import op_owners

    owners = op_owners(d)
    envs = _assembly_envelopes(d, bounds)
    all_partners = {o.partner for o in d.operations if o.partner}
    for op in d.operations:
        if op.work_center_id and (shop is None or any(w.id == op.work_center_id for w in shop.work_centers)):
            continue
        ctx = owners.get(op.seq, d.root)
        others = {p for p in all_partners if p != op.partner}
        wc, note = resolve_work_center(
            op.kind, shop, partner=op.partner, envelope_mm=envs.get(ctx), other_partners=others,
        )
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



def _valid_vec3(p: object) -> list[float] | None:
    if not isinstance(p, (list, tuple)) or len(p) != 3:
        return None
    try:
        vals = [float(x) for x in p]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in vals):
        return None
    return vals


def _path(spec: object, orientation: str | None) -> tuple[list[list[float]], str | None]:
    """A place spec's insertion path as world-frame offsets from the final position, staging
    first, ending at the origin. ``approach: {dir, distance_mm}`` (the direction the part moves)
    or ``path: [[x, y, z], ...]``; ``frame: "product"`` turns them by the orientation."""
    if not isinstance(spec, dict):
        return [], f"place entry must be an object, got {type(spec).__name__}"
    pts: list[list[float]] = []
    if spec.get("path") is not None:
        raw_path = spec.get("path")
        if not isinstance(raw_path, (list, tuple)):
            return [], "path waypoints must be a list of [x, y, z] in mm"
        for p in raw_path:
            vec = _valid_vec3(p)
            if vec is None:
                return [], "path waypoints are [x, y, z] finite numbers in mm"
            pts.append(vec)
        if not pts:
            return [], None
    elif spec.get("approach") is not None:
        a = spec["approach"]
        if not isinstance(a, dict):
            return [], "approach specification must be an object"
        raw_dir = a.get("dir", [0, 0, -1])
        dvec = _valid_vec3(raw_dir)
        if dvec is None:
            return [], "approach dir must be [x, y, z] finite numbers"
        v = np.asarray(dvec, dtype=float)
        n = float(np.linalg.norm(v))
        if n == 0:
            return [], "approach dir is a non-zero vector"
        try:
            dist = float(a.get("distance_mm", 100.0))
        except (TypeError, ValueError):
            return [], "approach distance_mm must be numeric"
        if not math.isfinite(dist):
            return [], "approach distance_mm must be finite"
        pts = [list(-v / n * dist)]
    else:
        return [], None
    app_dict = spec.get("approach") if isinstance(spec.get("approach"), dict) else {}
    frame = str(spec.get("frame") or app_dict.get("frame") or "world").lower()
    if frame == "product":
        from .support import normal_orientation, orientation_matrix

        R = orientation_matrix(normal_orientation(orientation) or "upright")
        pts = [list(R @ np.asarray(p)) for p in pts]
    if not pts or any(abs(x) > 1e-9 for x in pts[-1]):
        pts.append([0.0, 0.0, 0.0])
    return [[round(float(x), 3) for x in p] for p in pts], None


def _locate(
    loc: dict,
    idx: dict,
    n: int,
    ref: str,
    notes: list[str],
    *,
    fx_idx: dict[str, str] | None = None,
    seeds: list[dict] | None = None,
    seq: int | None = None,
):
    from .model import LOCATE_METHODS, Locate

    if not isinstance(loc, dict):
        notes.append(f"step {n} {ref}: locate specification must be an object")
        return Locate(method="mark", features="")
    m = str(loc.get("method", "")).strip().lower()
    if m not in LOCATE_METHODS:
        notes.append(f"step {n} {ref}: locate method {m or '(none)'} is not one of {', '.join(LOCATE_METHODS)}")
    by: list[str] = []
    raw_by = loc.get("by") or []
    if not isinstance(raw_by, (list, tuple)):
        raw_by = [raw_by]
    for r in raw_by:
        raw = str(r).strip()
        if not raw:
            continue
        hits = idx.get(raw.lower(), [])
        if hits:
            by += hits
            continue
        key = raw[3:].strip().lower() if raw.lower().startswith("fx:") else raw.lower()
        if fx_idx is not None:
            if key in fx_idx:
                by.append(f"fx:{fx_idx[key]}")
            else:
                notes.append(f"step {n} {ref}: locate.by references unknown fixture/part '{raw}'")
                if seeds is not None:
                    seeds.append({"code": "unknown_fixture", "op": seq or (n * 10), "ref": raw, "line_ref": ref})
        else:
            # legacy caller without fixture index: keep explicit fx: prefix only when already tagged
            if raw.lower().startswith("fx:"):
                by.append(raw)
            else:
                notes.append(f"step {n} {ref}: locate.by references unknown fixture/part '{raw}'")
    at_mm: list[list[float]] = []
    raw_at = loc.get("at_mm")
    if isinstance(raw_at, (list, tuple)):
        for p in raw_at:
            vec = _valid_vec3(p)
            if vec is None:
                notes.append(f"step {n} {ref}: invalid locate.at_mm coordinate {p!r}; skipped")
            else:
                at_mm.append(vec)
    elif raw_at is not None:
        notes.append(f"step {n} {ref}: locate.at_mm must be a list of [x, y, z] coordinates")
    return Locate(method=m, features=str(loc.get("features") or ""), by=by,
                  at_mm=at_mm, text=str(loc.get("text") or ""),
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
    assign_partners(d)
    assign_work_centres(d, shop, bounds)
    return d, seeds


def refresh(d: AssemblyDraft, shop: ShopConfig | None, bounds: scene_mod.Bounds, seeds: list[dict] | None = None,
            meshes_mass: dict | None = None) -> AssemblyDraft:
    """Recompute what derives from the content: inspection ids and limits, roll-ups, checks and
    questions. Never changes a person's edits."""
    from . import checks as checks_mod
    from . import rollup as rollup_mod

    assign_partners(d)
    assign_work_centres(d, shop, bounds)
    roll = rollup_mod.rollup(d, shop, bounds)
    complete_inspection(d, (roll.get("mass") or {}).get("kg"))
    d.rollup = roll
    d.checks = checks_mod.run_checks(d, shop)
    d.questions = merge_questions(d, questions(d, shop, seeds))
    return d


# ---------------------------------------------------------------- kits

def _fx_entry(bom: Bom, pn: str) -> dict:
    it = bom.items.get(pn)
    return {"part_number": pn, "description": (it.description if it else ""), "known": it is not None}


def kits(d: AssemblyDraft) -> list[dict]:
    """Per op, the pick list: item, qty, unit, location, partner; active fixtures plus delta
    fixture picks (``fixtures_stage``, ``fixtures_return``, ``fixtures_carried``)."""
    from .support import op_owners

    bom = d.mbom
    owners = op_owners(d)
    ordered = d.ordered_ops()
    last_seq_by_ctx: dict[str, int] = {}
    for op in ordered:
        ctx = owners.get(op.seq, bom.root)
        last_seq_by_ctx[ctx] = max(last_seq_by_ctx.get(ctx, -1), op.seq)

    active_by_ctx: dict[str, list[str]] = {}
    out = []
    for op in ordered:
        ctx = owners.get(op.seq, bom.root)
        rows = []
        for c in op.consumes:
            ln = bom.line(c.line)
            if ln is None:
                continue
            it = bom.items.get(ln.child)
            if it is None:
                continue
            rows.append({"line": ln.id, "find": ln.find, "part_number": it.part_number, "revision": it.revision,
                         "description": it.description, "qty": c.qty, "unit": ln.unit, "kind": it.kind,
                         "location": it.location or ("sub-assembly (built at op "
                                                     f"{_built_at(d, it.part_number, owners)})"
                                                     if it.kind == "assembly" else "stores"),
                         "basis": it.consumable_basis if it.kind == "consumable" else None,
                         "mesh": bool(it.mesh)})
        prev = active_by_ctx.get(ctx, [])
        listed = list(dict.fromkeys(list(op.fixtures) + list(op.fixtures_after_insert)))
        cur = listed if listed else list(prev)
        inherited = bool(cur and not listed)
        stage = [f for f in cur if f not in prev]
        returned = [f for f in prev if f not in cur]
        carried = [f for f in cur if f in prev]
        active_by_ctx[ctx] = cur
        # At the final op of a sub-assembly, return non-surface jigs still on the bench
        if op.seq == last_seq_by_ctx.get(ctx):
            for f in cur:
                it = bom.items.get(f)
                is_surf = it is not None and any(t.lower() == "surface" for t in it.tags)
                if not is_surf and f not in returned:
                    returned.append(f)
        out.append({
            "seq": op.seq, "title": op.title, "kind": op.kind, "work_center_id": op.work_center_id,
            "partner": op.partner, "assembly": ctx, "rows": rows,
            "fixtures": [_fx_entry(bom, f) for f in cur],
            "fixtures_inherited": inherited,
            "fixtures_stage": [_fx_entry(bom, f) for f in stage],
            "fixtures_return": [_fx_entry(bom, f) for f in returned],
            "fixtures_carried": [_fx_entry(bom, f) for f in carried],
        })
    return out


def _built_at(d: AssemblyDraft, pn: str, owners: dict[int, str] | None = None) -> str:
    from .support import op_owners

    own = owners if owners is not None else op_owners(d)
    seqs = [o.seq for o in d.ordered_ops() if own.get(o.seq) == pn]
    return str(max(seqs)) if seqs else "?"
