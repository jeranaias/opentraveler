"""Server-side checks on a shop. Each problem names the section, the row (its id or code)
and the field, so the Shop page can put the message on the cell.

Units: envelopes and stock sizes in mm, rates in $/h, times in minutes, density in g/cm3,
machinability as a ratio to 6061-T6 (1.0), lead time in days.
"""

from __future__ import annotations

import dataclasses
import logging
import math
import re
from typing import Any

from pydantic import BaseModel, ValidationError

from mfgr.model import (BUILTIN_WC_KINDS, DraftingProfile, Finish, Material, Process, ShopConfig, ShopTool,
                        WorkCenter)

from .store import SECTIONS

log = logging.getLogger(__name__)

CUTTING_KINDS = ("mill_3ax", "mill_5ax", "lathe")
MACHINING_WC_KINDS = ("mill_3ax", "mill_5ax", "lathe", "saw")
MACHINING_RULES = ("stock_prep", "mill_setup_per_axis", "five_axis_compound", "five_axis_consolidate",
                   "turn_rotational", "sheet_laser_brake")
CORE_DENSITY_WORDS = ("foam", "pvc", "core", "sandwich", "honeycomb", "balsa", "nomex", "divinycell",
                      "airex", "rohacell", "gfrp", "cfrp", "composite", "laminate", "eps", "xps", "syntactic")
_CORE_DENSITY_RE = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(re.escape(w) for w in (*CORE_DENSITY_WORDS, "cored")) + r")(?![a-z0-9])",
    re.I,
)
CORE_MIN_DENSITY_G_CM3 = 0.03
ROW_MODELS: dict[str, type[BaseModel]] = {"work_centers": WorkCenter, "materials": Material,
                                          "processes": Process, "finishes": Finish, "tools": ShopTool}
FIELD_NAMES = {"labor_rate_per_hr": "labor rate", "machine_rate_per_hr": "machine rate",
               "default_setup_min": "default setup", "max_envelope_mm": "envelope",
               "density_g_cm3": "density", "mrr_cm3_per_min_baseline": "baseline MRR"}


def _norm_code(s: str) -> str:
    return "".join(ch for ch in (s or "").upper() if ch.isalnum())


def P(section: str, row: str | None, field: str | None, message: str) -> dict:
    return {"section": section, "row": row, "field": field, "message": message}


def _pyd(section: str, row: str | None, e: ValidationError) -> list[dict]:
    out = []
    for err in e.errors():
        loc = [str(x) for x in err.get("loc", ())]
        out.append(P(section, row, ".".join(loc) or None, f"{'.'.join(loc) or 'row'}: {err.get('msg')}"))
    return out


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_section(section: str, value: Any) -> tuple[Any, list[dict]]:
    """``value`` (JSON from the page) -> the typed section, and the problems found
    parsing it (type errors, missing fields). Rows are parsed one by one so one bad row
    does not hide the rest."""
    if section not in SECTIONS:
        return None, [P(section, None, None, f"unknown section {section!r}; sections: {', '.join(SECTIONS)}")]
    if section == "general":
        if not isinstance(value, dict):
            return None, [P(section, None, None, "general is an object {name, rules}")]
        name = value.get("name")
        rules = value.get("rules", [])
        probs = []
        if not isinstance(name, str) or not name.strip():
            probs.append(P(section, None, "name", "the shop needs a name"))
        if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
            probs.append(P(section, None, "rules", "rules is a list of rule ids"))
        return ({"name": (name or "").strip(), "rules": list(rules or [])} if not probs else None), probs
    if section == "drafting":
        try:
            return DraftingProfile.model_validate(value), []
        except ValidationError as e:
            return None, _pyd(section, None, e)
    if not isinstance(value, list):
        return None, [P(section, None, None, f"{section} is a list of rows")]
    model, key = ROW_MODELS[section], SECTIONS[section][1]
    rows, probs = [], []
    for i, raw in enumerate(value):
        rid = str(raw.get(key) or f"row {i + 1}") if isinstance(raw, dict) else f"row {i + 1}"
        if section == "work_centers" and isinstance(raw, dict) and isinstance(raw.get("max_envelope_mm"), list):
            raw = {**raw, "max_envelope_mm": tuple(raw["max_envelope_mm"])}
        try:
            rows.append(model.model_validate(raw))
        except ValidationError as e:
            probs.extend(_pyd(section, rid, e))
    return rows, probs


def with_section(shop: ShopConfig, section: str, typed: Any) -> ShopConfig:
    attr, _ = SECTIONS[section]
    if attr is None:
        return shop.model_copy(update={"name": typed["name"], "rules": typed["rules"]})
    return shop.model_copy(update={attr: typed})


# ---------------------------------------------------------------- semantic checks

def _dupes(section: str, field: str, ids: list[str]) -> list[dict]:
    seen, out = set(), []
    for i in ids:
        if not i.strip():
            out.append(P(section, i, field, f"{field} is empty"))
        elif i in seen:
            out.append(P(section, i, field, f"duplicate {field} {i!r}"))
        seen.add(i)
    return out


def _wc_data_fields(wc_data_cls: Any) -> dict[str, Any]:
    if dataclasses.is_dataclass(wc_data_cls):
        return {f.name: f.type for f in dataclasses.fields(wc_data_cls)}
    raw_fields = getattr(wc_data_cls, "__dataclass_fields__", None)
    if isinstance(raw_fields, dict) and raw_fields:
        return {k: getattr(v, "type", Any) for k, v in raw_fields.items()}
    model_fields = getattr(wc_data_cls, "model_fields", None)
    if isinstance(model_fields, dict) and model_fields:
        return {k: getattr(v, "annotation", Any) for k, v in model_fields.items()}
    ann = getattr(wc_data_cls, "__annotations__", None)
    if isinstance(ann, dict) and ann:
        return dict(ann)
    return {}


def _live_kinds(shop: ShopConfig) -> tuple[set[str], list[dict]]:
    probs: list[dict] = []
    try:
        from mfgr.families import all_kind_ids

        return set(all_kind_ids(shop)), probs
    except ImportError as exc:
        log.warning("mfgr.families import failed during shop validation: %s", exc)
        probs.append(P("work_centers", None, "kind", f"family kind registry unavailable ({exc})"))
        fallback = set(BUILTIN_WC_KINDS) | {k.id for k in (shop.work_center_kinds or ())}
        return fallback, probs


def _live_cutting_kinds(all_kinds: set[str], shop_mod: Any) -> set[str]:
    if shop_mod is not None:
        wc_data_map = getattr(shop_mod, "WORK_CENTER_DATA", None)
        demo_fn = getattr(shop_mod, "demo_shop", None)
        if isinstance(wc_data_map, dict) and callable(demo_fn):
            try:
                demo = demo_fn()
                derived = {
                    wc.kind for wc in demo.work_centers
                    if wc.id in wc_data_map and (getattr(wc_data_map[wc.id], "spindle_kw", 0) or 0) > 0
                }
                if derived:
                    return derived & all_kinds
            except Exception as exc:  # noqa: BLE001 - fall back to registry tuple if demo_shop fails
                log.warning("live cutting-kind derivation failed: %s", exc)
    return set(CUTTING_KINDS) & all_kinds


def _work_centers(shop: ShopConfig) -> list[dict]:
    S = "work_centers"
    out = _dupes(S, "id", [w.id for w in shop.work_centers])
    kinds, kind_probs = _live_kinds(shop)
    out.extend(kind_probs)
    known: dict[str, Any] = {}
    shop_mod: Any = None
    try:
        import mfgr.routing.shop as _routing_shop

        shop_mod = _routing_shop
        wc_data_cls = getattr(_routing_shop, "WorkCenterData", None)
        if wc_data_cls is not None:
            known = _wc_data_fields(wc_data_cls)
    except ImportError as exc:
        log.warning("mfgr.routing.shop import failed during work-center validation: %s", exc)
        out.append(P(S, None, "physics", f"WorkCenterData unavailable ({exc})"))
    else:
        if not known:
            out.append(P(S, None, "physics", "WorkCenterData schema unavailable; physics field allowlist skipped"))
    cutting_kinds = _live_cutting_kinds(kinds, shop_mod)
    procs = {p.id for p in shop.processes}
    by_proc: dict[str, set[str]] = {}
    for w in shop.work_centers:
        r = w.id
        if not w.name.strip():
            out.append(P(S, r, "name", "name is empty"))
        if w.kind not in kinds:
            out.append(P(S, r, "kind", f"kind '{w.kind}' is not a built-in kind or one declared in "
                                      "work_center_kinds"))
        if len(w.max_envelope_mm) != 3 or any(not _num(v) or v <= 0 for v in w.max_envelope_mm):
            out.append(P(S, r, "max_envelope_mm", "envelope X, Y, Z must each be > 0 mm"))
        for f in ("labor_rate_per_hr", "machine_rate_per_hr"):
            v = getattr(w, f)
            if not _num(v) or v < 0 or (v == 0 and w.kind != "outside"):
                out.append(P(S, r, f, f"{FIELD_NAMES[f]} must be > 0 $/h"
                             + (" (0 only for an outside work center)" if v == 0 else "")))
            elif v > 2000:
                out.append(P(S, r, f, f"{FIELD_NAMES[f]} {v:g} $/h is not plausible; rates are per hour"))
        if not _num(w.default_setup_min) or w.default_setup_min < 0:
            out.append(P(S, r, "default_setup_min", "default setup must be >= 0 min"))
        elif w.default_setup_min > 24 * 60:
            out.append(P(S, r, "default_setup_min", "default setup is in minutes; over a day is not plausible"))
        phys = w.physics or {}
        for k, v in phys.items():
            if known and k not in known:
                out.append(P(S, r, f"physics.{k}", f"{k} is not a time-model field"))
            elif k == "max_sheet_mm":
                if not isinstance(v, dict) or any(not _num(x) or x < 0 for x in v.values()):
                    out.append(P(S, r, "physics.max_sheet_mm", "max sheet thickness per group must be >= 0 mm"))
            elif known and "bool" in str(known[k]):
                if not isinstance(v, bool):
                    out.append(P(S, r, f"physics.{k}", f"{k} is yes or no"))
            elif v is not None and (not _num(v) or v < 0):
                out.append(P(S, r, f"physics.{k}", f"{k} must be a number >= 0"))
        if w.kind in cutting_kinds and not (_num(phys.get("spindle_kw")) and phys["spindle_kw"] > 0):
            out.append(P(S, r, "physics.spindle_kw", "a cutting machine needs its spindle power (kW > 0): "
                                                    "the time model limits roughing by it"))
        if _num(phys.get("mrr_factor")) and phys["mrr_factor"] == 0:
            out.append(P(S, r, "physics.mrr_factor", "rigidity factor must be > 0"))
        oh = phys.get("overhead_rate_per_hr")
        if w.rates_include_overhead and _num(oh) and oh > 0:
            out.append(P(S, r, "physics.overhead_rate_per_hr",
                         "the rates include overhead: clear the overhead rate or untick 'rates include overhead'"))
        if w.axes is not None and not (2 <= w.axes <= 9):
            out.append(P(S, r, "axes", "axes is 2 to 9"))
        if procs and w.process_id not in procs:
            out.append(P(S, r, "process_id", f"process {w.process_id!r} is not in the process list"))
        by_proc.setdefault(w.process_id, set()).add(w.kind)
    for proc, pkinds in by_proc.items():
        if len(pkinds) > 1:
            out.append(P("processes", proc, "id", f"process {proc!r} is run by work centers of different kinds "
                                                  f"({', '.join(sorted(pkinds))}); give each kind its own process"))
    return out


def _materials(shop: ShopConfig) -> list[dict]:
    S = "materials"
    out = _dupes(S, "code", [m.code for m in shop.materials])
    cutting_data: dict[str, Any] = {}
    try:
        from mfgr.routing.shop import CUTTING_DATA

        cutting_data = CUTTING_DATA
    except ImportError as exc:
        log.warning("mfgr.routing.shop.CUTTING_DATA import failed during material validation: %s", exc)
        out.append(P(S, None, "cutting_class", f"cutting-data registry unavailable ({exc})"))
    owner: dict[str, str] = {}
    for m in shop.materials:
        for t in [m.code, m.name, *m.aliases]:
            n = _norm_code(t)
            if n and n in owner and owner[n] != m.code:
                out.append(P(S, m.code, "aliases", f"{t!r} also names {owner[n]}; a name must point at one material"))
            owner.setdefault(n, m.code)
    for m in shop.materials:
        r = m.code
        if not m.name.strip():
            out.append(P(S, r, "name", "name is empty"))
        mat_text = f"{m.code} {m.name} {' '.join(m.aliases)}"
        is_core = m.is_cored or bool(_CORE_DENSITY_RE.search(mat_text))
        min_d = CORE_MIN_DENSITY_G_CM3 if is_core else 0.5
        if not _num(m.density_g_cm3) or not (min_d <= m.density_g_cm3 <= 25):
            rng = f"{min_d:g}-25"
            out.append(P(S, r, "density_g_cm3", f"density {m.density_g_cm3} g/cm3 is not plausible ({rng}); "
                                                "is it in lb/in3 or kg/m3?"))
        if not _num(m.machinability) or m.machinability <= 0:
            out.append(P(S, r, "machinability", "machinability must be > 0 (1.0 = 6061-T6)"))
        elif m.machinability > 5:
            out.append(P(S, r, "machinability", f"machinability {m.machinability} is a ratio to 6061-T6 (1.0), "
                                                "not a percent"))
        if not _num(m.mrr_cm3_per_min_baseline) or m.mrr_cm3_per_min_baseline <= 0:
            out.append(P(S, r, "mrr_cm3_per_min_baseline", "baseline MRR must be > 0 cm3/min"))
        if any(not a.strip() for a in m.aliases):
            out.append(P(S, r, "aliases", "an alias is empty"))
        if m.cutting_class and cutting_data and m.cutting_class not in cutting_data:
            out.append(P(S, r, "cutting_class", f"cutting-data class {m.cutting_class!r} is not one of "
                                                + ", ".join(cutting_data)))
        forms = [f.form.value for f in m.forms]
        if len(forms) != len(set(forms)):
            out.append(P(S, r, "forms", "each stock form once; list its sizes together"))
        for f in m.forms:
            if any(not _num(s) or s <= 0 for s in f.sizes_mm):
                out.append(P(S, r, "forms", f"{f.form.value} sizes must be > 0 mm"))
    return out


def _processes(shop: ShopConfig) -> list[dict]:
    S = "processes"
    out = _dupes(S, "id", [p.id for p in shop.processes])
    out += [P(S, p.id, "name", "name is empty") for p in shop.processes if not p.name.strip()]
    return out


def _finishes(shop: ShopConfig) -> list[dict]:
    from .match import words

    S = "finishes"
    out = _dupes(S, "id", [f.id for f in shop.finishes])
    wcs = {w.id for w in shop.work_centers}
    kw_owner: dict[str, str] = {}
    for f in shop.finishes:
        r = f.id
        if not f.name.strip():
            out.append(P(S, r, "name", "name is empty"))
        if f.work_center_id not in wcs:
            out.append(P(S, r, "work_center_id", f"work center {f.work_center_id!r} is not in the shop"))
        for k in [f.name, *f.keywords]:
            w = words(k)
            if not w:
                if k is not f.name:
                    out.append(P(S, r, "keywords", "a keyword is empty"))
                continue
            if w in kw_owner and kw_owner[w] != f.id:
                out.append(P(S, r, "keywords", f"{k!r} also routes to {kw_owner[w]}"))
            kw_owner.setdefault(w, f.id)
        for fld in ("lead_days", "unit_cost", "minimum_cost"):
            v = getattr(f, fld)
            if v is not None and (not _num(v) or v < 0):
                out.append(P(S, r, fld, f"{fld.replace('_', ' ')} must be >= 0"))
        if f.lead_days is not None and f.lead_days > 365:
            out.append(P(S, r, "lead_days", "lead time is in days; over a year is not plausible"))
    return out


SIZED_TOOL_KINDS = ("drill", "tap", "cbore", "em")  # the planner keys these by diameter


def _tools(shop: ShopConfig) -> list[dict]:
    S = "tools"
    out = _dupes(S, "id", [t.id for t in shop.tools])
    seen: dict[tuple, str] = {}
    for t in shop.tools:
        d = t.diameter_mm
        if d is not None and (not _num(d) or d <= 0):
            out.append(P(S, t.id, "diameter_mm", "diameter must be > 0 mm"))
        if t.kind in SIZED_TOOL_KINDS and d is None:
            out.append(P(S, t.id, "diameter_mm", f"a {t.kind} needs its diameter (the planner picks it by size)"))
        if t.carbon_item is not None and not t.carbon_item.strip():
            out.append(P(S, t.id, "carbon_item", "the Carbon tool item is empty; clear it or name the item"))
        k = (t.kind, round(d, 2) if t.kind in SIZED_TOOL_KINDS and _num(d) else None)
        if k in seen and seen[k] != t.id:
            out.append(P(S, t.id, "kind", f"same tool as {seen[k]}; the release would not know which to use"))
        seen.setdefault(k, t.id)
    return out


def _drafting(shop: ShopConfig) -> list[dict]:
    S = "drafting"
    d = shop.drafting
    if d is None:
        return []
    out = []
    for name in ("linear", "edges", "angles"):
        steps = getattr(d, name)
        if name == "linear" and not steps:
            out.append(P(S, None, name, "the linear table needs at least one row"))
        last = 0.0
        for i, s in enumerate(steps):
            if not _num(s.plus_minus) or s.plus_minus <= 0:
                out.append(P(S, None, f"{name}[{i}]", f"row {i + 1}: +/- must be > 0"))
            if s.up_to_mm is None:
                if i != len(steps) - 1:
                    out.append(P(S, None, f"{name}[{i}]", f"row {i + 1}: only the last row is open-ended"))
            elif not _num(s.up_to_mm) or s.up_to_mm <= last:
                out.append(P(S, None, f"{name}[{i}]", f"row {i + 1}: sizes must increase ({s.up_to_mm} after {last:g})"))
            else:
                last = s.up_to_mm
        if steps and steps[-1].up_to_mm is not None:
            out.append(P(S, None, name, f"{name}: the last row must cover every larger size (leave 'up to' empty)"))
    if not _num(d.bend_deg) or d.bend_deg <= 0:
        out.append(P(S, None, "bend_deg", "formed angle tolerance must be > 0 deg"))
    if any(not n.strip() for n in d.notes):
        out.append(P(S, None, "notes", "a note is empty"))
    return out


def _live_machining_rules() -> set[str]:
    try:
        from mfgr.routing.shop import demo_shop

        demo_rules = set(demo_shop().rules)
        return set(MACHINING_RULES) & demo_rules if demo_rules else set(MACHINING_RULES)
    except Exception as exc:  # noqa: BLE001 - fall back to static tuple if demo_shop unavailable
        log.warning("live machining rules lookup failed: %s", exc)
        return set(MACHINING_RULES)


def _rules_consistency(shop: ShopConfig) -> list[dict]:
    """Warn when machining work centers exist in the shop while shop.rules omits every
    machining rule (otherwise machined parts silently receive inspect/pack only)."""
    if not shop.rules:
        return []
    all_kinds, _ = _live_kinds(shop)
    machining_wc_kinds = set(MACHINING_WC_KINDS) & all_kinds
    mach_wcs = [w.id for w in shop.work_centers if w.kind in machining_wc_kinds]
    if not mach_wcs:
        return []
    if set(shop.rules) & _live_machining_rules():
        return []
    return [P("general", None, "rules",
              f"shop has machining work center(s) ({', '.join(sorted(mach_wcs))}) but shop.rules omits all "
              "machining rules (e.g. stock_prep, mill_setup_per_axis, turn_rotational): machined parts will "
              "receive no machining operations until machining rules are enabled")]


def problems(shop: ShopConfig) -> list[dict]:
    """Every semantic problem in the shop (types are checked by the model)."""
    out = []
    if not shop.name.strip():
        out.append(P("general", None, "name", "the shop needs a name"))
    out += (_rules_consistency(shop) + _work_centers(shop) + _materials(shop)
            + _processes(shop) + _finishes(shop) + _tools(shop) + _drafting(shop))
    return out
