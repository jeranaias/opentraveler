"""Shared lookups for the exports: balloons, outside processes, approval stamp, shop helpers."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime

from mfgr.model import (
    Characteristic,
    Draft,
    DraftStatus,
    Material,
    Operation,
    PartInput,
    ShopConfig,
    WorkCenter,
    approval_hash,
    approver_problem,
)

APPROVED_STATES = {DraftStatus.approved, DraftStatus.releasing, DraftStatus.released}


def balloons(d: Draft) -> dict[str, tuple[int | None, str]]:
    """characteristic id -> (balloon number, view) from the drawing record."""
    out: dict[str, tuple[int | None, str]] = {}
    for dim in d.drawing.dimensions:
        if dim.characteristic_id and dim.characteristic_id not in out:
            out[dim.characteristic_id] = (dim.balloon, dim.view)
    return out


def char_number(d: Draft) -> dict[str, str]:
    """characteristic id -> the number shown on the sheet (balloon if drawn, else the id).

    The mapping stays injective: a balloon number carried by more than one characteristic,
    or a balloon number that would alias another characteristic's own id, falls back to the
    characteristic id so two distinct rows never collapse onto one ERP number.
    """
    b = balloons(d)
    idset = {c.id for c in d.inspection.characteristics}
    counts: dict[str, int] = {}
    for info in b.values():
        if info[0] is not None:
            key = str(info[0])
            counts[key] = counts.get(key, 0) + 1
    numbers: dict[str, str] = {}
    for c in d.inspection.characteristics:
        info = b.get(c.id)
        bnum = info[0] if info is not None else None
        key = None if bnum is None else str(bnum)
        if key is not None and counts.get(key, 0) == 1 and key not in idset:
            numbers[c.id] = key
        else:
            numbers[c.id] = c.id
    taken: set[str] = set()
    for cid in numbers:
        val = numbers[cid]
        if val in taken:
            n = 2
            while f"{cid}#{n}" in taken or f"{cid}#{n}" in numbers.values():
                n += 1
            val = f"{cid}#{n}"
        taken.add(val)
        numbers[cid] = val
    return numbers


def balloon_sort_key(c: Characteristic, bl_map: dict[str, tuple[int | None, str]]) -> tuple[int, int, int, str]:
    """Sort key placing ballooned characteristics in strict ascending balloon order, unballooned last."""
    info = bl_map.get(c.id)
    bnum = info[0] if info is not None else None
    if bnum is not None:
        return (0, int(bnum), 0 if c.operation_seq is not None else 1, c.id)
    return (1, 0 if c.operation_seq is not None else 1, int(c.operation_seq or 0), c.id)


def find_wc(op: Operation, shop: ShopConfig | None) -> WorkCenter | None:
    if shop is None:
        return None
    return next((w for w in shop.work_centers if w.id == op.work_center_id), None)


def is_outside(op: Operation, shop: ShopConfig | None) -> bool:
    """True when the operation runs outside the shop. Unset work-center ids and
    descriptions are treated as in-house rather than raising."""
    wc = find_wc(op, shop)
    if wc is not None:
        return wc.kind == "outside"
    wc_id = (getattr(op, "work_center_id", None) or "").upper()
    desc = (getattr(op, "description", None) or "").lower()
    return wc_id.startswith("OSP") or desc.startswith("outside")


def outside_ops(d: Draft, shop: ShopConfig | None) -> list[Operation]:
    return [o for o in sorted(d.routing.operations, key=lambda o: o.seq) if is_outside(o, shop)]


def wc_name(op: Operation, shop: ShopConfig | None) -> str:
    """Display name of the operation's work center; never None, even when the
    operation carries no work-center id (an older or hand-edited draft)."""
    wc = find_wc(op, shop)
    if wc is not None:
        return wc.name
    return (getattr(op, "work_center_id", None) or getattr(op, "description", None) or "")


def lookup_material(part: PartInput, shop: ShopConfig | None) -> Material | None:
    """Resolve ``part.material`` against ``shop.materials`` without raising."""
    if shop is None or not shop.materials or not (part.material or "").strip():
        return None
    from mfgr.routing.shop import resolve_material

    try:
        return resolve_material(part.material, shop)
    except Exception:
        # the contract is "without raising": an unresolvable or faulting lookup
        # degrades to None so the export prints no material rather than dying.
        return None


def shop_units(shop: ShopConfig | None, default: str = "mm") -> str:
    """Effective length units for a shop ('mm' or 'in')."""
    if shop is not None:
        direct = (getattr(shop, "units", None) or "").strip().lower()
        if direct in ("mm", "in"):
            return direct
        if shop.drafting is not None:
            du = (shop.drafting.units or "").strip().lower()
            if du in ("mm", "in"):
                return du
    d = (default or "mm").strip().lower()
    return "in" if d == "in" else "mm"


def shop_currency(shop: ShopConfig | None, part: PartInput | None = None) -> str:
    """Effective ISO currency code, preferring part override then shop currency then USD."""
    if part is not None:
        pc = (getattr(part, "currency", None) or "").strip()
        if pc:
            return pc.upper()
    if shop is not None:
        sc = (getattr(shop, "currency", None) or "").strip()
        if sc:
            return sc.upper()
    return "USD"


def effective_family(d: Draft) -> str:
    """Normalized process category / family id for export formatting and costing."""
    mb = (getattr(d.part, "make_buy", "make") or "make").strip().lower()
    if mb in ("buy", "consumable"):
        return mb
    fam = (d.routing.family or d.part.process_family or "").strip().lower()
    if fam:
        return fam
    if d.routing.print_spec is not None or d.part.print_spec is not None:
        return "printed"
    if d.geometry.is_sheet_metal:
        return "sheet_metal"
    return "machined"


_TRUTHY_WORDS = frozenset({"true", "t", "yes", "y", "on", "1"})
_FALSY_WORDS = frozenset({"false", "f", "no", "n", "off", "0", "", "none", "null", "nan"})


def _as_bool(val: object) -> bool | None:
    """Normalise a flag that may arrive as a bool, a number or a string from an
    estimates dict ("false", "0", "no", "" are all False, never truthy strings).
    None means the value is not a recognisable boolean at all."""
    if isinstance(val, bool):
        return val
    if val is None:
        return None
    if isinstance(val, (int, float)):
        try:
            f = float(val)
        except (TypeError, ValueError, OverflowError):
            return None
        return None if not math.isfinite(f) else f != 0.0
    if isinstance(val, str):
        s = val.strip().lower()
        if s in _TRUTHY_WORDS:
            return True
        if s in _FALSY_WORDS:
            return False
        return None
    return None


def _as_float(val: object) -> float:
    """A finite float for arithmetic on estimate values; anything unusable is 0.0."""
    if isinstance(val, bool) or val is None:
        return 0.0
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return f if math.isfinite(f) else 0.0


def _pos_int(val: object) -> int | None:
    """A positive whole number, or None. Non-finite and oversized values are
    rejected instead of raising OverflowError."""
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(f):
        return None
    try:
        iv = int(f)
    except (OverflowError, ValueError):
        return None
    return iv if iv > 0 else None


def is_batch_cure(op: object, wc: object | None = None, qty: int | None = None) -> tuple[bool, int | None]:
    """Detect whether an operation/step runs as a shared thermal/cure batch rather than
    sequentially per part. Returns ``(is_batch, capacity)`` where ``capacity is None``
    means the entire lot shares one batch cycle.

    Guards against double-dividing operations whose ``machine_min_per_part`` has already
    been amortized across batch cycles (only when explicitly marked via
    ``estimates['batch_amortized']`` or ``op.batch_amortized`` and consistent with any
    batch/cycle metadata).
    """
    est = getattr(getattr(op, "confidence", None), "estimates", None)
    est = est if isinstance(est, dict) else {}
    amortized_flag = bool(
        _as_bool(getattr(op, "batch_amortized", False))
        or _as_bool(est.get("batch_amortized"))
    )

    eff_batch = bool(
        _as_bool(getattr(op, "batch_mode", False)) or _as_bool(est.get("batch_mode"))
    )
    cap = _pos_int(getattr(op, "cure_batch_capacity", None))
    if cap is None:
        cap = _pos_int(getattr(op, "batch_capacity", None))
    if cap is None:
        cap = _pos_int(est.get("cure_batch_capacity")) or _pos_int(est.get("batch_capacity"))
    if cap is not None:
        eff_batch = True

    if wc is not None:
        wc_cap = _pos_int(getattr(wc, "cure_batch_capacity", None)) or _pos_int(getattr(wc, "batch_capacity", None))
        phys = getattr(wc, "physics", None)
        if wc_cap is None and isinstance(phys, dict):
            wc_cap = _pos_int(phys.get("cure_batch_capacity")) or _pos_int(phys.get("batch_capacity"))
        if cap is None and wc_cap is not None:
            cap = wc_cap
        wc_kind = (getattr(wc, "kind", None) or "").strip().lower()
        run_m = float(getattr(op, "run_min_per_part", 0.0) or 0.0)
        mach_m = float(getattr(op, "machine_min_per_part", 0.0) or 0.0)
        if wc_kind == "cure" and run_m <= 1e-9 and mach_m > 0.0:
            eff_batch = True

    if amortized_flag:
        has_batch_meta = "batches" in est and ("cycle_min" in est or "lot_cure_min" in est)
        if not has_batch_meta:
            return False, None
        if qty and qty > 0:
            b_cnt = _as_float(est.get("batches"))
            c_min = _as_float(est.get("cycle_min"))
            lot_min = _as_float(est.get("lot_cure_min")) or (b_cnt * c_min)
            mach = _as_float(getattr(op, "machine_min_per_part", 0.0))
            load_unload = _as_float(est.get("load_unload_min"))
            expected_batches = float(batch_count(qty, cap)) if cap else b_cnt
            if (
                b_cnt > 0
                and lot_min > 0
                and abs(b_cnt - expected_batches) <= 1e-6
                and abs(mach * qty - (lot_min + load_unload * qty)) <= max(1.0, 0.02 * lot_min)
            ):
                return False, None

    return eff_batch, cap


def batch_count(qty: int, capacity: int | None) -> int:
    """Number of oven/thermal batches needed for ``qty`` parts."""
    if qty <= 0:
        return 0
    if capacity is None or capacity <= 0:
        return 1
    return max(1, math.ceil(qty / capacity))


_EXTRA_MACHINE_PREFIXES = (
    "svc:", "svc_", "service:", "service_", "ci:", "ci_", "auto:", "auto_",
    "system:", "system_", "system-", "openapi:", "agent-", "agent/", "agent_",
    "bot_", "bot-",
)
_EXTRA_MACHINE_EXACT = frozenset({"anonymous", "unknown", "robot"})
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _invalid_approver(name: str | None) -> str | None:
    bad = approver_problem(name)
    if bad:
        return bad
    who = (name or "").strip()
    low = who.lower()
    if low in _EXTRA_MACHINE_EXACT or low.startswith(_EXTRA_MACHINE_PREFIXES):
        return f"approver {who!r} is a machine or service actor, not a person"
    return None


def _valid_approved_at(ts: str | None) -> str | None:
    raw = (ts or "").strip()
    if not raw:
        return None
    try:
        datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return raw


def approval_stamp(d: Draft, sha: str | None = None) -> tuple[bool, str]:
    """(approved, text). Exports of an unapproved draft carry a NOT APPROVED stamp."""
    if d.status not in APPROVED_STATES:
        return False, f"NOT APPROVED - DRAFT ({d.status.value}) - DO NOT RELEASE TO THE FLOOR"
    bad_actor = _invalid_approver(d.approved_by)
    if bad_actor:
        return False, f"NOT APPROVED - INVALID APPROVER ({bad_actor}) - DO NOT RELEASE TO THE FLOOR"
    ts = _valid_approved_at(d.approved_at)
    if ts is None:
        return False, "NOT APPROVED - MISSING APPROVAL TIMESTAMP - DO NOT RELEASE TO THE FLOOR"
    sha_norm: str | None = None
    if sha is not None and sha != "":
        if not _SHA256_HEX_RE.fullmatch(sha):
            return False, "NOT APPROVED - INVALID CONTENT HASH - DO NOT RELEASE TO THE FLOOR"
        sha_norm = sha.lower()
    if d.approval_sha256:
        if not _SHA256_HEX_RE.fullmatch(d.approval_sha256) or d.approval_sha256.lower() != approval_hash(d):
            return False, "NOT APPROVED - CONTENT CHANGED AFTER APPROVAL - DO NOT RELEASE TO THE FLOOR"
        if sha_norm is not None and sha_norm != d.approval_sha256.lower():
            return False, "NOT APPROVED - CONTENT HASH MISMATCH - DO NOT RELEASE TO THE FLOOR"
    bound_sha = sha_norm or (d.approval_sha256.lower() if d.approval_sha256 else approval_hash(d))
    return True, f"Approved by {d.approved_by.strip()} {ts}  sha256 {bound_sha}"


@dataclass(frozen=True)
class PrintInfo:
    """Print control for a document leaving the system: who exported it, when, and
    whether the draft has been superseded by a newer revision."""

    printed_by: str | None = None
    printed_at: str | None = None
    superseded_by: str | None = None

    def line(self) -> str:
        """The print-control line on a document. Provenance is never silent: a missing
        time reads UNTIMED, a missing printer reads UNKNOWN, and a superseded revision
        carries its DO NOT USE banner so every consumer inherits it."""
        s = "printed"
        when = (self.printed_at or "").strip()
        s += f" {when}" if when else " UNTIMED"
        who = (self.printed_by or "").strip() or "UNKNOWN"
        s += f" by {who}"
        sup = self.superseded_text()
        if sup:
            s += f" - {sup}"
        return s

    def superseded_text(self) -> str | None:
        if not self.superseded_by:
            return None
        return f"SUPERSEDED by {self.superseded_by} - DO NOT USE"
