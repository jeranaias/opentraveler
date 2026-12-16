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
import logging
import math
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from mfgr.model import Draft, Material, Operation, ShopConfig, StockKind
from mfgr.plugins import (
    MfgrQuotePluginProtocol,
    PluginError,
    PluginValidationError,
    get_quote_plugin,
    validate_quote_estimate,
    validate_quote_plugin,
)

from ._common import (
    batch_count,
    effective_family,
    is_batch_cure,
    is_outside,
    lookup_material,
    shop_currency,
)

log = logging.getLogger(__name__)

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

            mismatch = part_cur != shop_cur and bool(d.routing.operations)
            total_note = "buy unit price"
            if mismatch:
                total_note += f" (buy in {part_cur}, receiving in {shop_cur}; currency mismatch — not converted)"
            if has_outside:
                total_note += "; outside processing quoted separately"
            if lot_qty is None:
                total_note += "; extended cost unavailable: lot quantity unset"
            total_ext = round(max(0.0, lot_proc_total + unit_cost * lot_qty), 2) if lot_qty is not None else None
            total = {
                "seq": "",
                "work_center": "",
                "description": "TOTAL (buy unit price + receiving)" if d.routing.operations else "TOTAL (buy unit price)",
                "currency": f"MIXED ({part_cur}/{shop_cur})" if mismatch else part_cur,
                "setup_min": total_setup,
                "run_min": "",
                "machine_min": "",
                "setup_cost": None,
                "run_cost_per_part": None,
                "material_cost_per_part": round(unit_cost, 2),
                "extended_cost": total_ext,
                "pricing_basis": "buy unit price",
                "ready": bool(ops_ready and not mismatch and lot_qty is not None),
                "note": total_note,
                "extended_cost_unavailable": lot_qty is None,
                "currency_mismatch": mismatch,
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
            mismatch = part_cur != shop_cur and bool(d.routing.operations)
            tbd_note = "unit price TBD"
            if mismatch:
                tbd_note += f" (buy in {part_cur}, receiving in {shop_cur}; currency mismatch)"
            if lot_qty is None:
                tbd_note += "; extended cost unavailable: lot quantity unset"
            total_ext = round(max(0.0, lot_proc_total), 2) if lot_qty is not None else None
            total = {
                "seq": "",
                "work_center": "",
                "description": "TOTAL receiving only (unit price TBD)",
                "currency": f"MIXED ({part_cur}/{shop_cur})" if mismatch else part_cur,
                "setup_min": total_setup,
                "run_min": "",
                "machine_min": "",
                "setup_cost": None,
                "run_cost_per_part": None,
                "material_cost_per_part": None,
                "extended_cost": total_ext,
                "pricing_basis": "unit price TBD",
                "ready": False,
                "note": tbd_note,
                "extended_cost_unavailable": lot_qty is None,
                "currency_mismatch": mismatch,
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
            if lot_qty is None:
                total_note += "; extended cost unavailable: lot quantity unset"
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
                "ready": bool(ops_ready and lot_qty is not None),
                "note": total_note,
                "extended_cost_unavailable": lot_qty is None,
            }
        else:
            total_ext = round(max(0.0, lot_proc_total), 2) if lot_qty is not None else None
            mat_tbd_note = "material not priced: add the stock cost per part"
            if lot_qty is None:
                mat_tbd_note += "; extended cost unavailable: lot quantity unset"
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
                "ready": bool(ops_ready and lot_qty is not None),
                "note": mat_tbd_note,
                "extended_cost_unavailable": lot_qty is None,
            }

    for q in qtys:
        val = totals[q]
        if val < 0:
            logging.getLogger(__name__).warning("negative accumulated quote total for qty=%s: %r", q, val)
            val = 0.0
        total[f"per_part_{q}"] = round(val, 2)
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


def _assert_finite_input(obj: Any, *, path: str = "operation") -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, float) and not math.isfinite(obj):
        raise ValueError(f"non-finite number forbidden at {path}: {obj!r}")
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            _assert_finite_input(v, path=f"{path}.{k}")
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            _assert_finite_input(v, path=f"{path}[{i}]")


def _normalize_op_mapping(item: Operation | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(item, Operation):
        est = dict(item.confidence.estimates or {})
        out: dict[str, Any] = {
            "seq": item.seq,
            "work_center_id": item.work_center_id,
            "process_id": item.process_id,
            "description": item.description,
            "setup_min": float(item.setup_min),
            "run_min_per_part": float(item.run_min_per_part),
            "machine_min_per_part": float(item.machine_min_per_part),
            "feature_ids": list(item.feature_ids),
            "ready": bool(item.confidence.ready),
            "confidence_score": float(item.confidence.score),
            "estimates": est,
        }
        for k, v in est.items():
            out.setdefault(k, v)
    elif isinstance(item, Mapping):
        out = dict(item)
    else:
        raise TypeError(f"expected Operation or Mapping, got {type(item).__name__}")
    _assert_finite_input(out)
    return out


def _standalone_band(op: Mapping[str, Any]) -> dict[str, Any]:
    est = op.get("estimates") if isinstance(op.get("estimates"), Mapping) else op

    def _triple(prefix: str, fallback: float) -> tuple[float, float, float]:
        p10 = _valid_price(est.get(f"p10_{prefix}"))
        p50 = _valid_price(est.get(f"model_{prefix}"))
        p90 = _valid_price(est.get(f"p90_{prefix}"))
        if p10 is not None and p50 is not None and p90 is not None and p10 <= p50 <= p90:
            return round(p10, 4), round(p50, 4), round(p90, 4)
        v = round(max(0.0, fallback), 4)
        return v, v, v

    run_base = max(
        _safe_nonneg(op.get("run_min_per_part")),
        _safe_nonneg(op.get("machine_min_per_part")),
        _safe_nonneg(op.get("physics_run_min")),
    )
    setup_base = max(
        _safe_nonneg(op.get("setup_min")),
        _safe_nonneg(op.get("physics_setup_min")),
    )
    r10, r50, r90 = _triple("run", run_base)
    s10, s50, s90 = _triple("setup", setup_base)
    return {
        "p10": r10,
        "p50": r50,
        "p90": r90,
        "run_p10": r10,
        "run_p50": r50,
        "run_p90": r90,
        "setup_p10": s10,
        "setup_p50": s50,
        "setup_p90": s90,
        "unit": "min",
        "source": "opentraveler_standalone",
    }


def _run_fallback(
    features_or_operations: Operation | Mapping[str, Any] | Sequence[Operation | Mapping[str, Any]],
    is_batch: bool,
    normalized: list[dict[str, Any]],
    fallback_estimator: Callable[[Any], Any] | None,
    plugin_error: str | None = None,
) -> dict[str, Any] | list[dict[str, Any]]:
    if fallback_estimator is not None:
        raw = fallback_estimator(features_or_operations)
        if is_batch:
            if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, Mapping)):
                raise PluginValidationError("fallback_estimator must return a sequence for batch input")
            if len(raw) != len(normalized):
                raise PluginValidationError("fallback_estimator batch length mismatch")
            items = [validate_quote_estimate(item, plugin_name="fallback_estimator") for item in raw]
            if plugin_error:
                for item in items:
                    item.setdefault("plugin_error", plugin_error)
            return items
        res = validate_quote_estimate(raw, plugin_name="fallback_estimator")
        if plugin_error:
            res.setdefault("plugin_error", plugin_error)
        return res

    bands = [_standalone_band(op) for op in normalized]
    if plugin_error:
        for b in bands:
            b["plugin_error"] = plugin_error
    return bands if is_batch else bands[0]


def predict_quote_band(
    features_or_operations: Operation | Mapping[str, Any] | Sequence[Operation | Mapping[str, Any]],
    *,
    fallback_estimator: Callable[[Any], Any] | None = None,
    plugin: MfgrQuotePluginProtocol | None = None,
    strict: bool | None = None,
) -> dict[str, Any] | list[dict[str, Any]]:
    """Estimate P10/P50/P90 cycle/cost bands via an installed quote plugin or standalone fallback.

    When no ``mfgr.plugins`` quote estimator is registered, falls back cleanly to
    ``fallback_estimator`` (or OpenTraveler's deterministic standalone estimator).
    Broken plugin outputs are always rejected fail-closed.
    """
    is_batch = isinstance(features_or_operations, Sequence) and not isinstance(
        features_or_operations, (str, bytes, Mapping)
    )
    if is_batch:
        seq = list(features_or_operations)  # type: ignore[arg-type]
        if not seq:
            return []
        normalized = [_normalize_op_mapping(item) for item in seq]
    else:
        normalized = [_normalize_op_mapping(features_or_operations)]  # type: ignore[arg-type]

    active = validate_quote_plugin(plugin, entry_point_name="explicit") if plugin is not None else get_quote_plugin(
        strict=strict
    )
    if active is None:
        return _run_fallback(features_or_operations, is_batch, normalized, fallback_estimator)

    try:
        if is_batch:
            raw_batch = active.estimate_batch(normalized)
            if not isinstance(raw_batch, Sequence) or isinstance(raw_batch, (str, bytes, Mapping)):
                raise PluginValidationError(
                    f"plugin {active.plugin_name!r}.estimate_batch() must return a sequence"
                )
            if len(raw_batch) != len(normalized):
                raise PluginValidationError(
                    f"plugin {active.plugin_name!r}.estimate_batch() returned {len(raw_batch)} items "
                    f"for {len(normalized)} operations"
                )
            validated = [validate_quote_estimate(item, plugin_name=active.plugin_name) for item in raw_batch]
            for item in validated:
                item.setdefault("source", active.plugin_name)
                item.setdefault("plugin_version", active.plugin_version)
            return validated

        raw_one = active.estimate_operation(normalized[0])
        validated_one = validate_quote_estimate(raw_one, plugin_name=active.plugin_name)
        validated_one.setdefault("source", active.plugin_name)
        validated_one.setdefault("plugin_version", active.plugin_version)
        return validated_one
    except Exception as exc:  # noqa: BLE001 - reject bad plugin payload; raise in strict mode or fall back cleanly
        if strict is True:
            if isinstance(exc, PluginError):
                raise
            raise PluginError(f"quote plugin {active.plugin_name!r} failed: {exc}") from exc
        log.warning("quote plugin %r failed (%s: %s); using standalone fallback", active.plugin_name, type(exc).__name__, exc)
        return _run_fallback(
            features_or_operations,
            is_batch,
            normalized,
            fallback_estimator,
            plugin_error=f"{type(exc).__name__}: {exc}",
        )


def quote_bands(
    d: Draft,
    shop: ShopConfig,
    quantities=DEFAULT_QTYS,
    *,
    plugin: MfgrQuotePluginProtocol | None = None,
    fallback_estimator: Callable[[Any], Any] | None = None,
    strict: bool | None = None,
) -> dict[str, Any]:
    """Compute baseline ``quote_rows`` alongside P10/P50/P90 bands per operation and lot qty."""
    qtys = tuple(int(q) for q in quantities if int(q) > 0) or DEFAULT_QTYS
    rows = quote_rows(d, shop, qtys)
    ops = sorted(d.routing.operations, key=lambda o: o.seq)
    wcs = {w.id: w for w in shop.work_centers}
    raw_bands = predict_quote_band(ops, plugin=plugin, fallback_estimator=fallback_estimator, strict=strict)
    bands_list = list(raw_bands) if isinstance(raw_bands, list) else []

    active = validate_quote_plugin(plugin, entry_point_name="explicit") if plugin is not None else get_quote_plugin(
        strict=strict
    )
    row_by_seq = {r["seq"]: r for r in rows if isinstance(r.get("seq"), int)}
    op_bands: list[dict[str, Any]] = []
    tot_p10 = {q: 0.0 for q in qtys}
    tot_p50 = {q: 0.0 for q in qtys}
    tot_p90 = {q: 0.0 for q in qtys}

    # Include non-processing lines (MAT / BUY) consistently across P10/P50/P90
    fixed_per_part = {
        q: sum(
            float(r[f"per_part_{q}"])
            for r in rows
            if r.get("seq") in ("MAT", "BUY") and r.get(f"per_part_{q}") is not None
        )
        for q in qtys
    }
    for q in qtys:
        tot_p10[q] += fixed_per_part[q]
        tot_p50[q] += fixed_per_part[q]
        tot_p90[q] += fixed_per_part[q]

    for op, band in zip(ops, bands_list):
        base_row = row_by_seq.get(op.seq, {})
        wc = wcs.get(op.work_center_id)
        entry: dict[str, Any] = {
            "seq": op.seq,
            "work_center": op.work_center_id,
            "band": band,
        }
        if wc is not None and not is_outside(op, shop):
            lab_rate = _safe_nonneg(wc.labor_rate_per_hr)
            mach_rate = _safe_nonneg(wc.machine_rate_per_hr)
            s_p10 = _safe_nonneg(band.get("setup_p10", op.setup_min))
            s_p50 = _safe_nonneg(band.get("setup_p50", op.setup_min))
            s_p90 = _safe_nonneg(band.get("setup_p90", op.setup_min))
            r_p10 = _safe_nonneg(band.get("run_p10", band.get("p10", max(op.run_min_per_part, op.machine_min_per_part))))
            r_p50 = _safe_nonneg(band.get("run_p50", band.get("p50", max(op.run_min_per_part, op.machine_min_per_part))))
            r_p90 = _safe_nonneg(band.get("run_p90", band.get("p90", max(op.run_min_per_part, op.machine_min_per_part))))
            base_run = max(_safe_nonneg(op.run_min_per_part), _safe_nonneg(op.machine_min_per_part))
            cost_per_part_bands: dict[str, dict[str, float]] = {}
            for q in qtys:
                base_q = base_row.get(f"per_part_{q}")
                if base_q is None:
                    continue
                if all(k in band for k in ("cost_p10", "cost_p50", "cost_p90")):
                    c10 = float(band["cost_p10"])
                    c50 = float(band["cost_p50"])
                    c90 = float(band["cost_p90"])
                elif base_run > 0 and op.setup_min >= 0:
                    lab_share = _safe_nonneg(op.run_min_per_part) / base_run
                    mach_share = _safe_nonneg(op.machine_min_per_part) / base_run
                    c10 = (s_p10 / 60.0 * (lab_rate + mach_rate)) / q + (
                        r_p10 / 60.0 * (lab_share * lab_rate + mach_share * mach_rate)
                    )
                    c50 = (s_p50 / 60.0 * (lab_rate + mach_rate)) / q + (
                        r_p50 / 60.0 * (lab_share * lab_rate + mach_share * mach_rate)
                    )
                    c90 = (s_p90 / 60.0 * (lab_rate + mach_rate)) / q + (
                        r_p90 / 60.0 * (lab_share * lab_rate + mach_share * mach_rate)
                    )
                else:
                    c10 = c50 = c90 = float(base_q)
                c10, c50, c90 = sorted((round(max(0.0, c10), 2), round(max(0.0, c50), 2), round(max(0.0, c90), 2)))
                cost_per_part_bands[str(q)] = {"p10": c10, "p50": c50, "p90": c90}
                tot_p10[q] += c10
                tot_p50[q] += c50
                tot_p90[q] += c90
            entry["cost_per_part"] = cost_per_part_bands
        op_bands.append(entry)

    return {
        "part_number": d.part.part_number,
        "revision": d.part.revision,
        "currency": shop_currency(shop, d.part),
        "quantities": list(qtys),
        "plugin": {
            "active": active is not None and not any("plugin_error" in b for b in bands_list),
            "name": active.plugin_name if active is not None else None,
            "version": active.plugin_version if active is not None else None,
        },
        "rows": rows,
        "operation_bands": op_bands,
        "totals_per_part": {
            str(q): {
                "p10": round(tot_p10[q], 2),
                "p50": round(tot_p50[q], 2),
                "p90": round(tot_p90[q], 2),
            }
            for q in qtys
        },
    }
