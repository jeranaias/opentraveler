"""Inspection plans for the families: the dimensional plan the machined parts get (from
the family geometry), adjusted for how the part is made, plus the family's own checks;
and the receiving-inspection plan of a bought item.

DXF-controlled outline (``PartInput.dxf_controlled``): the in-plane outline is the cut
file's. Its dimensions are reference values on the sheet (no plan row, no balloon, no
"not a round design value" question: a lofted outline has no round design values);
overall size, holes, slots and thickness stay toleranced and inspected.
"""

from __future__ import annotations

import re

from mfgr.model import (Characteristic, Confidence, Drawing, InspectionPlan, Measure, Operation, PartGeometry,
                        PartInput, Routing, SamplingRule, ShopConfig)
from mfgr.model import FeatureKind as K

from . import catalogue
from .geometry import HOLE_KINDS
from .routing import wall_thickness

#: the outline of a DXF-controlled part: rows on these features are reference only
OUTLINE_KINDS = {K.outer_profile, K.fillet, K.chamfer, K.step, K.pocket, K.planar_face}
KEEP_KINDS = HOLE_KINDS | {K.slot}
ROUND_VALUE = "is not a round design value"
DEFAULT_RECEIVING_CHECKS = ["Certificate of conformance or datasheet matches the order"]


def _ready(score: float = 0.95) -> Confidence:
    return Confidence(score=score, ready=True, reasons=[])


def _row(cid: str, description: str, *, nominal: float = 0.0, plus: float = 0.0, minus: float = 0.0,
         unit: str = "ea", gauge: str = "visual", seq: int | None = None, what: str = "attribute",
         quantity: str = "count", critical: bool = False, label: str | None = None) -> Characteristic:
    return Characteristic(id=cid, description=description, nominal=nominal, plus=plus, minus=minus, unit=unit,  # type: ignore[arg-type]
                          gauge=gauge, sampling=SamplingRule(kind="all" if critical else "first_last"),
                          operation_seq=seq, critical=critical, confidence=_ready(), source="engineer",
                          kind="note", label=label or description,
                          measure=Measure(quantity=quantity, what=what))  # type: ignore[arg-type]


def _renumber(plan: InspectionPlan, routing: Routing) -> InspectionPlan:
    """Ids C001.. in order again after rows were dropped or added, and the routing's links
    rebuilt from them."""
    from mfgr.inspection.plan import _link_routing

    chars = []
    for i, c in enumerate(plan.characteristics, start=1):
        chars.append(c.model_copy(update={"id": f"C{i:03d}"}))
    for op in routing.operations:
        op.inspection_characteristic_ids = []
    _link_routing(routing, chars)
    return plan.model_copy(update={"characteristics": chars})


NO_OP = "no operation in the routing makes"


def _without(c: Characteristic, words: str) -> Characteristic:
    rs = [r for r in c.confidence.reasons if words not in r]
    if len(rs) == len(c.confidence.reasons):
        return c
    return c.model_copy(update={"confidence": Confidence(score=0.95 if not rs else c.confidence.score, ready=not rs,
                                                         reasons=rs, estimates=c.confidence.estimates)})


def _outline_row(c: Characteristic, feats: dict) -> bool:
    fids = c.feature_ids or ([c.feature_id] if c.feature_id else [])
    if not fids:
        return False
    kinds = {feats[f].kind for f in fids if f in feats}
    return bool(kinds) and kinds <= OUTLINE_KINDS


def _in_plane_overall(c: Characteristic, thin_axis: str) -> bool:
    m = c.measure
    return bool(m and m.what == "overall" and isinstance(m.direction, str) and m.direction != thin_axis)


def dxf_outline(plan: InspectionPlan, geo: PartGeometry, part: PartInput) -> InspectionPlan:
    """Drop the outline's rows (they are reference on the sheet) and clear the round-value
    question on the in-plane overall sizes, whose values the cut file sets."""
    feats = {f.id: f for f in geo.features}
    s = geo.bbox.size
    thin = "xyz"[min(range(3), key=lambda k: s[k])]
    keep = []
    for c in plan.characteristics:
        if _outline_row(c, feats):
            continue
        # the cut file is the print: its values are the design values, round or not (a lofted
        # rib's slot sits where the spar crosses it). Thickness is the sheet's, checked apart.
        if not (c.measure and c.measure.what == "overall" and c.measure.direction == thin):
            c = _without(c, ROUND_VALUE)
        keep.append(c)
    notes = list(plan.notes) + [f"OUTLINE PER DXF: the in-plane outline is controlled by "
                                f"{part.dxf_file or 'the DXF cut file'}; its dimensions are reference. Overall size, "
                                "holes and thickness are inspected"]
    return plan.model_copy(update={"characteristics": keep, "notes": notes})


def _panel_thickness_rows(chars: list[Characteristic], geo: PartGeometry, chk) -> list[Characteristic]:
    s = geo.bbox.size
    t = min(s)
    thin = "xyz"[min(range(3), key=lambda k: s[k])]
    out, seen = [], False
    for c in chars:
        m = c.measure
        is_t = (m is not None and m.quantity == "size" and abs(c.nominal - t) <= 0.02 and not
                (set(m.feature_ids) & {f.id for f in geo.features if f.kind in HOLE_KINDS})
                and (m.what in ("length", "thickness") or (m.what == "overall" and m.direction in (thin, "axial", None))))
        if not is_t:
            out.append(c)
            continue
        if seen:
            continue  # the same thickness again
        seen = True
        out.append(c.model_copy(update={"label": f"Panel thickness {c.nominal:g} ({chk.points or 1} points)",
                                        "gauge": chk.gauge}))
    return out


TOOL_SIZE_MATCH = 0.001  # cross sizes within 0.1 % of each other are one diameter


def _tool_sizes(chars: list[Characteristic], geo: PartGeometry, family: str) -> list[Characteristic]:
    """A moulded or wound part's overall sizes are the mould's or the mandrel's: inspected,
    but not a "round design value" question. Two equal cross sizes (a round section read
    along two axes) are one row: the diameter."""
    out: list[Characteristic] = []
    s = geo.bbox.size
    long_ax = "xyz"[max(range(3), key=lambda k: s[k])]
    for c in chars:
        m = c.measure
        if not (m and m.what == "overall"):
            out.append(c)
            continue
        c = _without(c, ROUND_VALUE)
        twin = next((o for o in out if o.measure and o.measure.what == "overall"
                     and o.measure.direction != m.direction and m.direction != long_ax
                     and o.measure.direction != long_ax
                     and abs(o.nominal - c.nominal) <= TOOL_SIZE_MATCH * max(c.nominal, 1.0)), None)
        if twin is not None:
            i = out.index(twin)
            what = "Outside diameter" if family == "wound_tube" else "Overall size"
            both = f"{twin.measure.direction}/{m.direction}".upper()
            out[i] = twin.model_copy(update={"label": f"{what} {twin.nominal:g} ({both})"})
            continue
        out.append(c)
    return out


def _one_round_size(chars: list[Characteristic], geo: PartGeometry) -> list[Characteristic]:
    """A round panel (a bulkhead disc) has equal in-plane overall sizes: one row, its
    diameter across the outline, not two rows on one surface."""
    s = geo.bbox.size
    thin = "xyz"[min(range(3), key=lambda k: s[k])]
    out: list[Characteristic] = []
    for c in chars:
        m = c.measure
        if m and m.what == "overall" and m.direction not in (thin, None):
            twin = next((o for o in out if o.measure and o.measure.what == "overall"
                         and o.measure.direction not in (thin, None, m.direction)
                         and abs(o.nominal - c.nominal) <= TOOL_SIZE_MATCH * max(c.nominal, 1.0)), None)
            if twin is not None:
                i = out.index(twin)
                out[i] = twin.model_copy(update={"label": f"Overall size {twin.nominal:g} "
                                                          f"({twin.measure.direction}/{m.direction})".upper()
                                         .replace("OVERALL SIZE", "Overall size")})
                continue
        out.append(c)
    return out


def outline_note(part: PartInput) -> str:
    return (f"OUTLINE PER DXF FILE {part.dxf_file or (part.part_number + '.DXF')}; OUTLINE DIMENSIONS ARE "
            "REFERENCE")


def _mass_tol(shop: ShopConfig | None) -> float:
    return (shop.receiving_mass_tol_pct if shop is not None else 5.0) / 100.0


def draft_family_plan(part: PartInput, geo: PartGeometry, routing: Routing, family: str,
                      shop: ShopConfig | None) -> InspectionPlan:
    from mfgr.inspection import draft_plan

    plan = draft_plan(part, geo, routing)
    if any(q.startswith("No work center for") for q in routing.questions):
        # the step that makes the features has no work center yet: that one question is the
        # decision (answered on the Shop page), not a flag on every row it would make
        plan = plan.model_copy(update={"characteristics": [_without(c, NO_OP) for c in plan.characteristics]})
    if part.dxf_controlled:
        plan = dxf_outline(plan, geo, part)
    fam = catalogue(shop).get(family)
    last = max((o.seq for o in routing.operations if o.feature_ids), default=None)
    insp = next((o.seq for o in routing.operations if "inspect" in o.description.lower()), last)
    extra: list[Characteristic] = []
    chars = list(plan.characteristics)
    t = wall_thickness(part, geo, family)
    for chk in (fam.checks if fam else []):
        if chk.what == "thickness" and family == "routed_panel":
            # the panel's thickness is its size across the sheet: one row says so (a round panel
            # read as a turned disc also has a "length" row of the same value: dropped)
            chars = _panel_thickness_rows(chars, geo, chk)
            continue
        if chk.what == "thickness":
            if not t:
                continue
            from mfgr.inspection import tolerances

            dev = tolerances.linear(t)
            extra.append(_row("X", f"{chk.description}: {t:.2f}", nominal=round(t, 2), plus=dev, minus=dev,
                              unit="mm", gauge=chk.gauge, seq=insp, what="thickness", quantity="size"))
        else:
            extra.append(_row("X", chk.description, gauge=chk.gauge, seq=insp))
    if part.mass_kg:
        tol = round(part.mass_kg * _mass_tol(shop), 4)
        extra.append(_row("X", f"Mass {part.mass_kg:.3f} kg", nominal=round(part.mass_kg, 4), plus=tol, minus=tol,
                          unit="kg", gauge="scale", seq=insp, what="mass", quantity="size"))
    if family in ("moulded_shell", "wound_tube"):
        chars = _tool_sizes(chars, geo, family)
    elif family == "routed_panel":
        chars = _one_round_size(chars, geo)
    elif family == "printed" or routing.print_spec is not None:
        # a print is made from the model file itself: its sizes and positions are the file's,
        # as a routed panel's are the cut file's (inspected, no "enter the print value" question)
        chars = [_without(c, ROUND_VALUE) for c in chars]
    if routing.print_spec is not None:
        extra += _print_rows(part, routing, insp, shop)
    # rows no feature ties to an operation (overall size of a laminate whose shape is the
    # mould's) are made by the step that gives the part its shape
    shaping = next((o.seq for o in routing.operations if o.feature_ids), None)
    if shaping is None and routing.operations and not any(q.startswith("No work center for")
                                                          for q in routing.questions):
        shaping = routing.operations[0].seq
    if shaping is not None:
        chars = [c if c.operation_seq is not None else _without(c.model_copy(update={"operation_seq": shaping}), NO_OP)
                 for c in chars]
    if family == "routed_panel" and part.material:
        # the panel thickness is the qualified sheet's: a design value when the material names it
        t_panel = min(geo.bbox.size)
        named = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*mm", part.material)]
        if any(abs(x - t_panel) <= 0.02 for x in named):
            chars = [_without(c, ROUND_VALUE) if c.measure and c.measure.what == "overall"
                     and abs(c.nominal - t_panel) <= 0.02 else c for c in chars]
    notes = list(plan.notes)
    if routing.print_spec is not None and routing.print_spec.structural:
        from mfgr.families.printing import printing

        n = max(1, printing(shop).sample_every)
        notes.append(f"Lot sampling (structural print): the first part of every lot is tested, then 1 part in every "
                     f"{n}; a failed test holds the lot")
    plan = plan.model_copy(update={"characteristics": chars + extra, "kind": "first_article", "notes": notes})
    return _renumber(plan, routing)


def _print_rows(part: PartInput, routing: Routing, insp: int | None, shop: ShopConfig | None) -> list[Characteristic]:
    """A printed part's own checks: layer quality, the recorded mass when none is declared,
    and for a structural part the first-article test with its lot sampling."""
    from mfgr.families.printing import printing, proof_op

    sp = routing.print_spec
    assert sp is not None
    rows = [_row("X", "Layers fused: no layer separation, gaps between walls or under-extrusion", gauge="visual 10x",
                 seq=insp)]
    if not part.mass_kg:
        rows.append(_row("X", "Mass: record per part (no declared mass)", unit="kg", gauge="scale", seq=insp,
                         what="mass", quantity="size"))
    if sp.structural:
        op = next((o for o in routing.operations if o.description.startswith("First-article")), None)
        seq = op.seq if op is not None else insp
        n = max(1, printing(shop).sample_every)
        text = proof_op(routing) or ""
        m = re.search(r"(\d+(?:\.\d+)?) N along (\S+)", text)
        if m:
            desc = f"Proof load {m.group(1)} N along {m.group(2)}, 60 s: no cracks, no layer separation"
        else:
            desc = "Coupon across the layers (Z): break load recorded"
        c = _row("X", desc, gauge="load frame" if m else "tensile tester", seq=seq, critical=True)
        rows.append(c.model_copy(update={"sampling": SamplingRule(kind="every_n", n=n)}))
    return rows


# ---------------------------------------------------------------- bought items

KIT_GAP_MM = 0.05  # bodies whose envelopes touch or overlap are assembled, not laid apart
KIT_DOMINANT_SHARE = 0.5  # a body with this share of the volume is the unit; the rest is fitted to it


def _touch(a, b, gap: float = KIT_GAP_MM) -> bool:
    return all(getattr(a.min, k) <= getattr(b.max, k) + gap and getattr(b.min, k) <= getattr(a.max, k) + gap
               for k in "xyz")


def _kit_size(geo: PartGeometry | None) -> int:
    """Pieces per kit line: the bodies when they lie apart (a pair of caps), or when there are
    three or more and none is most of the volume (a set of strips laid where they bond, their
    envelopes crossing); 1 otherwise (a unit modelled as a case with an arm on it)."""
    if geo is None or geo.bodies < 2 or len(geo.members) < 2:
        return 1
    ms = geo.members
    if not any(_touch(ms[i].bbox, ms[j].bbox) for i in range(len(ms)) for j in range(i + 1, len(ms))):
        return len(ms)
    vols = [m.volume_mm3 for m in ms]
    if len(ms) >= 3 and sum(vols) > 0 and max(vols) < KIT_DOMINANT_SHARE * sum(vols):
        return len(ms)
    return 1


def receiving_checks(part: PartInput, shop: ShopConfig | None) -> list[str]:
    base = list(shop.receiving_checks) if shop is not None and shop.receiving_checks is not None \
        else list(DEFAULT_RECEIVING_CHECKS)
    return list(dict.fromkeys([*base, *part.receiving_checks]))


def draft_receiving(part: PartInput, geo: PartGeometry | None, shop: ShopConfig
                    ) -> tuple[Routing, InspectionPlan, Drawing]:
    """A bought item: one receiving-inspection operation, its plan, and no drawing. A model
    with several bodies is a kit line (pieces per kit), never a weldment."""
    questions: list[str] = []
    notes = ["Bought item: no stock, routing or drawing is drafted; the receiving inspection below applies"]
    pieces = _kit_size(geo)
    if pieces > 1:
        notes.append(f"Kit line: the model holds {pieces} pieces; they are counted on receipt, not joined")
    elif geo is not None and geo.bodies > 1:
        notes.append(f"One bought unit: the model's {geo.bodies} bodies form one assembled item, "
                     "so it is received as one piece, not as a kit")
    wc = min((w for w in shop.work_centers if w.kind == "inspect"), key=lambda w: (w.machine_rate_per_hr, w.id),
             default=None)
    ops: list[Operation] = []
    if wc is None:
        questions.append("No work center for receiving inspection: add a work center of kind 'inspect' on the "
                         "Shop page.")
        seq = None
    else:
        seq = 10
        run = 3.0 + 0.5 * pieces ** 0.5
        ops.append(Operation(seq=10, work_center_id=wc.id, process_id=wc.process_id,
                             description="Receiving inspection" + (f" (kit of {pieces})" if pieces > 1 else ""),
                             setup_min=0.0, run_min_per_part=round(run, 2), machine_min_per_part=0.0,
                             confidence=Confidence(score=0.8, ready=True, reasons=[],
                                                   estimates={"standard_min": round(run, 2)})))
    rows: list[Characteristic] = []

    def add(desc, **kw):
        rows.append(_row(f"C{len(rows) + 1:03d}", desc, seq=seq, **kw))

    add(f"Supplier: {part.supplier}" if part.supplier else "Supplier per the purchase order")
    add(f"Manufacturer part number: {part.mpn}" if part.mpn else "Part number per the purchase order")
    add("Quantity received per the purchase order", gauge="count")
    if pieces > 1:
        add(f"Pieces per kit: {pieces}", nominal=float(pieces), gauge="count")
    add("Visual: correct item, no damage, labels legible")
    if part.mass_kg:
        tol = round(part.mass_kg * _mass_tol(shop), 4)
        add(f"Mass {part.mass_kg:.3f} kg" + (" per kit" if pieces > 1 else ""), nominal=round(part.mass_kg, 4),
            plus=tol, minus=tol, unit="kg", gauge="scale", what="mass", quantity="size")
    else:
        add("Mass: record on receipt (no declared mass)", unit="kg", gauge="scale", what="mass", quantity="size")
    for chk in receiving_checks(part, shop):
        add(chk)
    routing = Routing(part_number=part.part_number, revision=part.revision, family="buy", operations=ops,
                      questions=questions, notes=notes)
    for op in routing.operations:
        op.inspection_characteristic_ids = [c.id for c in rows]
    plan = InspectionPlan(part_number=part.part_number, revision=part.revision, kind="receiving",
                          characteristics=rows,
                          notes=[n for n in [f"Supplier {part.supplier}" if part.supplier else None,
                                             f"MPN {part.mpn}" if part.mpn else None] if n])
    drawing = Drawing(part_number=part.part_number, revision=part.revision, views=[], dimensions=[], svg_path="",
                      pdf_path="", dxf_path="", checks={}, required=False,
                      confidence=Confidence(score=1.0, ready=True, reasons=[],
                                            estimates={}))
    return routing, plan, drawing


_WS = re.compile(r"\s+")
