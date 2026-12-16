"""draft_drawing: STEP + geometry + inspection plan -> a ballooned, self-checked sheet."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import math
import os
import re
from collections.abc import Iterable
from fractions import Fraction
from pathlib import Path

import numpy as np

from mfgr.model import FeatureKind
from mfgr.model import Confidence, Drawing, DrawingDimension, InspectionPlan, PartGeometry, PartInput

from .annotate import (HOLE_KINDS, Ann, Builder, Val, _vec, bind, choose_orientation, hole_visible,
                       is_note_characteristic, is_weld, view_for_axis)
from .annotate import P, _onto_overall
from .choose import choose, recommend_sheet_and_scale, sheet_candidates, v2
from mfgr.drawing_lint import lint as lint_file, score as score_findings
from .dimmap import bind_by_measure
from .engineer import engineer_dims
from .weld import weld_symbols
from .export import read_dxf_texts, svg_text, write_dxf, write_pdf, write_svg
from .fmt import general_block_lines, num, tol_suffix
from .layout import BALLOON_R, Layout, no_overlaps as layout_no_overlaps, notes_height
from .overlays import draw_build_orientation_triads, draw_ply_schedule_table, draw_warp_arrow
from .sheet import (BORDER, SYMBOLS, TEXT, Circle, Line, Poly, Rect, Sheet, Text, prim_bbox, rect_inflate,
                    rects_overlap, seg_hits_rect, segments, text_width)
from .titleblock import TITLE_EXTRA, draw_border, draw_revision_block, draw_title_block, frame_rect, title_rect
from .gdt import apply_gdt
from .surface import apply_surface
from .section import apply_section, plan_removed_sections, plan_section
from .views import View, project_view

SHEETS = {"A3": (420.0, 297.0), "A4": (297.0, 210.0), "A2": (594.0, 420.0), "B": (431.8, 279.4),
          "C": (558.8, 431.8)}
ISO_VALID_SHEETS = ("A4", "A3", "A2")
ANSI_VALID_SHEETS = ("B", "C")
SCALES = [10.0, 5.0, 2.0, 1.0, 0.5, 0.2, 0.1, 0.05, 0.02, 0.01]  # ISO 5455 preferred scales
VIEW_GAP = 12.0
log = logging.getLogger(__name__)


def _fmt_tol_val(v: float) -> str:
    """Format a tolerance magnitude cleanly without IEEE float dust or zero collapse."""
    v = abs(float(v))
    if v < 1e-12:
        return "0"
    if v >= 0.01 and abs(round(v, 2) - v) <= 1e-9:
        return f"{v:.2f}"
    for fmt in (".4f", ".6f"):
        s = f"{v:{fmt}}".rstrip("0").rstrip(".")
        if s not in ("", "-0", "0"):
            return s
    return f"{v:.2e}"


def format_note_tolerance(plus: float, minus: float, unit: str = "mm") -> str:
    """Format a note characteristic's tolerance with explicit ± (or +p/-m) and units."""
    p, m = abs(float(plus or 0.0)), abs(float(minus or 0.0))
    if p < 1e-12 and m < 1e-12:
        return ""
    u = (unit or "mm").strip()
    if u == "deg":
        u_str = "°"
    elif u == "ea":
        u_str = ""
    else:
        u_str = f" {u}"
    if abs(p - m) < 1e-9:
        return f" (±{_fmt_tol_val(p)}{u_str})"
    ps = "0" if p < 1e-12 else f"+{_fmt_tol_val(p)}"
    ms = "0" if m < 1e-12 else f"-{_fmt_tol_val(m)}"
    return f" ({ps}/{ms}{u_str})"


def _resolve_drafting(opts: dict | None) -> dict | None:
    """Extract drafting profile settings (units, standard, linear bands, angular_deg) from options."""
    if not opts:
        return None
    raw = opts.get("drafting")
    if raw is None and opts.get("shop") is not None:
        raw = getattr(opts["shop"], "drafting", None)
    units = opts.get("units")
    standard = opts.get("standard")
    linear = None
    angular = None
    if raw is not None:
        if isinstance(raw, dict):
            units = units or raw.get("units")
            standard = standard or raw.get("standard")
            linear = raw.get("linear")
            angular = raw.get("angular_deg", raw.get("angles", raw.get("angular")))
        else:
            units = units or getattr(raw, "units", None)
            standard = standard or getattr(raw, "standard", None)
            linear = getattr(raw, "linear", None)
            angular = getattr(raw, "angular_deg", None) or getattr(raw, "angles", None)
    if units is None and standard is None and linear is None and angular is None:
        return None
    if units is None or not str(units).strip():
        u = "mm"
    else:
        raw_u = str(units).strip().lower()
        if raw_u in ("in", "inch", "inches"):
            u = "in"
        elif raw_u in ("mm", "millimeter", "millimeters", "millimetre", "millimetres"):
            u = "mm"
        else:
            raise ValueError(f"Unsupported drafting units: {units!r}")
    if linear is not None and (isinstance(linear, bool) or not isinstance(linear, (int, float, str, dict, Iterable))):
        raise ValueError(f"Unsupported drafting linear tolerance spec: {linear!r}")
    std = str(standard).strip() if standard else ("ASME Y14.5-2018" if u == "in" else "ISO 2768-m")
    return {"units": u, "standard": std, "linear": linear, "angular_deg": angular}


def _linear_bands_text(linear, unit: str) -> str:
    """Format shop drafting.linear tolerance bands cleanly with explicit ± and units."""
    if isinstance(linear, (int, float)) and not isinstance(linear, bool):
        return f"±{_fmt_tol_val(float(linear))} {unit}"
    if isinstance(linear, str):
        return linear.strip()
    parts: list[str] = []
    lo = 0.0
    if isinstance(linear, dict):
        for k, v in sorted(linear.items(), key=lambda kv: str(kv[0])):
            if isinstance(v, bool):
                log.warning("skipping boolean linear tolerance band %r=%r", k, v)
                continue
            try:
                parts.append(f"{k} ±{_fmt_tol_val(float(v))} {unit}")
            except (TypeError, ValueError):
                log.warning("skipping unparseable linear tolerance band %r=%r", k, v)
        return ", ".join(parts)
    if not isinstance(linear, Iterable):
        return ""
    for item in linear:
        try:
            if isinstance(item, dict):
                up = item.get("up_to_mm", item.get("up_to", item.get("max", item.get("upper"))))
                tol = item.get("plus_minus", item.get("tol", item.get("tolerance", item.get("plus"))))
                if tol is None or isinstance(tol, bool):
                    continue
                tol_f = float(tol)
                if up is None or float(up) == float("inf"):
                    parts.append(f">{num(lo)} ±{_fmt_tol_val(tol_f)} {unit}")
                else:
                    up_f = float(up)
                    parts.append(f"{num(lo)}-{num(up_f)} ±{_fmt_tol_val(tol_f)} {unit}")
                    lo = up_f
            elif hasattr(item, "plus_minus"):
                up = getattr(item, "up_to_mm", None)
                tol_raw = getattr(item, "plus_minus")
                if tol_raw is None or isinstance(tol_raw, bool):
                    continue
                tol_f = float(tol_raw)
                if up is None or float(up) == float("inf"):
                    parts.append(f">{num(lo)} ±{_fmt_tol_val(tol_f)} {unit}")
                else:
                    up_f = float(up)
                    parts.append(f"{num(lo)}-{num(up_f)} ±{_fmt_tol_val(tol_f)} {unit}")
                    lo = up_f
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                if isinstance(item[0], bool) or isinstance(item[1], bool):
                    continue
                up_f, tol_f = float(item[0]), float(item[1])
                if up_f == float("inf"):
                    parts.append(f">{num(lo)} ±{_fmt_tol_val(tol_f)} {unit}")
                else:
                    parts.append(f"{num(lo)}-{num(up_f)} ±{_fmt_tol_val(tol_f)} {unit}")
                    lo = up_f
            else:
                log.warning("skipping unrecognized linear band entry %r", item)
        except (TypeError, ValueError):
            log.warning("skipping invalid linear band entry %r", item)
    return ", ".join(parts)


def _angular_text(angular) -> str:
    """Format angular tolerance from float, stepped list/tuple, or warn on unknown specs."""
    if angular is None:
        return "±0.5°"
    if isinstance(angular, (int, float)) and not isinstance(angular, bool):
        return f"±{_fmt_tol_val(float(angular))}°"
    if isinstance(angular, (list, tuple)) and angular:
        step_parts: list[str] = []
        lo = 0.0
        for item in angular:
            try:
                if isinstance(item, dict):
                    up = item.get("up_to_mm", item.get("up_to", item.get("max", item.get("upper"))))
                    tol = item.get("plus_minus", item.get("tol", item.get("tolerance", item.get("plus"))))
                elif hasattr(item, "plus_minus"):
                    up = getattr(item, "up_to_mm", getattr(item, "up_to", None))
                    tol = getattr(item, "plus_minus")
                elif isinstance(item, (tuple, list)) and len(item) >= 2:
                    up, tol = item[0], item[1]
                else:
                    up, tol = None, None
                if tol is None or isinstance(tol, bool):
                    continue
                tol_f = float(tol)
                if len(angular) == 1 and up is None:
                    return f"±{_fmt_tol_val(tol_f)}°"
                if up is None or float(up) == float("inf"):
                    step_parts.append(f">{num(lo)} ±{_fmt_tol_val(tol_f)}°")
                else:
                    up_f = float(up)
                    step_parts.append(f"{num(lo)}-{num(up_f)} ±{_fmt_tol_val(tol_f)}°")
                    lo = up_f
            except (TypeError, ValueError):
                log.warning("skipping unparseable angular step %r", item)
        if step_parts:
            return ", ".join(step_parts)
    log.warning("unrecognized angular tolerance specification %r; using default ±0.5°", angular)
    return "±0.5°"


def format_drafting_notes(drafting: dict) -> tuple[str, str, str]:
    """Return (note1, note2, titleblock_tol_note) matching shop drafting standard & bands."""
    u = drafting["units"]
    unit_word = "INCHES" if u == "in" else "MILLIMETERS"
    std = drafting["standard"].upper()
    note1 = f"DIMENSIONS ARE IN {unit_word}. INTERPRET PER {std}."
    lin = drafting.get("linear")
    ang = drafting.get("angular_deg")
    lin_txt = _linear_bands_text(lin, u) if lin else ""
    if lin_txt:
        ang_txt = _angular_text(ang)
        if "ISO 2768" in std:
            note2 = (f"UNLESS OTHERWISE SPECIFIED, GENERAL TOLERANCES PER {std}:\n"
                     f"  LINEAR {lin_txt}.\n"
                     f"  ANGLES {ang_txt}.")
        else:
            note2 = (f"UNLESS OTHERWISE SPECIFIED, TOLERANCES:\n"
                     f"  LINEAR {lin_txt}.\n"
                     f"  ANGLES {ang_txt}.")
    else:
        note2 = "\n".join(general_block_lines())
    unit_short = "IN" if u == "in" else "MM"
    tb_tol = (f"UNLESS OTHERWISE SPECIFIED: DIMENSIONS IN {unit_short}, "
              f"GENERAL TOLERANCES {std if 'ISO 2768' in std else 'SEE NOTE 2'}")
    return note1, note2, tb_tol


def sheet_fallback_sizes(sheet_size: str, units: str | None) -> list[str]:
    """Ordered candidate sheet sizes for v1 sizing loop.
    Metric shops (units == 'mm') strictly step along ISO A-series (A4 -> A3 -> A2, never ANSI 'C').
    Imperial shops (units == 'in') strictly step along ANSI series (B -> C).
    When units is None (legacy call with no shop/options), preserves historical A3 -> C fallback."""
    u = (units or "").strip().lower()
    if u in ("mm", "millimeter", "millimeters"):
        start = sheet_size if sheet_size in ISO_VALID_SHEETS else "A3"
        idx = ISO_VALID_SHEETS.index(start)
        return list(ISO_VALID_SHEETS[idx:])
    if u in ("in", "inch", "inches"):
        start = sheet_size if sheet_size in ANSI_VALID_SHEETS else "B"
        idx = ANSI_VALID_SHEETS.index(start)
        return list(ANSI_VALID_SHEETS[idx:])
    return [sheet_size] + (["C"] if sheet_size == "A3" else [])


_COMPOSITE_FAMILIES = frozenset({"routed_panel", "moulded_shell", "cored_control_surface", "wound_tube"})


def _wrap_cell(text: str, max_w: float, fs: float = 3.5) -> list[str]:
    """Word-wrap a ply-schedule cell/footer string so it stays strictly inside ``max_w`` mm."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return []
    if text_width(s, fs) <= max_w:
        return [s]
    lines: list[str] = []
    cur = ""
    for w in s.split(" "):
        cand = f"{cur} {w}".strip()
        if text_width(cand, fs) <= max_w:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [s]


def _ply_schedule_rows(ply_schedule, cure_cycle) -> list[tuple[str, str, str, str]]:
    """Normalize structured composite ply schedule entries into (ply, material, angle, notes) rows.
    String summaries are handled as wrapped drawing notes rather than char-by-char table rows."""
    if not ply_schedule:
        return []
    if isinstance(ply_schedule, str):
        s = ply_schedule.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                import json as _json
                parsed = _json.loads(s)
                if isinstance(parsed, list):
                    ply_schedule = parsed
                else:
                    return []
            except Exception:
                return []
        else:
            return []
    rows: list[tuple[str, str, str, str]] = []
    for i, entry in enumerate(ply_schedule, start=1):
        if isinstance(entry, dict):
            ply = str(entry.get("ply", entry.get("seq", i)))
            mat = str(entry.get("material", entry.get("fabric", ""))).strip()
            ang_val = entry.get("angle_deg", entry.get("angle", entry.get("orientation", "")))
            ang = f"{ang_val}°" if isinstance(ang_val, (int, float)) else str(ang_val).strip()
            extra = []
            if entry.get("thickness_mm") is not None:
                extra.append(f"{num(float(entry['thickness_mm']))} mm")
            if entry.get("gsm") is not None:
                extra.append(f"{entry['gsm']} gsm")
            if entry.get("zone"):
                extra.append(str(entry["zone"]))
            if entry.get("note"):
                extra.append(str(entry["note"]))
            rows.append((ply, mat, ang, ", ".join(extra)))
        else:
            rows.append((str(i), str(entry), "", ""))
    return rows


def _ply_schedule_dims(rows: list[tuple[str, str, str, str]], cure_cycle: str | None) -> tuple[float, float]:
    """(width, height) in mm of the structured composite ply schedule table (3.5 mm LAY-01 compliant font)."""
    cols = (16.0, 62.0, 22.0, 44.0)
    w = sum(cols)
    hdr_h = 7.2
    row_h = 6.8
    cure_lines = _wrap_cell(f"CURE: {cure_cycle}", w - 4.0, 3.5) if cure_cycle else []
    cure_h = (len(cure_lines) * 4.8 + 2.8) if cure_lines else 0.0
    h = 7.5 + hdr_h + len(rows) * row_h + cure_h
    return w, h


def _draw_ply_schedule(sheet: Sheet, x0: float, y0: float, rows: list[tuple[str, str, str, str]],
                       cure_cycle: str | None) -> tuple[float, float, float, float]:
    """Draw a structured COMPOSITE PLY SCHEDULE table at lower-left (x0, y0) with 3.5 mm LAY-01 font."""
    cols = (16.0, 62.0, 22.0, 44.0)
    fs = 3.5
    w, h = _ply_schedule_dims(rows, cure_cycle)
    x1, y1 = x0 + w, y0 + h
    own = "ply_schedule"
    cure_lines = _wrap_cell(f"CURE: {cure_cycle}", w - 4.0, fs) if cure_cycle else []
    cure_h = (len(cure_lines) * 4.8 + 2.8) if cure_lines else 0.0
    sheet.add(Poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer=BORDER, style="medium", closed=True, owner=own))
    # Title banner
    y_title = y1 - 7.5
    sheet.add(Line(x0, y_title, x1, y_title, layer=BORDER, style="medium", owner=own))
    sheet.add(Text(x0 + 2.0, (y_title + y1) / 2.0, "COMPOSITE PLY SCHEDULE", fs, layer=TEXT, anchor="start",
                   bold=True, owner=own, kind="note"))
    # Column headers
    y_hdr = y_title - 7.2
    sheet.add(Line(x0, y_hdr, x1, y_hdr, layer=BORDER, style="medium", owner=own))
    cx = x0
    for hdr, cw in zip(("PLY", "MATERIAL", "ANGLE", "THK / NOTES"), cols):
        sheet.add(Text(cx + 1.8, (y_hdr + y_title) / 2.0, hdr, fs, layer=TEXT, anchor="start", bold=True,
                       owner=own, kind="note"))
        cx += cw
        if cx < x1 - 0.1:
            sheet.add(Line(cx, y0 + cure_h, cx, y_title, layer=BORDER, style="thin", owner=own))
    # Data rows
    row_h = 6.8
    yc_top = y_hdr
    for r in rows:
        yc_bot = yc_top - row_h
        sheet.add(Line(x0, yc_bot, x1, yc_bot, layer=BORDER, style="thin", owner=own))
        cx = x0
        for val, cw in zip(r, cols):
            if val:
                sheet.add(Text(cx + 1.8, (yc_bot + yc_top) / 2.0, val, fs, layer=TEXT, anchor="start",
                               owner=own, kind="note"))
            cx += cw
        yc_top = yc_bot
    if cure_lines:
        top_cy = y0 + cure_h - 3.4
        for li, ln in enumerate(cure_lines):
            sheet.add(Text(x0 + 2.0, top_cy - li * 4.8, ln, fs, layer=TEXT, anchor="start",
                           owner=own, kind="note"))
    return (x0, y0, x1, y1)


def scale_text(s: float) -> str:
    f = Fraction(s).limit_denominator(1000)
    if f >= 1:
        return f"{f.numerator}:{f.denominator}" if f.denominator != 1 else f"{f.numerator}:1"
    return f"1:{num_(1 / s)}"


def num_(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _load_shape(step_path: str):
    from build123d import import_step

    shp = import_step(step_path)
    return shp.wrapped if hasattr(shp, "wrapped") else shp


def _views(shape, orient) -> dict[str, View]:
    views = {name: project_view(shape, name, orient.A, orient.V) for name in ("front", "top", "right")}
    views["iso"] = project_view(shape, "iso", orient.A, orient.V, hidden=False)
    return views


def _extra_views(shape, geo: PartGeometry, views: dict[str, View], orient, names: list[str],
                 project_fn=None) -> list[str]:
    """A bottom or left view when holes only show from that side (hidden in the
    top or right view). Adds the projected views to `views`; returns their names."""
    main = {n: views[n] for n in names}
    want: dict[str, list] = {}
    for ft in geo.features:
        if ft.kind not in HOLE_KINDS or ft.axis is None or ft.location is None:
            continue
        v = view_for_axis(main, _vec(ft.axis), ft)
        if v is None or hole_visible(v, ft):
            continue
        opp = {"top": "bottom", "right": "left", "front": "rear"}.get(v.name)
        if opp:
            want.setdefault(opp, []).append(ft)
    out = []
    for name in ("bottom", "left", "rear"):
        if name not in want:
            continue
        if project_fn is not None:
            v = project_fn(name)
        elif shape is not None:
            v = project_view(shape, name, orient.A, orient.V)
        else:
            continue
        if any(hole_visible(v, ft) for ft in want[name]):
            views[name] = v
            out.append(name)
    return out


def _project_source_views(part: PartInput, step_path: str, geo: PartGeometry, out_dir: str,
                          orient=None) -> tuple[object | None, dict[str, View], str, object | None, object]:
    """Project views from whichever source geometry backs this part:
    - 2D profile (.dxf / .svg or cached profile_2d.json) -> exact 2D plan + edge + iso views;
    - triangle mesh (.stl/.obj/.glb/.3mf) or faceted/tessellated STEP -> crease/silhouette HLR views;
    - native B-rep STEP -> exact OCCT HLR views (with automatic mesh fallback if HLR fails).

    Returns ``(shape_or_None, views, source_kind, extra_projector_or_None, orient)``.
    """
    import json
    from pathlib import Path

    from mfgr.geometry._sources import (MESH_SUFFIXES, PROFILE_JSON_NAME, PROFILE_SUFFIXES, Profile2D,
                                        mesh_from_geo, parse_dxf_profile, parse_svg_profile)
    from .meshviews import project_mesh_view, project_mesh_views, project_profile_views

    ext = Path(step_path or "").suffix.lower()
    has_live_file = bool(step_path and os.path.isfile(step_path))
    is_profile_src = ext in PROFILE_SUFFIXES if has_live_file else (
        ext in PROFILE_SUFFIXES
        or Path(getattr(geo, "source_file", "") or "").suffix.lower() in PROFILE_SUFFIXES
    )
    cand_profs = [Path(out_dir) / PROFILE_JSON_NAME] if out_dir else []
    if geo.glb_path:
        cand_profs.append(Path(geo.glb_path).parent / PROFILE_JSON_NAME)
    prof_path = next((p for p in cand_profs if p.is_file()), None)

    if is_profile_src and has_live_file:
        src_sha = hashlib.sha256(Path(step_path).read_bytes()).hexdigest()
        src_mtime = os.path.getmtime(step_path)
        if prof_path is not None:
            try:
                raw_prof = json.loads(prof_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                log.warning("ignoring unreadable cached %s: %s", prof_path, exc)
                raw_prof = None
            if (isinstance(raw_prof, dict) and raw_prof.get("source_sha256") == src_sha
                    and prof_path.stat().st_mtime >= src_mtime - 1e-6
                    and (not part.shell_thickness_mm
                         or abs(float(raw_prof.get("thickness_mm", -1.0)) - float(part.shell_thickness_mm)) < 1e-6)):
                orient = orient or choose_orientation(geo)
                prof = Profile2D.from_dict(raw_prof)
                return None, project_profile_views(prof, orient), "profile", None, orient
        orient = orient or choose_orientation(geo)
        prof = (parse_dxf_profile(step_path, part.shell_thickness_mm) if ext == ".dxf"
                else parse_svg_profile(step_path, part.shell_thickness_mm))
        if out_dir and os.path.isdir(out_dir):
            prof_doc = prof.to_dict()
            prof_doc["source_sha256"] = src_sha
            Path(out_dir, PROFILE_JSON_NAME).write_text(json.dumps(prof_doc, indent=2), encoding="utf-8")
        return None, project_profile_views(prof, orient), "profile", None, orient
    if is_profile_src and prof_path is not None:
        orient = orient or choose_orientation(geo)
        prof = Profile2D.from_dict(json.loads(prof_path.read_text(encoding="utf-8")))
        return None, project_profile_views(prof, orient), "profile", None, orient

    is_mesh_like = (
        ext in MESH_SUFFIXES
        or any(w.startswith(("faceted model", "the model is tessellated", "mesh model")) for w in geo.warnings)
    )
    if is_mesh_like:
        orient = orient or choose_orientation(geo)
        mesh = mesh_from_geo(step_path, geo)
        views = project_mesh_views(mesh, orient)
        return None, views, "mesh", (lambda n, m=mesh, o=orient: project_mesh_view(m, n, o.A, o.V)), orient

    hlr_err: str | None = None
    try:
        shape = _load_shape(step_path)
        orient = orient or choose_orientation(geo, shape=shape)
        views = _views(shape, orient)
        if all(views[n].visible for n in ("front", "top", "right")):
            return shape, views, "brep", None, orient
        hlr_err = "HLR projection produced empty principal view(s)"
        log.warning("B-rep HLR projection incomplete for %s; falling back to mesh views", step_path)
    except Exception as exc:
        hlr_err = f"{type(exc).__name__}: {exc}"
        log.warning("B-rep HLR projection failed for %s (%s); falling back to mesh views", step_path, hlr_err)
        shape = None
    # Automatic mesh fallback when a STEP file cannot be exact-HLR projected
    if hlr_err:
        warn = f"HLR_FAILED_MESH_FALLBACK: {hlr_err}"
        if warn not in geo.warnings:
            geo.warnings.append(warn)
    orient = orient or choose_orientation(geo)
    mesh = mesh_from_geo(step_path, geo)
    views = project_mesh_views(mesh, orient)
    return None, views, "mesh", (lambda n, m=mesh, o=orient: project_mesh_view(m, n, o.A, o.V)), orient


def _hide_back_blind(views: dict[str, View], geo: PartGeometry) -> None:
    """A blind hole seen from behind its bottom is under material: its edges are left
    out of that view whatever the HLR made of them (it can leave arcs of a tapped hole
    under a slot floor visible). The hole enters at its location, on the face it is
    drilled from; a view looking at the far side of the part sees its bottom only."""
    bb = geo.bbox
    corners = np.array([[x, y, z] for x in (bb.min.x, bb.max.x) for y in (bb.min.y, bb.max.y)
                        for z in (bb.min.z, bb.max.z)])
    for ft in geo.features:
        if ft.kind not in HOLE_KINDS or ft.axis is None or ft.location is None:
            continue
        if ft.kind == FeatureKind.through_hole or P(ft.params, "through"):
            continue
        ax = _vec(ft.axis)
        n = float(np.linalg.norm(ax))
        if n < 1e-9:
            continue
        ax = ax / n
        loc = _vec(ft.location)
        radii = [r / 2 for r in (P(ft.params, "diameter"), P(ft.params, "cbore_diameter"),
                                 P(ft.params, "thread_diameter"), P(ft.params, "tap_drill_for_M")) if r]
        for v in views.values():
            z = np.asarray(v.zdir, dtype=float)
            if abs(abs(float(ax @ z)) - 1.0) > 1e-3:
                continue
            lo, hi = float((corners @ z).min()), float((corners @ z).max())
            at = float(loc @ z)
            if not (at - lo < 0.25 * (hi - lo)):
                continue  # entered from the side facing this view (or from inside)
            cx, cy = v.project(loc)

            def on_hole(pl, cx=cx, cy=cy):
                ds = [math.hypot(p[0] - cx, p[1] - cy) for p in pl]
                return any(all(abs(d - r) < 0.05 for d in ds) for r in radii)

            # omitted, not dashed: a small hidden circle prints as a row of "C" marks, and
            # the view that faces the opening shows the hole
            v.visible = [pl for pl in v.visible if not on_hole(pl)]
            v.hidden = [pl for pl in v.hidden if not on_hole(pl)]
            for c in v.circles:
                if c.visible and math.hypot(c.cx - cx, c.cy - cy) < 0.05 and any(abs(c.r - r) < 0.05 for r in radii):
                    c.visible = False


class Attempt:
    def __init__(self, scale: float):
        self.scale = scale
        self.sheet: Sheet | None = None
        self.layout: Layout | None = None
        self.problems: list[str] = []
        self.iso_scale = scale


def _add_detail(views, names, b, part_notes, sp) -> None:
    """DETAIL x of the face groove: the sectioned front view inside a circle, enlarged."""
    import copy

    fx, fl, yi, yo = b.groove_geom
    f = views["front"]
    d = copy.copy(f)
    d.name = "detail"
    cx, cy = (fx + fl) / 2, (yi + yo) / 2
    R = max(abs(fl - fx), yo - yi) / 2 + 1.8
    d.clip = (cx, cy, R)
    d.bbox = (cx - R, cy - R, cx + R, cy + R)
    d.visible, d.hatch, d.lines_v, d.circles = list(f.visible), list(f.hatch), list(f.lines_v), []
    d.hidden, d.cut_plane, d.section = [], None, None
    d.extra_cuts = []
    taken = set("IOQ")
    if sp is not None:
        taken.add("A")
    for n in part_notes:
        m = re.match(r"^\s*datums?\s+([A-Z](?:\s*(?:,|and)\s*[A-Z])*)\s*=", n, re.I)
        if m:
            taken |= set(re.findall(r"[A-Z]", m.group(1)))
    taken |= {views[n].section for n in names if views[n].section}
    letter = next((ch for ch in "ABCDEFGHJKLMNPRSTUVWXYZ" if ch not in taken), None)
    if letter is None:
        log.warning("detail view skipped: all datum/detail letters exhausted")
        b.reasons.append("detail view omitted: all datum/detail letters exhausted")
        return
    d.letter = letter
    d.parent = "front"
    d.own_scale_for = lambda s: max([c for c in SCALES if c * 2 * R <= 80.0 and c >= 2 * s] or [2 * s])
    views["detail"] = d
    names.append("detail")
    for a in b.anns:  # the callout names its detail
        a.lines = [[f"SEE DETAIL {d.letter}" if p == "SEE DETAIL" else p for p in ln] for ln in a.lines]


FILL_DETAIL_MIN_FEATURES = 3  # fewer closed features inside the circle is not worth a detail


def _closed_loops(polylines, tol: float = 1e-3) -> list[list[tuple[float, float]]]:
    """The points of each closed chain of polylines (edges joined end to end); open chains
    are dropped."""
    n = len(polylines)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    ends: dict[tuple[int, int], list[int]] = {}
    deg: dict[tuple[int, int], int] = {}
    for i, pl in enumerate(polylines):
        if len(pl) < 2:
            continue
        for p in (pl[0], pl[-1]):
            k = (round(p[0] / tol), round(p[1] / tol))
            deg[k] = deg.get(k, 0) + 1
            for j in ends.get(k, []):
                parent[find(i)] = find(j)
            ends.setdefault(k, []).append(i)
    groups: dict[int, list[int]] = {}
    for i, pl in enumerate(polylines):
        if len(pl) >= 2:
            groups.setdefault(find(i), []).append(i)
    out = []
    for idx in groups.values():
        keys = [(round(p[0] / tol), round(p[1] / tol)) for i in idx for p in (polylines[i][0], polylines[i][-1])]
        if all(deg[k] % 2 == 0 for k in keys):  # every end meets another: a closed chain
            out.append([p for i in idx for p in polylines[i]])
    return out


def _densest_spot(views: dict[str, View], names: list[str], s: float):
    """(parent, cx, cy, R) of the densest group of small closed features (holes, slots,
    cut-outs) on the principal view with the most of them, sized so the detail at twice the
    sheet scale stays within 80 mm across; None for a plain part (a flat plate with no group
    worth enlarging)."""
    best = None
    for n in names:
        v = views.get(n)
        if v is None or getattr(v, "clip", None) is not None or n not in ("front", "top", "right"):
            continue
        W, H = v.size
        if W <= 0 or H <= 0:
            continue
        feats = []
        for pl in _closed_loops(v.visible):  # a hole, a slot, a cut-out (often drawn as several arcs)
            xs, ys = [p[0] for p in pl], [p[1] for p in pl]
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            if max(w, h) > 0.35 * max(W, H) or max(w, h) < 0.5:
                continue  # the outline itself, or a speck
            feats.append(((max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2, max(w, h) / 2))
        # a group of loops at one spot (a counterbore drawn twice) is one feature
        uniq = []
        for f in feats:
            if not any(math.hypot(f[0] - u[0], f[1] - u[1]) < 0.5 for u in uniq):
                uniq.append(f)
        Rmax = min(40.0 / (2 * s), 0.3 * max(W, H))
        for cx, cy, _ in uniq:
            inside = [u for u in uniq if math.hypot(u[0] - cx, u[1] - cy) + u[2] <= Rmax]
            if len(inside) < FILL_DETAIL_MIN_FEATURES:
                continue
            mx = sum(u[0] for u in inside) / len(inside)
            my = sum(u[1] for u in inside) / len(inside)
            R = max(math.hypot(u[0] - mx, u[1] - my) + u[2] for u in inside) + 2.0
            if R > Rmax * 1.15:
                continue
            key = (len(inside), -R)
            if best is None or key > best[0]:
                best = (key, (n, mx, my, R))
    return best[1] if best else None


def _add_fill_detail(views, names, part_notes, sp, spot, s: float) -> str:
    """DETAIL x: an enlarged view of the densest feature group (the draughtsman's way to
    fill a sheet that the 1-2-5 scales leave under-used). Returns the view's name."""
    import copy

    parent, cx, cy, R = spot
    f = views[parent]
    d = copy.copy(f)
    d.name = "detail_fill"
    d.clip = (cx, cy, R)
    d.bbox = (cx - R, cy - R, cx + R, cy + R)
    # the holes inside the circle keep their circles, so they get centre marks at the detail scale
    inside = [k for k in f.circles if k.visible and math.hypot(k.cx - cx, k.cy - cy) + k.r <= R]
    d.visible, d.hatch, d.lines_v, d.circles = list(f.visible), [], list(f.lines_v), inside
    d.hidden, d.cut_plane, d.section, d.members = [], None, None, None
    d.extra_cuts = []
    taken = set("IOQ") | ({"A"} if sp is not None else set())
    for n in part_notes:
        m = re.match(r"^\s*datums?\s+([A-Z](?:\s*(?:,|and)\s*[A-Z])*)\s*=", n, re.I)
        if m:
            taken |= set(re.findall(r"[A-Z]", m.group(1)))
    taken |= {views[n].section for n in names if getattr(views[n], "section", None)}
    taken |= {getattr(views[n], "letter", None) for n in names if getattr(views[n], "letter", None)}
    letter = next((ch for ch in "ABCDEFGHJKLMNPRSTUVWXYZ" if ch not in taken), None)
    if letter is None:
        log.warning("fill detail skipped: all datum/detail letters exhausted")
        return None
    d.letter = letter
    d.parent = parent
    d.own_scale_for = lambda sc: max([c for c in SCALES if c * 2 * R <= 80.0 and c >= 2 * sc] or [2 * sc])
    views[d.name] = d
    names.append(d.name)
    return d.name


FILL_DETAIL_FROM = 0.25  # under this the sheet is the wrong size, not one view short


def _fill_with_detail(part, best, sheet_size, views, b, notes, balloon_no, names, lint, part_notes, plan, sp,
                      est: dict, waivers: list[str], sheet_opts: dict | None = None):
    """A sheet still under the LAY-07 floor at the largest standard scale that fits (the
    1-2-5 series has nothing between 1:1 and 1:2) gets what a draughtsman would add: an
    enlarged detail of its densest feature group. Kept only when it lifts the sheet over the
    floor, scores better and brings no new major finding (LAY-12, clutter); a part with no
    such group gets a LAY-07 waiver on its drawing record instead."""
    from mfgr.drawing_lint import read_svg
    from mfgr.drawing_lint.rules import sheet_fill
    from .choose import FILL_FLOOR

    W, H = SHEETS[sheet_size]
    fr, tbr = frame_rect(Sheet(W, H)), title_rect(Sheet(W, H))
    fill = sheet_fill(read_svg(svg_text(best.sheet)))
    if fill is None or not FILL_DETAIL_FROM <= fill < FILL_FLOOR or any(getattr(views[n], "clip", None) is not None for n in names):
        return best, sheet_size, fr, tbr
    found0 = lint(best, sheet_size)
    s0 = score_findings(found0)
    major0 = {v.rule for v in found0 if v.severity.value in ("critical", "major")}
    spot = _densest_spot(views, names, best.scale)
    if spot is None:
        waivers.append(f"LAY-07: sheet use {100 * fill:.0f}% at the largest standard scale that fits; "
                       "no feature group worth an enlarged detail (plain part)")
        est["fill_detail"] = -1.0
        return best, sheet_size, fr, tbr
    dn = _add_fill_detail(views, names, list(part_notes or []) + [f"Datum {d.letter} =" for d in plan.datums if getattr(d, "letter", None)], sp, spot, best.scale)
    if dn is None:
        waivers.append("LAY-07: detail letter exhausted")
        return best, sheet_size, fr, tbr
    keep = None
    parent, cx, cy, R = spot
    room = max(80.0, 0.6 * (fr[3] - fr[1]))  # the detail's diameter on the sheet
    dscales = sorted(c for c in SCALES if c >= 2 * best.scale - 1e-9 and c * 2 * R <= room)[:2] or [2 * best.scale]
    # the smallest enlargement first; then the same enlargement taking in more of the part
    # round the group (its edges, the nearest features), up to the room on the sheet
    tries = [(ds, R * k) for ds in dscales for k in (1.0, 1.5, 2.0, 2.5) if ds * 2 * R * k <= room][:6]
    fail_notes: list[str] = []
    for ds, Rk in tries:
        d = views[dn]
        d.own_scale_for = lambda _s, ds=ds: ds
        d.clip, d.bbox = (cx, cy, Rk), (cx - Rk, cy - Rk, cx + Rk, cy + Rk)
        d.circles = [k for k in views[parent].circles if k.visible and math.hypot(k.cx - cx, k.cy - cy) + k.r <= Rk]
        key = f"fill_detail:{ds:g}:R{Rk:.0f}"
        try:
            at = _render(part, sheet_size, views, b, notes, balloon_no, best.scale, names, render_opts=sheet_opts)
        except (ValueError, KeyError, TypeError, RuntimeError, ArithmeticError, LookupError, OSError) as exc:
            log.warning("fill_detail %s failed: %r", key, exc)
            est[key] = -4.0
            fail_notes.append(f"{key}: {exc!r}")
            continue
        at.overlaps, at.fits = _check_overlaps(at.sheet, fr, tbr), _check_fits(at.sheet, fr)
        # as in the chooser: not fitting is hard; overlaps are the checker's to judge (LAY-03)
        if at.fits or any("fit" in p or "no room" in p for p in at.problems):
            est[key] = -1.0  # it did not fit
            continue
        f2 = sheet_fill(read_svg(svg_text(at.sheet)))
        found = lint(at, sheet_size)
        sc = score_findings(found)
        new_major = {v.rule for v in found if v.severity.value in ("critical", "major")} - major0
        # the record shows each try: its sheet use, or -2 a new major finding, -3 no better
        est[key] = -2.0 if new_major else -3.0 if sc >= s0 else round(f2 or 0.0, 3)
        if f2 is not None and f2 >= FILL_FLOOR and sc < s0 and not new_major:
            keep = (at, sc, f2)
            break
    if keep is None:
        names.remove(dn)
        del views[dn]
        msg = (f"LAY-07: sheet use {100 * fill:.0f}% at the largest standard scale that fits; "
               "an enlarged detail did not lift it without new findings")
        if fail_notes:
            msg += f" (detail errors: {'; '.join(fail_notes)})"
        waivers.append(msg)
        est["fill_detail"] = 0.0
        return best, sheet_size, fr, tbr
    est["fill_detail"] = round(keep[2], 3)
    if "choose:score" in est:
        est["choose:score"] = float(keep[1])
    return keep[0], sheet_size, fr, tbr


def _place_removed(views, secs: list[str], env: dict, frame, tb, s: float, at) -> None:
    """Removed sections in a row under the principal views (room for a dimension above
    each and the label below), else beside the end view."""
    if not secs:
        return
    if "front" not in env or "right" not in env:
        raise KeyError("env must contain 'front' and 'right' view envelopes")
    def hits(r):
        return rects_overlap(r, rect_inflate(tb, 3.0)) or r[0] < frame[0] + 4 or r[1] < frame[1] + 4 \
            or r[2] > frame[2] - 4 or r[3] > frame[3] - 4 or any(rects_overlap(r, e) for e in env.values())
    gap = 45.0
    for n in secs:
        f = getattr(views[n], "own_scale_for", None)
        views[n].own_scale = f(s) if f else s
        if f:
            views[n].label = f"DETAIL {views[n].letter}  SCALE {scale_text(views[n].own_scale)}"
    tops = min(e[1] for e in env.values()) - VIEW_GAP - 14.0
    x = env["front"][0] + 20.0
    rows = [(x, tops, "below")]
    hmax = max(views[n].size[1] * views[n].own_scale for n in secs)
    # beside the end view (when present): low first (above the title block), leaving the top to the pictorial
    rx0, _, rx1, _ = env["right"]
    if rx1 - rx0 > 0.0:
        rows.append((rx1 + VIEW_GAP + 20.0, tb[3] + 8.0 + hmax + 14.0, "beside-low"))
        rows.append((rx1 + VIEW_GAP + 20.0, env["front"][3] - 14.0, "beside"))
    for x, top, _ in rows:
        ok, xs = True, []
        for n in secs:
            w, h = views[n].size
            sc = views[n].own_scale
            r = (x - 6, top - h * sc - 14, x + w * sc + 6, top + 14)
            if hits(r):
                ok = False
                break
            xs.append((n, x, top - h * sc))
            x += w * sc + gap
        if ok:
            for n, ox, oy in xs:
                views[n].scale, views[n].ox, views[n].oy = views[n].own_scale, ox, oy
            return
    at.problems.append("no room for the removed sections")
    x = frame[0] + 10
    for n in secs:
        views[n].scale, views[n].ox, views[n].oy = views[n].own_scale, x, frame[1] + 20
        x += views[n].size[0] * views[n].own_scale + gap


def _group(anns: list[Ann], view: str, kind: str, side: str | None = None) -> list[Ann]:
    return [a for a in anns if a.view == view and a.kind == kind and (side is None or a.side == side)]


def _render(part: PartInput, sheet_size: str, views: dict[str, View], b: Builder, notes: list[tuple[str, Ann | None]],
            balloon_no: dict[str, int], scale: float, names: list[str], iso_max: float = 0.5,
            iso_top: bool = False, render_opts: dict | None = None) -> Attempt:
    W, H = SHEETS[sheet_size]
    # a section whose cut hatches nothing at this scale (a thin plate cut through its
    # thickness) is drawn as the plain view it is: no lining, no SECTION label, no plane
    hidden_sections = _drop_illegible_sections(views, names, scale)
    try:
        return _render_at(part, sheet_size, views, b, notes, balloon_no, scale, names, iso_max, iso_top,
                          render_opts=render_opts)
    finally:
        _restore_sections(views, hidden_sections)


def _drop_illegible_sections(views: dict[str, View], names: list[str], scale: float) -> list:
    from .section import section_legible

    kept = []
    for n in names:
        v = views.get(n)
        if v is None or not getattr(v, "section", None) or not v.hatch or getattr(v, "members", None):
            continue
        if section_legible(v, scale):
            continue
        letter = v.section
        cuts = [(m, views[m].cut_plane) for m in names if m in views and views[m].cut_plane
                and views[m].cut_plane[2] == letter]
        kept.append((v, v.hatch, v.section, cuts))
        v.hatch, v.section = [], None
        for m, _cp in cuts:
            views[m].cut_plane = None
    return kept


def _restore_sections(views: dict[str, View], kept: list) -> None:
    for v, hatch, section, cuts in kept:
        v.hatch, v.section = hatch, section
        for m, cp in cuts:
            views[m].cut_plane = cp


def panel_edge_view_redundant(views: dict[str, View], names: list[str], geo: PartGeometry, family: str | None) -> bool:
    """A routed panel's end view is a strip the panel's width long and its thickness high:
    the front view already shows the thickness edge-on (with the thickness dimension), and
    beside the front view the strip pushes the sheet down a scale (a 1 m rib lands at 1:5,
    too small to read)."""
    if family != "routed_panel" or "right" not in names or "front" not in names:
        return False
    t = min(geo.bbox.size)
    (wf, hf), (wr, hr) = views["front"].size, views["right"].size
    return min(wr, hr) <= 1.05 * t + 0.05 and min(wf, hf) <= 1.05 * t + 0.05


def _render_at(part: PartInput, sheet_size: str, views: dict[str, View], b: Builder, notes: list[tuple[str, Ann | None]],
               balloon_no: dict[str, int], scale: float, names: list[str], iso_max: float = 0.5,
               iso_top: bool = False, render_opts: dict | None = None) -> Attempt:
    ropts = render_opts or {}
    W, H = SHEETS[sheet_size]
    at = Attempt(scale)
    frame = frame_rect(Sheet(W, H))
    tb = title_rect(Sheet(W, H))
    has_top = "top" in names
    s = scale

    # pass 1: measure annotation bands of each principal view at this scale
    def bands_for(vname: str) -> dict[str, float]:
        v = views[vname]
        v.scale, v.ox, v.oy = scale, 0.0, 0.0
        scratch = Layout(Sheet(W, H), (-1e6, -1e6, 1e6, 1e6), [], balloon_no)
        out = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
        for side in out:
            ords = _group(b.anns, vname, "ordinate", side)
            lin = _group(b.anns, vname, "linear", side)
            e = scratch.ordinate_side(v, side, ords, lin) if ords else 0.0
            e2 = scratch.linear_side(v, side, lin, start=(e + 6.0) if e else 10.0) if lin else 0.0
            out[side] = max(e, e2) + (2.0 if max(e, e2) else 0.0)
        return out

    zero = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
    has_bottom, has_left, has_rear = "bottom" in names, "left" in names, "rear" in names
    has_right = "right" in names
    bf = bands_for("front")
    br = bands_for("right") if has_right else zero
    bt = bands_for("top") if has_top else zero
    bb = bands_for("bottom") if has_bottom else zero
    bl = bands_for("left") if has_left else zero
    bq = bands_for("rear") if has_rear else zero
    f, r, iso = views["front"], views["right"], views["iso"]
    t = views["top"]
    wf, hf = f.size
    ht = t.size[1] if has_top else 0.0
    wr = r.size[0] if has_right else 0.0
    hb = views["bottom"].size[1] if has_bottom else 0.0
    wl = views["left"].size[0] if has_left else 0.0

    def place(x0, y0, lift_y=None):
        """Third-angle arrangement with the group's lower-left envelope corner at (x0, y0).
        lift_y: the end view (a labelled section) stands at this height instead of level
        with the front view, its column clear of the title block."""
        xl = x0 + bl["left"]
        yb = y0 + bb["bottom"]
        xf = x0 + max(bf["left"], bt["left"], bb["left"])
        if has_left:
            xf = max(xf, xl + wl * s + bl["right"] + bf["left"] + VIEW_GAP)
        yf = y0 + max(bf["bottom"], br["bottom"], bl["bottom"])
        if has_bottom:
            yf = max(yf, yb + hb * s + bb["top"] + bf["bottom"] + VIEW_GAP)
        # no end view: its column is an empty line at the front view's right edge
        xr = xf + wf * s + bf["right"] + (br["left"] + VIEW_GAP if has_right else 0.0)
        yt = yf + hf * s + bf["top"] + bt["bottom"] + VIEW_GAP
        xq = xr + wr * s + br["right"] + bq["left"] + VIEW_GAP
        yr = yf if lift_y is None else max(yf, lift_y)
        pos = {"front": (xf, yf), "right": (xr, yr), "top": (xf, yt), "bottom": (xf, yb), "left": (xl, yf),
               "rear": (xq, yf)}
        env = {
            "front": (xf - bf["left"], yf - bf["bottom"], xf + wf * s + bf["right"], yf + hf * s + bf["top"]),
            "right": ((xr - br["left"], yr - br["bottom"], xr + wr * s + br["right"], yr + hf * s + br["top"])
                      if has_right else (xr, yf, xr, yf)),
        }
        if has_top:
            env["top"] = (xf - bt["left"], yt - bt["bottom"], xf + wf * s + bt["right"], yt + ht * s + bt["top"])
        if has_bottom:
            env["bottom"] = (xf - bb["left"], yb - bb["bottom"], xf + wf * s + bb["right"], yb + hb * s + bb["top"])
        if has_rear:
            env["rear"] = (xq - bq["left"], yf - bq["bottom"], xq + wf * s + bq["right"], yf + hf * s + bq["top"])
        if has_left:
            env["left"] = (xl - bl["left"], yf - bl["bottom"], xl + wl * s + bl["right"], yf + hf * s + bl["top"])
        return pos, env

    tbk = rect_inflate(tb, 3.0)

    def hits_tb(env):
        return [e for e in env.values() if rects_overlap(e, tbk)]

    x0, y0 = frame[0] + 4.0, frame[1] + 3.0
    pos, env = place(x0, y0)
    hit = hits_tb(env)
    lift_y = None
    if hit and v2("lift") and getattr(r, "section", None) and not has_rear             and all(e is env["right"] for e in hit):
        # only the end view meets the title block, and it is a labelled section (Y14.3 lets
        # it stand off its projection line): lift that column, not the whole group
        lift_y = tbk[3] + br["bottom"] + 9.0  # and room for its SECTION label below the band
        pos2, env2 = place(x0, y0, lift_y)
        if not hits_tb(env2) and not ("top" in env2 and rects_overlap(env2["right"], env2["top"])):
            pos, env, hit = pos2, env2, []
        else:
            lift_y = None
    if hit:
        y0 += tb[3] + 5.0 - min(e[1] for e in hit)
        pos, env = place(x0, y0)
    top_y = max(e[3] for e in env.values())
    over = top_y - (frame[3] - 2.0)
    if not hit and 0.0 < over <= 2.0:
        # short by up to 2 mm: the group starts that much nearer the bottom border (3 mm
        # down to no less than 1), not a smaller scale (quad at A3 2:1 missed by 0.9 mm)
        y0 -= over
        pos, env = place(x0, y0, lift_y)
        top_y = max(e[3] for e in env.values())
    right_x = max(e[2] for e in env.values())
    if top_y > frame[3] - 2.0:
        at.problems.append(f"views do not fit the sheet height (need {top_y - y0:.0f} mm, "
                           f"have {frame[3] - 2.0 - y0:.0f})")
    if right_x > frame[2] - 3.0:
        at.problems.append("views do not fit the sheet width")
    # spread into the free space: up to half the slack upward, a third to the right
    vslack = frame[3] - 3.0 - top_y
    if vslack > 0:
        y0 += vslack * 0.5
        pos, env = place(x0, y0, lift_y)
    hslack = frame[2] - 3.0 - max(e[2] for e in env.values())
    if hslack > 0:
        dx = min(hslack * 0.3, 40.0)
        pos2, env2 = place(x0 + dx, y0, lift_y)
        if not hits_tb(env2):
            x0 += dx
    pos, env = place(x0, y0, lift_y)
    for name in names:
        if name not in pos:
            continue
        v = views[name]
        v.scale, (v.ox, v.oy) = s, pos[name]
    _place_removed(views, [n for n in names if n not in pos], env, frame, tb, s, at)
    # Build sheet border, title block, and optional ASME Y14.35 revision block before placing iso
    sheet = Sheet(W, H, sheet_size)
    draw_border(sheet)
    fin_txt = getattr(b, "finish_text", None) or part.finish or ""
    if fin_txt.strip().lower() == "none":
        fin_txt = ""
    draw_title_block(
        sheet, part_number=part.part_number, revision=part.revision, description=part.description,
        material=part.material or "NOT SPECIFIED", finish=fin_txt,
        scale=scale_text(s), sheet_no="1 OF 1", date=ropts.get("date") or _dt.date.today().isoformat(),
        size=sheet_size, show_projection=ropts.get("show_projection", True), tol_note=ropts.get("tol_note"),
        drawn_by=str(ropts.get("drawn_by") or ""), checked_by=str(ropts.get("checked_by") or ""),
        approved_by=str(ropts.get("approved_by") or ""),
    )
    rev_rows = ropts.get("revisions") or []
    rev_rect = None
    if rev_rows:
        rev_rect = draw_revision_block(sheet, revisions=list(rev_rows), frame=frame, width=165.0, min_font_mm=2.50)

    def _clip_rev(rg):
        if rev_rect is not None and rg[2] > rev_rect[0] - 4.0 and rg[3] > rev_rect[1] - 4.0:
            return (rg[0], rg[1], rg[2], min(rg[3], rev_rect[1] - 6.0))
        return rg

    # iso: the first free region in the upper right that takes the largest scale
    regions = []
    if has_top:
        regions.append(_clip_rev((env["top"][2] + VIEW_GAP, max(env["right"][3], tb[3]) + VIEW_GAP, frame[2] - 8, frame[3] - 8)))
    regions.append(_clip_rev((env["right"][0], max(env["right"][3], env["front"][3], env.get("rear", env["right"])[3], tb[3]) + VIEW_GAP, frame[2] - 8,
                    frame[3] - 8)))
    regions.append(_clip_rev((env.get("rear", env["right"])[2] + VIEW_GAP, tb[3] + VIEW_GAP, frame[2] - 8, frame[3] - 8)))
    # below the end view, above the title block (long shafts leave room there)
    regions.append((env["right"][0], tb[3] + VIEW_GAP, frame[2] - 8, env["right"][1] - VIEW_GAP))
    if not has_top or "right" not in names:
        # above the view group, the full width of the frame: a long tube or shaft (no top
        # view) or a long panel (no end view) leaves the upper half of the sheet empty
        regions.append(_clip_rev((frame[0] + 8, max(env["front"][3], env["right"][3], env.get("top", env["front"])[3])
                        + VIEW_GAP, frame[2] - 8, frame[3] - 8)))
    elif has_top:
        # wide parts (e.g. long shells) leave open headroom above the top view clear of revblock
        x_lim = (rev_rect[0] - 8.0) if rev_rect is not None else (frame[2] - 8.0)
        if x_lim - (frame[0] + 8.0) >= 60.0 and (frame[3] - 8.0) - (env["top"][3] + VIEW_GAP) >= 35.0:
            regions.append((frame[0] + 8.0, env["top"][3] + VIEW_GAP, x_lim, frame[3] - 8.0))
    iw, ih = iso.size
    iso_s, reg = None, None
    # the pictorial is a reference: half the sheet scale leaves the space to the notes
    # (full scale only on a sheet that would otherwise be mostly empty)
    # a sheet already reduced (1:2 and below) draws its pictorial at the sheet scale: halved
    # again it is a thumbnail. Largest scale that finds a region first.
    if s < 1.0 and iso_max == 0.5:
        iso_max = 1.0
    for cand in [c for c in SCALES if c <= s * iso_max + 1e-9]:
        for rg in regions:
            # clear of removed sections and details already placed
            secs_r = [rect_inflate(views[n].sheet_rect(), 12.0) for n in names
                      if n not in pos and rects_overlap(views[n].sheet_rect(), rg)]
            if secs_r:
                y_above = max(r[3] for r in secs_r)
                if y_above >= rg[3] - 10:
                    continue
                rg = (rg[0], max(rg[1], y_above), rg[2], rg[3])  # above the detail
            if iw * cand <= rg[2] - rg[0] and ih * cand <= rg[3] - rg[1]:
                iso_s, reg = cand, rg
                break
        if iso_s:
            break
    if iso_s is None or iso_s < s / 5:
        at.problems.append("no room for the isometric view")
        iso_s, reg = (iso_s or s / 4), (reg or regions[0])
    iso.scale = iso_s
    iso.ox = (reg[0] + reg[2]) / 2 - iw * iso_s / 2
    iso.oy = (reg[1] + reg[3]) / 2 - ih * iso_s / 2 + (3.0 if iso_s != s else 0.0)
    if iso_top:
        # at the top of its region: the notes take the room left below it (reg[3] already keeps 8 mm frame margin)
        iso.oy = reg[3] - ih * iso_s - 2.0
    at.iso_scale = iso_s

    # pass 2: draw
    obstacles = [tb] + ([rect_inflate(rev_rect, 2.0)] if rev_rect is not None else [])
    lay = Layout(sheet, frame, obstacles, balloon_no)
    raw_ply_opt = ropts.get("ply_schedule")
    # Distinguish structured ASME Y14.37 overlay rows (dicts with ply/material/angle/resin/thickness)
    # across all entries so legacy/malformed dicts never misroute cleanly.
    use_overlay_ply = (
        isinstance(raw_ply_opt, list)
        and bool(raw_ply_opt)
        and all(isinstance(row, dict) and ("resin" in row or "thickness" in row) for row in raw_ply_opt)
    )
    ply_rows = [] if use_overlay_ply else _ply_schedule_rows(raw_ply_opt, ropts.get("cure_cycle"))
    cure_str = str(ropts.get("cure_cycle")).strip() if (ply_rows and ropts.get("cure_cycle")) else None
    ply_rect = None
    if ply_rows:
        pw, ph = _ply_schedule_dims(ply_rows, cure_str)
        ply_cands = [
            (frame[2] - pw - 4.0, tb[3] + 4.0),
            (frame[0] + 4.0, frame[3] - ph - 4.0),
            (frame[2] - pw - 4.0, frame[3] - ph - 4.0),
            (frame[0] + 4.0, frame[1] + 4.0),
        ]
        view_rects = [views[n].sheet_rect() for n in names] + [iso.sheet_rect()]
        for px, py in ply_cands:
            cand_r = (px, py, px + pw, py + ph)
            if cand_r[0] >= frame[0] + 2 and cand_r[1] >= frame[1] + 2 and cand_r[2] <= frame[2] - 2 \
                    and cand_r[3] <= frame[3] - 2 and not any(rects_overlap(cand_r, ob) for ob in obstacles) \
                    and not any(rects_overlap(rect_inflate(cand_r, 2.0), vr) for vr in view_rects):
                ply_rect = cand_r
                break
        if ply_rect is None:
            for px, py in ply_cands:
                cand_r = (px, py, px + pw, py + ph)
                if cand_r[0] >= frame[0] + 2 and cand_r[1] >= frame[1] + 2 and cand_r[2] <= frame[2] - 2 \
                        and cand_r[3] <= frame[3] - 2 and not any(rects_overlap(cand_r, ob) for ob in obstacles):
                    ply_rect = cand_r
                    break
        if ply_rect is not None:
            lay.reserve_box(ply_rect, "ply_schedule")
    for name in names:
        # bottom/left/rear views are there to show features face-on: no hidden lines
        # a section shows what the plane cuts and what lies beyond it: no hidden lines (Y14.3)
        # nor does the end view of a turned part: its hidden circles only repeat the profile
        # an unannotated end view whose hidden edges outnumber its outline, beside a full
        # section that already shows the interior, is clearer without them (Y14.2 hidden
        # lines only where they add to the reading)
        clutter = (name == "right" and any(views[n].hatch for n in names if n != name)
                   and len(views[name].hidden) > len(views[name].visible)
                   and not any(a.view == name for a in b.anns))
        lay.draw_view(views[name], hidden=name in ("front", "top", "right") and not views[name].hatch
                      and not (b.o.family == "rotational" and name == "right") and not clutter)
        if views[name].hatch:
            lay.hatch(views[name])
    lay.draw_view(iso, hidden=False)
    for name in names:
        bv = getattr(views[name], "_broken_view", None)
        if bv is not None:
            from .scale import draw_break_symbols
            bv.view.ox, bv.view.oy, bv.view.scale = views[name].ox, views[name].oy, views[name].scale
            draw_break_symbols(sheet, bv, owner=f"break:{name}")
    # every sheet names its pictorial view and its scale
    ir = iso.sheet_rect()
    lay.text(Text((ir[0] + ir[2]) / 2, ir[1] - 5, f"ISOMETRIC VIEW  SCALE {scale_text(iso_s)}", 3.5,
                  anchor="middle", owner="label", kind="label"))
    # every hole seen as a full visible circle carries a centre mark, dimensioned in
    # that view or not (Y14.2: circular features are identified by their centre)
    for ft in b.geo.features:
        if ft.kind not in HOLE_KINDS or ft.location is None:
            continue
        for vname in names:
            v = views[vname]
            cx, cy = v.project(_vec(ft.location))
            if any(m[0] == vname and abs(m[1] - cx) < 0.05 and abs(m[2] - cy) < 0.05 for m in b.centermarks):
                continue
            c = next((k for k in v.circles if k.visible and math.hypot(k.cx - cx, k.cy - cy) < 0.05), None)
            if c is not None:
                b.centermarks.append((vname, cx, cy, c.r))
    if getattr(b, "process_family", None) not in (None, "machined"):
        # a moulded, wound or printed part's round outline (a dome's rim, a tube's end) is a
        # circular feature too: it is located by its centre (Y14.2)
        for vname in names:
            v = views[vname]
            if vname not in ("front", "top", "right") or v.hatch:
                continue
            for k in v.circles:
                if k.visible and not any(m[0] == vname and math.hypot(m[1] - k.cx, m[2] - k.cy) < 0.05
                                         for m in b.centermarks):
                    b.centermarks.append((vname, k.cx, k.cy, k.r))
    for vname, cx, cy, rr in b.centermarks:
        v = views.get(vname)
        if v is not None and v.hatch and not any(math.hypot(k.cx - cx, k.cy - cy) < 0.05 for k in v.circles):
            continue  # marked on the unsectioned view; the cut took that feature away
        if vname in names:
            if v is not None and vname.startswith("sec") and getattr(v, "bbox", None):
                # removed section: the mark runs past the section outline, not just the bore
                bx0, by0, bx1, by1 = v.bbox
                rr = max(rr, cx - bx0, bx1 - cx, cy - by0, by1 - cy)
            lay.centermark(views[vname], cx, cy, rr)
    for vname, p, q in b.centerlines:
        if vname in names:
            lay.centerline(views[vname], p, q)
    for vname, p, q in getattr(b, "thread_lines", []):
        if vname in names:
            lay.thread_line(views[vname], p, q)
    order_v2 = v2("order")

    def angles() -> None:
        for k, ad in enumerate(getattr(b, "angle_dims", [])):
            vname, cx, cy, a0, a1, rr = ad[:6]
            if vname in names:
                rings = [r2 for vn2, x2, y2, r2 in b.pcd_circles if vn2 == vname and math.hypot(x2 - cx, y2 - cy) < 0.02]
                ann = getattr(b, "angle_anns", {}).get(k)
                # the angle that clocks a positioned bolt circle is basic, like its PCD (Y14.5)
                ids = set(ad[6]) if len(ad) > 6 else set()
                basic = bool(ids & getattr(b, "positioned", set())) and not (ann is not None and ann.char_ids)
                # the ordinates/linears of this view are drawn later in legacy order; with
                # MFGR_DRAWING_V2=order every row is already on the obstacle grid.
                v = views[vname]
                later = []
                if not order_v2:
                    for o in b.anns:
                        if o.kind != "ordinate" or o.view != vname or o.p1 is None:
                            continue
                        x, y = o.p1
                        bx0, by0, bx1, by1 = v.bbox
                        end = {"left": (bx0 - 5, y), "right": (bx1 + 5, y), "top": (x, by1 + 5),
                               "bottom": (x, by0 - 5)}.get(o.side)
                        if end is not None:
                            p, q = v.s(x, y), v.s(*end)
                            later.append((p[0], p[1], q[0], q[1]))
                    for o in b.anns:
                        if o.kind != "linear" or o.view != vname or o.p1 is None or o.p2 is None:
                            continue
                        bx0, by0, bx1, by1 = v.bbox
                        far = 40.0 / max(v.scale, 1e-6)
                        for x, y in (o.p1, o.p2):
                            end = {"left": (bx0 - far, y), "right": (bx1 + far, y), "top": (x, by1 + far),
                                   "bottom": (x, by0 - far)}.get(o.side)
                            if end is not None:
                                p, q = v.s(x, y), v.s(*end)
                                later.append((p[0], p[1], q[0], q[1]))
                lay.angle_dim(v, cx, cy, a0, a1, rr, rings, ann=ann, basic=basic, later=later)

    if not order_v2:
        angles()
    for vname, cx, cy, rr in b.pcd_circles:
        if vname in names:
            lay.pcd_circle(views[vname], cx, cy, rr)
    for vname in names:
        v = views[vname]
        for side in ("left", "right", "top", "bottom"):
            ords = _group(b.anns, vname, "ordinate", side)
            lin = _group(b.anns, vname, "linear", side)
            e = lay.ordinate_side(v, side, ords, lin) if ords else 0.0
            if lin:
                lay.linear_side(v, side, lin, start=(e + 6.0) if e else 10.0)
    for vname in names:
        if views[vname].cut_plane:
            lay.cutting_plane(views[vname])
        for cp in getattr(views[vname], "extra_cuts", []) or []:
            keep = views[vname].cut_plane
            views[vname].cut_plane = cp
            lay.cutting_plane(views[vname])
            views[vname].cut_plane = keep
    for vname in names:
        if (views[vname].section or getattr(views[vname], "label", None)) and not order_v2:
            lay.section_label(views[vname], 6.0)
        if getattr(views[vname], "parent", None) in views:
            # the detail's circle and letter on the parent view
            dv, pv = views[vname], views[views[vname].parent]
            cx, cy, R = dv.clip
            c = pv.s(cx, cy)
            lay.sheet.add(Circle(c[0], c[1], R * pv.scale, layer="DIMS", style="thin", owner=f"det:{vname}"))
            spots = [(135, 4.0), (45, 4.0), (225, 4.0), (315, 4.0), (90, 4.0), (180, 4.0)]
            if vname == "detail_fill":  # a small circle among dimensions: look further round and out
                spots += [(a, o) for o in (4.0, 8.0, 13.0) for a in range(0, 360, 30) if (a, o) not in spots]
            for ang, off in spots:
                lx = c[0] + (R * pv.scale + off) * math.cos(math.radians(ang))
                ly = c[1] + (R * pv.scale + off) * math.sin(math.radians(ang))
                t = Text(lx, ly - 1.75, dv.letter, 5.0, anchor="middle", owner=f"det:{vname}", kind="label")
                if lay.free(t.bbox(), pad=0.6):
                    break
            lay.text(t)
    if order_v2:
        angles()
    # notes block: reserve clean free space first (single-column at standard 1.75 pitch, then
    # compact 1.40 pitch, then 2-column ASME NOTES: + NOTES (CONT.): side-by-side or split slots)
    nsz = 3.5  # cap height 2.5 mm
    notes_pitch = 1.75
    placed = None
    placed_cols: list[tuple[Rect, list[tuple[str, Ann | None]], int, str]] | None = None
    full_notes = notes

    def _measure_col(col_notes: list[tuple[str, Ann | None]], start_i: int, heading: str,
                     pitch: float = 1.75) -> tuple[float, float]:
        ws = [text_width(heading, nsz, True)]
        for i, (sn, a) in enumerate(col_notes, start_i):
            for k, sub in enumerate(sn.split("\n")):
                ws.append(1.08 * text_width(f"{i}. {sub}", nsz) + (lay.ann_bw(a) + 1.0 if (a and k == 0) else 0.0))
        cw = max(ws) + 2.0
        ch = notes_height(sum(1 + sn.count("\n") for sn, _ in col_notes), nsz, pitch=pitch)
        bal = [bool(a is not None and a.char_ids) for _, a in col_notes]
        ch += sum(1 for p, q in zip(bal, bal[1:]) if p and q) * max(0.0, 2 * BALLOON_R + 0.8 - nsz * pitch)
        gap_b = max(0.0, BALLOON_R + nsz * 0.65 + 0.6 - nsz * pitch)
        if gap_b > 0.0:
            ch += sum(1 for idx_b, b_flag in enumerate(bal)
                      if (b_flag and (idx_b == 0 or not bal[idx_b - 1]))
                      or (not b_flag and idx_b > 0 and bal[idx_b - 1])) * gap_b
            ch += sum(1 for (sn, a) in col_notes if a is not None and a.char_ids and "\n" in sn) * gap_b
        return cw, ch

    def _find_box(bw: float, bh: float, extra_cands: list[tuple[float, float]],
                  avoid: Rect | None = None, min_x: float | None = None,
                  scan_step: float = 12.0) -> Rect | None:
        x_lo = max(frame[0] + 4.0, min_x if min_x is not None else frame[0] + 4.0)
        def _ok(rr: Rect) -> bool:
            if rr[0] < x_lo or rr[1] < frame[1] + 4.0 or rr[2] > frame[2] - 4.0 or rr[3] > frame[3] - 4.0:
                return False
            if avoid is not None and rects_overlap(rr, rect_inflate(avoid, 2.0)):
                return False
            return lay.free(rr, pad=2.0)

        for x, y in extra_cands:
            rr = (x, y, x + bw, y + bh)
            if _ok(rr):
                return rr
        if scan_step <= 0.0:
            return None
        y = frame[1] + 4.0
        while y + bh < frame[3] - 4.0:
            x = frame[2] - 4.0 - bw
            while x >= x_lo:
                rr = (x, y, x + bw, y + bh)
                if _ok(rr):
                    return rr
                x -= scan_step
            y += scan_step
        return None

    def _compact_indented(src_notes: list[tuple[str, Ann | None]], maxw: float) -> list[tuple[str, Ann | None]]:
        """Compact consecutive short indented key-value sub-lines (e.g. PRINT SETTINGS) onto
        paired lines separated by '  |  ' when a dense sheet needs vertical height."""
        out: list[tuple[str, Ann | None]] = []
        for sn, a in src_notes:
            if "\n" not in sn:
                out.append((sn, a))
                continue
            parts = sn.split("\n")
            merged = [parts[0]]
            buf = ""
            for sub in parts[1:]:
                s = sub.strip()
                if not s:
                    continue
                if not buf:
                    buf = "  " + s
                else:
                    trial = f"{buf}  |  {s}"
                    if 1.08 * text_width("10. " + trial, nsz) <= maxw - 6.0 and len(s) <= 44:
                        buf = trial
                    else:
                        merged.append(buf)
                        buf = "  " + s
            if buf:
                merged.append(buf)
            out.append(("\n".join(merged), a))
        return out

    for try_pitch, compact, widths in (
        (1.75, False, (None, 174.0, 140.0, 115.0, 95.0, 220.0, 280.0)),
        (1.40, True, (174.0, 140.0, 115.0, 220.0, 300.0)),
    ):
        for maxw in widths:
            src_n = _compact_indented(full_notes, maxw or 174.0) if compact else full_notes
            cand_notes = src_n if maxw is None else _wrap_notes(src_n, maxw, nsz)
            nw, nh = _measure_col(cand_notes, 1, "NOTES:", pitch=try_pitch)
            cands = [(tb[0], tb[3] + 3.0), (frame[0] + 5, frame[1] + 5), (frame[0] + 5, frame[3] - 5 - nh),
                     (tb[0] - nw - 6, frame[1] + 5), (frame[2] - nw - 5, frame[3] - 5 - nh)]
            hit = _find_box(nw, nh, cands, scan_step=12.0)
            if hit is not None:
                placed = hit
                notes = cand_notes
                notes_pitch = try_pitch
                break
        if placed is not None:
            break

    if placed is None and len(full_notes) >= 6:
        # Compact 2-column ASME notes fallback (NOTES: + NOTES (CONT.):) for dense spec sheets on A3/A2
        notes_pitch = 1.40
        col_gap = 6.0
        for col_w in (150.0, 130.0, 115.0, 96.0):
            wn = _wrap_notes(_compact_indented(full_notes, col_w), col_w, nsz)
            lcounts = [1 + sn.count("\n") for sn, _ in wn]
            tot_l = sum(lcounts)
            # Try side-by-side first (near 50/50 split)
            half_l = tot_l / 2.0
            acc, split_mid = 0, len(wn) // 2
            for idx_n, lc in enumerate(lcounts, 1):
                acc += lc
                if acc >= half_l and 1 <= idx_n < len(wn):
                    split_mid = idx_n
                    break
            c1, c2 = wn[:split_mid], wn[split_mid:]
            w1, h1 = _measure_col(c1, 1, "NOTES:", pitch=notes_pitch)
            w2, h2 = _measure_col(c2, split_mid + 1, "NOTES (CONT.):", pitch=notes_pitch)
            tw_both = w1 + col_gap + w2
            th_both = max(h1, h2)
            hit2 = _find_box(tw_both, th_both, [
                (frame[2] - 5.0 - tw_both, tb[3] + 3.0),
                (frame[0] + 5.0, frame[1] + 5.0),
                (tb[0] - tw_both - 5.0, frame[1] + 5.0),
            ], scan_step=20.0)
            if hit2 is not None:
                placed = hit2
                r1 = (hit2[0], hit2[3] - h1, hit2[0] + w1, hit2[3])
                r2 = (hit2[0] + w1 + col_gap, hit2[3] - h2, hit2[0] + tw_both, hit2[3])
                placed_cols = [(r1, c1, 1, "NOTES:"), (r2, c2, split_mid + 1, "NOTES (CONT.):")]
                notes = wn
                break
            # Next try two independent free slots (Col 1 on the left, Col 2 strictly to the right >= 45 mm
            # so ASME column-major reading order / TBN-04 stays strictly 1..N)
            for frac in (0.45, 0.55, 0.35):
                target_l = tot_l * frac
                acc, sp_i = 0, max(1, min(len(wn) - 1, int(round(len(wn) * frac))))
                for idx_n, lc in enumerate(lcounts, 1):
                    acc += lc
                    if acc >= target_l and 1 <= idx_n < len(wn):
                        sp_i = idx_n
                        break
                sc1, sc2 = wn[:sp_i], wn[sp_i:]
                sw1, sh1 = _measure_col(sc1, 1, "NOTES:", pitch=notes_pitch)
                sw2, sh2 = _measure_col(sc2, sp_i + 1, "NOTES (CONT.):", pitch=notes_pitch)
                # Prefer bottom-left or top-left for Col 1, and above-title-block / right side for Col 2
                r1 = _find_box(sw1, sh1, [
                    (frame[0] + 5.0, frame[1] + 5.0),
                    (frame[0] + 5.0, frame[3] - 5.0 - sh1),
                    (tb[0] - sw1 - 6.0, frame[1] + 5.0),
                ], scan_step=24.0)
                if r1 is None:
                    continue
                r2 = _find_box(sw2, sh2, [
                    (tb[0], tb[3] + 3.0),
                    (frame[2] - 5.0 - sw2, tb[3] + 3.0),
                    (frame[2] - 5.0 - sw2, frame[3] - 5.0 - sh2),
                    (r1[2] + col_gap, r1[3] - sh2),
                ], avoid=r1, min_x=r1[0] + 45.0, scan_step=24.0)
                if r2 is not None:
                    placed = r1
                    placed_cols = [(r1, sc1, 1, "NOTES:"), (r2, sc2, sp_i + 1, "NOTES (CONT.):")]
                    notes = wn
                    break
            if placed_cols is not None:
                break

    if placed is None:
        notes_pitch = 1.40
        notes = _wrap_notes(_compact_indented(full_notes, 174.0), 174.0, nsz)
        nw, nh = _measure_col(notes, 1, "NOTES:", pitch=notes_pitch)
        fx_lo, fy_lo, fx_hi, fy_hi = frame[0] + 4.0, frame[1] + 4.0, frame[2] - 4.0, frame[3] - 4.0
        px = min(max(tb[0], fx_lo), max(fx_lo, fx_hi - nw))
        py = min(max(tb[3] + 3.0, fy_lo), max(fy_lo, fy_hi - nh))
        placed = (px, py, min(px + nw, fx_hi), min(py + nh, fy_hi))
        at.problems.append("no clear space for the notes")
    notes_keepouts = (
        [(col_r, "keepout") for col_r, _, _, _ in placed_cols]
        if placed_cols is not None
        else [(placed, "keepout")]
    )
    lay.rects.extend(notes_keepouts)
    # Optional ASME Y14.37 composite overlays (Ply Schedule table, 0-deg warp arrow) & FDM build triads
    # placed in verified free space after notes reserve their column(s)
    if use_overlay_ply and raw_ply_opt:
        draw_ply_schedule_table(sheet, lay, frame, tb, raw_ply_opt, rev_rect=rev_rect)
    warp_dir = ropts.get("warp_direction")
    if warp_dir:
        draw_warp_arrow(sheet, lay, frame, views, names, str(warp_dir))
    if ropts.get("family") == "printed" and ropts.get("print_spec") is not None:
        draw_build_orientation_triads(sheet, lay, frame, tb, views, names, ropts["print_spec"])
    for a in b.anns:
        if a.kind in ("linear", "ordinate", "callout") and a.view not in names:
            at.problems.append(f"annotation for the omitted {a.view} view")
    # callouts: a callout that finds no room goes first on the next try, since an
    # earlier leader may have taken the only way out of the view
    order = [a for a in b.anns if a.kind == "callout" and a.view in names]
    # dimension balloons settled before any leader is routed round them (MFGR_DRAWING_V2=order:
    # every row and angle is down by now, so this is their one placement against the full grid)
    lay.fix_crossed_balloons()
    snap = lay.snapshot()
    best_try = None
    # (and one whose leader had to cross other lines goes first too, so it gets the
    # clear way out before shorter callouts take it)
    for k in range(4):
        failed = []
        for a in order:
            n0 = len(lay.problems)
            lay.callout(views[a.view], a)
            if any(p.startswith("no clear space for callout") for p in lay.problems[n0:]):
                failed.append(a)
        strained = sorted((a for a in order if a.id in set(lay.relaxed) and a not in failed),
                          key=lambda a: -lay.strain_cost.get(a.id, 0.0))
        score = (len(failed), round(sum(lay.strain_cost.values()), 1))
        if score == (0, 0.0):
            best_try = None
            break
        if best_try is None or score < best_try[0]:
            best_try = (score, list(order))
        if k == 3:
            break
        order = failed + strained + [a for a in order if a not in failed and a not in strained]
        lay.restore(snap)
    if best_try is not None and best_try[1] != order:
        lay.restore(snap)
        for a in best_try[1]:
            lay.callout(views[a.view], a)
    if order_v2:  # a check: callouts route round the settled balloons, nothing moves afterwards
        at.problems += [f"balloon of {aid} crossed by a leader" for aid in sorted(set(lay.crossed_balloons()))]
    else:
        lay.fix_crossed_balloons()
    at.strained = [" ".join(a.text_lines())[:40] + " <- " + lay.strain_why.get(a.id, "") for a in b.anns if a.id in set(lay.relaxed)]
    if order_v2:
        # view labels last: each takes the first clear height under its view, clear of every
        # leader already routed (a weld symbol's leader no longer runs through 'SECTION A-A')
        for vname in names:
            if views[vname].section or getattr(views[vname], "label", None):
                lay.section_label(views[vname], 6.0)
    # Replace the temporary notes-block keepout reservation with the actual note lines and balloons
    if notes_keepouts:
        pending_ko = list(notes_keepouts)
        kept_rects = []
        for entry in lay.rects:
            if entry in pending_ko:
                pending_ko.remove(entry)
            else:
                kept_rects.append(entry)
        lay.rects = kept_rects
        lay._r_synced_list = None
    if placed_cols is not None:
        for col_r, col_notes, start_i, hdr in placed_cols:
            lay.notes(col_r[0] + 1.0, col_r[3] - 1.0, col_notes, size=nsz, start_num=start_i, heading=hdr,
                      pitch=notes_pitch)
    else:
        lay.notes(placed[0] + 1.0, placed[3] - 1.0, notes, size=nsz, pitch=notes_pitch)
    if ply_rect is not None:
        _draw_ply_schedule(sheet, ply_rect[0], ply_rect[1], ply_rows, cure_str)
    at.sheet = sheet
    at.layout = lay
    at.problems += lay.problems
    return at


def _wrap_notes(notes, maxw: float, nsz: float):
    """Notes with every line broken at words to fit `maxw` mm (continuations indented)."""
    out = []
    for i, (sn, a) in enumerate(notes, 1):
        lines = []
        for k, sub in enumerate(sn.split("\n")):
            lead = len(sub) - len(sub.lstrip(" "))
            ind = " " * (lead + 3)
            cur = ""
            for w in sub.split(" "):
                trial = (cur + " " + w) if cur else w
                if cur.strip() and 1.08 * text_width(f"{i}. {trial}", nsz) > maxw - (12 if (a and not lines) else 0):
                    lines.append(cur)
                    cur = ind + w
                else:
                    cur = trial
            lines.append(cur)
        out.append(("\n".join(lines), a))
    return out


def _angle_rows(b: Builder, chars: list, skip_ids: set[str] | None = None) -> list:
    """A plan angle row ('2X hole on PCD 16, first at 45 deg') on the angular dimension
    of its bolt circle: the dimension carries the row's limits and balloon."""
    placed = []
    seen_ids = set(skip_ids) if skip_ids else set()
    b.angle_anns = {}
    for k, ad in enumerate(getattr(b, "angle_dims", [])):
        vname, cx, cy, a0, a1 = ad[:5]
        ids = set(ad[6]) if len(ad) > 6 else set()
        for c in chars:
            if c.id in seen_ids or not (c.unit == "deg" or c.kind == "angle"):
                continue
            if not (ids & set(c.feature_ids or [c.feature_id])) or abs(c.nominal - abs(a1 - a0)) > 0.05:
                continue
            a = b.angle_anns.get(k)
            if a is None:
                a = Ann(b.nid("A"), "angle", vname, [[Val(c.nominal, unit="deg", feature_ids=tuple(ids))]],
                        p1=(cx, cy))
                b.angle_anns[k] = a
                b.add(a)
            a.values()[0].chars.append(c)
            placed.append(c)
            seen_ids.add(c.id)
    return placed


_MODEL_BASIS = re.compile(r"\bPER (?:CAD |3D |THE )?MODEL\b|\bPER DXF\b")


def has_model_basis(notes) -> bool:
    """A note puts the geometry on the model ("POCKET OUTLINES PER CAD MODEL")."""
    return any(_MODEL_BASIS.search(str(t).upper()) for t in notes)


def _is_reference(a: Ann, v: Val) -> bool:
    """Printed as a reference '(x)', unballooned, bound to no plan row, not boxed and with
    no tolerance: information, inspected by nobody."""
    if v.chars or v.basic or a.basic:
        return False
    return bool(v.ref or a.ref or (v.unplanned and a._part(v).startswith("(")))


_COUNT_PREFIX_RE = re.compile(r"^\d+\s*[xX×](?:\s+|(?=[Ø⌀R(M]))")
_THREAD_DESIG_RE = re.compile(r"^(?:M\d|UNC\b|UNF\b|G\d|NPT\b|R[cp]?\d|Tr\d)", re.I)


def _rendered_nominal_token(rendered: str) -> str | None:
    """Extract the rendered nominal number string, stripping reference parens '(...)',
    basic bars '│...│', leading '<n>X ' count prefixes, and diameter/radius prefixes;
    returns None for thread designations (e.g. 'M4X0.7-6H')."""
    s = rendered.strip()
    if s.startswith("│") and s.endswith("│"):
        s = s[1:-1].strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    s = _COUNT_PREFIX_RE.sub("", s).strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    s = s.lstrip("Ø⌀R ").strip()
    if _THREAD_DESIG_RE.match(s):
        return None
    m = re.match(r"(\d+(?:\.\d+)?)", s)
    return m.group(1) if m else None


def _rounds_to_print(a: Ann, v: Val) -> bool:
    """The printed reference is the model value rounded to its last printed digit (within
    half a unit of it), not a wrong number."""
    tok = _rendered_nominal_token(a._part(v))
    if tok is None:
        return False
    shown = float(tok)
    places = len(tok.split(".")[1]) if "." in tok else 0
    return abs(float(v.nominal) - shown) <= 0.5 * 10 ** -places + 1e-9


def has_dxf_basis(notes) -> bool:
    """A note puts the outline on a cut file ("OUTLINE PER DXF FILE ..."): the file holds the
    exact geometry, and the sheet prints its values rounded."""
    return any(re.search(r"\bPER DXF\b", str(t).upper()) for t in notes)


def decimal_reasons(anns: list[Ann], placed: set, model_basis: bool = False, dxf_basis: bool = False) -> list[str]:
    """Design values only: evaluate the actual rendered dimension string (stripping reference
    parentheses '( ... )') so rounded reference values like '(43.4)' or bound design values
    like '14.23' do not raise false mismatch warnings. A basic value, an unrounded >2-decimal
    toleranced value, or a wrongly-rounded reference still blocks readiness."""
    out = []
    if dxf_basis:
        return out
    for a in anns:
        if a.kind not in ("linear", "ordinate", "callout") or a.id not in placed:
            continue
        for v in a.values():
            if v.unit != "mm" or v.nominal is None:
                continue
            if any(c.confidence.estimates.get("source_engineer") for c in v.chars):
                continue
            rendered = a._part(v)
            tok = _rendered_nominal_token(rendered)
            if tok is None:
                continue  # non-numeric callout designation (e.g. thread 'M4X0.7-6H')
            rendered_places = len(tok.split(".")[1]) if "." in tok else 0
            if a.basic or v.basic:
                # Basic dimensions are exact theoretical values: unrounded nominal must be <= 2 decimals
                if abs(round(v.nominal, 2) - v.nominal) <= 1e-6 and rendered_places <= 2:
                    continue
                out.append(f"{a.id}: '{rendered}' has more than 2 decimals; not a design value "
                           "(construction point or bounding box)")
                continue
            if abs(round(v.nominal, 2) - v.nominal) <= 1e-6 and rendered_places <= 2:
                continue
            if rendered_places <= 2:
                # Verify rendered string agrees with the rounded model value or bound plan nominal
                if _rounds_to_print(a, v):
                    continue
                if v.chars and abs(float(tok) - v.chars[0].nominal) <= 1e-6 \
                        and abs(v.chars[0].nominal - v.nominal) < 0.006:
                    continue
                out.append(f"{a.id}: '{rendered}' does not match model value {v.nominal:g} within rounding")
                continue
            if model_basis and _is_reference(a, v) and _rounds_to_print(a, v):
                continue
            out.append(f"{a.id}: '{rendered}' has more than 2 decimals; not a design value "
                       "(construction point or bounding box)")
    return out


def number_balloons(anns: list[Ann], plan: InspectionPlan, names: list[str],
                    views: dict[str, View] | None = None, clockwise: bool = False) -> dict[str, int]:
    """Balloon numbers follow the drawing sequentially (1..N) view by view so that the
    characteristics of one callout get consecutive numbers and collapse into a
    single range balloon. Every characteristic has its own number (AS9102).
    When `clockwise=True` and `views` is given, annotations are numbered clockwise around each
    view starting from 12 o'clock."""
    order = {n: i for i, n in enumerate(names)}
    plan_idx = {c.id: i for i, c in enumerate(plan.characteristics)}
    centers: dict[str, tuple[float, float]] = {}
    if clockwise and views:
        for vn, vw in views.items():
            bb = vw.bbox
            centers[vn] = ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)

    def key(a: Ann):
        vi = order.get(a.view, len(order)) if a.kind != "note" else len(order) + 1
        cx_fb, cy_fb = centers.get(a.view, (0.0, 0.0))
        if a.kind == "callout":
            x, y = a.target or (cx_fb, cy_fb)
        elif a.kind == "linear":
            p1 = a.p1 or (cx_fb, cy_fb)
            p2 = a.p2 or p1
            x, y = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
        else:
            x, y = a.p1 or (cx_fb, cy_fb)
        if clockwise and a.view in centers and a.kind != "note":
            cx, cy = centers[a.view]
            # Clockwise angle from 12 o'clock (+y): atan2(dx, dy) in [0, 2*pi)
            ang = math.atan2(x - cx, y - cy) % (2.0 * math.pi)
            return (vi, round(ang, 4), round(math.hypot(x - cx, y - cy), 2), a.id)
        if a.kind == "linear":
            x, y = a.p1 or (cx_fb, cy_fb)
        kind_rank = {"linear": 0, "ordinate": 0, "angle": 1, "callout": 1, "note": 2}.get(a.kind, 3)
        return (vi, kind_rank, -round(y, 1), round(x, 1))

    out: dict[str, int] = {}
    n = 0
    for a in sorted(anns, key=key):
        # one balloon per displayed value: every characteristic that value stands for
        # (two holes' X positions on one ordinate, the 4 diameters of "4X") shares it
        units = [sorted((c.id for c in v.chars), key=lambda c: plan_idx.get(c, 0)) for v in a.values()]
        units = [u for u in units if u] + [[c.id] for c in a.extra_chars]
        for u in units:
            # every characteristic its own number; one value's characteristics are
            # consecutive, so they read as one range balloon
            for c in u:
                if c not in out:
                    n += 1
                    out[c] = n
    for c in plan.characteristics:  # anything not placed keeps a number too
        if c.id not in out:
            n += 1
            out[c.id] = n
    return out


def _check_overlaps(sheet: Sheet, frame, tb) -> list[str]:
    """Text and balloons must not touch other text, other annotation lines or views.
    Aligned with layout.no_overlaps and drawing_lint.rules.rule_lay02_overlaps."""
    issues = list(layout_no_overlaps(sheet, tb))
    texts = [t for t in sheet.texts() if t.kind in ("dim", "balloon", "note", "label")]
    boxes = [(t, t.bbox()) for t in texts]
    view_rects = {}
    view_segs: dict[str, list] = {}
    for p in sheet.prims:
        o = getattr(p, "owner", None) or ""
        if o.startswith("view:"):
            bb = prim_bbox(p)
            r = view_rects.get(o)
            view_rects[o] = bb if r is None else (min(r[0], bb[0]), min(r[1], bb[1]), max(r[2], bb[2]), max(r[3], bb[3]))
            if not isinstance(p, Text):
                view_segs.setdefault(o, []).extend(segments(p))
    ann_segs = []
    for p in sheet.prims:
        o = getattr(p, "owner", None) or ""
        if o.startswith("view:") or o in ("border", "title", "revblock", "ply_table") or isinstance(p, Text):
            continue
        if getattr(p, "fill", False):
            continue
        for sgm in segments(p):
            ann_segs.append((sgm, o))
    for i, (t, bb) in enumerate(boxes):
        inner = rect_inflate(bb, -0.15)
        for t2, bb2 in boxes[i + 1:]:
            if t.kind == "balloon" and t2.kind == "balloon" and t.owner == t2.owner and t.s == t2.s:
                continue
            if rects_overlap(inner, rect_inflate(bb2, -0.15)):
                issues.append(f"text '{t.s}' overlaps '{t2.s}'")
        for o, vr in view_rects.items():
            if (t.owner or "").startswith("ang:"):
                # an angle sits inside its view: it must clear the view's lines, not its box
                if any(seg_hits_rect(*sgm, inner) for sgm in view_segs.get(o, ())):
                    issues.append(f"text '{t.s}' is crossed by the {o[5:]} view")
                continue
            if t.kind != "note" and rects_overlap(inner, vr):
                issues.append(f"text '{t.s}' overlaps the {o[5:]} view")
        if t.kind in ("dim", "label", "note"):
            for sgm, o in ann_segs:
                if t.kind == "dim" and o.endswith(":b") and o[:-2] == t.owner:
                    continue
                if t.owner == "ply_schedule" and o == "ply_schedule":
                    continue
                if seg_hits_rect(*sgm, inner):
                    issues.append(f"text '{t.s}' is crossed by a line ({o})")
                    break
        if t.kind != "note" and rects_overlap(inner, tb):
            issues.append(f"text '{t.s}' overlaps the title block")
    return sorted(set(issues))


FILL_MIN, FILL_MAX = 0.42, 0.73  # the checker gates 40-75%; a margin either side


def sheet_fill(sheet: Sheet, frame, tb) -> float:
    """Share of the usable sheet (inside the frame, less the title block corner) covered
    by the drawing's clusters: each group of primitives closer than 3 mm counts as its
    bounding rectangle."""
    import numpy as np

    W, H = int(math.ceil(frame[2] - frame[0])), int(math.ceil(frame[3] - frame[1]))
    occ = np.zeros((H + 1, W + 1), dtype=bool)
    boxes = []
    for p in sheet.prims:
        if (getattr(p, "owner", None) or "") in ("border", "title"):
            continue
        bb = prim_bbox(p)
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        if tb[0] <= cx <= tb[2] and tb[1] <= cy <= tb[3]:
            continue
        x0, y0 = int(max(0, bb[0] - frame[0])), int(max(0, bb[1] - frame[1]))
        x1, y1 = int(min(W, bb[2] - frame[0])), int(min(H, bb[3] - frame[1]))
        if x1 < x0 or y1 < y0:
            continue
        boxes.append((x0, y0, x1, y1))
        occ[max(0, y0 - 2):y1 + 3, max(0, x0 - 2):x1 + 3] = True  # 3 mm cluster gap, dilated
    if not boxes:
        return 0.0
    # label the dilated occupancy, then fill each component's bounding rectangle
    lab = np.zeros(occ.shape, dtype=np.int32)
    n = 0
    for (x0, y0, x1, y1) in boxes:
        if lab[y0, x0]:
            continue
        n += 1
        stack = [(y0, x0)]
        lab[y0, x0] = n
        while stack:
            y, x = stack.pop()
            for yy, xx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= yy <= H and 0 <= xx <= W and occ[yy, xx] and not lab[yy, xx]:
                    lab[yy, xx] = n
                    stack.append((yy, xx))
    comp = {}  # bounding rectangle per component
    for (x0, y0, x1, y1) in boxes:
        k = int(lab[y0, x0])
        r = comp.get(k)
        comp[k] = (x0, y0, x1, y1) if r is None else (min(r[0], x0), min(r[1], y0), max(r[2], x1), max(r[3], y1))
    grid = np.zeros(occ.shape, dtype=bool)
    for x0, y0, x1, y1 in comp.values():
        grid[y0:y1 + 1, x0:x1 + 1] = True
    usable = np.ones_like(grid)
    tx0, ty0 = int(max(0, tb[0] - frame[0])), int(max(0, tb[1] - frame[1]))
    # the title block sits in the lower right corner (sheet y grows upward here)
    usable[:int(min(H, tb[3] - frame[1])) + 1, tx0:] = False
    return float((grid & usable).sum()) / float(usable.sum())


def _check_fits(sheet: Sheet, frame) -> list[str]:
    issues = []
    for p in sheet.prims:
        o = getattr(p, "owner", None) or ""
        if o == "border":
            continue
        bb = prim_bbox(p)
        if bb[0] < frame[0] - 1e-6 or bb[1] < frame[1] - 1e-6 or bb[2] > frame[2] + 1e-6 or bb[3] > frame[3] + 1e-6:
            issues.append(f"{type(p).__name__} ({o or 'unowned'}) falls outside the drawing frame")
    return sorted(set(issues))


_FILENAME_RE = re.compile(r"[A-Za-z0-9_./-]+\.(?:step|stp|dxf|svg|pdf|md|csv|json)\b", re.I)


def _upper_keep_filenames(text: str) -> str:
    """Uppercase note prose while preserving exact case of referenced CAD/doc filenames."""
    out: list[str] = []
    pos = 0
    for m in _FILENAME_RE.finditer(text):
        out.append(text[pos:m.start()].upper())
        out.append(m.group(0))
        pos = m.end()
    out.append(text[pos:].upper())
    return "".join(out)


_TOOL_RE = re.compile(r",?\s*(?:(?:from|with|using|by)\s+)?(?:an?\s+)?\d+(?:\.\d+)?\s*mm\s+"
                      r"(?:ball[- ]?nose|end ?mill|slot drill|drill|reamer|cutter|tool)\b", re.I)


def _without_tool(note: str) -> str:
    """A print states the requirement, not the tool ("R2 from a 4 mm ball nose" -> "R2"):
    the routing chooses the tool."""
    return _TOOL_RE.sub("", note).strip()


_ROOT_R = re.compile(r"^\s*(?:fin |slot |pocket )?(?:roots?|floors?|corners?)\s+R(\d+(?:\.\d+)?)\s*\.?\s*$", re.I)


def _radius_said(note: str, b: Builder) -> bool:
    """'Fin roots R2' when a slot or pocket callout already gives R2: the note would
    state the same radius twice."""
    m = _ROOT_R.match(note)
    if not m:
        return False
    r = float(m.group(1))
    for a in b.anns:
        if a.kind != "callout":
            continue
        txt = a.text()
        if not any(w in txt for w in ("SLOT", "POCKET", "CUTOUT", "RECESS")):
            continue
        for ln in a.lines:
            for i, p in enumerate(ln):
                if isinstance(p, Val) and abs(p.nominal - r) < 1e-6 and i > 0 and str(ln[i - 1]).endswith("R"):
                    return True
    return False


def _dimension_records(anns: list[Ann], lay: Layout, balloon_no: dict[str, int]) -> list[DrawingDimension]:
    """The drawing record's dimensions: one per characteristic a placed annotation carries."""
    dims: list[DrawingDimension] = []
    for a in anns:
        pl = lay.placed.get(a.id)
        if pl is None:
            continue
        text = a.text()
        w = getattr(a, "weld", None)
        if w:  # the symbol's triangle is drawn, not text: the record names what the sheet shows
            n = f"{w['count']}X " if w.get("count", 1) > 1 else ""
            text = f"{n}{w['size']} ◣ {w['length']} FILLET WELD SYMBOL" + (", BOTH SIDES" if w["both"] else ", ARROW SIDE")
        vname = a.view or "notes"
        ids = a.char_ids
        if ids:
            for cid in ids:
                dims.append(DrawingDimension(characteristic_id=cid, view=vname, text=text, balloon=balloon_no[cid]))
        else:
            dims.append(DrawingDimension(characteristic_id=None, view=vname, text=text, balloon=None))
    return dims


def _layout_linter(part: PartInput, b: Builder, note_anns: list[Ann], balloon_no: dict[str, int],
                   plan: InspectionPlan, geo: PartGeometry, record_views: list[str]):
    """lint(attempt, sheet_size): the drawing linter on a rendered attempt with the inputs
    the published sheet is linted with (plan, part requirements, drawing record, geometry),
    so a candidate's score is the score its sheet gets once written."""
    from mfgr.drawing_lint import lint_text

    def lint(at, size):
        # the record's fields the linter reads (the paths do not exist yet)
        rec = {"part_number": part.part_number, "revision": part.revision, "sheet": size, "views": record_views,
               "dimensions": [d.model_dump(mode="json")
                              for d in _dimension_records(b.anns + note_anns, at.layout, balloon_no)]}
        return lint_text(svg_text(at.sheet), plan=plan, meta=part, drawing=rec, geometry=geo)

    return lint


def _choose_layout(part: PartInput, sheet_size: str, views: dict[str, View], b: Builder,
                   notes: list[tuple[str, Ann | None]], balloon_no: dict[str, int], names: list[str], lint,
                   units: str | None = None, render_opts: dict | None = None):
    """MFGR_DRAWING_V2=choose: the sheet, scale and pictorial with the lowest lint score
    among the first layouts that meet the hard constraints (see choose.py)."""
    wf, hf = views["front"].size
    ht = views["top"].size[1] if "top" in names else 0.0
    wr = views["right"].size[0] if "right" in names else 0.0
    hb = views["bottom"].size[1] if "bottom" in names else 0.0
    wl = (views["left"].size[0] if "left" in names else 0.0) + (wf if "rear" in names else 0.0)
    gw, gh = 40 + (20 if wl else 0), 40 + (20 if hb else 0)  # the annotation bands between and around views

    def frames(size):
        W, H = SHEETS[size]
        return frame_rect(Sheet(W, H)), title_rect(Sheet(W, H))

    def prefits(size, s):
        fr, _ = frames(size)
        fw, fh = fr[2] - fr[0], fr[3] - fr[1]
        return (wl + wf + wr) * s <= fw - gw + 6 and (hb + hf + ht) * s <= fh - gh + 6

    def render(size, s, iso_max, iso_top):
        from mfgr.drawing_lint import read_svg
        from mfgr.drawing_lint.rules import largest_view_width_share, sheet_fill, view_share

        fr, tbr = frames(size)
        at = _render(part, size, views, b, notes, balloon_no, s, names, iso_max=iso_max, iso_top=iso_top,
                     render_opts=render_opts)
        at.overlaps, at.fits = _check_overlaps(at.sheet, fr, tbr), _check_fits(at.sheet, fr)
        # legibility and sheet use by the linter's own measures (LAY-12, LAY-07), so the
        # chooser and the checker cannot disagree
        sm = read_svg(svg_text(at.sheet))
        at.view_share, at.fill = view_share(sm), sheet_fill(sm)
        if v2("viewscale") or (render_opts or {}).get("enforce_view_scale"):
            at.view_width_share = largest_view_width_share(sm)
        return at

    # Consult scale.py's 40% view-width chooser to prioritize the recommended sheet first
    v_sizes = {vn: views[vn].size for vn in ("front", "top", "right") if vn in names and vn in views}
    cands = sheet_candidates(sheet_size, units=units)
    if v_sizes and (v2("viewscale") or (render_opts or {}).get("enforce_view_scale")):
        rec = recommend_sheet_and_scale(v_sizes, requested_sheet=sheet_size, units=units,
                                        allow_break=bool((render_opts or {}).get("allow_broken_view", True)))
        if rec.sheet_size in cands and cands[0] != rec.sheet_size:
            cands = [rec.sheet_size] + [sz for sz in cands if sz != rec.sheet_size]
    # sheet and scale together: every sheet in the unit series is a candidate at every standard scale
    return choose(cands, SCALES, prefits, render, lambda at, size: at.fits, lint)


def draft_drawing(part: PartInput, step_path: str, geo: PartGeometry, plan: InspectionPlan, out_dir: str,
                  sheet_size: str = "A3", notes: list[str] | None = None, options: dict | None = None) -> Drawing:
    """`notes`: the part's own notes (datums, finish requirements), printed after the
    general notes. `options` (mfgr.pipeline.drawing_options): ``title_extra`` [(label,
    value)] fields in an extra title-block row, ``watermark`` (a stamped copy of the sheet,
    ``<name>.draft.svg`` / ``.draft.pdf``, served until approval; the signed and released
    files stay clean) and ``metadata`` (neutral PDF creator / producer / author)."""
    opts = dict(options) if options is not None else None
    opts_d = opts or {}
    token = TITLE_EXTRA.set(list(opts_d.get("title_extra") or []))
    try:
        if step_path and os.path.isfile(step_path) and os.path.splitext(step_path)[1].lower() in (".step", ".stp"):
            from .kit import draft_kit_drawing, is_disconnected_kit

            if is_disconnected_kit(geo):
                return draft_kit_drawing(part, step_path, geo, plan, out_dir,
                                         sheet_size="A2" if sheet_size in ("A4", "A3") else sheet_size,
                                         notes=notes, options=opts_d)
        o = opts or {}
        args = (part, step_path, geo, plan, out_dir, sheet_size, notes, o.get("metadata"), o.get("watermark"),
                o.get("family"))
        dr = _draft_drawing(*args, opts=o)
        if o.get("family") == "routed_panel" and "right" not in dr.views and dr.svg_path:
            dr = _panel_with_end_view_if_better(dr, args, opts=o)
        return dr
    finally:
        TITLE_EXTRA.reset(token)


#: the edge note of a part that is not machined: a cut composite edge is sealed, a print has
#: its supports removed; "remove all burrs, break sharp edges" is a machined-metal note
FAMILY_EDGE_NOTE = {
    "routed_panel": "SEAL ALL CUT EDGES. NO DELAMINATION OR CRUSHED CORE AT THE EDGES.",
    "printed": "REMOVE ALL SUPPORT MATERIAL. NO LAYER SEPARATION OR VISIBLE VOIDS.",
    "moulded_shell": "TRIM EDGES CLEAN. NO FRAYED FIBRES, DRY SPOTS OR DELAMINATION.",
    "wound_tube": "TRIM EDGES CLEAN. NO FRAYED FIBRES, DRY SPOTS OR DELAMINATION.",
}
#: a routed solid laminate (a skin, a G10 plate) has no core to crush
SOLID_PANEL_EDGE_NOTE = "SEAL ALL CUT EDGES. NO DELAMINATION OR FRAYED FIBRES AT THE EDGES."
_CORE_WORDS = re.compile(r"sandwich|\bcore\b|foam|honeycomb", re.I)


def edge_note(family: str | None, part, geo) -> str | None:
    """The family's edge-condition note (in place of the burr note), None for a machined part."""
    if family == "routed_panel" and not (len(geo.members) > 1 or _CORE_WORDS.search(part.material or "")):
        return SOLID_PANEL_EDGE_NOTE
    if family == "printed" and getattr(part, "print_spec", None) is not None:
        sup = (part.print_spec.supports or "").strip().lower()
        if sup.startswith("none"):
            return "DEBURR CLEAN AND REMOVE BRIM (NO SUPPORTS REQUIRED). NO LAYER SEPARATION OR VISIBLE VOIDS."
    return FAMILY_EDGE_NOTE.get(family or "")


def stamped_path(path: str) -> str:
    """The watermarked review copy of a sheet file: ``x.svg`` -> ``x.draft.svg``."""
    root, ext = os.path.splitext(path)
    return root + ".draft" + ext


def _layout_score(dr: Drawing, plan: InspectionPlan, geo: PartGeometry) -> int:
    return score_findings(lint_file(dr.svg_path, plan=plan, drawing=dr, geometry=geo))


def _panel_with_end_view_if_better(dr: Drawing, args: tuple, opts: dict | None = None) -> Drawing:
    """A panel drawn without its end view that still misses a checker rule is drafted again
    with it (a short panel can fill the sheet better with the end view beside it); the
    better sheet by the checker's score stands, the panel layout on a tie."""
    import shutil
    import tempfile

    plan, geo, out_dir = args[3], args[2], args[4]
    first = _layout_score(dr, plan, geo)
    if first < 100:  # no major finding: the panel layout stands
        return dr
    with tempfile.TemporaryDirectory() as tmp:
        alt = _draft_drawing(*args[:4], tmp, *args[5:], keep_end_view=True, opts=opts)
        if not alt.svg_path or _layout_score(alt, plan, geo) >= first:
            return dr
        moved: dict[str, str] = {}
        copied_basenames: set[str] = set()
        for k in ("svg_path", "pdf_path", "dxf_path"):
            v = getattr(alt, k)
            if not v:
                continue
            dst = os.path.join(out_dir, os.path.basename(v))
            if os.path.isfile(v):
                shutil.copy2(v, dst)
                copied_basenames.add(os.path.basename(v))
            moved[k] = dst
            sv = stamped_path(v)
            if os.path.isfile(sv):
                sdst = os.path.join(out_dir, os.path.basename(sv))
                shutil.copy2(sv, sdst)
                copied_basenames.add(os.path.basename(sv))
        for sidecar in (f"{alt.part_number}_{alt.revision}_layout.json", "profile_2d.json"):
            sp_src = os.path.join(tmp, sidecar)
            if os.path.isfile(sp_src):
                shutil.copy2(sp_src, os.path.join(out_dir, sidecar))
                copied_basenames.add(sidecar)
        for p_base in (dr.svg_path, dr.pdf_path, dr.dxf_path):
            if not p_base:
                continue
            for p_ in (p_base, stamped_path(p_base)):
                if os.path.isfile(p_) and os.path.basename(p_) not in copied_basenames:
                    os.remove(p_)
        return alt.model_copy(update=moved)


def _draft_drawing(part: PartInput, step_path: str, geo: PartGeometry, plan: InspectionPlan, out_dir: str,
                   sheet_size: str = "A3", notes: list[str] | None = None, metadata: dict | None = None,
                   watermark: str | None = None, family: str | None = None, keep_end_view: bool = False,
                   opts: dict | None = None) -> Drawing:
    sopts = dict(opts or {})
    if family and "family" not in sopts:
        sopts["family"] = family
    if part.revisions and "revisions" not in sopts:
        sopts["revisions"] = list(part.revisions)
    if part.warp_direction and "warp_direction" not in sopts:
        sopts["warp_direction"] = part.warp_direction
    if part.general_tol_note and "general_tol_note" not in sopts:
        sopts["general_tol_note"] = part.general_tol_note
    if part.print_spec is not None and "print_spec" not in sopts:
        sopts["print_spec"] = part.print_spec
    part_notes = list(notes or [])
    os.makedirs(out_dir, exist_ok=True)
    reasons: list[str] = []
    drafting = _resolve_drafting(opts)
    # Determine unit system from explicit drafting / units / shop options; None preserves legacy defaults
    units: str | None = drafting["units"] if drafting is not None else None
    raw_ply_schedule = (opts or {}).get("ply_schedule") or getattr(part, "ply_schedule", None)
    raw_cure_cycle = (opts or {}).get("cure_cycle") or getattr(part, "cure_cycle", None)
    # Structured list[dict] ply schedules render as a COMPOSITE PLY SCHEDULE table on composite parts;
    # free-text string summaries (e.g. laminate/FDM/metal stock descriptions) go cleanly into Notes.
    ply_schedule = raw_ply_schedule if isinstance(raw_ply_schedule, list) else None
    cure_cycle = raw_cure_cycle if ply_schedule else None
    ply_summary_note: str | None = None
    cure_summary_note: str | None = None
    norm_notes = [" ".join(n.upper().split()) for n in part_notes]
    if isinstance(raw_ply_schedule, str) and raw_ply_schedule.strip():
        s_ply = raw_ply_schedule.strip()
        if s_ply.startswith("[") and _ply_schedule_rows(s_ply, raw_cure_cycle):
            ply_schedule = json.loads(s_ply)
            cure_cycle = raw_cure_cycle
        else:
            lbl = "LAYUP" if family in _COMPOSITE_FAMILIES else "PROCESS SPEC"
            has_print_settings = family == "printed" and any("PRINT SETTINGS" in n for n in norm_notes)
            norm_ply = " ".join(s_ply.upper().split())
            if not has_print_settings and not any(norm_ply in n for n in norm_notes):
                ply_summary_note = f"{lbl}: {s_ply}"
    if not ply_schedule and isinstance(raw_cure_cycle, str) and raw_cure_cycle.strip():
        s_cure = raw_cure_cycle.strip()
        norm_cure = " ".join(s_cure.upper().split())
        if not any("CURE" in n and norm_cure in n for n in norm_notes):
            cure_summary_note = f"CURE: {s_cure}"
    curved_surface = bool((opts or {}).get("curved_surface") or getattr(part, "curved_surface", False))
    shape, views, source_kind, extra_proj, orient = _project_source_views(part, step_path, geo, out_dir)
    # a turned part needs no top view: it repeats the front view
    names = ["front", "right"] if orient.family == "rotational" else ["front", "top", "right"]
    names += _extra_views(shape, geo, views, orient, names, project_fn=extra_proj)
    if not keep_end_view and panel_edge_view_redundant(views, names, geo, family):
        names.remove("right")
    _hide_back_blind(views, geo)
    required = names + ["iso"]
    views_ok = all(len(views[n].visible) > 0 for n in required)
    if not views_ok:
        reasons.append("a required view came out empty: " + ", ".join(n for n in required if not views[n].visible))

    if source_kind == "profile" and not any("DXF" in n.upper() or "SVG" in n.upper() or "CUT FILE" in n.upper() for n in part_notes):
        fn = os.path.basename(step_path) if step_path else "CUT FILE"
        part_notes.append(f"OUTLINE AND HOLES PER CUT FILE ({fn}).")

    b = Builder(geo, views, orient)
    b.process_family = family
    b.plan_chars = list(plan.characteristics)
    b.plan_datums = list(plan.datums or [])
    sp = plan_section(shape, geo, views, orient, names) if shape is not None else None
    if sp is not None and sp[2] in names:
        b.section_view = sp[0]  # its hidden internal edges will be visible cut edges
        b.section_depth = sp[1]
        if orient.family == "rotational":
            g = next((x for x in geo.features if x.kind == FeatureKind.slot and x.params.get("groove")), None)
            if g is not None:
                b.groove_detail = g.id  # a face groove is dimensioned in an enlarged detail
    # removed sections across a turned part (keyseat depth, across flats)
    # section letters never repeat a datum letter (or I, O, Q: Y14.3)
    taken = set("IOQ")
    if sp is not None and sp[2] in names:
        taken.add("A")
    for n in part_notes:
        m = re.match(r"^\s*datums?\s+([A-Z](?:\s*(?:,|and)\s*[A-Z])*)\s*=", n, re.I)
        if m:
            taken |= set(re.findall(r"[A-Z]", m.group(1)))
    taken |= {d.letter for d in plan.datums if d.letter}
    first = next((ch for ch in "ABCDEFGHJKLMNPRSTUVWXYZ" if ch not in taken), None)
    if first is None:
        removed = []
        if shape is not None:
            reasons.append("removed sections skipped: no free section letter available")
    else:
        removed = plan_removed_sections(shape, geo, views, orient, first, taken) if shape is not None else []
    for fid, sv, cut in removed:
        b.removed[fid] = sv
    for c in plan.characteristics:  # tapped holes the engineer named
        m = re.search(r"\bthread (M[\d.]+[xX][\d.]+(?:-\w+)?)(?: depth ([\d.]+))?", c.description)
        for fid in c.feature_ids or [c.feature_id]:  # every hole of a 4X pattern
            f = next((x for x in geo.features if x.id == fid), None)
            if m and f is not None and f.kind in HOLE_KINDS:
                b.threads[f.id] = m.group(1).upper()
                if m.group(2):
                    b.thread_depth[f.id] = float(m.group(2))
    b.build()
    for fid, sv, cut in removed:
        views[sv.name] = sv
        names.append(sv.name)
        views["front"].extra_cuts = getattr(views["front"], "extra_cuts", []) + [cut]

    if v2("bind"):  # drawing v2: by what each row measures, never by its value
        unbound, bind_reasons = bind_by_measure(b.anns, plan.characteristics, geo.features, datums=plan.datums,
                                                views=views, geo=geo)
    else:
        unbound, bind_reasons = bind(b.anns, plan.characteristics, geo.features, datums=plan.datums, views=views)
    # a feature's length that is the overall thickness shares the edge view's dimension (either binder)
    unbound = _onto_overall(unbound, [(a, v) for a in b.anns for v in a.values()], bind_reasons)
    reasons += bind_reasons
    # a hole held to an engineer's tight limits (a PEM press-in hole) is not a tap
    # drill even when its size matches one
    for a in b.anns:
        if a.kind != "callout":
            continue
        tight = any(c.confidence.estimates.get("source_engineer") and (c.plus + c.minus) <= 0.1
                    for v in a.values() for c in v.chars)
        if tight:
            a.lines = [ln for ln in a.lines if not (len(ln) == 1 and isinstance(ln[0], str)
                                                     and ln[0].startswith("(TAP DRILL"))]
    placed = engineer_dims(b, unbound, names)
    placed += weld_symbols(b, unbound, names)  # fillet welds as AWS A2.4 symbols on their joints
    placed_ids = {c.id for c in placed}
    placed += _angle_rows(b, unbound, skip_ids=placed_ids)
    placed_ids = {c.id for c in placed}
    unbound = [c for c in unbound if c.id not in placed_ids]
    # a feature whose size is a reference ("(40.7) X (26.4) POCKET", outline to the model)
    # is located by reference too: an uninspected ordinate to it reads as a requirement
    ref_feats = {fid for a in b.anns if a.kind == "callout" for v in a.values() if v.ref for fid in v.feature_ids}
    for o in b.anns:
        if o.kind != "ordinate" or o.char_ids or o.ref:
            continue
        fids = {fid for v in o.values() for fid in v.feature_ids}
        if fids and fids <= ref_feats:
            o.ref = True
    # an ordinate no plan row reads that lands on a step's centroid points at a
    # construction point, not an edge: a step is located by its own width from the faces
    # it opens onto (round 29: the gearbox recess's '(140.7)' pointed at nothing)
    steps = {f.id for f in geo.features if f.kind == FeatureKind.step}
    b.anns = [o for o in b.anns if not (o.kind == "ordinate" and not o.char_ids and not o.ref
                                        and (fids := {fid for v in o.values() for fid in v.feature_ids})
                                        and fids <= steps)]
    # a vertical dimension between two faces the ordinates already stand on goes to the
    # other side of the view: its extension lines would run through the ordinate values
    for a in b.anns:
        if a.kind != "linear" or a.orient != "v" or a.side != "left":
            continue
        ys = {round(o.datum, 3) for o in b.anns if o.kind == "ordinate" and o.view == a.view and o.axis == "y"}
        ys |= {round(o.p1[1], 3) for o in b.anns if o.kind == "ordinate" and o.view == a.view and o.axis == "y"}
        if round(a.p1[1], 3) in ys and round(a.p2[1], 3) in ys:
            a.side = "right"
    # geometric tolerances as feature control frames, datum notes as datum symbols
    g_placed, used_notes, g_reasons = apply_gdt(b, geo, unbound, part_notes, plan.characteristics,
                                                plan.datums)
    unbound = [c for c in unbound if c not in g_placed]
    part_notes = [n for n in part_notes if n not in used_notes]
    reasons += g_reasons
    # surface texture as symbols on the surfaces, the general one in the title block
    s_used, b.finish_text, s_reasons, _ = apply_surface(b, geo, plan.characteristics, part_notes, part.finish or "")
    part_notes = [n for n in part_notes if n not in s_used]
    reasons += s_reasons
    reasons += b.reasons
    # a full section through the main axis replaces the front view's lines (after the
    # annotations are built, so they keep the unsectioned geometry's positions)
    if sp is not None and sp[2] in names:
        try:
            sec_letter = "A"
            if family in ("printed", "routed_panel", "moulded_shell", "composite_shell"):
                used_d = {d.letter.strip().upper() for d in (plan.datums or []) if getattr(d, "letter", None)}
                for a in b.anns:
                    for ln in a.lines:
                        for tok in ln:
                            if getattr(tok, "letter", None):
                                used_d.add(str(tok.letter).strip().upper())
                if sec_letter in used_d:
                    sec_candidates = (
                        "E", "F", "G", "H", "J", "K", "M", "N", "B", "C", "D",
                        "A", "L", "P", "R", "S", "T", "U", "V", "W", "X", "Y", "Z",
                    )
                    sec_letter = next((cand for cand in sec_candidates if cand not in used_d), "")
            if not sec_letter:
                reasons.append("section view skipped: no free section letter available")
            else:
                apply_section(shape, views, orient, sp, letter=sec_letter)
        except Exception as e:  # pragma: no cover - reported, never silent
            reasons.append(f"section view failed: {e}")

    # On ASME Y14.41 CAD-controlled curved/lofted printed or moulded shells, suppress spurious
    # prismatic 'RECESS' callouts synthesized from lofted walls/cutout bevels (keep holes & overall dims)
    if getattr(part, "cad_controlled", False) and family in ("printed", "moulded_shell"):
        b.anns = [
            a for a in b.anns
            if not (a.kind == "callout" and any("RECESS" in ln for ln in a.text_lines()))
        ]

    if getattr(b, "groove_geom", None) is not None:
        # every datum letter, the plan's and the part's own notes' (before the datum notes
        # became symbols): a detail never reuses one
        _add_detail(views, names, b, list(notes or []) + [f"Datum {d.letter} =" for d in plan.datums if getattr(d, "letter", None)], sp)

    # over-dimensioning: a full chain plus the overall -> drop one unbound chain link,
    # or show the overall as reference.
    chain = [a for a in b.anns if a.omittable]
    # a link that is only the width of a chamfer is already given by the chamfer note
    cw = {
        round(float(w), 3)
        for f in geo.features
        if f.kind == FeatureKind.chamfer
        if (w := P(f.params, "width", "size")) is not None and float(w) > 0.0
    }
    by_chamfer = [a for a in chain if not a.char_ids and len(a.values()) == 1 and round(a.values()[0].nominal, 3) in cw]
    for a in by_chamfer:
        b.anns.remove(a)
    if by_chamfer:
        chain = []  # the chain now has gaps: the overall is not redundant
    if chain:
        free = [a for a in chain if not a.char_ids]
        if free:
            b.anns.remove(free[-1])
        else:
            for a in b.anns:
                if a.kind == "linear" and a.rank == 2 and a.view == chain[0].view and a.side == chain[0].side:
                    # every link is inspected: the overall becomes a reference dimension
                    # (still ballooned, as first-article practice allows)
                    a.ref = True

    # notes: general, feature notes, then characteristics that are notes by nature
    # the part's own edge-break requirement replaces the standard one (two values would conflict)
    own_break = any(re.search(r"\bbreak\b.*\bedges?\b", pn, re.I) for pn in part_notes)
    if drafting is not None:
        note1, note2, tb_tol_note = format_drafting_notes(drafting)
    else:
        note1 = "DIMENSIONS ARE IN MILLIMETERS. INTERPRET PER ASME Y14.5-2018."
        note2 = "\n".join(general_block_lines())
        tb_tol_note = None
    if sopts.get("general_tol_note"):
        note2 = str(sopts["general_tol_note"]).strip().upper()
    notes: list[tuple[str, Ann | None]] = [
        (note1, None),
        (note2, None),
        (edge_note(family, part, geo) or ("REMOVE ALL BURRS." if own_break else
         "REMOVE ALL BURRS. BREAK SHARP EDGES 0.1-0.3 UNLESS OTHERWISE SPECIFIED."), None),
    ]
    for pn in part_notes:
        if _radius_said(_without_tool(pn), b):
            continue
        notes.append((_upper_keep_filenames(_without_tool(pn)).rstrip(".") + ".", None))
    if ply_summary_note:
        notes.append((_upper_keep_filenames(ply_summary_note).rstrip(".") + ".", None))
    if cure_summary_note:
        notes.append((_upper_keep_filenames(cure_summary_note).rstrip(".") + ".", None))
    if (curved_surface or ply_schedule or family in _COMPOSITE_FAMILIES) and not has_model_basis(t for t, _ in notes):
        notes.append(("PROFILE PER 3D CAD MODEL.", None))
    if not part.material:
        notes.append(("MATERIAL NOT SPECIFIED - ENGINEER TO CONFIRM.", None))
        reasons.append("material is not specified")
    for a in b.anns:
        if a.kind == "note":
            notes.append((a.text(), a))
    note_anns = []
    by_text: dict[str, Ann] = {}
    review = getattr(b, "review_text", {})
    for c in unbound:
        if c.id in review or is_weld(c):
            # a draft position row, or a weld size with no joint to carry its symbol: a
            # flagged review note of its own, never a frame or a borrowed dimension
            if c.id in review:
                txt = review[c.id]
            else:
                lim = f"+{c.plus:g}/-{c.minus:g}" if c.minus else f"+{c.plus:g}/0"
                what = re.sub(rf"\s+{re.escape(num(c.nominal))}$", "", c.description.strip())  # no bare size
                what = re.sub(r"^F\d+(?:\.\.F\d+)?\s+", "", what)  # named, never by its internal id
                txt = (f"{what.upper()}, {lim} (WELD SYMBOL TO FOLLOW: THE WELD JOINTS ARE NOT IN "
                       "THE MODEL)")
                reasons.append(f"{c.id} '{c.description}': a weld size belongs in a weld symbol on its joint; "
                               "the geometry has no weld joints, so it is a flagged note")
            a = Ann(f"NC{c.id}", "note", None, [[txt]])
            a.extra_chars.append(c)
            note_anns.append(a)
            continue
        desc = c.description.upper()
        # a feature is named on the sheet, never by its internal id: identical
        # requirements on like features share one note ('2X ...')
        m = re.match(r"^(F\d+(?:\.\.F\d+)?)\s+", desc)
        if m:
            desc = desc[m.end():]
        if is_note_characteristic(c) and (c.plus or c.minus) and abs(c.nominal) > 1e-9:
            tol_part = format_note_tolerance(c.plus, c.minus, c.unit or units or "mm").upper()
            if desc.endswith(" (ESTIMATE)"):
                desc = f"{desc[:-len(' (ESTIMATE)')]}{tol_part} (ESTIMATE)"
            else:
                desc += tol_part
        # a geometric tolerance's zone is in its own words: no plus/minus suffix
        elif c.nominal > 0 and (c.plus or c.minus):
            # a size shown as a note still carries its nominal (and explicit plan limits, when
            # tighter than the general block) so ballooned note characteristics pass INS-07
            suf = tol_suffix(c.nominal, c.plus, c.minus, c.unit, "explicit" if c.requirement else "linear")
            vals = "|".join(re.escape(x) for x in (f"{c.nominal:.2f}", num(c.nominal)))
            pat = r"(?<![\d.])(" + vals + r")(?![\d.xX×])"
            if suf:
                desc, n = re.subn(pat, lambda mm: mm.group(1) + suf, desc, count=1)
                if not n:
                    desc += f" {num(c.nominal)}{suf}"
            elif not re.search(pat, desc):
                desc += f" {num(c.nominal)}"
        if m and desc in by_text:
            a = by_text[desc]
            a.extra_chars.append(c)
            n = len(a.extra_chars)
            a.lines = [[f"{n}X {desc}"]]
            continue
        a = Ann(f"NC{c.id}", "note", None, [[desc]])
        a.extra_chars.append(c)
        note_anns.append(a)
        if m:
            by_text[desc] = a
    for a in note_anns:
        notes.append((a.text(), a))
    for c in unbound:
        if not is_note_characteristic(c) and c.id not in review and not is_weld(c):
            reasons.append(f"{c.id} '{c.description}' ({c.nominal:g} {c.unit}) matches no dimension on the drawing; "
                           "shown as a note")

    clockwise_balloons = bool(
        opts is not None and (
            opts.get("balloon_order") == "clockwise"
            or (drafting is not None and opts.get("balloon_order") != "reading")
        )
    )
    balloon_no = number_balloons(b.anns + note_anns, plan, names, views=views, clockwise=clockwise_balloons)
    render_opts = {
        "date": (opts or {}).get("date"),
        "tol_note": tb_tol_note,
        "drawn_by": (opts or {}).get("drawn_by", ""),
        "checked_by": (opts or {}).get("checked_by", ""),
        "approved_by": (opts or {}).get("approved_by", ""),
        "ply_schedule": ply_schedule,
        "cure_cycle": cure_cycle,
        "revisions": sopts.get("revisions"),
        "warp_direction": sopts.get("warp_direction"),
        "family": sopts.get("family") or family,
        "print_spec": sopts.get("print_spec"),
        "iso_sheets_only": bool(sopts.get("iso_sheets_only", False)),
        "enforce_view_scale": bool((opts or {}).get("enforce_view_scale", False)),
        "allow_broken_view": bool((opts or {}).get("allow_broken_view", False)),
    }
    if render_opts["allow_broken_view"] and "front" in views:
        from .scale import apply_broken_view, detect_break_spans

        fv = views["front"]
        fw, fh = fv.size
        if fh > 1e-6 and (fw / fh) >= 6.0:
            v_sizes = {vn: views[vn].size for vn in ("front", "top", "right") if vn in names and vn in views}
            rec = recommend_sheet_and_scale(v_sizes, requested_sheet=sheet_size, units=units,
                                            allow_break=True, break_aspect_ratio=6.0)
            if rec.broken is not None:
                fcoords = [a.p1[0] for a in b.anns if a.view == "front" and a.kind in ("linear", "ordinate")]
                fcoords += [a.target[0] for a in b.anns if a.view == "front" and a.kind == "callout"]
                target_w = max(0.45 * rec.sheet_mm[0], rec.largest_view_width_mm)
                bspec = detect_break_spans(fv, axis="x", scale=rec.scale, target_drawn_length=target_w,
                                           feature_coords=fcoords)
                if bspec is not None:
                    bv = apply_broken_view(fv, bspec, scale=rec.scale)
                    bv.view._broken_view = bv
                    views["front"] = bv.view
                    for a in b.anns:
                        if a.view != "front":
                            continue
                        if a.kind == "linear":
                            a.p1 = (bv.map_coord(a.p1[0]), a.p1[1])
                            a.p2 = (bv.map_coord(a.p2[0]), a.p2[1])
                        elif a.kind == "ordinate":
                            a.p1 = (bv.map_coord(a.p1[0]), a.p1[1])
                            if a.axis == "x":
                                a.datum = bv.map_coord(a.datum)
                        elif a.kind == "callout":
                            a.target = (bv.map_coord(a.target[0]), a.target[1])
                    b.centerlines = [
                        (vn, (bv.map_coord(p[0]), p[1]), (bv.map_coord(q[0]), q[1])) if vn == "front" else (vn, p, q)
                        for vn, p, q in b.centerlines
                    ]
                    b.centermarks = [
                        (vn, bv.map_coord(cx), cy, r) if vn == "front" else (vn, cx, cy, r)
                        for vn, cx, cy, r in b.centermarks
                    ]

    best: Attempt | None = None
    best_score = None
    eff_units = units or ("mm" if sopts.get("iso_sheets_only") else None)
    fallback_sizes = sheet_fallback_sizes(sheet_size, eff_units)
    best_size = fallback_sizes[0]
    asked_size = fallback_sizes[0]  # the requested sheet; v1 may move up a size, choose starts from this one
    attempts = []
    # an A3 sheet that takes the part cleanly only below 1:1 goes up a size when the
    # bigger sheet allows a bigger scale. Metric shops stay on ISO A-series; imperial on ANSI.
    chosen = None
    choose_est: dict[str, float] = {}
    if True:  # v1: the sheet and scale by clash count and fill band
        clean: list = []  # (attempt, size, fill)
        for size in fallback_sizes:
            if size != asked_size and best is not None and best_score == 0 and best.scale >= 1.0 \
                    and clean and FILL_MIN <= clean[0][2] <= FILL_MAX:
                break
            W, H = SHEETS[size]
            fr = frame_rect(Sheet(W, H))
            tbr = title_rect(Sheet(W, H))
            wf, hf = views["front"].size
            _, ht = views["top"].size
            wr = views["right"].size[0] if "right" in names else 0.0
            ht = ht if "top" in names else 0.0
            hb = views["bottom"].size[1] if "bottom" in names else 0.0
            wl = views["left"].size[0] if "left" in names else 0.0
            wl += wf if "rear" in names else 0.0
            gw = 40 + (20 if wl else 0)
            gh = 40 + (20 if hb else 0)
            tried = 0
            for s in SCALES:
                # a rough pre-check (the render itself checks the fit): a few mm short of the
                # nominal gaps is still worth a try
                if (wl + wf + wr) * s > (fr[2] - fr[0]) - gw + 6 or (hb + hf + ht) * s > (fr[3] - fr[1]) - gh + 6:
                    continue
                # never shrink the part to a speck to dodge one clash: views must stay readable
                if tried and max((wl + wf + wr) * s / (fr[2] - fr[0]), (hb + hf + ht) * s / (fr[3] - fr[1])) < 0.18:
                    break
                tried += 1
                at = _render(part, size, views, b, notes, balloon_no, s, names, render_opts=render_opts)
                ov = _check_overlaps(at.sheet, fr, tbr)
                fits = _check_fits(at.sheet, fr)
                score = len(ov) + len(fits) + len(at.problems)
                at.overlaps, at.fits = ov, fits
                if score and any("notes" in p or "isometric" in p for p in at.problems):
                    # a crowded sheet: the pictorial at the top of its space, else a smaller one
                    # (it is only a reference), may free the room
                    for im, top in ((0.5, True), (0.2, False), (0.1, False)):
                        at3 = _render(part, size, views, b, notes, balloon_no, s, names, iso_max=im, iso_top=top,
                                      render_opts=render_opts)
                        ov3, fits3 = _check_overlaps(at3.sheet, fr, tbr), _check_fits(at3.sheet, fr)
                        sc3 = len(ov3) + len(fits3) + len(at3.problems)
                        if sc3 < score:
                            at, ov, fits, score = at3, ov3, fits3, sc3
                            at.overlaps, at.fits = ov, fits
                        if score == 0:
                            break
                fill = sheet_fill(at.sheet, fr, tbr) if score == 0 else None
                attempts.append({"sheet": size, "scale": s, "problems": at.problems, "overlaps": ov[:10],
                                 "fits": fits[:10], "fill": fill,
                                 "strained": list(getattr(at, "strained", []))})
                # near the floor too: a long notes block counts toward this fill, not the checker's
                if score == 0 and fill < FILL_MIN + 0.12:
                    at2 = _render(part, size, views, b, notes, balloon_no, s, names, iso_max=1.0,
                                  render_opts=render_opts)
                    ov2, fits2 = _check_overlaps(at2.sheet, fr, tbr), _check_fits(at2.sheet, fr)
                    if not (ov2 or fits2 or at2.problems):
                        f2 = sheet_fill(at2.sheet, fr, tbr)
                        if f2 > fill:
                            at, fill = at2, f2
                            at.overlaps, at.fits = ov2, fits2
                            attempts.append({"sheet": size, "scale": s, "iso": at.iso_scale, "problems": [],
                                             "overlaps": [], "fits": [], "fill": fill,
                                             "strained": list(getattr(at, "strained", []))})
                if score == 0:
                    clean.append((at, size, fill))
                better = best is None or score < best_score or (score == best_score and s > best.scale)
                if size != asked_size and best is not None and score == best_score:
                    better = s > best.scale  # the bigger sheet only for a bigger, readable scale
                if better:
                    best, best_score, best_size = at, score, size
                if score == 0:
                    break
        if clean:
            def rank(c):
                at_, size_, fill_ = c
                inband = FILL_MIN <= fill_ <= FILL_MAX
                off = 0.0 if inband else min(abs(fill_ - FILL_MIN), abs(fill_ - FILL_MAX))
                # out of the band: within 5% of it the larger scale wins (full size where the
                # sheet allows it)
                return (not inband, round(off / 0.05) if not inband else 0, -at_.scale, size_ != asked_size)
            best, best_size, _ = min(clean, key=rank)
            best_score = 0
    sheet_size = best_size
    W, H = SHEETS[sheet_size]
    fr = frame_rect(Sheet(W, H))
    tbr = title_rect(Sheet(W, H))
    if best is None:
        best = _render(part, sheet_size, views, b, notes, balloon_no, SCALES[-1], names, render_opts=render_opts)
        best.overlaps = _check_overlaps(best.sheet, fr, tbr)
        best.fits = _check_fits(best.sheet, fr)
    record_views = required if views_ok else [n for n in required if views[n].visible]
    choose_lint = None
    if v2("choose"):
        # MFGR_DRAWING_V2=choose: the linter picks among the top layouts, and only ever
        # replaces the v1 sheet with one it scores strictly better
        choose_lint = _layout_linter(part, b, note_anns, balloon_no, plan, geo, record_views)
        v1_score = score_findings(choose_lint(best, sheet_size))
        choose_est["choose:v1"] = float(v1_score)
        chosen, log = _choose_layout(part, asked_size, views, b, notes, balloon_no, names, choose_lint,
                                     units=eff_units, render_opts=render_opts)
        # each candidate's lint score in the record (-1: failed a hard constraint), so a CI
        # run shows why the winner won
        for e in log:
            k = f"choose:{e['sheet']}:{e['scale']:g}:iso{e['iso_max']:g}{':top' if e['iso_top'] else ''}"
            if e["iso_max"] == 0.0:
                k = f"choose:{e['sheet']}:{e['scale']:g}:prefit"
                choose_est[k] = -2.0  # not rendered: the views and bands exceed the frame
                continue
            if e["lint_score"] is not None:
                choose_est[k] = float(e["lint_score"])
            else:  # the hard constraint it failed: -5 views too small, -3 pictorial under half scale, -4 no room, -1 a fit
                hard = " ".join(e["hard"])
                choose_est[k] = -5.0 if "views span" in hard else -3.0 if "pictorial" in hard else -4.0 if "no room" in hard else -1.0
        # a tie goes to the chooser when it keeps the sheet size asked for and v1 moved off it
        if chosen is not None and (chosen.score < v1_score or (chosen.score == v1_score and chosen.size == asked_size
                                                               and sheet_size != asked_size)):
            best, sheet_size = chosen.attempt, chosen.size
            attempts = log
            W, H = SHEETS[sheet_size]
            fr = frame_rect(Sheet(W, H))
            tbr = title_rect(Sheet(W, H))
            choose_est["choose:score"] = float(chosen.score)
        else:
            choose_est["choose:score"] = float(v1_score)
    waivers: list[str] = []
    if choose_lint is not None and v2("choose") and v2("filldetail"):
        best, sheet_size, fr, tbr = _fill_with_detail(part, best, sheet_size, views, b, notes, balloon_no, names,
                                                      choose_lint, part_notes, plan, sp, choose_est, waivers,
                                                      sheet_opts=render_opts)
    with open(os.path.join(out_dir, f"{part.part_number}_{part.revision}_layout.json"), "w", encoding="utf-8") as fh:
        json.dump(attempts, fh, indent=1)

    sheet = best.sheet
    lay = best.layout
    base = os.path.join(out_dir, f"{part.part_number}_{part.revision}")
    svg, pdf, dxf = base + ".svg", base + ".pdf", base + ".dxf"
    pdf_meta = dict(metadata or {})
    if step_path and os.path.isfile(step_path):
        pdf_meta["source_sha256"] = hashlib.sha256(Path(step_path).read_bytes()).hexdigest()
    write_svg(sheet, svg)
    write_pdf(sheet, pdf, title=f"{part.part_number} rev {part.revision}", metadata=pdf_meta)
    for p_ in (stamped_path(svg), stamped_path(pdf)):
        if os.path.isfile(p_):
            os.remove(p_)  # a stale stamp from an earlier run never stands in for this sheet
    if watermark:
        write_svg(sheet, stamped_path(svg), watermark=watermark)
        write_pdf(sheet, stamped_path(pdf), title=f"{part.part_number} rev {part.revision}", metadata=pdf_meta,
                  watermark=watermark)
    write_dxf(sheet, dxf)

    # dimensions list
    dims = _dimension_records(b.anns + note_anns, lay, balloon_no)
    placed_ids = {d.characteristic_id for d in dims if d.characteristic_id}

    missing = [c.id for c in plan.characteristics if c.id not in placed_ids]
    if missing:
        reasons.append("characteristics not on the drawing: " + ", ".join(missing))
    all_dim = not missing and not any("matches no dimension" in r for r in reasons)

    # round trip: the DXF must reopen and carry every dimension text and balloon number
    out_ok = True
    try:
        dx = read_dxf_texts(dxf)
        dxf_texts = {t[1] for t in dx}
        balloons = set()
        for t in dx:
            if t[3] == "balloon":
                text = (t[1] or "").strip()
                lo, sep, hi = text.partition("-")
                if lo.isdigit() and ((not sep and not hi)
                                      or (sep and hi.isdigit() and int(lo) <= int(hi) <= int(lo) + 10000)):
                    hi_val = int(hi) if hi else int(lo)
                    balloons.update(str(n) for n in range(int(lo), hi_val + 1))
                elif text:
                    reasons.append(f"DXF has malformed balloon label '{text}'")
        for a in b.anns + note_anns:
            pl = lay.placed.get(a.id)
            if pl is None:
                continue
            for t in pl.texts:
                if "│" in t.s:  # a frame: one text per compartment
                    miss = [p.strip() for p in t.s.split("│")[1:-1] if p.strip() and p.strip() not in dxf_texts
                            and not all(ch in SYMBOLS or ch == " " for ch in p)]  # symbols are strokes
                    if miss:
                        out_ok = False
                        reasons.append(f"DXF is missing frame cell(s) {miss}")
                    continue
                if t.s.strip() and t.s not in dxf_texts:
                    out_ok = False
                    reasons.append(f"DXF is missing text '{t.s}'")
        for d in dims:
            if d.balloon is not None and str(d.balloon) not in balloons:
                out_ok = False
                reasons.append(f"DXF is missing balloon {d.balloon}")
        with open(pdf, "rb") as fh:
            data = fh.read()

        if not data.startswith(b"%PDF") or len(re.findall(rb"/Type\s*/Page\b", data)) != 1:
            out_ok = False
            reasons.append("PDF is not a single-page document")
    except Exception as e:  # pragma: no cover - reported, never silent
        out_ok = False
        reasons.append(f"output re-read failed: {e}")

    reasons += decimal_reasons(b.anns, set(lay.placed), model_basis=has_model_basis(t for t, _ in notes),
                               dxf_basis=has_dxf_basis(t for t, _ in notes))
    if v2("bind"):  # drawing v2: the sheet's invariants against the plan, as not-ready reasons
        from .invariants import check_ir

        reasons += check_ir(b.anns + note_anns, plan, dims, placed=set(lay.placed), geo=geo)
    no_overlaps = not best.overlaps and not any("overlap" in p or "no clear space" in p for p in best.problems)
    fits_sheet = not best.fits and not any("fit" in p or "no room" in p for p in best.problems)
    reasons += best.overlaps[:20] + best.fits[:20] + best.problems
    checks = {
        "all_characteristics_dimensioned": all_dim,
        "no_overlaps": no_overlaps,
        "fits_sheet": fits_sheet,
        "views_present": views_ok,
        "outputs_valid": out_ok,
        "geometry_matches_features": not any(
            "tap drill size" not in r and "dimensioned to hidden lines" not in r for r in b.reasons
        ),
    }
    ready = all(checks.values()) and not reasons
    n_bad = sum(1 for v in checks.values() if not v)
    score = 1.0 if ready else max(0.0, 0.9 - 0.15 * n_bad - 0.02 * len(reasons))
    # de-duplicate reasons, keep order
    seen = set()
    reasons = [r for r in reasons if not (r in seen or seen.add(r))]
    dwg = Drawing(part_number=part.part_number, revision=part.revision, sheet=sheet_size,
                  views=record_views, dimensions=dims, svg_path=svg, pdf_path=pdf, dxf_path=dxf, checks=checks,
                  waivers=waivers,
                  confidence=Confidence(score=round(score, 3), ready=ready, reasons=reasons,
                                        estimates={"scale": best.scale, "iso_scale": best.iso_scale,
                                                   **choose_est}))
    if choose_lint is not None:
        # the score choose acted on must be the written sheet's score, or the chooser and
        # the linter disagree and the choice means nothing
        final = score_findings(lint_file(svg, plan=plan, meta=part, drawing=dwg, geometry=geo))
        dwg.confidence.estimates["choose:relint"] = float(final)
        if final != choose_est.get("choose:score"):
            dwg.confidence.reasons.append(f"choose scored this sheet {choose_est.get('choose:score'):g} but the "
                                          f"written sheet lints at {final}: the chooser and the linter disagree")
    return dwg
