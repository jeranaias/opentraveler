"""How our shop config maps onto the records a Carbon admin owns.

Carbon owns its master data: work centers and their rates, processes, locations,
material items, suppliers. A release never rewrites them. The admin keeps a small
mapping file (``MFGR_CARBON_MAPPING``, JSON) that says which existing Carbon record
each of ours stands for:

```json
{
  "location_id": "loc_...",
  "work_centers": {"VMC-01": "wc_..."},
  "processes": {"PRC-MILL": "pr_..."},
  "materials": {"AL6061-T6": "AL6061-T6-PLATE"},
  "outside": {"OSP-ANOD": {"supplier_process_id": "sp_...", "unit_cost": 4.5}},
  "create_missing": false
}
```

* ``work_centers`` / ``processes``: our id -> Carbon id. A record a release created
  earlier (opt-in) is also found by the ``customFields.mfgr.id`` tag it carries.
  Differences between our name or rates and Carbon's are reported as warnings,
  never written.
* ``create_missing``: allow a release to create work centers and processes that do
  not exist yet (test instances, first setup). Off by default.
* ``location_id``: the Carbon location new records go into. Required when the company
  has more than one location; a release refuses to pick one.
* ``materials``: our shop material code -> the readable id of a Carbon item of type
  Material (the stock the part is cut from). Unmapped -> no stock line, a flag.
* ``tools``: a tool the routing names (``drill_6.80``, ``spot``, ... see
  :func:`mfgr.routing.physics.feature_tools`) or a shop tool id (``ShopConfig.tools``) -> the
  readable id of a Carbon item of type Tool. Unmapped -> not on the operation's tool list, a flag.
* ``outside``: our outside-processing work center id -> the Carbon supplier process
  (supplier + process, which carries Carbon's lead time and minimum cost), with
  optional overrides. Unmapped -> the operation is released with no supplier and
  no lead time, and flagged, so purchasing fills them in Carbon.

The helpers below are pure (no Carbon access) so both backends and the read-back
diff use the same numbers.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import math
import os
import re
import threading
from collections import OrderedDict
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mfgr.model import Draft, ShopConfig, StockKind

MAX_MAPPING_BYTES = 1024 * 1024


class MappingConfigError(ValueError):
    """Raised when the Carbon mapping file cannot be read or fails validation."""


class OutsideProcess(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier_process_id: str | None = None  # Carbon supplierProcess id
    lead_days: float | None = Field(default=None, ge=0)  # else Carbon's supplierProcess.leadTime
    minimum_cost: float | None = Field(default=None, ge=0)  # else Carbon's supplierProcess.minimumCost
    unit_cost: float | None = Field(default=None, ge=0)  # per part; Carbon has no default for it


class CarbonMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location_id: str | None = None
    work_centers: dict[str, str] = Field(default_factory=dict)
    processes: dict[str, str] = Field(default_factory=dict)
    materials: dict[str, str] = Field(default_factory=dict)
    outside: dict[str, OutsideProcess] = Field(default_factory=dict)
    tools: dict[str, str] = Field(default_factory=dict)  # tool key or shop tool id -> Carbon Tool item readable id
    create_missing: bool = False


def load_mapping(path: str | os.PathLike | None = None) -> CarbonMapping:
    """The mapping from ``path``, else ``$MFGR_CARBON_MAPPING``, else an empty one (nothing
    mapped, nothing created)."""
    p = path or os.environ.get("MFGR_CARBON_MAPPING")
    if not p:
        return CarbonMapping()
    fp = Path(p)
    try:
        with fp.open("rb") as fh:
            raw = fh.read(MAX_MAPPING_BYTES + 1)
        if len(raw) > MAX_MAPPING_BYTES:
            raise ValueError(f"mapping file exceeds {MAX_MAPPING_BYTES} bytes")
        text = raw.decode("utf-8")
        return CarbonMapping.model_validate_json(text)
    except (OSError, UnicodeDecodeError, ValidationError, ValueError) as exc:
        raise MappingConfigError(f"cannot load Carbon mapping from {p}: {exc}") from exc


def with_shop(mapping: CarbonMapping, shop: ShopConfig | None) -> CarbonMapping:
    """The mapping with the Carbon ids the shop file carries (edited on the Shop page):
    material ``carbon_item``, work center and process ``carbon_id``, and each finish's
    outside terms (supplier process, lead time, minimum cost, per-part cost) on its work
    center. A value set in the shop file wins over the mapping file; the mapping file
    fills what the shop file leaves empty."""
    if shop is None or not (any(x.carbon_item for x in shop.materials) or any(w.carbon_id for w in shop.work_centers)
                            or any(p.carbon_id for p in shop.processes) or any(t.carbon_item for t in shop.tools)
                            or any(f.carbon_supplier_process_id or f.lead_days is not None or f.minimum_cost is not None
                                   or f.unit_cost is not None for f in shop.finishes)):
        return mapping  # nothing to add: the same object, so a caller's later edits to it still apply
    m = mapping.model_copy(deep=True)
    m.materials.update({x.code: x.carbon_item for x in shop.materials if x.carbon_item})
    m.work_centers.update({w.id: w.carbon_id for w in shop.work_centers if w.carbon_id})
    m.processes.update({p.id: p.carbon_id for p in shop.processes if p.carbon_id})
    m.tools.update({t.id: t.carbon_item for t in shop.tools if t.carbon_item})
    for f in shop.finishes:
        terms = {"supplier_process_id": f.carbon_supplier_process_id, "lead_days": f.lead_days,
                 "minimum_cost": f.minimum_cost}
        terms = {k: v for k, v in terms.items() if v is not None}
        base = m.outside.get(f.work_center_id)
        if f.cost_basis == "per_part":
            if f.unit_cost is not None:
                terms["unit_cost"] = f.unit_cost
        elif terms or (base is not None and base.unit_cost is not None):
            # REM-OT-0558: a finish priced per lot / kg / m2 has no per-part cost, so the
            # explicit None clears a stale per-part unit_cost the mapping file carries for
            # the same work center instead of leaving it on the released outside process.
            terms["unit_cost"] = None
        if terms:
            m.outside[f.work_center_id] = (base or OutsideProcess()).model_copy(update=terms)
    return m


def _coerce_overhead_rate(v: Any) -> float | None:
    """Coerce an overhead rate: numeric (never bool or str), finite, and non-negative."""
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        return None
    val = float(v)
    if not math.isfinite(val) or val < 0.0:
        return None
    return val


def overhead_rate(wc) -> float:
    """The overhead rate a work center created in Carbon gets: the shop's
    ``physics.overhead_rate_per_hr``, 0 when its rates already include overhead or none is set."""
    rate = shop_overhead(wc)
    return 0.0 if rate is None else rate


# ---------------------------------------------------------------- stock line

# Carbon unit-of-measure code -> how one part's blank is counted in it.
EACH_UOMS = {"EA", "PC", "PCS", "EACH"}
LENGTH_UOMS_MM = {"MM": 1.0, "CM": 10.0, "M": 1000.0, "IN": 25.4, "FT": 304.8}
MASS_UOMS_KG = {"G": 0.001, "KG": 1.0, "LB": 0.45359237}
QTY_DP = 4

STOCK_FLAG = "stock line:"  # every stock-line flag starts with this


def _parse_stock_dims(raw_dims: Any) -> tuple[float, float, float] | None:
    if raw_dims is None:
        return None
    try:
        items = list(raw_dims)
    except TypeError:
        return None
    if len(items) != 3:
        return None
    parsed: list[float] = []
    for item in items:
        if isinstance(item, bool) or not isinstance(item, (int, float, Decimal)):
            return None
        val = float(item)
        if not math.isfinite(val) or val <= 0.0:
            return None
        parsed.append(val)
    return (parsed[0], parsed[1], parsed[2])


def stock_spec(draft: Draft, shop: ShopConfig | None) -> tuple[dict | None, str | None]:
    """What the part is cut from: (spec, None) or (None, flag)."""
    from mfgr.routing.shop import resolve_material

    geo = draft.geometry
    if shop is None:
        return None, f"{STOCK_FLAG} no shop config to resolve the material"
    mat = resolve_material(draft.part.material, shop)
    if mat is None:
        return None, (f"{STOCK_FLAG} material {draft.part.material!r} is not in the shop material list; "
                      "no stock line written")
    dims = _parse_stock_dims(getattr(geo, "stock_size_mm", None))
    if dims is None:
        return None, f"{STOCK_FLAG} invalid stock_size_mm {getattr(geo, 'stock_size_mm', None)!r}"
    length, a, b = dims
    if not (math.isfinite(mat.density_g_cm3) and mat.density_g_cm3 > 0.0):
        return None, f"{STOCK_FLAG} invalid density {mat.density_g_cm3!r} for material {mat.code!r}"
    if geo.stock == StockKind.bar_round:
        volume = math.pi / 4.0 * a * a * length
    else:
        volume = length * a * b
    return {
        "material_code": mat.code,
        "stock": geo.stock.value,
        "size_mm": [round(length, 1), round(a, 1), round(b, 1)],
        "length_mm": round(length, 1),
        "mass_kg": round(volume / 1000.0 * mat.density_g_cm3 / 1000.0, QTY_DP),
    }, None


def stock_quantity(spec: dict, uom: str | None) -> float | None:
    """Quantity of the material item one part uses, in the item's unit; None if the unit
    is not one we can count a blank in."""
    u = (uom or "").strip().upper()
    if u in EACH_UOMS:
        return 1.0
    if u in LENGTH_UOMS_MM:
        return round(spec["length_mm"] / LENGTH_UOMS_MM[u], QTY_DP)
    if u in MASS_UOMS_KG:
        return round(spec["mass_kg"] / MASS_UOMS_KG[u], QTY_DP)
    return None


def stock_tag(spec: dict) -> dict:
    """The part of the spec stored on the Carbon line (and compared on read-back)."""
    return {"stock": True, "material_code": spec["material_code"], "kind": spec["stock"],
            "size_mm": spec["size_mm"]}


def mapping_fingerprint(mapping: CarbonMapping, draft: Draft, shop: ShopConfig | None) -> dict:
    """The parts of the mapping a release of ``draft`` depends on (stock material, outside
    terms). Stored on the released version, so a later mapping change (purchasing maps the
    supplier, the admin maps the material) makes the next release write a new version
    instead of counting the flagged one as current."""
    spec, _ = stock_spec(draft, shop)
    kinds = {wc.id: wc.kind for wc in (shop.work_centers if shop else [])}
    outside = sorted({o.work_center_id for o in draft.routing.operations if kinds.get(o.work_center_id) == "outside"})
    return {
        "material": mapping.materials.get(spec["material_code"]) if spec else None,
        "outside": {wc: (mapping.outside[wc].model_dump(mode="json") if wc in mapping.outside else None)
                    for wc in outside},
    }


# ---------------------------------------------------------------- overhead

def shop_overhead(wc) -> float | None:
    """The work center's plant overhead rate per hour from the shop config
    (``physics.overhead_rate_per_hr``, from the shop CSV), or None when the shop did not give
    one. A routing default is never sent to Carbon as the shop's overhead. A work center whose
    rates already include overhead (shop file ``rates_include_overhead``) has no separate rate."""
    if getattr(wc, "rates_include_overhead", False):
        return None
    v = (wc.physics or {}).get("overhead_rate_per_hr")
    return _coerce_overhead_rate(v)


def rates_include_overhead(shop) -> bool:
    """The shop config says its labor and machine rates are fully burdened (plant overhead
    included), so the overhead is mapped as 0 and needs no separate rate."""
    return bool(getattr(shop, "rates_include_overhead", False))


def overhead_warning(wc, carbon_rate, burdened: bool = False) -> str | None:
    """A release warning about the work center's overhead, or None when it is mapped and agrees.
    ``burdened``: the shop config says its rates include overhead. Carbon's own rate is never
    changed. A work center's own ``rates_include_overhead`` counts as burdened too."""
    burdened = burdened or bool(getattr(wc, "rates_include_overhead", False))
    ours = shop_overhead(wc)
    try:
        have = None if carbon_rate is None else float(carbon_rate)
    except (TypeError, ValueError):
        have = None
    if ours is None and burdened:
        if have:
            return (f"work center {wc.id}: Carbon adds overheadRate {have!r} on top of our rates, which the "
                    "shop config says already include overhead; Carbon kept")
        return None
    if ours is None:
        if not have:
            return (f"work center {wc.id}: overhead unmapped (no overhead_rate_per_hr in our shop config, "
                    "overheadRate is 0 in Carbon); Carbon's costs for it carry no overhead. Give the rate, "
                    "or set rates_include_overhead if the shop's rates are fully burdened")
        return None  # Carbon's admin set one; ours has none to compare
    if have is None or abs(have - ours) > 0.005:
        return (f"work center {wc.id}: overheadRate is {have!r} in Carbon, {ours!r} in our shop config; "
                "Carbon kept")
    return None


# ---------------------------------------------------------------- approval record

#: PartInput fields that name a file on the machine a draft was made on. They never enter the
#: content hash, so the same logical draft hashes the same on every machine (REM-OT-0557).
PART_PATH_FIELDS = {"step_path", "drawing_pdf", "cut_dxf_path", "dxf_file"}


def content_hash(draft: Draft) -> str:
    """sha256 over what a release puts into Carbon: part identity, operations, characteristics,
    stock. Machine-local paths are left out so the same draft hashes the same everywhere."""
    body = {
        "part": draft.part.model_dump(mode="json", exclude=PART_PATH_FIELDS),
        "stock": {"kind": draft.geometry.stock.value, "size_mm": list(draft.geometry.stock_size_mm)},
        "operations": [o.model_dump(mode="json", exclude={"confidence"})
                       for o in sorted(draft.routing.operations, key=lambda o: o.seq)],
        "characteristics": [c.model_dump(mode="json", exclude={"confidence"})
                            for c in sorted(draft.inspection.characteristics, key=lambda c: c.id)],
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def approval_record(draft: Draft) -> dict:
    """Who approved which content, written onto the Carbon make-method version."""
    return {"draft_id": draft.id, "approved_by": draft.approved_by, "approved_at": draft.approved_at,
            "content_hash": content_hash(draft), "signed_sha256": draft.approval_sha256}


DRAWING_FLAG = "drawing:"  # the flag a release carries when the drawing is not attached

# set while a draft approved as "release without drawing" is released: the drawing review then
# fails, so no PDF/DXF goes to Carbon, without touching the signed draft (its hash must still match)
_DRAWING_WITHHELD: contextvars.ContextVar[bool] = contextvars.ContextVar("drawing_withheld", default=False)


@contextlib.contextmanager
def drawing_withheld(on: bool = True):
    """Within this block the drawing review fails: the approver released the part without the drawing."""
    token = _DRAWING_WITHHELD.set(bool(on))
    try:
        yield
    finally:
        _DRAWING_WITHHELD.reset(token)

_REVIEWS_MAXSIZE = 256
_REVIEWS_LOCK = threading.Lock()
_REVIEWS: OrderedDict[tuple, tuple[bool, str]] = OrderedDict()
_DOC_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _sanitize_doc_token(raw: str | None, field: str, *, allow_empty: bool = False) -> str:
    s = "" if raw is None else str(raw).strip()
    if not s:
        if allow_empty:
            return ""
        raise ValueError(f"invalid {field} {raw!r} for published document name")
    if ".." in s or "\x00" in s or "\\" in s:
        raise ValueError(f"unsafe {field} {raw!r} for published document name")
    if _DOC_TOKEN_RE.fullmatch(s) is None:
        s = re.sub(r"[^A-Za-z0-9_-]+", "-", s).strip("-")
        if not s or _DOC_TOKEN_RE.fullmatch(s) is None:
            raise ValueError(f"invalid {field} {raw!r} for published document name")
    return s


def _cache_review(key: tuple, value: tuple[bool, str]) -> None:
    with _REVIEWS_LOCK:
        _REVIEWS[key] = value
        if isinstance(_REVIEWS, OrderedDict):
            _REVIEWS.move_to_end(key)
        while len(_REVIEWS) > _REVIEWS_MAXSIZE:
            if isinstance(_REVIEWS, OrderedDict):
                _REVIEWS.popitem(last=False)
            else:
                _REVIEWS.pop(next(iter(_REVIEWS)))


def drawing_review(draft: Draft) -> tuple[bool, str]:
    """(passed, why) for the drawing sheet. It passes only when the generator's own checks
    passed (``drawing.confidence.ready``) and the drawing checker (``mfgr.drawing_lint``)
    finds 0 critical, 0 major and at most 2 minor problems on the SVG. No SVG on this
    machine, or no checker, is not a pass. Inside :func:`drawing_withheld` it never passes."""
    if _DRAWING_WITHHELD.get():
        return False, "approved as release without drawing: the sheet has not passed the checker gate"
    d = draft.drawing
    if attached_drawing(draft):
        return True, "the shop's own drawing PDF is attached"
    if not d.confidence.ready:
        why = "; ".join(d.confidence.reasons[:2]) or "not marked ready"
        return False, f"the drawing generator's checks did not pass ({why})"
    svg = Path(d.svg_path) if d.svg_path else None
    if svg is None:
        return False, "no drawing SVG on this machine to review"
    try:
        if not svg.is_file():
            return False, "no drawing SVG on this machine to review"
        st = svg.stat()
        resolved = str(svg.resolve())
    except OSError:
        return False, "no drawing SVG on this machine to review"
    try:
        from mfgr.drawing_lint import lint, verdict
    except ImportError:  # pragma: no cover - the checker ships with the package
        return False, "drawing checker not available"
    key = (resolved, st.st_mtime_ns, st.st_size,
           hashlib.sha256(json.dumps([d.model_dump(mode="json"), draft.inspection.model_dump(mode="json"),
                                      draft.geometry.model_dump(mode="json")], sort_keys=True).encode()).hexdigest())
    with _REVIEWS_LOCK:
        cached = _REVIEWS.get(key)
        if cached is not None:
            if isinstance(_REVIEWS, OrderedDict):
                _REVIEWS.move_to_end(key)
            return cached
    try:
        ok, n = verdict(lint(str(svg), plan=draft.inspection, drawing=d, geometry=draft.geometry))
    except Exception as e:  # noqa: BLE001 - an unreadable sheet is not a pass
        res = (False, f"drawing checker could not read the sheet ({type(e).__name__}: {e})")
    else:
        found = f"{n['critical']} critical, {n['major']} major, {n['minor']} minor"
        res = (ok, f"drawing checker {'passed' if ok else 'failed'}: {found}")
    _cache_review(key, res)
    return res


def attached_drawing(draft: Draft) -> str | None:
    """The shop's own drawing PDF the engineer attached, when the file is on this machine."""
    p = getattr(draft.part, "drawing_pdf", None)
    return p if p and Path(p).is_file() else None


def drawing_flags(draft: Draft) -> list[str]:
    """The release flag when the drawing PDF/DXF are held back (empty when they go to Carbon)."""
    ok, why = drawing_review(draft)
    if ok:
        return []
    return [f"{DRAWING_FLAG} PDF/DXF not attached, the drawing has not passed review ({why}); "
            "only the STEP is in Carbon until it does"]


def document_names(draft: Draft, drawing_ok: bool | None = None) -> dict[str, str]:
    """Published file name -> local path, for the files that exist: the STEP, and the drawing
    PDF/DXF only when the drawing passed review (:func:`drawing_review`)."""
    if drawing_ok is None:
        drawing_ok = drawing_review(draft)[0]
    pn = _sanitize_doc_token(draft.part.part_number, "part_number")
    rev = _sanitize_doc_token(draft.part.revision, "revision", allow_empty=True)
    out: dict[str, str] = {}
    files = [("model.step", draft.part.step_path)]
    own = attached_drawing(draft)
    if own:  # the shop's own drawing goes in place of the generated sheet
        files = [("drawing.pdf", own), *files]
    elif drawing_ok:
        files = [("drawing.pdf", draft.drawing.pdf_path), ("drawing.dxf", draft.drawing.dxf_path), *files]
    for suffix, path in files:
        if path and Path(path).is_file():
            out[f"{pn}_rev{rev}_{suffix}"] = path
    return out
