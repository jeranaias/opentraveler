"""Direct-Postgres Carbon backend. TEST PATH ONLY, for our own self-hosted Carbon.

Writes the same records an engineer would make in Carbon's UI, straight into
Carbon's Postgres, following Carbon's own invariants:

- every row carries ``companyId`` and the audit ``createdBy``/``updatedBy``;
- ids come from the table defaults (``xid()`` / ``id('idc')``), never from us;
- the part is an ``item`` row (one per revision, ``readableId`` = part number)
  plus a ``part`` row keyed by the readable id;
- operations are only ever written into a **Draft** ``makeMethod`` version; an
  Active version is never edited. Activation archives the previously Active
  version of the item under a lock on all its versions;
- the inspection plan is a versioned ``inspectionDocument``: only a Draft is
  edited, publishing archives the Active version of the same version group
  and repoints method operations to the new one.

Idempotency: our own ids are stored under ``customFields.mfgr.id`` (process,
work center) and the inspection plan is found by its name inside the item's
plan version group. Every replace is a diff (update / insert / delete by key),
so writing the same input twice leaves the same rows with the same ids.

Values written (sampling columns, tolerance text) and the ``read_back`` shape
are the same as :class:`~mfgr.carbon.http_backend.HttpBackend`, so the two are
interchangeable under ``mfgr.carbon.release`` and ``mfgr.carbon.queue``.

Master data stays Carbon's (see :mod:`mfgr.carbon.mapping`): work centers and
processes are resolved through the admin's mapping (or our own earlier, opt-in
records), never renamed or re-rated; differences are reported in ``warnings``.

Besides operations and the inspection plan, a release writes one stock line
(``methodMaterial``, our line only, tagged), outside-processing terms on outside
operations, the approval record (approver, time, draft id, content hash) and the
release flags on the make-method version, and, with storage access, the drawing
and STEP as item files.

Driver: pg8000 (BSD). Connection: a ``postgresql://user:pass@host:port/db`` URL
with rights on Carbon's ``public`` schema (on the test instance the ``postgres``
role, which bypasses RLS).
"""

from __future__ import annotations

import json
import logging
import os
import re
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import pg8000.native

from mfgr.carbon import floor as floor_mod
from mfgr.carbon.base import CarbonBackend
from mfgr.carbon.floor import char_labels, doc_text, feature_description, feature_type, paragraph_doc
from mfgr.carbon.http_backend import fmt_num, parse_num, sampling_to_carbon, to_minutes
from mfgr.carbon.mapping import (
    STOCK_FLAG, CarbonMapping, approval_record, document_names, drawing_flags, load_mapping,
    mapping_fingerprint, overhead_rate, overhead_warning, rates_include_overhead, stock_quantity, stock_spec,
    stock_tag, with_shop,
)
from mfgr.carbon.queue import CARBON_TIME_DP
from mfgr.model import Characteristic, Draft, Operation, PartInput, ShopConfig, WorkCenter

log = logging.getLogger(__name__)

_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_DOC_CTYPES: dict[str, str] = {
    "pdf": "application/pdf",
    "dxf": "image/vnd.dxf",
    "step": "model/step",
    "png": "image/png",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# Our work-center kind -> Carbon operationType.
KIND_TO_OPERATION_TYPE: dict[str, str] = {
    "outside": "Outside Processing",
    "inspect": "Inspection",
    "cmm": "Inspection",
}

PROCESS_KEY_PREFIX = "process:"  # ensure_shop map: "process:<our process id>" -> Carbon process id

SETUP_UNIT = "Total Minutes"
RUN_UNIT = "Minutes/Piece"

MFGR_KEY = "mfgr"  # key inside customFields

SAMPLING_COLS = ("samplingPlanType", "samplingSampleSize", "samplingPercentage", "samplingAql",
                 "samplingInspectionLevel", "samplingSeverity")


class CarbonReleaseError(RuntimeError):
    """A release input that Carbon's own rules would refuse, or a broken invariant."""


def operation_type_for(kind: str) -> str:
    return KIND_TO_OPERATION_TYPE.get(kind, "Process")


def plan_name(readable_id: str, revision: str) -> str:
    return f"{readable_id} rev {revision} inspection plan"


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return v


def _order_key(order: Any) -> int | float:
    f = float(order)
    return int(f) if f.is_integer() else f


def connect(dsn: str, timeout: int = 10) -> pg8000.native.Connection:
    """Open a pg8000 connection from a ``postgresql://`` URL."""
    u = urlparse(dsn)
    if u.scheme not in ("postgresql", "postgres"):
        raise CarbonReleaseError("CARBON_DSN must be a postgresql:// URL")
    q = parse_qs(u.query)
    sslmode = q.get("sslmode", ["disable"])[0]
    sslrootcert = q.get("sslrootcert", [None])[0]
    if sslmode in ("disable", "allow", "prefer"):
        ssl_ctx: ssl.SSLContext | bool | None = None
    elif sslmode == "require":
        if sslrootcert:
            ctx = ssl.create_default_context(cafile=sslrootcert)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_REQUIRED
            ssl_ctx = ctx
        else:
            ssl_ctx = True
    elif sslmode == "verify-ca":
        ctx = ssl.create_default_context(cafile=sslrootcert)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
        ssl_ctx = ctx
    elif sslmode == "verify-full":
        ctx = ssl.create_default_context(cafile=sslrootcert)
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        ssl_ctx = ctx
    else:
        raise CarbonReleaseError(f"unsupported sslmode {sslmode!r}")
    return pg8000.native.Connection(
        user=unquote(u.username or "postgres"),
        password=unquote(u.password) if u.password else None,
        host=u.hostname or "127.0.0.1",
        port=u.port or 5432,
        database=(u.path or "/postgres").lstrip("/") or "postgres",
        timeout=timeout,
        ssl_context=ssl_ctx,
    )


_PLACEHOLDER = re.compile(r"%(s|%)")


def _native_sql(sql: str, n: int) -> str:
    """``%s`` placeholders -> pg8000 native ``:pN``; ``%%`` -> ``%``."""
    i = -1

    def sub(m: re.Match) -> str:
        nonlocal i
        if m.group(1) == "%":
            return "%"
        i += 1
        return f":p{i}"

    out = _PLACEHOLDER.sub(sub, sql)
    if i + 1 != n:
        raise CarbonReleaseError(f"SQL has {i + 1} placeholders, {n} values given")
    return out


class DbBackend(CarbonBackend):
    def __init__(
        self,
        dsn: str,
        company_id: str | None = None,
        user_id: str | None = None,
        location_id: str | None = None,
        connect_timeout: int = 10,
        mapping: CarbonMapping | None = None,
        storage_url: str | None = None,
        service_key: str | None = None,
        test_instance: bool | None = None,
    ) -> None:
        # The storage service-role key bypasses row-level security. It is accepted only for an
        # instance the config explicitly marks as a test instance (test_instance=True or
        # MFGR_CARBON_TEST_INSTANCE=1); a customer's Carbon gets documents over the API.
        if test_instance is None:
            test_instance = os.environ.get("MFGR_CARBON_TEST_INSTANCE", "").strip().lower() in ("1", "true", "yes")
        if service_key and not test_instance:
            raise CarbonReleaseError(
                "refusing the storage service-role key: it bypasses row-level security and is only for a "
                "Carbon test instance (set test_instance=True or MFGR_CARBON_TEST_INSTANCE=1 for one); "
                "otherwise attach documents over the API (HttpBackend)")
        self.test_instance = bool(test_instance)
        self.conn = connect(dsn, connect_timeout)
        self._depth = 0
        try:
            self.company_id = company_id or self._only_company()
            self.user_id = user_id or self._company_user()
            self._require_audit_identity()
            self.mapping = mapping or load_mapping()
            if location_id:
                self.mapping = self.mapping.model_copy(update={"location_id": location_id})
        except BaseException:
            try:
                self.conn.close()
            except Exception as close_exc:  # noqa: BLE001
                log.warning("closing DbBackend connection after init failure: %s", close_exc)
            raise
        self._location_id: str | None = None
        self.storage_url = (storage_url or "").rstrip("/") or None  # e.g. http://127.0.0.1:54321/storage/v1
        self.service_key = service_key
        self._shop_kinds: dict[str, str] = {}  # our work center id -> kind
        self._shop: ShopConfig | None = None
        self._draft: Draft | None = None
        self.warnings: list[str] = []  # master-data differences seen this release (never written)
        self.calls = 0  # backend method calls, for ReleaseResult.calls

    # ---------- plumbing ----------

    def _require_audit_identity(self) -> None:
        if not isinstance(getattr(self, "company_id", None), str) or not self.company_id.strip():
            raise CarbonReleaseError("company_id is required for Carbon DB operations")
        if not isinstance(getattr(self, "user_id", None), str) or not self.user_id.strip():
            raise CarbonReleaseError("user_id is required for Carbon DB writes")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "DbBackend":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @contextmanager
    def tx(self) -> Iterator[None]:
        """One real transaction; nested uses join the outer one."""
        if self._depth:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        self.conn.run("BEGIN")
        self._depth = 1
        try:
            yield
        except BaseException:
            self._depth = 0
            self.conn.run("ROLLBACK")
            raise
        self._depth = 0
        self.conn.run("COMMIT")

    def _q(self, sql: str, params: tuple = ()) -> list[dict]:
        rows = self.conn.run(_native_sql(sql, len(params)), **{f"p{i}": v for i, v in enumerate(params)})
        cols = [c["name"] for c in (self.conn.columns or [])]
        return [dict(zip(cols, r)) for r in (rows or [])]

    def _one(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self._q(sql, params)
        return rows[0] if rows else None

    def _only_company(self) -> str:
        rows = self._q('SELECT "id" FROM "company" ORDER BY "createdAt" LIMIT 2')
        if len(rows) != 1:
            raise CarbonReleaseError(
                f"expected exactly one company on the test instance, found {len(rows)}; pass company_id"
            )
        return rows[0]["id"]

    def _company_user(self) -> str:
        row = self._one(
            'SELECT "userId" FROM "userToCompany" WHERE "companyId" = %s AND "role" = \'employee\' '
            'ORDER BY "userId" LIMIT 1',
            (self.company_id,),
        )
        if not row:
            raise CarbonReleaseError("no employee user in the company; pass user_id")
        return row["userId"]

    def _lock(self, key: str) -> None:
        self._q("SELECT 1 AS locked FROM pg_advisory_xact_lock(hashtext(%s::text))",
                (f"mfgr:{self.company_id}:{key}",))

    def _active_mapping(self, shop: ShopConfig | None = None) -> CarbonMapping:
        s = shop if shop is not None else self._shop
        return with_shop(self.mapping, s) if s is not None else self.mapping

    def set_release_context(self, *, shop: ShopConfig | None = None, draft: Draft | None = None,
                            draft_id: str | None = None, **_: Any) -> None:
        """Same hook as HttpBackend: the shop (work-center kinds) and the draft being released
        (stock line, approval record), without widening the backend interface."""
        if shop is not None:
            self._shop = shop
            self._shop_kinds.update({wc.id: wc.kind for wc in shop.work_centers})
        if draft is not None:
            self._draft = draft
        elif draft_id is not None and self._draft is not None and self._draft.id != draft_id:
            self._draft = None

    def _location(self) -> str:
        """The Carbon location new records go into: the mapped one, or the company's only one.
        Never picks among several."""
        if self._location_id:
            return self._location_id
        rows = self._q('SELECT "id", "name" FROM "location" WHERE "companyId" = %s ORDER BY "name", "id"',
                       (self.company_id,))
        want = self.mapping.location_id
        if want:
            if want not in {r["id"] for r in rows}:
                raise CarbonReleaseError(f"mapped location {want!r} is not a location of this company")
            self._location_id = want
        elif len(rows) == 1:
            self._location_id = rows[0]["id"]
        elif rows:
            raise CarbonReleaseError(
                f"the company has {len(rows)} locations ({', '.join(r['name'] for r in rows)}); "
                "set location_id in the Carbon mapping")
        elif self.mapping.create_missing:
            row = self._one(
                'INSERT INTO "location" ("name", "addressLine1", "city", "postalCode", "timezone", '
                '"companyId", "createdBy") VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING "id"',
                ("Test Shop", "n/a", "n/a", "00000", "UTC", self.company_id, self.user_id),
            )
            self._location_id = row["id"]
        else:
            raise CarbonReleaseError("the company has no location; create one in Carbon")
        return self._location_id

    # ---------- shop ----------

    def ensure_shop(self, shop: ShopConfig) -> dict[str, str]:
        """Resolve our processes and work centers to existing Carbon records: the admin's
        mapping first, then records a release created earlier (tagged with our id). Carbon's
        names and rates are never changed; differences become ``self.warnings``. Missing
        records are created only with ``mapping.create_missing``; otherwise the release stops
        and names every missing record."""
        self._require_audit_identity()
        self.calls += 1
        self.warnings = []
        self._shop = shop
        out: dict[str, str] = {}
        missing: list[str] = []
        with self.tx():
            self._lock("shop")
            processes: dict[str, WorkCenter] = {}
            for wc in shop.work_centers:
                processes.setdefault(wc.process_id, wc)
                self._shop_kinds[wc.id] = wc.kind
            for pid, wc in processes.items():
                cid = self._ensure_process(pid, wc)
                if cid is None:
                    missing.append(f"process {pid} ({wc.process_name})")
                else:
                    out[PROCESS_KEY_PREFIX + pid] = cid
            seen: set[str] = set()
            for wc in shop.work_centers:
                if wc.id in seen:
                    raise CarbonReleaseError(f"duplicate work center id {wc.id!r}")
                seen.add(wc.id)
                proc = out.get(PROCESS_KEY_PREFIX + wc.process_id)
                wc_id = self._ensure_work_center(wc, proc)
                if wc_id is None:
                    missing.append(f"work center {wc.id} ({wc.name})")
                else:
                    out[wc.id] = wc_id
            if missing:
                raise CarbonReleaseError(
                    "not in Carbon: " + ", ".join(missing)
                    + ". Map them to existing Carbon records in the Carbon mapping (work_centers / processes), "
                    "or set create_missing to let a release create them")
        return out

    def _ensure_process(self, pid: str, wc: WorkCenter) -> str | None:
        ptype = operation_type_for(wc.kind)
        cid = self._active_mapping().processes.get(pid)
        if cid:
            row = self._one('SELECT "id", "name", "processType" FROM "process" WHERE "id" = %s AND "companyId" = %s',
                            (cid, self.company_id))
            if row is None:
                raise CarbonReleaseError(f"mapped process {pid} -> {cid} does not exist in Carbon")
        else:
            row = self._one(
                'SELECT "id", "name", "processType" FROM "process" WHERE "companyId" = %s '
                "AND \"customFields\"->'mfgr'->>'id' = %s",
                (self.company_id, pid),
            )
        if row:
            for field, have, want in (("name", row["name"], wc.process_name), ("processType", row["processType"], ptype)):
                if have != want:
                    self.warnings.append(f"process {pid} (Carbon {row['id']}): {field} is {have!r} in Carbon, "
                                         f"{want!r} in our shop config; Carbon kept")
            return row["id"]
        if not self.mapping.create_missing:
            return None
        row = self._one(
            'INSERT INTO "process" ("name", "processType", "defaultStandardFactor", "customFields", '
            '"companyId", "createdBy") VALUES (%s, %s, %s, %s::jsonb, %s, %s) RETURNING "id"',
            (wc.process_name, ptype, RUN_UNIT, json.dumps({MFGR_KEY: {"id": pid}}), self.company_id, self.user_id),
        )
        return row["id"]

    def _ensure_work_center(self, wc: WorkCenter, process_id: str | None) -> str | None:
        cid = self._active_mapping().work_centers.get(wc.id)
        cols = '"id", "name", "laborRate", "machineRate", "overheadRate", "locationId", "active", "customFields"'
        if cid:
            row = self._one(f'SELECT {cols} FROM "workCenter" WHERE "id" = %s AND "companyId" = %s',
                            (cid, self.company_id))
            if row is None:
                raise CarbonReleaseError(f"mapped work center {wc.id} -> {cid} does not exist in Carbon")
        else:
            row = self._one(
                f'SELECT {cols} FROM "workCenter" '
                "WHERE \"companyId\" = %s AND \"customFields\"->'mfgr'->>'id' = %s",
                (self.company_id, wc.id),
            )
        if row:
            for field, have, want in (
                ("name", row["name"], wc.name),
                ("laborRate", Decimal(str(row["laborRate"])), Decimal(str(wc.labor_rate_per_hr))),
                ("machineRate", Decimal(str(row["machineRate"])), Decimal(str(wc.machine_rate_per_hr))),
            ):
                if have != want:
                    self.warnings.append(f"work center {wc.id} (Carbon {row['id']}): {field} is {_jsonable(have)!r} "
                                         f"in Carbon, {_jsonable(want)!r} in our shop config; Carbon kept")
            note = overhead_warning(wc, row.get("overheadRate"), rates_include_overhead(self._shop))
            if note:
                self.warnings.append(note)
            if not row["active"]:
                self.warnings.append(f"work center {wc.id} (Carbon {row['id']}) is inactive in Carbon")
            if self.mapping.location_id and row["locationId"] != self.mapping.location_id:
                self.warnings.append(f"work center {wc.id} (Carbon {row['id']}) is at location {row['locationId']}, "
                                     f"not the mapped {self.mapping.location_id}")
            if process_id and not self._one(
                'SELECT 1 AS ok FROM "workCenterProcess" WHERE "workCenterId" = %s AND "processId" = %s '
                'AND "companyId" = %s', (row["id"], process_id, self.company_id)):
                self.warnings.append(f"work center {wc.id} (Carbon {row['id']}) is not set up in Carbon for "
                                     f"process {wc.process_id} ({process_id})")
            return row["id"]
        if not self.mapping.create_missing or process_id is None:
            return None
        # Carbon's workCenter table has no processType column; process linkage lives in workCenterProcess below.
        fields = json.dumps({MFGR_KEY: {"id": wc.id, "kind": wc.kind}})
        row = self._one(
            'INSERT INTO "workCenter" ("name", "description", "locationId", "laborRate", "machineRate", '
            '"overheadRate", "defaultStandardFactor", "customFields", "companyId", "createdBy") '
            'VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s) RETURNING "id"',
            (wc.name, wc.kind, self._location(), Decimal(str(wc.labor_rate_per_hr)),
             Decimal(str(wc.machine_rate_per_hr)), Decimal(str(overhead_rate(wc))), RUN_UNIT, fields,
             self.company_id, self.user_id),
        )
        note = overhead_warning(wc, overhead_rate(wc), rates_include_overhead(self._shop))
        if note:
            self.warnings.append(note)
        self._q(
            'INSERT INTO "workCenterProcess" ("workCenterId", "processId", "companyId", "createdBy") '
            'VALUES (%s, %s, %s, %s)',
            (row["id"], process_id, self.company_id, self.user_id),
        )
        return row["id"]

    # ---------- part ----------

    def upsert_part(self, part: PartInput) -> str:
        self._require_audit_identity()
        self.calls += 1
        name = (part.description or part.part_number).strip()
        with self.tx():
            self._lock(f"item:{part.part_number}")
            row = self._one(
                'SELECT "id", "name", "description" FROM "item" WHERE "readableId" = %s AND "revision" = %s '
                'AND "companyId" = %s AND "type" = \'Part\'',
                (part.part_number, part.revision, self.company_id),
            )
            if row:
                if row["name"] != name or (row["description"] or "") != (part.description or ""):
                    self._q(
                        'UPDATE "item" SET "name" = %s, "description" = %s, "updatedBy" = %s, "updatedAt" = now() '
                        'WHERE "id" = %s AND "companyId" = %s',
                        (name, part.description or None, self.user_id, row["id"], self.company_id),
                    )
                item_id = row["id"]
            else:
                uom = self._one(
                    'SELECT "code" FROM "unitOfMeasure" WHERE "companyId" = %s AND "code" = \'EA\'',
                    (self.company_id,),
                )
                row = self._one(
                    'INSERT INTO "item" ("readableId", "revision", "name", "description", "type", '
                    '"replenishmentSystem", "defaultMethodType", "itemTrackingType", "unitOfMeasureCode", '
                    '"active", "companyId", "createdBy") VALUES (%s, %s, %s, %s, \'Part\', \'Make\', '
                    "'Make to Order', 'Inventory', %s, true, %s, %s) RETURNING \"id\"",
                    (part.part_number, part.revision, name, part.description or None,
                     uom["code"] if uom else None, self.company_id, self.user_id),
                )
                item_id = row["id"]
            self._q(
                'INSERT INTO "part" ("id", "companyId", "createdBy") SELECT %s::text, %s::text, %s::text '
                'WHERE NOT EXISTS (SELECT 1 FROM "part" WHERE "id" = %s AND "companyId" = %s)',
                (part.part_number, self.company_id, self.user_id, part.part_number, self.company_id),
            )
        return item_id

    def _item(self, item_id: str) -> dict:
        row = self._one(
            'SELECT "id", "readableId", "revision", "name", "description" FROM "item" '
            'WHERE "id" = %s AND "companyId" = %s',
            (item_id, self.company_id),
        )
        if not row:
            raise CarbonReleaseError(f"item {item_id} not found in company")
        return row

    def _lock_item_methods(self, item_id: str) -> list[dict]:
        """Lock every make-method version of the item, in id order."""
        return self._q(
            'SELECT "id", "version", "status", "changeOrderId" FROM "makeMethod" '
            'WHERE "itemId" = %s AND "companyId" = %s ORDER BY "id" FOR UPDATE',
            (item_id, self.company_id),
        )

    # ---------- make method ----------

    def draft_make_method(self, item_id: str) -> str:
        self._require_audit_identity()
        self.calls += 1
        with self.tx():
            self._item(item_id)
            versions = self._lock_item_methods(item_id)
            drafts = [v for v in versions if v["status"] == "Draft" and v["changeOrderId"] is None]
            if drafts:
                return max(drafts, key=lambda v: v["version"])["id"]
            next_version = max((Decimal(str(v["version"])) for v in versions), default=Decimal(0)) + 1
            row = self._one(
                'INSERT INTO "makeMethod" ("itemId", "version", "status", "companyId", "createdBy") '
                'VALUES (%s, %s, \'Draft\', %s, %s) RETURNING "id"',
                (item_id, next_version, self.company_id, self.user_id),
            )
            return row["id"]

    def _method(self, make_method_id: str, lock: bool = False) -> dict:
        row = self._one(
            'SELECT "id", "itemId", "version", "status" FROM "makeMethod" WHERE "id" = %s AND "companyId" = %s'
            + (" FOR UPDATE" if lock else ""),
            (make_method_id, self.company_id),
        )
        if not row:
            raise CarbonReleaseError(f"make method {make_method_id} not found")
        return row

    def _kind_of(self, carbon_wc_id: str) -> str:
        """Work-center kind recorded by ensure_shop, for a backend that did not run it itself."""
        row = self._one(
            "SELECT \"customFields\"->'mfgr'->>'kind' AS kind FROM \"workCenter\" "
            'WHERE "id" = %s AND "companyId" = %s',
            (carbon_wc_id, self.company_id),
        )
        return (row or {}).get("kind") or ""

    OP_COLS = ("operationType", "processId", "workCenterId", "description", "setupTime", "setupUnit",
               "laborTime", "laborUnit", "machineTime", "machineUnit", "operationSupplierProcessId",
               "operationLeadTime", "operationMinimumCost", "operationUnitCost", "customFields")

    def _outside_terms(self, op: Operation, carbon_process_id: str, flags: list[str]) -> dict[str, Any]:
        """Supplier process, lead time and costs for an outside operation. Unknown values are
        written as NULL (never 0) and flagged for purchasing."""
        terms = self._active_mapping().outside.get(op.work_center_id)
        out: dict[str, Any] = {"operationSupplierProcessId": None, "operationLeadTime": None,
                               "operationMinimumCost": None, "operationUnitCost": None}
        where = f"op {op.seq} outside processing ({op.work_center_id})"
        sp = None
        if terms is None or not terms.supplier_process_id:
            flags.append(f"{where}: no supplier process mapped; supplier, lead time and cost are left "
                         "empty for purchasing to fill in Carbon")
        else:
            sp = self._one(
                'SELECT "id", "processId", "leadTime", "minimumCost" FROM "supplierProcess" '
                'WHERE "id" = %s AND "companyId" = %s',
                (terms.supplier_process_id, self.company_id),
            )
            if sp is None:
                flags.append(f"{where}: mapped supplier process {terms.supplier_process_id} does not exist in Carbon")
            elif sp["processId"] != carbon_process_id:
                flags.append(f"{where}: mapped supplier process {sp['id']} is for another process "
                             f"({sp['processId']}, the operation runs {carbon_process_id})")
                sp = None
            else:
                out["operationSupplierProcessId"] = sp["id"]
        if terms is not None and terms.lead_days is not None:
            lead = Decimal(str(terms.lead_days))
        elif sp is not None and sp["leadTime"] is not None and Decimal(str(sp["leadTime"])) > 0:
            lead = Decimal(str(sp["leadTime"]))
        else:
            lead = None
        if sp is not None and lead is None:
            flags.append(f"{where}: lead time is not set (Carbon supplier process has 0); left empty")
        if terms is not None and terms.minimum_cost is not None:
            out["operationMinimumCost"] = Decimal(str(terms.minimum_cost))
        elif sp is not None and sp["minimumCost"] is not None:
            out["operationMinimumCost"] = Decimal(str(sp["minimumCost"]))
        elif sp is not None:
            flags.append(f"{where}: minimum cost is not set; left empty")
        if terms is not None and terms.unit_cost is not None:
            out["operationUnitCost"] = Decimal(str(terms.unit_cost))
        elif sp is not None:
            flags.append(f"{where}: unit cost is not set; left empty")
        out["operationLeadTime"] = lead
        return out

    def replace_operations(self, make_method_id: str, ops: list[Operation], wc_map: dict[str, str]) -> list[str]:
        """Make the Draft method's operations exactly ``ops`` (by Op No). In the same
        transaction: the stock line (``methodMaterial``) and the approval record and flags on
        the make-method version, from the draft given to :meth:`set_release_context`."""
        self._require_audit_identity()
        self.calls += 1
        seqs = [o.seq for o in ops]
        if len(set(seqs)) != len(seqs):
            raise CarbonReleaseError("operation seq numbers must be unique")
        flags: list[str] = []
        wanted: list[dict] = []
        active_mapping = self._active_mapping()
        view = floor_mod.floor_view(self._draft, self._shop, active_mapping) if self._draft is not None else None
        tool_ids: dict[str, str | None] = {}
        if view is not None:
            for o in view.ops.values():
                for r in o.tools.values():
                    if r and r not in tool_ids:
                        tool_ids[r] = self._tool_item_id(r)
        for op in sorted(ops, key=lambda o: o.seq):
            if op.seq <= 0:
                raise CarbonReleaseError(f"op {op.seq}: seq must be positive")
            if not op.description.strip():
                raise CarbonReleaseError(f"op {op.seq}: description is required")
            if op.work_center_id not in wc_map:
                raise CarbonReleaseError(f"op {op.seq}: work center {op.work_center_id!r} not in the shop")
            pkey = PROCESS_KEY_PREFIX + op.process_id
            if pkey not in wc_map:
                raise CarbonReleaseError(f"op {op.seq}: process {op.process_id!r} not in the shop")
            for label, v in (("setup", op.setup_min), ("run", op.run_min_per_part), ("machine", op.machine_min_per_part)):
                if v is None or v < 0:
                    raise CarbonReleaseError(f"op {op.seq}: {label} time must be >= 0")
            kind = self._shop_kinds.get(op.work_center_id) or self._kind_of(wc_map[op.work_center_id])
            otype = operation_type_for(kind)
            if otype == "Outside Processing":
                osp = self._outside_terms(op, wc_map[pkey], flags)
            else:  # Carbon's own defaults for an in-house operation
                osp = {"operationSupplierProcessId": None, "operationLeadTime": Decimal(0),
                       "operationMinimumCost": Decimal(0), "operationUnitCost": Decimal(0)}
            wanted.append({
                "order": float(op.seq),
                "operationType": otype,
                "processId": wc_map[pkey],
                "workCenterId": wc_map[op.work_center_id],
                "description": op.description,
                "setupTime": Decimal(str(round(op.setup_min, CARBON_TIME_DP))), "setupUnit": SETUP_UNIT,
                "laborTime": Decimal(str(round(op.run_min_per_part, CARBON_TIME_DP))), "laborUnit": RUN_UNIT,
                "machineTime": Decimal(str(round(op.machine_min_per_part, CARBON_TIME_DP))), "machineUnit": RUN_UNIT,
                **osp,
                "customFields": {MFGR_KEY: {
                    "seq": op.seq,
                    "workCenterId": op.work_center_id,
                    "processId": op.process_id,
                    "featureIds": list(op.feature_ids),
                    "inspectionCharacteristicIds": list(op.inspection_characteristic_ids),
                    **({"floor": floor_mod.tool_record(view.ops[op.seq], {
                        k: tool_ids.get(r) for k, r in view.ops[op.seq].tools.items() if r})}
                       if view is not None and op.seq in view.ops else {}),
                }},
            })

        cols = self.OP_COLS

        def vals(w: dict) -> list:
            return [json.dumps(w[c]) if c == "customFields" else w[c] for c in cols]

        def same(cur: dict, w: dict) -> bool:
            for c in cols:
                a, b = cur[c], w[c]
                if isinstance(b, Decimal):
                    if a is None or Decimal(str(a)) != b:
                        return False
                elif a != b:
                    return False
            return True

        with self.tx():
            mm = self._method(make_method_id, lock=True)
            if mm["status"] != "Draft":
                raise CarbonReleaseError(f"make method {make_method_id} is {mm['status']}; only a Draft is editable")
            existing = self._q(
                'SELECT "id", "order", ' + ", ".join(f'"{c}"' for c in cols) + ' FROM "methodOperation" '
                'WHERE "makeMethodId" = %s AND "companyId" = %s ORDER BY "order", "id"',
                (make_method_id, self.company_id),
            )
            by_order: dict[float, dict] = {}
            extra: list[str] = []
            for r in existing:
                if float(r["order"]) in by_order:
                    extra.append(r["id"])
                else:
                    by_order[float(r["order"])] = r
            wanted_orders = {w["order"] for w in wanted}
            extra += [r["id"] for o, r in by_order.items() if o not in wanted_orders]
            for op_id in extra:
                self._q(
                    'DELETE FROM "methodOperation" WHERE "id" = %s AND "companyId" = %s AND "makeMethodId" = %s',
                    (op_id, self.company_id, make_method_id),
                )
            ids: list[str] = []
            for w in wanted:
                cur = by_order.get(w["order"])
                if cur is not None:
                    if not same(cur, w):
                        self._q(
                            'UPDATE "methodOperation" SET '
                            + ", ".join(f'"{c}" = %s' + ("::jsonb" if c == "customFields" else "") for c in cols)
                            + ', "updatedBy" = %s, "updatedAt" = now() WHERE "id" = %s AND "companyId" = %s',
                            (*vals(w), self.user_id, cur["id"], self.company_id),
                        )
                    ids.append(cur["id"])
                else:
                    row = self._one(
                        'INSERT INTO "methodOperation" ("makeMethodId", "order", "operationOrder", '
                        + ", ".join(f'"{c}"' for c in cols)
                        + ', "companyId", "createdBy") VALUES (%s, %s, \'After Previous\', '
                        + ", ".join("%s::jsonb" if c == "customFields" else "%s" for c in cols)
                        + ", %s, %s) RETURNING \"id\"",
                        (make_method_id, w["order"], *vals(w), self.company_id, self.user_id),
                    )
                    ids.append(row["id"])
            self._replace_stock_line(make_method_id, flags)
            if self._draft is not None:
                flags += drawing_flags(self._draft)
            if view is not None:
                flags += view.flags + floor_mod.missing_tool_flag(view, {
                    k: r for o in view.ops.values() for k, r in o.tools.items() if r and not tool_ids.get(r)})
                prev = {_order_key(r["order"]): ((r["customFields"] or {}).get(MFGR_KEY) or {}).get("floor") or {}
                        for r in existing}
                self._write_floor(mm["itemId"], dict(zip([_order_key(w["order"]) for w in wanted], ids)), view, tool_ids,
                                  prev)
            self._record_approval(make_method_id, flags)
        return ids

    # ---------- shop floor: setup sheet, tools, steps ----------

    def _tool_item_id(self, readable: str) -> str | None:
        """The item id of the one active Tool item named ``readable`` (with its revision, else
        without), or None: the same match the HTTP backend makes on items/getTools, which lists
        the items Carbon's ``tools`` view has (a ``tool`` row keyed by the readable id)."""
        for col in ("readableIdWithRevision", "readableId"):
            rows = self._q(
                f'SELECT i."id", i."active" FROM "item" i WHERE i."{col}" = %s '
                'AND i."companyId" = %s AND i."type" = \'Tool\' '
                'AND EXISTS (SELECT 1 FROM "tool" t WHERE t."id" = i."readableId" AND t."companyId" = i."companyId") '
                'ORDER BY i."id" LIMIT 2',
                (readable, self.company_id),
            )
            if rows:
                return rows[0]["id"] if len(rows) == 1 and rows[0]["active"] else None
        return None

    def _floor_rows(self, op_ids: list[str]) -> dict[str, dict]:
        """op id -> {work_instruction, tools, steps (with slides)}, as stored."""
        out: dict[str, dict] = {i: {"tools": [], "steps": []} for i in op_ids}
        if not op_ids:
            return out
        for r in self._q('SELECT "id", "workInstruction"::text AS wi FROM "methodOperation" '
                         'WHERE "id" = ANY(%s::text[]) AND "companyId" = %s', (op_ids, self.company_id)):
            out[r["id"]]["work_instruction"] = json.loads(r["wi"]) if r["wi"] else None
        for r in self._q('SELECT "id", "operationId", "toolId", "quantity" FROM "methodOperationTool" '
                         'WHERE "operationId" = ANY(%s::text[]) AND "companyId" = %s ORDER BY "id"',
                         (op_ids, self.company_id)):
            out[r["operationId"]]["tools"].append(r)
        steps = self._q('SELECT "id", "operationId", "name", "type", "minValue", "maxValue", "sortOrder", '
                        '"description"::text AS description FROM "methodOperationStep" '
                        'WHERE "operationId" = ANY(%s::text[]) AND "companyId" = %s ORDER BY "sortOrder", "id"',
                        (op_ids, self.company_id))
        by_step: dict[str, list] = {}
        if steps:
            for r in self._q('SELECT "id", "stepId", "imagePath", "caption" FROM "methodOperationStepSlide" '
                             'WHERE "stepId" = ANY(%s::text[]) AND "companyId" = %s ORDER BY "sortOrder", "id"',
                             ([x["id"] for x in steps], self.company_id)):
                by_step.setdefault(r["stepId"], []).append(r)
        for st in steps:
            st["description"] = json.loads(st["description"]) if st["description"] else None
            st["slides"] = by_step.get(st["id"], [])
            out[st["operationId"]]["steps"].append(st)
        return out

    def _write_floor(self, item_id: str, op_ids: dict[int | float, str], view, tool_ids: dict[str, str | None],
                     prev: dict[int | float, dict]) -> None:
        """Setup sheet, tool lines and steps with the setup picture, in the operations'
        transaction. Only differences are written; rows that are not ours are left alone."""
        have = self._floor_rows(list(op_ids.values()))
        for seq, vo in sorted(view.ops.items()):
            op_id = op_ids.get(seq)
            if op_id is None:
                continue
            h = have[op_id]
            if doc_text(h.get("work_instruction")) != vo.text:
                self._q('UPDATE "methodOperation" SET "workInstruction" = %s::json, "updatedBy" = %s, '
                        '"updatedAt" = now() WHERE "id" = %s AND "companyId" = %s',
                        (json.dumps(floor_mod.to_tiptap(vo.blocks)), self.user_id, op_id, self.company_id))
            # tools
            want: list[str] = []
            for r in vo.tools.values():
                tid = tool_ids.get(r) if r else None
                if tid and tid not in want:
                    want.append(tid)
            before = {v[1] for v in ((prev.get(seq) or {}).get("tools") or {}).values()
                      if isinstance(v, list) and len(v) > 1}
            kept: set[str] = set()
            for t in h["tools"]:
                if t["toolId"] in want and t["toolId"] not in kept:
                    kept.add(t["toolId"])
                    if int(t["quantity"]) != 1:
                        self._q('UPDATE "methodOperationTool" SET "quantity" = 1, "updatedBy" = %s, "updatedAt" = now() '
                                'WHERE "id" = %s AND "companyId" = %s', (self.user_id, t["id"], self.company_id))
                elif t["toolId"] in want or t["toolId"] in before:
                    self._q('DELETE FROM "methodOperationTool" WHERE "id" = %s AND "companyId" = %s',
                            (t["id"], self.company_id))
            for tid in want:
                if tid not in kept:
                    self._q('INSERT INTO "methodOperationTool" ("operationId", "toolId", "quantity", "companyId", '
                            '"createdBy") VALUES (%s, %s, 1, %s, %s)', (op_id, tid, self.company_id, self.user_id))
            # steps
            names = {st.name for st in vo.steps}
            ours = names | set((prev.get(seq) or {}).get("steps") or [])
            by_name: dict[str, dict] = {}
            for st in sorted(h["steps"], key=lambda x: str(x["id"])):
                if st["name"] in names and st["name"] not in by_name:
                    by_name[st["name"]] = st
                elif st["name"] in ours:
                    self._q('DELETE FROM "methodOperationStep" WHERE "id" = %s AND "companyId" = %s',
                            (st["id"], self.company_id))
            for st in vo.steps:
                cur = by_name.get(st.name)
                vals = (st.type, None if st.min is None else Decimal(str(st.min)),
                        None if st.max is None else Decimal(str(st.max)), float(st.sort),
                        json.dumps(paragraph_doc(st.description)))
                slides: list[dict] = []
                if cur is None:
                    sid = self._one(
                        'INSERT INTO "methodOperationStep" ("operationId", "name", "type", "minValue", "maxValue", '
                        '"sortOrder", "description", "companyId", "createdBy") '
                        'VALUES (%s, %s, %s, %s, %s, %s, %s::json, %s, %s) RETURNING "id"',
                        (op_id, st.name, *vals, self.company_id, self.user_id))["id"]
                else:
                    sid = cur["id"]
                    same = (cur["type"] == st.type and floor_mod._close(_jsonable(cur["minValue"]), st.min)
                            and floor_mod._close(_jsonable(cur["maxValue"]), st.max)
                            and float(cur["sortOrder"]) == float(st.sort)
                            and doc_text(cur["description"]) == " ".join(st.description.split()))
                    if not same:
                        self._q('UPDATE "methodOperationStep" SET "type" = %s, "minValue" = %s, "maxValue" = %s, '
                                '"sortOrder" = %s, "description" = %s::json, "updatedBy" = %s, "updatedAt" = now() '
                                'WHERE "id" = %s AND "companyId" = %s', (*vals, self.user_id, sid, self.company_id))
                    slides = cur["slides"]
                keep = None
                for sl in slides:
                    if st.image and keep is None and str(sl["imagePath"] or "").split("/")[-1] == st.image:
                        keep = sl
                    else:
                        self._q('DELETE FROM "methodOperationStepSlide" WHERE "id" = %s AND "companyId" = %s',
                                (sl["id"], self.company_id))
                if st.image and keep is None:
                    self._q('INSERT INTO "methodOperationStepSlide" ("stepId", "imagePath", "caption", "sortOrder", '
                            '"size", "companyId", "createdBy") VALUES (%s, %s, %s, 1, \'large\', %s, %s)',
                            (sid, self._item_prefix(item_id) + st.image, st.caption or "", self.company_id,
                             self.user_id))
                elif st.image and (keep["caption"] or "") != (st.caption or ""):
                    self._q('UPDATE "methodOperationStepSlide" SET "caption" = %s, "updatedBy" = %s, "updatedAt" = now() '
                            'WHERE "id" = %s AND "companyId" = %s',
                            (st.caption or "", self.user_id, keep["id"], self.company_id))

    # ---------- stock line and approval record ----------

    def _material_item(self, readable_id: str) -> tuple[dict | None, str | None]:
        rows = self._q(
            'SELECT "id", "readableId", "unitOfMeasureCode" FROM "item" WHERE "readableId" = %s '
            'AND "companyId" = %s AND "type" = \'Material\' AND "active" ORDER BY "id" LIMIT 2',
            (readable_id, self.company_id),
        )
        if not rows:
            return None, f"{STOCK_FLAG} mapped material item {readable_id!r} is not an active Material item in Carbon"
        if len(rows) > 1:
            return None, f"{STOCK_FLAG} more than one Material item is {readable_id!r} in Carbon; map one revision"
        return rows[0], None

    def _replace_stock_line(self, make_method_id: str, flags: list[str]) -> None:
        """One ``methodMaterial`` line for the stock the part is cut from, tagged as ours. Other
        lines (added in Carbon) are left alone. Unmapped material: no line, a flag."""
        self._require_audit_identity()
        with self.tx():
            self._lock(f"stock:{make_method_id}")
            want: dict | None = None
            if self._draft is None:
                flags.append(f"{STOCK_FLAG} release context has no draft; not written")
            else:
                spec, flag = stock_spec(self._draft, self._shop)
                if spec is not None:
                    readable = self._active_mapping().materials.get(spec["material_code"])
                    if not readable:
                        flag = (f"{STOCK_FLAG} material {spec['material_code']} is not mapped to a Carbon Material "
                                f"item (stock {spec['stock']} {' x '.join(f'{x:g}' for x in spec['size_mm'])} mm); "
                                "no stock line written")
                    else:
                        item, flag = self._material_item(readable)
                        if item is not None:
                            qty = stock_quantity(spec, item["unitOfMeasureCode"])
                            if qty is None:
                                flag = (f"{STOCK_FLAG} material item {readable!r} is counted in "
                                        f"{item['unitOfMeasureCode']!r}, which a blank cannot be converted to")
                            else:
                                want = {"itemId": item["id"], "quantity": Decimal(str(qty)),
                                        "unitOfMeasureCode": item["unitOfMeasureCode"],
                                        "customFields": {MFGR_KEY: stock_tag(spec)}}
                if flag:
                    flags.append(flag)
            have = self._q(
                'SELECT "id", "itemId", "quantity", "unitOfMeasureCode", "customFields" FROM "methodMaterial" '
                "WHERE \"makeMethodId\" = %s AND \"companyId\" = %s AND (\"customFields\"->'mfgr'->>'stock') = 'true' "
                'ORDER BY "id" FOR UPDATE',
                (make_method_id, self.company_id),
            )
            keep = have[0] if (have and want) else None
            for row in have:
                if row is not keep:
                    self._q('DELETE FROM "methodMaterial" WHERE "id" = %s AND "companyId" = %s',
                            (row["id"], self.company_id))
            if want is None:
                return
            if keep is not None:
                if (keep["itemId"], Decimal(str(keep["quantity"])), keep["unitOfMeasureCode"], keep["customFields"]) != (
                        want["itemId"], want["quantity"], want["unitOfMeasureCode"], want["customFields"]):
                    self._q(
                        'UPDATE "methodMaterial" SET "itemId" = %s, "quantity" = %s, "unitOfMeasureCode" = %s, '
                        '"customFields" = %s::jsonb, "updatedBy" = %s, "updatedAt" = now() WHERE "id" = %s AND "companyId" = %s',
                        (want["itemId"], want["quantity"], want["unitOfMeasureCode"], json.dumps(want["customFields"]),
                         self.user_id, keep["id"], self.company_id),
                    )
                return
            self._q(
                'INSERT INTO "methodMaterial" ("makeMethodId", "methodType", "itemType", "itemId", "quantity", '
                '"unitOfMeasureCode", "order", "customFields", "companyId", "createdBy") '
                "VALUES (%s, 'Pull from Inventory', 'Material', %s, %s, %s, 1, %s::jsonb, %s, %s)",
                (make_method_id, want["itemId"], want["quantity"], want["unitOfMeasureCode"],
                 json.dumps(want["customFields"]), self.company_id, self.user_id),
            )

    def _record_approval(self, make_method_id: str, flags: list[str]) -> None:
        """Approver, approval time, draft id and content hash, plus the release flags, on the
        Draft make-method version (``customFields.mfgr``)."""
        row = self._one('SELECT "customFields" FROM "makeMethod" WHERE "id" = %s AND "companyId" = %s',
                        (make_method_id, self.company_id))
        fields = dict((row or {}).get("customFields") or {})
        ours = {"approval": approval_record(self._draft) if self._draft is not None else None,
                "flags": list(flags),
                "mapping": (mapping_fingerprint(self._active_mapping(), self._draft, self._shop)
                            if self._draft is not None else None)}
        if fields.get(MFGR_KEY) != ours:
            fields[MFGR_KEY] = ours
            self._q('UPDATE "makeMethod" SET "customFields" = %s::jsonb, "updatedBy" = %s, "updatedAt" = now() '
                    'WHERE "id" = %s AND "companyId" = %s AND "status" = \'Draft\'',
                    (json.dumps(fields), self.user_id, make_method_id, self.company_id))

    # ---------- documents ----------

    def _bucket(self) -> str:
        b = self.company_id.strip().strip("/").replace("/", "-")
        if not b or b in (".", "..") or "\\" in b or ".." in b or "\x00" in b:
            raise CarbonReleaseError(f"invalid bucket company_id {self.company_id!r}")
        return b

    @staticmethod
    def _validate_item_id(item_id: str) -> str:
        if not isinstance(item_id, str) or not _ITEM_ID_RE.fullmatch(item_id):
            raise CarbonReleaseError(f"invalid item_id {item_id!r}")
        return item_id

    @staticmethod
    def _validate_doc_name(name: str) -> str:
        if (
            not isinstance(name, str)
            or not name
            or name in (".", "..")
            or "/" in name
            or "\\" in name
            or ".." in name
            or "\x00" in name
        ):
            raise CarbonReleaseError(f"invalid document name {name!r}")
        return name

    def _item_prefix(self, item_id: str) -> str:
        # Carbon keeps an item's files at <companyId>/parts/<itemId>/ in the company's bucket.
        safe_id = self._validate_item_id(item_id)
        return f"{self._bucket()}/parts/{safe_id}/"

    def _stored_documents(self, item_id: str) -> dict[str, dict] | None:
        prefix = self._item_prefix(item_id)
        try:
            if self._depth:
                # Isolate storage.objects probes inside an existing transaction so permission errors do not abort it.
                sp = "mfgr_stored_docs"
                self.conn.run(f"SAVEPOINT {sp}")
                try:
                    rows = self._q(
                        "SELECT name, metadata FROM storage.objects WHERE bucket_id = %s AND name LIKE %s",
                        (self._bucket(), prefix + "%"),
                    )
                except Exception:
                    try:
                        self.conn.run(f"ROLLBACK TO SAVEPOINT {sp}")
                    except Exception as rb_exc:  # noqa: BLE001
                        log.warning("rolling back storage.objects savepoint failed: %s", rb_exc)
                    raise
                self.conn.run(f"RELEASE SAVEPOINT {sp}")
            else:
                with self.tx():
                    rows = self._q(
                        "SELECT name, metadata FROM storage.objects WHERE bucket_id = %s AND name LIKE %s",
                        (self._bucket(), prefix + "%"),
                    )
        except Exception as exc:  # noqa: BLE001 - storage schema not readable with this role
            log.debug("storage.objects not readable for item %s: %s", item_id, exc)
            return None
        return {r["name"][len(prefix):]: (r["metadata"] or {}) for r in rows if str(r.get("name") or "").startswith(prefix)}

    @staticmethod
    def _cleanup_uploaded_documents(http: Any, urls: list[str], headers: dict[str, str]) -> None:
        del_headers = {k: v for k, v in headers.items() if k.lower() != "x-upsert"}
        for url in reversed(urls):
            try:
                http.delete(url, headers=del_headers)
            except Exception as exc:  # noqa: BLE001 - best-effort partial upload rollback
                log.warning("rolling back uploaded document %s failed: %s", url, exc)

    def attach_documents(self, item_id: str, draft: Draft) -> dict[str, int]:
        """Upload the approved drawing PDF/DXF and the STEP as item files, through Carbon's
        storage API (the same place Carbon's own item Files tab reads). Unchanged files (same
        MD5) are not uploaded again. Returns {file name: size} of what should be there."""
        import hashlib

        import httpx

        self._validate_item_id(item_id)
        files = document_names(draft)
        files.update(floor_mod.floor_files(draft, self._shop, self._active_mapping()))
        if not files:
            self.warnings.append("documents: no drawing or STEP file on this machine to attach")
            return {}
        for name in files:
            self._validate_doc_name(name)
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in _DOC_CTYPES:
                log.warning("document %r has unknown extension; uploading as application/octet-stream", name)
        if not (self.storage_url and self.service_key):
            self.warnings.append("documents: not attached (no Carbon storage URL/key configured)")
            return {}
        stored = self._stored_documents(item_id) or {}
        out: dict[str, int] = {}
        headers = {"Authorization": f"Bearer {self.service_key}", "apikey": self.service_key, "x-upsert": "true"}
        bucket_seg = quote(self._bucket(), safe="")
        item_seg = quote(item_id, safe="")
        uploaded_urls: list[str] = []
        with httpx.Client(timeout=60) as http:
            for name, path in files.items():
                try:
                    data = Path(path).read_bytes()
                except OSError as exc:
                    self._cleanup_uploaded_documents(http, uploaded_urls, headers)
                    self.warnings.append(f"documents: failed reading {name}: {exc}")
                    raise CarbonReleaseError(f"reading {name}: {exc}") from exc
                out[name] = len(data)
                etag = str((stored.get(name) or {}).get("eTag") or "").strip('"')
                if etag == hashlib.md5(data).hexdigest():  # noqa: S324 - S3-style ETag compare
                    continue
                ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
                ctype = _DOC_CTYPES.get(ext, "application/octet-stream")
                url = f"{self.storage_url}/object/{bucket_seg}/{bucket_seg}/parts/{item_seg}/{quote(name, safe='')}"
                try:
                    r = http.post(url, content=data, headers={**headers, "Content-Type": ctype})
                except Exception as exc:
                    self._cleanup_uploaded_documents(http, uploaded_urls, headers)
                    self.warnings.append(f"documents: upload of {name} failed: {exc}")
                    raise CarbonReleaseError(f"uploading {name}: {exc}") from exc
                if r.status_code >= 300:
                    self._cleanup_uploaded_documents(http, uploaded_urls, headers)
                    msg = f"uploading {name}: HTTP {r.status_code} {r.text[:200]}"
                    self.warnings.append(f"documents: {msg}")
                    raise CarbonReleaseError(msg)
                uploaded_urls.append(url)
        return out

    # ---------- inspection plan ----------

    def _plan_group(self, item: dict, lock: bool = True) -> list[dict]:
        name = plan_name(item["readableId"], item["revision"] or "0")
        roots = self._q(
            'SELECT "id" FROM "inspectionDocument" WHERE "partId" = %s AND "companyId" = %s AND "name" = %s '
            'AND "rootInspectionDocumentId" IS NULL ORDER BY "createdAt", "id"',
            (item["id"], self.company_id, name),
        )
        if not roots:
            return []
        root = roots[0]["id"]
        return self._q(
            'SELECT "id", "version", "status" FROM "inspectionDocument" WHERE "companyId" = %s '
            'AND ("id" = %s OR "rootInspectionDocumentId" = %s) ORDER BY "id"' + (" FOR UPDATE" if lock else ""),
            (self.company_id, root, root),
        )

    def _gauge_type(self, name: str) -> str:
        row = self._one(
            'SELECT "id" FROM "gaugeType" WHERE lower("name") = lower(%s) '
            'AND ("companyId" = %s OR "companyId" IS NULL) ORDER BY "companyId" NULLS LAST, "id" LIMIT 1',
            (name, self.company_id),
        )
        if row:
            return row["id"]
        return self._one(
            'INSERT INTO "gaugeType" ("name", "companyId", "createdBy") VALUES (%s, %s, %s) RETURNING "id"',
            (name, self.company_id, self.user_id),
        )["id"]

    def _feature_rows(self, plan_id: str) -> list[dict]:
        return self._q(
            'SELECT f."id", f."label", f."description", f."nominalValue", f."tolerancePlus", f."toleranceMinus", '
            'f."unit", f."type", f."samplingPlanType", f."samplingSampleSize", f."samplingPercentage", '
            'f."samplingAql", f."samplingInspectionLevel", f."samplingSeverity", f."gaugeTypeId", g."name" AS "gauge" '
            'FROM "inspectionFeature" f LEFT JOIN "gaugeType" g ON g."id" = f."gaugeTypeId" '
            'WHERE f."inspectionDocumentId" = %s AND f."companyId" = %s ORDER BY f."createdAt", f."label", f."id"',
            (plan_id, self.company_id),
        )

    FEATURE_COLS = ("description", "nominalValue", "tolerancePlus", "toleranceMinus", "unit", "type",
                    "gaugeTypeId", *SAMPLING_COLS)

    def _wanted_features(self, chars: list[Characteristic]) -> list[dict]:
        ids = [c.id for c in chars]
        if len(set(ids)) != len(ids):
            raise CarbonReleaseError("characteristic ids must be unique")
        labels = char_labels(self._draft) if self._draft is not None else {}
        if len({labels.get(i, i) for i in ids}) != len(ids):
            raise CarbonReleaseError("characteristic labels (balloon numbers) must be unique")
        out = []
        for c in chars:
            if c.plus < 0 or c.minus < 0:
                raise CarbonReleaseError(f"{c.id}: tolerances are magnitudes and must be >= 0")
            s = sampling_to_carbon(c.sampling)
            out.append({
                "label": labels.get(c.id, c.id),
                "description": feature_description(c),
                "nominalValue": fmt_num(c.nominal),
                "tolerancePlus": fmt_num(c.plus),
                "toleranceMinus": fmt_num(c.minus),
                "unit": c.unit,
                "type": feature_type(c),
                "gaugeTypeId": self._gauge_type(c.gauge),
                **{k: (Decimal(str(v)) if isinstance(v, float) else v) for k, v in s.items()},
            })
        return out

    @classmethod
    def _same_feature(cls, have: dict, want: dict) -> bool:
        for c in cls.FEATURE_COLS:
            a, b = have.get(c), want.get(c)
            if isinstance(a, (Decimal, float)) or isinstance(b, (Decimal, float)):
                if (a is None) != (b is None):
                    return False
                if a is not None and abs(Decimal(str(a)) - Decimal(str(b))) > Decimal("1e-6"):
                    return False
            elif a != b:
                return False
        return True

    def replace_inspection_plan(self, item_id: str, chars: list[Characteristic]) -> str:
        self._require_audit_identity()
        self.calls += 1
        with self.tx():
            item = self._item(item_id)
            self._lock(f"plan:{item_id}")
            wanted = self._wanted_features(chars)
            group = self._plan_group(item)
            drafts = [v for v in group if v["status"] == "Draft"]
            active = [v for v in group if v["status"] == "Active"]
            if not drafts and active:
                have = self._feature_rows(active[0]["id"])
                if [h["label"] for h in have] == [w["label"] for w in wanted] and all(
                    self._same_feature(h, w) for h, w in zip(have, wanted)
                ):
                    return active[0]["id"]  # already published exactly as asked
            name = plan_name(item["readableId"], item["revision"] or "0")
            if drafts:
                plan_id = max(drafts, key=lambda v: v["version"])["id"]
            elif group:
                root_id = self._root_of(group)
                plan_id = self._one(
                    'INSERT INTO "inspectionDocument" ("name", "partId", "version", "status", '
                    '"rootInspectionDocumentId", "companyId", "createdBy") '
                    'VALUES (%s, %s, %s, \'Draft\', %s, %s, %s) RETURNING "id"',
                    (name, item_id, max(Decimal(str(v["version"])) for v in group) + 1, root_id,
                     self.company_id, self.user_id),
                )["id"]
            else:
                plan_id = self._one(
                    'INSERT INTO "inspectionDocument" ("name", "partId", "version", "status", "companyId", "createdBy") '
                    'VALUES (%s, %s, 1, \'Draft\', %s, %s) RETURNING "id"',
                    (name, item_id, self.company_id, self.user_id),
                )["id"]

            have = {h["label"]: h for h in self._feature_rows(plan_id)}
            wanted_labels = [w["label"] for w in wanted]
            gone = [h["id"] for lbl, h in have.items() if lbl not in wanted_labels]
            # Carbon lists features by createdAt, so new rows can only keep their order after
            # existing ones when surviving rows already form an in-order prefix of wanted_labels.
            surviving = [lbl for lbl in have if lbl in wanted_labels]
            if surviving != wanted_labels[:len(surviving)]:
                gone += [have[lbl]["id"] for lbl in surviving]
                for lbl in surviving:
                    del have[lbl]
            if len(gone) == 1:
                self._q(
                    'DELETE FROM "inspectionFeature" WHERE "id" = %s AND "companyId" = %s '
                    'AND "inspectionDocumentId" = %s',
                    (gone[0], self.company_id, plan_id),
                )
            elif gone:
                self._q(
                    'DELETE FROM "inspectionFeature" WHERE "id" = ANY(%s::text[]) AND "companyId" = %s '
                    'AND "inspectionDocumentId" = %s',
                    (gone, self.company_id, plan_id),
                )
            cols = self.FEATURE_COLS
            for i, w in enumerate(wanted):
                cur = have.get(w["label"])
                if cur is not None:
                    if not self._same_feature(cur, w):
                        self._q(
                            'UPDATE "inspectionFeature" SET ' + ", ".join(f'"{c}" = %s' for c in cols)
                            + ', "updatedBy" = %s, "updatedAt" = now() WHERE "id" = %s AND "companyId" = %s',
                            (*[w[c] for c in cols], self.user_id, cur["id"], self.company_id),
                        )
                else:
                    # createdAt a microsecond apart keeps the plan's order (Carbon lists by createdAt).
                    self._q(
                        'INSERT INTO "inspectionFeature" ("inspectionDocumentId", "label", "pageNumber", '
                        + ", ".join(f'"{c}"' for c in cols)
                        + ', "companyId", "createdBy", "createdAt") VALUES (%s, %s, 1, '
                        + ", ".join(["%s"] * len(cols))
                        + ", %s, %s, clock_timestamp() + make_interval(secs => %s::float8))",
                        (plan_id, w["label"], *[w[c] for c in cols], self.company_id, self.user_id, i * 1e-6),
                    )
        return plan_id

    def _root_of(self, group: list[dict]) -> str:
        ids = [g["id"] for g in group]
        row = self._one(
            'SELECT "id" FROM "inspectionDocument" WHERE "id" = ANY(%s::text[]) AND "companyId" = %s '
            'AND "rootInspectionDocumentId" IS NULL LIMIT 1',
            (ids, self.company_id),
        )
        if not row:
            raise CarbonReleaseError("inspection plan group has no root version")
        return row["id"]

    # ---------- activate ----------

    def activate(self, make_method_id: str, inspection_plan_id: str) -> None:
        self._require_audit_identity()
        self.calls += 1
        with self.tx():
            mm = self._method(make_method_id)
            versions = self._lock_item_methods(mm["itemId"])
            status = {v["id"]: v["status"] for v in versions}.get(make_method_id)
            if status == "Archived":
                raise CarbonReleaseError("refusing to re-activate an Archived make method")

            if inspection_plan_id:
                self._activate_plan(inspection_plan_id, mm["itemId"])
                self._q(
                    'UPDATE "methodOperation" SET "inspectionDocumentId" = %s, "updatedBy" = %s, "updatedAt" = now() '
                    'WHERE "makeMethodId" = %s AND "companyId" = %s AND "operationType" = \'Inspection\' '
                    'AND "inspectionDocumentId" IS DISTINCT FROM %s::text',
                    (inspection_plan_id, self.user_id, make_method_id, self.company_id, inspection_plan_id),
                )
            missing = self._q(
                'SELECT "order" FROM "methodOperation" WHERE "makeMethodId" = %s AND "companyId" = %s '
                'AND "operationType" = \'Inspection\' AND "inspectionDocumentId" IS NULL',
                (make_method_id, self.company_id),
            )
            if missing:
                raise CarbonReleaseError(
                    "inspection operations need an inspection plan: ops "
                    + ", ".join(str(int(m["order"])) for m in missing)
                )
            if status == "Active":
                return
            for v in versions:
                if v["status"] == "Active" and v["id"] != make_method_id:
                    self._q(
                        'UPDATE "makeMethod" SET "status" = \'Archived\', "updatedBy" = %s, "updatedAt" = now() '
                        'WHERE "id" = %s AND "companyId" = %s AND "status" = \'Active\'',
                        (self.user_id, v["id"], self.company_id),
                    )
            moved = self._q(
                'UPDATE "makeMethod" SET "status" = \'Active\', "updatedBy" = %s, "updatedAt" = now() '
                'WHERE "id" = %s AND "companyId" = %s AND "status" = \'Draft\' RETURNING "id"',
                (self.user_id, make_method_id, self.company_id),
            )
            if not moved:
                raise CarbonReleaseError("make method changed status during activation")

    def _activate_plan(self, plan_id: str, item_id: str) -> None:
        target = self._one(
            'SELECT "id", "partId", "status", COALESCE("rootInspectionDocumentId", "id") AS "root" '
            'FROM "inspectionDocument" WHERE "id" = %s AND "companyId" = %s',
            (plan_id, self.company_id),
        )
        if not target or target["partId"] != item_id:
            raise CarbonReleaseError(f"inspection plan {plan_id} is not a plan of item {item_id}")
        group = self._q(
            'SELECT "id", "status" FROM "inspectionDocument" WHERE "companyId" = %s '
            'AND ("id" = %s OR "rootInspectionDocumentId" = %s) ORDER BY "id" FOR UPDATE',
            (self.company_id, target["root"], target["root"]),
        )
        if target["status"] == "Active":
            return
        others = [g["id"] for g in group if g["id"] != plan_id]
        for g in group:
            if g["id"] != plan_id and g["status"] == "Active":
                self._q(
                    'UPDATE "inspectionDocument" SET "status" = \'Archived\', "updatedBy" = %s, "updatedAt" = now() '
                    'WHERE "id" = %s AND "companyId" = %s',
                    (self.user_id, g["id"], self.company_id),
                )
        self._q(
            'UPDATE "inspectionDocument" SET "status" = \'Active\', "updatedBy" = %s, "updatedAt" = now() '
            'WHERE "id" = %s AND "companyId" = %s',
            (self.user_id, plan_id, self.company_id),
        )
        if others:
            self._q(
                'UPDATE "itemInspectionDocumentAssignment" SET "inspectionDocumentId" = %s, "updatedBy" = %s, '
                '"updatedAt" = now() WHERE "inspectionDocumentId" = ANY(%s::text[]) AND "companyId" = %s',
                (plan_id, self.user_id, others, self.company_id),
            )
            self._q(
                'UPDATE "methodOperation" SET "inspectionDocumentId" = %s '
                'WHERE "inspectionDocumentId" = ANY(%s::text[]) AND "companyId" = %s',
                (plan_id, others, self.company_id),
            )

    # ---------- read back ----------

    # ---------- assemblies: items, BOM lines, op fixtures ----------

    _SIDE = {"Part": "part", "Consumable": "consumable", "Fixture": "fixture"}

    def _uom(self, unit: str) -> str:
        """The company's unit-of-measure code for one of our units (``ea``, ``g``, ``ml`` ...),
        matched without case. A unit the company does not have is refused, never created."""
        want = (unit or "ea").strip().lower()
        rows = self._q('SELECT "code" FROM "unitOfMeasure" WHERE "companyId" = %s AND lower("code") = %s '
                       'ORDER BY "code" LIMIT 2', (self.company_id, want))
        if len(rows) != 1:
            raise CarbonReleaseError(f"unit {unit!r} is not one unit of measure in Carbon; add it there first")
        return rows[0]["code"]

    def upsert_item(self, item: dict) -> str:
        self._require_audit_identity()
        self.calls += 1
        pn, rev = item["part_number"], item.get("revision") or ""
        typ = item.get("type", "Part")
        if typ not in self._SIDE:
            raise CarbonReleaseError(f"item {pn}: type {typ!r} is not Part, Consumable or Fixture")
        repl = "Buy" if item.get("replenishment") == "Buy" else "Make"
        method = "Make to Order" if repl == "Make" and typ == "Part" else "Pull from Inventory"
        name = (item.get("description") or pn).strip()
        with self.tx():
            self._lock(f"item:{pn}")
            uom = self._uom(item.get("unit", "ea"))
            row = self._one('SELECT "id", "type", "name", "replenishmentSystem", "unitOfMeasureCode" FROM "item" '
                            'WHERE "readableId" = %s AND "revision" = %s AND "companyId" = %s',
                            (pn, rev, self.company_id))
            if row and row["type"] != typ:
                raise CarbonReleaseError(f"item {pn} rev {rev!r} is a {row['type']} in Carbon, not a {typ}")
            if row:
                if (row["name"], row["replenishmentSystem"], row["unitOfMeasureCode"]) != (name, repl, uom):
                    self._q('UPDATE "item" SET "name" = %s, "description" = %s, "replenishmentSystem" = %s, '
                            '"defaultMethodType" = %s, "unitOfMeasureCode" = %s, "updatedBy" = %s, "updatedAt" = now() '
                            'WHERE "id" = %s AND "companyId" = %s',
                            (name, item.get("description") or None, repl, method, uom, self.user_id, row["id"],
                             self.company_id))
                item_id = row["id"]
            else:
                item_id = self._one(
                    'INSERT INTO "item" ("readableId", "revision", "name", "description", "type", '
                    '"replenishmentSystem", "defaultMethodType", "itemTrackingType", "unitOfMeasureCode", '
                    '"active", "companyId", "createdBy") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s) '
                    'RETURNING "id"',
                    (pn, rev, name, item.get("description") or None, typ, repl, method,
                     "Non-Inventory" if typ == "Fixture" else "Inventory", uom, self.company_id, self.user_id),
                )["id"]
            side = self._SIDE[typ]
            if side == "fixture":
                self._q('INSERT INTO "fixture" ("id", "itemId", "companyId", "createdBy") '
                        'SELECT %s::text, %s::text, %s::text, %s::text WHERE NOT EXISTS '
                        '(SELECT 1 FROM "fixture" WHERE "id" = %s AND "companyId" = %s)',
                        (pn, item_id, self.company_id, self.user_id, pn, self.company_id))
            else:
                self._q(f'INSERT INTO "{side}" ("id", "companyId", "createdBy") SELECT %s::text, %s::text, %s::text '
                        f'WHERE NOT EXISTS (SELECT 1 FROM "{side}" WHERE "id" = %s AND "companyId" = %s)',
                        (pn, self.company_id, self.user_id, pn, self.company_id))
        return item_id

    def _op_ids_by_seq(self, make_method_id: str) -> dict[int | float, str]:
        return {_order_key(r["order"]): r["id"] for r in self._q(
            'SELECT "id", "order" FROM "methodOperation" WHERE "makeMethodId" = %s AND "companyId" = %s',
            (make_method_id, self.company_id))}

    def _uoms(self, units: list[str]) -> dict[str, str]:
        """Batch-resolve company unit-of-measure codes for lowercase unit strings."""
        wants = sorted({(u or "ea").strip().lower() for u in units})
        if not wants:
            return {}
        by_lower: dict[str, list[str]] = {}
        for r in self._q('SELECT "code" FROM "unitOfMeasure" WHERE "companyId" = %s '
                         'AND lower("code") = ANY(%s::text[]) ORDER BY "code"',
                         (self.company_id, wants)):
            by_lower.setdefault(str(r["code"]).lower(), []).append(r["code"])
        out: dict[str, str] = {}
        for orig in units:
            key = (orig or "ea").strip().lower()
            codes = by_lower.get(key, [])
            if len(codes) != 1:
                raise CarbonReleaseError(f"unit {orig!r} is not one unit of measure in Carbon; add it there first")
            out[key] = codes[0]
        return out

    def replace_bom(self, make_method_id: str, lines: list[dict]) -> list[str]:
        """Our BOM lines on the Draft method, tagged ``customFields.mfgr.bom``; the stock line and
        lines added in Carbon are left alone."""
        self._require_audit_identity()
        self.calls += 1
        with self.tx():
            m = self._method(make_method_id, lock=True)
            if m["status"] != "Draft":
                raise CarbonReleaseError(f"make method {make_method_id} is {m['status']}, not Draft")
            ops = self._op_ids_by_seq(make_method_id)
            self._q(
                "DELETE FROM \"methodMaterial\" WHERE \"makeMethodId\" = %s AND \"companyId\" = %s "
                "AND (\"customFields\"->'mfgr'->>'bom') IS NOT NULL",
                (make_method_id, self.company_id),
            )
            if not lines:
                return []
            item_ids = sorted({ln["item_id"] for ln in lines})
            items_by_id = {
                r["id"]: r
                for r in self._q('SELECT "id", "type" FROM "item" WHERE "id" = ANY(%s::text[]) AND "companyId" = %s',
                                 (item_ids, self.company_id))
            }
            mto_ids = sorted({ln["item_id"] for ln in lines if ln.get("method_type") == "Make to Order"})
            mto_by_item: dict[str, str] = {}
            if mto_ids:
                for r in self._q(
                    'SELECT DISTINCT ON ("itemId") "itemId", "id" FROM "makeMethod" '
                    'WHERE "itemId" = ANY(%s::text[]) AND "companyId" = %s ORDER BY "itemId", "version" DESC',
                    (mto_ids, self.company_id),
                ):
                    mto_by_item[r["itemId"]] = r["id"]
            uom_by_lower = self._uoms([ln.get("unit") or "ea" for ln in lines])
            rows_params: list[tuple] = []
            for i, ln in enumerate(lines, start=1):
                it = items_by_id.get(ln["item_id"])
                if not it:
                    raise CarbonReleaseError(f"BOM line {i}: item {ln['item_id']} not found")
                seq = ln.get("operation_seq")
                if seq is not None and int(seq) not in ops:
                    raise CarbonReleaseError(f"BOM line {i}: op {seq} is not on the method")
                sub = mto_by_item.get(it["id"]) if ln.get("method_type") == "Make to Order" else None
                uom = uom_by_lower[(ln.get("unit") or "ea").strip().lower()]
                rows_params.append((
                    make_method_id, ln.get("method_type") or "Pull from Inventory", it["type"], it["id"],
                    Decimal(str(ln["quantity"])), uom, float(i + 1),
                    ops.get(int(seq)) if seq is not None else None, sub,
                    json.dumps({MFGR_KEY: {"bom": True, "find": ln.get("find"), "seq": seq}}),
                    self.company_id, self.user_id,
                ))
            out: list[str] = []
            placeholder = "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)"
            chunk_size = 500
            for start in range(0, len(rows_params), chunk_size):
                chunk = rows_params[start:start + chunk_size]
                sql = (
                    'INSERT INTO "methodMaterial" ("makeMethodId", "methodType", "itemType", "itemId", "quantity", '
                    '"unitOfMeasureCode", "order", "methodOperationId", "materialMakeMethodId", "customFields", '
                    '"companyId", "createdBy") VALUES '
                    + ", ".join([placeholder] * len(chunk))
                    + ' RETURNING "id"'
                )
                flat_params = tuple(v for row in chunk for v in row)
                out.extend(r["id"] for r in self._q(sql, flat_params))
        return out

    def replace_op_tools(self, make_method_id: str, tools: dict[int, list[str]]) -> None:
        """Fixture lines per operation (``methodOperationTool``): ours are the rows whose item is
        a Fixture; tool rows written for machined parts are left alone."""
        self._require_audit_identity()
        self.calls += 1
        norm_tools: dict[int | float, list[str]] = {}
        for k, v in (tools or {}).items():
            try:
                seq_key = int(k)
            except (TypeError, ValueError) as exc:
                raise CarbonReleaseError(f"invalid operation seq {k!r}") from exc
            if seq_key in norm_tools:
                raise CarbonReleaseError(f"duplicate operation seq {seq_key}")
            norm_tools[seq_key] = list(v or [])
        with self.tx():
            ops = self._op_ids_by_seq(make_method_id)
            for seq in norm_tools:
                if seq not in ops:
                    raise CarbonReleaseError(f"op {seq} is not on the method")
            if not ops:
                return
            op_id_list = list(ops.values())
            # Single-op uses `= %s` to preserve row-stub compatibility while >1 ops batch in one query.
            # Selecting without `i."type" = 'Fixture'` ensures non-Fixture toolIds already present are not re-inserted.
            if len(op_id_list) == 1:
                rows = self._q(
                    'SELECT t."id", t."operationId", t."toolId", i."type" AS "itemType" '
                    'FROM "methodOperationTool" t LEFT JOIN "item" i ON i."id" = t."toolId" '
                    'WHERE t."operationId" = %s AND t."companyId" = %s ORDER BY t."id"',
                    (op_id_list[0], self.company_id),
                )
            else:
                rows = self._q(
                    'SELECT t."id", t."operationId", t."toolId", i."type" AS "itemType" '
                    'FROM "methodOperationTool" t LEFT JOIN "item" i ON i."id" = t."toolId" '
                    'WHERE t."operationId" = ANY(%s::text[]) AND t."companyId" = %s ORDER BY t."id"',
                    (op_id_list, self.company_id),
                )
            by_op: dict[str, list[dict]] = {oid: [] for oid in op_id_list}
            for r in rows:
                by_op.setdefault(r.get("operationId", op_id_list[0]), []).append(r)
            del_ids: list[str] = []
            inserts: list[tuple[str, str]] = []
            for seq, op_id in ops.items():
                want = sorted(set(norm_tools.get(seq, [])))
                want_set = set(want)
                kept: set[str] = set()
                for r in by_op.get(op_id, []):
                    tid = r["toolId"]
                    is_fixture = r.get("itemType", "Fixture") == "Fixture"
                    if tid in want_set and tid not in kept:
                        kept.add(tid)
                    elif is_fixture:
                        del_ids.append(r["id"])
                for tid in want:
                    if tid not in kept:
                        inserts.append((op_id, tid))
            if len(del_ids) == 1:
                self._q('DELETE FROM "methodOperationTool" WHERE "id" = %s AND "companyId" = %s',
                        (del_ids[0], self.company_id))
            elif del_ids:
                self._q('DELETE FROM "methodOperationTool" WHERE "id" = ANY(%s::text[]) AND "companyId" = %s',
                        (del_ids, self.company_id))
            for op_id, tid in inserts:
                self._q('INSERT INTO "methodOperationTool" ("operationId", "toolId", "quantity", "companyId", '
                        '"createdBy") VALUES (%s, %s, 1, %s, %s)', (op_id, tid, self.company_id, self.user_id))

    def read_back_bom(self, item_id: str) -> dict:
        self.calls += 1
        out: dict[str, Any] = {"materials": [], "tools": {}, "items": {}}
        with self.tx():
            mm = self._one('SELECT "id" FROM "makeMethod" WHERE "itemId" = %s AND "companyId" = %s '
                           'AND "status" = \'Active\' ORDER BY "version" DESC LIMIT 1', (item_id, self.company_id))
            if not mm:
                return out
            seqs = {v: k for k, v in self._op_ids_by_seq(mm["id"]).items()}
            for r in self._q("SELECT m.\"itemId\", m.\"quantity\", m.\"unitOfMeasureCode\", m.\"methodType\", "
                             "m.\"methodOperationId\", m.\"customFields\" FROM \"methodMaterial\" m "
                             "WHERE m.\"makeMethodId\" = %s AND m.\"companyId\" = %s "
                             "AND (m.\"customFields\"->'mfgr'->>'bom') IS NOT NULL ORDER BY m.\"order\", m.\"id\"",
                             (mm["id"], self.company_id)):
                # Assembly release diffs lowercase MBOM units ("ea", "g") case-sensitively here.
                out["materials"].append({
                    "item_id": r["itemId"], "quantity": float(r["quantity"] or 0),
                    "unit": (r["unitOfMeasureCode"] or "").lower(),
                    "method_type": r["methodType"], "operation_seq": seqs.get(r["methodOperationId"]),
                    "find": ((r["customFields"] or {}).get(MFGR_KEY) or {}).get("find")})
            if seqs:
                for r in self._q('SELECT t."operationId", t."toolId" FROM "methodOperationTool" t JOIN "item" i '
                                 'ON i."id" = t."toolId" WHERE t."operationId" = ANY(%s::text[]) AND t."companyId" = %s '
                                 'AND i."type" = \'Fixture\'', (list(seqs), self.company_id)):
                    seq = seqs.get(r["operationId"])
                    if seq is not None:
                        out["tools"].setdefault(seq, []).append(r["toolId"])
                out["tools"] = {k: sorted(v) for k, v in out["tools"].items()}
            ids = sorted({m["item_id"] for m in out["materials"]})
            if ids:
                for r in self._q('SELECT "id", "readableId", "revision", "type", "replenishmentSystem", '
                                 '"unitOfMeasureCode", "name" FROM "item" WHERE "id" = ANY(%s::text[]) AND "companyId" = %s',
                                 (ids, self.company_id)):
                    out["items"][r["id"]] = {"part_number": r["readableId"], "revision": r["revision"],
                                             "type": r["type"], "replenishment": r["replenishmentSystem"],
                                             "unit": (r["unitOfMeasureCode"] or "").lower(),
                                             "description": r["name"]}
        return out

    def read_back(self, item_id: str) -> dict:
        """Same shape as ``HttpBackend.read_back`` (Carbon ids, minutes, floats), plus ``item``,
        our own ids per operation, and gauge names. JSON-serializable."""
        self.calls += 1
        out: dict[str, Any] = {"item_id": item_id, "make_method_id": None, "make_method_version": None,
                               "operations": [], "operation_ids": [], "inspection_plan_id": None,
                               "characteristics": []}
        with self.tx():
            item = self._item(item_id)
            out["item"] = {"part_number": item["readableId"], "revision": item["revision"],
                           "name": item["name"], "description": item["description"] or ""}
            mm = self._one(
                'SELECT "id", "version", "customFields" FROM "makeMethod" WHERE "itemId" = %s AND "companyId" = %s '
                'AND "status" = \'Active\' ORDER BY "version" DESC LIMIT 1',
                (item_id, self.company_id),
            )
            out["materials"], out["approval"], out["flags"], out["mapping"] = [], None, [], None
            if mm:
                out["make_method_id"], out["make_method_version"] = mm["id"], float(mm["version"])
                ours_mm = (mm["customFields"] or {}).get(MFGR_KEY) or {}
                out["approval"], out["flags"] = ours_mm.get("approval"), list(ours_mm.get("flags") or [])
                out["mapping"] = ours_mm.get("mapping")
                # Preserve raw Carbon UOM code (e.g. "EA") on part read_back to match HttpBackend and release assertions.
                out["materials"] = [{
                    "id": r["id"], "item_id": r["itemId"], "readable_id": r["readableId"],
                    "quantity": float(r["quantity"] or 0), "unit": (r["unitOfMeasureCode"] or ""),
                    "mfgr": (r["customFields"] or {}).get(MFGR_KEY),
                } for r in self._q(
                    'SELECT m."id", m."itemId", i."readableId", m."quantity", m."unitOfMeasureCode", m."customFields" '
                    'FROM "methodMaterial" m LEFT JOIN "item" i ON i."id" = m."itemId" '
                    'WHERE m."makeMethodId" = %s AND m."companyId" = %s ORDER BY m."order", m."id"',
                    (mm["id"], self.company_id),
                )]
                for r in self._q(
                    'SELECT "id", "order", "operationType", "description", "setupTime", "setupUnit", '
                    '"laborTime", "laborUnit", "machineTime", "machineUnit", "inspectionDocumentId", '
                    '"workCenterId", "processId", "operationSupplierProcessId", "operationLeadTime", '
                    '"operationMinimumCost", "operationUnitCost", "customFields" FROM "methodOperation" '
                    'WHERE "makeMethodId" = %s AND "companyId" = %s ORDER BY "order", "id"',
                    (mm["id"], self.company_id),
                ):
                    ours = (r["customFields"] or {}).get(MFGR_KEY) or {}
                    out["operations"].append({
                        "seq": _order_key(r["order"]),
                        "work_center_id": r["workCenterId"],
                        "process_id": r["processId"],
                        "description": r["description"] or "",
                        "operation_type": r["operationType"],
                        "inspection_document_id": r["inspectionDocumentId"],
                        "setup_min": to_minutes(r["setupTime"], r["setupUnit"], "Total Hours"),
                        "run_min_per_part": to_minutes(r["laborTime"], r["laborUnit"], "Hours/Piece"),
                        "machine_min_per_part": to_minutes(r["machineTime"], r["machineUnit"], "Hours/Piece"),
                        "mfgr_work_center_id": ours.get("workCenterId"),
                        "mfgr_process_id": ours.get("processId"),
                        "feature_ids": list(ours.get("featureIds", [])),
                        "inspection_characteristic_ids": list(ours.get("inspectionCharacteristicIds", [])),
                        "supplier_process_id": r["operationSupplierProcessId"],
                        "lead_time_days": _jsonable(r["operationLeadTime"]),
                        "minimum_cost": _jsonable(r["operationMinimumCost"]),
                        "unit_cost": _jsonable(r["operationUnitCost"]),
                        "floor": {"record": ours.get("floor")},
                    })
                    out["operation_ids"].append(r["id"])
                fl = self._floor_rows(out["operation_ids"])
                for o, oid in zip(out["operations"], out["operation_ids"]):
                    h = fl.get(oid) or {"tools": [], "steps": []}
                    o["floor"].update({
                        "work_instruction": h.get("work_instruction"),
                        "tools": [{"tool_id": t["toolId"], "quantity": float(t["quantity"] or 0)}
                                  for t in h.get("tools", ())],
                        "steps": [{"name": st["name"], "type": st["type"], "min": _jsonable(st.get("minValue")),
                                   "max": _jsonable(st.get("maxValue")), "description": st.get("description"),
                                   "slides": [{"image_path": sl["imagePath"], "caption": sl.get("caption")}
                                              for sl in st.get("slides", ())]} for st in h.get("steps", ())],
                    })
            active = [g for g in self._plan_group(item, lock=False) if g["status"] == "Active"]
            if active:
                plan = max(active, key=lambda g: g["version"])
                out["inspection_plan_id"] = plan["id"]
                chars = []
                for f in self._feature_rows(plan["id"]):
                    s = {k: _jsonable(f.get(k)) for k in SAMPLING_COLS}
                    if s["samplingSampleSize"] is not None:
                        s["samplingSampleSize"] = int(s["samplingSampleSize"])
                    chars.append({
                        "id": f.get("label"),
                        "description": f.get("description") or "",
                        "nominal": parse_num(f.get("nominalValue")),
                        "plus": parse_num(f.get("tolerancePlus")),
                        "minus": parse_num(f.get("toleranceMinus")),
                        "unit": f.get("unit"),
                        "type": f.get("type"),
                        "gauge_type_id": f.get("gaugeTypeId"),
                        "gauge": f.get("gauge"),
                        "sampling": s,
                    })
                out["characteristics"] = sorted(chars, key=lambda c: str(c["id"]))
            docs = self._stored_documents(item_id)
            out["documents"] = None if docs is None else {
                n: int((m or {}).get("size") or 0) for n, m in sorted(docs.items())}
        return out
