"""The shop's work centers and materials as the ``mfgr.shopio`` CSV sheets, and back.

Export writes the columns ``mfgr.shopio.shop_csv`` reads, plus the shop-file columns
(work centers: axes, rates_include_overhead, carbon_id; materials: aliases,
cutting_class, forms, carbon_item), and the cutting tools (id, name, kind, diameter_mm,
carbon_item). Import parses with ``mfgr.shopio`` (same checks, same
line-numbered problems) and keeps, for a row whose id already exists, every field the
sheet does not carry (time-model data outside the CSV columns, Carbon ids), so an
export -> import round trip changes nothing.

    forms column:   plate:6;10;12|bar_round:20;25   (form:sizes in mm)
    aliases column: 6061;6061-T651;AL 6061
"""

from __future__ import annotations

import csv
import io
import math

from pydantic import ValidationError

from mfgr.model import Material, ShopConfig, ShopTool, StockForm, WorkCenter
from mfgr.shopio.shop_csv import PHYSICS_KEYS, _rows, parse_materials, parse_work_centers

WC_COLS = ["id", "name", "kind", "process_id", "process_name", "env_x_mm", "env_y_mm", "env_z_mm",
           "labor_rate_per_hr", "machine_rate_per_hr", "default_setup_min", *PHYSICS_KEYS,
           "axes", "rates_include_overhead", "carbon_id"]
MAT_COLS = ["code", "name", "density_g_cm3", "machinability", "mrr_cm3_per_min_baseline", "aliases",
            "cutting_class", "forms", "carbon_item"]
TOOL_COLS = ["id", "name", "kind", "diameter_mm", "carbon_item"]
SHEETS = ("work_centers", "materials", "tools")
_SHEET_KEY = {"work_centers": "id", "materials": "code", "tools": "id"}


def _g(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        s = repr(v)  # shortest text that reads back as the same float
        return s[:-2] if s.endswith(".0") else s
    return str(v)


def _csv(cols: list[str], rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({c: _g(r.get(c)) for c in cols})
    return buf.getvalue()


def forms_text(forms: list[StockForm]) -> str:
    return "|".join(f"{f.form.value}:" + ";".join(f"{s:g}" for s in f.sizes_mm) for f in forms)


def parse_forms(text: str) -> list[StockForm]:
    out = []
    for part in (text or "").split("|"):
        part = part.strip()
        if not part:
            continue
        form, _, sizes = part.partition(":")
        out.append(StockForm(form=form.strip(), sizes_mm=[float(s) for s in sizes.split(";") if s.strip()]))
    return out


def export_csv(shop: ShopConfig, sheet: str) -> str:
    if sheet == "work_centers":
        rows = []
        for w in shop.work_centers:
            phys = w.physics or {}
            rows.append({"id": w.id, "name": w.name, "kind": w.kind, "process_id": w.process_id,
                         "process_name": w.process_name, "env_x_mm": w.max_envelope_mm[0],
                         "env_y_mm": w.max_envelope_mm[1], "env_z_mm": w.max_envelope_mm[2],
                         "labor_rate_per_hr": w.labor_rate_per_hr, "machine_rate_per_hr": w.machine_rate_per_hr,
                         "default_setup_min": w.default_setup_min, **{k: phys.get(k) for k in PHYSICS_KEYS},
                         "axes": w.axes, "rates_include_overhead": w.rates_include_overhead,
                         "carbon_id": w.carbon_id})
        return _csv(WC_COLS, rows)
    if sheet == "materials":
        return _csv(MAT_COLS, [{"code": m.code, "name": m.name, "density_g_cm3": m.density_g_cm3,
                                "machinability": m.machinability,
                                "mrr_cm3_per_min_baseline": m.mrr_cm3_per_min_baseline,
                                "aliases": ";".join(m.aliases), "cutting_class": m.cutting_class,
                                "forms": forms_text(m.forms), "carbon_item": m.carbon_item}
                               for m in shop.materials])
    if sheet == "tools":
        return _csv(TOOL_COLS, [t.model_dump(mode="json") for t in shop.tools])
    raise KeyError(sheet)


def _parse_tools(raw: list[dict]) -> tuple[list[ShopTool], list[str]]:
    rows: list[ShopTool] = []
    probs: list[str] = []
    for i, r in enumerate(raw, start=2):  # line 1 is the header
        vals = {c: (r.get(c) or "").strip() for c in TOOL_COLS}
        try:
            dia = float(vals["diameter_mm"]) if vals["diameter_mm"] else None
        except ValueError:
            probs.append(f"line {i}: diameter_mm {vals['diameter_mm']!r} is not a number")
            continue
        if dia is not None and not math.isfinite(dia):
            probs.append(f"line {i}: diameter_mm {vals['diameter_mm']!r} is not a number")
            continue
        try:
            rows.append(ShopTool(id=vals["id"], name=vals["name"], kind=vals["kind"], diameter_mm=dia,
                                 carbon_item=vals["carbon_item"] or None))
        except ValidationError as e:
            probs.append(f"line {i}: " + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()))
    return rows, probs


def _yes(v: str) -> bool:
    return v.strip().lower() in ("1", "yes", "true", "y", "x")


def _safe_rows(text: str) -> tuple[list[dict[str, str]], list[str]]:
    """Parse CSV text once, turning csv/validation/row-shape errors into line-numbered problems."""
    try:
        return _rows(io.StringIO(text)), []
    except (csv.Error, ValueError, ValidationError) as e:
        return [], [f"line 1: {e}"]
    except AttributeError as e:
        # shop_csv._rows calls .strip() on DictReader values; extra columns produce list under key None
        if "'list' object has no attribute 'strip'" in str(e):
            return [], ["line 1: malformed CSV row (more fields than header columns)"]
        raise


def import_csv(shop: ShopConfig, sheet: str, text: str, mode: str = "merge") -> tuple[list, list[str]]:
    """-> (the section's new rows, problems). ``mode``: "merge" updates and adds rows and
    keeps the others; "replace" makes the sheet the whole section."""
    if sheet not in SHEETS:
        return [], [f"sheet is {' or '.join(SHEETS)}"]
    if mode not in ("merge", "replace"):
        return [], [f"mode is merge or replace, not {mode!r}"]
    if text is None:
        text = ""
    elif not isinstance(text, str):
        return [], ["line 1: csv text must be a string"]
    raw, parse_probs = _safe_rows(text)
    if parse_probs:
        return [], parse_probs
    if sheet == "work_centers":
        try:
            parsed, probs = parse_work_centers(io.StringIO(text))
        except (csv.Error, ValueError, ValidationError) as e:
            return [], [f"line 1: {e}"]
        old = {w.id: w for w in shop.work_centers}
        extra = {r.get("id", ""): r for r in raw}
        rows: list[WorkCenter] = []
        for w in parsed:
            prev, r = old.get(w.id), extra.get(w.id, {})
            upd: dict = {"physics": {**((prev.physics or {}) if prev else {}), **(w.physics or {})} or None}
            for f in ("axes", "carbon_id"):
                v = r.get(f, "")
                if v:
                    try:
                        upd[f] = int(float(v)) if f == "axes" else v
                    except (ValueError, OverflowError):
                        probs.append(f"{w.id}: {f} {v!r} is not a whole number")
                elif prev is not None:
                    upd[f] = getattr(prev, f)
            if r.get("rates_include_overhead", ""):
                upd["rates_include_overhead"] = _yes(r["rates_include_overhead"])
            elif prev is not None:
                upd["rates_include_overhead"] = prev.rates_include_overhead
            rows.append(w.model_copy(update=upd))
    elif sheet == "materials":
        try:
            parsed, probs = parse_materials(io.StringIO(text))
        except (csv.Error, ValueError, ValidationError) as e:
            return [], [f"line 1: {e}"]
        old = {m.code: m for m in shop.materials}
        extra = {r.get("code", ""): r for r in raw}
        rows: list[Material] = []  # type: ignore[no-redef]
        for m in parsed:
            prev, r = old.get(m.code), extra.get(m.code, {})
            upd = {}
            upd["aliases"] = ([a.strip() for a in r["aliases"].split(";") if a.strip()] if "aliases" in r
                              else list(prev.aliases) if prev else [])
            for f in ("cutting_class", "carbon_item"):
                upd[f] = (r.get(f) or None) if f in r else (getattr(prev, f) if prev else None)
            if "forms" in r:
                try:
                    upd["forms"] = parse_forms(r["forms"])
                except (ValueError, TypeError) as e:
                    probs.append(f"{m.code}: forms {r['forms']!r} is not form:size;size|form:size ({e})")
            elif prev is not None:
                upd["forms"] = list(prev.forms)
            rows.append(m.model_copy(update=upd))
    else:
        parsed, probs = _parse_tools(raw)
        rows = parsed  # type: ignore[assignment]  # every column is on the sheet
    if not parsed and not probs:
        probs.append("the sheet has no rows")
    if mode == "merge":
        key = _SHEET_KEY[sheet]
        new = {getattr(r, key): r for r in rows}
        cur = getattr(shop, sheet)
        merged = [new.pop(getattr(r, key), r) for r in cur]
        rows = merged + list(new.values())
    return rows, probs
