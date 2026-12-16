"""Write one primitive list to SVG, PDF (reportlab) and DXF (ezdxf)."""

from __future__ import annotations

import html
import os
import re
import tempfile

from .sheet import (BORDER, CENTER, DIMS, FONT, FONT_BOLD, HIDDEN, STYLES, SYMBOLS, TEXT, VISIBLE, Circle, Line,
                    Poly, Sheet, Text, symbol_strokes)

_PDF_GENERATOR_RE = re.compile(
    rb"(?m)^%[^\r\n]*(?:reportlab|pypdf|fpdf|cairo|ghostscript|poppler|skia)[^\r\n]*",
    flags=re.IGNORECASE,
)


def _fit(s: str, size: float, bold: bool = False) -> str:
    """The run's width as laid out (Helvetica metrics): a browser that substitutes a wider
    font squeezes the run to it instead of running into the balloon or line beside it."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    if not s.strip():
        return ""
    w = stringWidth(s, FONT_BOLD if bold else FONT, size)
    return f' textLength="{w:.3f}" lengthAdjust="spacingAndGlyphs"'


INK = "#111111"


def _text_pieces(t: Text):
    """Yield ('run', s, (x, y)) baseline starts and ('strokes', [[(x, y)...]])."""
    base_v = -t.baseline_offset()
    u0 = t.start_u()
    for chunk, u, is_sym in t.runs():
        if is_sym:
            for stroke in symbol_strokes(SYMBOLS[chunk], t.size):
                yield ("strokes", [t.to_sheet(u0 + u + a, base_v + b) for a, b in stroke])
        else:
            yield ("run", chunk, t.to_sheet(u0 + u, base_v))


# ---------------- SVG ----------------

def write_svg(sheet: Sheet, path: str, watermark: str | None = None) -> None:
    text = svg_text(sheet)
    if watermark:
        text = watermark_svg(text, sheet.width, sheet.height, watermark)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _watermark_size(mark: str, width: float, height: float) -> float:
    from reportlab.pdfbase.pdfmetrics import stringWidth

    base = min(width, height) * 0.22
    w_at_base = stringWidth(mark, FONT_BOLD, base)
    max_w = 0.72 * ((width * width + height * height) ** 0.5)
    if w_at_base > max_w and w_at_base > 0:
        return max(12.0, base * (max_w / w_at_base))
    return base


def watermark_svg(text: str, width: float, height: float, mark: str) -> str:
    """``text`` (an SVG sheet) with ``mark`` set large and pale across the middle: drawn
    last so it shows over the views, light enough to keep them legible."""
    size = _watermark_size(mark, width, height)
    el = (f'<text class="watermark" x="{width / 2:.1f}" y="{height / 2:.1f}" font-size="{size:.1f}" '
          f'font-family="Helvetica, Arial, Liberation Sans, sans-serif" font-weight="bold" fill="#c00000" '
          f'fill-opacity="0.10" text-anchor="middle" dominant-baseline="middle" '
          f'transform="rotate(-30 {width / 2:.1f} {height / 2:.1f})">{html.escape(mark)}</text>')
    i = text.rfind("</svg>")
    return text[:i] + el + "\n" + text[i:] if i >= 0 else text


def svg_text(sheet: Sheet) -> str:
    H = sheet.height

    def Y(y):
        return H - y

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{sheet.width}mm" height="{sheet.height}mm" '
           f'viewBox="0 0 {sheet.width} {sheet.height}">',
           f'<rect x="0" y="0" width="{sheet.width}" height="{sheet.height}" fill="#ffffff"/>',
           f'<g fill="none" stroke="{INK}" stroke-linecap="round" stroke-linejoin="round">']

    def rgb_hex(c: tuple[float, float, float]) -> str:
        return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v * 255)))) for v in c)

    def stroke_attrs(style, stroke_rgb=None):
        w, dash = STYLES[style]
        s = f'stroke-width="{w}"'
        if stroke_rgb is not None:
            s += f' stroke="{rgb_hex(stroke_rgb)}"'
        if dash:
            s += f' stroke-dasharray="{",".join(str(d) for d in dash)}" stroke-linecap="butt"'
        return s

    for p in sheet.prims:
        if isinstance(p, Line):
            out.append(f'<line x1="{p.x1:.3f}" y1="{Y(p.y1):.3f}" x2="{p.x2:.3f}" y2="{Y(p.y2):.3f}" '
                       f'{stroke_attrs(p.style, p.stroke_rgb)}/>')
        elif isinstance(p, Poly) and not p.tag:
            if not p.pts:
                continue
            pts = " ".join(f"{x:.3f},{Y(y):.3f}" for x, y in p.pts)
            tag = "polygon" if p.closed else "polyline"
            if p.fill_rgb is not None:
                rgb = rgb_hex(p.fill_rgb)
                op = f' fill-opacity="{p.fill_alpha:.2f}" stroke-opacity="{p.fill_alpha:.2f}"' if p.fill_alpha < 0.999 else ""
                # no outline: a hairline in the fill colour covers the seams between faces
                stroke = stroke_attrs(p.style, p.stroke_rgb) if p.stroke else f'stroke="{rgb}" stroke-width="0.12"'
                out.append(f'<polygon points="{pts}" fill="{rgb}" {stroke}{op}/>')
                continue
            fill_col = rgb_hex(p.stroke_rgb) if p.stroke_rgb is not None else INK
            fill = f' fill="{fill_col}"' if p.fill else ""
            out.append(f'<{tag} points="{pts}" {stroke_attrs(p.style, p.stroke_rgb)}{fill}/>')
        elif isinstance(p, Circle) and not p.tag:
            fill_col = rgb_hex(p.stroke_rgb) if p.stroke_rgb is not None else INK
            fill = f' fill="{fill_col}"' if p.fill else ""
            out.append(f'<circle cx="{p.cx:.3f}" cy="{Y(p.cy):.3f}" r="{p.r:.3f}" '
                       f'{stroke_attrs(p.style, p.stroke_rgb)}{fill}/>')
    out.append("</g>")
    # balloons: one group per balloon so the review UI can select its characteristic
    btexts: dict[tuple, list] = {}
    for t in sheet.texts():
        if t.tag:
            btexts.setdefault((t.tag["balloon"], t.tag["characteristic-id"]), []).append(t)
    for p in sheet.prims:
        if isinstance(p, (Circle, Poly)) and p.tag:
            no, cid = p.tag["balloon"], p.tag["characteristic-id"]
            if isinstance(p, Circle):
                cx, cy = p.cx, p.cy
                shape = (f'<circle cx="{p.cx:.3f}" cy="{Y(p.cy):.3f}" r="{p.r:.3f}" fill="#ffffff" stroke="{INK}" '
                         f'{stroke_attrs(p.style)}/>')
            else:
                if not p.pts:
                    continue
                xs = [q[0] for q in p.pts]
                ys = [q[1] for q in p.pts]
                cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
                pts = " ".join(f"{x:.3f},{Y(y):.3f}" for x, y in p.pts)
                shape = f'<polygon points="{pts}" fill="#ffffff" stroke="{INK}" {stroke_attrs(p.style)}/>'
            ts = btexts.get((no, cid), [])
            out.append(f'<g class="balloon" data-balloon="{html.escape(str(no))}" '
                       f'data-characteristic-id="{html.escape(str(cid))}">'
                       + shape)
            for t in ts:
                for piece in _text_pieces(t):
                    if piece[0] == "run":
                        _, s, (x, y) = piece
                        out.append(f'<text x="{x:.3f}" y="{Y(y):.3f}" font-size="{t.size:.2f}" fill="{INK}"'
                                   f'{_fit(s, t.size, t.bold)} '
                                   f'font-family="Helvetica, Arial, Liberation Sans, sans-serif">{html.escape(s)}</text>')
            out.append("</g>")
    out.append(f'<g fill="{INK}" stroke="none" font-family="Helvetica, Arial, Liberation Sans, sans-serif">')
    for t in sheet.texts():
        if t.tag:
            continue
        weight = ' font-weight="bold"' if t.bold else ""
        for piece in _text_pieces(t):
            if piece[0] == "run":
                _, s, (x, y) = piece
                tr = f' transform="rotate(-90 {x:.3f} {Y(y):.3f})"' if t.rot == 90 else ""
                owner = ' data-owner="partslist"' if t.owner == "partslist" else ""
                out.append(f'<text x="{x:.3f}" y="{Y(y):.3f}" font-size="{t.size:.2f}"{weight}{tr}{owner}'
                           f'{_fit(s, t.size, t.bold)} xml:space="preserve">{html.escape(s)}</text>')
            else:
                if len(piece[1]) < 2:
                    continue
                pts = " ".join(f"{x:.3f},{Y(y):.3f}" for x, y in piece[1])
                out.append(f'<polyline points="{pts}" fill="none" stroke="{INK}" stroke-width="{0.09 * t.size:.3f}"/>')
    out.append("</g></svg>")
    return "\n".join(out)


# ---------------- PDF ----------------

def _sanitize_pdf_comments(path: str) -> None:
    """Replace third-party PDF generator comment lines with equal-length neutral comments so
    every xref byte offset stays exact while zero third-party library names leak in raw PDF bytes."""
    with open(path, "rb") as fp:
        data = fp.read()

    def _repl(m: re.Match[bytes]) -> bytes:
        orig = m.group(0)
        # Preserve the 4-byte binary marker after '%' on the PDF header comment if present
        prefix = orig[:5] if len(orig) >= 5 and any(b >= 128 for b in orig[1:5]) else b"%"
        label = prefix + b" OpenTraveler PDF document"
        if len(label) >= len(orig):
            return label[: len(orig)]
        return label + b" " * (len(orig) - len(label))

    cleaned = _PDF_GENERATOR_RE.sub(_repl, data)
    if cleaned != data:
        if len(cleaned) != len(data):
            raise ValueError(f"PDF comment sanitization changed byte length: {len(data)} -> {len(cleaned)}")
        abs_path = os.path.abspath(path)
        parent = os.path.dirname(abs_path) or "."
        fd, tmp_path = tempfile.mkstemp(prefix=".pdf_san_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "wb") as fp:
                fp.write(cleaned)
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_path, abs_path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise


def write_pdf(sheet: Sheet, path: str, title: str = "", metadata: dict | None = None,
              watermark: str | None = None) -> None:
    """`metadata`: neutral ``creator`` / ``producer`` / ``author`` / ``subject`` (shop config),
    in place of the generator's own names. `watermark`: text set large and pale across the sheet."""
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    meta = metadata or {}
    c = canvas.Canvas(path, pagesize=(sheet.width * mm, sheet.height * mm))
    c.setTitle(title)
    c.setCreator(meta.get("creator") or "OpenTraveler")
    c.setProducer(meta.get("producer") or meta.get("creator") or "OpenTraveler")
    if meta.get("author"):
        c.setAuthor(meta["author"])
    c.setSubject(meta.get("subject") or title or "Technical drawing")
    _pdf_page(c, sheet, watermark)
    c.save()
    _sanitize_pdf_comments(path)


def write_pdf_pages(sheets: list[Sheet], path: str, title: str = "", metadata: dict | None = None,
                    watermark: str | None = None) -> None:
    """Several sheets as the pages of one PDF (each page its own size)."""
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    meta = metadata or {}
    c = canvas.Canvas(path, pagesize=(sheets[0].width * mm, sheets[0].height * mm))
    c.setTitle(title)
    c.setCreator(meta.get("creator") or "OpenTraveler")
    c.setProducer(meta.get("producer") or meta.get("creator") or "OpenTraveler")
    if meta.get("author"):
        c.setAuthor(meta["author"])
    c.setSubject(meta.get("subject") or title or "Technical drawing")
    for sh in sheets:
        c.setPageSize((sh.width * mm, sh.height * mm))
        _pdf_page(c, sh, watermark)
    c.save()
    _sanitize_pdf_comments(path)


def _pdf_page(c, sheet: Sheet, watermark: str | None) -> None:
    from reportlab.lib.units import mm

    c.scale(mm, mm)  # showPage resets the transform for the next page
    c.setLineCap(1)
    c.setLineJoin(1)

    def style(st):
        w, dash = STYLES[st]
        c.setLineWidth(w)
        if dash:
            c.setDash(list(dash), 0)
            c.setLineCap(0)
        else:
            c.setDash([], 0)
            c.setLineCap(1)

    def set_ink(stroke_rgb=None):
        rgb = stroke_rgb if stroke_rgb is not None else (0.07, 0.07, 0.07)
        c.setFillColorRGB(*rgb)
        c.setStrokeColorRGB(*rgb)

    set_ink()
    for p in sheet.prims:
        if isinstance(p, Line):
            style(p.style)
            set_ink(p.stroke_rgb)
            c.line(p.x1, p.y1, p.x2, p.y2)
        elif isinstance(p, Poly):
            if not p.pts:
                continue
            style(p.style)
            path_ = c.beginPath()
            path_.moveTo(*p.pts[0])
            for q in p.pts[1:]:
                path_.lineTo(*q)
            if p.closed or p.fill_rgb is not None or p.tag:
                path_.close()
            if p.tag:
                c.setFillColorRGB(1.0, 1.0, 1.0)
                c.setStrokeColorRGB(*(p.stroke_rgb or (0.07, 0.07, 0.07)))
                c.drawPath(path_, stroke=1, fill=1)
                set_ink()
                continue
            if p.fill_rgb is not None:
                if p.fill_alpha < 0.999:
                    c.saveState()
                    c.setFillColorRGB(*p.fill_rgb, alpha=p.fill_alpha)
                    if not p.stroke:
                        c.setStrokeColorRGB(*p.fill_rgb, alpha=p.fill_alpha)
                        c.setLineWidth(0.12)
                    else:
                        c.setStrokeColorRGB(*(p.stroke_rgb or (0.07, 0.07, 0.07)), alpha=p.fill_alpha)
                    c.drawPath(path_, stroke=1, fill=1)
                    c.restoreState()
                    set_ink()
                    continue
                c.setFillColorRGB(*p.fill_rgb)
                if not p.stroke:  # a hairline in the fill colour covers the seams between faces
                    c.setStrokeColorRGB(*p.fill_rgb)
                    c.setLineWidth(0.12)
                else:
                    set_ink(p.stroke_rgb)
                    c.setFillColorRGB(*p.fill_rgb)
                c.drawPath(path_, stroke=1, fill=1)
                set_ink()
                continue
            set_ink(p.stroke_rgb)
            c.drawPath(path_, stroke=1, fill=1 if p.fill else 0)
        elif isinstance(p, Circle):
            style(p.style)
            if p.tag:
                c.setFillColorRGB(1.0, 1.0, 1.0)
                c.setStrokeColorRGB(*(p.stroke_rgb or (0.07, 0.07, 0.07)))
                c.circle(p.cx, p.cy, p.r, stroke=1, fill=1)
                set_ink()
            else:
                set_ink(p.stroke_rgb)
                c.circle(p.cx, p.cy, p.r, stroke=1, fill=1 if p.fill else 0)
    set_ink()
    for t in sheet.texts():
        font = FONT_BOLD if t.bold else FONT
        for piece in _text_pieces(t):
            if piece[0] == "run":
                _, s, (x, y) = piece
                c.saveState()
                c.translate(x, y)
                if t.rot == 90:
                    c.rotate(90)
                c.setFont(font, t.size)
                c.drawString(0, 0, s)
                c.restoreState()
            else:
                pts = piece[1]
                if len(pts) < 2:
                    continue
                c.setDash([], 0)
                c.setLineWidth(0.09 * t.size)
                path_ = c.beginPath()
                path_.moveTo(*pts[0])
                for q in pts[1:]:
                    path_.lineTo(*q)
                c.drawPath(path_, stroke=1, fill=0)
    if watermark:
        size = _watermark_size(watermark, sheet.width, sheet.height)
        c.saveState()
        c.setFillColorRGB(0.75, 0.0, 0.0, alpha=0.10)
        c.setFont(FONT_BOLD, size)
        c.translate(sheet.width / 2, sheet.height / 2)
        c.rotate(30)
        c.drawCentredString(0, -size * 0.35, watermark)
        c.restoreState()
    c.showPage()


# ---------------- DXF ----------------

LAYERS = {
    VISIBLE: dict(color=7, lineweight=50, linetype="Continuous"),
    HIDDEN: dict(color=8, lineweight=30, linetype="MFGR_HIDDEN"),
    CENTER: dict(color=3, lineweight=25, linetype="MFGR_CENTER"),
    DIMS: dict(color=4, lineweight=25, linetype="Continuous"),
    TEXT: dict(color=7, lineweight=25, linetype="Continuous"),
    BORDER: dict(color=7, lineweight=35, linetype="Continuous"),
}
APPID = "MFGR"


def write_dxf(sheet: Sheet, path: str, metadata: dict | None = None) -> None:
    import ezdxf
    from ezdxf.enums import TextEntityAlignment
    from ezdxf.lldxf.tagwriter import TagWriter

    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    doc.header["$INSUNITS"] = 4
    doc.header["$LTSCALE"] = 1.0
    doc.linetypes.add("MFGR_HIDDEN", pattern=[4.5, 3.0, -1.5], description="Hidden __ __ __")
    doc.linetypes.add("MFGR_CENTER", pattern=[15.0, 10.0, -1.5, 2.0, -1.5], description="Center ____ _ ____")
    doc.linetypes.add("MFGR_PHANTOM", pattern=[22.0, 12.0, -2.0, 2.0, -2.0, 2.0, -2.0],
                      description="Phantom ____ _ _ ____")
    doc.appids.add(APPID)
    doc.styles.add("MFGR", font="arial.ttf")
    for name, a in LAYERS.items():
        doc.layers.add(name, color=a["color"], linetype=a["linetype"], lineweight=a["lineweight"])
    msp = doc.modelspace()

    def lt(style):
        if style in ("hidden", "hidden_thin", "thin_ref"):
            return {"linetype": "MFGR_HIDDEN"}
        if style in ("center", "cutting"):
            return {"linetype": "MFGR_CENTER"}
        if style == "phantom":
            return {"linetype": "MFGR_PHANTOM"}
        return {}

    for p in sheet.prims:
        if isinstance(p, Line):
            msp.add_line((p.x1, p.y1), (p.x2, p.y2), dxfattribs={"layer": p.layer, **lt(p.style)})
        elif isinstance(p, Poly):
            if not p.pts:
                continue
            if p.fill_rgb is not None and not p.stroke:
                continue  # a hidden-surface mask of a rendered view
            if p.tag:
                msp.add_lwpolyline(p.pts, close=True, dxfattribs={"layer": p.layer, **lt(p.style)})
            elif p.fill and len(p.pts) in (3, 4):
                msp.add_solid(p.pts, dxfattribs={"layer": p.layer})
            elif p.fill and len(p.pts) > 4:
                hatch = msp.add_hatch(dxfattribs={"layer": p.layer})
                hatch.paths.add_polyline_path(p.pts, is_closed=True)
                if p.stroke:
                    msp.add_lwpolyline(p.pts, close=True, dxfattribs={"layer": p.layer, **lt(p.style)})
            else:
                msp.add_lwpolyline(p.pts, close=p.closed, dxfattribs={"layer": p.layer, **lt(p.style)})
        elif isinstance(p, Circle):
            msp.add_circle((p.cx, p.cy), p.r, dxfattribs={"layer": p.layer, **lt(p.style)})
    for text_idx, t in enumerate(sheet.texts(), start=1):
        for piece in _text_pieces(t):
            if piece[0] == "run":
                _, s, (x, y) = piece
                e = msp.add_text(s, height=0.72 * t.size, rotation=float(t.rot),
                                 dxfattribs={"layer": t.layer, "style": "MFGR"})
                e.set_placement((x, y), align=TextEntityAlignment.LEFT)
                e.set_xdata(APPID, [(1000, t.s), (1000, t.owner or ""), (1000, t.kind), (1071, text_idx)])
            else:
                if len(piece[1]) >= 2:
                    msp.add_lwpolyline(piece[1], dxfattribs={"layer": t.layer})

    # Finalize internal DXF structures, then strip third-party library metadata so client DXFs
    # carry only neutral owner attribution (L-02 hygiene) while staying 100% AutoCAD/audit valid.
    meta = metadata or {}
    saved_by = meta.get("author") or meta.get("creator") or "OpenTraveler"
    doc.commit_pending_changes()
    doc.update_all()
    doc.header["$LASTSAVEDBY"] = saved_by
    if "EZDXF_META" in doc.rootdict:
        meta_obj = doc.rootdict.get("EZDXF_META")
        doc.rootdict.discard("EZDXF_META")
        if meta_obj is not None:
            doc.objects.delete_entity(meta_obj)
    if doc.appids.has_entry("EZDXF"):
        doc.appids.remove("EZDXF")
    with open(path, "wt", encoding=doc.output_encoding, errors="dxfreplace") as fp:
        tw = TagWriter(fp, write_handles=True, dxfversion=doc.dxfversion)
        doc.export_sections(tw)


def read_dxf_texts(path: str) -> list[tuple[str, str, str, str]]:
    """Reopen a DXF and return (layer, full_text, owner, kind) per text entity."""
    import ezdxf

    doc = ezdxf.readfile(path)
    out = []
    seen_text_ids: set[int] = set()
    for e in doc.modelspace().query("TEXT"):
        full, owner, kind = e.dxf.text, "", ""
        if e.has_xdata(APPID):
            xd = [v for _, v in e.get_xdata(APPID)]
            if len(xd) >= 4:
                tid = int(xd[3])
                if tid in seen_text_ids:
                    continue
                seen_text_ids.add(tid)
            if len(xd) >= 3:
                full, owner, kind = xd[0], xd[1], xd[2]
        out.append((e.dxf.layer, full, owner, kind))
    return out
