"""Shop-floor traveler (job router) PDF from a draft, via reportlab (BSD).

Page 1+: header (part, revision, material, finish, stock, lot size, a Code 128
barcode of the part number and revision, blanks for job number and due date),
the operation list with setup, run per part and lot hours, and sign-off
columns (operator, date, qty good, qty scrap). Then the in-process checks
grouped by operation: characteristic number as ballooned on the drawing,
requirement in mm or inches, gauge, sampling and a result box. A printed part
adds a print record: the print settings with their sources, and sign-off
blanks per print (printer ID, spool / lot, plate position, actual print time,
mass).

A draft that is not approved prints with a red NOT APPROVED watermark on every
page and the reason in the header: a traveler is only for the floor once a
named engineer has approved the content. A draft that a newer revision has
superseded prints with a SUPERSEDED watermark and the newer revision's id, so a
reprint of an old traveler is visible on the floor. Every page footer carries
the print control: printed at, printed by, draft id and the approval hash.

    write_traveler(draft, path, shop=None, units="mm", page="letter", printed=PrintInfo(...))
"""

from __future__ import annotations

from pathlib import Path

from mfgr.model import Draft, ShopConfig, answered_questions

from . import units as U
from ._common import PrintInfo, approval_stamp, char_number, is_outside, wc_name


def lot_hours(setup_min: float, run_min: float, machine_min: float, qty: int | None) -> float | None:
    """Setup plus the lot at the longer of labor-run and machine-run per part, in hours."""
    if qty is None or qty <= 0:
        return None
    return (setup_min + qty * max(run_min, machine_min)) / 60.0


def traveler_rows(d: Draft, shop: ShopConfig | None = None) -> list[list[str]]:
    """The operation table (testable without a PDF)."""
    nums = char_number(d)
    rows = []
    for op in sorted(d.routing.operations, key=lambda o: o.seq):
        lh = lot_hours(op.setup_min, op.run_min_per_part, op.machine_min_per_part, d.part.quantity)
        checks = ", ".join(nums.get(c, c) for c in op.inspection_characteristic_ids)
        desc = op.description + (" [OUTSIDE: PO required]" if is_outside(op, shop) else "")
        rows.append([str(op.seq), f"{op.work_center_id}\n{wc_name(op, shop)}", desc,
                     f"{op.setup_min:.1f}", f"{max(op.run_min_per_part, op.machine_min_per_part):.2f}",
                     "-" if lh is None else f"{lh:.2f}", checks, "", "", "", ""])
    return rows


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
        footer += f"  |  sha256 {content_sha256[:12]}"
    footer += f"  |  {printed.line()}"
    watermark = "SUPERSEDED" if superseded else (None if approved else "NOT APPROVED")
    return {"approved": approved, "stamp": stamp, "superseded": superseded, "footer": footer,
            "watermark": watermark}


def write_traveler(d: Draft, path: str | Path, shop: ShopConfig | None = None, units: U.Units = "mm",
                   page: str = "letter", content_sha256: str | None = None,
                   printed: PrintInfo | None = None, invariant: bool = False) -> Path:
    from reportlab.graphics.barcode import code128
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape, letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    size = landscape(letter if page == "letter" else A4)
    ctl = control_text(d, printed, content_sha256)
    approved, stamp, superseded = ctl["approved"], ctl["stamp"], ctl["superseded"]
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=7.5, leading=9)
    cell = styles["BodyText"].clone("cell", fontSize=8, leading=9.5)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        footer = ctl["footer"]
        canvas.drawString(12 * mm, 7 * mm, footer)
        canvas.drawRightString(size[0] - 12 * mm, 7 * mm, f"page {doc.page}")
        if ctl["watermark"]:
            canvas.setFillColor(colors.Color(0.8, 0, 0, alpha=0.18))
            canvas.setFont("Helvetica-Bold", 72)
            canvas.translate(size[0] / 2, size[1] / 2)
            canvas.rotate(30)
            canvas.drawCentredString(0, 0, ctl["watermark"])
        canvas.restoreState()

    doc = SimpleDocTemplate(str(p), pagesize=size, leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=10 * mm, bottomMargin=12 * mm,
                            title=f"Traveler {d.part.part_number} rev {d.part.revision}",
                            invariant=1 if invariant else None)  # invariant: no creation date or random id
    g = d.geometry
    stock = " x ".join(U.length(x, units) for x in g.stock_size_mm) + f" {units} {g.stock.value.replace('_', ' ')}"
    qty = "-" if d.part.quantity is None else str(d.part.quantity)
    bc = code128.Code128(f"{d.part.part_number}|{d.part.revision}", barHeight=10 * mm, barWidth=0.9)
    head = [
        [Paragraph(f"<b>TRAVELER</b>  {d.part.part_number}  rev {d.part.revision}", styles["Heading2"]), "", bc],
        [Paragraph(f"<b>Description</b> {d.part.description}", cell),
         Paragraph(f"<b>Material</b> {d.part.material or 'NOT SET'}", cell),
         Paragraph(f"<b>Lot qty</b> {qty}", cell)],
        [Paragraph(f"<b>Stock</b> {stock}", cell),
         Paragraph(f"<b>Finish</b> {d.part.finish or '-'}", cell),
         Paragraph("<b>Job no.</b> ____________  <b>Due</b> __________", cell)],
        [Paragraph(f"<b>{stamp}</b>", cell), "", ""],
    ]
    ht = Table(head, colWidths=[110 * mm, 90 * mm, 50 * mm])
    ht.setStyle(TableStyle([
        ("SPAN", (0, 0), (1, 0)), ("SPAN", (0, 3), (2, 3)),
        ("BOX", (0, 0), (-1, -1), 0.8, colors.black), ("INNERGRID", (0, 1), (-1, -1), 0.3, colors.grey),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 3), (-1, 3), colors.white if approved and not superseded else colors.Color(1, 0.9, 0.6)),
        ("TEXTCOLOR", (0, 3), (-1, 3), colors.black if approved and not superseded else colors.Color(0.75, 0, 0)),
    ]))

    cols = ["Op", "Work center", "Operation", "Setup\nmin", "Run\nmin/pt", "Lot\nhrs", "Checks\n(balloons)",
            "Operator", "Date", "Qty\ngood", "Qty\nscrap"]
    rows = [[Paragraph(c, cell) if i in (1, 2, 6) else c for i, c in enumerate(r)] for r in traveler_rows(d, shop)]
    ot = Table([cols] + rows, repeatRows=1,
               colWidths=[11 * mm, 34 * mm, 74 * mm, 14 * mm, 14 * mm, 13 * mm, 30 * mm, 26 * mm, 18 * mm,
                          12 * mm, 12 * mm])
    ot.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5), ("FONT", (0, 1), (-1, -1), "Helvetica", 8),
        ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (3, 1), (5, -1), "RIGHT"), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.Color(0.97, 0.97, 0.97)]),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 8),
    ]))

    story = [ht, Spacer(1, 4 * mm), ot]

    nums = char_number(d)
    by_op: dict[int | None, list] = {}
    for c in d.inspection.characteristics:
        by_op.setdefault(c.operation_seq, []).append(c)
    chk = [["Op", "No.", "Characteristic", "Requirement", "Gauge", "Sampling", "Result", "By"]]
    style = [("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5), ("FONT", (0, 1), (-1, -1), "Helvetica", 7.5),
             ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
             ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]
    for seq in sorted(by_op, key=lambda s: (s is None, s or 0)):
        for c in by_op[seq]:
            try:
                req = U.requirement(c, units).text()
            except U.UnitsError:
                req = U.requirement(c, "mm").text() + " (mm: zone too small for inch rounding)"
            samp = sampling_text(c.sampling.kind, c.sampling.n)
            if c.critical:
                style.append(("BACKGROUND", (0, len(chk)), (-1, len(chk)), colors.Color(1, 0.95, 0.8)))
            chk.append(["-" if seq is None else str(seq), nums[c.id], Paragraph(c.description, small), req,
                        c.gauge, samp + (" KEY" if c.critical else ""), "", ""])
    if len(chk) > 1:
        ct = Table(chk, repeatRows=1, colWidths=[11 * mm, 12 * mm, 80 * mm, 52 * mm, 30 * mm, 26 * mm,
                                                  26 * mm, 20 * mm])
        ct.setStyle(TableStyle(style))
        story += [Spacer(1, 5 * mm), Paragraph("<b>Checks by operation</b>", styles["Heading4"]), ct]
    prec = print_record_rows(d)
    if prec:
        st = Table([["Setting", "Value", "Source"]] + [[a, Paragraph(b, small), c] for a, b, c in prec],
                   colWidths=[40 * mm, 110 * mm, 70 * mm])
        st.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
                                ("FONT", (0, 1), (-1, -1), "Helvetica", 7.5),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
                                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        so = Table([list(PRINT_SIGNOFF)] + [[""] * len(PRINT_SIGNOFF) for _ in range(6)],
                   colWidths=[34 * mm, 40 * mm, 30 * mm, 40 * mm, 26 * mm, 50 * mm], rowHeights=[None] + [7 * mm] * 6)
        so.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
                                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey)]))
        story += [Spacer(1, 5 * mm), Paragraph("<b>Print record</b>", styles["Heading4"]), st, Spacer(1, 3 * mm),
                  Paragraph("Record every print (one row per print or plate):", small), so]
    ans = answered_rows(d)
    if ans:
        at = Table([["Question", "Answered with reason", "By", "Date"]]
                   + [[Paragraph(q, small), Paragraph(r, small), by, day] for q, r, by, day in ans],
                   repeatRows=1, colWidths=[95 * mm, 110 * mm, 30 * mm, 22 * mm])
        at.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
                                ("FONT", (0, 1), (-1, -1), "Helvetica", 7.5),
                                ("BACKGROUND", (0, 0), (-1, 0), colors.Color(0.88, 0.88, 0.88)),
                                ("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [Spacer(1, 5 * mm), Paragraph("<b>Questions answered at review</b>", styles["Heading4"]), at]
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
    return p
