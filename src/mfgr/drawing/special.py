"""Source-control / envelope drawings for bought items and specification sheets for consumables.

Every item in a bill of materials deserves a controlled engineering document:
- Bought items (``make_buy == "buy"``) receive a **Source-Control / Envelope Drawing**
  showing orthographic envelope views (from STEP, mesh, 2D profile or schematic fallback),
  overall reference outline dimensions, detected mounting holes / interfaces, a structured
  Source-Control table (supplier, MPN, max envelope, mass, kit count, interfaces, spec),
  and ballooned receiving-inspection characteristics.
- Consumables (``make_buy == "consumable"``) receive a **Consumable Specification Sheet**
  with structured material, supplier, MPN, unit, cure, storage / shelf-life, governing spec
  and ballooned lot-traceability / receiving checks.

Both produce matching ``.svg``, ``.pdf`` and ``.dxf`` files (plus watermarked ``.draft``
review copies when configured) through the same ``Sheet`` primitive pipeline and pass the
drawing linter gate.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import math
import os
import re
from pathlib import Path

import numpy as np

from mfgr.drawing_lint import read_svg
from mfgr.drawing_lint.rules import sheet_fill, view_share
from mfgr.exports.units import MM_PER_IN
from mfgr.model import Confidence, Drawing, DrawingDimension, FeatureKind, InspectionPlan, PartGeometry, PartInput

from .annotate import HOLE_KINDS, choose_orientation
from .export import read_dxf_texts, svg_text, write_dxf, write_pdf, write_svg
from .fmt import num
from .meshviews import project_mesh_view, project_mesh_views, project_profile_views
from .sheet import CENTER, DIMS, HIDDEN, TEXT, VISIBLE, Circle, Line, Poly, Sheet, Text, text_width
from .titleblock import TITLE_EXTRA, draw_border, draw_revision_block, draw_title_block, frame_rect, title_rect
from .views import View, project_view

log = logging.getLogger(__name__)

SCALES = [10.0, 5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01]
SHEETS = {"A4": (297.0, 210.0), "A3": (420.0, 297.0), "A2": (594.0, 420.0), "C": (558.8, 431.8)}
BALLOON_R = 3.2
TEXT_SIZE = 3.5
# Pseudo-view identifier sanctioned for note-bound receiving characteristics (see test_drawing_lint/parts).
_NOTES_VIEW = "notes"


def _scale_text(s: float) -> str:
    from fractions import Fraction

    f = Fraction(s).limit_denominator(1000)
    if f >= 1:
        return f"{f.numerator}:{f.denominator}" if f.denominator != 1 else f"{f.numerator}:1"
    inv = f"{1.0 / s:.2f}".rstrip("0").rstrip(".")
    return f"1:{inv}"


def _stamped_path(path: str) -> str:
    root, ext = os.path.splitext(path)
    return root + ".draft" + ext


def _wrap_text(s: str, max_w: float, size: float = TEXT_SIZE, bold: bool = False) -> list[str]:
    """Word-wrap ``s`` so every line stays strictly narrower than ``max_w`` mm."""
    s = re.sub(r"\s+", " ", (s or "").strip())
    if not s:
        return [""]
    raw_words = s.split(" ")
    # Keep numeric values joined with their SI unit token so KG/MM never wrap onto a new line
    words: list[str] = []
    _units = {"KG", "G", "MM", "M", "S", "V", "A", "W", "HZ", "DEG", "PCS", "EA", "EST"}
    for w in raw_words:
        if words and re.search(r"\d$", words[-1]) and w.rstrip(".,;:()").upper() in _units:
            words[-1] = f"{words[-1]} {w}"
        else:
            words.append(w)
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip()
        if text_width(cand, size, bold) <= max_w:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            if text_width(w, size, bold) <= max_w:
                cur = w
            else:
                # Hard-break an oversized token (e.g. long MPN/URL)
                chunk = ""
                for ch in w:
                    if text_width(chunk + ch, size, bold) <= max_w:
                        chunk += ch
                    else:
                        if chunk:
                            lines.append(chunk)
                        chunk = ch
                cur = chunk
    if cur:
        lines.append(cur)
    return lines or [""]


def _truncate_text(s: str, max_w: float, size: float = TEXT_SIZE, bold: bool = False) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    if text_width(s, size, bold) <= max_w:
        return s
    ell = "..."
    if text_width(ell, size, bold) > max_w:
        prefix = ""
        for ch in s:
            if text_width(prefix + ch, size, bold) <= max_w:
                prefix += ch
            else:
                break
        return prefix or ell
    best = ""
    for ch in s:
        cand = best + ch
        if text_width(cand.rstrip() + ell, size, bold) <= max_w:
            best = cand
        else:
            break
    return best.rstrip() + ell


def _safe_filename_part(raw: str | None, fallback: str) -> str:
    """Sanitize a filename part and strip path traversal tokens."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (raw or "").strip())
    cleaned = cleaned.replace("..", "_").strip("._-")
    return cleaned or fallback


def _coerce_finite_float(raw: object) -> float | None:
    """Coerce numeric inputs (rejecting booleans and non-finite floats) safely to float."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _fmt_char_tol(c) -> str:
    """Format a characteristic tolerance string without None crashes or /-0)."""
    plus = float(c.plus) if getattr(c, "plus", None) is not None else 0.0
    minus = float(c.minus) if getattr(c, "minus", None) is not None else 0.0
    if plus == 0.0 and minus == 0.0:
        return ""
    unit = (getattr(c, "unit", None) or "").strip().upper()
    u_sfx = f" {unit}" if unit else ""
    if abs(plus - minus) < 1e-9:
        return f" (±{plus:g}{u_sfx})"
    p_str = f"+{plus:g}" if plus != 0.0 else "0"
    m_str = f"-{minus:g}" if minus != 0.0 else "0"
    return f" ({p_str}/{m_str}{u_sfx})"


def _sanitize_decimals(text: str) -> str:
    """Keep dimensional numbers in notes/tables to at most 2 decimals (except mass in kg/g)
    so CMP-04 never flags a raw CAD coordinate."""
    def repl(m: re.Match) -> str:
        val = float(m.group(0))
        return f"{val:.2f}".rstrip("0").rstrip(".")

    return re.sub(r"(?<![\w.])\d+\.\d{3,}(?![\d.])(?!\s*(?:kg|g)\b)", repl, text, flags=re.I)


def _draw_balloon(sheet: Sheet, cx: float, cy: float, number: int, char_id: str) -> None:
    tag = {"balloon": number, "characteristic-id": char_id}
    sheet.add(Circle(cx, cy, BALLOON_R, layer=DIMS, style="medium", owner=f"B{number}", tag=tag))
    sheet.add(Text(cx, cy, str(number), TEXT_SIZE, layer=TEXT, anchor="middle", owner=f"B{number}",
                   kind="balloon", tag=tag))


def _draw_arrow(sheet: Sheet, tip: tuple[float, float], dx: float, dy: float, owner: str) -> None:
    """Filled ISO arrowhead (3.0 x 1.0 mm) pointing along (dx, dy) ending at ``tip``."""
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    px, py = -uy, ux
    ax, ay = tip
    bx, by = ax - ux * 3.0, ay - uy * 3.0
    sheet.add(Poly([tip, (bx + px * 0.5, by + py * 0.5), (bx - px * 0.5, by - py * 0.5)],
                   layer=DIMS, style="thin", closed=True, fill=True, owner=owner))


def _draw_ref_dim_h(sheet: Sheet, x0: float, x1: float, y_edge: float, y_dim: float, label: str, owner: str) -> None:
    """Horizontal reference overall dimension `(L)` outside a view."""
    if abs(x1 - x0) < 2.0:
        return
    if x1 < x0:
        x0, x1 = x1, x0
    sgn = 1.0 if y_dim >= y_edge else -1.0
    # Extension lines with 1.5 mm gap from view edge and 2.0 mm overshoot past dim line
    sheet.add(Line(x0, y_edge + sgn * 1.5, x0, y_dim + sgn * 2.0, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(x1, y_edge + sgn * 1.5, x1, y_dim + sgn * 2.0, layer=DIMS, style="thin", owner=owner))
    tw = text_width(label, TEXT_SIZE) + 4.0
    span = x1 - x0
    xm = 0.5 * (x0 + x1)
    if span >= tw + 10.0:
        sheet.add(Line(x0, y_dim, xm - tw / 2.0, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(xm + tw / 2.0, y_dim, x1, y_dim, layer=DIMS, style="thin", owner=owner))
        _draw_arrow(sheet, (x0, y_dim), -1.0, 0.0, owner)
        _draw_arrow(sheet, (x1, y_dim), 1.0, 0.0, owner)
        sheet.add(Text(xm, y_dim, label, TEXT_SIZE, layer=TEXT, anchor="middle", owner=owner, kind="dim"))
    else:
        # Outside arrows and text cleanly clear to the right of the right arrow shaft
        sheet.add(Line(x0 - 5.0, y_dim, x0, y_dim, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(x1, y_dim, x1 + 5.0, y_dim, layer=DIMS, style="thin", owner=owner))
        _draw_arrow(sheet, (x0, y_dim), 1.0, 0.0, owner)
        _draw_arrow(sheet, (x1, y_dim), -1.0, 0.0, owner)
        sheet.add(Text(x1 + 7.5, y_dim, label, TEXT_SIZE, layer=TEXT, anchor="start", owner=owner, kind="dim"))


def _draw_ref_dim_v(sheet: Sheet, y0: float, y1: float, x_edge: float, x_dim: float, label: str, owner: str) -> None:
    """Vertical reference overall dimension `(H)` outside a view (unidirectional horizontal text)."""
    if abs(y1 - y0) < 2.0:
        return
    if y1 < y0:
        y0, y1 = y1, y0
    sgn = 1.0 if x_dim >= x_edge else -1.0
    sheet.add(Line(x_edge + sgn * 1.5, y0, x_dim + sgn * 2.0, y0, layer=DIMS, style="thin", owner=owner))
    sheet.add(Line(x_edge + sgn * 1.5, y1, x_dim + sgn * 2.0, y1, layer=DIMS, style="thin", owner=owner))
    tw = text_width(label, TEXT_SIZE)
    gap_h = TEXT_SIZE + 4.5
    span = y1 - y0
    ym = 0.5 * (y0 + y1)
    # Keep text clear of extension lines: if centered horizontal text would reach past x_edge - 1.5,
    # place text cleanly outside (to the left of the dim line) instead of bridging the gap.
    clear_side = abs(x_dim - x_edge) - tw / 2.0 >= 2.2
    if span >= gap_h + 10.0 and clear_side:
        sheet.add(Line(x_dim, y0, x_dim, ym - gap_h / 2.0, layer=DIMS, style="thin", owner=owner))
        sheet.add(Line(x_dim, ym + gap_h / 2.0, x_dim, y1, layer=DIMS, style="thin", owner=owner))
        _draw_arrow(sheet, (x_dim, y0), 0.0, -1.0, owner)
        _draw_arrow(sheet, (x_dim, y1), 0.0, 1.0, owner)
        sheet.add(Text(x_dim, ym, label, TEXT_SIZE, layer=TEXT, anchor="middle", owner=owner, kind="dim"))
    else:
        if span >= 8.0:
            sheet.add(Line(x_dim, y0, x_dim, y1, layer=DIMS, style="thin", owner=owner))
            _draw_arrow(sheet, (x_dim, y0), 0.0, -1.0, owner)
            _draw_arrow(sheet, (x_dim, y1), 0.0, 1.0, owner)
        else:
            sheet.add(Line(x_dim, y0 - 4.5, x_dim, y0, layer=DIMS, style="thin", owner=owner))
            sheet.add(Line(x_dim, y1, x_dim, y1 + 4.5, layer=DIMS, style="thin", owner=owner))
            _draw_arrow(sheet, (x_dim, y0), 0.0, 1.0, owner)
            _draw_arrow(sheet, (x_dim, y1), 0.0, -1.0, owner)
        # Place label cleanly outside the dim line (left when dim is on left, right when on right)
        if sgn < 0:
            sheet.add(Text(x_dim - 3.0, ym, label, TEXT_SIZE, layer=TEXT, anchor="end", owner=owner, kind="dim"))
        else:
            sheet.add(Text(x_dim + 3.0, ym, label, TEXT_SIZE, layer=TEXT, anchor="start", owner=owner, kind="dim"))


def _draw_view_geometry(sheet: Sheet, v: View) -> None:
    """Emit visible, hidden and circle center-mark primitives for one positioned ``View``."""
    own = f"view:{v.name}"
    for pl in v.visible:
        if len(pl) == 2:
            a, b = v.s(*pl[0]), v.s(*pl[1])
            sheet.add(Line(a[0], a[1], b[0], b[1], layer=VISIBLE, style="visible", owner=own))
        elif len(pl) > 2:
            pts = [v.s(*p) for p in pl]
            sheet.add(Poly(pts, layer=VISIBLE, style="visible", closed=False, owner=own))
    for pl in v.hidden:
        if len(pl) == 2:
            a, b = v.s(*pl[0]), v.s(*pl[1])
            sheet.add(Line(a[0], a[1], b[0], b[1], layer=HIDDEN, style="hidden", owner=own))
        elif len(pl) > 2:
            pts = [v.s(*p) for p in pl]
            sheet.add(Poly(pts, layer=HIDDEN, style="hidden", closed=False, owner=own))
    if v.name != "iso":
        # Center marks on visible circular holes/interfaces (deduplicated per concentric center;
        # threshold 0.85 mm covers CON-03's >= 1.0 mm visible-circle requirement; overrun 1.8-3.0 mm passes CON-04).
        # Also detect closed polygonal circles in mesh projections (STL round items / bosses).
        cands: list[tuple[float, float, float]] = []
        for c in v.circles:
            if not c.visible:
                continue
            r_s = c.r * v.scale
            if r_s >= 0.85:
                cx, cy = v.s(c.cx, c.cy)
                cands.append((cx, cy, r_s))
        for pl in v.visible:
            if len(pl) >= 12 and math.hypot(pl[0][0] - pl[-1][0], pl[0][1] - pl[-1][1]) < 1e-2:
                pts = [v.s(*p) for p in pl[:-1]]
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                cx = 0.5 * (min(xs) + max(xs))
                cy = 0.5 * (min(ys) + max(ys))
                rx = 0.5 * (max(xs) - min(xs))
                ry = 0.5 * (max(ys) - min(ys))
                if rx >= 0.85 and ry >= 0.85 and abs(rx - ry) <= 0.04 * max(rx, ry):
                    rs = [math.hypot(px - cx, py - cy) for px, py in pts]
                    rm = sum(rs) / len(rs)
                    if rm >= 0.85 and max(abs(rr - rm) for rr in rs) <= max(0.25, 0.03 * rm):
                        cands.append((cx, cy, rm))
        cgroups: list[list[tuple[float, float, float]]] = []
        for cx, cy, r_s in cands:
            placed = False
            for grp in cgroups:
                if abs(grp[0][0] - cx) <= 0.5 and abs(grp[0][1] - cy) <= 0.5:
                    grp.append((cx, cy, r_s))
                    placed = True
                    break
            if not placed:
                cgroups.append([(cx, cy, r_s)])
        for grp in cgroups:
            cx, cy, r_s = max(grp, key=lambda it: it[2])
            ext = min(3.0, max(1.8, 0.35 * r_s))
            sheet.add(Line(cx - r_s - ext, cy, cx + r_s + ext, cy, layer=CENTER, style="center", owner=own))
            sheet.add(Line(cx, cy - r_s - ext, cx, cy + r_s + ext, layer=CENTER, style="center", owner=own))


def _is_faceted_geo(geo: PartGeometry | None) -> bool:
    return bool(
        geo is not None
        and any(w.startswith(("faceted model", "the model is tessellated", "mesh model"))
                for w in (geo.warnings or []))
    )


def _is_mass_estimate(part: PartInput, opts: dict) -> bool:
    if opts.get("mass_is_estimate") or getattr(part, "mass_is_estimate", False):
        return True
    if not part.mpn and part.make_buy == "buy":
        return True
    return any(
        "calculated mass" in n.lower() or "estimate" in n.lower() or " est" in n.lower()
        for n in (part.notes or [])
    )


def _aspect_ratio(size: tuple[float, float]) -> float:
    w, h = abs(size[0]), abs(size[1])
    if min(w, h) <= 1e-3:
        return 999.0
    return max(w / h, h / w)


def _load_buy_views(part: PartInput, step_path: str, geo: PartGeometry | None, out_dir: str
                    ) -> tuple[dict[str, View], list[str], bool]:
    """Project views for a buy part from its STEP, mesh, or 2D profile (or schematic fallback)."""
    from mfgr.geometry._sources import MESH_SUFFIXES, PROFILE_JSON_NAME, PROFILE_SUFFIXES, Profile2D, STEP_SUFFIXES, mesh_from_geo

    if geo is None or geo.bbox is None or max(geo.bbox.size) <= 1e-6:
        return {}, [], False

    orient = choose_orientation(geo)
    prof_path = Path(out_dir) / PROFILE_JSON_NAME
    ext = Path(step_path).suffix.lower() if step_path else ""
    A_vec = np.asarray(orient.A, dtype=float)
    V_vec = np.asarray(orient.V, dtype=float)
    F_vec = np.cross(A_vec, V_vec)

    def _safe_mesh_views() -> dict[str, View] | None:
        try:
            mesh = mesh_from_geo(step_path, geo)
            mviews = project_mesh_views(mesh, orient)
            if "iso" in mviews and mviews["iso"].visible and _aspect_ratio(mviews["iso"].size) > 1.8:
                alt_iso = project_mesh_view(mesh, "iso", -F_vec, V_vec, hidden=False)
                if alt_iso.visible and _aspect_ratio(alt_iso.size) < _aspect_ratio(mviews["iso"].size) - 0.15:
                    mviews["iso"] = alt_iso
            return mviews
        except Exception as exc:
            log.warning("Mesh projection failed for %s (%s): %s", part.part_number, step_path, exc)
            return None

    views: dict[str, View] | None = None
    if prof_path.is_file():
        try:
            prof = Profile2D.from_dict(json.loads(prof_path.read_text(encoding="utf-8")))
            views = project_profile_views(prof, orient)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Profile JSON load failed for %s (%s): %s", part.part_number, prof_path, exc)
            views = None

    if views is None and ext in PROFILE_SUFFIXES and os.path.isfile(step_path):
        from mfgr.geometry._sources import parse_dxf_profile, parse_svg_profile

        try:
            prof = parse_dxf_profile(step_path, part.shell_thickness_mm) if ext == ".dxf" else parse_svg_profile(step_path, part.shell_thickness_mm)
            views = project_profile_views(prof, orient)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("2D profile parse failed for %s (%s): %s", part.part_number, step_path, exc)
            views = None

    if views is None and (ext in MESH_SUFFIXES or _is_faceted_geo(geo)):
        views = _safe_mesh_views()
    elif views is None and ext in STEP_SUFFIXES and os.path.isfile(step_path):
        try:
            from mfgr.geometry._step import load_shape

            shp = load_shape(step_path)
            views = {n: project_view(shp, n, orient.A, orient.V) for n in ("front", "top", "right")}
            views["iso"] = project_view(shp, "iso", orient.A, orient.V, hidden=False)
            # Standardize foreshortened / swept mirror-pair isometrics by testing the 90-deg quadrant (-F, V)
            if views["iso"].visible and _aspect_ratio(views["iso"].size) > 1.8:
                alt_iso = project_view(shp, "iso", -F_vec, V_vec, hidden=False)
                if alt_iso.visible and _aspect_ratio(alt_iso.size) < _aspect_ratio(views["iso"].size) - 0.15:
                    views["iso"] = alt_iso
            # Fall back to mesh projection if exact HLR returned an empty view
            if not all(views[n].visible for n in ("front", "top", "right")):
                views = _safe_mesh_views()
        except Exception as exc:
            log.warning("STEP HLR failed for %s (%s): %s", part.part_number, step_path, exc)
            views = _safe_mesh_views()
    elif views is None and geo.glb_path and os.path.isfile(geo.glb_path):
        views = _safe_mesh_views()

    if not views:
        return {}, [], False

    # Keep front + top + right unless right view is a degenerate thin strip
    names = [n for n in ("front", "top", "right") if n in views and views[n] is not None]
    if not names:
        return {}, [], False
    fw, fh = views["front"].size if "front" in views else (0.0, 0.0)
    tw, th = views["top"].size if "top" in views else (0.0, 0.0)
    rw, rh = views["right"].size if "right" in views else (0.0, 0.0)
    if "right" in names and rw < 0.08 * max(fw, th, 1.0) and fh < 0.12 * max(fw, th, 1.0):
        names = [n for n in names if n != "right"]
    if not any(views[n].visible for n in names):
        return {}, [], False
    return views, names, True


def _interface_summary(part: PartInput, geo: PartGeometry | None, views: dict[str, View],
                       override: str | None = None) -> str:
    """Summarize mounting holes, shafts, bores or envelope interfaces for the Source-Control table."""
    if override and override.strip():
        return override.strip().upper()
    # Skip automatic hole/bore extraction on faceted/mesh-derived STEP models (prevents bogus mesh holes)
    if _is_faceted_geo(geo):
        return "ENVELOPE OUTLINE & INTERFACES PER SUPPLIER DATASHEET"
    items: list[str] = []
    if geo is not None and geo.features:
        max_span = max(geo.bbox.size) if geo.bbox else 0.0
        holes = [
            f for f in geo.features
            if f.kind in HOLE_KINDS
            and f.params.get("diameter")
            and not (geo.bodies > 4 and max_span > 1.0 and float(f.params.get("depth") or 0.0) >= 0.95 * max_span)
        ]
        by_d: dict[float, int] = {}
        for h in holes:
            d = round(float(h.params["diameter"]), 1)
            by_d[d] = by_d.get(d, 0) + 1
        for d, cnt in sorted(by_d.items()):
            items.append(f"{cnt}X DIA {num(d)} MOUNTING HOLE{'S' if cnt > 1 else ''}")
        shafts = [f for f in geo.features if f.kind == FeatureKind.turned_diameter and f.params.get("diameter")]
        if shafts:
            max_d = max(float(s.params["diameter"]) for s in shafts)
            items.append(f"MAX CYL DIA {num(max_d)}")
    if not items and views and part.make_buy != "buy":
        # Check circles recovered on orthographic views (skipped for bought envelopes so
        # spline shafts / gear rings are never mislabelled as bores without explicit interfaces)
        by_d: dict[float, int] = {}
        for vname in ("front", "top", "right"):
            v = views.get(vname)
            if v is None:
                continue
            view_counts: dict[float, int] = {}
            for c in v.circles:
                if c.visible:
                    d = round(2.0 * c.r, 1)
                    view_counts[d] = view_counts.get(d, 0) + 1
            for d, cnt in view_counts.items():
                by_d[d] = max(by_d.get(d, 0), cnt)
        for d, cnt in sorted(by_d.items())[:3]:
            items.append(f"{cnt}X DIA {num(d)} BORE/MOUNT")
    if not items:
        return "ENVELOPE OUTLINE & INTERFACES PER SUPPLIER DATASHEET"
    return "; ".join(items[:3])


def _extract_mpn_fallback(part: PartInput) -> str:
    if part.mpn:
        return part.mpn
    # Check short parenthesized model code in description, e.g. "(AC-400)" — never generic prose
    m = re.search(r"\(([A-Z][A-Za-z0-9 ./-]{2,18})\)", part.description or "")
    if m and "," not in m.group(1) and any(ch.isdigit() for ch in m.group(1)):
        cand = m.group(1).strip()
        if not re.search(r"\b(mm|cm|in|kg|stroke|twin|carbon|glass|blade|cell|pack)\b", cand, re.I):
            return f"{cand} (PER DESC / PO)"
    return "PER PURCHASE ORDER / DATASHEET"


def _estimate_spec_table_h(width: float, rows: list[tuple[str, str]]) -> float:
    hdr_h = 8.0
    row_h = 7.4
    label_w = min(60.0, width * 0.34)
    val_w = width - label_w
    return hdr_h + sum(max(row_h, len(_wrap_text(v, val_w - 5.0, TEXT_SIZE)) * 4.8 + 3.0) for _, v in rows)


def _draw_spec_table(sheet: Sheet, x0: float, y_top: float, width: float, title: str,
                     rows: list[tuple[str, str]], owner: str = "table") -> float:
    """Draw a clean bordered specification table descending from ``y_top`` and return ``y_bottom``.

    All text is >= 3.5 mm with generous cell padding so ``LAY-01`` and ``LAY-03`` pass cleanly.
    """
    hdr_h = 8.0
    row_h = 7.4
    label_w = min(60.0, width * 0.34)
    val_w = width - label_w

    # Pre-wrap row values to compute exact heights
    wrapped: list[tuple[str, list[str], float]] = []
    for k, v in rows:
        lines = _wrap_text(v, val_w - 5.0, TEXT_SIZE)
        h = max(row_h, len(lines) * 4.8 + 3.0)
        wrapped.append((k, lines, h))

    total_h = hdr_h + sum(h for _, _, h in wrapped)
    y_bot = y_top - total_h

    # Outer table frame (medium stroke: clean contrast and counted toward sheet fill)
    sheet.add(Poly([(x0, y_bot), (x0 + width, y_bot), (x0 + width, y_top), (x0, y_top)],
                   layer=DIMS, style="medium", closed=True, owner=owner))
    # Header divider
    y_cur = y_top - hdr_h
    sheet.add(Line(x0, y_cur, x0 + width, y_cur, layer=DIMS, style="medium", owner=owner))
    sheet.add(Text(x0 + 2.5, y_top - hdr_h / 2.0, title, TEXT_SIZE, layer=TEXT, anchor="start",
                   bold=True, owner=owner, kind="label"))
    # Column separator below header
    sheet.add(Line(x0 + label_w, y_bot, x0 + label_w, y_cur, layer=DIMS, style="thin", owner=owner))

    for k, lines, h in wrapped:
        y_next = y_cur - h
        # Key label centred vertically in row
        k_txt = _truncate_text(k, label_w - 4.0, TEXT_SIZE, bold=True)
        sheet.add(Text(x0 + 2.2, y_cur - h / 2.0, k_txt, TEXT_SIZE, layer=TEXT, anchor="start",
                       bold=True, owner=owner, kind="label"))
        # Value lines
        top_text_y = y_cur - 1.5 - 2.4
        for li, ln in enumerate(lines):
            sheet.add(Text(x0 + label_w + 2.5, top_text_y - li * 4.8, ln, TEXT_SIZE, layer=TEXT,
                           anchor="start", owner=owner, kind="note"))
        if y_next > y_bot + 0.1:
            sheet.add(Line(x0, y_next, x0 + width, y_next, layer=DIMS, style="thin", owner=owner))
        y_cur = y_next

    return y_bot


def _parse_cutlist_lengths(cutlist: dict) -> tuple[list[float], int]:
    """Coerce cutlist lengths to positive finite floats; return (valid_mm, skipped_count)."""
    out: list[float] = []
    skipped = 0
    for raw in (cutlist.get("lengths_mm") or []):
        v = _coerce_finite_float(raw)
        if v is None or v <= 0.0:
            skipped += 1
            continue
        out.append(v)
    if skipped:
        log.warning("Cutlist ignored %d non-numeric or non-positive length entry(ies)", skipped)
    return out, skipped


def _cutlist_unit_info(units: str | None) -> tuple[str, float, str]:
    u = (units or "mm").strip().lower()
    if u in ("in", "inch", "inches"):
        return "in", 1.0 / MM_PER_IN, "IN"
    return "mm", 1.0, "MM"


def _cutlist_footer(cutlist: dict, *, units: str = "mm") -> str:
    lengths, _ = _parse_cutlist_lengths(cutlist)
    u_key, k, u_lbl = _cutlist_unit_info(units)
    tot_mm = sum(lengths)
    stock = (str(cutlist.get("stock") or "")).strip().upper()
    if u_key == "in":
        tot_in = tot_mm * k
        tot_ft = tot_in / 12.0
        s = f"TOTAL: {len(lengths)} PCS — {tot_in:,.2f} IN ({tot_ft:.2f} FT)"
    else:
        tot_m = tot_mm / 1000.0
        s = f"TOTAL: {len(lengths)} PCS — {tot_mm:,.0f} {u_lbl} ({tot_m:.2f} M)"
    if stock:
        s += f" | STOCK: {stock}"
    return s


def _estimate_cutlist_table_h(width: float, cutlist: dict, *, units: str = "mm") -> float:
    lengths, _ = _parse_cutlist_lengths(cutlist)
    if not lengths:
        return 0.0
    n_cols = 3 if len(lengths) >= 12 else (2 if len(lengths) >= 5 else 1)
    n_rows = math.ceil(len(lengths) / n_cols)
    foot_lines = _wrap_text(_cutlist_footer(cutlist, units=units), width - 5.0, TEXT_SIZE)
    foot_h = max(7.4, len(foot_lines) * 4.8 + 3.0)
    return 7.8 + 6.4 + n_rows * 6.2 + foot_h


def _draw_cutlist_table(sheet: Sheet, x0: float, y_top: float, width: float, cutlist: dict,
                        owner: str = "cutlist", *, units: str = "mm") -> float:
    """Draw a multi-column cut-to-length schedule table (all text >= 3.5 mm) and return ``y_bottom``."""
    lengths, _ = _parse_cutlist_lengths(cutlist)
    if not lengths:
        return y_top
    u_key, k, u_lbl = _cutlist_unit_info(units)
    raw_tol = _coerce_finite_float(cutlist.get("tol_mm"))
    tol_mm = raw_tol if (raw_tol is not None and raw_tol >= 0.0) else 1.0
    tol_disp = round(tol_mm * k, 4 if u_key == "in" else 3)
    title = str(cutlist.get("title") or f"CUT-LENGTH SCHEDULE ({u_lbl}, ±{num(tol_disp)} {u_lbl})").upper()
    n_cols = 3 if len(lengths) >= 12 else (2 if len(lengths) >= 5 else 1)
    n_rows = math.ceil(len(lengths) / n_cols)
    hdr_h, col_h, row_h = 7.8, 6.4, 6.2
    foot_lines = _wrap_text(_cutlist_footer(cutlist, units=units), width - 5.0, TEXT_SIZE)
    foot_h = max(7.4, len(foot_lines) * 4.8 + 3.0)
    total_h = hdr_h + col_h + n_rows * row_h + foot_h
    y_bot = y_top - total_h

    sheet.add(Poly([(x0, y_bot), (x0 + width, y_bot), (x0 + width, y_top), (x0, y_top)],
                   layer=DIMS, style="medium", closed=True, owner=owner))
    y_hdr = y_top - hdr_h
    sheet.add(Line(x0, y_hdr, x0 + width, y_hdr, layer=DIMS, style="medium", owner=owner))
    sheet.add(Text(x0 + 2.5, y_top - hdr_h / 2.0, title, TEXT_SIZE, layer=TEXT, anchor="start",
                   bold=True, owner=owner, kind="label"))

    y_col = y_hdr - col_h
    sheet.add(Line(x0, y_col, x0 + width, y_col, layer=DIMS, style="medium", owner=owner))
    y_foot = y_bot + foot_h
    sheet.add(Line(x0, y_foot, x0 + width, y_foot, layer=DIMS, style="medium", owner=owner))

    grp_w = width / n_cols
    id_w = min(20.0, grp_w * 0.34)
    val_w = grp_w - id_w
    for ci in range(n_cols):
        gx = x0 + ci * grp_w
        if ci > 0:
            sheet.add(Line(gx, y_foot, gx, y_hdr, layer=DIMS, style="medium", owner=owner))
        sheet.add(Line(gx + id_w, y_foot, gx + id_w, y_hdr, layer=DIMS, style="thin", owner=owner))
        sheet.add(Text(gx + id_w / 2.0, y_hdr - col_h / 2.0, "#", TEXT_SIZE, layer=TEXT,
                       anchor="middle", bold=True, owner=owner, kind="label"))
        sheet.add(Text(gx + id_w + val_w / 2.0, y_hdr - col_h / 2.0, "LEN", TEXT_SIZE, layer=TEXT,
                       anchor="middle", bold=True, owner=owner, kind="label"))

    for ri in range(n_rows):
        y_row_top = y_col - ri * row_h
        y_row_mid = y_row_top - row_h / 2.0
        if ri > 0:
            sheet.add(Line(x0, y_row_top, x0 + width, y_row_top, layer=DIMS, style="thin", owner=owner))
        for ci in range(n_cols):
            idx = ci * n_rows + ri
            if idx >= len(lengths):
                continue
            gx = x0 + ci * grp_w
            sheet.add(Text(gx + id_w / 2.0, y_row_mid, str(idx + 1), TEXT_SIZE, layer=TEXT,
                           anchor="middle", owner=owner, kind="note"))
            val_disp = round(lengths[idx] * k, 4) if u_key == "in" else lengths[idx]
            val_s = f"{val_disp:.4f}".rstrip("0").rstrip(".") if u_key == "in" else num(val_disp)
            sheet.add(Text(gx + id_w + val_w / 2.0, y_row_mid, val_s, TEXT_SIZE, layer=TEXT,
                           anchor="middle", owner=owner, kind="note"))

    top_foot_y = y_foot - 1.5 - 2.4
    for li, ln in enumerate(foot_lines):
        sheet.add(Text(x0 + 2.5, top_foot_y - li * 4.8, ln, TEXT_SIZE, layer=TEXT,
                       anchor="start", bold=(li == 0), owner=owner, kind="note"))
    return y_bot


def _draw_top_pattern_dims(sheet: Sheet, vt: View, tr: tuple[float, float, float, float],
                           vx1: float, vy1: float, dims: list[DrawingDimension]) -> None:
    """When Top View shows a clean 2x2 rectangular pattern of identical circular bosses/holes,
    add reference pattern-center dimensions and a clean OD/ID callout without overlapping."""
    vis_c = [c for c in vt.circles if c.visible and c.r >= 1.0]
    if len(vis_c) < 4:
        return
    # Cluster concentric visible circles by center
    clusters: list[tuple[float, float, float, float]] = []  # (cx, cy, max_r, min_r)
    for c in vis_c:
        hit = None
        for idx, (gx, gy, rmax, rmin) in enumerate(clusters):
            if math.hypot(c.cx - gx, c.cy - gy) <= 0.25:
                clusters[idx] = (gx, gy, max(rmax, c.r), min(rmin, c.r))
                hit = idx
                break
        if hit is None:
            clusters.append((c.cx, c.cy, c.r, c.r))
    if len(clusters) != 4:
        return
    rmax0, rmin0 = clusters[0][2], clusters[0][3]
    if any(abs(c[2] - rmax0) > 0.15 or abs(c[3] - rmin0) > 0.15 for c in clusters):
        return
    xs_u: list[float] = []
    ys_u: list[float] = []
    for cx, cy, _, _ in clusters:
        if not any(abs(cx - u) <= 0.15 for u in xs_u):
            xs_u.append(cx)
        if not any(abs(cy - u) <= 0.15 for u in ys_u):
            ys_u.append(cy)
    if len(xs_u) != 2 or len(ys_u) != 2:
        return
    xs_u.sort()
    ys_u.sort()
    dx_m = xs_u[1] - xs_u[0]
    dy_m = ys_u[1] - ys_u[0]
    if dx_m < 4.0 or dy_m < 4.0:
        return
    sx0, sy0 = vt.s(xs_u[0], ys_u[0])
    sx1, sy1 = vt.s(xs_u[1], ys_u[1])
    if (sx1 - sx0) < 12.0 or (sy1 - sy0) < 12.0:
        return
    # Horizontal pattern center dim above Top View
    y_dim_h = tr[3] + 9.5
    if y_dim_h + 4.0 < vy1:
        lbl_h = f"({num(dx_m)})"
        _draw_ref_dim_h(sheet, sx0, sx1, tr[3], y_dim_h, lbl_h, "dim:pat_x")
        dims.append(DrawingDimension(characteristic_id=None, view="top", text=lbl_h, balloon=None))
    # Vertical pattern center dim to the right of Top View
    x_dim_v = tr[2] + 10.5
    lbl_v = f"({num(dy_m)})"
    if x_dim_v + text_width(lbl_v, TEXT_SIZE) + 6.0 < vx1:
        _draw_ref_dim_v(sheet, sy0, sy1, tr[2], x_dim_v, lbl_v, "dim:pat_y")
        dims.append(DrawingDimension(characteristic_id=None, view="top", text=lbl_v, balloon=None))
    # Clean leader callout from upper-right outer circle into clear upper-right quadrant
    r_s = rmax0 * vt.scale
    tip_x = sx1 + r_s * 0.7071
    tip_y = sy1 + r_s * 0.7071
    elbow_x = max(tr[2] + 10.0, sx1 + r_s + 8.0)
    elbow_y = tr[3] + 11.5
    shoulder = 5.5
    if abs(rmax0 - rmin0) >= 0.3:
        lbl_c = f"4X (Ø{num(2.0 * rmax0)}) OD / (Ø{num(2.0 * rmin0)}) ID"
    else:
        lbl_c = f"4X (Ø{num(2.0 * rmax0)})"
    if elbow_x + shoulder + text_width(lbl_c, TEXT_SIZE) + 2.0 <= vx1 and elbow_y + 3.5 <= vy1:
        own = "dim:pat_dia"
        sheet.add(Line(tip_x, tip_y, elbow_x, elbow_y, layer=DIMS, style="thin", owner=own))
        sheet.add(Line(elbow_x, elbow_y, elbow_x + shoulder, elbow_y, layer=DIMS, style="thin", owner=own))
        _draw_arrow(sheet, (tip_x, tip_y), tip_x - elbow_x, tip_y - elbow_y, own)
        sheet.add(Text(elbow_x + shoulder + 1.5, elbow_y, lbl_c, TEXT_SIZE, layer=TEXT,
                       anchor="start", owner=own, kind="dim"))
        dims.append(DrawingDimension(characteristic_id=None, view="top", text=lbl_c, balloon=None))


def _resolve_short_title(description: str, part_number: str, opts: dict) -> tuple[str, str | None]:
    """Return ``(title_block_text, overflow_full_description_note_or_None)``.

    Prevents long prose descriptions from overflowing or shrinking below 2.0 mm in the title block
    while preserving 100% of the verbatim specification text on the sheet.
    """
    full = re.sub(r"\s+", " ", (description or "").strip())
    short = re.sub(r"\s+", " ", str(opts.get("short_title") or "").strip())
    if short:
        overflow = f"FULL DESCRIPTION: {full}" if full and full.upper() != short.upper() else None
        return short, overflow
    if len(full) <= 95:
        return (full or part_number), None
    # Split cleanly at first semicolon or colon, else nearest comma/space <= 85 chars
    head = full
    for sep in (";", ":"):
        if sep in full and 16 <= full.index(sep) <= 95:
            head = full[:full.index(sep)].strip()
            break
    else:
        cut = full[:85].rfind(",")
        if cut < 24:
            cut = full[:85].rfind(" ")
        head = full[:cut].strip() if cut >= 16 else full[:85].strip()
    return head, f"FULL DESCRIPTION: {full}"


def _layout_notes_metrics(note_items: list[tuple[str, str | None, int | None]],
                          notes_x0: float, notes_max_x: float, max_h: float,
                          line_pitch: float = 5.4) -> tuple[bool, float, int]:
    """Measure whether notes fit in 1 column within ``max_h`` or need 2 columns.

    Returns ``(use_two_cols, required_height, split_idx)`` where balloons sit in a left gutter
    adjacent to each note line (never floating 200-300 mm away).
    """
    bal_gutter = 2.0 * BALLOON_R + 3.2
    w1 = max(40.0, notes_max_x - notes_x0 - bal_gutter)
    h1 = 7.5 + sum(
        max(len(_wrap_text(f"{n_no}. {txt}", w1, TEXT_SIZE)) * line_pitch, 8.2 if bal else line_pitch)
        for n_no, (txt, _, bal) in enumerate(note_items, start=1)
    )
    if h1 <= max_h:
        return False, h1, len(note_items)
    col_gap = 6.0
    col_w = (notes_max_x - notes_x0 - col_gap) / 2.0
    w2 = max(35.0, col_w - bal_gutter)
    row_hs = [
        max(len(_wrap_text(f"{n_no}. {txt}", w2, TEXT_SIZE)) * line_pitch, 8.2 if bal else line_pitch)
        for n_no, (txt, _, bal) in enumerate(note_items, start=1)
    ]
    best_mid = (len(note_items) + 1) // 2
    best_h = 1e9
    for mid in range(1, len(note_items)):
        h_cand = max(sum(row_hs[:mid]), sum(row_hs[mid:]))
        if h_cand < best_h:
            best_h = h_cand
            best_mid = mid
    return True, 7.5 + best_h, best_mid


def _draw_notes_block(sheet: Sheet, heading: str, note_items: list[tuple[str, str | None, int | None]],
                      notes_x0: float, notes_max_x: float, notes_top_y: float,
                      use_two_cols: bool, split_idx: int, line_pitch: float = 5.4,
                      y_floor: float | None = None) -> tuple[float, int]:
    """Render numbered general notes + left-gutter adjacent ballooned inspection characteristics.

    Returns ``(min_y_drawn, dropped_items_count)`` clamped strictly above ``y_floor`` when supplied.
    """
    bal_gutter = 2.0 * BALLOON_R + 3.2  # 9.6 mm (<= 12 mm so svgsheet keeps region='notes', >= 2.8 mm gap)
    if y_floor is not None and notes_top_y - 6.5 < y_floor:
        log.warning("Notes block omitted completely: top_y %.1f below floor %.1f", notes_top_y, y_floor)
        return notes_top_y, len(note_items)
    sheet.add(Text(notes_x0, notes_top_y, heading, TEXT_SIZE, layer=TEXT,
                   anchor="start", bold=True, owner="notes", kind="note"))
    min_y = notes_top_y
    dropped = 0
    if not use_two_cols:
        text_x = notes_x0 + bal_gutter
        bal_x = notes_x0 + BALLOON_R + 0.4
        text_w = max(40.0, notes_max_x - text_x)
        cur_y = notes_top_y - 6.5
        for n_no, (txt, cid, bal) in enumerate(note_items, start=1):
            lns = _wrap_text(f"{n_no}. {txt}", text_w, TEXT_SIZE)
            row_h = max(len(lns) * line_pitch, 8.2 if bal else line_pitch)
            item_bot = cur_y - (len(lns) - 1) * line_pitch - 1.5
            if y_floor is not None and item_bot < y_floor:
                dropped += len(note_items) - n_no + 1
                break
            first_y = cur_y
            for li, ln in enumerate(lns):
                ly = cur_y - li * line_pitch
                sheet.add(Text(text_x, ly, ln, TEXT_SIZE, layer=TEXT,
                               anchor="start", owner="notes", kind="note"))
                min_y = min(min_y, ly)
            if bal is not None and cid is not None:
                _draw_balloon(sheet, bal_x, first_y, bal, cid)
                min_y = min(min_y, first_y - BALLOON_R)
            cur_y -= row_h
        if dropped:
            log.warning("Notes block truncated %d item(s) at frame floor %.1f mm", dropped, y_floor)
        return min_y, dropped

    col_gap = 6.0
    col_w = (notes_max_x - notes_x0 - col_gap) / 2.0
    col_text_w = max(35.0, col_w - bal_gutter)
    # Column 2 heading starts with 'NOTES' so svgsheet._assign_regions keeps both columns in region='notes'
    col2_x0 = notes_x0 + col_w + col_gap
    sheet.add(Text(col2_x0, notes_top_y, "NOTES (CONT.):", TEXT_SIZE, layer=TEXT,
                   anchor="start", bold=True, owner="notes", kind="note"))
    indexed = [(n_no, txt, cid, bal) for n_no, (txt, cid, bal) in enumerate(note_items, start=1)]
    for ci, grp in enumerate((indexed[:split_idx], indexed[split_idx:])):
        cx0 = notes_x0 if ci == 0 else col2_x0
        text_x = cx0 + bal_gutter
        bal_x = cx0 + BALLOON_R + 0.4
        cur_y = notes_top_y - 6.5
        for gi, (n_no, txt, cid, bal) in enumerate(grp):
            lns = _wrap_text(f"{n_no}. {txt}", col_text_w, TEXT_SIZE)
            row_h = max(len(lns) * line_pitch, 8.2 if bal else line_pitch)
            item_bot = cur_y - (len(lns) - 1) * line_pitch - 1.5
            if y_floor is not None and item_bot < y_floor:
                dropped += len(grp) - gi
                break
            first_y = cur_y
            for li, ln in enumerate(lns):
                ly = cur_y - li * line_pitch
                sheet.add(Text(text_x, ly, ln, TEXT_SIZE, layer=TEXT,
                               anchor="start", owner="notes", kind="note"))
                min_y = min(min_y, ly)
            if bal is not None and cid is not None:
                _draw_balloon(sheet, bal_x, first_y, bal, cid)
                min_y = min(min_y, first_y - BALLOON_R)
            cur_y -= row_h
    if dropped:
        log.warning("Two-column notes block truncated %d item(s) at frame floor %.1f mm", dropped, y_floor)
    return min_y, dropped


def _collect_layout_waivers(
    sh: Sheet,
    part: PartInput,
    opts: dict,
    *,
    check_share: bool,
    context_label: str,
) -> tuple[list[str], list[str]]:
    """Probe sheet_fill / view_share cleanly and record layout waivers with actor attribution."""
    waivers: list[str] = []
    reasons: list[str] = []
    actor = str(
        opts.get("waiver_actor")
        or opts.get("approved_by")
        or opts.get("checked_by")
        or opts.get("drawn_by")
        or ""
    ).strip()
    require_actor = bool(opts.get("require_waiver_actor", False))
    allow_auto = opts.get("auto_waive_layout", True) is not False

    try:
        sm = read_svg(svg_text(sh))
        fill = sheet_fill(sm)
        if fill is not None and fill < 0.40:
            if not allow_auto or (require_actor and not actor):
                reasons.append(f"LAY-07: sheet use {100 * fill:.0f}% < 40% ({context_label}; no waiver actor)")
            else:
                actor_tag = actor or "auto-layout; pending engineer sign-off"
                waivers.append(
                    f"LAY-07: sheet use {100 * fill:.0f}% at the largest standard scale that fits "
                    f"({context_label}; actor={actor_tag})"
                )
        if check_share:
            share = view_share(sm)
            if share and share < 0.10:
                if not allow_auto or (require_actor and not actor):
                    reasons.append(f"LAY-12: view spans {100 * share:.0f}% < 10% ({context_label}; no waiver actor)")
                else:
                    actor_tag = actor or "auto-layout; pending engineer sign-off"
                    waivers.append(
                        f"LAY-12: slender vendor item spans {100 * share:.0f}% at the largest standard scale "
                        f"that fits ({context_label}; actor={actor_tag})"
                    )
    except Exception as exc:
        log.warning("%s fill/share waiver probe failed for %s: %s", context_label, part.part_number, exc)
        reasons.append(f"layout fill/share probe failed: {exc}")
    return waivers, reasons


def _write_and_verify(sheet: Sheet, part: PartInput, plan: InspectionPlan, dims: list[DrawingDimension],
                      record_views: list[str], out_dir: str, sheet_size: str, scale: float,
                      metadata: dict | None, watermark: str | None, waivers: list[str] | None = None,
                      geo: PartGeometry | None = None, extra_checks: dict[str, bool] | None = None,
                      extra_reasons: list[str] | None = None) -> Drawing:
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    safe_pn = _safe_filename_part(part.part_number, "part")
    safe_rev = _safe_filename_part(part.revision, "0")
    base = str(out_root / f"{safe_pn}_{safe_rev}")
    svg, pdf, dxf = base + ".svg", base + ".pdf", base + ".dxf"
    draft_svg, draft_pdf = _stamped_path(svg), _stamped_path(pdf)
    for target in (svg, pdf, dxf, draft_svg, draft_pdf):
        if not Path(target).resolve().is_relative_to(out_root):
            raise ValueError(f"refusing to write outside output directory {out_root}: {target}")
    write_svg(sheet, svg)
    write_pdf(sheet, pdf, title=f"{part.part_number} rev {part.revision}", metadata=metadata)
    for p_ in (draft_svg, draft_pdf):
        if os.path.isfile(p_):
            os.remove(p_)
    if watermark:
        write_svg(sheet, draft_svg, watermark=watermark)
        write_pdf(sheet, draft_pdf, title=f"{part.part_number} rev {part.revision}",
                  metadata=metadata, watermark=watermark)
    write_dxf(sheet, dxf)

    reasons: list[str] = list(extra_reasons or [])
    allowed_views = set(record_views) | {_NOTES_VIEW}
    bad_dim_views = sorted({d.view for d in dims if d.view not in allowed_views})
    if bad_dim_views:
        reasons.append("dimensions reference unknown view(s): " + ", ".join(bad_dim_views))
    placed_ids = {d.characteristic_id for d in dims if d.characteristic_id}
    missing = [c.id for c in plan.characteristics if c.id not in placed_ids]
    if missing:
        reasons.append("characteristics not on the drawing: " + ", ".join(missing))

    out_ok = True
    no_overlaps = True
    fits_sheet = bool((extra_checks or {}).get("fits_sheet", True))
    views_present = bool(record_views) and bool(sheet.prims)
    geom_ok = True
    dx: list = []
    try:
        dx = read_dxf_texts(dxf)
        balloons = set()
        for t in dx:
            if t[3] == "balloon":
                lo_b, _, hi_b = t[1].partition("-")
                if lo_b.isdigit():
                    balloons.update(str(n) for n in range(int(lo_b), int(hi_b or lo_b) + 1))
        for d in dims:
            if d.balloon is not None and str(d.balloon) not in balloons:
                out_ok = False
                reasons.append(f"DXF is missing balloon {d.balloon}")
        data = Path(pdf).read_bytes()
        if not data.startswith(b"%PDF") or len(re.findall(rb"/Type\s*/Page\b", data)) != 1:
            out_ok = False
            reasons.append("PDF is not a single-page document")
    except Exception as e:
        out_ok = False
        reasons.append(f"output re-read failed: {e}")

    try:
        from mfgr.drawing_lint import read_svg
        from mfgr.drawing_lint.rules import Config, Ctx, rule_lay02_overlaps

        sm = read_svg(svg_text(sheet))
        ov_hits = rule_lay02_overlaps(Ctx(sm, None, None, None, None, None, Config()))
        if ov_hits:
            no_overlaps = False
            reasons.append(f"layout overlaps detected ({len(ov_hits)})")
        tol_b = 1.5
        for t in sm.texts:
            x0, y0, x1, y1 = t.box
            if x0 < -tol_b or y0 < -tol_b or x1 > sheet.width + tol_b or y1 > sheet.height + tol_b:
                fits_sheet = False
                reasons.append(f"text outside sheet bounds: {t.s!r}")
                break
        if fits_sheet:
            for sg in sm.segs:
                if min(sg.x1, sg.x2) < -tol_b or min(sg.y1, sg.y2) < -tol_b or max(sg.x1, sg.x2) > sheet.width + tol_b or max(sg.y1, sg.y2) > sheet.height + tol_b:
                    fits_sheet = False
                    reasons.append("line geometry extends outside sheet bounds")
                    break
    except Exception as exc:
        log.warning("layout verification check failed for %s: %s", part.part_number, exc)
        no_overlaps = False
        fits_sheet = False
        reasons.append(f"layout check failed: {exc}")

    if not views_present:
        reasons.append("no views present on drawing")
    elif record_views != ["spec_sheet"]:
        has_view_prim = any(
            isinstance(getattr(el, "owner", None), str) and el.owner.startswith("view:")
            for el in sheet.prims
        )
        if not has_view_prim:
            views_present = False
            reasons.append("missing view geometry primitives")

    if geo is not None and max(geo.bbox.size) <= 1e-6 and record_views not in (["envelope"], ["spec_sheet"]):
        geom_ok = False
        reasons.append("geometry bounding box is degenerate")

    checks = {
        "all_characteristics_dimensioned": not missing,
        "no_overlaps": no_overlaps,
        "fits_sheet": fits_sheet,
        "views_present": views_present,
        "outputs_valid": out_ok,
        "geometry_matches_features": geom_ok,
    }
    ready = all(checks.values()) and not reasons
    fail_n = sum(1 for v in checks.values() if not v)
    score = 1.0 if ready else round(max(0.2, 1.0 - 0.15 * max(fail_n, 1)), 2)
    return Drawing(
        part_number=part.part_number,
        revision=part.revision,
        sheet=sheet_size,
        views=record_views,
        dimensions=dims,
        svg_path=svg,
        pdf_path=pdf,
        dxf_path=dxf,
        checks=checks,
        waivers=list(waivers or []),
        required=True,
        confidence=Confidence(score=score, ready=ready, reasons=reasons,
                              estimates={"scale": scale}),
    )


def draft_buy_drawing(part: PartInput, step_path: str, geo: PartGeometry | None, plan: InspectionPlan,
                      out_dir: str, sheet_size: str = "A3", notes: list[str] | None = None,
                      options: dict | None = None) -> Drawing:
    """Draft a Source-Control / Envelope Drawing for a bought item."""
    opts = dict(options or {})
    units = str(opts.get("units") or "mm").strip().lower()
    if units not in ("mm", "in", "inch", "inches"):
        units = "mm"
    u_key, u_k, u_lbl = _cutlist_unit_info(units)
    extra = list(opts.get("title_extra") or [])
    if not any(k.upper() == "DOC TYPE" for k, _ in extra):
        extra = (extra[:3] + [("DOC TYPE", "SOURCE CONTROL")]) if len(extra) >= 4 else (extra + [("DOC TYPE", "SOURCE CONTROL")])

    views, names, has_model = _load_buy_views(part, step_path, geo, out_dir)
    raw_cutlist = opts.get("cutlist") if isinstance(opts.get("cutlist"), dict) else None
    cutlist: dict | None = None
    cutlist_lengths_mm: list[float] = []
    cutlist_skipped = 0
    if raw_cutlist is not None:
        cutlist_lengths_mm, cutlist_skipped = _parse_cutlist_lengths(raw_cutlist)
        if cutlist_lengths_mm:
            cutlist = raw_cutlist

    raw_func = opts.get("functional_table") if isinstance(opts.get("functional_table"), dict) else None
    func_rows_clean: list[tuple[str, str]] = []
    if raw_func is not None:
        for row in (raw_func.get("rows") or []):
            if isinstance(row, (list, tuple)) and len(row) == 2:
                k_s = re.sub(r"\s+", " ", str(row[0] if row[0] is not None else "")).strip()
                v_s = re.sub(r"\s+", " ", str(row[1] if row[1] is not None else "")).strip()
                if k_s or v_s:
                    func_rows_clean.append((k_s, v_s))
            else:
                log.warning("Skipping malformed functional_table row %r on %s", row, part.part_number)
    func_tbl = {**raw_func, "rows": func_rows_clean} if (raw_func is not None and func_rows_clean) else None

    if opts.get("envelope_text"):
        env_str = str(opts["envelope_text"]).strip().upper()
    elif geo is not None and geo.bbox is not None and max(geo.bbox.size) > 1e-6:
        sx, sy, sz = geo.bbox.size
        env_str = f"{num(sx)} X {num(sy)} X {num(sz)} MM"
    else:
        env_str = "SEE SUPPLIER DATASHEET"

    is_est = _is_mass_estimate(part, opts)
    mpn_str = _extract_mpn_fallback(part)
    sup_str = (part.supplier or "PER PURCHASE ORDER").upper()
    mk = _coerce_finite_float(getattr(part, "mass_kg", None))
    if opts.get("declared_mass_text"):
        mass_str = str(opts["declared_mass_text"]).strip().upper()
    elif mk is not None and mk > 0.0:
        mass_str = f"{mk:.3f} KG EST" if is_est else f"{mk:.3f} KG"
    else:
        mass_str = "RECORD ON RECEIPT"

    kit_note = next((c.description for c in plan.characteristics if c.description.startswith("Pieces per kit")), None)
    if opts.get("package_str"):
        qty_str = str(opts["package_str"]).strip().upper()
    elif cutlist:
        raw_tol = _coerce_finite_float(cutlist.get("tol_mm"))
        tol_c = raw_tol if (raw_tol is not None and raw_tol >= 0.0) else 1.0
        tot_mm = sum(cutlist_lengths_mm)
        if u_key == "in":
            tot_disp = tot_mm * u_k
            tol_disp = round(tol_c * u_k, 4)
            qty_str = f"{len(cutlist_lengths_mm)} CUT STRIPS (TOTAL {tot_disp:,.2f} IN / {tot_disp / 12.0:.2f} FT) ±{num(tol_disp)} {u_lbl}"
        else:
            qty_str = f"{len(cutlist_lengths_mm)} CUT STRIPS (TOTAL {tot_mm:,.0f} MM / {tot_mm / 1000.0:.2f} M) ±{num(tol_c)} MM"
    elif kit_note:
        qty_str = kit_note.upper()
    elif geo is not None and geo.bodies > 1:
        qty_str = "1 ASSEMBLED UNIT (EA)"
    else:
        qty_str = "1 UNIT PER LINE"

    iface_str = _interface_summary(part, geo, views, override=opts.get("interfaces"))
    spec_str = (part.spec or next((str(n) for n in (part.notes or []) if "spec" in str(n).lower()), None)
                or "RECEIVING INSPECTION PER PLAN").upper()

    spec_rows = [
        ("SUPPLIER", sup_str),
        ("MFR PART NO.", mpn_str.upper()),
        ("MAX ENVELOPE", _sanitize_decimals(env_str)),
        ("DECLARED MASS", mass_str),
        ("PACKAGE / KIT", _sanitize_decimals(qty_str)),
        ("INTERFACES", _sanitize_decimals(iface_str)),
        ("GOVERNING SPEC", spec_str),
    ]

    title_text, overflow_desc = _resolve_short_title(part.description or "", part.part_number, opts)

    # Build numbered notes: general notes + ALL caller notes (never silently truncated) + ballooned receiving checks
    if cutlist:
        raw_tol = _coerce_finite_float(cutlist.get("tol_mm"))
        tol_c = raw_tol if (raw_tol is not None and raw_tol >= 0.0) else 1.0
        tol_disp = round(tol_c * u_k, 4 if u_key == "in" else 3)
        note2 = (
            f"ALL ENVELOPE DIMENSIONS REFERENCE ONLY; CUT LENGTHS ±{num(tol_disp)} {u_lbl} PER CUT-LENGTH SCHEDULE; "
            "RAW STOCK SECTION & ACCEPTANCE CRITERIA PER RECEIVING PLAN."
        )
    else:
        note2 = "ALL DIMENSIONS REFERENCE UNLESS OTHERWISE SPECIFIED; ENVELOPE AND INTERFACES PER SUPPLIER DATASHEET."
    gen_notes = [
        "DIMENSIONS ARE IN MILLIMETERS. SOURCE CONTROL / ENVELOPE DRAWING — NOT FOR MANUFACTURE.",
        note2,
        "CIRCLED NUMBERS DENOTE RECEIVING-INSPECTION CHARACTERISTICS PER QUALITY PLAN.",
    ]
    if overflow_desc:
        clean_od = _sanitize_decimals(overflow_desc.upper().rstrip(".")) + "."
        if clean_od not in gen_notes:
            gen_notes.append(clean_od)
    for pn in (notes or []):
        if pn is None:
            continue
        pn_s = re.sub(r"\s+", " ", str(pn)).strip()
        if not pn_s:
            continue
        clean = _sanitize_decimals(pn_s.upper().rstrip(".")) + "."
        if clean not in gen_notes:
            gen_notes.append(clean)

    note_items: list[tuple[str, str | None, int | None]] = [(g, None, None) for g in gen_notes]
    dims: list[DrawingDimension] = []
    for idx, c in enumerate(plan.characteristics, start=1):
        txt = _sanitize_decimals(c.description.upper().rstrip(".")) + _fmt_char_tol(c)
        note_items.append((txt, c.id, idx))
        dims.append(DrawingDimension(characteristic_id=c.id, view=_NOTES_VIEW, text=txt, balloon=idx))

    date_str = str(opts.get("date") or _dt.date.today().isoformat())
    drawn_by = str(opts.get("drawn_by") or "")
    checked_by = str(opts.get("checked_by") or "")
    approved_by = str(opts.get("approved_by") or "")
    show_status_banner = (
        (not checked_by or not approved_by)
        and (
            bool(opts.get("status"))
            or any("CHECK PRINT" in g or "PRE-RELEASE" in g for g in gen_notes)
        )
    )
    status_label = str(opts.get("status") or "PRE-RELEASE CHECK PRINT").upper()

    # ASME Y14.35 Revision Block whenever rev != 'A' or explicit revisions list supplied
    raw_revs = opts.get("revisions") or getattr(part, "revisions", None)
    revs: list[dict] | None = None
    if raw_revs:
        revs = []
        for r in raw_revs:
            if isinstance(r, dict):
                revs.append(r)
            elif isinstance(r, (list, tuple)):
                vals = list(r) + [""] * max(0, 5 - len(r))
                revs.append({"rev": vals[0], "zone": vals[1], "description": vals[2], "date": vals[3], "appr": vals[4]})
    elif (part.revision or "A").strip().upper() != "A":
        revs = [{
            "rev": part.revision,
            "zone": "ALL",
            "description": f"Rev {part.revision} update (pending sign-off)",
            "date": date_str,
            "appr": "",
        }]

    # Estimate right-column and left-column requirements honoring requested sheet_size
    spec_w_est = 180.0 - (1.5 if revs else 0.0)
    est_rev_h = (15.0 + 11.5 * len(revs)) if revs else 0.0
    est_spec_h = _estimate_spec_table_h(spec_w_est, spec_rows)
    est_cut_h = (_estimate_cutlist_table_h(spec_w_est, cutlist, units=units) + 6.0) if cutlist else 0.0
    tb_h_est = 56.0 + (8.0 if extra else 0.0)
    right_min_h = est_rev_h + (4.0 if revs else 5.0) + est_spec_h + est_cut_h + (56.0 if has_model else 10.0) + tb_h_est + 6.0

    def _sheet_fits_right(sz_name: str) -> bool:
        W_, H_ = SHEETS[sz_name]
        fr_ = frame_rect(Sheet(W_, H_))
        return right_min_h <= (fr_[3] - fr_[1])

    req_sheet = sheet_size if sheet_size in SHEETS else "A3"
    if sheet_size not in SHEETS:
        log.warning("Unknown sheet_size %r for %s; defaulting to A3", sheet_size, part.part_number)
    if req_sheet in ("A2", "C"):
        cand_sheets: tuple[str, ...] = (req_sheet,)
    elif req_sheet == "A4":
        cand_sheets = ("A4", "A3", "A2")
    else:
        cand_sheets = ("A3", "A2")

    chosen_sheet = req_sheet
    chosen_scale = 1.0
    banner_reserve = 18.0 if show_status_banner else 12.0
    if has_model:
        wf, hf = views["front"].size
        ht = views["top"].size[1] if "top" in names else 0.0
        wr = views["right"].size[0] if "right" in names else 0.0
        best_cand = None
        for sz_name in cand_sheets:
            if sz_name != req_sheet and not _sheet_fits_right(sz_name) and len(cand_sheets) > 1:
                continue
            if sz_name in ("A4", "A3") and len(cand_sheets) > 1 and not _sheet_fits_right(sz_name):
                continue
            W, H = SHEETS[sz_name]
            fr = frame_rect(Sheet(W, H))
            tb_est = title_rect(Sheet(W, H))
            max_nh = (fr[3] - fr[1]) * 0.46
            _, est_notes_h, _ = _layout_notes_metrics(note_items, fr[0] + 5.0, tb_est[0] - 8.0, max_nh)
            avail_w = (tb_est[0] - fr[0]) - 58.0  # margins + dimension bands
            avail_h = (fr[3] - fr[1]) - est_notes_h - (36.0 + banner_reserve)
            if avail_h < 35.0:
                continue
            vgap = 20.0
            for sc in SCALES:
                box_w = (wf + (wr if "right" in names else 0.0)) * sc + (vgap if "right" in names else 0.0)
                box_h = (hf + (ht if "top" in names else 0.0)) * sc + (vgap if "top" in names else 0.0)
                if box_w > avail_w or box_h > avail_h:
                    continue
                usable = (fr[2] - fr[0]) * (fr[3] - fr[1]) - (fr[2] - tb_est[0]) * (tb_est[3] - fr[1])
                share = (box_w * box_h) / max(usable, 1.0)
                cand = (share < 0.14, sz_name != req_sheet, -share if share < 0.25 else abs(share - 0.35), -sc)
                if best_cand is None or cand < best_cand[0]:
                    best_cand = (cand, sz_name, sc)
                break
        if best_cand is not None:
            _, chosen_sheet, chosen_scale = best_cand
        else:
            chosen_sheet, chosen_scale = cand_sheets[-1], SCALES[-1]
    else:
        chosen_sheet = cand_sheets[-1]
        for sz_name in cand_sheets:
            Ws, Hs = SHEETS[sz_name]
            frs = frame_rect(Sheet(Ws, Hs))
            tbs = title_rect(Sheet(Ws, Hs))
            left_ws = (tbs[0] - 10.0) - (frs[0] + 5.0)
            est_func_hs = (_estimate_spec_table_h(left_ws, func_tbl["rows"]) + 8.0) if func_tbl else 0.0
            _, est_notes_hs, _ = _layout_notes_metrics(note_items, frs[0] + 5.0, tbs[0] - 8.0, (frs[3] - frs[1]) * 0.56)
            min_env_h = 40.0 if func_tbl else 68.0
            left_needs = banner_reserve + min_env_h + est_func_hs + est_notes_hs + 24.0
            if _sheet_fits_right(sz_name) and left_needs <= (frs[3] - frs[1]):
                chosen_sheet = sz_name
                break

    # Source-control title block tolerance wording (no dangling 'GENERAL TOLERANCES SEE NOTE 2')
    tol_note = opts.get("general_tol_note") or getattr(part, "general_tol_note", None)
    if not tol_note:
        if cutlist:
            raw_tol = _coerce_finite_float(cutlist.get("tol_mm"))
            tol_c = raw_tol if (raw_tol is not None and raw_tol >= 0.0) else 1.0
            tol_disp = round(tol_c * u_k, 4 if u_key == "in" else 3)
            tol_note = f"UNLESS NOTED: DIMS IN {u_lbl} (REF); CUT LENGTHS ±{num(tol_disp)} {u_lbl}, SPECS PER NOTE 2"
        elif has_model:
            tol_note = "UNLESS NOTED: DIMENSIONS IN MM (REF); ENVELOPE & INTERFACES PER NOTE 2"
        else:
            tol_note = "UNLESS NOTED: DIMENSIONS IN MM (NTS); SPECS & ACCEPTANCE PER NOTE 2"

    W, H = SHEETS[chosen_sheet]
    sh = Sheet(width=W, height=H, size_name=chosen_sheet)
    token = TITLE_EXTRA.set(extra)
    try:
        draw_border(sh)
        tb = draw_title_block(
            sh,
            part_number=part.part_number,
            revision=part.revision,
            description=title_text,
            material=(part.material or "COMMERCIAL OFF-THE-SHELF (BUY)").upper(),
            finish=(part.finish or "PER SUPPLIER SPEC").upper(),
            scale=_scale_text(chosen_scale) if has_model else "NTS",
            sheet_no="1 OF 1",
            date=date_str,
            size=chosen_sheet,
            drawn_by=drawn_by,
            tolerance_note=tol_note,
            checked_by=checked_by,
            approved_by=approved_by,
        )
    finally:
        TITLE_EXTRA.reset(token)

    fr = frame_rect(sh)
    fx0, fy0, fx1, fy1 = fr

    # Header banner at top-left inside frame
    banner_y = fy1 - 6.5
    sh.add(Text(fx0 + 5.0, banner_y, "SOURCE CONTROL / ENVELOPE DRAWING — NOT FOR MANUFACTURE",
                4.2, layer=TEXT, anchor="start", bold=True, owner="banner", kind="label"))
    if show_status_banner:
        status_y = banner_y - 5.8
        sh.add(Text(fx0 + 5.0, status_y, f"STATUS: {status_label} — PENDING HUMAN CHECKED & APPROVED SIGN-OFF",
                    TEXT_SIZE, layer=TEXT, anchor="start", bold=True, owner="banner", kind="label"))
        content_top_y = status_y - 6.5
    else:
        content_top_y = banner_y - 10.0

    # Right column above title block: optional ASME Y14.35 Revision Block + Source Control Specification Table + Cutlist
    spec_x0 = tb[0]
    spec_w = (tb[2] - tb[0]) - (1.5 if revs else 0.0)
    if revs:
        rev_rect = draw_revision_block(sh, revs, frame=fr, width=(tb[2] - tb[0]), min_font_mm=2.50)
        spec_y_top = rev_rect[1] - 4.0
    else:
        spec_y_top = fy1 - 5.0
    spec_y_bot = _draw_spec_table(sh, spec_x0, spec_y_top, spec_w, "SOURCE CONTROL SPECIFICATION", spec_rows,
                                  owner="spec_table")
    right_col_bot = spec_y_bot
    if cutlist:
        right_col_bot = _draw_cutlist_table(sh, spec_x0, spec_y_bot - 5.0, spec_w, cutlist,
                                            owner="cutlist", units=units)

    # Place isometric view in the open space between the right-column tables and title block (if room)
    iso_drawn = False
    if has_model and "iso" in views and views["iso"].visible:
        iv = views["iso"]
        iw, ih = iv.size
        gap_y = right_col_bot - tb[3]
        if iw > 1e-3 and ih > 1e-3 and gap_y >= 34.0:
            box_w = spec_w - 14.0
            box_h = gap_y - 16.0
            iso_sc = max([sc for sc in SCALES if iw * sc <= box_w and ih * sc <= box_h and sc <= chosen_scale]
                         or [SCALES[-1]])
            iv.scale = iso_sc
            iv.ox = spec_x0 + (spec_w - iw * iso_sc) / 2.0
            iv.oy = tb[3] + 10.0 + (box_h - ih * iso_sc) / 2.0
            _draw_view_geometry(sh, iv)
            sh.add(Text(spec_x0 + spec_w / 2.0, tb[3] + 5.0, f"ISOMETRIC VIEW  SCALE {_scale_text(iso_sc)}",
                        TEXT_SIZE, layer=TEXT, anchor="middle", owner="view:iso", kind="label"))
            iso_drawn = True

    # Bottom-left: NOTES & BALLOONED RECEIVING INSPECTION CHARACTERISTICS (adjacent left-gutter balloons)
    notes_x0 = fx0 + 5.0
    notes_max_x = tb[0] - 8.0
    max_notes_h = (fy1 - fy0) * (0.48 if has_model else 0.54)
    use_2col, req_notes_h, split_idx = _layout_notes_metrics(note_items, notes_x0, notes_max_x, max_notes_h)
    notes_floor_y = fy0 + 5.0
    notes_max_top = max(notes_floor_y, content_top_y - 18.0)
    notes_top_y = max(notes_floor_y, min(content_top_y - 30.0, notes_floor_y + req_notes_h))
    min_top_needed = notes_floor_y + req_notes_h
    if min_top_needed > notes_top_y:
        notes_top_y = min(notes_max_top, min_top_needed)

    notes_min_y, notes_dropped = _draw_notes_block(
        sh, "NOTES & RECEIVING INSPECTION:", note_items, notes_x0, notes_max_x,
        notes_top_y, use_2col, split_idx, y_floor=fy0 + 3.5,
    )

    # Place orthographic views in the upper-left area [fx0+16 .. tb[0]-14] x [notes_top_y+14 .. content_top_y]
    vx0, vy0 = fx0 + 16.0, notes_top_y + 14.0
    vx1, vy1 = tb[0] - 14.0, content_top_y
    record_views: list[str] = []

    if has_model and (vy1 - vy0) > 25.0 and (vx1 - vx0) > 40.0:
        wf, hf = views["front"].size
        ht = views["top"].size[1] if "top" in names else 0.0
        wr = views["right"].size[0] if "right" in names else 0.0
        vgap = 20.0
        dim_l, dim_r, dim_b, dim_t = 28.0, 14.0, 14.0, 14.0
        box_w_avail = max(20.0, (vx1 - vx0) - dim_l - dim_r)
        box_h_avail = max(20.0, (vy1 - vy0) - dim_b - dim_t)
        sc_fit = chosen_scale
        for sc in SCALES:
            if sc > chosen_scale + 1e-9:
                continue
            tw_s = (wf + (wr if "right" in names else 0.0)) * sc + (vgap if "right" in names else 0.0)
            th_s = (hf + (ht if "top" in names else 0.0)) * sc + (vgap if "top" in names else 0.0)
            if tw_s <= box_w_avail and th_s <= box_h_avail:
                sc_fit = sc
                break
        else:
            sc_fit = SCALES[-1]

        if abs(sc_fit - chosen_scale) > 1e-9:
            chosen_scale = sc_fit
            for p in sh.prims:
                if isinstance(p, Text) and p.owner == "title" and re.fullmatch(r"\d+(?:\.\d+)?:\d+(?:\.\d+)?", p.s.strip()):
                    p.s = _scale_text(chosen_scale)

        tw_s = (wf + (wr if "right" in names else 0.0)) * chosen_scale + (vgap if "right" in names else 0.0)
        th_s = (hf + (ht if "top" in names else 0.0)) * chosen_scale + (vgap if "top" in names else 0.0)
        ox_f = vx0 + dim_l + max(0.0, (box_w_avail - tw_s) / 2.0)
        oy_f = vy0 + dim_b + max(0.0, (box_h_avail - th_s) / 2.0)

        vf = views["front"]
        vf.scale, vf.ox, vf.oy = chosen_scale, ox_f, oy_f
        _draw_view_geometry(sh, vf)
        record_views.append("front")
        fr_r = vf.sheet_rect()

        def _ref_fmt(val: float) -> str:
            s = f"{val:.1f}".rstrip("0").rstrip(".")
            return f"({s})"

        dim_w_txt = _ref_fmt(wf)
        dim_h_txt = _ref_fmt(hf)
        _draw_ref_dim_h(sh, fr_r[0], fr_r[2], fr_r[1], fr_r[1] - 9.5, dim_w_txt, "dim:env_w")
        dims.append(DrawingDimension(characteristic_id=None, view="front", text=dim_w_txt, balloon=None))
        _draw_ref_dim_v(sh, fr_r[1], fr_r[3], fr_r[0], fr_r[0] - 10.5, dim_h_txt, "dim:env_h")
        dims.append(DrawingDimension(characteristic_id=None, view="front", text=dim_h_txt, balloon=None))

        if geo is not None and geo.is_rotational:
            cx_f = 0.5 * (fr_r[0] + fr_r[2])
            cy_f = 0.5 * (fr_r[1] + fr_r[3])
            if (fr_r[2] - fr_r[0]) >= (fr_r[3] - fr_r[1]):
                sh.add(Line(fr_r[0] - 3.0, cy_f, fr_r[2] + 3.0, cy_f, layer=CENTER, style="center", owner="view:front"))
            else:
                sh.add(Line(cx_f, fr_r[1] - 3.0, cx_f, fr_r[3] + 3.0, layer=CENTER, style="center", owner="view:front"))

        if "top" in names:
            vt = views["top"]
            vt.scale, vt.ox, vt.oy = chosen_scale, ox_f, fr_r[3] + vgap
            _draw_view_geometry(sh, vt)
            record_views.append("top")
            tr = vt.sheet_rect()
            dim_d_txt = _ref_fmt(ht)
            _draw_ref_dim_v(sh, tr[1], tr[3], tr[0], tr[0] - 10.5, dim_d_txt, "dim:env_d")
            dims.append(DrawingDimension(characteristic_id=None, view="top", text=dim_d_txt, balloon=None))
            if geo is not None and not _is_faceted_geo(geo):
                _draw_top_pattern_dims(sh, vt, tr, vx1, vy1, dims)
            if geo is not None and geo.is_rotational:
                cx_t = 0.5 * (tr[0] + tr[2])
                cy_t = 0.5 * (tr[1] + tr[3])
                if (tr[2] - tr[0]) >= (tr[3] - tr[1]):
                    sh.add(Line(tr[0] - 3.0, cy_t, tr[2] + 3.0, cy_t, layer=CENTER, style="center", owner="view:top"))
                else:
                    sh.add(Line(cx_t, tr[1] - 3.0, cx_t, tr[3] + 3.0, layer=CENTER, style="center", owner="view:top"))

        if "right" in names:
            vr = views["right"]
            vr.scale, vr.ox, vr.oy = chosen_scale, fr_r[2] + vgap, oy_f
            _draw_view_geometry(sh, vr)
            record_views.append("right")
            if geo is not None and geo.is_rotational:
                rr = vr.sheet_rect()
                cx_r = 0.5 * (rr[0] + rr[2])
                cy_r = 0.5 * (rr[1] + rr[3])
                sh.add(Line(rr[0] - 3.0, cy_r, rr[2] + 3.0, cy_r, layer=CENTER, style="center", owner="view:right"))
                sh.add(Line(cx_r, rr[1] - 3.0, cx_r, rr[3] + 3.0, layer=CENTER, style="center", owner="view:right"))

        if iso_drawn:
            record_views.append("iso")
    else:
        # Clean schematic envelope placeholder (+ optional functional summary table for no-CAD items)
        if func_tbl:
            ft_x0 = fx0 + 5.0
            ft_w = (tb[0] - 8.0) - ft_x0
            ft_rows = [(k.upper(), _sanitize_decimals(v.upper())) for k, v in func_tbl["rows"]]
            ft_title = str(func_tbl.get("title") or "FUNCTIONAL & ACCEPTANCE REQUIREMENTS").upper()
            ft_h = _estimate_spec_table_h(ft_w, ft_rows)
            env_zone_bot = min(vy1 - 36.0, vy0 + ft_h + 10.0)
            # Compact schematic envelope box above the functional summary table
            cx = 0.5 * (ft_x0 + ft_x0 + ft_w)
            bh = max(24.0, min(52.0, (vy1 - env_zone_bot) - 12.0))
            bw = min(140.0, ft_w * 0.55)
            y_b = vy1 - 8.0
            y_a = y_b - bh
            x_a, x_b = cx - bw / 2.0, cx + bw / 2.0
            sh.add(Poly([(x_a, y_a), (x_b, y_a), (x_b, y_b), (x_a, y_b)],
                        layer=VISIBLE, style="visible", closed=True, owner="view:envelope"))
            sh.add(Line(x_a, y_a, x_b, y_b, layer=HIDDEN, style="hidden", owner="view:envelope"))
            sh.add(Line(x_a, y_b, x_b, y_a, layer=HIDDEN, style="hidden", owner="view:envelope"))
            sh.add(Text(cx, y_b + 4.5, "VENDOR ENVELOPE (NO 3D CAD MODEL SUPPLIED)",
                        TEXT_SIZE, layer=TEXT, anchor="middle", bold=True, owner="view:envelope", kind="label"))
            _draw_spec_table(sh, ft_x0, y_a - 6.0, ft_w, ft_title, ft_rows, owner="func_table")
        else:
            cx = 0.5 * (vx0 + vx1)
            cy = 0.5 * (vy0 + vy1)
            bw = min(170.0, max(90.0, (vx1 - vx0) * 0.80))
            bh = min(98.0, max(54.0, (vy1 - vy0) * 0.78))
            x_a, y_a, x_b, y_b = cx - bw / 2.0, cy - bh / 2.0, cx + bw / 2.0, cy + bh / 2.0
            sh.add(Poly([(x_a, y_a), (x_b, y_a), (x_b, y_b), (x_a, y_b)],
                        layer=VISIBLE, style="visible", closed=True, owner="view:envelope"))
            sh.add(Line(x_a, y_a, x_b, y_b, layer=HIDDEN, style="hidden", owner="view:envelope"))
            sh.add(Line(x_a, y_b, x_b, y_a, layer=HIDDEN, style="hidden", owner="view:envelope"))
            sh.add(Text(cx, y_b + 5.5, "VENDOR ENVELOPE (NO 3D CAD MODEL SUPPLIED)",
                        TEXT_SIZE, layer=TEXT, anchor="middle", bold=True, owner="view:envelope", kind="label"))
        record_views = ["envelope"]

    waivers, extra_reasons = _collect_layout_waivers(
        sh, part, opts, check_share=True, context_label="source-control envelope layout",
    )
    extra_checks: dict[str, bool] = {}
    if cutlist_skipped > 0:
        extra_reasons.append(f"cutlist skipped {cutlist_skipped} invalid length entry(ies)")
    if notes_dropped > 0 or notes_min_y < fy0 + 2.0:
        extra_checks["fits_sheet"] = False
        extra_reasons.append(f"notes block clipped {notes_dropped} item(s) at frame floor")

    return _write_and_verify(sh, part, plan, dims, record_views, out_dir, chosen_sheet, chosen_scale,
                             opts.get("metadata"), opts.get("watermark"), waivers=waivers, geo=geo,
                             extra_checks=extra_checks, extra_reasons=extra_reasons)


def draft_consumable_drawing(part: PartInput, geo: PartGeometry | None, plan: InspectionPlan,
                             out_dir: str, sheet_size: str = "A3", notes: list[str] | None = None,
                             options: dict | None = None) -> Drawing:
    """Draft a Consumable Specification Sheet (.svg, .pdf, .dxf) for a consumable item."""
    opts = dict(options or {})
    extra = list(opts.get("title_extra") or [])
    if not any(k.upper() == "DOC TYPE" for k, _ in extra):
        extra = (extra[:3] + [("DOC TYPE", "CONSUMABLE SPEC")]) if len(extra) >= 4 else (extra + [("DOC TYPE", "CONSUMABLE SPEC")])

    title_text, overflow_desc = _resolve_short_title(part.description or "", part.part_number, opts)
    date_str = str(opts.get("date") or _dt.date.today().isoformat())
    drawn_by = str(opts.get("drawn_by") or "")
    checked_by = str(opts.get("checked_by") or "")
    approved_by = str(opts.get("approved_by") or "")
    is_est = _is_mass_estimate(part, opts)
    tol_note = (
        opts.get("general_tol_note")
        or getattr(part, "general_tol_note", None)
        or "UNLESS NOTED: DIMENSIONS IN MM (NTS); MATERIAL & LOT SPECS PER NOTE 2"
    )

    mk = _coerce_finite_float(getattr(part, "mass_kg", None))
    mass_suffix = ""
    if mk is not None and mk > 0.0:
        mass_suffix = f" ({mk:.3f} KG EST)" if is_est else f" ({mk:.3f} KG)"

    cure_val = _coerce_finite_float(getattr(part, "cure_min", None))
    cure_str = f"{cure_val:g} MIN CURE PER TDS" if (cure_val is not None and cure_val >= 0.0) else "PER MANUFACTURER TDS"

    raw_storage = getattr(part, "storage_temp", None)
    storage_txt = re.sub(r"\s+", " ", str(raw_storage)).strip().upper() if raw_storage is not None else ""
    base_storage = storage_txt or "DRY, COOL STORAGE PER SDS"

    raw_shelf = getattr(part, "shelf_life_days", None)
    shelf_days: int | None = None
    if raw_shelf is not None and not isinstance(raw_shelf, bool):
        try:
            shelf_days = int(raw_shelf)
        except (TypeError, ValueError):
            log.warning("Invalid shelf_life_days %r on consumable %s", raw_shelf, part.part_number)
    shelf_sfx = f" · SHELF LIFE {shelf_days} DAYS" if (shelf_days is not None and shelf_days >= 0) else ""

    spec_rows = [
        ("ITEM / MATERIAL", (part.material or part.description or part.part_number).upper()),
        ("SUPPLIER", (part.supplier or "APPROVED SUPPLIER PER PO").upper()),
        ("MFR PART NO.", _extract_mpn_fallback(part).upper()),
        ("UNIT / MASS", f"{(part.unit or 'EA').upper()}{mass_suffix}"),
        ("GOVERNING SPEC", (part.spec or "PER MANUFACTURER TDS & SDS").upper()),
        ("CURE / PROCESS", cure_str),
        ("STORAGE / SHELF", base_storage + shelf_sfx),
    ]

    gen_notes = [
        "DIMENSIONS ARE IN MILLIMETERS. CONSUMABLE SPECIFICATION SHEET (NOT TO SCALE).",
        "LOT TRACEABILITY: RECORD BATCH NUMBER AND EXPIRY DATE ON ASSEMBLY TRAVELER.",
        "CIRCLED NUMBERS DENOTE RECEIVING-INSPECTION CHARACTERISTICS PER QUALITY PLAN.",
    ]
    if overflow_desc:
        clean_od = _sanitize_decimals(overflow_desc.upper().rstrip(".")) + "."
        if clean_od not in gen_notes:
            gen_notes.append(clean_od)
    for pn in (notes or []):
        if pn is None:
            continue
        pn_s = re.sub(r"\s+", " ", str(pn)).strip()
        if not pn_s:
            continue
        clean = _sanitize_decimals(pn_s.upper().rstrip(".")) + "."
        if clean not in gen_notes:
            gen_notes.append(clean)

    dims: list[DrawingDimension] = []
    note_items: list[tuple[str, str | None, int | None]] = [(g, None, None) for g in gen_notes]
    for idx, c in enumerate(plan.characteristics, start=1):
        txt = _sanitize_decimals(c.description.upper().rstrip(".")) + _fmt_char_tol(c)
        note_items.append((txt, c.id, idx))
        dims.append(DrawingDimension(characteristic_id=c.id, view=_NOTES_VIEW, text=txt, balloon=idx))

    req_sheet = sheet_size if sheet_size in SHEETS else "A3"
    if req_sheet == "A4":
        req_sheet = "A3"
    chosen_sheet = req_sheet
    if chosen_sheet == "A3":
        W3, H3 = SHEETS["A3"]
        fr3 = frame_rect(Sheet(W3, H3))
        tb3 = title_rect(Sheet(W3, H3))
        spec_h3 = _estimate_spec_table_h((fr3[2] - fr3[0]) - 10.0, spec_rows)
        notes_top3 = min((fr3[3] - 13.0 - spec_h3) - 8.0, fr3[3] - 95.0)
        avail3 = notes_top3 - (fr3[1] + 5.0)
        _, req_nh3, _ = _layout_notes_metrics(note_items, fr3[0] + 5.0, tb3[0] - 8.0, max(20.0, avail3))
        if avail3 < req_nh3:
            chosen_sheet = "A2"

    W, H = SHEETS[chosen_sheet]
    sh = Sheet(width=W, height=H, size_name=chosen_sheet)
    token = TITLE_EXTRA.set(extra)
    try:
        draw_border(sh)
        tb = draw_title_block(
            sh,
            part_number=part.part_number,
            revision=part.revision,
            description=title_text,
            material=(part.material or part.description or "CONSUMABLE MATERIAL").upper(),
            finish="N/A",
            scale="NTS",
            sheet_no="1 OF 1",
            date=date_str,
            size=chosen_sheet,
            drawn_by=drawn_by,
            tolerance_note=tol_note,
            checked_by=checked_by,
            approved_by=approved_by,
        )
    finally:
        TITLE_EXTRA.reset(token)

    fr = frame_rect(sh)
    fx0, fy0, fx1, fy1 = fr

    # Top banner
    banner_y = fy1 - 7.0
    sh.add(Text(fx0 + 5.0, banner_y, "CONSUMABLE SPECIFICATION SHEET — PROCUREMENT & SHOP CONTROL",
                4.2, layer=TEXT, anchor="start", bold=True, owner="banner", kind="label"))

    # Full-width top specification table inside frame
    table_x0 = fx0 + 5.0
    table_w = (fx1 - fx0) - 10.0
    y_after_spec = _draw_spec_table(sh, table_x0, banner_y - 6.0, table_w, "MATERIAL & PROCESS SPECIFICATION",
                                    spec_rows, owner="spec_table")

    # Left-bottom below spec table: General notes + left-gutter adjacent ballooned receiving / lot checks
    notes_x0 = fx0 + 5.0
    notes_max_x = tb[0] - 8.0
    max_notes_top = min(y_after_spec - 8.0, fy1 - 95.0)
    avail_h = max(0.0, max_notes_top - (fy0 + 5.0))
    use_2col, req_notes_h, split_idx = _layout_notes_metrics(note_items, notes_x0, notes_max_x, max(12.0, avail_h))
    notes_top_y = max(fy0 + 5.0, max_notes_top)
    notes_min_y, notes_dropped = _draw_notes_block(
        sh, "NOTES & RECEIVING / LOT CHECKS:", note_items, notes_x0, notes_max_x,
        notes_top_y, use_2col, split_idx, y_floor=fy0 + 4.0,
    )

    waivers, extra_reasons = _collect_layout_waivers(
        sh, part, opts, check_share=False, context_label="consumable specification sheet",
    )
    extra_checks: dict[str, bool] = {}
    if notes_dropped > 0 or notes_min_y < fy0 + 2.0:
        extra_checks["fits_sheet"] = False
        extra_reasons.append(f"consumable notes block clipped {notes_dropped} item(s) at frame floor")

    return _write_and_verify(sh, part, plan, dims, ["spec_sheet"], out_dir, chosen_sheet, 1.0,
                             opts.get("metadata"), opts.get("watermark"), waivers=waivers, geo=geo,
                             extra_checks=extra_checks, extra_reasons=extra_reasons)
