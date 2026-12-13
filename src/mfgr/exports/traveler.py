"""Shop-floor traveler (job router) PDF from a draft, via reportlab (BSD).

Page 1+: header (part, revision, material, finish, process-appropriate stock /
procurement / print / laminate block, owner, project, process family/spec, notes,
lot size, a fitted Code 128 barcode of the part number and revision, blanks for
job number and due date), the operation list with setup, run per part and lot
hours (respecting batch thermal/cure steps), and sign-off columns (operator,
date, qty good, qty scrap). Then the inspection checks in strict ascending
balloon order: characteristic number as ballooned on the drawing, requirement in
mm or inches, wrapped gauge, wrapped sampling and a result box. A printed part
adds a print record: the print settings with their sources, and sign-off blanks
per print (printer ID, spool / lot, plate position, actual print time, mass).

A draft that is not approved prints with a red NOT APPROVED watermark on every
page and the reason in the header: a traveler is only for the floor once a
named engineer has approved the content. A draft that a newer revision has
superseded prints with a SUPERSEDED watermark and the newer revision's id, so a
reprint of an old traveler is visible on the floor. Every page footer carries
the print control: printed at, printed by, draft id and the approval hash.

    write_traveler(draft, path, shop=None, units="mm", page=None, printed=PrintInfo(...))
"""

from __future__ import annotations

import math
import os
import re
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

from mfgr.model import Draft, ShopConfig, answered_questions

from . import units as U
from ._common import (
    PrintInfo,
    approval_stamp,
    balloon_sort_key,
    balloons,
    batch_count,
    char_number,
    effective_family,
    find_wc,
    is_batch_cure,
    is_outside,
    lookup_material,
    shop_currency,
    shop_units,
    wc_name,
)

#: Minimum and maximum Code-128 module widths (pt) for normal scaling inside the barcode cell.
BARCODE_MIN_WIDTH_PT = 0.45
BARCODE_MAX_WIDTH_PT = 0.90
BARCODE_CELL_MM = 50.0
BARCODE_INNER_MARGIN_PT = 4.5

_PROC_SPEC_RE = re.compile(r"^\s*process\s+spec\s*:\s*(.+?)\s*$", re.I)

_FAMILY_LABELS = {
    "machined": "Machined",
    "sheet_metal": "Sheet metal",
    "routed_panel": "Routed panel",
    "printed": "3D printed",
    "moulded_shell": "Moulded shell",
    "wound_tube": "Filament-wound tube",
    "cored_control_surface": "Cored control surface",
    "buy": "Purchased (Buy)",
    "consumable": "Consumable",
}


def _esc(text: object) -> str:
    return _xml_escape(str(text if text is not None else ""))


def resolve_page(shop: ShopConfig | None = None, units: U.Units = "mm", page: str | None = None) -> str:
    """Resolve traveler page size ('a4' or 'letter').

    Defaults to ISO A4 whenever the shop (or export) uses metric millimetres,
    keeping US Letter only when the shop uses inches or the caller overrides ``page``.
    """
    if page is not None and str(page).strip():
        return "letter" if str(page).strip().lower() == "letter" else "a4"
    return "letter" if shop_units(shop, default=units) == "in" else "a4"


def fit_barcode(
    value: str,
    cell_width_pt: float,
    bar_height_pt: float,
    margin_pt: float = BARCODE_INNER_MARGIN_PT,
):
    """Build a ReportLab Code-128 barcode scaled to fit strictly inside ``cell_width_pt``.

    Clamps ``barWidth`` to ``[0.45, 0.9]`` pt whenever the encoded symbol fits within
    ``cell_width_pt - 2 * margin_pt``. For extraordinarily long identifiers that exceed
    the cell even at ``0.45`` pt, scales further down (floor ``0.25`` pt) so bars never
    clip past the cell border.
    """
    from reportlab.graphics.barcode import code128

    avail = max(10.0, float(cell_width_pt) - 2.0 * float(margin_pt))
    probe = code128.Code128(value, barHeight=bar_height_pt, barWidth=1.0, quiet=False)
    modules = float(probe.width) if probe.width > 0 else 1.0
    ideal_bw = avail / modules
    if modules * BARCODE_MIN_WIDTH_PT <= avail + 1e-6:
        bw = max(BARCODE_MIN_WIDTH_PT, min(BARCODE_MAX_WIDTH_PT, ideal_bw))
    else:
        bw = max(0.25, ideal_bw)
    bc = code128.Code128(value, barHeight=bar_height_pt, barWidth=bw, quiet=False)
    if bc.width > avail + 1e-6 and bc.width > 0:
        bw = max(0.20, bw * (avail / bc.width) * 0.995)
        bc = code128.Code128(value, barHeight=bar_height_pt, barWidth=bw, quiet=False)
    return bc


def lot_hours(
    setup_min: float,
    run_min: float,
    machine_min: float,
    qty: int | None,
    *,
    batch_mode: bool = False,
    batch_capacity: int | None = None,
    step: object | None = None,
    wc: object | None = None,
) -> float | None:
    """Setup plus the lot at the longer of labor-run and machine-run, in hours.

    When a thermal/cure operation runs as a batch (explicit ``batch_mode``,
    ``cure_batch_capacity`` / ``batch_capacity``, or an unattended ``cure`` work center),
    the cycle time multiplies by the batch count ``ceil(qty / capacity)`` (default 1 batch)
    instead of multiplying the oven cycle by every part in the lot.
    """
    if qty is None or qty <= 0:
        return None
    eff_batch = bool(batch_mode)
    cap = batch_capacity if (batch_capacity is not None and batch_capacity > 0) else None
    if cap is not None:
        eff_batch = True
    if step is not None or wc is not None:
        probe_step = step if step is not None else _StepProxy(run_min, machine_min)
        sb, sc = is_batch_cure(probe_step, wc, qty)
        if sb:
            eff_batch = True
        if cap is None and sc is not None:
            cap = sc
    if eff_batch:
        batches = batch_count(qty, cap)
        return (setup_min + batches * max(run_min, machine_min)) / 60.0
    return (setup_min + qty * max(run_min, machine_min)) / 60.0


class _StepProxy:
    """Minimal Operation duck-type fallback when probing batch-cure rules from timing alone."""

    confidence = None
    batch_amortized: bool = False
    batch_mode: bool = False
    cure_batch_capacity: int | None = None
    batch_capacity: int | None = None

    def __init__(self, run_min: float, machine_min: float) -> None:
        self.run_min_per_part = run_min
        self.machine_min_per_part = machine_min

    def __getattr__(self, _name: str) -> None:
        return None


def material_text(d: Draft, shop: ShopConfig | None = None) -> str:
    """Human-readable material field without ever printing raw 'NOT SET'."""
    fam = effective_family(d)
    raw = (d.part.material or "").strip()
    if raw:
        mat = lookup_material(d.part, shop)
        if mat is not None and mat.name and mat.name.lower() not in raw.lower():
            return f"{raw} ({mat.name})"
        return raw
    if fam in ("buy", "consumable", "assembly"):
        return "Per MPN / Spec"
    sp = d.routing.print_spec or d.part.print_spec
    if fam == "printed" and sp is not None and (sp.material or "").strip():
        return sp.material.strip()
    return "TBD (Hold)"


def _part_mass_text(d: Draft, shop: ShopConfig | None = None) -> str:
    mass_kg = d.part.mass_kg
    if mass_kg is None and d.geometry.volume_mm3 > 0:
        mat = lookup_material(d.part, shop)
        if mat is not None and mat.density_g_cm3 > 0:
            mass_kg = (d.geometry.volume_mm3 / 1000.0) * mat.density_g_cm3 / 1000.0
    if mass_kg is None or not math.isfinite(mass_kg) or mass_kg <= 0:
        return ""
    if mass_kg < 1.0:
        return f"{mass_kg * 1000.0:.1f} g"
    return f"{mass_kg:.3f} kg"


def _extract_process_spec(d: Draft) -> tuple[str, list[str]]:
    """Return ``(process_spec, remaining_notes)`` without losing or duplicating notes."""
    direct = (getattr(d.part, "process_spec", None) or getattr(d.part, "spec", None) or "").strip()
    spec = direct
    notes: list[str] = []
    for raw in d.part.notes or []:
        text = (raw or "").strip()
        if not text:
            continue
        m = _PROC_SPEC_RE.match(text)
        if m and not spec:
            spec = m.group(1).strip()
            continue
        if m and m.group(1).strip().lower() == spec.lower():
            continue
        notes.append(text)
    return spec, notes


def header_metadata(d: Draft, shop: ShopConfig | None = None) -> dict[str, object]:
    """Structured header metadata (defensive getattr for Gate M1 optional fields)."""
    fam = effective_family(d)
    owner = (
        (d.part.customer or "").strip()
        or (getattr(d.part, "owner", None) or "").strip()
        or ((shop.title_block.owner or "").strip() if shop is not None and shop.title_block is not None else "")
    )
    proj = (d.part.project or "").strip()
    variant = (d.part.variant or "").strip()
    if proj and variant and variant.lower() not in proj.lower():
        proj = f"{proj} [{variant}]"
    elif not proj and variant:
        proj = variant

    fam_label = _FAMILY_LABELS.get(fam, fam.replace("_", " ").capitalize())
    fam_display = f"{fam_label} ({fam})" if fam not in fam_label.lower() else fam_label
    proc_spec, notes = _extract_process_spec(d)
    ply_schedule = (getattr(d.part, "ply_schedule", None) or "").strip()
    cure_cycle = (getattr(d.part, "cure_cycle", None) or "").strip()
    return {
        "family": fam,
        "process_family": fam_display,
        "owner": owner,
        "project": proj,
        "process_spec": proc_spec,
        "ply_schedule": ply_schedule,
        "cure_cycle": cure_cycle,
        "notes": notes,
        "mass": _part_mass_text(d, shop),
    }


def stock_block(d: Draft, shop: ShopConfig | None = None, units: U.Units = "mm") -> tuple[str, str]:
    """Process-appropriate stock / procurement / print / laminate summary ``(label, value)``.

    Never emits bogus billet or bar-stock dimensions on ``buy``, ``printed``,
    ``moulded_shell``, ``wound_tube``, ``cored_control_surface``, or ``consumable`` items.
    """
    fam = effective_family(d)
    p = d.part
    g = d.geometry

    if fam == "buy":
        bits = [f"Supplier: {p.supplier or 'TBD'}", f"MPN: {p.mpn or 'TBD'}"]
        uc = getattr(p, "unit_cost", None)
        if uc is not None and not isinstance(uc, bool):
            try:
                ucf = float(uc)
            except (TypeError, ValueError):
                ucf = float("nan")
            if math.isfinite(ucf) and ucf >= 0.0:
                bits.append(f"Unit cost: {shop_currency(shop, p)} {ucf:.2f}")
        proc_spec, _ = _extract_process_spec(d)
        if proc_spec:
            bits.append(f"Receiving: {proc_spec}; CoC required")
        else:
            bits.append("Receiving: CoC & incoming inspection required")
        return "Procurement", " | ".join(bits)

    if fam == "consumable":
        bits: list[str] = []
        if p.supplier:
            bits.append(f"Supplier: {p.supplier}")
        if p.mpn:
            bits.append(f"MPN: {p.mpn}")
        unit = (getattr(p, "unit", None) or "").strip()
        if unit:
            bits.append(f"UoM: {unit}")
        spec = (getattr(p, "spec", None) or getattr(p, "process_spec", None) or "").strip()
        if spec:
            bits.append(f"Spec: {spec}")
        shelf = getattr(p, "shelf_life_days", None)
        if shelf is not None:
            bits.append(f"Shelf life: {shelf} d")
        storage = (getattr(p, "storage_temp", None) or "").strip()
        if storage:
            bits.append(f"Storage: {storage}")
        uc = getattr(p, "unit_cost", None)
        if uc is not None and not isinstance(uc, bool):
            try:
                ucf = float(uc)
            except (TypeError, ValueError):
                ucf = float("nan")
            if math.isfinite(ucf) and ucf >= 0.0:
                bits.append(f"Unit cost: {shop_currency(shop, p)} {ucf:.2f}")
        if not bits:
            bits.append("Lot / expiry & CoC verification on receipt")
        return "Consumable", " | ".join(bits)

    if fam == "printed":
        sp = d.routing.print_spec or p.print_spec
        bits = []
        proc = (sp.process if sp and sp.process else "TBD (Hold)")
        if sp and sp.printer:
            proc += f" ({sp.printer})"
        bits.append(f"Process: {proc}")
        pmat = (sp.material if sp and sp.material else p.material) or "TBD"
        if sp and sp.grade:
            pmat += f" ({sp.grade})"
        bits.append(f"Material: {pmat}")
        spec_parts = []
        if sp and sp.layer_mm:
            spec_parts.append(f"Layer {U.length(sp.layer_mm, units, decimals=2 if units == 'mm' else 3)} {units}")
        if sp and sp.infill_pct is not None:
            pat = f" {sp.infill_pattern}" if sp.infill_pattern else ""
            spec_parts.append(f"Infill {sp.infill_pct:g}%{pat}")
        if sp and sp.orientation:
            spec_parts.append(f"Orient {sp.orientation.upper()} up")
        if spec_parts:
            bits.append(", ".join(spec_parts))
        mass = _part_mass_text(d, shop)
        if mass:
            bits.append(f"Filament mass: ~{mass}")
        return "Print Spec", " | ".join(bits)

    if fam in ("moulded_shell", "wound_tube", "cored_control_surface"):
        bits = []
        ply = (getattr(p, "ply_schedule", None) or "").strip()
        if ply:
            bits.append(f"Ply schedule: {ply}")
        elif p.shell_thickness_mm:
            bits.append(f"Laminate wall: {U.length(p.shell_thickness_mm, units)} {units}")
        cure = (getattr(p, "cure_cycle", None) or "").strip()
        if cure:
            bits.append(f"Cure: {cure}")
        else:
            cure_min = getattr(p, "cure_min", None)
            if cure_min not in (None, ""):
                try:
                    cm = float(cure_min)
                except (TypeError, ValueError):
                    bits.append(f"Cure: {cure_min}")
                else:
                    if math.isfinite(cm) and cm > 0:
                        bits.append(f"Cure: {cm:g} min")
        core = (getattr(p, "core_material", None) or "").strip()
        if not core:
            mat = lookup_material(p, shop)
            if mat is not None and (
                getattr(mat, "is_cored", False)
                or any(w in mat.name.lower() for w in ("pvc", "foam", "core", "honeycomb", "sandwich"))
            ):
                core = mat.name
        if core:
            bits.append(f"Core: {core}")
        tooling = (
            (getattr(p, "mold_ref", None) or "").strip()
            or (getattr(p, "mandrel_ref", None) or "").strip()
            or (getattr(p, "tooling_ref", None) or "").strip()
        )
        if tooling:
            bits.append(f"Tooling: {tooling}")
        elif fam == "wound_tube":
            bits.append("Mandrel: per drawing / spec")
        elif fam == "moulded_shell":
            bits.append("Mould: per drawing / spec")
        if not ply and not p.shell_thickness_mm and g.surface_area_mm2 > 0:
            bits.append(f"Lay-up area: ~{g.surface_area_mm2 / 2e6:.3f} m2")
        return "Laminate / Tooling", " | ".join(bits) if bits else "Per laminate specification"

    # routed_panel / sheet_metal / machined
    if fam not in ("routed_panel", "sheet_metal"):
        if g.stock is None or not g.stock_size_mm or len(g.stock_size_mm) != 3 or any(
            not math.isfinite(float(x)) or float(x) <= 0 for x in g.stock_size_mm
        ):
            return ("Stock Blank", "TBD (Hold) - confirm billet size")
        form = g.stock.value.replace("_", " ")
    else:
        if not g.stock_size_mm or len(g.stock_size_mm) != 3:
            return ("Stock Blank", "TBD (Hold) - confirm sheet size")
        form = "sheet"
    dims = " x ".join(U.length(x, units) for x in g.stock_size_mm)
    val = f"{dims} {units} {form}"
    nom_t = p.shell_thickness_mm or g.sheet_thickness_mm
    if fam in ("routed_panel", "sheet_metal") and nom_t is not None and nom_t > 0:
        if all(abs(x - nom_t) > 0.05 for x in g.stock_size_mm):
            val += f" (nominal thickness {U.length(nom_t, units)} {units})"
    return "Stock Blank", val


def traveler_rows(d: Draft, shop: ShopConfig | None = None) -> list[list[str]]:
    """The operation table (testable without a PDF)."""
    nums = char_number(d)
    bl_map = balloons(d)
    by_id = {c.id: c for c in d.inspection.characteristics}
    rows = []
    for op in sorted(d.routing.operations, key=lambda o: o.seq):
        wc = find_wc(op, shop)
        lh = lot_hours(op.setup_min, op.run_min_per_part, op.machine_min_per_part, d.part.quantity, step=op, wc=wc)
        ordered_cids = sorted(
            op.inspection_characteristic_ids,
            key=lambda cid: balloon_sort_key(by_id[cid], bl_map) if cid in by_id else (1, 1, 0, cid),
        )
        checks = ", ".join(nums.get(c, c) for c in ordered_cids)
        desc = op.description + (" [OUTSIDE: PO required]" if is_outside(op, shop) else "")
        rows.append([str(op.seq), f"{op.work_center_id}\n{wc_name(op, shop)}", desc,
                     f"{op.setup_min:.1f}", f"{max(op.run_min_per_part, op.machine_min_per_part):.2f}",
                     "-" if lh is None else f"{lh:.2f}", checks, "", "", "", ""])
    return rows


def inspection_rows(d: Draft, units: U.Units = "mm") -> list[dict[str, object]]:
    """Inspection checks strictly sorted in ascending balloon order (unballooned last)."""
    nums = char_number(d)
    bl_map = balloons(d)
    ordered = sorted(d.inspection.characteristics, key=lambda c: balloon_sort_key(c, bl_map))
    out: list[dict[str, object]] = []
    for c in ordered:
        req_obj, warn = U.requirement_with_mm_fallback(c, units)
        if warn is None:
            req = req_obj.text()
        elif "zone too small" in warn or "closes when rounded" in warn:
            req = req_obj.text() + " (mm: zone too small for inch rounding)"
        else:
            req = req_obj.text() + f" ({warn})"
        samp = sampling_text(c.sampling.kind, c.sampling.n)
        info = bl_map.get(c.id)
        out.append({
            "op": "-" if c.operation_seq is None else str(c.operation_seq),
            "no": nums[c.id],
            "balloon": info[0] if info is not None else None,
            "characteristic": c.description,
            "requirement": req,
            "gauge": c.gauge,
            "sampling": samp + (" KEY" if c.critical else ""),
            "critical": c.critical,
            "id": c.id,
        })
    return out


#: what the operator records for every print of a printed part
PRINT_SIGNOFF = ("Printer ID", "Spool / lot", "Plate position", "Actual print time (min)", "Mass (g)", "By / date")


def print_record_rows(d: Draft) -> list[list[str]]:
    """The print settings of a printed part as (setting, value, source) rows; empty for
    any other part (testable without a PDF)."""
    from mfgr.families.printing import setting_pairs

    sp = d.routing.print_spec
    if sp is None:
        return []
    key = {"Printer": "printer", "Process": "process", "Material": "material", "Nozzle": "nozzle_mm",
           "Layer height": "layer_mm", "Walls": "walls", "Top / bottom layers": "top_layers", "Infill": "infill_pct",
           "Build orientation": "orientation", "Supports": "supports", "Post-processing": "post"}
    rows = [[k, v, sp.sources.get(key.get(k, ""), "")] for k, v in setting_pairs(sp)]
    if sp.structural:
        from mfgr.families.printing import load_name

        load = (f"{sp.load_n:g} N " if sp.load_n else "") + (f"along {load_name(sp.load_direction)}"
                                                           if sp.load_direction is not None else "direction not stated")
        rows.append(["Structural", load, sp.sources.get("structural", "")])
    if sp.slicer_min:
        rows.append(["Slicer time per part", f"{sp.slicer_min:.0f} min", sp.sources.get("slicer_min", "")])
    return rows


def sampling_text(kind: str, n: int | None) -> str:
    return {"all": "100%", "first_last": "first + last"}.get(kind) or (
        f"first + 1 in {n}" if kind == "every_n" and n else kind)


def answered_rows(d: Draft) -> list[list[str]]:
    """Questions answered with a reason (geometry, route): question, reason, by and date. The floor
    sees what the reviewer decided the model or route does not show."""
    done = answered_questions(d)
    return [[q, done[q].get("reason") or "", done[q].get("by") or "", str(done[q].get("at") or "")[:10]]
            for q in d.routing.questions if q in done]


def control_text(d: Draft, printed: PrintInfo | None = None, content_sha256: str | None = None) -> dict:
    """The traveler's document-control text: header stamp, page footer and watermark.
    A superseded draft wins over an unapproved one: the watermark says SUPERSEDED."""
    printed = printed or PrintInfo()
    approved, stamp = approval_stamp(d, content_sha256)
    superseded = printed.superseded_text()
    if superseded:
        stamp = f"{superseded}. {stamp}"
    footer = f"{d.part.part_number} rev {d.part.revision}  |  draft {d.id}"
    if content_sha256:
        footer += f"  |  sha256 {content_sha256}"
    footer += f"  |  {printed.line()}"
    watermark = "SUPERSEDED" if superseded else (None if approved else "NOT APPROVED")
    return {"approved": approved, "stamp": stamp, "superseded": superseded, "footer": footer,
            "watermark": watermark}


def _print_signoff_headers(d: Draft, shop: ShopConfig | None = None) -> tuple[str, ...]:
    """Match print sign-off mass column header to the traveler's formatted mass unit."""
    mass_text = _part_mass_text(d, shop)
    if mass_text.endswith(" kg"):
        return tuple("Mass (kg)" if col == "Mass (g)" else col for col in PRINT_SIGNOFF)
    return PRINT_SIGNOFF


def write_traveler(d: Draft, path: str | Path, shop: ShopConfig | None = None, units: U.Units = "mm",
                   page: str | None = None, content_sha256: str | None = None,
                   printed: PrintInfo | None = None, invariant: bool = False,
                   root: str | Path | None = None) -> Path:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape, letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    raw_path = Path(path)
    if ".." in raw_path.parts:
        raise ValueError(f"traveler path must not contain '..' segments: {path!r}")
    if root is not None:
        root_dir = Path(root).resolve()
        if raw_path.is_absolute():
            p = raw_path.resolve()
        else:
            p = (root_dir / raw_path).resolve()
        if not p.is_relative_to(root_dir):
            raise ValueError(f"traveler path {path!r} escapes root {str(root_dir)!r}")
    else:
        p = raw_path

    eff_page = resolve_page(shop, units, page)
    size = landscape(letter if eff_page == "letter" else A4)
    margin_lr = 12 * mm
    usable_w = size[0] - 2 * margin_lr
    bc_col_w = BARCODE_CELL_MM * mm

    ctl = control_text(d, printed, content_sha256)
    approved, stamp, superseded = ctl["approved"], ctl["stamp"], ctl["superseded"]
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=7.5, leading=9.2)
    cell = styles["BodyText"].clone("cell", fontSize=8, leading=9.8)
    title_style = styles["Heading2"].clone("traveler_title", spaceBefore=0, spaceAfter=0)
    p.parent.mkdir(parents=True, exist_ok=True)
    tb = shop.title_block if shop is not None else None

    def decorate(canvas, doc):
        canvas.saveState()
        if tb is not None:
            if tb.pdf_creator:
                canvas.setCreator(tb.pdf_creator)
            if tb.pdf_producer:
                canvas.setProducer(tb.pdf_producer)
            if tb.pdf_author:
                canvas.setAuthor(tb.pdf_author)
        canvas.setFont("Helvetica", 7)
        footer = ctl["footer"]
        canvas.drawString(margin_lr, 7 * mm, footer)
        canvas.drawRightString(size[0] - margin_lr, 7 * mm, f"page {doc.page}")
        if ctl["watermark"]:
            canvas.setFillColor(colors.Color(0.8, 0, 0, alpha=0.18))
            canvas.setFont("Helvetica-Bold", 72)
            canvas.translate(size[0] / 2, size[1] / 2)
            canvas.rotate(30)
            canvas.drawCentredString(0, 0, ctl["watermark"])
        canvas.restoreState()

    fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=f".{p.stem}.", suffix=".tmp")
    os.close(fd)
    doc = SimpleDocTemplate(tmp_name, pagesize=size, leftMargin=margin_lr, rightMargin=margin_lr,
                            topMargin=10 * mm, bottomMargin=12 * mm,
                            title=f"Traveler {d.part.part_number} rev {d.part.revision}",
                            invariant=1 if invariant else None)  # invariant: no creation date or random id

    meta = header_metadata(d, shop)
    fam = str(meta["family"])
    stock_lbl, stock_val = stock_block(d, shop, units)
    mat_val = material_text(d, shop)
    raw_finish = (d.part.finish or "").strip()
    if not raw_finish or raw_finish.lower() == "none":
        finish_val = "Per MPN" if fam in ("buy", "consumable") else "-"
    else:
        finish_val = raw_finish
    qty = "-" if d.part.quantity is None else str(d.part.quantity)
    bc = fit_barcode(f"{d.part.part_number}|{d.part.revision}", bc_col_w, 10 * mm, BARCODE_INNER_MARGIN_PT)

    head = [
        [Paragraph(f"<b>TRAVELER</b>  {_esc(d.part.part_number)}  rev {_esc(d.part.revision)}", title_style), "", bc],
        [Paragraph(f"<b>Description</b> {_esc(d.part.description or '-')}", cell),
         Paragraph(f"<b>Material</b> {_esc(mat_val)}", cell),
         Paragraph(f"<b>Lot qty</b> {_esc(qty)}", cell)],
        [Paragraph(f"<b>{_esc(stock_lbl)}</b> {_esc(stock_val)}", cell),
         Paragraph(f"<b>Finish</b> {_esc(finish_val)}", cell),
         Paragraph("<b>Job no.</b> ____________<br/><b>Due</b> ______________", cell)],
    ]
    ht_style = [
        ("SPAN", (0, 0), (1, 0)),
        ("BOX", (0, 0), (-1, -1), 0.8, colors.black),
        ("INNERGRID", (0, 1), (-1, -1), 0.3, colors.grey),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (2, 0), (2, 0), "CENTER"),
        ("LEFTPADDING", (2, 0), (2, 0), 4),
        ("RIGHTPADDING", (2, 0), (2, 0), 4),
        ("TOPPADDING", (2, 0), (2, 0), 3),
        ("BOTTOMPADDING", (2, 0), (2, 0), 3),
    ]

    if meta["owner"] or meta["project"]:
        r_idx = len(head)
        head.append([
            Paragraph(f"<b>Owner / Programme</b> {_esc(meta['owner'] or '-')}", cell),
            Paragraph(f"<b>Project</b> {_esc(meta['project'] or '-')}", cell),
            "",
        ])
        ht_style.append(("SPAN", (1, r_idx), (2, r_idx)))

    head.append([
        Paragraph(f"<b>Process Family</b> {_esc(meta['process_family'])}", cell),
        Paragraph(f"<b>Process Spec</b> {_esc(meta['process_spec'] or '-')}", cell),
        Paragraph(f"<b>Mass</b> {_esc(meta['mass'] or '-')}", cell),
    ])

    # Show dedicated Ply Schedule / Cure Cycle row when populated and not already inside Laminate / Tooling
    if (meta["ply_schedule"] or meta["cure_cycle"]) and fam not in (
        "moulded_shell",
        "wound_tube",
        "cored_control_surface",
    ):
        r_idx = len(head)
        head.append([
            Paragraph(f"<b>Ply Schedule</b> {_esc(meta['ply_schedule'] or '-')}", cell),
            Paragraph(f"<b>Cure Cycle</b> {_esc(meta['cure_cycle'] or '-')}", cell),
            "",
        ])
        ht_style.append(("SPAN", (1, r_idx), (2, r_idx)))

    notes_list = meta["notes"]
    if isinstance(notes_list, list) and notes_list:
        r_idx = len(head)
        joined_notes = "  |  ".join(str(n) for n in notes_list)
        head.append([Paragraph(f"<b>Notes</b> {_esc(joined_notes)}", small), "", ""])
        ht_style.append(("SPAN", (0, r_idx), (2, r_idx)))

    stamp_row = len(head)
    head.append([Paragraph(f"<b>{_esc(stamp)}</b>", cell), "", ""])
    ht_style += [
        ("SPAN", (0, stamp_row), (2, stamp_row)),
        ("BACKGROUND", (0, stamp_row), (-1, stamp_row),
         colors.white if approved and not superseded else colors.Color(1, 0.9, 0.6)),
        ("TEXTCOLOR", (0, stamp_row), (-1, stamp_row),
         colors.black if approved and not superseded else colors.Color(0.75, 0, 0)),
    ]

    mid_col_w = 95 * mm
    left_col_w = usable_w - mid_col_w - bc_col_w
    ht = Table(head, colWidths=[left_col_w, mid_col_w, bc_col_w])
    ht.setStyle(TableStyle(ht_style))

    cols = ["Op", "Work center", "Operation", "Setup\nmin", "Run\nmin/pt", "Lot\nhrs", "Checks\n(balloons)",
            "Operator", "Date", "Qty\ngood", "Qty\nscrap"]
    rows = [[Paragraph(_esc(c).replace("\n", "<br/>"), cell) if i in (1, 2, 6) else c for i, c in enumerate(r)]
            for r in traveler_rows(d, shop)]
    op_fixed_w = (11 + 34 + 14 + 14 + 13 + 28 + 24 + 18 + 12 + 12) * mm
    op_desc_w = max(60 * mm, usable_w - op_fixed_w)
    ot = Table([cols] + rows, repeatRows=1,
               colWidths=[11 * mm, 34 * mm, op_desc_w, 14 * mm, 14 * mm, 13 * mm, 28 * mm, 24 * mm, 18 * mm,
                          12 * mm, 12 * mm])
    ot.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5), ("FONT", (0, 1), (-1, -1), "Helvetica", 8),
        ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (3, 1), (5, -1), "RIGHT"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.Color(0.97, 0.97, 0.97)]),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 8),
    ]))

    story = [ht, Spacer(1, 4 * mm), ot]

    chk = [["Op", "No.", "Characteristic", "Requirement", "Gauge", "Sampling", "Result", "By"]]
    style = [("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5), ("FONT", (0, 1), (-1, -1), "Helvetica", 7.5),
             ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
             ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
    for item in inspection_rows(d, units):
        if item["critical"]:
            style.append(("BACKGROUND", (0, len(chk)), (-1, len(chk)), colors.Color(1, 0.95, 0.8)))
        chk.append([
            str(item["op"]),
            str(item["no"]),
            Paragraph(_esc(item["characteristic"]), small),
            Paragraph(_esc(item["requirement"]), small),
            Paragraph(_esc(item["gauge"]), small),
            Paragraph(_esc(item["sampling"]), small),
            "",
            "",
        ])
    if len(chk) > 1:
        chk_fixed_w = (11 + 12 + 48 + 36 + 28 + 26 + 20) * mm
        chk_desc_w = max(55 * mm, usable_w - chk_fixed_w)
        ct = Table(chk, repeatRows=1,
                   colWidths=[11 * mm, 12 * mm, chk_desc_w, 48 * mm, 36 * mm, 28 * mm, 26 * mm, 20 * mm])
        ct.setStyle(TableStyle(style))
        story += [Spacer(1, 5 * mm), Paragraph("<b>Inspection checks</b>", styles["Heading4"]), ct]

    prec = print_record_rows(d)
    if prec:
        st = Table([["Setting", "Value", "Source"]] + [[a, Paragraph(_esc(b), small), Paragraph(_esc(c), small)]
                                                       for a, b, c in prec],
                   colWidths=[42 * mm, usable_w - 112 * mm, 70 * mm])
        st.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
                                ("FONT", (0, 1), (-1, -1), "Helvetica", 7.5),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
                                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        signoff_cols = list(_print_signoff_headers(d, shop))
        so = Table([signoff_cols] + [[""] * len(signoff_cols) for _ in range(6)],
                   colWidths=[36 * mm, 44 * mm, 32 * mm, 42 * mm, 28 * mm, usable_w - 182 * mm],
                   rowHeights=[None] + [7 * mm] * 6)
        so.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
                                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey)]))
        story += [Spacer(1, 5 * mm), Paragraph("<b>Print record</b>", styles["Heading4"]), st, Spacer(1, 3 * mm),
                  Paragraph("Record every print (one row per print or plate):", small), so]

    ans = answered_rows(d)
    if ans:
        at = Table([["Question", "Answered with reason", "By", "Date"]]
                   + [[Paragraph(_esc(q), small), Paragraph(_esc(r), small), _esc(by), _esc(day)]
                      for q, r, by, day in ans],
                   repeatRows=1, colWidths=[95 * mm, usable_w - 147 * mm, 30 * mm, 22 * mm])
        at.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
                                ("FONT", (0, 1), (-1, -1), "Helvetica", 7.5),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
                                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [Spacer(1, 5 * mm), Paragraph("<b>Questions answered at review</b>", styles["Heading4"]), at]

    try:
        doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
        os.replace(tmp_name, p)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return p
