"""Routing of a non-machined family: the family's step template, a work center per step,
and the time model of each step's kind (area-based lay-up, mass-based printing, length-
based routing and trimming, count-based potting, a fixed cure).

Envelope limits do not apply here: they are machine limits of the machining rules (a
2.6 m wound tube is not refused by a 1.2 m mill table). No machining question is asked:
no stock, saw, facing or weld.
"""

from __future__ import annotations

import logging
import re

from mfgr.model import (Confidence, Material, Operation, PartGeometry, PartInput, ProcessFamily, Routing,
                        ShopConfig, WorkCenter, WorkCenterKind)

from . import FALLBACK, _OUTSIDE_WORDS, catalogue, kinds
from .geometry import HOLE_KINDS, hole_count, panel_thickness

#: density used for mass-based times when the material is not in the shop list, g/cm3
log = logging.getLogger(__name__)

DEFAULT_DENSITY = {"routed_panel": 0.6, "printed": 1.25, "moulded_shell": 1.9, "wound_tube": 1.9}

FAMILY_TIMES = ("Process-family times: {n} operation time(s) come from the shop's time model per work-center kind "
                "({models}), with no shop history behind them: confirm the times, or load the shop's job history")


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
    a, b, c = sorted(geo.bbox.size, reverse=True)
    out: dict[str, float] = {"volume": geo.volume_mm3 / 1000.0, "count": float(hole_count(geo))}
    out["mass"] = part.mass_kg if part.mass_kg else out["volume"] * density / 1000.0  # the declared mass first
    if family == "routed_panel":
        t = max(c, 1e-6)
        plan = geo.volume_mm3 / t if geo.volume_mm3 > 0 else a * b
        out["area"] = plan / 1e6
        cut = (geo.surface_area_mm2 - 2.0 * plan) / t if geo.surface_area_mm2 > 0 else 0.0
        out["length"] = max(cut, 2.0 * (a + b)) / 1000.0  # outline plus hole and cut-out walls
    else:
        side = geo.surface_area_mm2 / 2.0 if geo.surface_area_mm2 > 0 else 2.0 * (a * b + b * c + a * c) / 2.0
        out["area"] = side / 1e6
        out["length"] = 2.0 * (a + b) / 1000.0  # trimmed edges: about the envelope perimeter
    return out


_UNIT = {"per_area": ("area", "m2"), "per_mass": ("mass", "kg"), "per_volume": ("volume", "cm3"),
         "per_length": ("length", "m"), "per_count": ("count", "each")}


def step_time(kind: WorkCenterKind, wc: WorkCenter, m: dict[str, float]) -> tuple[float, float, float, dict]:
    """(setup, labour run, machine run) minutes and the estimate breakdown."""
    est: dict[str, float] = {"base_min": kind.base_min}
    run = kind.base_min
    if kind.time_model in _UNIT:
        key, _ = _UNIT[kind.time_model]
        run += kind.rate * m[key]
        est[f"measure_{key}"] = round(m[key], 4)
        est["rate"] = kind.rate
    setup = kind.setup_min if kind.setup_min > 0 else wc.default_setup_min
    labour = run * max(0.0, min(1.0, kind.labour_share))
    return setup, labour, run, est


def pick(shop: ShopConfig, kind: str) -> tuple[WorkCenter | None, str | None]:
    """The work center for a step: the cheapest of its own kind, else a fallback kind (an
    outside one only when its name says the process). No envelope check (see module doc)."""
    def cheapest(ws):
        return min(ws, key=lambda w: (w.machine_rate_per_hr, w.id)) if ws else None

    own = cheapest([w for w in shop.work_centers if w.kind == kind])
    if own is not None:
        return own, None
    for alt in FALLBACK.get(kind, ()):
        ws = [w for w in shop.work_centers if w.kind == alt]
        if alt == "outside":
            words = _OUTSIDE_WORDS.get(kind, (kind,))
            ws = [w for w in ws if any(x in f"{w.name} {w.process_name}".lower() for x in words)]
        w = cheapest(ws)
        if w is not None:
            return w, alt
    return None, None


INSERT_WORDS = ("insert", "potted", "potting", "bush")
INSERT_HOLE_MAX_MM = 12.0  # a potted insert's hole; larger holes are lightening holes or passages


def insert_holes(part: PartInput, geo: PartGeometry) -> list[str]:
    """The holes that take potted inserts: none unless the print calls for inserts (a
    lightening hole is never potted); then the holes up to INSERT_HOLE_MAX_MM, else all.
    A printed part's post-processing list counts as the print."""
    from .printing import post_words

    text = " ".join([part.finish or "", *part.notes, *(r.feature for r in part.requirements),
                     post_words(part.print_spec)]).lower()
    if not any(w in text for w in INSERT_WORDS):
        return []
    holes = [f for f in geo.features if f.kind in HOLE_KINDS]
    small = [f.id for f in holes if 0 < f.params.get("diameter", 0.0) <= INSERT_HOLE_MAX_MM]
    return small or [f.id for f in holes]


_INSERT_N = re.compile(r"(?:^|\s)[xX]\s?(\d+)\b|\b(\d+)\s?[xX](?:\s|$)")


def insert_count(part: PartInput, geo: PartGeometry) -> int:
    """Inserts to fit: the count a printed part's post-processing states ("heat-set inserts
    M4 x2"), else one per insert hole."""
    for p in (part.print_spec.post if part.print_spec else []):
        if "insert" in p.lower() and (m := _INSERT_N.search(p)):
            return int(m.group(1) or m.group(2))
    return len(insert_holes(part, geo))


def _fmt_desc(text: str, part: PartInput, geo: PartGeometry, family: str, m: dict[str, float],
              pr=None) -> str:
    t = wall_thickness(part, geo, family)
    holes = int(m["count"])
    # the sheet by its thickness: the material itself is the part's material field (a long
    # laminate description makes an unreadable operation line)
    sheet = f" ({t:g} mm)" if t else ""
    per_dxf = ""
    if part.dxf_controlled:
        per_dxf = f" per {part.dxf_file or 'the DXF cut file'}"
    core = " (exposed core)" if geo.members or "core" in (part.material or "").lower() or "sandwich" in (
        part.material or "").lower() else ""
    vals = {"sheet": sheet, "per_dxf": per_dxf, "core": core, "holes": holes,
            "inserts": insert_count(part, geo),
            "material": f" in {part.material}" if part.material else "",
            "mass": f", about {m['mass'] * 1000:.0f} g" if m["mass"] > 0 else "",
            "thickness": f"{t:.2f} mm " if t else "",
            "area": f"{m['area']:.3f} m2"}
    if pr is not None:  # a printed part: the resolved print spec (mfgr.families.printing)
        from .printing import anneal_text, proof_text, settings_text

        sp = pr.spec
        st = settings_text(sp)
        mat = sp.material or part.material
        vals.update(process=sp.process or "FDM", settings=f": {st}" if st else "",
                    material=f" in {mat}" + (f" ({sp.grade})" if sp.grade else "") if mat else "",
                    proof=proof_text(pr), anneal=anneal_text(sp) or "Anneal",
                    cleanup=("Depowder and bead-blast" if sp.process in ("SLS", "MJF") else
                             "Remove the brim and clean up (no supports)" if (sp.supports or "").startswith("none")
                             else "Remove supports and clean up"))
        if sp.printer:
            vals["process"] = f"{vals['process']}, {sp.printer}"
    else:
        vals.update(process="FDM", settings="", proof="Proof-load test", anneal="Anneal",
                    cleanup="Remove supports and clean up")
    try:
        return text.format(**vals)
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
    gblock = [f"geometry: {w}" for w in geo.warnings if not w.startswith("faceted model")]
    for w in geo.warnings:
        if w.startswith("faceted model"):
            notes.append(f"Geometry: {w}")
        else:
            questions.append(f"Geometry: {w}.")
    m = measures(part, geo, family, density)
    holes = [f.id for f in geo.features if f.kind in HOLE_KINDS]
    ops: list[Operation] = []
    models: list[str] = []
    n_model = 0
    for step in fam.steps:
        if step.when == "holes" and not holes:
            continue
        if step.when == "inserts" and not insert_count(part, geo):
            continue
        if step.when == "dxf" and not part.dxf_controlled:
            continue
        if step.when == "anneal" and not (pr is not None and any("anneal" in x.lower() for x in pr.spec.post)):
            continue
        if step.when == "structural" and not (pr is not None and pr.structural):
            continue
        wc, via = pick(shop, step.kind)
        kname = kmap[step.kind].name if step.kind in kmap else step.kind
        if wc is None:
            questions.append(f"No work center for {kname.lower()}: add a work center of kind '{step.kind}' "
                             "on the Shop page.")
            continue
        if via is not None:
            notes.append(f"{kname} is drafted at {wc.id} ({wc.kind}): the shop has no '{step.kind}' work center")
        desc = _fmt_desc(step.description, part, geo, family, m, pr)
        fids = [f.id for f in geo.features] if step.makes == "all" else holes if step.makes == "holes" else []
        sm = m
        if step.when == "inserts":
            sm = dict(m, count=float(insert_count(part, geo)))
        reasons = list(gblock)
        kind = kmap.get(step.kind)
        if pr is not None and pr.spec.slicer_min and step.kind.startswith("print"):
            # the slicer's own time for the part: no estimate to confirm
            machine = float(pr.spec.slicer_min)
            k = kind or kmap.get("print_fdm")
            share = max(0.0, min(1.0, k.labour_share)) if k else 0.05
            setup = (k.setup_min if k and k.setup_min > 0 else wc.default_setup_min)
            labour, est = machine * share, {"slicer_min": round(machine, 2)}
        elif kind is not None and step.kind not in ("inspect", "pack"):
            setup, labour, machine, est = step_time(kind, wc, sm)
            if step.when == "structural" and pr is not None:
                # tested parts only: the first of the lot and one in every sample_every after it
                q = max(1, part.quantity or 1)
                tests = 1 + (q - 1) // pr.sample_every
                f = tests / q
                labour, machine = labour * f, machine * f
                est = dict(est, tests_per_lot=float(tests), lot=float(q))
            n_model += 1
            models.append(f"{step.kind}: {kind.time_model.replace('_', ' ')}")
        else:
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
