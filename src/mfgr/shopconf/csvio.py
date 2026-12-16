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
import re

from pydantic import ValidationError

from mfgr.model import Material, ShopConfig, ShopTool, StockForm, WorkCenter
from mfgr.routing.shop import WorkCenterData
from mfgr.shopio.shop_csv import PHYSICS_KEYS, _rows, _rows_with_lines, parse_materials, parse_work_centers

_SHOP_CSV_ROWS = _rows
_NON_CSV_PHYSICS_KEYS = frozenset(WorkCenterData.__dataclass_fields__) - frozenset(PHYSICS_KEYS)
_AXES_RE = re.compile(r"^[0-9]+$")
_TRUE_BOOL_TOKENS = frozenset(("1", "yes", "true", "y", "x"))
_FALSE_BOOL_TOKENS = frozenset(("0", "no", "false", "n"))
_CLEAR_SENTINEL = "<clear>"

WC_COLS = ["id", "name", "kind", "process_id", "process_name", "env_x_mm", "env_y_mm", "env_z_mm",
           "labor_rate_per_hr", "machine_rate_per_hr", "default_setup_min", *PHYSICS_KEYS,
           "axes", "rates_include_overhead", "carbon_id"]
MAT_COLS = ["code", "name", "density_g_cm3", "machinability", "mrr_cm3_per_min_baseline", "aliases",
            "cutting_class", "forms", "carbon_item"]
TOOL_COLS = list(ShopTool.model_fields)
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
    return "|".join(f"{f.form.value}:" + ";".join(_g(float(s)) for s in f.sizes_mm) for f in forms)


def parse_forms(text: str) -> list[StockForm]:
    out = []
    for part in (text or "").split("|"):
        part = part.strip()
        if not part:
            continue
        form, _, sizes = part.partition(":")
        parsed_sizes: list[float] = []
        for s in sizes.split(";"):
            s = s.strip()
            if not s:
                continue
            val = float(s)
            if not math.isfinite(val) or val <= 0:
                raise ValueError(f"stock size {s!r} must be a finite number > 0")
            parsed_sizes.append(val)
        out.append(StockForm(form=form.strip(), sizes_mm=parsed_sizes))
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


def _parse_tools(raw: list[tuple[dict[str, str], int]] | list[dict[str, str]]) -> tuple[list[ShopTool], list[str]]:
    rows: list[ShopTool] = []
    probs: list[str] = []
    items = (
        raw if (raw and isinstance(raw[0], tuple))
        else [(r, i) for i, r in enumerate(raw, start=2)]  # line 1 is the header
    )
    for r, i in items:
        vals = {c: (r.get(c) or "").strip() for c in TOOL_COLS}
        data: dict = {}
        bad_field = False
        for c in TOOL_COLS:
            raw_v = vals[c]
            if c == "diameter_mm":
                if not raw_v or raw_v == _CLEAR_SENTINEL:
                    data[c] = None
                    continue
                try:
                    dia = float(raw_v)
                except ValueError:
                    probs.append(f"line {i}: diameter_mm {raw_v!r} is not a number")
                    bad_field = True
                    break
                if not math.isfinite(dia):
                    probs.append(f"line {i}: diameter_mm {raw_v!r} is not a number")
                    bad_field = True
                    break
                data[c] = dia
            elif c == "name":
                data[c] = raw_v
            elif c in ("id", "kind"):
                data[c] = raw_v
            else:
                data[c] = None if (not raw_v or raw_v == _CLEAR_SENTINEL) else raw_v
        if bad_field:
            continue
        try:
            rows.append(ShopTool.model_validate(data))
        except ValidationError as e:
            probs.append(f"line {i}: " + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()))
    return rows, probs


def _parse_yes_token(v: str) -> bool | None:
    tok = (v or "").strip().lower()
    if tok in _TRUE_BOOL_TOKENS:
        return True
    if tok in _FALSE_BOOL_TOKENS:
        return False
    return None


def _yes(v: str) -> bool:
    return _parse_yes_token(v) is True


def _normalize_raw_row(r: dict) -> dict[str, str]:
    return {(str(k) if k is not None else "").strip().lower(): (v.strip() if isinstance(v, str) else str(v or "").strip())
            for k, v in r.items()}


def _build_raw_lookup(
    raw_items: list[tuple[dict[str, str], int]], key_col: str
) -> tuple[dict[str, tuple[dict[str, str], int]], dict[str, list[tuple[dict[str, str], int]]]]:
    exact: dict[str, tuple[dict[str, str], int]] = {}
    folded: dict[str, list[tuple[dict[str, str], int]]] = {}
    for raw_row, line_no in raw_items:
        norm_row = _normalize_raw_row(raw_row)
        k = (norm_row.get(key_col) or "").strip()
        if not k:
            continue
        exact.setdefault(k, (norm_row, line_no))
        folded.setdefault(k.casefold(), []).append((norm_row, line_no))
    return exact, folded


def _lookup_raw_row(
    row_id: str,
    exact: dict[str, tuple[dict[str, str], int]],
    folded: dict[str, list[tuple[dict[str, str], int]]],
) -> tuple[dict[str, str], int] | None:
    norm_id = row_id.strip()
    if norm_id in exact:
        return exact[norm_id]
    hits = folded.get(norm_id.casefold())
    if hits and len(hits) == 1:
        return hits[0]
    return None


def _safe_rows(text: str) -> tuple[list[tuple[dict[str, str], int]], list[str]]:
    """Parse CSV text once, turning csv/validation/row-shape errors into line-numbered problems."""
    try:
        if _rows is _SHOP_CSV_ROWS:
            return _rows_with_lines(io.StringIO(text)), []
        return [(r, idx) for idx, r in enumerate(_rows(io.StringIO(text)), start=2)], []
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
    raw_items, parse_probs = _safe_rows(text)
    if parse_probs:
        return [], parse_probs
    if sheet == "work_centers":
        try:
            parsed, probs = parse_work_centers(io.StringIO(text))
        except (csv.Error, ValueError, ValidationError) as e:
            return [], [f"line 1: {e}"]
        old = {w.id: w for w in shop.work_centers}
        exact, folded = _build_raw_lookup(raw_items, "id")
        rows: list[WorkCenter] = []
        for idx, w in enumerate(parsed, start=2):
            prev = old.get(w.id)
            found = _lookup_raw_row(w.id, exact, folded)
            if found is None:
                probs.append(f"line {idx}: {w.id}: could not match raw CSV row for work center {w.id!r}")
                r, line_no = {}, idx
            else:
                r, line_no = found
            if mode == "replace":
                base_phys = (
                    {k: v for k, v in (prev.physics or {}).items() if k in _NON_CSV_PHYSICS_KEYS}
                    if prev is not None else {}
                )
            else:
                base_phys = dict(prev.physics or {}) if prev is not None else {}
            upd: dict = {"physics": {**base_phys, **(w.physics or {})} or None}
            axes_raw = r.get("axes", "")
            if axes_raw:
                if axes_raw == _CLEAR_SENTINEL:
                    upd["axes"] = None
                elif _AXES_RE.fullmatch(axes_raw):
                    upd["axes"] = int(axes_raw)
                else:
                    probs.append(f"line {line_no}: {w.id}: axes {axes_raw!r} is not a whole number")
            elif prev is not None:
                upd["axes"] = prev.axes
            cid_raw = r.get("carbon_id", "")
            if cid_raw:
                upd["carbon_id"] = None if cid_raw == _CLEAR_SENTINEL else cid_raw
            elif prev is not None:
                upd["carbon_id"] = prev.carbon_id
            overhead_raw = r.get("rates_include_overhead", "")
            if overhead_raw:
                parsed_yes = _parse_yes_token(overhead_raw)
                if parsed_yes is None:
                    probs.append(f"line {line_no}: {w.id}: rates_include_overhead {overhead_raw!r} is not a recognized boolean")
                    if prev is not None:
                        upd["rates_include_overhead"] = prev.rates_include_overhead
                else:
                    upd["rates_include_overhead"] = parsed_yes
            elif prev is not None:
                upd["rates_include_overhead"] = prev.rates_include_overhead
            if prev is not None:
                upd.setdefault("facility", prev.facility)
                upd.setdefault("cure_batch_capacity", prev.cure_batch_capacity)
            rows.append(w.model_copy(update=upd))
    elif sheet == "materials":
        try:
            parsed, probs = parse_materials(io.StringIO(text))
        except (csv.Error, ValueError, ValidationError) as e:
            return [], [f"line 1: {e}"]
        old = {m.code: m for m in shop.materials}
        exact, folded = _build_raw_lookup(raw_items, "code")
        rows: list[Material] = []  # type: ignore[no-redef]
        for idx, m in enumerate(parsed, start=2):
            prev = old.get(m.code)
            found = _lookup_raw_row(m.code, exact, folded)
            if found is None:
                probs.append(f"line {idx}: {m.code}: could not match raw CSV row for material {m.code!r}")
                r, line_no = {}, idx
            else:
                r, line_no = found
            upd = {}
            upd["aliases"] = ([a.strip() for a in r["aliases"].split(";") if a.strip()] if "aliases" in r
                              else list(prev.aliases) if prev else [])
            for f in ("cutting_class", "carbon_item"):
                v = r.get(f, "")
                if v == _CLEAR_SENTINEL:
                    upd[f] = None
                elif v:
                    upd[f] = v
                elif prev is not None:
                    upd[f] = getattr(prev, f)
            if "forms" in r:
                try:
                    upd["forms"] = parse_forms(r["forms"])
                except (ValueError, TypeError) as e:
                    probs.append(f"line {line_no}: {m.code}: forms {r['forms']!r} is not form:size;size|form:size ({e})")
            elif prev is not None:
                upd["forms"] = list(prev.forms)
            if prev is not None:
                upd.setdefault("stock_price_per_kg", prev.stock_price_per_kg)
                upd.setdefault("stock_price_per_m2", prev.stock_price_per_m2)
                upd.setdefault("is_cored", prev.is_cored)
            rows.append(m.model_copy(update=upd))
    else:
        parsed, probs = _parse_tools(raw_items)
        old_tools = {t.id: t for t in shop.tools}
        exact, folded = _build_raw_lookup(raw_items, "id")
        rows = []
        for idx, t in enumerate(parsed, start=2):
            prev = old_tools.get(t.id)
            found = _lookup_raw_row(t.id, exact, folded)
            r = found[0] if found is not None else {}
            if prev is not None and mode == "merge":
                upd_t: dict = {}
                for col in TOOL_COLS:
                    if col in ("id", "kind"):
                        continue
                    v = r.get(col, "")
                    if not v and v != _CLEAR_SENTINEL and getattr(t, col) != getattr(prev, col):
                        upd_t[col] = getattr(prev, col)
                if upd_t:
                    t = t.model_copy(update=upd_t)
            rows.append(t)  # type: ignore[assignment]
    if not parsed and not probs:
        probs.append("the sheet has no rows")
    if mode == "merge":
        key = _SHEET_KEY[sheet]
        new = {getattr(r, key): r for r in rows}
        cur = getattr(shop, sheet)
        merged = [new.pop(getattr(r, key), r) for r in cur]
        rows = merged + list(new.values())
    return rows, probs
