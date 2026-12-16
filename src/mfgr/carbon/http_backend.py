"""Carbon API v1 backend (production path).

Every call is ``POST {base_url}/api/v1/{module}/{operation}`` with the JSON body
``{"args": {...}}`` and ``Authorization: Bearer crbn_...``. Operation names and
argument fields are interface facts read from Carbon's published operation list;
none of Carbon's code is used here.

Design points:

* **Rate limits.** Carbon allows 20 requests/min per key and 60/min per company.
  A token bucket (default 18/min, burst 1) keeps us under the per-key limit in
  any 60 s window. A 429 pauses the bucket for ``Retry-After`` seconds.
* **Retries.** 429 is always retried (the request was refused, nothing ran).
  Reads and idempotent writes (update by id, delete, activate) are retried with
  backoff on 5xx, timeouts and dropped connections. A *create* that fails in a
  way where it may have run (5xx, timeout, connection dropped after sending)
  is never blindly resent: it raises :class:`CarbonAmbiguousWrite`, and the
  method that issued it looks the record up again before creating.
* **Idempotency.** Calls are not transactional, so every method is
  lookup-then-create: a part by part number + revision, the Draft make-method
  version by status, operations by Op No (``order``) inside the Draft method,
  our inspection plan by its name, characteristics by label. If the customer
  defines a custom field for it (``draft_id_custom_field``), our draft id is
  also written into the part's and operations' ``customFields`` as an audit
  trail; correctness never depends on it.
* **Draft first, activate last.** Operations and characteristics are written
  into Draft versions, verified by reading them back, and only then activated.
* **Same record as the DB backend.** The stock line is a ``methodMaterial``
  tagged ``customFields.mfgr.stock``; the approval record, release flags and
  mapping fingerprint go into ``customFields.mfgr.release`` on the first
  operation (the API has no write for a make method's custom fields); the
  drawing and STEP are uploaded as item files through
  ``items/createItemDocumentUploadUrl`` (a presigned URL; no storage key).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import math
import os
import random
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal, ROUND_HALF_UP
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

from mfgr.carbon.base import CarbonBackend
from mfgr.carbon import floor as floor_mod
from mfgr.carbon.floor import char_labels, doc_text, feature_description, feature_type, paragraph_doc
from mfgr.carbon.mapping import (STOCK_FLAG, CarbonMapping, approval_record, document_names, drawing_flags,
                                 load_mapping, mapping_fingerprint, overhead_rate, overhead_warning,
                                 rates_include_overhead, stock_quantity, stock_spec, stock_tag, with_shop)
from mfgr.model import Characteristic, Operation, PartInput, SamplingRule, ShopConfig

log = logging.getLogger(__name__)

_URL_QUERY_RE = re.compile(r"((?:https?://|/)[^\s'\"?]+)\?[^\s'\"]+")
_TOKEN_PARAM_RE = re.compile(
    r"([?&]?(?:token|sig|signature|X-Amz-Signature|X-Amz-Security-Token|X-Amz-Credential)=)[^&\s'\"]+",
    re.IGNORECASE,
)


def _scrub_url_secrets(text: str, extra_urls: tuple[str, ...] = ()) -> str:
    out = str(text)
    for raw_url in extra_urls:
        if not raw_url:
            continue
        parts = urlsplit(raw_url)
        if parts.query:
            clean = urlunsplit((parts.scheme, parts.netloc, parts.path, "<redacted>", ""))
            out = out.replace(raw_url, clean)
            out = out.replace(parts.query, "<redacted>")
    out = _URL_QUERY_RE.sub(r"\1?<redacted>", out)
    out = _TOKEN_PARAM_RE.sub(r"\1<redacted>", out)
    return out


class _UrlTokenFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _scrub_url_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    _scrub_url_secrets(str(a)) if isinstance(a, (str, httpx.URL)) else a
                    for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (_scrub_url_secrets(str(v)) if isinstance(v, (str, httpx.URL)) else v)
                    for k, v in record.args.items()
                }
        return True

MFGR_KEY = "mfgr"  # our key inside customFields (the DB backend uses the same)
TIME_DP = 2  # methodOperation setupTime/laborTime/machineTime are NUMERIC(.., 2) in Carbon
_TIME_QUANT = Decimal(10) ** -TIME_DP


def round_carbon_time(value: float | None) -> float | None:
    """Round operation times half-up to Carbon's 2-decimal SQL precision."""
    if value is None:
        return None
    v = float(value)
    if not math.isfinite(v):
        return v
    return float(Decimal(str(v)).quantize(_TIME_QUANT, rounding=ROUND_HALF_UP))


OSP_FIELDS = ("operationSupplierProcessId", "operationLeadTime", "operationMinimumCost", "operationUnitCost")

PLAN_NAME = "Routing inspection plan (mfgr)"
"""Name of the inspection plan we own on each item (Carbon may also auto-create
its own plan from a model's PMI; the name keeps the two apart)."""

# ---------------------------------------------------------------- errors


class CarbonError(Exception):
    """Base class for every failure raised by this backend."""


class CarbonConfigError(CarbonError):
    """Our input cannot be mapped onto the customer's Carbon (e.g. a missing work center)."""


class CarbonApiError(CarbonError):
    """Carbon answered with a refusal (4xx), or retries ran out."""

    def __init__(self, op: str, status: int | None, message: str, category: str | None = None,
                 body: Any = None):
        self.op = op
        self.status = status
        self.category = category
        self.message = _scrub_url_secrets(message)
        self.body = body
        where = f"HTTP {status}" if status is not None else "no response"
        cat = f" {category}" if category else ""
        super().__init__(f"Carbon call {op} failed ({where}{cat}): {self.message}")


class CarbonRetriesExhausted(CarbonApiError):
    """Transient failures (429/5xx/network) persisted past the retry budget."""


class CarbonAmbiguousWrite(CarbonError):
    """A non-idempotent write failed after it may have been applied."""

    def __init__(self, op: str, cause: str):
        self.op = op
        self.cause = cause
        super().__init__(f"Carbon call {op} may or may not have been applied: {cause}")


class CarbonVerifyError(CarbonError):
    """Records read back after a write do not match what was written."""


# ---------------------------------------------------------------- request models
# Field names and enums from Carbon's operation inputs. ``extra="forbid"`` so a
# typo on our side fails here, not as a silent no-op in Carbon.

Factor = Literal[
    "Hours/Piece", "Hours/100 Pieces", "Hours/1000 Pieces", "Minutes/Piece",
    "Minutes/100 Pieces", "Minutes/1000 Pieces", "Pieces/Hour", "Pieces/Minute",
    "Seconds/Piece", "Total Hours", "Total Minutes",
]
OperationType = Literal["Process", "Assembly", "Inspection", "Outside Processing"]
StepType = Literal["Value", "Measurement", "Checkbox", "Timestamp", "Person", "List", "File",
                   "Task", "Inspection"]
SamplingPlanType = Literal["All", "First", "Percentage", "AQL"]
InspectionLevel = Literal["I", "II", "III", "S1", "S2", "S3", "S4"]
Severity = Literal["Normal", "Tightened", "Reduced"]
CLIENT_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(_Args):
    pass


class GetPartsArgs(_Args):
    limit: int | None = None
    offset: int = 0
    search: str | None = None


class CreatePartArgs(_Args):
    id: str = Field(min_length=1, max_length=255)  # the part number
    revision: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    replenishmentSystem: Literal["Buy", "Make", "Buy and Make"]
    defaultMethodType: Literal["Purchase to Order", "Pull from Inventory", "Make to Order"]
    itemTrackingType: Literal["Inventory", "Non-Inventory", "Serial", "Batch"]
    unitOfMeasureCode: str = Field(min_length=1)
    lotSize: float | None = Field(default=None, ge=0)
    customFields: dict[str, Any] | None = None


MethodType = Literal["Make to Order", "Pull from Inventory", "Purchase to Order"]
SourcingType = Literal["Drop Ship", "Ship from Inventory", "Specified"]


class RevisionItem(_Args):
    """The item a new revision is copied from, as ``items/getItem`` returns it (every field
    is required by ``items/createRevision``; most may be null)."""
    model_config = ConfigDict(extra="ignore")
    companyId: str | None
    id: str
    name: str
    type: Literal["Consumable", "Fixture", "Material", "Part", "Service", "Tool"]
    modelUploadId: str | None
    description: str | None
    unitOfMeasureCode: str | None
    readableId: str
    defaultMethodType: MethodType | None
    itemTrackingType: Literal["Batch", "Inventory", "Non-Inventory", "Serial"]
    mpn: str | None
    replenishmentSystem: Literal["Buy", "Buy and Make", "Make"]
    sourcingType: SourcingType
    thumbnailPath: str | None


class CreateRevisionArgs(_Args):
    item: RevisionItem
    revision: str = Field(min_length=1)
    active: bool | None = None


class ItemIdArgs(_Args):
    itemId: str


class IdArgs(_Args):
    id: str


class GetMaterialsArgs(_Args):
    limit: int | None = None
    offset: int = 0
    search: str | None = None


class MethodMaterialArgs(_Args):
    makeMethodId: str
    order: float = Field(ge=0)
    itemType: Literal["Consumable", "Material", "Part"]
    methodType: MethodType
    sourcingType: SourcingType
    quantity: float = Field(gt=0)
    unitOfMeasureCode: str = Field(min_length=1)
    itemId: str
    kit: bool | None = None
    customFields: dict[str, Any] | None = None
    id: str | None = None


class UpdateMethodMaterialArgs(MethodMaterialArgs):
    id: str


class ItemDocumentArgs(_Args):
    itemId: str
    name: str = Field(min_length=1)


class ProcessIdArgs(_Args):
    processId: str


class CreateMethodVersionArgs(_Args):
    copyFromId: str = Field(min_length=1)
    version: float = Field(ge=0)


class MakeMethodIdArgs(_Args):
    makeMethodId: str


class MethodOperationArgs(_Args):
    makeMethodId: str
    order: float = Field(ge=0)
    operationOrder: Literal["After Previous", "With Previous"]
    operationType: OperationType
    processId: str = Field(min_length=1)
    workCenterId: str | None = None
    procedureId: str | None = None
    inspectionDocumentId: str | None = None
    description: str
    setupUnit: Factor | None = None
    setupTime: float | None = Field(default=None, ge=0)
    laborUnit: Factor | None = None
    laborTime: float | None = Field(default=None, ge=0)
    machineUnit: Factor | None = None
    machineTime: float | None = Field(default=None, ge=0)
    operationSupplierProcessId: str | None = None
    operationMinimumCost: float | None = Field(default=None, ge=0)
    operationUnitCost: float | None = Field(default=None, ge=0)
    operationLeadTime: float | None = Field(default=None, ge=0)
    customFields: dict[str, Any] | None = None
    id: str | None = None


class UpdateMethodOperationArgs(MethodOperationArgs):
    id: str


class UpsertInspectionDocumentArgs(_Args):
    partId: str = Field(min_length=1)
    name: str | None = None
    id: str | None = None


class CopyFromIdArgs(_Args):
    copyFromId: str


class _FeatureFields(_Args):
    description: str | None = None
    nominalValue: str | None = None
    tolerancePlus: str | None = None
    toleranceMinus: str | None = None
    unit: str | None = None
    type: StepType | None = None
    samplingPlanType: SamplingPlanType | None = None
    samplingSampleSize: int | None = Field(default=None, gt=0)
    samplingPercentage: float | None = Field(default=None, gt=0, le=100)
    samplingAql: float | None = Field(default=None, gt=0)
    samplingInspectionLevel: InspectionLevel | None = None
    samplingSeverity: Severity | None = None
    gaugeTypeId: str | None = None


class FeatureCreate(_FeatureFields):
    id: str | None = Field(default=None, pattern=CLIENT_ID_PATTERN)
    tempId: str | None = None
    pageNumber: int = Field(ge=1)
    label: str = Field(min_length=1)


class FeatureUpdate(_FeatureFields):
    id: str = Field(min_length=1)
    pageNumber: int | None = Field(default=None, ge=1)
    label: str | None = Field(default=None, min_length=1)


class FeaturesPayload(_Args):
    create: list[FeatureCreate] = Field(default_factory=list)
    update: list[FeatureUpdate] = Field(default_factory=list)
    delete: list[str] = Field(default_factory=list)


class SaveInspectionDocumentArgs(_Args):
    inspectionDocumentId: str
    features: FeaturesPayload | None = None


class InspectionDocumentIdArgs(_Args):
    inspectionDocumentId: str


class CreateProcessArgs(_Args):
    name: str = Field(min_length=1)
    processType: OperationType
    defaultStandardFactor: Factor | None = None
    completeAllOnScan: bool = False
    batchable: bool = False
    requiresAbility: bool = False


class CreateWorkCenterArgs(_Args):
    name: str = Field(min_length=1)
    description: str
    defaultStandardFactor: Factor
    laborRate: float = Field(ge=0)
    machineRate: float = Field(ge=0)
    overheadRate: float = Field(ge=0)
    locationId: str = Field(min_length=1)
    processes: list[str] | None = None
    alwaysOn: bool = False


class SetWorkInstructionArgs(_Args):
    id: str
    text: str  # Markdown; Carbon stores it as its rich text. Empty clears it.


class GetToolsArgs(_Args):
    limit: int | None = None
    offset: int = 0
    search: str | None = None


class MethodOperationToolArgs(_Args):
    operationId: str
    toolId: str
    quantity: float = Field(gt=0)
    id: str | None = None


class UpdateMethodOperationToolArgs(MethodOperationToolArgs):
    id: str


class MethodOperationStepArgs(_Args):
    operationId: str
    name: str = Field(min_length=1)
    description: str | dict[str, Any]
    type: StepType
    minValue: float | None = None
    maxValue: float | None = None
    sortOrder: float | None = None
    id: str | None = None


class UpdateMethodOperationStepArgs(MethodOperationStepArgs):
    id: str


class StepSlideArgs(_Args):
    stepId: str
    imagePath: str
    caption: str | None = None
    sortOrder: float | None = None
    size: Literal["large", "medium", "small"] | None = None
    id: str | None = None


class UpdateStepSlideArgs(StepSlideArgs):
    id: str


Kind = Literal["read", "write", "create"]
"""read: no side effect. write: safe to resend (update by id, delete, activate).
create: may duplicate if resent after an ambiguous failure."""

OPERATIONS: dict[str, tuple[type[_Args], Kind]] = {
    "items/getParts": (GetPartsArgs, "read"),
    "items/createPart": (CreatePartArgs, "create"),
    "items/createRevision": (CreateRevisionArgs, "create"),
    "items/getMakeMethods": (ItemIdArgs, "read"),
    "items/createMethodVersion": (CreateMethodVersionArgs, "create"),
    "items/activateMethodVersion": (IdArgs, "write"),
    "items/getMethodOperationsByMakeMethodId": (MakeMethodIdArgs, "read"),
    "items/createMethodOperation": (MethodOperationArgs, "create"),
    "items/updateMethodOperation": (UpdateMethodOperationArgs, "write"),
    "items/deleteMethodOperation": (IdArgs, "write"),
    "items/getItem": (IdArgs, "read"),
    "items/getMaterials": (GetMaterialsArgs, "read"),
    "items/getMethodMaterialsByMakeMethod": (MakeMethodIdArgs, "read"),
    "items/createMethodMaterial": (MethodMaterialArgs, "create"),
    "items/updateMethodMaterial": (UpdateMethodMaterialArgs, "write"),
    "items/deleteMethodMaterial": (IdArgs, "write"),
    "items/getItemFiles": (ItemIdArgs, "read"),
    "items/createItemDocumentUploadUrl": (ItemDocumentArgs, "write"),  # mints a URL; safe to repeat
    "items/setMethodOperationWorkInstruction": (SetWorkInstructionArgs, "write"),  # replaces: safe to repeat
    "items/getTools": (GetToolsArgs, "read"),
    # Verified against Carbon OpenAPI + scripts/gen_carbon_ops.py: getTool accepts ItemIdArgs (itemId).
    "items/getTool": (ItemIdArgs, "read"),
    "items/createMethodOperationTool": (MethodOperationToolArgs, "create"),
    "items/updateMethodOperationTool": (UpdateMethodOperationToolArgs, "write"),
    "items/deleteMethodOperationTool": (IdArgs, "write"),
    "items/createMethodOperationStep": (MethodOperationStepArgs, "create"),
    "items/updateMethodOperationStep": (UpdateMethodOperationStepArgs, "write"),
    "items/deleteMethodOperationStep": (IdArgs, "write"),
    "items/createMethodOperationStepSlide": (StepSlideArgs, "create"),
    "items/updateMethodOperationStepSlide": (UpdateStepSlideArgs, "write"),
    "items/deleteMethodOperationStepSlide": (IdArgs, "write"),
    "purchasing/getSupplierProcessesByProcess": (ProcessIdArgs, "read"),
    "quality/getInspectionDocumentsForItem": (ItemIdArgs, "read"),
    "quality/upsertInspectionDocument": (UpsertInspectionDocumentArgs, "create"),
    "quality/createInspectionDocumentVersion": (CopyFromIdArgs, "create"),
    "quality/saveInspectionDocument": (SaveInspectionDocumentArgs, "create"),
    "quality/getInspectionFeatures": (InspectionDocumentIdArgs, "read"),
    "quality/activateInspectionDocumentVersion": (IdArgs, "write"),
    "quality/getGaugeTypesList": (NoArgs, "read"),
    "resources/getProcessesList": (NoArgs, "read"),
    "resources/getWorkCentersList": (NoArgs, "read"),
    "resources/getLocationsList": (NoArgs, "read"),
    "resources/createProcess": (CreateProcessArgs, "create"),
    "resources/createWorkCenter": (CreateWorkCenterArgs, "create"),
}
"""Every Carbon operation this backend calls: request model and retry class.
``scripts/gen_carbon_ops.py --check`` compares these against a live OpenAPI spec."""

REQUEST_MODELS: dict[str, type[_Args]] = {op: m for op, (m, _) in OPERATIONS.items()}


# ---------------------------------------------------------------- rate limiting


class TokenBucket:
    """Thread-safe token bucket: ``rate`` tokens per ``per`` seconds, at most ``capacity`` banked.

    With capacity C the bucket admits at most ``C + rate`` requests in any
    window of ``per`` seconds, so the default (18/min, capacity 1) stays under
    Carbon's 20/min per key even when idle time has filled the bucket.
    """

    def __init__(self, rate: float = 18.0, per: float = 60.0, capacity: float = 1.0,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        if rate <= 0 or per <= 0 or capacity < 1:
            raise ValueError("rate and per must be > 0 and capacity >= 1")
        self.rate = rate
        self.per = per
        self.capacity = capacity
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._tokens = capacity
        self._last = clock()
        self._blocked_until = 0.0

    def _refill(self, now: float) -> None:
        self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate / self.per)
        self._last = now

    def acquire(self, max_wait_s: float | None = None) -> float:
        """Take one token, sleeping as needed. Returns seconds waited."""
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                self._refill(now)
                if now >= self._blocked_until and self._tokens >= 1:
                    self._tokens -= 1
                    return waited
                need = max(self._blocked_until - now,
                           (1 - self._tokens) * self.per / self.rate, 0.0)
            wait = max(need, 0.001)
            if max_wait_s is not None and waited + wait > max_wait_s:
                raise TimeoutError(f"rate limit wait ({waited + wait:.3f}s) would exceed deadline ({max_wait_s:.3f}s)")
            self._sleep(wait)
            waited += wait

    def pause(self, seconds: float) -> None:
        """Server said slow down: no token until ``seconds`` from now, and drain the bank."""
        with self._lock:
            now = self._clock()
            self._refill(now)
            self._blocked_until = max(self._blocked_until, now + max(seconds, 0.0))
            self._tokens = 0.0


# ---------------------------------------------------------------- helpers

_PER_PIECE_TO_MIN: dict[str, float] = {
    "Minutes/Piece": 1.0, "Hours/Piece": 60.0, "Seconds/Piece": 1 / 60,
    "Minutes/100 Pieces": 1 / 100, "Minutes/1000 Pieces": 1 / 1000,
    "Hours/100 Pieces": 60 / 100, "Hours/1000 Pieces": 60 / 1000,
    "Total Minutes": 1.0, "Total Hours": 60.0,
}


def to_minutes(value: Any, unit: str | None, default_unit: str | None) -> float:
    """Convert a Carbon time + unit (``factor`` enum) to minutes."""
    if value is None:
        return 0.0
    v = float(value)
    if not math.isfinite(v) or v < 0:
        raise CarbonConfigError(f"invalid Carbon time value {value!r}")
    resolved_unit = unit or default_unit
    if not resolved_unit:
        raise CarbonConfigError("Carbon time unit is missing and no default_unit was provided")
    if resolved_unit in _PER_PIECE_TO_MIN:
        return v * _PER_PIECE_TO_MIN[resolved_unit]
    if resolved_unit in ("Pieces/Hour", "Pieces/Minute"):
        if v <= 0:
            raise CarbonConfigError(f"rate unit {resolved_unit!r} requires value > 0, got {value!r}")
        return (60.0 if resolved_unit == "Pieces/Hour" else 1.0) / v
    raise ValueError(f"unknown Carbon time unit {resolved_unit!r}")


def fmt_num(x: float) -> str:
    """Decimal text for Carbon's text tolerance columns, never exponent form."""
    s = f"{x:.9f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def parse_num(s: Any) -> float | None:
    if s is None or s == "":
        return None
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _as_float(val: Any, context: str, default: float | None = 0.0) -> float:
    if val is None or val == "":
        if default is not None:
            return default
        raise CarbonApiError(context, None, f"expected numeric value, got {val!r}")
    parsed = parse_num(val)
    if parsed is None:
        raise CarbonApiError(context, None, f"expected numeric value, got {val!r}")
    return parsed


def _as_int_order(val: Any, context: str) -> int:
    return int(round(_as_float(val, context, 0.0)))


def _cf_equal(a: Any, b: Any) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_cf_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_cf_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, (int, float)) and not isinstance(b, bool):
        return _close(float(a), float(b))
    return a == b


def sampling_to_carbon(rule: SamplingRule) -> dict[str, Any]:
    """Map our sampling rule onto Carbon's per-feature sampling columns.

    Carbon supports only ``All``, ``First``, ``Percentage`` and ``AQL``: ``every_n`` maps to
    ``Percentage`` (100/n); ``first_last`` maps to ``First`` with n samples (default 2); ``aql``
    maps to ``AQL`` at General level II, Normal.
    """
    blank: dict[str, Any] = {
        "samplingPlanType": None, "samplingSampleSize": None, "samplingPercentage": None,
        "samplingAql": None, "samplingInspectionLevel": None, "samplingSeverity": None,
    }
    if rule.kind == "all":
        return {**blank, "samplingPlanType": "All"}
    if rule.kind == "first_last":
        n = 2 if rule.n is None else rule.n
        if n <= 0:
            raise CarbonConfigError(f"sampling rule 'first_last' requires n > 0, got {n!r}")
        return {**blank, "samplingPlanType": "First", "samplingSampleSize": n}
    if rule.kind == "every_n":
        n = 1 if rule.n is None else rule.n
        if n <= 0:
            raise CarbonConfigError(f"sampling rule 'every_n' requires n > 0, got {n!r}")
        return {**blank, "samplingPlanType": "Percentage", "samplingPercentage": round(100.0 / n, 6)}
    if rule.kind == "aql":
        if not rule.aql or rule.aql <= 0:
            raise CarbonConfigError("sampling rule 'aql' needs a positive aql value")
        return {**blank, "samplingPlanType": "AQL", "samplingAql": rule.aql,
                "samplingInspectionLevel": "II", "samplingSeverity": "Normal"}
    raise CarbonConfigError(f"unknown sampling rule {rule.kind!r}")


def _norm_rev(r: Any) -> str:
    """Carbon treats '0', '' and NULL as the initial revision."""
    s = "" if r is None else str(r).strip()
    return "" if s in ("", "0") else s


def _rows(data: Any) -> list[dict]:
    """A list answer is either a bare array or ``{results|rows|data: [...], count}``."""
    if data is None:
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("results", "rows", "data"):
            if isinstance(data.get(key), list):
                return data[key]
    raise CarbonError(f"expected a list from Carbon, got {type(data).__name__}")


def _key(s: Any) -> str:
    return " ".join(str(s or "").split()).casefold()


def _close(a: float | None, b: float | None, tol: float = 1e-6) -> bool:
    if a is None or b is None:
        return a is b
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def _fields(v: Any) -> dict:
    """A ``customFields`` value as a dict (Carbon may hand JSON back as text)."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return dict(v) if isinstance(v, dict) else {}


def _ours(row: dict) -> dict:
    """Our part of a row's ``customFields``."""
    v = _fields(row.get("customFields")).get(MFGR_KEY)
    return v if isinstance(v, dict) else {}


_CTYPES = {"pdf": "application/pdf", "dxf": "image/vnd.dxf", "step": "model/step", "png": "image/png",
           "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
_ITEM_TRACKING_TYPES = ("Inventory", "Non-Inventory", "Serial", "Batch")
_LOOPBACK_HOSTS = frozenset(("127.0.0.1", "localhost", "::1"))
_MAX_PAGES = 50


def _validate_upload_origin_or_url(raw: str, what: str) -> None:
    if raw.startswith("//"):
        raise CarbonConfigError(f"invalid {what} {raw!r}: protocol-relative URLs are not allowed")
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" and parts.netloc:
        return
    if parts.scheme == "http" and parts.netloc and host in _LOOPBACK_HOSTS:
        return
    raise CarbonConfigError(
        f"invalid {what} {raw!r}: must use https:// (or loopback http:// for local tests)"
    )


# ---------------------------------------------------------------- backend


class HttpBackend(CarbonBackend):
    """Carbon backend over the official API v1."""

    supports_release_context = True

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        *,
        rate_limit: float = 18.0,
        rate_period_s: float = 60.0,
        burst: float = 1.0,
        timeout_s: float = 30.0,
        max_attempts: int = 8,
        max_rate_limited: int = 200,
        backoff_base_s: float = 0.5,
        backoff_cap_s: float = 30.0,
        call_deadline_s: float = 900.0,
        ambiguity_rounds: int = 8,
        unit_of_measure: str = "EA",
        item_tracking_type: Literal["Inventory", "Non-Inventory", "Serial", "Batch"] = "Inventory",
        location_id: str | None = None,
        allow_create_resources: bool = False,
        draft_id_custom_field: str | None = None,
        approval_custom_field: str | None = None,
        mapping: CarbonMapping | None = None,
        signed_url_origin: str | None = None,
        bucket: TokenBucket | None = None,
        transport: httpx.BaseTransport | None = None,
        event_hooks: dict[str, list[Callable]] | None = None,
        rng: random.Random | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        api_key = api_key or os.environ.get("CARBON_API_KEY")
        if not api_key:
            raise CarbonConfigError("no Carbon API key: pass api_key or set CARBON_API_KEY")
        if item_tracking_type not in _ITEM_TRACKING_TYPES:
            raise CarbonConfigError(
                f"invalid item_tracking_type {item_tracking_type!r}; expected one of {_ITEM_TRACKING_TYPES}"
            )
        origin = signed_url_origin or os.environ.get("CARBON_SIGNED_URL_ORIGIN") or None
        if origin is not None:
            _validate_upload_origin_or_url(origin, "signed_url_origin")
        self.base_url = base_url.rstrip("/")
        self.bucket = bucket or TokenBucket(rate_limit, rate_period_s, burst)
        self.max_attempts = max_attempts
        self.max_rate_limited = max_rate_limited
        self.backoff_base_s = backoff_base_s
        self.backoff_cap_s = backoff_cap_s
        self.call_deadline_s = call_deadline_s
        self.ambiguity_rounds = ambiguity_rounds
        self.unit_of_measure = unit_of_measure
        self.item_tracking_type = item_tracking_type
        self.mapping = mapping or load_mapping()
        self.location_id = location_id or self.mapping.location_id
        self.allow_create_resources = allow_create_resources or self.mapping.create_missing
        self.draft_id_custom_field = draft_id_custom_field
        self.approval_custom_field = approval_custom_field
        # Thread-local release context prevents concurrent releases sharing one HttpBackend from interleaving.
        self._rel_local = threading.local()
        # A presigned upload URL is used as Carbon returns it. A self-hosted Carbon may sign
        # with an origin only its own containers can reach; ``signed_url_origin`` (e.g.
        # "https://carbon.example.com:54321") replaces scheme and host for the upload.
        self.signed_url_origin = origin
        self._rng = rng or random.Random()
        self._sleep = sleep
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=timeout_s,
            transport=transport,
            event_hooks=event_hooks or {},
        )
        try:
            # Uploads go to the presigned URL with no API key: the token in the URL is the grant.
            for _lname in ("httpx", "httpcore"):
                _lg = logging.getLogger(_lname)
                if _lg.level == logging.NOTSET:
                    _lg.setLevel(logging.WARNING)
                if not any(isinstance(f, _UrlTokenFilter) for f in _lg.filters):
                    _lg.addFilter(_UrlTokenFilter())
            self._upload_http = httpx.Client(timeout=max(timeout_s, 60.0), transport=transport)
        except BaseException:
            try:
                self._http.close()
            except Exception as close_exc:  # noqa: BLE001
                log.warning("closing HttpBackend HTTP client after init failure: %s", close_exc)
            raise
        self.uploads = 0  # files sent (for tests and the soak evidence)
        # counters (for ReleaseResult.calls and tests)
        self.calls = 0
        self.rate_limited = 0
        self.retries = 0
        self.ambiguous = 0
        self.warnings: list[str] = []
        self._gauge_types: dict[str, str] | None = None
        self._tool_cache: dict[str, str] = {}

    # ------------------------------------------------------------ release context (thread-local)

    def _rel_state(self) -> dict[str, Any]:
        state = getattr(self._rel_local, "state", None)
        if state is None:
            state = {
                "draft": None,
                "shop": None,
                "draft_id": None,
                "wc_kind": {},
                "inspection_plan_id": None,
                "file_paths": {},
                "floor_item_id": None,
            }
            self._rel_local.state = state
        return state

    @property
    def _draft(self) -> Any:
        return self._rel_state()["draft"]

    @_draft.setter
    def _draft(self, val: Any) -> None:
        self._rel_state()["draft"] = val

    @property
    def _shop(self) -> ShopConfig | None:
        return self._rel_state()["shop"]

    @_shop.setter
    def _shop(self, val: ShopConfig | None) -> None:
        self._rel_state()["shop"] = val

    @property
    def _draft_id(self) -> str | None:
        return self._rel_state()["draft_id"]

    @_draft_id.setter
    def _draft_id(self, val: str | None) -> None:
        self._rel_state()["draft_id"] = val

    @property
    def _wc_kind(self) -> dict[str, str]:
        return self._rel_state()["wc_kind"]

    @_wc_kind.setter
    def _wc_kind(self, val: dict[str, str]) -> None:
        self._rel_state()["wc_kind"] = val

    @property
    def _inspection_plan_id(self) -> str | None:
        return self._rel_state()["inspection_plan_id"]

    @_inspection_plan_id.setter
    def _inspection_plan_id(self, val: str | None) -> None:
        self._rel_state()["inspection_plan_id"] = val

    @property
    def _file_paths(self) -> dict[str, str]:
        return self._rel_state()["file_paths"]

    @_file_paths.setter
    def _file_paths(self, val: dict[str, str]) -> None:
        self._rel_state()["file_paths"] = val

    @property
    def _floor_item_id(self) -> str | None:
        return self._rel_state()["floor_item_id"]

    @_floor_item_id.setter
    def _floor_item_id(self, val: str | None) -> None:
        self._rel_state()["floor_item_id"] = val

    @contextmanager
    def release_context(self, **kwargs: Any) -> Iterator[None]:
        """Scoped release context preserving prior thread-local context on exit."""
        st = self._rel_state()
        snap = {
            "draft": st["draft"],
            "shop": st["shop"],
            "draft_id": st["draft_id"],
            "wc_kind": dict(st["wc_kind"]),
            "inspection_plan_id": st["inspection_plan_id"],
            "file_paths": dict(st["file_paths"]),
            "floor_item_id": st["floor_item_id"],
        }
        try:
            self.set_release_context(**kwargs)
            yield
        finally:
            self._rel_local.state = snap

    # ------------------------------------------------------------ plumbing

    def _active_mapping(self, shop: ShopConfig | None = None) -> CarbonMapping:
        s = shop if shop is not None else self._shop
        return with_shop(self.mapping, s) if s is not None else self.mapping

    def close(self) -> None:
        self._http.close()
        self._upload_http.close()

    def __enter__(self) -> HttpBackend:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def set_release_context(self, *, draft_id: str | None = None, shop: ShopConfig | None = None,
                            inspection_plan_id: str | None = None, draft: Any = None,
                            item_id: str | None = None, **_: Any) -> None:
        """Extra facts the base interface does not carry (used by ``release_via_queue``).
        ``item_id``: the part's item, which a resumed release has from its recorded steps
        (the setup pictures' slides name its item files)."""
        self._draft_id = draft_id
        if item_id:
            self._floor_item_id = item_id
        if shop is not None:
            self._shop = shop
            self._wc_kind = {wc.id: wc.kind for wc in shop.work_centers}
        self._inspection_plan_id = inspection_plan_id
        if draft is not None:
            self._draft = draft
        elif draft_id is not None and getattr(self._draft, "id", None) != draft_id:
            self._draft = None

    def _backoff(self, attempt: int) -> float:
        cap = min(self.backoff_cap_s, self.backoff_base_s * (2 ** (attempt - 1)))
        return self._rng.uniform(cap / 2, cap)

    @staticmethod
    def _retry_after(resp: httpx.Response) -> float | None:
        raw = resp.headers.get("Retry-After")
        if raw is None:
            return None
        try:
            return max(0.0, float(raw))
        except ValueError:  # silent-ok: not delta-seconds; the HTTP-date form is parsed next
            pass
        try:
            return max(0.0, parsedate_to_datetime(raw).timestamp() - time.time())
        except (TypeError, ValueError, IndexError, OverflowError):
            return None

    def _acquire_within_deadline(self, op: str, started: float, last: str) -> None:
        remaining = self.call_deadline_s - (time.monotonic() - started)
        if remaining <= 0:
            raise CarbonRetriesExhausted(op, None, f"deadline exceeded; last: {last}")
        try:
            if "max_wait_s" in inspect.signature(self.bucket.acquire).parameters:
                self.bucket.acquire(max_wait_s=remaining)
            else:
                self.bucket.acquire()
        except TimeoutError as e:
            raise CarbonRetriesExhausted(op, None, f"deadline exceeded waiting for rate limit; last: {last}") from e

    @staticmethod
    def _row_fp(row: dict) -> Any:
        ident = row.get("id") or row.get("itemId") or row.get("readableIdWithRevision") or row.get("readableId")
        if ident is not None:
            return ident
        return json.dumps(row, sort_keys=True, default=str)

    def _paginate_iter(self, op: str, args_fn: Callable[[int, int], _Args], what: str,
                       page_size: int = 100, max_pages: int = _MAX_PAGES) -> Iterator[list[dict]]:
        offset = 0
        seen: set[Any] = set()
        for page_num in range(1, max_pages + 1):
            got = _rows(self.call(op, args_fn(page_size, offset)))
            if not got:
                return
            fps = {self._row_fp(r) for r in got}
            if fps <= seen:
                raise CarbonApiError(op, None, f"pagination stalled while querying {what!r} at offset {offset}")
            seen |= fps
            yield got
            if len(got) < page_size:
                return
            if page_num >= max_pages:
                raise CarbonApiError(op, None, f"pagination exceeded {max_pages} pages while querying {what!r}")
            offset += page_size

    def call(self, op: str, args: _Args | None = None) -> Any:
        """Call one Carbon operation (``module/operation``) with retries; returns the decoded body."""
        if op not in OPERATIONS:
            raise CarbonConfigError(f"operation {op} is not in the known operation table")
        model, kind = OPERATIONS[op]
        if args is None:
            args = model()
        if type(args) is not model:
            raise TypeError(f"{op} takes {model.__name__}, got {type(args).__name__}")
        body = {"args": args.model_dump(mode="json", exclude_unset=True)}
        url = f"/api/v1/{op}"
        started = time.monotonic()
        attempt = 0
        limited = 0
        last = ""
        while True:
            self._acquire_within_deadline(op, started, last)
            self.calls += 1
            try:
                resp = self._http.post(url, json=body)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
                # never reached the server: safe to resend whatever the kind
                last = f"{type(e).__name__}: {e}"
                attempt += 1
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = f"{type(e).__name__}: {e}"
                if kind == "create":
                    self.ambiguous += 1
                    raise CarbonAmbiguousWrite(op, last) from e
                attempt += 1
            else:
                status = resp.status_code
                if status == 429:
                    limited += 1
                    self.rate_limited += 1
                    if limited > self.max_rate_limited:
                        raise CarbonRetriesExhausted(op, 429, f"rate limited {limited} times")
                    wait = self._retry_after(resp)
                    self.bucket.pause(wait if wait is not None else self._backoff(min(limited, 6)))
                    last = "429 rate limited"
                    continue
                if status >= 500:
                    last = f"HTTP {status}: {resp.text[:200]}"
                    if kind == "create":
                        self.ambiguous += 1
                        raise CarbonAmbiguousWrite(op, last)
                    attempt += 1
                elif status >= 400:
                    raise self._refusal(op, resp)
                else:
                    if not resp.content:
                        return None
                    try:
                        return resp.json()
                    except ValueError as e:
                        raise CarbonApiError(op, status, f"response is not JSON: {resp.text[:200]}") from e
            if attempt >= self.max_attempts:
                raise CarbonRetriesExhausted(op, None, f"{attempt} attempts; last: {last}")
            self.retries += 1
            self._sleep(self._backoff(attempt))

    @staticmethod
    def _refusal(op: str, resp: httpx.Response) -> CarbonApiError:
        body: Any = None
        message = resp.text[:500]
        category = None
        try:
            body = resp.json()
        except ValueError:  # silent-ok: a non-JSON body; its text (above) is the message
            pass
        if isinstance(body, dict):
            message = str(body.get("message") or body.get("error") or message)
            data = body.get("data")
            if isinstance(data, dict):
                category = data.get("category")
                issues = data.get("issues")
                if issues:
                    message += " " + "; ".join(
                        f"{'.'.join(map(str, i.get('path', [])))}: {i.get('message')}"
                        for i in issues if isinstance(i, dict))
        return CarbonApiError(op, resp.status_code, message, category, body)

    def _ensure(self, what: str, lookup: Callable[[], str | None],
                create: Callable[[], str | None]) -> str:
        """Lookup-then-create, repeated while a create's outcome is unknown."""
        last: Exception | None = None
        for _ in range(self.ambiguity_rounds):
            found = lookup()
            if found:
                return found
            try:
                made = create()
            except CarbonAmbiguousWrite as e:
                last = e
                continue
            except CarbonApiError as e:
                if e.status == 409:  # someone (maybe our lost earlier attempt) made it
                    last = e
                    continue
                raise
            if made:
                return made
        raise CarbonError(f"could not confirm {what} after {self.ambiguity_rounds} rounds; last: {last}")

    def _tag(self, extra: dict[str, Any] | None = None) -> dict[str, Any] | None:
        out: dict[str, Any] = {}
        if self.draft_id_custom_field and self._draft_id:
            out[self.draft_id_custom_field] = self._draft_id
        if self.approval_custom_field and self._draft is not None:
            a = approval_record(self._draft)
            out[self.approval_custom_field] = (f"approved by {a['approved_by']} at {a['approved_at']}; "
                                               f"draft {a['draft_id']}; sha256 {a['content_hash']}")
        if not out:
            return None
        return {**out, **(extra or {})}

    # ------------------------------------------------------------ shop

    def _location(self) -> str:
        """The location new work centers go into: configured, or the company's only one."""
        if self.location_id:
            return self.location_id
        locs = _rows(self.call("resources/getLocationsList"))
        if not locs:
            raise CarbonConfigError("Carbon has no location to put new work centers in")
        if len(locs) > 1:
            raise CarbonConfigError(
                f"Carbon has {len(locs)} locations ({', '.join(str(l.get('name')) for l in locs)}); "
                "set location_id in the Carbon mapping")
        self.location_id = locs[0]["id"]
        return self.location_id

    def _master_diffs(self, what: str, ours: str, row: dict, wants: dict[str, Any]) -> None:
        for field, want in wants.items():
            if field not in row or row[field] is None:
                continue
            have = row[field]
            same = _close(float(have), float(want)) if isinstance(want, float) else have == want
            if not same:
                self.warnings.append(f"{what} {ours} (Carbon {row.get('id')}): {field} is {have!r} in Carbon, "
                                     f"{want!r} in our shop config; Carbon kept")

    def ensure_shop(self, shop: ShopConfig) -> dict[str, str]:
        """Map our processes and work centers onto existing Carbon records.

        The admin's mapping (``mapping.processes`` / ``mapping.work_centers``, our id ->
        Carbon id) comes first; otherwise a record with the same name is used and a
        warning asks for it to be mapped. Carbon's names and rates are never changed;
        differences become warnings. Returns ``{work_center_id: carbon_id,
        "process:<process_id>": carbon_id}``. Missing records are created only with
        ``allow_create_resources=True`` or ``mapping.create_missing`` (creating master
        data needs the customer's approval).
        """
        self._wc_kind = {wc.id: wc.kind for wc in shop.work_centers}
        self._shop = shop
        self.warnings = []
        out: dict[str, str] = {}
        missing: list[str] = []

        def process_rows() -> list[dict]:
            return _rows(self.call("resources/getProcessesList"))

        def wc_rows() -> list[dict]:
            return _rows(self.call("resources/getWorkCentersList"))

        def processes() -> dict[str, str]:
            return {_key(p.get("name")): p["id"] for p in process_rows()}

        def work_centers() -> dict[str, str]:
            return {_key(w.get("name")): w["id"] for w in wc_rows()}

        def resolve(kind: str, ours: str, name: str, rows: list[dict], mapped: dict[str, str]) -> dict | None:
            by_id = {r.get("id"): r for r in rows}
            cid = mapped.get(ours)
            if cid:
                if cid not in by_id:
                    raise CarbonConfigError(f"mapped {kind} {ours} -> {cid} does not exist in Carbon")
                return by_id[cid]
            hits = [r for r in rows if _key(r.get("name")) == _key(name)]
            if len(hits) > 1:
                raise CarbonConfigError(f"{len(hits)} Carbon {kind}s are named {name!r}; map {ours} by id")
            if hits:
                self.warnings.append(f"{kind} {ours} matched Carbon {hits[0].get('id')} by name; "
                                     "add it to the Carbon mapping")
                return hits[0]
            return None

        active_mapping = self._active_mapping(shop)
        prows = process_rows()
        seen: set[str] = set()
        for wc in shop.work_centers:
            if wc.process_id in seen:
                continue
            seen.add(wc.process_id)
            prow = resolve("process", wc.process_id, wc.process_name, prows, active_mapping.processes)
            pid = prow["id"] if prow else None
            if prow is not None:
                self._master_diffs("process", wc.process_id, prow, {"name": wc.process_name})
            if pid is None and self.allow_create_resources:
                ptype = {"outside": "Outside Processing", "inspect": "Inspection",
                         "cmm": "Inspection"}.get(wc.kind, "Process")
                args = CreateProcessArgs(name=wc.process_name, processType=ptype,
                                         defaultStandardFactor="Minutes/Piece")
                pid = self._ensure(
                    f"process {wc.process_name!r}",
                    lambda name=wc.process_name: processes().get(_key(name)),
                    lambda a=args: (self.call("resources/createProcess", a) or {}).get("id"))
            if pid is None:
                missing.append(f"process {wc.process_name!r} (ours: {wc.process_id})")
            else:
                out[f"process:{wc.process_id}"] = pid

        wrows = wc_rows()
        for wc in shop.work_centers:
            wrow = resolve("work center", wc.id, wc.name, wrows, active_mapping.work_centers)
            wid = wrow["id"] if wrow else None
            if wrow is not None:
                self._master_diffs("work center", wc.id, wrow, {
                    "name": wc.name, "laborRate": float(wc.labor_rate_per_hr),
                    "machineRate": float(wc.machine_rate_per_hr)})
                note = overhead_warning(wc, wrow.get("overheadRate"), rates_include_overhead(self._shop))
                if note:
                    self.warnings.append(note)
            pid = out.get(f"process:{wc.process_id}")
            if wid is None and self.allow_create_resources and pid is not None:
                args = CreateWorkCenterArgs(
                    name=wc.name, description=f"{wc.kind} work center",
                    defaultStandardFactor="Minutes/Piece", laborRate=wc.labor_rate_per_hr,
                    machineRate=wc.machine_rate_per_hr, overheadRate=overhead_rate(wc), locationId=self._location(),
                    processes=[pid])
                wid = self._ensure(
                    f"work center {wc.name!r}",
                    lambda name=wc.name: work_centers().get(_key(name)),
                    lambda a=args: (self.call("resources/createWorkCenter", a) or {}).get("id"))
                if wid is not None:
                    note = overhead_warning(wc, overhead_rate(wc), rates_include_overhead(shop))
                    if note:
                        self.warnings.append(note)
            if wid is None:
                missing.append(f"work center {wc.name!r} (ours: {wc.id})")
            else:
                out[wc.id] = wid
        if missing:
            raise CarbonConfigError(
                "Carbon is missing shop records (create them in Carbon or allow creation): "
                + ", ".join(missing))
        return out

    # ------------------------------------------------------------ part

    def _find_item(self, part_number: str, revision: str) -> tuple[str | None, str | None]:
        """Return (item id of this revision, item id of any revision of the part)."""
        want = _norm_rev(revision)
        any_rev: str | None = None
        for rows in self._paginate_iter(
            "items/getParts",
            lambda page, offset: GetPartsArgs(search=part_number, limit=page, offset=offset),
            part_number,
        ):
            for row in rows:
                if str(row.get("readableId", row.get("id"))) != part_number:
                    continue
                revs = row.get("revisions") or []
                if not revs and row.get("itemId"):
                    revs = [{"id": row["itemId"], "revision": row.get("revision")}]
                for r in revs:
                    if r.get("id"):
                        any_rev = any_rev or r["id"]
                    if _norm_rev(r.get("revision")) == want and r.get("id"):
                        return r["id"], r["id"]
                any_rev = any_rev or row.get("itemId")
        return None, any_rev

    def upsert_part(self, part: PartInput) -> str:
        """Find the item for (part number, revision), creating the part or revision if missing."""
        pn, rev = part.part_number, part.revision

        def lookup() -> str | None:
            return self._find_item(pn, rev)[0]

        def create() -> str | None:
            _, other = self._find_item(pn, rev)
            if other is not None:  # part exists, this revision does not: copy that item
                res = self.call("items/createRevision",
                                CreateRevisionArgs(item=RevisionItem(**self._item(other)), revision=rev))
            else:
                kw: dict[str, Any] = dict(
                    id=pn, revision=rev, name=(part.description or pn)[:255],
                    replenishmentSystem="Make", defaultMethodType="Make to Order",
                    itemTrackingType=self.item_tracking_type, unitOfMeasureCode=self.unit_of_measure)
                if part.description:
                    kw["description"] = part.description
                if part.quantity:
                    kw["lotSize"] = float(part.quantity)
                if (cf := self._tag()) is not None:
                    kw["customFields"] = cf
                res = self.call("items/createPart", CreatePartArgs(**kw))
            return (res or {}).get("id")

        return self._ensure(f"item {pn} rev {rev}", lookup, create)

    def _item(self, item_id: str) -> dict:
        rec = self.call("items/getItem", IdArgs(id=item_id))
        if isinstance(rec, dict) and "id" not in rec and isinstance(rec.get("data"), dict):
            rec = rec["data"]
        if not isinstance(rec, dict) or not rec.get("id"):
            raise CarbonApiError("items/getItem", None, f"item {item_id} not returned")
        return rec

    # ------------------------------------------------------------ make method

    def _methods(self, item_id: str) -> list[dict]:
        return _rows(self.call("items/getMakeMethods", ItemIdArgs(itemId=item_id)))

    def draft_make_method(self, item_id: str) -> str:
        """Return the item's editable Draft version, creating one (copied from the current) if needed.

        A Draft owned by a change notice (``changeOrderId`` set) is never used.
        """
        self._floor_item_id = item_id  # the item whose files the operations' slides name

        def lookup() -> str | None:
            drafts = [m for m in self._methods(item_id)
                      if m.get("status") == "Draft" and not m.get("changeOrderId")]
            if not drafts:
                return None
            return max(drafts, key=lambda m: float(m.get("version") or 0))["id"]

        def create() -> str | None:
            mms = self._methods(item_id)
            if not mms:
                raise CarbonApiError("items/getMakeMethods", None,
                                     f"item {item_id} has no make method to copy a version from")
            active = [m for m in mms if m.get("status") == "Active"]
            source = max(active or mms, key=lambda m: float(m.get("version") or 0))
            version = max(float(m.get("version") or 0) for m in mms) + 1
            self.call("items/createMethodVersion",
                      CreateMethodVersionArgs(copyFromId=source["id"], version=version))
            return None  # the answer's shape is not relied on: look the Draft up again

        return self._ensure(f"Draft make method for item {item_id}", lookup, create)

    def _list_ops(self, make_method_id: str) -> list[dict]:
        return _rows(self.call("items/getMethodOperationsByMakeMethodId",
                               MakeMethodIdArgs(makeMethodId=make_method_id)))

    def _supplier_processes(self, carbon_process_id: str) -> dict[str, dict]:
        rows = _rows(self.call("purchasing/getSupplierProcessesByProcess",
                               ProcessIdArgs(processId=carbon_process_id)))
        return {r["id"]: r for r in rows if r.get("id")}

    def _outside_args(self, op: Operation, carbon_process_id: str, flags: list[str]) -> dict[str, Any]:
        """Supplier process, lead time and costs for an outside operation: the mapping first,
        then the Carbon supplier process. The API takes no empty number, so a value we do not
        know is not sent; Carbon then shows its default (0) and a flag says so."""
        terms = self._active_mapping().outside.get(op.work_center_id)
        where = f"op {op.seq} outside processing ({op.work_center_id})"
        out: dict[str, Any] = {}
        if terms is None or not terms.supplier_process_id:
            flags.append(f"{where}: no supplier process mapped; supplier, lead time and cost are not sent "
                         "(Carbon shows 0) for purchasing to fill in Carbon")
            return out
        sp = self._supplier_processes(carbon_process_id).get(terms.supplier_process_id)
        if sp is None:
            flags.append(f"{where}: mapped supplier process {terms.supplier_process_id} is not a supplier "
                         f"process for Carbon process {carbon_process_id}")
        else:
            out["operationSupplierProcessId"] = sp["id"]
        lead = None
        if terms.lead_days is not None:
            lead = float(terms.lead_days)
        elif sp is not None and (parse_num(sp.get("leadTime")) or 0) > 0:
            lead = parse_num(sp.get("leadTime"))
        if lead is None:
            flags.append(f"{where}: lead time is not set (not mapped, Carbon supplier process has 0); "
                         "not sent, Carbon shows 0")
        else:
            out["operationLeadTime"] = lead
        if terms.minimum_cost is not None:
            out["operationMinimumCost"] = float(terms.minimum_cost)
        elif sp is not None and parse_num(sp.get("minimumCost")) is not None:
            out["operationMinimumCost"] = parse_num(sp.get("minimumCost"))
        if terms.unit_cost is not None:
            out["operationUnitCost"] = float(terms.unit_cost)
        else:
            flags.append(f"{where}: unit cost is not set; not sent, Carbon shows 0")
        return out

    def _op_args(self, make_method_id: str, op: Operation, wc_map: dict[str, str],
                 flags: list[str] | None = None) -> dict[str, Any]:
        wc = wc_map.get(op.work_center_id)
        if wc is None:
            raise CarbonConfigError(f"op {op.seq}: work center {op.work_center_id!r} is not mapped to Carbon")
        proc = wc_map.get(f"process:{op.process_id}") or wc_map.get(op.process_id)
        if proc is None:
            raise CarbonConfigError(f"op {op.seq}: process {op.process_id!r} is not mapped to Carbon")
        kind = self._wc_kind.get(op.work_center_id)
        op_type = "Process"
        insp = None
        if kind == "outside":
            op_type = "Outside Processing"
        elif kind in ("inspect", "cmm") and self._inspection_plan_id:
            op_type, insp = "Inspection", self._inspection_plan_id
        if op.seq < 0:
            raise CarbonConfigError(f"op {op.seq}: negative sequence number")
        args: dict[str, Any] = dict(
            makeMethodId=make_method_id, order=op.seq, operationOrder="After Previous",
            operationType=op_type, processId=proc, workCenterId=wc, description=op.description,
            setupTime=round_carbon_time(op.setup_min), setupUnit="Total Minutes",
            laborTime=round_carbon_time(op.run_min_per_part), laborUnit="Minutes/Piece",
            machineTime=round_carbon_time(op.machine_min_per_part), machineUnit="Minutes/Piece")
        if insp:
            args["inspectionDocumentId"] = insp
        if op_type == "Outside Processing":
            args.update(self._outside_args(op, proc, flags if flags is not None else []))
        cf = self._tag({"mfgrSeq": op.seq}) or {}
        cf[MFGR_KEY] = {"workCenterId": op.work_center_id, "processId": op.process_id}
        args["customFields"] = cf
        return args

    @staticmethod
    def normalize_operation(row: dict) -> dict[str, Any]:
        """A Carbon methodOperation row in our units (minutes)."""
        return {
            "seq": _as_int_order(row.get("order"), "normalize_operation.order"),
            "work_center_id": row.get("workCenterId"),
            "process_id": row.get("processId"),
            "description": row.get("description") or "",
            "operation_type": row.get("operationType"),
            "inspection_document_id": row.get("inspectionDocumentId"),
            "setup_min": to_minutes(row.get("setupTime"), row.get("setupUnit"), "Total Hours"),
            "run_min_per_part": to_minutes(row.get("laborTime"), row.get("laborUnit"), "Hours/Piece"),
            "machine_min_per_part": to_minutes(row.get("machineTime"), row.get("machineUnit"), "Hours/Piece"),
            "supplier_process_id": row.get("operationSupplierProcessId"),
            "lead_time_days": parse_num(row.get("operationLeadTime")),
            "minimum_cost": parse_num(row.get("operationMinimumCost")),
            "unit_cost": parse_num(row.get("operationUnitCost")),
            **({"floor": HttpBackend.normalize_floor(row)} if "methodOperationStep" in row else {}),
        }

    @staticmethod
    def normalize_floor(row: dict) -> dict[str, Any]:
        """The operation's setup sheet, tool lines and steps (with slides), as read back."""
        return {
            "work_instruction": row.get("workInstruction"),
            "record": _ours(row).get("floor"),
            "tools": [{"tool_id": t.get("toolId"), "quantity": parse_num(t.get("quantity"))}
                      for t in row.get("methodOperationTool") or []],
            "steps": [{"name": st.get("name"), "type": st.get("type"), "min": parse_num(st.get("minValue")),
                       "max": parse_num(st.get("maxValue")), "description": st.get("description"),
                       "slides": [{"image_path": sl.get("imagePath"), "caption": sl.get("caption")}
                                  for sl in st.get("methodOperationStepSlide") or []]}
                      for st in sorted(row.get("methodOperationStep") or [],
                                       key=lambda x: (parse_num(x.get("sortOrder")) or 0, str(x.get("id"))))],
        }

    @staticmethod
    def _op_matches(row: dict, args: dict[str, Any]) -> bool:
        n = HttpBackend.normalize_operation(row)
        have_cf = _fields(row.get("customFields"))
        return (
            n["seq"] == _as_int_order(args["order"], "_op_matches.order")
            and n["work_center_id"] == args["workCenterId"]
            and n["process_id"] == args["processId"]
            and n["description"] == args["description"]
            and n["operation_type"] == args["operationType"]
            and (n["inspection_document_id"] or None) == args.get("inspectionDocumentId")
            and (row.get("operationOrder") or "After Previous") == args["operationOrder"]
            and _close(n["setup_min"], args["setupTime"])
            and _close(n["run_min_per_part"], args["laborTime"])
            and _close(n["machine_min_per_part"], args["machineTime"])
            and all(row.get(f) == args[f] if f == "operationSupplierProcessId"
                    else _close(parse_num(row.get(f)), args[f])
                    for f in OSP_FIELDS if f in args)
            and all(_cf_equal(have_cf.get(k), v) for k, v in (args.get("customFields") or {}).items())
        )

    @staticmethod
    def _stale_osp(row: dict, args: dict[str, Any]) -> bool:
        """The row carries outside-processing terms we no longer send (the API cannot clear a
        number), so it is replaced rather than updated."""
        return any(f not in args and row.get(f) not in (None, "", 0, 0.0, "0") for f in OSP_FIELDS)

    def _update_op(self, row: dict, args: dict[str, Any]) -> None:
        """Update by id, keeping custom fields that are not ours (set in Carbon)."""
        cf = {**_fields(row.get("customFields")), **(args.get("customFields") or {})}
        self.call("items/updateMethodOperation",
                  UpdateMethodOperationArgs(**{**args, "customFields": cf, "id": row["id"]}))

    def _release_record(self, flags: list[str]) -> dict[str, Any]:
        """Approval, flags and mapping fingerprint (``customFields.mfgr.release`` on the first op)."""
        d = self._draft
        return {"approval": approval_record(d) if d is not None else None, "flags": list(flags),
                "mapping": mapping_fingerprint(self._active_mapping(), d, self._shop) if d is not None else None}

    def replace_operations(self, make_method_id: str, ops: list[Operation],
                           wc_map: dict[str, str]) -> list[str]:
        """Make the Draft method's operations exactly ``ops`` (matched by Op No, ``order``), write
        the stock line, and put the release record on the first operation."""
        desired = sorted(ops, key=lambda o: o.seq)
        seqs = [o.seq for o in desired]
        if len(set(seqs)) != len(seqs):
            raise CarbonConfigError(f"duplicate operation sequence numbers: {seqs}")
        flags: list[str] = []
        stock = self._stock_want(make_method_id, flags)
        wanted = {o.seq: self._op_args(make_method_id, o, wc_map, flags) for o in desired}
        view = None
        tool_ids: dict[str, str | None] = {}
        if self._draft is not None:
            flags += drawing_flags(self._draft)
            view = floor_mod.floor_view(self._draft, self._shop, self._active_mapping())
            if isinstance(getattr(view, "ops", None), dict):
                bad_floor_ops: list[int] = []
                for seq, vo in view.ops.items():
                    tools_map = getattr(vo, "tools", None)
                    if not isinstance(tools_map, dict):
                        bad_floor_ops.append(seq)
                        continue
                    for r in tools_map.values():
                        if r and r not in tool_ids:
                            tool_ids[r] = self._tool_item_id(r)
                if bad_floor_ops:
                    log.warning("make method %s: malformed floor view ops %s; skipping floor metadata",
                                make_method_id, sorted(bad_floor_ops))
                    flags.append(f"{floor_mod.TOOLS_FLAG} malformed floor view for ops {sorted(bad_floor_ops)}")
                    view = None
                else:
                    flags += view.flags + floor_mod.missing_tool_flag(view, {
                        k: r for o in view.ops.values() for k, r in o.tools.items() if r and not tool_ids.get(r)})
                    for seq, args in wanted.items():
                        if seq in view.ops:
                            vo = view.ops[seq]
                            args["customFields"][MFGR_KEY]["floor"] = floor_mod.tool_record(
                                vo, {k: tool_ids.get(r) for k, r in vo.tools.items() if r})
            else:
                log.warning("make method %s: floor_view returned invalid ops; skipping floor metadata", make_method_id)
                view = None
        if wanted:
            wanted[min(wanted)]["customFields"][MFGR_KEY]["release"] = self._release_record(flags)

        existing = self._list_ops(make_method_id)
        prev_floor = {_as_int_order(r.get("order"), "replace_operations.order"): (_ours(r).get("floor") or {})
                      for r in existing}
        by_seq: dict[int, dict] = {}
        extras: list[dict] = []
        for row in sorted(existing, key=lambda r: (_as_float(r.get("order"), "replace_operations.order"),
                                                   str(r.get("id")))):
            s = _as_int_order(row.get("order"), "replace_operations.order")
            if s in wanted and s not in by_seq and not self._stale_osp(row, wanted[s]):
                by_seq[s] = row
            else:
                extras.append(row)

        for row in extras:  # delete first: frees Op Nos, never leaves surplus ops
            self._delete_op(row["id"])

        ops_snapshot: list[dict] | None = None

        def _lookup_op_after_first(seq: int) -> Callable[[], str | None]:
            first = [True]

            def look() -> str | None:
                nonlocal ops_snapshot
                if first[0]:  # already listed in existing; skip extra read on initial create attempt
                    first[0] = False
                    return None
                if ops_snapshot is None:
                    ops_snapshot = self._list_ops(make_method_id)
                for r in ops_snapshot:
                    if _as_int_order(r.get("order"), "replace_operations.lookup") == seq:
                        return r["id"]
                return None

            return look

        for seq, args in wanted.items():
            row = by_seq.get(seq)
            if row is not None:
                if not self._op_matches(row, args):
                    self._update_op(row, args)
                    ops_snapshot = None
                continue

            def _create_op(a=args) -> str | None:
                nonlocal ops_snapshot
                ops_snapshot = None
                return (self.call("items/createMethodOperation", MethodOperationArgs(**a)) or {}).get("id")

            self._ensure(f"operation {seq} on make method {make_method_id}",
                         _lookup_op_after_first(seq), _create_op)

        self._write_stock_line(make_method_id, stock)
        ids = self._verify_ops(make_method_id, wanted)
        if view is not None:
            self._write_floor(make_method_id, view, tool_ids, prev_floor)
        return ids

    # ------------------------------------------------------------ shop floor: sheet, tools, steps

    def _tool_item_id(self, readable: str) -> str | None:
        """The Carbon item id of the active Tool item with this readable id, or None."""
        if readable in self._tool_cache:
            return self._tool_cache[readable]
        rows: list[dict] = []
        for got in self._paginate_iter(
            "items/getTools",
            lambda page, offset: GetToolsArgs(search=readable, limit=page, offset=offset),
            readable,
        ):
            rows += got
        exact = [r for r in rows if r.get("readableIdWithRevision") == readable]
        hits = exact or [r for r in rows if r.get("readableId") == readable]
        found = None
        if len(hits) > 1 or (
            hits and not exact and isinstance(hits[0].get("revisions"), list) and len(hits[0]["revisions"]) > 1
        ):
            msg = f"{floor_mod.TOOLS_FLAG} more than one Tool item is {readable!r} in Carbon; map one revision"
            log.warning(msg)
            if msg not in self.warnings:
                self.warnings.append(msg)
            return None
        if len(hits) == 1:
            tid = hits[0].get("itemId") or hits[0].get("id")
            if tid:
                rec = self.call("items/getTool", ItemIdArgs(itemId=tid))
                if isinstance(rec, dict) and "id" not in rec and isinstance(rec.get("data"), dict):
                    rec = rec["data"]
                if isinstance(rec, dict) and rec.get("id") and rec.get("active") is not False:
                    found = rec["id"]
        if found is not None:
            self._tool_cache[readable] = found
        return found

    def _op_rows(self, make_method_id: str) -> dict[int, dict]:
        out: dict[int, dict] = {}
        for r in sorted(self._list_ops(make_method_id), key=lambda r: str(r.get("id"))):
            out.setdefault(_as_int_order(r.get("order"), "_op_rows.order"), r)
        return out

    def _image_path(self, name: str) -> str:
        """Where Carbon stored an item file: the path its upload URL names."""
        if self._file_paths.get(name):
            return self._file_paths[name]
        if not self._floor_item_id:
            raise CarbonConfigError(f"no item to find {name} on")
        signed = self.call("items/createItemDocumentUploadUrl",
                           ItemDocumentArgs(itemId=self._floor_item_id, name=name))
        path = (signed or {}).get("path") if isinstance(signed, dict) else None
        if not path:
            raise CarbonApiError("items/createItemDocumentUploadUrl", None, f"no path for {name}")
        self._file_paths[name] = path
        return path

    def _create_child(self, what: str, lookup: Callable[[], str | None], create: Callable[[], str | None]) -> str:
        """Create a tool line, step or slide; look it up first only after an ambiguous create."""
        first = [True]

        def look() -> str | None:
            if first[0]:  # the caller just listed it: not there
                first[0] = False
                return None
            return lookup()

        return self._ensure(what, look, create)

    def _step_row(self, make_method_id: str, seq: int, sid: str | None = None, name: str | None = None) -> dict | None:
        r = self._op_rows(make_method_id).get(seq) or {}
        return next((x for x in r.get("methodOperationStep") or []
                     if (sid is not None and x.get("id") == sid) or (name is not None and x.get("name") == name)), None)

    def _write_floor(self, make_method_id: str, view: Any, tool_ids: dict[str, str | None],
                     prev: dict[int, dict]) -> None:
        """Setup sheet, tool lines and steps (with the setup picture) on each operation. Only what
        differs is written; tool lines and steps that are not ours are left alone."""
        rows = self._op_rows(make_method_id)
        for seq, vo in sorted(view.ops.items()):
            row = rows.get(seq)
            if row is None:
                raise CarbonVerifyError(f"op {seq} missing after writing the operations")
            op_id = row["id"]
            if doc_text(row.get("workInstruction")) != vo.text:
                self.call("items/setMethodOperationWorkInstruction", SetWorkInstructionArgs(id=op_id, text=vo.markdown))
            self._write_tools(make_method_id, seq, row, vo, tool_ids, prev.get(seq) or {})
            self._write_steps(make_method_id, seq, row, vo, prev.get(seq) or {})

    def _write_tools(self, mm: str, seq: int, row: dict, vo: Any, tool_ids: dict[str, str | None],
                     prev: dict) -> None:
        op_id = row["id"]
        want: list[str] = []
        for r in vo.tools.values():
            tid = tool_ids.get(r) if r else None
            if tid and tid not in want:
                want.append(tid)
        ours_before = {v[1] for v in (prev.get("tools") or {}).values() if isinstance(v, list) and len(v) > 1}
        ours_readables = {v[0] for v in (prev.get("tools") or {}).values() if isinstance(v, list) and len(v) > 1} | {
            r for r in vo.tools.values() if r
        }
        kept: set[str] = set()
        for t in sorted(row.get("methodOperationTool") or [], key=lambda t: str(t.get("id"))):
            tid = t.get("toolId")
            nested = t.get("tool") if isinstance(t.get("tool"), dict) else t.get("item")
            t_readable = None
            if isinstance(nested, dict):
                t_readable = nested.get("readableIdWithRevision") or nested.get("readableId")
            if not t_readable:
                t_readable = t.get("readableIdWithRevision") or t.get("readableId")
            if tid in want and tid not in kept:
                kept.add(tid)
                if parse_num(t.get("quantity")) != 1:
                    self.call("items/updateMethodOperationTool", UpdateMethodOperationToolArgs(
                        id=t["id"], operationId=op_id, toolId=tid, quantity=1))
            elif tid in want or tid in ours_before or (t_readable and t_readable in ours_readables):
                self._delete_quiet("items/deleteMethodOperationTool", t["id"])
        for tid in want:
            if tid in kept:
                continue

            def lookup(tid=tid) -> str | None:
                r = self._op_rows(mm).get(seq) or {}
                return next((t["id"] for t in r.get("methodOperationTool") or [] if t.get("toolId") == tid), None)

            self._create_child(f"tool {tid} on op {seq}", lookup, lambda tid=tid: (self.call(
                "items/createMethodOperationTool",
                MethodOperationToolArgs(operationId=op_id, toolId=tid, quantity=1)) or {}).get("id"))

    def _write_steps(self, mm: str, seq: int, row: dict, vo: Any, prev: dict) -> None:
        op_id = row["id"]
        names = {st.name for st in vo.steps}
        ours = names | set(prev.get("steps") or [])
        by_name: dict[str, dict] = {}
        for st in sorted(row.get("methodOperationStep") or [], key=lambda x: str(x.get("id"))):
            n = st.get("name")
            if n in names and n not in by_name:
                by_name[n] = st
            elif n in ours:
                self._delete_quiet("items/deleteMethodOperationStep", st["id"])
        for st in vo.steps:
            have = by_name.get(st.name)
            fields = dict(operationId=op_id, name=st.name, description=paragraph_doc(st.description),
                          type=st.type, minValue=st.min, maxValue=st.max, sortOrder=float(st.sort))
            slides: list[dict] = []
            if have is None:
                sid = self._create_child(
                    f"step {st.name!r} on op {seq}",
                    lambda name=st.name: (self._step_row(mm, seq, name=name) or {}).get("id"),
                    lambda f=fields: (self.call("items/createMethodOperationStep",
                                                MethodOperationStepArgs(**f)) or {}).get("id"))
            else:
                sid = have["id"]
                same = (have.get("type") == st.type and _close(parse_num(have.get("minValue")), st.min)
                        and _close(parse_num(have.get("maxValue")), st.max)
                        and doc_text(have.get("description")) == " ".join(st.description.split())
                        and _close(parse_num(have.get("sortOrder")), float(st.sort)))
                if not same:
                    self.call("items/updateMethodOperationStep", UpdateMethodOperationStepArgs(**{**fields, "id": sid}))
                slides = list(have.get("methodOperationStepSlide") or [])
            keep = None
            for sl in sorted(slides, key=lambda x: str(x.get("id"))):
                if st.image and keep is None and str(sl.get("imagePath") or "").split("/")[-1] == st.image:
                    keep = sl
                else:
                    self._delete_quiet("items/deleteMethodOperationStepSlide", sl["id"])
            if not st.image:
                continue
            if keep is None:
                def look_slide(sid=sid) -> str | None:
                    s_ = self._step_row(mm, seq, sid=sid) or {}
                    return next((x["id"] for x in s_.get("methodOperationStepSlide") or []), None)

                self._create_child(f"picture on step {st.name!r}", look_slide, lambda sid=sid, st=st: (self.call(
                    "items/createMethodOperationStepSlide", StepSlideArgs(
                        stepId=sid, imagePath=self._image_path(st.image), caption=st.caption or "",
                        sortOrder=1.0, size="large")) or {}).get("id"))
            elif (keep.get("caption") or "") != (st.caption or ""):
                self.call("items/updateMethodOperationStepSlide", UpdateStepSlideArgs(
                    id=keep["id"], stepId=sid, imagePath=keep["imagePath"], caption=st.caption or "",
                    sortOrder=1.0, size="large"))

    def _delete_quiet(self, op: str, rid: str) -> None:
        try:
            self.call(op, IdArgs(id=rid))
        except CarbonApiError as e:
            if e.status != 404:
                raise

    # ------------------------------------------------------------ stock line

    def _material_item(self, readable: str) -> tuple[dict | None, str | None]:
        """The active Material item the mapping names (by readable id, or id with revision)."""
        rows: list[dict] = []
        for got in self._paginate_iter(
            "items/getMaterials",
            lambda page, offset: GetMaterialsArgs(search=readable, limit=page, offset=offset),
            readable,
        ):
            rows += got
        exact = [r for r in rows if r.get("readableIdWithRevision") == readable]
        hits = exact or [r for r in rows if r.get("readableId") == readable]
        missing = f"{STOCK_FLAG} mapped material item {readable!r} is not an active Material item in Carbon"
        if not hits:
            return None, missing
        revs = hits[0].get("revisions")
        if len(hits) > 1 or (not exact and isinstance(revs, list) and len(revs) > 1):
            return None, f"{STOCK_FLAG} more than one Material item is {readable!r} in Carbon; map one revision"
        rec = self._item(hits[0].get("itemId") or hits[0]["id"])
        if rec.get("type") != "Material" or rec.get("active") is False:
            return None, missing
        return rec, None

    def _stock_want(self, make_method_id: str, flags: list[str]) -> dict | None:
        """The stock line to write, or None with a flag saying why not."""
        if self._draft is None:
            flags.append(f"{STOCK_FLAG} release context has no draft; not written")
            return None
        spec, flag = stock_spec(self._draft, self._shop)
        want = None
        if spec is not None:
            readable = self._active_mapping().materials.get(spec["material_code"])
            if not readable:
                flag = (f"{STOCK_FLAG} material {spec['material_code']} is not mapped to a Carbon Material "
                        f"item (stock {spec['stock']} {' x '.join(f'{x:g}' for x in spec['size_mm'])} mm); "
                        "no stock line written")
            else:
                item, flag = self._material_item(readable)
                if item is not None:
                    uom = item.get("unitOfMeasureCode")
                    qty = stock_quantity(spec, uom)
                    if qty is None:
                        flag = (f"{STOCK_FLAG} material item {readable!r} is counted in {uom!r}, which a "
                                "blank cannot be converted to")
                    else:
                        want = dict(makeMethodId=make_method_id, order=1, itemType="Material",
                                    methodType="Pull from Inventory", sourcingType="Specified",
                                    quantity=qty, unitOfMeasureCode=uom, itemId=item["id"],
                                    customFields={**(self._tag() or {}), MFGR_KEY: stock_tag(spec)})
        if flag:
            flags.append(flag)
        return want

    def _stock_lines(self, make_method_id: str) -> list[dict]:
        rows = _rows(self.call("items/getMethodMaterialsByMakeMethod",
                               MakeMethodIdArgs(makeMethodId=make_method_id)))
        return sorted((r for r in rows if _ours(r).get("stock") is True), key=lambda r: str(r.get("id")))

    def _delete_material(self, line_id: str) -> None:
        try:
            self.call("items/deleteMethodMaterial", IdArgs(id=line_id))
        except CarbonApiError as e:
            if e.status != 404:
                raise

    @staticmethod
    def _line_matches(row: dict, want: dict) -> bool:
        return (row.get("itemId") == want["itemId"] and _close(parse_num(row.get("quantity")), want["quantity"])
                and row.get("unitOfMeasureCode") == want["unitOfMeasureCode"]
                and all(_fields(row.get("customFields")).get(k) == v for k, v in want["customFields"].items()))

    def _write_stock_line(self, make_method_id: str, want: dict | None) -> None:
        """One ``methodMaterial`` line, tagged as ours, for the stock the part is cut from. Lines
        added in Carbon are left alone; a line of ours goes when there is nothing to write."""
        have = self._stock_lines(make_method_id)
        keep = have[0] if (have and want) else None
        for row in have:
            if row is not keep:
                self._delete_material(row["id"])
        if want is None:
            return
        if keep is not None:
            if not self._line_matches(keep, want):
                cf = {**_fields(keep.get("customFields")), **want["customFields"]}
                self.call("items/updateMethodMaterial",
                          UpdateMethodMaterialArgs(**{**want, "customFields": cf, "id": keep["id"]}))
            return
        first = [True]

        def lookup() -> str | None:
            if first[0]:  # we just listed
                first[0] = False
                return None
            lines = self._stock_lines(make_method_id)
            return lines[0]["id"] if lines else None

        self._ensure(f"stock line on make method {make_method_id}", lookup,
                     lambda: (self.call("items/createMethodMaterial", MethodMaterialArgs(**want)) or {}).get("id"))
        lines = self._stock_lines(make_method_id)  # an ambiguous create may have landed twice
        for row in lines[1:]:
            self._delete_material(row["id"])
        if not lines or not self._line_matches(lines[0], want):
            raise CarbonVerifyError(f"make method {make_method_id}: stock line not as written")

    def _delete_op(self, op_id: str) -> None:
        try:
            self.call("items/deleteMethodOperation", IdArgs(id=op_id))
        except CarbonApiError as e:
            if e.status != 404:  # already gone (e.g. our earlier attempt) is fine
                raise

    def _is_owned_op(self, row: dict) -> bool:
        if _ours(row):
            return True
        return bool(self.draft_id_custom_field and _fields(row.get("customFields")).get(self.draft_id_custom_field))

    def _verify_ops(self, make_method_id: str, wanted: dict[int, dict[str, Any]]) -> list[str]:
        """Read back; fix leftovers once (an ambiguous create may have landed twice), then check."""
        for round_ in range(2):
            rows = self._list_ops(make_method_id)
            by_seq: dict[int, list[dict]] = {}
            for r in rows:
                by_seq.setdefault(_as_int_order(r.get("order"), "_verify_ops.order"), []).append(r)
            problems: list[str] = []
            for s, rs in by_seq.items():
                if s not in wanted:
                    problems.append(f"unexpected op {s}")
                    if round_ == 0:
                        for r in rs:
                            if self._is_owned_op(r):
                                self._delete_op(r["id"])
                            else:
                                log.warning(
                                    "make method %s: leaving unexpected untagged op %s (%s) untouched",
                                    make_method_id, s, r.get("id"),
                                )
                elif len(rs) > 1:
                    problems.append(f"op {s} appears {len(rs)} times")
                    if round_ == 0:
                        for r in sorted(rs, key=lambda r: str(r["id"]))[1:]:
                            self._delete_op(r["id"])
            for s, args in wanted.items():
                rs = by_seq.get(s)
                if not rs:
                    problems.append(f"op {s} missing")
                elif not any(self._op_matches(r, args) for r in rs):
                    problems.append(f"op {s} differs")
                    if round_ == 0:
                        self._update_op(rs[0], args)
            if not problems:
                return [by_seq[s][0]["id"] for s in sorted(wanted)]
        raise CarbonVerifyError(f"make method {make_method_id} operations do not match: {problems}")

    # ------------------------------------------------------------ inspection plan

    def _plans(self, item_id: str) -> list[dict]:
        docs = _rows(self.call("quality/getInspectionDocumentsForItem", ItemIdArgs(itemId=item_id)))
        ours = [d for d in docs if d.get("name") == PLAN_NAME]
        if not ours:
            return []
        groups: dict[str, list[dict]] = {}
        for d in ours:
            groups.setdefault(d.get("rootInspectionDocumentId") or d["id"], []).append(d)
        if len(groups) > 1:
            raise CarbonVerifyError(
                f"item {item_id} has {len(groups)} inspection plan groups named {PLAN_NAME!r}: {sorted(groups)}"
            )
        return next(iter(groups.values()))

    def _draft_plan(self, item_id: str) -> str:
        def lookup() -> str | None:
            drafts = [d for d in self._plans(item_id) if d.get("status") == "Draft"]
            if not drafts:
                return None
            return max(drafts, key=lambda d: _as_float(d.get("version"), "_draft_plan.version"))["id"]

        def create() -> str | None:
            group = self._plans(item_id)
            if not group:
                res = self.call("quality/upsertInspectionDocument",
                                UpsertInspectionDocumentArgs(partId=item_id, name=PLAN_NAME))
                return (res or {}).get("id")
            active = [d for d in group if d.get("status") == "Active"]
            source = max(active or group, key=lambda d: _as_float(d.get("version"), "_draft_plan.version"))
            self.call("quality/createInspectionDocumentVersion", CopyFromIdArgs(copyFromId=source["id"]))
            return None

        return self._ensure(f"Draft inspection plan for item {item_id}", lookup, create)

    def _gauge_type_id(self, gauge: str) -> str | None:
        if self._gauge_types is None:
            self._gauge_types = {_key(g.get("name")): g["id"]
                                 for g in _rows(self.call("quality/getGaugeTypesList"))}
        gid = self._gauge_types.get(_key(gauge))
        if gid is None and gauge:
            msg = f"gauge type {gauge!r} not found in Carbon; characteristic saved without a gauge type"
            if msg not in self.warnings:
                self.warnings.append(msg)
        return gid

    def _feature_fields(self, c: Characteristic, labels: dict[str, str] | None = None) -> dict[str, Any]:
        return {
            "label": (labels or {}).get(c.id, c.id), "pageNumber": 1, "description": feature_description(c),
            "nominalValue": fmt_num(c.nominal), "tolerancePlus": fmt_num(c.plus),
            "toleranceMinus": fmt_num(c.minus), "unit": c.unit, "type": feature_type(c),
            "gaugeTypeId": self._gauge_type_id(c.gauge),
            **sampling_to_carbon(c.sampling),
        }

    @staticmethod
    def feature_client_id(plan_id: str, char_id: str) -> str:
        return "mfgr_" + hashlib.sha256(f"{plan_id}:{char_id}".encode()).hexdigest()[:24]

    @staticmethod
    def _feature_matches(row: dict, f: dict[str, Any]) -> bool:
        for k, v in f.items():
            got = row.get(k)
            if k in ("nominalValue", "tolerancePlus", "toleranceMinus"):
                if not _close(parse_num(got), parse_num(v)):
                    return False
            elif k in ("samplingPercentage", "samplingAql"):
                num = None if got is None or got == "" else _as_float(got, f"_feature_matches.{k}", None)
                if not _close(num, v):
                    return False
            elif k == "pageNumber":
                pno = _as_float(got, "_feature_matches.pageNumber", 0.0)
                if int(round(pno)) != v:
                    return False
            elif (got if got != "" else None) != v:
                return False
        return True

    def replace_inspection_plan(self, item_id: str, chars: list[Characteristic]) -> str:
        """Make our Draft inspection plan's characteristics exactly ``chars`` (matched by label)."""
        ids = [c.id for c in chars]
        if len(set(ids)) != len(ids):
            raise CarbonConfigError(f"duplicate characteristic ids: {ids}")
        plan_id = self._draft_plan(item_id)
        # labelled with the drawing's balloon numbers (the draft from the release context)
        labels = char_labels(self._draft) if self._draft is not None else {}
        wanted = {(f := self._feature_fields(c, labels))["label"]: f for c in chars}
        if len(wanted) != len(chars):
            raise CarbonConfigError(f"characteristic labels are not unique: {sorted(wanted)}")
        client = {self._feature_fields(c, labels)["label"]: c.id for c in chars}
        last: Exception | None = None
        for _ in range(self.ambiguity_rounds):
            rows = _rows(self.call("quality/getInspectionFeatures",
                                   InspectionDocumentIdArgs(inspectionDocumentId=plan_id)))
            seen: set[str] = set()
            create: list[FeatureCreate] = []
            update: list[FeatureUpdate] = []
            delete: list[str] = []
            for r in sorted(rows, key=lambda r: str(r.get("id"))):
                label = r.get("label")
                if label not in wanted or label in seen:
                    delete.append(r["id"])
                    continue
                seen.add(label)
                if not self._feature_matches(r, wanted[label]):
                    update.append(FeatureUpdate(id=r["id"], **wanted[label]))
            for cid, f in wanted.items():
                if cid not in seen:
                    create.append(FeatureCreate(id=self.feature_client_id(plan_id, client[cid]), **f))
            if not (create or update or delete):
                return plan_id
            try:
                self.call("quality/saveInspectionDocument", SaveInspectionDocumentArgs(
                    inspectionDocumentId=plan_id,
                    features=FeaturesPayload(create=create, update=update, delete=delete)))
            except CarbonAmbiguousWrite as e:
                last = e
            except CarbonApiError as e:
                if e.status != 409:  # a taken client id: our earlier save landed; re-diff
                    raise
                last = e
        raise CarbonVerifyError(f"inspection plan {plan_id} did not converge; last: {last}")

    # ------------------------------------------------------------ activation + read back

    def activate(self, make_method_id: str, inspection_plan_id: str) -> None:
        """Publish the plan, then activate the make method (the very last write)."""
        if inspection_plan_id:
            self.call("quality/activateInspectionDocumentVersion", IdArgs(id=inspection_plan_id))
        self.call("items/activateMethodVersion", IdArgs(id=make_method_id))

    @staticmethod
    def normalize_feature(row: dict) -> dict[str, Any]:
        return {
            "id": row.get("label"),
            "description": row.get("description") or "",
            "nominal": parse_num(row.get("nominalValue")),
            "plus": parse_num(row.get("tolerancePlus")),
            "minus": parse_num(row.get("toleranceMinus")),
            "unit": row.get("unit"),
            "type": row.get("type"),
            "gauge_type_id": row.get("gaugeTypeId"),
            "sampling": {k: row.get(k) for k in (
                "samplingPlanType", "samplingSampleSize", "samplingPercentage", "samplingAql",
                "samplingInspectionLevel", "samplingSeverity")},
        }

    # ------------------------------------------------------------ documents

    def _item_files(self, item_id: str) -> dict[str, dict]:
        rows = _rows(self.call("items/getItemFiles", ItemIdArgs(itemId=item_id)))
        return {r["name"]: (r.get("metadata") or {}) for r in rows
                if r.get("name") and not str(r["name"]).startswith(".")}

    def _signed(self, url: str) -> str:
        if url.startswith("//"):
            raise CarbonConfigError("invalid upload URL: protocol-relative URLs are not allowed")
        if not urlsplit(url).scheme:
            url = urljoin(self.base_url + "/", url.lstrip("/"))
        if self.signed_url_origin:
            _validate_upload_origin_or_url(self.signed_url_origin, "signed_url_origin")
            # Intentionally forward the presigned query signature to the admin-configured origin.
            o, u = urlsplit(self.signed_url_origin), urlsplit(url)
            url = urlunsplit((o.scheme, o.netloc, (o.path.rstrip("/") + u.path) if o.path.strip("/") else u.path,
                              u.query, u.fragment))
        _validate_upload_origin_or_url(url, "presigned upload URL")
        return url

    def _upload(self, name: str, url: str, data: bytes) -> None:
        """PUT the bytes to a presigned upload URL (Carbon signs it with upsert), with retries."""
        ctype = _CTYPES.get(name.rsplit(".", 1)[-1].lower(), "application/octet-stream")
        signed_url = self._signed(url)
        started = time.monotonic()
        attempt = 0
        limited = 0
        last = ""
        while True:
            self._acquire_within_deadline("storage upload", started, last)
            try:
                r = self._upload_http.put(signed_url, content=data,
                                          headers={"Content-Type": ctype, "x-upsert": "true"})
            except httpx.TransportError as e:
                last = _scrub_url_secrets(f"{type(e).__name__}: {e}", (url, signed_url))
                attempt += 1
            else:
                if r.status_code < 300:
                    self.uploads += 1
                    return
                body_snippet = _scrub_url_secrets(r.text[:200], (url, signed_url))
                last = f"HTTP {r.status_code}: {body_snippet}"
                if r.status_code == 429:
                    limited += 1
                    self.rate_limited += 1
                    if limited > self.max_rate_limited:
                        raise CarbonRetriesExhausted("storage upload", 429, f"{name}: rate limited {limited} times")
                    wait = self._retry_after(r)
                    self.bucket.pause(wait if wait is not None else self._backoff(min(limited, 6)))
                    continue
                if r.status_code < 500:
                    err_snippet = _scrub_url_secrets(r.text[:300], (url, signed_url))
                    raise CarbonApiError("storage upload", r.status_code, f"{name}: {err_snippet}")
                attempt += 1
            if attempt >= self.max_attempts:
                break
            self.retries += 1
            self._sleep(self._backoff(attempt))
        raise CarbonRetriesExhausted("storage upload", None, f"{name}: {last}")

    def attach_documents(self, item_id: str, draft: Any) -> dict[str, int]:
        """Upload the approved drawing PDF/DXF and the STEP as item files: ask Carbon for a
        presigned upload URL (``items/createItemDocumentUploadUrl``, the item's Files tab),
        then PUT the bytes there. A file whose MD5 equals the stored ETag is not sent again.
        Returns {file name: size} of what should be there."""
        files = document_names(draft)
        self._floor_item_id = item_id
        files.update(floor_mod.floor_files(draft, self._shop, self._active_mapping()))
        if not files:
            self.warnings.append("documents: no drawing or STEP file on this machine to attach")
            return {}
        stored = self._item_files(item_id)
        out: dict[str, int] = {}
        for name, path in files.items():
            data = Path(path).read_bytes()
            out[name] = len(data)
            etag = str((stored.get(name) or {}).get("eTag") or "").strip('"')
            if etag == hashlib.md5(data).hexdigest():  # noqa: S324 - S3-style ETag compare
                continue
            signed = self.call("items/createItemDocumentUploadUrl", ItemDocumentArgs(itemId=item_id, name=name))
            url = (signed or {}).get("signedUrl") if isinstance(signed, dict) else None
            if isinstance(signed, dict) and signed.get("path"):
                self._file_paths[name] = signed["path"]
            if not url:
                raise CarbonApiError("items/createItemDocumentUploadUrl", None, f"no signedUrl for {name}")
            self._upload(name, url, data)
        return out

    # ------------------------------------------------------------ read back

    def read_back(self, item_id: str) -> dict:
        """The item's Active make method and our Active plan, normalized (minutes, floats), plus
        the stock line(s), the release record (approval, flags, mapping) and the item files."""
        out: dict[str, Any] = {"item_id": item_id, "make_method_id": None, "make_method_version": None,
                               "operations": [], "operation_ids": [], "inspection_plan_id": None,
                               "characteristics": [], "materials": [], "approval": None, "flags": [],
                               "mapping": None}
        active = [m for m in self._methods(item_id) if m.get("status") == "Active"]
        if active:
            mm = max(active, key=lambda m: _as_float(m.get("version"), "read_back.makeMethodVersion"))
            out["make_method_id"], out["make_method_version"] = mm["id"], mm.get("version")
            rows = sorted(self._list_ops(mm["id"]), key=lambda r: _as_float(r.get("order"), "read_back.order"))
            out["operations"] = [self.normalize_operation(r) for r in rows]
            out["operation_ids"] = [r["id"] for r in rows]
            rec = next((_ours(r)["release"] for r in rows if isinstance(_ours(r).get("release"), dict)), None)
            if rec is not None:
                out["approval"], out["mapping"] = rec.get("approval"), rec.get("mapping")
                out["flags"] = list(rec.get("flags") or [])
            mats = _rows(self.call("items/getMethodMaterialsByMakeMethod", MakeMethodIdArgs(makeMethodId=mm["id"])))
            out["materials"] = [{
                "id": r.get("id"), "item_id": r.get("itemId"),
                "readable_id": (r.get("item") or {}).get("readableId") if isinstance(r.get("item"), dict) else None,
                "quantity": parse_num(r.get("quantity")), "unit": r.get("unitOfMeasureCode"),
                "mfgr": _ours(r) or None,
            } for r in sorted(mats, key=lambda r: (_as_float(r.get("order"), "read_back.materialOrder"), str(r.get("id"))))]
        plans = [d for d in self._plans(item_id) if d.get("status") == "Active"]
        if plans:
            plan = max(plans, key=lambda d: _as_float(d.get("version"), "read_back.planVersion"))
            out["inspection_plan_id"] = plan["id"]
            rows = _rows(self.call("quality/getInspectionFeatures",
                                   InspectionDocumentIdArgs(inspectionDocumentId=plan["id"])))
            out["characteristics"] = sorted((self.normalize_feature(r) for r in rows),
                                            key=lambda c: str(c["id"]))
        out["documents"] = {
            n: int(_as_float(m.get("size"), "read_back.documentSize", 0.0))
            for n, m in sorted(self._item_files(item_id).items())
        }
        return out
