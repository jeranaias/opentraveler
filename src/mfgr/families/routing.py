"""Routing of a non-machined family: the family's step template, a work center per step,
and the time model of each step's kind (area-based lay-up, mass-based printing, length-
based routing and trimming, count-based potting, a fixed cure).

Envelope limits do not apply here: they are machine limits of the machining rules (a
2.6 m wound tube is not refused by a 1.2 m mill table). No machining question is asked:
no stock, saw, facing or weld.
"""

from __future__ import annotations

import logging
import math
import os
import re
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from mfgr.model import (Confidence, Material, Operation, PartGeometry, PartInput, ProcessFamily, Routing,
                        ShopConfig, WorkCenter, WorkCenterKind)

from . import FALLBACK, _OUTSIDE_WORDS, catalogue, is_cored_material, kinds, stacked_bodies
from .geometry import HOLE_KINDS, hole_count, obb_dims, panel_thickness

#: density used for mass-based times when the material is not in the shop list, g/cm3
log = logging.getLogger(__name__)

DEFAULT_DENSITY = {"routed_panel": 0.6, "printed": 1.25, "moulded_shell": 1.9, "wound_tube": 1.9,
                   "cored_control_surface": 0.35}

FAMILY_TIMES = ("Process-family times: {n} operation time(s) come from the shop's time model per work-center kind "
                "({models}), with no shop history behind them: confirm the times, or load the shop's job history")


def round_half_up(value: float, dp: int = 0) -> float:
    """Standard arithmetic half-up rounding (14.5 -> 15), avoiding banker's rounding drift."""
    q = Decimal("1") if dp <= 0 else Decimal("1." + "0" * dp)
    return float(Decimal(str(float(value))).quantize(q, rounding=ROUND_HALF_UP))


def material_of(part: PartInput, shop: ShopConfig) -> Material | None:
    if not (part.material or "").strip():
        return None
    from mfgr.routing.shop import resolve_material

    return resolve_material(part.material, shop)


def wall_thickness(part: PartInput, geo: PartGeometry, family: str) -> float | None:
    if part.shell_thickness_mm:
        return float(part.shell_thickness_mm)
    if family == "routed_panel":
        return panel_thickness(geo)
    if geo.surface_area_mm2 > 0 and geo.volume_mm3 > 0:
        return 2.0 * geo.volume_mm3 / geo.surface_area_mm2  # a thin wall: volume over one side's area
    return None


def measures(part: PartInput, geo: PartGeometry, family: str, density: float) -> dict[str, float]:
    """What the time models read: area (m2), length (m), mass (kg), volume (cm3), count."""
    a, b, c = obb_dims(geo)
    out: dict[str, float] = {"volume": geo.volume_mm3 / 1000.0, "count": float(hole_count(geo))}
    out["mass"] = part.mass_kg if part.mass_kg else out["volume"] * density / 1000.0  # the declared mass first
    if family == "routed_panel":
        t = max(panel_thickness(geo), 1e-6)
        plan = geo.volume_mm3 / t if geo.volume_mm3 > 0 else a * b
        out["area"] = plan / 1e6
        cut = max((geo.surface_area_mm2 - 2.0 * plan) / t, 0.0) if geo.surface_area_mm2 > 0 else 0.0
        hole_walls = sum(
            math.pi * float(f.params["diameter"]) * max(1, int(f.params.get("count", 1) or 1))
            for f in geo.features
            if f.kind in HOLE_KINDS and (f.params.get("diameter") or 0.0) > 0
        )
        out["length"] = max(cut, 2.0 * (a + b) + hole_walls) / 1000.0  # outline plus hole and cut-out walls
    else:
        side = geo.surface_area_mm2 / 2.0 if geo.surface_area_mm2 > 0 else 2.0 * (a * b + b * c + a * c) / 2.0
        out["area"] = side / 1e6
        out["length"] = 2.0 * (a + b) / 1000.0  # trimmed edges: about the envelope perimeter
    return out


_UNIT = {"per_area": ("area", "m2"), "per_mass": ("mass", "kg"), "per_volume": ("volume", "cm3"),
         "per_length": ("length", "m"), "per_count": ("count", "each")}


def step_time(kind: WorkCenterKind, wc: WorkCenter, m: dict[str, float],
              quantity: int | None = None, *, run_override: float | None = None) -> tuple[float, float, float, dict]:
    """(setup, labour run per part, machine run per part) minutes and the estimate breakdown.

    Thermal / cure steps with ``batch_mode`` or ``cure_batch_capacity`` amortize each batch
    cycle across the lot: ``batches = ceil(qty / batch_capacity)``, plus optional per-part
    load/unload handling time.
    """
    if run_override is not None:
        run = float(run_override)
        est: dict[str, float] = {"slicer_min": round(run, 2)}
    else:
        est = {"base_min": kind.base_min}
        run = kind.base_min
        if kind.time_model in _UNIT:
            key, _ = _UNIT[kind.time_model]
            run += kind.rate * m[key]
            est[f"measure_{key}"] = round(m[key], 4)
            est["rate"] = kind.rate
    setup = kind.setup_min if kind.setup_min > 0 else wc.default_setup_min
    share = max(0.0, min(1.0, kind.labour_share))
    cap = wc.cure_batch_capacity if (wc.cure_batch_capacity and wc.cure_batch_capacity > 0) else kind.cure_batch_capacity
    is_batch = bool(kind.batch_mode or (wc.cure_batch_capacity is not None and wc.cure_batch_capacity > 0))
    if is_batch and cap and cap > 0 and quantity is not None and quantity > 0:
        batches = math.ceil(quantity / cap)
        lot_cycle = batches * run
        load_unload = max(0.0, float(kind.load_unload_min_per_part or 0.0))
        machine = lot_cycle / quantity + load_unload
        labour = (lot_cycle / quantity) * share + load_unload
        est.update(batch_mode=1.0, batch_capacity=float(cap), batches=float(batches),
                   lot_cure_min=round(lot_cycle, 2), lot_qty=float(quantity))
        if load_unload > 0:
            est["load_unload_min"] = round(load_unload, 3)
        return setup, labour, machine, est
    labour = run * share
    return setup, labour, run, est


def _has_envelope(wc: WorkCenter) -> bool:
    """Placeholder (1, 1, 1) envelopes in minimal fixtures represent unbounded capacity."""
    return len(wc.max_envelope_mm) == 3 and max(float(x) for x in wc.max_envelope_mm) > 1.0


def _fits_envelope(wc: WorkCenter, dims: tuple[float, float, float] | None) -> bool:
    if dims is None or not _has_envelope(wc):
        return True
    a = sorted(float(x) for x in dims)
    b = sorted(float(x) for x in wc.max_envelope_mm)
    return all(x <= y + 1e-6 for x, y in zip(a, b))


def _target_facility(part: PartInput, shop: ShopConfig) -> str:
    """Resolve the part's target facility from part.facility, or from part.supplier if it
    unambiguously matches a facility tag configured on shop work centers."""
    fac = (part.facility or "").strip()
    if fac:
        return fac
    sup = (part.supplier or "").strip().lower()
    if not sup:
        return ""
    facilities = [(w.facility or "").strip() for w in shop.work_centers if (w.facility or "").strip()]
    for wf in facilities:
        if wf.lower() == sup:
            return wf
    if len(sup) >= 3:
        matches = {
            wf for wf in facilities
            if re.search(rf"\b{re.escape(wf.lower())}\b", sup)
            or re.search(rf"\b{re.escape(sup)}\b", wf.lower())
        }
        if len(matches) == 1:
            return next(iter(matches))
    return ""


def pick_checked(shop: ShopConfig, kind: str, *, facility: str = "",
                 dims: tuple[float, float, float] | None = None) -> tuple[WorkCenter | None, str | None, bool]:
    """Select the work center for a family step, honouring facility affinity and physical
    ``max_envelope_mm`` against the part's OBB dimensions.

    Returns ``(work_center, fallback_kind_or_None, envelope_exceeded)``.
    """
    def cheapest(ws):
        return min(ws, key=lambda w: (w.machine_rate_per_hr, w.id)) if ws else None

    def largest(ws):
        return max(ws, key=lambda w: (math.prod(w.max_envelope_mm), -w.machine_rate_per_hr, w.id)) if ws else None

    def pool(k: str, fac_filter: str) -> list[WorkCenter]:
        ws = [w for w in shop.work_centers if w.kind == k]
        if k == "outside":
            words = _OUTSIDE_WORDS.get(kind, (kind,))
            ws = [w for w in ws if any(x in f"{w.name} {w.process_name}".lower() for x in words)]
        if fac_filter:
            ws = [w for w in ws if (w.facility or "").strip().lower() == fac_filter.lower()]
        return ws

    fac = (facility or "").strip()
    # Search order: (1) own kind in facility, (2) fallback kind in facility,
    # (3) own kind shop-wide, (4) fallback kind shop-wide.
    passes: list[tuple[str, str | None, str]] = []
    if fac:
        passes.append((kind, None, fac))
        for alt in FALLBACK.get(kind, ()):
            passes.append((alt, alt, fac))
    passes.append((kind, None, ""))
    for alt in FALLBACK.get(kind, ()):
        passes.append((alt, alt, ""))

    oversized_hit: tuple[WorkCenter, str | None] | None = None
    for k, via, fac_filter in passes:
        ws = pool(k, fac_filter)
        if not ws:
            continue
        fit = [w for w in ws if _fits_envelope(w, dims)]
        if fit:
            return cheapest(fit), via, False
        if oversized_hit is None:
            oversized_hit = (largest(ws), via)
            # If the part is explicitly pinned to a facility and that facility's own work
            # center is too small, report envelope_exceeded inside that facility rather than
            # silently routing across facilities.
            if fac and fac_filter and via is None:
                return oversized_hit[0], via, True
    if oversized_hit is not None:
        return oversized_hit[0], oversized_hit[1], True
    return None, None, False


def pick(shop: ShopConfig, kind: str, *, facility: str = "",
         dims: tuple[float, float, float] | None = None) -> tuple[WorkCenter | None, str | None]:
    """The work center for a step: prefers matching facility and fitting envelope, else
    fallback kind (an outside one only when its name says the process)."""
    wc, via, _ = pick_checked(shop, kind, facility=facility, dims=dims)
    return wc, via


INSERT_WORDS = ("insert", "potted", "potting", "bush")
INSERT_HOLE_MAX_MM = 40.0  # default max potted insert/bush hole dia (overridden by shop.insert_hole_max_mm)


def insert_holes(part: PartInput, geo: PartGeometry, shop: ShopConfig | None = None) -> list[str]:
    """The holes that take potted inserts/bushes: none unless the print calls for inserts (a
    lightening hole is never potted); then the holes up to ``shop.insert_hole_max_mm``
    (default 40.0 mm), else all. A printed part's post-processing list counts as the print."""
    from .printing import post_words

    text = " ".join([part.finish or "", *part.notes, *(r.feature for r in part.requirements),
                     post_words(part.print_spec)]).lower()
    if not any(w in text for w in INSERT_WORDS):
        return []
    max_d = float(shop.insert_hole_max_mm) if (shop is not None and shop.insert_hole_max_mm > 0) else INSERT_HOLE_MAX_MM
    holes = [f for f in geo.features if f.kind in HOLE_KINDS]
    small = [f.id for f in holes if 0 < f.params.get("diameter", 0.0) <= max_d]
    return small or [f.id for f in holes]


_INSERT_N = re.compile(r"(?:^|\s)[xX]\s?(\d+)\b|\b(\d+)\s?[xX](?:\s|$)")


def insert_count(part: PartInput, geo: PartGeometry, shop: ShopConfig | None = None) -> int:
    """Inserts to fit: the count a printed part's post-processing states ("heat-set inserts
    M4 x2"), else one per insert hole."""
    for p in (part.print_spec.post if part.print_spec else []):
        if "insert" in p.lower() and (m := _INSERT_N.search(p)):
            return int(m.group(1) or m.group(2))
    return len(insert_holes(part, geo, shop))


def verified_cut_dxf_name(part: PartInput) -> str | None:
    """Basename of an attached 1:1 CNC cut profile DXF/SVG, or None when no dedicated cut
    profile is attached (never falls back to the scaled drawing-sheet DXF)."""
    raw = (part.cut_dxf_path or "").strip()
    if raw and Path(raw).suffix.lower() in (".dxf", ".svg"):
        return os.path.basename(raw)
    if part.step_path and Path(part.step_path).suffix.lower() in (".dxf", ".svg"):
        return os.path.basename(part.step_path)
    return None


def mass_mismatch_warning(part: PartInput, geo: PartGeometry, family: str, density: float,
                          has_shop_mat: bool, print_spec=None) -> str | None:
    """Sanity-check declared mass against CAD geometry volume * density (15% with shop
    material density, 85% tolerance when falling back to default family density)."""
    if not part.mass_kg or part.mass_kg <= 0 or geo.volume_mm3 <= 0 or density <= 0:
        return None
    cad_mass = geo.volume_mm3 / 1e6 * density
    if cad_mass <= 0:
        return None
    if family == "printed" and print_spec is not None and print_spec.infill_pct is not None \
            and print_spec.infill_pct < 99.0:
        # Printed parts with <100% infill weigh less than solid CAD volume; only flag
        # physically impossible over-mass (>115% of solid) or extreme under-mass.
        eff_lo = max(0.25, float(print_spec.infill_pct) / 100.0) * 0.50 * cad_mass
        if eff_lo <= part.mass_kg <= 1.15 * cad_mass:
            return None
        rel = abs(cad_mass - part.mass_kg) / max(part.mass_kg, 1e-9)
        return (f"Mass mismatch (needs_review): declared mass {part.mass_kg:.3f} kg is inconsistent with "
                f"solid CAD mass {cad_mass:.3f} kg at {print_spec.infill_pct:g}% infill ({rel * 100:.0f}% diff); "
                "verify 3D geometry, infill and density.")
    rel = abs(cad_mass - part.mass_kg) / max(part.mass_kg, 1e-9)
    limit = 0.15 if has_shop_mat else 0.85
    if rel <= limit:
        return None
    basis = "shop material density" if has_shop_mat else "default family density"
    return (f"Mass mismatch (needs_review): declared mass {part.mass_kg:.3f} kg differs from CAD-computed mass "
            f"{cad_mass:.3f} kg by {rel * 100:.0f}% (> {limit * 100:.0f}%, {basis}); "
            "verify 3D model geometry and material density.")


def _desc_values(part: PartInput, geo: PartGeometry, family: str, m: dict[str, float],
                 pr=None, mat: Material | None = None, shop: ShopConfig | None = None) -> dict[str, object]:
    t = wall_thickness(part, geo, family)
    holes = int(m["count"])
    # the sheet by its thickness: the material itself is the part's material field (a long
    # laminate description makes an unreadable operation line)
    sheet = f" ({t:g} mm)" if t else ""
    cut_dxf = verified_cut_dxf_name(part)
    dxf_phrase = (f" per 1:1 cut DXF {cut_dxf}" if cut_dxf
                  else " — Generate 1:1 CNC cut profile from approved STEP model (no cut DXF attached)")
    core = " (exposed core)" if is_cored_material(part, geo, mat) else ""
    mass_g = int(round_half_up(m["mass"] * 1000.0, 0)) if m["mass"] > 0 else 0
    vals: dict[str, object] = {
        "sheet": sheet,
        "per_dxf": f" per 1:1 cut DXF {cut_dxf}" if cut_dxf else "",
        "_dxf_fallback": dxf_phrase,
        "core": core,
        "holes": holes,
        "inserts": insert_count(part, geo, shop),
        "material": f" in {part.material}" if part.material else "",
        "mass": f", about {mass_g} g" if mass_g > 0 else "",
        "thickness": f"{t:.2f} mm " if t else "",
        "area": f"{m['area']:.3f} m2",
    }
    if pr is not None:  # a printed part: the resolved print spec (mfgr.families.printing)
        from .printing import anneal_text, proof_text, settings_text

        sp = pr.spec
        st = settings_text(sp)
        pmat = sp.material or part.material
        vals.update(process=sp.process or "FDM", settings=f": {st}" if st else "",
                    material=f" in {pmat}" + (f" ({sp.grade})" if sp.grade else "") if pmat else "",
                    proof=proof_text(pr), anneal=anneal_text(sp) or "Anneal",
                    cleanup=("Depowder and bead-blast" if sp.process in ("SLS", "MJF") else
                             "Remove the brim and clean up (no supports)" if (sp.supports or "").startswith("none")
                             else "Remove supports and clean up"))
        if sp.printer:
            vals["process"] = f"{vals['process']}, {sp.printer}"
    else:
        vals.update(process="FDM", settings="", proof="Proof-load test", anneal="Anneal",
                    cleanup="Remove supports and clean up")
    return vals


def _fmt_desc(text: str, part: PartInput, geo: PartGeometry, family: str, m: dict[str, float],
              pr=None, mat: Material | None = None, shop: ShopConfig | None = None,
              vals: dict[str, object] | None = None) -> str:
    v = dict(_desc_values(part, geo, family, m, pr, mat, shop) if vals is None else vals)
    if "{per_dxf}" in text and not v.get("per_dxf"):
        v["per_dxf"] = v.get("_dxf_fallback", "")
    try:
        return text.format(**v)
    except (KeyError, IndexError, ValueError):
        return text


def is_printed(fam: ProcessFamily) -> bool:
    """A family that prints the part (the built-in ``printed`` or a shop family with a print step)."""
    return fam.id == "printed" or any(s.kind.startswith("print") for s in fam.steps)


def draft_family_routing(part: PartInput, geo: PartGeometry, shop: ShopConfig, family: str,
                         why: str = "", print_times: dict | None = None) -> Routing:
    """``print_times``: imported slicer times (mfgr.families.slicer_times), used for the print
    step of a printed part in place of the per-mass estimate."""
    fam: ProcessFamily = catalogue(shop)[family]
    kmap = kinds(shop)
    mat = material_of(part, shop)
    questions: list[str] = []
    confirmations: list[str] = []
    notes: list[str] = [f"Process family: {fam.name}" + (f" ({why})" if why else "")]
    pr = None
    if is_printed(fam):
        from .printing import resolve
        from .slicer_times import lookup

        pr = resolve(part, geo, shop, slicer_min=lookup(print_times, part))
        if shop is not None and shop.printing is not None and shop.printing.sample_every <= 0:
            questions.append(
                f"Print shop sample_every={shop.printing.sample_every} is invalid (must be >= 1); "
                "clamped to 1 (100% lot proof-load testing)."
            )
            if pr.sample_every <= 0:
                pr.sample_every = 1
    if not (part.material or "").strip() and not (pr is not None and pr.spec.material):
        questions.append("Material not given: name the material (qualified sheet, laminate or print material).")
        density = DEFAULT_DENSITY.get(family, 1.5)
    elif mat is None:
        density = DEFAULT_DENSITY.get(family, 1.5)
        if pr is not None and pr.density_g_cm3:
            density = pr.density_g_cm3
            notes.append(f"Material '{pr.spec.material}' is not in the shop material list: mass-based times use the "
                         f"print default's {density:g} g/cm3")
        else:
            notes.append(f"Material '{part.material or (pr.spec.material if pr else '')}' is not in the "
                         f"shop material list: mass-based times use {density:g} g/cm3")
    else:
        density = mat.density_g_cm3
    if pr is not None:
        questions += pr.questions
        confirmations += pr.confirmations
        notes += pr.notes
    if part.quantity is None:
        questions.append("Lot quantity not given: enter the typical order quantity.")
    elif part.quantity <= 0:
        questions.append(f"Lot quantity {part.quantity} is not valid.")
    # Planarity guard when routed_panel was explicitly forced on a 3D curved/tapered body
    if family == "routed_panel" and geo.is_planar_constant_thickness is False and not stacked_bodies(geo):
        questions.append("Planarity check: geometry is not a constant-thickness flat sheet (3D curved or tapered "
                         "body); confirm whether 'routed_panel' applies or switch to 'moulded_shell' / "
                         "'cored_control_surface'.")
    # CAD-geometry vs declared mass sanity gate (> 15%)
    mm_warn = mass_mismatch_warning(part, geo, family, density, mat is not None,
                                    pr.spec if pr is not None else None)
    if mm_warn:
        questions.append(mm_warn)
    # Advisory check when shop requires pre-supplied 1:1 cut DXFs on routed panels
    if family == "routed_panel" and verified_cut_dxf_name(part) is None:
        if "require_cut_dxf" in (shop.rules or []):
            questions.append("No 1:1 CNC cut profile DXF attached (cut_dxf_path is empty): attach a verified 1:1 "
                             "cut DXF or confirm generating the cut profile from the approved STEP model.")
        elif part.dxf_controlled:
            notes.append("No 1:1 cut DXF attached (cut_dxf_path empty); CNC router step directs generating a 1:1 "
                         "profile from the approved STEP model rather than citing a scaled drawing-sheet DXF")
    gblock = [f"geometry: {w}" for w in geo.warnings if not w.startswith("faceted model")]
    for w in geo.warnings:
        if w.startswith("faceted model"):
            notes.append(f"Geometry: {w}")
        else:
            questions.append(f"Geometry: {w}.")
    m = measures(part, geo, family, density)
    dims = obb_dims(geo)
    active_facility = _target_facility(part, shop)
    holes = [f.id for f in geo.features if f.kind in HOLE_KINDS]
    base_desc_vals = _desc_values(part, geo, family, m, pr, mat=mat, shop=shop)
    ops: list[Operation] = []
    models: list[str] = []
    n_model = 0
    for step in fam.steps:
        if step.when == "holes" and not holes:
            continue
        if step.when == "inserts" and not insert_count(part, geo, shop):
            continue
        if step.when == "dxf" and not part.dxf_controlled:
            continue
        if step.when == "anneal" and not (pr is not None and any("anneal" in x.lower() for x in pr.spec.post)):
            continue
        if step.when == "structural" and not (pr is not None and pr.structural):
            continue
        if step.when == "cored" and not is_cored_material(part, geo, mat):
            continue
        if step.when == "supports":
            if pr is None:
                continue
            if pr.spec.process not in ("SLS", "MJF") and (pr.spec.supports or "").lower().startswith("none"):
                continue
        wc, via, env_exceeded = pick_checked(shop, step.kind, facility=active_facility, dims=dims)
        kname = kmap[step.kind].name if step.kind in kmap else step.kind
        if wc is None:
            questions.append(f"No work center for {kname.lower()}: add a work center of kind '{step.kind}' "
                             "on the Shop page.")
            continue
        if not active_facility and (wc.facility or "").strip():
            active_facility = wc.facility.strip()
        if via is not None:
            notes.append(f"{kname} is drafted at {wc.id} ({wc.kind}): the shop has no '{step.kind}' work center")
        desc = _fmt_desc(step.description, part, geo, family, m, pr, mat=mat, shop=shop, vals=base_desc_vals)
        fids = [f.id for f in geo.features] if step.makes == "all" else holes if step.makes == "holes" else []
        sm = m
        if step.when == "inserts":
            sm = dict(m, count=float(base_desc_vals["inserts"]))
        reasons = list(gblock)
        if env_exceeded:
            msg = (f"envelope_exceeded: part OBB ({dims[0]:.1f} x {dims[1]:.1f} x {dims[2]:.1f} mm) exceeds "
                   f"{wc.id} max_envelope_mm ({wc.max_envelope_mm[0]:.0f} x {wc.max_envelope_mm[1]:.0f} x "
                   f"{wc.max_envelope_mm[2]:.0f} mm) for {kname.lower()}; split part or assign a larger work center.")
            questions.append(msg)
            reasons.append(msg)
        kind = kmap.get(step.kind)
        if pr is not None and pr.spec.slicer_min and step.kind.startswith("print"):
            # the slicer's own time for the part: route through step_time so batch amortization,
            # load/unload handling, labour share, and setup rules match the time-model path.
            k = kind or kmap.get("print_fdm") or WorkCenterKind(id=step.kind, labour_share=0.05)
            setup, labour, machine, est = step_time(k, wc, sm, quantity=part.quantity,
                                                    run_override=float(pr.spec.slicer_min))
        elif kind is not None and step.kind not in ("inspect", "pack"):
            setup, labour, machine, est = step_time(kind, wc, sm, quantity=part.quantity)
            if step.when == "structural" and pr is not None:
                # tested parts only: the first of the lot and one in every sample_every after it
                q = max(1, part.quantity or 1)
                raw_every = getattr(pr, "sample_every", 1)
                try:
                    every_val = int(raw_every) if raw_every is not None and not isinstance(raw_every, bool) else 0
                except (TypeError, ValueError):
                    every_val = 0
                if every_val <= 0:
                    every = 1
                    msg = (f"Invalid structural sample_every={raw_every!r} (must be >= 1); "
                           "defaulted to 1 (100% lot proof-load testing).")
                    questions.append(msg)
                    reasons.append(msg)
                else:
                    every = every_val
                tests = 1 + (q - 1) // every
                f = tests / q
                labour, machine = labour * f, machine * f
                est = dict(est, tests_per_lot=float(tests), lot=float(q))
            n_model += 1
            models.append(f"{step.kind}: {kind.time_model.replace('_', ' ')}")
        else:
            if kind is None and step.kind not in ("inspect", "pack"):
                msg = f"no time model for {step.kind}; add a WorkCenterKind on the Shop page"
                questions.append(msg)
                reasons.append(msg)
                log.warning("families.routing: %s", msg)
            setup, labour, machine, est = _builtin_time(step.kind, wc, part, geo, mat)
        conf = Confidence(score=0.5 if not reasons else 0.1, ready=not reasons, reasons=reasons, estimates=est)
        ops.append(Operation(seq=10 * (len(ops) + 1), work_center_id=wc.id, process_id=wc.process_id,
                             description=desc, setup_min=round(setup, 2), run_min_per_part=round(labour, 3),
                             machine_min_per_part=round(machine, 3), feature_ids=fids, confidence=conf))
    if n_model:
        confirmations.append(FAMILY_TIMES.format(n=n_model, models=", ".join(dict.fromkeys(models))))
    seen: set[str] = set()
    qs = [q for q in questions if not (q in seen or seen.add(q))]
    return Routing(part_number=part.part_number, revision=part.revision, family=family, operations=ops,
                   questions=qs, confirmations=confirmations, notes=notes,
                   print_spec=pr.spec if pr is not None else None)


def _builtin_time(kind: str, wc: WorkCenter, part: PartInput, geo: PartGeometry, mat: Material | None):
    """Inspection and packing: the machining time model's own (feature count, size)."""
    from mfgr.routing.physics import op_times
    from mfgr.routing.rules import PlannedOp

    tag = {"inspect": "inspect_final", "pack": "pack"}.get(kind)
    if mat is None:  # these standards do not depend on the material: any stands in
        mat = Material(code="-", name="-", density_g_cm3=1.5, machinability=1.0)
    if tag is not None:
        try:
            t, _ = op_times(PlannedOp(tag, wc, ""), part, geo, mat)  # type: ignore[arg-type]
            return t.setup_min, t.labor_min, t.machine_min, {k: round(v, 4) for k, v in t.breakdown.items()}
        except Exception as exc:  # noqa: BLE001 - a fixed standard below, said in the log and the estimate
            log.warning("standard %s time not computed (%s: %s); 5 min standard used", kind, type(exc).__name__, exc)
    run = 5.0
    return wc.default_setup_min, run, run, {"standard_min": run}
