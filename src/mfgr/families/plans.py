"""Inspection plans for the families: the dimensional plan the machined parts get (from
the family geometry), adjusted for how the part is made, plus the family's own checks;
and the receiving-inspection plan of a bought item.

DXF-controlled outline (``PartInput.dxf_controlled``): the in-plane outline is the cut
file's. Its dimensions are reference values on the sheet (no plan row, no balloon, no
"not a round design value" question: a lofted outline has no round design values);
overall size, holes, slots and thickness stay toleranced and inspected.
"""

from __future__ import annotations

import logging

import math
import os
import re

from mfgr.model import (Characteristic, Confidence, Drawing, InspectionPlan, Measure, Operation, PartGeometry,
                        PartInput, Routing, SamplingRule, ShopConfig, WorkCenter)
from mfgr.model import FeatureKind as K

from . import catalogue
from .geometry import HOLE_KINDS, panel_thickness
from .routing import material_of, round_half_up, verified_cut_dxf_name, wall_thickness

#: the outline of a DXF-controlled part: rows on these features are reference only
OUTLINE_KINDS = {K.outer_profile, K.fillet, K.chamfer, K.step, K.pocket, K.planar_face}
KEEP_KINDS = HOLE_KINDS | {K.slot}
ROUND_VALUE = "is not a round design value"
DEFAULT_RECEIVING_CHECKS = ["Certificate of conformance or datasheet matches the order"]


def _ready(score: float = 0.95) -> Confidence:
    return Confidence(score=score, ready=True, reasons=[])


def _is_every_part(part: PartInput) -> bool:
    """True when serialized / critical / flight-critical traceability requires 100% sampling."""
    return bool(part.serialized or part.critical or part.flight_critical)


def _row(cid: str, description: str, *, nominal: float = 0.0, plus: float = 0.0, minus: float = 0.0,
         unit: str = "ea", gauge: str = "visual", seq: int | None = None, what: str = "attribute",
         quantity: str = "count", critical: bool = False, every: bool = False,
         label: str | None = None) -> Characteristic:
    return Characteristic(id=cid, description=description, nominal=nominal, plus=plus, minus=minus, unit=unit,  # type: ignore[arg-type]
                          gauge=gauge, sampling=SamplingRule(kind="all" if (critical or every) else "first_last"),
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
    t = panel_thickness(geo)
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
    cut = verified_cut_dxf_name(part)
    if cut:
        return f"OUTLINE PER 1:1 CUT DXF FILE {cut}; OUTLINE DIMENSIONS ARE REFERENCE"
    if part.dxf_file:
        return f"OUTLINE PER DXF FILE {os.path.basename(part.dxf_file)}; OUTLINE DIMENSIONS ARE REFERENCE"
    return "OUTLINE PER DXF CUT PROFILE FROM APPROVED STEP MODEL; OUTLINE DIMENSIONS ARE REFERENCE"


def _mass_tol(shop: ShopConfig | None, part: PartInput | None = None) -> float:
    if part is not None and part.mass_tol_pct is not None:
        return float(part.mass_tol_pct) / 100.0
    return (shop.receiving_mass_tol_pct if shop is not None else 5.0) / 100.0


def _mass_tolerance_kg(mass_kg: float, shop: ShopConfig | None, part: PartInput | None = None) -> float:
    """Mass check band (kg) with a realistic >= 1 g (or >= 5%) floor for parts < 50 g,
    rounded arithmetic half-up to 4 decimal places."""
    pct = _mass_tol(shop, part)
    if mass_kg < 0.050:
        raw = max(0.001, mass_kg * max(pct, 0.05))
    else:
        raw = mass_kg * pct
    return round_half_up(raw, 4)


def draft_family_plan(part: PartInput, geo: PartGeometry, routing: Routing, family: str,
                      shop: ShopConfig | None) -> InspectionPlan:
    from mfgr.inspection import draft_plan

    plan = draft_plan(part, geo, routing, shop=shop)
    every = _is_every_part(part)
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

            dev = float(part.shell_thickness_tol_mm) if part.shell_thickness_tol_mm is not None else tolerances.linear(t)
            extra.append(_row("X", f"{chk.description}: {t:.2f}", nominal=round_half_up(t, 2), plus=dev, minus=dev,
                              unit="mm", gauge=chk.gauge, seq=insp, what="thickness", quantity="size", every=every))
        else:
            extra.append(_row("X", chk.description, gauge=chk.gauge, seq=insp, every=every))
    if part.mass_kg:
        tol = _mass_tolerance_kg(part.mass_kg, shop, part)
        is_est = bool(part.mass_is_estimate or (shop is not None and shop.title_block and shop.title_block.mass_is_estimate))
        m_desc = f"Mass {part.mass_kg:.3f} kg (ESTIMATE)" if is_est else f"Mass {part.mass_kg:.3f} kg"
        extra.append(_row("X", m_desc, nominal=round_half_up(part.mass_kg, 4),
                          plus=tol, minus=tol, unit="kg", gauge="scale", seq=insp, what="mass", quantity="size",
                          every=every))
    if family in ("moulded_shell", "wound_tube", "cored_control_surface"):
        chars = _tool_sizes(chars, geo, family)
    elif family == "routed_panel":
        chars = _one_round_size(chars, geo)
    elif family == "printed" or routing.print_spec is not None:
        # a print is made from the model file itself: its sizes and positions are the file's,
        # as a routed panel's are the cut file's (inspected, no "enter the print value" question)
        chars = [_without(c, ROUND_VALUE) for c in chars]
    # Disconnected multi-body kits: replace meaningless monolithic empty-air overall bounding-box rows
    # with real per-piece span/chord/height + surface profile characteristics.
    from mfgr.drawing.kit import analyze_kit_solids, is_disconnected_kit

    kit_notes: list[str] = []
    if is_disconnected_kit(geo) and part.step_path and os.path.isfile(part.step_path) \
            and os.path.splitext(part.step_path)[1].lower() in (".step", ".stp"):
        try:
            kit = analyze_kit_solids(part.step_path, geo, declared_mass_kg=part.mass_kg)
            expected_bodies = len(geo.members) if geo.members else geo.bodies
            step_name_ok = not geo.source_file or (
                os.path.basename(part.step_path) == os.path.basename(geo.source_file)
            )
            vol_ok = geo.volume_mm3 <= 0 or abs(kit.total_vol_mm3 - geo.volume_mm3) <= 0.02 * geo.volume_mm3
            if not step_name_ok or len(kit.pieces) != expected_bodies or not vol_ok:
                logging.getLogger(__name__).warning(
                    "kit STEP geometry mismatch for %s (pieces=%s expected=%s vol=%s vs %s); keeping overall rows",
                    part.part_number, len(kit.pieces), expected_bodies, kit.total_vol_mm3, geo.volume_mm3,
                )
                kit_notes.append(
                    "Kit STEP does not match analyzed geometry; retained overall/body rows."
                )
            else:
                fdm_tol = 0.30 if (family == "printed" or routing.print_spec is not None) else 0.25
                kit_chars: list[Characteristic] = []
                for p in kit.pieces:
                    if kit.is_z_stacked_plate:
                        kit_chars.append(_row("X", f"Item {p.code} ({p.label}) span/length {p.span_mm:.2f} mm",
                                              nominal=round(p.span_mm, 2), plus=fdm_tol, minus=fdm_tol,
                                              unit="mm", gauge="caliper", seq=insp, what="kit_span", quantity="size"))
                        kit_chars.append(_row("X", f"Item {p.code} ({p.label}) forward width {p.chord_inb:.2f} mm",
                                              nominal=round(p.chord_inb, 2), plus=fdm_tol, minus=fdm_tol,
                                              unit="mm", gauge="caliper", seq=insp, what="kit_chord", quantity="size"))
                        kit_chars.append(_row("X", f"Item {p.code} ({p.label}) thickness {p.height_inb:.2f} mm",
                                              nominal=round(p.height_inb, 2), plus=fdm_tol, minus=fdm_tol,
                                              unit="mm", gauge="caliper", seq=insp, what="kit_height", quantity="size"))
                    else:
                        kit_chars.append(_row("X", f"Item {p.code} ({p.label}) span {p.span_mm:.2f} mm",
                                              nominal=round(p.span_mm, 2), plus=fdm_tol, minus=fdm_tol,
                                              unit="mm", gauge="caliper", seq=insp, what="kit_span", quantity="size"))
                        kit_chars.append(_row("X", f"Item {p.code} ({p.label}) inboard chord {p.chord_inb:.2f} mm",
                                              nominal=round(p.chord_inb, 2), plus=fdm_tol, minus=fdm_tol,
                                              unit="mm", gauge="caliper", seq=insp, what="kit_chord", quantity="size"))
                        kit_chars.append(_row("X", f"Item {p.code} ({p.label}) base height {p.height_inb:.2f} mm",
                                              nominal=round(p.height_inb, 2), plus=fdm_tol, minus=fdm_tol,
                                              unit="mm", gauge="caliper", seq=insp, what="kit_height", quantity="size"))
                if kit.is_z_stacked_plate:
                    kit_chars.append(_row("X", "Broad planar face flatness 0.25 (each piece individually)",
                                          nominal=0.0, plus=0.25, minus=0.0, unit="mm", gauge="surface plate / feeler",
                                          seq=insp, what="flatness", quantity="form"))
                    kit_chars.append(_row("X", "Routed perimeter profile 0.40 A|B (each piece individually)",
                                          nominal=0.0, plus=0.40, minus=0.0, unit="mm", gauge="CMM / template",
                                          seq=insp, what="profile", quantity="form"))
                else:
                    kit_chars.append(_row("X", "Forward bonding face flatness 0.25 (each piece individually)",
                                          nominal=0.0, plus=0.25, minus=0.0, unit="mm", gauge="surface plate / feeler",
                                          seq=insp, what="flatness", quantity="form"))
                    if any(p.wedge_angle_deg is not None for p in kit.pieces):
                        kit_chars.append(_row("X", "Lower airfoil face surface profile 0.25 (form only, each piece individually)",
                                              nominal=0.0, plus=0.25, minus=0.0, unit="mm", gauge="CMM / template",
                                              seq=insp, what="lower_profile", quantity="form"))
                        kit_chars.append(_row("X", "Upper airfoil face surface profile 0.40 A|B|C (each piece individually)",
                                              nominal=0.0, plus=0.40, minus=0.0, unit="mm", gauge="CMM / template",
                                              seq=insp, what="profile", quantity="form"))
                    else:
                        kit_chars.append(_row("X", "Top surface profile 0.40 A|B|C (each piece individually)",
                                              nominal=0.0, plus=0.40, minus=0.0, unit="mm", gauge="CMM / template",
                                              seq=insp, what="profile", quantity="form"))
                chars = [c for c in chars if not (c.measure and c.measure.what in ("overall", "body"))] + kit_chars
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError, AttributeError) as exc:
            logging.getLogger(__name__).warning("kit inspection characteristic extraction failed: %s", exc)
            kit_notes.append(f"Kit solid inspection skipped ({type(exc).__name__}: {exc}); retained overall/body rows.")
    if routing.print_spec is not None:
        extra += _print_rows(part, routing, insp, shop, every=every)
    # rows no feature ties to an operation (overall size of a laminate whose shape is the
    # mould's) are made by the step that gives the part its shape
    shaping = next((o.seq for o in routing.operations if o.feature_ids), None)
    if shaping is None and routing.operations and not any(q.startswith("No work center for")
                                                          for q in routing.questions):
        shaping = routing.operations[0].seq
    if shaping is not None:
        chars = [c if c.operation_seq is not None else _without(c.model_copy(update={"operation_seq": shaping}), NO_OP)
                 for c in chars]
        extra = [c if c.operation_seq is not None else _without(c.model_copy(update={"operation_seq": shaping}), NO_OP)
                 for c in extra]
    if family == "routed_panel" and part.material:
        # the panel thickness is the qualified sheet's: search both material code and resolved mat.name
        t_panel = panel_thickness(geo)
        mat = material_of(part, shop) if shop is not None else None
        mat_text = " ".join(x for x in (part.material, mat.name if mat else None) if x)
        named = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*mm", mat_text)]
        if any(abs(x - t_panel) <= 0.02 for x in named):
            chars = [_without(c, ROUND_VALUE) if c.measure and c.measure.what == "overall"
                     and abs(c.nominal - t_panel) <= 0.02 else c for c in chars]
    notes = list(plan.notes) + kit_notes
    if routing.print_spec is not None and routing.print_spec.structural:
        from mfgr.families.printing import printing

        n = max(1, printing(shop).sample_every)
        notes.append(f"Lot sampling (structural print): the first part of every lot is tested, then 1 part in every "
                     f"{n}; a failed test holds the lot")
    plan = plan.model_copy(update={"characteristics": chars + extra, "kind": "first_article", "notes": notes})
    return _renumber(plan, routing)


def _print_rows(part: PartInput, routing: Routing, insp: int | None, shop: ShopConfig | None,
                *, every: bool = False) -> list[Characteristic]:
    """A printed part's own checks: layer quality, the recorded mass when none is declared,
    and for a structural part the first-article test with its lot sampling."""
    from mfgr.families.printing import printing, proof_op

    sp = routing.print_spec
    assert sp is not None
    rows = [_row("X", "Layers fused: no layer separation, gaps between walls or under-extrusion", gauge="visual 10x",
                 seq=insp, every=every)]
    if not part.mass_kg:
        rows.append(_row("X", "Mass: record per part (no declared mass)", unit="kg", gauge="scale", seq=insp,
                         what="mass", quantity="size", every=every))
    if sp.structural:
        op = next((o for o in routing.operations if o.description.startswith("First-article")), None)
        seq = op.seq if op is not None else insp
        n = max(1, printing(shop).sample_every)
        text = proof_op(routing) or ""
        m = re.search(r"(\d+(?:\.\d+)?) N along (\S+)", text)
        if m:
            desc = f"Proof load {m.group(1)} N along {m.group(2)}, 60 s: no cracks, no layer separation"
        elif sp.proof_note:
            desc = sp.proof_note
        else:
            desc = "Coupon across the layers (Z): break load recorded"
        # Structural proof-load checks stay critical while sampling every N parts (test_printed_parts.py:197).
        c = _row("X", desc, gauge="load frame" if (m or sp.proof_note) else "tensile tester", seq=seq, critical=True)
        rows.append(c if every else c.model_copy(update={"sampling": SamplingRule(kind="every_n", n=n)}))
    return rows


# ---------------------------------------------------------------- bought items

KIT_CONGRUENCE_TOL = 0.02  # 2% volume & thickness match for congruent kit instances
_MONOLITHIC_RE = re.compile(
    r"\b(?:assembly|assembled|monolithic|propeller|engine|motor|servo|retract|gear|"
    r"actuator|pump|valve|receiver|controller|sensor|battery|tank)\b", re.I
)


def _kit_size(geo: PartGeometry | None, part: PartInput | None = None) -> int:
    """Pieces per kit line: explicit ``part.kit_qty`` wins; otherwise ONLY classify a
    multi-body STEP as a kit when ALL solid bodies are strictly congruent instances (identical
    volume and OBB thickness within 2% and consistent bounding diagonal) and the item is not
    flagged as an assembled / monolithic bought unit (propeller, retract gear, engine)."""
    if part is not None and part.kit_qty is not None:
        return max(1, int(part.kit_qty))
    if geo is None or geo.bodies < 2 or len(geo.members) < 2:
        return 1
    if part is not None:
        desc = f"{part.description or ''} {' '.join(part.notes)}"
        if _MONOLITHIC_RE.search(desc):
            return 1
    ms = geo.members
    vols = [m.volume_mm3 for m in ms]
    if min(vols) <= 0:
        return 1
    v_ref = sum(vols) / len(vols)
    if not all(abs(v - v_ref) <= KIT_CONGRUENCE_TOL * v_ref for v in vols):
        return 1
    ts = [m.thickness_mm for m in ms if m.thickness_mm is not None]
    if not ts or len(ts) < len(ms):
        return 1
    t_ref = sum(ts) / len(ts)
    if t_ref > 0 and not all(abs(t - t_ref) <= KIT_CONGRUENCE_TOL * t_ref for t in ts):
        return 1
    diags = [math.sqrt(sum(d * d for d in m.bbox.size)) for m in ms]
    d_ref = sum(diags) / len(diags)
    if d_ref > 0 and not all(abs(d - d_ref) <= 0.10 * d_ref for d in diags):
        return 1
    return len(ms)


_CHECK_TOPICS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("coc", re.compile(r"\b(?:certificate\s+of\s+conformance|cofc|coc|cert(?:ificate)?\s+of\s+conformity)\b|"
                       r"datasheet\s+matches", re.I)),
    ("po_qty", re.compile(r"\b(?:quantity|qty)\b.*\b(?:purchase\s+order|po|order)\b|"
                          r"\b(?:purchase\s+order|po|order)\b.*\b(?:quantity|qty|match)\b", re.I)),
    ("damage", re.compile(r"\b(?:no\s+(?:shipping\s+|physical\s+|visible\s+|transit\s+)?damage|undamaged|"
                          r"(?:transit|shipping|physical|visible)\s+damage|"
                          r"for\s+(?:transit\s+|shipping\s+|physical\s+|visible\s+)?damage|"
                          r"visual\s*[:\-].*damage|damage\s+check)\b", re.I)),
    ("supplier", re.compile(r"^\s*supplier\b", re.I)),
    ("mpn", re.compile(r"^\s*(?:manufacturer\s+)?(?:part\s+number|mpn)\b", re.I)),
    ("mass", re.compile(r"\b(?:record|verify|weigh|check)\b.*\b(?:mass|weight)\b|\b(?:mass|weight)\s*[:\-]", re.I)),
)


def _norm_check_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _check_topics(text: str) -> set[str]:
    return {topic for topic, pat in _CHECK_TOPICS if pat.search(text or "")}


def _is_redundant_receiving_check(chk: str) -> bool:
    """True when an extra receiving check only repeats built-in MPN/Qty/CoC/visual checks."""
    low = re.sub(r"\s+", " ", (chk or "").strip().lower()).rstrip(".")
    return low in {
        "verify mpn / supplier coc and quantity against purchase order",
        "verify mpn/supplier coc and quantity against purchase order",
    }


def receiving_checks(part: PartInput, shop: ShopConfig | None,
                     covered_topics: set[str] | None = None) -> list[str]:
    """Deduplicate shop + part receiving checks semantically (case-insensitive normalized
    key and canonical PO / damage / CoC topic match). Caller-supplied checks take precedence
    over generic shop defaults on the same topic while suppressing redundant composite repeats."""
    base = list(shop.receiving_checks) if shop is not None and shop.receiving_checks is not None \
        else list(DEFAULT_RECEIVING_CHECKS)
    extras = [c for c in (part.receiving_checks or []) if not _is_redundant_receiving_check(c)]
    # Prefer part-specific wording when both shop default and part supply the same topic
    ordered = [*extras, *base]
    seen_keys: set[str] = set()
    seen_topics: set[str] = set(covered_topics or ())
    out: list[str] = []
    for raw in ordered:
        txt = (raw or "").strip()
        if not txt:
            continue
        nk = _norm_check_key(txt)
        if nk in seen_keys:
            continue
        topics = _check_topics(txt)
        if topics and (topics & seen_topics):
            continue
        seen_keys.add(nk)
        seen_topics.update(topics)
        out.append(txt)
    return out


def _pick_receiving_wc(part: PartInput, shop: ShopConfig) -> WorkCenter | None:
    """Prefer a work center of kind 'receiving' first (respecting part.facility when set),
    then fall back to kind 'inspect'."""
    fac = (part.facility or "").strip().lower()
    for kind in ("receiving", "inspect"):
        cands = [w for w in shop.work_centers if w.kind == kind]
        if not cands:
            continue
        if fac:
            fac_cands = [w for w in cands if (w.facility or "").strip().lower() == fac]
            if fac_cands:
                cands = fac_cands
        return min(cands, key=lambda w: (w.machine_rate_per_hr if w.machine_rate_per_hr is not None else float("inf"), w.id))
    return None


def draft_receiving(part: PartInput, geo: PartGeometry | None, shop: ShopConfig
                    ) -> tuple[Routing, InspectionPlan, Drawing]:
    """A bought item: one receiving-inspection operation, its plan, and a source-control /
    envelope drawing (drafted by ``mfgr.drawing.draft_buy_drawing``). A model with several
    bodies is a kit line only when bodies are strictly congruent instances (or kit_qty is set)."""
    questions: list[str] = []
    notes = ["Bought item: receiving inspection and source-control / envelope drawing apply"]
    pieces = _kit_size(geo, part)
    if pieces > 1:
        notes.append(f"Kit line: the model holds {pieces} pieces; they are counted on receipt, not joined")
    elif geo is not None and geo.bodies > 1:
        notes.append(f"One bought unit: the model's {geo.bodies} bodies form one assembled item, "
                     "so it is received as one piece, not as a kit")
    wc = _pick_receiving_wc(part, shop)
    ops: list[Operation] = []
    if wc is None:
        questions.append("No work center for receiving inspection: add a work center of kind 'receiving' or "
                         "'inspect' on the Shop page.")
        seq = None
    else:
        seq = 10
        run = 3.0 + 0.5 * pieces ** 0.5
        ops.append(Operation(seq=10, work_center_id=wc.id, process_id=wc.process_id,
                             description="Receiving inspection" + (f" (kit of {pieces})" if pieces > 1 else ""),
                             setup_min=0.0, run_min_per_part=round(run, 2), machine_min_per_part=0.0,
                             confidence=Confidence(score=0.8, ready=True, reasons=[],
                                                   estimates={"standard_min": round(run, 2)})))
    every = _is_every_part(part)
    rows: list[Characteristic] = []

    def add(desc, **kw):
        rows.append(_row(f"C{len(rows) + 1:03d}", desc, seq=seq, every=every, **kw))

    add(f"Supplier: {part.supplier}" if part.supplier else "Supplier per the purchase order")
    add(f"Manufacturer part number: {part.mpn}" if part.mpn else "Part number per the purchase order")
    add("Quantity received per the purchase order", gauge="count")
    if pieces > 1:
        add(f"Pieces per kit: {pieces}", nominal=float(pieces), gauge="count")
    add("Visual: correct item, no transit damage, labels legible")
    is_mass_est = bool(
        getattr(part, "mass_is_estimate", False)
        or (shop is not None and shop.title_block and getattr(shop.title_block, "mass_is_estimate", False))
        or (not part.mpn)
    )
    if part.mass_kg:
        if is_mass_est:
            add(
                f"Mass: record actual mass on receipt (design allowance {part.mass_kg:.3f} kg EST"
                + (" per kit" if pieces > 1 else "") + ")",
                nominal=round_half_up(part.mass_kg, 4), plus=0.0, minus=0.0,
                unit="kg", gauge="scale", what="mass", quantity="size",
            )
        else:
            tol = _mass_tolerance_kg(part.mass_kg, shop, part)
            add(f"Mass {part.mass_kg:.3f} kg" + (" per kit" if pieces > 1 else ""),
                nominal=round_half_up(part.mass_kg, 4), plus=tol, minus=tol, unit="kg", gauge="scale",
                what="mass", quantity="size")
    else:
        add("Mass: record on receipt (no declared mass)", unit="kg", gauge="scale", what="mass", quantity="size")
    covered = {"supplier", "mpn", "po_qty", "damage", "mass"}
    for chk in receiving_checks(part, shop, covered_topics=covered):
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
                      pdf_path="", dxf_path="", checks={}, required=True,
                      confidence=Confidence(score=1.0, ready=True, reasons=[],
                                            estimates={}))
    return routing, plan, drawing


def draft_consumable(part: PartInput, geo: PartGeometry | None, shop: ShopConfig
                     ) -> tuple[Routing, InspectionPlan, Drawing]:
    """A consumable item (adhesive, fastener pack, sealant, paint): receiving/lot-control
    plan and a Consumable Specification Sheet."""
    questions: list[str] = []
    notes = ["Consumable item: lot-controlled receiving inspection and specification sheet apply"]
    wc = _pick_receiving_wc(part, shop)
    ops: list[Operation] = []
    if wc is None:
        questions.append("No work center for receiving inspection: add a work center of kind 'receiving' or "
                         "'inspect' on the Shop page.")
        seq = None
    else:
        seq = 10
        ops.append(Operation(seq=10, work_center_id=wc.id, process_id=wc.process_id,
                             description="Receiving & lot-control inspection (consumable)",
                             setup_min=0.0, run_min_per_part=3.0, machine_min_per_part=0.0,
                             confidence=Confidence(score=0.9, ready=True, reasons=[],
                                                   estimates={"standard_min": 3.0})))
    every = _is_every_part(part)
    rows: list[Characteristic] = []

    def add(desc, **kw):
        rows.append(_row(f"C{len(rows) + 1:03d}", desc, seq=seq, every=every, **kw))

    add(f"Supplier: {part.supplier}" if part.supplier else "Approved supplier per purchase order")
    add(f"Manufacturer part number: {part.mpn}" if part.mpn else "Specification / part number per purchase order")
    if part.spec:
        add(f"Governing specification: {part.spec}")
    add("Batch / lot number and expiry date recorded on receipt; within shelf life", gauge="record")
    add("Container sealed, undamaged, SDS and CofC / batch certificate on file")
    if part.cure_min:
        add(f"Process cure schedule: {part.cure_min:g} min per TDS", gauge="timer", what="cure_time")
    covered = {"supplier", "mpn", "damage", "coc"}
    for chk in receiving_checks(part, shop, covered_topics=covered):
        add(chk)
    routing = Routing(part_number=part.part_number, revision=part.revision, family="consumable", operations=ops,
                      questions=questions, notes=notes)
    for op in routing.operations:
        op.inspection_characteristic_ids = [c.id for c in rows]
    plan = InspectionPlan(part_number=part.part_number, revision=part.revision, kind="receiving",
                          characteristics=rows,
                          notes=[n for n in [f"Supplier {part.supplier}" if part.supplier else None,
                                             f"MPN {part.mpn}" if part.mpn else None,
                                             f"Spec {part.spec}" if part.spec else None] if n])
    drawing = Drawing(part_number=part.part_number, revision=part.revision, views=[], dimensions=[], svg_path="",
                      pdf_path="", dxf_path="", checks={}, required=True,
                      confidence=Confidence(score=1.0, ready=True, reasons=[],
                                            estimates={}))
    return routing, plan, drawing
