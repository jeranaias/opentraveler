"""Which shop row a flag, question or release warning is about, and the fix.

A *fix* is ``{section, row, action, field, label, href, prefill}``:

* ``section``: work_centers | materials | processes | finishes | drafting | time_history
* ``row``: the row id (work center id, material code, finish id), None for a new row
* ``action``: "add" (a new row, ``prefill`` holds what is known), "edit" (``field`` to set)
  or "import" (time history)
* ``href``: the Shop page link, ``#/shop/<section>?row=<id>`` or ``?add=<prefill json>``

``annotate(view, draft, shop)`` puts ``shop_fix`` on each flag of an API draft view
(questions from their text, lines from their reasons) and adds ``shop_findings``: shop
setup gaps that do not block approval but would make the Carbon release incomplete
(unmapped Carbon item, overhead not set, stock form or size the shop does not keep).
"""

from __future__ import annotations

import json
import math
import re
from urllib.parse import quote

from mfgr.model import Draft, ShopConfig

LABELS = {"work_centers": "work centers", "materials": "materials", "processes": "processes",
          "finishes": "finishes", "drafting": "drafting profile", "time_history": "time history"}


def href(section: str, row: str | None = None, prefill: dict | None = None, field: str | None = None) -> str:
    q = []
    if prefill is not None:
        q.append("add=" + quote(json.dumps(prefill, separators=(",", ":")), safe=""))
    elif row is not None:
        q.append("row=" + quote(row, safe=""))
    if field:
        q.append("field=" + quote(field, safe=""))
    return f"#/shop/{section}" + ("?" + "&".join(q) if q else "")


def fix(section: str, action: str, label: str, row: str | None = None, field: str | None = None,
        prefill: dict | None = None) -> dict:
    return {"section": section, "row": row, "action": action, "field": field, "label": label,
            "href": href(section, row, prefill if action == "add" else None, field), "prefill": prefill}


def material_prefill(text: str) -> dict:
    """A new material row for a name prints use: the library's data when the demo
    library knows it, else the code from the text and the name as its alias."""
    from mfgr.routing.shop import CUTTING_DATA, demo_shop, resolve_material

    lib = resolve_material(text, demo_shop())
    if lib is not None:
        cd = CUTTING_DATA.get(lib.code)
        aliases = list(dict.fromkeys([*(cd.aliases if cd else ()), text.strip()]))
        aliases = [a for a in aliases if a.upper() != lib.code.upper()]
        return {**lib.model_dump(mode="json"), "aliases": aliases, "cutting_class": lib.code if cd else None}
    code = re.sub(r"\s+", "-", text.strip().upper())
    return {"code": code, "name": text.strip(), "aliases": [] if code == text.strip() else [text.strip()]}


def _wc(shop: ShopConfig | None, wc_id: str | None):
    return next((w for w in (shop.work_centers if shop else []) if w.id == wc_id), None)


def _finish_for_wc(shop: ShopConfig | None, wc_id: str | None):
    return next((f for f in (shop.finishes if shop else []) if f.work_center_id == wc_id), None)


def _by_kind(shop: ShopConfig | None, kind: str):
    return next((w for w in (shop.work_centers if shop else []) if w.kind == kind), None)


def fix_for(text: str, shop: ShopConfig | None, wc_id: str | None = None) -> dict | None:
    """The shop fix for one question, reason or release warning; None when the text is
    not about the shop. ``wc_id``: the work center of the flagged line, if any."""
    t = text.strip()
    m = re.search(r"material ['\"]?(.+?)['\"]? is not in the shop material list", t, re.I)
    if m:
        name = m.group(1)
        pre = material_prefill(name)
        return fix("materials", "add", f"Add {pre['code']} to the shop's materials", prefill=pre)
    m = re.search(r"material (\S+) is not mapped to a Carbon Material item", t, re.I)
    if m:
        return fix("materials", "edit", f"Map {m.group(1)} to its Carbon item", row=m.group(1), field="carbon_item")
    m = re.search(r"Finish '(.+?)' is not a process this shop routes", t)
    if m:
        tok = m.group(1).strip()
        osp = [w for w in (shop.work_centers if shop else []) if w.kind == "outside"]
        pre = {"id": re.sub(r"[^a-z0-9]+", "_", tok.lower()).strip("_"), "name": tok[:1].upper() + tok[1:],
               "keywords": [tok.lower()], "work_center_id": osp[0].id if osp else ""}
        return fix("finishes", "add", f"Add '{tok}' to the shop's finishes", prefill=pre)
    m = re.search(r"No outside-processing work center for ([^.:]+)", t)
    if m:
        what = m.group(1).strip()
        slug = re.sub(r"[^A-Z0-9]+", "", what.upper())[:6] or "NEW"
        pre = {"id": f"OSP-{slug}", "name": f"Outside: {what}", "kind": "outside", "process_id": f"PRC-OSP-{slug}",
               "process_name": f"{what[:1].upper() + what[1:]} (outside)", "max_envelope_mm": [2400, 1200, 1200],
               "labor_rate_per_hr": 0, "machine_rate_per_hr": 0, "default_setup_min": 0}
        return fix("work_centers", "add", f"Add an outside work center for {what}", prefill=pre)
    m = re.search(r"No work center for ([^:]+):", t)
    if m:
        k = re.search(r"of kind '([a-z0-9_]+)'", t)
        pre = {"kind": k.group(1)} if k else {}
        return fix("work_centers", "add", f"Add a work center for {m.group(1).strip()}", prefill=pre)
    if re.search(r"cannot be laser cut here|over the laser limit", t):
        w = _by_kind(shop, "laser")
        return fix("work_centers", "edit", f"Check the laser limits of {w.id if w else 'the laser'}",
                   row=w.id if w else None, field="physics.max_sheet_mm")
    if "does not fit the saw" in t:
        w = _by_kind(shop, "saw")
        return fix("work_centers", "edit", f"Check the saw envelope of {w.id if w else 'the saw'}",
                   row=w.id if w else None, field="max_envelope_mm")
    if re.search(r"outside processing: supplier, price and lead time|no supplier process mapped|lead time is not set"
                 r"|^purchasing: choose the supplier|^purchasing: the shop's .+ finish has no", t):
        wid = wc_id
        if wid is None:
            mm = re.search(r"\b(OSP-[A-Z0-9-]+)", t)
            wid = mm.group(1) if mm else None
        f = _finish_for_wc(shop, wid)
        if f is not None:
            return fix("finishes", "edit", f"Set supplier, lead time and cost for {f.name}", row=f.id, field="supplier")
        if wid:
            pre = {"id": wid.lower().replace("osp-", ""), "name": (_wc(shop, wid).name if _wc(shop, wid) else wid),
                   "keywords": [], "work_center_id": wid}
            return fix("finishes", "add", f"Add the outside terms for {wid}", prefill=pre)
        return None
    # per line (older drafts) or the draft-level "No shop history: ..." confirmation (flag policy)
    if re.search(r"no history for this work center|history rows at this work center|no shop history", t, re.I):
        label = f"Import time history for {wc_id}" if wc_id else "Import the shop's time history"
        return fix("time_history", "import", label, row=wc_id)
    if "standard data is off by" in t and wc_id:
        return fix("work_centers", "edit", f"Review the time standards of {wc_id}", row=wc_id,
                   field="default_setup_min")
    m = re.search(r"work center (\S+) has no overhead rate", t)
    if m:
        return fix("work_centers", "edit", f"Set the overhead of {m.group(1)}", row=m.group(1),
                   field="physics.overhead_rate_per_hr")
    return None


def _forms_finding(mat_code: str, label: str, message: str) -> dict:
    return {"message": message, "fix": fix("materials", "edit", label, row=mat_code, field="forms")}


def findings(d: Draft, shop: ShopConfig | None, carbon: bool) -> list[dict]:
    """Shop setup gaps for this draft that do not block approval. ``carbon``: a real
    Carbon backend is configured (mapping gaps matter only then)."""
    if shop is None:
        return []
    from mfgr.routing.shop import resolve_material

    out: list[dict] = []
    mat = resolve_material(d.part.material, shop)
    if mat is not None:
        need = d.geometry.stock.value
        if mat.forms:
            form = next((f for f in mat.forms if f.form.value == need), None)
            if form is None:
                msg = (f"{mat.code} is not stocked as {need.replace('_', ' ')} "
                       f"(the shop keeps {', '.join(f.form.value.replace('_', ' ') for f in mat.forms)})")
                out.append({"message": msg, "fix": fix("materials", "edit", f"Add {need.replace('_', ' ')} stock "
                                                        f"to {mat.code}", row=mat.code, field="forms")})
            elif form.sizes_mm:
                raw_dims = getattr(d.geometry, "stock_size_mm", None) or []
                try:
                    dims = sorted(float(x) for x in raw_dims)
                except (TypeError, ValueError):
                    dims = []
                size: float | None = None
                if not dims or any(not math.isfinite(x) for x in dims):
                    out.append(_forms_finding(
                        mat.code, f"Check stock sizes for {mat.code}",
                        f"stock size for {mat.code} {need.replace('_', ' ')} is missing or invalid",
                    ))
                elif need in ("plate", "sheet", "bar_rect"):
                    size = dims[0]
                elif need in ("bar_round", "tube"):
                    if len(dims) < 2:
                        out.append(_forms_finding(
                            mat.code, f"Check stock sizes for {mat.code}",
                            f"incomplete {mat.code} {need.replace('_', ' ')} stock dimensions "
                            f"(expected at least 2 dimensions, got {len(dims)})",
                        ))
                    else:
                        size = dims[1]
                else:
                    out.append(_forms_finding(
                        mat.code, f"Check stock form for {mat.code}",
                        f"unsupported stock form {need!r} for {mat.code}",
                    ))
                if size is not None and not any(s >= size - 1e-6 for s in form.sizes_mm):
                    msg = (f"no {mat.code} {need.replace('_', ' ')} stock of {size:g} mm or more "
                           f"(the shop keeps {', '.join(f'{s:g}' for s in sorted(form.sizes_mm))} mm)")
                    out.append(_forms_finding(mat.code, f"Add a stock size to {mat.code}", msg))
        if carbon and not mat.carbon_item:
            from mfgr.carbon.mapping import load_mapping

            try:
                mapped = load_mapping().materials.get(mat.code)
            except Exception:  # noqa: BLE001 - a broken mapping file is reported by the release
                mapped = None
            if not mapped:
                out.append({"message": f"stock line: material {mat.code} is not mapped to a Carbon Material item",
                            "fix": fix("materials", "edit", f"Map {mat.code} to its Carbon item", row=mat.code,
                                       field="carbon_item")})
    if carbon:
        used = []
        for o in d.routing.operations:
            if o.work_center_id not in used:
                used.append(o.work_center_id)
        for wid in used:
            w = _wc(shop, wid)
            if w is None or w.kind == "outside" or w.rates_include_overhead:
                continue
            if (w.physics or {}).get("overhead_rate_per_hr") is None:
                out.append({"message": f"work center {wid} has no overhead rate (Carbon gets 0)",
                            "fix": fix("work_centers", "edit", f"Set the overhead of {wid}", row=wid,
                                       field="physics.overhead_rate_per_hr")})
    return out


def annotate(view: dict, d: Draft, shop: ShopConfig | None, carbon: bool = False) -> dict:
    """Add ``shop_fix`` to each flag of an API draft view and ``shop_findings`` to the view."""
    ops = {o.seq: o for o in d.routing.operations}
    for f in view.get("flags") or []:
        wid = ops[f["seq"]].work_center_id if f.get("seq") in ops else None
        fixes = []
        for text in [f.get("label", "")] if f.get("kind") == "question" else list(f.get("reasons") or []):
            fx = fix_for(text, shop, wid)
            if fx is not None and fx["href"] not in {x["href"] for x in fixes}:
                fixes.append({**fx, "reason": text})
        if fixes:
            f["shop_fix"] = fixes[0]
            f["shop_fixes"] = fixes
    view["shop_findings"] = findings(d, shop, carbon)
    return view


def draft_fixes(view: dict) -> list[dict]:
    """Every shop fix an annotated view points at (flags and findings)."""
    out = [x for f in view.get("flags") or [] for x in f.get("shop_fixes") or []]
    out += [x["fix"] for x in view.get("shop_findings") or []]
    return out


def touches(fx: dict, section: str, rows: set[str]) -> bool:
    """Does a save of ``section`` that changed ``rows`` address this fix?"""
    if fx["section"] != section:
        return False
    return fx["action"] == "add" or fx.get("row") is None or fx["row"] in rows
