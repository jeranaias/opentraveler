"""In-memory mock of the Carbon API v1 operations our release path uses.

Behaviour modelled on Carbon's published interface (operation names, request
fields, enums, status codes) and on the documented rules: per-key and
per-company rate limits with ``Retry-After``; parts auto-get a Draft make
method v1; only Draft methods and Draft plans are editable; activation archives
the previous Active version; a taken characteristic client id fails the save;
a duplicate part number is a conflict.

Faults can be injected per request: 429, 500/503 before or after the write is
applied, timeouts before/after, and connections dropped before/after.
"""

from __future__ import annotations

import asyncio
import copy
import hmac
import itertools
import json
import logging
import math
import random
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)
_UPLOAD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})

# ------------------------------------------------------------------ request schemas (JSON Schema subset)

FACTOR = ["Hours/Piece", "Hours/100 Pieces", "Hours/1000 Pieces", "Minutes/Piece", "Minutes/100 Pieces",
          "Minutes/1000 Pieces", "Pieces/Hour", "Pieces/Minute", "Seconds/Piece", "Total Hours",
          "Total Minutes"]
OP_TYPES = ["Process", "Assembly", "Inspection", "Outside Processing"]
STEP_TYPES = ["Value", "Measurement", "Checkbox", "Timestamp", "Person", "List", "File", "Task", "Inspection"]


def _obj(props: dict, required: tuple = (), additional: bool = True) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": additional}


def _s(**kw) -> dict:
    return {"type": "string", **kw}


def _n(**kw) -> dict:
    return {"type": "number", **kw}


def _e(values: list) -> dict:
    return {"type": "string", "enum": list(values)}


def _null(s: dict) -> dict:
    return {**s, "type": [s["type"], "null"], **({"enum": s["enum"] + [None]} if "enum" in s else {})}


_SAMPLING = {
    "samplingPlanType": _null(_e(["All", "First", "Percentage", "AQL"])),
    "samplingSampleSize": _null({"type": "integer", "exclusiveMinimum": 0}),
    "samplingPercentage": _null(_n(exclusiveMinimum=0, maximum=100)),
    "samplingAql": _null(_n(exclusiveMinimum=0)),
    "samplingInspectionLevel": _null(_e(["I", "II", "III", "S1", "S2", "S3", "S4"])),
    "samplingSeverity": _null(_e(["Normal", "Tightened", "Reduced"])),
    "gaugeTypeId": _null(_s(minLength=1)),
}
_FEATURE_TEXT = {k: _null(_s()) for k in ("description", "nominalValue", "tolerancePlus", "toleranceMinus", "unit")}
_FEATURE_CREATE = _obj({
    "id": _s(pattern=r"^[A-Za-z0-9_-]{8,64}$"), "tempId": _s(minLength=1),
    "pageNumber": {"type": "integer", "minimum": 1}, "label": _s(minLength=1),
    **_FEATURE_TEXT, "type": _e(STEP_TYPES), **_SAMPLING,
}, ("pageNumber", "label"), additional=False)
_FEATURE_UPDATE = _obj({
    "id": _s(minLength=1), "pageNumber": {"type": "integer", "minimum": 1}, "label": _s(minLength=1),
    **_FEATURE_TEXT, "type": _e(STEP_TYPES), **_SAMPLING,
}, ("id",), additional=False)

_METHOD_OP = {
    "makeMethodId": _s(), "order": _n(minimum=0), "operationOrder": _e(["After Previous", "With Previous"]),
    "operationType": _e(OP_TYPES), "processId": _s(minLength=1), "workCenterId": _s(), "procedureId": _s(),
    "assemblyInstructionId": _s(), "inspectionDocumentId": _s(), "description": _s(),
    "setupUnit": _e(FACTOR), "setupTime": _n(minimum=0), "laborUnit": _e(FACTOR), "laborTime": _n(minimum=0),
    "machineUnit": _e(FACTOR), "machineTime": _n(minimum=0), "operationSupplierProcessId": _s(),
    "operationMinimumCost": _n(minimum=0), "operationUnitCost": _n(minimum=0),
    "operationLeadTime": _n(minimum=0), "customFields": {}, "id": _s(),
}
_METHOD_OP_REQ = ("makeMethodId", "order", "operationOrder", "operationType", "processId", "description")
_EMPTY = _obj({})
METHOD_TYPES = ["Make to Order", "Pull from Inventory", "Purchase to Order"]
SOURCING = ["Drop Ship", "Ship from Inventory", "Specified"]
_METHOD_MATERIAL = {
    "makeMethodId": _s(), "order": _n(), "itemType": _e(["Consumable", "Material", "Part"]),
    "methodType": _e(METHOD_TYPES), "sourcingType": _e(SOURCING), "quantity": _n(), "unitOfMeasureCode": _s(),
    "id": _s(), "kit": {"type": "boolean"}, "itemId": _s(), "methodOperationId": _s(),
    "storageUnitIds": {"type": ["object", "null"]}, "customFields": {},
}
_METHOD_MATERIAL_REQ = ("makeMethodId", "order", "itemType", "methodType", "sourcingType", "quantity",
                        "unitOfMeasureCode")
_REVISION_ITEM = _obj({
    "companyId": _null(_s()), "id": _s(), "name": _s(),
    "type": _e(["Consumable", "Fixture", "Material", "Part", "Service", "Tool"]),
    "modelUploadId": _null(_s()), "description": _null(_s()), "unitOfMeasureCode": _null(_s()),
    "readableId": _s(), "defaultMethodType": _null(_e(METHOD_TYPES)),
    "itemTrackingType": _e(["Batch", "Inventory", "Non-Inventory", "Serial"]), "mpn": _null(_s()),
    "replenishmentSystem": _e(["Buy", "Buy and Make", "Make"]), "sourcingType": _e(SOURCING),
    "thumbnailPath": _null(_s())},
    ("companyId", "id", "name", "type", "modelUploadId", "description", "unitOfMeasureCode", "readableId",
     "defaultMethodType", "itemTrackingType", "mpn", "replenishmentSystem", "sourcingType", "thumbnailPath"))

SPEC: dict[str, dict] = {
    "items/getParts": _obj({"limit": {"type": "integer", "minimum": 0},
                            "offset": {"type": "integer", "minimum": 0},
                            "search": _null(_s()), "supplierId": _null(_s())}),
    "items/createPart": _obj({
        "id": _s(minLength=1, maxLength=255), "revision": _s(minLength=1), "name": _s(minLength=1, maxLength=255),
        "description": _s(), "readableId": _s(), "mpn": _s(),
        "replenishmentSystem": _e(["Buy", "Make", "Buy and Make"]),
        "defaultMethodType": _e(["Purchase to Order", "Pull from Inventory", "Make to Order"]),
        "itemTrackingType": _e(["Inventory", "Non-Inventory", "Serial", "Batch"]),
        "unitOfMeasureCode": _s(minLength=1), "postingGroupId": _s(), "unitCost": _n(minimum=0),
        "lotSize": _n(minimum=0), "modelUploadId": _s(), "customFields": {},
    }, ("id", "revision", "name", "replenishmentSystem", "defaultMethodType", "itemTrackingType",
        "unitOfMeasureCode")),
    "items/createRevision": _obj({"item": _REVISION_ITEM, "revision": _s(), "active": {"type": "boolean"}},
                                 ("item", "revision")),
    "items/getItem": _obj({"id": _s()}, ("id",)),
    "items/getMaterials": _obj({"limit": _n(minimum=0), "offset": _n(minimum=0),
                                "search": _null(_s()), "supplierId": _null(_s()),
                                "filters": {"type": "array"}, "sorts": {"type": "array"}}),
    "items/getMethodMaterialsByMakeMethod": _obj({"makeMethodId": _s()}, ("makeMethodId",)),
    "items/createMethodMaterial": _obj(_METHOD_MATERIAL, _METHOD_MATERIAL_REQ),
    "items/updateMethodMaterial": _obj(_METHOD_MATERIAL, _METHOD_MATERIAL_REQ + ("id",)),
    "items/deleteMethodMaterial": _obj({"id": _s()}, ("id",)),
    "items/getItemFiles": _obj({"itemId": _s()}, ("itemId",)),
    "items/createItemDocumentUploadUrl": _obj({"itemId": _s(), "name": _s()}, ("itemId", "name")),
    "purchasing/getSupplierProcessesByProcess": _obj({"processId": _s()}, ("processId",)),
    "items/getMakeMethods": _obj({"itemId": _s()}, ("itemId",)),
    "items/createMethodVersion": _obj({"copyFromId": _s(minLength=1), "activeVersionId": _s(),
                                       "version": _n(minimum=0)}, ("copyFromId", "version"), additional=False),
    "items/activateMethodVersion": _obj({"id": _s()}, ("id",)),
    "items/getMethodOperationsByMakeMethodId": _obj({"makeMethodId": _s()}, ("makeMethodId",)),
    "items/createMethodOperation": _obj(_METHOD_OP, _METHOD_OP_REQ),
    "items/updateMethodOperation": _obj(_METHOD_OP, _METHOD_OP_REQ + ("id",)),
    "items/deleteMethodOperation": _obj({"id": _s()}, ("id",), additional=False),
    "quality/getInspectionDocumentsForItem": _obj({"itemId": _s()}, ("itemId",)),
    "quality/upsertInspectionDocument": _obj({
        "name": _s(), "partId": _s(minLength=1), "pdfUrl": _s(), "annotations": _s(), "features": _s(),
        "id": _s(), "pageCount": _n(), "defaultPageWidth": _n(), "defaultPageHeight": _n()}, ("partId",)),
    "quality/createInspectionDocumentVersion": _obj({"copyFromId": _s()}, ("copyFromId",), additional=False),
    "quality/saveInspectionDocument": _obj({
        "inspectionDocumentId": _s(), "pdfUrl": _s(), "pageCount": _n(), "defaultPageWidth": _n(),
        "defaultPageHeight": _n(),
        "features": _obj({"create": {"type": "array", "items": _FEATURE_CREATE},
                          "update": {"type": "array", "items": _FEATURE_UPDATE},
                          "delete": {"type": "array", "items": _s(minLength=1)}}, additional=False),
        "balloons": {}, "anchors": {}, "samplingDefault": {}, "parameters": {},
    }, ("inspectionDocumentId",), additional=False),
    "quality/getInspectionFeatures": _obj({"inspectionDocumentId": _s()}, ("inspectionDocumentId",)),
    "quality/activateInspectionDocumentVersion": _obj({"id": _s()}, ("id",), additional=False),
    "quality/getGaugeTypesList": _EMPTY,
    "resources/getProcessesList": _EMPTY,
    "resources/getWorkCentersList": _EMPTY,
    "resources/getLocationsList": _EMPTY,
    "resources/createProcess": _obj({
        "id": _s(), "name": _s(minLength=1), "processType": _e(OP_TYPES), "defaultStandardFactor": _e(FACTOR),
        "workCenters": {"type": "array", "items": _s(minLength=1)}, "completeAllOnScan": {"type": "boolean"},
        "batchable": {"type": "boolean"}, "batchType": _e(["Sequential", "Simultaneous"]),
        "requiresAbility": {"type": "boolean"}, "abilityPolicy": _e(["Warn", "Block"])}, ("name", "processType")),
    "resources/createWorkCenter": _obj({
        "id": _s(), "name": _s(minLength=1), "description": _s(), "defaultStandardFactor": _e(FACTOR),
        "departmentId": _s(), "laborRate": _n(minimum=0), "locationId": _s(minLength=1),
        "machineRate": _n(minimum=0), "overheadRate": _n(minimum=0),
        "processes": {"type": "array", "items": _s(minLength=1)},
        "shifts": {"type": "array", "items": _s(minLength=1)}, "alwaysOn": {"type": "boolean"},
        "batchCapacity": {"type": "integer", "minimum": 1}, "minimumBatchQuantity": {"type": "integer", "minimum": 1},
    }, ("name", "description", "defaultStandardFactor", "laborRate", "locationId", "machineRate", "overheadRate")),
}

_DOC = {"anyOf": [_s(), _obj({"type": _e(["doc"]), "content": {"type": "array"}}, ("type",))]}
_STEP = {"operationId": _s(), "name": _s(), "description": _DOC, "type": _e(STEP_TYPES), "unitOfMeasureCode": _s(),
         "minValue": _null(_n()), "maxValue": _null(_n()), "listValues": {"type": "array", "items": _s()},
         "sortOrder": _n(), "id": _s(), "updatedAt": _s()}
_SLIDE = {"stepId": _s(), "imagePath": _s(), "modelUploadId": _s(), "caption": _s(), "sortOrder": _n(),
          "size": _e(["large", "medium", "small"]), "annotations": {"type": ["array", "null"]}, "id": _s(),
          "updatedAt": _s()}
_OP_TOOL = {"operationId": _s(), "toolId": _s(), "quantity": _n(), "id": _s(), "updatedAt": _s()}
SPEC.update({
    "items/setMethodOperationWorkInstruction": _obj({"id": _s(), "text": _s()}, ("id", "text"), additional=False),
    "items/getTools": _obj({"limit": _n(minimum=0), "offset": _n(minimum=0),
                            "search": _null(_s()), "supplierId": _null(_s()),
                            "filters": {"type": "array"}, "sorts": {"type": "array"}}),
    "items/getTool": _obj({"itemId": _s()}, ("itemId",)),
    "items/createMethodOperationTool": _obj(_OP_TOOL, ("operationId", "toolId", "quantity")),
    "items/updateMethodOperationTool": _obj(_OP_TOOL, ("operationId", "toolId", "quantity", "id")),
    "items/deleteMethodOperationTool": _obj({"id": _s()}, ("id",)),
    "items/createMethodOperationStep": _obj(_STEP, ("operationId", "name", "description", "type")),
    "items/updateMethodOperationStep": _obj(_STEP, ("operationId", "name", "description", "type", "id")),
    "items/deleteMethodOperationStep": _obj({"id": _s()}, ("id",)),
    "items/createMethodOperationStepSlide": _obj(_SLIDE, ("stepId",)),
    "items/updateMethodOperationStepSlide": _obj(_SLIDE, ("stepId",)),
    "items/deleteMethodOperationStepSlide": _obj({"id": _s()}, ("id",)),
})


def markdown_doc(text: str) -> dict:
    """Markdown (headings, bullets, paragraphs, backslash escapes) as rich-text JSON: the
    conversion Carbon makes when a work instruction is set over the API."""
    def inline(t: str) -> list[dict]:
        t = re.sub(r"\\(.)", r"\1", t)
        return [{"type": "text", "text": t}] if t else []

    content: list[dict] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            content.append({"type": "paragraph", "content": inline(" ".join(para))})
            para.clear()

    for line in text.splitlines():
        if not line.strip():
            flush()
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            flush()
            content.append({"type": "heading", "attrs": {"level": len(m.group(1))}, "content": inline(m.group(2))})
            continue
        m = re.match(r"^[-*]\s+(.*)$", line)
        if m:
            flush()
            item = {"type": "listItem", "content": [{"type": "paragraph", "content": inline(m.group(1))}]}
            if content and content[-1]["type"] == "bulletList" and not para:
                content[-1]["content"].append(item)
            else:
                content.append({"type": "bulletList", "content": [item]})
            continue
        para.append(line.strip())
    flush()
    return {"type": "doc", "content": content} if content else {}


PAGED = {"items/getParts", "items/getMaterials", "items/getMethodMaterialsByMakeMethod", "items/getItemFiles",
         "purchasing/getSupplierProcessesByProcess"}


def _type_ok(t: str, v: Any) -> bool:
    if t == "null":
        return v is None
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "number":
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return False
        try:
            return math.isfinite(v)
        except OverflowError:
            return False
    if t == "integer":
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return False
        try:
            return math.isfinite(v) and float(v).is_integer()
        except OverflowError:
            return False
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    return True


def validate(schema: dict, value: Any, path: tuple = ()) -> list[dict]:
    """A small JSON-Schema subset: type, anyOf/oneOf, enum, min/max, length, pattern, required, properties, items."""
    issues: list[dict] = []

    def bad(msg: str) -> list[dict]:
        return [{"path": list(path), "message": msg}]

    if not schema:
        return issues
    if "anyOf" in schema:
        branches = schema["anyOf"]
        if not any(not validate(branch, value, path) for branch in branches):
            issues += bad("must match at least one allowed schema")
            return issues
    if "oneOf" in schema:
        branches = schema["oneOf"]
        matched = sum(1 for branch in branches if not validate(branch, value, path))
        if matched != 1:
            issues += bad(f"must match exactly one schema (matched {matched})")
            return issues
    types = schema.get("type")
    if types is not None:
        types = [types] if isinstance(types, str) else types
        if not any(_type_ok(t, value) for t in types):
            return bad(f"expected {'/'.join(types)}")
    if value is None:
        return issues
    if "enum" in schema and value not in schema["enum"]:
        return bad(f"must be one of {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            issues += bad(f"must be >= {schema['minimum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            issues += bad(f"must be > {schema['exclusiveMinimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            issues += bad(f"must be <= {schema['maximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            issues += bad("too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            issues += bad("too long")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            issues += bad(f"must match {schema['pattern']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for r in schema.get("required", []):
            if r not in value:
                issues += [{"path": list(path) + [r], "message": "Required"}]
        for k, v in value.items():
            if k in props:
                issues += validate(props[k], v, path + (k,))
            elif schema.get("additionalProperties") is False:
                issues += [{"path": list(path) + [k], "message": "Unrecognized key"}]
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            issues += validate(schema["items"], v, path + (i,))
    return issues


def openapi_spec() -> dict:
    """An OpenAPI 3.1 document for the mocked operations (body ``{"args": ...}``)."""
    err = {"$ref": "#/components/schemas/Error"}
    paths = {}
    for op, schema in SPEC.items():
        module, name = op.split("/")
        paths[f"/api/v1/{op}"] = {"post": {
            "operationId": f"{module}_{name}", "tags": [module],
            "requestBody": {"required": True, "content": {"application/json": {"schema": {
                "type": "object", "properties": {"args": schema}, "required": ["args"]}}}},
            "responses": {"200": {"description": "OK"},
                          **{c: {"description": "error", "content": {"application/json": {"schema": err}}}
                             for c in ("400", "404", "409", "422", "500")},
                          "429": {"description": "Rate limited; wait for `Retry-After` seconds."}},
        }}
    return {"openapi": "3.1.0", "info": {"title": "Carbon API (mock)", "version": "mock"},
            "paths": paths,
            "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
                           "schemas": {"Error": {"type": "object", "required": ["code", "status", "message"],
                                                 "properties": {"code": _s(), "status": {"type": "integer"},
                                                                "message": _s(), "data": {"type": "object"}}}}},
            "security": [{"bearer": []}]}


# ------------------------------------------------------------------ errors

_CODES = {
    400: ("BAD_REQUEST", "validation"),
    401: ("UNAUTHORIZED", "unauthorized"),
    404: ("NOT_FOUND", "notFound"),
    409: ("CONFLICT", "conflict"),
    422: ("UNPROCESSABLE_CONTENT", "rule"),
    429: ("TOO_MANY_REQUESTS", "rateLimited"),
    500: ("INTERNAL_SERVER_ERROR", "internal"),
    502: ("BAD_GATEWAY", "badGateway"),
    503: ("SERVICE_UNAVAILABLE", "unavailable"),
}


class ApiRefusal(Exception):
    def __init__(self, status: int, message: str, issues: list | None = None):
        self.status, self.message, self.issues = status, message, issues

    def body(self) -> dict:
        code, cat = _CODES.get(self.status, (f"HTTP_{self.status}", "error"))
        data: dict[str, Any] = {"category": cat}
        if self.issues:
            data["issues"] = self.issues
        return {"defined": True, "code": code, "status": self.status, "message": self.message, "data": data}


def _error_body(status: int, message: str) -> dict:
    return ApiRefusal(status, message).body()


# ------------------------------------------------------------------ faults + limits

FAULT_KINDS = ("429", "500_before", "500_after", "503_before", "timeout_before", "timeout_after",
               "drop_before", "drop_after")


@dataclass
class MockConfig:
    api_keys: dict[str, str] = field(default_factory=lambda: {"crbn_test_key_a": "co_test",
                                                               "crbn_test_key_b": "co_test",
                                                               "crbn_test_key_other": "co_other"})
    key_limit: int = 20
    company_limit: int = 60
    window_s: float = 60.0
    latency_s: float = 0.0
    timeout_sleep_s: float = 2.0  # how long a timeout fault stalls
    fault_retry_after: str = "1"  # Retry-After on an injected 429
    seed: int = 0
    debug_endpoints: bool = True
    mock_token: str | None = None
    max_outbox: int = 1000
    max_upload_tokens: int = 1000
    max_blobs: int = 500
    max_blob_bytes: int = 128 * 1024 * 1024


class Faults:
    """Random fault rates plus a FIFO of forced faults (``None`` = pass through)."""

    def __init__(self, seed: int = 0):
        self._lock = threading.Lock()
        self.rng = random.Random(seed)
        self.rates: dict[str, float] = {}
        self.forced: deque[str | None] = deque()
        self.only_ops: set[str] | None = None
        self.injected: dict[str, int] = {k: 0 for k in FAULT_KINDS}

    def set(self, rates: dict[str, float] | None = None, forced: list[str | None] | None = None,
            only_ops: set[str] | None = None) -> None:
        with self._lock:
            clean_rates: dict[str, float] = {}
            for k, p in (rates or {}).items():
                if k not in FAULT_KINDS:
                    raise ValueError(f"unknown fault {k}")
                if not isinstance(p, (int, float)) or isinstance(p, bool) or not math.isfinite(p) or p < 0.0:
                    raise ValueError(f"invalid rate for fault {k!r}: {p!r}")
                clean_rates[k] = float(p)
            clean_forced: list[str | None] = []
            for f in (forced or []):
                if f is not None and f not in FAULT_KINDS:
                    raise ValueError(f"unknown forced fault {f!r}")
                clean_forced.append(f)
            if only_ops is not None:
                if isinstance(only_ops, str):
                    raise ValueError("only_ops must be a collection of operation names, not str")
                clean_ops: set[str] | None = {str(op).strip("/") for op in only_ops}
            else:
                clean_ops = None
            self.rates = clean_rates
            self.forced = deque(clean_forced)
            self.only_ops = clean_ops

    def pick(self, op: str) -> str | None:
        norm_op = op.strip("/")
        with self._lock:
            if self.only_ops is not None and norm_op not in self.only_ops:
                return None
            if self.forced:
                f = self.forced.popleft()
            else:
                f = None
                r = self.rng.random()
                acc = 0.0
                for k, p in self.rates.items():
                    acc += p
                    if r < acc:
                        f = k
                        break
            if f is not None:
                self.injected[f] = self.injected.get(f, 0) + 1
            return f


class RateLimiter:
    """Sliding-window log per key and per company."""

    def __init__(self, cfg: MockConfig):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._keys: dict[str, deque[float]] = {}
        self._companies: dict[str, deque[float]] = {}
        self.refused = 0
        self.max_in_window: dict[str, int] = {}

    def check(self, key: str, company: str) -> tuple[float | None, dict[str, str]]:
        now = time.monotonic()
        w = self.cfg.window_s
        with self._lock:
            kq = self._keys.setdefault(key, deque())
            cq = self._companies.setdefault(company, deque())
            for q in (kq, cq):
                while q and q[0] <= now - w:
                    q.popleft()
            for q, limit in ((kq, self.cfg.key_limit), (cq, self.cfg.company_limit)):
                if len(q) >= limit:
                    self.refused += 1
                    retry = max(0.0, q[0] + w - now)
                    return retry, {"Retry-After": str(max(1, math.ceil(retry))),
                                   "X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": "0",
                                   "X-RateLimit-Reset": str(math.ceil(retry))}
            kq.append(now)
            cq.append(now)
            self.max_in_window[key] = max(self.max_in_window.get(key, 0), len(kq))
            return None, {"X-RateLimit-Limit": str(self.cfg.key_limit),
                          "X-RateLimit-Remaining": str(self.cfg.key_limit - len(kq))}


# ------------------------------------------------------------------ state


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Company:
    def __init__(self, cid: str):
        self.id = cid
        self.items: dict[str, dict] = {}
        self.parts: dict[str, dict] = {}
        self.methods: dict[str, dict] = {}
        self.ops: dict[str, dict] = {}
        self.docs: dict[str, dict] = {}
        self.features: dict[str, dict] = {}
        self.processes: dict[str, dict] = {}
        self.work_centers: dict[str, dict] = {}
        self.locations: dict[str, dict] = {}
        self.gauge_types: dict[str, dict] = {}
        self.materials: dict[str, dict] = {}  # methodMaterial lines
        self.supplier_processes: dict[str, dict] = {}
        self.op_tools: dict[str, dict] = {}  # methodOperationTool
        self.op_steps: dict[str, dict] = {}  # methodOperationStep
        self.step_slides: dict[str, dict] = {}  # methodOperationStepSlide
        self.files: dict[str, dict] = {}  # storage key "<cid>/parts/<itemId>/<name>" -> {data, eTag, ...}
        self.upload_tokens: dict[str, str] = {}  # token -> storage key
        self.blobs: dict[str, bytes] = {}  # storage key -> bytes
        self.blob_bytes: int = 0
        self.evicted_upload_tokens: int = 0
        self.evicted_blobs: int = 0


class CarbonState:
    """All mocked records. Every public op runs under one lock (atomic like a DB transaction)."""

    def __init__(self, cfg: MockConfig):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.companies: dict[str, Company] = {}
        self._ids = itertools.count(1)
        self._seq = itertools.count(1)  # createdAt order
        self._event_ids = itertools.count(1000)
        self.webhook_outbox: deque[dict] = deque(maxlen=cfg.max_outbox if cfg.max_outbox > 0 else None)
        self.webhook_dropped: int = 0
        self.applied: dict[str, int] = {}

    def _id(self, prefix: str) -> str:
        return f"{prefix}_{next(self._ids):06d}"

    def company(self, cid: str) -> Company:
        with self.lock:
            co = self.companies.get(cid)
            if co is None:
                co = self.companies[cid] = Company(cid)
                loc = self._id("loc")
                co.locations[loc] = {"id": loc, "name": "Main"}
                for g in ("Caliper", "Micrometer", "Pin Gauge", "Bore Gauge", "CMM", "Height Gauge",
                          "Thread Gauge"):
                    gid = self._id("gty")
                    co.gauge_types[gid] = {"id": gid, "name": g}
            return co

    def seed_shop(self, cid: str, processes: dict[str, str], work_centers: dict[str, str]) -> None:
        """processes: name -> processType; work_centers: name -> process name."""
        co = self.company(cid)
        with self.lock:
            by_name = {}
            for name, ptype in processes.items():
                pid = self._id("proc")
                co.processes[pid] = {"id": pid, "name": name, "processType": ptype, "active": True}
                by_name[name] = pid
            loc = next(iter(co.locations))
            for name, pname in work_centers.items():
                wid = self._id("wc")
                co.work_centers[wid] = {"id": wid, "name": name, "locationId": loc, "active": True,
                                        "processes": [by_name[pname]]}

    def emit(self, co: Company, type_: str, table: str, record: dict, old: dict | None = None) -> None:
        if self.webhook_outbox.maxlen is not None and len(self.webhook_outbox) >= self.webhook_outbox.maxlen:
            self.webhook_dropped += 1
        self.webhook_outbox.append({"type": type_, "table": table, "companyId": co.id,
                                    "eventId": str(next(self._event_ids)), "record": copy.deepcopy(record),
                                    "old": copy.deepcopy(old)})

    def seed_material(self, cid: str, readable_id: str, uom: str = "EA", revision: str = "") -> str:
        """A Material item (stock the shop buys), as a customer's Carbon would have it."""
        co = self.company(cid)
        with self.lock:
            item = self._new_item(co, readable_id, revision, {"name": readable_id, "unitOfMeasureCode": uom,
                                                               "replenishmentSystem": "Buy",
                                                               "defaultMethodType": "Pull from Inventory",
                                                               "itemTrackingType": "Inventory"})
            item["type"] = "Material"
            return item["id"]

    def seed_tool(self, cid: str, readable_id: str, active: bool = True) -> str:
        """A Tool item (a cutting tool the shop keeps), as a customer's Carbon would have it."""
        co = self.company(cid)
        with self.lock:
            item = self._new_item(co, readable_id, "", {"name": readable_id, "unitOfMeasureCode": "EA",
                                                        "replenishmentSystem": "Buy",
                                                        "defaultMethodType": "Pull from Inventory",
                                                        "itemTrackingType": "Inventory"})
            item["type"] = "Tool"
            item["active"] = active
            return item["id"]

    def seed_supplier_process(self, cid: str, process_id: str, lead_time: float = 0.0,
                              minimum_cost: float = 0.0) -> str:
        co = self.company(cid)
        with self.lock:
            sid = self._id("sp")
            co.supplier_processes[sid] = {"id": sid, "supplierId": self._id("sup"), "processId": process_id,
                                          "processName": co.processes.get(process_id, {}).get("name"),
                                          "leadTime": lead_time, "minimumCost": minimum_cost}
            return sid

    # -------------------------------------------------------------- dispatch

    def dispatch(self, cid: str, op: str, body: Any) -> tuple[int, Any]:
        schema = SPEC.get(op)
        if schema is None:
            return 404, {"error": "Operation not found"}
        if not isinstance(body, dict) or not isinstance(body.get("args", {}), dict):
            return 400, _error_body(400, 'body must be {"args": {...}}')
        args = body.get("args", {})
        issues = validate(schema, args)
        if issues:
            return 400, ApiRefusal(400, "Invalid input", issues).body()
        fn = getattr(self, "op_" + op.replace("/", "_"))
        with self.lock:
            co = self.company(cid)
            try:
                result = fn(co, args)
            except ApiRefusal as e:
                return e.status, e.body()
            self.applied[op] = self.applied.get(op, 0) + 1
        return 200, result

    # -------------------------------------------------------------- items

    @staticmethod
    def _rev(r: Any) -> str:
        s = "" if r is None else str(r)
        return "" if s in ("", "0") else s

    def _part_row(self, co: Company, pn: str) -> dict:
        items = sorted((i for i in co.items.values() if i["readableId"] == pn), key=lambda i: i["_seq"])
        latest = items[-1]
        return {"id": pn, "readableId": pn, "itemId": latest["id"], "revision": latest["revision"],
                "name": latest["name"], "active": latest["active"],
                "revisions": [{"id": i["id"], "revision": i["revision"], "active": i["active"]} for i in items]}

    @staticmethod
    def _page_slice(rows: list, a: dict) -> list:
        off = int(a.get("offset") or 0)
        lim = a.get("limit")
        if off < 0:
            raise ApiRefusal(400, "offset must be >= 0")
        if lim is None:
            return rows[off:]
        lim_i = int(lim)
        if lim_i < 0:
            raise ApiRefusal(400, "limit must be >= 0")
        return rows[off:off + lim_i]

    def op_items_getParts(self, co: Company, a: dict) -> dict:
        s = (a.get("search") or "").casefold()
        pns = sorted(
            pn for pn in co.parts
            if s in pn.casefold()
            or any(s in (i.get("name") or "").casefold() for i in co.items.values() if i["readableId"] == pn)
        )
        rows = [self._part_row(co, pn) for pn in pns]
        return {"results": self._page_slice(rows, a), "count": len(rows)}

    def _new_item(self, co: Company, pn: str, rev: str, fields: dict) -> dict:
        iid = self._id("item")
        item = {"id": iid, "readableId": pn, "revision": rev, "type": "Part", "active": True,
                "readableIdWithRevision": pn if self._rev(rev) == "" else f"{pn}.{rev}",
                "companyId": co.id, "modelUploadId": None, "mpn": None, "sourcingType": "Specified",
                "thumbnailPath": None, "description": None,
                "_seq": next(self._seq), "createdAt": _now_iso(), **fields}
        co.items[iid] = item
        return item

    def _new_method(self, co: Company, item_id: str, version: float, status: str = "Draft") -> dict:
        mid = self._id("mm")
        mm = {"id": mid, "itemId": item_id, "version": version, "status": status, "changeOrderId": None,
              "_seq": next(self._seq)}
        co.methods[mid] = mm
        return mm

    def _copy_ops(self, co: Company, src_mm: str, dst_mm: str) -> None:
        for op in sorted((o for o in co.ops.values() if o["makeMethodId"] == src_mm), key=lambda o: o["_seq"]):
            nid = self._id("mop")
            co.ops[nid] = {**copy.deepcopy(op), "id": nid, "makeMethodId": dst_mm, "_seq": next(self._seq)}
            self._copy_children(co, op["id"], nid)
        for m in sorted((m for m in co.materials.values() if m["makeMethodId"] == src_mm), key=lambda m: m["_seq"]):
            nid = self._id("mmat")
            co.materials[nid] = {**copy.deepcopy(m), "id": nid, "makeMethodId": dst_mm, "_seq": next(self._seq)}

    def _copy_children(self, co: Company, src_op: str, dst_op: str) -> None:
        """Tools, steps and slides go with an operation into a new version (get-method)."""
        for t in [t for t in co.op_tools.values() if t["operationId"] == src_op]:
            nid = self._id("mot")
            co.op_tools[nid] = {**copy.deepcopy(t), "id": nid, "operationId": dst_op, "_seq": next(self._seq)}
        for st in [x for x in co.op_steps.values() if x["operationId"] == src_op]:
            nid = self._id("mos")
            co.op_steps[nid] = {**copy.deepcopy(st), "id": nid, "operationId": dst_op, "_seq": next(self._seq)}
            for sl in [x for x in co.step_slides.values() if x["stepId"] == st["id"]]:
                sid = self._id("slide")
                co.step_slides[sid] = {**copy.deepcopy(sl), "id": sid, "stepId": nid, "_seq": next(self._seq)}

    _CREATE_PART_KEYS = frozenset(SPEC["items/createPart"]["properties"].keys())
    _CREATE_REV_KEYS = frozenset(SPEC["items/createRevision"]["properties"].keys())

    def op_items_createPart(self, co: Company, a: dict) -> dict:
        unknown = set(a) - self._CREATE_PART_KEYS
        if unknown:
            raise ApiRefusal(422, f"Unsupported createPart field(s): {sorted(unknown)}")
        pn = a["id"]
        readable = a.get("readableId") or pn
        if pn in co.parts or any(i["readableId"] == readable or i["readableId"] == pn for i in co.items.values()):
            raise ApiRefusal(409, f"Part {pn} already exists")
        part_fields = {
            k: a.get(k) for k in ("postingGroupId", "unitCost", "lotSize", "mpn", "modelUploadId", "customFields")
            if k in a
        }
        co.parts[readable] = {"id": readable, "customFields": a.get("customFields"), **part_fields}
        persisted_keys = (
            "name", "description", "mpn", "replenishmentSystem", "defaultMethodType",
            "itemTrackingType", "unitOfMeasureCode", "postingGroupId", "unitCost", "lotSize",
            "modelUploadId", "customFields",
        )
        fields = {k: a.get(k) for k in persisted_keys if k in a or k in (
            "name", "description", "replenishmentSystem", "defaultMethodType",
            "itemTrackingType", "unitOfMeasureCode", "lotSize", "customFields",
        )}
        item = self._new_item(co, readable, a["revision"], fields)
        self._new_method(co, item["id"], 1)
        self.emit(co, "INSERT", "item", {k: v for k, v in item.items() if not k.startswith("_")})
        return {"id": item["id"]}

    def op_items_createRevision(self, co: Company, a: dict) -> dict:
        unknown = set(a) - self._CREATE_REV_KEYS
        if unknown:
            raise ApiRefusal(422, f"Unsupported createRevision field(s): {sorted(unknown)}")
        given = a["item"]
        src = co.items.get(given["id"])
        if src is None:
            raise ApiRefusal(404, "Item not found")
        if src["type"] != given["type"] or src["readableId"] != given["readableId"]:
            raise ApiRefusal(422, f"Item {given['id']} is {src['type']} {src['readableId']}, "
                                  f"not {given['type']} {given['readableId']}")
        if any(i["readableId"] == src["readableId"] and self._rev(i["revision"]) == self._rev(a["revision"])
               for i in co.items.values()):
            raise ApiRefusal(409, f"Revision {a['revision']} already exists")
        fields = {k: v for k, v in src.items() if k not in ("id", "revision", "readableIdWithRevision", "_seq",
                                                           "createdAt", "readableId", "type", "active")}
        for k in ("name", "description", "unitOfMeasureCode", "defaultMethodType",
                  "itemTrackingType", "mpn", "modelUploadId", "sourcingType", "thumbnailPath"):
            if k in given:
                fields[k] = given[k]
        fields["active"] = bool(a["active"]) if "active" in a else True
        item = self._new_item(co, src["readableId"], a["revision"], fields)
        mm = self._new_method(co, item["id"], 1)
        srcs = [m for m in co.methods.values() if m["itemId"] == src["id"] and m["status"] != "Archived"]
        if srcs:
            best = max(srcs, key=lambda m: (m["status"] == "Active", m["version"]))
            self._copy_ops(co, best["id"], mm["id"])
        self.emit(co, "INSERT", "item", {k: v for k, v in item.items() if not k.startswith("_")})
        return {"id": item["id"]}

    @staticmethod
    def _pub(row: dict) -> dict:
        return {k: v for k, v in row.items() if not k.startswith("_")}

    def op_items_getItem(self, co: Company, a: dict) -> dict:
        item = co.items.get(a["id"])
        if item is None:
            raise ApiRefusal(404, "Item not found")
        return self._pub(item)

    def op_items_getMaterials(self, co: Company, a: dict) -> dict:
        s = (a.get("search") or "").casefold()
        mats = sorted(
            (
                i for i in co.items.values()
                if i["type"] == "Material" and (
                    s in i["readableIdWithRevision"].casefold()
                    or s in i["readableId"].casefold()
                    or s in (i.get("name") or "").casefold()
                )
            ),
            key=lambda i: i["_seq"],
        )
        rows = []
        for i in mats:
            revs = [{"id": j["id"], "revision": j["revision"]} for j in co.items.values()
                    if j["type"] == "Material" and j["readableId"] == i["readableId"]]
            rows.append({k: i.get(k) for k in ("id", "readableId", "readableIdWithRevision", "revision", "name",
                                                "unitOfMeasureCode", "active", "companyId")} | {"revisions": revs})
        return {"results": self._page_slice(rows, a), "count": len(rows)}

    # -------------------------------------------------------------- method materials

    def op_items_getMethodMaterialsByMakeMethod(self, co: Company, a: dict) -> list:
        out = []
        for m in sorted(co.materials.values(), key=lambda m: (m["order"], m["_seq"])):
            if m["makeMethodId"] == a["makeMethodId"]:
                item = co.items.get(m.get("itemId") or "")
                out.append({**self._pub(m), "item": ({"readableId": item["readableId"], "name": item["name"]}
                                                     if item else None)})
        return out

    def _check_material(self, co: Company, a: dict) -> float:
        mm = co.methods.get(a["makeMethodId"])
        if mm is None:
            raise ApiRefusal(404, "Make method not found")
        if mm["status"] != "Draft":
            raise ApiRefusal(422, "Only a Draft make method can be edited; create a new version")
        item = co.items.get(a.get("itemId") or "")
        if item is None:
            raise ApiRefusal(422, f"Item {a.get('itemId')} does not exist")
        if item["type"] != a["itemType"]:
            raise ApiRefusal(422, f"Item {item['id']} is a {item['type']}, not a {a['itemType']}")
        raw_qty = a.get("quantity")
        if isinstance(raw_qty, bool):
            raise ApiRefusal(422, "Quantity must be a positive number")
        try:
            qty = float(raw_qty)
        except (TypeError, ValueError) as exc:
            raise ApiRefusal(422, "Quantity must be a positive number") from exc
        if not math.isfinite(qty) or qty <= 0:
            raise ApiRefusal(422, "Quantity must be positive")
        return qty

    _MAT_FIELDS = tuple(k for k in _METHOD_MATERIAL if k != "id")

    def op_items_createMethodMaterial(self, co: Company, a: dict) -> dict:
        qty = self._check_material(co, a)
        mid = a.get("id") or self._id("mmat")
        co.materials[mid] = {**{k: a.get(k) for k in self._MAT_FIELDS}, "quantity": qty,
                             "kit": bool(a.get("kit")), "id": mid, "_seq": next(self._seq)}
        return {"id": mid}

    def op_items_updateMethodMaterial(self, co: Company, a: dict) -> dict:
        old = co.materials.get(a["id"])
        if old is None:
            raise ApiRefusal(404, "Method material not found")
        qty = self._check_material(co, a)
        if old["makeMethodId"] != a["makeMethodId"]:
            raise ApiRefusal(422, "A method material cannot move to another make method")
        old.update({k: a[k] for k in self._MAT_FIELDS if k in a})
        old["quantity"] = qty
        return {"id": a["id"]}

    def op_items_deleteMethodMaterial(self, co: Company, a: dict) -> dict:
        old = co.materials.get(a["id"])
        if old is None:
            raise ApiRefusal(404, "Method material not found")
        if co.methods[old["makeMethodId"]]["status"] != "Draft":
            raise ApiRefusal(422, "Only a Draft make method can be edited")
        del co.materials[a["id"]]
        return {"results": [], "count": 0}

    # -------------------------------------------------------------- item files (storage)

    @staticmethod
    def _validate_upload_name(name: Any) -> str:
        if (
            not isinstance(name, str)
            or ".." in name
            or "/" in name
            or "\\" in name
            or not _UPLOAD_NAME_RE.fullmatch(name)
        ):
            raise ApiRefusal(422, "Invalid upload document name")
        return name

    def _file_key(self, co: Company, item_id: str, name: str) -> str:
        return f"{co.id}/parts/{item_id}/{name}"

    def op_items_getItemFiles(self, co: Company, a: dict) -> list:
        prefix = self._file_key(co, a["itemId"], "")
        return [{"name": k[len(prefix):], "id": f["id"], "bucket_id": co.id, "metadata": dict(f["metadata"])}
                for k, f in sorted(co.files.items()) if k.startswith(prefix)]

    def op_items_createItemDocumentUploadUrl(self, co: Company, a: dict) -> dict:
        if a["itemId"] not in co.items:
            raise ApiRefusal(404, "Item not found")
        name = self._validate_upload_name(a.get("name"))
        key = self._file_key(co, a["itemId"], name)
        if self.cfg.max_upload_tokens > 0:
            while len(co.upload_tokens) >= self.cfg.max_upload_tokens:
                oldest_tok = next(iter(co.upload_tokens))
                del co.upload_tokens[oldest_tok]
                co.evicted_upload_tokens += 1
        token = f"tok_{next(self._ids):06d}_{random.Random(key).getrandbits(48):012x}"
        co.upload_tokens[token] = key
        return {"signedUrl": f"/storage/v1/object/upload/sign/{co.id}/{key}?token={token}", "token": token,
                "path": key}

    def upload(self, token: str, path: str, data: bytes, mimetype: str) -> tuple[int, dict]:
        """PUT to a presigned URL: the token must have been minted for exactly this path."""
        import hashlib

        with self.lock:
            for co in self.companies.values():
                key = co.upload_tokens.get(token)
                if key is None:
                    continue
                if path != f"{co.id}/{key}":
                    return 400, {"statusCode": "400", "error": "InvalidSignature", "message": "path mismatch"}
                if key in co.blobs:
                    co.blob_bytes -= len(co.blobs.pop(key))
                max_blobs = self.cfg.max_blobs
                max_bytes = self.cfg.max_blob_bytes
                while co.blobs and (
                    (max_blobs > 0 and len(co.blobs) >= max_blobs)
                    or (max_bytes > 0 and co.blob_bytes + len(data) > max_bytes)
                ):
                    evicted_key = next(iter(co.blobs))
                    co.blob_bytes -= len(co.blobs.pop(evicted_key))
                    co.files.pop(evicted_key, None)
                    co.evicted_blobs += 1
                old = co.files.get(key)
                co.files[key] = {"id": old["id"] if old else self._id("obj"), "metadata": {
                    "eTag": f'"{hashlib.md5(data).hexdigest()}"', "size": len(data), "mimetype": mimetype,  # noqa: S324
                    "cacheControl": "max-age=3600", "lastModified": _now_iso(), "contentLength": len(data),
                    "httpStatusCode": 200}}
                co.blobs[key] = data
                co.blob_bytes += len(data)
                return 200, {"Key": key}
        return 400, {"statusCode": "403", "error": "Unauthorized", "message": "invalid token"}

    # -------------------------------------------------------------- purchasing

    def op_purchasing_getSupplierProcessesByProcess(self, co: Company, a: dict) -> list:
        return [dict(s) for s in co.supplier_processes.values() if s["processId"] == a["processId"]]

    def op_items_getMakeMethods(self, co: Company, a: dict) -> list:
        return [self._pub(m) for m in sorted(co.methods.values(), key=lambda m: m["version"])
                if m["itemId"] == a["itemId"]]

    def op_items_createMethodVersion(self, co: Company, a: dict) -> dict:
        src = co.methods.get(a["copyFromId"])
        if src is None:
            raise ApiRefusal(404, "Make method not found")
        if any(m["itemId"] == src["itemId"] and float(m["version"]) == float(a["version"])
               for m in co.methods.values()):
            raise ApiRefusal(409, f"Version {a['version']} already exists")
        mm = self._new_method(co, src["itemId"], float(a["version"]))
        self._copy_ops(co, src["id"], mm["id"])
        return {"id": mm["id"], "version": mm["version"]}

    def op_items_activateMethodVersion(self, co: Company, a: dict) -> dict:
        mm = co.methods.get(a["id"])
        if mm is None:
            raise ApiRefusal(404, "Make method not found")
        for m in co.methods.values():
            if m["itemId"] == mm["itemId"] and m["status"] == "Active" and m["id"] != mm["id"]:
                m["status"] = "Archived"
        mm["status"] = "Active"
        return {"id": mm["id"]}

    def _op_indexes(self, co: Company) -> tuple[dict[str, list[dict]], dict[str, list[dict]], dict[str, list[dict]]]:
        tools_by_op: dict[str, list[dict]] = {}
        for t in sorted(co.op_tools.values(), key=lambda t: t["_seq"]):
            tools_by_op.setdefault(t["operationId"], []).append(self._pub(t))
        slides_by_step: dict[str, list[dict]] = {}
        for sl in sorted(co.step_slides.values(), key=lambda x: x["_seq"]):
            slides_by_step.setdefault(sl["stepId"], []).append(self._pub(sl))
        steps_by_op: dict[str, list[dict]] = {}
        for st in sorted(co.op_steps.values(), key=lambda x: (x.get("sortOrder") or 0, x["_seq"])):
            steps_by_op.setdefault(st["operationId"], []).append({
                **self._pub(st),
                "methodOperationStepSlide": list(slides_by_step.get(st["id"], ())),
            })
        return tools_by_op, steps_by_op, slides_by_step

    def _op_out(self, co: Company, o: dict, *, tools_by_op: dict[str, list[dict]] | None = None,
                steps_by_op: dict[str, list[dict]] | None = None) -> dict:
        row = self._pub(o)
        row.setdefault("workInstruction", {})
        if tools_by_op is None or steps_by_op is None:
            tools_by_op, steps_by_op, _ = self._op_indexes(co)
        row["methodOperationTool"] = list(tools_by_op.get(o["id"], ()))
        row["methodOperationParameter"] = []
        row["methodOperationStep"] = list(steps_by_op.get(o["id"], ()))
        return row

    def op_items_getMethodOperationsByMakeMethodId(self, co: Company, a: dict) -> list:
        tools_by_op, steps_by_op, _ = self._op_indexes(co)
        return [
            self._op_out(co, o, tools_by_op=tools_by_op, steps_by_op=steps_by_op)
            for o in sorted(co.ops.values(), key=lambda o: (o["order"], o["_seq"]))
            if o["makeMethodId"] == a["makeMethodId"]
        ]

    def _draft_op(self, co: Company, op_id: str) -> dict:
        op = co.ops.get(op_id)
        if op is None:
            raise ApiRefusal(404, "Method operation not found")
        if co.methods[op["makeMethodId"]]["status"] != "Draft":
            raise ApiRefusal(422, "Only a Draft make method can be edited")
        return op

    def op_items_setMethodOperationWorkInstruction(self, co: Company, a: dict) -> dict:
        op = self._draft_op(co, a["id"])
        op["workInstruction"] = markdown_doc(a["text"]) if a["text"].strip() else {}
        return {"id": op["id"]}

    def op_items_getTools(self, co: Company, a: dict) -> dict:
        s = (a.get("search") or "").casefold()
        tools = sorted((i for i in co.items.values() if i["type"] == "Tool"
                        and (s in i["readableIdWithRevision"].casefold() or s in (i.get("name") or "").casefold())),
                       key=lambda i: i["_seq"])
        rows = [{k: i.get(k) for k in ("id", "readableId", "readableIdWithRevision", "revision", "name", "active")}
                | {"itemId": i["id"]} for i in tools]
        return {"results": self._page_slice(rows, a), "count": len(rows)}

    def op_items_getTool(self, co: Company, a: dict) -> dict:
        item = co.items.get(a["itemId"])
        if item is None or item["type"] != "Tool":
            raise ApiRefusal(404, "Tool not found")
        return self._pub(item)

    def _check_tool(self, co: Company, a: dict) -> int:
        self._draft_op(co, a["operationId"])
        item = co.items.get(a["toolId"])
        if item is None or item["type"] != "Tool":
            raise ApiRefusal(422, f"Tool {a['toolId']} does not exist")
        raw_qty = a.get("quantity")
        if isinstance(raw_qty, bool):
            raise ApiRefusal(400, "quantity is a whole number of tools")
        try:
            qty = float(raw_qty)
        except (TypeError, ValueError) as exc:
            raise ApiRefusal(400, "quantity is a whole number of tools") from exc
        if not math.isfinite(qty) or qty != int(qty) or qty < 1:
            raise ApiRefusal(400, "quantity is a whole number of tools")
        return int(qty)

    def op_items_createMethodOperationTool(self, co: Company, a: dict) -> dict:
        qty = self._check_tool(co, a)
        tid = a.get("id") or self._id("mot")
        old = co.op_tools.get(tid)
        co.op_tools[tid] = {"id": tid, "operationId": a["operationId"], "toolId": a["toolId"],
                            "quantity": qty, "_seq": old["_seq"] if old else next(self._seq)}
        return {"id": tid}

    def op_items_updateMethodOperationTool(self, co: Company, a: dict) -> dict:
        if a["id"] not in co.op_tools:
            raise ApiRefusal(404, "Method operation tool not found")
        return self.op_items_createMethodOperationTool(co, a)

    def op_items_deleteMethodOperationTool(self, co: Company, a: dict) -> dict:
        t = co.op_tools.get(a["id"])
        if t is None:
            raise ApiRefusal(404, "Method operation tool not found")
        self._draft_op(co, t["operationId"])
        del co.op_tools[a["id"]]
        return {"results": [{"id": a["id"]}], "count": 1}

    def op_items_createMethodOperationStep(self, co: Company, a: dict) -> dict:
        self._draft_op(co, a["operationId"])
        sid = a.get("id") or self._id("mos")
        old = co.op_steps.get(sid)
        desc = a["description"]
        co.op_steps[sid] = {"id": sid, "operationId": a["operationId"], "name": a["name"], "type": a["type"],
                            "description": desc if isinstance(desc, dict) else markdown_doc(desc),
                            "minValue": a.get("minValue"), "maxValue": a.get("maxValue"),
                            "unitOfMeasureCode": a.get("unitOfMeasureCode"), "listValues": a.get("listValues"),
                            "sortOrder": a.get("sortOrder", 1), "required": False,
                            "_seq": old["_seq"] if old else next(self._seq)}
        return {"id": sid}

    def op_items_updateMethodOperationStep(self, co: Company, a: dict) -> dict:
        if a["id"] not in co.op_steps:
            raise ApiRefusal(404, "Method operation step not found")
        return self.op_items_createMethodOperationStep(co, a)

    def op_items_deleteMethodOperationStep(self, co: Company, a: dict) -> dict:
        st = co.op_steps.get(a["id"])
        if st is None:
            raise ApiRefusal(404, "Method operation step not found")
        self._draft_op(co, st["operationId"])
        del co.op_steps[a["id"]]
        for k in [k for k, sl in co.step_slides.items() if sl["stepId"] == a["id"]]:
            del co.step_slides[k]
        return {"results": [{"id": a["id"]}], "count": 1}

    def op_items_createMethodOperationStepSlide(self, co: Company, a: dict) -> dict:
        st = co.op_steps.get(a["stepId"])
        if st is None:
            raise ApiRefusal(404, "Method operation step not found")
        self._draft_op(co, st["operationId"])
        if not a.get("imagePath") and not a.get("modelUploadId"):
            raise ApiRefusal(400, "A slide needs an image or a model")
        sid = a.get("id") or self._id("slide")
        old = co.step_slides.get(sid)
        co.step_slides[sid] = {"id": sid, "stepId": a["stepId"], "imagePath": a.get("imagePath"),
                               "modelUploadId": a.get("modelUploadId"), "caption": a.get("caption"),
                               "sortOrder": a.get("sortOrder", 1), "size": a.get("size", "medium"),
                               "annotations": a.get("annotations") or [],
                               "_seq": old["_seq"] if old else next(self._seq)}
        return {"id": sid}

    def op_items_updateMethodOperationStepSlide(self, co: Company, a: dict) -> dict:
        if not a.get("id") or a["id"] not in co.step_slides:
            raise ApiRefusal(404, "Method operation step slide not found")
        return self.op_items_createMethodOperationStepSlide(co, a)

    def op_items_deleteMethodOperationStepSlide(self, co: Company, a: dict) -> dict:
        sl = co.step_slides.get(a["id"])
        if sl is None:
            raise ApiRefusal(404, "Method operation step slide not found")
        self._draft_op(co, co.op_steps[sl["stepId"]]["operationId"])
        del co.step_slides[a["id"]]
        return {"results": [{"id": a["id"]}], "count": 1}

    def _check_op(self, co: Company, a: dict) -> None:
        mm = co.methods.get(a["makeMethodId"])
        if mm is None:
            raise ApiRefusal(404, "Make method not found")
        if mm["status"] != "Draft":
            raise ApiRefusal(422, "Only a Draft make method can be edited; create a new version")
        if a["processId"] not in co.processes:
            raise ApiRefusal(422, f"Process {a['processId']} does not exist")
        if a.get("workCenterId") and a["workCenterId"] not in co.work_centers:
            raise ApiRefusal(422, f"Work center {a['workCenterId']} does not exist")
        if a["operationType"] == "Inspection":
            doc = a.get("inspectionDocumentId")
            if not doc:
                raise ApiRefusal(422, "An Inspection operation needs an inspection plan")
            if doc not in co.docs:
                raise ApiRefusal(422, f"Inspection plan {doc} does not exist")
        if a["operationType"] == "Process" and a.get("machineTime") is None:
            raise ApiRefusal(422, "A Process operation needs a machine time")
        if a["operationType"] != "Outside Processing" and (a.get("setupTime") is None or a.get("laborTime") is None):
            raise ApiRefusal(422, "Setup and labor time are required")

    _OP_FIELDS = tuple(k for k in _METHOD_OP if k != "id")

    _OSP_NUMBERS = ("operationLeadTime", "operationMinimumCost", "operationUnitCost")

    def _write_op(self, co: Company, oid: str, a: dict, seq: int | None = None, old: dict | None = None) -> dict:
        row = {k: a.get(k) for k in self._OP_FIELDS}
        row["order"] = float(row["order"])
        for k in ("setupTime", "laborTime", "machineTime"):  # NUMERIC(.., 2) in Carbon
            if row[k] is not None:
                row[k] = round(float(row[k]), 2)
        # Outside-processing columns default to 0 (supplier process to NULL); an update that
        # leaves one out keeps what the row had.
        for k in self._OSP_NUMBERS + ("operationSupplierProcessId",):
            if k not in a:
                row[k] = old.get(k) if old is not None else (None if k == "operationSupplierProcessId" else 0)
        row["id"] = oid
        row["_seq"] = seq if seq is not None else next(self._seq)
        prior = old if old is not None else co.ops.get(oid)
        row["workInstruction"] = (prior or {}).get("workInstruction", {})
        co.ops[oid] = row
        return row

    def op_items_createMethodOperation(self, co: Company, a: dict) -> dict:
        self._check_op(co, a)
        oid = a.get("id")
        if oid and oid in co.ops:
            old = co.ops[oid]
            if co.methods[old["makeMethodId"]]["status"] != "Draft":
                raise ApiRefusal(422, "Only a Draft make method can be edited")
            self._write_op(co, oid, a, old["_seq"], old)
        else:
            oid = oid or self._id("mop")
            self._write_op(co, oid, a)
        return {"id": oid}

    def op_items_updateMethodOperation(self, co: Company, a: dict) -> dict:
        old = co.ops.get(a["id"])
        if old is None:
            raise ApiRefusal(404, "Method operation not found")
        if co.methods[old["makeMethodId"]]["status"] != "Draft":
            raise ApiRefusal(422, "Only a Draft make method can be edited")
        self._check_op(co, a)
        self._write_op(co, a["id"], a, old["_seq"], old)
        return {"id": a["id"]}

    def op_items_deleteMethodOperation(self, co: Company, a: dict) -> dict:
        old = co.ops.get(a["id"])
        if old is None:
            raise ApiRefusal(404, "Method operation not found")
        if co.methods[old["makeMethodId"]]["status"] != "Draft":
            raise ApiRefusal(422, "Only a Draft make method can be edited")
        del co.ops[a["id"]]
        for t in [k for k, v in co.op_tools.items() if v["operationId"] == a["id"]]:
            del co.op_tools[t]
        for st in [k for k, v in co.op_steps.items() if v["operationId"] == a["id"]]:
            del co.op_steps[st]
            for sl in [k for k, v in co.step_slides.items() if v["stepId"] == st]:
                del co.step_slides[sl]
        return {"id": a["id"]}

    # -------------------------------------------------------------- quality

    def op_quality_getInspectionDocumentsForItem(self, co: Company, a: dict) -> list:
        return [self._pub(d) for d in sorted(co.docs.values(), key=lambda d: d["_seq"]) if d["partId"] == a["itemId"]]

    def op_quality_upsertInspectionDocument(self, co: Company, a: dict) -> dict:
        if a["partId"] not in co.items:
            raise ApiRefusal(404, "Part not found")
        if a.get("id"):
            doc = co.docs.get(a["id"])
            if doc is None:
                raise ApiRefusal(404, "Inspection plan not found")
            if doc["status"] != "Draft":
                raise ApiRefusal(422, "Only a Draft inspection plan can be edited")
            if "name" in a:
                doc["name"] = a["name"]
            return {"id": doc["id"]}
        did = self._id("insp")
        co.docs[did] = {"id": did, "name": a.get("name"), "partId": a["partId"], "version": 1, "status": "Draft",
                        "rootInspectionDocumentId": None, "_seq": next(self._seq)}
        return {"id": did}

    def _group(self, co: Company, doc: dict) -> list[dict]:
        root = doc["rootInspectionDocumentId"] or doc["id"]
        return [d for d in co.docs.values() if (d["rootInspectionDocumentId"] or d["id"]) == root]

    def op_quality_createInspectionDocumentVersion(self, co: Company, a: dict) -> dict:
        """Clone a plan version (keeping its name and features) into a new Draft.

        Contract (activation-only rebind, matching ``DbBackend``): features clone at
        version creation while operations keep pointing at the previous plan until
        ``activateInspectionDocumentVersion`` promotes this Draft and re-points ops.
        """
        src = co.docs.get(a["copyFromId"])
        if src is None:
            raise ApiRefusal(404, "Inspection plan not found")
        group = self._group(co, src)
        did = self._id("insp")
        co.docs[did] = {"id": did, "name": src["name"], "partId": src["partId"],
                        "version": max(d["version"] for d in group) + 1, "status": "Draft",
                        "rootInspectionDocumentId": src["rootInspectionDocumentId"] or src["id"],
                        "_seq": next(self._seq)}
        for f in sorted((f for f in co.features.values() if f["inspectionDocumentId"] == src["id"]),
                        key=lambda f: f["_seq"]):
            fid = self._id("ift")
            co.features[fid] = {**copy.deepcopy(f), "id": fid, "inspectionDocumentId": did, "_seq": next(self._seq)}
        return {"id": did}

    def op_quality_activateInspectionDocumentVersion(self, co: Company, a: dict) -> dict:
        """Promote ``a['id']`` to Active, archive prior Active versions, and rebind operations."""
        doc = co.docs.get(a["id"])
        if doc is None:
            raise ApiRefusal(404, "Inspection plan not found")
        group = self._group(co, doc)
        others = {d["id"] for d in group if d["id"] != doc["id"]}
        for d in group:
            if d["status"] == "Active" and d["id"] != doc["id"]:
                d["status"] = "Archived"
        doc["status"] = "Active"
        for o in co.ops.values():
            if o.get("inspectionDocumentId") in others:
                o["inspectionDocumentId"] = doc["id"]
        return {"id": doc["id"]}

    _FEATURE_KEYS = ("pageNumber", "label", "description", "nominalValue", "tolerancePlus", "toleranceMinus",
                     "unit", "type", *_SAMPLING)

    def op_quality_saveInspectionDocument(self, co: Company, a: dict) -> dict:
        doc = co.docs.get(a["inspectionDocumentId"])
        if doc is None:
            raise ApiRefusal(404, "Inspection plan not found")
        if doc["status"] != "Draft":
            raise ApiRefusal(422, "Only a Draft inspection plan can be edited; create a new version")
        feats = a.get("features") or {}
        creates, updates, deletes = feats.get("create", []), feats.get("update", []), feats.get("delete", [])
        # validate everything first against a pre-mutation snapshot: the save is atomic
        plan_feature_ids = {fid for fid, f in co.features.items() if f["inspectionDocumentId"] == doc["id"]}
        delete_ids: list[str] = []
        seen_deletes: set[str] = set()
        for d in deletes:
            if d not in plan_feature_ids:
                raise ApiRefusal(404, f"Characteristic {d} not found on this plan")
            if d not in seen_deletes:
                seen_deletes.add(d)
                delete_ids.append(d)
        update_ids: set[str] = set()
        for u in updates:
            uid = u["id"]
            if uid in seen_deletes:
                raise ApiRefusal(422, f"Cannot both update and delete characteristic {uid}")
            f = co.features.get(uid)
            if f is None or f["inspectionDocumentId"] != doc["id"]:
                raise ApiRefusal(404, f"Characteristic {uid} not found on this plan")
            if u.get("gaugeTypeId") and u["gaugeTypeId"] not in co.gauge_types:
                raise ApiRefusal(422, "Gauge type is not this company's")
            update_ids.add(uid)
        new_ids: list[str] = []
        for c in creates:
            if not c.get("id") and not c.get("tempId"):
                raise ApiRefusal(400, "id or tempId is required", [{"path": ["features", "create"],
                                                                     "message": "id or tempId is required"}])
            if c.get("id"):
                if (c["id"] in co.features and c["id"] not in seen_deletes) or c["id"] in new_ids:
                    raise ApiRefusal(409, f"Characteristic id {c['id']} is taken")
                new_ids.append(c["id"])
            if c.get("gaugeTypeId") and c["gaugeTypeId"] not in co.gauge_types:
                raise ApiRefusal(422, "Gauge type is not this company's")
        id_map = {}
        for d in delete_ids:
            del co.features[d]
        for u in updates:
            f = co.features[u["id"]]
            for k in self._FEATURE_KEYS:
                if k in u:
                    f[k] = u[k]
        for c in creates:
            fid = c.get("id") or self._id("ift")
            if c.get("tempId"):
                id_map[c["tempId"]] = fid
            row = {k: c.get(k) for k in self._FEATURE_KEYS}
            co.features[fid] = {**row, "id": fid, "inspectionDocumentId": doc["id"], "_seq": next(self._seq)}
        return {"inspectionDocumentId": doc["id"], "featureIdMap": id_map}

    def op_quality_getInspectionFeatures(self, co: Company, a: dict) -> list:
        return [self._pub(f) for f in sorted(co.features.values(), key=lambda f: f["_seq"])
                if f["inspectionDocumentId"] == a["inspectionDocumentId"]]

    def op_quality_getGaugeTypesList(self, co: Company, a: dict) -> list:
        return [dict(g) for g in co.gauge_types.values()]

    # -------------------------------------------------------------- resources

    def op_resources_getProcessesList(self, co: Company, a: dict) -> list:
        return [{"id": p["id"], "name": p["name"]} for p in co.processes.values()]

    def op_resources_getWorkCentersList(self, co: Company, a: dict) -> list:
        return [{"id": w["id"], "name": w["name"], "locationId": w["locationId"]} for w in co.work_centers.values()]

    def op_resources_getLocationsList(self, co: Company, a: dict) -> list:
        return [dict(loc) for loc in co.locations.values()]

    def op_resources_createProcess(self, co: Company, a: dict) -> dict:
        if any(p["name"].casefold() == a["name"].strip().casefold() for p in co.processes.values()):
            raise ApiRefusal(409, f"A process named {a['name']} already exists")
        pid = self._id("proc")
        co.processes[pid] = {"id": pid, "name": a["name"].strip(), "processType": a["processType"], "active": True}
        return {"id": pid}

    def op_resources_createWorkCenter(self, co: Company, a: dict) -> dict:
        if a["locationId"] not in co.locations:
            raise ApiRefusal(422, "Location is not this company's")
        for p in a.get("processes") or []:
            if p not in co.processes:
                raise ApiRefusal(422, f"Process {p} does not exist")
        if any(w["name"] == a["name"] and w["locationId"] == a["locationId"] for w in co.work_centers.values()):
            raise ApiRefusal(409, "A work center with this name exists at this location")
        wid = self._id("wc")
        co.work_centers[wid] = {"id": wid, "name": a["name"], "locationId": a["locationId"], "active": True,
                                "processes": list(a.get("processes") or [])}
        return {"id": wid}

    # -------------------------------------------------------------- admin / checks

    def add_model_upload(self, cid: str, item_id: str, name: str) -> dict:
        co = self.company(cid)
        with self.lock:
            rec = {"id": self._id("mdl"), "name": name, "processingStatus": "Queued", "itemId": item_id}
            self.emit(co, "INSERT", "modelUpload", rec)
            old = dict(rec)
            rec = {**rec, "processingStatus": "Success"}
            self.emit(co, "UPDATE", "modelUpload", rec, old)
            return rec

    def problems(self, cid: str) -> list[str]:
        """Anything a correct client would never leave behind (duplicates, stray drafts)."""
        co = self.company(cid)
        out: list[str] = []
        with self.lock:
            seen: dict[tuple, str] = {}
            for i in co.items.values():
                k = (i["readableId"], self._rev(i["revision"]))
                if k in seen:
                    out.append(f"duplicate item {k}")
                seen[k] = i["id"]
            for iid in co.items:
                mms = [m for m in co.methods.values() if m["itemId"] == iid]
                if sum(m["status"] == "Active" for m in mms) > 1:
                    out.append(f"item {iid}: several Active make methods")
                drafts = [m for m in mms if m["status"] == "Draft"]
                if len(drafts) > 1:
                    out.append(f"item {iid}: {len(drafts)} Draft make methods")
                versions = sorted(float(m["version"]) for m in mms)
                if versions != [float(v) for v in range(1, len(versions) + 1)]:
                    out.append(f"item {iid}: make method versions {versions}")
                for m in mms:
                    orders = [o["order"] for o in co.ops.values() if o["makeMethodId"] == m["id"]]
                    if len(orders) != len(set(orders)):
                        out.append(f"make method {m['id']}: duplicate Op Nos {sorted(orders)}")
                    stock = [x for x in co.materials.values() if x["makeMethodId"] == m["id"]
                             and ((x.get("customFields") or {}).get("mfgr") or {}).get("stock")]
                    if len(stock) > 1:
                        out.append(f"make method {m['id']}: {len(stock)} stock lines")
                docs = [d for d in co.docs.values() if d["partId"] == iid]
                roots = {d["rootInspectionDocumentId"] or d["id"] for d in docs}
                if len(roots) > 1:
                    out.append(f"item {iid}: {len(roots)} inspection plan groups")
                if sum(d["status"] == "Draft" for d in docs) > 1:
                    out.append(f"item {iid}: several Draft inspection plans")
                if sum(d["status"] == "Active" for d in docs) > 1:
                    out.append(f"item {iid}: several Active inspection plans")
                for d in docs:
                    labels = [f["label"] for f in co.features.values() if f["inspectionDocumentId"] == d["id"]]
                    if len(labels) != len(set(labels)):
                        out.append(f"plan {d['id']}: duplicate characteristic labels")
        return out

    def counts(self, cid: str, part_number: str) -> dict[str, int]:
        co = self.company(cid)
        with self.lock:
            items = [i for i in co.items.values() if i["readableId"] == part_number]
            ids = {i["id"] for i in items}
            mms = [m for m in co.methods.values() if m["itemId"] in ids]
            docs = [d for d in co.docs.values() if d["partId"] in ids]
            mm_ids = {m["id"] for m in mms}
            doc_ids = {d["id"] for d in docs}
            return {"items": len(items), "make_methods": len(mms),
                    "drafts": sum(m["status"] == "Draft" for m in mms),
                    "operations": sum(o["makeMethodId"] in mm_ids for o in co.ops.values()),
                    "plans": len(docs), "features": sum(f["inspectionDocumentId"] in doc_ids
                                                         for f in co.features.values())}


# ------------------------------------------------------------------ the server


class CarbonMock:
    """State + limits + faults, served by :meth:`asgi` (FastAPI wrapped in the fault layer)."""

    def __init__(self, cfg: MockConfig | None = None):
        self.cfg = cfg or MockConfig()
        self.state = CarbonState(self.cfg)
        self.limits = RateLimiter(self.cfg)
        self.faults = Faults(self.cfg.seed)
        self._req_lock = threading.Lock()
        self.requests = 0
        self.uploads = 0
        self.fault_errors: deque[str] = deque(maxlen=200)
        self.fastapi = self._build_fastapi()
        self.asgi = _FaultLayer(self.fastapi, self)

    def requests_snapshot(self) -> int:
        with self._req_lock:
            return self.requests

    def reset(self) -> None:
        self.state = CarbonState(self.cfg)
        self.limits = RateLimiter(self.cfg)
        self.faults = Faults(self.cfg.seed)
        self.fault_errors.clear()

    def _build_fastapi(self) -> FastAPI:
        app = FastAPI(title="Carbon API mock", openapi_url=None, docs_url=None, redoc_url=None)
        mock = self

        @app.get("/api/v1/openapi.json")
        def spec() -> JSONResponse:
            return JSONResponse(openapi_spec())

        @app.post("/api/v1/{module}/{operation}")
        async def call(module: str, operation: str, request: Request):
            company = request.scope["carbon.company"]
            raw = await request.body()
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                return JSONResponse(_error_body(400, "body is not JSON"), status_code=400)
            status, result = mock.state.dispatch(company, f"{module}/{operation}", body)
            if status == 200 and f"{module}/{operation}" in PAGED and not isinstance(result, dict):
                result = {"results": result, "count": len(result)}
            if status == 200 and isinstance(result, dict) and str(result.get("signedUrl", "")).startswith("/"):
                result = {**result, "signedUrl": str(request.base_url).rstrip("/") + result["signedUrl"]}
            return JSONResponse(result, status_code=status)

        @app.put("/storage/v1/object/upload/sign/{path:path}")
        async def signed_upload(path: str, request: Request):
            st, body = mock.state.upload(request.query_params.get("token", ""), path, await request.body(),
                                         request.headers.get("content-type", "application/octet-stream"))
            mock.uploads += st == 200
            return JSONResponse(body, status_code=st)

        @app.get("/_mock/state")
        def state() -> JSONResponse:
            with mock.state.lock:
                return JSONResponse({cid: {k: list(v.values()) if isinstance(v, dict) else v
                                           for k, v in vars(co).items()
                                           if k not in ("id", "blobs", "upload_tokens")}
                                     for cid, co in mock.state.companies.items()})

        @app.get("/_mock/stats")
        def stats() -> JSONResponse:
            return JSONResponse({
                "requests": mock.requests_snapshot(),
                "rate_limited": mock.limits.refused,
                "injected": mock.faults.injected,
                "applied": mock.state.applied,
                "webhook_dropped": mock.state.webhook_dropped,
                "fault_errors": list(mock.fault_errors),
            })

        @app.get("/_mock/webhooks")
        def webhooks(offset: int = 0, limit: int | None = None) -> JSONResponse:
            if offset < 0 or (limit is not None and limit < 0):
                return JSONResponse(_error_body(400, "offset and limit must be >= 0"), status_code=400)
            with mock.state.lock:
                items = list(mock.state.webhook_outbox)
            page = items[offset:] if limit is None else items[offset:offset + limit]
            return JSONResponse(page)

        @app.post("/_mock/faults")
        async def faults(request: Request) -> JSONResponse:
            try:
                body = json.loads(await request.body() or b"{}")
            except (UnicodeDecodeError, ValueError):
                return JSONResponse(_error_body(400, "body must be valid JSON"), status_code=400)
            if not isinstance(body, dict):
                return JSONResponse(_error_body(400, "body must be a JSON object"), status_code=400)
            rates = body.get("rates")
            forced = body.get("forced")
            only_ops_raw = body.get("only_ops")
            if rates is not None and not isinstance(rates, dict):
                return JSONResponse(_error_body(400, "rates must be an object"), status_code=400)
            if forced is not None and not isinstance(forced, list):
                return JSONResponse(_error_body(400, "forced must be an array"), status_code=400)
            only_ops: set[str] | None = None
            if only_ops_raw is not None:
                if not isinstance(only_ops_raw, list) or not all(isinstance(x, str) for x in only_ops_raw):
                    return JSONResponse(_error_body(400, "only_ops must be an array of strings"), status_code=400)
                only_ops = set(only_ops_raw)
            try:
                mock.faults.set(rates, forced, only_ops)
            except ValueError as exc:
                return JSONResponse(_error_body(400, str(exc)), status_code=400)
            return JSONResponse({"ok": True})

        return app


class _FaultLayer:
    """ASGI wrapper: auth, rate limits, latency and injected faults around the FastAPI app."""

    def __init__(self, app, mock: CarbonMock):
        self.app = app
        self.mock = mock

    @staticmethod
    async def _drain_body(receive) -> None:
        while True:
            msg = await receive()
            mtype = msg.get("type")
            if mtype == "http.disconnect":
                return
            if mtype == "http.request" and not msg.get("more_body", False):
                return

    @staticmethod
    async def _text(send, status: int, text: str, headers: dict[str, str] | None = None) -> None:
        body = text.encode()
        hdrs = [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())]
        hdrs += [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
        await send({"type": "http.response.start", "status": status, "headers": hdrs})
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    async def _json(send, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    async def _drop(send) -> None:
        """Start a response, send part of it, then return: the server closes the connection mid-body."""
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", b"4096")]})
        await send({"type": "http.response.body", "body": b'{"trunc', "more_body": True})

    @staticmethod
    def _parse_headers(raw_headers) -> tuple[dict[str, str] | None, str | None]:
        parsed: dict[str, str] = {}
        seen_auth: dict[str, int] = {}
        for k_b, v_b in raw_headers:
            try:
                k = k_b.decode("utf-8").lower()
                v = v_b.decode("utf-8")
            except UnicodeDecodeError:
                return None, "Malformed request header encoding"
            if k in ("authorization", "carbon-key"):
                seen_auth[k] = seen_auth.get(k, 0) + 1
                if seen_auth[k] > 1:
                    return None, f"Duplicate {k} header"
            parsed[k] = v
        return parsed, None

    @staticmethod
    def _is_loopback_client(scope: dict) -> bool:
        client = scope.get("client")
        if not client:
            return False
        host = str(client[0]).strip("[]").lower()
        return host in _LOOPBACK_HOSTS

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        mock = self.mock
        path = scope["path"]
        method = scope.get("method", "")

        if path.startswith("/_mock"):
            headers, hdr_err = self._parse_headers(scope.get("headers", ()))
            if hdr_err:
                await self._drain_body(receive)
                return await self._text(send, 401, hdr_err)
            assert headers is not None
            if not mock.cfg.debug_endpoints:
                await self._drain_body(receive)
                return await self._text(send, 404, "Mock debug endpoints disabled")
            if not self._is_loopback_client(scope):
                await self._drain_body(receive)
                return await self._text(send, 403, "Mock debug endpoints require loopback client")
            if mock.cfg.mock_token is not None:
                tok = headers.get("x-mock-token") or ""
                if not tok and headers.get("authorization", "").lower().startswith("bearer "):
                    tok = headers["authorization"][7:].strip()
                if not hmac.compare_digest(tok, mock.cfg.mock_token):
                    await self._drain_body(receive)
                    return await self._text(send, 401, "Invalid mock control token")
            return await self.app(scope, receive, send)

        if not path.startswith("/api/v1/"):
            return await self.app(scope, receive, send)
        if method == "GET" and path == "/api/v1/openapi.json":
            return await self.app(scope, receive, send)

        with mock._req_lock:
            mock.requests += 1
        headers, hdr_err = self._parse_headers(scope.get("headers", ()))
        if hdr_err:
            await self._drain_body(receive)
            return await self._text(send, 401, hdr_err)
        assert headers is not None
        auth = headers.get("authorization", "")
        key = auth[7:].strip() if auth.lower().startswith("bearer ") else headers.get("carbon-key", "")
        company = mock.cfg.api_keys.get(key) if key.startswith("crbn_") else None
        if company is None:
            await self._drain_body(receive)
            return await self._text(send, 401, "Invalid API key")
        scope = {**scope, "carbon.company": company}
        if method != "POST":
            return await self.app(scope, receive, send)

        if mock.cfg.latency_s:
            await asyncio.sleep(mock.cfg.latency_s)
        retry, rl_headers = mock.limits.check(key, company)
        if retry is not None:
            await self._drain_body(receive)
            return await self._text(send, 429, "Rate limit exceeded", rl_headers)

        raw_op = path[len("/api/v1/"):]
        op = raw_op.strip("/")
        if raw_op != op and op in SPEC:
            scope = {**scope, "path": f"/api/v1/{op}"}
        fault = mock.faults.pick(op) if op in SPEC else None
        if fault is None:
            return await self.app(scope, receive, send)
        if fault == "429":
            await self._drain_body(receive)
            return await self._text(send, 429, "Rate limit exceeded",
                                    {"Retry-After": mock.cfg.fault_retry_after, "X-RateLimit-Remaining": "0"})
        if fault == "500_before":
            await self._drain_body(receive)
            return await self._json(send, 500, _error_body(500, "Injected failure"))
        if fault == "503_before":
            await self._drain_body(receive)
            return await self._json(send, 503, _error_body(503, "Injected outage"))
        if fault == "timeout_before":
            await self._drain_body(receive)
            await asyncio.sleep(mock.cfg.timeout_sleep_s)
            return await self._json(send, 503, _error_body(503, "Injected timeout"))
        if fault == "drop_before":
            await self._drain_body(receive)
            return await self._drop(send)
        captured: list[dict] = []

        async def capture(message):
            captured.append(message)

        await self.app(scope, receive, capture)  # the write is applied
        if fault == "500_after":
            return await self._json(send, 500, _error_body(500, "Injected failure after commit"))
        if fault == "drop_after":
            return await self._drop(send)
        if fault == "timeout_after":
            await asyncio.sleep(mock.cfg.timeout_sleep_s)
            has_start = any(m.get("type") == "http.response.start" for m in captured)
            last_body = [m for m in captured if m.get("type") == "http.response.body"]
            complete = has_start and bool(last_body) and not last_body[-1].get("more_body", False)
            if not complete:
                msg = f"timeout_after captured incomplete response for {op}: {len(captured)} events"
                mock.fault_errors.append(msg)
                log.warning(msg)
                raise RuntimeError(msg)
            try:
                for m in captured:
                    await send(m)
            except Exception as exc:  # noqa: BLE001 - client typically already timed out and closed socket
                msg = f"timeout_after replay error on {op}: {type(exc).__name__}: {exc}"
                mock.fault_errors.append(msg)
                log.warning(msg)
            return
        raise RuntimeError(f"unhandled fault {fault}")  # pragma: no cover
