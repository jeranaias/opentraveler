"""Quote sheet from a draft: cost per part at several quantities, from the
routing times, shop work-center rates, material stock rates and bought-item
unit prices. Numbers come from code only.

Per operation and quantity q:
    setup cost  = setup_min / 60 * (labor rate + machine rate)
    run cost    = q * (run_min / 60 * labor rate + machine_min / 60 * machine rate)
    per part    = (setup cost + run cost) / q

For bought items, ``part.unit_cost`` (when set) supplies the unit purchase price
and extended line total (``unit_cost * quantity``). For make items, shop
``Material.stock_price_per_kg`` or ``Material.stock_price_per_m2`` (when set)
prices the raw material and adds it to the total line cost. Outside processing
has no time in the routing and remains a blank line for purchasing. Every line
keeps its currency, pricing basis and confidence flag.

    quote_rows(draft, shop, quantities=(1, 5, 25, 100)) -> list[dict]
    write_quote_csv(draft, shop, path, quantities=...)
"""

from __future__ import annotations

import csv
import math
from pathlib import Path

from mfgr.model import Draft, Material, ShopConfig, StockKind

from ._common import (
    batch_count,
    effective_family,
    is_batch_cure,
    is_outside,
    lookup_material,
    shop_currency,
)

DEFAULT_QTYS = (1, 5, 25, 100)
DEFAULT_SCRAP_FACTOR = 1.15


def _valid_price(val: object) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v < 0.0:
        return None
    return v


def _safe_nonneg(val: object) -> float:
    v = _valid_price(val)
    return 0.0 if v is None else v


def _stock_volume_cm3(d: Draft) -> float:
    dims = [max(0.0, float(x)) for x in d.geometry.stock_size_mm]
    if len(dims) != 3 or any(not math.isfinite(x) or x <= 0.0 for x in dims):
        return 0.0
    if d.geometry.stock == StockKind.bar_round:
        a, b, c = sorted(dims, reverse=True)
        if abs(b - c) <= 0.05 * max(b, 1.0):
            return math.pi * (b / 2.0) ** 2 * a / 1000.0
    return (dims[0] * dims[1] * dims[2]) / 1000.0


def _blank_area_m2(d: Draft, fam: str) -> float:
    if fam in ("moulded_shell", "wound_tube", "cored_control_surface") and d.geometry.surface_area_mm2 > 0:
        area = d.geometry.surface_area_mm2 / 2e6
        if math.isfinite(area) and area > 0.0:
            return area
    dims = sorted((max(0.0, float(x)) for x in d.geometry.stock_size_mm), reverse=True)
    if len(dims) >= 2 and dims[0] > 0.0 and dims[1] > 0.0:
        area = (dims[0] * dims[1]) / 1e6
        if math.isfinite(area) and area > 0.0:
            return area
    if d.geometry.surface_area_mm2 > 0:
        area = d.geometry.surface_area_mm2 / 2e6
        if math.isfinite(area) and area > 0.0:
            return area
    return 0.0


def _make_material_cost(d: Draft, mat: Material | None, fam: str, currency: str) -> tuple[float | None, str]:
    """Compute per-part material cost for a make item from shop material stock rates."""
    if mat is None:
        return None, ""
    per_kg = _valid_price(getattr(mat, "stock_price_per_kg", None))
    per_m2 = _valid_price(getattr(mat, "stock_price_per_m2", None))
    if per_kg is None and per_m2 is None:
        return None, ""

    prefer_area = (
        fam in ("routed_panel", "sheet_metal", "moulded_shell", "wound_tube", "cored_control_surface")
        or d.geometry.stock == StockKind.sheet
        or d.geometry.is_sheet_metal
    )
    order = ("m2", "kg") if prefer_area else ("kg", "m2")

    for mode in order:
        if mode == "m2" and per_m2 is not None:
            area_m2 = _blank_area_m2(d, fam)
            if area_m2 > 0.0:
                cost = max(0.0, area_m2 * per_m2)
                return cost, f"material priced: {area_m2:.4f} m2 @ {currency} {per_m2:.2f}/m2"
        if mode == "kg" and per_kg is not None:
            scrap = _valid_price(getattr(mat, "scrap_factor", None))
            scrap = scrap if (scrap is not None and scrap >= 1.0) else DEFAULT_SCRAP_FACTOR
            dens = _safe_nonneg(mat.density_g_cm3)
            mass_kg = 0.0
            if fam in ("printed", "moulded_shell", "wound_tube", "cored_control_surface"):
                part_kg = _valid_price(d.part.mass_kg)
                if part_kg is None or part_kg <= 0.0:
                    vol_cm3 = _safe_nonneg(d.geometry.volume_mm3) / 1000.0
                    part_kg = (vol_cm3 * dens) / 1000.0
                mass_kg = part_kg * scrap
            else:
                stock_cm3 = _stock_volume_cm3(d)
                if stock_cm3 > 0.0 and dens > 0.0:
                    mass_kg = (stock_cm3 * dens) / 1000.0
                else:
                    part_kg = _valid_price(d.part.mass_kg)
                    if part_kg is None or part_kg <= 0.0:
                        vol_cm3 = _safe_nonneg(d.geometry.volume_mm3) / 1000.0
                        part_kg = (vol_cm3 * dens) / 1000.0
                    mass_kg = part_kg * scrap
            if mass_kg > 0.0:
                cost = max(0.0, mass_kg * per_kg)
                return cost, f"material priced: {mass_kg:.4f} kg @ {currency} {per_kg:.2f}/kg"
    return None, ""


def quote_rows(d: Draft, shop: ShopConfig, quantities=DEFAULT_QTYS) -> list[dict]:
    qtys = tuple(int(q) for q in quantities if int(q) > 0) or DEFAULT_QTYS
    wcs = {w.id: w for w in shop.work_centers}
    fam = effective_family(d)
    is_buy = fam in ("buy", "consumable")
    shop_cur = shop_currency(shop)
    part_cur = shop_currency(shop, d.part)
    lot_qty = d.part.quantity if (d.part.quantity is not None and d.part.quantity > 0) else None

    rows: list[dict] = []
    totals = {q: 0.0 for q in qtys}
    lot_proc_total = 0.0
    has_outside = False

    for op in sorted(d.routing.operations, key=lambda o: o.seq):
        wc = wcs.get(op.work_center_id)
        setup_min = _safe_nonneg(op.setup_min)
        run_min = _safe_nonneg(op.run_min_per_part)
        mach_min = _safe_nonneg(op.machine_min_per_part)
        row: dict = {
            "seq": op.seq,
            "work_center": op.work_center_id,
            "description": op.description,
            "currency": shop_cur,
            "setup_min": round(setup_min, 2),
            "run_min": round(run_min, 3),
            "machine_min": round(mach_min, 3),
            "material_cost_per_part": None,
            "extended_cost": None,
            "pricing_basis": "processing",
            "ready": op.confidence.ready,
            "note": "",
        }
        if is_outside(op, shop):
            has_outside = True
            row["pricing_basis"] = "outside process"
            row["note"] = "outside process: price, lot charge and lead time from the supplier"
            for q in qtys:
                row[f"per_part_{q}"] = None
            rows.append(row)
            continue
        if wc is None:
            row["pricing_basis"] = "missing work center"
            row["note"] = f"work center {op.work_center_id} not in the shop config"
            for q in qtys:
                row[f"per_part_{q}"] = None
            rows.append(row)
            continue

        lab_rate = _safe_nonneg(wc.labor_rate_per_hr)
        mach_rate = _safe_nonneg(wc.machine_rate_per_hr)
        setup_cost = setup_min / 60.0 * (lab_rate + mach_rate)
        batch_flag, batch_cap = is_batch_cure(op, wc, lot_qty)
        if batch_flag:
            lab_per_part = run_min / 60.0 * lab_rate
            cycle_mach_cost = mach_min / 60.0 * mach_rate
            ref_batch = batch_cap if (batch_cap is not None and batch_cap > 0) else (lot_qty or 1)
            row["setup_cost"] = round(setup_cost, 2)
            row["run_cost_per_part"] = round(lab_per_part + cycle_mach_cost / max(1, ref_batch), 2)
            row["pricing_basis"] = "batch cure processing"
            for q in qtys:
                b = batch_count(q, batch_cap)
                v = max(0.0, (setup_cost + q * lab_per_part + b * cycle_mach_cost) / q)
                row[f"per_part_{q}"] = round(v, 2)
                totals[q] += v
            if lot_qty is not None:
                b_lot = batch_count(lot_qty, batch_cap)
                op_ext = max(0.0, setup_cost + lot_qty * lab_per_part + b_lot * cycle_mach_cost)
                row["extended_cost"] = round(op_ext, 2)
                lot_proc_total += op_ext
        else:
            run_cost = run_min / 60.0 * lab_rate + mach_min / 60.0 * mach_rate
            row["setup_cost"] = round(setup_cost, 2)
            row["run_cost_per_part"] = round(run_cost, 2)
            for q in qtys:
                v = max(0.0, (setup_cost + q * run_cost) / q)
                row[f"per_part_{q}"] = round(v, 2)
                totals[q] += v
            if lot_qty is not None:
                op_ext = max(0.0, setup_cost + lot_qty * run_cost)
                row["extended_cost"] = round(op_ext, 2)
                lot_proc_total += op_ext
        if not op.confidence.ready:
            row["note"] = "time not confirmed: " + "; ".join(op.confidence.reasons)
        rows.append(row)

    ops_ready = all(o.confidence.ready for o in d.routing.operations)
    total_setup = round(sum(_safe_nonneg(o.setup_min) for o in d.routing.operations), 2)

    if is_buy:
        unit_cost = _valid_price(getattr(d.part, "unit_cost", None))
        label_ref = d.part.mpn or d.part.part_number
        if unit_cost is not None:
            buy_ext = round(unit_cost * lot_qty, 2) if lot_qty is not None else None
            buy_row: dict = {
                "seq": "BUY",
                "work_center": d.part.supplier or "",
                "description": f"Purchased item ({label_ref})",
                "currency": part_cur,
                "setup_min": 0.0,
                "run_min": 0.0,
                "machine_min": 0.0,
                "setup_cost": 0.0,
                "run_cost_per_part": 0.0,
                "material_cost_per_part": round(unit_cost, 2),
                "extended_cost": buy_ext,
                "pricing_basis": "buy unit price",
                "ready": True,
                "note": f"buy unit price ({part_cur} {unit_cost:.2f}/ea"
                + (f", qty {lot_qty} extended {part_cur} {buy_ext:.2f}" if buy_ext is not None else "")
                + ")",
            }
            for q in qtys:
                buy_row[f"per_part_{q}"] = round(unit_cost, 2)
                totals[q] += unit_cost
            rows.append(buy_row)

            total_note = "buy unit price"
            if part_cur != shop_cur and d.routing.operations:
                total_note += f" (buy in {part_cur}, receiving in {shop_cur})"
            if has_outside:
                total_note += "; outside processing quoted separately"
            total_ext = round(max(0.0, lot_proc_total + unit_cost * lot_qty), 2) if lot_qty is not None else None
            total = {
                "seq": "",
                "work_center": "",
                "description": "TOTAL (buy unit price + receiving)" if d.routing.operations else "TOTAL (buy unit price)",
                "currency": part_cur,
                "setup_min": total_setup,
                "run_min": "",
                "machine_min": "",
                "setup_cost": None,
                "run_cost_per_part": None,
                "material_cost_per_part": round(unit_cost, 2),
                "extended_cost": total_ext,
                "pricing_basis": "buy unit price",
                "ready": ops_ready,
                "note": total_note,
            }
        else:
            buy_row = {
                "seq": "BUY",
                "work_center": d.part.supplier or "",
                "description": f"Purchased item ({label_ref})",
                "currency": part_cur,
                "setup_min": 0.0,
                "run_min": 0.0,
                "machine_min": 0.0,
                "setup_cost": 0.0,
                "run_cost_per_part": 0.0,
                "material_cost_per_part": None,
                "extended_cost": None,
                "pricing_basis": "unit price TBD",
                "ready": False,
                "note": "unit price TBD: add supplier unit_cost",
            }
            for q in qtys:
                buy_row[f"per_part_{q}"] = None
            rows.append(buy_row)
            total_ext = round(max(0.0, lot_proc_total), 2) if lot_qty is not None else None
            total = {
                "seq": "",
                "work_center": "",
                "description": "TOTAL receiving only (unit price TBD)",
                "currency": part_cur,
                "setup_min": total_setup,
                "run_min": "",
                "machine_min": "",
                "setup_cost": None,
                "run_cost_per_part": None,
                "material_cost_per_part": None,
                "extended_cost": total_ext,
                "pricing_basis": "unit price TBD",
                "ready": False,
                "note": "unit price TBD",
            }
    else:
        mat = lookup_material(d.part, shop)
        mat_cost, mat_note = _make_material_cost(d, mat, fam, shop_cur)
        if mat_cost is not None:
            mat_ext = round(mat_cost * lot_qty, 2) if lot_qty is not None else None
            mat_desc = f"Material ({mat.code}: {mat.name})" if (mat and mat.name) else f"Material ({d.part.material})"
            mat_row: dict = {
                "seq": "MAT",
                "work_center": "",
                "description": mat_desc,
                "currency": shop_cur,
                "setup_min": 0.0,
                "run_min": 0.0,
                "machine_min": 0.0,
                "setup_cost": 0.0,
                "run_cost_per_part": 0.0,
                "material_cost_per_part": round(mat_cost, 2),
                "extended_cost": mat_ext,
                "pricing_basis": "material priced",
                "ready": True,
                "note": mat_note,
            }
            for q in qtys:
                mat_row[f"per_part_{q}"] = round(mat_cost, 2)
                totals[q] += mat_cost
            rows.append(mat_row)

            desc = "TOTAL (material + labour + machine"
            desc += ", excl. outside processing)" if has_outside else ")"
            total_note = "material priced" + ("; outside processing quoted separately" if has_outside else "")
            total_ext = round(max(0.0, lot_proc_total + mat_cost * lot_qty), 2) if lot_qty is not None else None
            total = {
                "seq": "",
                "work_center": "",
                "description": desc,
                "currency": shop_cur,
                "setup_min": total_setup,
                "run_min": "",
                "machine_min": "",
                "setup_cost": None,
                "run_cost_per_part": None,
                "material_cost_per_part": round(mat_cost, 2),
                "extended_cost": total_ext,
                "pricing_basis": "material priced",
                "ready": ops_ready,
                "note": total_note,
            }
        else:
            total_ext = round(max(0.0, lot_proc_total), 2) if lot_qty is not None else None
            total = {
                "seq": "",
                "work_center": "",
                "description": "TOTAL processing (excl. material, outside processing)",
                "currency": shop_cur,
                "setup_min": total_setup,
                "run_min": "",
                "machine_min": "",
                "setup_cost": None,
                "run_cost_per_part": None,
                "material_cost_per_part": None,
                "extended_cost": total_ext,
                "pricing_basis": "material not priced",
                "ready": ops_ready,
                "note": "material not priced: add the stock cost per part",
            }

    for q in qtys:
        total[f"per_part_{q}"] = round(_safe_nonneg(totals[q]), 2)
    rows.append(total)
    return rows


def write_quote_csv(d: Draft, shop: ShopConfig, path: str | Path, quantities=DEFAULT_QTYS) -> Path:
    qtys = tuple(int(q) for q in quantities if int(q) > 0) or DEFAULT_QTYS
    rows = quote_rows(d, shop, qtys)
    qty_cols = [f"per_part_{q}" for q in qtys]
    money_cols = {"setup_cost", "run_cost_per_part", "material_cost_per_part", "extended_cost", *qty_cols}
    cols = (
        ["seq", "work_center", "description", "currency", "setup_min", "run_min", "machine_min",
         "setup_cost", "run_cost_per_part", "material_cost_per_part"]
        + qty_cols
        + ["extended_cost", "pricing_basis", "ready", "note"]
    )
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            out_row = {}
            for k in cols:
                v = r.get(k)
                if v is None:
                    out_row[k] = ""
                elif k in money_cols and isinstance(v, (int, float)) and not isinstance(v, bool):
                    out_row[k] = f"{float(v):.2f}"
                else:
                    out_row[k] = v
            w.writerow(out_row)
    return p
